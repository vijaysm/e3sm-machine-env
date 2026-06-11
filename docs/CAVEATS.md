# Caveats

Things to be aware of when using `query_machine_env`. Most of these
are intentional design trade-offs rather than bugs; understanding them
will save you debugging time.

## Contents

1. [What is and isn't covered](#what-is-and-isnt-covered)
2. [Cross-machine resolution](#cross-machine-resolution)
3. [Strict mode requires the right host](#strict-mode-requires-the-right-host)
4. [`$SHELL{...}` / `$ENV{...}` markers in output](#shell--env-markers-in-output)
5. [Why two files are downloaded](#why-two-files-are-downloaded)
6. [Cache invalidation and branch switching](#cache-invalidation-and-branch-switching)
7. [`SRCROOT` env var is set as a side effect](#srcroot-env-var-is-set-as-a-side-effect)
8. [Machines whose `<env>` blocks reference unset attributes](#machines-whose-env-blocks-reference-unset-attributes)
9. [Module batching is CIME's job](#module-batching-is-cimes-job)
10. [CIME schema drift](#cime-schema-drift)
11. [Auto-detection of the host machine](#auto-detection-of-the-host-machine)
12. [Network requirements](#network-requirements)
13. [The tool reads CIME at runtime](#the-tool-reads-cime-at-runtime)

## What is and isn't covered

The tool resolves **only the runtime shell env** —
`.env_mach_specific.sh` / `.env_mach_specific.csh` equivalent.

Out of scope (intentionally):

- **CMake macros / Makefile macros.** CIME's `cmake_macros/` are a
  separate axis; reproducing them would require running
  `CmakeTmpBuildDir` and is not implemented here.
- **mpirun command resolution.** The `<mpirun>` blocks in
  `config_machines.xml` are not emitted.
- **Batch-system directives.** Queue, walltime, account, PE layout —
  none of these are part of the output. Use CIME's `case.submit`
  preview for that.
- **Actually loading modules.** The tool resolves and serialises only.
  No `module load` is ever executed on the host.
- **Unsupported machines.** Hard-fails with exit code 2 on unknown
  `--machine`. No on-the-fly machine synthesis.

If you need any of the above, you still need a real CIME case.

## Cross-machine resolution

The most subtle thing the tool does. In lenient (cross-machine) mode:

- `$SHELL{cmd}` markers in `<env>` values are **NOT** executed.
- `$ENV{VAR}` markers are **NOT** substituted from your host
  environment.
- Both are kept literal in the resolved action list and translated
  to POSIX shell syntax (`$(cmd)` / `${VAR}`) only at sh emission.

This is **deliberate**, not a limitation: executing `$SHELL{dirname
$(dirname $(which h5dump))}` on a laptop where `h5dump` happens to be
at `/opt/hdf5/bin/h5dump` (from Homebrew or a system install) would
silently bake `HDF5_ROOT=/opt/hdf5` into output supposedly describing
chrysalis. That's worse than wrong — it looks plausible. So the
lenient mode skips the substitution entirely and defers it to
shell source-time on the target machine, where the right binaries
exist.

A regression test (`test_cross_machine_does_not_leak_host_shell_paths`)
asserts this for HDF5 / NETCDF / PNETCDF paths on chrysalis. If you
find an env var whose value contains a literal host path that
shouldn't be there, that's a bug — please report it.

## Strict mode requires the right host

The byte-equivalent-to-`case.setup` guarantee only holds in
**strict mode**, which requires:

1. `Machines()` (no args) successfully probes the host via
   `NODENAME_REGEX` in `config_machines.xml`, AND
2. The detected host matches `--machine`.

On a developer laptop neither condition is usually met:
`NODENAME_REGEX` patterns target HPC cluster login nodes, not
laptops. The tool then auto-selects lenient mode and prints a
one-line stderr notice. The output is still useful — and still
sourceable on the target — but it is no longer *byte-identical* to
what `case.setup` would write on that target.

If you genuinely need strict-mode output, run the tool *on* the
target machine.

## `$SHELL{...}` / `$ENV{...}` markers in output

In lenient mode the report format intentionally shows these markers
literally:

```
  export HDF5_ROOT=$SHELL{dirname $(dirname $(which h5dump))}    # resolves at shell source-time on target
```

This is **not** the sh output — it's the report annotation showing
you what the underlying XML said. The sh output for the same value
is:

```
export HDF5_ROOT=$(dirname $(dirname $(which h5dump)))
```

which is valid POSIX shell and will resolve correctly when sourced on
the target machine.

Strict-mode output never contains these markers; they're fully
resolved by CIME before emission. If you see them in strict mode,
something is wrong.

## Why two files are downloaded

The bootstrapper fetches both:

- `cime_config/config_files.xml`
- `cime_config/machines/config_machines.xml`

CIME's `Files()` class (constructed unconditionally inside every
`Machines(infile=...)` call) reads `config_files.xml` to resolve
cross-file references like `MACHINES_SPEC_FILE` and to find XML
schemas. Without it, even an explicit `infile=` `Machines()` call
fails with `FileNotFoundError: .../cime_config/config_files.xml`.

The cache mirrors the E3SM directory layout (`<cache>/e3sm/cime_config/...`)
so CIME's `get_src_root()` walks up correctly. The CLI exports
`SRCROOT=<cache>/e3sm` to make `get_src_root()` deterministic
regardless of where the tool was invoked.

## Cache invalidation and branch switching

The cache is keyed by **path**, not branch tag. If you bootstrap once
with `--e3sm-branch master`, then re-run with `--e3sm-branch v3.0`
without `--refresh-cache`, you'll get the master-branch cache hit —
silently. The branch flag is consulted only at fetch time.

Two ways to avoid this:

1. **Always pass `--refresh-cache` when switching branches.**
2. **Use a per-branch cache directory:**
   ```bash
   query_machine_env --machine chrysalis --e3sm-branch v3.0    --cache-dir ~/.cache/e3sm_machine_env-v3.0
   query_machine_env --machine chrysalis --e3sm-branch master  --cache-dir ~/.cache/e3sm_machine_env-master
   ```
   This is the recommended pattern for comparing branches.

The same caveat applies to `--cime-branch`.

## `SRCROOT` env var is set as a side effect

Every invocation sets `os.environ["SRCROOT"]` to the directory above
`cime_config/` (the resolved E3SM root or its cache mirror). This is
required for CIME's `Files()` discovery to work.

The variable is set **for the duration of the current process** only —
it does not leak into your shell because subprocess env mutations
don't propagate up. But:

- If you import `e3sm_machine_env.cli` in a long-running Python process,
  `SRCROOT` will be set there too. If your process relied on a
  previous `SRCROOT` value, this overwrites it.
- If you have a `SRCROOT` already set in your shell, the CLI uses
  the bootstrapped value, not yours.

## Machines whose `<env>` blocks reference unset attributes

Some machine XMLs gate `<env>` or `<modules>` blocks on attributes
the CLI doesn't expose as a named flag — for example, a machine
might have `<env compset="F2010">...`. When CIME's `_match_attribs`
calls `case.get_value("COMPSET")` and our `FakeCase` doesn't have
that key, you'll see:

```
ERROR: ERROR: FakeCase does not support getting value of 'COMPSET'
HINT: the machine's XML conditionally filters on an attribute
      the CLI didn't supply. Re-run with --env KEY=VAL to
      provide it ...
```

Pass the missing attribute with `--env`:

```bash
query_machine_env --machine some-mach --env COMPSET=F2010
```

This surfaces the missing input rather than silently producing wrong
env. Exit code is 5.

## Module batching is CIME's job

Sequential `module load X`, `module load Y`, `module load Z` are
batched into a single `module load X Y Z` line by CIME's emitter —
this is what `case.setup` does too. The tool inherits this behaviour
unchanged because it calls CIME's emitter directly.

If you're diffing output across CIME versions and notice that
batching boundaries have moved, that's CIME, not this tool.

## CIME schema drift

`query_machine_env` is a consumer of CIME's `EnvMachSpecific` and
`Machines` APIs. CIME treats those as **internal** and may break
their signatures across releases. We pin neither — by default the
bootstrapper clones CIME `master`.

If you hit a `TypeError` or `AttributeError` deep inside CIME
internals after a CIME release, two options:

1. Pin to a known-working CIME with `--cime-branch <some-tag>` or
   `--cime-root /path/to/known/good`.
2. Open an issue; we'll update the tool to track the new CIME API.

The `LenientEnvMachSpecific._compute_actions` method explicitly
mirrors the upstream `_compute_actions` and could drift if CIME
changes its filtering or substitution logic. The test
`test_cli_succeeds_for_known_cross_machine` and the regression
test for HDF5/NETCDF paths catch the most common drift modes.

## Auto-detection of the host machine

Host detection runs `Machines(infile=<resolved xml>).get_machine_name()`,
which probes the host via `NODENAME_REGEX` patterns in the resolved
`config_machines.xml`. Two situations to be aware of:

1. **You're on a CIME machine but the wrong `config_machines.xml`
   was bootstrapped.** If you point `--e3sm-root` at a different
   E3SM checkout than the one matching your host, the probe may
   miss. Override with `--allow-cross-machine` or set `--e3sm-root`
   to the right checkout.
2. **You're on a host whose `NODENAME_REGEX` matches multiple
   machines.** CIME picks the first match. If you want to query
   a specific one, pass `--machine` explicitly (which you must do
   anyway).

## Network requirements

When the cache is cold, first run requires:

- `git` on PATH for the CIME shallow clone.
- HTTPS access to `github.com` (CIME clone).
- HTTPS access to `raw.githubusercontent.com` (E3SM config files).

Behind a corporate firewall or air-gapped machine: use `--cime-root` /
`--e3sm-root` against local checkouts, or pre-warm the cache by
copying the layout from another machine.

No network is touched after the cache is warm, even when
`--refresh-cache` is *not* passed. The cache check is filesystem-only.

## The tool reads CIME at runtime

`query_machine_env` is a thin shim over CIME's actual resolver.
That means:

- CIME bugs surface here. If the same `case.setup` invocation fails
  on the target machine, this tool will fail the same way.
- CIME warnings (e.g. about deprecated XML attributes) go to stderr
  and may clutter the output. Suppress with `2>/dev/null` if your
  consumer can't tolerate stderr noise.
- The tool inherits CIME's Python version requirements (3.9+).

The alternative — re-implementing CIME's XML matcher and emitter
ourselves — was considered and rejected: it would require ~200 LOC
of duplication that silently drifts when CIME evolves, breaking the
"byte-identical to `case.setup`" claim.

If you want a purely standalone tool with no CIME dependency,
that's a different design. Open an issue.
