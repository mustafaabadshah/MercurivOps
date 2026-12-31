"""Settings and keys of a project's app: which names are allowed, which ones the code asks for, and hiding values.

The values are typed by the owner on their own screen, stored encrypted, and handed to the app only when it starts.
The model and every record see names only.
"""
import json
import re
from pathlib import PurePosixPath
from urllib.parse import quote

NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
# Docker's own command reads these, so an app setting with the same name would change how Docker works.
RESERVED = {"PATH", "PATHEXT", "HOME", "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR",
            "COMSPEC", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "HTTP_PROXY",
            "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "SSH_AUTH_SOCK"}
MAX_VALUE = 8000
MAX_SETTINGS = 40
_SECRET = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|DSN|CREDENTIALS?)$")
# os.environ["X"] stops the app when X is missing. The other forms count only without a default value.
_PYTHON = re.compile(r"""os\.environ\[\s*["']([A-Z][A-Z0-9_]+)["']\s*\](?!\s*=[^=])""")
_PYTHON_GET = re.compile(r"""(?:os\.getenv|os\.environ\.get|\bgetenv)\(\s*["']([A-Z][A-Z0-9_]+)["']\s*\)""")
_NODE = re.compile(r"""process\.env(?:\.([A-Z][A-Z0-9_]+)|\[\s*["']([A-Z][A-Z0-9_]+)["']\s*\])(?!\s*(?:\|\||\?\?|=[^=]))""")
CODE = {".py": (_PYTHON, _PYTHON_GET), ".js": (_NODE,), ".mjs": (_NODE,), ".cjs": (_NODE,), ".ts": (_NODE,),
         ".tsx": (_NODE,), ".jsx": (_NODE,)}
TESTS = re.compile(r"(^|/)(tests?|__tests__|node_modules|\.github)/|(^|/)(test_[^/]+|[^/]+_test|conftest)\.py$|\.(test|spec)\.")


def check(name: str, value: str) -> tuple[str, str]:
    """The name and value to keep. The messages never repeat the value."""
    name, value = name.strip().upper(), value.strip()
    if not NAME.fullmatch(name):
        raise ValueError("Use capital letters, numbers and _ for the name, such as OPENAI_API_KEY.")
    if name in RESERVED or name.startswith("DOCKER_"):
        raise ValueError(f"{name} is used by the computer itself. Choose another name.")
    if not value:
        raise ValueError("Type the value too.")
    if len(value) > MAX_VALUE or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"The value must be one line of at most {MAX_VALUE} characters.")
    return name, value


def needed(files: dict[str, bytes]) -> list[str]:
    """Names the app's own code asks for and gives no default, so they can be asked for before it runs."""
    found: set[str] = set()
    for path, content in files.items():
        patterns = CODE.get(PurePosixPath(path).suffix)
        if not patterns or TESTS.search(path) or len(content) > 1_000_000:
            continue
        text = content.decode("utf-8", errors="ignore")
        for pattern in patterns:
            for match in pattern.finditer(text):
                name = next(group for group in match.groups() if group)
                # A missing plain option is usually fine; a missing key never is.
                if name not in RESERVED and (pattern is _PYTHON or _SECRET.search(name)):
                    found.add(name)
    return sorted(found)


def hide(text: str, values: dict[str, str]) -> str:
    """``text`` without these exact values, also where an address or JSON wrote them differently."""
    for name, value in sorted(values.items(), key=lambda item: -len(item[1])):
        inside = re.match(r"\w+://[^/@]*:([^/@]+)@", value)  # an address with a password in it
        for secret in (value, inside[1] if inside else ""):
            if len(secret) >= 4:  # shorter ones would hide ordinary words and protect nothing
                for form in {secret, quote(secret, safe=""), quote(secret), json.dumps(secret)[1:-1]}:
                    text = text.replace(form, f"[hidden: {name}]")
    return text
