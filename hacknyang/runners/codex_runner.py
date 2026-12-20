"""Codex 러너. 공식 `codex app-server`를 샌드박스 안에서 JSON-RPC로 부린다(네트워크와 로그인 없음, 호스트 설정 미상속).

Codex의 셸, 패치, 웹 검색, 하위 에이전트는 끄고 우리 파일 도구만 준다(dynamicTools). 그래서 Claude와 같은 정책과 승인 흐름을 탄다.
그래도 Codex가 자기 방식으로 무언가를 하겠다고 물으면 모두 거절한다.
"""
import asyncio
import json
import os

from . import policy, tools
from .proto import SYSTEM, Host, emit, finish, relay_port, tools_for

HOME = "/session/codex"
# 끌 기능. 이름이 사라진 버전에서는 Codex가 무시한다. 실제로 보내는 도구는 호스트의 중계가 다시 확인한다
OFF = ("shell_tool", "unified_exec", "code_mode_host", "multi_agent", "image_generation", "view_image", "apps", "plugins", "remote_plugin", "hooks",
       "goals", "browser_use", "computer_use", "tool_suggest", "sleep_tool", "model_catalog_in_context", "model_catalog_lookup",
       "skill_mcp_dependency_install", "workspace_dependencies", "enable_request_compression")
TOKENS = {"inputTokens": "input_tokens", "outputTokens": "output_tokens", "cachedInputTokens": "cache_read_input_tokens"}


def catalog(listed: dict, model: str) -> dict | None:
    """Codex가 알려 준 모델 설명에서 내장 도구만 뺀다. 남겨 두면 파일 도구가 코드 실행 도구 안에 숨는다."""
    found = [m for m in listed.get("models", []) if m.get("slug") == model]
    return {"models": [{**m, "tool_mode": "direct", "supports_search_tool": False, "apply_patch_tool_type": None, "shell_type": "disabled",
                        "experimental_supported_tools": [], "multi_agent_version": None} for m in found]} if found else None


def config(port: int, model: str) -> str:
    """공식 문서의 '플랜 사용' 설정. 주소만 샌드박스 안의 중계로 바꾸고, 토큰은 호스트의 중계가 붙인다."""
    q = json.dumps
    return "\n".join([
        f"model = {q(model)}", 'model_provider = "openai_chatgpt_plan"', f"model_catalog_json = {q(HOME + '/models.json')}", 'web_search = "disabled"',
        "check_for_update_on_startup = false",
        "project_doc_max_bytes = 0",  # 저장소의 AGENTS.md를 지시로 읽지 않는다. Claude도 저장소의 설정을 읽지 않는다
         "[analytics]", "enabled = false", "[agents]", "enabled = false",
        "[model_providers.openai_chatgpt_plan]", 'name = "ChatGPT plan"', f'base_url = "http://127.0.0.1:{port}/v1"', 'wire_api = "responses"',
        "requires_openai_auth = false", "supports_websockets = false", "request_max_retries = 2", "stream_max_retries = 2",
        "[features]", *(f"{name} = false" for name in OFF)]) + "\n"


class Rpc:
    """app-server와의 줄 단위 JSON-RPC. 요청의 답, 서버의 요청, 알림을 갈라 준다."""

    def __init__(self, proc, asked, told):
        self.proc, self.asked, self.told, self.n, self.waiting = proc, asked, told, 0, {}
        self.jobs = set()

    async def pump(self):
        while line := await self.proc.stdout.readline():
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if "method" not in m:
                if f := self.waiting.pop(m.get("id"), None):
                    f.set_result(m)
            elif "id" in m:  # 승인을 기다리는 동안에도 다른 줄을 계속 읽는다
                job = asyncio.create_task(self.answer(m))
                self.jobs.add(job)
                job.add_done_callback(self.jobs.discard)
            else:
                self.told(m["method"], m.get("params") or {})
        for f in self.waiting.values():
            f.set_result({"error": {"message": "Codex가 끝났습니다"}})
        self.told("closed", {})

    async def answer(self, m):
        self.send({"id": m["id"], **await self.asked(m["method"], m.get("params") or {})})

    def send(self, m):
        self.proc.stdin.write(json.dumps(m, ensure_ascii=False).encode() + b"\n")

    async def call(self, method, params):
        self.n += 1
        f = self.waiting[self.n] = asyncio.get_running_loop().create_future()
        self.send({"id": self.n, "method": method, "params": params})
        m = await f
        if "error" in m:
            raise RuntimeError(str(m["error"].get("message"))[:300])
        return m["result"]


def why_failed(error: dict) -> tuple[str, str]:
    """Codex의 오류 분류 → 우리 쪽 이름."""
    info = error.get("codexErrorInfo")
    name = info if isinstance(info, str) else next(iter(info), "") if isinstance(info, dict) else ""
    kind = {"usageLimitExceeded": "usage_limit", "contextWindowExceeded": "context_full", "modelNotFound": "model_unknown"}.get(name, f"codex_{name or 'error'}")
    return kind, str(error.get("message") or kind)[:500]


async def main():
    host = Host()
    start = await host.start()
    step, model, sid = start["step"], start["model"], start.get("session_id")
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    env = {"PATH": os.environ["PATH"], "HOME": "/tmp", "LANG": "C.UTF-8", "CODEX_HOME": HOME}

    def stop(kind, error):
        emit("failed", kind=kind, error=error)
        finish()

    p = await asyncio.create_subprocess_exec(start["codex_bin"], "debug", "models", "--bundled", env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        models = catalog(json.loads((await p.communicate())[0]), model)
    except ValueError:
        return stop("codex_version", "설치된 Codex에서 모델 목록을 읽지 못했습니다. Codex 버전을 확인하세요")
    if models is None:
        return stop("model_unknown", f"설치된 Codex가 모르는 모델입니다: {model}. HN_CODEX_MODEL을 고치거나 Codex를 올리세요")
    for name, body in (("models.json", json.dumps(models)), ("config.toml", config(await relay_port(), model))):
        with open(f"{HOME}/{name}", "w") as f:
            f.write(body)

    allowed, ended = tools_for(step), asyncio.get_running_loop().create_future()
    said, used, seen = [], {}, None  # used: 차례(turn) → (시작 전 누적, 지금 누적). seen: 마지막으로 본 누적

    async def asked(method, params):
        if method != "item/tool/call":  # 패치, 명령, 권한, 질문. 우리가 준 도구가 아니다
            emit("message", text=f"Codex의 내장 동작을 거절했습니다: {method}")
            return {"result": {"decision": "decline"}} if method.endswith("requestApproval") else {"error": {"code": -32601, "message": "지원하지 않습니다"}}
        tool, inp, use = str(params.get("tool")), params.get("arguments"), params.get("callId")
        inp = inp if isinstance(inp, dict) else {}
        known = tool in allowed and not params.get("namespace")
        emit("tool_request", tool=tool, tool_use_id=use, path=policy.rel_path(tool, inp) if known else None)
        ok, text = await host.permit(tool, inp) if known else (False, f"허용되지 않은 도구입니다: {tool}")
        if ok:
            try:
                text = tools.run(tool, inp)
            except tools.Bad as e:
                ok, text = False, str(e)
        emit("tool_result", tool_use_id=use, ok=ok, detail="" if ok else text[:300])
        return {"result": {"success": ok, "contentItems": [{"type": "inputText", "text": text}]}}

    def told(method, params):
        nonlocal seen
        item = params.get("item") or {}
        if method == "item/completed" and item.get("type") == "agentMessage" and str(item.get("text") or "").strip():
            said.append(item["text"])
            emit("message", text=item["text"][:4000])
        elif method == "thread/tokenUsage/updated":  # 누적값으로 온다. 이번 호출이 늘린 만큼만 센다
            u = params["tokenUsage"]
            total = {k: u["total"].get(k, 0) for k in TOKENS}
            # 이어 쓴 세션은 앞 누적을 먼저 다시 알리고, 압축이나 실패에서는 그 값을 새 차례의 이름으로도 보낸다
            base = used.get(params["turnId"], [seen or {k: total[k] - u["last"].get(k, 0) for k in TOKENS}])[0]
            used[params["turnId"]], seen = (base, total), total
        elif method in ("turn/completed", "closed") and not ended.done():
            ended.set_result(params.get("turn") or {"status": "failed", "error": {"message": "Codex가 답을 마치기 전에 끝났습니다"}})

    with open(f"{HOME}/stderr.log", "w") as err:
        proc = await asyncio.create_subprocess_exec(start["codex_bin"], "app-server", "--listen", "stdio://", env=env, cwd=policy.WORK, limit=32 * 1024 * 1024,
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=err)
    rpc = Rpc(proc, asked, told)
    pump = asyncio.create_task(rpc.pump())  # noqa: F841 — 끝날 때까지 쥐고 있는다
    try:
        # dynamicTools는 app-server의 실험 기능이다. 없어진 버전이면 여기서 오류로 끝난다
        await rpc.call("initialize", {"clientInfo": {"name": "hacknyang_mao", "title": "HackNyang MAO", "version": "1"}, "capabilities": {"experimentalApi": True}})
        rpc.send({"method": "initialized"})
        how = {"cwd": policy.WORK, "sandbox": "read-only", "approvalPolicy": "on-request", "approvalsReviewer": "user", "baseInstructions": SYSTEM}
        if sid:
            try:
                thread = (await rpc.call("thread/resume", {"threadId": sid, **how}))["thread"]["id"]
            except RuntimeError as e:
                return stop("session_missing", f"세션 {sid} 기록을 이어 쓸 수 없습니다. 새 세션으로 대체하지 않습니다: {e}")
        else:
            thread = (await rpc.call("thread/start", {**how, "dynamicTools": [tools.spec(n) for n in allowed]}))["thread"]["id"]
        recorded = _history(thread) if sid else ""
        emit("started", runner="codex", session_id=thread, model=model, tools=allowed, resumed=bool(sid),
             missing_tool_uses=[t for t in start.get("expect_tool_uses") or [] if t not in recorded] if sid else [])
        mine = (await rpc.call("turn/start", {"threadId": thread, "input": [{"type": "text", "text": start["prompt"]}]}))["turn"]["id"]
        turn = await ended
    except RuntimeError as e:
        return stop("codex_error", str(e))
    base, total = used.get(mine, ({}, {}))  # 이어 쓰는 세션은 앞 차례의 누적값을 먼저 다시 알려 준다
    tokens = {name: total[k] - base[k] for k, name in TOKENS.items()} if total else None
    emit("usage", source="codex", session_id=thread, tokens=tokens, cost_usd=None, missing=[] if tokens else list(TOKENS.values()))
    if turn.get("status") != "completed":
        kind, error = why_failed(turn.get("error") or {})
        return stop(kind, error)
    emit("completed", result=said[-1] if said else "")
    proc.kill()
    finish()


def _history(thread: str) -> str:
    """이 세션의 기록 파일. 강제 종료 직전의 도구 호출이 빠졌는지 대조할 때만 읽는다."""
    out = []
    for folder, _, names in os.walk(f"{HOME}/sessions"):
        for n in names:
            if thread in n:
                with open(os.path.join(folder, n), errors="ignore") as f:
                    out.append(f.read())
    return "".join(out)


if __name__ == "__main__":
    asyncio.run(main())
