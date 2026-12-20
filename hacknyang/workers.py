"""워커의 종류와 인증 파일. 공급자에 따라 다른 것은 여기와 러너(runners/), 중계(relay.py)에만 있다. 흐름과 판정은 모른다.

자동 전환은 구독 워커 사이에서만 일어난다. 유료 API는 사람이 작업마다 직접 고를 때만 쓴다.
"""
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Worker:
    key: str
    title: str
    runner: str   # adapters.RUNNERS의 이름
    billing: str  # none(모의) | plan(구독 한도 안에서만) | api(쓴 만큼 청구)


WORKERS = {w.key: w for w in (
    Worker("mock", "모의", "fake", "none"),
    Worker("claude", "Claude 구독", "claude", "plan"),
    Worker("codex", "ChatGPT 구독(Codex)", "codex", "plan"),
    Worker("claude-api", "Claude API(유료)", "claude", "api"),
)}
PLAN = tuple(k for k, w in WORKERS.items() if w.billing == "plan")


class NotReady(Exception):
    """이 워커를 쓸 준비가 안 됨. 다른 워커나 모의 실행으로 몰래 바꾸지 않는다."""


def worker_of(task) -> Worker:
    """작업의 워커. v7 이전에 만든 행은 live 값만 있다."""
    return WORKERS[task["worker"] or ("claude-api" if task["live"] else "mock")]


def private_text(path: Path, how: str) -> str:
    """본인만 읽을 수 있는 인증 파일의 내용. how는 없을 때 알려 줄 만드는 방법."""
    try:
        st = path.lstat()
    except OSError:
        raise NotReady(f"인증 파일이 없습니다: {path}. {how}") from None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
        raise NotReady(f"인증 파일은 본인 소유의 0600 일반 파일이어야 합니다: {path}")
    return path.read_text().strip()


def write_private(path: Path, text: str):
    """다 쓴 뒤에 바꿔 끼운다. 도중에 죽어도 이전 파일이 남는다."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


CLAUDE_HOW = "`claude setup-token`으로 토큰을 만든 뒤 `hnctl login claude`로 저장하세요"
CODEX_HOW = "`hnctl login codex`로 ChatGPT에 로그인하세요"


def claude_token(cfg) -> str:
    """Claude Code가 공식으로 받는 구독 토큰(CLAUDE_CODE_OAUTH_TOKEN). API 키는 받지 않는다: 구독이 아니라 API로 청구된다."""
    token = private_text(cfg.claude_token, CLAUDE_HOW)
    if not token.startswith("sk-ant-oat"):
        raise NotReady(f"구독 토큰이 아닙니다. {CLAUDE_HOW}")
    return token


def codex_bin() -> str | None:
    """Codex 실행 파일. 샌드박스에는 /usr만 보이므로 그 아래에 설치된 것만 쓴다."""
    found = shutil.which("codex", path="/usr/local/bin:/usr/bin")
    if not found:
        return None
    real = Path(found).resolve()
    if real.suffix != ".js":
        return str(real)
    native = sorted(real.parent.parent.glob("node_modules/@openai/codex-linux-*/vendor/*/bin/codex"))
    return str(native[0]) if native else None
