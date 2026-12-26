"""Turn a chat agent's exact edits for an approved plan into complete file contents.

Pure text work: nothing here writes to GitHub.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from foundation import github
from foundation.v3.github_engineering import validate_safe_repo_path

MAX_FILES = 12
MAX_TOTAL_CHARS = 200_000
CURRENT_TEXT_LIMIT = 20_000


# File text travels as a list of lines: some models cut a multi-line string at its first line break
# when it sits inside a list argument, which saved one-line files nobody asked for.
class TextEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    find_lines: list[str] = Field(
        min_length=1, max_length=400, description="Exact current text, unique in the file, one string per line.")
    replace_lines: list[str] = Field(max_length=800, description="Text that takes its place, one string per line.")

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
    new_file_lines: list[str] | None = Field(
        default=None, min_length=1, max_length=4_000,
        description="The complete file, one string per line. Only for a file that does not exist yet.")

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


def list_from_json_text(value):
    """Some models send the list of changes as JSON text. Valid JSON is read; anything else is refused."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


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
        if change.new_file_content is not None:
            if base is not None:
                raise PlanChangeError(f"'{path}' already exists. Use edits instead.", path=path, current_text=base)
            files[path] = change.new_file_content
            continue
        if base is None:
            raise PlanChangeError(f"'{path}' does not exist at the approved commit.", path=path)
        if "\ufffd" in base or "\x00" in base:
            raise PlanChangeError(f"'{path}' is not a plain text file.", path=path)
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
