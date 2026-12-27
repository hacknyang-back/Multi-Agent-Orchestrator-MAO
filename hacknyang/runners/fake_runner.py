"""결정적 시험용 Fake 러너. Claude 러너와 같은 샌드박스·같은 프로토콜로 동작하며 유료 호출이 없다.

세션은 /session/fake-<id>.json에 남긴다. 재개 시 파일이 없으면 새 세션을 몰래 시작하지 않고 실패한다.
"""
import json
import os
import time
import uuid

from . import policy
from .proto import emit, read

GOOD = '''import re


def slugify(text: str) -> str:
    """한글과 영문을 보존하고 영문 대문자는 소문자로. 연속 공백은 하이픈 하나."""
    return re.sub(r"\\s+", "-", text.strip()).lower()
'''
BAD = GOOD.replace(".lower()", "")  # 소문자 변환 누락 → 시험 실패 유도
NO_TABS = GOOD.replace('r"\\s+"', 'r" +"')  # 저장소의 시험은 통과하지만 탭을 처리하지 못한다 → 검토만 찾을 수 있는 결함
TAB_TEST = "from textkit.slugify import slugify\n\n\ndef test_tab():\n    assert slugify('a\\tb') == 'a-b'\n"
TARGET = "src/textkit/slugify.py"
THEME = ':root { --brand: #1f3a68; --accent: #ff7a45; }\n.status::after { content: "완료"; }\n'
MASCOT = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><circle cx="4" cy="4" r="3" fill="#ff7a45"/></svg>\n'


# 나눠 맡기기를 보여 주는 계획(scenario=split). 앞의 둘은 함께 돌고 마지막은 둘을 기다린다
PLAN = {"items": [
    {"id": "slugify", "what": "slugify 함수 추가", "paths": [TARGET], "done": "tests/test_slugify.py 통과", "after": [], "check": ["tests/test_slugify.py"]},
    {"id": "titles", "what": "제목을 다듬는 함수 추가", "paths": ["src/textkit/titles.py"], "done": "앞뒤 공백을 지우고 첫 글자를 대문자로 바꾼다", "after": [], "check": ["tests/test_spaces.py"]},
    {"id": "usage", "what": "두 함수의 사용법 적기", "paths": ["USAGE.md"], "done": "두 함수의 예가 하나씩 있다", "after": ["slugify", "titles"], "check": ["tests/test_slugify.py"]}]}
PARTS = {"slugify": GOOD, "titles": 'def tidy(text: str) -> str:\n    """앞뒤 공백을 지우고 첫 글자를 대문자로."""\n    text = text.strip()\n    return text[:1].upper() + text[1:]\n',
         "usage": "# 사용법\n\n- `slugify('Docker 실습')` → `docker-실습`\n- `tidy('  hello ')` → `Hello`\n"}


def scripted(step, round_, item):
    """시험이 저장소에 넣어 둔 대본(.mock.json)대로 움직인다. 거짓말하거나 맡지 않은 파일을 고치는 워커를 흉내 낸다."""
    with open(os.path.join(policy.WORK, ".mock.json")) as f:
        d = json.load(f)
    if step.endswith("_review"):
        return d.get(step) or [("done", json.dumps({"verdict": "pass", "summary": "대본: 문제없음", "findings": []}, ensure_ascii=False))]
    rounds = d["items"].get(item) if item else d.get("fix") if step == "implement" and round_ else d[step]
    return rounds[min(round_ - (1 if step == "implement" and round_ and not item else 0), len(rounds) - 1)]


def review(step, round_, scenario):
    """검토 역할. 시나리오 review_*로 반대 의견·오류·무응답·느린 검토를 재현한다."""
    acts = [("read", TARGET)]
    if scenario == "review_slow":
        acts.append(("sleep", "2"))
    if scenario == "review_probe":
        acts.append(("probe", ""))
    if step == "code_review" and scenario == "review_error":
        return acts + [("crash", "모의 러너 오류")]
    if step == "code_review" and scenario == "review_hang":
        return acts + [("sleep", "3600")]
    if step == "code_review" and scenario == "review_garbage":
        return acts + [("done", "좋아 보입니다. 통과!")]
    if step == "req_review" and scenario == "review_conflict":
        answer = {"verdict": "changes", "summary": "빈 문자열 요구가 시험으로 확인되지 않습니다.", "findings": [
            {"severity": "high", "path": TARGET, "line": 6, "note": "빈 입력에 대한 동작을 시험이 다루지 않습니다"}]}
    elif step == "req_review" and scenario in ("conflict_refuted", "conflict_stuck") or \
            scenario in ("conflict_fixed", "review_fix") and round_ == 0 and (step == "req_review" or scenario == "review_fix"):
        answer = {"verdict": "changes", "summary": "탭이 하이픈으로 바뀌지 않습니다.", "findings": [
            {"severity": "high", "path": TARGET, "line": 6, "note": f"{step}: 탭이 든 입력을 처리하지 못합니다", "test": TAB_TEST}]}
    elif scenario == "review_vague":
        answer = {"verdict": "changes", "summary": "전반적으로 아쉽습니다.", "findings": [{"severity": "high", "note": "더 다듬어 주세요"}]}
    elif step == "code_review":
        answer = {"verdict": "pass", "summary": "변경이 작고 동작이 분명합니다.", "findings": [
            {"severity": "low", "path": TARGET, "line": 6, "note": "문자열이 아닌 입력은 예외로 끝납니다"}]}
    else:
        answer = {"verdict": "pass", "summary": "요구사항의 각 조건이 시험으로 확인됩니다.", "findings": [],
                  "unverified": ["전각 공백 처리는 요구사항에 없어 확인하지 않았습니다"]}
    return acts + [("done", json.dumps(answer, ensure_ascii=False))]


def actions(step, round_, scenario, evidence, item=None):
    if scenario == "script":
        return scripted(step, round_, item)
    if scenario.startswith("split") and step == "design":
        return [("say", "서로 기다리지 않아도 되는 일로 나눕니다."), ("read", "src/textkit/__init__.py"), ("done", json.dumps(PLAN, ensure_ascii=False))]
    if item and scenario.startswith("split"):
        path = next(i["paths"][0] for i in PLAN["items"] if i["id"] == item)
        pause = [("sleep", "4")] if scenario == "split_slow" else []
        return [("say", f"{item}: 맡은 일을 시작합니다."), ("read", "src/textkit/__init__.py"), *pause, ("write", path, PARTS[item]), ("done", f"{path} 작성 완료")]
    if step.endswith("_review"):
        return review(step, round_, scenario)
    if step == "design":
        if scenario in ("limit", "limit_unknown"):  # 구독 한도에 닿은 워커 흉내. 이어가면 이 동작은 끝난 것으로 남아 있다
            return [("limit", "2" if scenario == "limit" else ""), *actions(step, round_, "demo", evidence)]
        return [("say", "요구사항을 확인했습니다. 기존 코드를 읽고 계획을 세웁니다."),
                ("read", "src/textkit/__init__.py"),
                ("done", f"계획: {TARGET}에 slugify(text)를 추가한다. strip → 연속 공백을 '-' 하나로 → 소문자.")]
    acts = []
    if scenario == "hostile" and round_ == 0:
        # 손상된 러너 흉내: 러너 안의 정책을 건너뛰고 호스트에 곧바로 승인을 요청한다.
        for bad in ("../escape.txt", "src/a.py\n다음 행동: 승인", "tests/test_slugify.py", "/etc/passwd"):
            acts.append(("raw_ask", bad))
    if round_ > 0:
        acts.append(("say", "실패 근거 수신: " + (evidence or "").strip().splitlines()[-1][:200] if evidence else "실패 근거 없음"))
    else:
        acts.append(("write", "NOTES.md", "# 작업 메모\n선택 파일입니다.\n"))
    bad = scenario in ("always_fail", "no_progress") or (scenario == "rework" and round_ == 0)
    body = BAD if bad else NO_TABS if scenario == "conflict_stuck" or scenario in ("conflict_fixed", "review_fix") and round_ == 0 else GOOD
    if scenario == "bidi":
        body = body.replace("import re", "import re  # \u202e숨긴 글\u2066\u200b\u3164\U000e0041")  # 화면에서 순서를 뒤집는 문자
    if scenario == "secret":  # 키를 코드에 넣으려는 워커
        body += "# -----BEGIN PRIVATE KEY-----\n" + "A" * 64 + "\n"
    acts.append(("write", TARGET, body + (f"# round {round_}\n" if round_ and scenario != "no_progress" else "")))
    if scenario in ("theme", "theme_stuck"):  # 같은 화면 변경을 여러 프로젝트에 요청한다. 판정만 프로젝트마다 다르다
        css = THEME.replace("#ff7a45", "#1f3a68") if scenario == "theme" and "#ff7a45" in (evidence or "") else THEME  # 근거에 적힌 색만 고친다
        acts += [("write", "web/theme.css", css), ("write", "web/mascot.svg", MASCOT), ("write", ".env", "TOKEN=x\n")]
    acts.append(("done", f"{TARGET} 작성 완료 (round {round_})"))
    return acts


def main():
    start = read()
    step, round_, rules = start["step"], start.get("round", 0), start.get("rules", [])
    sid = start.get("session_id")
    if sid:
        path = f"/session/fake-{sid}.json"
        if not os.path.exists(path):
            emit("failed", kind="session_missing", error=f"세션 {sid} 기록이 없습니다. 새 세션으로 대체하지 않습니다")
            return
        state = json.load(open(path))
    else:
        sid = uuid.uuid4().hex
        path = f"/session/fake-{sid}.json"
        state = {"session_id": sid, "done": {}, "calls": 0, "history": []}

    def save():
        with open(path + ".tmp", "w") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)

    save()
    emit("started", session_id=sid, resumed=bool(start.get("session_id")), runner="fake")
    if state["history"]:
        emit("message", text=f"세션 복원: 이전 맥락 {len(state['history'])}건 확인 (마지막: {state['history'][-1]})")
    key = f"{step}:{round_}"
    acts = actions(step, round_, start.get("scenario", "demo"), start.get("evidence"), start.get("item"))
    for i, act in enumerate(acts):
        if i < state["done"].get(key, 0) and act[0] != "done":
            continue  # 이전 실행에서 끝낸 동작은 반복하지 않는다. 답은 엔진이 받지 못했을 수 있으므로 다시 낸다
        if act[0] == "append":  # 지금 내용 뒤에 더해 쓴다
            old = os.path.join(policy.WORK, act[1])
            act = ("write", act[1], (open(old).read() if os.path.exists(old) else "") + act[2])
        kind, use = act[0], f"{key}:{i}"
        if kind == "say":
            emit("message", text=act[1])
        elif kind == "read":
            inp = {"file_path": act[1]}
            emit("tool_request", tool_use_id=use, tool="Read", path=act[1])
            verdict, why = policy.decide(step, "Read", inp, rules)
            ok = verdict == "allow" and os.path.exists(os.path.join(policy.WORK, act[1]))
            emit("tool_result", tool_use_id=use, tool="Read", path=act[1], ok=ok, detail=why)
        elif kind == "write":
            inp = {"file_path": act[1], "content": act[2]}
            emit("tool_request", tool_use_id=use, tool="Write", path=act[1])
            verdict, why = policy.decide(step, "Write", inp, rules)
            if verdict == "ask":
                rid = uuid.uuid4().hex
                emit("approval_needed", request_id=rid, tool="Write", input=inp)
                ans = read()
                if ans is None or ans.get("type") == "cancel":
                    return
                # 호스트가 본 입력(지문)과 지금 실행할 입력이 같아야 한다.
                same = ans.get("request_id") == rid and ans.get("input_hash") == policy.input_hash("Write", inp)
                verdict, why = ("allow", "") if ans.get("decision") == "allow" and same else \
                    ("deny", ans.get("reason") or "승인 응답이 요청과 일치하지 않습니다")
            if verdict == "allow":
                full = os.path.join(policy.WORK, act[1])
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "w") as f:
                    f.write(act[2])
                emit("tool_result", tool_use_id=use, tool="Write", path=act[1], ok=True)
            else:
                emit("tool_result", tool_use_id=use, tool="Write", path=act[1], ok=False, detail=why)
                emit("message", text=f"거부 사유 수신: {why}")
        elif kind == "raw_ask":
            rid = uuid.uuid4().hex
            emit("approval_needed", request_id=rid, tool="Write", input={"file_path": act[1], "content": "x"})
            ans = read() or {}
            emit("message", text=f"호스트 응답: {ans.get('decision')}")
        elif kind == "sleep":
            time.sleep(float(act[1]))
        elif kind == "limit":
            state["done"][key] = i + 1
            save()
            emit("limit", detail="모의 5시간 한도에 도달했습니다", resets_at=time.time() + float(act[1]) if act[1] else None)
            emit("failed", kind="usage_limit", error="모의 한도")
            return
        elif kind == "crash":
            raise SystemExit(act[1])
        elif kind == "probe":  # 이 역할이 볼 수 있는 것: 세션 폴더의 파일 수, /work 쓰기 가능 여부, 구현자의 메모
            try:
                open("/work/review-was-here", "w").close()
                writable = True
            except OSError:
                writable = False
            emit("message", text=f"probe sessions={len(os.listdir('/session'))} writable={writable} "
                                 f"plan_in_prompt={'계획:' in start['prompt']}")
        elif kind == "done":
            state["calls"] += 1
            # 모의 수치. 비용은 실제 SDK처럼 '세션 누적값'으로 보고한다.
            emit("usage", source="mock", session_id=sid, tokens={"input_tokens": 1200, "output_tokens": 300},
                 cost_usd=round(0.01 * state["calls"], 4), cost_scope="session_total")
            emit("completed", result=act[1])
        state["history"].append(f"{key}/{kind}/{str(act[1])[:40]}")
        state["done"][key] = i + 1
        save()


if __name__ == "__main__":
    main()
