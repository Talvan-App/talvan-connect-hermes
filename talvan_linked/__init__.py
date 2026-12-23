"""Talvan linked-seat runtime for Hermes.

The version lives here so the code, the manifest and the repo tag cannot drift: a test reads
``plugin.yaml`` and fails if it names a different version.
"""

__all__ = ["config", "protocol", "prompt", "hermes_turn", "supervisor", "secrets", "boot",
           "cli", "tool", "release", "thinking", "update", "__version__"]
__version__ = "0.10.0"
