"""PostgreSQL에 둔 원장과 그래프 체크포인트. 전환한 경우에만 불러온다.

원장의 SQL은 SQLite와 같은 것을 쓴다(ledger.py). 여기서는 연결, 행 모양, 스키마 버전 기록만 맞춘다.
연결이 끊기면 서버를 즉시 끝낸다: 무엇이 커밋됐는지 모르는 채 계속하지 않고, 재시작 때의 대조(reconcile)에 맡긴다.
"""
import json
import os
import re
import stat
import sys
import time
from contextlib import asynccontextmanager

import psycopg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row

from .ledger import Ledger

SCHEMA = re.compile(r"hacknyang_\d{8}_\d{12}")


class Row(dict):
    """sqlite3.Row처럼 이름과 위치 둘 다로 읽는다."""

    def __getitem__(self, k):
        return list(self.values())[k] if isinstance(k, int) else super().__getitem__(k)


def _rows(cursor):
    names = [c.name for c in cursor.description or ()]
    return lambda values: Row(zip(names, values))


class Conn:
    """원장이 쓰는 만큼의 sqlite3.Connection: ? 자리표시자와 execute·executemany."""

    def __init__(self, raw, on_lost):
        self.raw, self.on_lost = raw, on_lost

    def _run(self, fn, sql, params):
        try:
            return fn(sql.replace("?", "%s"), params)
        except psycopg.OperationalError:
            if self.raw.closed and self.on_lost:
                self.on_lost()
            raise

    def execute(self, sql, params=()):
        return self._run(self.raw.execute, sql, params or None)

    def executemany(self, sql, rows):
        self._run(self.raw.cursor().executemany, sql, rows)

    def close(self):
        self.raw.close()


def connect(dsn):
    return psycopg.connect(dsn, autocommit=True, row_factory=_rows, connect_timeout=10)


class PgLedger(Ledger):
    """where = {"dsn", "schema"}. 연결이 열려 있는 동안 스키마 하나를 독점한다."""
    BEGIN = "BEGIN"

    def __init__(self, where, secrets=(), on_lost=None, **more):
        self.on_lost = on_lost
        super().__init__(where, secrets, **more)

    def _undo(self):
        self.db.execute("ROLLBACK")  # 열린 거래가 없으면 PostgreSQL은 경고만 한다

    def _open(self, where):
        schema = where["schema"]
        if not SCHEMA.fullmatch(schema):
            raise ValueError(f"스키마 이름이 올바르지 않습니다: {schema!r}")
        raw = connect(where["dsn"])
        # 같은 스키마를 다른 데이터 디렉터리의 서버가 쓰지 못하게 한다. 방금 죽은 서버의 연결이 정리될 시간은 준다.
        for _ in range(50):
            if raw.execute("SELECT pg_try_advisory_lock(hashtext(%s))", [schema]).fetchone()[0]:
                break
            time.sleep(0.1)
        else:
            raw.close()
            raise RuntimeError(f"다른 서버가 이 PostgreSQL 스키마를 쓰고 있습니다: {schema}")
        raw.execute("SELECT set_config('search_path', %s, false)", [schema])
        if raw.execute("SELECT current_schema()").fetchone()[0] != schema:
            raw.close()
            raise RuntimeError(f"PostgreSQL에 이 스키마가 없습니다: {schema}")
        return Conn(raw, self.on_lost)

    def _version(self):
        self.db.execute("CREATE TABLE IF NOT EXISTS schema_version(v INTEGER PRIMARY KEY)")
        return self.one("SELECT COALESCE(MAX(v),0) FROM schema_version")[0]

    def _apply(self, n, sql):
        self.db.execute(f"BEGIN; {sql} INSERT INTO schema_version VALUES({n}); COMMIT;")


def private_text(path) -> str:
    """접속 정보 파일. 비밀번호가 들어 있을 수 있으므로 본인 소유의 0600만 받는다."""
    st = os.stat(path)
    if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
        raise RuntimeError(f"본인 소유의 0600 파일이어야 합니다: {path}")
    with open(path) as f:
        return f.read().strip()


def read_pointer(cfg) -> dict:
    return json.loads(private_text(cfg.pg_pointer))


@asynccontextmanager
async def open_saver(where):
    async with await psycopg.AsyncConnection.connect(where["dsn"], autocommit=True, prepare_threshold=0,
                                                     row_factory=dict_row, connect_timeout=10) as conn:
        await conn.execute("SELECT set_config('search_path', %s, false)", [where["schema"]])
        saver = AsyncPostgresSaver(conn)
        await saver.setup()
        yield saver


def _exit():
    print("PostgreSQL 연결이 끊겨 서버를 끝냅니다. 연결을 되살린 뒤 다시 시작하세요", file=sys.stderr, flush=True)
    os._exit(1)


@asynccontextmanager
async def open_stores(where, secrets, on_lost=_exit):
    try:
        led = PgLedger(where, secrets, on_lost)
    except psycopg.OperationalError as e:
        raise RuntimeError(f"PostgreSQL에 연결할 수 없습니다. SQLite로 되돌리려면 python -m hacknyang.db rollback: {e}") from None
    async with open_saver(where) as saver:
        yield led, saver
    led.db.close()
