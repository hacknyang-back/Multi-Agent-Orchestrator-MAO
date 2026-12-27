"""중단·취소·프로세스 종료가 겹칠 때의 안정성. 모두 Fake 워커와 로컬 대역(유료 호출 0회).

여기 있는 시험은 실제로 재현한 결함에서 나왔다. 무엇이 어떻게 어긋났는지는 docs/VERIFICATION.md에 있다.
"""
import asyncio
import json
import os
import re
import socket
import sqlite3
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import aiosqlite
import httpx
import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from hacknyang import judge, sandbox, workflow
from hacknyang.adapters import RunnerAdapter
from hacknyang.config import ROOT, Config
from hacknyang.ledger import Conflict, now
from hacknyang.manager import Stop, parse_review
from hacknyang.relay import ClaudeApi, Relay
from hacknyang.workers import WORKERS
from test_audit import engine  # noqa: F401 (서버 없이 엔진만)
from test_web import chromium, link, needs_browser  # noqa: F401


def members(unit) -> list[str]:
    """이 스코프에 지금 살아 있는 프로세스."""
    group = subprocess.run(["systemctl", "--user", "show", "-p", "ControlGroup", "--value", unit], capture_output=True, text=True).stdout.strip()
    try:
        return Path(f"/sys/fs/cgroup{group}/cgroup.procs").read_text().split() if group else []
    except OSError:
        return []


# ── 샌드박스는 통째로 끝난다 ──

def test_cancel_ends_processes_that_outlive_the_outer_one(tmp_path, monkeypatch):
    """시작하는 도중에 바깥 프로세스만 죽으면 안쪽은 고아로 남아 계속 돌았고, 취소는 끝나지 않는 파이프를 기다렸다."""
    real = sandbox.argv

    def orphaning(*a, **kw):  # 바깥이 죽어도 남고 SIGTERM도 듣지 않는 자식. 표준 출력을 쥐고 있다
        args = real(*a, **kw)
        return args[:args.index("--") + 1] + ["sh", "-c", "(trap '' TERM; sleep 60) & exec sleep 60"]
    monkeypatch.setattr(sandbox, "argv", orphaning)

    async def run():
        w = RunnerAdapter("fake", f"hn-test-{os.getpid()}-orphan", work=tmp_path, session=tmp_path)
        await w.start({"step": "design"})
        await asyncio.sleep(0.4)
        unit = sandbox.scope(w.argv)
        assert len(members(unit)) >= 2
        t0 = time.monotonic()
        await asyncio.wait_for(w.cancel(), 10)
        return members(unit), time.monotonic() - t0
    left, took = asyncio.run(run())
    assert left == [] and took < 5


def test_cancel_ends_what_a_killed_outer_process_left(tmp_path, monkeypatch):
    """바깥 프로세스가 밖에서 먼저 죽으면(메모리 부족 등) 종료 코드가 이미 있어, 남은 안쪽을 정리하지 않고 지나갔다."""
    real = sandbox.argv

    def orphaning(*a, **kw):
        args = real(*a, **kw)
        return args[:args.index("--") + 1] + ["sh", "-c", "sleep 60 & exec sleep 60"]
    monkeypatch.setattr(sandbox, "argv", orphaning)

    async def run():
        w = RunnerAdapter("fake", f"hn-test-{os.getpid()}-outer", work=tmp_path, session=tmp_path)
        await w.start({"step": "design"})
        await asyncio.sleep(0.4)
        os.kill(w.proc.pid, 9)
        while w.proc.returncode is None:
            await asyncio.sleep(0.02)
        assert members(sandbox.scope(w.argv)), "안쪽이 남아 있다"
        await asyncio.wait_for(w.cancel(), 10)
        return members(sandbox.scope(w.argv))
    assert asyncio.run(run()) == []


def test_cancel_at_any_moment_of_the_startup(tmp_path):
    """실제 샌드박스가 뜨는 0.1초 사이의 어느 때 취소해도 곧바로 끝나고 아무것도 남지 않는다."""
    async def one(n):
        w = RunnerAdapter("fake", f"hn-test-{os.getpid()}-{n}", work=tmp_path, session=tmp_path)
        await w.start({"step": "implement"})  # 고아가 되면 오지 않을 승인을 끝없이 기다린다
        await asyncio.sleep(0.04 + 0.005 * (n % 12))
        await asyncio.wait_for(w.cancel(), 10)
        return members(sandbox.scope(w.argv))

    async def run():
        return [await one(n) for n in range(24)]
    assert [left for left in asyncio.run(run()) if left] == []


def test_leftovers_that_ignore_a_polite_stop_do_not_hold_up_the_server():
    """서버가 죽으며 남긴 샌드박스는 다음 시작 때 정리한다. SIGTERM을 듣지 않는 것 하나에 90초를 기다렸다."""
    inst = f"t{os.getpid()}"
    args = sandbox.argv(f"hn-{inst}-x-a1-test", ["true"], work=Path(__file__).parent)
    p = subprocess.Popen(args[:args.index("--") + 1] + ["sh", "-c", "trap '' TERM; while :; do sleep 1; done"])
    for _ in range(100):
        if len(members(sandbox.scope(args))) >= 2:
            break
        time.sleep(0.05)
    t0 = time.monotonic()
    assert sandbox.stop_leftovers(inst) == [sandbox.scope(args)]
    assert time.monotonic() - t0 < 5 and members(sandbox.scope(args)) == []
    p.wait(5)


# ── 멈춤과 취소가 겹칠 때 ──

@pytest.mark.parametrize("busy", [False, True], ids=["끊긴 뒤 정리 중", "스스로 끝나 정리 중"])
def test_stop_requests_do_not_cut_the_cleanup_short(engine, monkeypatch, busy):  # noqa: F811
    """워커를 정리하는 동안 온 멈춤이나 취소가 샌드박스 종료, 중계 닫기, 호출 정산을 끊었다."""
    m, closed = engine, []

    class Worker:
        unit, proc = "u", None

        def __init__(self, *a, **kw):
            pass

        async def start(self, spec):
            pass

        async def events(self):
            if not busy:
                await asyncio.sleep(60)
            yield {"type": "completed", "result": "끝"}

        async def cancel(self):
            await asyncio.sleep(0.2)
    monkeypatch.setattr("hacknyang.manager.RunnerAdapter", Worker)
    m._close_call = lambda *a: closed.append(a)

    async def run():
        spec = {"step": "design", "round": 0}
        job = m.jobs["t1"] = asyncio.create_task(m._run_worker(m.led.task("t1"), WORKERS["mock"], {}, spec, None, m.worktree("t1"), "c1"))
        await asyncio.sleep(0.05)
        await asyncio.gather(m._halt("t1"), *[later(m, n) for n in (1, 2, 3)])
        return job
    async def later(m, n):  # noqa: E306
        await asyncio.sleep(0.04 * n)
        await m._halt("t1")
    job = asyncio.run(run())
    assert len(closed) == 1 and job.cancelled(), "정리를 마친 뒤에 멈춘다"


@pytest.mark.parametrize("resumed", [False, True])
def test_cancel_waits_for_the_cleanup_of_parallel_reviews(engine, monkeypatch, resumed):  # noqa: F811
    """두 검토는 그래프가 따로 돌리는 태스크다. 멈추는 도중의 취소가 그 정리를 기다리지 않고 '취소됨'으로 답하고 다음 작업을 시작했다.
    그사이 재개까지 하면 앞 실행이 정리하는 동안 새 실행이 같은 작업 폴더에서 시작했다."""
    m, order, real = engine, [], sandbox.end
    m.cfg.fake_scenario = "review_hang"

    async def slow(proc, args):
        if "_review-" in sandbox.scope(args):
            await asyncio.sleep(0.8)
        await real(proc, args)
        order.append(sandbox.scope(args))
    monkeypatch.setattr(sandbox, "end", slow)

    async def run():
        async with aiosqlite.connect(m.cfg.checkpoints) as db:
            await (saver := AsyncSqliteSaver(db)).setup()
            m.graph, m.sandbox_error = workflow.build(m, saver), None
            t = m.start("demo", "x")
            while m.led.one("SELECT COUNT(*) FROM events WHERE task_id=? AND kind='started' AND step='code_review'", t)[0] == 0:
                for a in m.led.all("SELECT id FROM approvals WHERE state='pending' AND kind='tool'"):
                    if a["id"] in m.waiters:
                        m.decide(a["id"], True)
                await asyncio.sleep(0.02)
            pausing = asyncio.create_task(m.pause(t))
            await asyncio.sleep(0.2)
            if resumed:
                m.resume(t, False)
                await asyncio.sleep(0.1)
            await m.cancel(t)
            left = m.led.one("SELECT COUNT(*) FROM calls WHERE state='reserved'")[0]
            ended = any("code_review" in u for u in order)
            await pausing
            return ended, left
    assert asyncio.run(run()) == (True, 0), "(검토 샌드박스가 끝났나, 정산하지 않은 호출)"


def test_pause_then_cancel_settles_every_call(server):
    """멈추는 도중에 취소가 오면 호출이 '진행 중' 예약으로 남아 예산을 계속 붙잡았다."""
    for n in range(6):
        t = server.new_task()
        server.pending(t, "tool")
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(server.http.post, f"/tasks/{t}/pause")
            time.sleep(0.003 * n)
            b = pool.submit(server.http.post, f"/tasks/{t}/cancel")
            assert a.result().status_code in (200, 409) and b.result().status_code == 200
        ended = [e["data"]["source"] for e in server.events(t) if e["kind"] == "usage"]
        assert ended == ["mock", "interrupted"], f"설계는 정산되고 끊긴 구현은 미확인으로 남는다: {ended}"


# ── 끊긴 자리에서 다시 잇기 ──

@pytest.mark.parametrize("after", ["design", "implement", "test", "judge"])
def test_a_break_between_a_result_and_its_checkpoint_can_be_resumed(engine, after):  # noqa: F811
    """단계의 결과는 저장했지만 다음 체크포인트를 쓰기 전에 끊기면(강제 종료, 디스크 가득), 그래프가 끝난 것으로 잘못 읽어
    재개할 때마다 graph_state_invalid로 멈췄다. 되살릴 방법이 없었다."""
    m = engine

    async def run():
        async with aiosqlite.connect(m.cfg.checkpoints) as db:
            await (saver := AsyncSqliteSaver(db)).setup()
            m.graph, m.sandbox_error = workflow.build(m, saver), None
            real = saver.aput

            async def broken(config, checkpoint, metadata, versions):
                if m.led.one("SELECT 1 FROM step_runs WHERE step=? AND status='done'", after):
                    raise OSError("디스크 가득")
                return await real(config, checkpoint, metadata, versions)
            saver.aput = broken

            async def ended():
                while t in m.jobs:
                    for a in m.led.all("SELECT id FROM approvals WHERE state='pending' AND kind='tool'"):
                        if a["id"] in m.waiters:
                            m.decide(a["id"], True)
                    await asyncio.sleep(0.02)
                return m.led.task(t)
            t = m.start("demo", "x")
            assert (await ended())["reason"] == "internal_error"
            saver.aput = real
            m.resume(t, False)
            state = (await ended())["state"]
            ap = m.led.one("SELECT id, kind FROM approvals WHERE task_id=? AND state='pending'", t)
            runs = m.led.one("SELECT COUNT(*) FROM events WHERE task_id=? AND kind='step_started' AND step=?", t, after)[0]
            if ap:
                await m.cancel(t)
            return state, ap and ap["kind"], runs
    assert asyncio.run(asyncio.wait_for(run(), 60)) == ("waiting_approval", "final", 1), "끝난 단계는 다시 하지 않는다"


def test_the_mock_worker_answers_again_when_its_answer_was_lost(tmp_path):
    """답을 마친 직후 서버가 죽으면, 이어간 모의 워커가 할 일이 없다며 답 없이 끝나 runner_exit를 되풀이했다."""
    async def run():
        spec, seen = {"step": "design", "round": 0, "prompt": "x"}, []
        for sid in (None, "same"):
            w = RunnerAdapter("fake", f"hn-test-{os.getpid()}-again", work=tmp_path, session=tmp_path)
            await (w.resume(spec, seen[0][0]["session_id"]) if sid else w.start(spec))
            seen.append([e async for e in w.events()])
            await w.cancel()
        return seen
    first, second = asyncio.run(run())
    assert [e["type"] for e in second][-2:] == ["usage", "completed"] and second[-1]["result"] == first[-1]["result"]
    assert not [e for e in second if e["type"] == "tool_request"], "끝낸 동작은 되풀이하지 않는다"


# ── 사람을 기다리는 동안 ──

@pytest.mark.server(HN_STEP_TIMEOUT="5")
def test_waiting_for_a_person_does_not_use_up_the_step_time(server):
    """단계 제한 시간은 워커가 일한 시간이다. 사람이 답하는 데 걸린 시간 때문에 작업이 멈췄다."""
    t = server.new_task()
    a = server.pending(t, "tool")
    time.sleep(6)
    v = server.get(f"/tasks/{t}")
    assert (v["state"], v["reason"]) == ("waiting_approval", "tool_approval"), v["last_error"]
    server.post(f"/approvals/{a['id']}/deny", reason="선택 파일 제외")
    assert server.pending(t, "tool")["subject"] == "src/textkit/slugify.py"


def test_a_worker_that_dies_while_waiting_is_noticed(server):
    """메모리 부족 등으로 워커가 죽었는데도 화면은 계속 승인을 물었고, 승인하면 실행되지 않은 쓰기가 '승인됨'으로 남았다."""
    t = server.new_task()
    a = server.pending(t, "tool")
    unit = next(e["data"]["unit"] for e in reversed(server.events(t)) if e["kind"] == "started")
    subprocess.run(["systemctl", "--user", "kill", "-s", "KILL", f"{unit}-*.scope"], check=True)
    v = server.wait(t, "stopped", timeout=10)
    assert v["reason"] == "runner_exit" and v["pending_approvals"] == []
    assert server.http.post(f"/approvals/{a['id']}/approve").status_code == 410
    server.post(f"/tasks/{t}/resume")
    assert server.pending(t, "tool")["subject"] == "NOTES.md", "이어가면 같은 쓰기를 다시 묻는다"


def test_continuation_does_not_claim_a_write_that_never_happened(engine):  # noqa: F811
    """승인 직후 끊기면 쓰기는 실행되지 않는다. 이어받은 워커에게 '실행됨'이라고 알려 변경이 빠질 수 있었다."""
    m = engine

    def say(kind, **data):
        m.led.event("t1", "agent", kind, data, "implement")
        time.sleep(0.003)

    def approve(n, path):
        with m.led.tx() as db:
            db.execute("INSERT INTO approvals(id,task_id,attempt,kind,step,round,subject,input_hash,summary,state,created_at,decided_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (f"r{n}", "t1", 1, "tool", "implement", 0, path, "h", "{}", "approved", now(), now()))
        time.sleep(0.003)
    (m.worktree("t1") / "a.py").write_text("x = 1\n")
    say("tool_request", tool="Write", tool_use_id="u1", path="a.py")
    approve(1, "a.py")
    say("tool_result", tool_use_id="u1", ok=True)
    say("tool_request", tool="Write", tool_use_id="u2", path="b.py")
    approve(2, "b.py")
    say("tool_result", tool_use_id="u2", ok=False, detail="디스크 없음")
    # Codex는 도구를 한꺼번에 부를 수 있다. 앞 쓰기의 결과가 뒤 쓰기의 승인보다 늦게 온다
    say("tool_request", tool="Write", tool_use_id="u3", path="c.py")
    say("tool_request", tool="Edit", tool_use_id="u4", path="a.py")
    approve(3, "c.py")
    approve(4, "a.py")
    say("tool_result", tool_use_id="u3", ok=True)  # u4의 결과를 받기 전에 끊겼다
    # 같은 파일을 한꺼번에 두 번. 어느 승인이 어느 쓰기인지 알 수 없으면 실행됐다고 하지 않는다
    say("tool_request", tool="Edit", tool_use_id="u5", path="d.py")
    say("tool_request", tool="Edit", tool_use_id="u6", path="d.py")
    approve(5, "d.py")
    say("tool_result", tool_use_id="u5", ok=False, detail="바꿀 글을 찾지 못함")
    say("tool_result", tool_use_id="u6", ok=True)
    first, failed, late, lost, unclear = [x for x in m._continuation(m.led.task("t1"), "implement", 0).splitlines() if x.startswith("- ")]
    for path, line in (("a.py", first), ("c.py", late)):
        assert path in line and "승인되어 실행됨" in line
    for path, line in (("b.py", failed), ("a.py", lost), ("d.py", unclear)):
        assert path in line and "실행됨" not in line and "다시 요청" in line


# ── 취소의 결과는 저장소와 맞아야 한다 ──

def approved_then_killed(server, point) -> str:
    """최종 승인을 받아 확정하는 도중에 서버가 죽고, 다시 켠 상태."""
    t = server.new_task()
    f = server.to_final(t)
    server.stop()
    server.start(HN_CRASH_AT=point)
    try:
        server.http.post(f"/approvals/{f['id']}/approve")
    except httpx.TransportError:
        pass  # 응답 전에 죽을 수 있다
    server.proc.wait(20)
    server.start()
    return t


@pytest.mark.parametrize("point", ["after_commit_ref", "after_tag_ref"])
def test_a_committed_result_cannot_be_cancelled(server, point):
    """커밋을 만든 직후 서버가 죽은 작업을 취소하면, 저장소에는 확정 커밋이 있는데 화면은 '취소됨'이었다."""
    t = approved_then_killed(server, point)
    r = server.http.post(f"/tasks/{t}/cancel")
    assert r.status_code == 409 and "이미 확정한 커밋" in r.json()["detail"]["message"], r.text
    assert server.get(f"/tasks/{t}")["state"] == "stopped"
    server.post(f"/tasks/{t}/resume")
    server.wait(t, "succeeded")
    assert [len(x) for x in server.refs(t)] == [1, 1]


def test_a_commit_intent_that_never_reached_the_repo_can_be_cancelled(server):
    t = approved_then_killed(server, "before_commit_ref")
    server.post(f"/tasks/{t}/cancel")
    assert server.get(f"/tasks/{t}")["state"] == "cancelled" and server.refs(t) == ([], [])


def test_cancel_after_the_project_left_the_list(server):
    """프로젝트를 목록에서 지운 뒤 취소하면 '대상을 찾을 수 없음'(404)이라고 답했지만 실제로는 취소되어 있었다."""
    t = server.new_task()
    server.pending(t, "tool")
    f = Path(server.env["HN_TARGETS"])
    f.write_text(f.read_text().replace("[demo]", "[other]"))
    assert server.post(f"/tasks/{t}/cancel")["state"] == "cancelled"
    left = next(e for e in server.events(t) if e["kind"] == "cleanup_failed")
    assert str(server.data / "worktrees" / t) in left["data"]["error"], "남은 폴더가 어디인지 알려 준다"


def test_a_committed_result_is_not_called_cancelled_when_the_repo_cannot_be_checked(engine):  # noqa: F811
    m = engine
    with m.led.tx() as db:
        db.execute("UPDATE tasks SET state='stopped' WHERE id='t1'")
        db.execute("INSERT INTO side_effects(task_id,key,status,intent,result) VALUES('t1','commit','done','{}','abc')")
    m.cfg.targets_file.write_text(m.cfg.targets_file.read_text().replace("[demo]", "[other]"))
    with pytest.raises(Conflict, match="targets.toml"):
        asyncio.run(m.cancel("t1"))
    assert m.led.task("t1")["state"] == "stopped"


# ── 판정, 재검증, 이력 ──

def test_a_pass_that_reports_a_serious_problem_goes_to_a_person():
    """'통과'라고 하면서 심각한 지적을 낸 검토를 '두 검토를 통과했습니다'로 올렸다."""
    f = {"severity": "high", "path": "a.py", "line": 1, "note": "데이터가 지워진다", "located": True, "test": None}
    ok = {"verdict": "pass", "findings": []}

    def decide(severity):
        reviews = {"code_review": {"verdict": "pass", "findings": [{**f, "severity": severity}]}, "req_review": ok}
        return judge.decide({"passed": True}, {"passed": True}, reviews, judge.merge(reviews), judge.DEFAULTS, 0, False)
    assert decide("high")["route"] == "ask" and decide("high")["unresolved"]
    assert decide("medium")["route"] == "approve"


@pytest.mark.parametrize("given,want", [("critical", "high"), ("High", "high"), ("BLOCKER", "high"), ("high ", "high"), ("Medium", "medium"), ("nit", "low"), (None, "low"),
                                        ("urgent", "high"), ("긴급", "high"), ("높음", "high"), ("p1", "high"), ("사소함", "low"), ([1], "high")])
def test_severity_words_outside_the_format_are_not_played_down(tmp_path, given, want):
    """정해 준 말(high·medium·low)이 아닌 'critical'이나 'High'를 low로 바꾸어, 심각한 지적이 사소한 지적이 되었다.
    처음 보는 말('urgent')이나 읽을 수 없는 값도 마찬가지다. 모르면 가볍게 넘기지 않고 높음으로 보아 사람에게 간다. 아예 적지 않은 것만 검토의 결론을 따른다."""
    r = parse_review(json.dumps({"verdict": "pass", "findings": [{"severity": given, "path": "a.py", "note": "n"}]}), tmp_path)
    assert r["findings"][0]["severity"] == want


def test_a_finding_without_severity_follows_the_verdict(tmp_path):
    r = parse_review(json.dumps({"verdict": "changes", "findings": [{"path": "a.py", "note": "n"}]}), tmp_path)
    assert r["findings"][0]["severity"] == "high"


def test_verify_keeps_the_worker_unless_told_otherwise(engine):  # noqa: F811
    """화면의 '다시 검증'은 구독 워커가 만든 작업도 모의 검토로 돌렸다. 유료 API는 사람이 확인해야만 쓴다."""
    m, used = engine, []
    m.require = lambda w, live: used.append((w.key, live)) or (_ for _ in ()).throw(Stop("여기까지"))
    for worker in ("claude", "codex", "claude-api", "mock"):
        with m.led.tx() as db:
            db.execute("UPDATE tasks SET state='succeeded', worker=? WHERE id='t1'", (worker,))
        m.sandbox_error = None
        with pytest.raises(Stop):
            m.verify("t1")
    with pytest.raises(Stop):
        m.verify("t1", worker="codex")
    assert used == [("claude", False), ("codex", False), ("claude-api", False), ("mock", False), ("codex", False)]


def test_long_history_is_given_whole(server):
    """이벤트가 500건을 넘으면 말없이 잘라 주었다."""
    if os.environ.get("HN_TEST_PG") == "1":
        pytest.skip("SQLite 원장 파일에 직접 이력을 넣는 시험")
    t = server.new_task()
    server.pending(t, "tool")
    server.stop()
    db = sqlite3.connect(server.data / "hacknyang.db")
    n = db.execute("SELECT MAX(seq) FROM events WHERE task_id=?", (t,)).fetchone()[0]
    db.executemany("INSERT INTO events VALUES(?,?,1,'2026-12-22T00:00:00.000+00:00','agent','message','design','{\"text\":\"x\"}')", [(t, n + i) for i in range(1, 1200)])
    db.commit()
    db.close()
    server.start()
    assert [e["seq"] for e in server.events(t)] == list(range(1, server.get(f"/tasks/{t}")["last_seq"] + 1))


# ── 비밀 파일 ──

@pytest.mark.parametrize("name", ["token", "instance_id"])
def test_an_empty_secret_file_is_made_again(tmp_path, name):
    """만드는 도중 전원이 나가면 빈 파일이 남고, 그 뒤로는 빈 토큰을 그대로 썼다."""
    (tmp_path / name).touch(mode=0o600)
    first = getattr(Config(data=tmp_path), {"token": "token", "instance_id": "instance"}[name])
    assert len(first) >= 8 and getattr(Config(data=tmp_path), {"token": "token", "instance_id": "instance"}[name]) == first
    assert (tmp_path / name).stat().st_mode & 0o777 == 0o600 and [p.name for p in tmp_path.iterdir() if p.is_file()] == [name], "임시 파일을 남기지 않는다"


def test_secret_files_made_at_the_same_time_agree(tmp_path):
    with ThreadPoolExecutor(8) as pool:
        assert len(set(pool.map(lambda _: Config(data=tmp_path).token, range(32)))) == 1


# ── 중계 ──

def upstream(chunks, then_close=False):
    """SSE 앞부분만 보내고 (then_close면) 끊는 공급자."""
    srv = socket.create_server(("127.0.0.1", 0))

    def serve():
        c, _ = srv.accept()
        c.recv(65536)
        c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
        try:
            for _ in range(chunks):
                c.sendall(b"5\r\nhello\r\n")
                time.sleep(0.05)
            c.close()
        except OSError:
            pass
    threading.Thread(target=serve, daemon=True).start()
    return f"http://127.0.0.1:{srv.getsockname()[1]}"


def ask_relay(relay):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(str(relay.path))
    body = b'{"model":"m","messages":[]}'
    s.sendall(b"POST /v1/messages HTTP/1.1\r\nHost: r\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
    return s


@pytest.fixture
def relay(tmp_path):
    made = []

    def start(url):
        made.append(Relay(tmp_path / "r.sock", ClaudeApi("k"), upstream=url, model="m"))
        made[-1].start()
        return made[-1]
    yield start
    for r in made:
        r.stop()


def test_a_cut_answer_stays_cut(relay):
    """공급자 연결이 답 도중에 끊기면 본문 뒤에 두 번째 HTTP 응답(502)을 이어 붙였다."""
    s, got = ask_relay(relay(upstream(2))), b""
    while d := s.recv(65536):
        got += d
    assert got.count(b"HTTP/1.1") == 1 and not got.endswith(b"0\r\n\r\n"), "끝맺음 없이 끊어 잘렸음을 알린다"


def test_a_worker_that_leaves_early_is_not_an_error(relay, capfd):
    """멈추거나 취소할 때마다 서버 기록에 예외 추적이 쌓였다."""
    s = ask_relay(relay(upstream(20)))
    s.recv(100)
    s.close()
    time.sleep(1.2)
    assert "Traceback" not in capfd.readouterr().err


# ── 화면의 말 ──

def test_every_code_the_engine_uses_has_words_on_the_screen():
    """까닭이 빠진 코드는 화면에 '작업이 멈췄습니다'로만 보이거나, 영어 코드가 그대로 보였다."""
    src = {f.name: f.read_text() for f in [*(ROOT / "hacknyang").glob("*.py"), *(ROOT / "hacknyang/runners").glob("*.py")]}
    app = (ROOT / "hacknyang/web/app.js").read_text()

    def table(name):
        return set(re.findall(r"(\w+): \"", app[app.index(f"const {name} = {{"):].split("\n};")[0]))
    engine_side = "\n".join(src[f] for f in ("manager.py", "workflow.py", "relay.py", "chatgpt.py"))
    reasons = set(re.findall(r'(?:Stop|AgentFailed|Trouble)\("([a-z_]+)"', engine_side)) - {"path"}
    reasons |= set(re.findall(r'"kind": "([a-z_]+)", "error"', src["adapters.py"])) | set(re.findall(r'emit\("failed", kind="([a-z_]+)"', "\n".join(src.values())))
    reasons |= set(re.findall(r'"([a-z]+_[a-z]+)"', src["codex_runner.py"].split("def why_failed")[1].split("return")[0]))
    assert len(reasons) > 25 and reasons - table("REASON") == set()
    kinds = set(re.findall(r'\.?_?event\([^\n]*?"(?:engine|agent)",\s*"([a-z_]+)"', "\n".join(src.values())))
    assert len(kinds) > 25 and kinds - table("KIND") == set()


@needs_browser
def test_home_has_a_heading_and_stays_put_while_nothing_changes(server, chromium):  # noqa: F811
    """첫 화면에 제목(h1)이 없어 화면 낭독기로 건너뛸 곳이 없었다. 5초마다 물어도 달라진 것이 없으면 그대로 두는지도 함께 본다."""
    t = server.new_task()
    server.pending(t, "tool")
    p = chromium.page(link(server))
    p.see("결정할 일이 1건 있습니다")
    assert p.js("[...document.querySelectorAll('h1')].map((h) => h.textContent)") == ["결정할 일이 1건 있습니다"]
    p.js("window.kept = document.querySelector('main h1'); window.asked = 0; window.real = window.fetch; window.fetch = (...a) => { window.asked += a[0] === '/board'; return window.real(...a); }; 0")
    p.until("window.asked >= 2")
    time.sleep(0.3)
    assert p.js("window.kept.isConnected"), "같은 내용이면 그대로 둔다"
    server.post(f"/tasks/{t}/cancel")
    p.see("진행 중인 작업이 없습니다")


@needs_browser
def test_a_voided_request_is_explained_in_words(server, chromium):  # noqa: F811
    t = server.new_task()
    server.pending(t, "tool")
    server.post(f"/tasks/{t}/pause")
    p = chromium.page(link(server, t))
    p.see("요청 무효")
    assert "paused" not in p.text() and "작업을 멈춰 무효" in p.text()


def test_a_finished_task_leaves_no_run_folder(server):
    """작업마다 빈 실행 폴더(data/run/<작업>)가 하나씩 남아 오래 쓰면 쌓였다."""
    done = server.new_task()
    server.post(f"/approvals/{server.to_final(done)['id']}/approve")
    server.wait(done, "succeeded")
    gone = server.new_task()
    server.to_final(gone)
    server.post(f"/tasks/{gone}/cancel")
    end = time.time() + 5
    while (left := os.listdir(server.data / "run")) and time.time() < end:
        time.sleep(0.05)
    assert left == []


# ── 기록을 쓸 수 없을 때 ──

def test_a_full_disk_does_not_leave_a_task_running_forever(engine):  # noqa: F811
    """디스크가 차면 '멈췄다'는 기록도 쓰지 못한다. 서버를 다시 켤 때까지 '실행 중'으로 남고 호출도 정산되지 않았다(v0.4.0까지)."""
    m = engine
    with m.led.tx() as db:
        db.execute("UPDATE tasks SET state='running' WHERE id='t1'")
        db.execute("INSERT INTO attempts(task_id,n,owner,started_at) VALUES('t1',9,'x',?)", (now(),))
        db.execute("INSERT INTO calls(id,task_id,target,step,round,attempt,mode,reserved,state,started_at,worker) VALUES('c1','t1','demo','design',0,1,'mock',0,'reserved',?,'mock')", (now(),))
    m.jobs["t1"] = object()  # 도는 동안에는 건드리지 않는다
    assert m.mend() == [] and m.led.task("t1")["state"] == "running" and m.led.one("SELECT state FROM calls WHERE id='c1'")["state"] == "reserved"
    del m.jobs["t1"]
    assert m.mend() == ["t1"]
    t = m.led.task("t1")
    assert (t["state"], t["reason"]) == ("stopped", "record_failed") and m.led.one("SELECT state FROM calls WHERE id='c1'")["state"] != "reserved"
    assert m.led.one("SELECT 1 FROM attempts WHERE task_id='t1' AND ended_at IS NULL") is None
    before = m.led.one("SELECT COUNT(*) FROM events")[0]
    assert m.mend() == [] and m.led.one("SELECT COUNT(*) FROM events")[0] == before, "고칠 것이 없으면 아무것도 쓰지 않는다"


def test_mending_leaves_a_waiting_final_approval_alone(engine):  # noqa: F811
    m = engine
    with m.led.tx() as db:
        db.execute("UPDATE tasks SET state='waiting_approval' WHERE id='t1'")
        db.execute("INSERT INTO approvals(id,task_id,attempt,kind,step,subject,input_hash,summary,state,created_at) VALUES('a9','t1',1,'final','final','x','x','{}','pending',?)", (now(),))
    assert m.mend() == [] and m.led.task("t1")["state"] == "waiting_approval"


def test_the_ledger_works_again_after_the_disk_was_full(tmp_path):
    """진짜 SQLITE_FULL. 실패한 거래가 열린 채 남아 그 뒤의 모든 기록을 막지 않는다."""
    from hacknyang.ledger import Ledger
    led = Ledger(tmp_path / "l.db")
    pages = led.db.execute("PRAGMA page_count").fetchone()[0]
    with led.tx() as db:
        db.execute("CREATE TABLE t(x)")
    led.db.execute(f"PRAGMA max_page_count={pages + 5}")
    with pytest.raises(sqlite3.OperationalError, match="full"):
        with led.tx() as db:
            for _ in range(200):
                db.execute("INSERT INTO t VALUES(?)", ("가" * 3000,))
    led.db.execute(f"PRAGMA max_page_count={pages + 5000}")
    with pytest.raises(ValueError):  # 쓰다가 다른 오류로 끊긴 거래도 남기지 않는다
        with led.tx() as db:
            db.execute("INSERT INTO t VALUES('끊김')")
            raise ValueError
    with led.tx() as db:
        db.execute("INSERT INTO t VALUES('다음')")
    assert [r[0] for r in led.all("SELECT x FROM t")] == ["다음"]
