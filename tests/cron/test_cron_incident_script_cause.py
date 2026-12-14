"""A failed ``no_agent`` script is filed and labelled under its cause line, not the runner head.

A script that imports Hermes prints the child-side dashboard basic-auth warning (223 characters)
to stderr before anything else. Keyed on the first 200 characters of the runner envelope, every
failure of such a script shared one incident, so acking one cause silenced the next; labelled by
scanning the whole text, the warning's "auth" (or an advisory's "higher rate limits") won.
"""

from __future__ import annotations

import pytest

from cron import incidents
import cron.scheduler as sched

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
    parts = [f"Script exited with code {code}"]
    if stderr:
        parts.append(f"stderr:\n{stderr}")
    if stdout:
        parts.append(f"stdout:\n{stdout}")
    return "\n".join(parts)


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(incidents, "EXECUTIONS_FILE", tmp_path / "cron" / "executions.db")
    monkeypatch.setattr(sched, "_failure_repeat_alert_hours", lambda: 6.0)
    return incidents


def _script_job():
    return {"id": "nightly-script", "name": "nightly script", "no_agent": True, "script": "x.py"}


def _file(job, error):
    """File one failing run; returns ``(withheld, incident row)``."""
    withheld, incident_id = sched._upsert_incident_for_failure(job, error)
    assert incident_id is not None, "the incident store must record the failure"
    return withheld, incidents.get_incident(incident_id)


def test_two_causes_after_the_same_warning_are_two_incidents(store):
    job = _script_job()
    _, first = _file(job, envelope(stderr=f"{CHILD_WARNING}\n{GEMINI_KEY_LINE}"))
    store.ack_incident(first["id"])

    withheld, second = _file(job, envelope(stderr=f"{CHILD_WARNING}\nbackup target /mnt/pg is unavailable"))

    assert second["id"] != first["id"]
    assert withheld is False, "a new cause must alert even though the first one was acked"


def test_same_cause_with_and_without_the_warning_is_one_incident(store):
    job = _script_job()
    _, with_warning = _file(job, envelope(stderr=f"{CHILD_WARNING}\nKeyError: 'feed_url'"))
    _, without = _file(job, envelope(stderr="KeyError: 'feed_url'"))

    assert with_warning["id"] == without["id"]
    assert store.count_incidents() == 1


def test_stdout_cause_keys_the_incident_when_stderr_has_only_the_warning(store):
    job = _script_job()
    _, first = _file(job, envelope(stderr=CHILD_WARNING, stdout="FATAL: signed out of the store account"))
    _, second = _file(job, envelope(stderr=CHILD_WARNING, stdout="FATAL: store returned HTTP 503"))

    assert first["id"] != second["id"]


def test_long_warning_preamble_still_keys_on_the_real_cause(store):
    job = _script_job()
    preamble = "\n".join([CHILD_WARNING] * 4)
    assert len(preamble) > 500
    _, first = _file(job, envelope(stderr=f"{preamble}\nConnectionRefusedError: postgres:5432"))
    _, second = _file(job, envelope(stderr=f"{preamble}\nPermissionError: /mnt/backup"))

    assert first["id"] != second["id"]


def test_advisory_and_warning_do_not_label_a_missing_key_as_rate_limit(store):
    """The field case: warning, then the missing-key line, then a model download's advisory."""
    error = envelope(stderr=f"{CHILD_WARNING}\n{GEMINI_KEY_LINE}\n{HF_ADVISORY}")

    _, row = _file(_script_job(), error)

    assert row["failure_type"] == "config"


def test_warning_does_not_label_a_script_failure_auth(store):
    _, row = _file(_script_job(), envelope(stderr=f"{CHILD_WARNING}\nKeyError: 'feed_url'"))

    assert row["failure_type"] == "script"


def test_incident_keeps_the_full_error_text(store):
    error = envelope(stderr=f"{CHILD_WARNING}\nKeyError: 'feed_url'")

    _, row = _file(_script_job(), error)

    assert row["error"].startswith("Script exited with code 1\nstderr:\ndashboard-auth-basic")


def test_agent_job_errors_are_still_keyed_on_their_own_text(store):
    """Only ``no_agent`` runs carry the script-runner envelope; agent errors are untouched."""
    job = {"id": "agent-job", "name": "agent job"}
    _, first = _file(job, "Provider timeout: read timed out")
    _, again = _file(job, "PROVIDER TIMEOUT: read timed out")

    assert first["id"] == again["id"]
    assert first["failure_type"] == "timeout"


def test_notice_neither_leads_with_the_warning_nor_echoes_the_cause():
    """The chat notice for a script failure never carries captured output (it may hold
    credentials the script printed); the cause line only keys and labels the incident."""
    job = _script_job()
    for cause in (GEMINI_KEY_LINE, "backup target /mnt/pg is unavailable"):
        notice = sched._summarize_cron_failure_for_delivery(job, envelope(stderr=f"{CHILD_WARNING}\n{cause}"))

        assert "No model was invoked" in notice
        assert "dashboard" not in notice and cause not in notice


@pytest.mark.parametrize("error", [
    "HTTP 429 Too Many Requests",
    "openai.RateLimitError: Error code: 429",
    "Rate limit exceeded for model x",
    "Quota exceeded for metric generate_requests",
    "too many requests, slow down",
    "You've hit your usage limit. Try again in 3 hours.",
])
def test_real_throttling_is_rate_limit(error):
    assert incidents._classify_failure_type(error) == "rate_limit"


@pytest.mark.parametrize("error", [
    "Please set a HF_TOKEN to enable higher rate limits and faster downloads.",
    "To get higher rate limits, set HF_TOKEN.",
    "Daily quota report written to /tmp/q.json, then the job crashed",
])
def test_advice_text_is_not_rate_limit(error):
    assert incidents._classify_failure_type(error) != "rate_limit"
