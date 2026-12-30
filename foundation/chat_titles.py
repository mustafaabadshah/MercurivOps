"""A short name for a chat, worked out from its first question. Nothing saved is rewritten."""
import re

# Words a name must not end on when the question was cut.
_DANGLING = frozenset("a an and as at by called for from if in is it its me my of on or so that the then to when which with".split())


def short_title(question: str, words: int = 6, width: int = 48) -> str:
    text = " ".join(question.split())
    # The first sentence or clause. A dot inside a file name such as app.py does not end it.
    first = re.split(r"[.!?:;](?=\s|$)", text, maxsplit=1)[0].strip() or text
    whole = first.split()
    chosen: list[str] = []
    for word in whole:
        if len(chosen) == words or len(" ".join([*chosen, word])) > width:
            break
        chosen.append(word)
    if not chosen:
        return first[:width]
    if len(chosen) < len(whole):
        while len(chosen) > 2 and chosen[-1].strip(",").lower() in _DANGLING:
            chosen.pop()
    return " ".join(chosen).rstrip(",")
