"""엔진 설정. 외부 요청으로는 바꿀 수 없는 서버 측 값만 둔다."""
import fcntl
import os
import re
import secrets
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class BadTargets(KeyError):
    """targets.toml을 읽을 수 없거나 그 프로젝트의 칸이 잘못되었다. 프로젝트를 찾지 못한 것과 같이 다루되, 까닭을 알린다."""

    def __str__(self):
        return self.args[0]


@dataclass
class Config:
    data: Path = field(default_factory=lambda: Path(os.environ.get("HN_DATA", ROOT / "data")))
    targets_file: Path = field(default_factory=lambda: Path(os.environ.get("HN_TARGETS", ROOT / "targets.toml")))
    policy_file: Path = field(default_factory=lambda: Path(os.environ.get("HN_POLICY", ROOT / "policy.toml")))
    port: int = field(default_factory=lambda: int(os.environ.get("HN_PORT", "18720")))
    # 유료 API 워커(claude-api)의 스위치. 구독 워커는 사용자가 만든 인증 파일이 있을 때만 쓸 수 있어 따로 켜지 않는다
    live: bool = field(default_factory=lambda: os.environ.get("HN_LIVE", "0") == "1")
    auth_dir: Path = field(default_factory=lambda: Path(os.environ.get("HN_AUTH_DIR", Path.home() / ".config/hacknyang")))
    key_file: Path = field(default_factory=lambda: Path(os.environ["HN_KEY_FILE"]) if "HN_KEY_FILE" in os.environ else None)
    model: str = field(default_factory=lambda: os.environ.get("HN_MODEL", "claude-sonnet-5-5"))
    codex_model: str = field(default_factory=lambda: os.environ.get("HN_CODEX_MODEL", "gpt-6.2-sol"))
    # 무과금 대역 시험용: 실기 경로(러너·공식 CLI·중계)를 로컬 스텁 API에 붙인다. 루프백 주소만 허용하며
    # 이 모드에서는 실제 인증 파일을 읽지 않는다(실제 인증이 공급자 이외의 목적지로 가는 경로를 만들지 않음).
    stub_upstream: str = field(default_factory=lambda: os.environ.get("HN_STUB_UPSTREAM", ""))
    stub_codex: str = field(default_factory=lambda: os.environ.get("HN_STUB_CODEX", ""))
    # 한도가 풀리는 시각에서 더 기다리는 시간(초). 공급자와 시계가 조금 달라도 바로 다시 막히지 않게
    limit_margin: float = field(default_factory=lambda: float(os.environ.get("HN_LIMIT_MARGIN", "60")))
    # 원격 빌드. 실제 연결은 remote.toml의 [connection]과 HN_REMOTE=1이 모두 있어야 한다. 대역(HN_REMOTE_STUB)은 루프백만 허용한다.
    remote_file: Path = field(default_factory=lambda: Path(os.environ.get("HN_REMOTE_CONFIG", ROOT / "remote.toml")))
    remote_live: bool = field(default_factory=lambda: os.environ.get("HN_REMOTE", "0") == "1")
    remote_stub: str = field(default_factory=lambda: os.environ.get("HN_REMOTE_STUB", ""))
    remote_scenario: str = field(default_factory=lambda: os.environ.get("HN_REMOTE_SCENARIO", "ok"))
    remote_poll: float = field(default_factory=lambda: float(os.environ.get("HN_REMOTE_POLL", "10")))
    remote_lookups: int = field(default_factory=lambda: int(os.environ.get("HN_REMOTE_LOOKUPS", "12")))
    fake_scenario: str = field(default_factory=lambda: os.environ.get("HN_FAKE_SCENARIO", "demo"))
    approval_ttl: float = field(default_factory=lambda: float(os.environ.get("HN_APPROVAL_TTL", "1800")))
    # 동시에 도는 작업과 에이전트 샌드박스 수. 2로 올리면 두 리뷰가 겹쳐 돈다. 나눠 맡은 일은 parts가 따로 정한다
    workers: int = field(default_factory=lambda: max(1, int(os.environ.get("HN_WORKERS", "1"))))
    # 목표 하나를 나눴을 때 함께 돌리는 일의 수. 메모리가 모자라면 이보다 적게 돈다(conductor.py)
    parts: int = field(default_factory=lambda: max(1, min(8, int(os.environ.get("HN_PARTS", "2")))))
    # 에이전트 단계 1회 실행의 벽시계 상한(초)
    step_timeout: float = field(default_factory=lambda: float(os.environ.get("HN_STEP_TIMEOUT", "900")))
    test_timeout: float = 120.0
    spawn_retries: int = 1        # 세션 시작 전 실패(무과금)만 재시도
    max_turns: int = 30
    sandbox_mem_mb: int = 1024
    sandbox_tasks: int = 256

    def __post_init__(self):
        for name, url in (("HN_STUB_UPSTREAM", self.stub_upstream), ("HN_STUB_CODEX", self.stub_codex), ("HN_REMOTE_STUB", self.remote_stub)):
            if url and not re.fullmatch(r"http://127\.0\.0\.1:\d+", url):
                raise ValueError(f"{name}은 http://127.0.0.1:<포트> 형식만 허용합니다")
        self.data = Path(self.data).resolve()
        self.key_file = self.key_file or self.auth_dir / "anthropic.key"
        for d in (self.data, self.data / "worktrees", self.data / "sessions", self.data / "run", self.data / "remote"):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)

    def lock(self):
        """데이터 디렉터리당 서버(또는 DB 이관)는 하나. 돌려준 파일을 쥐고 있는 동안 유효하다."""
        f = open(self.data / "server.lock", "w")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError(f"이 데이터 디렉터리를 쓰는 서버가 이미 실행 중입니다: {self.data}") from None
        return f

    @property
    def claude_token(self) -> Path:
        return self.auth_dir / "claude.token"

    @property
    def chatgpt_login(self) -> Path:
        return self.auth_dir / "chatgpt.json"

    @property
    def db(self) -> Path:
        return self.data / "hacknyang.db"

    @property
    def checkpoints(self) -> Path:
        return self.data / "checkpoints.db"

    @property
    def pg_pointer(self) -> Path:
        """있으면 PostgreSQL을 쓴다. 이 파일 하나를 쓰고 치우는 것이 곧 전환과 복귀다(hacknyang/db.py)."""
        return self.data / "postgres.json"

    def _secret_file(self, name: str, nbytes: int) -> str:
        """없으면 만든다. 다 쓴 파일만 제자리에 놓으므로, 도중에 죽어도 빈 값이 비밀로 쓰이지 않는다."""
        p = self.data / name
        if not p.exists() or not p.read_text().strip():
            fd, tmp = tempfile.mkstemp(dir=self.data)  # 권한은 0600
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_hex(nbytes))
            try:
                if p.exists() and not p.read_text().strip():
                    p.unlink()
                os.link(tmp, p)
            except (FileExistsError, FileNotFoundError):
                pass  # 동시에 시작한 다른 프로세스가 먼저 만들었다
            finally:
                os.unlink(tmp)
        return p.read_text().strip()

    @property
    def token(self) -> str:
        """로컬 API 토큰. Git 밖(data/)의 0600 파일."""
        return self._secret_file("token", 32)

    @property
    def instance(self) -> str:
        """이 엔진 인스턴스(데이터 디렉터리)의 고정 라벨. 샌드박스 유닛 이름에 쓴다."""
        return self._secret_file("instance_id", 4)

    @property
    def alive(self) -> Path:
        """작업이 도는 동안 시계가 매초 만지는 빈 파일. 고친 시각만 쓴다."""
        return self.data / "alive"

    def last_alive(self) -> str | None:
        return datetime.fromtimestamp(self.alive.stat().st_mtime, timezone.utc).isoformat(timespec="milliseconds") if self.alive.exists() else None

    def targets(self) -> dict:
        try:
            return tomllib.loads(self.targets_file.read_text())
        except (OSError, ValueError) as e:  # 문법 오류와 UTF-8이 아닌 글자
            raise BadTargets(f"targets.toml을 읽지 못했습니다. 파일을 고친 뒤 다시 하세요: {e}")

    @staticmethod
    def target_problem(name, t) -> str | None:
        """이 프로젝트의 칸에서 빠졌거나 틀린 것. 다른 프로젝트는 그대로 쓸 수 있다."""
        cmd = t.get("test_cmd") if isinstance(t, dict) else None
        return f"targets.toml의 [{name}]에 repo(저장소 경로)가 없습니다" if not isinstance(t, dict) or not isinstance(t.get("repo"), str) else \
            f"targets.toml의 [{name}]에 test_cmd(시험 명령 목록)가 없습니다" if not isinstance(cmd, list) or not cmd else None

    @staticmethod
    def free_mb() -> int:
        """지금 새로 쓸 수 있는 메모리(MB)."""
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
        return 0

    @staticmethod
    def repo_path(repo: str) -> Path:
        return Path(repo).expanduser().resolve()

    def target(self, name: str) -> dict:
        targets = self.targets()
        if name not in targets:
            raise KeyError(name)
        if problem := self.target_problem(name, targets[name]):
            raise BadTargets(problem)
        t = dict(targets[name])
        t["repo"] = self.repo_path(t["repo"])
        t.setdefault("protected", [])
        # 나눠 맡은 일 하나만 확인하는 명령. 뒤에 계획의 시험 파일(check)이 붙는다. pytest면 시험 명령을 그대로 쓴다
        t.setdefault("check_cmd", t["test_cmd"] if "pytest" in t["test_cmd"] else None)
        return t
