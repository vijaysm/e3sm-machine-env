"""query_machine_env: standalone introspection tool for E3SM/CIME machine envs.

Imports CIME at runtime via :func:`e3sm_machine_env.cime_loader.bootstrap_cime`. No
modifications to the CIME source tree are required.
"""

from e3sm_machine_env._version import __version__

__all__ = ["__version__"]
