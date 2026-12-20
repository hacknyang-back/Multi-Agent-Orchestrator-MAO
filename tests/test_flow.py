"""키 없이 전체 흐름: 설계 → 쓰기 요청 → 거부 → 다른 요청 승인 → 시험 → 최종 승인 → 커밋·태그 1회."""
from hacknyang.gitops import git


def test_demo_flow(server):
    task = server.new_task()
    final = server.to_final(task)
    s = final["summary"]
    assert s["files"] == ["src/textkit/slugify.py"] and s["test"]["passed"] and s["test"]["mode"] == "sandbox"
    assert s["unverified"], "모의 워커임을 미검증 항목으로 밝혀야 한다"
    assert server.refs(task) == ([], []), "최종 승인 전에는 커밋·태그가 없어야 한다"

    server.post(f"/approvals/{final['id']}/approve")
    t = server.wait(task, "succeeded")
    commits, tags = server.refs(task)
    assert len(commits) == 1 and tags == [f"hn-{task}"]
    assert git(server.repo, "rev-parse", f"hn/{task}") == commits[0] == git(server.repo, "rev-parse", f"hn-{task}")
    assert git(server.repo, "rev-parse", f"{commits[0]}^{{tree}}") == s["tree"], "커밋은 승인된 결과물 그대로"
    files = git(server.repo, "ls-tree", "-r", "--name-only", commits[0]).split()
    assert "src/textkit/slugify.py" in files and "NOTES.md" not in files, "거부한 파일은 결과에 없어야 한다"
    assert git(server.repo, "rev-parse", "main") != commits[0], "main에는 자동 병합하지 않는다"

    ev = server.events(task)
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1))
    kinds = [(e["step"], e["kind"]) for e in ev]
    assert kinds.count(("design", "step_started")) == 1 and kinds.count(("implement", "step_started")) == 1
    assert any(e["kind"] == "message" and "거부 사유 수신: 선택 파일 제외" in e["data"]["text"] for e in ev)
    # 사용량: 모의 표시, 비용은 세션 누적값의 마지막 값만 세션별 합산(설계·구현·리뷰 둘, 각 0.01)
    assert t["usage"]["sources"] == ["mock"] and t["usage"]["calls"] == 4 and t["usage"]["cost_usd"] == 0.04
    assert not (server.data / "worktrees" / task).exists(), "끝난 작업의 작업 폴더는 정리"
