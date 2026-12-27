"""나눈 계획의 검사와 tree 합치기. 정답을 먼저 적고, 무작위 입력은 느리지만 틀릴 수 없는 방법과 견준다."""
import itertools
import json
import random
import subprocess

import pytest

from hacknyang import gitops, split

RULES = [{"id": "PRJ-PROTECT", "version": 1, "paths": ["tests/"], "effect": "deny", "reason": "보호된 경로"}]


def item(key, after=(), paths=None, **kw):
    return {"id": key, "what": f"{key} 만들기", "paths": paths or [f"src/{key}.py"], "done": "시험 통과", "after": list(after), **kw}


def check(items, tmp_path, exists=lambda p: p.startswith("tests/")):
    return split.check(items, RULES, exists, str(tmp_path))


def test_a_plain_answer_is_not_a_split():
    for text in ("계획: a.py에 함수를 더한다", "", None, "items를 정렬한다", '"items": 1', '응답은 {"items": [{"id": 1}], "total": 3} 모양이다', '{"verdict": "pass"}'):
        assert split.read(text) == (None, None)


@pytest.mark.parametrize("text", ['{"items": []}', '{"items": "a"}', '{"items": [}', '{"items": [' + '1,' * 20000 + ']}', '{"items": ' + "[" * 9000])
def test_a_broken_split_is_refused_not_run_as_one_line(text):
    items, why = split.read(text)
    assert items is None and why


def test_reads_the_plan_inside_prose():
    items, why = split.read("이렇게 나눕니다.\n```json\n" + json.dumps({"items": [item("a"), item("b", ["a"])]}) + "\n```")
    assert why is None and [i["id"] for i in items] == ["a", "b"]


@pytest.mark.parametrize("items, word", [
    ([item("a", ["b"]), item("b", ["a"])], "a → b → a"),
    ([item("a", ["a"]), item("b")], "a → a"),
    ([item("a", ["c"]), item("b", ["a"]), item("c", ["b"])], "서로를 기다려"),
    ([item("a", ["z"]), item("b")], "없는 일을 기다립니다: z"),
    ([item(f"i{n}") for n in range(9)], "너무 많이"),
    ([item("a"), item("a")], "두 번"),
    ([item("a"), {**item("b"), "what": " "}], "할 일"),
    ([item("a"), {**item("b"), "done": None}], "끝났다는 기준"),
    ([item("a"), {**item("b"), "paths": []}], "바꿀 곳"),
    ([item("a"), {**item("b"), "after": "a"}], "after"),
    ([item("a"), item("B 1")], "id는"),
    ([item("a"), "b"], "형식"),
    ([item("a"), item("b", paths=["../x"])], "바꿀 곳으로 쓸 수 없습니다"),
    ([item("a"), item("b", paths=["/etc/passwd"])], "바꿀 곳으로 쓸 수 없습니다"),
    ([item("a"), item("b", paths=["."])], "바꿀 곳으로 쓸 수 없습니다"),
    ([item("a"), item("b", paths=["src/*"])], "바꿀 곳으로 쓸 수 없습니다"),
    ([item("a"), item("b", paths=["src/\u202eab.py"])], "바꿀 곳으로 쓸 수 없습니다"),
    ([item("a"), item("b", paths=["tests/test_a.py"])], "바꿀 수 없는 곳"),
    ([item("a"), item("b", paths=[".git/config"])], "바꿀 수 없는 곳"),
    ([item("a"), item("b", paths=[f"f{n}" for n in range(13)])], "너무 많습니다"),
    ([item("a"), item("b", check=["nope.py"])], "저장소에 없습니다"),
    ([item("a"), item("b", check=["--co"])], "저장소에 없습니다"),
])
def test_refuses_with_the_reason(items, word, tmp_path):
    _, bad = check(items, tmp_path)
    assert any(word in b for b in bad), bad


def test_a_good_plan_passes(tmp_path):
    out, bad = check([item("a", check=["tests/test_a.py"]), item("b", ["a"], ["src/b/"]), item("c", ["a", "b"])], tmp_path)
    assert bad == [] and out[1]["paths"] == ["src/b/"] and split.upstream(out, "c") == {"a", "b"}
    assert split.digest(out, "x", "p") != split.digest(out, "y", "p") != split.digest(out[:2], "y", "p")


def test_cycles_match_brute_force():
    """무작위 화살표 3000벌: '아무 순서로도 시작할 수 없다'를 순열로 확인한 답과 같아야 한다."""
    rnd = random.Random(5)
    seen = {True: 0, False: 0}
    for _ in range(3000):
        n = rnd.randint(1, 5)
        after = {k: [j for j in range(n) if rnd.random() < .28] for k in range(n)}
        ok = any(all(p.index(j) < p.index(k) for k in after for j in after[k]) for p in itertools.permutations(range(n)))
        found = split.cycle(after)
        assert (found is None) == ok, after
        if found:
            assert found[0] == found[-1] and all(b in after[a] for a, b in zip(found, found[1:]))
        seen[ok] += 1
    assert min(seen.values()) > 500, "두 경우를 모두 충분히 보아야 한다"


def test_untouched_and_covers():
    assert split.untouched(["a.py", "d/"], ["a.py"]) == ["d/"]
    assert split.untouched(["a.py", "d/"], ["d/x", "a.py"]) == []
    assert not split.covers(["src/a"], "src/ab") and not split.covers(["src/a"], "src/a/b") and split.covers(["src/a/"], "src/a/b")


def test_notes_name_shared_files(tmp_path):
    out, _ = check([item("a", paths=["src/x.py"]), item("b", paths=["src/"]), item("c", ["a", "b"], ["src/x.py"])], tmp_path)
    assert [n for n in split.notes(out) if "부딪힐" in n] == ["a와 b이(가) 같은 곳(src/x.py)을 함께 바꿉니다. 합칠 때 부딪힐 수 있습니다"]


# ── 합치기 ──

@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    gitops.git(r, "init", "-q")
    return r


def tree(repo, files):
    """{경로: 바이트}를 tree로. 빈 dict면 빈 tree."""
    idx = {"GIT_INDEX_FILE": str(repo / ".git" / "t-index")}
    gitops.git(repo, "read-tree", "--empty", env=idx)
    for p, body in files.items():
        sha = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input=body, capture_output=True, check=True).stdout.decode().strip()
        gitops.git(repo, "update-index", "--add", "--cacheinfo", f"100644,{sha},{p}", env=idx)
    return gitops.git(repo, "write-tree", env=idx)


def files(repo, t):
    return {p: gitops.blob(repo, t, p) for p in gitops.git(repo, "ls-tree", "-r", "--name-only", "-z", t, raw=True).split("\0") if p}


BASE = {"a": b"1\n2\n3\n4\n5\n6\n7\n", "b": b"b\n", "d/x": b"x\n"}


@pytest.mark.parametrize("ours, theirs, want", [
    ({"a": b"0\n2\n3\n4\n5\n6\n7\n"}, {"a": b"1\n2\n3\n4\n5\n6\n8\n"}, {"a": b"0\n2\n3\n4\n5\n6\n8\n"}),
    ({"a": b"X\n"}, {"b": b"Y\n"}, {"a": b"X\n", "b": b"Y\n"}),
    ({"n": b"new\n"}, {"n": b"new\n"}, {"n": b"new\n"}),
    ({"b": None}, {"a": b"X\n"}, {"b": None, "a": b"X\n"}),
    ({"b": None}, {"b": None}, {"b": None}),
    ({"a": b"X\n"}, {"a": b"Y\n"}, ["a"]),
    ({"b": None}, {"b": b"Y\n"}, ["b"]),
    ({"n": b"1\n"}, {"n": b"2\n"}, ["n"]),
    ({"b": b"\0\1"}, {"b": b"\0\2"}, ["b"]),
    ({"b": b"b"}, {"b": b"b\n\n"}, ["b"]),
])
def test_merge(repo, ours, theirs, want):
    def with_(change):
        return tree(repo, {k: v for k, v in {**BASE, **change}.items() if v is not None})
    got, bad = gitops.merge3(repo, tree(repo, BASE), with_(ours), with_(theirs))
    assert bad == want if isinstance(want, list) else (bad == [] and got == with_(want))


def test_a_file_against_a_folder_is_not_lost(repo):
    """한쪽은 b를 파일로 고치고 다른 쪽은 b/를 폴더로 바꿨다. 어느 쪽도 말없이 사라지면 안 된다."""
    try:
        got, bad = gitops.merge3(repo, tree(repo, BASE), tree(repo, {**BASE, "b": b"B\n"}), tree(repo, {"a": BASE["a"], "d/x": b"x\n", "b/y": b"y\n"}))
    except gitops.GitError:
        return
    assert bad


def test_merge_ignores_repository_drivers(repo, tmp_path):
    """저장소가 정한 병합 프로그램이 호스트에서 돌지 않는다."""
    mark = tmp_path / "ran"
    gitops.git(repo, "config", "merge.evil.driver", f"touch {mark}")
    base = {**BASE, ".gitattributes": b"* merge=evil\n"}
    gitops.merge3(repo, tree(repo, base), tree(repo, {**base, "a": b"X\n"}), tree(repo, {**base, "a": b"Y\n"}))
    assert not mark.exists()


def test_merge_never_drops_a_change(repo):
    """무작위 80벌: 합쳤다고 답했으면, 한쪽만 바꾼 파일은 그쪽 그대로이고 아무도 안 바꾼 파일은 그대로다."""
    rnd = random.Random(7)
    names, clean = ["a", "b", "c", "d/e"], 0
    for _ in range(80):
        pick = lambda: rnd.choice([b"1\n", b"2\n", b"3\n", None])  # noqa: E731
        base, x, y = ({n: pick() for n in names} for _ in range(3))
        x, y = ({n: s[n] if rnd.random() < .4 else base[n] for n in names} for s in (x, y))
        t = [tree(repo, {k: v for k, v in s.items() if v is not None}) for s in (base, x, y)]
        got, bad = gitops.merge3(repo, *t)
        both = [n for n in names if x[n] != base[n] and y[n] != base[n] and x[n] != y[n]]
        assert sorted(bad) == sorted(both)
        if got:
            clean += 1
            assert files(repo, got) == {n: v for n in names if (v := x[n] if x[n] != base[n] else y[n]) is not None}
    assert 15 < clean < 78
