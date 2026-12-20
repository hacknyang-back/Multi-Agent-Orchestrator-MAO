"""효율 비교: 같은 과제를 단일 Claude 작업과 오케스트레이션으로 했을 때의 기록을 나란히 놓는다.

사용: python -m hacknyang.compare 단일.json 오케스트레이션.json      양식: --template
조건이 다르거나 값이 비었거나 모의 값이면 표만 보이고 결론은 내지 않는다.
"""
import json
import sys

SAME = {"base_commit": "시작 커밋", "task": "과제", "test": "완료 시험"}
ROWS = {"elapsed_s": "경과 시간(초)", "active_s": "실행 시간(초)", "reworks": "재작업(회)", "interventions": "사람의 개입(회)",
        "input_tokens": "입력 토큰", "output_tokens": "출력 토큰", "cost_usd": "비용(USD)", "regressions": "발견한 회귀(건)"}
SOURCES = {"sdk": "API 추정액", "subscription": "구독 CLI(청구액 아님)", "mock": "모의 값", "stub": "모의 값"}
TEMPLATE = {"label": "", **dict.fromkeys(SAME, ""), "cost_source": "sdk", **dict.fromkeys(ROWS)}


def of_task(task: dict, regressions=None) -> dict:
    """GET /tasks/{id}의 응답에서 비교용 기록을 만든다. 회귀 수는 사람이 확인해 넣는다."""
    u, m = task["usage"], task["metrics"]
    return {"label": f"오케스트레이션 {task['id']}", "base_commit": task["base_commit"], "task": task["prompt"], "test": "독립 시험",
            "cost_source": (u["sources"] or ["미확인"])[0], "elapsed_s": m["elapsed_s"], "active_s": m["active_s"], "reworks": m["reworks"],
            "interventions": m["interventions_total"], "input_tokens": u["tokens"].get("input_tokens"), "output_tokens": u["tokens"].get("output_tokens"),
            "cost_usd": None if u["cost_unknown"] else u["cost_usd"], "regressions": regressions}


def compare(a: dict, b: dict) -> dict:
    why = [f"{name}이(가) 다릅니다" for k, name in SAME.items() if not a[k] or a[k] != b[k]]
    why += [f"{r['label']}은(는) {SOURCES[r['cost_source']]}입니다" for r in (a, b) if r["cost_source"] in ("mock", "stub")]
    cost_ok = a["cost_source"] == b["cost_source"] == "sdk"
    rows = []
    for k, name in ROWS.items():
        x, y = a[k], b[k]
        usable = x is not None and y is not None and (k != "cost_usd" or cost_ok)
        rows.append({"item": name, "a": x, "b": y, "difference": round(y - x, 4) if usable and not why else None})
        if x is None or y is None:
            why.append(f"{name} 기록이 없습니다") if k != "regressions" else None
    if not cost_ok and not why:
        rows[list(ROWS).index("cost_usd")]["note"] = "출처가 달라 비교하지 않습니다"
    return {"a": a["label"], "b": b["label"], "rows": rows, "conclusion": "유보: " + "; ".join(why) if why else "같은 조건의 관측값입니다. 한 과제의 결과이므로 일반화하지 않습니다"}


def main(argv):
    if argv == ["--template"]:
        print(json.dumps(TEMPLATE, ensure_ascii=False, indent=1))
        return
    if len(argv) != 2:
        sys.exit(__doc__)
    r = compare(*({**TEMPLATE, **json.load(open(p, encoding="utf-8"))} for p in argv))
    show = lambda v: "미확인" if v is None else v  # noqa: E731
    print(f"| 항목 | {r['a']} | {r['b']} | 차이 |\n|---|---|---|---|")
    for row in r["rows"]:
        print(f"| {row['item']} | {show(row['a'])} | {show(row['b'])} | {row.get('note') or ('-' if row['difference'] is None else row['difference'])} |")
    print(f"\n결론: {r['conclusion']}")


if __name__ == "__main__":
    main(sys.argv[1:])
