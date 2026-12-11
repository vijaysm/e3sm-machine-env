"""Tests for ``e3sm_machine_env.emitter`` -- output formatters and shell-syntax
translation."""

from __future__ import annotations

import pytest
from e3sm_machine_env.cli import _call_with_optional_attributes


pytestmark = pytest.mark.usefixtures("config_xml_source")


KNOWN_CROSS_MACHINES = ["chrysalis", "pm-cpu"]


def _load_machine(name, factory):
    try:
        return factory(name)
    except Exception:
        pytest.skip("Machine '{}' not in config_machines.xml".format(name))


class TestTranslateCrossMachineSh:
    def test_shell_substitution_translated(self):
        from e3sm_machine_env.emitter import translate_cross_machine_sh

        out = translate_cross_machine_sh("export X=$SHELL{which foo}")
        assert out == "export X=$(which foo)"

    def test_env_substitution_translated(self):
        from e3sm_machine_env.emitter import translate_cross_machine_sh

        out = translate_cross_machine_sh("export PATH=$ENV{BASE}/bin:$ENV{PATH}")
        assert out == "export PATH=${BASE}/bin:${PATH}"

    def test_nested_shell_substitution_preserved(self):
        # The pattern in chrysalis's XML wraps an outer $SHELL{...} around
        # bash $(...) inner subshells; the inner $(...) must not be
        # double-translated.
        from e3sm_machine_env.emitter import translate_cross_machine_sh

        out = translate_cross_machine_sh(
            "export X=$SHELL{dirname $(dirname $(which h5dump))}"
        )
        assert out == "export X=$(dirname $(dirname $(which h5dump)))"

    def test_pass_through_when_no_markers(self):
        from e3sm_machine_env.emitter import translate_cross_machine_sh

        out = translate_cross_machine_sh("export PLAIN=value")
        assert out == "export PLAIN=value"


class TestFormatSh:
    def test_translation_applied_when_requested(self, machines_factory):
        from e3sm_machine_env.core import resolve_machine_env
        from e3sm_machine_env.emitter import format_sh

        machobj = _load_machine("chrysalis", machines_factory)
        compiler = "gnu"
        mpilib = _call_with_optional_attributes(
            machobj.get_default_MPIlib, {"compiler": compiler, "threaded": False}
        )
        result = resolve_machine_env(
            machobj,
            compiler=compiler,
            mpilib=mpilib,
            debug=False,
            allow_unresolved=True,
        )
        try:
            translated = format_sh(
                result,
                shell="sh",
                compiler=compiler,
                mpilib=mpilib,
                debug=False,
                sysos=machobj.get_value("OS"),
                translate_for_cross_machine=True,
            )
        finally:
            result.cleanup()
        assert "$SHELL{" not in translated, (
            "translated cross-machine sh output still contains $SHELL{...}"
        )

    def test_translation_skipped_when_not_requested(self, machines_factory):
        # When the resolved env is lenient (literal $SHELL{...} markers)
        # but the caller asks NOT to translate, the markers survive
        # untouched. This branch is documentation-by-test of the contract.
        from e3sm_machine_env.core import resolve_machine_env
        from e3sm_machine_env.emitter import format_sh

        machobj = _load_machine("chrysalis", machines_factory)
        compiler = "gnu"
        mpilib = _call_with_optional_attributes(
            machobj.get_default_MPIlib, {"compiler": compiler, "threaded": False}
        )
        result = resolve_machine_env(
            machobj,
            compiler=compiler,
            mpilib=mpilib,
            debug=False,
            allow_unresolved=True,
        )
        try:
            untranslated = format_sh(
                result,
                shell="sh",
                compiler=compiler,
                mpilib=mpilib,
                debug=False,
                sysos=machobj.get_value("OS"),
                translate_for_cross_machine=False,
            )
        finally:
            result.cleanup()
        # The chrysalis env vars include $SHELL{...} markers. Without
        # translation they must remain literal in the output.
        assert "$SHELL{" in untranslated


class TestFormatJson:
    def test_schema_keys_present(self, machines_factory):
        from e3sm_machine_env.core import resolve_machine_env
        from e3sm_machine_env.emitter import format_json

        machobj = _load_machine(KNOWN_CROSS_MACHINES[0], machines_factory)
        compiler = machobj.get_default_compiler()
        mpilib = _call_with_optional_attributes(
            machobj.get_default_MPIlib, {"compiler": compiler, "threaded": False}
        )
        result = resolve_machine_env(
            machobj,
            compiler=compiler,
            mpilib=mpilib,
            debug=False,
            allow_unresolved=True,
        )
        try:
            payload = format_json(
                result,
                machine=KNOWN_CROSS_MACHINES[0],
                compiler=compiler,
                mpilib=mpilib,
                debug=False,
                threaded=False,
                gpu_type="none",
                comp_interface="mct",
                job="case.run",
                node_count=1,
                extra_vals=None,
                host_machine=None,
                cime_root="/x",
                cime_root_source="test",
                config_xml="/y/config_machines.xml",
                config_xml_source="test",
            )
        finally:
            result.cleanup()
        for key in (
            "schema_version", "machine", "compiler", "mpilib",
            "module_system", "modules", "env_vars", "ulimits",
            "inputs_resolved",
        ):
            assert key in payload
        assert payload["schema_version"] == 1
