"""에이전트 어댑터 계약과 구현. 엔진은 이 계약에만 의존한다.

구현은 하나다: 샌드박스 안의 러너 프로세스와 표준입출력 JSON Lines로 대화한다.
공급자별 차이(SDK 타입 변환)는 러너 스크립트 안에만 있다.
"""
import asyncio
import json
from typing import AsyncIterator, Protocol

from . import sandbox

# 공급자 확장 위치: 같은 프로토콜의 러너를 여기에, 워커의 이름과 과금 방식은 workers.py에 추가한다.
RUNNERS = {"fake": "runners.fake_runner", "claude": "runners.claude_runner", "codex": "runners.codex_runner"}


async def tail(stream, keep=4000, limit=None) -> bytes:
    """스트림을 끝까지 읽되 마지막 keep 바이트만 보관한다. limit을 넘으면 ValueError."""
    buf, total = bytearray(), 0
    while chunk := await stream.read(65536):
        total += len(chunk)
        if limit and total > limit:
            raise ValueError(f"출력이 {limit}바이트를 넘었습니다")
        buf += chunk
        del buf[:-keep]
    return bytes(buf)


EVENT_TYPES = {"started", "message", "tool_request", "tool_result", "approval_needed", "usage", "limit", "completed", "failed"}


class Adapter(Protocol):
    async def start(self, spec: dict) -> None: ...
    async def resume(self, spec: dict, session_id: str) -> None: ...
    def events(self) -> AsyncIterator[dict]: ...
    async def answer_approval(self, request_id: str, decision: str, reason: str, input_hash: str) -> None: ...
    async def cancel(self) -> None: ...


class RunnerAdapter:
    def __init__(self, kind: str, unit: str, **sandbox_opts):
        self.kind, self.unit, self.opts, self.proc = kind, unit, sandbox_opts, None

    async def start(self, spec):
        await self._spawn({**spec, "session_id": None})

    async def resume(self, spec, session_id):
        await self._spawn({**spec, "session_id": session_id})

    async def _spawn(self, spec):
        cmd = ["python", "-P", "-m", RUNNERS[self.kind]]  # -P: 작업 폴더의 파일이 러너 모듈을 가리지 못하게
        self.proc = await asyncio.create_subprocess_exec(
            *sandbox.argv(self.unit, cmd, runner=True, **self.opts),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=8 * 1024 * 1024)
        self._stderr = asyncio.create_task(tail(self.proc.stderr))
        await self._send({"type": "start", **spec})

    async def _send(self, msg):
        try:
            self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
            await self.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # 러너가 이미 끝났다면 events()가 종료 사유를 알린다

    async def events(self):
        """공통 이벤트 스트림. 러너가 끝맺음 없이 죽으면 failed(runner_exit)로 알린다."""
        closed = False
        async for line in self.proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue  # 러너 출력의 자유 텍스트는 명령이 아니라 버리는 데이터다
            if isinstance(ev, dict) and ev.get("type") in EVENT_TYPES:
                closed = closed or ev["type"] in ("completed", "failed")
                yield ev
        err = (await self._stderr).decode(errors="replace")
        rc = await self.proc.wait()
        if not closed:
            yield {"type": "failed", "kind": "runner_exit", "error": f"러너 종료 코드 {rc}: {err.strip()[-500:]}"}

    async def answer_approval(self, request_id, decision, reason, input_hash):
        await self._send({"type": "approval_answer", "request_id": request_id, "decision": decision,
                          "reason": reason, "input_hash": input_hash})

    async def cancel(self):
        """이 어댑터가 띄운 프로세스만 종료한다. bwrap --die-with-parent로 샌드박스 내부도 함께 끝난다."""
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
            await self.proc.wait()
