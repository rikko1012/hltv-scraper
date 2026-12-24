"""Restart overdue workflows, without treating an API error as healthy silence.

Uses the runner's existing GH_TOKEN. No model calls, scraping or new credentials.
"""
import argparse
from datetime import datetime, timezone
import json
import subprocess
import time


def gh(*args):
    for attempt in range(3):
        result = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=45)
        if result.returncode == 0:
            return result.stdout
        if attempt < 2:
            time.sleep(5 * (attempt + 1))
    # Do not dump command output, which may contain private runner details.
    raise RuntimeError("GitHub request failed after three attempts")


def overdue(runs, now, max_age, failed_age=None):
    if not runs:
        return True
    # Inspect more than the newest run: a newer completed run can coexist with
    # an older queued/running run. Never pile more work onto either one.
    if any(run["status"] != "completed" for run in runs):
        return False
    latest = max(runs, key=lambda r: datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00")))
    newest = datetime.fromisoformat(latest["createdAt"].replace("Z", "+00:00"))
    if failed_age is not None and latest.get("conclusion") in {"failure", "cancelled", "timed_out", "startup_failure"}:
        # Do not run three hours on an unverified result after a runner or database failure.
        # Observe the cooldown from the failed run's end, even for a long timeout.
        newest = datetime.fromisoformat((latest.get("updatedAt") or latest["createdAt"]).replace("Z", "+00:00"))
        max_age = min(max_age, failed_age)
    return (now - newest).total_seconds() > max_age


def check(repo, branch, workflow, max_age, now):
    runs = json.loads(gh("run", "list", "-R", repo, "--workflow", workflow,
                         "--branch", branch, "--limit", "100", "--json", "createdAt,updatedAt,status,conclusion"))
    if not overdue(runs, now, max_age, failed_age=900 if workflow == "hs-recovery.yml" else None):
        print(f"{workflow}: recent or already queued/running")
        return
    # Dispatch is not retried: an ambiguous response might already have started
    # a run. The next watchdog invocation rechecks the run list before retrying.
    result = subprocess.run(["gh", "workflow", "run", workflow, "-R", repo,
                             "--ref", branch], capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise RuntimeError("dispatch failed; next check must re-read runs before retry")
    print(f"{workflow}: overdue; recovery requested")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--branch", required=True)
    args = parser.parse_args()
    failed = False
    now = datetime.now(timezone.utc)
    for workflow, max_age in (("watch.yml", 6000), ("props.yml", 4200), ("hs-recovery.yml", 10800)):
        try:
            check(args.repo, args.branch, workflow, max_age, now)
        except (RuntimeError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            print(f"::error::{workflow}: recovery check failed; inspect GitHub access/availability")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
