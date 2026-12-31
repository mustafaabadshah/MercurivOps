import importlib.util
import os
import socket
import sqlite3
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from foundation import private_folder

SPEC = importlib.util.spec_from_file_location("local_data", Path(__file__).parents[1] / "scripts" / "local_data.py")
local_data = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(local_data)


@pytest.fixture
def old(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_HOME", str(tmp_path / "home"))
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        monkeypatch.setattr(local_data, "PORT", free.getsockname()[1])
    database = tmp_path / "old.sqlite3"
    open_database = sqlite3.connect(database)
    open_database.execute("PRAGMA journal_mode=WAL")
    open_database.execute("CREATE TABLE note (text)")
    open_database.execute("INSERT INTO note VALUES ('still in the log')")
    open_database.commit()
    (tmp_path / "key.txt").write_text(Fernet.generate_key().decode() + "\n", encoding="utf-8-sig")
    yield database, tmp_path / "key.txt"
    open_database.close()


def _notes(path):
    found = sqlite3.connect(path)
    try:
        return [row[0] for row in found.execute("SELECT text FROM note")]
    finally:
        found.close()


def _write(path, text):
    found = sqlite3.connect(path)
    found.execute("INSERT INTO note VALUES (?)", (text,))
    found.commit()
    found.close()


def test_data_is_moved_in_once_backed_up_and_restored(old):
    database, key = old
    local_data.import_data(database, key)
    current = local_data.data() / local_data.DATABASE
    assert _notes(current) == ["still in the log"]
    with pytest.raises(SystemExit, match="already data"):
        local_data.import_data(database, key)

    saved = local_data.backup()
    _write(current, "a mistake")
    local_data.restore(saved)
    assert _notes(current) == ["still in the log"]
    [kept] = local_data.home().glob("replaced-*")
    assert "a mistake" in _notes(kept / local_data.DATABASE)


def test_only_the_newest_backups_and_the_first_of_the_day_are_kept(old, monkeypatch):
    local_data.import_data(*old)
    monkeypatch.setattr(local_data, "KEEP", 2)
    made = [local_data.backup() for _ in range(4)]
    assert sorted((local_data.home() / "backups").iterdir()) == sorted([made[0], *made[-2:]])


def test_a_day_full_of_restarts_does_not_push_out_the_days_before(old, monkeypatch):
    local_data.import_data(*old)
    monkeypatch.setattr(local_data, "KEEP", 2)
    names = ["20270101-080000", "20270102-080000", "20270102-090000", "20270103-080000", "20270103-090000",
             "20270103-100000", "20270103-110000"]
    for name in names:
        monkeypatch.setattr(local_data.time, "strftime", lambda _format, name=name: name)
        local_data.backup()
    kept = sorted(item.name for item in (local_data.home() / "backups").iterdir())
    assert kept == ["20270102-080000", "20270103-080000", "20270103-100000", "20270103-110000"]


def test_backups_go_to_the_drive_of_the_project_and_take_the_old_ones_along(old, monkeypatch, tmp_path):
    local_data.import_data(*old)
    before = local_data.backup()
    monkeypatch.setattr(local_data, "backups", lambda: tmp_path / "other")
    after = local_data.backup()
    assert sorted((tmp_path / "other").iterdir()) == sorted({tmp_path / "other" / before.name, after})
    assert not before.exists() and _notes(tmp_path / "other" / before.name / local_data.DATABASE) == ["still in the log"]


@pytest.mark.skipif(os.name != "nt", reason="NOT RUN: Windows permissions")
def test_a_backup_folder_made_by_someone_else_is_not_used_and_ours_is_closed_to_others(tmp_path):
    import win32security as security

    assert not private_folder.is_mine(Path(os.environ["SystemRoot"]))
    assert private_folder.is_mine(tmp_path)
    everyone = security.ACL()
    everyone.AddAccessAllowedAceEx(security.ACL_REVISION, 3, 0x1F01FF, security.ConvertStringSidToSid("S-1-1-0"))
    security.SetNamedSecurityInfo(str(tmp_path), security.SE_FILE_OBJECT, security.DACL_SECURITY_INFORMATION, None, None, everyone, None)
    (tmp_path / "saved").mkdir()
    private_folder.only_for_me(tmp_path)
    for folder in (tmp_path, tmp_path / "saved"):
        found = security.GetFileSecurity(str(folder), security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION)
        rules = found.GetSecurityDescriptorDacl()
        assert [rules.GetAce(at)[2] for at in range(rules.GetAceCount())] == [found.GetSecurityDescriptorOwner()]


def test_a_bad_backup_or_a_missing_key_changes_nothing(old, tmp_path):
    local_data.import_data(*old)
    with pytest.raises(SystemExit, match="not a complete backup"):
        local_data.restore(tmp_path)
    (local_data.data() / local_data.KEY).unlink()
    with pytest.raises(SystemExit, match="is missing"):
        local_data.prepare()
