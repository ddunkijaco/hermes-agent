"""The one cause line a failed script run is filed and labelled under.

A script that imports Hermes in a child process prints the dashboard basic-auth startup warning
(the child env deliberately lacks the dashboard password) before whatever really broke, so the
runner envelope's first characters are the same harmless warning for every failure.
"""

from __future__ import annotations

from cron.failure_cause import script_failure_cause

CHILD_WARNING = (
    "dashboard-auth-basic: dashboard.basic_auth.username is set but neither password_hash nor "
    "password is configured. Provide one of them (password_hash is preferred — compute it with "
    "plugins.dashboard_auth.basic.hash_password)."
)
GEMINI_KEY_LINE = (
    "Provider 'gemini' is set in config.yaml but no API key was found. Set the GEMINI_API_KEY "
    "environment variable, or switch to a different provider with `hermes model`."
)
HF_ADVISORY = (
    "Warning: You are sending unauthenticated requests to the HF Hub. Please set a HF_TOKEN to "
    "enable higher rate limits and faster downloads."
)


def envelope(code: int = 1, *, stderr: str = "", stdout: str = "") -> str:
    """The failure text ``cron.scheduler_script._run_job_script`` returns for a non-zero exit."""
    parts = [f"Script exited with code {code}"]
    if stderr:
        parts.append(f"stderr:\n{stderr}")
    if stdout:
        parts.append(f"stdout:\n{stdout}")
    return "\n".join(parts)


def test_child_warning_is_skipped_for_the_line_after_it():
    error = envelope(stderr=f"{CHILD_WARNING}\nbackup target /mnt/pg is unavailable")

    assert script_failure_cause(error) == "backup target /mnt/pg is unavailable"


def test_explicit_exception_line_beats_earlier_chatter():
    stderr = "\n".join([
        CHILD_WARNING,
        "loading 3 feeds",
        "Traceback (most recent call last):",
        '  File "/scripts/x.py", line 4, in <module>',
        '    raise KeyError("feed_url")',
        "KeyError: 'feed_url'",
    ])

    assert script_failure_cause(envelope(stderr=stderr)) == "KeyError: 'feed_url'"


def test_error_prefixed_line_counts_as_explicit():
    stderr = f"{CHILD_WARNING}\nsyncing 12 items\nerror: remote rejected the push"

    assert script_failure_cause(envelope(stderr=stderr)) == "error: remote rejected the push"


def test_stdout_cause_used_when_stderr_has_only_the_warning():
    error = envelope(stderr=CHILD_WARNING, stdout="checking session\nFATAL: signed out of the store account")

    assert script_failure_cause(error) == "FATAL: signed out of the store account"


def test_stderr_explicit_line_beats_stdout_explicit_line():
    error = envelope(stderr=f"{CHILD_WARNING}\nRuntimeError: lock held", stdout="Error: partial run")

    assert script_failure_cause(error) == "RuntimeError: lock held"


def test_first_real_line_when_nothing_is_explicit():
    error = envelope(stderr=f"{CHILD_WARNING}\n{GEMINI_KEY_LINE}\n{HF_ADVISORY}")

    assert script_failure_cause(error) == GEMINI_KEY_LINE


def test_warning_alone_is_kept_as_the_cause():
    assert script_failure_cause(envelope(stderr=CHILD_WARNING)) == CHILD_WARNING


def test_warning_followed_only_by_blank_lines_is_kept():
    assert script_failure_cause(envelope(stderr=f"{CHILD_WARNING}\n\n   \n")) == CHILD_WARNING


def test_genuine_dashboard_auth_failure_is_not_filtered():
    gateway_side = "dashboard-auth-basic: login failed for user 'admin': password does not match"
    error = envelope(stderr=f"{gateway_side}\nretrying in 5s")

    assert script_failure_cause(error) == gateway_side


def test_no_output_keeps_the_exit_code_line():
    assert script_failure_cause(envelope(2)) == "Script exited with code 2"


def test_long_warning_preamble_still_yields_the_real_cause():
    preamble = "\n".join([CHILD_WARNING] * 4)
    assert len(preamble) > 500

    error = envelope(stderr=f"{preamble}\nConnectionRefusedError: [Errno 111] postgres:5432")

    assert script_failure_cause(error) == "ConnectionRefusedError: [Errno 111] postgres:5432"


def test_crash_after_logged_retries_is_keyed_on_the_crash():
    stderr = "\n".join([
        CHILD_WARNING,
        "2026-12-13 10:00:01,123 ERROR urllib3 retrying (1/3)",
        "Traceback (most recent call last):",
        '  File "/scripts/x.py", line 9, in <module>',
        "ConnectionError: host down",
    ])

    assert script_failure_cause(envelope(stderr=stderr)) == "ConnectionError: host down"


def test_chained_traceback_is_keyed_on_the_final_exception():
    stderr = "\n".join([
        "Traceback (most recent call last):",
        '  File "/scripts/x.py", line 3, in <module>',
        "KeyError: 'a'",
        "",
        "During handling of the above exception, another exception occurred:",
        "",
        "Traceback (most recent call last):",
        '  File "/scripts/x.py", line 5, in <module>',
        "RuntimeError: feed broken",
    ])

    assert script_failure_cause(envelope(stderr=stderr)) == "RuntimeError: feed broken"


def test_error_word_mid_line_is_not_an_error_line():
    error = envelope(stderr="checked 3 feeds, last error: none\nTypeError: x")

    assert script_failure_cause(error) == "TypeError: x"


def test_fatal_line_quoting_the_warning_text_is_kept():
    error = envelope(stderr=f"FATAL: {CHILD_WARNING} (gateway refused)\nmore")

    assert script_failure_cause(error) == f"FATAL: {CHILD_WARNING} (gateway refused)"


def _traceback(*frames_then_exception: str) -> str:
    return "\n".join(["Traceback (most recent call last):", *frames_then_exception])


def test_bare_assert_names_its_frame():
    stderr = _traceback(
        '  File "/scripts/x.py", line 3, in <module>',
        "    main()",
        '  File "/scripts/x.py", line 9, in main',
        "    assert rows",
        "           ^^^^",
        "AssertionError",
    )

    assert script_failure_cause(envelope(stderr=stderr)) == 'AssertionError (File "/scripts/x.py", line 9)'


def test_message_less_raise_and_interrupt_are_the_cause_not_the_header():
    for exception in ("RuntimeError", "KeyboardInterrupt"):
        stderr = _traceback('  File "/scripts/x.py", line 4, in <module>', f"    raise {exception}", exception)

        assert script_failure_cause(envelope(stderr=stderr)) == f'{exception} (File "/scripts/x.py", line 4)'


def test_exception_types_not_named_error_are_found_from_the_traceback():
    for exception in (
        "subprocess.TimeoutExpired: Command '['rsync', '-a']' timed out after 30 seconds",
        "requests.exceptions.ReadTimeout: HTTPSConnectionPool(host='x.test', port=443): Read timed out.",
    ):
        stderr = _traceback('  File "/scripts/x.py", line 7, in <module>', "    run()", exception)

        assert script_failure_cause(envelope(stderr=f"{CHILD_WARNING}\n{stderr}")) == exception


def test_exception_group_traceback_is_keyed_on_the_group():
    """The shape Python prints: the group's own line sits inside the box, nothing at column 0."""
    stderr = "\n".join([
        "  + Exception Group Traceback (most recent call last):",
        '  |   File "/scripts/x.py", line 1, in <module>',
        "  |     raise ExceptionGroup('many', [ValueError('a'), TypeError('b')])",
        "  | ExceptionGroup: many (2 sub-exceptions)",
        "  +-+---------------- 1 ----------------",
        "    | ValueError: a",
        "    +---------------- 2 ----------------",
        "    | TypeError: b",
        "    +------------------------------------",
    ])

    assert script_failure_cause(envelope(stderr=stderr)) == "ExceptionGroup: many (2 sub-exceptions)"


def test_output_after_a_logged_traceback_is_not_the_cause():
    """``log.exception(...)`` then more logging, or ``traceback.print_exc()`` then a summary print:
    the traceback is not the end of the stream, and what follows it is not what broke."""
    logged = "\n".join([
        "2026-12-13 23:33:08,445 ERROR import failed",
        "Traceback (most recent call last):",
        '  File "/scripts/job.py", line 5, in <module>',
        "    {}['feed_url']",
        "    ~~^^^^^^^^^^^^",
        "KeyError: 'feed_url'",
        "2026-12-13 23:33:08,446 WARNING wrote report for 3 feeds",
    ])
    printed = "\n".join([
        "Traceback (most recent call last):",
        '  File "/scripts/job.py", line 3, in <module>',
        "    int('x')",
        "    ~~~^^^^^",
        "ValueError: invalid literal for int() with base 10: 'x'",
        "processed 41 of 42 rows",
    ])

    assert script_failure_cause(envelope(stderr=logged)) == "KeyError: 'feed_url'"
    assert script_failure_cause(envelope(stderr=printed)) == "ValueError: invalid literal for int() with base 10: 'x'"


def test_notes_and_multi_line_messages_keep_the_exception_line():
    frame = ['  File "/scripts/job.py", line 3, in <module>', "    raise e"]
    cases = {
        "ValueError: bad row": ["ValueError: bad row", "while importing feed 3"],
        "ValueError: first line": ["ValueError: first line", "second line"],
        "pydantic_core._pydantic_core.ValidationError: 1 validation error for M": [
            "pydantic_core._pydantic_core.ValidationError: 1 validation error for M",
            "url",
            "  Field required [type=missing, input_value={}, input_type=dict]",
        ],
        'ValueError (File "/scripts/job.py", line 3)': ["ValueError", "feed 3"],
    }
    for expected, tail in cases.items():
        assert script_failure_cause(envelope(stderr=_traceback(*frame, *tail))) == expected


def test_forced_colour_traceback_is_read_without_its_escape_codes():
    """``PYTHON_COLORS=1``/``FORCE_COLOR=1`` colour tracebacks even into a pipe."""
    stderr = "\n".join([
        "Traceback (most recent call last):",
        '  File \x1b[35m"/scripts/job.py"\x1b[0m, line \x1b[35m2\x1b[0m, in \x1b[35m<module>\x1b[0m',
        "    assert rows",
        "\x1b[1;35mAssertionError\x1b[0m",
    ])

    assert script_failure_cause(envelope(stderr=stderr)) == 'AssertionError (File "/scripts/job.py", line 2)'


def test_an_ignored_exception_is_not_the_cause():
    """Python reports an exception raised in ``__del__`` (or another unraisable hook) and carries on;
    the run then fails for its own reason."""
    stderr = "\n".join([
        "Exception ignored while calling deallocator <function A.__del__ at 0x14b7c81547d0>:",
        "Traceback (most recent call last):",
        '  File "/scripts/job.py", line 4, in __del__',
        "ValueError: in del",
        "fatal: config missing",
    ])

    assert script_failure_cause(envelope(stderr=stderr)) == "fatal: config missing"


def test_traceback_header_alone_is_never_the_cause():
    error = envelope(stderr="Traceback (most recent call last):", stdout="partial sync of 3 feeds")

    assert script_failure_cause(error) == "partial sync of 3 feeds"


def test_non_runner_text_has_no_script_cause():
    assert script_failure_cause("Provider timeout: read timed out") is None
    assert script_failure_cause("Script timed out after 60s: /scripts/x.py") is None
