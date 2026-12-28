import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from ahmad.core import store, win32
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


class StaleVersion:
    """A connection whose first user_version read still answers `old`, as if it had read it before another
    process finished migrating."""

    def __init__(self, conn, old):
        self.conn, self.old = conn, old

    def execute(self, sql, *args):
        if self.old is not None and sql == "PRAGMA user_version":
            old, self.old = self.old, None
            return SimpleNamespace(fetchone=lambda: (old,))
        return self.conn.execute(sql, *args)


def test_a_second_process_that_read_the_version_early_does_not_migrate_again(tmp_path):
    path = tmp_path / "v3.db"
    c = sqlite3.connect(path, isolation_level=None)
    for m in store.MIGRATIONS[:3]:
        for stmt in store._split(m):
            c.execute(stmt)
    c.execute("PRAGMA user_version=3")
    c.close()
    winner = sqlite3.connect(path, isolation_level=None)
    loser = sqlite3.connect(path, isolation_level=None)
    store._migrate(winner)
    store._migrate(StaleVersion(loser, 3))  # would fail with "duplicate column name: rings" before
    assert loser.execute("PRAGMA user_version").fetchone()[0] == store.VERSION
    assert not loser.in_transaction  # the lock was let go
    assert [r[1] for r in loser.execute("PRAGMA table_info(approvals)")].count("rings") == 1


def test_no_database_is_made_in_a_folder_open_to_others(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    everyone = ["icacls", str(shared), "/grant", "*S-1-1-0:(OI)(CI)R"]
    subprocess.run(everyone, check=True, capture_output=True)  # noqa: S603
    with pytest.raises(PermissionError, match="open to"):
        open_store(shared / "ahmad.db")
    assert list(shared.iterdir()) == []  # not even for a moment: a handle opened then would outlive a fix


def test_a_folder_that_hands_new_files_to_others_gets_no_database(tmp_path):
    home = tmp_path / "home"
    win32.make_private_dir(home)
    # not for the folder itself, only for what is created in it; CREATOR OWNER is whoever creates it
    grant = ["icacls", str(home), "/grant", "*S-1-3-0:(OI)(IO)F"]
    subprocess.run(grant, check=True, capture_output=True)  # noqa: S603
    assert win32.others_with_access(home) == []
    grant[-1] = "*S-1-1-0:(OI)(IO)R"
    subprocess.run(grant, check=True, capture_output=True)  # noqa: S603
    with pytest.raises(PermissionError, match="open to"):
        open_store(home / "ahmad.db")
    assert list(home.iterdir()) == []


def test_db_files_are_private(tmp_path):
    c = open_store(tmp_path / "home" / "ahmad.db")
    try:
        audit(c, "core", "x", "ran")
        for name in ("ahmad.db", "ahmad.db-wal", "ahmad.db-shm"):
            assert win32.others_with_access(tmp_path / "home" / name) == [], name
    finally:
        c.close()


def test_a_new_home_folder_is_private(settings, conn):
    assert win32.others_with_access(settings.ahmad_home) == []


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


def test_a_log_folder_it_makes_is_private(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    everyone = ["icacls", str(shared), "/grant", "*S-1-1-0:(OI)(CI)R"]
    subprocess.run(everyone, check=True, capture_output=True)  # noqa: S603
    log = shared / "home" / "core.log"
    script = "import sys, pathlib; from ahmad.core.logfile import log_to; log_to(pathlib.Path(sys.argv[1]))"
    subprocess.run([sys.executable, "-c", script, str(log)], check=True, capture_output=True)  # noqa: S603
    open_store(log.parent / "ahmad.db").close()  # the log usually comes first


def test_reminders_set_before_version_10_come_once(tmp_path):
    c = sqlite3.connect(tmp_path / "v9.db", isolation_level=None)
    for m in store.MIGRATIONS[:9]:
        for stmt in store._split(m):
            c.execute(stmt)
    c.execute("PRAGMA user_version=9")
    c.execute(
        "INSERT INTO reminders(due, text, created) VALUES ('2026-12-01', 'Reminder: eat.', '2026-11-01')"
    )
    store._migrate(c)
    assert c.execute("SELECT due, text, call, repeat FROM reminders").fetchone() == (
        "2026-12-01",
        "Reminder: eat.",
        0,
        "",
    )


def _local(day, hour):
    return datetime(2026, 11, day, hour).astimezone()


@pytest.mark.parametrize(
    ("due", "repeat", "at", "last", "following"),
    [
        (_local(27, 8), "01234", _local(27, 9), _local(27, 8), _local(30, 8)),  # Friday to Monday
        (_local(23, 8), "0123456", _local(27, 9), _local(27, 8), _local(28, 8)),  # five days asleep
        (_local(23, 8), "0123456", _local(27, 7), _local(26, 8), _local(27, 8)),
        (_local(27, 8), "4", _local(27, 8), _local(27, 8), _local(30, 8) + timedelta(days=4)),
        (_local(27, 8), "4", _local(20, 8), _local(27, 8), _local(30, 8) + timedelta(days=4)),  # not due yet
    ],
)
def test_a_repeat_knows_its_last_and_next_time(due, repeat, at, last, following):
    assert store.turns(due, repeat, at) == (last, following)


def _in_new_york(code):
    env = {**os.environ, "TZ": "EST5EDT"}  # summer time begins on 14 March 2027, at 2 in the morning
    code = f"from datetime import datetime\nfrom ahmad import skills\nfrom ahmad.core import store\n{code}"
    argv = [sys.executable, "-c", code]
    run = subprocess.run(argv, env=env, capture_output=True, text=True, check=True)  # noqa: S603
    return run.stdout.split()


def test_a_time_the_clocks_skip_is_left_out_and_does_not_move_the_others():
    code = """
due = datetime(2027, 3, 12, 2, 30).astimezone()
for _ in range(3):
    due = store.turns(due, "0123456", due)[1].astimezone()
    print(f"{due:%d-%H:%M}")
"""
    assert _in_new_york(code) == ["13-02:30", "15-02:30", "16-02:30"]


def test_a_repeat_asked_for_the_day_before_the_clocks_change_has_the_time_asked_for():
    code = """
base = datetime(2027, 3, 13, 1, 0).astimezone()
for said in ("remind me every monday at 9 am to run", "remind me every monday at 2 30 am to run"):
    a = skills.match(said, base, said)
    print(f"{a.details['due']:%d-%H:%M}", a.details["made"] == base)
"""
    assert _in_new_york(code) == ["15-09:00", "True", "15-02:30", "True"]


@pytest.mark.parametrize("repeat", ["", "7", "x"])
def test_what_is_no_repeat_is_not_searched_for_ever(repeat):
    with pytest.raises(ValueError, match="not a repeat"):
        store.turns(_local(27, 8), repeat, _local(27, 9))


def test_videos_made_before_version_8_are_kept_and_never_scored(tmp_path):
    path = tmp_path / "v7.db"
    c = sqlite3.connect(path, isolation_level=None)
    for m in store.MIGRATIONS[:7]:
        for stmt in store._split(m):
            c.execute(stmt)
    c.execute("PRAGMA user_version=7")
    c.execute("INSERT INTO videos(created, angle, state) VALUES ('2026-12-01', 1, 'making')")
    store._migrate(c)
    row = c.execute("SELECT angle, state, about, public, views, watched FROM videos").fetchone()
    assert row == (1, "making", "", 0, None, None)
    c.execute("INSERT INTO videos(created, angle, state) VALUES ('x', 0, 'making')")  # what version 7 writes
