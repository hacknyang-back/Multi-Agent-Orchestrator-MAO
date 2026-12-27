"""통합 판정: 시험, 정책 검사, 두 검토의 결과로 다음 길을 고른다. 부작용이 없는 함수만 둔다.

길: approve(문제 없음) · ask(사람이 판단) · rework(근거를 주고 다시 구현) · hold(권한·정책 문제라 멈춤) · fail(끝냄)
받지 못한 검토는 동의가 아니다. 코드로 고칠 수 없는 문제는 재작업으로 보내지 않는다.
"""
SEVERITY = {"low": 1, "medium": 2, "high": 3}
DEFAULTS = {"max_rework": 2, "rework_on": ["test", "policy", "review"], "review_severity": "high", "on_conflict": "probe",
            "final_gate": "warn"}
EVIDENCE = 3000  # 재작업에 넘기는 근거의 상한


def merge(reviews: dict) -> list[dict]:
    """같은 위치의 지적을 하나로 합친다. 누가 무엇이라고 했는지는 남긴다."""
    out = {}
    for role, r in reviews.items():
        for f in r["findings"]:
            key = (f["path"], f["line"]) if f["line"] else (f["path"], f["note"])
            m = out.setdefault(key, {"path": f["path"], "line": f["line"], "located": f["located"], "severity": f["severity"],
                                     "sources": [], "tests": [], "blocking": False})
            m["severity"] = max(m["severity"], f["severity"], key=SEVERITY.get)
            m["located"] |= f["located"]
            if r["verdict"] == "changes" and f.get("test"):  # 반대한 검토자의 시험만 쓴다. 통과시킨 쪽의 시험으로 반박하지 않는다
                m["tests"].append(f["test"])
            m["sources"].append({"role": role, "severity": f["severity"], "note": f["note"]})
            m["blocking"] |= r["verdict"] == "changes"
    return list(out.values())


def blocking(findings, opts) -> list[dict]:
    """고쳐야 하는 지적: 변경을 요구한 검토자가, 실제 있는 파일을 가리키며, 정한 심각도 이상으로 낸 것."""
    floor = SEVERITY[opts["review_severity"]]
    return [f for f in findings if f["blocking"] and f["located"] and SEVERITY[f["severity"]] >= floor]


def disputed(reviews: dict) -> bool:
    return {"pass", "changes"} <= {r["verdict"] for r in reviews.values()}


def _describe(findings) -> str:
    return "\n".join(f"- {f['path']}:{f['line'] or '?'} " + " / ".join(s["note"] for s in f["sources"])
                     + (f"\n  재현 시험 결과:\n{f['probe']['output']}" if f.get("probe") else "") for f in findings)


def decide(test: dict, pol: dict | None, reviews: dict | None, findings: list, opts: dict, used: int, stuck: bool, gaps: list | None = None) -> dict:
    """findings는 merge() 결과이며, 충돌을 풀려고 돌린 재현 시험이 있으면 각 항목의 probe에 들어 있다.

    gaps가 목록이면 나눠 맡은 일이다: 바꾸기로 하고 바꾸지 않은 곳. 검토는 합친 결과에서 한 번에 한다."""
    def out(route, kind, why, **kw):
        return {"route": route, "kind": kind, "why": why, "evidence": "", "unresolved": [], **kw}

    def rework(kind, why, evidence, otherwise):
        """재작업할 수 있으면 하고, 조건이 안 되면 그 종류에 맞는 길로 간다."""
        if ("test" if kind == "part" else kind) not in opts["rework_on"]:
            return otherwise(f"{why}. 정책이 이 경우의 자동 재작업을 끄고 있습니다", "rework_off")
        if stuck:
            return otherwise(f"{why}. 재작업했지만 결과물이 바뀌지 않았습니다", "no_progress")
        if used >= opts["max_rework"]:
            return otherwise(f"{why}. 재작업 한도 {opts['max_rework']}회를 모두 썼습니다", "rework_limit")
        return out("rework", kind, why, evidence=evidence[-EVIDENCE:])

    if test["passed"] is False or gaps is None and not test["passed"]:
        return rework("test", "독립 시험이 실패했습니다", test["output"], 
                      lambda why, code: out("fail", "test", why, code=code, evidence=test["output"][-600:]))
    if pol is None:
        raise ValueError("시험을 통과한 결과물에는 정책 검사가 필요합니다")
    if not pol["passed"]:
        listing = "\n".join(f"- {v['path']}:{v['line']} {v['found']}: {v['reason']}. {v['next']} (규칙 {v['rule']} v{v['version']})" + (f" → {v['use']}" if v["use"] else "")
                            for v in pol["violations"])
        why = f"정책 위반 {pol['violation_count']}건"
        if not all(v.get("repair") for v in pol["violations"]):  # 권한 문제는 코드를 고쳐서 풀리지 않는다
            return out("hold", "policy", why + "\n" + listing)
        return rework("policy", why, listing, lambda why, code: out("hold", "policy", why + "\n" + listing))
    if gaps:  # 했다는 말이 아니라 실제로 바뀐 파일을 본다. 아무것도 안 하고 끝났다고 한 일도 여기서 걸린다
        why = f"맡은 곳을 바꾸지 않았습니다: {', '.join(gaps)}"
        return rework("part", why, why + "\n끝났다고 답하지 말고 맡은 파일을 실제로 바꿔라. 사람이 거부했다면 그 사유를 따라 다른 내용으로 요청하라.",
                      lambda text, code: out("fail", "part", text, code=code))
    if gaps is not None:
        return out("approve", "part", "맡은 곳을 바꿨고 시험과 정책 검사를 통과했습니다" if test["passed"] else "맡은 곳을 바꿨고 정책 검사를 통과했습니다. 혼자서는 시험으로 가릴 수 없어 합친 뒤에 확인합니다")
    open_ = [f"{role}: {r['verdict']}" for role, r in (reviews or {}).items() if r["verdict"] != "pass"]

    def ask(why, code=None):  # 사람에게 올리는 결과물에는 두 검토가 모두 있어야 한다
        return out("ask", "review", why, unresolved=open_ or [why]) if reviews else out("review", "review", "두 검토가 필요합니다")
    if test.get("remaining"):  # 검토자가 쓴 시험이므로 필수 시험과 달리 끝내 실패해도 사람이 판단한다
        return rework("review", "앞서 확인된 문제가 남아 있습니다", test["remaining"], ask)
    if reviews is None:
        return ask("")
    must = blocking(findings, opts)
    if any(r["verdict"] == "unknown" for r in reviews.values()):
        return ask("받지 못한 검토가 있습니다. 동의로 보지 않습니다")
    if not open_:
        if loud := [f for f in findings if SEVERITY[f["severity"]] >= SEVERITY[opts["review_severity"]]]:  # 판정과 지적이 어긋난다
            return ask(f"통과라고 답한 검토에 고쳐야 할 수준의 지적이 {len(loud)}건 있습니다")
        return ask("요청한 재작업에서 바뀐 것이 없습니다") if stuck else out("approve", "review", "시험, 정책 검사, 두 검토를 통과했습니다")
    if disputed(reviews):
        if opts["on_conflict"] == "probe":
            proved = [f for f in must if (f.get("probe") or {}).get("outcome") == "confirmed"]
            if proved:
                return rework("review", "엇갈린 지적이 재현 시험으로 확인되었습니다", _describe(proved), ask)
            if must and all((f.get("probe") or {}).get("outcome") == "refuted" for f in must):
                # 시험은 검토 대상 코드와 같은 프로세스에서 돈다. 통과했다고 반대 의견을 지우지 않고 사람에게 함께 보여 준다
                return ask("엇갈린 지적이 재현 시험에서는 나타나지 않았습니다. 판단은 사람이 합니다")
            return ask("두 검토의 판정이 엇갈리고, 재현 시험으로 가릴 수 없습니다")
        if opts["on_conflict"] == "ask" or not must:
            return ask("두 검토의 판정이 엇갈립니다")
    if not must:
        return ask("검토가 변경을 요구했지만, 고칠 위치와 근거가 뚜렷하지 않습니다")
    return rework("review", f"검토에서 고쳐야 할 지적 {len(must)}건", _describe(must), ask)
