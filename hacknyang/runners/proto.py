"""호스트 ↔ 러너 표준입출력 JSON Lines와, 실기 러너들이 함께 쓰는 것(승인 왕복, 중계 연결)."""
import asyncio
import json
import os
import sys
import uuid

from . import policy

SOCK = "/run/hn/relay.sock"
READ_TOOLS = ["Read", "Glob", "Grep"]  # 설계·리뷰. 구현만 쓰기 도구를 더 받는다
SYSTEM = ("너는 격리된 작업 폴더 /work 안에서만 일하는 코딩 에이전트다. 셸·Git·네트워크는 없고 테스트는 별도 러너가 "
          "실행한다. 파일 쓰기는 사람이 요청별로 승인한다. 거부되면 사유를 따르고 같은 요청을 반복하지 마라.")


def emit(type_: str, **data):
    sys.stdout.write(json.dumps({"type": type_, **data}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def read():
    """다음 호스트 메시지. 호스트가 닫았으면 None."""
    line = sys.stdin.readline()
    return json.loads(line) if line else None


def tools_for(step: str) -> list[str]:
    return READ_TOOLS + (["Write", "Edit"] if step == "implement" else [])


class Host:
    """비동기 러너가 호스트와 대화하는 창구. 쓰기는 호스트가 승인한 입력과 실행할 입력이 같을 때만 허락된다."""

    def __init__(self):
        self.loop, self.pending = asyncio.get_running_loop(), {}

    async def start(self) -> dict:
        self.spec = json.loads(await self.loop.run_in_executor(None, sys.stdin.readline))
        self.reader = asyncio.create_task(self._messages())
        return self.spec

    async def _messages(self):
        while line := await self.loop.run_in_executor(None, sys.stdin.readline):
            msg = json.loads(line)
            if msg.get("type") == "approval_answer" and msg.get("request_id") in self.pending:
                self.pending.pop(msg["request_id"]).set_result(msg)
        os._exit(0)  # 호스트가 연결을 닫으면 즉시 끝낸다

    async def permit(self, tool: str, inp: dict) -> tuple[bool, str]:
        """(허락, 거부 사유). 읽기는 정책이 바로 판정하고, 쓰기는 항상 호스트에 물어본다."""
        verdict, why = policy.decide(self.spec["step"], tool, inp, self.spec.get("rules", []))
        if verdict != "ask":
            return verdict == "allow", why
        rid = uuid.uuid4().hex
        self.pending[rid] = self.loop.create_future()
        emit("approval_needed", request_id=rid, tool=tool, input=inp)
        answer = await self.pending[rid]
        if answer.get("decision") == "allow" and answer.get("input_hash") == policy.input_hash(tool, inp):
            return True, ""
        return False, answer.get("reason") or "사용자가 거부했습니다"


async def relay_port() -> int:
    """샌드박스 안 루프백 TCP ↔ 호스트 중계 소켓. 공식 CLI가 유닉스 소켓으로 직접 HTTP를 못 하므로 바이트만 옮긴다."""
    async def forward(reader, writer):
        try:
            up_reader, up_writer = await asyncio.open_unix_connection(SOCK)
        except OSError:
            writer.close()
            return

        async def pipe(src, dst):
            try:
                while data := await src.read(65536):
                    dst.write(data)
                    await dst.drain()
            except OSError:
                pass
            finally:
                dst.close()

        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))
    server = await asyncio.start_server(forward, "127.0.0.1", 0)
    return server.sockets[0].getsockname()[1]


def finish():
    sys.stdout.flush()
    os._exit(0)  # stdin을 읽는 스레드가 남아 있어도 바로 종료
