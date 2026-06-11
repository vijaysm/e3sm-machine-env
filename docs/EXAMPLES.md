# Examples

Copy-paste recipes for common workflows. For the conceptual model
and full flag reference see [USAGE.md](USAGE.md). For limitations
see [CAVEATS.md](CAVEATS.md).

All examples assume the tool is on your `PATH` as `query_machine_env`
(install with `pip install -e .` from the repo root, or invoke the
script directly via `~/Code/climate/query_machine_env/query_machine_env`).

## Contents

1. [Just give me the env for one machine](#just-give-me-the-env-for-one-machine)
2. [Save the env to a file you can source](#save-the-env-to-a-file-you-can-source)
3. [Find out what's different between two compilers](#find-out-whats-different-between-two-compilers)
4. [Diff the env across E3SM branches](#diff-the-env-across-e3sm-branches)
5. [Audit a specific module's provenance](#audit-a-specific-modules-provenance)
6. [Build a custom env recipe for a debug + threaded build](#build-a-custom-env-recipe-for-a-debug--threaded-build)
7. [Inspect a GPU machine](#inspect-a-gpu-machine)
8. [Generate envs for a whole machine matrix](#generate-envs-for-a-whole-machine-matrix)
9. [Use in a CI script with strict error handling](#use-in-a-ci-script-with-strict-error-handling)
10. [Drive the API from your own Python script](#drive-the-api-from-your-own-python-script)
11. [Compare a CIME upgrade impact across machines](#compare-a-cime-upgrade-impact-across-machines)
12. [Set up an offline cache for an air-gapped machine](#set-up-an-offline-cache-for-an-air-gapped-machine)

## Just give me the env for one machine

```bash
query_machine_env --machine chrysalis
```

Prints sh-formatted env to stdout. First run fetches CIME and E3SM
config (~30s); subsequent runs use the cache (~1s).

## Save the env to a file you can source

```bash
query_machine_env --machine chrysalis --compiler intel --output ~/env/chrysalis-intel.sh

# On chrysalis:
source ~/env/chrysalis-intel.sh
module list   # should match what case.setup would have loaded
```

For csh:

```bash
query_machine_env --machine chrysalis --format csh --output ~/env/chrysalis.csh
```

## Find out what's different between two compilers

```bash
query_machine_env --machine pm-cpu --compiler gnu    --format json > /tmp/pm-cpu-gnu.json
query_machine_env --machine pm-cpu --compiler nvidia --format json > /tmp/pm-cpu-nvidia.json

# Field-order-stable diff
diff <(jq -S . /tmp/pm-cpu-gnu.json) <(jq -S . /tmp/pm-cpu-nvidia.json)

# Just modules
diff <(jq -S '.modules' /tmp/pm-cpu-gnu.json) \
     <(jq -S '.modules' /tmp/pm-cpu-nvidia.json)

# Just env vars
diff <(jq -S '.env_vars' /tmp/pm-cpu-gnu.json) \
     <(jq -S '.env_vars' /tmp/pm-cpu-nvidia.json)
```

## Diff the env across E3SM branches

```bash
# Per-branch cache directories prevent cross-contamination
mkdir -p ~/.cache/e3sm_machine_env-v3.0 ~/.cache/e3sm_machine_env-master

query_machine_env --machine chrysalis --e3sm-branch v3.0 \
                  --cache-dir ~/.cache/e3sm_machine_env-v3.0 \
                  --format json > /tmp/v3.0.json

query_machine_env --machine chrysalis --e3sm-branch master \
                  --cache-dir ~/.cache/e3sm_machine_env-master \
                  --format json > /tmp/master.json

diff <(jq -S . /tmp/v3.0.json) <(jq -S . /tmp/master.json)
```

## Audit a specific module's provenance

Use the report format — it shows source order and annotates
deferred substitutions:

```bash
query_machine_env --machine chrysalis --compiler intel --format report
```

Pipe through grep / less to find a specific module:

```bash
query_machine_env --machine chrysalis --compiler intel --format report \
    | grep -A2 -B2 "intel/"
```

For machine-readable provenance:

```bash
query_machine_env --machine chrysalis --compiler intel --format json \
    | jq '.modules | map(select(.argument | contains("intel/")))'
```

## Build a custom env recipe for a debug + threaded build

```bash
query_machine_env --machine pm-cpu \
                  --compiler gnu \
                  --mpilib mpich \
                  --case-debug TRUE \
                  --threaded TRUE \
                  --output ~/env/pm-cpu-gnu-debug-omp.sh
```

The output reflects every `<modules DEBUG="TRUE">`, `<modules
threaded="TRUE">`, and conditional `<env>` block in chrysalis's XML.

## Inspect a GPU machine

```bash
query_machine_env --machine pm-gpu \
                  --compiler gnugpu \
                  --gpu-type nvidia-a100 \
                  --format report
```

`--gpu-type` is exposed to XML conditionals as `GPU_TYPE`, allowing
gated GPU-specific modules to be selected correctly.

## Generate envs for a whole machine matrix

```bash
mkdir -p ~/envs
for mach in chrysalis pm-cpu pm-gpu frontier; do
  for compiler in gnu intel nvidia; do
    out=~/envs/${mach}-${compiler}.sh
    if query_machine_env --machine "$mach" --compiler "$compiler" \
                         --output "$out" 2>/dev/null; then
      echo "ok: $out"
    fi
    # Skip combinations the machine doesn't support (exit 3)
  done
done
```

The script tolerates combinations a machine doesn't support
(exit code 3 = bad compiler/mpilib). Use `2>&1` to capture stderr if
you want diagnostics.

## Use in a CI script with strict error handling

```bash
#!/usr/bin/env bash
set -euo pipefail

MACHINE="${1:-chrysalis}"

if ! out=$(query_machine_env --machine "$MACHINE" --format json 2>&1); then
  rc=$?
  case $rc in
    2) echo "::error::unknown machine: $MACHINE"; exit 2 ;;
    3) echo "::error::bad compiler/mpilib for $MACHINE"; exit 3 ;;
    6) echo "::error::bootstrap failure (CIME / config XML)"; exit 6 ;;
    *) echo "::error::query_machine_env failed (rc=$rc): $out"; exit 1 ;;
  esac
fi

echo "$out" | jq -e '.modules | length > 0' >/dev/null \
  || { echo "::error::no modules resolved"; exit 1; }

echo "$out" > "${MACHINE}-env.json"
```

## Drive the API from your own Python script

```python
#!/usr/bin/env python3
"""Compute the diff in env vars between strict and lenient mode for chrysalis."""

import sys
sys.path.insert(0, "/Users/me/Code/climate/query_machine_env")

from e3sm_machine_env.bootstrap import bootstrap_cime, bootstrap_config_machines
from e3sm_machine_env.core import resolve_machine_env
import os

cime = bootstrap_cime(None)
xml = bootstrap_config_machines(None)
os.environ["SRCROOT"] = str(xml.srcroot)

from CIME.XML.machines import Machines
mach = Machines(infile=str(xml.path), machine="chrysalis")

strict = resolve_machine_env(mach, compiler="intel", mpilib="openmpi",
                              debug=False, allow_unresolved=False)
lenient = resolve_machine_env(mach, compiler="intel", mpilib="openmpi",
                               debug=False, allow_unresolved=True)

try:
    strict_envs = dict(strict.env_vars or [])
    lenient_envs = dict(lenient.env_vars or [])
    for name in sorted(set(strict_envs) | set(lenient_envs)):
        s = strict_envs.get(name, "<missing>")
        l = lenient_envs.get(name, "<missing>")
        if s != l:
            print(f"{name}:\n  strict : {s}\n  lenient: {l}")
finally:
    strict.cleanup()
    lenient.cleanup()
```

The strict call may fail outright on a laptop (e.g. on chrysalis it
will try to execute `$SHELL{which pnetcdf_version}` and crash) —
that's the whole point of lenient mode.

## Compare a CIME upgrade impact across machines

```bash
machines=(chrysalis pm-cpu frontier)

# Snapshot with current pinned CIME
for m in "${machines[@]}"; do
  query_machine_env --machine "$m" --compiler $(default-compiler) \
                    --cime-branch cime6.0.0 \
                    --cache-dir ~/.cache/e3sm_machine_env-cime600 \
                    --format json > "/tmp/cime600-${m}.json"
done

# Snapshot with newer CIME
for m in "${machines[@]}"; do
  query_machine_env --machine "$m" --compiler $(default-compiler) \
                    --cime-branch master \
                    --cache-dir ~/.cache/e3sm_machine_env-master \
                    --format json > "/tmp/master-${m}.json"
done

# Diff each
for m in "${machines[@]}"; do
  echo "=== $m ==="
  diff <(jq -S . "/tmp/cime600-${m}.json") <(jq -S . "/tmp/master-${m}.json") \
       | head -20
done
```

## Set up an offline cache for an air-gapped machine

On an internet-connected host:

```bash
# Cold-start to populate the cache
query_machine_env --machine chrysalis --cache-dir ./e3sm_machine_env_cache_to_ship

# Tarball it
tar czf e3sm_machine_env_cache.tar.gz e3sm_machine_env_cache_to_ship/
```

Move `e3sm_machine_env_cache.tar.gz` to the air-gapped machine, then:

```bash
tar xzf e3sm_machine_env_cache.tar.gz -C /scratch/me/
query_machine_env --machine chrysalis --cache-dir /scratch/me/e3sm_machine_env_cache_to_ship
```

The tool only checks the network when the cache is incomplete. A
warm cache is purely filesystem-backed.

Equivalent using env vars:

```bash
export CIME_ROOT=/scratch/me/e3sm_machine_env_cache_to_ship/cime
export E3SM_ROOT=/scratch/me/e3sm_machine_env_cache_to_ship/e3sm
query_machine_env --machine chrysalis
```
