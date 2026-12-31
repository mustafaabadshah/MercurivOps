"""A backup folder on the drive of this project that no other account of the computer can open."""
import os
import sys
from pathlib import Path


def home() -> Path:
    """Where MercurivOps keeps this user's data."""
    return Path(os.getenv("MERCURIVOPS_HOME") or Path.home() / ".mercurivops")


def is_mine(folder: Path) -> bool:
    """Whether this Windows user owns the folder. Another account that made it could open it again at any time."""
    import win32api
    import win32security as security

    me = security.GetTokenInformation(security.OpenProcessToken(win32api.GetCurrentProcess(), security.TOKEN_QUERY), security.TokenUser)[0]
    return not (folder.is_symlink() or folder.is_junction()) and me == security.GetFileSecurity(
        str(folder), security.OWNER_SECURITY_INFORMATION).GetSecurityDescriptorOwner()


def only_for_me(folder: Path) -> None:
    """Replace every permission on the folder with one: full access for its owner."""
    import win32security as security

    owner = security.GetFileSecurity(str(folder), security.OWNER_SECURITY_INFORMATION).GetSecurityDescriptorOwner()
    allowed = security.ACL()
    allowed.AddAccessAllowedAceEx(security.ACL_REVISION, security.OBJECT_INHERIT_ACE | security.CONTAINER_INHERIT_ACE,
                                  0x1F01FF, owner)  # FILE_ALL_ACCESS
    security.SetNamedSecurityInfo(str(folder), security.SE_FILE_OBJECT, security.DACL_SECURITY_INFORMATION
                                  | security.PROTECTED_DACL_SECURITY_INFORMATION, None, None, allowed, None)


def backup_folder(here: Path, name: str) -> Path:
    """``name`` beside the project when that is on another drive than ``here``. Otherwise, or when it is not safe, ``here``."""
    project = Path(__file__).resolve().parents[1]
    if os.getenv("MERCURIVOPS_HOME") or project.drive.lower() == here.resolve().drive.lower():
        return here
    there = project.parent / name
    # Backups hold private data, and folders outside the user's own are open to every account of this computer.
    # So a folder that is already there is checked each time, not trusted.
    try:
        there.mkdir(exist_ok=True)
        if is_mine(there):
            only_for_me(there)
            return there
        reason = "another account owns it"
    except Exception as error:
        reason = type(error).__name__
    print(f"Backups stay in {here}: {there} cannot be used safely ({reason}).", file=sys.stderr)
    return here
