"""실행 원장(기본 SQLite, PostgreSQL은 pg.py가 여는 방법만 바꾼다). 상태 변경과 이벤트를 한 트랜잭션으로 기록하고, 기록 뒤에만 구독자를 깨운다."""
import asyncio
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

MIGRATIONS = [
    """
    CREATE TABLE tasks(
      id TEXT PRIMARY KEY, target TEXT NOT NULL, prompt TEXT NOT NULL, live INTEGER NOT NULL,
      state TEXT NOT NULL, reason TEXT, step TEXT, owner TEXT, base_commit TEXT NOT NULL,
      last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE attempts(
      task_id TEXT NOT NULL REFERENCES tasks(id), n INTEGER NOT NULL, owner TEXT NOT NULL,
      started_at TEXT NOT NULL, ended_at TEXT, outcome TEXT, PRIMARY KEY(task_id, n));
    CREATE TABLE events(
      task_id TEXT NOT NULL REFERENCES tasks(id), seq INTEGER NOT NULL, attempt INTEGER NOT NULL,
      ts TEXT NOT NULL, source TEXT NOT NULL CHECK(source IN ('agent','engine')), kind TEXT NOT NULL,
      step TEXT, data TEXT NOT NULL, UNIQUE(task_id, seq));
    CREATE TABLE approvals(
      id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), attempt INTEGER NOT NULL,
      kind TEXT NOT NULL CHECK(kind IN ('tool','final')), step TEXT, round INTEGER,
      subject TEXT NOT NULL, input_hash TEXT NOT NULL, summary TEXT NOT NULL,
      state TEXT NOT NULL CHECK(state IN ('pending','approved','denied','expired','void')),
      reason TEXT, created_at TEXT NOT NULL, expires_at TEXT, decided_at TEXT);
    CREATE TABLE step_runs(
      task_id TEXT NOT NULL REFERENCES tasks(id), step TEXT NOT NULL, round INTEGER NOT NULL,
      status TEXT NOT NULL CHECK(status IN ('running','done')), session_id TEXT, attempt INTEGER NOT NULL,
      result TEXT, started_at TEXT NOT NULL, ended_at TEXT, PRIMARY KEY(task_id, step, round));
    CREATE TABLE side_effects(
      task_id TEXT NOT NULL REFERENCES tasks(id), key TEXT NOT NULL,
      status TEXT NOT NULL CHECK(status IN ('intended','done')), intent TEXT NOT NULL, result TEXT,
      PRIMARY KEY(task_id, key));
    """,
    # v2: 시험·리뷰가 본 결과물(tree)을 단계 행에 묶고, 같은 시작 요청의 중복을 막는다.
    """
    ALTER TABLE step_runs ADD COLUMN tree TEXT;
    ALTER TABLE tasks ADD COLUMN idem_key TEXT;
    CREATE UNIQUE INDEX tasks_idem_key ON tasks(idem_key);
    """,
    # v3: 적용한 정책의 이력, 작업이 고정한 유효 정책, 승인이 어느 정책에서 났는지.
    """
    CREATE TABLE policies(
      n INTEGER PRIMARY KEY, version TEXT NOT NULL, sha256 TEXT NOT NULL, body TEXT NOT NULL,
      action TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE policy_snapshots(hash TEXT PRIMARY KEY, version TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL);
    ALTER TABLE tasks ADD COLUMN policy_hash TEXT;
    ALTER TABLE tasks ADD COLUMN policy_version TEXT;
    ALTER TABLE approvals ADD COLUMN policy_hash TEXT;
    """,
    # v4: 최종 승인에서 '거절'과 '고쳐서 다시'를 구분한다.
    """
    ALTER TABLE approvals ADD COLUMN action TEXT;
    """,
    # v5: 호출별 예약과 정산(금액은 백만분의 1 USD 정수), 확정한 결과물을 다시 검증하는 작업.
    """
    CREATE TABLE calls(
      id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), target TEXT NOT NULL, step TEXT NOT NULL,
      round INTEGER NOT NULL, attempt INTEGER NOT NULL, session_id TEXT,
      mode TEXT NOT NULL CHECK(mode IN ('live','stub','mock')), reserved INTEGER NOT NULL, total INTEGER, cost INTEGER,
      state TEXT NOT NULL CHECK(state IN ('reserved','settled','unknown','released')), source TEXT, seq INTEGER,
      started_at TEXT NOT NULL, ended_at TEXT);
    CREATE INDEX calls_task ON calls(task_id);
    ALTER TABLE tasks ADD COLUMN verify_of TEXT;
    ALTER TABLE tasks ADD COLUMN origin TEXT;
    """,
    # v6: 원격 실행. 상태는 엔진이 확인한 것이고 external_*과 conclusion은 공급자가 알려 준 그대로다.
    """
    CREATE TABLE remote_runs(
      id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), provider TEXT NOT NULL,
      mode TEXT NOT NULL CHECK(mode IN ('live','stub','mock')),
      state TEXT NOT NULL CHECK(state IN ('planned','checking','sending','running','cancel_requested','collecting',
                                          'unknown','passed','failed','rejected','refused','cancelled','abandoned')),
      contract TEXT NOT NULL, workflow_commit TEXT, external_id TEXT, external_attempt INTEGER, external_status TEXT,
      conclusion TEXT, reason TEXT, detail TEXT, result TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      approved_at TEXT, sent_at TEXT, cancel_requested_at TEXT, ended_at TEXT);
    CREATE INDEX remote_runs_task ON remote_runs(task_id);
    """,
    # v7: 어느 워커였는지(작업·단계·호출), 구독 한도가 풀리면 이어갈 시각, 워커별 한도 상태. tasks.live는 '모의가 아님'으로 남긴다.
    """
    ALTER TABLE tasks ADD COLUMN worker TEXT;
    ALTER TABLE tasks ADD COLUMN resume_at TEXT;
    ALTER TABLE step_runs ADD COLUMN worker TEXT;
    ALTER TABLE calls ADD COLUMN worker TEXT;
    UPDATE tasks SET worker=CASE live WHEN 0 THEN 'mock' ELSE 'claude-api' END;
    UPDATE step_runs SET worker=(SELECT worker FROM tasks WHERE tasks.id=step_runs.task_id);
    UPDATE calls SET worker=CASE mode WHEN 'mock' THEN 'mock' ELSE 'claude-api' END;
    CREATE TABLE worker_limits(
      worker TEXT PRIMARY KEY, until TEXT, detail TEXT NOT NULL, seen_at TEXT NOT NULL);
    """,
    # v8: 큰 목표를 나눠 맡기기. 나눈 일은 goal_id로 목표를 가리키는 작업이다. 한 일을 둘이 동시에 맡거나 끝난 일을 다시 맡는 것은 DB가 막는다.
    """
    ALTER TABLE tasks ADD COLUMN split INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE tasks ADD COLUMN partial INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE tasks ADD COLUMN goal_id TEXT;
    ALTER TABLE tasks ADD COLUMN item TEXT;
    CREATE INDEX tasks_goal ON tasks(goal_id);
    CREATE UNIQUE INDEX tasks_item ON tasks(goal_id, item) WHERE state NOT IN ('failed','cancelled');
    """,
]

ACTIVE = ("queued", "running", "waiting_approval")
TERMINAL = ("succeeded", "cancelled", "failed")
# 웹 토큰의 머리는 다음 eyJ 앞에서 멈춘다. 그러지 않으면 eyJ만 되풀이한 글에서 시간이 길이의 제곱으로 든다
_TOKEN = r"sk-ant-[A-Za-z0-9_\-]{8,}|sk-(?:proj|svcacct|admin)-[A-Za-z0-9_\-]{20,}|eyJ(?:(?!eyJ)[A-Za-z0-9_\-])*+\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}|gh[opsur]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}"
_BEGIN = r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----"
# 줄 사이에 끼는 것: 줄바꿈, 들여쓰기, 주석, 따옴표, diff 표시. JSON 안에서 돌므로 문자열을 끝내는 맨 따옴표(")는 넣지 않는다
_SEP = r"\\{1,2}[nrt]|\\(?:\\\\)?\"|[\s'#*/,;>|+\-→]"
# 줄 앞에 붙는 것: pytest의 E 표시, 파일 읽기 도구의 줄 번호(원문과 JSON 안 모두)
_MARK = r"(?:\\n|(?<=\n))(?:E +| *\d{1,6}(?=\\t|\t|→))"
_GAP = rf"(?:{_MARK}|{_SEP}){{1,80}}+"  # 되돌아가지 않는다(+): 워커가 만든 글로 서버를 붙잡지 못하게
# 지우기: 키처럼 생긴 부분(긴 base64 덩어리와 짧은 마지막 줄)만. 그 밖의 글은 가리지 않는다
_SECRET = re.compile(rf"{_TOKEN}|{_BEGIN}(?:{_GAP}(?:[A-Za-z0-9+/=]{{16,}}|(?:Proc-Type|DEK-Info): [A-Za-z0-9,-]+))+"
                     rf"(?:{_GAP}[A-Za-z0-9+/=]{{1,15}}(?=(?:{_SEP}){{1,80}}-----END))?")
# 막기: 모양이 조금 달라도 걸리게 넓게 본다
_SUSPECT = re.compile(rf"{_TOKEN}|{_BEGIN}[\s\S]{{0,200}}?[A-Za-z0-9+/=]{{16,}}")


class Conflict(Exception):
    """잘못된 상태 전이."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Ledger:
    BEGIN = "BEGIN IMMEDIATE"

    def __init__(self, where, secrets=(), upto=len(MIGRATIONS)):
        self.db = self._open(where)
        self.secrets = [s for s in secrets if s]
        self.changed = asyncio.Event()
        self._migrate(upto)

    # ── DB 종류마다 다른 것은 이 셋과 BEGIN뿐이다. 나머지 SQL은 두 DB가 함께 쓴다 ──
    def _open(self, path):
        db = sqlite3.connect(str(path), isolation_level=None)  # 자동 커밋 + 명시적 BEGIN IMMEDIATE
        db.row_factory = sqlite3.Row
        for pragma in ("journal_mode=WAL", "foreign_keys=ON", "busy_timeout=5000"):
            db.execute(f"PRAGMA {pragma}")
        return db

    def _version(self) -> int:
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def _apply(self, n, sql):
        self.db.executescript(f"BEGIN IMMEDIATE; {sql} PRAGMA user_version={n}; COMMIT;")

    def _migrate(self, upto):
        version = self._version()
        if version > len(MIGRATIONS):
            raise RuntimeError(f"원장 스키마 v{version}은 이 엔진(v{len(MIGRATIONS)})보다 새 버전입니다")
        for n, sql in enumerate(MIGRATIONS[version:upto], start=version + 1):
            self._apply(n, sql)

    @contextmanager
    def tx(self):
        self.db.execute(self.BEGIN)
        try:
            yield self.db
            self.db.execute("COMMIT")
        except BaseException:
            self._undo()
            raise
        # 원장에 기록한 뒤에만 구독자를 깨운다. 구독자는 항상 DB에서 seq 이후를 다시 읽는다.
        ev, self.changed = self.changed, asyncio.Event()
        ev.set()

    def _undo(self):
        """디스크가 차면 COMMIT이 실패하고 거래가 열린 채 남거나, SQLite가 이미 되돌려 놓는다. 어느 쪽이든 다음 거래를 막지 않게 한다."""
        if self.db.in_transaction:
            self.db.execute("ROLLBACK")

    def redact(self, text: str) -> str:
        for s in self.secrets:
            text = text.replace(s, "[REDACTED]")
        return _SECRET.sub("[REDACTED]", text).replace("\x00", "\\x00")  # PostgreSQL은 NUL을 저장하지 못한다

    def has_secret(self, text: str) -> bool:
        """기록할 때 지워질 내용인지. 지워서 보여 준 것을 승인하게 하지 않으려면 쓰기 전에 막아야 한다."""
        # 기록은 JSON으로 적은 글에서 지운다. 원문과 그 모양을 모두 보아야 '지워졌는데 막지 않은 것'이 생기지 않는다
        return any(p.search(t) for t in (text, json.dumps(text, ensure_ascii=False)) for p in (_SUSPECT, _SECRET)) or any(s in text for s in self.secrets)

    # ── 조회 ──
    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def all(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def task(self, task_id):
        return self.one("SELECT * FROM tasks WHERE id=?", task_id)

    def attempt(self, task_id) -> int:
        return self.one("SELECT COALESCE(MAX(n),0) FROM attempts WHERE task_id=?", task_id)[0]

    def events_after(self, task_id, after_seq=0, limit=500):
        rows = self.all("SELECT * FROM events WHERE task_id=? AND seq>? ORDER BY seq LIMIT ?",
                        task_id, after_seq, limit)
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    # ── 기록 (모두 tx 안에서 호출) ──
    def _event(self, db, task_id, source, kind, data, step=None):
        seq = db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE task_id=?", (task_id,)).fetchone()[0]
        db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?)",
                   (task_id, seq, self.attempt(task_id), now(), source, kind, step,
                    self.redact(json.dumps(data, ensure_ascii=False))))
        return seq

    def event(self, task_id, source, kind, data=None, step=None):
        with self.tx() as db:
            return self._event(db, task_id, source, kind, data or {}, step)

    def transition(self, task_id, to, frm, reason=None, db=None, **extra):
        """상태 전이와 이벤트를 한 트랜잭션으로. 현재 상태가 frm에 없으면 Conflict."""
        if db is None:
            with self.tx() as db:
                return self.transition(task_id, to, frm, reason, db, **extra)
        row = db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        if row["state"] not in frm:
            raise Conflict(f"{row['state']} 상태에서는 {to}(으)로 바꿀 수 없습니다")
        db.execute("UPDATE tasks SET state=?, reason=?, resume_at=NULL, updated_at=? WHERE id=?", (to, reason, now(), task_id))
        self._event(db, task_id, "engine", "state", {"from": row["state"], "to": to, "reason": reason, **extra})
        return row["state"]

    def void_pending(self, db, task_id, kinds=("tool",), why="void"):
        """끊긴 콜백의 승인 요청을 무효화한다. 과거 승인을 재사용하지 않기 위함."""
        marks = ",".join("?" * len(kinds))
        rows = db.execute(f"SELECT id, step FROM approvals WHERE task_id=? AND state='pending' AND kind IN ({marks})",
                          (task_id, *kinds)).fetchall()
        for r in rows:
            db.execute("UPDATE approvals SET state='void', reason=?, decided_at=? WHERE id=?", (why, now(), r["id"]))
            self._event(db, task_id, "engine", "approval_void", {"request_id": r["id"], "reason": why}, r["step"])
        return [r["id"] for r in rows]

    def usage(self, task_id) -> dict:
        """이벤트에서 다시 계산한다. calls 표의 정산과 따로 계산하므로 서로 대조할 수 있다. 목표라면 나눠 맡은 일까지 더한다."""
        family = "(SELECT id FROM tasks WHERE id=? OR goal_id=?)"
        return tally([{**dict(r), "data": json.loads(r["data"])} for r in self.all(
            f"SELECT task_id, seq, step, kind, data FROM events WHERE task_id IN {family} AND kind IN ('usage','cost_settled') ORDER BY task_id, seq", task_id, task_id)],
            {c["id"]: c["worker"] for c in self.all(f"SELECT id, worker FROM calls WHERE task_id IN {family}", task_id, task_id)})


def tally(events, workers=None) -> dict:
    """토큰은 호출별 합산. 비용은 세션 누적값이므로 같은 세션의 앞선 값과의 차이만 더한다(줄었으면 새로 센 것).

    같은 호출의 보고가 여러 번 오면 마지막 것만 쓴다. 모르는 값은 0으로 채우지 않고 미확인으로 남긴다.
    구독 호출은 청구가 없으므로 비용에 넣지도, 미확인으로 세지도 않는다. 토큰을 받지 못한 호출은 tokens_unknown으로 센다.
    """
    calls = {}
    for e in events:
        d = e["data"]
        if e["kind"] == "cost_settled":  # 사람이 확인해 적은 금액
            calls.get(d["call_id"], {}).update(manual=d["cost_usd"])
        else:
            calls[d.get("call_id") or f"{e.get('task_id')}#{e['seq']}"] = {"step": e["step"], **d}
    whole, by_source, by_step, by_worker, last, unknown = {"calls": 0, "tokens": {}, "tokens_unknown": 0}, {}, {}, {}, {}, False
    for cid, c in calls.items():
        role = by_step.setdefault(c["step"], {"calls": 0, "cost_usd": None, "cost_unknown": False, "tokens": {}, "tokens_unknown": 0})
        for part in (whole, role, by_worker.setdefault((workers or {}).get(cid) or "unknown", {"calls": 0, "tokens": {}, "tokens_unknown": 0})):
            part["calls"] += 1
            part["tokens_unknown"] += not c.get("tokens")
            for k, v in (c.get("tokens") or {}).items():
                if isinstance(v, int) and v >= 0:
                    part["tokens"][k] = part["tokens"].get(k, 0) + v
        source, total, sid = c.get("source", "unknown"), c.get("cost_usd"), c.get("session_id")
        by_source.setdefault(source, None)
        if source == "plan":
            continue
        if total is not None:
            cost = total - last[sid] if total >= last.get(sid, 0) and sid in last else total
            last[sid] = total
        elif "manual" in c:
            source, cost = "manual", c["manual"]
        else:
            unknown = role["cost_unknown"] = True
            continue
        by_source[source] = round((by_source.get(source) or 0) + cost, 6)
        role["cost_usd"] = round((role["cost_usd"] or 0) + cost, 6)
    known = [v for v in by_source.values() if v is not None]
    return {**whole, "cost_usd": round(sum(known), 6) if known else None, "cost_unknown": unknown,
            "sources": sorted(by_source), "by_source": by_source, "by_step": by_step, "by_worker": by_worker}
