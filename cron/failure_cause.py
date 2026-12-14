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

# Lines that state the failure, strongest first. An exception line (``KeyError: ...``) wins, and the
# LAST one in a stream: it ends the traceback, and in a chained traceback it is the exception that
# escaped. Then a line that starts with ``error:``/``fatal:`` or carries a logger level token.
# "error" mid-sentence ("last error: none") is neither.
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


def _real_lines(stream: str) -> list[str]:
    return [line.strip() for line in stream.splitlines() if line.strip()]


def script_failure_cause(error: str) -> Optional[str]:
    """The diagnostic line of a script-runner exit envelope, or None when *error* is not one.

    Order: the child-only dashboard warning is dropped when another real line follows it; then,
    stderr before stdout, a stream's last exception line, else its first logged error line; else
    the first remaining line. A run with no output keeps its ``Script exited with code N`` head
    rather than inventing a cause.
    """
    text = str(error or "").strip()
    head = _RUNNER_HEAD.match(text)
    if head is None:
        return None
    stderr, stdout = _split_streams(text[head.end():])
    streams = [_real_lines(stderr), _real_lines(stdout)]
    lines = [line for stream in streams for line in stream]
    if not lines:
        return head.group(0)
    if not all(_is_child_warning(line) for line in lines):
        streams = [[line for line in s if not _is_child_warning(line)] for s in streams]
    for stream in streams:
        exceptions = [line for line in stream if _EXCEPTION_LINE.match(line)]
        if exceptions:
            return exceptions[-1]
        logged = next((line for line in stream if _LOGGED_ERROR_LINE.search(line)), None)
        if logged is not None:
            return logged
    return next(line for stream in streams for line in stream)


def _is_child_warning(line: str) -> bool:
    return line.startswith(_CHILD_DASHBOARD_WARNING)
