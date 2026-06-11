"""Pytest fixtures shared across the e3sm_machine_env test suite.

Bootstraps CIME and the E3SM ``config_machines.xml`` once per session
via :mod:`e3sm_machine_env.bootstrap`. Tests can then ``import CIME`` and call e3sm_machine_env
functions without re-doing the path setup. When CIME or the XML cannot
be located (and no network is available to fetch them), the session
skips affected tests with a clear message rather than erroring.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

# Ensure the package itself is importable when pytest is invoked from
# any working directory.
_TOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_TOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_TOOL_ROOT))


@pytest.fixture(scope="session")
def cime_source():
    """Bootstrap CIME for the whole test session.

    Honours ``$CIME_ROOT`` (skipping the network if a local checkout is
    available), otherwise falls back to the cached / fresh-clone path
    inside :func:`e3sm_machine_env.bootstrap.default_cache_dir`.
    """
    from e3sm_machine_env.bootstrap import BootstrapError, bootstrap_cime

    try:
        return bootstrap_cime(os.environ.get("CIME_ROOT"))
    except BootstrapError as e:
        pytest.skip("CIME unavailable: {}".format(e), allow_module_level=False)


@pytest.fixture(scope="session")
def config_xml_source(cime_source):
    """Bootstrap E3SM ``config_machines.xml`` for the whole test session.

    Honours ``$E3SM_ROOT`` first, then the cached / fresh-download
    path. Depends on the ``cime_source`` fixture so that when CIME
    cannot be loaded the XML bootstrap is skipped along with it.
    """
    from e3sm_machine_env.bootstrap import BootstrapError, bootstrap_config_machines

    try:
        return bootstrap_config_machines(os.environ.get("E3SM_ROOT"))
    except BootstrapError as e:
        pytest.skip("config_machines.xml unavailable: {}".format(e), allow_module_level=False)


@pytest.fixture(scope="session")
def host_machine(config_xml_source):
    """Auto-detected host machine name, or ``None`` when probing fails.

    Uses the resolved ``config_machines.xml`` so the probe matches what
    the CLI itself does.
    """
    from CIME.XML.machines import Machines

    try:
        return Machines(infile=str(config_xml_source.path)).get_machine_name()
    except Exception:
        return None


@pytest.fixture(scope="session")
def tool_path():
    """Absolute path to the executable entrypoint, for subprocess tests."""
    return str(_TOOL_ROOT / "query_machine_env")


@pytest.fixture(scope="session")
def machines_factory(config_xml_source):
    """Return a callable ``(name) -> Machines`` bound to the resolved
    ``config_machines.xml``. Tests use this instead of constructing
    ``Machines(machine=name)`` directly, so they always go through the
    same XML the CLI does.
    """
    from CIME.XML.machines import Machines

    xml_path = str(config_xml_source.path)

    def _factory(name):
        return Machines(infile=xml_path, machine=name)

    return _factory


@pytest.fixture(scope="session")
def machine_available(config_xml_source):
    """Return a callable ``(name) -> bool`` checking whether a machine
    exists in the resolved ``config_machines.xml``."""
    from CIME.XML.machines import Machines

    xml_path = str(config_xml_source.path)

    def _check(name):
        try:
            Machines(infile=xml_path, machine=name)
            return True
        except Exception:
            return False

    return _check
