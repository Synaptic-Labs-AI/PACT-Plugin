#!/usr/bin/env python3
"""Run the acceptance-stall gate as a PreToolUse hook.

Location: pact-plugin/hooks/acceptance_stall_launcher.py
Used by: hooks.json as the PreToolUse entry whose matcher names the counted
and wrapper tools. It imports acceptance_stall_gate.py and calls its main(),
so Python reuses that module's cached bytecode; a script run directly is
compiled again on every call, and this hook runs on every call it matches.
"""

import os
import sys

if __name__ == "__main__":
    # Importing a module of the shared package runs the package's own
    # imports first, which load modules the gate never uses. A bare package
    # object in their place skips them. Only here, in the hook's own process:
    # a process that imports the gate keeps the real package.
    if "shared" not in sys.modules:
        import types

        _package = types.ModuleType("shared")
        _package.__path__ = [
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "shared")
        ]
        sys.modules["shared"] = _package
    import acceptance_stall_gate

    sys.exit(acceptance_stall_gate.main())
