"""도구 권한 정책. 러너(샌드박스 안)와 호스트(재검증)가 같은 함수를 쓴다. 표준 라이브러리만 사용."""
import hashlib
import json
import os
import re
import unicodedata
from fnmatch import fnmatchcase

READ = {"Read", "Glob", "Grep"}
WRITE = {"Write", "Edit"}
WORK = "/work"
# 유니코드 범주로는 글자인데 화면에 보이지 않는 것(한글 채움 문자, 이체자 선택자 등)
INVISIBLE = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0\U000e0000-\U000e0fff]")
PREVIEW = 4000  # 승인 화면에 싣는 내용의 상한. 넘으면 잘렸다고 밝힌다


def hidden(c: str) -> bool:
    """승인 화면에서 보이지 않거나 글자 순서를 바꾸는 문자인가. 줄바꿈·탭도 포함한다. web/app.js의 HIDDEN과 같은 규칙."""
    return unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") or bool(INVISIBLE.match(c))


def input_hash(tool: str, inp: dict) -> str:
    """승인 당시 입력과 실제 실행 입력이 같은지 대조하는 지문."""
    return hashlib.sha256(json.dumps([tool, inp], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def rel_path(tool: str, inp: dict, root: str = WORK):
    """도구 입력의 대상 경로를 root 기준 상대 경로로. 폴더 밖(.. · 절대 경로 · 심볼릭 링크 우회)이면 None."""
    raw = inp.get("file_path") if tool in ("Read", "Write", "Edit") else inp.get("path") or "."
    if not isinstance(raw, str) or not raw or any(map(hidden, raw)):
        return None  # 보이지 않거나 글자 방향을 뒤집는 문자가 든 경로는 승인 화면을 속일 수 있으므로 받지 않는다
    root = os.path.realpath(root)
    path = os.path.realpath(os.path.join(root, raw))
    if path != root and not path.startswith(root + os.sep):
        return None
    return os.path.relpath(path, root)


def matches(path: str, patterns) -> bool:
    """.gitignore와 비슷한 경로 패턴. 이름만 적으면 어느 깊이든, 가운데나 앞에 /가 있으면 저장소 맨 위 기준이다.

    폴더 이름은 그 아래 전체를 뜻하고, 와일드카드 *는 하위 폴더까지 걸친다.
    """
    parts = path.split("/")
    tops = ["/".join(parts[:i + 1]) for i in range(len(parts))]  # 이 파일과 그것을 담은 폴더들
    for p in patterns:
        name = p.strip("/")
        if any(t == name or fnmatchcase(t, name) for t in tops) or "/" not in p.rstrip("/") and any(x == name or fnmatchcase(x, name) for x in parts):
            return True
    return False


# 같은 대상에 여러 규칙이 걸리면 강한 쪽을 따른다
STRENGTH = {"deny": 3, "ask": 2, "allow": 1, "advise": 0}


def judge(step: str, tool: str, inp: dict, rules=(), root: str = WORK) -> dict:
    """도구 요청 한 건의 판정과 근거. 시스템 필수 제한(SYS-*)은 여기 고정되어 정책 파일로 약화할 수 없다."""
    def system(rule, reason, next_="이 제한은 바꿀 수 없습니다. 요청을 바꾸세요"):
        return {"verdict": "deny", "rule": rule, "version": 1, "reason": reason, "next": next_, "advice": []}
    if tool not in READ | WRITE:
        return system("SYS-TOOL", f"허용되지 않은 도구입니다: {tool}")
    rel = rel_path(tool, inp, root)
    if rel is None:
        return system("SYS-PATH", "작업 폴더 밖이거나 허용되지 않는 경로입니다")
    pattern = str(inp.get("pattern", "")) if tool == "Glob" else ""
    if pattern.startswith("/") or ".." in pattern.split("/"):
        return system("SYS-PATH", "작업 폴더 밖을 가리키는 패턴입니다")
    if tool in READ:
        return {"verdict": "allow", "rule": "SYS-READ", "version": 1, "reason": "작업 폴더 안 읽기", "next": "", "advice": []}
    if step != "implement":
        return system("SYS-READONLY", "이 단계는 읽기 전용입니다")
    if ".git" in rel.split("/"):
        return system("SYS-GITDIR", "Git 내부 파일은 바꿀 수 없습니다")
    hit = [r for r in rules if matches(rel, r["paths"])]
    advice = [f"{r['reason']} (규칙 {r['id']})" for r in hit if r["effect"] == "advise"]
    top = max((r for r in hit if r["effect"] != "advise"), key=lambda r: STRENGTH[r["effect"]], default=None)
    if top is None:
        return {"verdict": "ask", "rule": "SYS-WRITE", "version": 1, "reason": "파일 쓰기는 요청마다 승인합니다",
                "next": "내용을 보고 승인하거나 거절하세요", "advice": advice}
    return {"verdict": top["effect"], "rule": top["id"], "version": top["version"], "reason": top["reason"],
            "next": top.get("next", ""), "advice": advice}


def decide(step: str, tool: str, inp: dict, rules=(), root: str = WORK):
    """러너용 ('allow' | 'deny' | 'ask', 사유). 쓰기는 정책이 허용해도 항상 호스트에 물어 실행 직전 판정을 받는다."""
    j = judge(step, tool, inp, rules, root)
    verdict = "ask" if tool in WRITE and j["verdict"] == "allow" else j["verdict"]
    return verdict, f"{j['reason']} (규칙 {j['rule']})" if verdict == "deny" else ""


def summarize(tool: str, inp: dict) -> dict:
    """승인 화면에 보여 줄 변경 요약. 전체 내용 대신 크기와 짧은 미리보기만."""
    text = inp.get("content") if tool == "Write" else inp.get("new_string")
    text = text if isinstance(text, str) else ""
    out = {"tool": tool, "lines": text.count("\n") + bool(text), "bytes": len(text.encode()),
           "preview": text[:PREVIEW], "truncated": len(text) > PREVIEW}
    if tool == "Edit":
        out["replaces_lines"] = str(inp.get("old_string", "")).count("\n") + 1
    return out
