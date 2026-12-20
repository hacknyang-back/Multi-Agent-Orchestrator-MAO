"""Claude 실기 경로를 무과금으로 확인한다.

실제 Claude Agent SDK와 번들 CLI를 샌드박스 안에서 실행하되, API는 로컬 스텁이고 키는 더미다.
Anthropic으로 나가는 호출은 0회다. 여기서 통과해도 '실기 통과'가 아니라 '실기 경로의 배선 확인'이다.
"""
import json
import os
import socket
import time

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, SystemMessage, TextBlock, ToolResultBlock, ToolUseBlock, \
    UserMessage

from conftest import Server
from hacknyang.relay import ClaudeApi, Relay, violation
from hacknyang.runners.claude_runner import convert
from stub_api import StubAPI
from test_audit import same_totals
from test_recovery import count, finish, sessions

KEYFILE_SECRET = "sk-ant-DUMMY-KEYFILE-MUST-NOT-LEAK"


def test_sdk_messages_become_common_events():
    assert convert(SystemMessage(subtype="init", data={"session_id": "s1", "model": "m", "tools": ["Read"]})) == \
        [{"type": "started", "runner": "claude", "session_id": "s1", "model": "m", "tools": ["Read"]}]
    assert convert(SystemMessage(subtype="other", data={})) == []
    ev = convert(AssistantMessage(model="m", content=[
        TextBlock(text="계획"), ToolUseBlock(id="t1", name="Write", input={"file_path": "/work/a.py", "content": "SECRET BODY"}),
        ToolUseBlock(id="t2", name="Read", input={"file_path": "/etc/passwd"})]))
    assert ev == [{"type": "message", "text": "계획"},
                  {"type": "tool_request", "tool": "Write", "tool_use_id": "t1", "path": "a.py"},
                  {"type": "tool_request", "tool": "Read", "tool_use_id": "t2", "path": None}], "파일 내용은 이벤트에 싣지 않는다"
    assert convert(UserMessage(content=[ToolResultBlock(tool_use_id="t1", content="거부", is_error=True)])) == \
        [{"type": "tool_result", "tool_use_id": "t1", "ok": False, "detail": "거부"}]
    base = dict(duration_ms=5, duration_api_ms=4, num_turns=2, session_id="s1")
    usage, end = convert(ResultMessage(subtype="success", is_error=False, total_cost_usd=0.12, result="끝",
                                       usage={"input_tokens": 10, "output_tokens": 3, "cache_read_input_tokens": 7}, **base))
    assert usage["tokens"] == {"input_tokens": 10, "output_tokens": 3, "cache_read_input_tokens": 7}
    assert usage["cost_usd"] == 0.12 and usage["cost_scope"] == "session_total" and usage["source"] == "sdk"
    assert usage["missing"] == ["cache_creation_input_tokens"], "받지 못한 항목은 0으로 채우지 않고 미수신으로 남긴다"
    assert end == {"type": "completed", "result": "끝"}
    usage, end = convert(ResultMessage(subtype="error_max_budget_usd", is_error=True, total_cost_usd=None, usage=None, **base))
    assert usage["cost_usd"] is None and usage["tokens"] is None and "cost_usd" in usage["missing"]
    assert end["type"] == "failed" and end["kind"] == "error_max_budget_usd"


def test_relay_only_forwards_fixed_paths_and_owns_the_key(tmp_path):
    stub = StubAPI()
    relay = Relay(tmp_path / "relay.sock", ClaudeApi("sk-ant-DUMMY-RELAY"), upstream=stub.url, model="m1", max_requests=6)
    relay.start()
    try:
        import httpx
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(relay.path)), base_url="http://relay") as c:
            r = c.post("/v1/messages?beta=true", json={"model": "m1", "messages": []},
                       headers={"x-api-key": "from-worker", "authorization": "Bearer from-worker",
                                "x-forwarded-for": "1.2.3.4", "anthropic-version": "2023-06-01"})
            assert r.status_code == 200 and r.json()["content"][0]["text"] == "ok"
            assert c.post("/v1/messages", json={"model": "other", "messages": []}).status_code == 403
            for bad in (b"Content-Length: -1", b"Transfer-Encoding: chunked"):  # 정상 클라이언트는 못 만드는 요청
                with socket.socket(socket.AF_UNIX) as raw:
                    raw.connect(str(relay.path))
                    raw.sendall(b"POST /v1/messages HTTP/1.1\r\nHost: x\r\n" + bad + b"\r\n\r\n{}")
                    assert raw.recv(64).startswith(b"HTTP/1.1 400"), bad
            assert c.post("/v1/files", json={}).status_code == 403
            assert c.post("/v1/../admin", json={}).status_code == 403
            assert c.post("/v1/messages", json={"model": "m1", "messages": []}).status_code == 429, \
                "거절된 요청까지 합쳐 호출 횟수 상한(6회)에 도달"
            assert c.get("/v1/messages").status_code == 403
        assert len(stub.requests) == 1, "허용 경로만 공급자에 도달"
        path, headers, _ = stub.requests[0]
        assert path == "/v1/messages?beta=true" and headers["x-api-key"] == "sk-ant-DUMMY-RELAY"
        assert "authorization" not in headers and "x-forwarded-for" not in headers, "허용 목록 밖 헤더는 버린다"
        assert headers["anthropic-version"] == "2023-06-01"
    finally:
        relay.stop()
        stub.close()
    assert not relay.path.exists()


@pytest.mark.parametrize("body,ok", [
    ({"model": "m1", "max_tokens": 32000, "messages": [], "tools": [{"name": "Write", "input_schema": {}}]}, True),
    ({"model": "m2", "messages": []}, False),                                                  # 다른 모델
    ({"model": "m1", "max_tokens": 10 ** 6, "messages": []}, False),
    ({"model": "m1", "messages": [], "tools": [{"type": "web_search_20250305", "name": "web_search"}]}, False),
    ({"model": "m1", "messages": [], "mcp_servers": [{"url": "https://x"}]}, False),
    ({"model": "m1", "messages": [], "container": "c1"}, False),
    ({"model": "m1", "messages": [], "service_tier": "priority"}, False),                     # 허용 목록 밖 필드
    ({"model": "m1", "messages": [{"role": "user", "content": [
        {"type": "document", "source": {"type": "file", "file_id": "f1"}}]}]}, False),
    ({"model": "m1", "messages": [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": ""}}]}]}, True),
    ({"model": "m1", "messages": [{"role": "user", "content": [
        {"type": "image", "source": {"type": "url", "url": "https://x/?leak=1"}}]}]}, False),  # 공급자를 통한 외부 접속
    ([1, 2], False),
    ({"model": "m1", "messages": [{"role": "user", "content": [{"type": "tool_definition", "tool": {"type": "web_fetch_20250910"}}]}]}, False),
    ({"model": "m1", "messages": [{"role": "user", "content": [{"type": "container_upload", "file_id": "f"}]}]}, False),
    ({"model": "m1", "messages": [{"role": "user", "content": [{"type": ["text"]}]}]}, False),
    ({"model": "m1", "messages": [{"role": "user", "content": [{"type": "tool_result", "content": [{"type": "web_search_result"}]}]}]}, False),
    ({"model": "m1", "messages": [{"role": "user", "content": [{"type": "tool_result", "content": [{"type": "text", "text": "x"}]}]}]}, True),
])
def test_relay_request_policy(body, ok):
    assert (violation(json.dumps(body).encode(), "m1") is None) is ok
    assert violation(b"not json", "m1")
    assert violation(b'{"model":"other","model":"m1","messages":[]}', "m1"), "같은 이름이 두 번이면 공급자가 다른 쪽을 읽을 수 있다"
    assert violation('{"model":"m1","messages":[]}'.encode("utf-16"), "m1")


def test_stub_upstream_must_be_loopback(tmp_path, monkeypatch):
    from hacknyang.config import Config
    monkeypatch.setenv("HN_DATA", str(tmp_path / "d"))
    monkeypatch.setenv("HN_STUB_UPSTREAM", "https://evil.example.com")
    with pytest.raises(ValueError):
        Config()


@pytest.fixture
def live(tmp_path_factory):
    """HN_LIVE=1 서버 + 스텁 API. 경로를 짧게 잡는다(유닉스 소켓 경로 길이 제한)."""
    tmp = tmp_path_factory.mktemp("lv")
    key = tmp / "key"
    key.write_text(KEYFILE_SECRET)
    key.chmod(0o600)
    stub = StubAPI()
    server = Server(tmp, HN_LIVE="1", HN_KEY_FILE=str(key), HN_STUB_UPSTREAM=stub.url)  # 모델은 기본값 그대로: 모델마다 CLI가 보내는 상한이 다르다
    server.stub = stub
    yield server
    server.stop()
    stub.close()


def start_live(server):
    return server.post("/tasks", 201, target="demo", task="slugify를 추가하라", live=True)["id"]


def test_live_path_end_to_end_against_stub(live):
    """실제 SDK·CLI로 설계 → 거부 → 승인 → 격리 시험 → 최종 승인 → 커밋·태그 1회."""
    task = start_live(live)
    final = live.to_final(task, timeout=120)
    assert final["summary"]["files"] == ["src/textkit/slugify.py"] and final["summary"]["test"]["passed"]
    assert any("스텁" in u for u in final["summary"]["unverified"])
    finish(live, task)

    ev = live.events(task)
    started = [e for e in ev if e["kind"] == "started"]
    assert [e["step"] for e in started][:2] == ["design", "implement"] and \
        {e["step"] for e in started[2:]} == {"code_review", "req_review"} and all(e["data"]["runner"] == "claude" for e in started)
    assert all(started[i]["data"]["tools"] == ["Glob", "Grep", "Read"] for i in (0, 2, 3)), "설계·리뷰에는 쓰기 도구가 없다"
    assert [r["verdict"] for r in final["summary"]["reviews"]] == ["pass", "pass"]
    reviews = [b for _, _, b in live.stub.requests if "독립된 검토자" in json.dumps(b["messages"], ensure_ascii=False)]
    assert len(reviews) == 4 and all("계획: src/textkit" not in json.dumps(b, ensure_ascii=False) for b in reviews), \
        "리뷰어는 구현자의 계획을 받지 않는다"
    assert all("문제 없음" not in json.dumps(b, ensure_ascii=False) for b in reviews), "다른 리뷰어의 결론도 받지 않는다"
    assert "Bash" not in started[1]["data"]["tools"] and started[0]["data"]["session_id"] != started[1]["data"]["session_id"]
    denied = [e for e in ev if e["kind"] == "tool_result" and not e["data"]["ok"]]
    assert len(denied) == 1 and "선택 파일 제외" in denied[0]["data"]["detail"], "거부 사유가 Claude에 전달됨"
    u = live.get(f"/tasks/{task}")["usage"]
    assert u["sources"] == ["stub"] and u["calls"] == 4 and u["cost_usd"] is not None and not u["cost_unknown"]
    assert u["tokens"]["input_tokens"] == 900, "설계 2턴 + 구현 3턴 + 리뷰 2턴씩, 턴당 100"

    # 키: 스텁 모드는 실제 키 파일을 읽지 않으며, 워커의 임시 키도 공급자 쪽에 도달하지 않는다.
    assert {h.get("x-api-key") for _, h, _ in live.stub.requests} == {"stub-mode-no-real-key"}
    assert all(p.startswith("/v1/messages") for p, _, _ in live.stub.requests)
    for f in [p for p in live.data.rglob("*") if p.is_file()]:
        assert KEYFILE_SECRET.encode() not in f.read_bytes(), f"키가 {f.name}에 남았습니다"


def test_live_path_kill_and_resume_keeps_claude_session(live):
    """구현 중 서버 강제 종료 → 재개 시 같은 Claude 세션, 이전 맥락 복원, 설계 1회."""
    task = start_live(live)
    a = live.pending(task, "tool", timeout=120)
    live.post(f"/approvals/{a['id']}/deny", reason="선택 파일 제외")
    live.pending(task, "tool", timeout=120)
    before = len(live.stub.requests)
    time.sleep(float(os.environ.get("HN_TEST_FLUSH_WAIT", "1.5")))  # CLI가 세션 기록을 디스크에 쓸 시간
    live.kill9()
    live.start()
    assert live.get(f"/tasks/{task}")["state"] == "stopped"
    live.post(f"/tasks/{task}/resume", 412)            # 실기 작업은 재개에도 --live 확인이 필요
    # 사용량: 죽은 호출이 공급자에 보낸 요청은 어떤 usage에도 잡히지 않는다. 0으로 두지 않고 미확인으로 표시한다.
    u = live.get(f"/tasks/{task}")["usage"]
    accounted = u["tokens"]["input_tokens"] // 100           # 스텁은 요청당 input 100
    assert accounted < len(live.stub.requests), "집계된 토큰은 실제 요청 수보다 적다"
    assert u["cost_unknown"] and "interrupted" in u["sources"]
    live.post(f"/tasks/{task}/resume", 409, live=True)  # 사람이 금액을 적기 전에는 다음 유료 호출로 넘어가지 않는다
    assert len(live.stub.requests) == before
    live.settle_all(task, 0.01)
    live.post(f"/tasks/{task}/resume", live=True)
    a = live.pending(task, "tool", timeout=120)
    assert a["subject"] == "src/textkit/slugify.py"
    live.post(f"/approvals/{a['id']}/approve")
    finish(live, task)

    ev = live.events(task)
    impl = sessions(ev, "implement")
    assert len(impl) == 2 and impl[0] == impl[1], "같은 공급자 세션에서 이어감"
    assert count(ev, "design", "step_started") == 1
    resumed = live.stub.requests[before][2]["messages"]
    last_user = max(i for i, m in enumerate(resumed) if m["role"] == "user")  # 그 뒤는 CLI가 붙이는 안내뿐
    history = json.dumps(resumed[:last_user], ensure_ascii=False)
    prompt = json.dumps(resumed[last_user], ensure_ascii=False)
    restored = "NOTES.md" in history and "선택 파일 제외" in history
    gaps = count(live.events(task), "implement", "session_gap")
    print(f"RESTORED={restored} GAPS={gaps}")
    assert restored or gaps, "이전 대화가 복원되었거나, 아니면 누락이 원장에 기록되었다(조용한 새 출발 없음)"
    if float(os.environ.get("HN_TEST_FLUSH_WAIT", "1.5")) >= 1:
        assert restored, "기록할 시간이 있었다면 복원된 세션에 거부한 요청과 사유가 들어 있다"
    assert "이전 실행이 중단되었다" in prompt and "NOTES.md 쓰기: 거부됨(사유: 선택 파일 제외)" in prompt, \
        "원래 요청을 다시 보내지 않고, 원장의 이전 도구 결과를 알려 준다"
    assert "다음 계획대로 구현하라" not in prompt
    transcripts = list((live.data / "sessions" / task / "projects").rglob(f"{impl[0]}.jsonl"))
    assert len(transcripts) == 1, "세션 기록은 작업 전용 디렉터리에만"
    u = live.get(f"/tasks/{task}")["usage"]
    assert not u["cost_unknown"] and u["by_source"]["manual"] == 0.01
    assert same_totals(live, task)


def test_live_path_reports_a_transcript_that_lags_the_ledger(live):
    """강제 종료 직전의 대화가 세션 기록에 없을 때: 같은 세션 ID로 조용히 넘어가지 않고 누락을 기록한다."""
    task = start_live(live)
    a = live.pending(task, "tool", timeout=120)
    live.post(f"/approvals/{a['id']}/deny", reason="선택 파일 제외")
    live.pending(task, "tool", timeout=120)
    sid = sessions(live.events(task), "implement")[0]
    time.sleep(1.5)
    live.kill9()
    transcript = next((live.data / "sessions" / task / "projects").rglob(f"{sid}.jsonl"))
    lines = transcript.read_text().splitlines(keepends=True)
    cut = next(i for i, ln in enumerate(lines) if "toolu_stub" in ln)   # 첫 도구 호출부터 기록되지 못한 상황 재현
    transcript.write_text("".join(lines[:cut]))

    live.start()
    live.settle_all(task)
    live.post(f"/tasks/{task}/resume", live=True)
    while True:  # 기록이 없으니 스텁은 NOTES.md부터 다시 묻는다. 이전과 같이 답한다
        a = live.pending(task, "tool", timeout=120)
        if a["subject"] == "src/textkit/slugify.py":
            break
        live.post(f"/approvals/{a['id']}/deny", reason="선택 파일 제외")
    live.post(f"/approvals/{a['id']}/approve")
    finish(live, task)
    ev = live.events(task)
    gap = [e for e in ev if e["kind"] == "session_gap"]
    assert len(gap) == 1 and len(gap[0]["data"]["missing_tool_uses"]) == 2 and gap[0]["data"]["session_id"] == sid
    prompts = [json.dumps(m, ensure_ascii=False) for _, _, b in live.stub.requests for m in b["messages"]
               if m["role"] == "user"]
    assert any("NOTES.md 쓰기: 거부됨(사유: 선택 파일 제외)" in p for p in prompts), "빠진 맥락은 원장 요약으로 전달된다"


def test_unknown_cost_holds_the_next_paid_call(live):
    """비용을 받지 못한 호출 뒤에는 사람이 금액을 적기 전까지 다음 유료 호출이 나가지 않는다."""
    live.stop()
    live.start(HN_STEP_TIMEOUT="30")  # 모든 단계에 걸린다. 짧으면 부하 때 멀쩡한 설계 호출이 먼저 잘린다
    task = start_live(live)
    live.post(f"/approvals/{live.pending(task, 'tool', 120)['id']}/deny", reason="선택 파일 제외")
    a = live.pending(task, "tool", 120)
    live.stub.hang_reviews = 1                       # 첫 리뷰 호출만 응답하지 않게 → 시간 초과, 비용 미확인
    live.post(f"/approvals/{a['id']}/approve")
    t = live.wait(task, "stopped", 90)
    assert t["reason"] == "cost_unknown" and t["usage"]["cost_unknown"]
    held = t["budget"]["unknown"]
    assert len(held) == 1 and held[0]["reserved_usd"] == 0.4 and t["budget"]["scopes"][0]["spent_usd"] > 0.4, "예약을 유지한다"
    assert [(a["kind"], a["id"]) for x in live.get("/board")["open"] for a in x["asks"]] == [("cost", held[0]["id"])], "첫 화면에는 한 건으로 보인다"
    asked = len(live.stub.requests)
    live.post(f"/tasks/{task}/resume", 412)
    live.post(f"/tasks/{task}/resume", 409, live=True)
    live.stop()
    live.start()                                     # 서버를 다시 켜도 풀리지 않는다
    r = live.http.post(f"/tasks/{task}/resume", json={"live": True})
    assert r.status_code == 409 and f"hnctl settle {held[0]['id']}" in r.json()["detail"]["message"] and len(live.stub.requests) == asked
    for bad in (-1, "x", None, 1e9):
        assert live.http.post(f"/calls/{held[0]['id']}/settle", json={"usd": bad}).status_code == 422
    live.post(f"/calls/{held[0]['id']}/settle", usd=0.02)
    live.post(f"/calls/{held[0]['id']}/settle", 409, usd=0.02)  # 두 번 정산하지 않는다
    assert [(a["kind"], a["reason"]) for x in live.get("/board")["open"] for a in x["asks"]] == [("stopped", "cost_settled")], "이제 남은 일은 재개다"
    live.post(f"/tasks/{task}/resume", live=True)
    s = live.pending(task, "final", 120)["summary"]
    assert sorted(r["verdict"] for r in s["reviews"]) == ["pass", "unknown"], "시간을 넘긴 역할은 다시 부르지 않고 미확인으로 남는다"
    assert same_totals(live, task)


def test_spent_budget_stays_spent_after_resume(live):
    """예산을 다 쓰면 재개하거나 서버를 다시 켜도 새 유료 호출은 0회다."""
    from test_policy import edit
    edit(live, "budget_usd = 1.0 ", "budget_usd = 0.01 ")
    live.post("/policy/apply")
    task = start_live(live)
    t = live.wait(task, "stopped", 60)               # 설계 호출 하나로 남은 금액이 최소 단위보다 적어진다
    asked = len(live.stub.requests)
    assert t["reason"] == "budget_exhausted" and "0.01 USD" in t["last_error"] and t["usage"]["calls"] == 1
    assert t["budget"]["scopes"][0]["alert"] in (True, False)
    live.post(f"/tasks/{task}/resume", live=True)
    live.wait(task, "stopped")
    live.kill9()
    live.start()
    live.post(f"/tasks/{task}/resume", live=True)
    assert live.wait(task, "stopped")["reason"] == "budget_exhausted" and len(live.stub.requests) == asked


def test_two_paid_reviews_share_one_budget(live):
    """두 검토를 동시에 보내도 예약이 먼저라 합계가 한도를 넘지 않는다."""
    live.stop()
    live.start(HN_WORKERS="2")
    task = start_live(live)
    final = live.to_final(task, timeout=120)
    t = live.get(f"/tasks/{task}")
    assert [r["verdict"] for r in final["summary"]["reviews"]] == ["pass", "pass"] and t["budget"]["scopes"][0]["reserved_usd"] == 0
    assert same_totals(live, task)
