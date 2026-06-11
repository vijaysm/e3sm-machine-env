"""Tests for ``e3sm_machine_env.bootstrap`` -- CIME + config_machines.xml resolution.

The network-touching paths (shallow clone, urllib download) are
exercised in mock-only fashion to keep the test suite hermetic and
fast. Tests that need a real CIME / config_machines.xml are in
``test_cli.py`` / ``test_core.py`` and go through the session-wide
``cime_source`` / ``config_xml_source`` fixtures from conftest.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from e3sm_machine_env.bootstrap import (
    BootstrapError,
    CimeSource,
    ConfigMachinesSource,
    bootstrap_cime,
    bootstrap_config_machines,
    default_cache_dir,
)


def _stub_cime_tree(root: Path) -> Path:
    (root / "CIME" / "XML").mkdir(parents=True)
    (root / "CIME" / "__init__.py").write_text("")
    (root / "CIME" / "XML" / "machines.py").write_text("")
    return root


def _stub_e3sm_root_with_xml(root: Path, contents: str = "<file/>") -> Path:
    """Create an E3SM-shaped tree with both files Machines() will load."""
    xml_dir = root / "cime_config" / "machines"
    xml_dir.mkdir(parents=True)
    (xml_dir / "config_machines.xml").write_text(contents)
    (root / "cime_config" / "config_files.xml").write_text("<entry_id/>")
    return root


# ---------------------------------------------------------------------------
# default_cache_dir
# ---------------------------------------------------------------------------


class TestDefaultCacheDir:
    def test_uses_xdg_cache_home_when_set(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
        assert default_cache_dir() == tmp_path / "xdg" / "query_machine_env"

    def test_falls_back_to_home_cache(self, monkeypatch):
        monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
        assert default_cache_dir() == Path.home() / ".cache" / "query_machine_env"


# ---------------------------------------------------------------------------
# bootstrap_cime
# ---------------------------------------------------------------------------


class TestBootstrapCimePrecedence:
    def test_explicit_override_wins(self, tmp_path, monkeypatch):
        good = _stub_cime_tree(tmp_path / "good")
        bad_env = tmp_path / "bad_env"
        bad_env.mkdir()
        monkeypatch.setenv("CIME_ROOT", str(bad_env))
        src = bootstrap_cime(str(good), cache_dir=tmp_path / "cache")
        assert isinstance(src, CimeSource)
        assert src.path == good.resolve()
        assert src.source == "--cime-root flag"

    def test_env_used_when_no_override(self, tmp_path, monkeypatch):
        good = _stub_cime_tree(tmp_path / "from_env")
        monkeypatch.setenv("CIME_ROOT", str(good))
        src = bootstrap_cime(None, cache_dir=tmp_path / "cache")
        assert src.path == good.resolve()
        assert src.source == "$CIME_ROOT"

    def test_cache_used_when_present(self, tmp_path, monkeypatch):
        monkeypatch.delenv("CIME_ROOT", raising=False)
        cache = tmp_path / "cache"
        _stub_cime_tree(cache / "cime")
        src = bootstrap_cime(None, cache_dir=cache)
        assert src.path == (cache / "cime").resolve()
        assert "cache:" in src.source

    def test_invalid_override_raises(self, tmp_path, monkeypatch):
        monkeypatch.delenv("CIME_ROOT", raising=False)
        bad = tmp_path / "not_cime"
        bad.mkdir()
        with pytest.raises(BootstrapError, match="machines.py"):
            bootstrap_cime(str(bad), cache_dir=tmp_path / "cache")

    def test_invalid_env_var_raises(self, tmp_path, monkeypatch):
        bad = tmp_path / "bogus"
        bad.mkdir()
        monkeypatch.setenv("CIME_ROOT", str(bad))
        with pytest.raises(BootstrapError, match="machines.py"):
            bootstrap_cime(None, cache_dir=tmp_path / "cache")


class TestBootstrapCimeFreshClone:
    def test_fresh_clone_invokes_git_and_returns_path(self, tmp_path, monkeypatch):
        """When override / env / cache all miss, the bootstrapper must
        shell out to git and place the clone at ``cache/cime``."""
        from e3sm_machine_env import bootstrap as bm

        monkeypatch.delenv("CIME_ROOT", raising=False)
        cache = tmp_path / "cache"

        clone_calls = []

        def fake_clone(repo_url, branch, target):
            clone_calls.append((repo_url, branch, target))
            _stub_cime_tree(target)

        monkeypatch.setattr(bm, "_shallow_clone", fake_clone)

        src = bootstrap_cime(
            None, cache_dir=cache, repo_url="https://example/cime.git", branch="release-1.0"
        )

        assert len(clone_calls) == 1
        repo_url, branch, target = clone_calls[0]
        assert repo_url == "https://example/cime.git"
        assert branch == "release-1.0"
        assert target == cache / "cime"
        assert src.path == (cache / "cime").resolve()
        assert "fresh clone" in src.source

    def test_refresh_re_clones(self, tmp_path, monkeypatch):
        from e3sm_machine_env import bootstrap as bm

        monkeypatch.delenv("CIME_ROOT", raising=False)
        cache = tmp_path / "cache"
        # Pre-existing valid cache that refresh should blow away.
        _stub_cime_tree(cache / "cime")
        (cache / "cime" / "CIME" / "OLD_MARKER").write_text("old")

        def fake_clone(repo_url, branch, target):
            _stub_cime_tree(target)

        monkeypatch.setattr(bm, "_shallow_clone", fake_clone)
        bootstrap_cime(None, cache_dir=cache, refresh=True)
        assert not (cache / "cime" / "CIME" / "OLD_MARKER").exists()


# ---------------------------------------------------------------------------
# bootstrap_config_machines
# ---------------------------------------------------------------------------


class TestBootstrapConfigMachines:
    def test_override_wins(self, tmp_path, monkeypatch):
        good = _stub_e3sm_root_with_xml(tmp_path / "good")
        monkeypatch.setenv("E3SM_ROOT", str(tmp_path / "bad_env"))
        (tmp_path / "bad_env").mkdir()
        src = bootstrap_config_machines(str(good), cache_dir=tmp_path / "cache")
        assert isinstance(src, ConfigMachinesSource)
        assert src.path == (good / "cime_config" / "machines" / "config_machines.xml").resolve()
        assert src.srcroot == good.resolve()
        assert "--e3sm-root flag" in src.source

    def test_env_used_when_no_override(self, tmp_path, monkeypatch):
        good = _stub_e3sm_root_with_xml(tmp_path / "via_env")
        monkeypatch.setenv("E3SM_ROOT", str(good))
        src = bootstrap_config_machines(None, cache_dir=tmp_path / "cache")
        assert src.srcroot == good.resolve()
        assert "$E3SM_ROOT" in src.source

    def test_cache_used_when_complete(self, tmp_path, monkeypatch):
        """The cache hit only fires when BOTH config_files.xml and
        config_machines.xml are present in the mirrored layout. A
        partial cache must trigger re-fetch, not a silent success."""
        monkeypatch.delenv("E3SM_ROOT", raising=False)
        cache = tmp_path / "cache"
        srcroot = cache / "e3sm"
        _stub_e3sm_root_with_xml(srcroot)
        src = bootstrap_config_machines(None, cache_dir=cache)
        assert src.srcroot == srcroot.resolve()
        assert "cache:" in src.source

    def test_invalid_override_raises(self, tmp_path, monkeypatch):
        monkeypatch.delenv("E3SM_ROOT", raising=False)
        bad = tmp_path / "not_e3sm"
        bad.mkdir()
        with pytest.raises(BootstrapError, match="config_machines.xml"):
            bootstrap_config_machines(str(bad), cache_dir=tmp_path / "cache")

    def test_fresh_download_fetches_both_files(self, tmp_path, monkeypatch):
        """The bootstrapper must download BOTH config_files.xml AND
        config_machines.xml -- CIME's Files() requires the former
        whenever Machines(infile=...) is constructed."""
        from e3sm_machine_env import bootstrap as bm

        monkeypatch.delenv("E3SM_ROOT", raising=False)
        cache = tmp_path / "cache"

        download_calls = []

        def fake_download(url, dest, *, timeout=60.0):
            download_calls.append((url, dest))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("<file id='mocked'/>")

        monkeypatch.setattr(bm, "_download_file", fake_download)

        src = bootstrap_config_machines(
            None, cache_dir=cache, branch="some-branch",
            raw_base_url="https://example/{branch}/",
            config_relpaths=(
                "cime_config/config_files.xml",
                "cime_config/machines/config_machines.xml",
            ),
        )

        urls = [url for url, _ in download_calls]
        assert "https://example/some-branch/cime_config/config_files.xml" in urls
        assert "https://example/some-branch/cime_config/machines/config_machines.xml" in urls
        # The returned path must point at config_machines.xml.
        assert src.path.name == "config_machines.xml"
        # srcroot is the directory above cime_config/ so Files() walks
        # up correctly.
        assert (src.srcroot / "cime_config" / "config_files.xml").is_file()
        assert "fresh download" in src.source

    def test_partial_cache_triggers_only_missing_downloads(self, tmp_path, monkeypatch):
        from e3sm_machine_env import bootstrap as bm

        monkeypatch.delenv("E3SM_ROOT", raising=False)
        cache = tmp_path / "cache"
        srcroot = cache / "e3sm"
        # Pre-populate only config_files.xml; config_machines.xml is missing.
        (srcroot / "cime_config").mkdir(parents=True)
        (srcroot / "cime_config" / "config_files.xml").write_text("PRESENT")

        download_calls = []

        def fake_download(url, dest, *, timeout=60.0):
            download_calls.append((url, dest))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("DOWNLOADED")

        monkeypatch.setattr(bm, "_download_file", fake_download)
        bootstrap_config_machines(None, cache_dir=cache)

        assert len(download_calls) == 1
        # The pre-existing file must NOT be re-downloaded.
        url, _ = download_calls[0]
        assert url.endswith("config_machines.xml")
        assert (srcroot / "cime_config" / "config_files.xml").read_text() == "PRESENT"

    def test_refresh_re_downloads_all(self, tmp_path, monkeypatch):
        from e3sm_machine_env import bootstrap as bm

        monkeypatch.delenv("E3SM_ROOT", raising=False)
        cache = tmp_path / "cache"
        srcroot = cache / "e3sm"
        _stub_e3sm_root_with_xml(srcroot)

        download_calls = []

        def fake_download(url, dest, *, timeout=60.0):
            download_calls.append((url, dest))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("NEW")

        monkeypatch.setattr(bm, "_download_file", fake_download)
        bootstrap_config_machines(None, cache_dir=cache, refresh=True)
        # Both files re-downloaded.
        assert len(download_calls) == 2
