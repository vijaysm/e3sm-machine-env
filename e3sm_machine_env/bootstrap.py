"""Bootstrap CIME + E3SM ``config_machines.xml`` from local checkouts or
the network, with on-disk caching.

The standalone tool intentionally keeps CIME as the runtime resolver so
the sh / csh output retains its "exactly consistent with case.setup"
property. This module removes the install friction by auto-fetching
both halves when the user has not pointed at local trees:

* CIME (the Python package that does the env resolution) is shallow-
  cloned from `ESMCI/cime`_ into the local cache.
* E3SM's ``config_machines.xml`` (the machine catalog this tool
  operates on) is downloaded from the E3SM repo's raw URL into the
  local cache as a single file.

Explicit ``--cime-root`` / ``--e3sm-root`` (and ``$CIME_ROOT`` /
``$E3SM_ROOT``) bypass the fetch entirely. The cache lives at
``~/.cache/query_machine_env/`` by default and is reused on subsequent
runs; ``--refresh-cache`` forces a re-fetch.

.. _ESMCI/cime: https://github.com/ESMCI/cime
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path


CIME_REPO_URL = "https://github.com/ESMCI/cime.git"
E3SM_RAW_BASE_URL = (
    "https://raw.githubusercontent.com/E3SM-Project/E3SM/{branch}/"
)
# CIME's Files() class loads <src_root>/cime_config/config_files.xml
# in addition to cime_config/machines/config_machines.xml, so both
# must be downloaded together (and placed in the matching layout in
# the cache) for Machines(infile=...) to work. The file is small.
E3SM_CONFIG_RELPATHS = (
    "cime_config/config_files.xml",
    "cime_config/machines/config_machines.xml",
)
DEFAULT_CIME_BRANCH = "master"
DEFAULT_E3SM_BRANCH = "master"


class BootstrapError(RuntimeError):
    """Raised when CIME or the config XML cannot be located / fetched."""


@dataclass(frozen=True)
class CimeSource:
    """Resolved CIME location.

    Attributes:
        path: Absolute path to the directory containing ``CIME/``.
        source: Human-readable description for the report (e.g.
            ``"--cime-root flag"``, ``"$CIME_ROOT"``,
            ``"cache: ~/.cache/.../cime"``,
            ``"fresh clone of https://github.com/ESMCI/cime.git@master"``).
    """

    path: Path
    source: str


@dataclass(frozen=True)
class ConfigMachinesSource:
    """Resolved ``config_machines.xml`` location.

    Attributes:
        path: Absolute path to the ``config_machines.xml`` file.
        srcroot: Absolute path to the directory that contains
            ``cime_config/`` -- this is what CIME's ``Files()`` class
            and ``get_src_root()`` walk up to find sibling config files
            like ``config_files.xml``. The CLI exports it via
            ``$SRCROOT`` so CIME's discovery works.
        source: Human-readable description for the report.
    """

    path: Path
    srcroot: Path
    source: str


# ---------------------------------------------------------------------------
# Cache directory
# ---------------------------------------------------------------------------


def default_cache_dir() -> Path:
    """Return the XDG-compliant default cache directory.

    Honours ``$XDG_CACHE_HOME`` when set, otherwise falls back to
    ``~/.cache``. Subdirectory is ``query_machine_env``.
    """
    base = os.environ.get("XDG_CACHE_HOME")
    if base:
        return Path(base).expanduser() / "query_machine_env"
    return Path.home() / ".cache" / "query_machine_env"


# ---------------------------------------------------------------------------
# CIME
# ---------------------------------------------------------------------------


def _is_valid_cime_root(candidate: Path) -> bool:
    """``True`` if ``candidate`` looks like a CIME tree.

    A directory qualifies when it contains both ``CIME/__init__.py`` and
    ``CIME/XML/machines.py``. Both are stable load-bearing files for the
    APIs the tool drives.
    """
    if not candidate.is_dir():
        return False
    return (
        (candidate / "CIME" / "__init__.py").is_file()
        and (candidate / "CIME" / "XML" / "machines.py").is_file()
    )


def _shallow_clone(repo_url: str, branch: str, target: Path) -> None:
    """Shallow-clone ``repo_url`` at ``branch`` into ``target``.

    Stages the clone in a sibling directory and atomically renames into
    place so an interrupted clone never leaves a half-populated cache.

    Args:
        repo_url: URL to clone (https or git/ssh).
        branch: Branch / tag to clone (``--branch BRANCH``).
        target: Final destination directory. Must not exist; parent is
            created if missing.

    Raises:
        BootstrapError: If git is not available or the clone fails.
    """
    if shutil.which("git") is None:
        raise BootstrapError(
            "`git` is required to clone CIME but was not found on PATH. "
            "Install git or pass --cime-root to point at a local checkout."
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".clone-", dir=str(target.parent)))
    try:
        cmd = [
            "git", "clone", "--depth", "1",
            "--branch", branch,
            "--single-branch",
            repo_url, str(staging / "cime"),
        ]
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
        )
        if proc.returncode != 0:
            raise BootstrapError(
                "git clone failed (exit {}):\n{}".format(
                    proc.returncode, proc.stderr.decode(errors="replace")
                )
            )
        (staging / "cime").rename(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def bootstrap_cime(
    override: str | None = None,
    *,
    cache_dir: Path | None = None,
    refresh: bool = False,
    branch: str = DEFAULT_CIME_BRANCH,
    repo_url: str = CIME_REPO_URL,
) -> CimeSource:
    """Resolve a CIME tree, fetching one if necessary.

    Precedence:

    1. ``override`` (typically from ``--cime-root``).
    2. ``$CIME_ROOT`` env var.
    3. Cached shallow clone at ``cache_dir/cime/`` (if valid and not
       ``refresh``).
    4. Fresh shallow clone of ``repo_url`` at ``branch`` into the cache.

    Args:
        override: Explicit CIME root from the CLI. ``""`` and ``None``
            are equivalent (skip). A non-empty value that does not look
            like a CIME tree raises rather than falling back.
        cache_dir: Cache root. Defaults to :func:`default_cache_dir`.
        refresh: When ``True``, ignore (and remove) any cached clone
            and re-clone from scratch.
        branch: Branch / tag of ``repo_url`` to clone.
        repo_url: Override the upstream URL. Mostly useful for testing.

    Returns:
        The resolved :class:`CimeSource`. The path is also placed on
        ``sys.path`` so ``import CIME`` works.

    Raises:
        BootstrapError: When all sources fail.
    """
    cache = cache_dir or default_cache_dir()

    if override:
        path = Path(override).expanduser().resolve()
        if not _is_valid_cime_root(path):
            raise BootstrapError(
                "--cime-root '{}' does not contain CIME/XML/machines.py".format(path)
            )
        return _activate_cime(path, "--cime-root flag")

    env_root = os.environ.get("CIME_ROOT")
    if env_root:
        path = Path(env_root).expanduser().resolve()
        if not _is_valid_cime_root(path):
            raise BootstrapError(
                "$CIME_ROOT='{}' does not contain CIME/XML/machines.py".format(path)
            )
        return _activate_cime(path, "$CIME_ROOT")

    cached = cache / "cime"
    if refresh and cached.exists():
        shutil.rmtree(cached, ignore_errors=True)

    if _is_valid_cime_root(cached):
        return _activate_cime(cached.resolve(), "cache: {}".format(cached))

    _shallow_clone(repo_url, branch, cached)
    if not _is_valid_cime_root(cached):
        raise BootstrapError(
            "Cloned CIME at {} but it does not contain CIME/XML/machines.py "
            "(unexpected upstream layout?)".format(cached)
        )
    return _activate_cime(
        cached.resolve(),
        "fresh clone of {}@{} -> {}".format(repo_url, branch, cached),
    )


def _activate_cime(path: Path, source: str) -> CimeSource:
    """Put ``path`` on ``sys.path`` and set ``CIMEROOT``; return the source."""
    str_path = str(path)
    if str_path not in sys.path:
        sys.path.insert(0, str_path)
    os.environ.setdefault("CIMEROOT", str_path)
    return CimeSource(path=path, source=source)


# ---------------------------------------------------------------------------
# config_machines.xml
# ---------------------------------------------------------------------------


def _config_machines_in_e3sm_root(e3sm_root: Path) -> Path:
    """Standard location of ``config_machines.xml`` inside an E3SM checkout."""
    return e3sm_root / "cime_config" / "machines" / "config_machines.xml"


def _download_file(url: str, dest: Path, *, timeout: float = 60.0) -> None:
    """Atomically download ``url`` to ``dest``.

    Writes to a sibling temp file and renames into place so an
    interrupted download never leaves a partial file in the cache.

    Args:
        url: HTTP / HTTPS URL to fetch.
        dest: Final path. Parent directory is created if missing.
        timeout: Per-request timeout in seconds.

    Raises:
        BootstrapError: On HTTP / network failure.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".partial")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            with open(tmp, "wb") as f:
                shutil.copyfileobj(resp, f)
        tmp.rename(dest)
    except urllib.error.URLError as e:
        if tmp.exists():
            tmp.unlink()
        raise BootstrapError(
            "Failed to download {}: {}".format(url, e)
        ) from e
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise


def bootstrap_config_machines(
    e3sm_root_override: str | None = None,
    *,
    cache_dir: Path | None = None,
    refresh: bool = False,
    branch: str = DEFAULT_E3SM_BRANCH,
    raw_base_url: str = E3SM_RAW_BASE_URL,
    config_relpaths: tuple[str, ...] = E3SM_CONFIG_RELPATHS,
) -> ConfigMachinesSource:
    """Resolve E3SM's ``config_machines.xml`` (plus its required sibling
    ``config_files.xml``), fetching from GitHub if necessary.

    Precedence:

    1. ``e3sm_root_override`` (from ``--e3sm-root``). Resolves to
       ``<root>/cime_config/machines/config_machines.xml``; ``<root>``
       itself becomes the srcroot.
    2. ``$E3SM_ROOT`` env var, same lookup.
    3. Cached download under ``cache_dir/e3sm/`` mirroring the E3SM
       layout (``cime_config/machines/config_machines.xml`` plus
       ``cime_config/config_files.xml``).
    4. Fresh download of all ``config_relpaths`` from
       ``raw_base_url.format(branch=branch) + relpath``.

    The pair of files matters: CIME's ``Files()`` class loads
    ``<srcroot>/cime_config/config_files.xml`` whenever any
    ``Machines(infile=...)`` is constructed, even with an explicit
    ``infile``. Downloading only ``config_machines.xml`` would fail at
    Files() init.

    Args:
        e3sm_root_override: Explicit E3SM checkout root.
        cache_dir: Cache root. Defaults to :func:`default_cache_dir`.
        refresh: When ``True``, re-download every file in
            ``config_relpaths``.
        branch: E3SM branch / tag to fetch.
        raw_base_url: Base URL with a ``{branch}`` placeholder.
        config_relpaths: Files to download, relative to the E3SM root.
            The first entry must be the file containing the cross-file
            references (``config_files.xml``) and the last entry must
            be ``config_machines.xml`` -- the returned ``path`` points
            to the last entry.

    Returns:
        :class:`ConfigMachinesSource` with both ``path`` (the
        config_machines.xml file) and ``srcroot`` (the directory the
        CLI should export as ``$SRCROOT``).

    Raises:
        BootstrapError: When all sources fail.
    """
    cache = cache_dir or default_cache_dir()

    if e3sm_root_override:
        root = Path(e3sm_root_override).expanduser().resolve()
        xml = _config_machines_in_e3sm_root(root)
        if not xml.is_file():
            raise BootstrapError(
                "--e3sm-root '{}' does not contain cime_config/machines/config_machines.xml".format(
                    root
                )
            )
        return ConfigMachinesSource(
            path=xml, srcroot=root, source="--e3sm-root flag ({})".format(root)
        )

    env_root = os.environ.get("E3SM_ROOT")
    if env_root:
        root = Path(env_root).expanduser().resolve()
        xml = _config_machines_in_e3sm_root(root)
        if not xml.is_file():
            raise BootstrapError(
                "$E3SM_ROOT='{}' does not contain cime_config/machines/config_machines.xml".format(
                    root
                )
            )
        return ConfigMachinesSource(
            path=xml, srcroot=root, source="$E3SM_ROOT ({})".format(root)
        )

    # Cached / fresh-download path: mirror the E3SM layout under
    # cache/e3sm so srcroot has cime_config/ underneath it (which is
    # what CIME's Files() expects when discovering config_files.xml).
    srcroot = cache / "e3sm"
    cached_xml = srcroot / config_relpaths[-1]

    if refresh:
        for relpath in config_relpaths:
            target = srcroot / relpath
            if target.exists():
                target.unlink()

    missing = [relpath for relpath in config_relpaths if not (srcroot / relpath).is_file()]
    if not missing:
        return ConfigMachinesSource(
            path=cached_xml.resolve(),
            srcroot=srcroot.resolve(),
            source="cache: {}".format(srcroot),
        )

    base = raw_base_url.format(branch=branch)
    fetched: list[str] = []
    for relpath in missing:
        url = base + relpath
        target = srcroot / relpath
        _download_file(url, target)
        fetched.append(relpath)

    return ConfigMachinesSource(
        path=cached_xml.resolve(),
        srcroot=srcroot.resolve(),
        source="fresh download from {}@{} -> {} (fetched {})".format(
            raw_base_url.split("/{branch}")[0], branch, srcroot, ", ".join(fetched)
        ),
    )
