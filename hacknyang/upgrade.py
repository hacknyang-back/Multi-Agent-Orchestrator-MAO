"""새 판이 원장의 모양을 바꾸기 전에 사본을 남긴다. 옛 판은 바뀐 원장을 열 수 없으므로, 되돌아갈 길은 이 사본뿐이다.

사본을 다 만들고 확인한 뒤에만 원장을 바꾼다. 만들지 못하면(디스크가 찼거나) 원장에 손대지 않고 서버를 켜지 않는다.
"""
import json
import shutil
import sqlite3
from contextlib import closing

from . import db
from .ledger import MIGRATIONS, Ledger, now

NOW = len(MIGRATIONS)


def _note(cfg):
    return cfg.data / "upgraded.json"


def _healthy(path):
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as c:
        if (r := c.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
            raise RuntimeError(f"사본이 온전하지 않습니다: {r}")


def _sqlite_version(path) -> int:
    with closing(sqlite3.connect(path)) as c:
        return c.execute("PRAGMA user_version").fetchone()[0]


def _pg_version(cfg) -> int:
    from . import pg
    where = pg.read_pointer(cfg)
    if not pg.SCHEMA.fullmatch(where["schema"]):
        raise ValueError(f"스키마 이름이 올바르지 않습니다: {where['schema']!r}")
    with closing(pg.connect(where["dsn"])) as c:
        if not c.execute("SELECT to_regclass(%s)", [f"{where['schema']}.schema_version"]).fetchone()[0]:
            return 0
        return c.execute(f"SELECT COALESCE(MAX(v),0) FROM {where['schema']}.schema_version").fetchone()[0]


def _copy_pg(cfg, version, into):
    """PostgreSQL의 원장을 그 판의 모양 그대로 SQLite 파일로 내보낸다. 체크포인트는 스키마에 그대로 있고 이번 변경이 건드리지 않는다."""
    from . import pg
    src, dst = pg.PgLedger(pg.read_pointer(cfg), upto=version), Ledger(into, upto=version)
    with closing(src.db), closing(dst.db):
        db.copy_ledger(src, dst)
        if any(db._digest(db._rows(src, t)) != db._digest(db._rows(dst, t)) for t in db.TABLES):
            raise RuntimeError("PostgreSQL의 원장을 온전히 내보내지 못했습니다")


def prepare(cfg, on_pg=None) -> dict | None:
    """원장이 옛 모양이면 사본을 만들고 알릴 말을 적는다. 이미 새 모양이거나 처음 켜는 것이면 아무것도 하지 않는다."""
    on_pg = cfg.pg_pointer.exists() if on_pg is None else on_pg
    if not on_pg and not cfg.db.exists():
        return None
    version = _pg_version(cfg) if on_pg else _sqlite_version(cfg.db)
    if not 0 < version < NOW:
        return None
    name = f"backup-v{version}-{db._stamp()}"
    part, done = cfg.data / f"{name}.part", cfg.data / name
    try:
        part.mkdir(mode=0o700)
        if on_pg:
            _copy_pg(cfg, version, part / cfg.db.name)
        else:
            for f in filter(lambda f: f.exists(), (cfg.db, cfg.checkpoints)):
                db._snapshot(f, part / f.name)
        for f in part.glob("*.db"):
            _healthy(f)
        part.rename(done)
    except BaseException as e:
        shutil.rmtree(part, ignore_errors=True)
        raise RuntimeError(f"새 판으로 바꾸기 전의 사본을 만들지 못했습니다. 원장은 그대로입니다. 디스크 여유를 확인한 뒤 다시 켜세요: {type(e).__name__}: {e}") from e
    info = {"from": version, "to": NOW, "at": now(), "backup": name, "postgres": on_pg, "seen": False}
    db._write_private(_note(cfg), json.dumps(info))
    return info


def notice(cfg) -> dict | None:
    """화면과 명령줄에 보일 알림. 사람이 확인했다고 하면 더 보이지 않는다."""
    try:
        info = json.loads(_note(cfg).read_text())
    except (OSError, ValueError):
        return None
    return None if info.get("seen") else {**info, "backup": str(cfg.data / info["backup"])}


def seen(cfg):
    if notice(cfg):
        db._write_private(_note(cfg), json.dumps({**json.loads(_note(cfg).read_text()), "seen": True}))
