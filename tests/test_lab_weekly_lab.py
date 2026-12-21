"""``lab/weekly-lab.sh`` -- the weekly unsigned release built on the worker, no GitHub runner.

The script only orchestrates: it checks the worker answers and owns the arch's cache, runs
``shidashi release --unsigned``, prints the report, and prunes only after a green run (a
failed week must not push a good release out of the window). ``shidashi`` is a recorder in
a copy of the checkout's ``lab/``.
"""

import json
import os
import pwd
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests._checkout import CHECKOUT, STANDARD_PATH

RECORDER = f"""#!{sys.executable}
import json, os, sys
args = sys.argv[3:]  # python -c CODE ARGS...
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({{"args": args, "scratch": os.environ.get("SHIDASHI_SCRATCH")}}) + "\\n")
if args[:2] == ["worker", "status"] or args == ["worker", "status"]:
    print(os.environ.get("FAKE_STATUS", "bentoo-lab  reachable  max v3  16 threads"))
elif args[:2] == ["worker", "cache-owner"]:
    print(os.environ.get("FAKE_OWNS", "bentoo-lab owns the cache of: v3"))
elif args[:2] == ["fork-points", "gc"]:
    sys.exit(int(os.environ.get("FAKE_GC_RC", "0")))
elif args[:1] == ["release"] and args[1:2] not in (["report"], ["prune"]):
    print("v3/systemd: ok")
    print("release: " + os.environ["FAKE_RELEASE_DIR"])
    sys.exit(int(os.environ.get("FAKE_RELEASE_RC", "0")))
"""


class WeeklyLab:
    def __init__(self, tmp_path: Path) -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.root = tmp_path
        self.checkout = tmp_path / "checkout"
        shutil.copytree(
            CHECKOUT / "lab", self.checkout / "lab", ignore=shutil.ignore_patterns("__pycache__")
        )
        python = self.checkout / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(RECORDER, encoding="utf-8")
        python.chmod(0o755)
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for tool in ("sudo", "systemctl"):
            fake = self.bin / tool
            fake.write_text(f'#!/bin/bash\necho "$*" >> {tmp_path / (tool + ".log")}\n')
            fake.chmod(0o755)
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.log = tmp_path / "calls.jsonl"
        self.release_dir = tmp_path / "releases" / "2026.11.10"

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        environment = {
            "PATH": f"{self.bin}:{os.environ.get('PATH', STANDARD_PATH)}",
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "FAKE_LOG": str(self.log),
            "FAKE_RELEASE_DIR": str(self.release_dir),
            "SHIDASHI_SCRATCH": str(self.root / "scratch"),
            "WEEKLY_OUT": str(self.root / "releases"),
            **env,
        }
        return subprocess.run(
            ["bash", str(self.checkout / "lab" / "weekly-lab.sh"), *args],
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def calls(self) -> list[list[str]]:
        if not self.log.is_file():
            return []
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line)["args"] for line in lines]

    def index(self, *prefix: str) -> int:
        found = [i for i, c in enumerate(self.calls()) if c[: len(prefix)] == list(prefix)]
        assert found, f"no `shidashi {' '.join(prefix)}`: {self.calls()}"
        return found[0]

    def no_call(self, *prefix: str) -> bool:
        return all(c[: len(prefix)] != list(prefix) for c in self.calls())


@pytest.fixture
def lab(tmp_path: Path) -> WeeklyLab:
    return WeeklyLab(tmp_path)


def option(args: list[str], name: str) -> str | None:
    return args[args.index(name) + 1] if name in args else None


def test_a_green_cycle_checks_the_worker_builds_unsigned_reports_then_prunes(
    lab: WeeklyLab,
) -> None:
    done = lab.run("weekly")
    assert done.returncode == 0, done.stdout + done.stderr
    status = lab.index("worker", "status")
    owner = lab.index("worker", "cache-owner")
    built = lab.index("release", "v3")
    report = lab.index("release", "report")
    prune = lab.index("release", "prune")
    assert status < built and owner < built < report < prune
    release = lab.calls()[built]
    assert release[:3] == ["release", "v3", "systemd"]
    assert "--unsigned" in release and "--key" not in release
    assert option(release, "--images") == "minimal,kde,gnome"
    assert lab.calls()[report][2] == str(lab.release_dir)
    pruning = lab.calls()[prune]
    assert option(pruning, "--keep") == "4" and "--purge-pruned" in pruning
    assert lab.no_call("worker", "poweroff")
    assert not (lab.root / "sudo.log").exists(), "the cycle ran sudo"


def test_the_scratch_is_the_users_not_the_root_owned_default(lab: WeeklyLab) -> None:
    lab.run("weekly", SHIDASHI_SCRATCH="")
    scratch = [json.loads(x)["scratch"] for x in lab.log.read_text().splitlines()]
    # the script's `id -un`: the effective user's name, not the terminal's owner that
    # os.getlogin() reads (and that a CI container, with no terminal, does not have)
    user = pwd.getpwuid(os.geteuid()).pw_name
    assert scratch and all(s == f"/var/tmp/shidashi-{user}" for s in scratch), scratch


def test_a_failed_release_still_reports_but_prunes_nothing_and_fails(lab: WeeklyLab) -> None:
    """Hostile half: a failed week's directory must not count toward the kept releases."""
    done = lab.run("weekly", FAKE_RELEASE_RC="1")
    assert done.returncode == 1, done.stdout + done.stderr
    assert not lab.no_call("release", "report")
    assert lab.no_call("release", "prune")
    assert lab.no_call("worker", "poweroff")


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({"FAKE_STATUS": "bentoo-lab  unreachable  no answer"}, id="worker-down"),
        pytest.param({"FAKE_OWNS": "bentoo-lab owns the cache of: no arch"}, id="arch-not-owned"),
        # a worker that owns another arch must not pass for owning v3
        pytest.param({"FAKE_OWNS": "bentoo-lab owns the cache of: znver5"}, id="other-arch"),
    ],
)
def test_it_stops_before_any_build_when_the_worker_cannot_build_the_arch(
    lab: WeeklyLab, env: dict[str, str]
) -> None:
    done = lab.run("weekly", **env)
    assert done.returncode == 1, done.stdout + done.stderr
    assert lab.no_call("release")
    assert lab.no_call("fork-points"), "deleted fork points for a build that never ran"


def test_poweroff_is_opt_in_and_only_after_a_green_run(tmp_path: Path) -> None:
    green = WeeklyLab(tmp_path / "green")
    assert green.run("weekly", WEEKLY_POWEROFF="1").returncode == 0
    assert green.index("release", "prune") < green.index("worker", "poweroff")
    failed = WeeklyLab(tmp_path / "failed")
    failed.run("weekly", WEEKLY_POWEROFF="1", FAKE_RELEASE_RC="1")
    assert failed.no_call("worker", "poweroff")


def test_timer_install_installs_the_user_units_with_systemctl_user_only(lab: WeeklyLab) -> None:
    done = lab.run("timer-install")
    assert done.returncode == 0, done.stdout + done.stderr
    units = lab.home / ".config" / "systemd" / "user"
    service = (units / "shidashi-weekly-lab.service").read_text(encoding="utf-8")
    assert f"{lab.checkout}/lab/weekly-lab.sh weekly" in service and "@REPO@" not in service
    timer = (units / "shidashi-weekly-lab.timer").read_text(encoding="utf-8")
    assert "OnCalendar=Sun *-*-* 01:00:00 UTC" in timer and "Persistent=true" in timer
    calls: Any = (lab.root / "systemctl.log").read_text(encoding="utf-8").splitlines()
    assert calls and all(c.startswith("--user") for c in calls), calls
    assert any("enable --now shidashi-weekly-lab.timer" in c for c in calls)
    assert not (lab.root / "sudo.log").exists()


def test_the_cycle_switches_the_workers_swapfile_on_before_it_builds(lab: WeeklyLab) -> None:
    """The worker's root is in RAM, so its ``swapon`` is gone after every reboot -- and a
    desktop build (webkit-gtk, -j32) is killed by the OOM killer without it. The cycle
    asks for it, idempotently, ahead of the release."""
    done = lab.run("weekly")
    assert done.returncode == 0, done.stdout + done.stderr
    swap = [
        i
        for i, c in enumerate(lab.calls())
        if c[:3] == ["worker", "run", "bentoo-lab"] and any("swapon" in a for a in c)
    ]
    assert swap, lab.calls()
    assert swap[0] < lab.index("release", "v3")
    command = " ".join(lab.calls()[swap[0]])
    assert "/mnt/work/swapfile" in command
    assert "swapon --show" in command, "must be a no-op when the swap is already on"


def test_a_worker_without_the_swapfile_does_not_stop_the_cycle(lab: WeeklyLab) -> None:
    done = lab.run("weekly", WEEKLY_SWAPFILE="")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not any(c[:2] == ["worker", "run"] for c in lab.calls())


def test_the_cycle_deletes_the_old_pins_fork_points_before_it_builds(lab: WeeklyLab) -> None:
    """Every re-pin writes a new set of fork points and nothing else deletes the old ones:
    on 2026-11-15 the worker's disk was at 90% with two superseded pins' tarballs on it. The
    gc runs ahead of the release and keeps the newest other pin's."""
    done = lab.run("weekly")
    assert done.returncode == 0, done.stdout + done.stderr
    gc = lab.index("fork-points", "gc", "v3")
    assert gc < lab.index("release", "v3")
    call = lab.calls()[gc]
    assert option(call, "--keep") == "1" and "--dry-run" not in call


def test_an_empty_keep_turns_the_fork_point_gc_off(lab: WeeklyLab) -> None:
    done = lab.run("weekly", WEEKLY_FORK_POINTS_KEEP="")
    assert done.returncode == 0, done.stdout + done.stderr
    assert lab.no_call("fork-points")
    assert not lab.no_call("release", "v3")


def test_a_failed_fork_point_gc_only_warns_and_the_cycle_still_builds(lab: WeeklyLab) -> None:
    done = lab.run("weekly", FAKE_GC_RC="1", WEEKLY_FORK_POINTS_KEEP="2")
    assert done.returncode == 0, done.stdout + done.stderr
    assert option(lab.calls()[lab.index("fork-points", "gc", "v3")], "--keep") == "2"
    assert "old fork points" in done.stdout
    assert not lab.no_call("release", "v3")


# --- story 035: a missing or broken venv is rebuilt, not a crash ------------------------


def _fake_uv(lab: WeeklyLab, *, rc: int, recreate: bool) -> Path:
    """A ``uv`` on PATH that records its cwd and args and, on success, restores the venv."""
    record = lab.root / "uv.log"
    python = lab.checkout / ".venv" / "bin" / "python"
    restore = (
        f'mkdir -p "{python.parent}"; rm -f "{python}"; cp "{lab.root / "recorder"}" "{python}"\n'
    )
    uv = lab.bin / "uv"
    uv.write_text(
        f'#!/bin/bash\necho "$PWD $*" >> "{record}"\n'
        + (restore if recreate else "")
        + f"exit {rc}\n",
        encoding="utf-8",
    )
    uv.chmod(0o755)
    return record


def _break_venv(lab: WeeklyLab, *, dangling: bool) -> None:
    python = lab.checkout / ".venv" / "bin" / "python"
    shutil.copy(python, lab.root / "recorder")
    python.unlink()
    if dangling:  # a host Python upgrade: bin/python points at an interpreter that is gone
        python.symlink_to("/usr/lib/python-exec/python3.0-gone/python3")


@pytest.mark.parametrize("dangling", [False, True], ids=["missing", "dangling"])
def test_a_missing_or_dangling_venv_is_rebuilt_from_the_lockfile_then_the_cycle_runs(
    lab: WeeklyLab, dangling: bool
) -> None:
    _break_venv(lab, dangling=dangling)
    record = _fake_uv(lab, rc=0, recreate=True)
    done = lab.run("weekly")
    assert done.returncode == 0, done.stdout + done.stderr
    assert record.read_text(encoding="utf-8").split() == [str(lab.checkout), "sync", "--frozen"]
    assert "rebuilding" in done.stdout
    lab.index("release", "v3")


def test_a_failed_venv_rebuild_stops_before_any_shidashi_call(lab: WeeklyLab) -> None:
    _break_venv(lab, dangling=False)
    _fake_uv(lab, rc=1, recreate=False)
    done = lab.run("weekly")
    assert done.returncode == 1
    assert "uv sync --frozen failed" in done.stderr
    assert lab.calls() == []


def test_a_missing_venv_without_uv_names_both(lab: WeeklyLab) -> None:
    _break_venv(lab, dangling=False)
    tools = lab.root / "tools"  # the script's own needs, and no uv
    tools.mkdir()
    for name in ("bash", "dirname", "id"):
        found = shutil.which(name)
        assert found, name
        (tools / name).symlink_to(found)
    done = lab.run("weekly", PATH=str(tools))
    assert done.returncode == 1
    assert ".venv is missing or broken" in done.stderr and "uv" in done.stderr
    assert lab.calls() == []
