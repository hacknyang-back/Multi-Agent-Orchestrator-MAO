"""감사: 시간·개입 집계, 증거 목록, 결과별 검증 상태.

집계와 상태는 원장과 실제 Git에서 매번 계산한다(따로 저장하면 어긋난다). 저장하는 것은 확정 순간의 증거 목록과 그 해시뿐이다.
"""
import hashlib
import json
import os
import platform
import subprocess
from datetime import datetime, timezone

from . import gitops
from .config import ROOT
from .ledger import TERMINAL, now
from .policy import PolicyError
from .workers import WORKERS, worker_of

GOAL = "나눈 일"
REQUIRED = ["result", "test", "policy", "review", "approval", "evidence"]
TITLE = {"result": "결과물", "test": "시험", "policy": "정책 검사", "review": "독립 검토", "approval": "사람의 승인",
         "evidence": "증거 목록", "remote": "원격 빌드", "goal": GOAL}
WORD = {"pass": "통과", "fail": "실패", "unverified": "미검증", "changed": "평가 후 변경"}


def _at(ts):
    return datetime.fromisoformat(ts)


def waited(aps, step, start, end) -> float:
    """이 단계가 [start, end] 사이에 사람의 쓰기 승인을 기다린 시간(초)."""
    return sum(max(0.0, (_at(min(end, a["decided_at"])) - _at(max(start, a["created_at"]))).total_seconds())  # 시각은 모두 같은 꼴의 UTC 문자열이다
               for a in aps if a["kind"] == "tool" and a["step"] == step and a["decided_at"])


def metrics(led, task_id) -> dict:
    """경과 시간을 상태별로 나눈다. 병렬로 돈 역할의 시간은 따로 적고 경과 시간에 더하지 않는다."""
    task = led.task(task_id)
    states = []
    for e in led.all("SELECT ts, data FROM events WHERE task_id=? AND kind='state' ORDER BY seq", task_id):
        d = json.loads(e["data"])
        if down := d.get("down_since"):  # 서버가 꺼져 있던 동안은 멈춘 것이다
            states.append((max(states[-1][0], _at(down)), {"to": "stopped"}))
        states.append((_at(e["ts"]), d))
    end = states[-1][0] if task["state"] in TERMINAL else datetime.now(timezone.utc)
    spans = {"queued": 0.0, "running": 0.0, "waiting_approval": 0.0, "stopped": 0.0, "limit": 0.0}
    for (t0, d), (t1, _) in zip(states, [*states[1:], (end, None)]):
        if d["to"] in spans:
            spans["limit" if d.get("resume_at") else d["to"]] += (t1 - t0).total_seconds()  # 한도를 기다린 시간은 사람을 기다린 시간과 다르다
    aps = led.all("SELECT kind, step, state, reason, action, created_at, decided_at FROM approvals WHERE task_id=?", task_id)
    parts = led.all("SELECT kind, step, state, reason, action, created_at, decided_at FROM approvals WHERE task_id IN (SELECT id FROM tasks WHERE goal_id=?)", task_id)
    human = [a for a in [*aps, *parts] if a["state"] in ("approved", "denied") and not (a["reason"] or "").startswith("policy:")]
    roles = {}
    for c in led.all("SELECT step, started_at, ended_at FROM calls WHERE task_id=? AND ended_at IS NOT NULL AND state<>'released'", task_id):
        a, b = c["started_at"], c["ended_at"]
        roles[c["step"]] = roles.get(c["step"], 0.0) + max(0.0, (_at(b) - _at(a)).total_seconds() - waited(aps, c["step"], a, b))
    by = lambda reason: sum(d.get("reason") == reason for _, d in states)  # noqa: E731
    interventions = {"승인": sum(a["state"] == "approved" for a in human), "거절": sum(a["state"] == "denied" and not a["action"] for a in human),
                     "재작업 요청": sum(a["action"] == "rework" for a in human), "중단": by("user_pause"), "재개": by("user_resume"),
                     "취소": by("user_cancel"), "비용 확인": led.one("SELECT COUNT(*) FROM events WHERE task_id=? AND kind='cost_settled'", task_id)[0]}
    return {"elapsed_s": round((end - states[0][0]).total_seconds(), 1), "active_s": round(spans["running"], 1),
            "approval_wait_s": round(spans["waiting_approval"], 1), "stopped_s": round(spans["stopped"], 1), "limit_wait_s": round(spans["limit"], 1), "queued_s": round(spans["queued"], 1),
            "role_s": {k: round(v, 1) for k, v in roles.items()},  # 역할별 합. 겹쳐 돌면 합계가 경과 시간보다 클 수 있다
            "reworks": led.one("SELECT COUNT(*) FROM step_runs WHERE task_id=? AND step='plan' AND status='done'", task_id)[0],
            "attempts": led.attempt(task_id), "interventions": interventions, "interventions_total": sum(interventions.values())}


def title(prompt) -> str:
    """요청의 첫 줄. 목록과 사무실에서 작업의 이름으로 쓴다."""
    return prompt.strip().split("\n")[0][:200]


def board(led) -> dict:
    """모든 프로젝트에서 지금 사람이 볼 것. 결정할 일(asks)은 네 가지만 센다: 승인 요청, 멈춘 작업, 비용 미확인, 원격 빌드 승인·미확인.

    구독 한도가 풀리면 스스로 이어갈 작업(resume_at)은 결정할 일이 아니다. 나눠 맡은 일의 멈춤은 목표의 멈춤 하나로 센다.
    """
    asks = {}
    add = lambda task_id, kind, since, **info: asks.setdefault(task_id, []).append({"kind": kind, "since": since, **info})  # noqa: E731
    for c in led.all("SELECT id, task_id, step, ended_at FROM calls WHERE state='unknown' AND mode<>'mock' ORDER BY started_at"):
        add(c["task_id"], "cost", c["ended_at"], id=c["id"], step=c["step"])
    for r in led.all("SELECT id, task_id, state, updated_at FROM remote_runs WHERE state IN ('planned','unknown') ORDER BY created_at"):
        add(r["task_id"], f"remote_{r['state']}", r["updated_at"], id=r["id"])
    for a in led.all("SELECT a.id, a.task_id, a.kind, a.step, a.subject, a.created_at, a.expires_at FROM approvals a JOIN tasks t ON t.id=a.task_id "
                     "WHERE a.state='pending' AND t.state='waiting_approval' ORDER BY a.created_at"):
        add(a["task_id"], "split" if a["step"] == "split" else a["kind"], a["created_at"], id=a["id"], step=a["step"], expires_at=a["expires_at"],
            subject=a["subject"] if a["kind"] == "tool" else None)
    rows = led.all("SELECT id,target,prompt,live,worker,state,reason,resume_at,step,created_at,updated_at,goal_id,item FROM tasks "
                   f"WHERE state NOT IN ({','.join('?' * len(TERMINAL))}) OR id IN ({','.join('?' * len(asks)) or 'NULL'}) ORDER BY updated_at DESC", *TERMINAL, *asks)
    done = led.all("SELECT id,target,prompt,live,worker,state,reason,resume_at,step,created_at,updated_at,goal_id,item FROM tasks "
                   f"WHERE state IN ({','.join('?' * len(TERMINAL))}) AND goal_id IS NULL ORDER BY updated_at DESC LIMIT 5", *TERMINAL)
    for t in rows:  # 비용 때문에 멈춘 작업은 비용 확인 하나로 센다
        if t["state"] == "stopped" and not t["resume_at"] and not t["goal_id"] and not (t["reason"] == "cost_unknown" and any(a["kind"] == "cost" for a in asks.get(t["id"], []))):
            add(t["id"], "stopped", t["updated_at"], reason="cost_settled" if t["reason"] == "cost_unknown" else t["reason"])
    view = lambda t: {**dict(t), "live": bool(t["live"]), "prompt": title(t["prompt"]), "asks": asks.get(t["id"], [])}  # noqa: E731
    return {"open": [view(t) for t in rows], "recent": [view(t) for t in done]}


def _final(led, task_id):
    return led.one("SELECT * FROM approvals WHERE task_id=? AND kind='final' AND COALESCE(step,'')<>'split' AND state='approved' ORDER BY decided_at DESC LIMIT 1", task_id)


def _engine():
    p = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True)
    return p.stdout.strip() or "미확인"


def _artifacts(repo, base, tree):
    out = []
    for p in gitops.changed_paths(repo, base, tree):
        blob = gitops.blob(repo, tree, p)
        out.append({"path": p, "deleted": True} if blob is None else {"path": p, "sha256": hashlib.sha256(blob).hexdigest(), "bytes": len(blob)})
    return out


def write(mgr, task_id) -> None:
    """확정한 결과물의 증거 목록과 짧은 보고서. 비밀값을 지운 뒤에 해시를 계산해 원장에 적는다."""
    led, task = mgr.led, mgr.led.task(task_id)
    if led.one("SELECT 1 FROM events WHERE task_id=? AND kind='evidence_written'", task_id):
        return
    target = mgr.cfg.target(task["target"])
    ap = _final(led, task_id)
    s = json.loads(ap["summary"])
    commit = led.one("SELECT result FROM side_effects WHERE task_id=? AND key='commit'", task_id)["result"]
    test = led.one("SELECT tree, ended_at FROM step_runs WHERE task_id=? AND step='test' AND tree=? ORDER BY round DESC LIMIT 1", task_id, s["tree"])
    m = {
        "schema": 1, "task": task_id, "target": task["target"], "request": task["prompt"], "written_at": now(),
        "base_commit": task["base_commit"], "commit": commit, "tree": s["tree"], "branch": s["branch"], "tag": s["tag"],
        "verify_of": task["verify_of"], "artifacts": _artifacts(target["repo"], task["base_commit"], s["tree"]),
        "test": {"command": [*target["test_cmd"], *(f"--ignore={x}" for x in s["test"].get("skipped", ()))], "tree": test["tree"], "ran_at": test["ended_at"], **s["test"]},
        "policy": s["policy"], "judgement": {k: s["judge"][k] for k in ("route", "why", "unresolved", "used", "limit")},
        "reviews": [{"role": r["role"], "verdict": r["verdict"], "tree": r["tree"], "summary": r["summary"], "unverified": r["unverified"],
                     "findings": [{k: f[k] for k in ("severity", "path", "line", "note")} for f in r["findings"]]} for r in s["reviews"]],
        "approvals": [{"id": a["id"], "kind": a["kind"], "subject": a["subject"], "state": a["state"], "action": a["action"],
                       "by": "정책" if (a["reason"] or "").startswith("policy:") else "사람" if a["state"] in ("approved", "denied") else "엔진",
                       "reason": a["reason"], "policy": a["policy_hash"], "at": a["decided_at"]}
                      for a in led.all("SELECT * FROM approvals WHERE task_id=? OR task_id IN (SELECT id FROM tasks WHERE goal_id=?) ORDER BY created_at", task_id, task_id)],
        "accepted_risks": s["warnings"] + s["unverified"],
        "not_run": [{"what": "원격 빌드와 시험", "why": "확정할 때까지 요청하지 않음. 그 뒤의 원격 결과는 hnctl evidence에 나온다"}]
        + ([] if task["live"] else [{"what": "실제 AI 실행", "why": "모의 워커로 실행한 작업"}]),
        "environment": {"engine_commit": _engine(), "python": platform.python_version(), "platform": platform.platform(),
                        "worker": mgr.mode(task), "model": mgr.model(worker_of(task)),
                        "workers": {step: WORKERS[k].title for step, k in mgr.workers_of(task_id).items()}},
        "usage": led.usage(task_id), "metrics": metrics(led, task_id), **({"goal": s["goal"]} if "goal" in s else {}),
    }
    body = led.redact(json.dumps(m, ensure_ascii=False, indent=1))
    report = led.redact(_report(m))
    d = mgr.cfg.data / "evidence" / task_id
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, text in (("manifest.json", body), ("report.md", report)):
        fd = os.open(d / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
    led.event(task_id, "engine", "evidence_written", {
        "path": str(d / "manifest.json"), "sha256": hashlib.sha256(body.encode()).hexdigest(),
        "report_sha256": hashlib.sha256(report.encode()).hexdigest(), "tree": s["tree"]})


def _report(m) -> str:
    u, t = m["usage"], m["metrics"]
    cost = "구독 사용(청구 없음)" if u["sources"] == ["plan"] else "미확인" if u["cost_usd"] is None else f"{u['cost_usd']:.4f} USD ({', '.join(u['sources'])})" + (" + 미확인분" if u["cost_unknown"] else "")
    lines = [f"# 검증 보고서: {m['target']} {m['task']}", "", m["request"], "",
             f"- 결과: 커밋 `{m['commit']}`, 태그 `{m['tag']}`, tree `{m['tree']}`", f"- 기준: `{m['base_commit']}`",
             f"- 시험: {'통과' if m['test']['passed'] else '실패'} (`{' '.join(m['test']['command'])}`)",
             f"- 통합 판정: {m['judgement']['why']} (재작업 {m['judgement']['used']}/{m['judgement']['limit']}회)",
             f"- 정책: {m['policy']['version']} `{m['policy']['hash'][:12]}`",
             f"- 시간: 경과 {t['elapsed_s']}초, 실행 {t['active_s']}초, 승인 대기 {t['approval_wait_s']}초, 사람의 개입 {t['interventions_total']}회",
             f"- 비용: {cost}", "", "## 바뀐 파일"]
    if goal := m.get("goal"):
        lines[-1:-1] = [f"## 나눠 맡은 일 ({goal['done']}/{len(goal['items'])})", ""] + [f"- {i['id']}: {'끝남' if i['state'] == 'done' else '**남음**'}. {i['what'].splitlines()[0]}" for i in goal["items"]] + [""]
    lines += [f"- `{a['path']}` " + ("삭제" if a.get("deleted") else f"sha256 `{a['sha256'][:16]}`") for a in m["artifacts"]]
    lines += ["", "## 받아들인 위험과 미검증"] + [f"- {r}" for r in m["accepted_risks"]] + [f"- 실행 안 함: {n['what']} ({n['why']})" for n in m["not_run"]]
    return "\n".join(lines) + "\n"


def _evidence_item(mgr, task, s, commit, repo):
    """원문 해시 일치(파일이 그대로인가)와 내용 검증(적힌 내용이 원장·Git과 맞는가)을 따로 본다."""
    e = mgr.led.one("SELECT data FROM events WHERE task_id=? AND kind='evidence_written' ORDER BY seq DESC LIMIT 1", task["id"])
    f = mgr.cfg.data / "evidence" / task["id"] / "manifest.json"
    if e is None or not f.is_file():
        return {"status": "unverified", "note": "증거 목록이 없습니다", "original": None, "content": None}
    raw = f.read_bytes()
    original = hashlib.sha256(raw).hexdigest() == json.loads(e["data"])["sha256"]
    try:
        m = json.loads(raw)
        if (m["task"], m["tree"], m["commit"]) != (task["id"], s["tree"], commit):
            return {"status": "changed", "note": f"다른 결과물의 증거입니다(작업 {m['task']}, tree {m['tree'][:12]})", "original": original, "content": False}
        content = m["test"]["passed"] is True and m["test"]["tree"] == s["tree"] and m["artifacts"] == _artifacts(repo, task["base_commit"], s["tree"])
    except (ValueError, KeyError, TypeError, gitops.GitError):
        content = False
    ok = original and content
    return {"status": "pass" if ok else "changed", "original": original, "content": content,
            "note": "원장에 적힌 해시와 같고 내용도 Git과 맞습니다" if ok else "기록한 뒤 증거 파일이 바뀌었습니다" if not original else "내용이 원장·Git과 맞지 않습니다"}


def status(mgr, task_id, follow=True) -> dict:
    """결과물 하나의 검증 상태. 확정한 뒤 달라진 것이 있으면 새 검증을 마칠 때까지 '평가 후 변경'으로 남는다."""
    led, task = mgr.led, mgr.led.task(task_id)
    out = {"task": task_id, "ready": False, "items": [], "required": REQUIRED, "verified_by": None, "path": None}
    ap = _final(led, task_id)
    if task["state"] != "succeeded" or ap is None:
        return {**out, "note": f"나눠 맡은 일입니다. 확정은 목표 작업 {task['goal_id']}에서 합니다" if task["goal_id"] else "확정한 결과물이 없습니다"}
    target, s = mgr.cfg.target(task["target"]), json.loads(ap["summary"])
    repo = target["repo"]
    from .remote import evidence_item  # 서로 참조하므로 쓸 때 불러온다
    try:
        eff = mgr.policies.effective(task["target"])
        out["required"], rules = eff.setting("required_evidence", REQUIRED), eff.body["rules"]
    except PolicyError:
        rules = None
    commit = led.one("SELECT result FROM side_effects WHERE task_id=? AND key='commit'", task_id)["result"]
    branch, tag = (gitops.ref_sha(repo, r) for r in (f"refs/heads/hn/{task_id}", f"refs/tags/hn-{task_id}"))
    tree = gitops.git(repo, "rev-parse", f"{branch}^{{tree}}") if branch else None
    # 태그가 확정한 커밋도 지금 검증한 내용도 가리키지 않으면 재검증 결과로 덮지 않는다
    tag_ok = tag is not None and (tag == commit or gitops.git(repo, "rev-parse", f"{tag}^{{tree}}") == tree)
    if follow and tree and tag_ok:  # 지금 내용 그대로를 새로 검증한 작업이 있으면 그 결과를 쓴다
        for v in led.all("SELECT id FROM tasks WHERE verify_of=? AND state='succeeded' ORDER BY created_at DESC", task_id):
            if json.loads(_final(led, v["id"])["summary"])["tree"] == tree:
                return {**status(mgr, v["id"], follow=False), "task": task_id, "verified_by": v["id"]}
    moved = [n for n, sha in (("브랜치", branch), ("태그", tag)) if sha != commit]
    items = {"result": {"status": "changed" if moved else "pass",
                        "note": f"{'와 '.join(moved)}가 확정한 커밋 {commit[:12]}과 다릅니다" if moved else f"커밋 {commit[:12]}"}}

    def judged(key, ok, note, bad="fail"):
        """확정한 tree에 대한 판정. 지금 결과물이 다르면 그 판정은 지금 것에 대한 근거가 아니다."""
        items[key] = {"status": "changed" if moved else "pass" if ok else bad, "note": "지금 결과물이 아니라 이전 결과물에 대한 기록입니다" if moved else note}
    judged("test", s["test"]["passed"], f"종료 코드 {s['test']['exit_code']}, 격리된 사본에서 실행")
    snap = led.one("SELECT body FROM policy_snapshots WHERE hash=?", ap["policy_hash"])
    judged("policy", True, f"정책 {s['policy']['version']}" if "policy" in s else "")
    if not snap:
        judged("policy", False, "정책 검사를 도입하기 전의 작업입니다", "unverified")
    elif not moved and json.loads(snap["body"])["rules"] != rules:
        items["policy"] = {"status": "changed", "note": "검사한 뒤 규칙이 바뀌었습니다"}
    verdicts = [r["verdict"] for r in s["reviews"]]
    mode = mgr.mode(task)
    if mode != "live":
        judged("review", False, "모의 워커의 검토라 근거가 되지 않습니다", "unverified")
    else:
        judged("review", verdicts == ["pass"] * len(verdicts), ", ".join(verdicts), "unverified" if "unknown" in verdicts else "fail")
    judged("approval", True, f"{ap['decided_at'][:16].replace('T', ' ')} UTC, 사람이 승인")
    items["evidence"] = _evidence_item(mgr, task, s, commit, repo)
    items["remote"] = evidence_item(mgr, task_id, commit)
    if goal := s.get("goal"):  # 나눠 맡긴 목표는 일이 하나라도 빠졌으면 준비된 것이 아니다. 정책으로 끌 수 없다
        out["required"] = [*out["required"], "goal"]
        judged("goal", not goal["left"], f"일 {len(goal['items'])}개 가운데 {goal['done']}개" + (f". 빠진 일: {', '.join(goal['left'])}" if goal["left"] else ""))
    out["items"] = [{"key": k, "title": TITLE[k], "required": k in out["required"], **v} for k, v in items.items()]
    out["ready"] = all(items[k]["status"] == "pass" for k in out["required"])
    out["path"] = str(mgr.cfg.data / "evidence" / task_id)
    out["note"] = "필수 증거를 모두 갖췄습니다" if out["ready"] else "릴리스 준비 안 됨: 확정한 뒤 결과물이 바뀌었습니다" if moved else "릴리스 준비 안 됨: " + ", ".join(
        f"{TITLE[k]} {WORD[items[k]['status']]}" for k in out["required"] if items[k]["status"] != "pass")
    return out
