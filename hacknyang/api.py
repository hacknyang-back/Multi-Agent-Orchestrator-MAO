"""FastAPI 조작 면. 127.0.0.1에만 바인딩하고 HTTP·WebSocket 모두 인증한다.

CLI는 토큰 헤더, 브라우저는 짧은 세션 쿠키 + 출처 확인(webauth.py). 둘은 같은 경로를 쓴다.
저장소 경로·호스트 명령·마운트·모델 옵션은 요청으로 받지 않는다(대상은 서버 설정의 이름으로만 지정).
"""
import asyncio
import hashlib
import json
import mimetypes
import secrets
import sys
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal

import aiosqlite
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.websockets import WebSocketDisconnect, WebSocketState

from . import audit, upgrade, workflow
from .config import BadTargets, Config
from .feed import Feed, order
from .gitops import GitError
from .ledger import TERMINAL, Conflict, Ledger
from .manager import LiveNotReady, Manager, Stale
from .policy import PolicyError
from .remote import NotReady, Remote
from .sandbox import SandboxUnavailable
from .webauth import COOKIE, SESSION_TTL, WebAuth, sign
from .workers import WORKERS, worker_of

# Python 3.12에는 이 둘의 형식이 없어 운영체제의 목록을 따라간다. Ubuntu 22.04의 목록에는 webp가 없다. 어디서나 같게 직접 정한다
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("font/woff2", ".woff2")

WEB = Path(__file__).parent / "web"
ASSETS = {"app.js": "app.js", "style.css": "style.css", "hn-tokens.css": "sf/hn-tokens.css", "archon.webp": "archon.webp", "crest.png": "crest.png", "goal.js": "goal.js",
          # 고양이 사무실. 그 화면을 열 때만 내려받는다
          **{name: f"office/{name}" for name in ("office.js", "office-story.js", "office-paint.js", "office-parts.js", "office-walk.js", "office-walk-parts.js", "office.css",
                                                 "office-1600.webp", "office-2760.webp", "office-cats.webp", "office-faces.webp", "office-walk.webp", "office-jua.woff2")}}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")  # 경로·명령·마운트·모델 같은 임의 필드는 거절


MAX_BODY = 4_000_000  # 로그인 전에도 본문은 먼저 읽힌다. 가장 큰 정상 요청(정책 미리 판정)보다 넉넉한 상한
NO_NUL = r"^[^\x00]*$"  # PostgreSQL은 NUL을 저장하지 못한다. 어느 DB든 같은 입력만 받는다


WorkerKey = Literal[tuple(WORKERS)]


class StartBody(Body):
    target: str = Field(max_length=64, pattern=NO_NUL)
    task: str = Field(min_length=1, max_length=4000, pattern=NO_NUL)
    live: bool = False  # 유료 API를 쓰겠다는 확인. 구독 워커에는 필요 없다
    worker: WorkerKey | None = None  # 적지 않으면 모의 워커(live면 유료 API)
    split: bool = True  # 큰 일이면 워커가 나눠도 되는가. 나눈 계획은 사람이 승인해야 실행된다

    @field_validator("task")
    @classmethod
    def said(cls, v):
        if not v.strip():
            raise ValueError("할 일을 적으세요")
        return v


class ResumeBody(Body):
    live: bool = False
    worker: WorkerKey | None = None


class ContinueBody(ResumeBody):
    partial: bool = False  # 나눈 일 가운데 끝난 것만 모아 확인받는다


class DenyBody(Body):
    reason: str = Field(default="", max_length=500, pattern=NO_NUL)


class ReworkBody(Body):
    reason: str = Field(min_length=1, max_length=2000, pattern=NO_NUL)


class ExplainBody(Body):
    target: str = Field(max_length=64, pattern=NO_NUL)
    path: str = Field(min_length=1, max_length=500, pattern=NO_NUL)
    text: str | None = Field(default=None, max_length=200_000)


class SettleBody(Body):
    usd: float = Field(ge=0, le=1000, allow_inf_nan=False)


class RemoteBody(Body):
    profile: str = Field(max_length=64, pattern=NO_NUL)  # 저장소·커밋·워크플로·명령은 요청으로 받지 않는다


class RollbackBody(Body):
    n: int = Field(ge=1)


class CodeBody(Body):
    code: str = Field(max_length=100)


@asynccontextmanager
async def open_stores(cfg: Config, secrets: list):
    """원장과 그래프 체크포인트를 함께 연다. PostgreSQL로 전환했다면 연결 실패 시 SQLite로 몰래 돌아가지 않는다."""
    if cfg.pg_pointer.exists():
        from . import pg  # 전환한 경우에만 필요한 패키지
        async with pg.open_stores(pg.read_pointer(cfg), secrets) as stores:
            yield stores
        return
    # 체크포인트는 원장과 다른 파일에 둔다. 저장기는 쓰기 트랜잭션을 연 채 await하므로 같은 파일을 쓰면
    # 동기 원장 트랜잭션이 이벤트 루프를 붙잡는 순간 서로 기다리다 'database is locked'가 된다.
    async with aiosqlite.connect(cfg.checkpoints) as conn:
        await conn.execute("PRAGMA journal_mode=WAL")
        saver = AsyncSqliteSaver(conn)
        await saver.setup()
        yield Ledger(cfg.db, secrets), saver


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config()
    token = cfg.token
    web = WebAuth(token, cfg.port)

    @asynccontextmanager
    async def lifespan(app):
        # 데이터 디렉터리당 서버는 하나. 두 번째 서버가 시작 대조에서 첫 서버의 실행을 정리하는 일을 막는다.
        lock = cfg.lock()  # noqa: F841 — 서버가 끝날 때까지 쥐고 있는다
        if info := upgrade.prepare(cfg):  # 원장의 모양을 바꾸기 전에 사본을 남긴다. 만들지 못하면 켜지 않는다
            print(f"원장을 v{info['from']}에서 v{info['to']}로 바꿉니다. 옛 판은 바뀐 원장을 열 수 없습니다. 바꾸기 전의 사본: {cfg.data / info['backup']}", file=sys.stderr, flush=True)
        async with open_stores(cfg, [token]) as (led, saver):
            mgr = Manager(cfg, led)
            mgr.graph = workflow.build(mgr, saver)
            app.state.led, app.state.mgr = led, mgr
            if problem := mgr.policies.bootstrap():
                print(f"정책을 적용하지 못해 작업을 시작할 수 없습니다: {problem}", file=sys.stderr, flush=True)
            app.state.recovered = mgr.reconcile()
            mgr.clock = asyncio.create_task(mgr.tick())
            app.state.remote = remote = Remote(mgr)
            remote.recover()
            yield
            await remote.shutdown()
            await mgr.shutdown()

    app = FastAPI(title="HackNyang MAO", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(BadTargets)
    async def bad_targets(request, e):
        return JSONResponse({"detail": {"code": "bad_targets", "message": str(e)}}, 409)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("host") not in web.hosts:
            return JSONResponse({"detail": {"code": "bad_host", "message": "허용되지 않은 호스트 이름입니다"}}, 421)
        if b"%00" in request.scope["raw_path"] + request.scope["query_string"]:
            return JSONResponse({"detail": {"code": "bad_request", "message": "잘못된 주소입니다"}}, 400)
        size = request.headers.get("content-length", "0")
        if "transfer-encoding" in request.headers or not size.isdecimal() or len(size) > 7 or int(size) > MAX_BODY:
            return JSONResponse({"detail": {"code": "too_large", "message": "요청이 너무 큽니다"}}, 413)
        r = await call_next(request)
        r.headers.setdefault("Cache-Control", "no-store")
        r.headers.update({
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                       "connect-src 'self'; font-src 'self'; base-uri 'none'; "
                                       "form-action 'none'; frame-ancestors 'none'"})
        return r

    def bearer(authorization: str | None) -> bool:
        return bool(authorization) and secrets.compare_digest(authorization.encode(), f"Bearer {token}".encode())

    def auth(request: Request):
        if bearer(request.headers.get("authorization")):
            return
        if not web.session_left(request.cookies.get(COOKIE)):
            raise HTTPException(401, {"code": "unauthorized", "message": "인증이 필요합니다"})
        # 쿠키는 브라우저가 자동으로 붙이므로, 변경 요청은 우리 화면에서 보낸 것인지 따로 확인한다.
        if request.method != "GET" and (request.headers.get("origin") != web.origin or "x-hn-web" not in request.headers):
            raise HTTPException(403, {"code": "bad_origin", "message": "다른 출처의 요청입니다"})

    # ── 브라우저 화면과 연결 절차 ──
    tags = {}  # 파일마다 내용의 지문. 서버가 켜진 동안 파일은 바뀌지 않는다

    @app.get("/")
    async def index(request: Request):
        if request.headers["host"] != web.origin.removeprefix("http://"):
            # 웹 호스트 이름은 비밀이다. 인증하지 않은 요청에는 알려 주지 않는다.
            return PlainTextResponse("터미널에서 hnctl web을 실행해 나온 링크로 여세요.\n")
        return FileResponse(WEB / "index.html")

    @app.get("/{name}.{ext}")
    async def asset(name: str, ext: str, request: Request):
        """저장해 두되 쓸 때마다 바뀌었는지 묻게 한다. 그대로면 본문 없이 304로 답한다. 공개된 파일뿐이라 저장해도 새는 것이 없다."""
        if f"{name}.{ext}" not in ASSETS:
            raise HTTPException(404, {"code": "not_found", "message": "없는 파일입니다"})
        path = WEB / ASSETS[f"{name}.{ext}"]
        if path not in tags:
            tags[path] = f'"{hashlib.sha256(path.read_bytes()).hexdigest()[:32]}"'
        keep = {"Cache-Control": "no-cache", "ETag": tags[path]}
        if tags[path] in request.headers.get("if-none-match", ""):
            return Response(status_code=304, headers=keep)
        return FileResponse(path, headers=keep)

    @app.get("/identity")
    async def identity(nonce: str = Query(min_length=32, max_length=64)):
        """CLI가 토큰을 보내기 전에, 이 포트의 서버가 같은 토큰을 아는지 확인한다.

        포트를 함께 서명하므로 다른 포트의 가짜 서버가 진짜 서버의 답을 받아다 쓸 수 없다.
        """
        return {"proof": sign(token, "identity", f"{nonce}:{cfg.port}")}

    @app.post("/web/links", status_code=201)
    async def web_link(authorization: str | None = Header(default=None)):
        if not bearer(authorization):  # 브라우저 세션으로 새 세션을 늘릴 수는 없다
            raise HTTPException(401, {"code": "unauthorized", "message": "인증이 필요합니다"})
        return {"url": web.origin + "/", "code": web.issue_code()}

    @app.post("/web/session", status_code=204)
    async def web_session(body: CodeBody, request: Request):
        cookie = web.redeem(body.code) if request.headers.get("origin") == web.origin else None
        if not cookie:
            raise HTTPException(401, {"code": "bad_code", "message": "이미 썼거나 만료된 링크입니다"})
        r = Response(status_code=204)
        r.set_cookie(COOKIE, cookie, max_age=SESSION_TTL, httponly=True, samesite="strict", path="/")
        return r

    @contextmanager
    def errors():
        """도메인 오류를 구분되는 HTTP 오류로 바꾼다."""
        try:
            yield
        except BadTargets:
            raise  # 까닭을 담아 409로 답한다(bad_targets)
        except KeyError:
            raise HTTPException(404, {"code": "not_found", "message": "대상을 찾을 수 없습니다"})
        except Conflict as e:
            raise HTTPException(409, {"code": "invalid_transition", "message": str(e)})
        except Stale as e:
            raise HTTPException(410, {"code": "stale_approval", "message": str(e)})
        except LiveNotReady as e:
            raise HTTPException(412, {"code": "live_not_ready", "message": str(e)})
        except NotReady as e:
            raise HTTPException(412, {"code": "remote_not_ready", "message": str(e)})
        except PolicyError as e:
            raise HTTPException(409, {"code": "policy_invalid", "message": str(e)})
        except (GitError, OSError) as e:
            raise HTTPException(409, {"code": "target_unavailable", "message": f"대상 저장소를 읽을 수 없습니다: {e}"})
        except SandboxUnavailable as e:
            raise HTTPException(503, {"code": "sandbox_unavailable", "message": f"격리 환경을 쓸 수 없습니다: {e}"})

    def call(fn, *args):
        with errors():
            return fn(*args)

    async def acall(fn, *args):
        with errors():
            return await fn(*args)

    def approvals_of(led, task_id, only_pending):
        rows = led.all("SELECT * FROM approvals WHERE task_id=? " + ("AND state='pending' " if only_pending else "")
                       + "ORDER BY created_at", task_id)
        return [{**dict(r), "summary": json.loads(r["summary"])} for r in rows]

    def view(led, task_id):
        t = led.task(task_id)
        if t is None:
            raise HTTPException(404, {"code": "not_found", "message": "작업을 찾을 수 없습니다"})
        try:
            now_hash = app.state.mgr.policies.effective(t["target"]).hash
        except (PolicyError, KeyError):
            now_hash = None
        goal = app.state.mgr.goals.view(t)
        if goal and goal.get("items"):  # 목표 화면 하나에서 나눠 맡은 일의 승인까지 볼 수 있게
            goal["asks"] = [{**a, "item": i["id"]} for i in goal["items"] if i["state"] == "asking" for a in approvals_of(led, i["task"], True)]
        w, aps = worker_of(t), led.all("SELECT kind, step, created_at, decided_at FROM approvals WHERE task_id=?", task_id)
        return {**dict(t), "live": bool(t["live"]), "worker": w.key, "worker_title": w.title, "billing": w.billing, "mode": app.state.mgr.mode(t), "policy_current": t["policy_hash"] in (None, now_hash), "attempt": led.attempt(task_id), "order": order(led, t),
                "last_seq": led.one("SELECT COALESCE(MAX(seq),0) FROM events WHERE task_id=?", task_id)[0],
                "pending_approvals": approvals_of(led, task_id, True), "usage": led.usage(task_id),
                "metrics": audit.metrics(led, task_id), "goal": goal, "leftover": t["state"] == "failed" and not t["goal_id"] and app.state.mgr.worktree(task_id).exists(), "budget": app.state.mgr.budget_view(t),
                "steps": [{**dict(r), "wait_s": audit.waited(aps, r["step"], r["started_at"], r["ended_at"]) if r["ended_at"] else None,
                           "result": json.loads(r["result"]) if r["result"] else None} for r in led.all(
                    "SELECT step,round,status,tree,session_id,worker,attempt,started_at,ended_at,result FROM step_runs "
                    "WHERE task_id=? ORDER BY started_at", task_id)],
                "side_effects": [dict(r) for r in led.all("SELECT key,status,result FROM side_effects WHERE task_id=?",
                                                          task_id)]}

    @app.post("/tasks", status_code=201, dependencies=[Depends(auth)])
    async def start(body: StartBody, idempotency_key: str | None = Header(default=None, min_length=8, max_length=100)):
        task_id = call(app.state.mgr.start, body.target, body.task, body.live, idempotency_key, body.worker, body.split)
        return view(app.state.led, task_id)

    @app.get("/targets", dependencies=[Depends(auth)])
    async def targets():
        rows = app.state.led.all("SELECT target, state, COUNT(*) AS n FROM tasks WHERE goal_id IS NULL GROUP BY target, state")
        return {"live_enabled": cfg.live, "targets": [
            {"name": name, "problem": (problem := cfg.target_problem(name, t)), "repo": None if problem else Path(t["repo"]).name, "protected": [] if problem else t.get("protected", []),
             "states": {r["state"]: r["n"] for r in rows if r["target"] == name}} for name, t in cfg.targets().items()]}

    @app.get("/workers", dependencies=[Depends(auth)])
    async def workers():
        return app.state.mgr.worker_status()

    @app.get("/board", dependencies=[Depends(auth)])
    async def board():
        return audit.board(app.state.led)

    @app.get("/notice", dependencies=[Depends(auth)])
    async def notice():
        """새 판으로 바꾸며 한 번 알릴 것. 없으면 null."""
        return upgrade.notice(cfg)

    @app.post("/notice/seen", status_code=204, dependencies=[Depends(auth)])
    async def notice_seen():
        upgrade.seen(cfg)

    # ── 정책: 조회와 예상 판정은 누구나(인증 후), 적용과 복귀는 서버 컴퓨터의 CLI에서만. 내용은 요청으로 받지 않는다 ──
    @app.get("/policy", dependencies=[Depends(auth)])
    async def policy():
        return app.state.mgr.policies.overview()

    @app.get("/policy/projects/{target}", dependencies=[Depends(auth)])
    async def policy_of(target: str):
        store = app.state.mgr.policies
        eff = call(store.effective, target)
        body = {k: v for k, v in eff.body.items() if k != "repo"}
        return {"version": eff.version, "hash": eff.hash, **body, "expired": store.expired(target)}

    @app.post("/policy/explain", dependencies=[Depends(auth)])
    async def policy_explain(body: ExplainBody):
        return call(app.state.mgr.explain, body.target, body.path, body.text)

    def owner(authorization: str | None = Header(default=None)):
        if not bearer(authorization):
            raise HTTPException(403, {"code": "cli_only", "message": "이 조작은 터미널의 hnctl로만 할 수 있습니다"})

    @app.post("/policy/apply", dependencies=[Depends(auth), Depends(owner)])
    async def policy_apply():
        return {"n": call(app.state.mgr.policies.apply), **app.state.mgr.policies.overview()}

    @app.post("/policy/rollback", dependencies=[Depends(auth), Depends(owner)])
    async def policy_rollback(body: RollbackBody):
        return {"n": call(app.state.mgr.policies.rollback, body.n), **app.state.mgr.policies.overview()}

    @app.get("/tasks", dependencies=[Depends(auth)])
    async def tasks(target: str, limit: int = Query(default=50, ge=1, le=200)):
        return [{**dict(r), "live": bool(r["live"])} for r in app.state.led.all(
            "SELECT id,target,prompt,live,worker,state,reason,resume_at,step,created_at,updated_at FROM tasks WHERE target=? AND goal_id IS NULL "
            "ORDER BY created_at DESC LIMIT ?", target, limit)]

    @app.get("/tasks/{task_id}", dependencies=[Depends(auth)])
    async def status(task_id: str):
        return view(app.state.led, task_id)

    @app.get("/tasks/{task_id}/approvals", dependencies=[Depends(auth)])
    async def approvals(task_id: str, all: bool = False):
        view(app.state.led, task_id)
        return approvals_of(app.state.led, task_id, not all)

    @app.get("/tasks/{task_id}/events", dependencies=[Depends(auth)])
    async def events(task_id: str, after_seq: int = 0):
        view(app.state.led, task_id)
        out = []
        while rows := app.state.led.events_after(task_id, out[-1]["seq"] if out else after_seq):
            out += rows
        return out

    @app.get("/tasks/{task_id}/evidence", dependencies=[Depends(auth)])
    async def evidence(task_id: str):
        view(app.state.led, task_id)
        return call(audit.status, app.state.mgr, task_id)

    @app.post("/tasks/{task_id}/verify", status_code=201, dependencies=[Depends(auth)])
    async def verify(task_id: str, body: ResumeBody | None = None):
        return view(app.state.led, call(app.state.mgr.verify, task_id, bool(body and body.live), body and body.worker))

    @app.post("/calls/{call_id}/settle", dependencies=[Depends(auth), Depends(owner)])
    async def settle(call_id: str, body: SettleBody):
        return view(app.state.led, call(app.state.mgr.settle, call_id, body.usd))

    # ── 원격 빌드: 계획은 외부 호출이 없고, 승인해야 보낸다 ──
    @app.get("/tasks/{task_id}/remote", dependencies=[Depends(auth)])
    async def remote_list(task_id: str):
        view(app.state.led, task_id)
        return call(app.state.remote.list, task_id)

    @app.post("/tasks/{task_id}/remote", status_code=201, dependencies=[Depends(auth)])
    async def remote_plan(task_id: str, body: RemoteBody):
        return call(app.state.remote.plan, task_id, body.profile)

    @app.post("/remote/{run_id}/{action}", dependencies=[Depends(auth)])
    async def remote_act(run_id: str, action: Literal["approve", "cancel", "check", "abandon"]):
        return call(getattr(app.state.remote, action), run_id)

    @app.post("/tasks/{task_id}/pause", dependencies=[Depends(auth)])
    async def pause(task_id: str):
        await acall(app.state.mgr.pause, task_id)
        return view(app.state.led, task_id)

    @app.post("/tasks/{task_id}/resume", dependencies=[Depends(auth)])
    async def resume(task_id: str, body: ContinueBody | None = None):
        call(app.state.mgr.resume, task_id, bool(body and body.live), body and body.worker, bool(body and body.partial))
        return view(app.state.led, task_id)

    @app.post("/tasks/{task_id}/cancel", dependencies=[Depends(auth)])
    async def cancel(task_id: str):
        await acall(app.state.mgr.cancel, task_id)
        return view(app.state.led, task_id)

    @app.post("/tasks/{task_id}/clean", dependencies=[Depends(auth)])
    async def clean(task_id: str):
        call(app.state.mgr.clean, task_id)
        return view(app.state.led, task_id)

    @app.post("/approvals/{request_id}/approve", dependencies=[Depends(auth)])
    async def approve(request_id: str):
        return call(app.state.mgr.decide, request_id, True, "")

    @app.post("/approvals/{request_id}/deny", dependencies=[Depends(auth)])
    async def deny(request_id: str, body: DenyBody | None = None):
        return call(app.state.mgr.decide, request_id, False, body.reason if body else "")

    @app.post("/approvals/{request_id}/rework", dependencies=[Depends(auth)])
    async def rework(request_id: str, body: ReworkBody):
        return call(app.state.mgr.decide, request_id, False, body.reason, True)

    # ── 실시간 ──
    async def subscribe(ws: WebSocket, known: bool, send):
        """인증을 확인하고 send(gone)가 끝나거나 세션이 끝날 때까지 보낸다. 연결이 아직 살아 있으면 True."""
        left = None  # 토큰 연결은 기한이 없고, 브라우저 연결은 세션이 끝날 때 함께 끊는다
        allowed = ws.headers.get("host") in web.hosts
        if allowed and not bearer(ws.headers.get("authorization")):
            left = web.session_left(ws.cookies.get(COOKIE))
            allowed = left > 0 and ws.headers.get("origin") == web.origin
        if not allowed or not known:
            await ws.close(code=1008)  # 수락 전 종료 → 핸드셰이크가 403으로 거부된다
            return False
        await ws.accept()
        # 클라이언트는 아무것도 보내지 않는다. 무엇이든 오면(끊김 포함) 구독을 끝내 좀비 연결을 남기지 않는다.
        gone = asyncio.create_task(ws.receive())
        try:
            await asyncio.wait_for(send(gone), left)
        except (TimeoutError, WebSocketDisconnect, RuntimeError):
            pass  # 세션 만료 또는 보내는 도중 끊김. 다시 연결하면 이어진다
        finally:
            gone.cancel()
        return ws.application_state == WebSocketState.CONNECTED and ws.client_state == WebSocketState.CONNECTED

    async def woken(changed, gone) -> bool:
        """원장이 바뀌면 True, 상대가 끊으면 False."""
        waiting = asyncio.create_task(changed.wait())
        try:
            await asyncio.wait({waiting, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiting.cancel()
        return not gone.done()

    @app.websocket("/tasks/{task_id}/events")
    async def stream(ws: WebSocket, task_id: str, after_seq: int = 0):
        led = app.state.led

        async def send(gone):
            seq = after_seq
            while True:
                changed = led.changed  # 조회 전에 잡아 두어야 조회와 대기 사이의 이벤트를 놓치지 않는다
                rows = led.events_after(task_id, seq)
                for row in rows:
                    await ws.send_json(row)
                    seq = row["seq"]
                if not rows and (led.task(task_id)["state"] in TERMINAL or not await woken(changed, gone)):
                    return

        if await subscribe(ws, led.task(task_id) is not None, send):
            await ws.close(code=1000 if led.task(task_id)["state"] in TERMINAL else 4401)

    @app.websocket("/events")
    async def office(ws: WebSocket):
        """모든 작업의 소식(feed.py). 이어받기 위치가 없다: 다시 이으면 지금 모습부터 새로 보낸다."""
        feed = Feed(app.state.led)

        async def send(gone):
            while True:
                changed = app.state.led.changed
                if news := feed.read():
                    await ws.send_json(news)
                if not await woken(changed, gone):
                    return
                await asyncio.sleep(0.1)  # 몰려 오는 기록은 모아서 한 번에 읽는다

        if await subscribe(ws, True, send):
            await ws.close(code=4401)

    return app


def main():
    cfg = Config()
    # 호스트는 고정. 외부 인터페이스에 바인딩하는 옵션은 두지 않는다.
    uvicorn.run(create_app(cfg), host="127.0.0.1", port=cfg.port, log_level="warning")


if __name__ == "__main__":
    main()
