"""단계별 시연. evidence.py가 임시 폴더의 별도 서버에서 실행하고 기대값·실제값을 증거로 남긴다. STEP 7만 실제 CLI를 로컬 스텁에 붙인다."""
import json
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from conftest import ROOT, TASK, Server
from hacknyang import compare, demo_target

MOCK = "실제 엔진·Git·격리 / 모의 워커"


@contextmanager
def instance(log, scenario="demo", two=False, **env):
    tmp = Path(tempfile.mkdtemp(prefix="hndemo"))
    s = Server(tmp, scenario, **env)
    if two:
        s.repo_b = demo_target.create(tmp / "target-b")
        t = tmp / "targets.toml"
        t.write_text(t.read_text() + t.read_text().replace("[demo]", "[demo-b]").replace(str(s.repo), str(s.repo_b)))

    def hnctl(*args):
        p = subprocess.run([".venv/bin/hnctl", *args], capture_output=True, text=True, cwd=ROOT, env=s.env)
        log.append(f"$ hnctl {' '.join(args)}\n{p.stdout}{p.stderr}")
        return p
    s.hnctl = hnctl
    try:
        yield s
    finally:
        s.stop()
        shutil.rmtree(tmp)


def step3(check, log, out):
    from test_policy import edit, freeze, run_theme
    with instance(log, "theme_stuck", two=True) as s:
        (a, asked_a), (b, asked_b) = run_theme(s, "demo"), run_theme(s, "demo-b")
        check("같은 변경: 사람에게 물은 파일의 차이(A에는 없고 B에만)", ["web/mascot.svg"], [f for f in asked_b if f not in asked_a], MOCK)
        check("A: 공통 토큰에 없는 색 → 확정 전에 멈춤", ("stopped", "policy_violation"), (a["state"], a["reason"]), MOCK)
        check("B: 허용된 예외 → 최종 승인까지 진행", ("waiting_approval", "final"), (b["state"], b["pending_approvals"][0]["kind"]), MOCK)
        for t in (a, b):
            denied = [e["data"]["detail"] for e in s.events(t["id"]) if e["kind"] == "tool_result" and not e["data"]["ok"]]
            check(f"{t['target']}: 비밀값 파일은 거부, 실제 파일 없음", (True, False),
                  ("SEC-SECRET" in denied[-1], (s.data / "worktrees" / t["id"] / ".env").exists()), MOCK)
        s.hnctl("status", a["id"])
        s.hnctl("policy", "show", "--target", "demo-b")
        rows = []
        for target, path in (("demo", "web/mascot.svg"), ("demo-b", "web/mascot.svg"), ("demo", ".env"), ("demo-b", ".env"),
                             ("demo", "tests/x.py"), ("demo-b", "src/a.py")):
            cli = s.hnctl("policy", "explain", "--target", target, "--path", path).stdout.splitlines()[0]
            api = s.http.post("/policy/explain", json={"target": target, "path": path}).json()
            rows.append({"target": target, "path": path, "cli": cli, "verdict": api["verdict"], "rule": api["rule"]})
        (out / "policy-explain.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
        check("예상 판정 A/B", ["deny", "ask", "deny", "deny", "deny", "ask"], [r["verdict"] for r in rows], "실제")
        (out / "policy-effective.json").write_text(json.dumps(
            {t: s.get(f"/policy/projects/{t}") for t in ("demo", "demo-b")}, ensure_ascii=False, indent=1))
    with instance(log) as s:
        f = s.data.parent / "policy.toml"
        good = f.read_text()
        f.write_text(good.replace("schema = 1", "schema = oops"))
        check("잘못된 정책 적용 거절, 이전 정책 유지", (1, None), (s.hnctl("policy", "apply").returncode, s.get("/policy")["error"]), "실제")
        f.write_text(good)
        task = s.new_task()
        final = s.to_final(task)
        freeze(s)
        s.hnctl("policy", "check")
        s.hnctl("policy", "apply")
        check("정책이 바뀐 뒤 낡은 최종 승인", True, "stale_approval" in s.hnctl("approve", final["id"]).stderr, MOCK)
        t = s.wait(task, "stopped")
        check("회수된 경로가 든 결과물은 확정하지 않음", ("policy_denied", ([], [])), (t["reason"], s.refs(task)), "실제 Git")
        s.hnctl("policy", "rollback", "1")
        s.hnctl("policy", "history")
        s.hnctl("resume", task)
        check("정책을 되돌려도 무효가 된 승인은 되살아나지 않음", ("unapproved_change", ([], [])),
              (s.wait(task, "failed")["reason"], s.refs(task)), "실제 Git")
        task = s.new_task()
        final = s.to_final(task)
        s.hnctl("approve", final["id"])
        s.wait(task, "succeeded")
        check("복귀한 정책으로 새 작업 확정", [1, 1], [len(x) for x in s.refs(task)], "실제 Git")
        task = s.new_task()
        s.post(f"/approvals/{s.pending(task, 'tool')['id']}/deny", reason="x")
        ask = s.pending(task, "tool")
        f.write_text(good)
        edit(s, "sandbox_tasks = 256", "sandbox_tasks = 200", "t-3")
        s.hnctl("policy", "apply")
        s.hnctl("approve", ask["id"])
        t = s.wait(task, "stopped")
        check("승인을 기다리는 동안 정책 변경 → 승인해도 쓰지 않음", ("policy_changed", False),
              (t["reason"], (s.data / "worktrees" / task / "src/textkit/slugify.py").exists()), MOCK)


def _run(s, target="demo"):
    from test_policy import run_theme
    t, _ = run_theme(s, target)
    return t, s.events(t["id"])


def _steps(ev, step):
    return sum(e["kind"] == "step_started" and e["step"] == step for e in ev)


def step4(check, log, out):
    paths = {}

    def keep(name, t, ev):
        paths[name] = {"state": t["state"], "reason": t["reason"],
                       "order": [f"{e['step']}#{e['data']['round']}" + (" (재사용)" if e["kind"] == "step_reused" else "")
                                 for e in ev if e["kind"] in ("step_started", "step_reused")],
                       "worker_calls": t["usage"]["calls"], "reworks": _steps(ev, "plan")}

    with instance(log, "rework") as s:
        t, ev = _run(s)
        keep("첫 시험 실패 후 수정 성공", t, ev)
        check("첫 시험 실패 → 수정: 설계·구현·시험·검토 실행 횟수", [1, 2, 2, 1, 1],
              [_steps(ev, x) for x in ("design", "implement", "test", "code_review", "req_review")], MOCK)
        s.hnctl("approve", t["pending_approvals"][0]["id"])
        s.wait(t["id"], "succeeded")
        s.hnctl("status", t["id"])
    with instance(log, "no_progress") as s:
        t, ev = _run(s)
        keep("같은 실패 반복", t, ev)
        check("같은 실패와 같은 결과 → 조기 중단", ("failed", "no_progress", 2), (t["state"], t["reason"], _steps(ev, "implement")), MOCK)
    with instance(log, "always_fail") as s:
        t, ev = _run(s)
        keep("한도 소진", t, ev)
        check("재작업 한도 2회 소진", ("failed", "rework_limit", 3), (t["state"], t["reason"], _steps(ev, "implement")), MOCK)
    for name, scenario, want in (("상충 → 재현 시험으로 확인 → 수정", "conflict_fixed", ("approve", 1)),
                                 ("상충 → 재현되지 않음", "conflict_refuted", ("ask", 0)),
                                 ("상충 → 가릴 수 없음", "review_conflict", ("ask", 0)),
                                 ("한 검토를 받지 못함", "review_error", ("ask", 0)),
                                 ("확인된 문제를 끝내 못 고침", "conflict_stuck", ("ask", 2))):
        with instance(log, scenario) as s:
            t, ev = _run(s)
            keep(name, t, ev)
            j = t["pending_approvals"][0]["summary"]["judge"]
            check(f"{name}: 판정과 재작업 횟수", want, (j["route"], j["used"]), MOCK)
            s.hnctl("approvals", t["id"])
    with instance(log, "review_slow") as s:
        task = s.new_task()
        s.post(f"/approvals/{s.pending(task, 'tool')['id']}/deny", reason="x")
        s.post(f"/approvals/{s.pending(task, 'tool')['id']}/approve")
        s.wait(task, lambda t: sorted(x["status"] for x in t["steps"] if x["step"].endswith("_review")) == ["done", "running"])
        s.kill9()
        s.start()
        s.hnctl("resume", task)
        final = s.pending(task, "final")
        ev = s.events(task)
        keep("한 검토 완료 직후 강제 종료", s.get(f"/tasks/{task}"), ev)
        check("한 검토 완료 직후 강제 종료: 끝난 쪽 1회, 끊긴 쪽만 다시", [1, 2],
              sorted(_steps(ev, x) for x in ("code_review", "req_review")), "실제 프로세스 종료 / 모의 워커")
        s.hnctl("rework", final["id"], "--reason", "설명을 덧붙여 주세요")
        check("사람의 재작업 요청 뒤 낡은 승인 거절", 1, s.hnctl("approve", final["id"]).returncode, MOCK)
        s.hnctl("cancel", task)
        check("취소 뒤 커밋·태그 없음", ([], []), s.refs(task), "실제 Git")
    (out / "paths.json").write_text(json.dumps(paths, ensure_ascii=False, indent=1))


def step5(check, log, out):
    from test_audit import done, move_branch, same_totals, statuses
    from test_policy import edit
    keep = out / "evidence-sample"
    with instance(log) as s:
        task = done(s)
        t = s.get(f"/tasks/{task}")
        s.hnctl("status", task)
        s.hnctl("evidence", task)
        check("작업 합계와 호출 표의 합계 일치(모의 4회)", (4, 0.04, True), (t["usage"]["calls"], t["usage"]["cost_usd"], same_totals(s, task)), MOCK)
        m = t["metrics"]
        check("경과 시간 = 실행 + 승인 대기 + 멈춤 + 순서 대기(오차 0.5초 이내)", True,
              abs(m["elapsed_s"] - m["active_s"] - m["approval_wait_s"] - m["stopped_s"] - m["queued_s"]) < 0.5, "실제 시각 / 모의 워커")
        shutil.copytree(s.data / "evidence" / task, keep)
        e = s.get(f"/tasks/{task}/evidence")
        check("확정 직후: 모의 검토는 미검증, 릴리스 준비 안 됨", ("unverified", False), (statuses(e)["review"], e["ready"]), "실제 Git·원장")
        move_branch(s, task)
        s.hnctl("evidence", task)
        e = s.get(f"/tasks/{task}/evidence")
        check("확정한 뒤 브랜치를 고침 → 시험·정책·승인이 평가 후 변경", ["changed"] * 3, [statuses(e)[k] for k in ("test", "policy", "approval")], "실제 Git")
        s.hnctl("verify", task)
        v = s.get("/tasks", target="demo")[0]["id"]
        s.hnctl("approve", s.pending(v, "final")["id"])
        s.wait(v, "succeeded")
        s.hnctl("evidence", task)
        e = s.get(f"/tasks/{task}/evidence")
        check("새 검증을 마치면 해제", (v, "pass"), (e["verified_by"], statuses(e)["test"]), "실제 Git")
        other = s.data / "evidence" / v / "manifest.json"
        a = done(s)
        shutil.copy(other, s.data / "evidence" / a / "manifest.json")
        s.hnctl("evidence", a)
        check("다른 결과물의 증거를 연결 → 평가 후 변경", "changed", statuses(s.get(f"/tasks/{a}/evidence"))["evidence"], "실제")
        check("증거 파일에 비밀값 형태 없음", False, any(x in p.read_text() for p in keep.iterdir() for x in ("sk-ant-", "ghp_", "PRIVATE KEY")), "실제")
        (out / "compare-template.json").write_text(json.dumps(compare.TEMPLATE, ensure_ascii=False, indent=1))
    with instance(log, "always_fail") as s:
        edit(s, "budget_usd = 1.0 ", "budget_usd = 0.03 ")
        s.hnctl("policy", "apply")
        t, ev = _run(s)
        s.hnctl("status", t["id"])
        s.hnctl("resume", t["id"])
        t = s.wait(t["id"], "stopped")
        check("예산 소진 → 멈춤, 재개해도 새 호출 0회, 경보 1회", ("budget_exhausted", 3, 1),
              (t["reason"], t["usage"]["calls"], sum(e["kind"] == "budget_alert" for e in s.events(t["id"]))), MOCK)


def step6(check, log, out):
    from test_audit import done, statuses
    from test_remote import outside, plan, until
    kind = "모의 원격(외부 호출 0회) / 실제 Git·원장"

    def go(s):
        task = done(s)
        r = plan(s, task)
        s.hnctl("remote", "list", task)
        s.hnctl("remote", "approve", r["id"])
        return task, r["id"]
    with instance(log) as s:
        task, rid = go(s)
        r = until(s, task, "passed")
        s.hnctl("remote", "list", task)
        s.hnctl("evidence", task)
        check("정상: 한 번 보내고 결과까지 확인", (1, "7001", 2), (outside(s)["dispatches"], r["external_id"], len(r["result"]["files"])), kind)
        check("모의 통과는 검증 근거로 쓰지 않음", "unverified", statuses(s.get(f"/tasks/{task}/evidence"))["remote"], kind)
        (out / "contract-sample.json").write_text(json.dumps(r["contract"], ensure_ascii=False, indent=1))
        (out / "result-sample.json").write_text(json.dumps(r["result"], ensure_ascii=False, indent=1))
    for scenario, state, reason in (("build_fail", "failed", "build_failed"), ("test_fail", "failed", "test_failed"), ("other_commit", "rejected", "mismatch"),
                                    ("missing_output", "rejected", "mismatch"), ("tampered", "rejected", "mismatch"), ("lost_late", "passed", None),
                                    ("lost_never", "unknown", "not_found"), ("reorder", "passed", None)):
        with instance(log, HN_REMOTE_SCENARIO=scenario) as s:
            task, _ = go(s)
            r = until(s, task, "passed", "failed", "rejected", "unknown")
            s.hnctl("remote", "list", task)
            check(f"원격 시나리오 {scenario}", (state, reason, 1), (r["state"], r["reason"], outside(s)["dispatches"]), kind)
    with instance(log, HN_REMOTE_SCENARIO="slow") as s:
        task, rid = go(s)
        before = until(s, task, "running")["external_id"]
        s.kill9()
        s.start()
        check("서버를 강제로 죽였다 켜도 같은 외부 실행을 추적", (before, 1), (until(s, task, "running")["external_id"], outside(s)["dispatches"]), kind)
        s.hnctl("remote", "cancel", rid)
        until(s, task, "cancelled")
        s.hnctl("remote", "list", task)
        steps = [e["data"]["to"] for e in s.events(task) if e["kind"] == "remote_state"]
        check("취소 요청과 원격 취소 확인을 따로 기록", ["cancel_requested", "cancelled"], steps[-2:], kind)
    with instance(log) as s:
        (s.data.parent / "remote.toml").unlink()
        t = s.get(f"/tasks/{done(s)}")
        check("원격 연결을 빼도 로컬 시연은 그대로 완료", "succeeded", t["state"], MOCK)


def step7(check, log, out):
    """구독 워커. 실제 Claude CLI와 Codex CLI를 샌드박스에서 실행하되 공급자는 로컬 스텁이다."""
    import time
    from stub_api import StubAPI, claude_limit, codex_limit
    kind = "실제 CLI·엔진·Git·격리 / 로컬 스텁 API(외부 호출 0회)"

    @contextmanager
    def plans(**env):
        claude, codex = StubAPI(), StubAPI()
        try:
            with instance(log, HN_STUB_UPSTREAM=claude.url, HN_STUB_CODEX=codex.url, **env) as s:
                yield s, claude, codex
        finally:
            claude.close()
            codex.close()

    def begin(s, worker):
        s.hnctl("start", "--target", "demo", "--task", TASK, "--worker", worker)
        return s.get("/tasks", target="demo")[0]["id"]

    def confirm(s, task):
        """나오는 쓰기 요청에 답하고 확정까지."""
        while (a := s.pending(task))["kind"] == "tool":
            s.hnctl(*(("approve", a["id"]) if "slugify" in a["subject"] else ("deny", a["id"], "--reason", "선택 파일 제외")))
        s.hnctl("approve", a["id"])
        t = s.wait(task, "succeeded")
        s.hnctl("status", task)
        return t

    with instance(log) as s:
        r = s.hnctl("start", "--target", "demo", "--task", TASK, "--worker", "claude")
        check("로그인하지 않은 구독 워커는 모의로 바꾸지 않고 거절", (True, []), ("worker" in r.stderr or "setup-token" in r.stderr, s.get("/tasks", target="demo")), MOCK)
        s.hnctl("workers")
    for worker in ("claude", "codex"):
        with plans() as (s, claude, codex):
            t = confirm(s, begin(s, worker))
            mine, other = (claude, codex) if worker == "claude" else (codex, claude)
            check(f"{worker}: 설계부터 확정까지", ("succeeded", ["plan"], None, False, 0),
                  (t["state"], t["usage"]["sources"], t["usage"]["cost_usd"], t["usage"]["cost_unknown"], len(other.requests)), kind)
            keys = [h.get("x-api-key") for _, h, _ in mine.requests if h.get("x-api-key")]
            check(f"{worker}: 유료 API 키 없이 구독 인증으로만 보냄", [], keys, kind)
    with plans() as (s, claude, codex):
        claude.faults = [None, None, None, claude_limit(time.time() + 3600)]
        task = begin(s, "claude")
        t = confirm(s, task)
        s.hnctl("workers")
        check("구현 도중 Claude 한도 → Codex가 이어받아 확정", ("claude", "codex", "codex"), tuple({x["step"]: x["worker"] for x in t["steps"]}[k] for k in ("design", "implement", "code_review")), kind)
    with plans(HN_LIMIT_MARGIN="1") as (s, claude, codex):
        soon = time.time() + 8
        claude.faults, codex.faults = [claude_limit(soon)], [codex_limit()]
        task = begin(s, "claude")
        s.wait(task, "stopped")
        s.hnctl("board")
        sent = len(claude.requests) + len(codex.requests)
        s.kill9()
        s.start()
        t = confirm(s, task)
        moves = [e["data"].get("reason") for e in s.events(task) if e["kind"] == "state"]
        check("둘 다 한도 → 기다리다 서버가 죽었다 켜져도 스스로 이어감", (2, True, False), (sent, "auto_resume" in moves, "user_resume" in moves), kind)
    with plans() as (s, claude, codex):
        codex.faults = [codex_limit()]
        claude.faults = [(200, {"anthropic-ratelimit-unified-overage-in-use": "true"}, {"type": "message", "content": []})]
        task = begin(s, "claude")
        t = s.wait(task, "stopped")
        s.hnctl("status", task)
        check("유료 추가 사용량으로 처리된 응답을 보면 멈추고 더 보내지 않음", ("paid_credit", None, 1), (t["reason"], t["resume_at"], len(claude.requests)), kind)
