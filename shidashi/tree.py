"""The pinned ::gentoo tree -- a dated, signed snapshot instead of the host's (D26).

Builds used to bind the host's ``/var/db/repos/gentoo`` into the container: a
tree that moves with every ``emerge --sync``, so two builds of one recipe could
resolve different versions, and a version published an hour earlier could land
in a release. The pin fixes both:

- **Reproducible input.** ``seeds/gentoo.toml`` names one daily snapshot of the
  mirror (``gentoo-YYYYMMDD.tar.xz``) and its SHA-512. Every factory, assemble
  and pretend run binds that tree, so the binpkgs and the ISO come from the
  same ebuilds.
- **Cooldown.** The pinned snapshot must be at least :data:`COOLDOWN_DAYS` old
  on the day of the build. A new version reaches a build only after a week in
  the tree, the time in which breakage and bad releases tend to be reverted.
  Portage has no such mechanism; a dated tree is one.

The mirror keeps about eight days of snapshots, so the verified tarball is cached
locally (like the stage3) and extracted once under ``cache/repos/``.
"""

import datetime
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, field_validator

from shidashi import progress
from shidashi.seed import GENTOO_KEYRING, SeedError, gpg_verify

#: A snapshot younger than this is refused (D26).
COOLDOWN_DAYS = 7

_STRICT = ConfigDict(frozen=True, extra="forbid")


class TreeError(SeedError):
    """The pinned tree is missing, unverifiable or too young to build from."""


class TreePin(BaseModel):
    """``seeds/gentoo.toml``: which daily snapshot of ::gentoo builds use."""

    model_config = _STRICT
    date: str
    base_url: str
    sha512: str

    @field_validator("date")
    @classmethod
    def _plain_day(cls, value: str) -> str:
        # it becomes part of a cache path, and an ISO's build.json can name it
        if not re.fullmatch(r"[0-9]{8}", value):
            raise ValueError(f"date must be YYYYMMDD, got {value!r}")
        datetime.datetime.strptime(value, "%Y%m%d")
        return value

    @property
    def filename(self) -> str:
        return f"gentoo-{self.date}.tar.xz"

    @property
    def day(self) -> datetime.date:
        return datetime.datetime.strptime(self.date, "%Y%m%d").date()


def load_tree_pin(seeds_dir: Path) -> TreePin:
    """Read ``seeds_dir/gentoo.toml``; :class:`TreeError` when absent or malformed."""
    path = seeds_dir / "gentoo.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        pin = TreePin(**data)
    except (OSError, tomllib.TOMLDecodeError, TypeError, ValueError) as err:
        raise TreeError(f"cannot read the ::gentoo pin {path}: {err}") from err
    return pin


def check_cooldown(pin: TreePin, *, today: datetime.date, days: int = COOLDOWN_DAYS) -> None:
    """Refuse a snapshot younger than ``days`` on ``today``. Pure."""
    age = (today - pin.day).days
    if age < days:
        raise TreeError(
            f"::gentoo snapshot {pin.date} is {age} day(s) old; builds need one at "
            f"least {days} days old (D26 cooldown). Pin gentoo-"
            f"{(today - datetime.timedelta(days=days)):%Y%m%d} or older in seeds/gentoo.toml"
        )


def _sha512(path: Path) -> str:
    h = hashlib.sha512()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_detached(data: Path, signature: Path, *, keyring: Path = GENTOO_KEYRING) -> None:
    """Verify ``signature`` over ``data`` against ``keyring`` in a throwaway home."""
    try:
        gpg_verify(signature, data, keyring=keyring)
    except SeedError as err:
        raise TreeError(str(err)) from err


def _download(url: str, dest: Path) -> None:
    try:
        # The URL is a pin from this repository (stage3 pointer / tree pin) and the bytes are
        # digest- and GPG-verified after download.
        # nosemgrep: dynamic-urllib-use-detected
        with urllib.request.urlopen(url) as resp, dest.open("wb") as out:  # noqa: S310
            progress.copy(resp, out, label=dest.name, total=getattr(resp, "length", None))
    except (urllib.error.URLError, OSError) as err:
        raise TreeError(f"failed to download {url}: {err}") from err


def fetch_snapshot(
    pin: TreePin,
    *,
    cache_dir: Path,
    download: bool = True,
    verify: Callable[[Path, Path], None] = verify_detached,
) -> Path:
    """The verified snapshot tarball, downloaded once into ``cache_dir/trees``.

    A cached tarball is reused when its SHA-512 matches the pin. Otherwise it is
    downloaded with its detached ``.gpgsig`` into a temporary directory, checked
    against the pin's SHA-512 AND the Gentoo key, and only then moved in.
    """
    trees = cache_dir / "trees"
    cached = trees / pin.filename
    if cached.is_file() and _sha512(cached) == pin.sha512:
        return cached
    if not download:
        raise TreeError(f"--no-download: ::gentoo snapshot {pin.filename} is not in {trees}")
    trees.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="shidashi-tree-", dir=trees))
    try:
        url = f"{pin.base_url.rstrip('/')}/{pin.filename}"
        tarball, sig = tmp / pin.filename, tmp / f"{pin.filename}.gpgsig"
        _download(url, tarball)
        _download(f"{url}.gpgsig", sig)
        actual = _sha512(tarball)
        if actual != pin.sha512:
            raise TreeError(
                f"sha512 mismatch for {pin.filename}: pinned {pin.sha512}, got {actual}"
            )
        verify(tarball, sig)
        tarball.replace(cached)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return cached


def ensure_tree(
    pin: TreePin,
    *,
    cache_dir: Path,
    download: bool = True,
    verify: Callable[[Path, Path], None] = verify_detached,
) -> Path:
    """The extracted tree ``cache_dir/repos/gentoo-<date>``, extracting it once.

    The snapshot's single top directory (``gentoo-<date>/``) is extracted into a
    temporary sibling and renamed into place, so a half-extracted tree is never
    taken for a complete one.
    """
    dest = cache_dir / "repos" / f"gentoo-{pin.date}"
    if dest.is_dir():
        return dest
    tarball = fetch_snapshot(pin, cache_dir=cache_dir, download=download, verify=verify)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".extract-", dir=dest.parent))
    progress.current().note(f"extracting {pin.filename}")
    try:
        # extractall below uses filter="data" (PEP 706): it refuses path traversal, absolute
        # names, links outside the tree and device files.
        # nosemgrep: tarfile-extractall-traversal
        with tarfile.open(tarball, "r:*") as tar:
            tar.extractall(tmp, filter="data")
        top = tmp / f"gentoo-{pin.date}"
        if not top.is_dir():
            raise TreeError(f"{pin.filename} has no gentoo-{pin.date}/ top directory")
        top.replace(dest)
    except (tarfile.TarError, OSError) as err:
        raise TreeError(f"failed to extract {pin.filename}: {err}") from err
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return dest


def pinned_tree(
    *, seeds_dir: Path, cache_dir: Path, download: bool, today: datetime.date | None = None
) -> Path:
    """Load the pin, enforce the cooldown and return the extracted tree."""
    pin = load_tree_pin(seeds_dir)
    check_cooldown(pin, today=today or datetime.date.today())
    return ensure_tree(pin, cache_dir=cache_dir, download=download)


# --- pinned overlays (::bentoo): a git commit, fetched by hash ------------------


class OverlayPin(BaseModel):
    """One ``[name]`` table of ``seeds/overlays.toml``: a repo URL and a FULL commit."""

    model_config = _STRICT
    name: str
    url: str
    commit: str

    @field_validator("name")
    @classmethod
    def _plain_name(cls, value: str) -> str:
        # it becomes part of a cache path, and an ISO's build.json can name it
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", value):
            raise ValueError(f"overlay name {value!r} is not a plain repository name")
        return value

    @field_validator("url")
    @classmethod
    def _plain_url(cls, value: str) -> str:
        # git would read one that starts with "-" as an option
        if not value.startswith(("https://", "file://")):
            raise ValueError(f"overlay url must be https:// or file://, got {value!r}")
        return value

    @field_validator("commit")
    @classmethod
    def _full_hash(cls, value: str) -> str:
        # git verifies every fetched object against the full hash; an abbreviated
        # one is ambiguous and would not be an integrity check at all
        if len(value) != 40 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError(f"commit must be a full 40-hex hash, got {value!r}")
        return value


def load_overlay_pins(seeds_dir: Path) -> tuple[OverlayPin, ...]:
    """Read ``seeds_dir/overlays.toml`` (one table per overlay); ``()`` when absent."""
    path = seeds_dir / "overlays.toml"
    if not path.is_file():
        return ()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return tuple(OverlayPin(name=name, **table) for name, table in data.items())
    except (OSError, tomllib.TOMLDecodeError, TypeError, ValueError) as err:
        raise TreeError(f"cannot read the overlay pins {path}: {err}") from err


def pin_id(tree_pin: TreePin, overlays: Sequence[OverlayPin]) -> str:
    """``p<gentoo date>.<8 hex>``: one short id for every pinned repository (D7). Pure.

    The hash covers the tree's sha512 and each overlay's name and commit,
    sorted by name; URLs are where a commit is fetched from, not what it is.
    The id has no ``-``, so a restore-point key that embeds it parses back.
    """
    pinned = sorted((overlay.name, overlay.commit) for overlay in overlays)
    payload = json.dumps([tree_pin.sha512, pinned])
    return f"p{tree_pin.date}.{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:8]}"


def load_pin_id(seeds_dir: Path) -> str:
    """The pin id of ``seeds_dir``'s pin files; :class:`TreeError` names an unreadable one.

    Reads the files only: no network and no cooldown (those stay in
    :func:`pinned_repos`), so a build can key its restore points first.
    """
    return pin_id(load_tree_pin(seeds_dir), load_overlay_pins(seeds_dir))


def _git(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)


def ensure_overlay(pin: OverlayPin, *, cache_dir: Path, download: bool = True) -> Path:
    """The overlay at ``pin.commit``, extracted once to ``cache_dir/repos/<name>-<hash12>``.

    The commit is fetched by hash into a bare repository under ``cache_dir/git``
    (the host's clone is shallow and at its own tip) and exported with
    ``git archive``: no ``.git`` in the tree the container sees. Fetching by
    hash needs the server to allow it, which GitHub does.
    """
    dest = cache_dir / "repos" / f"{pin.name}-{pin.commit[:12]}"
    if dest.is_dir():
        # repairs a tree cached before the fix below -- only when needed: the
        # cache is root's, and an unprivileged reader (kits check) cannot chmod
        if dest.stat().st_mode & 0o777 != 0o755:
            dest.chmod(0o755)
        return dest
    gitdir = cache_dir / "git" / f"{pin.name}.git"
    if not gitdir.is_dir():
        gitdir.parent.mkdir(parents=True, exist_ok=True)
        _git(["init", "--quiet", "--bare", str(gitdir)])
    have = _git(["--git-dir", str(gitdir), "cat-file", "-e", f"{pin.commit}^{{commit}}"])
    if have.returncode != 0:
        if not download:
            raise TreeError(f"--no-download: {pin.name} commit {pin.commit} is not in {gitdir}")
        progress.current().note(f"fetching {pin.name} {pin.commit[:12]}")
        # "--": the URL is never an option, whatever a pin holds
        fetch = ["fetch", "--quiet", "--depth", "1", "--", pin.url, pin.commit]
        fetched = _git(["--git-dir", str(gitdir), *fetch])
        if fetched.returncode != 0:
            raise TreeError(
                f"cannot fetch {pin.name} {pin.commit} from {pin.url}: {fetched.stderr.strip()}"
            )
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".extract-", dir=dest.parent))
    try:
        archive = subprocess.run(
            ["git", "--git-dir", str(gitdir), "archive", "--format=tar", pin.commit],
            capture_output=True,
            check=False,
        )
        if archive.returncode != 0:
            raise TreeError(f"git archive {pin.commit} failed: {archive.stderr.decode().strip()}")
        untar = subprocess.run(
            ["tar", "--extract", "--directory", str(tmp)],
            input=archive.stdout,
            capture_output=True,
            check=False,
        )
        if untar.returncode != 0:
            raise TreeError(f"extracting {pin.name} failed: {untar.stderr.decode().strip()}")
        # mkdtemp made tmp 0700 and tmp BECOMES the tree: emerge reads
        # repositories as the portage user and was refused (2026-09-27)
        tmp.chmod(0o755)
        tmp.replace(dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return dest


def pinned_repos(
    *, seeds_dir: Path, cache_dir: Path, download: bool, today: datetime.date | None = None
) -> dict[str, Path]:
    """Every pinned repository, by name: ``gentoo`` (cooldown enforced) and the overlays.

    The only repos factory, assemble and pretend bind (never the host's), so
    the binpkgs and the ISO come from the same ebuilds on both repositories.
    """
    repos = {
        "gentoo": pinned_tree(
            seeds_dir=seeds_dir, cache_dir=cache_dir, download=download, today=today
        )
    }
    for pin in load_overlay_pins(seeds_dir):
        repos[pin.name] = ensure_overlay(pin, cache_dir=cache_dir, download=download)
    return repos
