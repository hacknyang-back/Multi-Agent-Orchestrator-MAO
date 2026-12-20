"""고장 복구 시험. 전용 시험 서버만 강제 종료한다. 모두 Fake 워커(유료 호출 0회)."""
import subprocess
import sys
import time

import pytest

from conftest import ROOT, free_port
from hacknyang.gitops import git


def scopes(server):
    inst = (server.data / "instance_id").read_text().strip()
    out = subprocess.run(["systemctl", "--user", "list-units", "--type=scope", "--no-legend", "--plain",
                          f"hn-{inst}-*"], capture_output=True, text=True).stdout
    return [line.split()[0] for line in out.splitlines() if line.split()]


def no_scopes(server):
    for _ in range(40):
        if not scopes(server):
            return True
        time.sleep(0.05)
    return False


def count(events, step, kind):
    return sum(1 for e in events if e["step"] == step and e["kind"] == kind)


def sessions(events, step):
    return [e["data"]["session_id"] for e in events if e["step"] == step and e["kind"] == "started"]


def finish(server, task):
    final = server.pending(task, "final")
    server.post(f"/approvals/{final['id']}/approve")
    server.wait(task, "succeeded")
    commits, tags = server.refs(task)
    assert len(commits) == 1 and len(tags) == 1, "커밋·태그는 정확히 한 번"
    return commits[0]


def test_kill_during_tool_approval_resumes_same_session(server):
    """구현 중(SDK 도구 응답 대기) 서버 비정상 종료 → 같은 세션에서 이어가고 설계는 반복하지 않는다."""
    task = server.new_task()
    a = server.pending(task, "tool")
    server.post(f"/approvals/{a['id']}/deny", reason="선택 파일 제외")
    old = server.pending(task, "tool")
    assert scopes(server), "워커 샌드박스가 떠 있어야 한다"
    server.kill9()
    assert no_scopes(server), "서버가 죽으면 샌드박스도 함께 끝난다"

    server.start()
    t = server.get(f"/tasks/{task}")
    assert (t["state"], t["reason"]) == ("stopped", "server_restart") and not t["pending_approvals"]
    server.post(f"/approvals/{old['id']}/approve", 410)  # 사라진 콜백의 과거 요청은 재사용 불가
    assert not (server.data / "worktrees" / task / "src/textkit/slugify.py").exists()

    server.post(f"/tasks/{task}/resume")
    new = server.pending(task, "tool")
    assert new["id"] != old["id"] and new["subject"] == "src/textkit/slugify.py", "거부했던 NOTES.md는 다시 묻지 않는다"
    server.post(f"/approvals/{new['id']}/approve")
    finish(server, task)

    ev = server.events(task)
    impl = sessions(ev, "implement")
    assert len(impl) == 2 and impl[0] == impl[1], "재개 후에도 같은 공급자 세션"
    assert [e["data"]["resumed"] for e in ev if e["step"] == "implement" and e["kind"] == "started"] == [False, True]
    assert any("세션 복원: 이전 맥락" in e["data"].get("text", "") for e in ev), "이전 맥락 확인"
    assert count(ev, "design", "step_started") == 1, "설계 실행은 1회"
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1)), "재시작 뒤에도 seq 연속"
    u = server.get(f"/tasks/{task}")["usage"]
    assert u["cost_unknown"] and "interrupted" in u["sources"] and u["calls"] == 5, \
        "서버와 함께 죽은 호출은 0이 아니라 미확인으로 남는다(설계 1 + 중단 1 + 재개 1 + 리뷰 2)"
    assert max(e["attempt"] for e in ev) == 3, "시작·재개·최종 승인 뒤 실행이 각각 별도 시도"


def test_kill_while_waiting_final_approval(server):
    """최종 승인 대기 중 재시작 → 기존 요청을 그대로 승인해 한 번만 확정."""
    task = server.new_task()
    final = server.to_final(task)
    server.kill9()
    server.start()
    t = server.get(f"/tasks/{task}")
    assert t["state"] == "waiting_approval" and t["pending_approvals"][0]["id"] == final["id"]
    assert not scopes(server), "실행 중인 샌드박스가 없어도 정상"
    finish(server, task)
    ev = server.events(task)
    assert count(ev, "design", "step_started") == 1 and count(ev, "implement", "step_started") == 1
    assert count(ev, "test", "step_started") == 1


@pytest.mark.parametrize("point", ["after_decision", "before_commit_ref", "after_commit_ref", "after_tag_ref"])
def test_crash_around_git_side_effects(server, point):
    """최종 승인 저장 직후·Git 작업 도중 장애 → 재승인 없이 남은 동작만 복구, 중복 커밋·태그 없음."""
    task = server.new_task()
    final = server.to_final(task)
    server.stop()
    server.start(HN_CRASH_AT=point)
    try:
        server.http.post(f"/approvals/{final['id']}/approve")
    except Exception:
        pass  # 서버가 응답 전에 죽을 수 있다
    server.proc.wait(20)
    assert server.proc.returncode == 137

    server.start()
    t = server.get(f"/tasks/{task}")
    assert (t["state"], t["reason"]) == ("stopped", "server_restart")
    server.post(f"/tasks/{task}/resume")
    server.wait(task, "succeeded")
    commits, tags = server.refs(task)
    assert len(commits) == 1 and len(tags) == 1
    assert git(server.repo, "rev-parse", f"hn-{task}") == commits[0]
    finals = [a for a in server.get(f"/tasks/{task}/approvals", all=True) if a["kind"] == "final"]
    assert [a["state"] for a in finals] == ["approved"], "재승인을 요구하지 않는다"
    assert git(server.repo, "rev-parse", f"{commits[0]}^{{tree}}") == final["summary"]["tree"]


def test_git_ambiguity_stops_instead_of_overwriting(server):
    """브랜치가 이미 다른 커밋을 가리키면 덮어쓰지 않고 멈춘다."""
    task = server.new_task()
    final = server.to_final(task)
    git(server.repo, "branch", f"hn/{task}", "main")  # 누군가 같은 이름의 브랜치를 먼저 만든 상황
    server.post(f"/approvals/{final['id']}/approve")
    t = server.wait(task, "stopped")
    assert t["reason"] == "git_error" and "덮어쓰지 않고" in t["last_error"]
    assert git(server.repo, "rev-parse", f"hn/{task}") == git(server.repo, "rev-parse", "main")
    assert server.refs(task)[1] == []


def test_pause_and_resume(server):
    task = server.new_task()
    old = server.pending(task, "tool")
    t = server.post(f"/tasks/{task}/pause")
    assert (t["state"], t["reason"]) == ("stopped", "user_pause") and no_scopes(server)
    server.post(f"/approvals/{old['id']}/approve", 410)
    server.post(f"/tasks/{task}/pause", 409)  # 이미 멈춘 작업
    server.post(f"/tasks/{task}/resume")
    server.to_final(task)
    finish(server, task)
    ev = server.events(task)
    impl = sessions(ev, "implement")
    assert impl[0] == impl[-1] and count(ev, "design", "step_started") == 1
    interrupted = [e for e in ev if e["kind"] == "usage" and e["data"]["source"] == "interrupted"]
    assert len(interrupted) == 1 and interrupted[0]["data"]["cost_usd"] is None, "pause로 끊긴 호출 1건만 미확인"


def test_cancel_is_final(server):
    task = server.new_task()
    a = server.pending(task, "tool")
    t = server.post(f"/tasks/{task}/cancel")
    assert t["state"] == "cancelled" and no_scopes(server)
    assert not (server.data / "worktrees" / task).exists(), "이 작업이 만든 작업 폴더만 정리"
    server.post(f"/tasks/{task}/resume", 409)
    server.post(f"/tasks/{task}/cancel", 409)
    server.post(f"/approvals/{a['id']}/approve", 410)
    assert server.refs(task) == ([], [])
    assert git(server.repo, "status", "--porcelain") == "", "연습 저장소 본체는 그대로"


def test_final_denial_ends_without_commit(server):
    task = server.new_task()
    final = server.to_final(task)
    server.post(f"/approvals/{final['id']}/deny", reason="이번에는 반영하지 않음")
    t = server.wait(task, "cancelled")
    assert t["reason"] == "final_rejected" and server.refs(task) == ([], [])


@pytest.mark.server(HN_APPROVAL_TTL="1")
def test_approval_expiry_denies_and_stops(server):
    task = server.new_task()
    a = server.pending(task, "tool")
    t = server.wait(task, "stopped")
    assert t["reason"] == "approval_timeout"
    assert not (server.data / "worktrees" / task / "NOTES.md").exists(), "만료는 거부로 처리되어 파일이 바뀌지 않는다"
    server.post(f"/approvals/{a['id']}/approve", 410)
    states = {x["id"]: x["state"] for x in server.get(f"/tasks/{task}/approvals", all=True)}
    assert states[a["id"]] == "expired"


def test_duplicate_and_conflicting_decisions(server):
    task = server.new_task()
    a = server.pending(task, "tool")
    assert server.post(f"/approvals/{a['id']}/deny", reason="x")["duplicate"] is False
    assert server.post(f"/approvals/{a['id']}/deny", reason="x")["duplicate"] is True  # 중복 요청
    server.post(f"/approvals/{a['id']}/approve", 409)  # 이미 반대로 결정됨
    server.post("/approvals/nope/approve", 404)


@pytest.mark.server(scenario="rework")
def test_rework_passes_failure_evidence_only(server):
    task = server.new_task()
    for expected in ["NOTES.md", "src/textkit/slugify.py", "src/textkit/slugify.py"]:
        a = server.pending(task, "tool")
        assert a["subject"] == expected
        server.post(f"/approvals/{a['id']}/approve")
    final = server.pending(task, "final")
    assert final["summary"]["files"] == ["NOTES.md", "src/textkit/slugify.py"]
    finish(server, task)
    ev = server.events(task)
    tests = [e["data"]["passed"] for e in ev if e["kind"] == "test_result"]
    assert tests == [False, True], "시험 통과 전에는 확정 요청이 없다"
    assert count(ev, "implement", "step_started") == 2 and len(set(sessions(ev, "implement"))) == 1
    assert any(e["data"].get("text", "").startswith("실패 근거 수신:") for e in ev)
    u = server.get(f"/tasks/{task}")["usage"]
    # 설계 0.01 + 구현 세션 누적 0.02 + 리뷰 0.01씩. 구현을 단순 합산(0.01+0.02)하면 이중 집계다.
    assert u["calls"] == 5 and round(u["cost_usd"], 4) == 0.05 and u["tokens"]["input_tokens"] == 6000
    assert round(u["by_step"]["implement"]["cost_usd"], 4) == 0.02


@pytest.mark.server(scenario="always_fail")
def test_rework_limit(server):
    task = server.new_task()
    while True:
        t = server.wait(task, lambda t: t["state"] in ("waiting_approval", "failed"))
        if t["state"] == "failed":
            break
        assert t["pending_approvals"][0]["kind"] == "tool", "시험이 실패하는 한 최종 승인 요청은 없다"
        server.post(f"/approvals/{t['pending_approvals'][0]['id']}/approve")
    assert t["reason"] == "rework_limit"
    ev = server.events(task)
    assert count(ev, "implement", "step_started") == 3, "최초 구현 + 재작업 2회"
    assert server.refs(task) == ([], [])


def test_one_worker_at_a_time_and_single_resume(server):
    a, b = server.new_task(), server.new_task()
    server.pending(a, "tool")
    assert server.get(f"/tasks/{b}")["state"] == "queued", "동시 워커는 1개"
    server.post(f"/tasks/{a}/pause")
    server.pending(b, "tool")
    r1 = server.http.post(f"/tasks/{a}/resume")
    r2 = server.http.post(f"/tasks/{a}/resume")
    assert sorted([r1.status_code, r2.status_code]) == [200, 409], "같은 작업의 실행권은 하나"
    server.post(f"/tasks/{b}/cancel")
    server.to_final(a)


def test_tamper_after_approval_request_forces_retest_and_new_approval(server):
    task = server.new_task()
    final = server.to_final(task)
    f = server.data / "worktrees" / task / "src/textkit/slugify.py"
    f.write_text(f.read_text() + "\n# 승인 요청 뒤에 바뀐 내용\n")
    server.post(f"/approvals/{final['id']}/approve")
    new = server.wait(task, lambda t: t["state"] == "waiting_approval" and t["pending_approvals"]
                      and t["pending_approvals"][0]["id"] != final["id"])["pending_approvals"][0]
    assert new["summary"]["tree"] != final["summary"]["tree"]
    assert server.refs(task) == ([], []), "바뀐 결과물은 이전 승인으로 확정되지 않는다"
    commit = finish(server, task)
    assert git(server.repo, "rev-parse", f"{commit}^{{tree}}") == new["summary"]["tree"]
    ev = server.events(task)
    assert count(ev, None, "result_changed") == 1 and count(ev, "test", "step_started") == 2


def test_unapproved_file_fails_task(server):
    task = server.new_task()
    final = server.to_final(task)
    (server.data / "worktrees" / task / "tests" / "test_slugify.py").write_text("def test_ok():\n    pass\n")
    server.post(f"/approvals/{final['id']}/approve")
    t = server.wait(task, "failed")
    assert t["reason"] == "unapproved_change" and "tests/test_slugify.py" in t["last_error"]
    assert server.refs(task) == ([], [])


@pytest.mark.server(scenario="hostile")
def test_host_denies_bad_requests_from_a_compromised_runner(server):
    """러너가 정책을 건너뛰고 물어 와도, 호스트는 폴더 밖·제어 문자·보호 경로를 사람에게 묻지 않고 거부한다."""
    task = server.new_task()
    a = server.pending(task, "tool")
    assert a["subject"] == "NOTES.md", "나쁜 요청 4건은 승인 대기열에 오르지 않는다"
    ev = server.events(task)
    assert count(ev, "implement", "approval_auto_denied") == 4
    assert [e["data"]["text"] for e in ev if e["kind"] == "message" and "호스트 응답" in e["data"]["text"]] == \
        ["호스트 응답: deny"] * 4
    assert len(server.get(f"/tasks/{task}/approvals", all=True)) == 1
    assert not (server.data / "worktrees" / "escape.txt").exists()


def test_second_server_on_same_data_dir_refuses_and_disturbs_nothing(server):
    task = server.new_task()
    a = server.pending(task, "tool")
    before = scopes(server)
    second = subprocess.run([sys.executable, "-m", "hacknyang.api"], cwd=ROOT, capture_output=True, text=True,
                            timeout=60, env={**server.env, "HN_PORT": str(free_port())})
    assert second.returncode != 0 and "이미 실행 중" in second.stderr
    assert scopes(server) == before and server.get(f"/tasks/{task}")["state"] == "waiting_approval"
    server.post(f"/approvals/{a['id']}/approve")  # 첫 서버의 워커와 승인 콜백이 살아 있다


def test_ledger_mismatch_is_recorded_not_overwritten(server):
    """원장에는 진행 기록이 있는데 작업 폴더·세션이 사라진 경우: 새로 만들지 않고 멈춘다."""
    task = server.new_task()
    server.pending(task, "tool")
    server.post(f"/tasks/{task}/pause")
    for f in (server.data / "sessions" / task).glob("fake-*.json"):
        f.unlink()
    server.post(f"/tasks/{task}/resume")
    t = server.wait(task, "stopped")
    assert t["reason"] == "session_missing", "세션 복원 실패 시 새 세션을 몰래 시작하지 않는다"

    git(server.repo, "worktree", "remove", "--force", str(server.data / "worktrees" / task))
    server.post(f"/tasks/{task}/resume")
    t = server.wait(task, "stopped")
    assert t["reason"] == "worktree_missing"
