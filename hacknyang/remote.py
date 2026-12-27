"""원격 Windows 빌드. 확정한 커밋 하나를, 허용된 저장소의 검증된 워크플로로, 사람의 승인 뒤에 한 번만 요청하고 끝까지 추적한다.

계획 → (사람 승인) → 보내기 전 확인 → 의도 기록 → 요청 → 요청 ID로 외부 실행과 연결 → 추적 → 산출물 검증
답을 받지 못하면 다시 보내지 않고 요청 ID로 찾아본다. 찾지 못하면 '미확인'으로 멈춘다.
"""
import asyncio
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import stat
import tomllib
import uuid
import zipfile
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .config import ROOT
from .ledger import Conflict, now
from .manager import crashpoint
from .remote_providers import RANK, GitHub, Gone, Lost, Mock, Refused, title

DRAFT = ROOT / "remote" / "hn-build.yml"
MAX_FILES, MAX_BYTES = 200, 200 * 1024 * 1024
TRACKED = ("sending", "running", "cancel_requested", "collecting")  # 외부에 실행이 있을 수 있어 계속 추적하는 상태
OPEN = ("planned", "checking", *TRACKED, "unknown")
SENDS = ["요청 ID", "저장소 이름", "빌드할 커밋 SHA", "빌드 프로필 이름", "워크플로 브랜치 이름"]
NEVER = ["소스 코드와 커밋(엔진은 push하지 않음)", "요구사항과 모델 대화", "로컬 경로와 로그", "키와 토큰"]
SHA = r"^[0-9a-f]{40}$"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")


class NotReady(Exception):
    """실제 연결의 조건이 갖춰지지 않음. 모의로 바꾸지 않고 거절한다."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class RemoteTarget(Strict):
    provider: Literal["mock", "github"]
    repo: str = Field(pattern=r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
    workflow: str = Field(pattern=r"^[a-z0-9-]{1,60}\.yml$")
    workflow_ref: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
    profiles: list[str]


class Profile(Strict):
    runner: Literal["windows-latest"]
    outputs: list[str] = Field(min_length=1)


class Connection(Strict):
    approved_by: str = Field(min_length=1, max_length=100)
    on: date
    token_file: str


class RemoteConfig(Strict):
    schema_: Literal[1] = Field(alias="schema")
    target: dict[str, RemoteTarget] = {}
    profile: dict[str, Profile] = {}
    connection: Connection | None = None


class Workflow(Strict):
    path: str
    ref: str
    blob: str = Field(pattern=SHA)


class Evidence(Strict):
    outputs: list[str]
    require: list[Literal["commit", "run", "build", "test", "files", "hashes"]]


class Contract(Strict):
    """외부로 나가는 요청의 전부. 여기 없는 값은 보내지 않는다."""
    schema_: Literal[1] = Field(1, alias="schema")
    request_id: str = Field(pattern=r"^hnr-[0-9a-f]{32}$")
    task: str
    step: Literal["remote_build"] = "remote_build"
    attempt: int = Field(ge=1)
    repo: str
    commit: str = Field(pattern=SHA)
    tree: str = Field(pattern=SHA)
    workflow: Workflow
    profile: str
    runner: str
    timeout_min: int = Field(ge=1, le=15)
    policy_version: str
    policy_hash: str
    evidence: Evidence


class File(Strict):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Runner(Strict):
    os: str = Field(max_length=200)
    image: str = Field(max_length=200)
    dotnet: str = Field(max_length=100)


class Result(Strict):
    """워크플로가 돌려주는 result.json."""
    schema_: Literal[1] = Field(alias="schema")
    request_id: str
    repository: str
    commit: str
    profile: str
    run_id: int
    run_attempt: int
    runner: Runner
    build_exit: int
    test_exit: int | None
    files: list[File] = Field(max_length=MAX_FILES)
    signed: Literal[False]  # 서명은 선택하지 않았다. 서명했다는 결과는 받아들이지 않는다


BROKEN = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, ValueError, EOFError, OSError, RuntimeError, NotImplementedError)


class Mismatch(Exception):
    """결과가 요청한 실행의 것이 아니거나 훼손되었다."""


def workflow_blob() -> str:
    """검증한 워크플로의 Git blob SHA. 원격 저장소의 파일이 이것과 같아야 한다."""
    body = DRAFT.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest()


def unpack(raw: bytes, dest: Path, contract: dict, run: dict) -> dict:
    """산출물을 빈 격리 폴더에 풀고 계약과 대조한다. 실행하지 않으며 실행 권한도 주지 않는다."""
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
        infos = [i for i in z.infolist() if not i.is_dir()]
    except BROKEN:
        raise Mismatch("산출물이 올바른 zip이 아닙니다")
    if len(infos) > MAX_FILES + 1 or sum(i.file_size for i in infos) > MAX_BYTES:
        raise Mismatch("산출물이 너무 많거나 큽니다")
    names = [i.filename for i in infos]
    for i in infos:
        base = i.filename.removeprefix("files/")
        if i.filename != "result.json" and (base == i.filename or not NAME.fullmatch(base)) or stat.S_ISLNK(i.external_attr >> 16):
            raise Mismatch(f"허용하지 않는 경로가 들어 있습니다: {i.filename[:80]!r}")
    if len(set(names)) != len(names) or "result.json" not in names or "files/result.json" in names:
        raise Mismatch("result.json이 없거나 이름이 겹칩니다")

    def read(name, limit):
        with z.open(name) as f:  # 적힌 크기를 믿지 않고 실제로 풀리는 양을 제한한다
            data = f.read(limit + 1)
        if len(data) > limit:
            raise Mismatch(f"{name}이 적힌 크기보다 큽니다")
        return data
    try:
        body = read("result.json", 1024 * 1024)
        r = Result.model_validate_json(body)
    except ValidationError as e:
        raise Mismatch(f"result.json이 약속한 형식이 아닙니다: {e.errors()[0]['loc']}")
    except BROKEN as e:
        raise Mismatch(f"산출물을 풀 수 없습니다: {type(e).__name__}")
    want = {"request_id": contract["request_id"], "repository": contract["repo"], "commit": contract["commit"], "profile": contract["profile"],
            "run_id": int(run["id"]), "run_attempt": run["attempt"]}
    if bad := [k for k, v in want.items() if getattr(r, k) != v]:
        raise Mismatch(f"다른 실행의 결과입니다({', '.join(bad)})")
    listed = {f.name: f for f in r.files}
    if len(listed) != len(r.files) or {f"files/{n}" for n in listed} != set(names) - {"result.json"}:
        raise Mismatch("산출물 목록과 실제 파일이 다릅니다")
    if r.build_exit == 0 and (missing := set(contract["evidence"]["outputs"]) - set(listed)):
        raise Mismatch(f"필요한 산출물이 없습니다: {', '.join(sorted(missing))}")
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(mode=0o700, parents=True)
    for name in names:
        try:
            data = body if name == "result.json" else read(name, MAX_BYTES)
        except BROKEN as e:
            raise Mismatch(f"산출물을 풀 수 없습니다: {type(e).__name__}")
        base = name.removeprefix("files/")
        if name != "result.json" and (len(data), hashlib.sha256(data).hexdigest()) != (listed[base].size, listed[base].sha256):
            raise Mismatch(f"{base}의 크기나 해시가 다릅니다")
        fd = os.open(dest / base, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    return {**r.model_dump(by_alias=True), "result_sha256": hashlib.sha256(body).hexdigest()}


class Remote:
    def __init__(self, mgr):
        self.mgr, self.cfg, self.led = mgr, mgr.cfg, mgr.led
        self.jobs: dict[str, asyncio.Task] = {}

    # ── 설정과 공급자 ──
    def config(self) -> RemoteConfig:
        try:
            return RemoteConfig.model_validate(tomllib.loads(self.cfg.remote_file.read_text()))
        except FileNotFoundError:
            return RemoteConfig(schema=1)
        except (tomllib.TOMLDecodeError, ValidationError) as e:
            raise NotReady(f"remote.toml을 읽을 수 없습니다: {str(e)[:300]}")

    def mode(self, provider) -> str:
        return "mock" if provider == "mock" else "stub" if self.cfg.remote_stub else "live"

    def provider(self, name):
        if name == "mock":
            return Mock(self.cfg.data / "remote-mock.json", self.cfg.remote_scenario)
        if self.cfg.remote_stub:  # 루프백 대역. 실제 토큰 파일을 읽지 않는다
            return GitHub("stub-no-real-token", self.cfg.remote_stub, "stub")
        conn = self.config().connection
        if conn is None or not self.cfg.remote_live:
            raise NotReady("실제 원격 연결이 승인되지 않았습니다. 사용자가 저장소, 보낼 내용, 권한, 비용 범위를 승인해 remote.toml의 [connection]에 적고 "
                           "서버를 HN_REMOTE=1로 시작해야 합니다")
        path = Path(conn.token_file).expanduser()
        try:
            st = path.stat()
        except OSError:
            raise NotReady(f"전용 토큰 파일이 없습니다: {path}")
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
            raise NotReady("토큰 파일은 본인 소유의 0600이어야 합니다")
        token = path.read_text().strip()
        if not token:  # 빈 값을 비밀값으로 등록하면 원장의 모든 글자 사이가 지워진다
            raise NotReady(f"전용 토큰 파일이 비어 있습니다: {path}")
        if token not in self.led.secrets:
            self.led.secrets.append(token)
        return GitHub(token)

    # ── 조회 ──
    def row(self, rid):
        r = self.led.one("SELECT * FROM remote_runs WHERE id=?", rid)
        if r is None:
            raise KeyError(rid)
        return r

    def view(self, r) -> dict:
        d = {**dict(r), "contract": json.loads(r["contract"]), "result": json.loads(r["result"]) if r["result"] else None}
        c = d["contract"]
        d["sends"], d["never"], d["resources"] = SENDS, NEVER, f"{c['runner']} 1대, 최대 {c['timeout_min']}분. 과금 여부는 저장소의 요금제에 따라 다름"
        d["permissions"] = "Actions 읽기·쓰기, Contents 읽기 (전용 저장소 하나)"
        return d

    def list(self, task_id) -> dict:
        task = self.led.task(task_id)
        t = self.config().target.get(task["target"])
        return {"available": bool(t) and task["state"] == "succeeded" and not task["goal_id"], "profiles": t.profiles if t else [], "mode": self.mode(t.provider) if t else None,
                "runs": [self.view(r) for r in self.led.all("SELECT * FROM remote_runs WHERE task_id=? ORDER BY created_at DESC", task_id)]}

    # ── 조작 ──
    def plan(self, task_id, profile) -> dict:
        """보낼 내용을 만들어 보여 준다. 외부 호출은 없다."""
        task, cfg = self.led.task(task_id), self.config()
        if task is None:
            raise KeyError(task_id)
        if task["goal_id"]:
            raise Conflict("나눠 맡은 일은 따로 보낼 수 없습니다. 모두 합쳐 확정한 목표를 보내세요")
        t = cfg.target.get(task["target"])
        if t is None:
            raise Conflict("이 프로젝트에는 원격 빌드가 설정되어 있지 않습니다")
        if profile not in t.profiles or profile not in cfg.profile:
            raise Conflict(f"허용된 프로필이 아닙니다. 쓸 수 있는 것: {', '.join(t.profiles)}")
        commit, tree = self._current(task_id)
        eff = self.mgr.policies.effective(task["target"])
        if self.led.one(f"SELECT 1 FROM remote_runs WHERE task_id=? AND state IN ({','.join('?' * len(OPEN))})", task_id, *OPEN):
            raise Conflict("아직 끝나지 않은 원격 요청이 있습니다")
        limit = eff.setting("remote_runs_max", 3)
        sent = self.led.one("SELECT COUNT(*) FROM remote_runs WHERE task_id=? AND sent_at IS NOT NULL", task_id)[0]
        if sent >= limit:
            raise Conflict(f"이 작업의 원격 실행 한도 {limit}회를 모두 썼습니다")
        p = cfg.profile[profile]
        c = Contract(request_id=f"hnr-{uuid.uuid4().hex}", task=task_id, attempt=sent + 1, repo=t.repo, commit=commit, tree=tree,
                     workflow=Workflow(path=f".github/workflows/{t.workflow}", ref=t.workflow_ref, blob=workflow_blob()), profile=profile, runner=p.runner,
                     timeout_min=eff.setting("remote_timeout_min", 15), policy_version=eff.version, policy_hash=eff.hash,
                     evidence=Evidence(outputs=p.outputs, require=["commit", "run", "build", "test", "files", "hashes"]))
        with self.led.tx() as db:
            db.execute("INSERT INTO remote_runs(id,task_id,provider,mode,state,contract,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                       (c.request_id, task_id, t.provider, self.mode(t.provider), "planned", c.model_dump_json(by_alias=True), now(), now()))
            self.led._event(db, task_id, "engine", "remote_planned", {"request_id": c.request_id, "repo": c.repo, "commit": commit, "profile": profile}, "remote")
        return self.view(self.row(c.request_id))

    def _current(self, task_id) -> tuple[str, str]:
        """확정한 그대로인 결과물만 내보낸다."""
        from . import audit
        e = audit.status(self.mgr, task_id, follow=False)
        items = {i["key"]: i["status"] for i in e["items"]}
        if items.get("result") != "pass" or items["test"] != "pass" or items["approval"] != "pass":
            raise Conflict("확정한 뒤 바뀌지 않은 결과물만 원격으로 빌드할 수 있습니다")
        ap = audit._final(self.led, task_id)
        return self.led.one("SELECT result FROM side_effects WHERE task_id=? AND key='commit'", task_id)["result"], ap["input_hash"]

    def approve(self, rid) -> dict:
        """사람의 원격 실행 승인. 공급자(Claude) 실기 승인과는 별개다."""
        r = self.row(rid)
        if r["state"] != "planned":
            if r["state"] in ("cancelled", "refused", "abandoned"):
                raise Conflict("이미 끝난 요청입니다. 새로 계획하세요")
            return self.view(r)  # 두 번 눌러도 한 번만 보낸다
        c, task = json.loads(r["contract"]), self.led.task(r["task_id"])
        t = self.config().target.get(task["target"])
        if t is None or (t.provider, t.repo, f".github/workflows/{t.workflow}", t.workflow_ref) != (r["provider"], c["repo"], c["workflow"]["path"], c["workflow"]["ref"]) \
                or c["workflow"]["blob"] != workflow_blob() or self.mgr.policies.effective(task["target"]).hash != c["policy_hash"] or self._current(task["id"])[0] != c["commit"]:
            self._set(rid, ("planned",), "cancelled", "outdated")
            raise Conflict("계획한 뒤 설정, 정책, 워크플로 또는 결과물이 바뀌었습니다. 새로 계획하세요")
        provider = self.provider(r["provider"])  # 준비되지 않았으면 여기서 거절하고 계획은 그대로 둔다
        if self.mode(r["provider"]) != r["mode"]:
            raise NotReady("계획할 때와 연결 방식이 다릅니다. 새로 계획하세요")
        if not self._set(rid, ("planned",), "checking", approved_at=now()):
            return self.view(self.row(rid))
        self._spawn(rid, self._send(rid, provider, c))
        return self.view(self.row(rid))

    def cancel(self, rid) -> dict:
        r = self.row(rid)
        if r["state"] == "planned":
            self._set(rid, ("planned",), "cancelled", "user_cancel")
        elif r["state"] == "running":
            # 요청한 것과 원격이 실제로 멈춘 것은 다르다. 확인될 때까지 '취소 요청함'으로 둔다
            self._set(rid, ("running",), "cancel_requested", "user_cancel", cancel_requested_at=now())
        elif r["state"] != "cancel_requested":
            raise Conflict({"unknown": "외부 실행을 확인하지 못해 취소를 요청할 수 없습니다. 다시 찾아보거나 저장소에서 직접 확인하세요",
                            "sending": "보낸 요청의 실행을 찾는 중입니다. 잠시 뒤 다시 시도하세요",
                            "checking": "보내기 직전입니다. 잠시 뒤 다시 시도하세요"}.get(r["state"], "이미 끝난 요청입니다"))
        return self.view(self.row(rid))

    def check(self, rid) -> dict:
        """미확인 요청을 다시 찾아본다. 다시 보내지는 않는다."""
        r = self.row(rid)
        if r["state"] != "unknown":
            raise Conflict("미확인 상태의 요청만 다시 찾을 수 있습니다")
        provider = self.provider(r["provider"])
        self._set(rid, ("unknown",), "sending", "recheck")
        self._spawn(rid, self._link(rid, provider))
        return self.view(self.row(rid))

    def abandon(self, rid) -> dict:
        """사람이 외부에서 직접 확인하고 미확인 요청을 닫는다. 외부 기록은 건드리지 않는다."""
        if not self._set(rid, ("unknown",), "abandoned", "user_abandoned"):
            self.row(rid)
            raise Conflict("미확인 상태의 요청만 닫을 수 있습니다")
        return self.view(self.row(rid))

    # ── 실행과 추적 ──
    def _set(self, rid, frm, to, reason=None, **cols) -> bool:
        """상태 전이와 이벤트를 한 트랜잭션으로. 지금 상태가 frm이 아니면 아무것도 하지 않는다."""
        with self.led.tx() as db:
            r = db.execute("SELECT task_id, state FROM remote_runs WHERE id=?", (rid,)).fetchone()
            if r is None or r["state"] not in frm:
                return False
            names = {"state": to, "reason": reason, "updated_at": now(), **cols}
            db.execute(f"UPDATE remote_runs SET {','.join(f'{k}=?' for k in names)} WHERE id=?", (*names.values(), rid))
            self.led._event(db, r["task_id"], "engine", "remote_state", {"request_id": rid, "from": r["state"], "to": to, "reason": reason,
                            **{k: v for k, v in cols.items() if k in ("external_id", "external_attempt", "detail")}}, "remote")
        return True

    def _spawn(self, rid, coro):
        async def guarded():
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception as e:  # 모르는 오류에서도 외부 실행이 있을 수 있으면 잃어버리지 않는다
                self._set(rid, TRACKED, "unknown", "internal_error", detail=self.led.redact(repr(e))[:300])
                self._set(rid, ("checking",), "refused", "internal_error", detail=self.led.redact(repr(e))[:300])
        job = self.jobs[rid] = asyncio.create_task(guarded())
        job.add_done_callback(lambda j: self.jobs.get(rid) is j and self.jobs.pop(rid))

    def recover(self):
        """서버 시작 시: 보내기 전이었으면 계획으로 되돌리고, 보냈을 수 있으면 찾아서 이어 추적한다. 다시 보내지 않는다."""
        for r in self.led.all("SELECT * FROM remote_runs WHERE state='checking'"):
            self._set(r["id"], ("checking",), "planned", "server_restart")  # 보낼 의도를 적기 전이라 외부에는 아무것도 없다
        for r in self.led.all(f"SELECT * FROM remote_runs WHERE state IN ({','.join('?' * len(TRACKED))})", *TRACKED):
            try:
                provider = self.provider(r["provider"])
            except NotReady as e:
                self._set(r["id"], TRACKED, "unknown", "not_connected", detail=str(e)[:300])
                continue
            self._spawn(r["id"], self._track(r["id"], provider) if r["external_id"] else self._link(r["id"], provider))

    async def shutdown(self):
        jobs = list(self.jobs.values())
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    async def _send(self, rid, provider, c):
        try:
            workflow_commit = await asyncio.to_thread(provider.preflight, c)
        except Refused as e:
            return self._set(rid, ("checking",), "refused", "preflight", detail=str(e)[:300], ended_at=now())
        crashpoint("remote_before_intent")
        self._set(rid, ("checking",), "sending", sent_at=now(), workflow_commit=workflow_commit)  # 의도를 먼저 적는다
        crashpoint("remote_before_send")
        try:
            await asyncio.to_thread(provider.dispatch, c)
        except Refused as e:
            return self._set(rid, ("sending",), "refused", "provider_refused", detail=str(e)[:300], ended_at=now())
        except Lost as e:
            self.led.event(c["task"], "engine", "remote_lost", {"request_id": rid, "note": f"응답을 받지 못함({e}). 다시 보내지 않고 요청 ID로 찾습니다"}, "remote")
        crashpoint("remote_after_send")
        await self._link(rid, provider)

    async def _link(self, rid, provider):
        """요청 ID가 적힌 외부 실행을 찾아 연결한다. 하나로 정해지지 않으면 미확인으로 멈춘다."""
        r = self.row(rid)
        c = json.loads(r["contract"])
        for n in range(self.cfg.remote_lookups):
            if n:
                await asyncio.sleep(self.cfg.remote_poll)
            try:
                runs = await asyncio.to_thread(provider.find, c, r["sent_at"])
            except (httpx.HTTPError, Gone, KeyError, ValueError):
                continue
            if len(runs) > 1:
                return self._set(rid, ("sending",), "unknown", "ambiguous", detail=f"같은 요청 ID의 실행이 {len(runs)}개입니다: {', '.join(x['id'] for x in runs)}")
            if runs:
                if bad := self._foreign(r, c, runs[0]):
                    return self._set(rid, ("sending",), "rejected", "wrong_run", detail=bad, external_id=runs[0]["id"], ended_at=now())
                if self._set(rid, ("sending",), "running", external_id=runs[0]["id"], external_attempt=runs[0]["attempt"], external_status=runs[0]["status"],
                             conclusion=runs[0]["conclusion"]):  # 이미 끝난 실행을 찾을 수도 있다
                    await self._track(rid, provider)
                return
        self._set(rid, ("sending",), "unknown", "not_found", detail="요청 ID로 외부 실행을 찾지 못했습니다. 실행이 생겼는지 알 수 없어 다시 보내지 않습니다")

    @staticmethod
    def _foreign(r, c, run) -> str | None:
        """워크플로가 실행된 참조와 저장소가 보내기 전에 확인한 것과 같은지."""
        want = {"repo": c["repo"], "path": c["workflow"]["path"], "head_sha": r["workflow_commit"], "title": title(c["request_id"]), "event": "workflow_dispatch"}
        bad = [k for k, v in want.items() if run[k] != v]
        return f"외부 실행의 {', '.join(bad)}이(가) 계약과 다릅니다" if bad else None

    async def _track(self, rid, provider):
        asked, quiet, refused = False, False, False
        while True:
            r = self.row(rid)
            if r["state"] not in TRACKED:
                return
            c = json.loads(r["contract"])
            over = datetime.now(timezone.utc) > datetime.fromisoformat(r["sent_at"]) + timedelta(minutes=c["timeout_min"] + 5)
            if over and self._set(rid, ("running",), "cancel_requested", "time_limit", cancel_requested_at=now()):
                continue
            try:
                if r["state"] == "cancel_requested" and not asked:
                    try:
                        await asyncio.to_thread(provider.cancel, c, r["external_id"])  # 취소는 여러 번 요청해도 결과가 같다
                        asked = True
                    except httpx.HTTPError as e:  # 취소가 안 되어도 상태는 계속 읽는다. 그 사이 끝났을 수 있다
                        if not refused:
                            self.led.event(r["task_id"], "engine", "remote_unreachable", {"request_id": rid, "note": f"취소를 요청하지 못해 다시 시도합니다({type(e).__name__})"}, "remote")
                        refused = True
                run = await asyncio.to_thread(provider.get, c, r["external_id"])
            except Gone:
                return self._set(rid, TRACKED, "unknown", "record_gone", detail="외부 실행 기록을 찾을 수 없습니다")
            except (httpx.HTTPError, KeyError, ValueError) as e:
                if not quiet:  # 추적이 잠시 끊겨도 같은 실행을 계속 본다
                    self.led.event(r["task_id"], "engine", "remote_unreachable", {"request_id": rid, "note": f"상태를 읽지 못해 다시 시도합니다({type(e).__name__})"}, "remote")
                quiet = True
                await asyncio.sleep(self.cfg.remote_poll)
                continue
            quiet = False
            if bad := self._foreign(r, c, run):
                return self._set(rid, TRACKED, "rejected", "wrong_run", detail=bad, ended_at=now())
            if self.observe(rid, run) == "completed":
                return await self._collect(rid, provider, run)
            await asyncio.sleep(self.cfg.remote_poll)

    def observe(self, rid, run) -> str:
        """외부 상태 하나를 반영한다. 이미 본 것이나 더 오래된 것은 버린다. 돌려주는 값은 지금까지 본 가장 새로운 상태."""
        with self.led.tx() as db:
            r = db.execute("SELECT * FROM remote_runs WHERE id=?", (rid,)).fetchone()
            seen = (r["external_attempt"], RANK[r["external_status"]])
            if (run["attempt"], RANK[run["status"]]) <= seen:
                return r["external_status"]
            db.execute("UPDATE remote_runs SET external_attempt=?, external_status=?, conclusion=?, updated_at=? WHERE id=?",
                       (run["attempt"], run["status"], run["conclusion"], now(), rid))
            self.led._event(db, r["task_id"], "engine", "remote_update", {"request_id": rid, "external_id": run["id"], "attempt": run["attempt"],
                                                                         "status": run["status"], "conclusion": run["conclusion"]}, "remote")
        return run["status"]

    async def _collect(self, rid, provider, run):
        """끝난 실행의 결과를 받아 검증한다. 원격의 성공 표시만으로 통과시키지 않는다."""
        r = self.row(rid)
        conclusion = r["conclusion"]
        if conclusion == "cancelled":
            return self._set(rid, TRACKED, "cancelled", r["reason"] or "cancelled_remotely", ended_at=now())
        if conclusion not in ("success", "failure"):
            return self._set(rid, TRACKED, "failed", f"conclusion_{conclusion}", detail=f"원격 실행이 {conclusion}(으)로 끝났습니다", ended_at=now())
        self._set(rid, ("running", "cancel_requested"), "collecting", r["reason"])
        c = json.loads(r["contract"])
        for n in range(self.cfg.remote_lookups):
            if n:
                await asyncio.sleep(self.cfg.remote_poll)
            try:
                raw = await asyncio.to_thread(provider.result, c, r["external_id"])
                break
            except (httpx.HTTPError, Gone, KeyError, ValueError):
                continue
        else:
            return self._set(rid, TRACKED, "unknown", "download_failed", detail="실행은 끝났지만 결과를 내려받지 못했습니다")
        if raw is None:
            return self._set(rid, TRACKED, "rejected", "no_result", detail="약속한 결과 파일이 없습니다", ended_at=now())
        try:
            got = unpack(raw, self.cfg.data / "remote" / rid, c, {"id": r["external_id"], "attempt": r["external_attempt"]})
        except Mismatch as e:
            shutil.rmtree(self.cfg.data / "remote" / rid, ignore_errors=True)
            return self._set(rid, TRACKED, "rejected", "mismatch", detail=str(e), ended_at=now())
        ok = got["build_exit"] == 0 and got["test_exit"] == 0
        if ok != (conclusion == "success"):
            return self._set(rid, TRACKED, "rejected", "mismatch", detail="원격의 결론과 결과 파일이 서로 다릅니다", ended_at=now())
        why = None if ok else "build_failed" if got["build_exit"] else "test_failed"
        self._set(rid, TRACKED, "passed" if ok else "failed", why, result=self.led.redact(json.dumps(got, ensure_ascii=False)), ended_at=now())


def evidence_item(mgr, task_id, commit) -> dict:
    """STEP 5의 검증 상태에 연결한다. 모의 실행은 근거가 되지 않으며, 보관한 파일이 그대로인지도 매번 확인한다."""
    r = mgr.led.one("SELECT * FROM remote_runs WHERE task_id=? AND state IN ('passed','failed','rejected') ORDER BY ended_at DESC LIMIT 1", task_id)
    if r is None:
        return {"status": "unverified", "note": "원격 빌드와 시험을 하지 않았습니다"}
    where = f"실행 {r['external_id']}"
    if r["mode"] != "live":
        return {"status": "unverified", "note": f"모의 원격 {where}: {'통과' if r['state'] == 'passed' else '실패'}. 실제 Windows에서 확인하지 않았습니다"}
    if json.loads(r["contract"])["commit"] != commit:
        return {"status": "changed", "note": f"{where}은 다른 커밋의 결과입니다"}
    if r["state"] != "passed":
        return {"status": "fail", "note": f"{where}: {r['detail'] or r['reason']}"}
    got, d = json.loads(r["result"]), mgr.cfg.data / "remote" / r["id"]
    want = {"result.json": got["result_sha256"], **{f["name"]: f["sha256"] for f in got["files"]}}
    same = all((d / n).is_file() and hashlib.sha256((d / n).read_bytes()).hexdigest() == h for n, h in want.items())
    return {"status": "pass", "note": f"{where}, {got['runner']['os']}, 산출물 {len(got['files'])}개, 미서명"} if same else \
        {"status": "changed", "note": f"{where}의 보관한 산출물이 바뀌었거나 없습니다"}
