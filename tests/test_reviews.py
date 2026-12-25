"""두 검토 역할: 분리, 병렬·직렬, 실패·상충, 취소, 합류 직전 재시작. 모두 Fake 워커(유료 호출 0회)."""
import time
from datetime import datetime

import pytest

from hacknyang.manager import REVIEWERS, parse_review
from test_recovery import count, finish, no_scopes, scopes, sessions

ROLES = list(REVIEWERS)


def results(server, task):
    return {e["step"]: e["data"] for e in server.events(task) if e["kind"] == "review_result"}


def span(events, role):
    """역할의 실행 구간(세션 시작 ~ 결과 기록)."""
    at = {e["kind"]: datetime.fromisoformat(e["ts"]) for e in events if e["step"] == role}
    return at["started"], at["review_result"]


def test_both_reviews_bind_to_the_approved_tree(server):
    task = server.new_task()
    s = server.to_final(task)["summary"]
    assert [(r["role"], r["verdict"], r["tree"]) for r in s["reviews"]] == [(r, "pass", s["tree"]) for r in ROLES]
    assert s["warnings"] == [] and s["reviews"][0]["findings"][0]["located"] is True
    assert s["reviews"][1]["unverified"], "리뷰어가 확인하지 못한 것도 그대로 보인다"
    finish(server, task)
    ev = server.events(task)
    assert all(count(ev, r, "step_started") == 1 for r in ROLES) and count(ev, "final", "final_approval_requested") == 1
    ids = [sessions(ev, step)[0] for step in ("design", "implement", *ROLES)]
    assert len(set(ids)) == 4, "역할마다 별도 세션"


@pytest.mark.server(scenario="review_probe")
def test_reviewers_cannot_write_or_see_each_other(server):
    task = server.new_task()
    server.to_final(task)
    probes = [e["data"]["text"] for e in server.events(task) if e["data"].get("text", "").startswith("probe")]
    assert probes == ["probe sessions=1 writable=False plan_in_prompt=False"] * 2, \
        "각자 자기 세션만, 읽기 전용 사본만 보고, 구현자의 계획은 받지 않는다"
    assert not (server.data / "worktrees" / task / "review-was-here").exists()


def test_reviews_run_one_at_a_time_by_default(server):
    task = server.new_task()
    server.to_final(task)
    ev = server.events(task)
    (a0, a1), (b0, b1) = sorted(span(ev, r) for r in ROLES)
    assert a1 <= b0, "기본 한도 1: 앞 역할이 끝난 뒤 시작"


@pytest.mark.server(scenario="review_slow", HN_WORKERS="2")
def test_reviews_overlap_with_two_workers(server):
    task = server.new_task()
    a = server.pending(task, "tool")
    server.post(f"/approvals/{a['id']}/deny", reason="x")
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/approve")
    seen = 0
    end = time.time() + 30
    while time.time() < end and server.get(f"/tasks/{task}")["state"] == "running":
        seen = max(seen, sum(any(r in unit for r in ROLES) for unit in scopes(server)))
        time.sleep(0.05)
    assert seen == 2, "두 리뷰 샌드박스가 실제로 동시에 떠 있어야 한다"
    ev = server.events(task)
    (a0, a1), (b0, b1) = (span(ev, r) for r in ROLES)
    assert (min(a1, b1) - max(a0, b0)).total_seconds() > 1
    finish(server, task)
    assert count(server.events(task), "final", "final_approval_requested") == 1, "합류는 한 번"


@pytest.mark.server(scenario="review_conflict")
def test_conflicting_verdicts_reach_the_human(server):
    task = server.new_task()
    final = server.to_final(task)
    s = final["summary"]
    assert [r["verdict"] for r in s["reviews"]] == ["pass", "changes"]
    assert s["warnings"] == ["요구사항 검증: 변경 필요", "두 검토의 판정이 서로 다릅니다"]
    assert server.refs(task) == ([], []), "자동 확정하지 않는다"
    server.post(f"/approvals/{final['id']}/deny", reason="빈 입력 시험 필요")
    assert server.wait(task, "cancelled")["reason"] == "final_rejected"


@pytest.mark.server(scenario="review_error")
def test_one_review_failing_is_recorded_as_unknown(server):
    task = server.new_task()
    s = server.to_final(task)["summary"]
    assert [r["verdict"] for r in s["reviews"]] == ["unknown", "pass"] and s["reviews"][0]["error"] == "runner_exit"
    assert "코드 리뷰: 미확인" in s["warnings"]
    assert server.get(f"/tasks/{task}")["usage"]["by_step"]["code_review"]["cost_unknown"]


@pytest.mark.server(scenario="review_hang", HN_STEP_TIMEOUT="4")
def test_review_timeout_does_not_block_the_other(server):
    task = server.new_task()
    s = server.to_final(task)["summary"]
    assert [r["verdict"] for r in s["reviews"]] == ["unknown", "pass"] and s["reviews"][0]["error"] == "step_timeout"
    assert no_scopes(server)


@pytest.mark.server(scenario="review_garbage")
def test_free_text_praise_is_not_a_pass(server):
    s = server.to_final(server.new_task())["summary"]
    assert s["reviews"][0]["verdict"] == "unknown" and "통과!" in s["reviews"][0]["summary"]


@pytest.mark.server(scenario="review_slow", HN_WORKERS="2")
def test_cancel_during_parallel_reviews(server):
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/deny", reason="x")
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/approve")
    server.wait(task, lambda t: len([s for s in t["steps"] if s["step"] in ROLES and s["session_id"]]) == 2)
    assert server.post(f"/tasks/{task}/cancel")["state"] == "cancelled" and no_scopes(server)
    u = server.get(f"/tasks/{task}")["usage"]["by_step"]
    assert all(u[r] == {"calls": 1, "cost_usd": None, "cost_unknown": True, "tokens": {}, "tokens_unknown": 1} for r in ROLES), "끊긴 두 호출 모두 미확인"
    assert not results(server, task) and server.refs(task) == ([], [])


@pytest.mark.server(scenario="review_slow")
def test_kill_between_reviews_reruns_only_the_unfinished_one(server):
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/deny", reason="x")
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/approve")

    def one_done(t):
        rows = {s["step"]: s for s in t["steps"] if s["step"] in ROLES}
        return len(rows) == 2 and sorted(s["status"] for s in rows.values()) == ["done", "running"] \
            and all(s["session_id"] for s in rows.values())
    rows = {s["step"]: s for s in server.wait(task, one_done)["steps"]}
    done, running = sorted(ROLES, key=lambda r: rows[r]["status"])
    server.kill9()
    server.start()
    server.post(f"/tasks/{task}/resume")
    finish(server, task)
    ev = server.events(task)
    assert count(ev, done, "step_started") == 1, "끝난 역할은 다시 호출하지 않는다"
    assert count(ev, running, "step_started") == 2 and len(set(sessions(ev, running))) == 1, "끊긴 역할만 같은 세션으로"
    assert count(ev, "test", "step_started") == 1 and count(ev, "final", "final_approval_requested") == 1


def test_crash_right_before_join(server):
    server.stop()
    server.start(HN_CRASH_AT="before_join")
    task = server.new_task()
    server.post(f"/approvals/{server.pending(task, 'tool')['id']}/deny", reason="x")
    a = server.pending(task, "tool")
    server.post(f"/approvals/{a['id']}/approve")
    assert server.proc.wait(30) == 137
    server.start()
    assert server.get(f"/tasks/{task}")["reason"] == "server_restart" and len(results(server, task)) == 2
    server.post(f"/tasks/{task}/resume")
    finish(server, task)
    ev = server.events(task)
    assert all(count(ev, r, "step_started") == 1 for r in ROLES)
    assert count(ev, "final", "final_approval_requested") == 1


def test_changed_result_is_reviewed_again_in_new_sessions(server):
    """승인 요청 뒤 결과물이 바뀌면 이전 리뷰를 재사용하지 않는다."""
    task = server.new_task()
    final = server.to_final(task)
    f = server.data / "worktrees" / task / "src/textkit/slugify.py"
    f.write_text(f.read_text() + "\n# 나중에 바뀐 내용\n")
    server.post(f"/approvals/{final['id']}/approve")
    new = server.wait(task, lambda t: t["pending_approvals"] and t["pending_approvals"][0]["id"] != final["id"])
    s = new["pending_approvals"][0]["summary"]
    assert {r["tree"] for r in s["reviews"]} == {s["tree"]} != {final["summary"]["tree"]}
    ev = server.events(task)
    assert all(len(set(sessions(ev, r))) == 2 for r in ROLES)


def test_parse_review_never_invents_a_pass(tmp_path):
    (tmp_path / "a.py").write_text("x")
    ok = parse_review('```json\n{"verdict": "pass", "findings": [{"path": "a.py", "line": 3, "note": "n"}, '
                      '{"path": "../../etc/passwd"}, "자유 문장"]}\n```', tmp_path)
    assert ok["verdict"] == "pass" and [f["located"] for f in ok["findings"]] == [True, False, False]
    assert ok["findings"][0]["line"] == 3 and ok["findings"][2]["note"] == "자유 문장"
    for bad in (None, "", "pass", "{깨진", '{"verdict": "approved"}', '["pass"]', '{"verdict": ["pass"]}'):
        assert parse_review(bad, tmp_path)["verdict"] == "unknown", bad
    for bad in ("{" * 200_000, "{" * 200_000 + "}", '{"a":' * 50_000 + "1" + "}" * 50_000):  # 답 하나로 서버를 붙잡거나 멈추게 하지 못한다
        t = time.process_time()
        assert parse_review(bad, tmp_path)["verdict"] == "unknown" and time.process_time() - t < 0.5, bad[:20]
