"""
Location: pact-plugin/telegram/deps.py
Summary: Dependency checker and installer for the pact-telegram MCP server.
Used by: __main__.py (pre-flight check), telegram-setup command (installation).

Checks whether required Python packages (mcp, httpx) are importable and
optionally installs them from the bundled requirements.txt. The Stop hook
(notify.py) intentionally has zero external dependencies and is NOT checked
here -- it uses only stdlib urllib.request.

Design decisions:
- check_dependencies() is a pure check with no side effects
- install_dependencies() uses pip subprocess to install from requirements.txt
- Installation targets the user site-packages (--user) to avoid permission issues
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path

# Mirror of the canonical interpreter-resolution block in
# pact-plugin/tests/helpers.py; correct it there first.
# The interpreter that launched this process, made absolute ONCE. Captured at
# import: a call-time resolution
# would resolve a relative sys.executable (relative PATH entry) against
# whatever directory a chdir'ing caller left behind. An already-absolute
# spelling passes through BYTE-IDENTICALLY; a relative one resolves its
# DIRECTORY physically with os.path.realpath and keeps the basename, so the
# interpreter NAME is preserved. Physical resolution is required, not
# cosmetic: the kernel follows a symlink before `..`, so a lexical abspath
# would name a file that does not exist when `..` crosses one. The environment
# is not always preserved: a directory-symlink PATH entry resolves physically
# into the venv, so the child may enter the venv environment even though the
# parent did not.
#
# A broken sys.executable does NOT raise here: check_dependencies() must stay
# usable in an embedded host. The refusal is LAZY, at the install site.
# A bare name (`os.path.dirname` empty) is refused too: it would name
# `<cwd>/<name>`, and a value containing NUL is refused whatever its
# spelling: an ABSOLUTE NUL passes os.path.isabs and would be stored, then
# raise at launch. A relative spelling that passes the component check but
# resolves to a path that does not exist (for example whose directory was
# removed) leaves the capture None, refused at the install site, and a
# genuine OSError from the resolution itself is caught the same way; a NUL
# never reaches either because the component check refuses it first.
try:
    _resolved_python: str | None = (
        None
        if (not isinstance(sys.executable, str) or not sys.executable
            or not os.path.dirname(sys.executable)
            or "\x00" in sys.executable)
        else (
            sys.executable
            if os.path.isabs(sys.executable)
            else os.path.join(
                os.path.realpath(os.path.dirname(sys.executable)),
                os.path.basename(sys.executable),
            )
        )
    )
    if (_resolved_python is not None
            and not os.path.isabs(sys.executable)
            and not os.path.exists(_resolved_python)):
        _resolved_python = None
    _ABSOLUTE_PYTHON = _resolved_python
except (OSError, ValueError, TypeError):
    _ABSOLUTE_PYTHON = None

# Required packages for the MCP server (not the Stop hook)
REQUIRED_PACKAGES = [
    ("mcp", "mcp"),      # MCP SDK (FastMCP)
    ("httpx", "httpx"),   # Async HTTP client for Telegram API
]

# Path to requirements.txt relative to this file
REQUIREMENTS_FILE = Path(__file__).parent / "requirements.txt"


def check_dependencies() -> list[str]:
    """
    Check if required packages are importable.

    Returns:
        List of missing package names (pip install names). Empty list if
        all dependencies are satisfied.
    """
    missing = []
    for import_name, pip_name in REQUIRED_PACKAGES:
        try:
            importlib.import_module(import_name)
        except ImportError:
            missing.append(pip_name)
    return missing


def install_dependencies(quiet: bool = False) -> tuple[bool, str]:
    """
    Install required dependencies from requirements.txt.

    Uses pip to install packages into the user's site-packages directory.
    Falls back to installing individual packages if requirements.txt is
    not found.

    Args:
        quiet: If True, suppress pip output (useful for automated setup).

    Returns:
        Tuple of (success: bool, message: str). The message contains
        pip output on failure or a success confirmation.
    """
    # Outside constraints-ci.txt by design: a consumer-side runtime install
    # (run by the telegram-setup command on the user's machine). CI never
    # executes it, and its tests mock subprocess.run, so the CI pins neither
    # apply here nor certify what it installs.
    # Prefer requirements.txt for pinned versions
    if REQUIREMENTS_FILE.exists():
        install_source = ["-r", str(REQUIREMENTS_FILE)]
    else:
        # Fallback: install packages directly (no version pins)
        missing = check_dependencies()
        if not missing:
            return True, "All dependencies already installed."
        install_source = missing

    # Lazy refusal: importing this module (and checking dependencies) stays
    # possible in an embedded host with no absolute interpreter. When there is
    # no requirements file and the dependency check finds nothing missing, the
    # fallback above has already returned "already installed"; only an install
    # that would actually launch pip refuses, before the subprocess.
    if _ABSOLUTE_PYTHON is None:
        return False, (
            "cannot install telegram dependencies: sys.executable is "
            f"{sys.executable!r}, which has no absolute form")

    # Built after the refusal so every element is structurally non-None.
    pip_args = [
        _ABSOLUTE_PYTHON, "-m", "pip", "install",
        "--user",
    ]

    if quiet:
        pip_args.append("--quiet")

    pip_args.extend(install_source)

    try:
        result = subprocess.run(
            pip_args,
            capture_output=True,
            text=True,
            timeout=120,
        )

        if result.returncode == 0:
            # Verify installation actually worked
            still_missing = check_dependencies()
            if still_missing:
                return False, (
                    f"pip succeeded but packages still not importable: "
                    f"{', '.join(still_missing)}. "
                    f"You may need to restart your Python environment."
                )
            return True, "Dependencies installed successfully."

        error_output = result.stderr.strip() or result.stdout.strip()
        return False, f"pip install failed:\n{error_output}"

    except subprocess.TimeoutExpired:
        return False, "pip install timed out after 120 seconds."
    except FileNotFoundError:
        return False, (
            "pip not found. Ensure Python and pip are installed and on PATH."
        )
    except Exception as e:
        return False, f"Unexpected error during installation: {e}"


def get_dependency_status() -> dict[str, bool]:
    """
    Get detailed status of each required dependency.

    Returns:
        Dict mapping package import name to whether it's importable.
        Example: {"mcp": True, "httpx": True}
    """
    status = {}
    for import_name, _ in REQUIRED_PACKAGES:
        try:
            importlib.import_module(import_name)
            status[import_name] = True
        except ImportError:
            status[import_name] = False
    return status


def get_optional_dependency_status() -> dict[str, bool]:
    """
    Get status of optional dependencies (for enhanced features).

    Currently checks:
    - openai: Required for voice note transcription via Whisper API

    Returns:
        Dict mapping feature name to whether its dependency is available.
    """
    optional = {}

    # Voice transcription requires the openai package OR direct HTTP (we use httpx)
    # Since we use httpx directly for Whisper API, this just checks if an
    # OpenAI API key is configured (not a package dependency)
    try:
        from telegram.config import load_config
        config = load_config()
        optional["voice_transcription"] = bool(config.get("openai_api_key"))
    except Exception:
        optional["voice_transcription"] = False

    return optional
