"""v0.4.0의 자료를 이 판에서 그대로 연다. 옛 자료는 흉내 내지 않고 v0.4.0의 코드로 직접 만든다. 공급자 호출 0회."""
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tarfile

import pytest

from conftest import ROOT, Server, db_tool, dsn_file
from hacknyang.ledger import MIGRATIONS

OLD = "v0.4.0"


@pytest.fixture(scope="session")
def old_code(tmp_path_factory):
    r = subprocess.run(["git", "archive", OLD], cwd=ROOT, capture_output=True)
    if r.returncode:
        pytest.skip(f"{OLD} 태그가 없는 저장소라 옛 판의 자료를 만들 수 없습니다(미검증)")
    d = tmp_path_factory.mktemp("old")
    tarfile.open(fileobj=io.BytesIO(r.stdout)).extractall(d, filter="data")
    box = d / "hacknyang/sandbox.py"  # 풀어 놓은 폴더에는 가상환경이 없다. 이 폴더의 것을 함께 쓰는 것만 바꾼다
    box.write_text(box.read_text().replace('VENV = ROOT / ".venv"', f"VENV = Path({str(ROOT / '.venv')!r})")
                   .replace('PYHOME = ROOT / ".tools" / "python"', f"PYHOME = Path({str(ROOT / '.tools/python')!r})"))
    return d


def fill(s):
    """옛 판으로 끝난 작업, 멈춘 작업, 최종 승인을 기다리는 작업을 만든다."""
    done = s.new_task()
    s.post(f"/approvals/{s.to_final(done)['id']}/approve")
    s.wait(done, "succeeded")
    paused = s.new_task()
    s.pending(paused, "tool")
    s.post(f"/tasks/{paused}/pause")
    s.wait(paused, "stopped")
    waiting = s.new_task()
    s.to_final(waiting)
    return done, paused, waiting


def kept(s, ids):
    return {t: (s.get(f"/tasks/{t}")["state"], s.events(t), s.get(f"/tasks/{t}/approvals", all=True), s.get(f"/tasks/{t}/evidence")) for t in ids}


def goes_on(s, before, done, paused, waiting):
    after = kept(s, before)
    for t in before:
        n = len(before[t][1])
        assert after[t][0] == before[t][0] and after[t][1][:n] == before[t][1] and after[t][2] == before[t][2], "옛 기록이 그대로 보인다"
    old, new = before[done][3], after[done][3]
    assert [(i["key"], i["status"]) for i in new["items"]] == [(i["key"], i["status"]) for i in old["items"]] and new["ready"] == old["ready"]
    s.post(f"/approvals/{after[waiting][2][-1]['id']}/approve")  # 옛 판이 만든 체크포인트에서 이어 확정한다
    s.wait(waiting, "succeeded")
    s.post(f"/tasks/{paused}/resume")
    s.post(f"/approvals/{s.to_final(paused)['id']}/approve")
    s.wait(paused, "succeeded")
    assert all(len(s.refs(t)[0]) == 1 for t in (done, paused, waiting))


def test_v040_data_opens_as_it_was_and_a_copy_is_kept(tmp_path, old_code):
    s = Server(tmp_path, root=old_code)
    try:
        done, paused, waiting = fill(s)
        before = kept(s, (done, paused, waiting))
        s.kill9()  # 정상으로 끄지 못한 자료도 연다(WAL에 남은 기록까지)
        s.root = ROOT
        s.start()
        n = s.get("/notice")
        backup = s.data / next(s.data.glob("backup-v7-*")).name
        assert (n["from"], n["to"], n["backup"]) == (7, len(MIGRATIONS), str(backup)) and backup.stat().st_mode & 0o777 == 0o700
        goes_on(s, before, done, paused, waiting)
        s.http.post("/notice/seen")
        assert s.get("/notice") is None
        s.stop()
        s.start()
        assert s.get("/notice") is None and len(list(s.data.glob("backup-*"))) == 1, "다시 켤 때마다 사본을 만들지 않는다"
        # 사본을 되돌려 놓으면 옛 판이 그대로 연다: 되돌아갈 길이 실제로 있다
        s.stop()
        for f in ("hacknyang.db", "checkpoints.db"):
            for old in s.data.glob(f"{f}*"):
                old.unlink()
            shutil.copy(backup / f, s.data / f)
        s.root = old_code
        s.start()
        assert s.get(f"/tasks/{waiting}")["state"] == "waiting_approval" and s.get(f"/tasks/{done}")["state"] == "succeeded"
    finally:
        s.stop()


def test_nothing_changes_when_the_copy_cannot_be_made(tmp_path, old_code):
    s = Server(tmp_path, root=old_code)
    s.stop()
    s.data.chmod(0o500)  # 사본 폴더를 만들 수 없다(디스크가 찬 것과 같은 자리에서 실패한다)
    try:
        r = subprocess.run([sys.executable, "-m", "hacknyang.api"], cwd=ROOT, env=s.env, capture_output=True, text=True, timeout=60)
        assert r.returncode and "원장은 그대로입니다" in r.stderr
    finally:
        s.data.chmod(0o700)
    with sqlite3.connect(s.data / "hacknyang.db") as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 7


def test_v040_on_postgres(tmp_path, old_code, pg):
    s = Server(tmp_path, root=old_code)
    try:
        s.stop()
        r = db_tool(s, "to-postgres", "--dsn-file", dsn_file(s, pg.database("old")))
        assert r.returncode == 0, r.stderr
        s.start()
        ids = fill(s)
        before = kept(s, ids)
        s.stop()
        s.root = ROOT
        s.start()
        n = s.get("/notice")
        assert n["from"] == 7 and n["postgres"]
        with sqlite3.connect(f"file:{n['backup']}/hacknyang.db?mode=ro", uri=True) as c:
            assert c.execute("PRAGMA user_version").fetchone()[0] == 7
            assert {r[0] for r in c.execute("SELECT id FROM tasks")} == set(ids)
        goes_on(s, before, *ids)
    finally:
        s.stop()


def test_a_new_install_has_nothing_to_tell(server):
    assert server.get("/notice") is None and not list(server.data.glob("backup-*"))
    assert json.loads(server.http.get("/board").text)["open"] == []
