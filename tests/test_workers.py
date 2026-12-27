"""구독 워커: 한도 대기와 자동 재개, 워커 전환, 추가 과금 차단.

실제 Claude CLI와 Codex CLI를 샌드박스 안에서 실행하되 API는 로컬 스텁이고 인증은 시험용 값이다. 공급자로 나가는 호출은 0회다.
"""
import asyncio
import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone

import pytest

from conftest import ROOT, Server, TASK, on_pg
from stub_api import StubAPI, claude_limit, codex_limit
from test_audit import engine  # noqa: F401
from test_policy import edit as edit_policy
from test_web import OVERFLOW, chromium, link, needs_browser  # noqa: F401

from hacknyang.gitops import git
from hacknyang.workers import WORKERS, codex_bin

TOKEN = "sk-ant-oat01-DUMMY-PLAN-TOKEN-MUST-NOT-LEAK"
needs_codex = pytest.mark.skipif(not codex_bin(), reason="Codex CLI가 /usr 아래에 없음(미검증)")


@pytest.fixture
def plan(tmp_path, request):
    """두 구독 워커가 모두 스텁에 붙은 서버. plan.claude와 plan.codex가 각 공급자의 대역이다."""
    claude, codex = StubAPI(), StubAPI()
    s = on_pg(Server(tmp_path, HN_STUB_UPSTREAM=claude.url, HN_STUB_CODEX=codex.url, HN_LIMIT_MARGIN="0.2"), request)
    s.claude, s.codex = claude, codex
    yield s
    s.stop()
    claude.close()
    codex.close()


def edit(s, old, new):
    edit_policy(s, old, new)
    s.post("/policy/apply")


def start(s, worker):
    return s.post("/tasks", 201, target="demo", task=TASK, worker=worker)["id"]


def kinds(s, t, kind):
    return [e["data"] for e in s.events(t) if e["kind"] == kind]


def finish(s, t):
    a = s.to_final(t)
    s.post(f"/approvals/{a['id']}/approve")
    return s.wait(t, "succeeded")


# ── 모의 워커로 보는 상태 흐름 ──

@pytest.mark.server(scenario="limit")
def test_limit_waits_and_resumes_by_itself(server):
    t = server.new_task()
    w = server.wait(t, lambda t: t["state"] == "stopped")
    assert w["reason"] == "usage_limit" and w["resume_at"]
    row, = server.get("/board")["open"]
    assert row["asks"] == [] and row["resume_at"], "스스로 이어갈 작업은 사람이 결정할 일이 아니다"
    server.kill9()
    server.start()  # 시각은 원장에 있으므로 서버를 다시 켜도 이어진다
    done = finish(server, t)
    assert done["resume_at"] is None
    moves = [(e["to"], e.get("reason")) for e in kinds(server, t, "state")]
    assert ("queued", "auto_resume") in moves and ("queued", "user_resume") not in moves
    assert done["metrics"]["limit_wait_s"] > 0 and done["metrics"]["stopped_s"] == 0
    assert len(server.refs(t)[0]) == 1


@pytest.mark.server(scenario="limit")
def test_pause_turns_auto_resume_off(server):
    t = server.new_task()
    server.wait(t, "stopped")
    server.post(f"/tasks/{t}/pause")
    time.sleep(3)
    w = server.get(f"/tasks/{t}")
    assert (w["state"], w["reason"], w["resume_at"]) == ("stopped", "user_pause", None)
    assert [a["kind"] for a in server.get("/board")["open"][0]["asks"]] == ["stopped"]
    server.post(f"/tasks/{t}/resume")
    server.to_final(t)


@pytest.mark.server(scenario="limit_unknown")
def test_unknown_reset_time_asks_the_person(server):
    t = server.new_task()
    w = server.wait(t, "stopped")
    assert w["reason"] == "usage_limit" and w["resume_at"] is None, "모르는 시각을 추측하지 않는다"
    assert server.get("/board")["open"][0]["asks"][0]["kind"] == "stopped"
    server.post(f"/tasks/{t}/resume")  # 사람이 지금 해 보라고 하면 한도 기록을 지우고 다시 부른다
    server.to_final(t)


@pytest.mark.server(scenario="limit")
def test_policy_can_ask_instead_of_waiting(server):
    edit(server, 'on_limit = "switch"', 'on_limit = "ask"')
    t = server.new_task()
    assert server.wait(t, "stopped")["resume_at"] is None


def test_paid_api_cannot_be_a_fallback(server):
    from hacknyang.policy import check_setting
    with pytest.raises(ValueError):
        check_setting("worker_order", ["claude", "claude-api"])
    r = server.http.post("/tasks", json={"target": "demo", "task": "x", "worker": "claude"})
    assert r.status_code == 412 and "setup-token" in r.text, "로그인하지 않은 구독 워커를 모의로 바꾸지 않는다"
    t = server.new_task()
    server.pending(t)
    server.post(f"/tasks/{t}/pause")
    server.wait(t, "stopped")
    assert server.http.post(f"/tasks/{t}/resume", json={"worker": "claude"}).status_code == 409, "모의 작업을 실제 워커가 이어받지 않는다"


def test_cli_shows_workers_and_keeps_paid_keys_out(server):
    def hnctl(*a, **kw):
        return subprocess.run([".venv/bin/hnctl", *a], capture_output=True, text=True, cwd=ROOT, env=server.env, **kw)
    out = hnctl("workers").stdout
    assert "hnctl login claude" in out and "hnctl login codex" in out or not codex_bin()
    r = hnctl("login", "claude", input="sk-ant-api03-PAID\n", start_new_session=True)  # 터미널이 없으면 표준입력에서 읽는다
    assert r.returncode == 1 and "유료" in r.stderr and not (server.data.parent / "auth" / "claude.token").exists()
    r = hnctl("login", "claude", input=TOKEN + "\n", start_new_session=True)
    assert r.returncode == 0 and TOKEN not in r.stdout + r.stderr
    assert next(w for w in server.get("/workers") if w["key"] == "claude")["ready"], "서버를 다시 켜지 않아도 쓸 수 있다"
    assert TOKEN not in json.dumps(server.get("/workers"))
    hnctl("logout", "claude")
    assert not next(w for w in server.get("/workers") if w["key"] == "claude")["ready"]


# ── 실제 CLI와 스텁 ──

def test_claude_plan_full_run(plan):
    t = start(plan, "claude")
    plan.to_final(t)
    kept = [str(f) for f in plan.data.rglob("*") if f.is_file() and b"sk-ant-oat01-stub" in f.read_bytes()]
    assert kept == [], "토큰은 원장, 세션 기록, 로그 어디에도 남지 않는다"
    a = plan.pending(t, "final")
    plan.post(f"/approvals/{a['id']}/approve")
    done = plan.wait(t, "succeeded")
    assert done["worker"] == "claude" and done["billing"] == "plan" and done["mode"] == "stub"
    heads = [h for _, h, _ in plan.claude.requests]
    assert heads and all(h["authorization"].startswith("Bearer sk-ant-oat01-") and "x-api-key" not in h for h in heads)
    assert all("oauth-2025-04-20" in h["anthropic-beta"] for h in heads), "공식 CLI가 붙인 인증을 그대로 넘긴다"
    u = done["usage"]
    assert u["sources"] == ["plan"] and not u["cost_unknown"] and done["budget"]["unknown"] == [], "구독 호출은 비용 미확인이 아니다"
    assert u["tokens"]["input_tokens"] > 0
    assert plan.codex.requests == []


def test_relay_passes_only_this_plan_token(tmp_path):
    from hacknyang.relay import ClaudePlan, Relay
    import httpx
    stub = StubAPI()
    relay = Relay(tmp_path / "r.sock", ClaudePlan(TOKEN), upstream=stub.url, model="m1")
    relay.start()
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(relay.path)), base_url="http://relay") as c:
            body = {"model": "m1", "messages": []}
            for bad in ({}, {"authorization": "Bearer sk-ant-oat01-other"}, {"x-api-key": "sk-ant-api03-x"}):
                assert c.post("/v1/messages", json=body, headers=bad).status_code == 403
            assert c.post("/v1/messages", json=body, headers={"authorization": f"Bearer {TOKEN}", "x-api-key": "k"}).status_code == 200
            assert stub.requests[0][1]["authorization"] == f"Bearer {TOKEN}" and "x-api-key" not in stub.requests[0][1]
            stub.faults = [(200, {"anthropic-ratelimit-unified-overage-in-use": "true"}, {})]
            assert c.post("/v1/messages", json=body, headers={"authorization": f"Bearer {TOKEN}"}).status_code == 200
            assert c.post("/v1/messages", json=body, headers={"authorization": f"Bearer {TOKEN}"}).status_code == 403
        assert relay.trouble.reason == "paid_credit" and len(stub.requests) == 2, "유료 처리를 본 뒤에는 한 건도 더 보내지 않는다"
    finally:
        relay.stop()
        stub.close()


def test_claude_limit_waits_for_reset(plan):
    """한 워커만 있으면(wait) 풀리는 시각에 같은 세션으로 이어간다."""
    edit(plan, 'on_limit = "switch"', 'on_limit = "wait"')
    reset = time.time() + 15  # 느린 컴퓨터에서는 CLI가 떠서 한도에 닿기까지 몇 초가 걸린다
    plan.claude.faults = [None, claude_limit(reset)]
    t = start(plan, "claude")
    w = plan.wait(t, "stopped")
    assert w["reason"] == "usage_limit" and "5시간" in w["last_error"]
    assert abs(datetime.fromisoformat(w["resume_at"]).timestamp() - reset) < 2
    n = len(plan.claude.requests)
    assert next(x for x in plan.get("/workers") if x["key"] == "claude")["limit"]["until"]
    finish(plan, t)
    assert n == 2, "막힌 뒤에 다시 두드리지 않는다"
    started = [d for d in kinds(plan, t, "started")]
    assert started[1]["session_id"] == started[0]["session_id"] and started[1]["resumed"]


def test_credit_guard_stops_before_paid_usage(plan):
    """계정의 추가 사용량이 켜져 있으면 한도 경고에서 멈춘다."""
    edit(plan, 'on_limit = "switch"', 'on_limit = "ask"')
    plan.claude.extra = {"anthropic-ratelimit-unified-status": "allowed_warning", "anthropic-ratelimit-unified-overage-status": "allowed"}
    t = start(plan, "claude")
    w = plan.wait(t, "stopped")
    assert w["reason"] == "usage_limit" and "유료" in w["last_error"] and len(plan.claude.requests) == 1


def test_paid_usage_is_never_forgotten(plan):
    """유료로 처리된 응답 뒤에 쓰기 승인을 기다리게 되더라도 바로 멈추고, 같은 구독을 쓰는 다음 작업도 보내지 않는다."""
    edit(plan, 'on_limit = "switch"', 'on_limit = "ask"')
    t = start(plan, "claude")
    plan.claude.faults = [None] * 2
    a = plan.pending(t, "tool")
    plan.claude.extra = {"anthropic-ratelimit-unified-overage-in-use": "true"}
    plan.post(f"/approvals/{a['id']}/deny", reason="제외")
    w = plan.wait(t, "stopped")
    assert w["reason"] == "paid_credit" and w["resume_at"] is None
    n = len(plan.claude.requests)
    other = start(plan, "claude")
    assert plan.wait(other, "stopped")["reason"] in ("usage_limit", "paid_credit") and len(plan.claude.requests) <= n + 1


def test_limit_seen_before_a_pause_is_kept(plan):
    plan.claude.extra = {"anthropic-ratelimit-unified-status": "allowed_warning", "anthropic-ratelimit-unified-overage-status": "allowed",
                         "anthropic-ratelimit-unified-reset": str(int(time.time()) + 3600)}
    plan.claude.faults = [None]
    edit(plan, 'on_limit = "switch"', 'on_limit = "wait"')
    t = start(plan, "claude")
    assert plan.wait(t, "stopped")["resume_at"]
    assert next(x for x in plan.get("/workers") if x["key"] == "claude")["limit"]


def test_one_request_at_a_time_until_judged(tmp_path):
    """동시에 쏟아 보내도 유료 신호를 본 뒤에는 나가지 않는다. 같은 구독을 쓰는 다른 단계의 중계도 멈춘다."""
    from concurrent.futures import ThreadPoolExecutor

    import httpx
    from hacknyang.relay import ClaudePlan, Relay, Trouble
    stub = StubAPI()
    stub.extra = {}
    stub.faults = [(200, {"anthropic-ratelimit-unified-overage-in-use": "true"}, {})] * 20
    relays = [Relay(tmp_path / f"{i}.sock", ClaudePlan(TOKEN), upstream=stub.url, model="m1") for i in range(2)]
    for r in relays:
        r.start()
    try:
        def send(i):
            with httpx.Client(transport=httpx.HTTPTransport(uds=str(relays[0].path)), base_url="http://relay", timeout=20) as c:
                return c.post("/v1/messages", json={"model": "m1", "messages": []}, headers={"authorization": f"Bearer {TOKEN}"}).status_code
        with ThreadPoolExecutor(12) as pool:
            codes = list(pool.map(send, range(12)))
        assert codes.count(200) == len(stub.requests) == 1 and relays[1].trouble.reason == "paid_credit"
        for seen, kept in (("usage_limit", "usage_limit"), ("paid_credit", "paid_credit"), ("usage_limit", "paid_credit")):
            relays[1].trouble = None if seen == "usage_limit" and kept == seen else relays[1].trouble
            relays[1]._stop_for(Trouble(seen, ""))
            assert relays[1].trouble.reason == kept, "유료 신호는 다른 신호에 가려지지 않는다"
    finally:
        for r in relays:
            r.stop()
        stub.close()


def test_bad_token_asks_for_login(plan):
    plan.claude.faults = [(401, {}, {"type": "error", "error": {"type": "authentication_error", "message": "x"}})] * 3
    t = start(plan, "claude")
    w = plan.wait(t, "stopped")
    assert w["reason"] == "login_required" and "setup-token" in w["last_error"]


@needs_codex
def test_codex_full_run_uses_the_same_approvals(plan):
    (plan.repo / "AGENTS.md").write_text("MARK-AGENTS")
    git(plan.repo, "add", "AGENTS.md")
    git(plan.repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "docs")
    t = start(plan, "codex")
    done = finish(plan, t)
    tools = set()
    for path, head, body in plan.codex.requests:
        assert path == "/v1/responses" and body["store"] is False and head["authorization"] == "Bearer stub-mode-no-real-token"
        for x in [{"tools": body.get("tools")}, *body["input"]]:
            for y in x.get("tools") or []:
                tools |= {z["name"] for z in y.get("tools") or [y]}
    assert "MARK-AGENTS" not in json.dumps([b for _, _, b in plan.codex.requests]), "저장소의 글은 지시가 아니다"
    assert tools <= {"Read", "Glob", "Grep", "Write", "Edit", "request_user_input"}, tools
    u = done["usage"]
    assert u["sources"] == ["plan"] and not u["cost_unknown"] and u["tokens"]["input_tokens"] == 100 * len(plan.codex.requests), "누적값을 겹쳐 세지 않는다"
    assert len(plan.refs(t)[0]) == 1 and plan.claude.requests == []


@needs_codex
def test_codex_kill_while_waiting_then_resume(plan):
    t = start(plan, "codex")
    a = plan.pending(t, "tool")
    plan.post(f"/approvals/{a['id']}/deny", reason="선택 파일 제외")
    a = plan.pending(t, "tool")
    plan.kill9()
    plan.start()
    plan.wait(t, "stopped")
    plan.post(f"/tasks/{t}/resume")
    a = plan.pending(t, "tool")
    assert a["subject"] == "src/textkit/slugify.py"
    plan.post(f"/approvals/{a['id']}/approve")
    f = plan.pending(t, "final")
    plan.post(f"/approvals/{f['id']}/approve")
    plan.wait(t, "succeeded")
    mine = [e["data"] for e in plan.events(t) if e["kind"] == "started" and e["step"] == "implement"]
    assert len(mine) == 2 and mine[0]["session_id"] == mine[1]["session_id"] and mine[1]["resumed"]


@needs_codex
def test_limit_hands_over_to_the_other_plan(plan):
    """구현 도중 Claude 한도에 닿으면 Codex가 원래 요청, 계획, 지금까지의 기록을 받아 이어간다."""
    plan.claude.faults = [None, None, None, claude_limit(time.time() + 3600)]
    t = start(plan, "claude")
    a = plan.pending(t, "tool")
    plan.post(f"/approvals/{a['id']}/deny", reason="선택 파일 제외")
    a = plan.pending(t, "tool")
    assert plan.get(f"/tasks/{t}")["worker"] == "codex"
    said = json.dumps(plan.codex.requests[0][2]["input"], ensure_ascii=False)
    assert TASK in said and "계획: src/textkit/slugify.py" in said and "선택 파일 제외" in said, "요구사항, 계획, 거부 사유를 모두 넘긴다"
    while a["kind"] == "tool":
        plan.post(f"/approvals/{a['id']}/" + ("approve" if "slugify" in a["subject"] else "deny"), **({} if "slugify" in a["subject"] else {"reason": "제외"}))
        a = plan.wait(t, lambda x: x["state"] == "waiting_approval" and x["pending_approvals"][0]["id"] != a["id"])["pending_approvals"][0]
    plan.post(f"/approvals/{a['id']}/approve")
    done = plan.wait(t, "succeeded")
    assert [(d["from"], d["to"]) for d in kinds(plan, t, "worker_switched")] == [("claude", "codex")]
    by = {(s["step"]): s["worker"] for s in done["steps"] if s["worker"]}
    assert by["design"] == "claude" and by["implement"] == by["code_review"] == "codex"
    # 이 한도를 아는 동안에는 새 작업도 Claude를 부르지 않고 바로 넘긴다
    n = len(plan.claude.requests)
    t2 = start(plan, "claude")
    plan.pending(t2, "tool")
    assert len(plan.claude.requests) == n and plan.get(f"/tasks/{t2}")["worker"] == "codex"


@needs_codex
def test_codex_rework_counts_once_and_handover_remembers_denials(plan):
    t = start(plan, "codex")
    a = plan.to_final(t)
    plan.post(f"/approvals/{a['id']}/rework", reason="주석을 달아 주세요")
    a = plan.wait(t, lambda x: x["state"] == "waiting_approval" and x["pending_approvals"][0]["id"] != a["id"])["pending_approvals"][0]
    assert plan.get(f"/tasks/{t}")["usage"]["tokens"]["input_tokens"] == 100 * len(plan.codex.requests), "이어 쓴 세션의 앞 누적값을 다시 세지 않는다"
    plan.codex.faults = [(429, {"x-codex-primary-used-percent": "42", "x-codex-primary-window-minutes": "300", "x-codex-primary-reset-at": str(int(time.time()) + 3600)},
                          {"error": {"type": "usage_limit_reached", "code": "usage_limit_reached", "message": "limit"}})]  # 헤더가 붙으면 Codex가 앞의 누적값을 새 차례로 다시 알린다
    before = len(kinds(plan, t, "usage"))
    plan.post(f"/approvals/{a['id']}/rework", reason="한 번 더")
    plan.pending(t, "tool")
    cut = kinds(plan, t, "usage")[before]  # 이어 쓴 세션의 첫 요청에서 한도에 닿은 호출: 쓴 토큰이 없다
    assert (cut["tokens"] or {}).get("input_tokens", 0) == 0, cut
    said = json.dumps(plan.claude.requests[0][2]["messages"], ensure_ascii=False)
    assert TASK in said and "NOTES.md: 선택 파일 제외" in said and "한 번 더" in said, "새로 맡은 워커도 앞 회차의 거부를 안다"


def test_only_a_lost_talk_that_wrote_nothing_is_started_over(engine, tmp_path):  # noqa: F811
    """새 세션으로 다시 묻는 것은 잃을 것이 없을 때뿐이다. 모르거나, 남은 대화가 있거나, 파일을 쓰려 한 적이 있으면 묻지 않는다."""
    m, w = engine, WORKERS["claude"]
    lost = lambda step="design": m._unspoken("t1", step, "s1", w)  # noqa: E731
    assert not lost(), "시작한 기록이 없다"
    m.led.event("t1", "agent", "started", {"session_id": "s1"}, "design")
    assert lost(), "시작했다는 말뿐"
    m.led.event("t1", "agent", "tool_result", {}, "design")
    assert lost(), "읽기만 했고 대화 파일이 없다"
    home = m.cfg.data / "sessions" / "t1" / "projects"
    home.mkdir(parents=True)
    f = home / "s1.jsonl"
    f.write_text('{"type":"queue-operation"}\n')
    assert lost()
    f.write_text('{"type":"queue-operation"}\n{"type":"user","message":"x"}\n')
    assert not lost(), "남은 대화가 있다"
    f.unlink()
    f.symlink_to(tmp_path / "nowhere")
    assert not lost(), "링크는 따라가지 않고, 확인하지 못한 것은 있다고 본다"
    f.unlink()
    with m.led.tx() as db:
        db.execute("INSERT INTO approvals(id,task_id,attempt,kind,step,subject,input_hash,summary,state,created_at) VALUES('w1','t1',1,'tool','design','a.py','x','{}','approved','')")
    assert not lost(), "파일을 쓰려 한 적이 있다"


def test_taking_over_tells_only_denials_that_still_stand(engine):
    """승인해 다시 쓴 파일은 거부로 전하지 않는다. 자기 옛 세션으로 돌아온 워커에게도 그 뒤의 거부를 알린다."""
    m = engine
    with m.led.tx() as db:
        db.execute("INSERT INTO tasks(id,target,prompt,live,state,base_commit,created_at,updated_at) VALUES('t','demo','p',1,'running','b','','')")
        for i, (round_, state, subject, reason) in enumerate([(0, "denied", "a.py", "옛 사유"), (0, "approved", "a.py", None), (1, "denied", "NOTES.md", "선택 파일 제외")]):
            db.execute("INSERT INTO approvals(id,task_id,attempt,kind,step,round,subject,input_hash,summary,state,reason,created_at) "
                       "VALUES(?,'t',1,'tool','implement',?,?,'h','{}',?,?,?)", (str(i), round_, subject, state, reason, str(i)))
        for round_, worker in ((0, "claude"), (1, "codex")):
            db.execute("INSERT INTO step_runs(task_id,step,round,status,session_id,attempt,started_at,worker) VALUES('t','implement',?,'done',?,1,'',?)",
                       (round_, f"sid-{worker}", worker))
    said = {}

    async def call(task, step, round_, ask, work):
        said.update({w: ask(WORKERS[w]) for w in ("claude", "codex")})
        raise RuntimeError("enough")
    m._call_agent, m._prompt = call, lambda *a, **kw: "재작업"
    with pytest.raises(RuntimeError, match="enough"):
        asyncio.run(m.agent_step("t", "implement", 2))
    assert said["claude"][1] == "sid-claude" and "NOTES.md: 선택 파일 제외" in said["claude"][0] and "a.py" not in said["claude"][0]
    assert said["codex"] == ("재작업", "sid-codex"), "자기 세션에서 겪은 거부는 다시 적지 않는다"


@needs_codex
def test_workers_do_not_bounce_forever(tmp_path):
    claude, codex = StubAPI(), StubAPI()
    s = Server(tmp_path, HN_STUB_UPSTREAM=claude.url, HN_STUB_CODEX=codex.url, HN_LIMIT_MARGIN="0")
    try:
        past = time.time() - 60
        claude.faults = [claude_limit(past)] * 50
        codex.faults = [codex_limit(**{"x-codex-primary-used-percent": "100", "x-codex-primary-reset-at": str(int(past))})] * 50
        t = start(s, "claude")
        w = s.wait(t, lambda t: t["state"] == "stopped" and t["resume_at"] is None, 60)
        assert "나아가지 못했습니다" in w["last_error"] and len(claude.requests) + len(codex.requests) <= 12
        claude.faults, codex.faults = [claude_limit(time.time() + 3600)], [codex_limit()] * 3
        s.post(f"/tasks/{t}/resume")
        assert s.wait(t, lambda t: t["state"] == "stopped")["resume_at"], "사람이 재개하면 다시 처음부터 센다"
    finally:
        s.stop()
        claude.close()
        codex.close()


@needs_codex
def test_both_limited_waits_for_the_earliest(plan):
    early = time.time() + 1800
    plan.claude.faults = [claude_limit(time.time() + 7200)]
    plan.codex.faults = [codex_limit(**{"x-codex-primary-used-percent": "100", "x-codex-primary-reset-at": str(int(early))})]
    t = start(plan, "claude")
    w = plan.wait(t, "stopped")
    assert w["reason"] == "usage_limit" and abs(datetime.fromisoformat(w["resume_at"]).timestamp() - early) < 3
    assert len(plan.claude.requests) == len(plan.codex.requests) == 1


def test_limit_during_review_is_not_a_finding(plan):
    """검토 도중 한도에 닿으면 '미확인'으로 넘기지 않고 기다렸다가 다시 검토한다."""
    edit(plan, 'on_limit = "switch"', 'on_limit = "wait"')
    t = start(plan, "claude")
    a = plan.pending(t, "tool")
    plan.post(f"/approvals/{a['id']}/deny", reason="선택 파일 제외")
    a = plan.pending(t, "tool")
    plan.claude.faults = [None, claude_limit(time.time() + 5)]
    plan.post(f"/approvals/{a['id']}/approve")
    w = plan.wait(t, "stopped")
    assert w["reason"] == "usage_limit" and w["step"].startswith(("code_review", "req_review"))
    plan.pending(t, "final")
    assert {d["verdict"] for d in kinds(plan, t, "review_result")} == {"pass"}


def test_spinning_resume_stops(tmp_path):
    """공급자가 자꾸 지난 시각을 알려 줘도 끝없이 돌지 않는다."""
    s = Server(tmp_path, HN_STUB_UPSTREAM=(stub := StubAPI()).url, HN_LIMIT_MARGIN="0")
    try:
        stub.faults = [claude_limit(time.time() + 1) for _ in range(30)]
        t = start(s, "claude")
        s.wait(t, lambda t: t["state"] == "stopped" and t["resume_at"] is None, 60)
        assert len(stub.requests) <= 6
    finally:
        s.stop()
        stub.close()


def test_credential_files(tmp_path):
    from hacknyang.config import Config
    from hacknyang.workers import NotReady, claude_token, write_private
    cfg = Config(data=tmp_path / "d", auth_dir=tmp_path / "auth")
    with pytest.raises(NotReady, match="setup-token"):
        claude_token(cfg)
    write_private(cfg.claude_token, TOKEN + "\n")
    assert claude_token(cfg) == TOKEN and cfg.claude_token.stat().st_mode & 0o777 == 0o600
    cfg.claude_token.chmod(0o640)
    with pytest.raises(NotReady, match="0600"):
        claude_token(cfg)
    write_private(cfg.claude_token, "sk-ant-api03-PAID-KEY")
    with pytest.raises(NotReady, match="구독 토큰"):
        claude_token(cfg)


@needs_browser
def test_screen_explains_limits_and_handover(plan, chromium):
    p = chromium.page(link(plan))
    p.see("프로젝트")
    p.js("location.hash = '#/p/demo'")
    p.see("누구에게 맡길까요?")
    assert p.js("document.querySelector('[name=worker]:checked').value") == "claude", "구독 워커를 먼저 고른다"
    assert "Claude API" not in p.text(), "켜지 않은 유료 API는 권하지 않는다"
    edit(plan, 'on_limit = "switch"', 'on_limit = "wait"')
    plan.claude.faults = [claude_limit(time.time() + 3600)]
    p.type("#task", TASK)
    p.click("작업 시작")
    p.see("구독 한도가 풀리기를 기다립니다")
    p.see("스스로 이어갑니다")
    assert not p.js("document.title.startsWith('(결정 필요)')") and p.js("document.querySelectorAll('.warn').length") == 0, "기다리는 일은 내 차례가 아니다"
    assert "추가 비용 없음" in p.text() and "미확인" not in p.text()
    assert "한도가 풀리면 여기서부터 이어갑니다" in p.text() and "끝내지 못했습니다" not in p.text() and "시험엔진" in p.js("document.querySelector('.cast').textContent")
    p.size(360, 800)
    assert p.js(OVERFLOW.replace("WIDTH", "360")) == []
    p.size(1280, 900)
    if codex_bin():
        p.click("ChatGPT 구독(Codex)에 이어서 맡기기")
        p.see("내 차례")
        assert "Claude 구독에서 ChatGPT 구독(Codex)로" in p.text()
    assert p.problems() == []


# ── 중계의 판정 ──

def h(**kw):
    return {f"anthropic-ratelimit-unified-{k.replace('_', '-')}": str(v) for k, v in kw.items()}


@pytest.mark.parametrize("status,headers,reason", [
    (200, {}, None),
    (200, h(status="allowed"), None),
    (200, h(status="allowed_warning"), None),                                  # 추가 사용량이 꺼져 있으면 한도까지 쓴다
    (200, h(status="allowed_warning", overage_status="rejected"), None),
    (200, h(status="allowed", overage_status="allowed"), None),
    (200, h(status="allowed_warning", overage_status="allowed"), "usage_limit"),
    (200, h(status="rejected", overage_status="allowed"), "paid_credit"),
    (200, h(status="allowed", overage_in_use="true"), "paid_credit"),
    (429, h(status="rejected"), "usage_limit"),
    (429, {}, None),                                                           # 잠깐의 요청 제한은 CLI가 다시 보낸다
    (529, {}, None),
    (401, {}, "login_required"),
    (403, {}, "provider_refused"),
])
def test_claude_plan_signals(status, headers, reason):
    from hacknyang.relay import ClaudePlan
    got = ClaudePlan(TOKEN).judge(status, headers, b"")
    assert (got and got.reason) == reason


@pytest.mark.parametrize("status,code,reason", [
    (429, "subscription_sharing_usage_limit_exceeded", "usage_limit"), (429, "usage_limit_reached", "usage_limit"),
    (429, "rate_limit_exceeded", None), (503, "subscription_sharing_usage_unavailable", None),
    (401, "subscription_sharing_invalid_user", "login_required"), (403, "subscription_sharing_user_not_eligible", "provider_refused"),
    (400, "subscription_sharing_unsupported_capability", "provider_refused"), (200, "", None),
])
def test_codex_plan_signals(status, code, reason):
    from hacknyang.relay import ChatGptPlan
    got = ChatGptPlan(None).judge(status, {}, json.dumps({"error": {"code": code}}).encode())
    assert (got and got.reason) == reason
    assert ChatGptPlan(None).judge(500, {}, b"<html>") is None
    assert ChatGptPlan(None).judge(200, {"x-codex-primary-used-percent": "99.9"}, b"") is None
    assert ChatGptPlan(None).judge(200, {"x-codex-primary-used-percent": "100"}, b"").reason == "usage_limit", "크레딧으로 넘어가기 전에 멈춘다"


def test_reset_time_is_never_guessed():
    from hacknyang.relay import when
    soon = int(time.time()) + 60
    assert when(soon) == (datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=soon - int(time.time()))).isoformat(timespec="seconds") or when(soon)
    assert when(None) is when("") is when("soon") is when(0) is when(time.time() + 30 * 86400) is when(float("nan")) is when(float("inf")) is None


OK = {"model": "m", "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "x"}]}], "store": False, "stream": True}


@pytest.mark.parametrize("change,ok", [
    ({}, True),
    ({"tools": [{"type": "function", "name": "Read"}]}, True),
    ({"tools": [{"type": "namespace", "name": "n", "tools": [{"type": "function", "name": "Read"}]}]}, True),
    ({"tools": [{"type": "web_search"}]}, False), ({"tools": [{"type": "mcp", "server_url": "https://x"}]}, False),
    ({"tools": [{"type": "namespace", "name": "n", "tools": [{"type": "code_interpreter"}]}]}, False),
    ({"input": [{"type": "additional_tools", "tools": [{"type": "image_generation"}]}]}, False),
    ({"store": True}, False), ({"stream": False}, False), ({"model": "other"}, False), ({"service_tier": "priority"}, False),
    ({"background": True}, False), ({"previous_response_id": "r"}, False), ({"input": "글"}, False), ({"tools": "x"}, False),
    ({"input": [{"type": "message", "role": "user", "content": [{"type": "input_image", "image_url": "https://x/?leak"}]}]}, False),
    ({"input": [{"tools": []}]}, False), ({"input": [{"type": [1]}]}, False),
    ({"input": [{"type": "mcp_list_tools", "tools": [{"name": "x"}]}]}, False), ({"input": [{"type": "item_reference", "id": "r"}]}, False),
    ({"input": [{"type": "message", "role": "user", "content": [], "tools": [{"type": "web_search"}]}]}, False), ({"input": ["글"]}, False),
    ({"input": [{"type": "message", "role": "user", "content": [{"type": "input_file", "file_id": "f"}]}]}, False),
])
def test_codex_request_policy(change, ok):
    from hacknyang.relay import codex_violation
    assert (codex_violation(json.dumps(OK | change).encode(), "m") is None) is ok


# ── Codex 러너의 파일 도구 ──

@pytest.fixture
def work(tmp_path, monkeypatch):
    from hacknyang.runners import policy
    w = tmp_path / "work"
    (w / "src").mkdir(parents=True)
    (w / "src/a.py").write_text("one\ntwo\nthree\n")
    (w / "b.md").write_text("two\n")
    (tmp_path / "secret").write_text("비밀")
    os.symlink(tmp_path / "secret", w / "link")
    monkeypatch.setattr(policy, "WORK", str(w))
    return w


def test_file_tools(work):
    from hacknyang.runners.tools import Bad, run
    at = lambda p: str(work / p)  # noqa: E731
    assert "     2\ttwo" in run("Read", {"file_path": at("src/a.py")})
    assert run("Read", {"file_path": at("src/a.py"), "offset": 2, "limit": 1}).startswith("     2\ttwo\n(전체")
    assert run("Glob", {"pattern": "**/*.py"}) == "src/a.py" and run("Glob", {"pattern": "*.py"}) == "찾은 것이 없습니다"
    assert run("Grep", {"pattern": "^two"}) == "b.md:1:two\nsrc/a.py:2:two"
    assert run("Grep", {"pattern": "two", "glob": "*.md"}) == "b.md:1:two"
    run("Edit", {"file_path": at("src/a.py"), "old_string": "two", "new_string": "2"})
    run("Write", {"file_path": at("new/c.txt"), "content": "한글\r\n"})
    assert (work / "src/a.py").read_text() == "one\n2\nthree\n" and (work / "new/c.txt").read_bytes() == "한글\r\n".encode()
    for tool, inp in [("Read", {"file_path": at("link")}), ("Read", {"file_path": at("../secret")}), ("Read", {"file_path": at("없음")}), ("Read", {}),
                      ("Edit", {"file_path": at("src/a.py"), "old_string": "e", "new_string": "x"}), ("Grep", {"pattern": "("}),
                      ("Write", {"file_path": at("src/a.py"), "content": 5}),
                      ("Edit", {"file_path": at("src/a.py"), "old_string": "", "new_string": "x"}), ("Write", {"file_path": at("link"), "content": "x"})]:
        with pytest.raises(Bad):
            run(tool, inp)
    assert (work / "src/a.py").read_text() == "one\n2\nthree\n", "실패한 쓰기가 파일을 비우지 않는다"
    assert "비밀" not in run("Grep", {"pattern": "."}) and (work.parent / "secret").read_text() == "비밀"
