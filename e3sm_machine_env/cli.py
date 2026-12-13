"""CLI driver for ``query_machine_env``.

The executable entrypoint at the repo root is a thin shim that calls
:func:`main` here. Keeping the parsing / orchestration in a module
makes it directly testable without ``subprocess``.

Exit codes:

  0  success
  1  unspecified error
  2  unknown machine
  3  unknown compiler / mpilib for the requested machine
  4  cross-machine resolve attempted without ``--allow-cross-machine``
  5  machine XML references an attribute the CLI didn't provide
     (remediate with ``--env KEY=VAL``)
  6  CIME not found
"""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from typing import Sequence

EXIT_OK = 0
EXIT_ERR = 1
EXIT_UNKNOWN_MACHINE = 2
EXIT_BAD_COMPILER_OR_MPILIB = 3
EXIT_CROSS_MACHINE_NOT_ALLOWED = 4
EXIT_MISSING_ATTRIBUTE = 5
EXIT_CIME_NOT_FOUND = 6


# ---------------------------------------------------------------------------
# argparse helpers
# ---------------------------------------------------------------------------


def _parse_bool_flag(value: str) -> bool:
    """Accept TRUE/FALSE/true/false/1/0/yes/no/on/off."""
    if isinstance(value, bool):
        return value
    upper = str(value).strip().upper()
    if upper in ("TRUE", "T", "1", "YES", "ON"):
        return True
    if upper in ("FALSE", "F", "0", "NO", "OFF"):
        return False
    raise argparse.ArgumentTypeError(
        "Expected a boolean (TRUE/FALSE), got: {!r}".format(value)
    )


def _parse_env_kv(value: str) -> tuple[str, object]:
    if "=" not in value:
        raise argparse.ArgumentTypeError(
            "--env expects KEY=VAL, got: {!r}".format(value)
        )
    key, val = value.split("=", 1)
    key = key.strip()
    if not key:
        raise argparse.ArgumentTypeError(
            "--env key is empty in: {!r}".format(value)
        )
    upper = val.strip().upper()
    if upper in ("TRUE", "FALSE"):
        coerced: object = upper == "TRUE"
    else:
        try:
            coerced = int(val)
        except ValueError:
            coerced = val
    return key, coerced


def build_parser() -> argparse.ArgumentParser:
    from e3sm_machine_env._version import __version__

    parser = argparse.ArgumentParser(
        prog="query_machine_env",
        description=(
            "Dump the runtime shell environment (modules, env vars, ulimits, "
            "shell-init source line) that E3SM's case.setup would produce for a "
            "given (machine, compiler, MPI library, DEBUG, ...) combination -- "
            "without requiring a case to exist."
        ),
        epilog=(
            "Output is byte-identical to .env_mach_specific.<shell> inside a "
            "CASEROOT after case.setup when the resolution is strict (host "
            "matches request). For cross-machine inspection $SHELL{cmd} and "
            "$ENV{VAR} are kept literal and translated to $(cmd) / ${VAR} in "
            "sh output so the file is sourceable on the *target* machine."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--version",
        action="version",
        version="query_machine_env {}".format(__version__),
    )
    parser.add_argument(
        "--machine",
        required=True,
        help="Target machine name from config_machines.xml.",
    )
    parser.add_argument(
        "--compiler",
        default=None,
        help="Compiler. Default: the machine's default compiler.",
    )
    parser.add_argument(
        "--mpilib",
        default=None,
        help="MPI library. Default: the machine's default MPI lib.",
    )
    parser.add_argument(
        "--debug",
        type=_parse_bool_flag,
        default=False,
        help="DEBUG case attribute (TRUE/FALSE). Default: FALSE.",
    )
    parser.add_argument(
        "--threaded",
        type=_parse_bool_flag,
        default=False,
        help="BUILD_THREADED (OpenMP) flag. Default: FALSE.",
    )
    parser.add_argument(
        "--gpu-type",
        default="none",
        help='GPU_TYPE. Default: "none".',
    )
    parser.add_argument(
        "--comp-interface",
        default="mct",
        choices=("mct", "moab", "nuopc"),
        help='COMP_INTERFACE. Default: "mct".',
    )
    parser.add_argument(
        "--node-count",
        type=int,
        default=1,
        help="Node count (NUM_NODES). Default: 1.",
    )
    parser.add_argument(
        "--job",
        default="case.run",
        help='Job whose env to resolve. Default: "case.run".',
    )
    parser.add_argument(
        "--env",
        action="append",
        default=[],
        type=_parse_env_kv,
        metavar="KEY=VAL",
        help=(
            "Inject an additional case attribute into the FakeCase used to "
            "filter conditional XML. Repeatable. KEY is upper-cased. VAL "
            "coerces TRUE/FALSE to bool, digits to int, otherwise str."
        ),
    )
    parser.add_argument(
        "--format",
        default="sh",
        choices=("sh", "csh", "json", "report"),
        help='Output format. Default: "sh".',
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Write to PATH instead of stdout.",
    )
    parser.add_argument(
        "--allow-cross-machine",
        action="store_true",
        help=(
            "Explicit opt-in to resolve an env for a machine other than the "
            "detected host. Required only when host probe succeeds and "
            "differs from --machine; when no CIME-supported host is detected "
            "the CLI auto-enables lenient mode without this flag."
        ),
    )
    parser.add_argument(
        "--cime-root",
        default=None,
        help=(
            "Path to a CIME checkout. Overrides $CIME_ROOT and the "
            "cached / fresh-clone fallback. Must contain "
            "CIME/XML/machines.py."
        ),
    )
    parser.add_argument(
        "--e3sm-root",
        default=None,
        help=(
            "Path to an E3SM checkout. Overrides $E3SM_ROOT and the "
            "cached / fresh-download fallback. The tool reads "
            "<root>/cime_config/machines/config_machines.xml."
        ),
    )
    parser.add_argument(
        "--cache-dir",
        default=None,
        help=(
            "Override the bootstrap cache directory. Default: "
            "$XDG_CACHE_HOME/query_machine_env or ~/.cache/query_machine_env."
        ),
    )
    parser.add_argument(
        "--refresh-cache",
        action="store_true",
        help=(
            "Re-clone CIME and re-download config_machines.xml even if "
            "cached copies exist."
        ),
    )
    parser.add_argument(
        "--cime-branch",
        default="master",
        help='Branch / tag of ESMCI/cime to clone when bootstrapping. Default: "master".',
    )
    parser.add_argument(
        "--e3sm-branch",
        default="master",
        help='Branch / tag of E3SM-Project/E3SM to download config_machines.xml from. Default: "master".',
    )
    return parser


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _detect_host_machine(config_xml_path: str) -> str | None:
    """Return the auto-detected host machine name, or ``None`` if probing
    fails (e.g. on a laptop without a matching NODENAME_REGEX in the
    given ``config_machines.xml``).

    Args:
        config_xml_path: Absolute path to the ``config_machines.xml``
            file the probe should consult.
    """
    from CIME.XML.machines import Machines  # type: ignore[import-not-found]

    try:
        return Machines(infile=config_xml_path).get_machine_name()
    except Exception:
        return None


def _emit(output_path: str | None, payload: str) -> None:
    if output_path is None or output_path == "-":
        sys.stdout.write(payload)
    else:
        with open(output_path, "w") as f:
            f.write(payload)



def _call_with_optional_attributes(fn, attributes, *args):
    """Call a CIME ``Machines`` method, passing ``attributes=`` only if accepted.

    CIME's ``Machines.get_default_MPIlib`` / ``is_valid_MPIlib`` took an
    ``attributes`` kwarg in older releases; ESMCI/cime master (Dec 2026)
    dropped it. Inspect the signature rather than catching ``TypeError`` so
    genuine errors raised inside CIME are not masked.
    """
    import inspect

    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    accepts = "attributes" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if accepts:
        return fn(*args, attributes=attributes)
    return fn(*args)

def main(argv: Sequence[str] | None = None) -> int:
    """Entrypoint. ``argv`` excludes ``sys.argv[0]``; tests pass it directly."""
    from pathlib import Path

    parser = build_parser()
    args = parser.parse_args(argv)

    # --- Bootstrap CIME + config_machines.xml ---
    from e3sm_machine_env.bootstrap import (
        BootstrapError,
        bootstrap_cime,
        bootstrap_config_machines,
    )

    cache_dir = Path(args.cache_dir).expanduser() if args.cache_dir else None

    try:
        cime_source = bootstrap_cime(
            args.cime_root,
            cache_dir=cache_dir,
            refresh=args.refresh_cache,
            branch=args.cime_branch,
        )
    except BootstrapError as e:
        sys.stderr.write("ERROR: failed to bootstrap CIME: {}\n".format(e))
        return EXIT_CIME_NOT_FOUND

    try:
        xml_source = bootstrap_config_machines(
            args.e3sm_root,
            cache_dir=cache_dir,
            refresh=args.refresh_cache,
            branch=args.e3sm_branch,
        )
    except BootstrapError as e:
        sys.stderr.write(
            "ERROR: failed to bootstrap config_machines.xml: {}\n".format(e)
        )
        return EXIT_CIME_NOT_FOUND

    # Export SRCROOT so CIME's Files() can locate config_files.xml
    # next to the resolved config_machines.xml. CIME's get_src_root()
    # honours this env var unconditionally.
    os.environ["SRCROOT"] = str(xml_source.srcroot)

    # CIME imports must come AFTER bootstrap_cime put it on sys.path.
    from CIME.utils import CIMEError  # type: ignore[import-not-found]
    from CIME.XML.machines import Machines  # type: ignore[import-not-found]

    from e3sm_machine_env.core import resolve_machine_env
    from e3sm_machine_env import emitter

    config_xml_path = str(xml_source.path)

    # --- Load target machine from the E3SM-specific config_machines.xml ---
    try:
        machobj = Machines(infile=config_xml_path, machine=args.machine)
    except Exception as e:
        sys.stderr.write(
            "ERROR: unknown or unloadable machine {!r}: {}\n".format(args.machine, e)
        )
        return EXIT_UNKNOWN_MACHINE

    # --- Cross-machine handling ---
    host = _detect_host_machine(config_xml_path)
    is_cross = host is None or host != args.machine
    if host is not None and host != args.machine and not args.allow_cross_machine:
        sys.stderr.write(
            "ERROR: requested machine '{}' differs from detected host '{}'.\n"
            "       Pass --allow-cross-machine to resolve the env anyway.\n"
            "       (No `module load` is ever run by this tool; the flag is\n"
            "       there to make cross-machine intent explicit. In that mode\n"
            "       $SHELL{{...}} and $ENV{{...}} are kept literal and translated\n"
            "       to $(...) / ${{...}} in sh output so the file is sourceable\n"
            "       on the target machine but not on this host.)\n".format(
                args.machine, host
            )
        )
        return EXIT_CROSS_MACHINE_NOT_ALLOWED
    if host is None and not args.allow_cross_machine:
        sys.stderr.write(
            "Note: no CIME-supported host detected on this node; resolving "
            "'{}' in lenient mode ($SHELL{{...}} and $ENV{{...}} kept literal, "
            "translated to $(...) / ${{...}} in sh output).\n".format(args.machine)
        )

    # --- Resolve defaults / validate ---
    try:
        compiler = args.compiler or machobj.get_default_compiler()
        mpi_attrs = {"compiler": compiler, "threaded": args.threaded}
        mpilib = args.mpilib or _call_with_optional_attributes(
            machobj.get_default_MPIlib, mpi_attrs
        )
        if not machobj.is_valid_compiler(compiler):
            sys.stderr.write(
                "ERROR: compiler '{}' is not valid for machine '{}'\n".format(
                    compiler, args.machine
                )
            )
            return EXIT_BAD_COMPILER_OR_MPILIB
        if not _call_with_optional_attributes(
            machobj.is_valid_MPIlib, mpi_attrs, mpilib
        ):
            sys.stderr.write(
                "ERROR: MPI library '{}' is not valid for machine '{}' (compiler={})\n".format(
                    mpilib, args.machine, compiler
                )
            )
            return EXIT_BAD_COMPILER_OR_MPILIB
    except Exception as e:
        sys.stderr.write("ERROR: {}\n".format(e))
        return EXIT_ERR

    # --- Build extra_vals ---
    extra_vals: dict[str, object] = {"NUM_NODES": args.node_count}
    for key, value in args.env:
        extra_vals[str(key).upper()] = value

    # --- Resolve ---
    try:
        resolved = resolve_machine_env(
            machobj,
            compiler=compiler,
            mpilib=mpilib,
            debug=args.debug,
            threaded=args.threaded,
            gpu_type=args.gpu_type,
            comp_interface=args.comp_interface,
            job=args.job,
            extra_vals=extra_vals,
            allow_unresolved=is_cross,
        )
    except CIMEError as e:
        msg = str(e)
        if "FakeCase does not support getting value of" in msg:
            sys.stderr.write(
                "ERROR: {}\n"
                "HINT: the machine's XML conditionally filters on an attribute\n"
                "      the CLI didn't supply. Re-run with --env KEY=VAL to\n"
                "      provide it (KEY is the attribute name shown above).\n".format(msg)
            )
            return EXIT_MISSING_ATTRIBUTE
        sys.stderr.write("ERROR: {}\n".format(msg))
        return EXIT_ERR
    except Exception as e:
        sys.stderr.write("ERROR: failed to resolve env: {}\n".format(e))
        traceback.print_exc(file=sys.stderr)
        return EXIT_ERR

    # --- Emit ---
    try:
        sysos = machobj.get_value("OS")
        extra_vals_for_output = {
            k: v for k, v in extra_vals.items() if k != "NUM_NODES"
        }

        if args.format in ("sh", "csh"):
            text = emitter.format_sh(
                resolved,
                shell=args.format,
                compiler=compiler,
                mpilib=mpilib,
                debug=args.debug,
                sysos=sysos,
                translate_for_cross_machine=is_cross,
            )
            _emit(args.output, text)
        elif args.format == "json":
            payload = emitter.format_json(
                resolved,
                machine=args.machine,
                compiler=compiler,
                mpilib=mpilib,
                debug=args.debug,
                threaded=args.threaded,
                gpu_type=args.gpu_type,
                comp_interface=args.comp_interface,
                job=args.job,
                node_count=args.node_count,
                extra_vals=extra_vals_for_output,
                host_machine=host,
                cime_root=str(cime_source.path),
                cime_root_source=cime_source.source,
                config_xml=str(xml_source.path),
                config_xml_source=xml_source.source,
            )
            _emit(args.output, emitter.format_json_text(payload))
        elif args.format == "report":
            text = emitter.format_report(
                resolved,
                machine=args.machine,
                compiler=compiler,
                mpilib=mpilib,
                debug=args.debug,
                threaded=args.threaded,
                gpu_type=args.gpu_type,
                comp_interface=args.comp_interface,
                job=args.job,
                node_count=args.node_count,
                extra_vals=extra_vals_for_output,
                host_machine=host,
                cime_root=str(cime_source.path),
                cime_root_source=cime_source.source,
                config_xml=str(xml_source.path),
                config_xml_source=xml_source.source,
            )
            _emit(args.output, text)
        else:  # pragma: no cover - argparse restricts choices
            sys.stderr.write("ERROR: unknown format {!r}\n".format(args.format))
            return EXIT_ERR
    except Exception as e:
        sys.stderr.write("ERROR: failed to emit output: {}\n".format(e))
        traceback.print_exc(file=sys.stderr)
        return EXIT_ERR
    finally:
        resolved.cleanup()

    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
