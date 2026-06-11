"""Integration tests for the ``query_machine_env`` CLI.

Drive the CLI via ``subprocess`` (validates the script entrypoint and
argument parsing end-to-end) and via direct :func:`e3sm_machine_env.cli.main` calls
(faster, lets pytest capture stdout/stderr without process overhead).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys

import pytest


pytestmark = pytest.mark.usefixtures("config_xml_source")


KNOWN_CROSS_MACHINES = ["chrysalis", "pm-cpu"]


@pytest.fixture
def run_cli(tool_path):
    """Run the CLI as a subprocess. Returns a callable taking flags."""
    def _runner(*args):
        return subprocess.run(
            [sys.executable, tool_path, *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    return _runner


# _machine_present is provided as the ``machine_available`` fixture from
# conftest; tests in this file accept it as a fixture parameter so that
# the resolved config_machines.xml is consulted (rather than guessing).


class TestCliExitCodes:
    def test_unknown_machine(self, run_cli):
        proc = run_cli("--machine", "definitely-not-a-real-machine-name-xyz")
        assert proc.returncode == 2, proc.stderr.decode()

    def test_bad_compiler(self, run_cli, machine_available):
        if not machine_available(KNOWN_CROSS_MACHINES[0]):
            pytest.skip("Cross machine unavailable")
        proc = run_cli(
            "--machine", KNOWN_CROSS_MACHINES[0],
            "--compiler", "this-compiler-does-not-exist",
            "--allow-cross-machine",
        )
        assert proc.returncode == 3, proc.stderr.decode()

    def test_cross_machine_without_flag(self, run_cli, host_machine, machine_available):
        if host_machine is None:
            pytest.skip(
                "Auto-lenient kicks in when host probe fails; this guard "
                "only runs when host is detected and differs from --machine"
            )
        target = next(
            (m for m in KNOWN_CROSS_MACHINES if m != host_machine), None
        )
        if target is None or not machine_available(target):
            pytest.skip("No suitable cross-machine target")
        proc = run_cli("--machine", target)
        assert proc.returncode == 4, proc.stderr.decode()

    def test_auto_lenient_when_no_host(self, run_cli, host_machine, machine_available):
        if host_machine is not None:
            pytest.skip("Host detected; auto-lenient only kicks in when probe fails")
        if not machine_available(KNOWN_CROSS_MACHINES[0]):
            pytest.skip("Target machine missing")
        proc = run_cli(
            "--machine", KNOWN_CROSS_MACHINES[0], "--format", "sh"
        )
        assert proc.returncode == 0, proc.stderr.decode()
        assert "no CIME-supported host detected" in proc.stderr.decode()


class TestCliOutputContracts:
    def test_sh_output_well_formed(self, run_cli, machine_available):
        if not machine_available(KNOWN_CROSS_MACHINES[0]):
            pytest.skip("Cross machine missing")
        proc = run_cli(
            "--machine", KNOWN_CROSS_MACHINES[0],
            "--allow-cross-machine",
            "--format", "sh",
        )
        assert proc.returncode == 0, proc.stderr.decode()
        text = proc.stdout.decode()
        assert "# This file is for user convenience" in text
        # Trailing canonical exports always present
        assert "export COMPILER=" in text
        assert "export MPILIB=" in text
        assert "export DEBUG=" in text
        assert "export OS=" in text

    def test_cross_machine_translates_shell_braces(self, run_cli, machine_available):
        if not machine_available("chrysalis"):
            pytest.skip("chrysalis missing")
        proc = run_cli(
            "--machine", "chrysalis",
            "--compiler", "gnu",
            "--allow-cross-machine",
            "--format", "sh",
        )
        assert proc.returncode == 0, proc.stderr.decode()
        text = proc.stdout.decode()
        assert "$SHELL{" not in text, (
            "translated cross-machine sh still contains $SHELL{...}"
        )

    def test_cross_machine_does_not_leak_host_shell_paths(self, run_cli, machine_available):
        """Regression: on a laptop with h5dump / nc-config / nf-config on
        PATH, the strict path would silently resolve
        ``$SHELL{dirname $(dirname $(which h5dump))}`` to the laptop's
        ``/opt/hdf5`` and lie about chrysalis. Lenient mode must keep
        ``$(which ...)`` form so resolution happens at source-time on
        the target machine."""
        if not machine_available("chrysalis"):
            pytest.skip("chrysalis missing")
        proc = run_cli(
            "--machine", "chrysalis",
            "--compiler", "gnu",
            "--allow-cross-machine",
            "--format", "sh",
        )
        assert proc.returncode == 0, proc.stderr.decode()
        text = proc.stdout.decode()
        for var in (
            "HDF5_ROOT", "NETCDF_C_PATH", "NETCDF_FORTRAN_PATH", "PNETCDF_PATH",
        ):
            pattern = re.compile(
                r"^export {}=\$\(.*which\b".format(var), re.MULTILINE
            )
            assert pattern.search(text), (
                "{} did not preserve the $(...) form -- output likely "
                "baked in a host-resolved path".format(var)
            )

    def test_json_schema(self, run_cli, machine_available):
        if not machine_available(KNOWN_CROSS_MACHINES[0]):
            pytest.skip("Cross machine missing")
        proc = run_cli(
            "--machine", KNOWN_CROSS_MACHINES[0],
            "--allow-cross-machine",
            "--format", "json",
        )
        assert proc.returncode == 0, proc.stderr.decode()
        payload = json.loads(proc.stdout.decode())
        assert payload["schema_version"] == 1
        assert payload["machine"] == KNOWN_CROSS_MACHINES[0]
        for key in (
            "compiler", "mpilib", "module_system", "modules", "env_vars",
            "ulimits", "inputs_resolved",
        ):
            assert key in payload

    def test_json_and_sh_env_vars_consistent(self, run_cli, machine_available):
        """Every exportable env var in JSON must appear as ``export NAME=``
        in the sh output for the same inputs."""
        if not machine_available(KNOWN_CROSS_MACHINES[0]):
            pytest.skip("Cross machine missing")
        common = ["--machine", KNOWN_CROSS_MACHINES[0], "--allow-cross-machine"]
        json_proc = run_cli(*common, "--format", "json")
        sh_proc = run_cli(*common, "--format", "sh")
        assert json_proc.returncode == 0 and sh_proc.returncode == 0
        payload = json.loads(json_proc.stdout.decode())
        sh_text = sh_proc.stdout.decode()
        for record in payload["env_vars"]:
            if record["kind"] != "export":
                continue
            name = record["name"]
            assert "export {}=".format(name) in sh_text, (
                "{} present in JSON but missing from sh output".format(name)
            )


class TestCliPyApi:
    """Drive ``e3sm_machine_env.cli.main`` directly (no subprocess) for faster tests."""

    def test_version_does_not_require_machine(self, capsys):
        from e3sm_machine_env.cli import main

        with pytest.raises(SystemExit) as exc:
            main(["--version"])
        # argparse's action="version" exits with 0
        assert exc.value.code == 0
        captured = capsys.readouterr()
        assert "query_machine_env" in captured.out

    def test_missing_machine_arg_is_argparse_error(self, capsys):
        from e3sm_machine_env.cli import main

        with pytest.raises(SystemExit) as exc:
            main([])
        # argparse exits with 2 on missing required args
        assert exc.value.code == 2
        assert "--machine" in capsys.readouterr().err
