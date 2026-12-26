"""
Location: pact-plugin/hooks/shared/paths.py
Summary: Single source of truth for PACT's state roots.
         get_claude_config_dir() resolves $CLAUDE_CONFIG_DIR (fail-loud,
         monkeypatch-safe, single-path), falling back to ~/.claude; every PACT
         hook that reads/writes state under the config dir derives its base
         from it. get_backlog_dir() and get_auto_mode_dir() are the two
         deliberate exceptions — both are home-pinned so state does not
         fragment per backend.
Used by: shared/{constants,session_registry,failure_log,merge_guard_common,
         task_utils,pact_context,...}.py, the hook entrypoints
         (dispatch_gate, session_init, session_end, ...), and
         scripts/auto_mode.py (get_auto_mode_dir).
"""

from __future__ import annotations

import os
from pathlib import Path


def get_claude_config_dir(env=None, home=None) -> Path:
    """Resolve the Claude Code config/state root.

    Pure resolver of (env, home) with both defaulting to the live process
    globals, so L2/resolution-consumer tests drive it via monkeypatch.setenv +
    Path.home redirect (NO DI — injecting there is a vacuous green), while L1
    resolver-unit tests MAY pass env=/home= to assert the contract directly.

    Precedence (fail-loud — NEVER a silent wrong-root fallback):
      1. $CLAUDE_CONFIG_DIR, honored EVEN IF the dir does not yet exist (the
         platform creates it; only CONSUMERS fail-open on a missing dir).
         set-but-empty / whitespace == UNSET.
           "~"      -> home
           "~/x"    -> home / "x"     (exact-prefix slice; monkeypatch-safe)
           "/abs"   -> Path("/abs")
           "rel"    -> Path("rel")    (honored as-is; surfaced via observability)
      2. fallback (unset): home / ".claude"

    Returns an UNRESOLVED path — the single .resolve() stays at the call sites
    that perform containment checks. NO expanduser/lstrip/removeprefix.
    """
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    raw = (env.get("CLAUDE_CONFIG_DIR") or "").strip()
    if not raw:
        return home / ".claude"
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return home / raw[2:]          # exact 2-char prefix — NOT lstrip, NOT removeprefix
    return Path(raw)


def get_backlog_dir(home=None) -> Path:
    """Resolve the cross-session backlog store root.

    Home-pinned, and deliberately NOT routed through get_claude_config_dir():
    the user switches LLM backends by switching CLAUDE_CONFIG_DIR across six
    directories (.claude, -zai, -deepseek, -kimi, -qwen, -local), and a
    config-dir-scoped backlog would fragment six ways — one per backend — when
    the whole point is one backlog per project. Mirrors get_memory_dir() in
    skills/pact-memory/scripts/config.py, which is home-pinned for the same
    reason. Do NOT "fix" this to use get_claude_config_dir().

    Param-style home matches get_claude_config_dir: monkeypatch-safe for
    tests, and the form the config-dir AST guard does not flag.
    """
    home = Path.home() if home is None else home
    return home / ".claude" / "pact-backlog"


def get_auto_mode_dir(home=None) -> Path:
    """Resolve the home-pinned root for PACT auto-mode state.

    Home-pinned, not routed through get_claude_config_dir(): switching the
    config dir across backends must not fragment repository run state, which
    is keyed by host/owner/repo inside this root (mirrors get_backlog_dir).
    Param-style home keeps the resolver monkeypatch-safe under tests.
    """
    home = Path.home() if home is None else home
    return home / ".claude" / "pact-auto-mode"
