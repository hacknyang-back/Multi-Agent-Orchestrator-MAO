"""브라우저 인증. 장기 토큰은 브라우저에 주지 않는다.

hnctl web → 일회성 코드(60초, 1회) → 짧은 세션 쿠키(HttpOnly). 세션은 서명만 확인하므로 서버 재시작 뒤에도 이어진다.
쿠키는 포트를 구분하지 않아 127.0.0.1의 다른 서비스에도 전송된다. 그래서 웹은 이 서버만 쓰는
예측할 수 없는 호스트 이름(hn-<무작위>.localhost)으로만 연다. *.localhost는 브라우저가 항상 이 컴퓨터로 연결한다.
이 이름은 토큰으로 인증한 /web/links 응답에만 나온다.
"""
import hashlib
import hmac
import secrets
import time

COOKIE = "hn_session"
CODE_TTL = 60
SESSION_TTL = 4 * 3600


def sign(token: str, purpose: str, value: str) -> str:
    return hmac.new(token.encode(), f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


class WebAuth:
    def __init__(self, token: str, port: int):
        self.token = token
        host = f"hn-{sign(token, 'web-host', '')[:20]}.localhost:{port}"
        self.origin = f"http://{host}"
        # 그 밖의 Host는 거절한다(DNS 리바인딩으로 외부 도메인이 루프백을 가리키는 경우).
        self.hosts = {host, f"127.0.0.1:{port}", f"localhost:{port}"}
        self.codes: dict[str, float] = {}

    def issue_code(self) -> str:
        now = time.monotonic()
        self.codes = {c: t for c, t in self.codes.items() if t > now}
        code = secrets.token_urlsafe(32)
        self.codes[code] = now + CODE_TTL
        return code

    def redeem(self, code: str) -> str | None:
        """코드를 세션 쿠키 값으로 바꾼다. 한 번 쓰면 사라진다."""
        if self.codes.pop(code, 0) <= time.monotonic():
            return None
        body = f"{int(time.time()) + SESSION_TTL}.{secrets.token_urlsafe(9)}"
        return f"{body}.{sign(self.token, 'web-session', body)}"

    def session_left(self, cookie: str | None) -> float:
        """세션의 남은 시간(초). 위조·만료면 0."""
        body, _, sig = (cookie or "").rpartition(".")
        if not body or not hmac.compare_digest(sig.encode(), sign(self.token, "web-session", body).encode()):
            return 0
        return max(0.0, int(body.split(".")[0]) - time.time())
