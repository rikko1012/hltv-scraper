"""The Dota workflows, Dockerfile.dota and docker-compose.dota.yml must stay clear of everything
set up for HLTV: its database secret, concurrency groups, data branches, backup releases, alert
kinds, schedules and compose names."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
WORKFLOWS = ROOT / ".github/workflows"
DOTA = sorted(WORKFLOWS.glob("dota-*.yml"))
HLTV = sorted(set(WORKFLOWS.glob("*.yml")) - set(DOTA))
DOTA_ALERT_KINDS = {"dotascan", "dotahealth", "dotalive", "dotabackup", "dotaprops", "dotamodel", "dotabackfill"}
HLTV_ALERT_KINDS = {"scan", "health", "live", "failsafe", "fixready", "fixfailed", "propsdb", "grade",
                    "prizepicks", "underdog"}

ids = lambda p: p.name  # noqa: E731


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def triggers(doc):
    return doc.get("on", doc.get(True))  # YAML 1.1 reads the key `on` as True


def runs(doc):
    for job in doc["jobs"].values():
        for step in job.get("steps", []):
            if "run" in step:
                yield step["run"]


def crons(doc):
    return [s["cron"] for s in (triggers(doc) or {}).get("schedule") or []]


def test_all_dota_workflows_exist():
    assert {p.name for p in DOTA} >= {"dota-watch.yml", "dota-live-check.yml", "dota-backup.yml",
                                     "dota-restore.yml", "dota-backfill.yml"}


@pytest.mark.parametrize("path", DOTA, ids=ids)
def test_never_uses_the_hltv_database(path):
    """The HLTV connection appears in one place only: the dota-watch step that creates or repairs
    the Dota login in a shared database (dota.db_setup), as ADMIN_DSN of that step alone."""
    text = path.read_text(encoding="utf-8")
    if path.name == "dota-watch.yml":
        assert text.count("HLTV_DB_DSN") == 1
        doc = load(path)
        job = doc["jobs"]["scan"]
        assert "HLTV_DB_DSN" not in str(doc.get("env")) and "HLTV_DB_DSN" not in str(job.get("env"))
        users = [st for st in job["steps"] if "HLTV_DB_DSN" in str(st)]
        assert len(users) == 1 and users[0]["env"] == {"ADMIN_DSN": "${{ secrets.HLTV_DB_DSN }}"}
        assert "python -m dota.db_setup" in users[0]["run"]
        assert '[ "$MODE" = external ]' in users[0]["run"]  # never in repo mode
        assert users[0]["run"].rstrip().endswith("dota-collector init-db")
        text = text.replace("HLTV_DB_DSN", "")
    assert "HLTV_DB_DSN" not in text
    assert not re.search(r"\bDB_(HOST|PORT|NAME|USER|PASSWORD)\b", text)
    assert "hltv-scraper " not in text  # no HLTV commands (init-db, export, ...)


@pytest.mark.parametrize("path", DOTA, ids=ids)
def test_concurrency_group_is_dota_only(path):
    doc = load(path)
    groups = [doc.get("concurrency")] + [j.get("concurrency") for j in doc["jobs"].values()]
    groups = [g["group"] if isinstance(g, dict) else g for g in groups if g]
    hltv_groups = {g["group"] if isinstance(g, dict) else g
                   for g in (load(p).get("concurrency") for p in HLTV) if g}
    for group in groups:
        assert group.startswith("dota-"), group
        assert group not in hltv_groups


@pytest.mark.parametrize("path", DOTA, ids=ids)
def test_alerts_use_dota_kinds_only(path):
    text = path.read_text(encoding="utf-8")
    assert "scripts/alert.sh" not in text  # HLTV's script: its label feeds HLTV's status report
    calls = re.findall(r"bash dota/alert\.sh\s+(open|close)\s+(\S+)", text)
    for _, kind in calls:
        assert kind in DOTA_ALERT_KINDS, kind
        assert kind not in HLTV_ALERT_KINDS and not kind.startswith("props")
    # restore is manual; status and catch-up only report or restart other runs
    assert calls or path.name in ("dota-restore.yml", "dota-status.yml", "dota-catch-up.yml")


def test_dota_alert_script_uses_its_own_label():
    """HLTV's status workflow lists every open "scraper-alert" issue for its auto-repair routine:
    Dota alerts carry their own label and accept Dota kinds only."""
    text = (ROOT / "dota/alert.sh").read_text(encoding="utf-8")
    assert 'label="dota-alert"' in text and "scraper-alert" not in text.split("set -euo")[1]
    assert "dotascan|dotahealth|dotalive|dotabackup|dotaprops|dotamodel|dotabackfill)" in text
    assert "--label \"$label\"" in text


def test_dota_alert_script_rejects_other_kinds(tmp_path):
    import shutil
    import subprocess

    r = subprocess.run([shutil.which("bash"), str(ROOT / "dota/alert.sh"), "close", "scan"], capture_output=True,
                       text=True, env={"PATH": str(tmp_path), "GITHUB_REPOSITORY": "x/y"})
    assert r.returncode == 2 and "unknown Dota alert kind" in r.stderr


def test_dota_alert_kinds_never_match_an_hltv_search():
    """alert.sh finds the open issue with a `"alert:<kind>" in:body` search: kinds must differ."""
    for kind in DOTA_ALERT_KINDS:
        assert re.fullmatch(r"[a-z]+", kind) and kind.startswith("dota")
    hltv_text = "\n".join(p.read_text(encoding="utf-8") for p in HLTV)
    used = set(re.findall(r"scripts/alert\.sh\s+(?:open|close)\s+(\S+)", hltv_text))
    assert used and not used & DOTA_ALERT_KINDS


@pytest.mark.parametrize("path", DOTA, ids=ids)
def test_pushes_only_to_the_dota_data_branch(path):
    # dota-status.yml publishes its report to its own dota-status branch (HLTV's is `status`)
    branch = "dota-status" if path.name == "dota-status.yml" else "dota-data"
    for run in runs(load(path)):
        for line in run.splitlines():
            if re.search(r"\bgit\b.*\bpush\b", line):
                assert line.rstrip().endswith(" " + branch), line
            if "git init" in line:
                assert "-b " + branch in line, line
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"origin\s+(data|status)\b", text)


@pytest.mark.parametrize("path", DOTA, ids=ids)
def test_release_tags_are_dota_backups_only(path):
    text = path.read_text(encoding="utf-8")
    for run in runs(load(path)):
        for m in re.finditer(r"gh release (create|delete|download)\s+(\S+)", run):
            assert m.group(2) in ('"$tag"', "{}"), m.group(0)
        if "gh release" in run:
            assert "dota-backup-" in run
        for m in re.finditer(r"grep\s+'([^']+)'", run):
            assert m.group(1).startswith("^dota-backup-"), m.group(0)
        for m in re.finditer(r'tag="([^"$]*)', run):
            assert m.group(1) in ("", "dota-backup-"), m.group(0)
    assert "'^backup-'" not in text


def test_schedules_never_coincide_with_hltv():
    hltv = {c for p in HLTV for c in crons(load(p))}
    for path in DOTA:
        for cron in crons(load(path)):
            assert cron not in hltv, (path.name, cron)
    assert crons(load(WORKFLOWS / "dota-watch.yml")) == ["23 1-23/2 * * *"]
    minute = {c.split()[0] for c in crons(load(WORKFLOWS / "watch.yml"))}
    assert "23" not in minute


def test_dota_watch_shape():
    doc = load(WORKFLOWS / "dota-watch.yml")
    on = triggers(doc)
    assert on["push"]["paths"] == [".github/workflows/dota-watch.yml"]
    assert "pages" in on["workflow_dispatch"]["inputs"]
    assert doc["concurrency"]["group"] == "dota-watch"
    assert doc["permissions"] == {"contents": "write", "issues": "write"}
    (job,) = doc["jobs"].values()
    assert "services" not in job  # no FlareSolverr container: keeps the private repo's minutes low
    # an expression: 60 minutes, 80 with a backfill (above the sum of the step budgets)
    assert re.fullmatch(r"\$\{\{ .*inputs\.pages.* && 80 \|\| 60 \}\}", job["timeout-minutes"])
    steps = {s.get("id") or s.get("name"): s for s in job["steps"]}
    setup = 15  # pip, Scrapling (3 tries), Camoufox, restore
    budget = setup + steps["scan"]["timeout-minutes"] + steps["save"]["timeout-minutes"]
    assert budget <= 60 and budget + steps["Backfill"]["timeout-minutes"] <= 80
    # each alert kind closes on its own step's success, and a failed save raises an alert
    closes = {s["run"].split()[-1]: s["if"] for s in job["steps"] if "alert.sh close" in s.get("run", "")}
    assert closes == {"dotascan": "always() && steps.scan.outcome == 'success'",
                      "dotahealth": "always() && steps.check.outcome == 'success'",
                      "dotabackup": "always() && env.MODE == 'repo' && steps.save.outcome == 'success'"}
    assert any("steps.save.outcome == 'failure'" in s.get("if", "") for s in job["steps"])
    text = "\n".join(runs(doc))
    assert "secrets.DOTA_DB_DSN" in job["env"]["EXTERNAL_DSN"]
    assert "dbname=dota" in job["env"]["LOCAL_DSN"]
    assert "bash scripts/local-postgres.sh dota" in text
    assert "dota-collector init-db" in text
    assert "dota-collector watch --once --browser auto --workers 1" in text
    # OpenDota enrichment: in the first scan try only; never in the backfill or the retry
    scan = steps["scan"]["run"].split("\n")
    assert "--enrich 40" in scan[0] and "--enrich 0" in [l for l in scan if "watch" in l][-1]
    assert steps["Backfill"]["run"].rstrip().endswith("--enrich 0")
    assert "dota-collector check --markdown health.md" in text
    assert "dota-collector export --out" in text
    assert "pg_dump -Fc --no-owner -n dota --exclude-table-data='dota.raw_pages'" in text
    assert "pg_restore --no-owner --clean --if-exists" in text
    # only a branch that is certainly missing (ls-remote exit 2) means "start empty"
    assert "git ls-remote --exit-code --heads origin dota-data" in text
    assert "git fetch --depth 1 origin dota-data 2>/dev/null" not in text
    assert "dota.dump" in text


def test_dota_live_check_runs_on_dota_changes():
    doc = load(WORKFLOWS / "dota-live-check.yml")
    on = triggers(doc)
    assert "dota/**" in on["push"]["paths"]
    assert "schedule" in on and "workflow_dispatch" in on
    text = "\n".join(runs(doc))
    assert "python -m dota.live_check" in text
    # alerts only for scheduled / manual runs: a push just fails the run
    for job in doc["jobs"].values():
        for step in job["steps"]:
            if "alert.sh" in step.get("run", ""):
                assert "github.event_name != 'push'" in step["if"]


def test_upload_artifact_major_matches_the_hltv_workflows():
    def majors(paths):
        return {m for p in paths for m in re.findall(r"actions/upload-artifact@(v\d+)", p.read_text(encoding="utf-8"))}

    assert majors(DOTA) <= majors(HLTV)


def test_backup_and_restore_need_the_dota_secret():
    for name in ("dota-backup.yml", "dota-restore.yml"):
        doc = load(WORKFLOWS / name)
        assert doc["env"]["DOTA_DB_DSN"] == "${{ secrets.DOTA_DB_DSN }}"
    assert load(WORKFLOWS / "dota-restore.yml")["concurrency"]["group"] == "dota-watch"
    text = (WORKFLOWS / "dota-backup.yml").read_text(encoding="utf-8")
    assert "repo mode: the dota-data branch is the backup" in text
    assert "--latest=false" in text  # never takes "Latest release" from HLTV's backups
    assert "bash dota/alert.sh open dotascan" in text  # independent freshness check
    restore = (WORKFLOWS / "dota-restore.yml").read_text(encoding="utf-8")
    # in the database shared with HLTV the Dota login owns the schema but may not create one:
    # the restore empties it and restores everything but the schema entry, in one transaction
    code = "\n".join(line for line in restore.splitlines() if not line.lstrip().startswith("#"))
    assert "DROP SCHEMA" not in code and "CREATE SCHEMA IF NOT EXISTS" not in code
    assert "grep -v ' SCHEMA - dota '" in restore and "-L restore.list" in restore
    assert "--single-transaction" in restore and "ON_ERROR_STOP=1" in restore


def test_compose_names_are_all_dota_prefixed():
    doc = yaml.safe_load((ROOT / "docker-compose.dota.yml").read_text(encoding="utf-8"))
    hltv = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert doc["name"].startswith("dota-")  # its own compose project: no "orphans" from the HLTV stack
    for section in ("services", "volumes", "networks"):
        for name in doc.get(section) or {}:
            assert name.startswith("dota-"), (section, name)
            assert name not in (hltv.get(section) or {})
    for service in doc["services"].values():
        env = service.get("environment") or {}
        assert "HLTV_DB_DSN" not in env and "DB_HOST" not in env
        assert "dota-db" in env.get("DOTA_DB_DSN", "dota-db")
        build = service.get("build")
        if build:
            assert build["dockerfile"] == "Dockerfile.dota"
    ports = doc["services"]["dota-db"]["ports"]
    assert all(p.startswith("127.0.0.1:") and "5433" in p for p in ports)


def test_dota_dockerfile():
    text = (ROOT / "Dockerfile.dota").read_text(encoding="utf-8")
    assert "COPY dota ./dota" in text
    assert "scrapling install" in text and "patchright install" in text
    assert 'ENTRYPOINT ["dota-collector"]' in text


def test_dota_catch_up_shape():
    """GitHub drops most cron runs here: dota-catch-up restarts overdue Dota workflows, riding on
    workflows that do run. Dota-only, minimal permissions, and no loop."""
    path = WORKFLOWS / "dota-catch-up.yml"
    doc = load(path)
    on = triggers(doc)
    names = {load(p)["name"] for p in WORKFLOWS.glob("*.yml")}
    watched = on["workflow_run"]["workflows"]
    assert on["workflow_run"]["types"] == ["completed"]
    assert set(watched) <= names and {"dota-watch", "watch", "status"} <= set(watched)
    # dota-status runs after dota-catch-up: watching it back would chain the two forever
    assert "dota-status" not in watched and "dota-catch-up" not in watched
    assert "dota-catch-up" in triggers(load(WORKFLOWS / "dota-status.yml"))["workflow_run"]["workflows"]
    assert crons(doc) == ["47 * * * *"] and "workflow_dispatch" in on
    assert doc["concurrency"] == {"group": "dota-catch-up", "cancel-in-progress": True}
    assert doc["permissions"] == {"actions": "write", "contents": "read"}
    (job,) = doc["jobs"].values()
    assert job["timeout-minutes"] <= 5 and "concurrency" not in job
    text = path.read_text(encoding="utf-8")
    assert "HLTV_DB_DSN" not in text and "DOTA_DB_DSN" not in text and "secrets." not in text
    code = "\n".join(runs(doc))
    assert "pip install" not in code and "scripts/" not in code
    assert code.strip() == ('python3 dota/catch_up.py --repo "$GITHUB_REPOSITORY" '
                            '--branch "${{ github.event.repository.default_branch }}"')
    # it dispatches only Dota workflows, never HLTV's
    from dota import catch_up

    dispatched = [wf for wf, _ in catch_up.WORKFLOWS]
    assert dispatched == ["dota-watch.yml", "dota-backup.yml", "dota-props.yml", "dota-backfill.yml"]
    assert all((WORKFLOWS / wf).exists() and Path(wf) in {Path(p.name) for p in DOTA} for wf in dispatched)
    for wf in dispatched:
        assert "workflow_dispatch" in triggers(load(WORKFLOWS / wf))
    # no string in its code (docstrings aside) names an HLTV workflow file
    import ast

    tree = ast.parse((ROOT / "dota/catch_up.py").read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef)) and ast.get_docstring(n)}
    strings = {n.value for n in ast.walk(tree)
               if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs}
    assert {"dota-watch.yml", "dota-backup.yml"} <= strings
    assert not strings & {p.name for p in HLTV}


def test_props_snapshot_follows_the_cs2_line_workflows_without_a_loop():
    """dota-props also runs when HLTV's props or status workflow finishes (GitHub drops its cron
    slots); none of the workflows it listens to listens to a Dota workflow, so it cannot loop."""
    doc = load(WORKFLOWS / "dota-props.yml")
    on = doc.get("on") or doc.get(True)
    assert set(on["workflow_run"]["workflows"]) == {"props", "status"}
    names = {}
    for path in WORKFLOWS.glob("*.yml"):
        d = load(path)
        names[d.get("name")] = d.get("on") or d.get(True)
    for upstream in on["workflow_run"]["workflows"]:
        listens = ((names[upstream] or {}).get("workflow_run") or {}).get("workflows") or []
        assert not [w for w in listens if str(w).startswith("dota")], upstream


def test_dota_backfill_shape():
    """The one-year player backfill: two resumable shards on the Dota database only, step budgets
    inside the job's, OpenDota in shard 0 only, an alert only when every shard failed."""
    path = WORKFLOWS / "dota-backfill.yml"
    doc = load(path)
    on = triggers(doc)
    assert set(on["workflow_dispatch"]["inputs"]) == {"days", "shards", "max_minutes"}
    assert on["workflow_dispatch"]["inputs"]["days"]["default"] == "365"
    assert on["workflow_dispatch"]["inputs"]["max_minutes"]["default"] == "300"
    assert on["push"] == {"branches": ["claude/dota-backfill**"]}
    assert crons(doc) == ["41 */6 * * *"]
    assert doc["concurrency"] == {"group": "dota-backfill", "cancel-in-progress": False}
    assert doc["permissions"] == {"contents": "read", "issues": "write"}
    assert doc["env"]["DOTA_DB_DSN"] == "${{ secrets.DOTA_DB_DSN }}"
    text = path.read_text(encoding="utf-8")
    assert "HLTV_DB_DSN" not in text and "db_setup" not in text and "dota-data" not in text
    assert "@dota-backfill" not in text and "secrets." in text

    job = doc["jobs"]["backfill"]
    assert job["strategy"]["fail-fast"] is False
    assert "[0, 1]" in job["strategy"]["matrix"]["shard"] and "'[0]'" in job["strategy"]["matrix"]["shard"]
    steps = {s.get("id") or s.get("name"): s for s in job["steps"]}
    first = job["steps"][0]
    assert "DOTA_DB_DSN" in first["run"] and "exit 1" in first["run"]  # fails clearly without the secret
    setup = 15  # pip, Scrapling (3 tries), Camoufox
    budget = setup + steps["Create or update the tables"]["timeout-minutes"] + steps["backfill"]["timeout-minutes"]
    assert budget <= job["timeout-minutes"] <= 330
    run = steps["backfill"]["run"]
    assert "[ \"$minutes\" -le 300 ] || minutes=300" in run  # the command's budget fits the step
    assert steps["backfill"]["timeout-minutes"] >= 300 + 5
    assert 'enrich=0; [ "$SHARD" = 0 ] && enrich=1400' in run
    assert 'dota-collector backfill-players --browser auto --shard "$SHARD/$SHARDS"' in run
    assert "dota-collector init-db" in steps["Create or update the tables"]["run"]
    # the same browser installs as dota-watch, Scrapling retried
    watch = {s.get("name"): s for s in load(WORKFLOWS / "dota-watch.yml")["jobs"]["scan"]["steps"]}
    for name in ("Browser (Scrapling)", "Browser (Camoufox, fallback)"):
        assert steps[name]["continue-on-error"] is True
    assert "for i in 1 2 3" in steps["Browser (Scrapling)"]["run"]
    assert watch["Browser (Camoufox, fallback)"]["run"] == steps["Browser (Camoufox, fallback)"]["run"]

    report = doc["jobs"]["report"]
    assert report["needs"] == "backfill" and report["if"] == "always()"
    rsteps = {s.get("id") or s.get("name"): s for s in report["steps"]}
    assert 'backfill-status --run-tag "$RUN_TAG" --shards "$SHARDS"' in rsteps["status"]["run"]
    opens = [s for s in report["steps"] if "alert.sh open" in s.get("run", "")]
    closes = [s for s in report["steps"] if "alert.sh close" in s.get("run", "")]
    assert len(opens) == 1 and "dotabackfill" in opens[0]["run"]
    assert opens[0]["if"] == "always() && needs.backfill.result == 'failure' && steps.status.outcome == 'failure'"
    assert len(closes) == 1 and closes[0]["if"] == "always() && steps.status.outcome == 'success'"
    # reported by dota-status, restarted by dota-catch-up
    assert doc["name"] in triggers(load(WORKFLOWS / "dota-status.yml"))["workflow_run"]["workflows"]


def test_opendota_key_reaches_only_the_enrichment_steps():
    """The optional OPENDOTA_API_KEY secret is set as step env on the steps that run OpenDota
    enrichment (dota-watch's scan, dota-backfill's backfill) and nowhere else, never echoed."""
    allowed = {("dota-watch.yml", "Scan DLTV"), ("dota-backfill.yml", "Backfill")}
    found = set()
    for path in WORKFLOWS.glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        if "OPENDOTA_API_KEY" not in text:
            continue
        assert "echo $OPENDOTA_API_KEY" not in text and "${OPENDOTA_API_KEY}" not in text
        doc = load(path)
        assert "OPENDOTA_API_KEY" not in str(doc.get("env")), path.name
        for job in doc["jobs"].values():
            assert "OPENDOTA_API_KEY" not in str(job.get("env")), path.name
            for step in job.get("steps", []):
                if "OPENDOTA_API_KEY" in str(step):
                    assert step["env"]["OPENDOTA_API_KEY"] == "${{ secrets.OPENDOTA_API_KEY }}"
                    assert "OPENDOTA_API_KEY" not in step.get("run", "")
                    found.add((path.name, step.get("name")))
    assert found == allowed


def test_projections_take_a_fresh_board_snapshot_before_the_model():
    """The candidate model rejects a board snapshot older than 30 minutes and dota-props' cron
    slots are mostly dropped, so dota-projections snapshots the board itself right before."""
    doc = load(WORKFLOWS / "dota-projections.yml")
    steps = doc["jobs"]["candidates"]["steps"]
    cmds = [s.get("run", "") for s in steps]
    snap = next(i for i, c in enumerate(cmds) if c.strip() == "python -m dota.props")
    model = next(i for i, c in enumerate(cmds) if "dota_projection_job" in c)
    assert snap < model
    assert "working-directory" not in steps[snap]
    assert steps[snap]["env"]["DOTA_DB_DSN"] == "${{ secrets.DOTA_DB_DSN }}"


def test_projection_job_is_started_by_hand_only_while_it_takes_the_database_down():
    """2026-12-04: each run's first write closed every connection to the shared database (the
    CS2 scan failed with it). Paused until the job is fixed in the grader repository; restoring
    the schedule means removing this test together with the PAUSED note in the workflow."""
    text = (WORKFLOWS / "dota-projections.yml").read_text(encoding="utf-8")
    on = load(WORKFLOWS / "dota-projections.yml")[True]
    assert set(on) == {"workflow_dispatch"} and "PAUSED 2026-12-04" in text
    for path in WORKFLOWS.glob("*.yml"):
        if path.name != "dota-projections.yml":
            assert "dota-projections" not in path.read_text(encoding="utf-8"), path.name



@pytest.mark.parametrize("name", ["dota-backfill.yml", "dota-watch.yml", "dota-live-check.yml"])
def test_camoufox_download_is_authenticated(name):
    """2026-12-15: every dota-backfill shard's Camoufox download failed with GitHub's anonymous
    "403 rate limit exceeded", so with Scrapling stopped by DLTV the backfill had no other
    browser and stopped: blocked. Camoufox reads GITHUB_TOKEN for its release lookup."""
    steps = [s for job in load(WORKFLOWS / name)["jobs"].values() for s in job.get("steps", [])]
    step = next(s for s in steps if "camoufox fetch" in s.get("run", ""))
    assert step["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
