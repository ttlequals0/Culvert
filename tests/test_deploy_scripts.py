"""The deploy helpers with fake commands and a fake health endpoint, so nothing is contacted."""

import json
import subprocess
from pathlib import Path

import pytest

import check_deploy_health as health
import deploy_rollback as rb
import redaction

LIVE = "11111111-aaaa-bbbb-cccc-222222222222"
DEPLOYMENT = {"versions": [{"version_id": LIVE, "percentage": 100}]}
STATUS_OUTPUT = f"some log line\n{json.dumps(DEPLOYMENT)}\n"
OK = {"status": "ok", "version": "0.0.1"}
TARGET = rb.Target(LIVE, "0.0.1")


def done(out: str = "", err: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, out, err)


def no_sleep(seconds: float) -> None:
    return None


class Answers:
    """A fetch that returns or raises each queued answer in turn, then repeats the last."""

    def __init__(self, *answers: dict[str, object] | Exception) -> None:
        self.answers = list(answers)
        self.urls: list[str] = []

    def __call__(self, url: str) -> dict[str, object]:
        self.urls.append(url)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def wait(fetch: Answers, attempts: int = 5) -> tuple[str | None, list[float]]:
    sleeps: list[float] = []
    result = health.wait_for_deploy(
        "https://example.com/", "0.2.0", fetch, sleeps.append, attempts, 7.0
    )
    return result, sleeps


def test_ok_at_the_expected_version_passes_at_once_on_the_v1_route() -> None:
    fetch = Answers({"status": "ok", "version": "0.2.0"})
    assert wait(fetch) == (None, [])
    assert fetch.urls == ["https://example.com/v1/health"]


def test_an_old_version_is_retried_until_the_new_one_answers() -> None:
    fetch = Answers(
        {"status": "ok", "version": "0.1.0"}, OSError("reset"), {"status": "ok", "version": "0.2.0"}
    )
    assert wait(fetch) == (None, [7.0, 7.0])


def test_a_version_that_never_matches_fails_with_the_reason() -> None:
    result, sleeps = wait(Answers({"status": "ok", "version": "0.1.0"}), attempts=3)
    assert result == "version is '0.1.0', expected '0.2.0'"
    assert len(sleeps) == 2


def test_a_status_other_than_ok_fails() -> None:
    result, _ = wait(Answers({"status": "degraded", "version": "0.2.0"}), attempts=2)
    assert result == "status is 'degraded'"


def test_source_version_reads_version_py() -> None:
    from app.version import __version__

    assert health.source_version() == __version__


def test_parse_deployment_skips_log_lines_and_other_objects() -> None:
    text = f'info {{"a": 1}}\n{json.dumps(DEPLOYMENT)}\ntrailing'
    assert rb.parse_deployment(text) == DEPLOYMENT
    with pytest.raises(ValueError):
        rb.parse_deployment("no json here")


def test_serving_version_needs_exactly_one_version_at_100_percent() -> None:
    assert rb.serving_version(DEPLOYMENT) == LIVE
    split = {
        "versions": [{"version_id": "a", "percentage": 50}, {"version_id": "b", "percentage": 50}]
    }
    assert rb.serving_version(split) is None
    assert rb.serving_version({}) is None


def test_record_target_returns_the_live_version_and_app_version() -> None:
    seen: list[list[str]] = []

    def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        return done(STATUS_OUTPUT)

    fetched: list[str] = []

    def fetch(url: str) -> dict[str, object]:
        fetched.append(url)
        return OK

    assert rb.record_target("https://example.com/", run, fetch) == TARGET
    assert seen == [["uv", "run", "pywrangler", "deployments", "status", "--json"]]
    assert fetched == ["https://example.com/v1/health"]


def test_a_first_deploy_has_no_target_and_is_not_retried() -> None:
    calls: list[list[str]] = []

    def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return done(err="The Worker culvert has no deployments.", code=1)

    with pytest.raises(LookupError, match="first deploy"):
        rb.record_target("https://example.com", run, Answers(OK), no_sleep)
    assert len(calls) == 1


def test_an_unreadable_deployment_is_an_error_after_one_retry() -> None:
    calls: list[list[str]] = []

    def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return done(err="Authentication error [code: 10000]", code=1)

    with pytest.raises(RuntimeError, match="Nothing in production was changed"):
        rb.record_target("https://example.com", run, Answers(OK), no_sleep)
    assert len(calls) == 2


def test_an_unhealthy_live_worker_has_no_target() -> None:
    with pytest.raises(LookupError):
        rb.record_target(
            "https://example.com",
            lambda cmd: done(STATUS_OUTPUT),
            Answers({"status": "down", "version": "0.0.1"}),
        )


def test_record_writes_github_outputs(tmp_path: Path) -> None:
    out = tmp_path / "out"
    code = rb.cmd_record(
        "https://example.com", str(out), lambda c: done(STATUS_OUTPUT), Answers(OK), no_sleep
    )
    assert code == 0
    assert out.read_text().splitlines() == [f"version_id={LIVE}", "app_version=0.0.1"]


def test_record_with_no_target_writes_empty_outputs_and_succeeds(tmp_path: Path) -> None:
    out = tmp_path / "out"
    first = done(err="The Worker culvert has no deployments.", code=1)
    assert rb.cmd_record("https://example.com", str(out), lambda c: first, Answers(OK)) == 0
    assert out.read_text().splitlines() == ["version_id=", "app_version="]


def test_rollback_runs_wrangler_names_the_commit_and_expects_the_previous_version() -> None:
    commands: list[list[str]] = []
    waited: list[tuple[str, str]] = []

    def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        return done()

    def wait_for(url: str, version: str) -> str | None:
        waited.append((url, version))
        return None

    assert rb.rollback(TARGET, "https://example.com", "abcdef0123456789", run, wait_for) == 0
    assert commands[0][:5] == ["uv", "run", "pywrangler", "rollback", LIVE]
    assert "abcdef012345" in commands[0][-1]
    assert waited == [("https://example.com", "0.0.1")]


def test_a_failed_or_unhealthy_rollback_is_nonzero() -> None:
    assert (
        rb.rollback(TARGET, "https://e.com", "abc", lambda c: done(code=1), lambda u, v: None) == 1
    )
    assert rb.rollback(TARGET, "https://e.com", "abc", lambda c: done(), lambda u, v: "down") == 1


def test_rollback_without_a_target_says_so_and_runs_nothing() -> None:
    assert rb.cmd_rollback("https://example.com", "", "", "abc", lambda c: pytest.fail("ran")) == 0


def test_main_requires_an_https_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CULVERT_URL", "http://example.com")
    assert rb.main(["deploy_rollback.py", "record"]) == 2
    assert health.main(["check_deploy_health.py", "http://example.com"]) == 2


def test_redaction_masks_ids_hosts_and_configured_values() -> None:
    env = {"CLOUDFLARE_ACCOUNT_ID": "acct-secret-id-1", "CULVERT_URL": "https://relay.example.org"}
    text = (
        "acct-secret-id-1 0123456789abcdef0123456789abcdef aaaaaaaa-1111-4222-8333-bbbbbbbbbbbb "
        "culvert.someone.workers.dev relay.example.org keep-me"
    )
    out = redaction.scrub(text, env=env)
    for secret in (
        "acct-secret-id-1",
        "0123456789abcdef",
        "aaaaaaaa-1111",
        "workers.dev",
        "relay.example",
    ):
        assert secret not in out
    assert "keep-me" in out


def test_redaction_keeps_listed_version_ids() -> None:
    assert LIVE in redaction.scrub(f"roll back {LIVE}", keep=(LIVE,), env={})


def test_deployment_error_redacts_secrets_before_truncating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "deployment-token-for-redaction-regression"
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", secret)
    message = str(rb.read_failure("command failed", secret + "x" * 1480))
    assert secret[-20:] not in message
    assert redaction.MASK in message
