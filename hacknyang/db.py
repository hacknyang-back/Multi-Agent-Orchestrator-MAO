"""원장·체크포인트를 SQLite에서 PostgreSQL로 옮기고 되돌린다. 서버를 멈춘 상태에서만 실행한다.

    python -m hacknyang.db status
    python -m hacknyang.db to-postgres --dsn-file <0600 파일>
    python -m hacknyang.db rollback [--offline]

이관할 때마다 새 스키마에 복사하고, 전부 대조한 뒤 data/postgres.json을 쓰는 것으로 전환한다. 그 파일을 쓰기 전에
무엇이 실패하든 SQLite 원본이 그대로 쓰인다. 원본은 전환 뒤에도 고치지 않는다.
"""
import argparse
import asyncio
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime

import aiosqlite
from langgraph.checkpoint.base import WRITES_IDX_MAP
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from . import workflow
from .config import Config
from .ledger import TERMINAL, Ledger
from .manager import crashpoint

# 외래 키 순서
TABLES = ("policies", "policy_snapshots", "tasks", "attempts", "events", "approvals", "step_runs", "side_effects", "calls", "remote_runs", "worker_limits")


class Abort(Exception):
    """전환하지 않고 끝낸다. 원본은 그대로다."""


def _rows(led, table):
    return [dict(r) for r in led.all(f"SELECT * FROM {table}")]


def copy_ledger(src: Ledger, dst: Ledger):
    with dst.tx() as db:
        for table in TABLES:
            rows = _rows(src, table)
            if rows:
                cols = list(rows[0])
                db.executemany(f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                               [tuple(r[c] for c in cols) for r in rows])
            if table == "events":
                crashpoint("db_mid_copy")


async def copy_checkpoints(src, dst):
    """저장기의 공개 API로만 읽고 쓴다. 내용은 바꾸지 않고, 그대로 되읽히는지는 compare가 확인한다."""
    paths = {}
    async with src.conn.execute("SELECT thread_id, checkpoint_ns, checkpoint_id, task_id, task_path FROM writes") as cur:
        async for *key, path in cur:
            paths[tuple(key)] = path
    for c in [c async for c in src.alist(None)]:
        conf = c.config["configurable"]
        at = {"configurable": {"thread_id": conf["thread_id"], "checkpoint_ns": conf["checkpoint_ns"]}}
        await dst.aput(c.parent_config or at, c.checkpoint, c.metadata, c.checkpoint["channel_versions"])
        for task in dict.fromkeys(w[0] for w in c.pending_writes):
            mine = [(channel, value) for t, channel, value in c.pending_writes if t == task]
            path = paths[(conf["thread_id"], conf["checkpoint_ns"], conf["checkpoint_id"], task)]
            # 중단·재개 표시는 정해진 자리에, 일반 쓰기는 순서대로 들어가므로 따로 넣어야 자리가 보존된다
            for part in ([w for w in mine if w[0] in WRITES_IDX_MAP], [w for w in mine if w[0] not in WRITES_IDX_MAP]):
                if part:
                    await dst.aput_writes(c.config, part, task, path)


def _plain(v):
    """JSON으로 나타낼 수 없는 값. 집합은 같은 내용이라도 출력 순서가 달라질 수 있어 정렬한다(그래프 합류 지점의 기록이 집합이다)."""
    return sorted(map(repr, v)) if isinstance(v, (set, frozenset)) else repr(v)


def _digest(items) -> str:
    h = hashlib.sha256()
    for line in sorted(json.dumps(i, ensure_ascii=False, sort_keys=True, default=_plain) for i in items):
        h.update(line.encode() + b"\n")
    return h.hexdigest()[:16]


async def facts(led: Ledger, saver) -> dict:
    """두 DB에서 같은 방법으로 읽은 대조 항목."""
    out = {}
    for table in TABLES:
        rows = _rows(led, table)
        out[f"{table}: 행 수"] = len(rows)
        out[f"{table}: 키와 전체 내용"] = _digest(rows)
    tasks = led.all("SELECT id, state FROM tasks ORDER BY id")
    out["작업 상태"] = {t["id"]: t["state"] for t in tasks}
    out["대기 중인 승인"] = sorted(r["id"] for r in led.all("SELECT id FROM approvals WHERE state='pending'"))
    out["다음 seq"], out["이벤트 순서가 어긋난 작업"] = {}, []
    graph = workflow.build(None, saver)  # 상태를 읽기만 하므로 Manager가 필요 없다
    out["그래프 위치"], mismatch = {}, []
    for t in tasks:
        seqs = [r["seq"] for r in led.all("SELECT seq FROM events WHERE task_id=? ORDER BY seq", t["id"])]
        out["다음 seq"][t["id"]] = len(seqs) + 1
        if seqs != list(range(1, len(seqs) + 1)):
            out["이벤트 순서가 어긋난 작업"].append(t["id"])
        st = await graph.aget_state({"configurable": {"thread_id": t["id"]}})
        asks = [i.value["request_id"] for i in st.interrupts]
        out["그래프 위치"][t["id"]] = {"next": list(st.next), "interrupts": asks}
        final = led.one("SELECT id FROM approvals WHERE task_id=? AND kind='final' AND state='pending'", t["id"])
        if t["state"] == "waiting_approval" and final and asks != [final["id"]]:
            mismatch.append(t["id"])
    out["원장과 그래프의 승인이 다른 작업"] = mismatch
    points = [c async for c in saver.alist(None)]
    out["체크포인트: 개수"] = len(points)
    out["체크포인트: 남은 쓰기"] = sum(len(c.pending_writes) for c in points)
    out["체크포인트: 전체 내용"] = _digest(
        [c.config["configurable"], c.checkpoint, dict(c.metadata), (c.parent_config or {}).get("configurable"),
         sorted(repr(w) for w in c.pending_writes)] for c in points)
    return out


def compare(a: dict, b: dict) -> list[dict]:
    """항목별 일치 여부. 두 DB가 같더라도 원장 자체가 어긋나 있으면 옮기지 않는다."""
    must_be_empty = ("이벤트 순서가 어긋난 작업", "원장과 그래프의 승인이 다른 작업")
    return [{"item": k, "sqlite": a[k], "postgres": b.get(k), "same": a[k] == b.get(k) and not (k in must_be_empty and a[k])}
            for k in a]


def _write_private(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)
    fd = os.open(path.parent, os.O_RDONLY)
    os.fsync(fd)
    os.close(fd)


def _snapshot(src, dst):
    with closing(sqlite3.connect(src)) as a, closing(sqlite3.connect(dst)) as b:
        a.backup(b)


def _stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S%f")


async def to_postgres(cfg: Config, dsn: str) -> dict:
    from . import pg
    if cfg.pg_pointer.exists():
        raise Abort("이미 PostgreSQL을 쓰고 있습니다")
    if not cfg.db.exists() or not cfg.checkpoints.exists():
        raise Abort(f"옮길 SQLite 원장이 없습니다: {cfg.db}")
    stamp = _stamp()
    where = {"dsn": dsn, "schema": f"hacknyang_{stamp}"}
    with closing(pg.connect(dsn)) as admin:
        if (enc := admin.execute("SELECT current_setting('server_encoding')").fetchone()[0]) != "UTF8":
            raise Abort(f"UTF8 데이터베이스가 필요합니다(현재 {enc})")
        # 다른 제품의 DB에는 아무것도 만들지 않는다.
        other = admin.execute("SELECT schemaname, tablename FROM pg_tables WHERE schemaname NOT IN ('pg_catalog',"
                              "'information_schema') AND schemaname !~ '^hacknyang_[0-9]' LIMIT 1").fetchone()
        if other:
            raise Abort(f"비어 있는 전용 데이터베이스가 필요합니다. 다른 테이블이 있습니다: {other[0]}.{other[1]}")
        backup = cfg.data / f"backup-{stamp}"
        backup.mkdir(mode=0o700)
        _snapshot(cfg.db, backup / cfg.db.name)
        _snapshot(cfg.checkpoints, backup / cfg.checkpoints.name)
        admin.execute(f"CREATE SCHEMA {where['schema']}")
        try:
            src = Ledger(backup / cfg.db.name)  # 스키마가 예전 버전이면 사본만 올라간다
            if odd := {r["name"] for r in src.all("SELECT name FROM sqlite_master WHERE type='table'")} ^ set(TABLES):
                raise Abort(f"옮길 줄 모르는 테이블이 있습니다: {sorted(odd)}")  # 새 테이블을 빠뜨린 채 옮기지 않는다
            async with aiosqlite.connect(backup / cfg.checkpoints.name) as conn:
                src_saver = AsyncSqliteSaver(conn)
                await src_saver.setup()
                async with pg.open_stores(where, [], on_lost=None) as (dst, dst_saver):
                    copy_ledger(src, dst)
                    await copy_checkpoints(src_saver, dst_saver)
                    report = compare(await facts(src, src_saver), await facts(dst, dst_saver))
            src.db.close()
            _write_private(backup / "report.json", json.dumps(report, ensure_ascii=False, indent=1))
            if bad := [r["item"] for r in report if not r["same"]]:
                raise Abort(f"대조 결과가 다릅니다: {', '.join(bad)} (자세한 내용: {backup / 'report.json'})")
            crashpoint("db_before_switch")
        except BaseException:
            try:  # 아무도 가리키지 않는 스키마다. 지우지 못해도 다음 이관은 새 이름을 쓴다
                admin.execute(f"DROP SCHEMA {where['schema']} CASCADE")
            except Exception as e:
                print(f"쓰다 만 스키마를 지우지 못했습니다({where['schema']}): {e}", file=sys.stderr)
            raise
    _write_private(cfg.pg_pointer, json.dumps({**where, "backup": backup.name}))
    return {"schema": where["schema"], "backup": str(backup), "report": report}


def _moved_on(before: Ledger, after: Ledger, task_id) -> bool:
    """전환 뒤 실행되거나 결정되었는가. 서버 재시작 표시만 늘어난 작업은 원본에서 그대로 이어가도 된다."""
    count = "SELECT COUNT(*) FROM attempts WHERE task_id=?"
    decided = "SELECT COUNT(*) FROM events WHERE task_id=? AND kind='approval_decided'"
    return (any(before.one(q, task_id)[0] != after.one(q, task_id)[0] for q in (count, decided))
            or after.task(task_id)["state"] in TERMINAL)


def rollback(cfg: Config, offline: bool) -> dict:
    """SQLite 원본으로 돌아간다. 전환 뒤의 기록은 별도 파일로 남기고, 그사이 진행된 작업은 이어가지 않는다."""
    from . import pg, upgrade
    if not cfg.pg_pointer.exists():
        raise Abort("PostgreSQL을 쓰고 있지 않습니다")
    upgrade.prepare(cfg, on_pg=False)  # 전환할 때의 SQLite 원본이 옛 모양이면 바꾸기 전에 사본을 남긴다
    where = pg.read_pointer(cfg)
    backup = cfg.data / where["backup"]
    origin, after, saved = Ledger(cfg.db), None, None
    if not offline:
        saved = backup / f"after-switch-{_stamp()}.db"
        with closing(sqlite3.connect(saved)):
            saved.chmod(0o600)
        after = Ledger(saved)
        src = pg.PgLedger(where)
        copy_ledger(src, after)
        if any(_digest(_rows(src, t)) != _digest(_rows(after, t)) for t in TABLES):
            raise Abort("전환 뒤 기록을 온전히 내보내지 못했습니다. 되돌리지 않았습니다")
        src.db.close()
    ended = []
    for t in origin.all("SELECT id, state FROM tasks"):
        if t["state"] in TERMINAL:
            continue
        if after and not _moved_on(origin, after, t["id"]):
            if after.task(t["id"])["resume_at"] is None:  # 그사이 사람이 끈 자동 재개를 되살리지 않는다
                with origin.tx() as db:
                    db.execute("UPDATE tasks SET resume_at=NULL WHERE id=?", (t["id"],))
            continue
        note = (f"PostgreSQL에서의 마지막 상태: {after.task(t['id'])['state']}. 기록: {saved}" if after else
                f"PostgreSQL을 읽지 못해 전환 뒤의 진행 여부를 모릅니다. 스키마: {where['schema']}")
        with origin.tx() as db:
            origin.transition(t["id"], "cancelled", (t["state"],), "db_rollback", db, detail=note)
            origin.void_pending(db, t["id"], kinds=("tool", "final"), why="db_rollback")
            db.execute("UPDATE tasks SET last_error=? WHERE id=?", (note, t["id"]))
        ended.append(t["id"])
    new = [r["id"] for r in after.all("SELECT id FROM tasks") if not origin.task(r["id"])] if after else None
    for led in filter(None, (origin, after)):
        led.db.close()  # WAL까지 본 파일에 합쳐 둔다
    crashpoint("db_before_rollback")
    cfg.pg_pointer.replace(backup / cfg.pg_pointer.name)  # 이 순간부터 SQLite를 쓴다
    return {"saved": saved and str(saved), "ended": ended, "only_in_postgres": new, "schema": where["schema"]}


def main():
    p = argparse.ArgumentParser(prog="python -m hacknyang.db", description="SQLite ↔ PostgreSQL 전환")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="지금 쓰는 DB")
    s = sub.add_parser("to-postgres", help="복사 → 대조 → 전환")
    s.add_argument("--dsn-file", required=True, help="접속 정보 한 줄이 든 0600 파일(명령줄에 비밀번호를 남기지 않음)")
    s = sub.add_parser("rollback", help="SQLite 원본으로 되돌리기")
    s.add_argument("--offline", action="store_true", help="PostgreSQL을 읽을 수 없을 때. 끝나지 않은 작업을 모두 종료 처리")
    a = p.parse_args()
    cfg = Config()
    try:
        if a.cmd == "status":
            from . import pg
            w = pg.read_pointer(cfg) if cfg.pg_pointer.exists() else None
            print(f"PostgreSQL, 스키마 {w['schema']}, 전환 전 사본 {cfg.data / w['backup']}" if w else f"SQLite, {cfg.db}")
            return
        lock = cfg.lock()  # noqa: F841 — 끝날 때까지 서버가 뜨지 못하게 쥐고 있는다
        if a.cmd == "to-postgres":
            from . import pg
            r = asyncio.run(to_postgres(cfg, pg.private_text(a.dsn_file)))
            for row in r["report"]:
                short = [json.dumps(row[k], ensure_ascii=False) for k in ("sqlite", "postgres")]
                print(f"  일치  {row['item']}: " + (short[0] if len(short[0]) <= 60 else f"{len(row['sqlite'])}건"))
            print(f"전환했습니다. 스키마 {r['schema']}\n전환 전 사본과 대조표: {r['backup']}\n되돌리기: python -m hacknyang.db rollback")
        else:
            r = rollback(cfg, a.offline)
            print("SQLite 원본으로 되돌렸습니다.")
            print(f"전환 뒤 기록: {r['saved'] or '읽지 못함'} (PostgreSQL 스키마 {r['schema']}도 그대로 있음)")
            print(f"종료 처리한 작업: {', '.join(r['ended']) or '없음'}")
            if r["only_in_postgres"]:
                print(f"PostgreSQL에만 있는 작업: {', '.join(r['only_in_postgres'])}")
    except ModuleNotFoundError as e:
        sys.exit(f"PostgreSQL 패키지가 없습니다({e.name}). ./bootstrap.sh --extra postgres 로 설치하세요")
    except Exception as e:
        sys.exit(f"중단했습니다. DB 전환 상태는 바뀌지 않았습니다: {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
