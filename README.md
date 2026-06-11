# query_machine_env

Standalone CLI that dumps the runtime shell environment (modules, env
vars, ulimits, shell-init source line) that E3SM's `case.setup` would
produce for a given `(machine, compiler, mpilib, DEBUG, ...)`
combination — **without requiring a case to exist**, and without
modifying CIME or E3SM.

The tool drives CIME's own `EnvMachSpecific` machinery
(`standalone_configure=True`) so on the host machine the sh / csh
output is **byte-identical** to `.env_mach_specific.sh` /
`.env_mach_specific.csh` inside a CASEROOT after `case.setup` runs.

For cross-machine inspection (querying chrysalis from a laptop, etc.)
the tool uses a lenient subclass that keeps `$SHELL{...}` and
`$ENV{...}` literal — values are NOT resolved against the host's PATH
or environment. The sh emitter translates the markers to POSIX
`$(...)` / `${...}` so the resulting file is sourceable on the
*target* machine without ever baking in host-resolved paths.

## What it bootstraps

The tool is a thin shim over two upstream pieces:

| Piece | Where from | Why |
|---|---|---|
| CIME (the Python package) | `ESMCI/cime` shallow clone | Provides the `EnvMachSpecific` resolver — running it directly is what guarantees byte-identical output to `case.setup`. |
| E3SM's `config_machines.xml` + `config_files.xml` | `E3SM-Project/E3SM` raw download | The machine catalog the tool operates on. Both files are needed because CIME's `Files()` class loads `config_files.xml` whenever any `Machines` is constructed. |

Both halves are cached under `~/.cache/query_machine_env/` (or
`$XDG_CACHE_HOME/query_machine_env/`) on first run. Subsequent runs
reuse the cache. `--refresh-cache` forces a re-fetch. Explicit
`--cime-root` / `--e3sm-root` (or `$CIME_ROOT` / `$E3SM_ROOT`) bypass
the fetch entirely — useful when you already have a local checkout.

## Install

No pip dependencies. Drop the directory anywhere and run the script
directly, or `pip install -e .` to get the `query-machine-env` command
on your PATH.

```bash
git clone <this-repo> query_machine_env
./query_machine_env/query_machine_env --help
```

Requires Python 3.9+ and `git` (the latter only for the auto-clone
fallback; not needed if you pass `--cime-root`).

## Documentation

- **[docs/USAGE.md](docs/USAGE.md)** — full usage guide: every flag,
  every output format, mental model, sourcing patterns,
  cross-machine semantics, programmatic API.
- **[docs/EXAMPLES.md](docs/EXAMPLES.md)** — copy-paste recipes for
  common workflows (diffing compilers, comparing E3SM branches,
  generating env matrices, CI scripts, air-gapped setup).
- **[docs/CAVEATS.md](docs/CAVEATS.md)** — what isn't covered, why
  cross-machine output differs from strict, cache invalidation,
  `SRCROOT` side effects, CIME schema drift, network requirements.

## Layout

```
query_machine_env/
├── query_machine_env                  # executable entrypoint
├── pyproject.toml                     # optional pip install
├── README.md
├── docs/
│   ├── USAGE.md
│   ├── EXAMPLES.md
│   └── CAVEATS.md
├── e3sm_machine_env/
│   ├── __init__.py
│   ├── _version.py
│   ├── bootstrap.py                   # CIME clone + config XML download (+ cache)
│   ├── core.py                        # FakeCase, LenientEnvMachSpecific, resolve_machine_env
│   ├── emitter.py                     # sh/csh/json/report formatters
│   └── cli.py                         # argparse + orchestration
└── tests/
    ├── conftest.py                    # bootstraps CIME + XML once per session
    ├── test_bootstrap.py
    ├── test_core.py
    ├── test_emitter.py
    └── test_cli.py
```

Zero modifications to the CIME submodule or any E3SM source.

## Usage

```bash
# Default: sh output for chrysalis with chrysalis's default compiler.
# First run shallow-clones CIME + downloads config_machines.xml.
./query_machine_env --machine chrysalis

# Pick compiler + MPI lib, write to a file.
./query_machine_env --machine pm-cpu --compiler nvidia --mpilib mpich \
                    --output /tmp/pm-cpu-nvidia.env.sh

# DEBUG build.
./query_machine_env --machine chrysalis --compiler intel --case-debug TRUE

# Threaded (OpenMP) build.
./query_machine_env --machine pm-cpu --compiler gnu --threaded TRUE

# Structured output for diffing / scripting.
./query_machine_env --machine chrysalis --format json > env.json

# Human-readable explainer.
./query_machine_env --machine frontier --format report

# Use local E3SM checkout (skips both downloads).
./query_machine_env --machine chrysalis --e3sm-root ~/Code/climate/E3SM

# Use local CIME checkout + download config_machines.xml from a branch.
./query_machine_env --machine chrysalis \
                    --cime-root ~/Code/E3SM/cime \
                    --e3sm-branch some-feature-branch

# Pull from a specific E3SM branch / tag.
./query_machine_env --machine chrysalis --e3sm-branch v3.1.0

# Force a re-fetch of both CIME and config_machines.xml.
./query_machine_env --machine chrysalis --refresh-cache

# Override cache location.
./query_machine_env --machine chrysalis --cache-dir /scratch/me/e3sm_machine_env_cache

# Env-var equivalents (same precedence as flags).
CIME_ROOT=~/Code/E3SM/cime E3SM_ROOT=~/Code/E3SM ./query_machine_env --machine chrysalis
```

All flags:

```
--machine MACH               required: target machine
--compiler C                 default: machine's default compiler
--mpilib M                   default: machine's default MPI lib
--case-debug TRUE|FALSE      DEBUG case attribute (default: FALSE)
--threaded TRUE|FALSE        BUILD_THREADED / OpenMP (default: FALSE)
--gpu-type TYPE              GPU_TYPE (default: "none")
--comp-interface mct|moab|nuopc   coupler (default: mct)
--node-count N               NUM_NODES (default: 1)
--job JOBNAME                default: case.run
--env KEY=VAL                inject XML conditional attribute (repeatable)
--format sh|csh|json|report  default: sh
--output PATH                write to file instead of stdout
--allow-cross-machine        opt in when host is detected but != --machine
--cime-root PATH             local CIME checkout (overrides cache/clone)
--e3sm-root PATH             local E3SM checkout (overrides cache/download)
--cime-branch BRANCH         branch/tag of ESMCI/cime to clone (default: master)
--e3sm-branch BRANCH         branch/tag of E3SM-Project/E3SM to download (default: master)
--cache-dir PATH             override cache location
--refresh-cache              re-fetch even when cached copies exist
--version
```

## Bootstrap precedence

For each half (CIME, config XML) the resolver picks the first hit:

**CIME**

1. `--cime-root PATH`
2. `$CIME_ROOT`
3. Cached shallow clone at `<cache>/cime/`
4. Fresh `git clone --depth 1 --branch <cime-branch> https://github.com/ESMCI/cime.git <cache>/cime`

**`config_machines.xml`**

1. `--e3sm-root PATH` → `<root>/cime_config/machines/config_machines.xml`
2. `$E3SM_ROOT` → same lookup
3. Cached mirror at `<cache>/e3sm/cime_config/`
4. Fresh download of both `cime_config/config_files.xml` and
   `cime_config/machines/config_machines.xml` from the E3SM raw URL
   at `<e3sm-branch>` into `<cache>/e3sm/cime_config/`

Explicit `--cime-root` / `--e3sm-root` and the corresponding env vars
are never silently downgraded — an invalid explicit path raises rather
than falling back. This way an explicit choice is always honoured.

## Cross-machine behaviour

Three cases:

| Host probe | Machine match | Flag needed | Mode |
|---|---|---|---|
| host detected | request == host | no | strict (byte-identical to `case.setup`) |
| host detected | request ≠ host | `--allow-cross-machine` required | lenient (literal `$SHELL{}` / `$ENV{}`) |
| host not detected | any | no (auto) | lenient, with one-line stderr notice |

The cross-machine flag exists to make intent explicit when you *do*
have a CIME-supported host but are asking about another machine. When
no host can be probed at all (typical for developer laptops), the
auto-lenient mode kicks in without ceremony.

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

## Tests

```bash
cd query_machine_env

# Hermetic (no network): tests against local E3SM if available
CIME_ROOT=~/Code/E3SM/cime E3SM_ROOT=~/Code/E3SM python -m pytest

# Or just `python -m pytest` to use the cache (or fetch if cold)
```

The 42-test suite covers:

- `e3sm_machine_env.bootstrap` — precedence (override > env > cache > fresh fetch),
  error paths, partial-cache handling, mocked git-clone and download.
- `e3sm_machine_env.core` — FakeCase shim, lenient `EnvMachSpecific`, resolve
  function lifecycle (cleanup, no `os.environ` mutation).
- `e3sm_machine_env.emitter` — sh/csh translation, JSON schema.
- `e3sm_machine_env.cli` — exit codes, output contracts, JSON↔sh consistency, and
  a regression test that cross-machine output for chrysalis never
  bakes in host-resolved paths for `HDF5_ROOT`, `NETCDF_C_PATH`,
  `NETCDF_FORTRAN_PATH`, `PNETCDF_PATH`.

Tests skip cleanly when a machine isn't in the resolved
`config_machines.xml`, so the suite is portable across environments.

## Why this design

- **Byte-identical to `case.setup`** on host: drives the same
  `EnvMachSpecific` code path. Parity is testable via the
  byte-equivalence path (run on a clean machine like `linux-generic`).
- **Zero changes to CIME or E3SM**: the tool is a consumer, not a
  contributor. No submodule modifications, no patches.
- **Cross-machine safe**: lenient mode never executes shell
  substitutions or reads host env vars; resolution happens at shell
  source-time on the target machine.
- **Easy install**: no pip dependencies, single-command bootstrap
  (`git clone <repo> && ./query_machine_env --machine ...`).
- **Multiple output formats**: sourceable sh/csh, structured JSON for
  diffing or scripting, human report for debugging.

## License

BSD-3-Clause.
