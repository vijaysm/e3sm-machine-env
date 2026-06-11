# Usage

`query_machine_env` dumps the runtime shell environment (modules, env
vars, ulimits, shell-init source line) that E3SM's `case.setup` would
produce for a given `(machine, compiler, mpilib, DEBUG, ...)`
combination, **without requiring a case to exist**.

This document is the long-form usage guide. For installation and the
30-second elevator pitch see [README.md](../README.md). For concrete
ready-to-copy recipes see [EXAMPLES.md](EXAMPLES.md). For pitfalls and
limitations see [CAVEATS.md](CAVEATS.md).

## Contents

1. [Mental model](#mental-model)
2. [Basic invocation](#basic-invocation)
3. [Choosing what to ask about](#choosing-what-to-ask-about)
4. [Output formats](#output-formats)
5. [Sourcing the env on the target machine](#sourcing-the-env-on-the-target-machine)
6. [Cross-machine inspection](#cross-machine-inspection)
7. [Bootstrap and the local cache](#bootstrap-and-the-local-cache)
8. [Pinning E3SM and CIME versions](#pinning-e3sm-and-cime-versions)
9. [Using local checkouts](#using-local-checkouts)
10. [Diffing and auditing](#diffing-and-auditing)
11. [Programmatic API](#programmatic-api)
12. [Exit codes](#exit-codes)

## Mental model

The tool is a **read-only introspector**. It never runs `module load`,
never mutates `os.environ`, never modifies any case directory. It
asks CIME's existing `EnvMachSpecific` resolver: *"what would
`case.setup` emit for these inputs?"* and reformats the answer for
human or machine consumption.

Three formats:

- `sh` / `csh` — same shell file `case.setup` writes inside a CASEROOT
  (with one small bit of translation when inspecting cross-machine).
- `json` — structured snapshot for diffing, scripting, or capturing
  the full resolution context.
- `report` — pretty-printed grouped view annotated with inputs,
  CIME root, and source of every loaded fragment. Best for debugging
  "why is this module being loaded?".

The resolver runs in one of two modes, chosen automatically based on
whether the host you're running on matches the machine you're asking
about:

| Mode | When | Behaviour |
|---|---|---|
| **Strict** | Host matches `--machine` | Same code path as `case.setup`. Output is **byte-identical**. |
| **Lenient** | Host differs / cannot be probed | `$SHELL{...}` and `$ENV{...}` markers are **not** executed; the sh emitter translates them to POSIX `$(...)` / `${...}` so the file is sourceable on the target machine. |

This split is what makes cross-machine inspection safe — see
[Cross-machine inspection](#cross-machine-inspection).

## Basic invocation

```bash
# Default: sh format, default compiler + MPI lib for the named machine
query_machine_env --machine chrysalis
```

On a host that the tool can probe (i.e. `Machines().get_machine_name()`
returns a match) and where the request is for that same host, this
emits the strict path. On any other setup, it auto-switches to lenient
mode and prints a one-line stderr notice so you know.

Discoverable help:

```bash
query_machine_env --help
```

## Choosing what to ask about

Every input is a CLI flag with a sensible default derived from the
machine's `config_machines.xml`. The defaults match what `case.setup`
would pick when those values aren't explicitly overridden in a case.

| Flag | Default | Affects |
|---|---|---|
| `--compiler C` | machine's `<COMPILERS>` first entry | Which `<modules compiler="...">` blocks match. |
| `--mpilib M` | machine's `<MPILIBS>` first entry that satisfies `--compiler` / `--threaded` | Which `<modules mpilib="...">` blocks match. |
| `--case-debug TRUE|FALSE` | `FALSE` | Conditional `<modules DEBUG="...">` blocks. |
| `--threaded TRUE|FALSE` | `FALSE` | OpenMP-gated modules; `BUILD_THREADED` case attribute. |
| `--gpu-type TYPE` | `none` | `<modules gpu_type="...">` filtering. |
| `--comp-interface mct|moab|nuopc` | `mct` | Coupler-specific filtering. |
| `--node-count N` | `1` | Exposed as `NUM_NODES` to XML conditionals. |
| `--job NAME` | `case.run` | Subgroup for queue-gated nodes. |
| `--env KEY=VAL` | (none) | Any other case attribute the XML conditionals reference. Repeatable. Upper-cased automatically. |

> The `--case-debug` flag (not `--debug`) is named to avoid colliding
> with CIME's standard `--debug` logging flag.

Example — Debug build with custom env attribute:

```bash
query_machine_env --machine chrysalis --compiler intel \
                  --case-debug TRUE --threaded TRUE \
                  --env PROFILE=fast
```

## Output formats

### `--format sh` (default)

Reproduces `.env_mach_specific.sh` exactly as `case.setup` would
write it. Includes:

- A header comment block.
- The module-system init source line (e.g. `. /opt/cray/pe/lmod/...sh`).
- Batched `module load X Y Z` commands.
- `export NAME=VALUE` (or `unset NAME`) lines for every
  `<environment_variables>` entry.
- `ulimit` lines for any `<resource_limits>`.
- A trailing block: `export COMPILER=... / MPILIB=... / DEBUG=... /
  OS=...` (matching `case.setup`'s post-write append).

### `--format csh`

C-shell equivalent — `source` instead of `.`, `setenv` instead of
`export`, `limit` instead of `ulimit`.

### `--format json`

Machine-readable structured output. Schema (versioned):

```json
{
  "schema_version": 1,
  "machine": "chrysalis",
  "compiler": "intel",
  "mpilib": "openmpi",
  "debug": false, "threaded": false, "gpu_type": "none",
  "comp_interface": "mct", "job": "case.run", "node_count": 1,
  "module_system": {
    "type": "module",
    "init_path": "/gpfs/fs1/soft/.../lmod/lmod/init/sh",
    "cmd_path": "module"
  },
  "modules": [
    { "action": "load", "argument": "intel/20.0.4-kodw73g" },
    ...
  ],
  "env_vars": [
    { "name": "NETCDF_PATH", "value": "/...", "kind": "export" },
    { "name": "FOO",         "value": null,   "kind": "unset"  }
  ],
  "ulimits": [
    { "resource": "RLIMIT_STACK", "value": "unlimited" }
  ],
  "inputs_resolved": {
    "machine": "chrysalis",
    "compiler": "intel", "mpilib": "openmpi",
    "debug": false, "threaded": false, "gpu_type": "none",
    "comp_interface": "mct", "job": "case.run", "node_count": 1,
    "extra_vals": {},
    "host_machine": null,
    "cime_root": "/Users/.../.cache/query_machine_env/cime",
    "cime_root_source": "cache: /Users/.../.cache/query_machine_env/cime",
    "config_xml": "/Users/.../.cache/query_machine_env/e3sm/cime_config/machines/config_machines.xml",
    "config_xml_source": "cache: /Users/.../.cache/query_machine_env/e3sm"
  }
}
```

`schema_version` is bumped on any field removal or semantic change.
Field additions don't bump it. Use it in scripts that consume the
output to fail fast on incompatible versions.

### `--format report`

Human-readable explainer:

```
========================================================================
== Inputs (resolved)
========================================================================
  machine          : chrysalis
  compiler         : intel
  ...
  CIME root        : /Users/.../.cache/query_machine_env/cime
  CIME source      : cache: /Users/.../.cache/query_machine_env/cime
  config XML       : /Users/.../.cache/query_machine_env/e3sm/cime_config/machines/config_machines.xml
  config XML src   : cache: /Users/.../.cache/query_machine_env/e3sm

========================================================================
== Module system
========================================================================
  type      : module
  init path : /gpfs/.../lmod/lmod/init/sh

========================================================================
== Module actions (in source order)
========================================================================
  load     intel/20.0.4-kodw73g
  load     openmpi/4.1.6-2mm63n2
  ...

========================================================================
== Environment variables (in source order)
========================================================================
  export PNETCDF_PATH=$SHELL{...}    # resolves at shell source-time on target
  export NETCDF_C_PATH=$SHELL{...}   # resolves at shell source-time on target
  ...

========================================================================
== Resource limits (ulimit)
========================================================================
  (none)
```

The trailing-comment annotation on each env-var line tells you whether
the value is fully resolved or will be evaluated at shell source-time
on the target machine.

## Sourcing the env on the target machine

The sh output is a stand-in replacement for what `case.setup` writes
into a CASEROOT. To activate the env in your current shell:

```bash
# On the target machine
query_machine_env --machine $(hostname-derived-name) > env.sh
source env.sh
# Now your shell has the modules loaded and env vars set
```

For cross-machine generation (you're on a laptop, target is a cluster)
the workflow is:

```bash
# On the laptop
query_machine_env --machine chrysalis --compiler intel > chrysalis-env.sh
scp chrysalis-env.sh chrysalis:~/env/
# On chrysalis
source ~/env/chrysalis-env.sh
```

The `$SHELL{...}` and `$ENV{...}` markers in the XML resolve at
source-time on chrysalis, where the necessary binaries and env vars
exist. This is what makes cross-machine sh output safe.

## Cross-machine inspection

The tool runs in one of three regimes depending on host detection:

| Situation | Mode | Flag |
|---|---|---|
| Host probe succeeds, host matches `--machine` | Strict (byte-identical to `case.setup`) | none |
| Host probe succeeds, host differs from `--machine` | Lenient | `--allow-cross-machine` required |
| Host probe fails entirely (typical for laptops) | Lenient | none (auto, with stderr notice) |

The `--allow-cross-machine` flag is a *speed bump*, not a hard gate.
It exists to surface intent: "you're on a CIME host but asking about
a different one — confirm you know the output will not be a strict
case.setup reproduction".

In lenient mode the only behavioural divergence from strict is:
`$SHELL{cmd}` and `$ENV{VAR}` are kept literal in the action list,
then translated to `$(cmd)` / `${VAR}` in the sh emission. **Nothing
else changes** — module lists, conditional filtering, ordering,
ulimits are all identical.

See [CAVEATS.md](CAVEATS.md#cross-machine-resolution) for the rationale.

## Bootstrap and the local cache

On first run the tool needs two upstream pieces:

1. **CIME** — the Python package that does the env resolution.
2. **E3SM's `config_machines.xml`** + the sibling `config_files.xml` —
   the machine catalog the tool operates on. Both files are required;
   CIME's `Files()` class loads `config_files.xml` whenever any
   `Machines(infile=...)` is constructed.

Default resolution order for each piece:

**CIME**

1. `--cime-root PATH` flag
2. `$CIME_ROOT` env var
3. Cached shallow clone at `<cache>/cime/`
4. Fresh `git clone --depth 1 --branch <cime-branch> --single-branch
   https://github.com/ESMCI/cime.git <cache>/cime`

**`config_machines.xml`**

1. `--e3sm-root PATH` flag → `<root>/cime_config/machines/config_machines.xml`
2. `$E3SM_ROOT` env var → same lookup
3. Cached mirror at `<cache>/e3sm/cime_config/` (must contain both
   `config_files.xml` AND `config_machines.xml`)
4. Fresh raw download of both files into the same mirrored layout

Cache root resolution:

- `--cache-dir PATH` flag (highest priority)
- `$XDG_CACHE_HOME/query_machine_env/` if `$XDG_CACHE_HOME` is set
- `~/.cache/query_machine_env/` (fallback)

The cache is reused on subsequent runs. Use `--refresh-cache` to
force re-fetch of both CIME and the XML files.

Explicit `--cime-root` / `--e3sm-root` (and corresponding env vars)
are **never silently downgraded**. An invalid explicit path raises
rather than falling back, so your choice is always honoured.

## Pinning E3SM and CIME versions

```bash
# Pull config_machines.xml from a specific E3SM branch / tag
query_machine_env --machine chrysalis --e3sm-branch maint-3.0

# Use a specific CIME release
query_machine_env --machine chrysalis --cime-branch cime6.1.10

# Both together
query_machine_env --machine chrysalis \
                  --cime-branch cime6.1.10 \
                  --e3sm-branch maint-3.0 \
                  --refresh-cache
```

The bootstrapper caches by absolute path, not by branch tag — so
switching branches with `--cime-branch` / `--e3sm-branch` requires
`--refresh-cache` (or a different `--cache-dir`) to actually re-fetch.

> If you regularly compare across branches, point each invocation at
> a per-branch cache directory:
> ```bash
> query_machine_env --machine chrysalis --e3sm-branch v3.0 --cache-dir ~/.cache/e3sm_machine_env-v3.0
> query_machine_env --machine chrysalis --e3sm-branch master --cache-dir ~/.cache/e3sm_machine_env-master
> ```

## Using local checkouts

Skip the network entirely when you already have local trees:

```bash
# E3SM checkout supplies both CIME (via cime/ submodule) AND config XML
query_machine_env --machine chrysalis --e3sm-root ~/Code/climate/E3SM

# Use a separate CIME location + download config from E3SM upstream
query_machine_env --machine chrysalis \
                  --cime-root ~/Code/E3SM/cime \
                  --e3sm-branch master

# Env-var equivalents (same precedence as flags)
export CIME_ROOT=~/Code/climate/E3SM/cime
export E3SM_ROOT=~/Code/climate/E3SM
query_machine_env --machine chrysalis
```

`--e3sm-root` does NOT automatically use `<root>/cime` for CIME — the
two resolutions are independent. If you want both from the same E3SM
checkout, set both:

```bash
query_machine_env --machine chrysalis \
                  --cime-root ~/Code/climate/E3SM/cime \
                  --e3sm-root ~/Code/climate/E3SM
```

## Diffing and auditing

The JSON format is designed for diffing. Two common patterns:

### Compare two compilers for the same machine

```bash
query_machine_env --machine pm-cpu --compiler gnu    --format json > pm-cpu-gnu.json
query_machine_env --machine pm-cpu --compiler nvidia --format json > pm-cpu-nvidia.json
diff <(jq -S . pm-cpu-gnu.json) <(jq -S . pm-cpu-nvidia.json)
```

### Compare two E3SM branches for the same machine

```bash
query_machine_env --machine chrysalis --e3sm-branch v3.0    \
                  --cache-dir ~/.cache/e3sm_machine_env-v3.0    --format json > v3.json
query_machine_env --machine chrysalis --e3sm-branch master  \
                  --cache-dir ~/.cache/e3sm_machine_env-master  --format json > master.json
diff <(jq -S . v3.json) <(jq -S . master.json)
```

### Check that modules are present in both sh and json forms

The sh ↔ json consistency invariant is asserted by the test suite,
but you can verify yourself:

```bash
sh_text=$(query_machine_env --machine chrysalis --format sh)
json_text=$(query_machine_env --machine chrysalis --format json)
# Every `export NAME=...` in sh should have a matching entry in json
```

## Programmatic API

The CLI is a thin shim over a library you can call directly:

```python
from e3sm_machine_env.bootstrap import bootstrap_cime, bootstrap_config_machines
from e3sm_machine_env.core import resolve_machine_env

cime_source = bootstrap_cime("/path/to/cime")           # or None for auto
xml_source = bootstrap_config_machines("/path/to/E3SM") # or None for auto

import os
os.environ["SRCROOT"] = str(xml_source.srcroot)

from CIME.XML.machines import Machines
machobj = Machines(infile=str(xml_source.path), machine="chrysalis")

resolved = resolve_machine_env(
    machobj,
    compiler="intel", mpilib="openmpi", debug=False,
    allow_unresolved=True,  # for cross-machine
)
try:
    for action, argument in resolved.modules or []:
        print(action, argument)
finally:
    resolved.cleanup()
```

The emitter functions (`e3sm_machine_env.emitter.format_sh`, `format_json`,
`format_report`) accept the same `ResolvedEnv` and the resolved
inputs.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | unspecified error |
| 2 | unknown machine |
| 3 | unknown compiler / mpilib for that machine |
| 4 | cross-machine resolve attempted without `--allow-cross-machine` |
| 5 | machine XML references an attribute the CLI didn't provide (use `--env KEY=VAL`) |
| 6 | bootstrap failure (CIME clone / config download / explicit path invalid) |

Use these in CI scripts to distinguish "wrong input" from "tool
broken" failures.
