"""ChatGPT 로그인 절차. 공급자는 로컬 대역이며 실제 계정과 주소는 쓰지 않는다."""
import base64
import hashlib
import http.server
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from hacknyang.chatgpt import PLAN_SCOPE, SCOPE, Login, RefreshFailed, SignInFailed, sign_in
from hacknyang.workers import NotReady

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class StubAuth:
    """공식 문서의 주소와 응답 모양만 흉내 낸다."""

    def __init__(self):
        stub = self
        self.asked, self.seen, self.valid, self.n, self.fail, self.claims, self.scope = {}, [], None, 0, None, {}, SCOPE
        self.lifetime = 3600

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, obj, status=200):
                data = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/jwks":
                    return self.send({"keys": [json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())) | {"kid": "k1", "alg": "RS256", "use": "sig"}]})
                self.send({"jwks_uri": f"{stub.url}/jwks", "revocation_endpoint": f"{stub.url}/revoke"})

            def do_POST(self):
                q = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["content-length"])).decode()).items()}
                stub.seen.append((self.path, q))
                if self.path == "/revoke":
                    return self.send({})
                if stub.fail:
                    return self.send(*stub.fail)
                if q["grant_type"] == "refresh_token":
                    if q["refresh_token"] != stub.valid:
                        return self.send({"error": {"code": "refresh_token_reused"}}, 400)
                else:
                    challenge = base64.urlsafe_b64encode(hashlib.sha256(q["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                    if challenge != stub.asked["code_challenge"] or q["redirect_uri"] != stub.asked["redirect_uri"]:
                        return self.send({"error": "invalid_grant"}, 400)
                stub.n += 1
                stub.valid = f"refresh-{stub.n}"
                claims = {"iss": stub.url, "aud": "oaiapp_1", "sub": "user-1", "email": "me@example.com", "exp": time.time() + 600,
                          "nonce": stub.asked.get("nonce"), **stub.claims}
                self.send({"access_token": f"access-{stub.n}", "refresh_token": stub.valid, "token_type": "Bearer", "expires_in": stub.lifetime, "scope": stub.scope,
                           "id_token": jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})})
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def browser(self, **answer):
        """사용자가 브라우저에서 허용한 것처럼 돌아온다."""
        def say(url, port):
            self.asked = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
            q = {"code": "c1", "state": self.asked["state"], "client_id": "oaiapp_1", **answer}

            def visit():
                base = self.asked["redirect_uri"]
                assert httpx.get(f"{base}?{urlencode({'code': 'evil', 'state': 'wrong'})}").status_code == 400, "state가 다른 요청은 무시한다"
                httpx.get(f"{base}?{urlencode({k: v for k, v in q.items() if v is not None})}")
            threading.Thread(target=visit, daemon=True).start()
        return say


@pytest.fixture
def auth():
    s = StubAuth()
    yield s
    s.server.shutdown()
    s.server.server_close()


@pytest.fixture
def login(tmp_path, auth):
    return Login(tmp_path / "auth" / "chatgpt.json", auth.url)


def test_sign_in_stores_a_private_file_and_keeps_the_registration(login, auth):
    rec = sign_in(login, auth.browser(), port=0, timeout=20)
    q = auth.asked
    assert q["client_id"] == "dynamic_agent_client" and q["agent_name_hint"] == "HackNyang MAO" and q["code_challenge_method"] == "S256"
    assert q["redirect_uri"].startswith("http://127.0.0.1:") and q["scope"] == SCOPE and q["resource"] == "https://api.openai.com/v1"
    assert rec["email"] == "me@example.com" and login.access() == "access-1"
    assert login.path.stat().st_mode & 0o777 == 0o600 and login.path.parent.stat().st_mode & 0o777 == 0o700
    host = q["ext_agent_host_id"]
    sign_in(login, auth.browser(client_id=None), port=0, timeout=20)  # 두 번째부터는 발급받은 번호로
    assert auth.asked["client_id"] == "oaiapp_1" and "agent_name_hint" not in auth.asked and auth.asked["ext_agent_host_id"] == host
    assert login.sign_out() and auth.seen[-1] == ("/revoke", {"token": "refresh-2", "token_type_hint": "refresh_token", "client_id": "oaiapp_1"})
    assert set(json.loads(login.path.read_text())) == {"client_id", "ext_agent_host_id", "email"}
    assert "id_token" not in json.dumps(auth.asked)
    with pytest.raises(NotReady):
        login.require()


@pytest.mark.parametrize("answer,claims,match", [
    ({"error": "access_denied", "code": None}, {}, "허용하지"), ({"client_id": None}, {}, "등록 번호"),
    ({}, {"nonce": "other"}, "이번 로그인"), ({}, {"aud": "oaiapp_2"}, "신원"), ({}, {"iss": "https://evil.example"}, "신원"), ({}, {"exp": 1}, "신원"),
])
def test_bad_answers_store_no_tokens(login, auth, answer, claims, match):
    auth.claims = claims
    with pytest.raises(SignInFailed, match=match):
        sign_in(login, auth.browser(**answer), port=0, timeout=20)
    assert "refresh_token" not in login.peek()


def test_missing_plan_permission_is_not_ready(login, auth):
    auth.scope = SCOPE.replace(PLAN_SCOPE, "")
    with pytest.raises(SignInFailed, match="권한"):
        sign_in(login, auth.browser(), port=0, timeout=20)
    with pytest.raises(NotReady, match="권한"):
        login.require()


def test_refresh_rotates_once_under_concurrency(login, auth):
    auth.lifetime = 100  # 곧 만료: 쓰려면 새로 받아야 한다
    sign_in(login, auth.browser(), port=0, timeout=20)
    auth.lifetime = 3600
    with ThreadPoolExecutor(8) as pool:  # 갱신 토큰은 한 번만 쓸 수 있다
        got = set(pool.map(lambda _: Login(login.path, auth.url).access(), range(8)))
    assert got == {"access-2"} and sum(q.get("grant_type") == "refresh_token" for _, q in auth.seen) == 1


def test_refresh_failures(login, auth):
    auth.lifetime = 100
    sign_in(login, auth.browser(), port=0, timeout=20)
    auth.fail = ({"error": "server_error"}, 503)
    with pytest.raises(RefreshFailed) as e:
        login.access()
    assert e.value.trouble is None and login.peek()["refresh_token"] == "refresh-1", "잠깐의 실패로 로그인을 지우지 않는다"
    auth.fail = ({"error": {"code": "refresh_token_expired"}}, 400)
    with pytest.raises(RefreshFailed) as e:
        login.access()
    assert e.value.trouble.reason == "login_required" and "refresh_token" not in login.peek()
    auth.server.shutdown()


def test_partial_refresh_answer_keeps_the_new_token(login, auth):
    auth.lifetime, auth.scope = 100, SCOPE
    sign_in(login, auth.browser(), port=0, timeout=20)
    auth.lifetime = auth.scope = None  # 둘 다 응답에서 생략할 수 있는 값이다
    assert login.access() == "access-2" and login.require()["refresh_token"] == "refresh-2"


def test_sign_out_without_the_provider_still_clears_this_computer(login, auth):
    sign_in(login, auth.browser(), port=0, timeout=20)
    login.discover = lambda: json.loads("<html>")
    assert login.sign_out() is False and "refresh_token" not in login.peek()


def test_relay_uses_the_token_only_on_the_host(login, auth, tmp_path):
    from hacknyang.relay import ChatGptPlan, Relay
    from stub_api import StubAPI
    sign_in(login, auth.browser(), port=0, timeout=20)
    api = StubAPI()
    relay = Relay(tmp_path / "r.sock", ChatGptPlan(login.access), upstream=api.url, model="m")
    relay.start()
    body = {"model": "m", "input": [], "store": False, "stream": True}
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(relay.path)), base_url="http://relay") as c:
            r = c.post("/v1/responses", json=body, headers={"authorization": "Bearer from-worker", "cookie": "x"})
            assert r.status_code == 200 and api.requests[0][1]["authorization"] == "Bearer access-1" and "cookie" not in api.requests[0][1]
            assert "access-1" not in r.text + str(r.headers)
            login.sign_out()
            r = c.post("/v1/responses", json=body)
            assert r.status_code == 503 and "refresh" not in r.text and len(api.requests) == 1
        assert relay.trouble.reason == "login_required"
    finally:
        relay.stop()
        api.close()
