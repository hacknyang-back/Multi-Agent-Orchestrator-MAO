"""ChatGPT 구독 로그인(공식 'Sign in with ChatGPT' 플랜 사용). 로컬에서 도는 앱을 위한 OAuth 절차를 그대로 따른다.

https://developers.openai.com/siwc/token-sharing-open-source
다른 프로그램(codex, 브라우저)의 로그인은 읽지 않는다. 받은 토큰은 0600 파일에만 두고, 호스트의 중계만 쓴다.
"""
import base64
import fcntl
import hashlib
import hmac
import http.server
import json
import os
import secrets
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .relay import Trouble
from .workers import CODEX_HOW, NotReady, private_text, write_private

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
FIRST = "dynamic_agent_client"  # 처음 한 번만 쓰는 이름. 그 뒤에는 발급받은 client_id를 쓴다
NAME = "HackNyang MAO"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPE = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
CALLBACK = "/auth/callback"
EARLY = 300  # 만료 5분 전부터 새로 받는다
# 새 토큰을 받을 수 없음이 확실한 응답. 그 밖의 실패는 잠깐의 문제로 보고 로그인을 지우지 않는다
DEAD = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"}


class SignInFailed(Exception):
    """로그인 절차를 끝내지 못함."""


class RefreshFailed(Exception):
    def __init__(self, text, trouble=None):
        super().__init__(text)
        self.trouble = trouble  # 다시 로그인해야 할 때만. 잠깐의 실패면 None


def _error_code(r) -> str:
    try:
        d = r.json()
    except ValueError:
        return f"HTTP {r.status_code}"
    err = d.get("error") if isinstance(d, dict) else None
    return str((err.get("code") or err.get("type")) if isinstance(err, dict) else err or f"HTTP {r.status_code}")[:80]


class Login:
    """로그인 파일 하나. 여러 프로세스(서버와 hnctl)가 함께 써도 갱신은 한 번에 하나만 한다: 갱신 토큰은 쓸 때마다 바뀐다."""

    def __init__(self, path: Path, issuer: str = ISSUER):
        self.path, self.issuer = Path(path), issuer

    @contextmanager
    def _lock(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(self.path.with_name(self.path.name + ".lock"), os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def read(self) -> dict:
        try:
            rec = json.loads(private_text(self.path, CODEX_HOW))
        except ValueError:
            raise NotReady(f"로그인 파일을 읽을 수 없습니다: {self.path}. {CODEX_HOW}") from None
        return rec if isinstance(rec, dict) else {}

    def peek(self) -> dict:
        return self.read() if self.path.exists() else {}

    def require(self) -> dict:
        rec = self.read()
        if not rec.get("refresh_token"):
            raise NotReady(f"ChatGPT에 로그인되어 있지 않습니다. {CODEX_HOW}")
        if PLAN_SCOPE not in rec.get("scopes", []):
            raise NotReady(f"이 로그인에는 구독 사용 권한이 없습니다. {CODEX_HOW}")
        return rec

    def access(self) -> str:
        """지금 유효한 접근 토큰."""
        with self._lock():
            try:
                rec = self.require()
            except NotReady as e:
                raise RefreshFailed(str(e), Trouble("login_required", str(e))) from None
            if rec["expires_at"] - time.time() > EARLY:
                return rec["access_token"]
            try:
                r = httpx.post(f"{self.issuer}/api/accounts/oauth/token", timeout=30, data={
                    "grant_type": "refresh_token", "client_id": rec["client_id"], "refresh_token": rec["refresh_token"], "resource": RESOURCE})
            except httpx.HTTPError as e:
                raise RefreshFailed(f"토큰 갱신 실패: {type(e).__name__}") from None
            if r.status_code != 200:
                code = _error_code(r)
                if code in DEAD:
                    write_private(self.path, json.dumps(signed_out(rec)))
                    raise RefreshFailed(code, Trouble("login_required", f"ChatGPT 로그인이 끝났습니다({code})"))
                raise RefreshFailed(f"토큰 갱신 실패: {code}")
            try:  # 이전 갱신 토큰은 이미 못 쓴다. 쓰기 전에 먼저 저장하고, 응답에 없는 값은 앞의 것을 잇는다
                rec |= _tokens(r.json(), rec)
            except (ValueError, KeyError, TypeError, AttributeError):
                raise RefreshFailed("토큰 갱신 실패: 응답을 읽을 수 없습니다") from None
            write_private(self.path, json.dumps(rec))
            return rec["access_token"]

    def sign_out(self) -> bool:
        """토큰을 지우고 공급자에도 해지를 요청한다. 해지를 확인했으면 True."""
        with self._lock():
            rec, done = self.peek(), False
            if token := rec.get("refresh_token"):
                write_private(self.path, json.dumps(signed_out(rec)))  # 해지를 알리지 못해도 이 컴퓨터에서는 지운다
                try:
                    r = httpx.post(self.discover()["revocation_endpoint"], timeout=30, data={
                        "token": token, "token_type_hint": "refresh_token", "client_id": rec["client_id"]})
                    done = r.status_code == 200
                except (httpx.HTTPError, SignInFailed, ValueError, AttributeError):
                    pass
            return done

    def discover(self) -> dict:
        d = httpx.get(f"{self.issuer}/.well-known/openid-configuration", timeout=30).raise_for_status().json()
        host = urlsplit(self.issuer)
        for key in ("jwks_uri", "revocation_endpoint"):
            u = urlsplit(str(d.get(key)))
            if u.scheme != host.scheme or u.netloc != host.netloc and not (u.hostname or "").endswith(".openai.com"):
                raise SignInFailed(f"공급자가 알려 준 주소를 믿을 수 없습니다: {key}")
        return d


def signed_out(rec: dict) -> dict:
    """토큰만 지운다. 발급받은 client_id와 이 컴퓨터의 식별자는 다음 로그인에 다시 쓴다."""
    return {k: rec[k] for k in ("client_id", "ext_agent_host_id", "email") if rec.get(k)}


def _tokens(d: dict, old: dict) -> dict:
    return {"access_token": d["access_token"], "refresh_token": d.get("refresh_token") or old["refresh_token"],
            "expires_at": time.time() + float(d.get("expires_in") or 3600), "scopes": d["scope"].split() if d.get("scope") else old["scopes"]}


def sign_in(login: Login, say, port: int = 1455, timeout: float = 600) -> dict:
    """브라우저로 로그인하고 저장한다. say(주소, 포트)는 사용자에게 열 주소를 알려 준다."""
    with login._lock():
        rec = login.peek()
        if not rec.get("ext_agent_host_id"):  # 이 컴퓨터를 가리키는 뜻 없는 값. 한 번 만들어 계속 쓴다
            rec["ext_agent_host_id"] = f"urn:uuid:{uuid.uuid4()}"
            write_private(login.path, json.dumps(rec))
    issued = rec.get("client_id")
    state, nonce, verifier = (secrets.token_urlsafe(n) for n in (32, 32, 64))
    got = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = 15

        def log_message(self, *args):
            pass  # 주소에 인증 코드가 들어 있다

        def do_GET(self):
            u = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            ok = u.path == CALLBACK and hmac.compare_digest(q.get("state", "").encode(), state.encode())
            if ok and not got:
                got.update(q)
            text = ("터미널로 돌아가세요. 이 창은 닫아도 됩니다." if ok else "잘못된 주소입니다.").encode()
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)

    try:
        server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    except OSError:  # 포트를 다른 프로그램이 쓰고 있으면 빈 포트로. 공급자는 포트만 다른 것을 허용한다
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    with server:
        redirect = f"http://127.0.0.1:{server.server_address[1]}{CALLBACK}"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = {"client_id": issued or FIRST, "ext_agent_host_id": rec["ext_agent_host_id"], "response_type": "code", "redirect_uri": redirect,
             "scope": SCOPE, "resource": RESOURCE, "state": state, "nonce": nonce, "code_challenge_method": "S256", "code_challenge": challenge}
        if not issued:
            q["agent_name_hint"] = NAME
        say(f"{login.issuer}/api/accounts/authorize?{urlencode(q)}", server.server_address[1])
        server.timeout, end = 1, time.time() + timeout
        while not got:
            if time.time() > end:
                raise SignInFailed("제한 시간 안에 로그인을 마치지 않았습니다")
            server.handle_request()
    if got.get("error") or not got.get("code"):
        raise SignInFailed("브라우저에서 허용하지 않았습니다" if got.get("error") == "access_denied" else f"로그인하지 못했습니다({str(got.get('error'))[:80]})")
    client = got.get("client_id") or issued
    if not client or client == FIRST or issued and client != issued:
        raise SignInFailed("공급자가 이 앱의 등록 번호를 알려 주지 않았습니다. 다시 시도하세요")
    try:
        r = httpx.post(f"{login.issuer}/api/accounts/oauth/token", timeout=30, data={
            "grant_type": "authorization_code", "client_id": client, "code": got["code"], "code_verifier": verifier,
            "redirect_uri": redirect, "resource": RESOURCE})
        if r.status_code != 200:
            raise SignInFailed(f"토큰을 받지 못했습니다({_error_code(r)})")
        d = r.json()
        who = _identity(login, d["id_token"], client, nonce)
        new = {"email": who.get("email"), "issuer": login.issuer, "subject": who["sub"], "client_id": client,
               "ext_agent_host_id": rec["ext_agent_host_id"], **_tokens(d, {"scopes": got.get("scope", "").split()})}
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError) as e:
        raise SignInFailed(f"공급자의 응답을 처리하지 못했습니다({type(e).__name__})") from None
    with login._lock():
        write_private(login.path, json.dumps(new))
    if PLAN_SCOPE not in new["scopes"]:
        raise SignInFailed("로그인은 되었지만 구독 사용 권한을 받지 못했습니다. 다시 로그인하며 허용하세요")
    return new


def _identity(login: Login, token: str, client: str, nonce: str) -> dict:
    import jwt  # 로그인할 때만 필요
    try:
        key = jwt.PyJWKClient(login.discover()["jwks_uri"]).get_signing_key_from_jwt(token)
        who = jwt.decode(token, key, algorithms=["RS256", "ES256"], audience=client, issuer=login.issuer, leeway=60,
                         options={"require": ["exp", "iss", "aud", "sub"]})
    except jwt.PyJWTError as e:
        raise SignInFailed(f"신원 증명을 확인하지 못했습니다({type(e).__name__})") from None
    if not hmac.compare_digest(str(who.get("nonce")).encode(), nonce.encode()):
        raise SignInFailed("신원 증명이 이번 로그인의 것이 아닙니다")
    return who
