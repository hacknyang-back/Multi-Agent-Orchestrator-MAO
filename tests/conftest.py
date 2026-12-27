"""시험 공통 도구. 실제 서버 프로세스를 임시 데이터·임시 연습 저장소로 띄운다(유료 호출 0회, HN_LIVE=0)."""
import os
import random
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest

import pglocal

from hacknyang import demo_target
from hacknyang.gitops import git

ROOT = Path(__file__).resolve().parent.parent
TASK = "한글과 영문을 보존하고 영문 대문자를 소문자로 바꾸는 slugify를 추가하라."


def pytest_collection_modifyitems(config, items):
    """HN_SHARD=i/n이면 n개 중 하나만 실행한다(check.sh). 모든 조각을 합치면 전체가 된다."""
    if shard := os.environ.get("HN_SHARD"):
        i, n = map(int, shard.split("/"))
        config.hook.pytest_deselected(items=[x for k, x in enumerate(items) if k % n != i])
        items[:] = items[i::n]


def free_port():
    """조각마다 다른 범위에서 고른다. 운영체제가 골라 준 번호는 놓는 순간 다른 조각이 가져갈 수 있다."""
    first = 20000 + 1000 * int(os.environ.get("HN_SHARD", "0/1").split("/")[0])
    for port in random.sample(range(first, first + 1000), 1000):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue


class Server:
    def __init__(self, tmp: Path, scenario="demo", root=ROOT, **env):
        self.root = root  # 어느 판의 코드로 띄울까(옛 판의 자료를 여는 시험)
        self.repo = demo_target.create(tmp / "target")
        self.data = tmp / "d"
        (tmp / "targets.toml").write_text(
            f'[demo]\nrepo = "{self.repo}"\nprotected = ["tests/", "pyproject.toml"]\n'
            'test_cmd = ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]\n'
            'probe_cmd = ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "hn_probe_test.py"]\n')
        shutil.copy(ROOT / "policy.toml", tmp / "policy.toml")
        (tmp / "remote.toml").write_text((ROOT / "remote.toml").read_text().replace("[target.demo-win]", "[target.demo]"))
        self.port = free_port()
        self.env = {**os.environ, "HN_DATA": str(self.data), "HN_TARGETS": str(tmp / "targets.toml"),
                    "HN_POLICY": str(tmp / "policy.toml"), "HN_REMOTE_CONFIG": str(tmp / "remote.toml"), "HN_REMOTE": "0",
                    "HN_AUTH_DIR": str(tmp / "auth"), "HN_STUB_UPSTREAM": "", "HN_STUB_CODEX": "", "HN_LIMIT_MARGIN": "0",  # 사용자의 실제 로그인은 보지도 않는다
                    "HN_REMOTE_POLL": "0.1", "HN_REMOTE_LOOKUPS": "5",
                    "HN_PORT": str(self.port), "HN_LIVE": "0", "HN_FAKE_SCENARIO": scenario, **env}
        self.proc = None
        self.start()

    def start(self, **env):
        self.proc = subprocess.Popen([sys.executable, "-m", "hacknyang.api"], cwd=self.root, env={**self.env, **env})
        for _ in range(400):  # 여러 조각이 함께 돌면 시작이 느릴 수 있다
            try:  # httpx로 두드리면 매번 TLS 인증서 목록을 새로 읽느라 서버보다 CPU를 더 쓴다
                socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                break
            except OSError:
                assert self.proc.poll() is None, "서버가 시작 중 종료됨"
                time.sleep(0.1)
        owner = subprocess.run(["ss", "-ltnpH", f"sport = :{self.port}"], capture_output=True, text=True).stdout
        assert self.proc.poll() is None and f"pid={self.proc.pid}," in owner, "포트 소유자가 시험 서버가 아님"
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=30,
                                 headers={"Authorization": f"Bearer {(self.data / 'token').read_text().strip()}"})

    def kill9(self):
        """이 시험이 띄운 전용 서버만 강제 종료한다."""
        assert self.proc.args[-1] == "hacknyang.api"
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    # ── API 도우미 ──
    def post(self, path, expect=200, **json):
        r = self.http.post(path, json=json or None)
        assert r.status_code == expect, (r.status_code, r.text)
        return r.json()

    def get(self, path, **params):
        r = self.http.get(path, params=params)
        assert r.status_code == 200, (r.status_code, r.text)
        return r.json()

    def new_task(self):
        return self.post("/tasks", 201, target="demo", task=TASK)["id"]

    def wait(self, task_id, pred, timeout=40):
        """상태(문자열) 또는 조건 함수가 참이 될 때까지 대기."""
        check = (lambda t: t["state"] == pred) if isinstance(pred, str) else pred
        end = time.time() + timeout
        while True:
            t = self.get(f"/tasks/{task_id}")
            if check(t):
                return t
            assert time.time() < end, f"대기 시간 초과: {t['state']} {t['reason']} {t['last_error']}"
            assert self.proc.poll() is None, "서버가 죽었습니다"
            time.sleep(0.05)

    def pending(self, task_id, kind=None, timeout=40):
        """대기 중인 승인 요청 하나를 기다려 돌려준다."""
        t = self.wait(task_id, lambda t: t["state"] == "waiting_approval" and t["pending_approvals"]
                      and (kind is None or t["pending_approvals"][0]["kind"] == kind), timeout)
        return t["pending_approvals"][0]

    def to_final(self, task_id, timeout=40):
        """데모 흐름을 최종 승인 대기까지 진행: 선택 파일 거부, 구현 파일 승인."""
        a = self.pending(task_id, "tool", timeout)
        assert a["subject"] == "NOTES.md"
        self.post(f"/approvals/{a['id']}/deny", reason="선택 파일 제외")
        a = self.pending(task_id, "tool", timeout)
        assert a["subject"] == "src/textkit/slugify.py"
        self.post(f"/approvals/{a['id']}/approve")
        return self.pending(task_id, "final", timeout)

    def events(self, task_id):
        return self.get(f"/tasks/{task_id}/events")

    def settle_all(self, task_id, usd=0.0):
        """비용을 받지 못한 호출을 모두 정산한다(사람이 사용액을 확인한 상황)."""
        for c in self.get(f"/tasks/{task_id}")["budget"]["unknown"]:
            self.post(f"/calls/{c['id']}/settle", usd=usd)

    def refs(self, task_id):
        """연습 저장소에 생긴 이 작업의 커밋 수와 태그 목록."""
        commits = git(self.repo, "log", "--all", "--format=%H", f"--grep=HN-Task: {task_id}").split()
        tags = git(self.repo, "tag", "--list", f"hn-{task_id}").split()
        return commits, tags


@pytest.fixture(scope="session")
def pg():
    if pglocal.postgresql_binaries is None:
        pytest.skip("시험용 PostgreSQL이 없어 건너뜀(미검증)")
    p = pglocal.LocalPg()
    yield p
    p.close()


def db_tool(server, *args, **env):
    """서버를 멈춘 상태에서 DB 전환 도구를 실행한다."""
    return subprocess.run([sys.executable, "-m", "hacknyang.db", *args], cwd=server.root, env={**server.env, **env},
                          capture_output=True, text=True, timeout=60)


def dsn_file(server, dsn):
    f = server.data / "dsn"
    f.write_text(dsn)
    f.chmod(0o600)
    return str(f)


def on_pg(s, request):
    """HN_TEST_PG=1이면 같은 시험을 PostgreSQL 위에서 다시 돌린다."""
    if os.environ.get("HN_TEST_PG") == "1":
        s.stop()
        dsn = request.getfixturevalue("pg").database(f"t{uuid.uuid4().hex}")
        r = db_tool(s, "to-postgres", "--dsn-file", dsn_file(s, dsn))
        assert r.returncode == 0, r.stderr
        s.port = free_port()  # 이관하는 동안 비워 둔 포트는 다른 조각이 가져갔을 수 있다
        s.env["HN_PORT"] = str(s.port)
        s.start()
    return s


@pytest.fixture
def server(tmp_path, request):
    marker = request.node.get_closest_marker("server")
    kw = dict(marker.kwargs) if marker else {}
    s = on_pg(Server(tmp_path, **kw), request)
    yield s
    s.stop()
