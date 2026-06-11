"""Tests for ``e3sm_machine_env.core`` -- FakeCase shim, lenient EnvMachSpecific,
and the resolve_machine_env driver."""

from __future__ import annotations

import os
import tempfile

import pytest


# All tests in this file require CIME via the cime_root session fixture.
pytestmark = pytest.mark.usefixtures("config_xml_source")


# Machines used for cross-machine smoke tests. Picked because their XML
# entries are stable in E3SM's config_machines.xml and exercise the
# $SHELL{...} / $ENV{...} branches we care about.
KNOWN_CROSS_MACHINES = ["chrysalis", "pm-cpu"]


def _load_machine(name, factory):
    """Return a Machines instance for ``name`` via the ``machines_factory``
    fixture, or skip the test."""
    try:
        return factory(name)
    except Exception:
        pytest.skip("Machine '{}' not in config_machines.xml".format(name))


class TestFakeCase:
    def test_defaults_populated(self):
        from e3sm_machine_env.core import FakeCase

        fc = FakeCase("intel", "openmpi", False, "mct")
        assert fc.get_value("COMPILER") == "intel"
        assert fc.get_value("MPILIB") == "openmpi"
        assert fc.get_value("DEBUG") is False
        assert fc.get_value("COMP_INTERFACE") == "mct"
        assert fc.get_value("GPU_TYPE") == "none"
        assert fc.get_value("BUILD_THREADED") is False

    def test_extra_vals_added(self):
        from e3sm_machine_env.core import FakeCase

        fc = FakeCase(
            "intel", "openmpi", False, "mct",
            extra_vals={"profile": "fast", "ninst_build": 3},
        )
        assert fc.get_value("PROFILE") == "fast"
        assert fc.get_value("NINST_BUILD") == 3

    def test_extra_vals_override_defaults(self):
        from e3sm_machine_env.core import FakeCase

        fc = FakeCase(
            "intel", "openmpi", False, "mct",
            extra_vals={"gpu_type": "nvidia-v100"},
        )
        assert fc.get_value("GPU_TYPE") == "nvidia-v100"

    def test_unknown_attribute_raises(self):
        from e3sm_machine_env.core import FakeCase
        from CIME.utils import CIMEError

        fc = FakeCase("intel", "openmpi", False, "mct")
        with pytest.raises(CIMEError, match="ZZTOP"):
            fc.get_value("ZZTOP")


class TestLenientEnvMachSpecific:
    """The lenient subclass must keep $SHELL{...} and undefined $ENV{...}
    in the resolved output rather than aborting -- this is what enables
    cross-machine inspection without baking in host paths."""

    XML = b"""<?xml version="1.0"?>
<file id="env_mach_specific.xml" version="2.0">
  <header>test</header>
  <group id="compliant_values">
    <entry id="run_exe" value="${EXEROOT}/e3sm.exe ">
      <type>char</type>
      <desc>executable name</desc>
    </entry>
    <entry id="run_misc_suffix" value=" &gt;&gt; e3sm.log.$LID 2&gt;&amp;1 ">
      <type>char</type>
      <desc>redirect for job output</desc>
    </entry>
  </group>
  <module_system type="none"/>
  <environment_variables>
    <env name="HAS_SHELL_REF">$SHELL{this-command-does-not-exist-12345}</env>
    <env name="HAS_ENV_REF">prefix-$ENV{__QME_DEFINITELY_UNDEFINED__}-suffix</env>
    <env name="PLAIN_VAL">plain</env>
  </environment_variables>
</file>
"""

    def test_keeps_shell_and_env_literal(self):
        from e3sm_machine_env.core import FakeCase, LenientEnvMachSpecific

        with tempfile.NamedTemporaryFile(suffix=".xml") as tmp:
            tmp.write(self.XML)
            tmp.seek(0)
            ems = LenientEnvMachSpecific(infile=tmp.name)

        fc = FakeCase("intel", "openmpi", False, "mct")
        envs = ems._get_envs_for_case(fc, job=None)
        assert envs is not None
        as_dict = dict(envs)
        assert as_dict["PLAIN_VAL"] == "plain"
        # Both substitution markers must survive lenient resolution.
        assert "$SHELL{" in as_dict["HAS_SHELL_REF"]
        assert "$ENV{" in as_dict["HAS_ENV_REF"]


class TestResolveMachineEnv:
    def test_does_not_mutate_os_environ(self, host_machine, machines_factory):
        from e3sm_machine_env.core import resolve_machine_env

        machine_name = host_machine or KNOWN_CROSS_MACHINES[0]
        machobj = _load_machine(machine_name, machines_factory)

        before = dict(os.environ)
        result = resolve_machine_env(
            machobj,
            compiler=machobj.get_default_compiler(),
            mpilib=machobj.get_default_MPIlib(),
            debug=False,
            allow_unresolved=True,
        )
        after = dict(os.environ)
        result.cleanup()
        assert before == after, (
            "resolve_machine_env mutated os.environ -- cross-machine inspection unsafe"
        )

    def test_returns_populated_resolved_env(self, machines_factory):
        from e3sm_machine_env.core import resolve_machine_env

        machobj = _load_machine(KNOWN_CROSS_MACHINES[0], machines_factory)
        result = resolve_machine_env(
            machobj,
            compiler=machobj.get_default_compiler(),
            mpilib=machobj.get_default_MPIlib(),
            debug=False,
            allow_unresolved=True,
        )
        try:
            assert result.module_system in ("module", "generic", "none")
            assert isinstance(result.modules, list) or result.modules is None
        finally:
            result.cleanup()

    def test_cleanup_removes_owned_tmpdir(self, machines_factory):
        from e3sm_machine_env.core import resolve_machine_env

        machobj = _load_machine(KNOWN_CROSS_MACHINES[0], machines_factory)
        result = resolve_machine_env(
            machobj,
            compiler=machobj.get_default_compiler(),
            mpilib=machobj.get_default_MPIlib(),
            debug=False,
            allow_unresolved=True,
        )
        assert os.path.isdir(result.output_dir)
        result.cleanup()
        assert not os.path.isdir(result.output_dir)
        # Double-cleanup is a no-op.
        result.cleanup()

    def test_user_supplied_output_dir_not_removed(self, tmp_path, machines_factory):
        from e3sm_machine_env.core import resolve_machine_env

        machobj = _load_machine(KNOWN_CROSS_MACHINES[0], machines_factory)
        result = resolve_machine_env(
            machobj,
            compiler=machobj.get_default_compiler(),
            mpilib=machobj.get_default_MPIlib(),
            debug=False,
            allow_unresolved=True,
            output_dir=str(tmp_path),
        )
        result.cleanup()
        # The caller-supplied directory must survive cleanup.
        assert tmp_path.is_dir()
