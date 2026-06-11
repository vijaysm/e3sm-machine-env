"""Format a :class:`e3sm_machine_env.core.ResolvedEnv` into sh/csh/json/report output.

The sh / csh emitters delegate to CIME's own
``EnvMachSpecific._make_env_mach_specific_file_impl`` so the result is
byte-identical to what ``case.setup`` writes into
``.env_mach_specific.<shell>`` -- on host. For cross-machine output the
:func:`translate_cross_machine_sh` step rewrites ``$SHELL{cmd}`` and
``$ENV{VAR}`` into POSIX command-substitution / parameter-expansion
syntax so the resulting file is sourceable on the *target* machine
without ever baking in host-resolved values.

CIME must already be on ``sys.path`` (call
:func:`e3sm_machine_env.cime_loader.bootstrap_cime` first).
"""

from __future__ import annotations

import json as _json
import re
from typing import Any

from CIME.utils import stringify_bool  # type: ignore[import-not-found]

from e3sm_machine_env.core import ResolvedEnv


SCHEMA_VERSION = 1

_SHELL_REF_RE = re.compile(r"\$SHELL\{([^}]+)\}")
_ENV_REF_RE = re.compile(r"\$ENV\{(\w+)\}")


def translate_cross_machine_sh(text: str) -> str:
    """Rewrite CIME-XML substitution markers into POSIX shell syntax.

    Used by the sh / csh emitters when the resolved env was produced in
    lenient (cross-machine) mode. Substitutions are *deferred* to
    shell source-time on the target machine, where the commands and
    env vars exist; at emit-time on the host we cannot know what those
    values resolve to.

    Transformations:

      ``$SHELL{cmd}``  ->  ``$(cmd)``
      ``$ENV{VAR}``    ->  ``${VAR}``

    Args:
        text: The sh/csh text produced by CIME's emitter, still
            containing the literal CIME-XML substitution markers.

    Returns:
        The same text with the markers replaced by POSIX syntax.
    """
    text = _SHELL_REF_RE.sub(lambda m: "$({})".format(m.group(1)), text)
    text = _ENV_REF_RE.sub(lambda m: "${{{}}}".format(m.group(1)), text)
    return text


def _trailing_exports(
    shell: str, compiler: str, mpilib: str, debug: bool, sysos: str | None
) -> str:
    """Return the trailing ``export COMPILER=... / MPILIB=... / DEBUG=...
    / OS=...`` block that ``CIME.BuildTools.configure.generate_env_mach_specific``
    appends to ``.env_mach_specific.<shell>``.

    ``sysos`` mirrors what ``case.setup`` would pass -- it comes from
    ``case.get_value('OS')`` (i.e. the target machine's ``<OS>`` XML
    element), not from the host's platform.
    """
    if shell == "sh":
        return (
            "\nexport COMPILER={}\n".format(compiler)
            + "export MPILIB={}\n".format(mpilib)
            + "export DEBUG={}\n".format(stringify_bool(debug))
            + "export OS={}\n".format(sysos)
        )
    if shell == "csh":
        return (
            "\nsetenv COMPILER {}\n".format(compiler)
            + "setenv MPILIB {}\n".format(mpilib)
            + "setenv DEBUG {}\n".format(stringify_bool(debug))
            + "setenv OS {}\n".format(sysos)
        )
    raise ValueError("Unknown shell {!r}".format(shell))


def format_sh(
    resolved: ResolvedEnv,
    *,
    shell: str,
    compiler: str,
    mpilib: str,
    debug: bool,
    sysos: str | None,
    translate_for_cross_machine: bool,
) -> str:
    """Render the sh or csh form of the resolved env.

    Args:
        resolved: Output of :func:`e3sm_machine_env.core.resolve_machine_env`.
        shell: ``"sh"`` or ``"csh"``.
        compiler, mpilib, debug: Forwarded into the trailing exports
            block (matches CIME's ``generate_env_mach_specific``).
        sysos: The *target* machine's OS (e.g. ``"LINUX"``), from
            ``machobj.get_value("OS")``.
        translate_for_cross_machine: When True, rewrite
            ``$SHELL{...}`` / ``$ENV{...}`` into POSIX shell syntax so
            the output is sourceable on the target machine. Pass True
            whenever the resolved env was produced with
            ``allow_unresolved=True``.

    Returns:
        The full sh/csh text including header comments and trailing
        exports.
    """
    body = resolved.ems._make_env_mach_specific_file_impl(shell, resolved.fake_case)
    if translate_for_cross_machine:
        body = translate_cross_machine_sh(body)
    return body + _trailing_exports(shell, compiler, mpilib, debug, sysos)


def _modules_as_records(modules: list[tuple[str, Any]] | None) -> list[dict]:
    if modules is None:
        return []
    return [
        {"action": action, "argument": None if argument is None else str(argument)}
        for action, argument in modules
    ]


def _env_vars_as_records(env_vars: list[tuple[str, Any]] | None) -> list[dict]:
    """Map ``[(name, value)]`` to ``[{name, value, kind}]`` using the
    same rules as ``_make_env_mach_specific_file_impl`` (sh branch).
    """
    if env_vars is None:
        return []
    out: list[dict] = []
    for name, value in env_vars:
        if name == "source":
            out.append({"name": "source", "value": value, "kind": "source"})
        elif value is None:
            out.append({"name": name, "value": None, "kind": "unset"})
        else:
            out.append({"name": name, "value": str(value), "kind": "export"})
    return out


def _resources_as_records(resources: list[tuple[str, Any]] | None) -> list[dict]:
    if resources is None:
        return []
    return [
        {
            "resource": name,
            "value": "unlimited" if val == "-1" else str(val),
        }
        for name, val in resources
    ]


def format_json(
    resolved: ResolvedEnv,
    *,
    machine: str,
    compiler: str,
    mpilib: str,
    debug: bool,
    threaded: bool,
    gpu_type: str,
    comp_interface: str,
    job: str,
    node_count: int,
    extra_vals: dict[str, Any] | None,
    host_machine: str | None,
    cime_root: str,
    cime_root_source: str,
    config_xml: str,
    config_xml_source: str,
) -> dict:
    """Build the structured JSON payload for the resolved env.

    The schema is forward-versioned via ``schema_version``.
    """
    ems = resolved.ems
    try:
        cmd_path = ems.get_module_system_cmd_path("sh")
    except Exception:
        cmd_path = None

    return {
        "schema_version": SCHEMA_VERSION,
        "machine": machine,
        "compiler": compiler,
        "mpilib": mpilib,
        "debug": bool(debug),
        "threaded": bool(threaded),
        "gpu_type": gpu_type,
        "comp_interface": comp_interface,
        "job": job,
        "node_count": node_count,
        "module_system": {
            "type": resolved.module_system,
            "init_path": resolved.sh_init_path,
            "cmd_path": cmd_path,
        },
        "modules": _modules_as_records(resolved.modules),
        "env_vars": _env_vars_as_records(resolved.env_vars),
        "ulimits": _resources_as_records(resolved.resources),
        "inputs_resolved": {
            "machine": machine,
            "compiler": compiler,
            "mpilib": mpilib,
            "debug": bool(debug),
            "threaded": bool(threaded),
            "gpu_type": gpu_type,
            "comp_interface": comp_interface,
            "job": job,
            "node_count": node_count,
            "extra_vals": extra_vals or {},
            "host_machine": host_machine,
            "cime_root": cime_root,
            "cime_root_source": cime_root_source,
            "config_xml": config_xml,
            "config_xml_source": config_xml_source,
        },
    }


def format_json_text(payload: dict) -> str:
    """Stable JSON serialisation (indented, key-order preserved)."""
    return _json.dumps(payload, indent=2, sort_keys=False) + "\n"


def format_report(
    resolved: ResolvedEnv,
    *,
    machine: str,
    compiler: str,
    mpilib: str,
    debug: bool,
    threaded: bool,
    gpu_type: str,
    comp_interface: str,
    job: str,
    node_count: int,
    extra_vals: dict[str, Any] | None,
    host_machine: str | None,
    cime_root: str,
    cime_root_source: str,
    config_xml: str,
    config_xml_source: str,
) -> str:
    """Pretty-printed human-readable report.

    Per-line conditional-attribute annotation is best-effort: the
    resolved sequence is printed in source order and any value
    containing ``$ENV{...}`` / ``$SHELL{...}`` is flagged so the
    reader knows it resolves at shell source-time on the target
    machine, not at emit-time.
    """
    lines: list[str] = []

    def header(title: str) -> None:
        lines.append("")
        lines.append("=" * 72)
        lines.append("== {}".format(title))
        lines.append("=" * 72)

    header("Inputs (resolved)")
    lines.append("  machine          : {}".format(machine))
    lines.append("  compiler         : {}".format(compiler))
    lines.append("  mpilib           : {}".format(mpilib))
    lines.append("  DEBUG            : {}".format(stringify_bool(debug)))
    lines.append("  threaded         : {}".format(stringify_bool(threaded)))
    lines.append("  gpu_type         : {}".format(gpu_type))
    lines.append("  comp_interface   : {}".format(comp_interface))
    lines.append("  job              : {}".format(job))
    lines.append("  node_count       : {}".format(node_count))
    if extra_vals:
        for key, value in extra_vals.items():
            lines.append("  --env            : {}={}".format(key, value))
    if host_machine and host_machine != machine:
        lines.append("  host machine     : {}  (cross-machine resolve)".format(host_machine))
    elif host_machine is None:
        lines.append("  host machine     : (not detected)")
    lines.append("  CIME root        : {}".format(cime_root))
    lines.append("  CIME source      : {}".format(cime_root_source))
    lines.append("  config XML       : {}".format(config_xml))
    lines.append("  config XML src   : {}".format(config_xml_source))

    header("Module system")
    lines.append("  type      : {}".format(resolved.module_system))
    lines.append("  init path : {}".format(resolved.sh_init_path))
    try:
        lines.append(
            "  cmd  path : {}".format(resolved.ems.get_module_system_cmd_path("sh"))
        )
    except Exception:
        pass

    header("Module actions (in source order)")
    if not resolved.modules:
        lines.append("  (none)")
    else:
        for action, argument in resolved.modules:
            lines.append(
                "  {:<8} {}".format(action, "" if argument is None else argument)
            )

    header("Environment variables (in source order)")
    if not resolved.env_vars:
        lines.append("  (none)")
    else:
        for name, value in resolved.env_vars:
            if value is None:
                lines.append("  unset  {}".format(name))
            elif name == "source":
                lines.append("  source {}".format(value))
            else:
                annot = ""
                sval = str(value)
                if "$SHELL{" in sval or "$ENV{" in sval:
                    annot = "    # resolves at shell source-time on target"
                lines.append("  export {}={}{}".format(name, sval, annot))

    header("Resource limits (ulimit)")
    if not resolved.resources:
        lines.append("  (none)")
    else:
        for name, val in resolved.resources:
            display = "unlimited" if val == "-1" else val
            lines.append("  {:<24} {}".format(name, display))

    lines.append("")
    return "\n".join(lines)
