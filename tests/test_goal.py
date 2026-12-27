"""나눠 맡기기: 계획 승인, 함께 하기, 합치기, 남은 일 말하기. 공급자 호출 0회."""
import json
import time

import pytest

from conftest import Server, git

pytestmark = pytest.mark.server(scenario="split")


def approve_all(server, gid, on=None, timeout=90):
    """목표와 나눠 맡은 일의 승인 요청을 모두 승인한다. on(요청)이 거짓이면 건너뛴다. 목표가 승인 말고 다른 것을 기다리거나 끝나면 돌려준다."""
    seen, end = [], time.time() + timeout
    while time.time() < end:
        t = server.get(f"/tasks/{gid}")
        asks = [(x["id"], a) for x in server.get("/board")["open"] if gid in (x["id"], x["goal_id"]) for a in x["asks"] if a["kind"] in ("tool", "split", "final")]
        for tid, a in asks:
            if a["id"] not in seen and (on is None or on(tid, a) is not False):
                seen.append(a["id"])
                server.http.post(f"/approvals/{a['id']}/approve")
        if t["state"] in ("succeeded", "failed", "cancelled", "stopped"):
            return t
        time.sleep(.05)
    raise AssertionError(f"끝나지 않음: {t['state']} {t['goal']}")


def test_a_goal_is_split_run_together_merged_and_approved_once(server):
    gid = server.new_task()
    plan = server.pending(gid)
    assert plan["step"] == "split" and [i["id"] for i in plan["summary"]["plan"]["items"]] == ["slugify", "titles", "usage"]
    assert server.get(f"/tasks/{gid}")["goal"] is None and len(server.get("/board")["open"]) == 1, "승인 전에는 아무것도 맡기지 않는다"
    finals = []
    t = approve_all(server, gid, lambda tid, a: finals.append(tid) if a["kind"] == "final" else None)
    assert t["state"] == "succeeded" and finals == [gid]
    assert [i["state"] for i in t["goal"]["items"]] == ["done"] * 3
    files = git(server.repo, "ls-tree", "-r", "--name-only", f"hn/{gid}").split()
    assert {"src/textkit/slugify.py", "src/textkit/titles.py", "USAGE.md"} <= set(files)
    log = git(server.repo, "log", "-1", "--format=%B", f"hn/{gid}")
    assert "HN-Goal: 3/3" in log and log.count("HN-Item:") == 3
    assert git(server.repo, "branch", "--list", "hn/*").split() == [f"hn/{gid}"], "나눠 맡은 일은 브랜치를 만들지 않는다"
    e = server.get(f"/tasks/{gid}/evidence")
    assert next(i for i in e["items"] if i["key"] == "goal")["status"] == "pass"
    assert [x["id"] for x in server.get("/tasks", target="demo")] == [gid] and server.get("/board")["open"] == []
    assert not any((server.data / "worktrees").iterdir())
