"""Creates the database, or has one of an older version carried over."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from hop.schema import COUNTERS, SCHEMA, SCHEMA_VERSION
from hop.upgrade import UpgradeRefused, upgrade_from_2_1, upgrade_from_3_1


def prepare_database(db: Path) -> None:
    """Leave `db` with the tables of this version, or untouched when that is impossible."""
    with closing(sqlite3.connect(db, timeout=25, isolation_level=None)) as c:
        c.row_factory = sqlite3.Row
        version = c.execute('PRAGMA user_version').fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version > SCHEMA_VERSION:
            raise UpgradeRefused('这份数据来自更新的 Hop 版本，请改用那个版本启动。')
        if version == 3:
            return upgrade_from_3_1(c)
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
            return upgrade_from_2_1(db, c)
        if (db.parent / 'pulse.sqlite3').exists():
            raise UpgradeRefused('这里是 Hop 1.x 的数据。请先升级到 2.2.0，再升级到 3.0。')
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript(f'BEGIN IMMEDIATE;{SCHEMA}{COUNTERS}PRAGMA user_version={SCHEMA_VERSION};COMMIT;')
