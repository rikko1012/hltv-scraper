"""GitHub rejects duplicate keys even though yaml.safe_load silently accepts them."""
from pathlib import Path
import pytest
import yaml


class UniqueLoader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node, deep=False):
    values = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in values:
            raise ValueError(f"duplicate YAML key {key!r} at line {key_node.start_mark.line + 1}")
        values[key] = loader.construct_object(value_node, deep=deep)
    return values


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def test_duplicate_timeout_is_rejected():
    with pytest.raises(ValueError, match="duplicate YAML key"):
        yaml.load("timeout-minutes: 6\ntimeout-minutes: 6", Loader=UniqueLoader)


@pytest.mark.parametrize("path", sorted((Path(__file__).parents[1] / ".github/workflows").glob("*.yml")), ids=lambda p: p.name)
def test_workflows_have_no_duplicate_keys(path):
    yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueLoader)


def test_live_check_retries_scrapling_install():
    """A short apt-mirror DNS outage on the runner must not fail the daily live check."""
    path = Path(__file__).parents[1] / ".github/workflows/live-check.yml"
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["live"]["steps"]
    run = next(s["run"] for s in steps if "scrapling install" in s.get("run", ""))
    assert "for i in" in run and "sleep" in run


@pytest.mark.parametrize("path", sorted((Path(__file__).parents[1] / ".github/workflows").glob("*.yml")), ids=lambda p: p.name)
def test_scrapling_install_also_installs_patchright_browser(path):
    """scrapling's stealth fetcher launches patchright's Chromium, which `scrapling install`
    does not download when playwright and patchright pin different builds (2026-11-11)."""
    for job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].values():
        for step in job.get("steps", []):
            run = step.get("run", "")
            if "scrapling install" in run:
                assert "patchright install chromium" in run, step


@pytest.mark.parametrize("name,job", [("live-check", "live"), ("watch", "scan")])
def test_auto_failover_has_camoufox_installed(name, job):
    """2026-11-21: Cloudflare blocked FlareSolverr and Scrapling on the `auto` runner while the
    Camoufox job passed; `auto` had no third backend installed and the live check failed."""
    path = Path(__file__).parents[1] / f".github/workflows/{name}.yml"
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    step = next(s for s in steps if "camoufox fetch" in s.get("run", ""))
    assert 'pip install -q "camoufox[geoip]"' in step["run"] or 'pip install "camoufox[geoip]"' in step["run"]
    assert "auto" in str(step.get("if", "auto"))
    assert step.get("continue-on-error")  # a failed download must not stop the scan / the check
    first_use = next(i for i, s in enumerate(steps) if s.get("name") in ("Scan HLTV", "Rankings"))
    assert steps.index(step) < first_use


@pytest.mark.parametrize("name,job", [("live-check", "live"), ("watch", "scan"), ("cli", "run")])
def test_dual_reader_jobs_share_a_playwright_constraint(name, job):
    # An unconstrained second install silently replaced 1.62 with 1.66, breaking
    # the other library's import of playwright._impl._element_handle.
    root = Path(__file__).parents[1]
    file = root / f".github/workflows/{name}.yml"
    steps = yaml.safe_load(file.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    for package in ("camoufox[geoip]", "scrapling[fetchers]"):
        cmds = [cmd for step in steps for cmd in step.get("run", "").splitlines()
                if "pip install" in cmd and package in cmd]
        assert cmds and all("-c .github/reader-constraints.txt" in cmd for cmd in cmds)
    rules = (root / ".github/reader-constraints.txt").read_text(encoding="utf-8").splitlines()
    assert any(r.startswith("playwright==") for r in rules)
    assert any(r.startswith("scrapling==") for r in rules)


@pytest.mark.parametrize("name", ["watch", "props"])
def test_bot_started_runs_ask_for_their_status_report(name):
    """Runs dispatched by the Actions bot (catch-up) fire no workflow_run event, so
    status/<name>.md kept an hours-old run while newer ones had finished (props, 2026-11-12)."""
    path = Path(__file__).parents[1] / f".github/workflows/{name}.yml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert doc["permissions"].get("actions") == "write"
    (job,) = doc["jobs"].values()
    step = next(s for s in job["steps"] if "gh workflow run status.yml" in s.get("run", ""))
    assert "always()" in step["if"] and "github-actions[bot]" in step["if"]
    assert f"workflow={name}" in step["run"] and "run_id=" in step["run"]


def test_headshot_recovery_after_every_scan_including_catch_up():
    folder = Path(__file__).parents[1] / ".github/workflows"
    watch = yaml.safe_load((folder / "watch.yml").read_text(encoding="utf-8"))
    calls = [s for s in watch["jobs"]["scan"]["steps"] if "gh workflow run hs-recovery.yml" in s.get("run", "")]
    assert len(calls) == 1 and watch["permissions"]["actions"] == "write"
    assert all(v in calls[0]["if"] for v in ("always()", "!cancelled()", "github-actions[bot]",
                                              "default_branch", "env.EXTERNAL_DSN != ''"))
    assert '--ref "$GITHUB_REF_NAME"' in calls[0]["run"]
    recovery = yaml.safe_load((folder / "hs-recovery.yml").read_text(encoding="utf-8"))
    triggers = recovery.get(True, recovery.get("on"))
    assert triggers["workflow_run"] == {"workflows": ["watch"], "types": ["completed"]}
    assert "schedule" in triggers and "workflow_dispatch" in triggers


def test_props_runs_every_few_minutes_without_regrading_each_time():
    """GitHub fired 3 of 48 hourly props cron slots on 2026-12-03/04, so lines were up to ~2 h old:
    each run starts the next one (failed ones too), and quick reads skip grading but never lose the grades."""
    path = Path(__file__).parents[1] / ".github/workflows/props.yml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    steps = doc["jobs"]["snapshot"]["steps"]
    by_name = {s.get("name"): s for s in steps}
    loop = steps[-1]
    assert "gh workflow run props.yml" in loop["run"] and "chain=1" in loop["run"] and "sleep" in loop["run"]
    assert "always()" in loop["if"] and "!cancelled()" in loop["if"] and "default_branch" in loop["if"]
    assert "PROPS_LOOP" in loop["if"]                                   # an off switch
    assert doc[True]["workflow_dispatch"]["inputs"]["chain"]["default"] == ""   # other starts are full runs
    assert "quick" in by_name["Grade against HLTV stats"]["if"]
    keep = next(s for s in steps if s.get("name", "").startswith("Keep the last grades"))
    assert keep["if"] == "steps.grade.outcome != 'success'" and "[ -s " in keep["run"]  # never an empty graded.csv
    db = next(s for s in steps if "props-db" in s.get("run", ""))
    assert "--no-grades" in db["run"]
    assert db["env"]["HS_REVISION"] == "${{ steps.recovered.outputs.revision }}"
    poll = next(s for s in steps if s.get("id") == "recovered")
    assert "quick" not in poll["if"]
    assert "steps.recovered.outputs.ready" in by_name["Grade against HLTV stats"]["if"]
    budget = doc["jobs"]["snapshot"]["timeout-minutes"]
    assert budget * 60 >= by_name["Grade against HLTV stats"]["timeout-minutes"] * 60 + 150 + 180


def test_fix_ready_runs_on_the_routines_current_branches():
    """The routine may only push its session branch (claude/tender-wright-*).

    When the trigger listed the old name alone, heartbeats and fixes pushed
    from the session branch started nothing, so overdue scans were not
    recovered and fixes never became pull requests.
    """
    import fnmatch
    import pathlib

    import yaml

    doc = yaml.safe_load(pathlib.Path(".github/workflows/fix-ready.yml").read_text())
    branches = doc[True]["push"]["branches"]  # YAML reads the key `on` as True
    for name in ("claude/tender-wright-19pn8t", "claude/dreamy-lovelace-3nn3a6"):
        assert any(fnmatch.fnmatch(name, b.replace("**", "*")) for b in branches), name
    # never the main branch or the owner's own work branches
    for name in ("claude/hltv-scraper-recreation-t4oiso", "claude/events-lan", "main"):
        assert not any(fnmatch.fnmatch(name, b.replace("**", "*")) for b in branches), name


def test_backup_retries_saving_the_release():
    """GitHub answered HTTP 502 on creating the release after a good dump (2026-11-25):
    the upload is tried again, removing a half-made release first, and still fails loudly."""
    path = Path(__file__).parents[1] / ".github/workflows/backup.yml"
    (job,) = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].values()
    run = next(s["run"] for s in job["steps"] if s.get("name") == "Dump")
    loop = run[run.index("for wait in", run.index("ls -la")):]
    assert loop.index("gh release delete") < loop.index("gh release create") < loop.index("sleep")
    assert "&& exit 0" in loop and loop.rstrip().endswith("exit 1")


def test_props_loop_keeps_the_dota_workflows_going():
    """2026-12-05: once every props run was started by the Actions bot, no workflow_run follow-up
    fired, so dota-catch-up never ran and the Dota board went 2.5 h stale. The loop asks for it."""
    path = Path(__file__).parents[1] / ".github/workflows/props.yml"
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["snapshot"]["steps"]
    dota = next(s for s in steps if "gh workflow run dota-catch-up.yml" in s.get("run", ""))
    assert "always()" in dota["if"] and "!cancelled()" in dota["if"] and "default_branch" in dota["if"]
    assert "gh workflow run dota-status.yml" in dota["run"]
    assert "gh workflow run props.yml" in steps[-1]["run"]  # the loop stays last


@pytest.mark.parametrize("path", sorted((Path(__file__).parents[1] / ".github/workflows").glob("*.yml")), ids=lambda p: p.name)
def test_every_camoufox_download_is_authenticated(path):
    """Camoufox finds its browser through GitHub's API, which answers a shared runner's address
    with "403 rate limit exceeded" when anonymous (live check, 2026-12-11, 12-12, 12-17); with
    GITHUB_TOKEN set (camoucore reads it) the lookup is authenticated."""
    for job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].values():
        for step in job.get("steps", []):
            if "camoufox fetch" in step.get("run", ""):
                env = {**(job.get("env") or {}), **(step.get("env") or {})}
                assert env.get("GITHUB_TOKEN") == "${{ github.token }}", (path.name, step.get("name"))


def test_live_check_keeps_push_traffic_to_hltv_low():
    """2026-12-24: 26 pushes ran all four backends against HLTV in one day while it was refusing pages,
    and a passing run left the alert open because only scheduled runs closed it."""
    path = Path(__file__).parents[1] / ".github/workflows/live-check.yml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    push = doc[True]["push"]  # YAML 1.1 reads the key `on` as True
    assert "hltv_scraper/**" not in push["paths"] and "hltv_scraper/parsers/**" in push["paths"]
    assert doc["concurrency"]["group"].startswith("live-check-")
    live = doc["jobs"]["live"]
    assert "default_branch" in live["if"]
    assert "'push' && '[\"auto\"]'" in live["strategy"]["matrix"]["backend"]
    close = next(s for s in live["steps"] if s.get("name") == "Close alert")
    assert "schedule" not in close["if"] and "default_branch" in close["if"]
