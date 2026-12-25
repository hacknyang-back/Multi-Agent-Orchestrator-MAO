"""API 경계: 인증, 루프백 바인딩, 입력 제한, 실기 차단, WebSocket 재생."""
import json
import subprocess

import httpx
import pytest
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from conftest import TASK


def ws_events(server, task, after_seq, stop_at=None, headers=None):
    """WebSocket으로 after_seq 이후 이벤트를 stop_at 건(또는 스트림 종료)까지 받는다."""
    headers = dict(server.http.headers) if headers is None else headers
    got = []
    with connect(f"ws://127.0.0.1:{server.port}/tasks/{task}/events?after_seq={after_seq}",
                 additional_headers={k: v for k, v in headers.items() if k.lower() == "authorization"}) as ws:
        try:
            while stop_at is None or len(got) < stop_at:
                got.append(json.loads(ws.recv(timeout=20)))
        except Exception:
            pass  # 서버가 종료 상태에서 스트림을 닫음
    return got


def test_oversized_bodies_are_refused_before_login(server):
    """본문은 로그인 확인보다 먼저 메모리에 올라간다. 크기를 먼저 본다."""
    url = f"http://127.0.0.1:{server.port}/tasks"
    assert httpx.post(url, content=b"x" * 4_000_001).status_code == 413
    assert httpx.post(url, content=iter([b"x"])).status_code == 413, "길이를 밝히지 않은 요청"
    assert httpx.post(url, content=b"x" * 1000).status_code in (401, 422)


def test_http_requires_token(server):
    url = f"http://127.0.0.1:{server.port}"
    assert httpx.get(f"{url}/tasks/x").status_code == 401
    assert httpx.get(f"{url}/tasks/x", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert httpx.post(f"{url}/tasks", json={"target": "demo", "task": "x"}).status_code == 401
    assert httpx.get(f"{url}/tasks/x?token=" + server.http.headers["authorization"][7:]).status_code == 401, \
        "토큰은 헤더로만 받는다"
    assert server.http.get("/tasks/x").status_code == 404, "인증 실패와 없는 작업은 구분된다"
    assert httpx.get(f"{url}/docs").status_code == 404 and httpx.get(f"{url}/openapi.json").status_code == 404


def test_websocket_requires_token(server):
    task = server.new_task()
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        with pytest.raises(InvalidStatus) as e:
            ws_events(server, task, 0, headers=headers)
        assert e.value.response.status_code == 403


def test_binds_loopback_only(server):
    out = subprocess.run(["ss", "-ltnH", f"sport = :{server.port}"], capture_output=True, text=True).stdout
    addrs = {line.split()[3] for line in out.splitlines()}
    assert addrs == {f"127.0.0.1:{server.port}"}, addrs
    mode = (server.data / "token").stat().st_mode & 0o777
    assert mode == 0o600 and (server.data.stat().st_mode & 0o777) == 0o700


def test_request_cannot_choose_paths_commands_or_models(server):
    for extra in ({"repo": "/etc"}, {"test_cmd": ["id"]}, {"model": "x"}, {"mounts": ["/"]}):
        r = server.http.post("/tasks", json={"target": "demo", "task": TASK, **extra})
        assert r.status_code == 422, extra
    assert server.http.post("/tasks", json={"target": "../../etc", "task": TASK}).status_code == 404
    for blank in ("", " ", "\n\t "):  # 빈칸뿐인 요청은 커밋 제목을 지을 수 없어 마지막 단계에서야 멈췄다
        assert server.http.post("/tasks", json={"target": "demo", "task": blank}).status_code == 422, repr(blank)


def test_live_request_is_refused_not_downgraded(server):
    """HN_LIVE=0 서버에 --live 요청: 모의 실행으로 바꾸지 않고 거절하며 작업도 만들지 않는다."""
    r = server.http.post("/tasks", json={"target": "demo", "task": TASK, "live": True})
    assert r.status_code == 412 and r.json()["detail"]["code"] == "live_not_ready"
    assert not list((server.data / "worktrees").iterdir())


@pytest.mark.server(HN_LIVE="1", HN_KEY_FILE="/nonexistent/key")
def test_live_needs_key_file_even_with_hn_live(server):
    r = server.http.post("/tasks", json={"target": "demo", "task": TASK, "live": True})
    assert r.status_code == 412 and "키 파일" in r.json()["detail"]["message"]


def test_websocket_replay_has_no_gaps_or_duplicates(server):
    """연결을 끊었다 붙여도 after_seq로 재구성한 seq에 누락·중복이 없다."""
    task = server.new_task()
    server.pending(task, "tool")
    first = ws_events(server, task, 0, stop_at=3)           # 과거 재생 중 일부만 받고 끊음
    assert [e["seq"] for e in first] == [1, 2, 3]
    final = server.to_final(task)                             # 끊긴 사이에 이벤트가 쌓인다
    second = ws_events(server, task, first[-1]["seq"], stop_at=4)
    server.post(f"/approvals/{final['id']}/approve")
    third = ws_events(server, task, second[-1]["seq"])       # 실시간 구독 → 종료 상태에서 서버가 닫음
    seqs = [e["seq"] for e in first + second + third]
    ledger = server.events(task)
    assert seqs == list(range(1, len(seqs) + 1)), "누락·중복 0건"
    assert first + second + third == ledger, "WebSocket과 원장이 같은 실행을 보여 준다"
    assert ledger[-1]["data"]["to"] == "succeeded"
    assert ws_events(server, task, 10_000) == [], "끝난 작업의 미래 seq 구독은 바로 닫힌다"


def test_hnctl_speaks_korean_through_public_api(server):
    env = {**server.env}

    def hnctl(*args):
        return subprocess.run([".venv/bin/hnctl", *args], capture_output=True, text=True, env=env, cwd=server.env.get("PWD"))

    out = hnctl("start", "--target", "demo", "--task", TASK).stdout
    task = out.split("작업 ID     : ")[1].split()[0]
    a = server.pending(task, "tool")
    status = hnctl("status", task).stdout
    assert "대기 이유   : 도구 승인 — NOTES.md" in status and f"hnctl approve|deny {a['id']}" in status
    assert "NOTES.md" in hnctl("approvals", task).stdout
    assert "거부 처리됨" in hnctl("deny", a["id"], "--reason", "선택 파일 제외").stdout
    r = hnctl("approve", a["id"])
    assert r.returncode == 1 and "invalid_transition" in r.stderr
    r = hnctl("start", "--target", "demo", "--task", TASK, "--live")
    assert r.returncode == 1 and "live_not_ready" in r.stderr and "HN_LIVE=1" in r.stderr
    assert "user_pause" in hnctl("pause", task).stdout
    assert "hnctl resume" in hnctl("status", task).stdout
    watch = hnctl("watch", task, "--after-seq", "0").stdout if hnctl("cancel", task).returncode == 0 else ""
    assert "cancelled" in watch and "(스트림 종료" in watch
