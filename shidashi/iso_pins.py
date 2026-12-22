"""Which pinned trees an ISO was built from -- the ``pins`` block of ``bentoo/build.json``.

The live medium ships with ``/var/db/repos/{gentoo,bentoo}`` empty, so a VM that builds
ebuilds against it (``shidashi vm start --dev``) must mount the trees itself -- the SAME
ones the ISO's packages came from, or Portage resolves against ebuilds the image never
saw. The assemble records them (:func:`pins_record`) and the dev VM reads them back
(:func:`read_iso_pins`).

ISOs assembled before the block existed (2026-11-13) name only the Shidashi commit that
built them: their pins are that commit's ``seeds/``, read with git -- unless the build
ran with edited seeds, when the commit is not what the build used and nothing is
guessed.

A build worker runs a shipped source tree with no ``.git``, so there the pins of such an
ISO are resolved on the host and handed in (``vm start --dev --pins-json``), as the same
block: :func:`pins_block` writes it, :func:`handed_pins` reads it. An ISO that names its
own pins must agree with the ones handed in -- neither is silently preferred.
"""

import re
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pydantic

from shidashi.tree import (
    OverlayPin,
    TreeError,
    TreePin,
    load_overlay_pins,
    load_tree_pin,
    pin_id,
)

_PIN_FILES = ("gentoo.toml", "overlays.toml")


class IsoPinsError(Exception):
    """An ISO's pins cannot be told; the message says why and what was read."""


@dataclass(frozen=True)
class IsoPins:
    """The ::gentoo snapshot and overlay commits of one ISO, and where they were read."""

    tree: TreePin
    overlays: tuple[OverlayPin, ...]
    source: Literal["build.json", "git", "handed in"]

    @property
    def id(self) -> str:
        return pin_id(self.tree, self.overlays)


def pins_record(seeds_dir: Path) -> dict[str, object]:
    """The ``pins`` block of build.json for the pins in ``seeds_dir``. Reads the files only."""
    return _block(load_tree_pin(seeds_dir), load_overlay_pins(seeds_dir))


def pins_block(pins: IsoPins) -> dict[str, object]:
    """``pins`` as the ``pins`` block of build.json -- what :func:`handed_pins` reads back.

    The host resolves an ISO's pins and hands this to the worker that boots it. Pure.
    """
    return _block(pins.tree, pins.overlays)


def _block(tree_pin: TreePin, overlays: Sequence[OverlayPin]) -> dict[str, object]:
    return {
        "id": pin_id(tree_pin, overlays),
        "gentoo": {"date": tree_pin.date, "base_url": tree_pin.base_url, "sha512": tree_pin.sha512},
        "overlays": {o.name: {"url": o.url, "commit": o.commit} for o in overlays},
    }


def handed_pins(block: object) -> IsoPins:
    """The pins a caller hands in, as the block :func:`pins_block` writes. Pure.

    :class:`IsoPinsError` when the shape is wrong, or when the block carries an ``id``
    that is not the id of its own pins: it crossed a command line, and an edited or
    truncated block must not pass for another set of trees.
    """
    pins = _from_block(block, "handed in", "the pins handed in are unreadable")
    named = block.get("id") if isinstance(block, Mapping) else None
    if named is not None and named != pins.id:
        raise IsoPinsError(f"the pins handed in are named {named!r} but are {pins.id}")
    return pins


def read_iso_pins(
    info: Mapping[str, object], *, repo: Path, handed: IsoPins | None = None
) -> IsoPins:
    """The pins of the ISO whose build.json is ``info``; :class:`IsoPinsError` when unknown.

    The ``pins`` block when present; otherwise ``seeds/`` at the build's commit in the
    Shidashi repository ``repo``. With ``handed`` (:func:`handed_pins`) git is never
    asked: those are the pins, and an ISO with a block of its own must name the same
    trees or the error says how they differ.
    """
    block = info.get("pins")
    if handed is not None:
        if block is not None:
            _refuse_disagreement(handed, _from_block(block))
        return handed
    if block is not None:
        return _from_block(block)
    return _from_commit(info.get("repository"), repo)


def _refuse_disagreement(handed: IsoPins, own: IsoPins) -> None:
    """:class:`IsoPinsError` unless ``handed`` names the trees of the ISO's ``own`` block.

    Every field counts, an overlay's URL and the overlays' order too: the block handed in
    is made from this ISO's, so any difference means it belongs to another ISO.
    """
    differing = [
        part
        for part, theirs, ours in (
            ("gentoo", handed.tree, own.tree),
            ("overlays", handed.overlays, own.overlays),
        )
        if theirs != ours
    ]
    if differing:
        raise IsoPinsError(
            f"the pins handed in ({handed.id}) are not the ISO's own ({own.id}): "
            f"they differ in {' and '.join(differing)}"
        )


def _from_block(
    block: object,
    source: Literal["build.json", "handed in"] = "build.json",
    unreadable: str = "the ISO's build.json has an unreadable pins block",
) -> IsoPins:
    try:
        if not isinstance(block, Mapping):
            raise TypeError(f"expected a table, got {type(block).__name__}")
        gentoo = block["gentoo"]
        tree_pin = TreePin(
            date=gentoo["date"],
            base_url=gentoo["base_url"],
            sha512=gentoo["sha512"],
        )
        overlays = tuple(
            OverlayPin(name=name, url=pin["url"], commit=pin["commit"])
            for name, pin in block["overlays"].items()
        )
    except (KeyError, TypeError, AttributeError, pydantic.ValidationError) as err:
        raise IsoPinsError(f"{unreadable}: {err}") from err
    return IsoPins(tree_pin, overlays, source)


def _from_commit(repository: object, repo: Path) -> IsoPins:
    if not isinstance(repository, Mapping):
        repository = {}
    commit = repository.get("commit")
    if not isinstance(commit, str) or not commit:
        raise IsoPinsError(
            "the ISO's build.json names neither its pins nor the commit that built it; "
            "assemble a new ISO"
        )
    if not re.fullmatch(r"[0-9a-f]{40}", commit):  # never an option or a path to git
        raise IsoPinsError(f"the ISO's build.json names no commit hash: {commit!r}")
    edited = _edited_seeds(repository)
    if edited:
        raise IsoPinsError(
            f"the ISO was built from {commit} with edited {', '.join(edited)}: that commit's "
            "pins are not the ones it used; assemble a new ISO"
        )
    with tempfile.TemporaryDirectory(prefix="shidashi-iso-pins-") as tmp:
        seeds = Path(tmp)
        for name in _PIN_FILES:
            (seeds / name).write_bytes(_show(repo, commit, f"seeds/{name}"))
        try:
            return IsoPins(load_tree_pin(seeds), load_overlay_pins(seeds), "git")
        except (TreeError, OSError, ValueError) as err:
            raise IsoPinsError(f"the pins of commit {commit} do not read: {err}") from err


def _edited_seeds(repository: Mapping[object, object]) -> list[str]:
    """The ``seeds/`` pin files among a build's uncommitted changes (``git status`` lines)."""
    lines = repository.get("dirty_files")
    if not isinstance(lines, Sequence) or isinstance(lines, str):
        return []
    return [
        f"seeds/{name}"
        for name in _PIN_FILES
        if any(isinstance(line, str) and line.endswith(f"seeds/{name}") for line in lines)
    ]


def _show(repo: Path, commit: str, path: str) -> bytes:
    done = subprocess.run(
        ["git", "-C", str(repo), "show", f"{commit}:{path}"],
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        raise IsoPinsError(
            f"cannot read {path} at commit {commit} in {repo} (fetch it, or assemble a new "
            f"ISO): {done.stderr.decode(errors='replace').strip()}"
        )
    return done.stdout
