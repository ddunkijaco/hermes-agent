"""The one line a failed cron script run is filed and labelled under.

``cron.scheduler_script._run_job_script`` reports a non-zero exit as an envelope: the exit code,
then all of stderr, then all of stdout. Its head is the same for every failure of a script that
prints a startup warning first, so keying incidents on the head merges distinct causes and
labels them by the warning's words. ``script_failure_cause`` picks the diagnostic line instead.
The full envelope is untouched: it stays in the run output and the incident's stored error.
"""

from __future__ import annotations

import re
from typing import Optional

_RUNNER_HEAD = re.compile(r"Script exited with code -?\d+")
_STDOUT_MARKER = "\nstdout:\n"
_STDERR_MARKER = "\nstderr:\n"

# A child process that imports Hermes gets the dashboard username but not its password (the
# password is a protected secret the subprocess env policy strips), so the basic-auth plugin
# warns on every script run. Only this exact wording is benign; a gateway-side auth failure is
# worded differently and stays visible.
_CHILD_DASHBOARD_WARNING = (
    "dashboard-auth-basic: dashboard.basic_auth.username is set but neither password_hash nor "
    "password is configured"
)

# A stream's traceback names the failure structurally: after its last ``Traceback (most recent call
# last):`` header, the exception line is the FIRST line at column 0 (frames and source lines are
# indented). Anything after it is not the exception: a note, the rest of a multi-line message
# (pydantic's field list), or whatever the script logged or printed after ``log.exception`` /
# ``traceback.print_exc()``. That holds for exceptions not named ``...Error`` (``KeyboardInterrupt``,
# ``subprocess.TimeoutExpired``, ``requests.exceptions.ReadTimeout``) and in a chained traceback
# picks the exception that escaped. A message-less one (a bare ``assert`` -> ``AssertionError``)
# gets its innermost ``File "...", line N`` frame so two crashes on different lines stay apart.
# An exception group's traceback (``+ Exception Group Traceback ...``) boxes everything, its own
# ``ExceptionGroup: ...`` line included, behind ``|``; that line stands in for the column-0 one.
_TRACEBACK_HEADER = "Traceback (most recent call last):"
# Python reports an exception from ``__del__`` or another unraisable hook as "Exception ignored ...",
# with a traceback, and carries on: that block never says why the run failed.
_IGNORED_PREFIX = "Exception ignored"
# ``PYTHON_COLORS=1`` / ``FORCE_COLOR=1`` colour tracebacks even when stderr is a pipe.
_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
_FRAME_LINE = re.compile(r'^[\s|]+(File ".*", line \d+)')
_GROUP_LINE = re.compile(r"^\s*\|\s([\w.]*ExceptionGroup\b.*)$")
# Without a traceback: a logged exception line (``KeyError: ...``), the last one; then a line that
# starts with ``error:``/``fatal:`` or carries a logger level token. "error" mid-sentence ("last
# error: none") is neither.
_EXCEPTION_LINE = re.compile(r"^[\w.]*(?:Error|Exception|Exit)\s*:")
_LOGGED_ERROR_LINE = re.compile(r"^(?i:error|fatal)\s*:|\b(?:ERROR|FATAL|CRITICAL)\b")


def _split_streams(body: str) -> tuple[str, str]:
    """``(stderr, stdout)`` from the envelope text after its head line."""
    if body.startswith(_STDOUT_MARKER):
        return "", body[len(_STDOUT_MARKER):]
    if body.startswith(_STDERR_MARKER):
        stderr, _, stdout = body[len(_STDERR_MARKER):].partition(_STDOUT_MARKER)
        return stderr, stdout
    return "", ""


def _is_child_warning(line: str) -> bool:
    return line.startswith(_CHILD_DASHBOARD_WARNING)


def _is_traceback_header(line: str) -> bool:
    return line.strip().endswith(_TRACEBACK_HEADER)


def _traceback_exception(lines: list[str]) -> Optional[str]:
    """The exception line of the stream's last traceback (raw lines, indentation kept), or None."""
    headers = [i for i, line in enumerate(lines) if _is_traceback_header(line)]
    if not headers:
        return None
    tail = lines[headers[-1] + 1:]
    end = next((i for i, line in enumerate(tail) if line[:1].strip()), None)
    if end is None:
        return next((m.group(1) for line in tail if (m := _GROUP_LINE.match(line))), None)
    exception = tail[end].rstrip()
    if ":" in exception:
        return exception
    frame = next((m.group(1) for line in reversed(tail[:end]) if (m := _FRAME_LINE.match(line))), None)
    return f"{exception} ({frame})" if frame else exception


def _drop_ignored_tracebacks(lines: list[str]) -> list[str]:
    """``lines`` without each "Exception ignored ..." block (its line, traceback and exception line)."""
    kept: list[str] = []
    skipping = False
    for line in lines:
        if line.startswith(_IGNORED_PREFIX):
            skipping = True
        elif skipping and line[:1].strip() and not _is_traceback_header(line):
            skipping = False  # this column-0 line is the ignored exception itself
        elif not skipping:
            kept.append(line)
    return kept


def _stream_cause(lines: list[str]) -> Optional[str]:
    if (exception := _traceback_exception(lines)) is not None:
        return exception
    stripped = [line.strip() for line in lines if line.strip()]
    exceptions = [line for line in stripped if _EXCEPTION_LINE.match(line)]
    if exceptions:
        return exceptions[-1]
    return next((line for line in stripped if _LOGGED_ERROR_LINE.search(line)), None)


def script_failure_cause(error: str) -> Optional[str]:
    """The diagnostic line of a script-runner exit envelope, or None when *error* is not one.

    Order: the child-only dashboard warning is dropped when another real line follows it; then,
    stderr before stdout, the exception line of a stream's last traceback, else its last logged
    exception line, else its first logged error line; else the first remaining line (never a
    traceback header). A run with no output keeps its ``Script exited with code N`` head rather
    than inventing a cause.
    """
    text = str(error or "").strip()
    head = _RUNNER_HEAD.match(text)
    if head is None:
        return None
    streams = [
        _drop_ignored_tracebacks([_ANSI_SGR.sub("", line) for line in s.splitlines() if line.strip()])
        for s in _split_streams(text[head.end():])
    ]
    lines = [line for stream in streams for line in stream]
    if not lines:
        return head.group(0)
    if not all(_is_child_warning(line) for line in lines):
        streams = [[line for line in s if not _is_child_warning(line)] for s in streams]
    for stream in streams:
        if (cause := _stream_cause(stream)) is not None:
            return cause
    rest = [line.strip() for stream in streams for line in stream if not _is_traceback_header(line)]
    return rest[0] if rest else head.group(0)
