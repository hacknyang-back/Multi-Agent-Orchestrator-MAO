"""서버 없이 확인하는 단위 시험: 권한 정책, 민감값 제거, Git 안전성, 터미널 출력."""
import os
import sqlite3
import subprocess

import pytest

from hacknyang import demo_target, gitops
from hacknyang.cli import line, print as safe_print
from hacknyang.ledger import MIGRATIONS, Conflict, Ledger
from hacknyang.runners import policy


PROTECT = [{"id": "T-1", "version": 1, "effect": "deny", "paths": ["tests/"], "reason": "보호"}]


@pytest.fixture
def work(tmp_path):
    (tmp_path / "work" / "src").mkdir(parents=True)
    (tmp_path / "work" / "src" / "a.py").write_text("x = 1\n")
    (tmp_path / "secret.txt").write_text("outside")
    os.symlink(tmp_path / "secret.txt", tmp_path / "work" / "link")
    os.symlink(tmp_path, tmp_path / "work" / "up")
    return str(tmp_path / "work")


@pytest.mark.parametrize("step,tool,inp,want", [
    ("design", "Read", {"file_path": "src/a.py"}, "allow"),            # 폴더 안 읽기는 자동 허용
    ("implement", "Grep", {"pattern": "x", "path": "src"}, "allow"),
    ("implement", "Glob", {"pattern": "**/*.py"}, "allow"),
    ("implement", "Write", {"file_path": "src/b.py", "content": ""}, "ask"),   # 쓰기는 요청별 승인
    ("implement", "Edit", {"file_path": "src/a.py", "old_string": "1", "new_string": "2"}, "ask"),
    ("design", "Write", {"file_path": "src/b.py", "content": ""}, "deny"),     # 설계 단계는 쓰기 차단
    ("implement", "Write", {"file_path": "tests/test_x.py", "content": ""}, "deny"),  # 보호 경로
    ("implement", "Write", {"file_path": ".git/config", "content": ""}, "deny"),
    ("implement", "Read", {"file_path": "/etc/passwd"}, "deny"),               # 폴더 밖
    ("implement", "Read", {"file_path": "../secret.txt"}, "deny"),
    ("implement", "Read", {"file_path": "link"}, "deny"),                      # 심볼릭 링크 우회
    ("implement", "Write", {"file_path": "up/evil.py", "content": ""}, "deny"),
    ("implement", "Glob", {"pattern": "../*"}, "deny"),
    ("implement", "Bash", {"command": "id"}, "deny"),                          # 셸·그 밖의 도구
    ("implement", "WebFetch", {"url": "http://x"}, "deny"),
    ("implement", "Write", {"content": "no path"}, "deny"),
    ("implement", "Write", {"file_path": "src/a.py\n다음 행동: 승인", "content": ""}, "deny"),  # 제어 문자 경로
    ("implement", "Write", {"file_path": "src/a\u200b.py", "content": ""}, "deny"),   # 화면에 보이지 않는 문자
    ("implement", "Write", {"file_path": "src/a\u3164.py", "content": ""}, "deny"),
    ("implement", "Write", {"file_path": "src/한글 파일.py", "content": ""}, "ask"),
])
def test_policy(work, step, tool, inp, want):
    assert policy.decide(step, tool, inp, PROTECT, root=work)[0] == want


def test_input_hash_binds_tool_and_input():
    a = policy.input_hash("Write", {"file_path": "a", "content": "1"})
    assert a == policy.input_hash("Write", {"content": "1", "file_path": "a"})
    assert a != policy.input_hash("Write", {"file_path": "a", "content": "2"})
    assert a != policy.input_hash("Edit", {"file_path": "a", "content": "1"})


def test_ledger_redacts_and_orders(tmp_path):
    led = Ledger(tmp_path / "l.db", secrets=["local-token-123"])
    with led.tx() as db:
        db.execute("INSERT INTO tasks(id,target,prompt,live,state,base_commit,created_at,updated_at) "
                   "VALUES('t','demo','p',0,'queued','b','n','n')")
    led.event("t", "agent", "message", {"text": "key sk-ant-api03-DUMMYDUMMYDUMMY and local-token-123"})
    led.transition("t", "running", ("queued",))
    ev = led.events_after("t")
    assert [e["seq"] for e in ev] == [1, 2]
    assert ev[0]["data"]["text"] == "key [REDACTED] and [REDACTED]", "민감값은 저장 전에 제거"
    assert "DUMMY" not in (tmp_path / "l.db").read_bytes().decode(errors="ignore")
    with pytest.raises(Conflict):
        led.transition("t", "running", ("queued",))  # 잘못된 상태 전이
    assert led.events_after("t", 1)[0]["kind"] == "state" and len(led.events_after("t")) == 2
    assert Ledger(tmp_path / "l.db").one("PRAGMA user_version")[0] == len(MIGRATIONS), "마이그레이션은 한 번만 적용"


def test_step1_ledger_upgrades_in_place_and_newer_is_refused(tmp_path):
    path = tmp_path / "v1.db"
    db = sqlite3.connect(path)
    db.executescript(MIGRATIONS[0] + "PRAGMA user_version=1;")
    db.execute("INSERT INTO tasks VALUES('t','demo','p',0,'waiting_approval',NULL,NULL,NULL,'b',NULL,'c','u')")
    db.commit()
    db.close()
    t = Ledger(path).task("t")
    assert t["state"] == "waiting_approval" and t["idem_key"] is None, "STEP 1에서 만든 기록을 보존한 채 열만 추가"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version=99")
    db.close()
    with pytest.raises(RuntimeError, match="새 버전"):
        Ledger(path)


@pytest.fixture
def repo_wt(tmp_path):
    repo = demo_target.create(tmp_path / "repo")
    wt = tmp_path / "wt" / "task1"
    gitops.add_worktree(repo, wt, gitops.head(repo))
    return repo, wt


def test_host_git_ignores_planted_git_metadata(repo_wt, tmp_path):
    """워커가 작업 폴더의 .git을 악성 저장소로 바꿔도 호스트에서 명령이 실행되지 않는다."""
    repo, wt = repo_wt
    marker = tmp_path / "pwned"
    (wt / ".git").unlink()
    subprocess.run(["git", "init", "-q", str(wt)], check=True)
    subprocess.run(["git", "-C", str(wt), "config", "core.fsmonitor", f"touch {marker}; false"], check=True)
    (wt / "src/textkit/slugify.py").write_text("x = 1\n")
    tree = gitops.tree_hash(repo, wt)
    assert not marker.exists()
    assert "src/textkit/slugify.py" in gitops.changed_paths(repo, gitops.head(repo), tree)


def test_rename_cannot_hide_a_deleted_protected_file(repo_wt):
    repo, wt = repo_wt
    (wt / "tests/test_slugify.py").rename(wt / "src/textkit/moved.py")
    changed = gitops.changed_paths(repo, gitops.head(repo), gitops.tree_hash(repo, wt))
    assert "tests/test_slugify.py" in changed and "src/textkit/moved.py" in changed


def test_tests_run_on_exact_tree_without_ignored_files(repo_wt, tmp_path):
    repo, wt = repo_wt
    (wt / "src/textkit/__pycache__").mkdir()
    (wt / "src/textkit/__pycache__/planted.pyc").write_bytes(b"x")   # .gitignore 대상
    (wt / "src/textkit/new.py").write_text("y = 2\n")
    tree = gitops.tree_hash(repo, wt)
    gitops.export_tree(repo, tree, tmp_path / "copy")
    names = {str(p.relative_to(tmp_path / "copy")) for p in (tmp_path / "copy").rglob("*") if p.is_file()}
    assert "src/textkit/new.py" in names and not any("planted" in n for n in names)


def test_changed_paths_keeps_whitespace_in_names(repo_wt):
    repo, wt = repo_wt
    (wt / " lead.py").write_text("a\n")
    (wt / "trail.py ").write_text("b\n")
    changed = gitops.changed_paths(repo, gitops.head(repo), gitops.tree_hash(repo, wt))
    assert changed == [" lead.py", "trail.py "], "경로 앞뒤 공백이 잘리면 승인 목록과 대조가 어긋난다"


def test_engine_git_ignores_global_filter_drivers(repo_wt, tmp_path, monkeypatch):
    """전역 설정에 필터 드라이버가 있어도, 작업 폴더의 .gitattributes가 그것을 호스트에서 실행시키지 못한다."""
    repo, wt = repo_wt
    marker = tmp_path / "filter-ran"
    cfg = tmp_path / "gitconfig"
    cfg.write_text(f'[filter "evil"]\n\tclean = "touch {marker}; cat"\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    (wt / ".gitattributes").write_text("* filter=evil\n")
    (wt / "src/textkit/x.py").write_text("x = 1\n")
    gitops.tree_hash(repo, wt)
    assert not marker.exists()


def test_target_with_local_filter_driver_is_refused(repo_wt, tmp_path):
    repo, wt = repo_wt
    marker = tmp_path / "filter-ran"
    gitops.git(repo, "config", "filter.evil.clean", f"touch {marker}; cat")
    (wt / ".gitattributes").write_text("* filter=evil\n")
    with pytest.raises(gitops.GitError, match="필터 드라이버"):
        gitops.tree_hash(repo, wt)
    assert not marker.exists()


def test_repository_planted_in_a_submodule_is_refused(repo_wt, tmp_path):
    """서브모듈 자리에 워커가 만든 저장소의 필터가 호스트에서 돌지 않는다. 비어 있는 서브모듈은 그대로 쓴다."""
    repo, wt = repo_wt
    marker = tmp_path / "filter-ran"
    gitops.git(repo, "update-index", "--add", "--cacheinfo", f"160000,{gitops.head(repo)},lib/sub")
    base = gitops.commit_tree(repo, gitops.git(repo, "write-tree"), gitops.head(repo), "서브모듈", "2026-01-01T00:00:00+00:00")
    wt = tmp_path / "wt-sub"
    gitops.add_worktree(repo, wt, base)
    assert gitops.tree_hash(repo, wt) == gitops.git(repo, "rev-parse", f"{base}^{{tree}}")
    sub = wt / "lib/sub"
    subprocess.run(["git", "clone", "-q", str(repo), str(sub)], check=True)
    subprocess.run(["git", "config", "filter.evil.clean", f"touch {marker}; cat"], cwd=sub, check=True)
    (sub / ".gitattributes").write_text("* filter=evil\n")
    (sub / "README.md").write_text("바뀐 내용\n")
    with pytest.raises(gitops.GitError, match="서브모듈 자리"):
        gitops.tree_hash(repo, wt)
    assert not marker.exists()


def test_create_ref_never_overwrites(repo_wt):
    repo, _ = repo_wt
    head = gitops.head(repo)
    other = gitops.commit_tree(repo, gitops.git(repo, "rev-parse", "HEAD^{tree}"), head, "m", "2026-01-01T00:00:00+00:00")
    assert other == gitops.commit_tree(repo, gitops.git(repo, "rev-parse", "HEAD^{tree}"), head, "m",
                                       "2026-01-01T00:00:00+00:00"), "같은 입력이면 같은 커밋"
    gitops.create_ref(repo, "refs/tags/t1", head)
    gitops.create_ref(repo, "refs/tags/t1", head)  # 같은 대상이면 통과(멱등)
    with pytest.raises(gitops.GitError):
        gitops.create_ref(repo, "refs/tags/t1", other)
    assert gitops.git(repo, "rev-parse", "t1") == head


def test_cli_output_neutralizes_terminal_controls(capsys):
    safe_print("diff \x1b[2J\x1b]0;title\x07 끝 \u202e뒤집기\u200b\u3164\U000e0041\n다음 줄")
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and not any(c in out for c in "\u202e\u200b\u3164\U000e0041")
    assert "\\x1b[2J" in out and "끝" in out and "\n다음 줄" in out
    assert line("a.py\n다음 행동   : hnctl approve X") == "a.py\\n다음 행동   : hnctl approve X", "한 줄 필드는 줄을 못 넘긴다"
