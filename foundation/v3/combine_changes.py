"""Put a proposed change on top of newer code. No model: edits to different lines are combined, or it stops."""
import difflib
import re

_IMPORT = re.compile(r"\s*(import|from)\s")


def _edits(base: list[str], other: list[str]):
    ops = difflib.SequenceMatcher(None, base, other, autojunk=False).get_opcodes()
    return [(i1, i2, other[j1:j2]) for tag, i1, i2, j1, j2 in ops if tag != "equal"]


def _lines(text: str) -> list[str]:
    return (text if not text or text.endswith("\n") else text + "\n").splitlines(keepends=True)


def combine(base: str, ours: str, theirs: str) -> tuple[str, bool] | None:
    """The text with both sets of edits, and whether both added lines at one place. None: same lines edited."""
    before = _lines(base)
    mine, other = _edits(before, _lines(ours)), _edits(before, _lines(theirs))
    edits = sorted([(i1, i2, 0, new) for i1, i2, new in mine]
                   + [(i1, i2, 1, new) for i1, i2, new in other if (i1, i2, new) not in mine],
                   key=lambda edit: edit[:3])
    result, done, same_place, previous, added = [], 0, False, None, []
    for start, end, _side, new in edits:
        if start < done:
            return None
        if previous == (start, start) and start == end:
            new = [line for line in new if not (_IMPORT.match(line) and line in added)]  # both sides need it once
            same_place = same_place or bool(new)
        result += before[done:start] + new
        done, previous, added = end, (start, end), new
    text = "".join(result + before[done:])
    return (text if ours.endswith("\n") or theirs.endswith("\n") else text.removesuffix("\n")), same_place
