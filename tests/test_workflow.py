"""The CI workflow: the smoke job runs on every pull request, and the deploy job is gated to main."""

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "main.yml"


def jobs() -> dict[str, Any]:
    doc = yaml.safe_load(WORKFLOW.read_text())
    found: dict[str, Any] = doc["jobs"]
    return found


def runs(job: str) -> list[str]:
    return [s["run"] for s in jobs()[job]["steps"] if "run" in s]


def test_the_smoke_job_runs_the_worker_on_every_event_without_secrets() -> None:
    smoke = jobs()["smoke"]
    assert "if" not in smoke
    assert "scripts/smoke_worker.py" in runs("smoke")[-1]
    text = yaml.safe_dump(smoke)
    assert "secrets." not in text and "vars." not in text


def test_the_checks_job_runs_the_one_ci_script() -> None:
    assert runs("checks") == ["scripts/run_ci_checks.sh"]


def test_deploy_waits_for_checks_and_smoke_and_runs_only_on_enabled_runs_from_main() -> None:
    deploy = jobs()["deploy"]
    assert deploy["needs"] == ["checks", "smoke", "lock"]
    condition = deploy["if"]
    assert "github.event_name == 'push'" in condition
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "github.event_name == 'pull_request'" not in condition
    assert "github.ref == 'refs/heads/main'" in condition
    assert "vars.CULVERT_DEPLOY_ENABLED == 'true'" in condition


def test_a_manual_run_is_allowed_and_a_run_from_another_ref_cannot_deploy() -> None:
    doc = yaml.safe_load(WORKFLOW.read_text())
    assert "workflow_dispatch" in doc[True]  # PyYAML reads the key `on` as True
    condition = jobs()["deploy"]["if"]
    # The ref test is ANDed with the event test, so a dispatch from a branch skips the job.
    assert condition.count("||") == 1
    event_part, _, rest = condition.partition(") &&")
    assert "github.ref == 'refs/heads/main'" in rest and "github.ref" not in event_part


def test_the_first_deploy_step_refuses_anything_but_main() -> None:
    first = jobs()["deploy"]["steps"][0]
    assert first["run"] == 'test "$GITHUB_REF" = "refs/heads/main"'


def test_the_migration_step_is_non_interactive_without_relying_on_ci_detection() -> None:
    step = next(s for s in jobs()["deploy"]["steps"] if "migrations apply" in s.get("run", ""))
    # --force (alias -y) skips wrangler's prompt; CI=true also makes any other prompt answer yes.
    assert step["run"] == "uv run pywrangler d1 migrations apply culvert --remote --force"
    assert step["env"]["CI"] == "true"


def test_deploy_steps_run_in_order() -> None:
    steps = runs("deploy")
    order = [
        "deploy_rollback.py record",
        "sed -i",
        "d1 migrations apply culvert --remote",
        "pywrangler deploy",
        "check_deploy_health.py",
        "deploy_rollback.py rollback",
    ]
    positions = [next(i for i, r in enumerate(steps) if marker in r) for marker in order]
    assert positions == sorted(positions)


def test_rollback_runs_only_when_a_deployed_version_fails_its_check() -> None:
    step = next(s for s in jobs()["deploy"]["steps"] if "rollback --" in s.get("run", ""))
    condition = step["if"]
    assert "failure()" in condition
    assert "steps.deploy.outcome == 'success'" in condition
    assert "steps.health.outcome == 'failure'" in condition


def test_cloudflare_credentials_come_from_secrets_and_only_the_deploy_job_has_them() -> None:
    for name, job in jobs().items():
        text = yaml.safe_dump(job)
        assert ("secrets." in text) == (name == "deploy"), name
    deploy = yaml.safe_dump(jobs()["deploy"])
    assert "secrets.CLOUDFLARE_API_TOKEN" in deploy and "secrets.CLOUDFLARE_ACCOUNT_ID" in deploy


def test_every_job_that_uses_secrets_runs_in_the_production_environment() -> None:
    for name, job in jobs().items():
        if "secrets." in yaml.safe_dump(job):
            assert job["environment"] == "production", name
    assert jobs()["deploy"]["environment"] == "production"


def test_no_job_deploys_from_a_pull_request() -> None:
    for name in jobs():
        if name != "deploy":
            assert not any("pywrangler deploy" in r or "--remote" in r for r in runs(name)), name


def test_the_lock_the_smoke_test_ran_is_compared_on_a_fresh_runner_and_before_deploy() -> None:
    assert any("pywrangler sync --force" in r for r in runs("smoke"))
    assert any("compare_lock.py" in r for r in runs("lock"))
    steps = runs("deploy")
    assert next(i for i, r in enumerate(steps) if "compare_lock.py" in r) < next(
        i for i, r in enumerate(steps) if "deploy_rollback.py record" in r
    )
