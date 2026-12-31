"""Turn a chat agent's exact edits for an approved plan into complete file contents.

Pure text work: nothing here writes to GitHub.
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from foundation import github
from foundation.v3.github_engineering import validate_safe_repo_path

MAX_FILES = 12
MAX_TOTAL_CHARS = 200_000
CURRENT_TEXT_LIMIT = 20_000


def _one_line_each(lines):
    """Some models end every line with its own line break, which would put an empty line after each one."""
    return [line.removesuffix("\n").removesuffix("\r") if isinstance(line, str) else line for line in lines] if isinstance(
        lines, list) else lines


Lines = Annotated[list[str], BeforeValidator(_one_line_each)]


# File text travels as a list of lines: some models cut a multi-line string at its first line break
# when it sits inside a list argument, which saved one-line files nobody asked for.
class TextEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    find_lines: Lines = Field(
        min_length=1, max_length=400, description="Exact current text, unique in the file, one string per line.")
    replace_lines: Lines = Field(max_length=800, description="Text that takes its place, one string per line.")

    @model_validator(mode="before")
    @classmethod
    def _without_empty_fields(cls, value):
        """Seen live: every edit also carried the file's own field, left empty. An empty field says nothing."""
        return {key: item for key, item in value.items() if item is not None} if isinstance(value, dict) else value

    @model_validator(mode="after")
    def _bounded(self):
        if not self.find or len(self.find) > 20_000 or len(self.replace) > 40_000:
            raise ValueError("Give a non-empty edit of reasonable size.")
        return self

    @property
    def find(self) -> str:
        return "\n".join(self.find_lines)

    @property
    def replace(self) -> str:
        return "\n".join(self.replace_lines)


class PlanFileChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=300, description="Repository-relative file path.")
    edits: list[TextEdit] = Field(default_factory=list, max_length=20, description="Edits to an existing file.")
    new_file_lines: Lines | None = Field(
        default=None, min_length=1, max_length=4_000,
        description="The complete file, one string per line. Only for a file that does not exist yet.")

    @model_validator(mode="before")
    @classmethod
    def _one_reading(cls, value):
        """Take the forms models really send when they can mean only one thing: another name for the path, or the unused kind left empty."""
        if not isinstance(value, dict):
            return value
        named = [key for key in ("path", "file_path", "file", "filename") if key in value]
        value = {("path" if named == [key] else key): item for key, item in value.items()}
        for kind, other in (("edits", "new_file_lines"), ("new_file_lines", "edits")):
            if value.get(other) and kind in value and value[kind] in (None, []):
                value = {key: item for key, item in value.items() if key != kind}
        return value

    @model_validator(mode="after")
    def _one_kind(self):
        if bool(self.edits) == (self.new_file_lines is not None):
            raise ValueError("Give either edits (existing file) or new_file_lines (new file).")
        if len(self.new_file_content or "") > 100_000:
            raise ValueError("The new file is too large.")
        return self

    @property
    def new_file_content(self) -> str | None:
        if self.new_file_lines is None:
            return None
        return "\n".join(self.new_file_lines).removesuffix("\n") + "\n"


def _close_lists(text: str) -> str:
    """Add forgotten list ends where only one reading is possible: a '}' inside a list ends the list first, a new
    {"path": ...} ends the file before it, and a complete last file ends the whole list. Text that was cut off stays refused."""
    out, last, open_ = [], 0, []
    for token in re.finditer(r'"(?:[^"\\]|\\.)*"|,\s*\{(?=\s*"path"\s*:)|[\[\]{}]', text, re.DOTALL):
        sign = token[0]
        if sign[0] == ",":
            out += [text[last:token.start()], *("]" if kind == "[" else "}" for kind in reversed(open_[1:]))]
            last = token.start()
            open_[1:] = ["{"]
        elif sign in "[{":
            open_.append(sign)
        elif sign in "]}":
            while sign == "}" and open_ and open_[-1] == "[":
                out += [text[last:token.start()], "]"]
                last = token.start()
                open_.pop()
            if open_:
                open_.pop()
    return "".join(out) + text[last:] + ("]" if open_ == ["["] and text.rstrip().endswith("}") else "")


def list_from_json_text(value):
    """Some models send the list of changes as JSON text, or one file without the list around it. Only a forgotten ']' is
    repaired; anything else is refused."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            try:
                value = json.loads(_close_lists(value))
            except ValueError:
                return value
    return [value] if isinstance(value, dict) else value


def shape_problems(error) -> str:
    """Say only which fields were wrong. The usual message repeats every line the model sent before the reason."""
    problems = [(".".join(map(str, item["loc"])) or "changes", item["msg"], item["type"])
                for item in error.errors(include_input=False, include_url=False)[:8]]
    logging.getLogger(__name__).warning("chat.propose_changes_shape %s", [(where[:80], kind) for where, _, kind in problems])
    return json.dumps({"status": "blocked", "written_to_github": False,
                       "reason": "Nothing was saved, because the call had the wrong shape. Correct these fields and call "
                                 "this again with every file.",
                       "problems": [f"{where}: {message}" for where, message, _ in problems],
                       "right_shape": {"plan_digest": "...", "title": "...", "summary": "...", "changes": [
                           {"path": "existing.py", "edits": [{"find_lines": ["old line"], "replace_lines": ["new line", "one more"]}]},
                           {"path": "new_file.py", "new_file_lines": ["line 1", "line 2"]}]}})


ChangeList = Annotated[list[PlanFileChange], BeforeValidator(list_from_json_text)]


class PlanChangeError(ValueError):
    def __init__(self, message: str, *, path: str | None = None, current_text: str | None = None):
        super().__init__(message)
        self.path = path
        # Lets the agent correct its edit against the real file, unless the file may hold a credential.
        safe = current_text is not None and len(current_text) <= CURRENT_TEXT_LIMIT and github.safe_text(current_text)
        self.current_text = current_text if safe else None


def resolve_plan_files(changes: Iterable[PlanFileChange], read_file: Callable[[str], str | None]) -> dict[str, str]:
    """Apply every edit to the pinned file text. Any doubt refuses the whole set."""
    changes = list(changes)
    if not changes:
        raise PlanChangeError("Provide at least one file change.")
    if len(changes) > MAX_FILES:
        raise PlanChangeError(f"At most {MAX_FILES} files can change in one pull request.")
    files: dict[str, str] = {}
    for change in changes:
        path = validate_safe_repo_path(change.path)
        if path in files:
            raise PlanChangeError(f"'{path}' is listed more than once.", path=path)
        base = read_file(path)
        if base is not None and ("\ufffd" in base or "\x00" in base):
            raise PlanChangeError(f"'{path}' is not a plain text file.", path=path)
        if change.new_file_content is not None:
            if base is None:
                files[path] = change.new_file_content
                continue
            # The whole file instead of edits. The owner still sees only the difference, so a file that lost a large part is refused.
            old, new = Counter(base.splitlines()), Counter(change.new_file_content.splitlines())
            lost, gained = (old - new).total(), (new - old).total()
            # Many lines lost with little in their place is a file that was cut off at the end.
            if lost > max(1, old.total() // 3) or lost > gained + 5:
                raise PlanChangeError(f"'{path}' already exists, and this would drop {lost} of its {old.total()} "
                                      "lines. Use edits instead.", path=path, current_text=base)
            text = change.new_file_content.replace("\n", "\r\n") if "\r\n" in base else change.new_file_content
            if text == base:
                raise PlanChangeError(f"The new text leaves '{path}' unchanged.", path=path)
            files[path] = text
            continue
        if base is None:
            raise PlanChangeError(f"'{path}' does not exist at the approved commit.", path=path)
        text, crlf = base, "\r\n" in base
        for number, edit in enumerate(change.edits, 1):
            find, replace = edit.find, edit.replace
            if crlf:
                find = find.replace("\r\n", "\n").replace("\n", "\r\n")
                replace = replace.replace("\r\n", "\n").replace("\n", "\r\n")
            count = text.count(find)
            if count != 1:
                problem = "was not found" if count == 0 else f"appears {count} times"
                raise PlanChangeError(f"Edit {number} for '{path}': the text to find {problem}. It must match exactly once.",
                                      path=path, current_text=base)
            text = text.replace(find, replace)
        if text == base:
            raise PlanChangeError(f"The edits leave '{path}' unchanged.", path=path)
        files[path] = text
    if sum(map(len, files.values())) > MAX_TOTAL_CHARS:
        raise PlanChangeError("The changed files are too large for one reviewable pull request.")
    return files


def outside_plan(paths: Iterable[str], plan_text: str) -> list[str]:
    """Files the approved plan never named, so the reviewer can be told."""
    lowered = plan_text.lower()
    return [path for path in paths if path.lower() not in lowered and path.rsplit("/", 1)[-1].lower() not in lowered]


_PAGE = re.compile(r"""@\w+\.(?:route|get|post|put|delete)\(\s*['"]([^'"]+)|\bpath\s*(?:==|in)\s*\(?\s*['"](/[^'"]*)""")
_PAGES = re.compile(r"\bpath\s+in\s*\(([^)]*)\)")
_TEST_FILE = re.compile(r"(^|/)(test_[^/]+|[^/]+_test|conftest)\.py$")


def pages_in(text: str) -> list[str]:
    """The addresses a Python web program answers, in the order they are written."""
    found = [(match.start(), match[1] or match[2]) for match in _PAGE.finditer(text)]
    found += [(match.start(), page) for match in _PAGES.finditer(text) for page in re.findall(r"""['"](/[^'"]*)""", match[1])]
    return list(dict.fromkeys(page for _, page in sorted(found, key=lambda item: item[0])))


ASKS_FOR_SERVICES = re.compile(r"\b(?:postgres\w*|redis|databases?|sql|workers?|background|queue|cache)\b", re.IGNORECASE)
# shortcut: the versions are those of 2026-12-31, raise them when one no longer installs.
SERVICES_RULES = (
    "[Postgres, Redis and a background worker. Only when this change needs one of them]\n"
    "MercurivOps makes them for this app when the merged version runs, with the passwords and the backups. So never add a compose "
    "file, a database server or a password. The program gets the address of Postgres in the setting DATABASE_URL and of Redis in "
    "REDIS_URL. Read them with os.environ.get. When one is missing the program works as it does today, for example with its "
    "file, because the tests and other computers have no server. Make the tables when the program starts, with CREATE TABLE IF "
    "NOT EXISTS. The server can restart, so open Postgres exactly like this: ConnectionPool(url, min_size=1, max_size=5, open=True, "
    "timeout=5, check=ConnectionPool.check_connection, kwargs={'autocommit': True, 'prepare_threshold': 0, 'row_factory': dict_row}). "
    "When Redis does not answer, do what the program does without it, so that a limit still holds. When Postgres does not answer, "
    "tell the person so, and never blame another part such as the AI model. A background worker is a program of its own: add the file Procfile with the line 'worker: python worker.py', and copy worker.py in the Dockerfile. It runs "
    "until it is stopped, sleeps between its jobs, writes an error down and goes on, and never blocks the web program. Add the packages to "
    "requirements.txt: psycopg[binary]==3.3.11 and psycopg_pool==3.3.4 for Postgres, redis==8.2.1 for Redis, and "
    "langgraph-checkpoint-postgres==3.3.1 when LangGraph keeps the chats (PostgresSaver(pool), then setup()). "
    "Give any other new package a version only when you know that this version exists.")


def project_sheet(documents: Iterable) -> str:
    """How this project is built and tested, read from its files, so the first try fits what is already there."""
    pages, tests, image = [], [], []
    for doc in documents:
        path, text = str(doc.path), str(doc.text or "")
        if _TEST_FILE.search(path):
            uses = re.findall(r"^\s*((?:from \S+ )?import .+|@pytest\.fixture.*|sys\.modules.+)$", text, re.MULTILINE)[:10]
            names = re.findall(r"^\s*(?:async )?def ((?:test_|setUp|client|app)\w*)", text, re.MULTILINE)[:15]
            tests.append(f"- {path}\n  starts with: {' | '.join(line.strip()[:90] for line in uses)}\n  has: {', '.join(names)}")
        elif path.endswith(".py"):
            if found := pages_in(text):
                pages.append(f"- {path}: {', '.join(found[:20])}")
        elif path.rsplit("/", 1)[-1] == "Dockerfile":
            image += [f"- {path}: {line.strip()[:120]}" for line in text.splitlines()
                      if re.match(r"\s*(FROM|WORKDIR|USER|COPY|EXPOSE|CMD|ENTRYPOINT)\b", line, re.IGNORECASE)]
    if not (pages or tests or image):
        return ""
    parts = ["[This project's code, read from its files. Use it when you write the edits]"]
    parts += ["Pages:\n" + "\n".join(pages[:10])] if pages else []
    parts += ["Tests that exist:\n" + "\n".join(tests[:10])] if tests else []
    parts += ["Container:\n" + "\n".join(image[:16]) + "\nWhat the program saves is lost with each new version, except in "
              "/data when the Dockerfile has the line VOLUME /data. So whenever you add the folder /data, also add the line VOLUME /data, "
              "after the RUN line that makes the folder and gives it to the container's user."
              ] if image else []
    parts += [SERVICES_RULES] if image else []
    parts.append("A new test loads the program the same way the existing tests do, calls the changed page or function "
                 "itself, has a name that is not used yet, and puts back every setting, module or file it changed. All old "
                 "tests must still pass together with it. Something added on the side, such as saving or logging, must "
                 "not stop the normal answer when it fails. In a README, write only values that you read in the "
                 "project's files, and keep each sentence beside the part it belongs to.")
    return "\n".join(parts)[:6500]
