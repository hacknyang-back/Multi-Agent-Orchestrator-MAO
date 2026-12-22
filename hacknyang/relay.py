"""호스트가 지키는 제한된 중계. 워커 샌드박스는 네트워크가 없고 이 유닉스 소켓 하나만 본다.

- 목적지, 경로, 모델, 요청 본문의 필드는 공급자마다 고정이다. 범용 프록시가 아니다.
- API 키와 ChatGPT 토큰은 호스트에서만 헤더에 붙는다. Claude 구독 토큰만 예외로, 공식 CLI가 붙인 인증을 확인해 고치지 않고 넘긴다
  (공급자 문서가 중계에 요구하는 방식이다).
- 구독 한도와 유료 크레딧 신호는 워커의 말이 아니라 공급자의 응답에서 직접 읽는다. 보이면 그 뒤의 요청을 보내지 않는다.
"""
import hmac
import http.server
import json
import socketserver
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

MAX_BODY = 8 * 1024 * 1024
ERROR_BODY = 64 * 1024  # 오류 응답에서 읽는 상한. 사유를 판정한 뒤 워커에 넘긴다
HOP = {"transfer-encoding", "connection", "content-length", "keep-alive"}
MAX_TOKENS = 64000  # API는 이만큼이 한 번에 청구될 수 있는 상한이다
PLAN_MAX_TOKENS = 128000  # 구독이면 CLI가 모델의 최대치를 적어 보낸다. 청구와는 무관하다
LONGEST_WAIT = 8 * 86400  # 주간 한도보다 먼 시각은 잘못 읽은 값으로 본다
# 번들 CLI가 실제로 보내는 최상위 필드(스텁 시험에서 관찰) + 표준 샘플링 필드. 그 밖은 거절한다.
FIELDS = {"model", "messages", "system", "max_tokens", "tools", "tool_choice", "stream", "metadata", "thinking",
          "temperature", "stop_sequences", "context_management", "output_config"}
# 대화에 들어갈 수 있는 내용. 대화 안에서 서버 도구를 정의하거나(tool_definition 등) 파일을 올리는 블록은 거절한다
BLOCKS = {"text", "image", "document", "tool_use", "tool_result", "tool_reference", "thinking", "redacted_thinking", "compaction"}
CODEX_FIELDS = {"model", "input", "instructions", "tools", "tool_choice", "parallel_tool_calls", "reasoning", "store", "stream",
                "include", "prompt_cache_key", "text", "client_metadata"}
# 대화에 들어갈 수 있는 항목. 서버 도구의 호출이나 목록(web_search_call, mcp_list_tools, item_reference 등)은 거절한다
CODEX_ITEMS = {"message", "reasoning", "function_call", "function_call_output", "custom_tool_call", "custom_tool_call_output", "additional_tools",
               "compaction", "compaction_summary", "context_compaction"}


@dataclass(frozen=True)
class Trouble:
    """이 워커를 더 부르면 안 되는 까닭. reason은 작업이 멈춘 이유로 원장에 남는다."""
    reason: str  # usage_limit | paid_credit | login_required | provider_refused
    detail: str
    until: str | None = None  # 공급자가 알려 준, 한도가 풀리는 시각(UTC). 모르면 None이며 추측하지 않는다


def when(epoch) -> str | None:
    """공급자가 초 단위로 알려 준 시각. 읽을 수 없거나 터무니없으면 모르는 것으로 둔다."""
    try:
        t = float(epoch)
    except (TypeError, ValueError):
        return None
    if not -3600 < t - time.time() < LONGEST_WAIT:
        return None
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _unique(pairs) -> dict:
    """같은 이름이 두 번 나오면 거절한다. 어느 쪽을 읽는지가 공급자와 다르면 검사를 비켜 간다."""
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("중복된 이름")
    return d


def _request(body: bytes, model: str | None, fields) -> dict | str:
    """두 공급자에 공통인 검사. 문제가 있으면 사유(글)를 돌려준다."""
    try:
        req = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return "이름이 겹치지 않는 UTF-8 JSON이 아닙니다"
    if not isinstance(req, dict):
        return "JSON 객체가 아닙니다"
    if model and req.get("model") != model:
        return "설정된 모델이 아닙니다"
    if extra := sorted(set(req) - fields):
        return f"허용 목록에 없는 필드: {extra[0]}"  # mcp_servers·container·service_tier 같은 서버 측 확장 포함
    return req


def violation(body: bytes, model: str | None, cap: int = MAX_TOKENS) -> str | None:
    """Claude 요청 본문이 호스트 정책에 어긋나면 사유를 돌려준다. 손상된 워커가 중계를 다른 용도로 쓰지 못하게 한다."""
    req = _request(body, model, FIELDS)
    if isinstance(req, str):
        return req
    if not isinstance(req.get("max_tokens", 0), int) or req.get("max_tokens", 0) > cap:
        return "max_tokens 상한 초과"
    # 서버 도구(웹 검색·코드 실행 등)는 type이 붙는다. 워커가 실행하는 클라이언트 도구만 허용한다.
    if any(not isinstance(t, dict) or t.get("type") not in (None, "custom") for t in req.get("tools") or []):
        return "서버 도구는 허용하지 않습니다"

    def odd_block(content):
        if not isinstance(content, list):
            return None  # 글
        for b in content:
            if not isinstance(b, dict) or not isinstance(b.get("type"), str) or b["type"] not in BLOCKS:
                return str(b.get("type") if isinstance(b, dict) else type(b).__name__)[:40]
            if b["type"] == "tool_result" and (inner := odd_block(b.get("content"))):
                return inner
        return None
    messages = req.get("messages")
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        return "messages는 객체의 목록이어야 합니다"
    if bad := next(filter(None, (odd_block(c) for c in [req.get("system"), *(m.get("content") for m in messages)])), None):
        return f"허용하지 않는 내용 블록: {bad}"

    def remote_source(node):  # URL·파일 참조로 내용을 가져오게 하면 공급자가 워커 대신 외부 자원에 접근한다
        if isinstance(node, dict):
            src = node.get("source")
            if isinstance(src, dict) and src.get("type") not in ("base64", "text", "content"):
                return True
            return any(remote_source(v) for v in node.values())
        return isinstance(node, list) and any(remote_source(v) for v in node)

    return "URL·파일 출처 콘텐츠는 허용하지 않습니다" if remote_source([req.get("messages"), req.get("system")]) else None


def codex_violation(body: bytes, model: str | None) -> str | None:
    """Responses API 요청 검사. 대화를 공급자에 저장하지 않고, 워커가 실행하는 도구만 쓴다."""
    req = _request(body, model, CODEX_FIELDS)
    if isinstance(req, str):
        return req
    if req.get("store") is not False or req.get("stream") is not True:
        return "store=false, stream=true만 허용합니다"
    items = req.get("input")
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        return "input은 객체의 목록이어야 합니다"
    if bad := next((i for i in items if not isinstance(kind := i.get("type", "message"), str) or kind not in CODEX_ITEMS or "tools" in i and kind != "additional_tools"), None):
        return f"허용하지 않는 입력 항목: {str(bad.get('type'))[:40]}"

    def client_tool(t):
        if not isinstance(t, dict):
            return False
        return all(map(client_tool, t.get("tools") or [])) if t.get("type") == "namespace" else t.get("type") in ("function", "custom")
    lists = [req.get("tools") or []] + [i.get("tools") or [] for i in items if i.get("type") == "additional_tools"]
    if not all(isinstance(ts, list) and all(map(client_tool, ts)) for ts in lists):
        return "서버 도구는 허용하지 않습니다"

    def remote_source(node):
        if isinstance(node, dict):
            url = node.get("image_url")
            if node.get("file_id") or node.get("file_url") or url is not None and not str(url).startswith("data:"):
                return True
            return any(remote_source(v) for v in node.values() if isinstance(v, (dict, list)))
        return isinstance(node, list) and any(map(remote_source, node))
    return "URL·파일 출처 콘텐츠는 허용하지 않습니다" if remote_source(items) else None


class ClaudeApi:
    """유료 API. 호스트가 키를 붙인다."""
    upstream = "https://api.anthropic.com"
    paths = {"/v1/messages", "/v1/messages/count_tokens"}
    # 공급자로 넘기는 헤더. anthropic-beta 값은 그대로 넘기되, 서버 측 기능을 실제로 켜는 본문 필드는 위에서 막는다.
    forward = {"content-type", "accept", "accept-encoding", "anthropic-version", "anthropic-beta", "user-agent", "x-app"}
    check = staticmethod(violation)

    def __init__(self, secret: str):
        self.secret = secret

    def headers(self, sent: dict) -> dict | None:
        """공급자에 보낼 인증 헤더. 워커가 보낸 인증 헤더는 버린다."""
        return {"x-api-key": self.secret}

    def judge(self, status: int, headers, body: bytes) -> Trouble | None:
        return None  # 잠깐의 요청 제한은 CLI가 기다렸다 다시 보낸다. 금액은 예산이 막는다


class ClaudePlan(ClaudeApi):
    """Claude 구독. 공식 CLI가 자기 토큰으로 붙인 인증을 확인만 하고 그대로 넘긴다."""
    forward = ClaudeApi.forward | {"x-claude-code-session-id"}

    @staticmethod
    def check(body, model):
        return violation(body, model, PLAN_MAX_TOKENS)

    def headers(self, sent):
        got = sent.get("authorization", "")
        return {"authorization": got} if hmac.compare_digest(got.encode(), f"Bearer {self.secret}".encode()) else None

    def judge(self, status, headers, body):
        get = lambda name: headers.get(f"anthropic-ratelimit-unified-{name}")  # noqa: E731
        state, until = get("status"), when(get("reset"))
        if status < 400 and (get("overage-in-use") == "true" or state == "rejected"):
            return Trouble("paid_credit", "구독 한도를 넘겨 유료 추가 사용량으로 처리된 응답이 왔습니다. 그 뒤의 요청은 보내지 않았습니다", until)
        if state == "rejected" and status == 429:
            return Trouble("usage_limit", {"five_hour": "5시간 한도에 도달했습니다", "seven_day": "주간 한도에 도달했습니다"}.get(
                get("representative-claim"), "구독 한도에 도달했습니다"), until)
        if state == "allowed_warning" and get("overage-status") in ("allowed", "allowed_warning"):
            # 계정에 추가 사용량이 켜져 있으면 한도를 넘는 순간 유료로 이어진다. 넘기 전에 멈춘다
            return Trouble("usage_limit", "구독 한도에 가까워졌고 계정의 유료 추가 사용량이 켜져 있어, 유료로 넘어가기 전에 멈췄습니다", until)
        if status == 401:
            return Trouble("login_required", "Claude가 구독 토큰을 받아들이지 않았습니다(만료 또는 해지)")
        if status in (402, 403):
            return Trouble("provider_refused", f"Claude가 이 계정의 요청을 거절했습니다(HTTP {status})")
        return None


class ChatGptPlan:
    """ChatGPT 구독(플랜 사용). 토큰은 호스트만 갖고 있고, 만료가 가까우면 여기서 새로 받는다."""
    upstream = "https://api.openai.com"
    paths = {"/v1/responses"}
    forward = {"content-type", "accept", "accept-encoding", "user-agent", "originator", "session-id", "thread-id", "x-client-request-id",
               "x-codex-beta-features", "x-codex-exclude", "x-codex-exclude-stream-fields", "x-codex-window-id",
               "x-openai-internal-codex-responses-lite"}
    check = staticmethod(codex_violation)
    LIMIT = {"subscription_sharing_usage_limit_exceeded", "usage_limit_reached"}
    LOGIN = {"subscription_sharing_invalid_user"}

    def __init__(self, access):
        self.access = access  # () -> 지금 유효한 접근 토큰

    def headers(self, sent):
        return {"authorization": f"Bearer {self.access()}"}

    def judge(self, status, headers, body):
        # 한도를 다 쓴 창이 있으면 그 창이 풀리는 시각. 성공한 응답이라도 다음 요청은 막히거나 크레딧을 쓴다
        full = [headers.get(f"x-codex-{w}-reset-at") for w in ("secondary", "primary") if _full(headers.get(f"x-codex-{w}-used-percent"))]
        if status < 400:
            return Trouble("usage_limit", "한도를 모두 썼습니다", when(full[0])) if full else None
        try:
            err = json.loads(body).get("error") or {}
        except (ValueError, AttributeError):
            err = {}
        code = str(err.get("code") or err.get("type") or "")[:80] if isinstance(err, dict) else ""
        if code in self.LIMIT:
            # 플랜 사용 오류의 문서에는 풀리는 시각이 없다. 응답에 적혀 있을 때만 쓴다
            return Trouble("usage_limit", "한도에 도달했습니다", when(err.get("resets_at")) or (when(full[0]) if full else None))
        if status == 401 or code in self.LOGIN:
            return Trouble("login_required", f"ChatGPT가 로그인을 받아들이지 않았습니다({code or status})")
        if status in (400, 402, 403):
            return Trouble("provider_refused", f"ChatGPT가 요청을 거절했습니다({code or status}{', ' + str(err['param'])[:80] if isinstance(err, dict) and err.get('param') else ''})")
        return None  # 5xx와 잠깐의 요청 제한은 러너가 실패로 알린다


def _full(percent) -> bool:
    try:
        return float(percent) >= 100
    except (TypeError, ValueError):
        return False


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 64  # 기본값 5는 접속이 몰리면 unix 소켓이 바로 거절한다(EAGAIN)

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):  # 멈추거나 취소하면 워커가 답을 받다 말고 끊는다. 오류가 아니다
            super().handle_error(request, client_address)


class Relay:
    active = set()  # 지금 열려 있는 중계. 같은 구독을 쓰는 다른 단계에도 멈춤을 알린다

    def __init__(self, path: Path, provider, upstream: str | None = None, model: str | None = None, max_requests: int = 200):
        self.path, self.provider, self.upstream, self.model = Path(path), provider, upstream or provider.upstream, model
        self.remaining = max_requests  # 이 중계(단계 1회 실행)가 공급자로 보낼 수 있는 요청 수
        self.sent = 0  # 실제로 공급자에 보내기 시작한 요청 수. 0이면 비용이 생기지 않은 것이 확실하다
        self.trouble: Trouble | None = None
        self.unwell: str | None = None  # 마지막 요청이 제대로 끝나지 않은 까닭. 시간이 다 되면 사람에게 알린다
        self.lock = threading.Lock()
        self.gate = threading.Lock()  # 앞선 응답의 머리글을 판정하기 전에는 다음 요청을 보내지 않는다
        self.server = self.client = None

    def start(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.unlink(missing_ok=True)
        self.client = httpx.Client(timeout=httpx.Timeout(600, connect=15))
        self.server = _Server(str(self.path), self._handler())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        Relay.active.add(self)

    def stop(self):
        Relay.active.discard(self)
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.client.close()
            self.path.unlink(missing_ok=True)
            self.server = None

    def _stop_for(self, trouble: Trouble | None):
        if trouble:
            for relay in [self, *(r for r in list(Relay.active) if type(r.provider) is type(self.provider))]:
                with relay.lock:
                    if relay.trouble is None or trouble.reason == "paid_credit":  # 먼저 본 한도가 유료 신호를 가리지 않게
                        relay.trouble = trouble

    def _handler(relay):  # noqa: N805
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 900  # 멈춘 연결이 스레드를 계속 잡지 못하게

            def log_message(self, *args):
                pass  # 요청 내용을 호스트 로그에 남기지 않는다

            def refuse(self, code, text):
                body = text.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def do_GET(self):
                self.refuse(403, "relay: 허용되지 않은 요청")

            do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_CONNECT = do_GET

            def do_POST(self):
                with relay.lock:  # 거절될 요청도 횟수에 넣는다(본문을 읽고 해석하기 전에 차감)
                    relay.remaining -= 1
                    if relay.remaining < 0:
                        return self.refuse(429, "relay: 이 단계의 호출 횟수 상한에 도달했습니다")
                if self.path.split("?")[0] not in relay.provider.paths:
                    return self.refuse(403, "relay: 허용되지 않은 경로")
                raw = self.headers.get("content-length", "")
                if not (raw.isascii() and raw.isdigit()) or self.headers.get("transfer-encoding"):
                    return self.refuse(400, "relay: Content-Length가 필요합니다")  # 음수·누락은 무제한 읽기가 된다
                if int(raw) > MAX_BODY:
                    return self.refuse(413, "relay: 요청이 너무 큽니다")
                body = self.rfile.read(int(raw))
                why = relay.provider.check(body, relay.model)
                if why:
                    return self.refuse(403, f"relay: {why}")
                sent = {k.lower(): v for k, v in self.headers.items()}
                try:
                    auth = relay.provider.headers(sent)
                except Exception as e:  # 토큰을 새로 받지 못함. 까닭은 호스트만 알고 워커에는 종류만 알린다
                    relay._stop_for(getattr(e, "trouble", None))
                    return self.refuse(503, "relay: 인증을 준비하지 못했습니다")
                if auth is None:
                    return self.refuse(403, "relay: 이 작업의 인증이 아닙니다")
                headers = {k: v for k, v in sent.items() if k in relay.provider.forward} | auth
                relay.gate.acquire()
                waiting, answering = True, False

                def judged():
                    nonlocal waiting
                    if waiting:
                        waiting = False
                        relay.gate.release()
                try:
                    with relay.lock:  # 마지막 확인과 세기를 함께. 한도나 유료 신호를 본 뒤에는 한 건도 더 보내지 않는다
                        if relay.trouble:
                            return self.refuse(403, f"relay: {relay.trouble.reason}")
                        relay.sent += 1
                        relay.unwell = "공급자가 마지막 요청에 답하지 않았습니다"
                    with relay.client.stream("POST", relay.upstream + self.path, content=body, headers=headers) as r:
                        if r.status_code >= 400:
                            return self.failed(r)
                        relay._stop_for(relay.provider.judge(r.status_code, r.headers, b""))
                        relay.unwell = None
                        judged()
                        answering = True
                        self.send_response(r.status_code)
                        for k, v in r.headers.items():
                            if k.lower() not in HOP:
                                self.send_header(k, v)
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        for chunk in r.iter_raw():  # SSE를 받은 대로 흘려보낸다
                            self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                            self.wfile.flush()
                        self.wfile.write(b"0\r\n\r\n")
                    self.close_connection = True
                except httpx.HTTPError as e:
                    relay.unwell = f"공급자와의 연결이 끊겼습니다({type(e).__name__})"
                    if answering:  # 이미 보내던 답이다. 끝맺음 없이 끊어 잘렸음을 알린다
                        self.close_connection = True
                        return
                    self.refuse(502, f"relay: 공급자 연결 실패({type(e).__name__})")  # 예외 본문은 전달하지 않는다
                finally:
                    judged()

            def failed(self, r):
                """오류 응답은 짧게 읽어 사유를 판정한 뒤, 상태와 헤더를 그대로 넘긴다."""
                data = bytearray()
                for chunk in r.iter_bytes():
                    data += chunk
                    if len(data) > ERROR_BODY:
                        break
                body = bytes(data[:ERROR_BODY])
                relay.unwell = f"공급자가 오류로 답했습니다(HTTP {r.status_code})"
                relay._stop_for(relay.provider.judge(r.status_code, r.headers, body))
                self.send_response(r.status_code)
                for k, v in r.headers.items():
                    if k.lower() not in HOP | {"content-encoding"}:
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

        return Handler
