"""나눠 맡기기: 계획 승인, 함께 하기, 합치기, 남은 일 말하기. 공급자 호출 0회."""
import json
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path

import httpx
import pytest

from conftest import git
from test_audit import engine  # noqa: F401
from test_office import cat, office, shot
from test_policy import edit
from test_web import OVERFLOW, chromium, link, needs_browser  # noqa: F401 — chromium은 픽스처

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


# ───────────── 대본대로 움직이는 워커 ─────────────

def say(text="다 했고 시험도 통과했습니다"):
    return ["done", text]


def write(path, text=None):
    return ["write", path, text or f"# {path}\n"]


def item(key, *after, paths=None):
    return {"id": key, "what": f"{key} 만들기", "paths": paths or [f"docs/{key}.md"], "done": f"{key}가 있다", "after": list(after), "check": []}


def play(server, items, acts=None, **more):
    """계획과 일마다의 동작을 저장소의 대본에 적는다. 적지 않은 일은 제 파일을 하나 쓰고 끝낸다."""
    d = {"design": [[say(json.dumps({"items": items}, ensure_ascii=False))]], "fix": [[say()]], "implement": [[write("docs/whole.md"), say()]],
         "items": {i["id"]: (acts or {}).get(i["id"], [[write(i["paths"][0]), say()]]) for i in items}, **more}
    (server.repo / ".mock.json").write_text(json.dumps(d, ensure_ascii=False))
    (server.repo / "src/textkit/slugify.py").write_text(SLUGIFY)  # 저장소의 시험은 처음부터 통과한다
    git(server.repo, "add", "-A")
    git(server.repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", "대본")


SLUGIFY = 'import re\n\n\ndef slugify(text):\n    return re.sub(r"\\s+", "-", text.strip()).lower()\n'
script = pytest.mark.server(scenario="script")


def states(t):
    return {i["id"]: i["state"] for i in t["goal"]["items"]}


def files(server, gid):
    return set(git(server.repo, "ls-tree", "-r", "--name-only", f"hn/{gid}").split())


def parts(server, gid):
    """나눠 맡은 일마다 만든 작업의 상태들."""
    if os.environ.get("HN_TEST_PG") == "1":
        pytest.skip("원장 파일(SQLite)을 직접 읽어 대조한다")
    out = {}
    conn = sqlite3.connect(f"file:{server.data / 'hacknyang.db'}?mode=ro", uri=True)
    for key, state in conn.execute("SELECT item, state FROM tasks WHERE goal_id=? ORDER BY created_at", (gid,)):
        out.setdefault(key, []).append(state)
    conn.close()
    return out


@script
def test_a_failed_part_stops_only_what_waits_for_it(server):
    """a가 실패하면 a를 기다리던 b만 시작하지 않고 c와 d는 끝까지 간다. 다 끝났다고 하지 않고, 끝난 것만 모아도 남은 일을 말한다."""
    play(server, [item("a"), item("b", "a"), item("c"), item("d", "c")], {"a": [[["crash", "모의 죽음"]]]})
    gid = server.new_task()
    t = approve_all(server, gid)
    assert (t["state"], t["reason"]) == ("stopped", "goal_incomplete") and states(t) == {"a": states(t)["a"], "b": "blocked", "c": "done", "d": "done"}
    assert states(t)["a"] in ("failed", "stopped") and "b: 앞의 일이 끝나지 않아" in t["last_error"] and "- c" not in t["last_error"]
    assert git(server.repo, "branch", "--list", "hn/*") == "", "일부만 끝난 목표는 브랜치를 만들지 않는다"
    server.post(f"/tasks/{gid}/resume", partial=True)
    finals = []
    t = approve_all(server, gid, lambda tid, a: finals.append(tid) if a["kind"] == "final" else None)
    assert (t["state"], t["reason"], finals) == ("succeeded", "goal_partial", [gid])
    assert {"docs/c.md", "docs/d.md"} <= files(server, gid) and not {"docs/a.md", "docs/b.md"} & files(server, gid)
    e = server.get(f"/tasks/{gid}/evidence")
    assert not e["ready"] and next(i for i in e["items"] if i["key"] == "goal")["status"] != "pass"
    assert "HN-Goal: 2/4" in git(server.repo, "log", "-1", "--format=%B", f"hn/{gid}")


@script
def test_finished_parts_without_any_test_are_not_committed(server):
    """남은 시험이 모두 빠진 일의 것이면 끝난 일을 확인할 길이 없다. 시험 도구의 오류라고 하지 않고 까닭을 말하며, 확정하지 않는다."""
    play(server, [{**item("a"), "check": ["tests/test_slugify.py", "tests/test_spaces.py"]}, item("c")], {"a": [[["crash", "모의 죽음"]]]})
    gid = server.new_task()
    assert approve_all(server, gid)["reason"] == "goal_incomplete"
    server.post(f"/tasks/{gid}/resume", partial=True)
    t = approve_all(server, gid)
    assert (t["state"], t["reason"]) == ("stopped", "no_tests") and git(server.repo, "branch", "--list", "hn/*") == ""


@script
def test_a_person_can_try_the_failed_part_again(server):
    play(server, [item("a"), item("b", "a"), item("c")], {"a": [[["raw_ask", "docs/zzz.md"], say()], [write("docs/a.md"), say()]]})  # 처음엔 빈 결과를 내고 다 했다고 한다
    gid = server.new_task()
    t = approve_all(server, gid)
    if t["state"] == "stopped":
        assert states(t)["a"] != "done"
        server.post(f"/tasks/{gid}/resume")
        t = approve_all(server, gid)
    assert t["state"] == "succeeded" and set(states(t).values()) == {"done"} and {"docs/a.md", "docs/b.md", "docs/c.md"} <= files(server, gid)
    assert all(p.count("succeeded") == 1 for p in parts(server, gid).values())


@script
def test_parts_that_clash_are_redone_on_top_of_the_others(server):
    """둘이 같은 새 파일을 다르게 만든다. 하나를 나머지 위에서 다시 맡기고, 합친 결과에는 둘 다 있다."""
    both = "docs/both.md"
    play(server, [item("a", paths=["docs/a.md", both]), item("b", paths=["docs/b.md", both])],
         {k: [[write(f"docs/{k}.md"), ["append", both, f"{k}\n"], say()]] for k in "ab"})
    gid = server.new_task()
    t = approve_all(server, gid)
    assert t["state"] == "succeeded" and sorted(git(server.repo, "show", f"hn/{gid}:{both}").split()) == ["a", "b"]
    assert [e["kind"] for e in server.events(gid)].count("merge_conflict") == 1
    assert sorted(sum(parts(server, gid).values(), [])) == ["failed", "succeeded", "succeeded"]


@script
def test_a_limit_waits_and_the_goal_goes_on_by_itself(server):
    """한도에 닿은 일만 기다리고 나머지는 끝난다. 풀리면 사람이 누르지 않아도 이어가고, 끝난 일은 다시 하지 않는다."""
    play(server, [item("a"), item("b", "a"), item("c")], {"a": [[["limit", "40"], write("docs/a.md"), say()]]})
    gid = server.new_task()
    seen = []
    t = approve_all(server, gid)
    while t["state"] == "stopped":
        assert t["resume_at"] and t["reason"] == "usage_limit", (t["reason"], t["last_error"])
        seen.append(states(t))
        server.wait(gid, lambda t: t["state"] != "stopped", 90)
        t = approve_all(server, gid)
    assert t["state"] == "succeeded" and seen and seen[0]["c"] == "done" and parts(server, gid) == {k: ["succeeded"] for k in "abc"}


@script
def test_a_killed_server_loses_and_repeats_nothing(server):
    play(server, [item("a"), item("b"), item("c", "a", "b")], {"b": [[["sleep", "5"], write("docs/b.md"), say()]]})
    gid = server.new_task()
    end = time.time() + 60
    while parts(server, gid).get("a") != ["succeeded"]:
        assert time.time() < end
        for x in server.get("/board")["open"]:
            for a in x["asks"]:
                if a["kind"] in ("split", "tool"):
                    server.http.post(f"/approvals/{a['id']}/approve")
        time.sleep(.1)
    server.kill9()
    server.start()
    t = server.wait(gid, "stopped")
    assert t["reason"] == "server_restart" and states(t)["a"] == "done"
    server.post(f"/tasks/{gid}/resume")
    t = approve_all(server, gid)
    assert t["state"] == "succeeded" and {"docs/a.md", "docs/b.md", "docs/c.md"} <= files(server, gid)
    assert parts(server, gid) == {k: ["succeeded"] for k in "abc"}, "끝난 일도, 하던 일도 새로 만들지 않는다"


@script
def test_a_goal_is_paused_and_cancelled_as_a_whole(server):
    play(server, [item("a"), item("b")], {k: [[["sleep", "30"], say()]] for k in "ab"})
    gid = server.new_task()
    server.post(f"/approvals/{server.pending(gid)['id']}/approve")
    t = server.wait(gid, lambda t: t["goal"] and set(states(t).values()) == {"running"})
    one = t["goal"]["items"][0]["task"]
    for path, body in (("pause", {}), ("resume", {}), ("cancel", {}), ("verify", {}), ("clean", {}), ("remote", {"profile": "windows-smoke"})):
        assert server.http.post(f"/tasks/{one}/{path}", json=body).status_code == 409, path
    server.post(f"/tasks/{gid}/pause")
    assert set(states(server.wait(gid, "stopped")).values()) == {"stopped"}
    server.post(f"/tasks/{gid}/resume")
    server.wait(gid, lambda t: set(states(t).values()) == {"running"})
    server.post(f"/tasks/{gid}/cancel")
    assert server.wait(gid, "cancelled") and parts(server, gid) == {"a": ["cancelled"], "b": ["cancelled"]}
    time.sleep(1)
    assert not any((server.data / "worktrees").iterdir()) and git(server.repo, "branch", "--list", "hn/*") == ""


@script
def test_a_decision_does_not_wait_for_the_other_task(server):
    """최종 승인을 누르면, 같은 프로젝트에서 다른 작업이 오래 돌고 있어도 곧 확정된다."""
    play(server, [item("a")])
    first = server.new_task()
    while (t := server.get(f"/tasks/{first}"))["step"] != "final_approval":
        for a in t["pending_approvals"]:
            if a["kind"] == "tool":
                server.http.post(f"/approvals/{a['id']}/approve")
        time.sleep(.05)
    ask = server.pending(first, "final")
    play(server, [item("a")], design=[[["sleep", "60"], say("계획")]])
    second = server.new_task()
    server.wait(second, "running")
    t0 = time.time()
    server.post(f"/approvals/{ask['id']}/approve")
    server.wait(first, "succeeded", 30)
    assert server.get(f"/tasks/{second}")["state"] == "running" and time.time() - t0 < 30


@pytest.mark.server(scenario="always_fail")
def test_a_failed_task_folder_can_be_cleaned(server):
    gid = server.post("/tasks", 201, target="demo", task="slugify를 추가하라", split=False)["id"]
    assert server.http.post(f"/tasks/{gid}/clean").status_code == 409, "하는 중인 작업의 폴더는 지우지 않는다"
    t = approve_all(server, gid)
    if t["state"] == "stopped":
        pytest.skip(f"이 정책에서는 실패가 아니라 멈춤으로 끝난다: {t['reason']}")
    assert t["state"] == "failed" and (server.data / "worktrees" / gid).exists() and server.get(f"/tasks/{gid}")["leftover"]
    server.post(f"/tasks/{gid}/clean")
    assert not (server.data / "worktrees" / gid).exists() and not server.get(f"/tasks/{gid}")["leftover"] and server.events(gid)


@script
def test_a_part_result_changed_after_it_was_handed_in_is_not_merged(server):
    """넘긴 결과의 자리(refs/hn-parts)가 바뀌면 합치거나 확정하지 않고 멈춘다. 저장소에는 아무것도 생기지 않는다."""
    play(server, [item("a"), item("b")])
    gid = server.new_task()

    def swap(tid, a):
        if a["kind"] == "final" and a["step"] != "split":  # 사람이 마지막 화면을 보는 사이
            kid = next(i["task"] for i in server.get(f"/tasks/{gid}")["goal"]["items"] if i["id"] == "a")
            git(server.repo, "update-ref", f"refs/hn-parts/{kid}", "HEAD")
    t = approve_all(server, gid, swap)
    assert (t["state"], t["reason"]) == ("stopped", "git_mismatch") and "기록과 다릅니다" in t["last_error"]
    assert git(server.repo, "branch", "--list", "hn/*") == "" and git(server.repo, "tag") == ""


def new_policy(server, name, old="", new=""):
    f = Path(server.env["HN_POLICY"])
    body = f.read_text()
    assert old in body
    f.write_text(re.sub(r'version = "[^"]+"', f'version = "{name}"', body, count=1).replace(old, new, 1))
    server.post("/policy/apply")


@script
def test_verifying_a_partial_goal_again_does_not_make_it_whole(server):
    """일부만 확정한 목표를 다시 검증해도 빠진 일은 빠진 채다. 승인 화면과 증거가 계속 그렇게 말한다."""
    new_policy(server, "t-1", '"policy", "review", "approval"', '"policy", "approval"')  # 모의 검토는 근거가 되지 못하므로 빼고, 나눈 일만 남긴다
    play(server, [item("a"), item("b")], {"a": [[["crash", "모의 죽음"]]]})
    gid = server.new_task()
    approve_all(server, gid)
    server.post(f"/tasks/{gid}/resume", partial=True)
    assert approve_all(server, gid)["reason"] == "goal_partial"
    assert not server.get(f"/tasks/{gid}/evidence")["ready"]
    vid = server.post(f"/tasks/{gid}/verify", 201)["id"]
    a = server.pending(vid, "final")
    assert a["summary"]["goal"]["left"] == ["a"] and "끝나지 않은 일: a" in a["summary"]["warnings"][0]
    server.post(f"/approvals/{a['id']}/approve")
    assert server.wait(vid, "succeeded")["reason"] == "goal_partial"
    for x in (gid, vid):
        e = server.get(f"/tasks/{x}/evidence")
        assert not e["ready"] and next(i for i in e["items"] if i["key"] == "goal")["status"] == "fail"


@script
def test_a_plain_plan_that_mentions_items_stays_one_line(server):
    """응답의 모양을 설명하는 보통의 계획에 "items"가 나와도 나눈 계획으로 읽지 않는다."""
    play(server, [item("a")], design=[[say('목록 응답을 더한다. 응답은 {"items": [...], "total": 3} 모양이다.')]])
    gid = server.new_task()
    t = approve_all(server, gid)
    assert t["state"] == "succeeded" and not t["goal"] and sum(s["step"] == "design" for s in t["steps"]) == 1


@script
def test_three_parts_that_clash_are_redone_one_by_one(server):
    """셋이 같은 파일에 한 줄씩 더한다. 부딪힌 둘을 함께 다시 하면 또 부딪히므로 하나씩 한다."""
    both = "docs/both.md"
    play(server, [item(k, paths=[f"docs/{k}.md", both]) for k in "abc"], {k: [[write(f"docs/{k}.md"), ["append", both, f"{k}\n"], say()]] for k in "abc"})
    gid = server.new_task()
    t = approve_all(server, gid)
    assert t["state"] == "succeeded", (t["reason"], t["last_error"])
    assert sorted(git(server.repo, "show", f"hn/{gid}:{both}").split()) == ["a", "b", "c"]


@script
def test_a_part_waits_for_the_budget_its_neighbour_holds(server):
    """상한 0.41 USD에 호출 하나가 0.4까지 잡는다. 옆 일이 다 쓴 것이 아니라 잡아 두기만 했으니 멈추지 않고 차례를 기다린다. 상한은 넘지 않는다."""
    edit(server, "budget_usd = 1.0 ", "budget_usd = 0.41 ")
    server.post("/policy/apply")
    play(server, [item(k) for k in "ab"], {k: [[["sleep", "4"], write(f"docs/{k}.md"), say()]] for k in "ab"})
    gid = server.new_task()
    t = approve_all(server, gid)
    assert t["state"] == "succeeded" and files(server, gid) >= {"docs/a.md", "docs/b.md"}, (t["last_error"], parts(server, gid))
    waited = [e for i in t["goal"]["items"] for e in server.events(i["task"]) if e["kind"] == "budget_wait"]
    assert len(waited) == 1 and "예약" in waited[0]["data"]["note"], waited


@script
def test_what_waits_for_a_redone_part_starts_on_top_of_the_same_ground(server):
    """b는 a와 부딪혀 a와 d 위에서 다시 만들어진다. b를 기다리던 c의 바탕에도 d가 있어야 한다. 아니면 c는 영영 시작하지 못한다."""
    f, lines = "docs/f.txt", [f"line {n}" for n in range(1, 31)]

    def text(**new):
        return "\n".join(new.get(f"n{n}", x) for n, x in enumerate(lines, 1)) + "\n"
    (server.repo / "docs").mkdir(exist_ok=True)
    (server.repo / f).write_text(text())
    play(server, [item("a", paths=[f]), item("b", paths=[f]), item("c", "a", "b"), item("d", paths=[f])],
         {"a": [[write(f, text(n1="A")), say()]], "b": [[write(f, text(n1="B", n30="B")), say()]], "d": [[["sleep", "6"], write(f, text(n30="D")), say()]]})
    gid = server.new_task()
    t = approve_all(server, gid)
    assert t["state"] == "succeeded" and "docs/c.md" in files(server, gid), (t["last_error"], parts(server, gid))


@script
def test_nothing_starts_without_the_part_it_waits_for(server):
    """c를 시작하려는 순간 a와 b가 부딪혀 b가 끝나지 않은 일이 된다. 같은 차례에 b를 기다리던 d를 b 없이 시작하면 안 된다."""
    both = "docs/both.md"
    play(server, [item("a", paths=["docs/a.md", both]), item("b", paths=["docs/b.md", both]), item("c", "a", "b"), item("d", "b")],
         {k: [[["sleep", nap], write(f"docs/{k}.md"), ["append", both, f"{k}\n"], say()]] for k, nap in (("a", "0"), ("b", "4"))})  # b가 끝나는 순간 c와 d가 함께 시작할 수 있게 된다
    gid = server.new_task()
    t = approve_all(server, gid)
    assert t["state"] == "succeeded", t["last_error"]
    d = next(i["task"] for i in t["goal"]["items"] if i["id"] == "d")
    assert "docs/b.md" in git(server.repo, "ls-tree", "-r", "--name-only", f"refs/hn-parts/{d}")


def test_a_goal_stopped_while_merging_goes_back_to_the_unfinished_part(engine):  # noqa: F811
    """합치다가 두 번째로 부딪혀 멈춘 목표를 재개하면, 같은 자리에서 또 멈추지 않고 남은 일로 돌아간다."""
    goals = engine.goals
    items = [{"id": k, "what": k, "paths": [f"{k}.md"], "done": "있다", "after": [], "check": []} for k in "ab"]
    goals.plan, goals.state = lambda gid: items, lambda gid, items=None: [{"id": k, "state": s, "reason": "merge_conflict", "error": "", "resume_at": None, "after": [], "what": k} for k, s in (("a", "done"), ("b", "failed"))]
    assert goals.merge("t1")["next"] == "work"


@pytest.mark.server(scenario="script", HN_CRASH_AT="after_merge")
def test_a_goal_whose_folder_was_lost_while_merging_is_rebuilt(server):
    """합친 커밋은 적었는데 작업 폴더를 새로 만들지 못하고 죽었다. 합친 커밋에서 다시 만든다."""
    play(server, [item("a"), item("b")])
    gid = server.new_task()
    with pytest.raises((httpx.HTTPError, AssertionError)):
        approve_all(server, gid)
    server.proc.wait(20)
    shutil.rmtree(server.data / "worktrees" / gid)  # 폴더만 지우고 죽었다. Git은 아직 있는 줄 안다
    server.env["HN_CRASH_AT"] = ""
    server.start()
    server.post(f"/tasks/{gid}/resume")
    t = approve_all(server, gid)
    assert t["state"] == "succeeded" and {"docs/a.md", "docs/b.md"} <= files(server, gid), t["last_error"]


@pytest.mark.server(scenario="script", HN_CRASH_AT="before_part_ref")
def test_a_policy_change_while_handing_in_is_checked_again(server):
    play(server, [item("a"), item("b", "a")])
    gid = server.new_task()
    with pytest.raises((httpx.HTTPError, AssertionError)):
        approve_all(server, gid)
    server.proc.wait(20)
    server.env["HN_CRASH_AT"] = ""
    server.start()
    new_policy(server, "t-1", "sandbox_tasks = 256", "sandbox_tasks = 200")
    server.post(f"/tasks/{gid}/resume")
    t = approve_all(server, gid)
    assert t["state"] == "succeeded" and parts(server, gid) == {"a": ["succeeded"], "b": ["succeeded"]}, t["last_error"]


RULE = ('[[rule]]\nid = "TST-DOCS"\nversion = 1\ncategory = "security"\nkind = "path"\ntitle = "문서"\npaths = ["docs/"]\n'
        'effect = "allow"\nreason = "문서"\nnext = "없음"\nverify = "자동"\n\n[[rule]]')


@script
def test_a_write_the_new_policy_no_longer_allows_is_asked_again(server):
    """정책이 자동으로 허용했던 쓰기로 끝난 일은, 그 허용이 사라지면 끝난 것이 아니다. 다시 맡기고 이번에는 사람에게 묻는다."""
    new_policy(server, "t-1", "[[rule]]", RULE)
    play(server, [item("a"), item("b", paths=["src/textkit/b.py"])])
    gid = server.new_task()
    asked = []
    on = lambda tid, a: asked.append(a["subject"]) if a["kind"] == "tool" else None  # noqa: E731
    server.post(f"/approvals/{server.pending(gid)['id']}/approve")
    server.wait(gid, lambda t: states(t) == {"a": "done", "b": "asking"})
    server.post(f"/tasks/{gid}/pause")
    server.wait(gid, "stopped")
    assert asked == []
    new_policy(server, "t-2", RULE, "[[rule]]")
    server.post(f"/tasks/{gid}/resume")
    t = approve_all(server, gid, on)
    assert t["state"] == "succeeded" and sorted(asked) == ["docs/a.md", "src/textkit/b.py"], (asked, t["last_error"])


@script
def test_a_file_fixed_after_merging_is_named_before_approval(server):
    both = "docs/both.md"
    play(server, [item("a", paths=[both]), item("b", "a", paths=[both])], {k: [[["append", both, f"{k}\n"], say()]] for k in "ab"}, fix=[[write(both, "b\n"), say()]])
    gid, seen = server.new_task(), []

    def on(tid, a):
        if a["kind"] == "final" and a["step"] != "split":
            seen.append(server.get(f"/tasks/{tid}")["pending_approvals"][0]["summary"]["warnings"])
            if len(seen) == 1:
                server.post(f"/approvals/{a['id']}/rework", reason="고쳐 줘")
                return False
    assert approve_all(server, gid, on)["state"] == "succeeded"
    assert not any("다시 고친" in w for w in seen[0]) and any("a의 docs/both.md" in w and "b의 docs/both.md" in w for w in seen[1])


# ───────────── 서버 없이 ─────────────

def test_how_many_run_together_follows_memory_and_the_setting(engine, monkeypatch):  # noqa: F811
    m = engine
    goal, need = m.led.task("t1"), m._guard("t1").setting("sandbox_mem_mb", m.cfg.sandbox_mem_mb)
    monkeypatch.setattr(type(m.cfg), "free_mb", staticmethod(lambda: need + 1023))
    assert m.goals.room(goal, 0) and not m.goals.room(goal, 1), "메모리가 모자라도 하나는 돈다. 더하지는 않는다"
    monkeypatch.setattr(type(m.cfg), "free_mb", staticmethod(lambda: need + 1024))
    assert m.cfg.parts == 2 and m.goals.room(goal, 1) and not m.goals.room(goal, 2), "기본은 둘까지"


def test_a_plan_changed_after_approval_is_not_run(engine):  # noqa: F811
    from hacknyang import split
    from hacknyang.manager import Stop
    m, items = engine, [{"id": k, "what": k, "paths": [f"{k}.md"], "done": "있다", "after": [], "check": []} for k in "ab"]
    goal = m.led.task("t1")
    digest = split.digest(items, goal["base_commit"], goal["prompt"])
    with m.led.tx() as db:
        db.execute("INSERT INTO approvals(id,task_id,attempt,kind,step,subject,input_hash,summary,state,created_at) VALUES('p1','t1',1,'final','split','x',?,?,'approved','2026-01-01')",
                   (digest, json.dumps({"plan": {"items": items}})))
    assert [i["id"] for i in m.goals.plan("t1")] == ["a", "b"]
    items[1]["paths"] = ["secrets/"]
    with m.led.tx() as db:
        db.execute("UPDATE approvals SET summary=? WHERE id='p1'", (json.dumps({"plan": {"items": items}}),))
    with pytest.raises(Stop, match="approval_mismatch"):
        m.goals.plan("t1")


# ───────────── 화면 ─────────────

@needs_browser
def test_a_split_goal_on_screen(server, chromium):  # noqa: F811
    """시작 화면에서 맡기고, 나눈 계획을 보고 승인하고, 일마다의 진행을 보고, 합친 결과를 한 번 확정한다. 휴대폰 너비에서도 넘치지 않는다."""
    p = chromium.page(link(server), width=360, height=800)
    p.see("프로젝트")
    p.js("location.hash = '#/p/demo'")
    p.see("큰 일이면 나눠서 함께 맡기기")
    fits = lambda: p.js("innerWidth") == 360 and p.js(OVERFLOW.replace("WIDTH", "360")) == []  # noqa: E731
    assert fits()
    p.type("textarea", "slugify와 제목 함수를 만들고 사용법을 적어라")
    p.click("작업 시작")
    p.see("이렇게 나눠서 할까요?")
    text = p.text()
    for want in ("일 3개로 나눴습니다", "바꿀 곳", "USAGE.md", "끝났다는 기준", "먼저 끝날 일", "slugify, titles", "파일 쓰기는 지금처럼 하나씩 묻고"):
        assert want in text, (want, text)
    assert fits()
    shot(p, "goal-plan-360")
    p.click("승인")
    p.see("나눠 맡은 일 3개 가운데 0개 끝남")
    p.see("파일 쓰기를 승인할까요?")
    assert fits()
    shot(p, "goal-parts-360")
    for n in range(3):
        p.until("[...document.querySelectorAll('h2')].some(h => h.textContent.endsWith('파일 쓰기를 승인할까요?'))")
        head = p.js("[...document.querySelectorAll('h2')].find(h => h.textContent.endsWith('파일 쓰기를 승인할까요?')).textContent")
        p.click("승인")
        p.until(f"![...document.querySelectorAll('h2')].some(h => h.textContent === {json.dumps(head)})")
    p.see("이 결과를 확정할까요?")
    assert p.text().count("들어 있음") == 3 and fits()
    shot(p, "goal-final-360")
    p.click("승인")
    p.see("나눠 맡은 일 3개 가운데 3개 끝남")
    gid = p.js("location.hash.split('/')[2]")
    server.wait(gid, "succeeded")
    p.js("location.hash = '#/'")
    p.see("최근 끝난 작업")
    assert p.text().count("slugify와 제목 함수를") == 1, "나눠 맡은 일은 목표 하나로 보인다"
    assert p.problems() == []


@needs_browser
@pytest.mark.server(scenario="split_slow", HN_PARTS="2")
def test_each_cat_shows_its_own_part(server, chromium):  # noqa: F811
    """함께 하는 냥이들이 저마다 무엇을 맡았는지 말하고, 계획의 승인도 사무실에서 한다."""
    p = office(server, chromium, width=1440)
    gid = server.new_task()
    p.see("아르콘이 나눈 계획의 승인을 기다립니다")
    p.click("보고 결정하기")
    p.see("이렇게 나눠서 할까요?")
    p.click("승인")
    end = time.time() + 40
    while True:  # 만든 차례로 돌아가며 맡으므로, 누가 맡았는지가 아니라 두 냥이가 서로 다른 일을 말하는지 본다
        said = [cat(p, n) for n in ("프롬프트", "독", "큐브")]
        if any(s.startswith("slugify: ") for s in said) and any(s.startswith("titles: ") for s in said):
            break
        assert time.time() < end, said
        time.sleep(.1)
    assert "지휘하는 중" in cat(p, "아르콘") and "작업 1건이 진행 중입니다" in p.text()
    time.sleep(2)
    shot(p, "office-parts")
    t = approve_all(server, gid)
    assert t["state"] == "succeeded"
    p.see("아르콘이 나눠 맡긴 일 3개를 합쳤습니다", 60)
    p.see("작업이 모두 끝났습니다", 60)
    assert p.js("[...document.querySelectorAll('.stages li')].every(l => l.className === 'done')"), p.js("[...document.querySelectorAll('.stages li')].map(l => l.className)")
    p.js(f"location.hash = '#/office/{gid}'")
    p.see("사무실 다시 보기")
    p.see("이 작업의 기록입니다", 120)
    assert p.problems() == []
