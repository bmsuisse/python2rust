"""python2rust: a typed-Python to Rust transpiler built to be driven by AI agents.

Importing this package is deliberately cheap. The translator core (`python2rust.core`)
and the optional MCP SDK are imported lazily by the commands that need them.
"""

__version__ = "0.1.0.dev0"
__all__ = ["__version__"]
