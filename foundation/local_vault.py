import os
import stat
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet

KEY_PATH = Path(__file__).resolve().parents[1] / ".mercurivops-local-vault"
FALLBACK_KEY_PATH = Path.home() / ".mercurivops" / "local-vault.key"


def _read_or_create_windows_key(path: Path):
    import ntsecuritycon
    import win32api
    import win32con
    import win32security

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return path.read_bytes()
    except FileNotFoundError:
        key = Fernet.generate_key()
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            owner, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        finally:
            token.Close()
        access = win32security.ACL()
        access.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, owner)
        # Restrict the empty file before any key material is written. Hard-link publication
        # preserves its ACL and never overwrites a vault created by another worker.
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as temporary:
            candidate = Path(temporary.name)
        try:
            win32security.SetNamedSecurityInfo(
                str(candidate), win32security.SE_FILE_OBJECT,
                win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
                None, None, access, None,
            )
            candidate.write_bytes(key)
            try:
                os.link(candidate, path)
            except FileExistsError:
                return path.read_bytes()
            return key
        finally:
            candidate.unlink(missing_ok=True)


def windows_local_key(path=None):
    target = KEY_PATH if path is None else path
    try:
        return _read_or_create_windows_key(target)
    except PermissionError:
        if path is not None:
            raise
        return _read_or_create_windows_key(FALLBACK_KEY_PATH)


def broker_key(path: Path) -> bytes:
    if os.name == "nt":
        return windows_local_key(path)

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def read():
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
                raise PermissionError("The broker key must be a private file owned by the broker process.")
            return source.read(4096)

    try:
        return read()
    except FileNotFoundError:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as temporary:
            candidate = Path(temporary.name)
            try:
                temporary.write(Fernet.generate_key())
                temporary.flush()
                os.fsync(temporary.fileno())
                try:
                    os.link(candidate, path)
                except FileExistsError:
                    pass
            finally:
                candidate.unlink(missing_ok=True)
        return read()
