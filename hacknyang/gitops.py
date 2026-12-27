"""호스트 실행 관리자만 쓰는 Git 동작. 강제 조작·덮어쓰기·push는 없다. 합치기(merge3)는 tree끼리만 하고 브랜치를 건드리지 않는다."""
import os
import re
import subprocess
import tempfile
from pathlib import Path

ZERO = "0" * 40
# 전역 Git 설정에 의존하지 않도록 엔진 신원을 명시한다.
IDENT = {"GIT_AUTHOR_NAME": "HackNyang Orchestrator", "GIT_AUTHOR_EMAIL": "hacknyang@localhost",
         "GIT_COMMITTER_NAME": "HackNyang Orchestrator", "GIT_COMMITTER_EMAIL": "hacknyang@localhost"}


class GitError(Exception):
    pass


# 저장소 설정에 훅·fsmonitor가 있더라도 엔진의 Git 호출에서는 실행되지 않게 한다.
SAFE = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]
# 사용자 전역·시스템 Git 설정(예: 필터 드라이버)을 읽지 않는다. 작업 폴더의 .gitattributes가
# 전역에 정의된 필터 프로그램을 호스트에서 실행시키는 일을 막고, 엔진 동작도 호스트 설정과 무관해진다.
HERMETIC = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1"}


def git(cwd, *args, env=None, check=True, raw=False) -> str:
    """cwd는 항상 신뢰하는 본 저장소다. 워커가 쓸 수 있는 작업 폴더를 cwd로 쓰지 않는다."""
    p = _run(cwd, *args, env=env)
    if check and p.returncode:
        raise GitError(f"git {' '.join(args)}: {p.stderr.decode(errors='replace').strip()}")
    out = p.stdout.decode(errors="replace")  # text=True는 CR을 줄바꿈으로 바꿔 파일 내용과 줄 수가 달라지므로 쓰지 않는다
    return out if raw else out.strip()


def _run(cwd, *args, env=None):
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # 바깥에서 주입된 Git 설정 차단
    return subprocess.run(["git", *SAFE, *args], cwd=cwd, capture_output=True, env={**inherited, **IDENT, **HERMETIC, **(env or {})})


def blob(repo, tree, path) -> bytes | None:
    """tree 안 파일의 원본 바이트. 없으면(삭제됨) None."""
    p = _run(repo, "cat-file", "blob", f"{tree}:{path}")
    return None if p.returncode else p.stdout


def head(repo) -> str:
    return git(repo, "rev-parse", "HEAD")


def ref_sha(repo, ref):
    return git(repo, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}", check=False) or None


def _wt(repo, path: Path) -> list[str]:
    """작업 폴더를 가리키는 명시적 인자. 폴더 안의 .git 파일(워커가 바꿀 수 있음)을 git이 따라가지 않게 한다."""
    admin = Path(git(repo, "rev-parse", "--absolute-git-dir")) / "worktrees" / path.name
    if not admin.is_dir():
        raise GitError(f"작업 폴더 {path.name}의 Git 관리 디렉터리가 없습니다")
    return [f"--git-dir={admin}", f"--work-tree={path}"]


def add_worktree(repo, path: Path, base: str):
    if not path.exists():
        git(repo, "worktree", "add", "-f", "--detach", str(path), base)  # -f: 폴더는 지웠지만 Git의 기록이 남은 채 죽었어도 다시 만든다
    _wt(repo, path)


def remove_worktree(repo, path: Path):
    # 이 작업이 만든 worktree만 정리한다(미커밋 변경 포함이므로 --force).
    if path.exists():
        git(repo, "worktree", "remove", "--force", str(path))


def _no_filters(repo):
    """대상 저장소 설정에 필터 드라이버가 있으면 작업 폴더를 다루지 않는다.

    워커가 .gitattributes로 그 필터를 지정하면 호스트에서 필터 프로그램이 워커가 만든 내용으로 실행되기 때문이다.
    """
    found = git(repo, "config", "--includes", "--name-only", "--get-regexp", r"^filter\.", check=False)
    if found:
        raise GitError(f"대상 저장소에 Git 필터 드라이버가 설정되어 있어 중단합니다: {found.split()[0]}")


def _no_nested(repo, wt: list[str], worktree: Path):
    """서브모듈 자리에 .git이 있으면 작업 폴더를 다루지 않는다.

    git add는 서브모듈마다 그 안에서 git status를 따로 돌리고, 그때는 그 안의 .git 설정을 따른다. 엔진은 작업 폴더에 서브모듈을
    받지 않으므로 거기에 .git이 있다면 워커가 만든 것이고, 그 설정에 적힌 필터 프로그램이 호스트에서 실행된다.
    """
    for row in git(repo, *wt, "ls-tree", "-r", "-z", "HEAD", raw=True).split("\0"):
        meta, _, path = row.partition("\t")
        if meta.startswith("160000 ") and os.path.lexists(worktree / path / ".git"):
            raise GitError(f"서브모듈 자리({path})에 Git 저장소가 생겨 중단합니다")


def tree_hash(repo, worktree: Path) -> str:
    """작업 폴더 내용의 Git tree SHA. 시험·승인·커밋을 이 값 하나에 묶는다(.gitignore 대상은 제외)."""
    _no_filters(repo)
    wt = _wt(repo, worktree)
    _no_nested(repo, wt, worktree)
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
        git(repo, *wt, "read-tree", "HEAD", env=env)
        git(repo, *wt, "add", "-A", env=env)
        return git(repo, *wt, "write-tree", env=env)


def export_tree(repo, tree, dest: Path):
    """tree SHA 그대로를 새 폴더에 꺼낸다. 시험은 작업 폴더가 아니라 이 사본에서 돌린다(무시된 파일이 섞이지 않게)."""
    _no_filters(repo)
    dest.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
        git(repo, "read-tree", tree, env=env)
        git(repo, f"--work-tree={dest}", "checkout-index", "-a", env=env)


def changed_paths(repo, base, tree) -> list[str]:
    """추가·수정·삭제된 모든 경로. 이름 변경 감지를 끄지 않으면 삭제된 원본 경로가 목록에서 빠진다."""
    out = git(repo, "diff-tree", "-r", "--no-renames", "--ignore-submodules=none", "--name-only", "-z", base, tree, raw=True)  # 공백도 경로의 일부
    return [p for p in out.split("\0") if p]


# --text: NUL 한 글자나 .gitattributes로 파일을 이진으로 만들어 내용을 숨길 수 없게 한다.
# git diff가 아닌 diff-tree: 저장소 설정(color.ui, diff.noprefix 등)이 출력 모양을 바꿔 검사를 눈멀게 하지 못한다.
PATCH = ("-c", "core.quotePath=false", "diff-tree", "-p", "--no-renames", "--no-ext-diff", "--no-textconv", "--text", "--ignore-submodules=none")


def diff(repo, base, tree) -> str:
    return git(repo, *PATCH, base, tree)


def fit(full: str, limit: int) -> tuple[str, str]:
    """긴 diff를 limit자쯤으로 줄인다. 작은 파일부터 온전히 담아, 큰 파일 하나가 다른 파일의 변경을 밀어내지 못하게 한다. (글, 덜 보이는 파일 안내)"""
    if len(full) <= limit:
        return full, ""
    parts, left, cut = re.split(r"(?m)^(?=diff --git )", full), limit, {True: {}, False: {}}  # 파일 내용의 줄은 +, -, 빈칸으로 시작하므로 머리글과 섞이지 않는다
    for n, i in enumerate(order := sorted(range(len(parts)), key=lambda i: len(parts[i]))):
        share = min(left, max(500, left // (len(order) - n)))  # 파일이 아주 많으면 몇 글자씩 나누는 대신 담을 수 있는 만큼만 담는다
        if len(parts[i]) > share:
            head = parts[i].split("\n", 1)[0]
            cut[share > 0][i] = head[len(head.removeprefix("diff --git ")) // 2 + len("diff --git ") + 1:].replace("b/", "", 1)  # a/이름 b/이름
            parts[i] = f"{parts[i][:share]}\n(이 파일의 diff {len(parts[i])}자 중 앞 {share}자만 표시)\n" if share else ""
        left -= min(share, len(parts[i]))
    names = lambda found: ", ".join([found[i] for i in sorted(found)][:20]) + (" 등" if len(found) > 20 else "")  # noqa: E731
    return "".join(parts), ". ".join(f"{what} 파일 {len(f)}개: {names(f)}" for what, f in (("전혀 보이지 않는", cut[False]), ("일부만 보이는", cut[True])) if f)


def added_lines(repo, base, tree, path) -> list[tuple[int, str]]:
    """이 경로에서 더해지거나 바뀐 줄 [(새 파일의 줄 번호, 내용)]. 이진으로 취급되는 파일도 글자로 비교한다."""
    out, n = [], 0
    for ln in git(repo, *PATCH, "--unified=0", base, tree,
                  "--", f":(literal){path}", raw=True).split("\n"):
        if m := re.match(r"@@ -\S+ \+(\d+)", ln):
            n = int(m[1])
        elif ln.startswith("+") and n:
            out.append((n, ln[1:]))
            n += 1
    return out


def merge3(repo, base, ours, theirs) -> tuple[str | None, list[str]]:
    """base에서 갈라진 두 tree를 하나로. (합친 tree, []) 또는 (None, 부딪힌 경로들). 작업 폴더도 브랜치도 쓰지 않는다.

    저장소의 병합 드라이버는 쓰지 않는다: merge-file은 .gitattributes를 읽지 않으므로 호스트에서 다른 프로그램이 돌지 않는다.
    """
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
        git(repo, "read-tree", "-i", "-m", "--aggressive", base, ours, theirs, env=env)
        sides, bad = {}, []
        for row in git(repo, "ls-files", "-u", "-z", env=env, raw=True).split("\0"):
            if row:
                meta, path = row.split("\t", 1)
                mode, sha, stage = meta.split()
                sides.setdefault(path, {})[stage] = (mode, sha)
        for path, s in sides.items():
            if set(s) != {"1", "2", "3"} or any(m not in ("100644", "100755") for m, _ in s.values()):
                bad.append(path)  # 한쪽이 지웠거나, 양쪽이 다르게 새로 만들었거나, 보통 파일이 아니다
                continue
            names = []
            for stage in "213":
                names.append(os.path.join(tmp, stage))
                Path(names[-1]).write_bytes(_run(repo, "cat-file", "blob", s[stage][1]).stdout)
            p = _run(repo, "merge-file", "-p", *names)
            modes = [s[k][0] for k in "123"]
            if p.returncode or modes[1] != modes[2] and modes[0] not in modes[1:]:  # 1 이상은 부딪힌 곳의 수, 255는 이진 파일
                bad.append(path)
                continue
            Path(names[0]).write_bytes(p.stdout)
            sha = git(repo, "hash-object", "-w", "--no-filters", names[0])
            mode = modes[1] if modes[2] == modes[0] else modes[2]
            git(repo, "update-index", "--force-remove", "--", path, env=env)
            git(repo, "update-index", "--add", "--cacheinfo", f"{mode},{sha},{path}", env=env)
        return (None, sorted(bad)) if bad else (git(repo, "write-tree", env=env), [])


def tree_of(repo, commit) -> str:
    return git(repo, "rev-parse", "--verify", f"{commit}^{{tree}}")


def has_file(repo, commit, path) -> bool:
    return git(repo, "cat-file", "-t", f"{commit}:{path}", check=False) == "blob"


def commit_tree(repo, tree, parent, message, date) -> str:
    """날짜·신원을 고정하므로 같은 입력이면 같은 커밋 SHA가 나온다(재실행해도 중복 커밋 없음)."""
    return git(repo, "commit-tree", tree, "-p", parent, "-m", message,
               env={"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})


def drop_ref(repo, ref, sha):
    """우리가 만든 것(sha)일 때만 지운다."""
    git(repo, "update-ref", "-d", ref, sha)


def create_ref(repo, ref, sha):
    """ref가 없을 때만 만든다. 이미 같은 대상을 가리키면 통과, 다르면 모호하므로 중단."""
    existing = git(repo, "rev-parse", "-q", "--verify", ref, check=False) or None
    if existing == sha:
        return
    if existing is not None:
        raise GitError(f"{ref}가 이미 다른 대상({existing[:12]})을 가리킵니다. 덮어쓰지 않고 중단합니다")
    git(repo, "update-ref", ref, sha, ZERO)
