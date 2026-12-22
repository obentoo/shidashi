"""Paths another party may have prepared (audit of 2026-12-22): scratch, PKGDIR, fork points."""

import json
import os
import pwd
from pathlib import Path

import pytest

from shidashi import binhost_quarantine, generation, phases, trusted_paths
from shidashi.generation import FINGERPRINT_FILE, GenerationFingerprint
from shidashi.phases import FactoryError
from shidashi.trusted_paths import UntrustedPathError, ensure_scratch, scratch_distrust

_ME = os.getuid()
_OTHER = frozenset({_ME + 1})
_MINE = frozenset({_ME})
#: Taken at import, before conftest adds the user running the suite.
_TRUSTED_UIDS = trusted_paths.trusted_uids


@pytest.fixture
def victim(tmp_path: Path) -> Path:
    """A file outside every tree under test: no write may reach it."""
    path = tmp_path / "victim"
    path.write_text("untouched", encoding="utf-8")
    return path


# --- scratch --------------------------------------------------------------------------


def test_a_missing_scratch_is_created_and_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SHIDASHI_SCRATCH", str(tmp_path / "a" / "scratch"))
    assert ensure_scratch() == tmp_path / "a" / "scratch"
    assert ensure_scratch().is_dir()


def test_a_scratch_of_another_user_is_refused_and_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = tmp_path / "scratch"
    planted.mkdir(mode=0o755)
    monkeypatch.setenv("SHIDASHI_SCRATCH", str(planted))
    monkeypatch.setattr(trusted_paths, "trusted_uids", lambda: _OTHER)
    with pytest.raises(UntrustedPathError, match=f"{planted}.*belongs to uid {_ME}"):
        ensure_scratch()
    assert list(planted.iterdir()) == []


@pytest.mark.parametrize("mode", [0o775, 0o757, 0o1777])
def test_a_scratch_others_can_write_to_is_refused(tmp_path: Path, mode: int) -> None:
    tmp_path.chmod(mode)
    assert "group or others can write" in (scratch_distrust(tmp_path, uids=_MINE) or "")


def test_a_scratch_link_counts_as_its_author(tmp_path: Path) -> None:
    link = tmp_path / "link"
    (tmp_path / "disk").mkdir(mode=0o755)
    link.symlink_to(tmp_path / "disk")
    assert scratch_distrust(link, uids=_MINE) is None
    assert "symbolic link" in (scratch_distrust(link, uids=_OTHER) or "")


def test_a_scratch_that_is_a_file_or_a_dangling_link_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("file", "dangling"):
        path = tmp_path / name
        if name == "file":
            path.touch()
        else:
            path.symlink_to(tmp_path / "absent" / "deeper")
        monkeypatch.setenv("SHIDASHI_SCRATCH", str(path))
        with pytest.raises(UntrustedPathError):
            ensure_scratch()
    assert not (tmp_path / "absent").exists()


def test_under_sudo_the_invoking_user_is_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``vm start`` without root made scratch theirs; ``sudo shidashi build`` accepts it."""
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.delenv("SUDO_USER", raising=False)
    assert _TRUSTED_UIDS() == {0}
    monkeypatch.setenv("SUDO_USER", pwd.getpwuid(_ME).pw_name)
    assert _TRUSTED_UIDS() == {0, _ME}
    monkeypatch.setenv("SUDO_USER", "no-such-user-here")
    assert _TRUSTED_UIDS() == {0}


@pytest.mark.parametrize("entry", ["factory", "assembler", "resolve"])
def test_every_root_entry_point_refuses_it_before_any_work(
    entry: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from shidashi import assembler, factory, resolve

    planted = tmp_path / "scratch"
    planted.mkdir(mode=0o755)
    monkeypatch.setenv("SHIDASHI_SCRATCH", str(planted))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(trusted_paths, "trusted_uids", lambda: _OTHER)
    calls = {
        "factory": (factory._require_root, factory.FactoryError),
        "assembler": (assembler._require_root, assembler.AssemblerError),
        "resolve": (
            lambda: resolve.pretend_resolve("v3", "minimal", "systemd"),
            resolve.ResolveError,
        ),
    }
    call, error = calls[entry]
    with pytest.raises(error, match="refusing the scratch directory"):
        call()


# --- the generation fingerprint -------------------------------------------------------


def _fingerprint(**over: str) -> GenerationFingerprint:
    fields = {name: "x" for name in GenerationFingerprint.model_fields}
    fields |= {"gcc": "16.1.0", "glibc": "2.43", "binutils": "2.46"}
    return GenerationFingerprint.model_validate(fields | over)


def test_a_dangling_fingerprint_link_is_refused_not_created(tmp_path: Path) -> None:
    pool, target = tmp_path / "pool", tmp_path / "created"
    pool.mkdir()
    (pool / FINGERPRINT_FILE).symlink_to(target)
    with pytest.raises(FactoryError, match="symbolic link"):
        generation.check_or_record(pool, _fingerprint())
    assert not target.exists()


@pytest.mark.parametrize("recorded", [False, True], ids=["first", "raised-floor"])
def test_a_link_at_the_fingerprint_temporary_name_loses_only_itself(
    tmp_path: Path, victim: Path, recorded: bool
) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    if recorded:
        generation.check_or_record(pool, _fingerprint(glibc="2.42"))
    (pool / f".{FINGERPRINT_FILE}.tmp").symlink_to(victim)
    generation.check_or_record(pool, _fingerprint())
    assert victim.read_text(encoding="utf-8") == "untouched"
    written = pool / FINGERPRINT_FILE
    assert not written.is_symlink()
    assert json.loads(written.read_text(encoding="utf-8"))["glibc"] == "2.43"


# --- fork points and quarantine -------------------------------------------------------


def test_a_link_at_the_fork_point_temporary_name_loses_only_itself(
    tmp_path: Path, victim: Path
) -> None:
    rootfs, points = tmp_path / "rootfs", tmp_path / "points"
    rootfs.mkdir()
    points.mkdir()
    (rootfs / "file").write_text("content", encoding="utf-8")
    (points / ".p.tar.tmp").symlink_to(victim)
    phases.snapshot_fork_point(rootfs, points / "p.tar")
    assert victim.read_text(encoding="utf-8") == "untouched"
    assert [p.name for p in points.iterdir()] == ["p.tar"]
    back = tmp_path / "back"
    back.mkdir()
    phases.restore_fork_point(points / "p.tar", back)
    assert (back / "file").read_text(encoding="utf-8") == "content"


def test_quarantine_never_moves_a_file_from_outside_the_pool(tmp_path: Path) -> None:
    pool, outside = tmp_path / "pool", tmp_path / "outside"
    pool.mkdir()
    outside.mkdir()
    (outside / "shadow").write_text("untouched", encoding="utf-8")
    (pool / "app-x").symlink_to(outside)
    done = binhost_quarantine.quarantine_paths(pool, tmp_path / "aside", ["app-x/shadow"])
    assert done.moved == []
    assert "out of the pool" in (done.failure or "")
    assert (outside / "shadow").read_text(encoding="utf-8") == "untouched"


def test_a_worker_names_no_fork_point_but_a_finished_one() -> None:
    """The list is the worker's own answer: a planted ``.….tar.tmp`` is not copied."""
    from shidashi.worker import select_fork_points

    good = "/w/fork-points/v3-systemd-s-p1-k1-base.tar"
    names = [good, "/w/fork-points/.v3-systemd-s-p1-k1-base.tar.tmp", f"{good}.tmp"]
    assert select_fork_points(names, {"k1"}) == ([good], 2)
