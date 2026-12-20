"""정책: 해석 순서, 잘못된 설정, 두 프로젝트의 차이, 실행 중 권한 회수, 복귀. 모두 Fake 워커(유료 호출 0회)."""
import os
import sqlite3
import subprocess
import time
from datetime import date

import pytest

from conftest import ROOT, TASK
from hacknyang import demo_target, policy
from hacknyang.gitops import added_lines, changed_paths, git, head
from test_recovery import count, finish
from test_web import OVERFLOW, chromium, link, needs_browser as br_only  # noqa: F401 — chromium은 픽스처

BASE = (ROOT / "policy.toml").read_text()
VER = policy.parse(BASE).version
TARGET = {"repo": "/r", "protected": ["tests/"], "test_cmd": ["true"]}


def edit(server, old, new, version="t-2"):
    f = server.data.parent / "policy.toml"
    s = f.read_text()
    assert s.count(old) >= 1, old
    f.write_text(s.replace(old, new).replace(f'version = "{VER}"', f'version = "{version}"'))


DENY_SRC = '''
[[rule]]
id = "SEC-FREEZE"
version = 1
category = "security"
kind = "path"
title = "잠근 폴더"
paths = ["src/"]
effect = "deny"
reason = "지금은 바꿀 수 없는 폴더입니다"
next = "잠금이 풀린 뒤 다시 시작하세요"
verify = "자동"

[[rule]]
id = "SEC-DEPS"'''


def freeze(server, version="t-2"):
    edit(server, '\n[[rule]]\nid = "SEC-DEPS"', DENY_SRC, version)


def hnctl(server, *args):
    return subprocess.run([".venv/bin/hnctl", *args], capture_output=True, text=True, cwd=ROOT, env=server.env)


# ── 해석 ──
def test_projects_share_limits_and_differ_only_by_exceptions():
    doc = policy.parse(BASE)
    a, b = (policy.resolve(doc, n, TARGET, date(2026, 12, 20)) for n in ("demo", "demo-b"))
    ra, rb = ({r["id"]: r for r in e.body["rules"]} for e in (a, b))
    assert {i for i in ra if ra[i] != rb[i]} == {"DES-COLOR", "DES-MASCOT"} and a.hash != b.hash
    assert rb["DES-COLOR"]["exception"]["expires"] == "2027-06-30" and rb["DES-MASCOT"]["effect"] == "ask"
    late = policy.resolve(doc, "demo-b", TARGET, date(2027, 7, 1))
    assert {r["id"]: r for r in late.body["rules"]} == ra, "만료된 예외는 공통 규칙으로 돌아간다"
    assert late.hash != b.hash, "만료도 정책 변경이다"
    plain = policy.resolve(doc, "other", TARGET, date(2026, 12, 20))
    assert not [r for r in plain.body["rules"] if r["category"] == "design"], "채택하지 않은 제품에는 디자인 규칙을 강요하지 않는다"
    same = policy.resolve(policy.parse(BASE.replace(VER, "x")), "demo", TARGET, date(2026, 12, 20))
    assert same.hash == a.hash, "버전 이름만 바뀌면 유효 정책은 같다"


@pytest.mark.parametrize("old,new,why", [
    ("schema = 1", "schema = 2", "schema"),
    ("schema = 1", "schema = ", "문법"),
    ("sandbox_mem_mb = 1024", "sandbox_mem_mb = 999999", "범위"),
    ("sandbox_mem_mb = 1024", 'network = "on"', "모르는 설정"),
    ('id = "SEC-CI"', 'id = "SEC-SECRET"', "겹칩니다"),
    ('id = "SEC-CI"', 'id = "SYS-PATH"', "시스템이 씁니다"),
    ('rule = "DES-MASCOT"', 'rule = "SEC-SECRET"', "예외를 허용하지 않는"),
    ('rule = "DES-MASCOT"', 'rule = "SYS-PATH"', "시스템 필수 제한"),
    ('rule = "DES-MASCOT"', 'rule = "NO-SUCH"', "없는 규칙"),
    ('approved_by = "연습 프로젝트 예시"\n', "", "approved_by"),
    ("expires = 2027-06-30\n", "", "expires"),
    ('effect = "ask"\nreason = "B', 'effect = "skip"\nreason = "B', "effect"),
])
def test_bad_documents_are_refused(old, new, why):
    assert old in BASE
    with pytest.raises(policy.PolicyError, match=why):
        policy.parse(BASE.replace(old, new))


def test_color_and_term_checks():
    rules = policy.resolve(policy.parse(BASE), "demo", TARGET, date(2026, 12, 20)).body["rules"]
    lines = enumerate(["a { color: #FFF; background: #1F3A68 }", "b { color: rgb(1, 2, 3) }", "c { color: #ff7a45 } /* 에러 */"], 1)
    got = [(f["rule"], f["line"], f["found"], f["use"]) for f in policy.check_lines(rules, "web/a.css", lines)]
    assert got == [("DES-COLOR", 2, "rgb(1, 2, 3)", ""), ("DES-COLOR", 3, "#ff7a45", ""), ("DES-TERM", 3, "에러", "오류")]
    assert policy.check_lines(rules, "src/a.py", [(1, "#ff7a45 에러")]) == [], "대상 파일이 아니면 보지 않는다"


def test_path_patterns():
    yes = [(".env", ".env"), ("a/b/.env", ".env"), ("a/secrets/k", "secrets/"), ("x/.gitattributes", ".gitattributes"), ("a/b.key", "*.key"),
           ("tests/a/b.py", "/tests/"), ("src/api/v1.py", "src/api/"), ("web/mascot/x.svg", "*mascot*"), ("app/[id]/page.tsx", "/app/[id]/")]
    no = [("src/tests/a.py", "/tests/"), ("a/src/api/v1.py", "src/api/"), ("environment", ".env"), ("my.keys", "*.key")]
    assert [x for x in yes if not policy.matches(x[0], [x[1]])] == [] and [x for x in no if policy.matches(x[0], [x[1]])] == []


def test_checks_cannot_be_dodged_or_stalled(tmp_path):
    """줄바꿈 대신 CR로 숨긴 줄도 보고, 괄호를 닫지 않은 긴 내용에도 멈추지 않는다."""
    repo = demo_target.create(tmp_path / "r")
    base = head(repo)
    (repo / "a.css").write_bytes("a{}\rb{color:#ff7a45}\r@@ -1 +99 @@\n+c{color:#abcdef}\n\xff#123123\n".encode("latin1"))
    git(repo, "add", "-A")
    tree = git(repo, "write-tree")
    lines = added_lines(repo, base, tree, "a.css")
    assert [n for n, _ in lines] == [1, 2, 3]
    rules = policy.resolve(policy.parse(BASE), "demo", TARGET, date(2026, 12, 20)).body["rules"]
    assert [(f["line"], f["found"]) for f in policy.check_lines(rules, "a.css", lines)] == [(1, "#ff7a45"), (2, "#abcdef"), (3, "#123123")]
    for odd in ("rgb(calc(1 + 2) 3 4)", "hsl(" + "1" * 300 + ")", "rgb(var(--x))"):
        assert policy.check_lines(rules, "a.css", [(1, odd)]), odd
    t0 = time.process_time()  # CPU 시간: 보려는 것은 계산량 폭주다. 벽시계는 기계가 바쁘면 걸린다
    policy.check_lines(rules, "a.css", [(1, "rgb(" * 500_000)])
    assert time.process_time() - t0 < 5


# ── 두 프로젝트에 같은 변경 ──
@pytest.fixture
def two(server):
    repo = demo_target.create(server.data.parent / "target-b")
    t = server.data.parent / "targets.toml"
    t.write_text(t.read_text() + t.read_text().replace("[demo]", "[demo-b]").replace(str(server.repo), str(repo)))
    server.repo_b = repo
    return server


def run_theme(server, target, task=None):
    """모든 도구 요청을 승인하며 끝까지 간다. (마지막 상태, 물어본 파일들)"""
    task, asked = task or server.post("/tasks", 201, target=target, task=TASK)["id"], []
    while True:
        t = server.wait(task, lambda t: t["state"] in ("stopped", "failed") or t["state"] == "waiting_approval" and t["pending_approvals"])
        if t["state"] != "waiting_approval" or t["pending_approvals"][0]["kind"] == "final":
            return t, asked
        a = t["pending_approvals"][0]
        asked.append(a["subject"])
        server.post(f"/approvals/{a['id']}/approve")


@pytest.mark.server(scenario="theme_stuck")
def test_same_change_is_judged_per_project(two):
    (a, asked_a), (b, asked_b) = run_theme(two, "demo"), run_theme(two, "demo-b")
    asked_a = list(dict.fromkeys(asked_a))  # 색 위반은 한도까지 다시 고치게 하므로 같은 파일을 여러 번 묻는다
    assert asked_a == ["NOTES.md", "src/textkit/slugify.py", "web/theme.css"], "A: 마스코트는 묻지도 않고 거부"
    assert asked_b == [*asked_a, "web/mascot.svg"], "B: 예외라서 사람에게 묻는다"
    for t in (a, b):
        denied = [e["data"] for e in two.events(t["id"]) if e["kind"] == "tool_result" and not e["data"]["ok"]]
        assert "SEC-SECRET" in denied[-1]["detail"], "공통 제한은 두 프로젝트 모두 같다"
    assert (a["state"], a["reason"]) == ("stopped", "policy_violation") and "#ff7a45" in a["last_error"] and "DES-COLOR" in a["last_error"]
    final = b["pending_approvals"][0]["summary"]
    assert [m["rule"] for m in final["policy"]["manual"]] == ["DES-LOOK"], "자동으로 판단하지 않는 항목은 사람에게"
    two.post(f"/approvals/{b['pending_approvals'][0]['id']}/approve")
    two.wait(b["id"], "succeeded")
    files = changed_paths(two.repo_b, head(two.repo_b), git(two.repo_b, "rev-parse", f"hn-{b['id']}^{{tree}}"))
    assert "web/mascot.svg" in files and ".env" not in files
    assert not (two.data / "worktrees" / a["id"] / "web/mascot.svg").exists() and not (two.data / "worktrees" / a["id"] / ".env").exists()
    assert two.refs(a["id"]) == ([], [])

    # 예상 판정과 실제 판정은 같다(CLI와 API)
    for target, path, want in (("demo", "web/mascot.svg", "deny"), ("demo-b", "web/mascot.svg", "ask"), ("demo-b", ".env", "deny"),
                               ("demo", "tests/x.py", "deny"), ("demo", "../x", "deny"), ("demo", "src/a.py", "ask")):
        j = two.http.post("/policy/explain", json={"target": target, "path": path}).json()
        assert j["verdict"] == want and j["rule"] and j["next"], (target, path)
        out = hnctl(two, "policy", "explain", "--target", target, "--path", path).stdout
        assert {"deny": "거부", "ask": "승인 필요"}[want] in out.splitlines()[0] and j["rule"] in out


# ── 실행 중 권한 회수 ──
def test_revoked_while_waiting_for_a_tool_answer(server):
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/deny", reason="x")
    a = server.pending(task, "tool")
    freeze(server)
    server.post("/policy/apply")
    assert server.get(f"/tasks/{task}")["policy_current"] is False
    server.post(f"/approvals/{a['id']}/approve")           # 사람이 승인해도
    t = server.wait(task, "stopped")
    assert t["reason"] == "policy_changed"
    assert not (server.data / "worktrees" / task / "src/textkit/slugify.py").exists(), "금지된 쓰기는 실행되지 않는다"
    server.post(f"/approvals/{a['id']}/approve", 410)
    server.post(f"/tasks/{task}/resume")
    server.wait(task, lambda t: t["state"] not in ("queued", "running"))
    denied = [e["data"] for e in server.events(task) if e["kind"] == "approval_auto_denied"]
    assert not denied or denied[-1]["rule"] == "SEC-FREEZE"
    assert not (server.data / "worktrees" / task / "src/textkit/slugify.py").exists() and server.refs(task) == ([], [])


def test_revoked_after_the_write_and_approvals_stay_dead(server):
    task = server.new_task()
    final = server.to_final(task)
    freeze(server)
    server.post("/policy/apply")
    server.post(f"/approvals/{final['id']}/approve", 410)  # 웹이든 CLI든 낡은 최종 승인은 쓰이지 않는다
    t = server.wait(task, "stopped")
    assert t["reason"] == "policy_denied" and "SEC-FREEZE" in t["last_error"] and server.refs(task) == ([], [])
    n = next(h["n"] for h in server.get("/policy")["history"] if h["action"] == "initial")
    server.post("/policy/rollback", n=n)
    server.post(f"/tasks/{task}/resume")
    t = server.wait(task, "failed")
    assert t["reason"] == "unapproved_change" and "되살리지" in t["last_error"], "정책을 되돌려도 무효가 된 승인은 그대로"
    assert server.refs(task) == ([], [])


def test_harmless_policy_change_needs_a_new_final_approval(server):
    task = server.new_task()
    final = server.to_final(task)
    edit(server, "sandbox_tasks = 256", "sandbox_tasks = 200")
    server.post("/policy/apply")
    server.post(f"/approvals/{final['id']}/approve", 410)
    new = server.wait(task, lambda t: t["pending_approvals"] and t["pending_approvals"][0]["id"] != final["id"])["pending_approvals"][0]
    assert new["summary"]["tree"] == final["summary"]["tree"] and new["summary"]["policy"]["version"] == "t-2"
    finish(server, task)
    ev = server.events(task)
    assert count(ev, "code_review", "step_started") == 1 and count(ev, "test", "step_started") == 1, "같은 결과물의 시험·검토는 재사용"
    assert count(ev, "policy", "step_started") == 2, "정책 검사만 다시 한다"


@pytest.mark.parametrize("point,reused", [("before_commit_ref", False), ("after_commit_ref", True)])
def test_policy_change_between_crash_and_recovery(server, point, reused):
    """확정 도중 죽은 사이 정책이 바뀌면: 커밋이 이미 있으면 마저 정리하고, 없으면 새로 승인받는다."""
    task = server.new_task()
    final = server.to_final(task)
    server.stop()
    server.start(HN_CRASH_AT=point)
    try:
        server.http.post(f"/approvals/{final['id']}/approve")
    except Exception:
        pass
    server.proc.wait(20)
    server.start()
    edit(server, "sandbox_tasks = 256", "sandbox_tasks = 200")
    server.post("/policy/apply")
    server.post(f"/tasks/{task}/resume")
    if not reused:
        new = server.pending(task, "final")
        assert new["id"] != final["id"] and server.refs(task) == ([], [])
        server.post(f"/approvals/{new['id']}/approve")
    server.wait(task, "succeeded")
    assert [len(x) for x in server.refs(task)] == [1, 1]


# ── 적용과 복귀 ──
def test_failed_apply_keeps_the_last_good_policy(server):
    f = server.data.parent / "policy.toml"
    good, before = f.read_text(), server.get("/policy")["history"]
    f.write_text(good.replace("schema = 1", "schema = oops"))
    assert server.http.post("/policy/apply").status_code == 409
    assert hnctl(server, "policy", "check").returncode == 1
    now = server.get("/policy")
    assert now["history"] == before and now["error"] is None and now["draft"]["error"]
    finish(server, (t := server.new_task(), server.to_final(t))[0])  # 이전 정책으로 계속 동작한다
    f.write_text(good.replace("sandbox_tasks = 256", "sandbox_tasks = 200"))
    assert "이미 쓰였습니다" in server.http.post("/policy/apply").json()["detail"]["message"], "같은 버전 이름에 다른 내용은 거절"
    f.write_text(f.read_text().replace(VER, "v-next"))
    out = hnctl(server, "policy", "check").stdout
    assert "설정 sandbox_tasks: 256 → 200" in out
    assert hnctl(server, "policy", "apply").returncode == 0 and hnctl(server, "policy", "apply").returncode == 0
    assert [h["action"] for h in server.get("/policy")["history"]] == ["apply", "initial"], "같은 내용을 또 적용해도 이력은 하나"
    assert hnctl(server, "policy", "rollback", "1").returncode == 0
    h = server.get("/policy")["history"]
    assert h[0]["action"] == "rollback:1" and h[0]["sha256"] == h[2]["sha256"]


def test_no_policy_no_work(server):
    server.stop()
    for name in ("hacknyang.db", "checkpoints.db", "hacknyang.db-wal", "hacknyang.db-shm"):
        (server.data / name).unlink(missing_ok=True)
    if os.environ.get("HN_TEST_PG") == "1":
        pytest.skip("SQLite 파일로 빈 원장을 만드는 시험")
    (server.data.parent / "policy.toml").unlink()
    server.start()
    r = server.http.post("/tasks", json={"target": "demo", "task": TASK})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "policy_invalid" and server.get("/tasks", target="demo") == []


def test_policy_file_inside_a_target_is_refused(server):
    inside = server.repo / "policy.toml"
    inside.write_text(BASE.replace(VER, "evil"))
    server.stop()
    server.start(HN_POLICY=str(inside))
    assert "대상 저장소 demo 안에" in server.http.post("/policy/apply").json()["detail"]["message"]


def test_only_the_terminal_can_change_policy(server):
    from test_web import session
    c = session(server)
    assert c.get("/policy").status_code == 200 and c.get("/policy/projects/demo").status_code == 200
    for path, body in (("/policy/apply", None), ("/policy/rollback", {"n": 1})):
        r = c.post(path, json=body)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "cli_only", path
    assert len(server.get("/policy")["history"]) == 1


def test_allow_rule_still_leaves_an_approval_record(server):
    edit(server, '\n[[rule]]\nid = "SEC-DEPS"', DENY_SRC.replace('"deny"', '"allow"').replace("SEC-FREEZE", "SEC-OPEN"))
    server.post("/policy/apply")
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/deny", reason="x")
    server.pending(task, "final")                            # src/ 쓰기는 묻지 않고 지나간다
    auto = [a for a in server.get(f"/tasks/{task}/approvals", all=True) if a["subject"].startswith("src/")]
    assert [(a["state"], a["reason"]) for a in auto] == [("approved", "policy:SEC-OPEN")]
    finish(server, task)
    # 자동 허용을 거둬들이면, 사람이 본 적 없는 쓰기로 확정하지 않는다
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/deny", reason="x")
    final = server.pending(task, "final")
    server.post("/policy/rollback", n=1)
    server.post(f"/approvals/{final['id']}/approve", 410)
    assert server.wait(task, "failed")["reason"] == "unapproved_change" and server.refs(task) == ([], [])


def test_effective_limits_reach_the_sandbox(server):
    edit(server, "sandbox_mem_mb = 1024", "sandbox_mem_mb = 300")
    server.post("/policy/apply")
    task = server.new_task()
    server.pending(task, "tool")
    units = subprocess.run(["systemctl", "--user", "list-units", "--type=scope", "--no-legend", "--plain", f"hn-*{task}*"],
                           capture_output=True, text=True).stdout.split()
    out = subprocess.run(["systemctl", "--user", "show", units[0], "-p", "MemoryMax"], capture_output=True, text=True).stdout
    assert out.strip() == f"MemoryMax={300 * 1024 * 1024}"


@br_only
@pytest.mark.server(scenario="theme_stuck")
def test_policy_on_screen(two, chromium):
    """웹의 예상 판정·근거·사람이 확인할 항목. 좁은 화면에서도 넘치지 않는다."""
    p = chromium.page(link(two), width=360, height=740)
    p.see("demo-b")
    p.js("location.hash = '#/p/demo-b'")
    p.see(f"정책 {VER}")
    p.see("공통 디자인")
    for path, want in (("web/mascot.svg", "승인 필요"), (".env", "거부")):
        p.js("document.querySelector('#path').value = ''")
        p.type("#path", path)
        p.click("미리 판정")
        p.see(want)
    p.see("규칙 SEC-SECRET v1")
    p.js("document.querySelector('.sheet > details').open = true")
    p.see("B 제품의 고유 강조색")
    assert p.js(OVERFLOW.replace("WIDTH", "360")) == []
    if out := os.environ.get("HN_SHOT_DIR"):
        p.shot(f"{out}/policy-360.png")
    t, _ = run_theme(two, "demo")
    p.js(f"location.hash = '#/t/{t['id']}'")
    p.see("결과물이 정책을 어깁니다")
    p.see("web/theme.css:1")
    assert p.js(OVERFLOW.replace("WIDTH", "360")) == []
    if out:
        p.shot(f"{out}/violation-360.png")
    t, _ = run_theme(two, "demo-b")
    p.size(1280, 900)
    p.js(f"location.hash = '#/t/{t['id']}'")
    p.see("직접 확인: 화면 확인")
    if out:
        p.shot(f"{out}/final-policy.png")
    assert p.problems() == []


def test_revoked_latest_write_is_not_covered_by_an_older_approval(server):
    """사람 승인 뒤 같은 파일을 자동 허용으로 다시 썼다면, 자동 허용을 거둔 뒤 앞선 승인으로 확정하지 않는다."""
    if os.environ.get("HN_TEST_PG") == "1":
        pytest.skip("SQLite 원장에 직접 상황을 만든다")
    task = server.new_task()
    final = server.to_final(task)
    server.stop()
    with sqlite3.connect(server.data / "hacknyang.db") as db:
        db.row_factory = sqlite3.Row
        row = dict(db.execute("SELECT * FROM approvals WHERE task_id=? AND kind='tool' AND state='approved'", (task,)).fetchone())
        row |= {"id": "later", "state": "void", "reason": "policy_changed", "created_at": "2999-01-01T00:00:00+00:00"}
        db.execute(f"INSERT INTO approvals({','.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))
    server.start()
    server.post(f"/approvals/{server.pending(task, 'final')['id']}/approve")
    assert server.wait(task, "failed")["reason"] == "unapproved_change" and server.refs(task) == ([], [])
