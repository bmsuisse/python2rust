"""Exit codes and the two error types the CLI maps onto them."""

EXIT_OK = 0  # success: nothing left to do
EXIT_FINDINGS = 1  # ran fine, but the output has TODOs, error diagnostics or compile errors
EXIT_USAGE = 2  # bad arguments, missing paths, invalid config
EXIT_INTERNAL = 3  # python2rust itself failed (a bug, or a missing optional dependency)

SCHEMA_VERSION = 1


class UsageError(Exception):
    """The caller asked for something invalid (exit 2)."""


class InternalError(Exception):
    """python2rust cannot do what was asked because of its own environment or a bug (exit 3)."""
