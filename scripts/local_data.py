"""Keep this computer's MercurivOps data in one lasting folder, with backups.

The data is one SQLite database and the key that encrypts the secrets inside it; neither is useful alone.
Backups go to the drive of this project folder when that is another one, so a full or reinstalled Windows drive does not take them along.
It can still be the same disk: they protect against mistakes and damage, not against losing the computer.

    python scripts/local_data.py prepare            create the folder and key if this is the first start
    python scripts/local_data.py import DB KEYFILE  move existing data in (the originals are not touched)
    python scripts/local_data.py backup             copy the data; the newest 7 copies are kept, and the first of each of the last 7 days
    python scripts/local_data.py restore FOLDER     put a backup back (MercurivOps must be stopped)
"""
import os
import shutil
import socket
import sqlite3
import sys
import time
from pathlib import Path

from cryptography.fernet import Fernet

DATABASE, KEY, KEEP, PORT = "mercurivops.sqlite3", "encryption.key", 7, 8100


def home() -> Path:
    return Path(os.getenv("MERCURIVOPS_HOME") or Path.home() / ".mercurivops")


def data() -> Path:
    return home() / "data"


def _is_mine(folder: Path) -> bool:
    """Whether this Windows user owns the folder. Another account that made it could open it again at any time."""
    import win32api
    import win32security as security

    me = security.GetTokenInformation(security.OpenProcessToken(win32api.GetCurrentProcess(), security.TOKEN_QUERY), security.TokenUser)[0]
    return not (folder.is_symlink() or folder.is_junction()) and me == security.GetFileSecurity(
        str(folder), security.OWNER_SECURITY_INFORMATION).GetSecurityDescriptorOwner()


def _only_for_me(folder: Path) -> None:
    """Replace every permission on the folder with one: full access for its owner."""
    import win32security as security

    owner = security.GetFileSecurity(str(folder), security.OWNER_SECURITY_INFORMATION).GetSecurityDescriptorOwner()
    allowed = security.ACL()
    allowed.AddAccessAllowedAceEx(security.ACL_REVISION, security.OBJECT_INHERIT_ACE | security.CONTAINER_INHERIT_ACE,
                                  0x1F01FF, owner)  # FILE_ALL_ACCESS
    security.SetNamedSecurityInfo(str(folder), security.SE_FILE_OBJECT, security.DACL_SECURITY_INFORMATION
                                  | security.PROTECTED_DACL_SECURITY_INFORMATION, None, None, allowed, None)


def backups() -> Path:
    here = home() / "backups"
    project = Path(__file__).resolve().parents[1]
    if os.getenv("MERCURIVOPS_HOME") or project.drive.lower() == here.resolve().drive.lower():
        return here
    there = project.parent / "mercurivops-backups"
    # A backup holds the key, and folders outside the user's own are open to every account of this computer.
    # So a folder that is already there is checked each time, not trusted.
    try:
        there.mkdir(exist_ok=True)
        if _is_mine(there):
            _only_for_me(there)
            return there
        reason = "another account owns it"
    except Exception as error:
        reason = type(error).__name__
    print(f"Backups stay in {here}: {there} cannot be used safely ({reason}).", file=sys.stderr)
    return here


def _copy_database(source: Path, target: Path) -> None:
    """A consistent copy, including writes still in the write-ahead log."""
    with_source, with_target = sqlite3.connect(source), sqlite3.connect(target)
    try:
        with_source.backup(with_target)
        if with_target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit(f"The copy of {source} is damaged.")
    finally:
        with_target.close()
        with_source.close()


def running() -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", PORT)) == 0


def prepare() -> None:
    data().mkdir(parents=True, exist_ok=True)
    if (data() / KEY).exists():
        return
    if (data() / DATABASE).exists():
        raise SystemExit(f"{data() / KEY} is missing. Restore a backup; a new key could not read the saved secrets.")
    (data() / KEY).write_text(Fernet.generate_key().decode(), encoding="ascii")


def import_data(database: Path, key_file: Path) -> None:
    if (data() / DATABASE).exists():
        raise SystemExit(f"There is already data in {data()}. Nothing was changed.")
    if not database.is_file():
        raise SystemExit(f"No database at {database}.")
    key = key_file.read_text(encoding="utf-8-sig").strip()
    Fernet(key.encode())  # refuse a file that is not an encryption key
    data().mkdir(parents=True, exist_ok=True)
    (data() / KEY).write_text(key, encoding="ascii")
    _copy_database(database, data() / DATABASE)


def backup() -> Path | None:
    if not (data() / DATABASE).exists():
        return None
    folder = backups() / time.strftime("%Y%m%d-%H%M%S")
    number = 1
    while folder.exists():
        number += 1
        folder = folder.with_name(f"{folder.name.split('_')[0]}_{number}")
    folder.mkdir(parents=True)
    _copy_database(data() / DATABASE, folder / DATABASE)
    shutil.copyfile(data() / KEY, folder / KEY)
    if (old_place := home() / "backups") != folder.parent and old_place.is_dir():
        for old in old_place.iterdir():
            shutil.move(old, folder.parent / old.name)
        old_place.rmdir()
    made = sorted(folder.parent.iterdir(), key=lambda item: item.stat().st_mtime_ns)
    first_of_day: dict[str, Path] = {}
    for item in made:
        first_of_day.setdefault(item.name[:8], item)
    for old in set(made[:-KEEP]) - set(list(first_of_day.values())[-KEEP:]):
        shutil.rmtree(old)
    return folder


def restore(folder: Path) -> None:
    if running():
        raise SystemExit("MercurivOps is running. Close it, then restore.")
    if not (folder / DATABASE).is_file() or not (folder / KEY).is_file():
        raise SystemExit(f"{folder} is not a complete backup.")
    staged = home() / "restore.tmp"
    shutil.rmtree(staged, ignore_errors=True)
    staged.mkdir(parents=True)
    _copy_database(folder / DATABASE, staged / DATABASE)  # fails here, before the current data is touched
    shutil.copyfile(folder / KEY, staged / KEY)
    if (data() / DATABASE).exists():
        kept = home() / f"replaced-{time.strftime('%Y%m%d-%H%M%S')}"
        data().rename(kept)
        print(f"The data that was there is kept in {kept}")
    staged.rename(data())


if __name__ == "__main__":
    action, arguments = (sys.argv[1] if len(sys.argv) > 1 else ""), [Path(item) for item in sys.argv[2:]]
    if action == "prepare" and not arguments:
        prepare()
    elif action == "import" and len(arguments) == 2:
        import_data(*arguments)
    elif action == "backup" and not arguments:
        print(backup() or "There is no data to back up yet.")
    elif action == "restore" and len(arguments) == 1:
        restore(arguments[0])
    else:
        raise SystemExit(__doc__)
