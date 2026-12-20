"""Claude Agent SDK 러너. 샌드박스 안에서만 실행한다(네트워크 없음, 호스트 설정·플러그인·MCP 미상속).

SDK 타입은 여기서 공통 이벤트로 바꾼다. 엔진은 SDK를 알지 못한다.
권한 흐름: PreToolUse 훅(모든 호출에 대해 먼저 실행) → can_use_tool(사람 승인 왕복).
"""
import asyncio
import glob

from . import policy
from .proto import SYSTEM, Host, emit, finish, relay_port, tools_for

TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def convert(msg) -> list[dict]:
    """SDK 메시지 → 공통 이벤트. 원문에서 필요한 필드만 고른다."""
    from claude_agent_sdk import (AssistantMessage, ResultMessage, SystemMessage, TextBlock, ToolResultBlock,
                                  ToolUseBlock, UserMessage)
    if isinstance(msg, SystemMessage):
        if msg.subtype != "init":
            return []
        return [{"type": "started", "runner": "claude", "session_id": msg.data.get("session_id"),
                 "model": msg.data.get("model"), "tools": msg.data.get("tools")}]
    if isinstance(msg, AssistantMessage):
        out = []
        for block in msg.content:
            if isinstance(block, TextBlock) and block.text.strip():
                out.append({"type": "message", "text": block.text[:4000]})
            elif isinstance(block, ToolUseBlock):
                out.append({"type": "tool_request", "tool": block.name, "tool_use_id": block.id,
                            "path": policy.rel_path(block.name, block.input)})
        return out
    if isinstance(msg, UserMessage) and isinstance(msg.content, list):
        return [{"type": "tool_result", "tool_use_id": b.tool_use_id, "ok": not b.is_error,
                 "detail": str(b.content)[:300] if b.is_error else ""}
                for b in msg.content if isinstance(b, ToolResultBlock)]
    if isinstance(msg, ResultMessage):
        usage = msg.usage or {}
        tokens = {k: usage[k] for k in TOKEN_KEYS if isinstance(usage.get(k), int)}
        missing = [k for k in TOKEN_KEYS if k not in tokens] + (["cost_usd"] if msg.total_cost_usd is None else [])
        out = [{"type": "usage", "source": "sdk", "session_id": msg.session_id, "tokens": tokens or None,
                # 달러는 SDK 추정치이며 세션을 재개하면 이전 사용분을 포함한 누적값이다. 없으면 None(미확인).
                "cost_usd": msg.total_cost_usd, "cost_scope": "session_total", "missing": missing,
                "num_turns": msg.num_turns, "duration_ms": msg.duration_ms}]
        if msg.is_error:
            # 공급자 오류(한도·인증·과부하)는 subtype이 "success"로 온다. 성공으로 읽히지 않게 HTTP 상태로 부른다
            kind = f"api_error_{msg.api_error_status}" if msg.api_error_status else msg.subtype
            out.append({"type": "failed", "kind": kind if kind not in (None, "success") else "agent_error",
                        "error": "; ".join(msg.errors or []) or msg.result or msg.subtype})
        else:
            out.append({"type": "completed", "result": msg.result or ""})
        return out
    return []


async def main():
    from claude_agent_sdk import (ClaudeAgentOptions, ClaudeSDKClient, HookMatcher, PermissionResultAllow,
                                  PermissionResultDeny)
    host = Host()
    start = await host.start()
    step, rules, sid = start["step"], start.get("rules", []), start.get("session_id")
    transcripts = glob.glob(f"/session/projects/*/{sid}.jsonl") if sid else []
    if sid and not transcripts:
        emit("failed", kind="session_missing", error=f"세션 {sid} 기록이 없습니다. 새 세션으로 대체하지 않습니다")
        finish()
    # 세션 파일이 있어도 강제 종료 직전의 대화는 빠져 있을 수 있다. 원장이 아는 도구 호출과 대조해 알린다.
    recorded = "".join(open(p, errors="ignore").read() for p in transcripts)
    missing = [t for t in start.get("expect_tool_uses") or [] if t not in recorded] if sid else []

    async def pre_tool(input_data, tool_use_id, context):
        """모든 도구 호출에서 먼저 실행된다. 자동 허용 경로가 쓰기 승인을 건너뛰지 못하게 여기서 갈라 놓는다."""
        verdict, why = policy.decide(step, input_data["tool_name"], input_data["tool_input"], rules)
        if verdict == "allow":
            return {}
        out = {"hookEventName": "PreToolUse", "permissionDecision": verdict}  # deny 또는 ask(→ can_use_tool)
        if why:
            out["permissionDecisionReason"] = why
        return {"hookSpecificOutput": out}

    async def can_use(tool, inp, context):
        ok, why = await host.permit(tool, inp)
        return PermissionResultAllow(updated_input=inp) if ok else PermissionResultDeny(message=why)

    # 구독이면 공식 CLI가 자기 토큰으로 인증한다. 토큰은 표준입력으로 받아 CLI 프로세스의 환경에만 넣는다(인수·파일·이벤트에는 없다).
    auth = {"CLAUDE_CODE_OAUTH_TOKEN": start["plan_token"]} if start.get("plan_token") else \
        {"ANTHROPIC_API_KEY": "placeholder-real-key-is-added-by-host-relay", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "64000"}  # 중계의 상한(relay.MAX_TOKENS)
    options = ClaudeAgentOptions(
        tools=tools_for(step), allowed_tools=[], permission_mode="default",  # 미리 허용하는 도구 없음
        hooks={"PreToolUse": [HookMatcher(hooks=[pre_tool])]}, can_use_tool=can_use,
        system_prompt=SYSTEM, cwd=policy.WORK, model=start.get("model"), max_turns=start.get("max_turns"),
        max_budget_usd=start.get("budget_usd"), resume=sid,
        setting_sources=[], mcp_servers={}, strict_mcp_config=True, plugins=[], skills=[],  # 호스트 설정·확장 미상속
        env={"CLAUDE_CONFIG_DIR": "/session",  # 세션 기록은 작업 전용 디렉터리에만
             "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{await relay_port()}", **auth,
             "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1"})
    announced = False
    try:
        async with ClaudeSDKClient(options) as client:
            await client.query(start["prompt"])
            async for msg in client.receive_response():
                for ev in convert(msg):
                    if ev["type"] == "started":
                        if announced:
                            continue
                        announced, ev["resumed"], ev["missing_tool_uses"] = True, bool(sid), missing
                    emit(ev.pop("type"), **ev)
    except Exception as e:
        emit("failed", kind="sdk_error", error=f"{type(e).__name__}: {e}"[:500])
    finish()


if __name__ == "__main__":
    asyncio.run(main())
