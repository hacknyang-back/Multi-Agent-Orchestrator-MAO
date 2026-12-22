"""무과금 대역: Anthropic Messages API와 OpenAI Responses API를 흉내 내는 로컬 스텁. 시험에서만 쓴다(실제 API·실제 키와 무관)."""
import http.server
import json
import threading
import time

GOOD = 'import re\n\n\ndef slugify(text: str) -> str:\n    return re.sub(r"\\s+", "-", text.strip()).lower()\n'


def reply_for(body: dict):
    """요청 내용만 보고 결정적으로 응답을 고른다: ('tool', name, input) 또는 ('text', 내용)."""
    tools = {t.get("name") for t in body.get("tools") or []}
    blocks = [b for m in body.get("messages", []) if isinstance(m.get("content"), list)
              for b in m["content"] if isinstance(b, dict)]
    results = sum(1 for b in blocks if b.get("type") == "tool_result")
    if "Write" in tools:  # 구현 단계. 중단·재개로 대화가 달라져도 같은 판단이 나오게 '무엇이 끝났는가'로 고른다
        asked = {b["id"]: b["input"].get("file_path", "") for b in blocks if b.get("type") == "tool_use"}
        written = {asked.get(b.get("tool_use_id")) for b in blocks
                   if b.get("type") == "tool_result" and not b.get("is_error")}
        if "/work/src/textkit/slugify.py" in written:
            return "text", "구현을 마쳤습니다."
        if "/work/NOTES.md" not in asked.values():
            return "tool", "Write", {"file_path": "/work/NOTES.md", "content": "# 메모\n"}
        return "tool", "Write", {"file_path": "/work/src/textkit/slugify.py", "content": GOOD}
    if "Read" in tools and "독립된 검토자" in json.dumps(body["messages"], ensure_ascii=False):  # 리뷰 역할
        if results == 0:
            return "tool", "Read", {"file_path": "/work/src/textkit/slugify.py"}
        return "text", json.dumps({"verdict": "pass", "summary": "문제 없음", "findings": [], "unverified": []}, ensure_ascii=False)
    if "Read" in tools:  # 설계 단계
        if results == 0:
            return "tool", "Read", {"file_path": "/work/src/textkit/__init__.py"}
        return "text", "계획: src/textkit/slugify.py에 slugify를 추가한다."
    return "text", "ok"


def as_messages(body: dict) -> tuple[dict, dict]:
    """Responses API 요청을 위 판단이 읽는 모양으로 옮긴다. (요청, 도구 이름 → 이름공간)"""
    space = {}

    def collect(tools, ns=None):
        for t in tools or []:
            if t.get("type") == "namespace":
                collect(t.get("tools"), t.get("name"))
            else:
                space[t.get("name")] = ns
    collect(body.get("tools"))
    blocks = []
    for i in body.get("input", []):
        if i.get("type") == "additional_tools":
            collect(i.get("tools"))
        elif i.get("type") == "function_call":
            blocks.append({"type": "tool_use", "id": i["call_id"], "input": json.loads(i["arguments"])})
        elif i.get("type") == "function_call_output":
            blocks.append({"type": "tool_result", "tool_use_id": i["call_id"], "is_error": "썼습니다" not in json.dumps(i["output"], ensure_ascii=False)})
        elif i.get("role") == "user":
            blocks += [{"type": "text", "text": c.get("text", "")} for c in i["content"]]
    return {"tools": [{"name": n} for n in space], "messages": [{"content": blocks}]}, space


def claude_limit(reset, claim="five_hour", **more):
    """구독 한도 도달 응답(StubAPI.faults에 넣는다)."""
    return (429, {"anthropic-ratelimit-unified-status": "rejected", "anthropic-ratelimit-unified-reset": str(int(reset)),
                  "anthropic-ratelimit-unified-representative-claim": claim, **more},
            {"type": "error", "error": {"type": "rate_limit_error", "message": "This request would exceed your account's rate limit."}})


def codex_limit(**headers):
    return 429, headers, {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit", "type": "rate_limit_error"}}


# ── 공급자의 장애. 처리기를 받아 응답을 망가뜨린다 ──
def _raw(h, body: bytes, claim: int):
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.send_header("Content-Length", str(claim))
    h.end_headers()
    h.wfile.write(body)
    h.close_connection = True


def drop(h):
    """답하지 않고 끊는다."""
    h.close_connection = True


def cut(h):
    """답을 보내다 만다."""
    _raw(h, b'event: message_start\ndata: {"type": "message_start", "mess', 5000)


def garbage(h):
    """형식이 아닌 본문을 정상이라고 보낸다."""
    body = b"<html>gateway</html>\n\n"
    _raw(h, body, len(body))


def empty(h):
    """정상이라면서 아무것도 보내지 않는다."""
    _raw(h, b"", 0)


def silent(h):
    """연결은 받고 답하지 않는다."""
    time.sleep(600)


overloaded = (529, {}, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})
broken = (500, {}, {"type": "error", "error": {"type": "api_error", "message": "Internal server error"}})


class StubAPI:
    def __init__(self):
        stub = self
        self.requests = []  # (경로, 헤더, 본문)
        self.hang_reviews = 0  # 응답하지 않을 리뷰 호출 수
        self.faults = []  # 다음 요청에 차례로 돌려줄 (상태, 헤더, 본문) 또는 아래의 장애 함수. None이면 정상 응답
        self.extra = {}  # 정상 응답에 덧붙일 헤더

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                stub.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                if stub.hang_reviews and "독립된 검토자" in json.dumps(body.get("messages"), ensure_ascii=False):
                    stub.hang_reviews -= 1
                    time.sleep(30)
                    return
                if "count_tokens" not in self.path and stub.faults and (fault := stub.faults.pop(0)):
                    return fault(self) if callable(fault) else self.send_json(fault[2], fault[0], fault[1])
                if self.path == "/v1/responses":
                    return self.codex_reply(body)
                if "count_tokens" in self.path:
                    return self.send_json({"input_tokens": 100})
                kind, *rest = reply_for(body)
                n = len(stub.requests)
                block = {"type": "text", "text": rest[0]} if kind == "text" else \
                    {"type": "tool_use", "id": f"toolu_stub{n:04d}", "name": rest[0], "input": rest[1]}
                usage = {"input_tokens": 100, "output_tokens": 20, "cache_creation_input_tokens": 0,
                         "cache_read_input_tokens": 0}
                msg = {"id": f"msg_stub{n:04d}", "type": "message", "role": "assistant",
                       "model": body.get("model", "claude-stub"), "stop_sequence": None, "usage": usage}
                stop = "end_turn" if kind == "text" else "tool_use"
                if not body.get("stream"):
                    return self.send_json({**msg, "content": [block], "stop_reason": stop})
                start_block = {"type": "text", "text": ""} if kind == "text" else {**block, "input": {}}
                delta = {"type": "text_delta", "text": rest[0]} if kind == "text" else \
                    {"type": "input_json_delta", "partial_json": json.dumps(rest[1], ensure_ascii=False)}
                events = [
                    ("message_start", {"message": {**msg, "content": [], "stop_reason": None}}),
                    ("content_block_start", {"index": 0, "content_block": start_block}),
                    ("content_block_delta", {"index": 0, "delta": delta}),
                    ("content_block_stop", {"index": 0}),
                    ("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None},
                                       "usage": {"output_tokens": 20}}),
                    ("message_stop", {}),
                ]
                data = "".join(f"event: {name}\ndata: {json.dumps({'type': name, **payload}, ensure_ascii=False)}\n\n"
                               for name, payload in events).encode()
                self.send_stream(data)

            def codex_reply(self, body):
                asked, space = as_messages(body)
                kind, *rest = reply_for(asked)
                n = len(stub.requests)
                item = {"type": "message", "role": "assistant", "id": f"msg_{n}", "content": [{"type": "output_text", "text": rest[0]}]} \
                    if kind == "text" else {"type": "function_call", "id": f"fc_{n}", "call_id": f"call_stub{n:04d}", "name": rest[0],
                                            "arguments": json.dumps(rest[1], ensure_ascii=False), **({"namespace": space[rest[0]]} if space[rest[0]] else {})}
                events = [{"type": "response.created", "response": {"id": f"resp_{n}"}},
                          {"type": "response.output_item.done", "output_index": 0, "item": item},
                          {"type": "response.completed", "response": {"id": f"resp_{n}", "usage": {
                              "input_tokens": 100, "input_tokens_details": {"cached_tokens": 40}, "output_tokens": 20,
                              "output_tokens_details": {"reasoning_tokens": 5}, "total_tokens": 120}}}]
                self.send_stream("".join(f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events).encode())

            def send_stream(self, data):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                for k, v in stub.extra.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def send_json(self, obj, status=200, headers=None):
                data = json.dumps(obj).encode()
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
