"""Offline fixture preparation for the M41 browser journey (SQLite, local only).

Creates a deterministic git fixture repository, isolated SQLite database path and
encryption key, then prints a single JSON line consumed by the Playwright spec.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main() -> None:
    raw_root = os.environ.get("M41_PREP_ROOT") or ""
    if not raw_root.strip():
        raise RuntimeError("M41_PREP_ROOT is required.")
    root = Path(raw_root).resolve()
    if str(Path(__file__).resolve().parents[1]) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if str(Path(__file__).resolve().parent) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    root.mkdir(parents=True, exist_ok=True)
    from cryptography.fernet import Fernet
    from m41_uch_fixture import make_git_repo

    repo, head = make_git_repo(root)
    workspace_base = root / "ws"
    workspace_base.mkdir(parents=True, exist_ok=True)
    vault = root / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    db_path = root / "m41-browser.sqlite3"
    print(
        json.dumps(
            {
                "source_root": str(repo),
                "harness_head": head,
                "workspace_base": str(workspace_base),
                "database_path": str(db_path),
                "database_url": "sqlite:///" + db_path.as_posix(),
                "encryption_key": Fernet.generate_key().decode(),
                "vault_dir": str(vault),
            },
            sort_keys=True,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
