"""나눈 계획: 워커가 낸 글을 읽어 검사하고 순서를 따진다. 부작용이 없는 함수만 둔다.

계획은 자료이지 지시가 아니다. 여기서 거른 뒤 사람이 승인한 것만 실행한다(conductor.py).
일마다 있어야 하는 것: id(이름), what(할 일), paths(바꿀 곳), done(끝났다는 기준), after(먼저 끝나야 하는 일). check(이 일만 확인할 시험 파일)는 있으면 쓴다.
"""
import hashlib
import json
import re

from .runners import policy

MAX_ITEMS, MAX_PATHS, MAX_DRAFTS = 8, 12, 2  # 일의 수, 일 하나가 바꿀 곳의 수, 계획을 다시 세우는 횟수
ANSWER_LIMIT = 24_000  # 계획이 담긴 답의 상한. 넘으면 잘린 계획이 되므로 거절한다
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,23}")
ASK = ("\n\n이 요구사항을 서로 기다리지 않고 따로 끝낼 수 있는 일 여러 개로 나눌 수 있으면, 계획 대신 아래 형식의 JSON 하나만 답하라. 일마다 다른 "
       "워커가 자기 작업 폴더에서 맡고, 엔진이 결과를 합쳐 전체 시험을 다시 돌린다. 작은 일이거나 나누면 서로 계속 기다려야 하면 나누지 말고 위의 구현 계획만 답하라.\n"
       '{"items": [{"id": "영문 소문자, 숫자, -", "what": "할 일", "paths": ["반드시 바뀌어야 하는 파일. 폴더 전체면 끝에 /"], '
       '"done": "끝났다는 기준", "after": ["먼저 끝나야 하는 일의 id"], "check": ["이 일만 확인할 수 있는, 이미 있는 시험 파일. 없으면 빈 목록"]}]}\n'
       f"일은 {MAX_ITEMS}개까지다. 적은 곳 밖의 파일은 쓸 수 없고, 적은 파일을 바꾸지 않으면 끝난 것으로 보지 않는다. 같은 파일을 두 일이 고치면 합칠 때 부딪힐 수 있으니 피하고, 필요하면 after로 순서를 정하라.")


def read(text) -> tuple[list | None, str | None]:
    """(일 목록, 읽지 못한 까닭). 나누지 않은 답이면 (None, None)이고, 지금처럼 한 줄로 간다."""
    text = re.sub(r"\A```\w*\s*|\s*```\Z", "", (text or "").strip())
    keys = [bool(re.search(rf'"{k}"\s*:', text)) for k in ("items", "paths", "done")]
    if not all(keys) and not re.match(r'\{\s*"items"\s*:', text):  # 응답의 모양을 설명하는 보통의 계획에도 "items"는 나온다
        return None, None
    if len(text) > ANSWER_LIMIT:
        return None, f"계획이 너무 깁니다({len(text)}자)"
    try:
        d = json.loads(text[text.find("{"):text.rfind("}") + 1])
    except (ValueError, RecursionError) as e:
        return None, f"계획의 JSON을 읽을 수 없습니다: {e}"
    items = d.get("items") if isinstance(d, dict) else None
    if not isinstance(items, list) or not items:
        return None, "items에 일이 하나도 없습니다"
    return items, None


def _texts(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v)


def cycle(after: dict) -> list | None:
    """서로 물고 물리는 일들을 [a, b, a]처럼. 없으면 None."""
    done, path = set(), []

    def walk(k):
        if k in path:
            return path[path.index(k):] + [k]
        if k in done:
            return None
        path.append(k)
        for n in after[k]:
            if n in after and (found := walk(n)):
                return found
        done.add(path.pop())
        return None
    return next((c for k in after if (c := walk(k))), None)


def check(items, rules, exists, root) -> tuple[list[dict], list[str]]:
    """(정돈한 일 목록, 거절하는 까닭들). exists(경로)는 시작 커밋에 그 파일이 있는가, root는 링크 우회를 확인할 폴더."""
    if len(items) > MAX_ITEMS:
        return [], [f"일을 {len(items)}개로 너무 많이 나눴습니다. {MAX_ITEMS}개까지입니다"]
    out, bad = [], []
    for n, it in enumerate(items, 1):
        if not isinstance(it, dict):
            bad.append(f"{n}번째 일의 형식이 잘못되었습니다")
            continue
        key = it.get("id")
        name = f"일 {key!r}" if isinstance(key, str) and key else f"{n}번째 일"
        if not isinstance(key, str) or not ID.fullmatch(key):
            bad.append(f"{name}: id는 영문 소문자, 숫자, -로 24자까지입니다")
        for field, what, most in (("what", "할 일", 1000), ("done", "끝났다는 기준", 500)):
            if not isinstance(it.get(field), str) or not it[field].strip():
                bad.append(f"{name}: {what}({field})이 없습니다")
            elif len(it[field]) > most:
                bad.append(f"{name}: {what}({field})이 {most}자를 넘습니다")
        after, tests = it.get("after") or [], it.get("check") or []
        if not _texts(after):
            bad.append(f"{name}: 먼저 끝나야 하는 일(after)의 형식이 잘못되었습니다")
            after = []
        paths = []
        if not _texts(it.get("paths")) or not it["paths"]:
            bad.append(f"{name}: 바꿀 곳(paths)이 없습니다")
        elif len(it["paths"]) > MAX_PATHS:
            bad.append(f"{name}: 바꿀 곳이 {len(it['paths'])}개로 너무 많습니다. {MAX_PATHS}개까지입니다")
        else:
            for p in it["paths"]:
                rel = policy.rel_path("Write", {"file_path": p}, root)
                if rel in (None, ".") or re.search(r"[*?\[\]]", p):
                    bad.append(f"{name}: {p!r}는 바꿀 곳으로 쓸 수 없습니다. 저장소 안의 파일이나 폴더를 정확히 적어야 합니다")
                    continue
                j = policy.judge("implement", "Write", {"file_path": rel}, rules, root)
                if j["verdict"] == "deny":
                    bad.append(f"{name}: {rel}은 바꿀 수 없는 곳입니다. {j['reason']} (규칙 {j['rule']})")
                paths.append(rel + "/" if p.endswith("/") else rel)
        if not _texts(tests):
            bad.append(f"{name}: 확인할 시험(check)의 형식이 잘못되었습니다")
            tests = []
        checks = []
        for p in tests:
            rel = policy.rel_path("Read", {"file_path": p}, root)
            if rel is None or rel.startswith("-") or not exists(rel):
                bad.append(f"{name}: 확인할 시험 {p!r}이 저장소에 없습니다")
            else:
                checks.append(rel)
        out.append({"id": key if isinstance(key, str) else f"#{n}", "what": str(it.get("what")).strip(), "paths": list(dict.fromkeys(paths)),
                    "done": str(it.get("done")).strip(), "after": list(dict.fromkeys(after)), "check": list(dict.fromkeys(checks))})
    ids = [i["id"] for i in out]
    if twice := sorted({i for i in ids if ids.count(i) > 1}):
        bad.append(f"같은 id를 두 번 썼습니다: {', '.join(twice)}")
    for i in out:
        if unknown := [a for a in i["after"] if a not in ids]:
            bad.append(f"일 {i['id']!r}: 없는 일을 기다립니다: {', '.join(unknown)}")
    if loop := cycle({i["id"]: i["after"] for i in out}):
        bad.append(f"일들이 서로를 기다려 아무것도 시작할 수 없습니다: {' → '.join(loop)}")
    return out, bad


def digest(items, base, prompt) -> str:
    """승인을 묶는 지문. 보여 준 계획, 시작 커밋, 요구사항 가운데 하나라도 다르면 다른 계획이다."""
    return hashlib.sha256(json.dumps([items, base, prompt], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def upstream(items, key) -> set:
    """이 일이 (곧바로든 건너서든) 기다리는 일 전부."""
    after, out, todo = {i["id"]: i["after"] for i in items}, set(), [key]
    while todo:
        new = set(after[todo.pop()]) - out
        out |= new
        todo += new
    return out


def covers(paths, path) -> bool:
    return any(path == p or p.endswith("/") and path.startswith(p) for p in paths)


def untouched(paths, changed) -> list[str]:
    """바꾸기로 해 놓고 바꾸지 않은 곳."""
    return [p for p in paths if not any(covers([p], c) for c in changed)]


def notes(items) -> list[str]:
    """거절할 일은 아니지만 사람이 알고 승인해야 하는 것."""
    out = []
    for n, a in enumerate(items):
        for b in items[n + 1:]:
            if a["id"] in upstream(items, b["id"]) or b["id"] in upstream(items, a["id"]):
                continue
            if same := sorted({p if covers([q], p) else q for p in a["paths"] for q in b["paths"] if covers([q], p) or covers([p], q)}):
                out.append(f"{a['id']}와 {b['id']}이(가) 같은 곳({', '.join(same)})을 함께 바꿉니다. 합칠 때 부딪힐 수 있습니다")
    if none := [i["id"] for i in items if not i["check"]]:
        out.append(f"따로 확인할 시험이 적혀 있지 않은 일: {', '.join(none)}. 혼자서 판정할 수 없으면 합친 뒤의 전체 시험으로만 확인합니다")
    return out


def as_text(items) -> str:
    """워커와 검토자에게 보여 주는 계획."""
    return "\n".join(f"- [{i['id']}] {i['what']}\n  바꿀 곳: {', '.join(i['paths'])}\n  끝났다는 기준: {i['done']}"
                     + (f"\n  먼저 끝나야 하는 일: {', '.join(i['after'])}" if i["after"] else "") for i in items)
