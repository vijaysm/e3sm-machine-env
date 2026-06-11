"""Drive CIME's EnvMachSpecific machinery to resolve a machine's runtime
shell environment without writing a case or mutating ``os.environ``.

This is the standalone equivalent of what
``CIME.BuildTools.configure.generate_env_mach_specific`` does inside
``case.setup``. It deliberately reuses CIME's own ``EnvMachSpecific``
class (with ``standalone_configure=True``) so the strict output is
byte-identical to ``.env_mach_specific.sh`` produced by ``case.setup``.

For cross-machine inspection the :class:`LenientEnvMachSpecific`
subclass keeps ``$SHELL{...}`` and ``$ENV{...}`` literal in the action
list -- the CLI emitter translates them to POSIX ``$(...)`` /
``${...}`` so the resulting sh file is sourceable on the *target*
machine without ever baking in host-resolved values.

CIME must already be importable; call
:func:`e3sm_machine_env.cime_loader.bootstrap_cime` before importing this module.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass, field
from typing import Any

from CIME.utils import expect, get_model, get_src_root  # type: ignore[import-not-found]
from CIME.XML.env_mach_specific import EnvMachSpecific  # type: ignore[import-not-found]


# ---------------------------------------------------------------------------
# FakeCase shim
# ---------------------------------------------------------------------------
# Note: a near-identical class exists inside CIME
# (CIME.BuildTools.configure.FakeCase). It is replicated here -- with one
# small extension (``extra_vals``) -- so the standalone tool has zero
# dependencies on CIME internals beyond the public EnvMachSpecific API.
# Both classes are intentionally tiny; drift risk is low and any drift
# in the *node-matching* behaviour they feed into is caught by the
# golden-file equivalence test in tests/.


class FakeCase:
    """Minimal ``Case``-compatible shim for driving ``EnvMachSpecific``.

    ``EnvMachSpecific._match_attribs`` calls ``case.get_value(attr.upper())``
    for every XML attribute it filters on (``compiler``, ``mpilib``,
    ``DEBUG``, ``gpu_type``, etc.). This shim provides just those reads
    against an in-memory dict populated from user-supplied flags and
    sensible defaults derived from the surrounding CIME / E3SM tree.

    The ``get_value`` lookup intentionally raises (via CIME's ``expect``)
    when an unknown attribute is requested. Surfacing missing inputs is
    preferable to silently producing wrong output; the CLI catches the
    resulting :class:`CIMEError` and surfaces it with a ``--env KEY=VAL``
    remediation hint.

    Args:
        compiler: Compiler vendor (``intel``, ``gnu``, ``nvidia`` ...).
        mpilib: MPI library (``openmpi``, ``mpich`` ...).
        debug: Boolean DEBUG flag.
        comp_interface: Coupler interface (``mct``, ``moab``, ``nuopc``).
        threading: Build-threaded (OpenMP) flag.
        gpu_type: GPU type or ``"none"``.
        extra_vals: Optional ``dict`` of additional ``(KEY, VAL)`` pairs
            merged into the value table after the defaults. Keys are
            upper-cased to match CIME's case-attribute convention.
    """

    def __init__(
        self,
        compiler: str,
        mpilib: str,
        debug: bool,
        comp_interface: str,
        threading: bool = False,
        gpu_type: str = "none",
        extra_vals: dict[str, Any] | None = None,
    ) -> None:
        self._vals: dict[str, Any] = {
            "COMPILER": compiler,
            "MPILIB": mpilib,
            "DEBUG": debug,
            "COMP_INTERFACE": comp_interface,
            "PIO_VERSION": 2,
            "GPU_TYPE": gpu_type,
            "BUILD_THREADED": threading,
            "MODEL": get_model(),
            "SRCROOT": get_src_root(),
        }
        if extra_vals:
            for key, value in extra_vals.items():
                self._vals[str(key).upper()] = value

    def get_build_threaded(self) -> bool:
        return self.get_value("BUILD_THREADED")

    def get_case_root(self) -> str:
        return self.get_value("CASEROOT")

    def get_value(self, attrib: str) -> Any:
        expect(
            attrib in self._vals,
            "FakeCase does not support getting value of '%s'" % attrib,
        )
        return self._vals[attrib]

    def set_value(self, attrib: str, value: Any) -> None:
        self._vals[attrib] = value


# ---------------------------------------------------------------------------
# Lenient EnvMachSpecific
# ---------------------------------------------------------------------------


class LenientEnvMachSpecific(EnvMachSpecific):
    """EnvMachSpecific variant for cross-machine inspection.

    Diverges from the strict CIME path in exactly one way:
    ``_compute_actions`` does NOT call ``get_resolved_value`` on action
    values. That means ``$SHELL{cmd}`` is never executed and
    ``$ENV{VAR}`` is never substituted from the host's environment.
    Both are kept LITERAL in the action list.

    Why this matters: on a laptop the canonical strict path would
    happily run ``$SHELL{dirname $(dirname $(which h5dump))}`` because
    the laptop has its own h5dump on PATH -- baking the laptop's
    ``/opt/hdf5`` into output that supposedly describes e.g. chrysalis.
    Catching the exception only when the command fails is not enough;
    the command must not run at all.

    The CLI emitter translates the preserved ``$SHELL{cmd}`` ->
    ``$(cmd)`` and ``$ENV{VAR}`` -> ``${VAR}`` so the resulting sh file
    is sourceable on the *target* machine, where the commands and env
    vars exist.

    ``$COMPILER`` and ``$MPILIB`` are still substituted because they
    are user-supplied flags, not host state.
    """

    def _compute_actions(self, nodes, child_tag, case, job=None):
        # Mirror of EnvMachSpecific._compute_actions with the
        # `val = self.get_resolved_value(val)` line and its trailing
        # `expect("$" not in val, ...)` guard removed. Any change to the
        # base implementation should be reflected here; the golden-file
        # tests will catch drift in node-matching / attribute-filter
        # behaviour.
        result: list[tuple[str, Any]] = []
        compiler = case.get_value("COMPILER")
        mpilib = case.get_value("MPILIB")

        for node in nodes:
            if self._match_attribs(self.attrib(node), case, job=job):
                for child in self.get_children(root=node):
                    expect(
                        self.name(child) == child_tag,
                        "Expected {} element".format(child_tag),
                    )
                    if self._match_attribs(self.attrib(child), case, job=job):
                        val = self.text(child)
                        if val is not None:
                            for repl_this, repl_with in [
                                ("$COMPILER", compiler),
                                ("$MPILIB", mpilib),
                            ]:
                                val = val.replace(repl_this, repl_with)
                        name = self.get(child, "name")
                        if name:
                            result.append((name, val))
                        else:
                            result.append(
                                ("source", self.get(child, "source") + " " + (val or ""))
                            )
        return result


# ---------------------------------------------------------------------------
# Resolved-env container + driver
# ---------------------------------------------------------------------------


@dataclass
class ResolvedEnv:
    """Output of :func:`resolve_machine_env`.

    Attributes:
        ems: The (possibly lenient) ``EnvMachSpecific`` instance, used
            by the sh/csh emitter via ``ems._make_env_mach_specific_file_impl``.
        fake_case: The ``FakeCase`` instance passed to the emitter.
        modules: ``[(action, argument)]`` list from
            ``ems._get_modules_for_case`` or ``None``.
        env_vars: ``[(name, value)]`` list from
            ``ems._get_envs_for_case`` or ``None``.
        resources: ``[(name, value)]`` list from
            ``ems._get_resources_for_case`` or ``None``.
        module_system: Module-system type string
            (``module`` / ``generic`` / ``none`` / ...).
        sh_init_path: Path to the module-system sh init script or
            ``None`` if the machine has no module system.
        output_dir: Directory used as the EnvMachSpecific working dir.
            When ``resolve_machine_env`` allocated a temp directory it
            is the caller's responsibility to call
            :meth:`ResolvedEnv.cleanup`; when the caller supplied
            ``output_dir`` ``cleanup`` is a no-op.
    """

    ems: EnvMachSpecific
    fake_case: FakeCase
    modules: list[tuple[str, Any]] | None
    env_vars: list[tuple[str, Any]] | None
    resources: list[tuple[str, Any]] | None
    module_system: str
    sh_init_path: str | None
    output_dir: str
    _owned_tmpdir: str | None = field(default=None, repr=False)

    def cleanup(self) -> None:
        """Remove the temp directory if :func:`resolve_machine_env`
        allocated one. Safe to call multiple times."""
        if self._owned_tmpdir is not None and os.path.isdir(self._owned_tmpdir):
            shutil.rmtree(self._owned_tmpdir, ignore_errors=True)
            self._owned_tmpdir = None


def resolve_machine_env(
    machobj,
    *,
    compiler: str,
    mpilib: str,
    debug: bool,
    threaded: bool = False,
    gpu_type: str = "none",
    comp_interface: str = "mct",
    job: str = "case.run",
    extra_vals: dict[str, Any] | None = None,
    unit_testing: bool = False,
    output_dir: str | None = None,
    allow_unresolved: bool = False,
) -> ResolvedEnv:
    """Resolve the runtime env ``case.setup`` would emit for a machine.

    Drives the same ``EnvMachSpecific`` machinery that ``case.setup``
    and ``CIME.BuildTools.configure.generate_env_mach_specific`` use
    (``standalone_configure=True``), populates it against the given
    ``machobj``, and returns the resolved module /
    environment-variable / ulimit action lists alongside the configured
    ``EnvMachSpecific`` and :class:`FakeCase` instances.

    This function never calls ``EnvMachSpecific.load_env``, so it is
    safe to invoke for machines other than the current host: no
    ``module`` commands run and ``os.environ`` is untouched. Callers
    wanting to materialise the shell file can pass the returned ``ems``
    into ``ems.make_env_mach_specific_file(shell, fake_case, output_dir=...)``
    or call ``ems._make_env_mach_specific_file_impl(shell, fake_case)``
    for in-memory output.

    Args:
        machobj: ``CIME.XML.machines.Machines`` instance for the target
            machine.
        compiler: Compiler vendor.
        mpilib: MPI library.
        debug: DEBUG flag.
        threaded: BUILD_THREADED (OpenMP) flag.
        gpu_type: GPU_TYPE value.
        comp_interface: COMP_INTERFACE value (mct / moab / nuopc).
        job: Job name (``"case.run"`` by default).
        extra_vals: Additional ``(KEY, VAL)`` pairs merged into the
            FakeCase value table -- use this for XML conditionals
            gated on attributes not covered by the named parameters.
        unit_testing: Forwarded to ``EnvMachSpecific.__init__``.
        output_dir: Directory used as the ``EnvMachSpecific`` working
            directory. If ``None`` a temporary directory is allocated;
            the returned :class:`ResolvedEnv` carries it and exposes
            :meth:`ResolvedEnv.cleanup`.
        allow_unresolved: When True, use :class:`LenientEnvMachSpecific`
            so that ``$SHELL{...}`` and ``$ENV{...}`` are kept literal.
            Intended for cross-machine inspection where executing those
            substitutions would silently bake host-resolved values into
            output that supposedly describes a different machine.

    Returns:
        A populated :class:`ResolvedEnv`.
    """
    owned_tmpdir: str | None = None
    if output_dir is None:
        owned_tmpdir = tempfile.mkdtemp(prefix="e3sm_machine_env_")
        output_dir = owned_tmpdir

    try:
        ems_path = os.path.join(output_dir, "env_mach_specific.xml")
        if os.path.exists(ems_path):
            os.remove(ems_path)

        ems_cls = LenientEnvMachSpecific if allow_unresolved else EnvMachSpecific
        ems = ems_cls(
            output_dir,
            unit_testing=unit_testing,
            standalone_configure=True,
        )
        ems.populate(
            machobj,
            attributes={
                "mpilib": mpilib,
                "compiler": compiler,
                "threaded": threaded,
            },
        )
        ems.write()

        fake_case = FakeCase(
            compiler,
            mpilib,
            debug,
            comp_interface,
            threading=threaded,
            gpu_type=gpu_type,
            extra_vals=extra_vals,
        )

        modules = ems._get_modules_for_case(fake_case, job=job)
        env_vars = ems._get_envs_for_case(fake_case, job=job)
        resources = ems._get_resources_for_case(fake_case)

        module_system = ems.get_module_system_type()
        try:
            sh_init_path = ems.get_module_system_init_path("sh")
        except Exception:
            sh_init_path = None

        return ResolvedEnv(
            ems=ems,
            fake_case=fake_case,
            modules=modules,
            env_vars=env_vars,
            resources=resources,
            module_system=module_system,
            sh_init_path=sh_init_path,
            output_dir=output_dir,
            _owned_tmpdir=owned_tmpdir,
        )
    except Exception:
        if owned_tmpdir is not None:
            shutil.rmtree(owned_tmpdir, ignore_errors=True)
        raise
