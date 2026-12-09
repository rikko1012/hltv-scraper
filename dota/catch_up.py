"""Restart overdue Dota workflows: GitHub drops most `schedule:` runs in this repository.

The same approach as HLTV's scripts/catch_up.py (run by status.yml), for the Dota workflows
only: for each workflow, read its runs on the default branch; when none is queued or running
and the newest one is older than its maximum age, dispatch it once. Uses the runner's
GH_TOKEN. Standard library only, so the workflow needs no pip install.

    python3 dota/catch_up.py --repo OWNER/REPO --branch main
"""
import argparse
from datetime import datetime, timezone
import json
import subprocess
import sys
import time

# workflow file -> maximum age (seconds) of its newest run before it is restarted
WORKFLOWS = (
    ("dota-watch.yml", 4500),        # cron hourly: 75 min leaves room for a late run
    ("dota-backup.yml", 26 * 3600),  # daily
    # PrizePicks Dota board for the grader, which drops a snapshot older than 30 minutes
    # (grader dota_history.unpack_board): its cron (:07/:27/:47) had no scheduled run either.
    ("dota-props.yml", 1200),
    # one-year player backfill (cron every 6 h): runs up to ~5.5 h until the backfill is done,
    # then a run takes about a minute plus its OpenDota share
    ("dota-backfill.yml", 6 * 3600),
)
TIMEOUT = 30


def run_gh(args, runner=subprocess.run):
    return runner(["gh", *args], capture_output=True, text=True, timeout=TIMEOUT)


def gh_read(args, runner=subprocess.run, sleep=time.sleep):
    """A read-only gh call, retried: a failed read must never look like "no runs"."""
    for attempt in range(3):
        result = run_gh(args, runner)
        if result.returncode == 0:
            return result.stdout
        if attempt < 2:
            sleep(5 * (attempt + 1))
    # Do not dump command output, which may contain private runner details.
    raise RuntimeError("GitHub request failed after three attempts")


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def overdue(runs, now, max_age, branch=None):
    """True when no run of the workflow is active and the newest one is older than max_age.

    Runs on another branch (a pushed fix being tried out) are ignored when `branch` is given."""
    if branch is not None:
        runs = [r for r in runs if r.get("headBranch", branch) == branch]
    if not runs:
        return True
    # Look past the newest run: an older queued/running run can coexist with a newer
    # completed one. Never pile another run onto either.
    if any(r["status"] != "completed" for r in runs):
        return False
    newest = max(parse_time(r["createdAt"]) for r in runs)
    return (now - newest).total_seconds() > max_age


STATUS_BRANCH = "dota-status"


def unreported_run(runs, branch):
    """The newest finished run on `branch` that GitHub will not report to dota-status by itself.

    A run dispatched by a workflow (this script, as github-actions[bot]) fires no `workflow_run`
    event, so dota-status never hears of it; neither does a manual dispatch's workflow_run when
    GitHub drops it. Any finished workflow_dispatch run is handed over (a duplicate report only
    rewrites the same file). Returns its run id, or None."""
    done = [r for r in runs if r.get("headBranch", branch) == branch and r.get("status") == "completed"]
    if not done:
        return None
    newest = max(done, key=lambda r: parse_time(r["createdAt"]))
    if newest.get("event") != "workflow_dispatch" or not newest.get("databaseId"):
        return None
    return int(newest["databaseId"])


def report(repo, workflow, run_id, runner=subprocess.run):
    """Ask dota-status to report run `run_id` unless status/<name>.md already links it.
    Returns True when a report was requested. Failures are printed, never raised: a missing
    report must not stop the restarts."""
    name = workflow[: -len(".yml")]
    shown = run_gh(["api", f"repos/{repo}/contents/status/{name}.md?ref={STATUS_BRANCH}",
                    "-H", "Accept: application/vnd.github.raw"], runner)
    if shown.returncode == 0 and f"/runs/{run_id}" in (shown.stdout or ""):
        return False
    result = run_gh(["workflow", "run", "dota-status.yml", "-R", repo, "-f", f"run_id={run_id}",
                     "-f", f"workflow={name}"], runner)
    if result.returncode:
        print(f"::warning::{workflow}: could not hand run {run_id} to dota-status")
        return False
    print(f"{workflow}: run {run_id} handed to dota-status")
    return True


def check(repo, branch, workflow, max_age, now, runner=subprocess.run, sleep=time.sleep):
    """Dispatch `workflow` on `branch` when overdue (and first hand its newest bot-started run
    to dota-status). Returns True when a run was requested."""
    if not (workflow.startswith("dota-") and workflow.endswith(".yml")):
        raise ValueError("only Dota workflows are restarted here")
    out = gh_read(["run", "list", "-R", repo, "--workflow", workflow, "--branch", branch,
                   "--limit", "100", "--json", "createdAt,status,event,headBranch,databaseId"],
                  runner, sleep)
    runs = json.loads(out)
    if not isinstance(runs, list):
        raise TypeError("unexpected run list")
    run_id = unreported_run(runs, branch)
    if run_id is not None:
        report(repo, workflow, run_id, runner)
    if not overdue(runs, now, max_age, branch):
        print(f"{workflow}: recent or already queued/running")
        return False
    # Not retried: an ambiguous failure may already have started a run. The next invocation
    # re-reads the run list first, and sees that run if it exists.
    result = run_gh(["workflow", "run", workflow, "-R", repo, "--ref", branch], runner)
    if result.returncode:
        raise RuntimeError("dispatch failed; the next check re-reads runs before trying again")
    print(f"{workflow}: overdue; run requested")
    return True


def main(argv=None, now=None, runner=subprocess.run, sleep=time.sleep):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--branch", required=True)
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    failed = False
    for workflow, max_age in WORKFLOWS:
        try:
            check(args.repo, args.branch, workflow, max_age, now, runner, sleep)
        except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired):
            print(f"::error::{workflow}: catch-up check failed; inspect GitHub access/availability")
            failed = True
    sys.stdout.flush()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
