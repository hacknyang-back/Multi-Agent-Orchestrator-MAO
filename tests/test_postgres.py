"""SQLite → PostgreSQL 이관, 이어가기, 실패 뒤 복귀. 임시 PostgreSQL을 실제로 띄운다. 워커는 모두 Fake."""
import json
import os
import sqlite3
import uuid

import pytest

from conftest import TASK, Server, db_tool, dsn_file
from hacknyang.db import _digest, compare
from hacknyang.ledger import Ledger
from test_recovery import count, finish
from test_web import SEQS, chromium, link, needs_browser  # noqa: F401 — chromium은 픽스처

psycopg = pytest.importorskip("psycopg", reason="PostgreSQL 패키지가 없어 건너뜀(미검증): ./bootstrap.sh --extra postgres")

pytestmark = pytest.mark.skipif(os.environ.get("HN_TEST_PG") == "1", reason="이관 시험은 SQLite에서 시작한다")


@pytest.fixture
def dsn(pg):
    return pg.database(f"t{uuid.uuid4().hex}")


def contents(path):
    with sqlite3.connect(path) as db:
        return list(db.iterdump())


def originals(server):
    return contents(server.data / "hacknyang.db"), contents(server.data / "checkpoints.db")


def schemas(dsn):
    with psycopg.connect(dsn) as c:
        return [r[0] for r in c.execute("SELECT nspname FROM pg_namespace WHERE nspname ~ '^hacknyang'")]


def migrate(server, dsn, **env):
    server.stop()
    return db_tool(server, "to-postgres", "--dsn-file", dsn_file(server, dsn), **env)


def to_second_tool(server):
    """첫 요청을 거부하고 두 번째 쓰기 승인을 기다리는(구현 도중인) 작업."""
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/deny", reason="선택 파일 제외")
    a = server.pending(task, "tool")
    assert a["subject"] == "src/textkit/slugify.py"
    return task


def assert_done_once(server, task):
    t = server.wait(task, "succeeded")
    ev = server.events(task)
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1)), "seq 누락·중복 없음"
    assert [len(x) for x in server.refs(task)] == [1, 1], "커밋 1, 태그 1"
    for role in ("design", "code_review", "req_review"):
        assert count(ev, role, "step_started") == 1, f"끝난 {role}을 다시 부르지 않는다"
    return t


@pytest.mark.server(scenario="rework")
def test_waiting_interrupted_and_reworked_tasks_continue_on_postgres(server, dsn):
    reworked = server.new_task()                       # 재작업 1회를 거쳐 최종 승인 대기
    server.post(f"/approvals/{server.pending(reworked, 'tool')['id']}/approve")
    final = None
    while final is None:
        a = server.pending(reworked)
        if a["kind"] == "final":
            final = a
        else:
            server.post(f"/approvals/{a['id']}/approve")
    server.stop()
    server.start(HN_FAKE_SCENARIO="demo")
    done = server.new_task()
    server.to_final(done)
    finish(server, done)
    waiting = server.new_task()
    ask = server.to_final(waiting)
    middle = to_second_tool(server)
    before = {t: server.events(t) for t in (reworked, done, waiting, middle)}

    r = migrate(server, dsn)
    assert r.returncode == 0, r.stderr
    frozen = originals(server)
    report = json.loads(next(server.data.glob("backup-*/report.json")).read_text())
    assert all(x["same"] for x in report) and {x["item"]: x["sqlite"] for x in report}["tasks: 행 수"] == 4
    assert "PostgreSQL" in db_tool(server, "status").stdout

    server.start(HN_FAKE_SCENARIO="demo")
    for t in (reworked, done, waiting):
        assert server.events(t) == before[t], "기다리던 작업의 기록은 그대로다"
    assert server.events(middle)[:len(before[middle])] == before[middle]
    assert server.get(f"/tasks/{middle}")["reason"] == "server_restart"
    server.post(f"/approvals/{ask['id']}/approve")     # 이관 전의 승인 요청에 이관 뒤 답한다
    assert_done_once(server, waiting)
    server.post(f"/approvals/{final['id']}/approve")
    server.wait(reworked, "succeeded")
    assert [len(x) for x in server.refs(reworked)] == [1, 1]
    assert {e["data"]["round"] for e in server.events(reworked) if e["kind"] == "test_result"} == {0, 1}
    server.post(f"/tasks/{middle}/resume")             # 구현 도중이던 작업은 같은 세션으로 이어간다
    server.post(f"/approvals/{server.pending(middle, 'tool')['id']}/approve")
    server.post(f"/approvals/{server.pending(middle, 'final')['id']}/approve")
    assert_done_once(server, middle)
    sessions = {e["data"]["session_id"] for e in server.events(middle) if e["kind"] == "started" and e["step"] == "implement"}
    assert len(sessions) == 1
    assert originals(server) == frozen, "전환 뒤에는 SQLite 원본에 쓰지 않는다"


@pytest.mark.parametrize("fault", ["killed_mid_copy", "killed_before_switch", "unstorable_row", "incompatible_checkpoint", "pg_down"])
def test_failed_migration_returns_to_the_original(server, dsn, fault):
    task = server.new_task()
    ask = server.to_final(task)
    server.stop()
    if fault == "unstorable_row":  # 복사 도중 PostgreSQL이 실제로 거부하는 값(NUL)
        with sqlite3.connect(server.data / "hacknyang.db") as db:
            db.execute("UPDATE tasks SET last_error='a' || char(0) || 'b'")
    if fault == "incompatible_checkpoint":  # SQLite에서는 쓰는 데 문제가 없지만 jsonb에는 넣을 수 없는 체크포인트
        with sqlite3.connect(server.data / "checkpoints.db") as db:
            for rowid, meta in db.execute("SELECT rowid, metadata FROM checkpoints").fetchall():
                db.execute("UPDATE checkpoints SET metadata=? WHERE rowid=?",
                           (json.dumps({**json.loads(meta), "note": "\0"}).encode(), rowid))
    before = originals(server)
    env = {"killed_mid_copy": {"HN_CRASH_AT": "db_mid_copy"}, "killed_before_switch": {"HN_CRASH_AT": "db_before_switch"}}
    target = "host=/nonexistent dbname=x" if fault == "pg_down" else dsn
    r = migrate(server, target, **env.get(fault, {}))
    assert r.returncode == (137 if fault.startswith("killed") else 1), r.stderr
    assert not (server.data / "postgres.json").exists() and originals(server) == before
    if fault in ("unstorable_row", "incompatible_checkpoint"):
        assert "중단했습니다" in r.stderr and schemas(dsn) == [], "쓰다 만 스키마를 남기지 않는다"
    server.start()                                      # 원본으로 돌아와 승인 대기 작업을 이어간다
    server.post(f"/approvals/{ask['id']}/approve")
    assert_done_once(server, task)
    if fault.startswith("killed"):                      # 죽은 이관의 찌꺼기가 다음 이관을 막지 않는다
        r = migrate(server, dsn)
        assert r.returncode == 0, r.stderr
        server.start()
        assert server.get(f"/tasks/{task}")["state"] == "succeeded"


def test_comparison_notices_any_difference(tmp_path):
    same = {"events: 행 수": 3, "이벤트 순서가 어긋난 작업": [], "다음 seq": {"t": 4}}
    assert all(r["same"] for r in compare(same, dict(same)))
    for other in ({"events: 행 수": 2}, {"다음 seq": {"t": 5}}):
        assert [r["item"] for r in compare(same, {**same, **other}) if not r["same"]] == list(other)
    broken = {**same, "이벤트 순서가 어긋난 작업": ["t"]}
    assert not all(r["same"] for r in compare(broken, broken)), "양쪽이 똑같이 어긋나 있어도 옮기지 않는다"


def test_rollback_keeps_new_records_apart_and_never_repeats_work(server, dsn):
    untouched, finished = server.new_task(), None
    ask = server.to_final(untouched)
    finished = server.new_task()
    done_ask = server.to_final(finished)
    middle = to_second_tool(server)
    assert migrate(server, dsn).returncode == 0
    server.start()
    server.post(f"/approvals/{done_ask['id']}/approve")
    assert_done_once(server, finished)
    refs = server.refs(finished)
    only_pg = server.new_task()
    server.pending(only_pg, "tool")
    server.stop()

    r = db_tool(server, "rollback", HN_CRASH_AT="db_before_rollback")  # 되돌리는 도중 죽어도 다시 하면 된다
    assert r.returncode == 137 and (server.data / "postgres.json").exists()
    r = db_tool(server, "rollback")
    assert r.returncode == 0, r.stderr
    assert only_pg in r.stdout and not (server.data / "postgres.json").exists()
    saved = Ledger(sorted(server.data.glob("backup-*/after-switch-*.db"))[-1])
    assert saved.task(finished)["state"] == "succeeded" and saved.task(only_pg), "전환 뒤 기록은 따로 남는다"
    assert len(schemas(dsn)) == 1, "PostgreSQL의 기록도 지우지 않는다"

    server.start()
    t = server.get(f"/tasks/{finished}")
    assert (t["state"], t["reason"]) == ("cancelled", "db_rollback") and "succeeded" in t["last_error"]
    assert server.http.post(f"/approvals/{done_ask['id']}/approve").status_code == 410, "옛 승인으로 다시 확정할 수 없다"
    assert server.http.post(f"/tasks/{finished}/resume").status_code == 409 and server.refs(finished) == refs
    assert server.http.get(f"/tasks/{only_pg}").status_code == 404
    server.post(f"/approvals/{ask['id']}/approve")      # 건드리지 않은 작업은 원본에서 그대로 이어간다
    assert_done_once(server, untouched)
    assert server.get(f"/tasks/{middle}")["state"] == "stopped"
    server.post(f"/tasks/{middle}/resume")
    server.post(f"/approvals/{server.pending(middle, 'tool')['id']}/approve")
    finish(server, middle)


@pytest.mark.server(scenario="limit")
def test_rollback_keeps_auto_resume_off(server, dsn):
    task = server.new_task()
    server.wait(task, "stopped")
    server.stop()
    led = Ledger(server.data / "hacknyang.db")
    led.db.execute("UPDATE tasks SET resume_at='2099-01-01T00:00:00+00:00'")  # 시험하는 동안 시각이 오지 않게
    led.db.commit()
    led.db.close()
    assert migrate(server, dsn).returncode == 0
    server.start()
    server.post(f"/tasks/{task}/pause")
    server.stop()
    assert db_tool(server, "rollback").returncode == 0
    server.start()
    assert server.get(f"/tasks/{task}")["resume_at"] is None


def test_lost_postgres_stops_the_server_and_never_falls_back(tmp_path):
    import pglocal
    if pglocal.postgresql_binaries is None:
        pytest.skip("시험용 PostgreSQL이 없어 건너뜀(미검증)")
    own, server = pglocal.LocalPg(), Server(tmp_path)   # 끄고 켜야 하므로 전용 인스턴스
    try:
        task = server.new_task()
        ask = server.to_final(task)
        assert migrate(server, own.database("x")).returncode == 0
        server.start()
        own.stop()
        with pytest.raises(Exception):
            server.http.post("/tasks", json={"target": "demo", "task": TASK})
        assert server.proc.wait(10) == 1, "무엇이 저장됐는지 모르는 채 계속하지 않는다"
        with pytest.raises(AssertionError, match="시작 중 종료"):
            server.start()
        r = db_tool(server, "rollback")
        assert r.returncode == 1 and (server.data / "postgres.json").exists(), "읽지 못하면 확인 없이 되돌리지 않는다"
        own.start()
        server.start()                                  # 되살리면 그 자리에서 이어간다
        server.post(f"/approvals/{ask['id']}/approve")
        assert_done_once(server, task)
        second = server.new_task()
        server.to_final(second)
        server.stop()
        own.stop()
        r = db_tool(server, "rollback", "--offline")    # 영영 잃었을 때
        assert r.returncode == 0 and task in r.stdout, r.stderr
        server.start()
        assert server.get(f"/tasks/{task}")["reason"] == "db_rollback"
        assert [len(x) for x in server.refs(task)] == [1, 1]
    finally:
        server.stop()
        own.close()


def test_refuses_unsafe_targets(server, dsn, tmp_path):
    f = dsn_file(server, dsn)
    r = db_tool(server, "to-postgres", "--dsn-file", f)
    assert r.returncode == 1 and "실행 중" in r.stderr, "서버가 쓰는 동안에는 옮기지 않는다"
    server.stop()
    os.chmod(f, 0o644)
    assert "0600" in db_tool(server, "to-postgres", "--dsn-file", f).stderr
    with psycopg.connect(dsn) as c:
        c.execute("CREATE TABLE someone_elses(x int)")
    r = migrate(server, dsn)
    assert r.returncode == 1 and "someone_elses" in r.stderr and schemas(dsn) == [], "다른 제품의 DB는 건드리지 않는다"
    with psycopg.connect(dsn) as c:
        c.execute("DROP TABLE someone_elses")
    assert migrate(server, dsn).returncode == 0
    assert "이미" in migrate(server, dsn).stderr
    pointer = server.data / "postgres.json"
    assert pointer.stat().st_mode & 0o777 == 0o600
    server.start()
    twin = Server(tmp_path / "twin")                    # 다른 데이터 폴더가 같은 스키마를 동시에 쓰지 못한다
    twin.stop()
    (twin.data / "postgres.json").touch(mode=0o600)
    (twin.data / "postgres.json").write_text(pointer.read_text())
    with pytest.raises(AssertionError, match="시작 중 종료"):
        twin.start()
    assert server.http.get("/tasks/%00").status_code == 400
    assert server.http.post("/tasks", json={"target": "demo", "task": "a\x00b"}).status_code == 422


@needs_browser
def test_open_page_follows_both_switches(server, dsn, chromium):  # noqa: F811
    """화면을 열어 둔 채 이관하고 되돌린다. 이관 뒤에는 이어지고, 되돌리면 원본의 기록으로 다시 그린다."""
    task = server.new_task()
    p = chromium.page(link(server, task))
    p.see("파일 쓰기를 승인할까요?")
    assert migrate(server, dsn).returncode == 0
    p.see("연결 끊김")
    server.start()
    p.see("서버가 다시 시작되어 멈췄습니다")
    p.click("재개")
    p.see("파일 쓰기를 승인할까요?")
    ledger = [e["seq"] for e in server.events(task)]
    p.until(f"{SEQS}.length === {len(ledger)}")
    assert p.js(SEQS) == ledger == list(range(1, len(ledger) + 1))
    server.stop()
    p.see("연결 끊김")
    assert db_tool(server, "rollback").returncode == 0
    server.start()
    p.see("이전 DB로 되돌리면서 끝냈습니다")
    back = [e["seq"] for e in server.events(task)]
    p.until(f"{SEQS}.length === {len(back)}")
    assert len(back) < len(ledger) and p.js(SEQS) == back


def test_digest_ignores_set_order():
    """해시가 충돌하는 이름들은 넣은 순서에 따라 집합의 출력이 달라진다. 같은 내용이면 대조도 같아야 한다."""
    names = [f"r{i}" for i in range(50)]
    a, b = set(names), set(reversed(names))
    assert repr(a) != repr(b) and _digest([{"seen": a}]) == _digest([{"seen": b}]) != _digest([{"seen": {"r1"}}])
