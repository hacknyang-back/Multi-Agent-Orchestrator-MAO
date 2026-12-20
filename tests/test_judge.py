"""STEP 4: 통합 판정, 재작업 계획과 한도, 재현 시험, 재시작 대조, 늦은 결과. 모두 Fake 워커(유료 호출 0회)."""
import os

import pytest

from hacknyang import judge, policy
from hacknyang.gitops import git
from hacknyang.ledger import Ledger
from hacknyang.manager import Manager, Stop
from test_policy import edit, hnctl, run_theme
from test_recovery import count, finish
from test_web import OVERFLOW, chromium, link, needs_browser  # noqa: F401 — chromium은 픽스처

OPTS = judge.DEFAULTS


def review(verdict, **f):
    base = {"severity": "high", "path": "a.py", "line": 1, "note": "n", "test": None, "located": True}
    return {"verdict": verdict, "findings": [{**base, **f}] if f or verdict == "changes" else [], "unverified": [], "summary": ""}


def decide(code="pass", req="pass", probe=None, opts=(), used=0, stuck=False, test=None, pol=None, **f):
    reviews = {"code_review": review(code), "req_review": review(req, **f)}
    findings = judge.merge(reviews)
    for x in findings:
        if probe:
            x["probe"] = {"outcome": probe, "output": "out"}
    return judge.decide(test or {"passed": True, "output": "", "remaining": ""}, pol or {"passed": True}, reviews, findings,
                        {**OPTS, **dict(opts)}, used, stuck)


# ── 판정표 ──
def test_decision_table():
    route = lambda **kw: decide(**kw)["route"]  # noqa: E731
    assert route() == "approve"
    # 시험 실패
    bad = {"passed": False, "output": "E assert", "remaining": ""}
    assert route(test=bad) == "rework" and decide(test=bad)["evidence"] == "E assert"
    assert (decide(test=bad, used=2)["route"], decide(test=bad, used=2)["code"]) == ("fail", "rework_limit")
    assert decide(test=bad, used=1, stuck=True)["code"] == "no_progress"
    assert decide(test=bad, opts={"rework_on": []})["code"] == "rework_off"
    # 정책 위반: 고칠 수 있는 것만 재작업, 하나라도 권한 문제면 보류
    v = {"path": "a.css", "line": 1, "found": "x", "reason": "r", "next": "n", "use": "", "rule": "R", "version": 1}
    fixable, hard = {**v, "repair": True}, {**v, "repair": False}
    pol = lambda *vs: {"passed": False, "violations": list(vs), "violation_count": len(vs)}  # noqa: E731
    assert route(pol=pol(fixable)) == "rework"
    assert route(pol=pol(hard)) == route(pol=pol(fixable, hard)) == route(pol=pol(fixable), used=2) == "hold"
    # 검토
    assert route(code="changes", req="changes") == "rework"
    assert route(code="changes", req="changes", used=2) == "ask", "한도를 쓰면 사람에게"
    assert route(code="unknown") == route(code="unknown", req="changes") == "ask", "못 받은 검토는 동의가 아니다"
    assert route(req="changes", located=False) == "ask", "근거 위치가 없는 지적은 재작업 근거가 아니다"
    assert route(code="changes", req="changes", opts={"review_severity": "high"}, severity="high") == "rework"
    low = {"code_review": review("changes", severity="low"), "req_review": review("changes", severity="low")}
    assert judge.decide({"passed": True, "output": ""}, {"passed": True}, low, judge.merge(low), OPTS, 0, False)["route"] == "ask"
    # 엇갈린 검토
    assert route(req="changes") == "ask" and route(req="changes", probe="invalid") == "ask"
    assert route(req="changes", probe="confirmed") == "rework" and route(req="changes", probe="refuted") == "ask"
    assert route(req="changes", opts={"on_conflict": "ask"}) == "ask" and route(req="changes", opts={"on_conflict": "rework"}) == "rework"
    # 앞서 확인된 문제
    left = {"passed": True, "output": "", "remaining": "tab"}
    assert route(test=left) == "rework" and route(test=left, used=2) == "ask"
    assert judge.decide(left, {"passed": True}, None, [], OPTS, 2, False)["route"] == "review", "사람에게 올리기 전에 검토를 채운다"


def test_merge_keeps_sources():
    m = judge.merge({"code_review": review("changes", note="a", severity="low"), "req_review": review("changes", note="b", test="t")})
    assert len(m) == 1 and [(s["role"], s["note"]) for s in m[0]["sources"]] == [("code_review", "a"), ("req_review", "b")]
    assert m[0]["severity"] == "high" and m[0]["tests"] == ["t"]
    m = judge.merge({"code_review": review("pass", test="쉬운 시험"), "req_review": review("changes")})
    assert m[0]["tests"] == [], "통과시킨 검토자의 시험으로 다른 검토자의 지적을 반박하지 않는다"


@pytest.mark.parametrize("old,new", [("max_rework = 2", "max_rework = 9"), ('rework_on = ["test", "policy", "review"]', 'rework_on = ["all"]'),
                                     ('on_conflict = "probe"', 'on_conflict = "ignore"'), ('final_gate = "warn"', "final_gate = true")])
def test_settings_are_bounded(old, new):
    from test_policy import BASE
    assert old in BASE
    with pytest.raises(policy.PolicyError):
        policy.parse(BASE.replace(old, new))


# ── 흐름 ──
def allow_until_final(server, task):
    t, _ = run_theme(server, "demo", task)
    return t


def rounds(ev, kind):
    return [e["data"]["round"] for e in ev if e["kind"] == kind]


@pytest.mark.server(scenario="rework")
def test_first_failure_then_fixed(server):
    """첫 시험 실패 후 수정 성공: 설계는 다시 부르지 않고 수정·시험·검토만."""
    t = allow_until_final(server, task := server.new_task())
    j = t["pending_approvals"][0]["summary"]["judge"]
    assert (j["route"], j["used"], j["limit"]) == ("approve", 1, 2)
    finish(server, task)
    ev = server.events(task)
    assert count(ev, "design", "step_started") == 1 and count(ev, "implement", "step_started") == 2 and count(ev, "test", "step_started") == 2
    assert all(count(ev, r, "step_started") == 1 for r in ("code_review", "req_review")), "실패한 결과물은 검토하지 않는다"
    plan = next(e["data"] for e in ev if e["kind"] == "plan")
    assert (plan["kind"], plan["version"], plan["extra_calls"], plan["files"]) == ("test", 2, 3, ["NOTES.md", "src/textkit/slugify.py"])
    assert plan["steps"][0]["step"] == "design" and plan["steps"][0]["action"] == "reuse" and "assert" in plan["evidence"]
    assert "재작업 1/2" in hnctl(server, "status", task).stdout


@pytest.mark.server(scenario="no_progress")
def test_same_failure_with_same_result_stops_early(server):
    t = allow_until_final(server, task := server.new_task())
    assert (t["state"], t["reason"]) == ("failed", "no_progress") and "assert" in t["last_error"], "남은 문제와 근거"
    ev = server.events(task)
    assert count(ev, "implement", "step_started") == 2, "한도 2회를 다 쓰지 않고 멈춘다"
    assert count(ev, "test", "step_started") == 1 and [e["data"]["from_round"] for e in ev if e["kind"] == "step_reused"] == [0]


@pytest.mark.server(scenario="always_fail")
def test_limit_comes_from_policy_and_survives_restart(server):
    edit(server, "max_rework = 2", "max_rework = 1")
    server.post("/policy/apply")
    task = server.new_task()
    server.wait(task, lambda t: t["pending_approvals"])
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/approve")
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/approve")
    server.wait(task, lambda t: t["pending_approvals"] and t["pending_approvals"][0]["round"] == 1)
    server.kill9()
    server.start()
    server.post(f"/tasks/{task}/resume")
    t = allow_until_final(server, task)
    assert (t["state"], t["reason"]) == ("failed", "rework_limit")
    assert sorted(set(rounds(server.events(task), "test_result"))) == [0, 1], "재시작해도 횟수는 초기화되지 않는다"


@pytest.mark.server(scenario="theme")
def test_repairable_policy_violation_is_reworked(server):
    """색 위반은 근거를 받아 고친다. 정책 위반 상태의 결과물은 검토하지 않는다."""
    t = allow_until_final(server, task := server.new_task())
    s = t["pending_approvals"][0]["summary"]
    assert s["judge"]["used"] == 1 and "#ff7a45" not in s["diff"]
    ev = server.events(task)
    assert [e["data"]["passed"] for e in ev if e["kind"] == "policy_result"] == [False, True]
    plan = next(e["data"] for e in ev if e["kind"] == "plan")
    assert plan["kind"] == "policy" and "DES-COLOR" in plan["evidence"] and count(ev, "code_review", "step_started") == 1


@pytest.mark.server(scenario="theme_stuck")
def test_policy_problem_without_repair_changes_nothing(server):
    """권한 문제로 본 위반은 코드를 다시 고치지 않고 멈춘다(무의미한 수정 0회). 재개해도 그대로다."""
    edit(server, "repair = true\n", "")
    server.post("/policy/apply")
    t = allow_until_final(server, task := server.new_task())
    assert (t["state"], t["reason"]) == ("stopped", "policy_violation")
    server.post(f"/tasks/{task}/resume")
    t = server.wait(task, "stopped")
    ev = server.events(task)
    assert count(ev, "implement", "step_started") == 1 and not [e for e in ev if e["kind"] == "plan"]


# ── 검토의 충돌 ──
@pytest.mark.server(scenario="conflict_fixed")
def test_confirmed_finding_is_fixed_and_rechecked(server):
    t = allow_until_final(server, task := server.new_task())
    ev = server.events(task)
    first, second = [e["data"] for e in ev if e["kind"] == "judge_result"]
    f = first["findings"][0]
    assert first["route"] == "rework" and f["probe"]["outcome"] == "confirmed" and second["route"] == "approve"
    assert {s["role"] for s in f["sources"]} == {"code_review", "req_review"} and f["blocking"], "같은 위치의 지적은 합치고 출처는 남긴다"
    tests = [e["data"] for e in ev if e["kind"] == "test_result"]
    assert [x["related"] for x in tests] == [[], ["refuted"]], "고친 뒤 같은 재현 시험을 다시 돌린다"
    finish(server, task)
    files = git(server.repo, "ls-tree", "-r", "--name-only", f"hn-{task}").split()
    assert "hn_probe_test.py" not in files, "재현 시험은 결과물에 섞이지 않는다"


@pytest.mark.server(scenario="conflict_refuted")
def test_refuted_finding_does_not_touch_the_code(server):
    t = allow_until_final(server, task := server.new_task())
    s = t["pending_approvals"][0]["summary"]
    assert s["judge"]["route"] == "ask" and s["judge"]["used"] == 0 and "나타나지 않았습니다" in s["judge"]["why"]
    assert s["judge"]["unresolved"] == ["req_review: changes"], "재현되지 않아도 반대 의견은 풀린 것이 아니다"
    assert "두 검토의 판정이 서로 다릅니다" in s["warnings"], "그래도 사람에게는 그대로 보인다"
    assert count(server.events(task), "implement", "step_started") == 1
    out = hnctl(server, "approvals", task).stdout
    assert "재현되지 않음" in out and "통합 판정" in out


@pytest.mark.server(scenario="conflict_stuck")
def test_unfixed_finding_ends_with_the_human(server):
    t = allow_until_final(server, task := server.new_task())
    s = t["pending_approvals"][0]["summary"]
    assert s["judge"]["route"] == "ask" and s["judge"]["used"] == 2 and "한도 2회" in s["judge"]["why"] and s["judge"]["unresolved"]
    r = server.http.post(f"/approvals/{t['pending_approvals'][0]['id']}/rework", json={"reason": "다시"})
    assert r.status_code == 409 and "한도" in r.json()["detail"]["message"], "사람의 요청도 같은 한도에 센다"
    assert server.refs(task) == ([], [])


@pytest.mark.server(scenario="review_fix")
def test_agreed_finding_is_reworked(server):
    t = allow_until_final(server, task := server.new_task())
    assert t["pending_approvals"][0]["summary"]["judge"]["used"] == 1
    ev = server.events(task)
    assert all(count(ev, r, "step_started") == 2 for r in ("code_review", "req_review")), "바뀐 결과물은 다시 검토한다"


@pytest.mark.server(scenario="review_vague")
def test_vague_findings_go_to_the_human(server):
    t = allow_until_final(server, task := server.new_task())
    assert t["pending_approvals"][0]["summary"]["judge"]["route"] == "ask" and count(server.events(task), "implement", "step_started") == 1


@pytest.mark.server(scenario="review_error")
def test_strict_gate_blocks_unresolved_results(server):
    edit(server, 'final_gate = "warn"', 'final_gate = "strict"')
    server.post("/policy/apply")
    t = allow_until_final(server, task := server.new_task())
    a = t["pending_approvals"][0]
    assert server.http.post(f"/approvals/{a['id']}/approve").status_code == 409 and server.refs(task) == ([], [])
    server.post(f"/approvals/{a['id']}/deny", reason="x")
    server.wait(task, "cancelled")


# ── 사람의 재작업 요청 ──
def test_human_can_send_it_back(server):
    task = server.new_task()
    final = server.to_final(task)
    url = f"/approvals/{final['id']}/rework"
    assert server.http.post(url, json={"reason": ""}).status_code == 422
    assert hnctl(server, "rework", final["id"], "--reason", "설명을 덧붙여 주세요").returncode == 0
    assert server.post(url, reason="설명을 덧붙여 주세요")["duplicate"]
    server.post(f"/approvals/{final['id']}/approve", 409)
    server.post(f"/approvals/{final['id']}/deny", 409, reason="x")
    t = allow_until_final(server, task)
    new = t["pending_approvals"][0]
    assert new["id"] != final["id"] and new["summary"]["tree"] != final["summary"]["tree"] and new["summary"]["judge"]["used"] == 1
    ev = server.events(task)
    plan = next(e["data"] for e in ev if e["kind"] == "plan")
    assert (plan["kind"], plan["evidence"]) == ("human", "설명을 덧붙여 주세요") and count(ev, "design", "step_started") == 1
    assert any("설명을 덧붙여" in e["data"].get("text", "") for e in ev), "워커가 요청 내용을 받았다"
    finish(server, task)
    assert [len(x) for x in server.refs(task)] == [1, 1]


def test_tool_request_cannot_be_reworked(server):
    a = server.pending(server.new_task(), "tool")
    assert server.http.post(f"/approvals/{a['id']}/rework", json={"reason": "x"}).status_code == 409


# ── 복구 ──
def test_double_resume_keeps_one_flow(server):
    task = server.new_task()
    server.pending(task, "tool")
    server.post(f"/tasks/{task}/pause")
    codes = sorted(server.http.post(f"/tasks/{task}/resume").status_code for _ in range(3))
    assert codes == [200, 409, 409]
    server.to_final(task)
    finish(server, task)
    r = [e["data"] for e in server.events(task) if e["kind"] == "reconciled"]
    assert r[0]["worktree"] and "design#0" in r[0]["reused"] and r[0]["graph_next"] == ["implement"]


def test_moved_branch_is_not_overwritten(server):
    """커밋은 했지만 완료를 적기 전에 죽었고, 그사이 누가 브랜치를 옮겼다: 덮지 않고 멈춘다."""
    task = server.new_task()
    final = server.to_final(task)
    server.stop()
    server.start(HN_CRASH_AT="after_tag_ref")
    try:
        server.http.post(f"/approvals/{final['id']}/approve")
    except Exception:
        pass
    server.proc.wait(20)
    moved = git(server.repo, "rev-parse", "main")
    git(server.repo, "update-ref", f"refs/heads/hn/{task}", moved)
    server.start()
    server.post(f"/tasks/{task}/resume")
    t = server.wait(task, "stopped")
    assert t["reason"] == "git_mismatch" and git(server.repo, "rev-parse", f"hn/{task}") == moved


@pytest.mark.parametrize("state", ["cancelled", "stopped"])
def test_late_result_is_only_recorded(tmp_path, state):
    """취소·중단 뒤 도착한 결과는 이력에만 남고 단계를 끝내거나 Git을 바꾸지 않는다."""
    m = Manager.__new__(Manager)
    m.led = led = Ledger(tmp_path / "l.db")
    with led.tx() as db:
        db.execute("INSERT INTO tasks(id,target,prompt,live,state,base_commit,created_at,updated_at) VALUES('t','demo','p',0,?,'b','','')", (state,))
        db.execute("INSERT INTO step_runs(task_id,step,round,status,attempt,started_at) VALUES('t','code_review',0,'running',1,'')")
    with pytest.raises(Stop, match="late_result"):
        m._step_done("t", "code_review", 0, {"verdict": "pass", "tree": "x"})
    ran = []
    with pytest.raises(Stop, match="late_result"):
        m._effect("t", "commit", {"ref": "r"}, lambda i: ran.append(i))
    assert ran == [] and led.one("SELECT status FROM step_runs")["status"] == "running"
    assert [e["kind"] for e in led.events_after("t")].count("late_result") == 2


# ── 화면 ──
@needs_browser
@pytest.mark.server(scenario="conflict_fixed")
def test_rework_on_screen(server, chromium):  # noqa: F811
    t = allow_until_final(server, task := server.new_task())
    p = chromium.page(link(server, task), width=360, height=740)
    for text in ("이 결과를 확정할까요?", "재작업 1회를 거쳤습니다", "재작업 1/2회", "통합 판정", "엇갈린 지적이 재현 시험으로 확인되었습니다"):
        p.see(text)
    assert p.js(OVERFLOW.replace("WIDTH", "360")) == []
    assert p.js("[...document.querySelectorAll('.ask-box .review strong')].map((x) => x.textContent)") == ["통합 판정", "코드 리뷰", "요구사항 검증"]
    assert p.js(f"!({p.button('고쳐서 다시 (1회 남음)')})"), "사유 없이 다시 고치게 할 수 없다"
    if out := os.environ.get("HN_SHOT_DIR"):
        p.shot(f"{out}/rework-360.png")
        p.size(1280, 900)
        p.shot(f"{out}/rework.png")
    p.type("#reason", "설명을 덧붙여 주세요")
    p.click("고쳐서 다시 (1회 남음)")
    p.see("파일 쓰기를 승인할까요?")
    allow_until_final(server, task)
    p.see("재작업 2/2회")
    p.see("8단계 중 7단계 끝남")
    assert p.js("[...document.querySelectorAll('.act button')].map(b => b.textContent)") == ["승인", "거절"], "한도를 다 쓰면 버튼이 없다"
    p.click("승인")
    p.see("확정된 결과")
    assert "# round 2" in [a for a in server.get(f"/tasks/{task}/approvals", all=True) if a["kind"] == "final"][-1]["summary"]["diff"]
    p.until("document.querySelector('.results > details.sheet pre')?.textContent.includes('# round 2')")  # 열어 둔 화면도 승인한 바로 그 내용을 보여 준다
    assert "앞 회차" not in p.js("document.querySelector('.results').textContent") and p.problems() == []


@needs_browser
@pytest.mark.server(scenario="theme")
def test_repaired_violation_is_shown_as_past(server, chromium):  # noqa: F811
    allow_until_final(server, task := server.new_task())
    p = chromium.page(link(server, task))
    p.see("정책 위반 (앞 회차)")
    assert "시험 통과 (앞 회차)" not in p.text() and p.problems() == []
