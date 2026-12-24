"""Separate what a person typed from the text the Orca IDE puts in front of it.

Orca sends its status notes, changed memory files and rules in the same user message as the typed text.
They are recognised only at the very start and only in the exact forms Orca writes: anything else is
taken for the user's own words and kept, so a message that quotes a note stays whole.
"""

import re
from collections.abc import Callable

_EOL = r"(?=\n|\Z)"

_NOTE = re.compile(
    r"(?:\[Orca: [^\]\n]*\]"
    r"|\[Orca sent this (?:automation run|background update)\. [^\]\n]*\]"
    r"|\[You have no skills from linked projects now; [^\]\n]*\]"
    r"|You have new orchestration messages\. (?:Read them with the `check` command above, then continue"
    r"|They arrive next, one at a time; act on each)\."
    r"|You have \d+ orchestration messages?(?: \([^)\n]*\))?\. Run `[^`\n]* orchestration check[^`\n]*`\.)" + _EOL
)
# The notes that carry a quoted ``<<<`` block; after any other note such a block is the user's own text.
_QUOTING_NOTE = re.compile(
    r"\[Orca: your (?:other chats active|live work now|MEMORY\.md,)|.*not instructions(?:\.|\)\.?)\]\Z"
)
_FENCE_OPEN = re.compile(r"\n(<{3,})\n")
# A note that quotes a block inside its brackets.
_WRAPPING_NOTE = re.compile(rf"\[Orca: [^\]\n]*:{_EOL}")
_WRAPPING_NOTE_CLOSE = re.compile(rf"\n[^\]\n]*\]{_EOL}")

_RESULTS = re.compile(
    r"\[Since your last message: (\d{1,6}) automation results? arrived[^\n]*(?:\n\+(\d{1,6}) earlier results?(?=\n))?"
)

_MEMORY = re.compile(rf"\[Your MEMORY\.md changed [^\]\n]*\]{_EOL}")
_MEMORY_CUT = re.compile(rf"\s*\(\d+ more lines? in MEMORY\.md not loaded\){_EOL}")
_CHANGE = re.compile(r"\n(?:Added|Removed):(?=\n<<<)")
_TOPICS = re.compile(rf"\[Your memory/ topic files changed [^\]\n]*\]{_EOL}")
_TOPIC = re.compile(
    r"\n(?:(?:New|Changed): memory/[^/\n]*\.md, read it if relevant|Deleted: memory/[^/\n]*\.md"
    rf"|(?P<edited>Changed: memory/[^/\n]*\.md)|\(\d+ more changed; list memory/ to see them\)){_EOL}"
)

_FIRST_RUN = re.compile(
    rf"\[Orca: you are in your first run [^\]\n]*\](?:\n(?!\[)[^\n]*)*?\n[^\n]* Explain a feature when it comes up\.{_EOL}"
)
# Free text with no closing mark. Orca writes one of the ``_AFTER_RULES`` heads next, or the typed text.
_RULES = re.compile(
    r"\[(?:Your SOUL\.md was updated; |Orca rules update: |The skills from your linked projects, |Orca: you are in your first run )"
    rf"[^\]\n]*\]{_EOL}"
)
_AFTER_RULES = re.compile(
    r"\n(?=\[(?:Your (?:SOUL\.md was updated; |MEMORY\.md changed |memory/ topic files changed )"
    r"|The skills from your linked projects, |You have no skills from linked projects now; |Since your last message: "
    r"|Orca: (?:your (?:other chats active|live work now|items in Needs you) |no other chats active |you have no live work now"
    r"|if you asked your owner a question |Items? \d|\d+ messages, oldest first; ))|──── From: )"
)

_DISPATCH = "You are working inside Orca, a multi-agent IDE."
_TASK = "\n=== TASK ===\n"
_MAIL = re.compile(r"──── From: [^\n]+ \([a-z_]+\) ────\nSubject: ([^\n]*)(?=\n|\Z)")


def _fence_end(text: str, at: int) -> int:
    """End of the quoted block that starts on the next line; ``at`` when there is none.

    Orca closes a block with more ``>`` than any run of them inside it, so the first match is the end.
    """
    opened = _FENCE_OPEN.match(text, at)
    if not opened:
        return at
    close = "\n" + ">" * len(opened[1])
    end = text.find(close, opened.end() - 1)
    return at if end == -1 else end + len(close)


def _note_end(text: str, at: int) -> int:
    note = _NOTE.match(text, at)
    if not note:
        return at
    return _fence_end(text, note.end()) if _QUOTING_NOTE.match(note[0]) else note.end()


def _wrapping_note_end(text: str, at: int) -> int:
    note = _WRAPPING_NOTE.match(text, at)
    fence_end = _fence_end(text, note.end()) if note else at
    if not note or fence_end == note.end():
        return at
    close = _WRAPPING_NOTE_CLOSE.match(text, fence_end)
    return close.end() if close else at


def _results_end(text: str, at: int) -> int:
    """The head says how many results follow, one ``- `` line each; the last one closes the bracket."""
    head = _RESULTS.match(text, at)
    if not head:
        return at
    end = head.end()
    for _ in range(int(head[1]) - int(head[2] or 0)):
        if not text.startswith("\n- ", end):
            return at
        line_end = text.find("\n", end + 1)
        end = len(text) if line_end == -1 else line_end
    return end if text[end - 1] == "]" else at


def _changes_end(text: str, at: int) -> int:
    """End of the ``Added:`` / ``Removed:`` blocks that start on the next line."""
    while change := _CHANGE.match(text, at):
        end = _fence_end(text, change.end())
        if end == change.end():
            break
        at = end
    return at


def _memory_end(text: str, at: int) -> int:
    head = _MEMORY.match(text, at)
    if not head:
        return at
    end = _changes_end(text, head.end())
    cut = _MEMORY_CUT.match(text, end)
    return cut.end() if cut else end


def _topics_end(text: str, at: int) -> int:
    head = _TOPICS.match(text, at)
    if not head:
        return at
    end = head.end()
    while line := _TOPIC.match(text, end):
        end = _changes_end(text, line.end()) if line["edited"] else line.end()
    return end


def _rules_end(text: str, at: int) -> int:
    """End of a rules text, or ``at`` when nothing shows where it stops and the typed text starts."""
    if first_run := _FIRST_RUN.match(text, at):
        return first_run.end()
    head = _RULES.match(text, at)
    following = _AFTER_RULES.search(text, head.end()) if head else None
    return following.end() if following else at


# Rules before notes: the first-run rules open like a one-line note.
_ENDS: tuple[Callable[[str, int], int], ...] = (
    _rules_end, _note_end, _wrapping_note_end, _results_end, _memory_end, _topics_end,
)


def _skip_notes(text: str) -> str:
    start = at = len(text) - len(text.lstrip())
    while end := next((end for find_end in _ENDS if (end := find_end(text, at)) > at), 0):
        at = end
        while at < len(text) and text[at].isspace():
            at += 1
    return text if at == start else text[at:]


def strip_orca_notes(text: str) -> str:
    """``text`` without what Orca put in front of it; unchanged when it starts with none of Orca's text.

    A dispatched worker's opener reduces to its task, agent mail to its subject and body, and a message
    of notes alone to ``""``.
    """
    rest = _skip_notes(text)
    if rest.startswith(_DISPATCH) and _TASK in rest:
        rest = _skip_notes(rest.partition(_TASK)[2])
    if mail := _MAIL.match(rest):
        rest = mail[1] + rest[mail.end():]
    return rest
