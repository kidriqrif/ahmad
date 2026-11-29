import sqlite3
import stat

import pytest

from ahmad.core import store
from ahmad.core.store import audit, is_halted, open_store, set_state


def test_audit_is_append_only(conn):
    audit(conn, "core", "read.time", "ran", 1)
    for sql in ("UPDATE audit SET decision='x'", "DELETE FROM audit"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(sql)
    assert [r[0] for r in conn.execute("SELECT decision FROM audit")] == ["ran"]


def test_migrates_v0_once(tmp_path):
    path = tmp_path / "a.db"
    sqlite3.connect(path).close()  # a v0 database
    c = open_store(path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == store.VERSION
    audit(c, "core", "x", "ran")
    c.close()
    c = open_store(path)  # reopening changes nothing
    assert c.execute("PRAGMA user_version").fetchone()[0] == store.VERSION
    assert c.execute("SELECT count(*) FROM audit").fetchone()[0] == 1


def test_db_files_are_owner_only(settings, conn):
    audit(conn, "core", "x", "ran")  # makes the WAL files exist
    for suffix in ("", "-wal", "-shm"):
        p = settings.db_path.with_name(settings.db_path.name + suffix)
        assert stat.S_IMODE(p.stat().st_mode) == 0o600, p


def test_halt_survives_reopen(settings, conn):
    set_state(conn, "halt", "1")
    conn.close()
    assert is_halted(open_store(settings.db_path))


def test_secrets_stay_out_of_repr_and_audit(settings, conn):
    secret = settings.nvidia_api_key.get_secret_value()
    assert secret not in repr(settings) and secret not in str(settings.model_dump())
    audit(conn, "core", "x", "ran", settings=settings)
    details = [r["detail"] for r in conn.execute("SELECT detail FROM audit")]
    assert details and all(secret not in d for d in details)
