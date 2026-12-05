"""Exit codes and the two error types the CLI maps onto them."""

EXIT_OK = 0  # success: nothing left to do
EXIT_FINDINGS = 1  # translated, but TODOs / error diagnostics remain, or it could not be verified
EXIT_USAGE = 2  # bad arguments, missing paths, invalid config, unknown TODO id
EXIT_INTERNAL = 3  # python2rust itself failed (a bug, a missing core or optional dependency)
EXIT_COMPILE = 4  # the Rust does not verify: compile errors, failing clippy/test rung, rejected fix

SCHEMA_VERSION = 1


class UsageError(Exception):
    """The caller asked for something invalid (exit 2)."""


class InternalError(Exception):
    """python2rust cannot do what was asked because of its own environment or a bug (exit 3).

    `kind` is the error document's `error.kind`: internal | missing_dependency | missing_core.
    """

    def __init__(self, message: str, kind: str = "internal"):
        super().__init__(message)
        self.kind = kind


class RustSideError(Exception):
    """The Rust side could not produce what was asked of it (e.g. its OpenAPI hook failed): exit 4."""
