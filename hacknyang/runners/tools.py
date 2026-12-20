"""Codex 러너가 직접 실행하는 파일 도구. 이름, 입력, 정책은 Claude의 것과 같다. 샌드박스 안에서만 쓴다.

부르기 전에 policy.judge를 통과해야 한다. 여기서도 rel_path로 다시 풀어, 확인한 그 경로만 연다.
"""
import os
import re
from fnmatch import fnmatchcase

from . import policy

LINES, WIDTH, HITS = 2000, 2000, 200  # 한 번에 돌려주는 줄 수, 줄 길이, 찾은 항목 수
BIG = 2 * 1024 * 1024

text = {"type": "string"}
SPECS = {
    "Read": ("/work 안의 글 파일을 줄 번호와 함께 읽는다.", {"file_path": text, "offset": {"type": "integer", "minimum": 1}, "limit": {"type": "integer", "minimum": 1}}, ["file_path"]),
    "Glob": ("파일 이름 패턴으로 찾는다. 예: src/**/*.py", {"pattern": text, "path": text}, ["pattern"]),
    "Grep": ("파일 내용을 파이썬 정규식으로 찾는다. 결과는 경로:줄:내용이다.", {"pattern": text, "path": text, "glob": text}, ["pattern"]),
    "Write": ("파일 전체를 새로 쓴다. 사람의 승인을 기다린다.", {"file_path": text, "content": text}, ["file_path", "content"]),
    "Edit": ("파일에서 old_string을 new_string으로 바꾼다. 사람의 승인을 기다린다. old_string은 파일에 한 번만 있어야 한다.",
             {"file_path": text, "old_string": text, "new_string": text, "replace_all": {"type": "boolean"}}, ["file_path", "old_string", "new_string"]),
}


def spec(name: str) -> dict:
    about, props, need = SPECS[name]
    return {"type": "function", "name": name, "description": about, "deferLoading": False,
            "inputSchema": {"type": "object", "properties": props, "required": need, "additionalProperties": False}}


class Bad(Exception):
    """도구를 쓸 수 없는 까닭. 모델에게 그대로 알려 준다."""


def _full(tool, inp):
    rel = policy.rel_path(tool, inp, policy.WORK)
    if rel is None:
        raise Bad("작업 폴더 밖이거나 허용되지 않는 경로입니다")
    return os.path.join(os.path.realpath(policy.WORK), rel)


def _load(path) -> str:
    if not os.path.isfile(path):
        raise Bad("없는 파일입니다")
    if os.path.getsize(path) > BIG:
        raise Bad("파일이 너무 큽니다")
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _files(top):
    """링크는 따라가지 않는다. 작업 폴더 밖으로 이어질 수 있다."""
    if os.path.isfile(top):
        yield top
    for folder, dirs, names in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d != ".git" and not os.path.islink(os.path.join(folder, d)))
        yield from (p for n in sorted(names) if not os.path.islink(p := os.path.join(folder, n)))


def _match(rel, pattern) -> bool:
    """**는 0개 이상의 폴더. 폴더를 적지 않은 패턴은 그 자리의 파일만 본다."""
    rel, pattern = rel.split("/"), pattern.split("/")

    def go(i, j):
        if j == len(pattern):
            return i == len(rel)
        if pattern[j] == "**":
            return any(go(k, j + 1) for k in range(i, len(rel) + 1))
        return i < len(rel) and fnmatchcase(rel[i], pattern[j]) and go(i + 1, j + 1)
    return go(0, 0)


def run(tool: str, inp: dict) -> str:
    """도구 하나를 실행한 결과 글. 쓰기는 호스트가 승인한 입력으로만 부른다."""
    try:
        path = _full(tool, inp)
        if tool == "Read":
            rows = _load(path).split("\n")
            first = max(1, int(inp.get("offset") or 1))
            part = rows[first - 1:first - 1 + min(LINES, int(inp.get("limit") or LINES))]
            out = "\n".join(f"{n:>6}\t{row[:WIDTH]}" for n, row in enumerate(part, first))
            return out + (f"\n(전체 {len(rows)}줄 중 {first}~{first + len(part) - 1}줄)" if len(part) < len(rows) else "")
        root = os.path.realpath(policy.WORK)
        if tool == "Glob":
            hits = [os.path.relpath(p, root) for p in _files(path) if _match(os.path.relpath(p, path), inp["pattern"])]
            return _list(hits)
        if tool == "Grep":
            # shortcut: 파이썬 re라 나쁜 정규식은 느릴 수 있다. 단계의 제한 시간이 끊으며, 자주 걸리면 rg로 바꾼다
            rx, hits = re.compile(inp["pattern"]), []
            for p in _files(path):
                if inp.get("glob") and not fnmatchcase(os.path.basename(p), inp["glob"]):
                    continue
                try:
                    rows = _load(p).split("\n")
                except (Bad, UnicodeDecodeError):
                    continue
                hits += [f"{os.path.relpath(p, root)}:{n}:{row[:300]}" for n, row in enumerate(rows, 1) if rx.search(row)]
                if len(hits) > HITS:
                    break
            return _list(hits)
        if tool == "Edit":
            old, new, now = inp["old_string"], inp["new_string"], _load(path)
            count = now.count(old) if old else 0
            if not count or count > 1 and not inp.get("replace_all"):
                raise Bad(f"old_string이 파일에 {count}번 있습니다. 정확히 한 번 나오는 글을 적으세요")
            body = now.replace(old, new)
        else:
            body = inp["content"]
        data = body.encode()  # 글이 아니면 파일을 열기 전에 여기서 멈춘다
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return "썼습니다"
    except (KeyError, TypeError, ValueError, AttributeError, OSError, re.error) as e:  # UnicodeDecodeError는 ValueError다
        raise Bad(f"도구를 쓸 수 없습니다: {type(e).__name__}") from None


def _list(hits):
    return "\n".join(hits[:HITS]) + (f"\n(처음 {HITS}개만)" if len(hits) > HITS else "") if hits else "찾은 것이 없습니다"
