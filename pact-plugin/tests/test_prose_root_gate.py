"""Regression gate: LLM-facing prose must not hardcode the Claude config root.

Agents follow prose literally, not the Python resolver, so a `~/.claude/...`
literal in an instruction surface makes a non-default-root install read, write,
and in one case execute against the WRONG install's state tree.

Three arms, two prose assertions, one allowlist, and a control per direction.
Implemented in pathlib rather than shell grep as a PORTABILITY requirement:
ARM 1's lookahead is PCRE and BSD `/usr/bin/grep` rejects `-P`. Where `grep -P`
appears to work, an interactive shell function may be rewriting `grep` to
`ugrep` — that function does not exist in CI.
"""

import re
import subprocess
from pathlib import Path

import pytest

from fixtures.tracked_files import LLM_LOADED_DIRECTORY_NAMES, census_directory
from fixtures.tracked_files import tracked_files as _tracked_files

# claude_md_ambient (module-wide): the prose-root refusal is this module's
# subject and is orthogonal to the CLAUDE.md resolution redirect; marked so
# the redirect is explicitly not applied here. See tests/conftest.py.
pytestmark = pytest.mark.claude_md_ambient

PLUGIN_ROOT = Path(__file__).parent.parent

# The census population: the six LLM-loaded directories, named once in the
# tracked-file fixture. NOT the nine dirs the model gate walks, and no
# top-level iterdir pass: that scope yields hundreds of out-of-population
# hits across tests, hooks, README and other non-instruction files.
CENSUS_DIRS = LLM_LOADED_DIRECTORY_NAMES

# The six instruction directories as this gate holds them: a literal, not the
# shared census. Comparing the scan with the census itself holds whatever the
# census says.
SIX_LOADED_DIRECTORIES = (
    "agents", "commands", "protocols", "reference", "skills", "templates",
)

# Suffix ALLOWLIST, and it is load-bearing rather than defence-in-depth: it is
# the only mechanism that excludes `__pycache__/*.pyc`. No (path, literal,
# count) triple can key a pycache path — the count is a property of the
# reader's installed interpreters and moved 0 -> 13 -> 0 -> 13 -> 17 during
# development while nobody edited anything. Filter by suffix, never by
# directory name; suffix fails closed.
# Measured by reviewer-impl: 17 of 17 .pyc raise UnicodeDecodeError under a
# strict utf-8 read, and an errors="replace" read recovers 2 banned literals
# from them. So WITHOUT this filter ARM 1 HARD-REDS on allowlist-absent keys;
# it does not merely drift. `.sh` was added after measuring that exactly one
# .sh file sits in the population and carries zero hits - it was invisible to
# all three arms, which is a fail-OPEN on detection.
SCANNED_SUFFIXES = (".py", ".md", ".json", ".txt", ".yml", ".yaml",
                    ".toml", ".sh")

# This file necessarily contains the banned literals in its own allowlist.
SELF_EXCLUDED_FILES = frozenset({"tests/test_prose_root_gate.py"})

# ⚠️ THE `(?=/)` LOOKAHEAD IS LOAD-BEARING — DO NOT "FIX" IT.
# It is the only reason this arm stays quiet on the migration's OWN output.
# The prescribed shell form is `"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/..."`,
# where `$HOME/.claude` is followed by `}` and not `/`. Broadening to
# `(?=[/}])`, or dropping the lookahead, REDS ON CORRECTLY MIGRATED CODE — but
# NOT on the same text, and the distinction is the point:
#   BROADENING to `(?=[/}])` reds the SHELL form `"${CLAUDE_CONFIG_DIR:-$HOME/
#     .claude}/..."`, because `$HOME/.claude` there is followed by `}`. It
#     leaves the `{config_dir}` definition sentence QUIET.
#   DROPPING the lookahead reds BOTH the shell form AND every file carrying the
#     definition sentence, which writes a trailing backticked `~/.claude`.
# Spec site 1, the CRITICAL registration site, migrates to the shell form, so
# BOTH edits break it. Measured. See the control
# `test_arm1_stays_quiet_on_the_migrations_own_output` below.
ARM1 = re.compile(r"(?:~|\$HOME|\$\{HOME\})/\.claude(?=/)")

# Same firing behaviour as ARM1, extended to capture the path tail so an
# allowlist entry keys on WHICH literal is allowed. Without the tail, every
# entry would key on the bare root prefix and a file could swap an allowed
# `~/.claude/pact-memory/memory.db` for a forbidden `~/.claude/tasks/` while
# holding its count. Occurrence granularity, not line granularity.
ARM1_KEY = re.compile(r"(?:~|\$HOME|\$\{HOME\})/\.claude/[^\s`\"'),*]*")

# ARM 1 stops at `.claude/` and is therefore blind to a BARE config root with
# no path after it - `cd ~/.claude`, `CONFIG=~/.claude`. ARM 3 closes that.
# The exclusion set is the whole design and each character earns its place:
#   /  ARM 1's job, and firing here too would double-count
#   `  the `{config_dir}` definition sentence writes a trailing backticked
#      `~/.claude`; without this, every carrier of that sentence needs a triple
#   }  the migrated shell form ends `$HOME/.claude}` - WITHOUT THIS, ARM 3 REDS
#      ON CORRECTLY MIGRATED CODE, the same trap as ARM 1's lookahead
#   \w and -  `.claude-zai`, `.claudex` are OTHER installs, not this root
# Measured on the migrated tree: 0 occurrences, so this costs no allowlist
# entries. It can acquire them if someone writes a bare root deliberately.
ARM3 = re.compile(r"(?:~|\$HOME|\$\{HOME\})/\.claude(?![/`\w}-])")

# Targeted pin on known sites — NOT a class gate. Misses single-quoted
# '.claude', Path.home().joinpath(".claude"), os.path.expanduser("~/.claude"),
# and Path("~/.claude").expanduser(). Do not read it as covering the class.
ARM2 = re.compile(r"Path\.home\(\)\s*/\s*\"\.claude\"")

_DB_PIN = (
    "pact-memory DB, default-root-pinned by design at "
    "skills/pact-memory/scripts/config.py:217 (#1410)"
)
_DB_PIN_MIRRORED = (
    _DB_PIN + " — MIRRORED PAIR: this is the one allowlist entry with a SECOND "
    "mechanical detector. scripts/verify-protocol-extracts.sh reds if a future "
    "editor migrates one half without the other, so the count is not the sole "
    "guard here."
)
_TELEGRAM = (
    "a default-root-pinned code counterpart exists at telegram/config.py:35 "
    "(CONFIG_DIR = Path.home() / '.claude' / 'pact-telegram'). Migrating these "
    "would write the .env where the server never reads it."
)

# Premise pin for _TELEGRAM, which licenses 8 of the 15 allowlisted
# occurrences - the majority - and is the only justification here without one.
# _DB_PIN's premise is pinned by ARM2_ALLOWLIST; _DB_PIN_MIRRORED names a second
# detector; this had neither, so a "migrate telegram too" pass would silently
# invalidate both entries while this file stayed green.
#
# THIS READS telegram/config.py, WHICH CENSUS_DIRS DELIBERATELY EXCLUDES, AND
# THAT IS CORRECT. CENSUS_DIRS is the population of the VIOLATION SCAN. A
# premise pin is a different operation on a different file, and it reads outside
# that population BECAUSE THAT IS WHY THE ENTRY NEEDS A PIN AT ALL - the premise
# lives where the scan does not look. Do not "tidy" this into CENSUS_DIRS.
_TELEGRAM_PREMISE = ("telegram/config.py", 'Path.home() / ".claude" / "pact-telegram"')

# Justification for the one reference/ literal: the sentence documents the
# default that _DB_PIN names.
_CONFIG_DOC_PIN = (
    _DB_PIN
    + "; reference/config.md documents that default, so migrating the prose "
    "would describe a default that does not exist"
)

# Premise pin for _CONFIG_DOC_PIN. ARM2 matches only the
# `Path.home() / ".claude"` prefix and is blind to the `pact-memory` tail, so
# a rename to `pact-memory-v2` would leave every entry licensed while the
# allowlisted prose described a directory that no longer exists. This reads
# the whole expression.
_CONFIG_DOC_PREMISE = (
    "skills/pact-memory/scripts/config.py",
    'return Path.home() / ".claude" / "pact-memory"',
)

# (path, literal, count, justification). The count closes the hole in BOTH
# directions: a new site pushes it above declared, a removed site drops it
# below, so a stale entry reds instead of outliving its reason.
ARM1_ALLOWLIST = [
    ("commands/telegram-setup.md", "~/.claude/pact-telegram", 2, _TELEGRAM),
    ("commands/telegram-setup.md", "~/.claude/pact-telegram/.env", 6, _TELEGRAM),
    ("protocols/pact-protocols.md", "~/.claude/pact-memory/memory.db", 1, _DB_PIN_MIRRORED),
    ("protocols/pact-state-recovery.md", "~/.claude/pact-memory/memory.db", 1, _DB_PIN_MIRRORED),
    ("reference/config.md", "~/.claude/pact-memory", 1, _CONFIG_DOC_PIN),
    ("skills/pact-memory/SKILL.md", "~/.claude/pact-memory/memory.db", 2, _DB_PIN),
    ("skills/pact-memory/scripts/cli.py", "~/.claude/pact-memory/...", 1,
     "illustrative, no consumer — a stderr-scrubbing comment. NOT 'pact-memory, "
     "by design': that reason is false here and would license the next bare "
     "pact-memory tail that DOES have a consumer."),
    ("skills/pact-memory/scripts/config.py", "~/.claude/pact-memory", 1, _DB_PIN),
    ("skills/pact-memory/scripts/database.py", "~/.claude/pact-memory/memory.db", 1, _DB_PIN),
]

ARM2_ALLOWLIST = [
    ("skills/pact-memory/scripts/config.py", 217, _DB_PIN),
]


def _tracked_census_files(subdir):
    directory = census_directory(PLUGIN_ROOT, subdir)
    relative = directory.relative_to(PLUGIN_ROOT.parent).as_posix()
    return sorted(_tracked_files(PLUGIN_ROOT.parent, relative))


def _scanned_files():
    for subdir in CENSUS_DIRS:
        for path in _tracked_census_files(subdir):
            if not path.is_file() or path.suffix not in SCANNED_SUFFIXES:
                continue
            rel = path.relative_to(PLUGIN_ROOT).as_posix()
            if rel in SELF_EXCLUDED_FILES:
                continue
            yield rel, path.read_text(encoding="utf-8", errors="replace")


def _allowlist_delta(found, declared):
    """Both directions of the allowlist comparison, in one place.

    Lifted out of the live check so the tail-discrimination arm below exercises
    THE SHIPPED COMPARISON rather than a copy of it - a reimplementation could
    drift from this while the suite stayed green.
    """
    stale = {k: (found.get(k, 0), n) for k, n in declared.items() if found.get(k, 0) < n}
    over = {k: (found[k], declared.get(k, 0)) for k in found if found[k] > declared.get(k, 0)}
    return stale, over


def _arm1_counts():
    found = {}
    for rel, text in _scanned_files():
        for match in ARM1_KEY.finditer(text):
            found[(rel, match.group(0))] = found.get((rel, match.group(0)), 0) + 1
    return found


# --------------------------------------------------------------------------
# ARM 1 — the census population


def test_arm1_allowlist_is_exact_in_both_directions():
    """Over AND under in ONE test, deliberately.

    Splitting the two directions across two tests means deleting one silently
    opens that direction. ARM 2 does both in a single test and is structurally
    stronger for it; this now matches.
    """
    declared = {(p, lit): n for p, lit, n, _ in ARM1_ALLOWLIST}
    stale, over = _allowlist_delta(_arm1_counts(), declared)
    assert not stale, (
        "Allowlist entries declare more occurrences than exist. The site was "
        f"fixed or moved; delete the entry rather than leave the hole: {stale}"
    )
    assert not over, (
        "LLM-facing prose hardcodes the Claude config root. Agents follow prose "
        "literally, so each of these misdirects a non-default-root install. "
        f"Migrate to `{{config_dir}}` (narrative) or "
        '`"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/..."` (shell), or add an '
        f"allowlist entry WITH a justification. found>declared: {over}"
    )


# The file and substitution used by the tail-discrimination arm. Chosen because
# it is the entry whose justification names this exact hazard.
_SWAP_FILE = "skills/pact-memory/SKILL.md"
_SWAP_FROM = "~/.claude/pact-memory/memory.db"
_SWAP_TO = "~/.claude/tasks/"
# The counterfactual key: ARM1_KEY with the tail capture removed.
_ROOT_ONLY_KEY = re.compile(r"(?:~|\$HOME|\$\{HOME\})/\.claude/")


def _counts_for(text, key_re):
    found = {}
    for match in key_re.finditer(text):
        k = (_SWAP_FILE, match.group(0))
        found[k] = found.get(k, 0) + 1
    return found


def test_arm1_key_discriminates_the_tail_not_only_the_count():
    """ARM1_KEY captures the path tail. This proves the tail does the work.

    A same-count tail swap - one allowed `memory.db` occurrence becoming a
    forbidden `tasks/` one, total held at 2 - must be DETECTED. But detection
    alone would not show the TAIL caught it, since any count change would also
    red. So the same input is run through a tail-LESS key, and must go SILENT.
    That second arm is the proof: remove the tail capture and this exact
    substitution slips through.

    Derived in memory from the real file via the SHIPPED regex - nothing is
    written to disk, so pytest's assertion-rewrite cache (which validates on
    mtime-seconds and size, and is NOT defeated by -p no:cacheprovider or
    PYTHONDONTWRITEBYTECODE=1) cannot serve stale bytecode here.
    """
    text = (PLUGIN_ROOT / _SWAP_FILE).read_text(encoding="utf-8")
    swapped = text.replace(_SWAP_FROM, _SWAP_TO, 1)
    declared = {(p, lit): n for p, lit, n, _ in ARM1_ALLOWLIST if p == _SWAP_FILE}

    before = _counts_for(text, ARM1_KEY)
    after = _counts_for(swapped, ARM1_KEY)
    assert sum(after.values()) == sum(before.values()), (
        "the substitution changed the occurrence COUNT, so the count alone would "
        "catch it and this arm would verify nothing about the tail"
    )
    assert len(after) > len(before), "the substitution did not produce a new tail"

    stale, over = _allowlist_delta(after, declared)
    assert stale and over, (
        f"a same-count tail swap was NOT detected. stale={stale} over={over}. "
        "If this fires, ARM1_KEY's tail capture does not do what its comment "
        "claims and the allowlist design needs rethinking."
    )

    rootless_declared = {(_SWAP_FILE, "~/.claude/"): sum(declared.values())}
    r_stale, r_over = _allowlist_delta(_counts_for(swapped, _ROOT_ONLY_KEY), rootless_declared)
    assert not r_stale and not r_over, (
        "the tail-LESS counterfactual also detected the swap, so this arm does "
        f"not isolate the tail. stale={r_stale} over={r_over}"
    )

    legit = text + "\n<!-- reflowed; no literal and no count changed -->\n"
    l_stale, l_over = _allowlist_delta(_counts_for(legit, ARM1_KEY), declared)
    assert not l_stale and not l_over, (
        f"an edit touching no keyed literal and no count reddened: "
        f"stale={l_stale} over={l_over}. The arm reds on any perturbation."
    )


def test_telegram_allowlist_premise_still_holds():
    """8 of 15 allowlisted occurrences rest on this one line. If it moves, they
    are unlicensed and telegram-setup.md's prose becomes a real defect."""
    rel, needle = _TELEGRAM_PREMISE
    text = (PLUGIN_ROOT / rel).read_text(encoding="utf-8")
    assert needle in text, (
        f"{rel} no longer binds its config dir to the default root, so the "
        f"_TELEGRAM justification is false and its 8 allowlisted occurrences in "
        f"commands/telegram-setup.md are unlicensed. Either restore the pin or "
        f"migrate the prose AND drop those entries - see #1206."
    )


def test_config_doc_allowlist_premise_still_holds():
    """reference/config.md documents this default. If the tail moves, the
    allowlisted prose describes a directory that no longer exists."""
    rel, needle = _CONFIG_DOC_PREMISE
    text = (PLUGIN_ROOT / rel).read_text(encoding="utf-8")
    assert needle in text, (
        f"{rel} no longer ends its memory-dir default with the `pact-memory` "
        f"tail, so the _CONFIG_DOC_PIN justification is false and "
        f"reference/config.md's allowlisted literal is unlicensed. Either "
        f"restore the pin or migrate the prose AND drop the entry."
    )


def test_every_allowlist_entry_states_a_justification():
    """A wrong-but-plausible reason is more dangerous than a missing one."""
    thin = [(p, lit) for p, lit, _, why in ARM1_ALLOWLIST if len(why.strip()) < 40]
    thin += [(p, ln) for p, ln, why in ARM2_ALLOWLIST if len(why.strip()) < 40]
    assert not thin, f"allowlist entries without a real justification: {thin}"


# --------------------------------------------------------------------------
# ARM 2 — Path.home() in code


def test_arm2_finds_no_unallowlisted_home_join():
    declared = {(p, ln) for p, ln, _ in ARM2_ALLOWLIST}
    found = set()
    for subdir in CENSUS_DIRS:
        for path in _tracked_census_files(subdir):
            if path.suffix != ".py" or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(PLUGIN_ROOT).as_posix()
            if rel in SELF_EXCLUDED_FILES:
                continue
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if ARM2.search(line):
                    found.add((rel, i))
    assert not found - declared, f"undeclared Path.home()/'.claude' sites: {found - declared}"
    assert not declared - found, (
        f"stale ARM 2 entries — the site moved or was fixed: {declared - found}"
    )


def test_arm3_finds_no_bare_config_root():
    """A bare `~/.claude` with no path after it - `cd ~/.claude`, `X=~/.claude`.

    ARM 1 cannot see these: it requires a trailing slash. Measured at zero on
    the migrated tree, so there is no allowlist for this arm; if a deliberate
    bare root ever lands, add one here with a justification.
    """
    hits = [(rel, i) for rel, text in _scanned_files()
            for i, line in enumerate(text.splitlines(), 1) if ARM3.search(line)]
    assert not hits, (
        "bare config-root literal in LLM-facing prose. An agent told to `cd` "
        f"here lands in the wrong install on a non-default root: {hits}"
    )


# --------------------------------------------------------------------------
# Prose assertions


PLACEHOLDER_TOKENS = (
    "{team_name}", "{session_dir}", "{plugin_root}", "{lead_address}", "{config_dir}",
)
PAIR = ("commands/bootstrap.md", "agents/pact-orchestrator.md")


def test_placeholder_declaration_present_in_both_carriers():
    """Keyed on the TOKEN SET, never on a sentence.

    The two declarations have never been byte-identical — bootstrap says
    "use ... as literal brace-wrapped placeholders", the orchestrator says
    "contain literal ... strings" and is a markdown bullet. A substring pin on
    either phrasing matches the file it was written against and is VACUOUSLY
    SILENT on the file it exists to protect.
    """
    for rel in PAIR:
        text = (PLUGIN_ROOT / rel).read_text(encoding="utf-8")
        assert any(all(t in line for t in PLACEHOLDER_TOKENS) for line in text.splitlines()), (
            f"{rel} no longer declares the placeholder token set. Both carriers "
            f"must name all {len(PLACEHOLDER_TOKENS)} tokens {PLACEHOLDER_TOKENS} "
            "together; substitution is manual textual "
            "replacement and an agent reading only one file must still learn it."
        )


def test_config_dir_is_defined_where_it_is_used():
    """Conditional on TOKEN PRESENCE, never on file-was-touched, and NOT on
    adjacency. Measured gaps across carriers run 0 to 4 and are all correct, so
    an adjacency predicate reds correct files; and a migrated file that carries
    no `{config_dir}` at all (pact-auditor.md) must pass, not fail.
    """
    undefined = []
    for rel, text in _scanned_files():
        if "{config_dir}" not in text or not rel.endswith(".md"):
            continue
        lines = text.splitlines()
        first_use = next(i for i, l in enumerate(lines, 1) if "{config_dir}" in l)
        defs = [i for i, l in enumerate(lines, 1) if "CLAUDE_CONFIG_DIR" in l]
        # ponytail: 20-line window, measured max is 4 — generous headroom, still
        # catches "defined in an unrelated section" and "never defined at all".
        if not defs or min(abs(d - first_use) for d in defs) > 20:
            undefined.append((rel, first_use, defs[:1]))
    assert not undefined, (
        "files use `{config_dir}` without defining it near first use. An agent "
        "reading the instruction cannot resolve the placeholder: " + str(undefined)
    )



# The lead's task-file reads, counted per file. Each is written with {config_dir},
# never the shell form, so a read reverted to the shell form reds here.
LEAD_TASK_READS = {
    "agents/pact-orchestrator.md": 3,
    "commands/orchestrate.md": 1,
    "protocols/pact-completion-authority.md": 3,
    "protocols/pact-protocols.md": 6,
    "protocols/pact-scope-contract.md": 1,
    "protocols/pact-scope-phases.md": 1,
    "protocols/pact-state-recovery.md": 1,
}
_LEAD_READ = '"{config_dir}/tasks/'
_SHELL_ROOT = "${CLAUDE_CONFIG_DIR"


def _lead_read_problems(rel, text):
    problems = []
    if text.count(_LEAD_READ) != LEAD_TASK_READS[rel]:
        problems.append(f"{rel}: {text.count(_LEAD_READ)} reads of {_LEAD_READ}, pinned {LEAD_TASK_READS[rel]}")
    # The {config_dir} definition's fallback echo is the one place the shell form belongs.
    if _SHELL_ROOT in " ".join(text.split()).replace(_LEAD_SENTENCE, ""):
        problems.append(f"{rel}: carries the shell form {_SHELL_ROOT} outside the {{config_dir}} definition; "
                        f"the lead reads with {{config_dir}}")
    return problems


def test_lead_task_reads_use_config_dir():
    problems = [p for rel in LEAD_TASK_READS
                for p in _lead_read_problems(rel, (PLUGIN_ROOT / rel).read_text(encoding="utf-8"))]
    assert not problems, problems


@pytest.mark.parametrize("rel", sorted(LEAD_TASK_READS))
def test_control_a_lead_read_reverted_to_the_shell_form_reds(rel):
    text = (PLUGIN_ROOT / rel).read_text(encoding="utf-8")
    reverted = text.replace(_LEAD_READ, '"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/tasks/', 1)
    assert len(_lead_read_problems(rel, reverted)) == 2, rel


# The lead-loaded surfaces: the orchestrator and every command, protocol and reference file.
# A task-file read is a quoted path into the tasks directory, under either root form; a
# directory named in prose is not a read.
_LEAD_LOADED_DIRS = ("commands", "protocols", "reference")
_TASK_READ = re.compile(r'"(?:\{config_dir\}|\$\{CLAUDE_CONFIG_DIR[^}]*\})/tasks/')


def _lead_loaded_files():
    for rel, text in _scanned_files():
        if rel.endswith(".md") and (rel == "agents/pact-orchestrator.md" or rel.split("/")[0] in _LEAD_LOADED_DIRS):
            yield rel, text


def _task_read_carriers(files):
    return {rel for rel, text in files if _TASK_READ.search(text)}


def test_lead_task_reads_lists_every_lead_file_that_reads_a_task():
    """LEAD_TASK_READS holds every lead-loaded file with a task-file read, so a read added to a lead
    file outside it, in either root form, reds here rather than escaping the {config_dir} check."""
    carriers = _task_read_carriers(_lead_loaded_files())
    assert carriers == set(LEAD_TASK_READS), (
        f"lead-loaded files with a task-file read differ from LEAD_TASK_READS: {sorted(carriers ^ set(LEAD_TASK_READS))}")


def test_control_a_shell_form_read_in_an_unlisted_lead_file_reds():
    files = dict(_lead_loaded_files())
    assert "commands/wrap-up.md" in files and "commands/wrap-up.md" not in LEAD_TASK_READS
    files["commands/wrap-up.md"] += (
        '\ncat "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/tasks/{team_name}/{taskId}.json" | jq .metadata.handoff\n')
    assert _task_read_carriers(files.items()) ^ set(LEAD_TASK_READS) == {"commands/wrap-up.md"}


# The cfg= compound the shipped commands used before they read the root inline. Shipped
# markdown: the six loaded directories, the plugin README and, in the dev checkout, the
# repository README and the testing/ scenarios.
CFG_FORMS = ('cfg="', "${cfg")


def _shipped_markdown():
    for rel, text in _scanned_files():
        if rel.endswith(".md"):
            yield rel, text
    readme = PLUGIN_ROOT / "README.md"
    if readme.is_file():
        yield "README.md", readme.read_text(encoding="utf-8")
    if PLUGIN_ROOT.name == "pact-plugin":
        root = PLUGIN_ROOT.parent
        for path in _tracked_files(root, "testing"):
            if path.suffix == ".md":
                yield "../" + path.relative_to(root).as_posix(), path.read_text(encoding="utf-8")
        yield "../README.md", (root / "README.md").read_text(encoding="utf-8")


def _cfg_hits(rel, text):
    return [f"{rel}:{n}: {form}" for n, line in enumerate(text.splitlines(), 1) for form in CFG_FORMS if form in line]


def test_no_shipped_markdown_carries_the_cfg_compound():
    hits = [hit for rel, text in _shipped_markdown() for hit in _cfg_hits(rel, text)]
    assert not hits, f"the cfg= compound is back; read the root inline as ${{CLAUDE_CONFIG_DIR:-$HOME/.claude}}: {hits}"


def test_control_cfg_ban_population_holds_its_known_carriers():
    rels = {rel for rel, _ in _shipped_markdown()}
    known = {"skills/pact-agent-teams/SKILL.md", "skills/pact-teachback/SKILL.md",
             "skills/pact-team-registration/SKILL.md", "README.md"}
    if PLUGIN_ROOT.name == "pact-plugin":
        known |= {"../README.md", "../testing/scenario-memory-layer-interaction.md"}
    assert known <= rels, sorted(known - rels)


@pytest.mark.parametrize("line, fires", [
    ('cfg="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"; cat "${cfg/#\\~/$HOME}/tasks/{team_name}/{taskId}.json"', 2),
    ('cfg="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"', 1),
    ('ls "${cfg}/agent-memory/"', 1),
    ('cat "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/tasks/{team_name}/{taskId}.json" | jq .metadata.handoff', 0),
], ids=["compound", "assignment only", "expansion only", "inline root"])
def test_control_cfg_ban_fires_on_each_form(line, fires):
    assert len(_cfg_hits("sample.md", line)) == fires


# The agent-teams read of a teammate's HANDOFF and teachback: one object filter, not the
# brace-expanded path a shell turns into two arguments.
JQ_OBJECT_SPAN = "jq '.metadata | {handoff, teachback_submit}'"


def test_agent_teams_reads_handoff_and_teachback_with_one_object_filter():
    text = (PLUGIN_ROOT / "skills" / "pact-agent-teams" / "SKILL.md").read_text(encoding="utf-8")
    assert text.count(JQ_OBJECT_SPAN) == 1, (
        f"pact-agent-teams SKILL.md no longer reads {JQ_OBJECT_SPAN!r} exactly where it did")


# Who reads each {config_dir} definition, and so how it says to find the root: the lead takes it from
# its session directory and falls back to the echo; a teammate runs the echo.
CONFIG_DIR_READERS = {
    "agents/pact-orchestrator.md": "lead",
    "agents/pact-secretary.md": "teammate",
    "commands/bootstrap.md": "lead",
    "commands/orchestrate.md": "lead",
    "commands/refresh.md": "lead",
    "commands/wrap-up.md": "lead",
    "protocols/pact-completion-authority.md": "lead",
    "protocols/pact-protocols.md": "lead",
    "protocols/pact-scope-contract.md": "lead",
    "protocols/pact-scope-phases.md": "lead",
    "protocols/pact-state-recovery.md": "lead",
    "reference/unattended-runs.md": "lead",
    "skills/pact-handoff-harvest/SKILL.md": "teammate",
    "skills/pact-memory/SKILL.md": "teammate",
    "skills/pact-testing-strategies/SKILL.md": "teammate",
}
_ECHO_SENTENCE = 'Read it with one `Bash` call, `echo "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"`, and use the path it prints.'
# The lead derives the root from its injected session directory and runs the echo only without one.
_LEAD_SENTENCE = (
    "Take it from `{session_dir}`, which is `{config_dir}/pact-sessions/<project>/<session id>`, by dropping "
    "its last three path segments, rather than shelling out for the variable. If `{session_dir}` is unavailable, "
    'read it with one `Bash` call, `echo "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"`, and use the path it prints.'
)
_OWN_SENTENCE = {
    "reference/unattended-runs.md":
        'To find it, run `echo "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"` in a shell and use the path it prints.',
}
# Methods a carrier must not use: the injected-session-directory reading and the plugin-root anchor.
_REMOVED_METHODS = ("Read it off the session directory", "plugins/…")


def _method(rel):
    side = _LEAD_SENTENCE if CONFIG_DIR_READERS.get(rel) == "lead" else _ECHO_SENTENCE
    return _OWN_SENTENCE.get(rel, side)


_DEFINITION_HEAD = "`{config_dir}` is this session's Claude config root"


def _paragraphs(text):
    """Each blank-line-separated paragraph with its whitespace collapsed, as one wraps."""
    return [" ".join(part.split()) for part in re.split(r"\n\s*\n", text)]


def _anchor_problems(rel, text):
    """Each {config_dir} definition paragraph holds the carrier's own sentence, and the file holds no
    other method. Bound to the definition, so a copy of the sentence elsewhere cannot stand in for it."""
    paragraphs = _paragraphs(text)
    side = CONFIG_DIR_READERS.get(rel)
    if side is None:
        return [f"{rel}: uses {{config_dir}} but is not classified as lead- or teammate-read"]
    method = _method(rel)
    others = [s for s in {_ECHO_SENTENCE, _LEAD_SENTENCE, *_OWN_SENTENCE.values()} if s != method] + list(_REMOVED_METHODS)
    definitions = [p for p in paragraphs if _DEFINITION_HEAD in p]
    problems = []
    if not definitions or any(method not in p for p in definitions):
        problems.append(f"{rel}: {side}-read, but a {{config_dir}} definition lacks {method!r}")
    carried = [s for s in others if any(s in p for p in paragraphs)]
    if carried:
        problems.append(f"{rel}: {side}-read, but it carries another way to find the root: {carried}")
    return problems


def test_each_config_dir_definition_matches_its_reader():
    seen, problems = set(), []
    for rel, text in _scanned_files():
        if rel.endswith(".md") and "{config_dir}" in text:
            seen.add(rel)
            problems += _anchor_problems(rel, text)
    assert not problems, problems
    assert seen == set(CONFIG_DIR_READERS), sorted(seen ^ set(CONFIG_DIR_READERS))


_OTHER_METHODS = {
    "session directory": "Read it off the session directory the platform already injected into your context — it is "
                         "`{config_dir}/pact-sessions/…` — rather than shelling out for the variable.",
    "plugin root": "It is the folder above `plugins/…` in the plugin root.",
    "echo sentence": _ECHO_SENTENCE,
    "lead sentence": _LEAD_SENTENCE,
    "unattended sentence": _OWN_SENTENCE["reference/unattended-runs.md"],
}


@pytest.mark.parametrize("rel, other", [
    (rel, other) for rel in sorted(CONFIG_DIR_READERS) for other in sorted(_OTHER_METHODS)
    if _OTHER_METHODS[other] != _method(rel)])
def test_control_a_carrier_using_another_method_reds(rel, other):
    swapped = "\n\n".join(p.replace(_method(rel), _OTHER_METHODS[other])
                           for p in _paragraphs((PLUGIN_ROOT / rel).read_text(encoding="utf-8")))
    assert len(_anchor_problems(rel, swapped)) == 2, (rel, other, _anchor_problems(rel, swapped))


def test_control_an_unclassified_carrier_reds():
    assert _anchor_problems("commands/new.md", _ECHO_SENTENCE) == [
        "commands/new.md: uses {config_dir} but is not classified as lead- or teammate-read"]

# --------------------------------------------------------------------------
# Controls — every assertion shown able to fire, in all three directions


def test_control_arm1_fires_on_each_spelling():
    for spelling in ("~/.claude/x/", "$HOME/.claude/x/", "${HOME}/.claude/x/"):
        assert ARM1.search(spelling), f"ARM 1 blind to {spelling}"


def test_control_arm1_fires_on_the_agent_memory_root():
    """The agent-memory root is a config-dir path like any other: ARM 1's pattern
    matches it and no allowlist entry licenses it."""
    for spelling in ("~/.claude/agent-memory/", "$HOME/.claude/agent-memory/",
                     "`~/.claude/agent-memory/<agent-type>/`",
                     "Write(~/.claude/agent-memory/**)"):
        assert ARM1.search(spelling), f"ARM 1 blind to the agent-memory root in {spelling}"
    licensed = [(path, literal) for path, literal, _, _ in ARM1_ALLOWLIST if "/agent-memory" in literal]
    assert not licensed, f"ARM1_ALLOWLIST licenses the agent-memory root: {licensed}"


def test_control_arm1_stays_quiet_on_a_different_root():
    for quiet in ("$CLAUDE_PROJECT_DIR/.claude/CLAUDE.md",  # project dir, not config root
                  "`.claude/` as a file category",           # narrative
                  "~/.claude-zai/tasks/",                    # a different install
                  "~/.claude"):                              # bare root, no path
        assert not ARM1.search(quiet), f"ARM 1 over-fires on {quiet}"


def test_control_arm1_stays_quiet_on_the_migrations_own_output():
    """The direction that is easiest to omit: the gate must not red on the cure.

    Quiet ONLY because of the `(?=/)` lookahead. If this test fails, someone
    broadened or removed it — restore it rather than allowlisting the fallout.
    """
    for cured in ("{config_dir}/tasks/{team}/{id}.json",
                  'python3 "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/protocols/x.py"',
                  'python3 "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/protocols/x.py'):
        assert not ARM1.search(cured), (
            f"ARM 1 reds on correctly migrated code: {cured}. The `(?=/)` "
            "lookahead is load-bearing; see the comment at its definition."
        )


def test_control_arm3_fires_on_a_bare_root():
    for bare in ("~/.claude", "cd ~/.claude", "CONFIG=$HOME/.claude", 'set "~/.claude"'):
        assert ARM3.search(bare), f"ARM 3 blind to {bare}"


def test_control_arm3_stays_quiet_on_everything_it_must_not_claim():
    for quiet in ("~/.claude/tasks/",
                  "`~/.claude`",
                  "~/.claude-zai/x", "~/.claudex",
                  'python3 "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/x"',
                  '"${CLAUDE_CONFIG_DIR:-$HOME/.claude}"'):
        assert not ARM3.search(quiet), (
            f"ARM 3 over-fires on {quiet}. Every character in its exclusion set "
            "is load-bearing; see the comment at its definition."
        )


def test_control_arm2_fires_and_discriminates():
    assert ARM2.search('Path.home() / ".claude" / "pact-memory"')
    assert not ARM2.search("get_claude_config_dir() / 'pact-memory'")


def test_control_scan_population_is_non_empty():
    """An empty walk produces zero hits, which is byte-identical to a clean
    tree. Without this, a broken CENSUS_DIRS reads as a passing gate."""
    files = list(_scanned_files())
    assert len(files) > 50, f"scan reached only {len(files)} files — walk is broken"
    assert any(ARM1_KEY.search(t) for _, t in files), (
        "no allowlisted site was reached; the walk or the pattern is dead"
    )


def test_census_reaches_each_loaded_directory():
    """The scan population must contain every one of the six directories.

    `test_control_scan_population_is_non_empty` is satisfied by any 50 files,
    so a directory dropped from CENSUS_DIRS leaves it green. This arm names
    the directories, and holds them as a literal so that a narrowed shared
    census reddens this module on its own.
    """
    assert CENSUS_DIRS == SIX_LOADED_DIRECTORIES, (
        f"the census population is {CENSUS_DIRS!r}, not the six instruction "
        f"directories; this gate scans only what it names"
    )
    scanned = {rel.split("/")[0] for rel, _ in _scanned_files()}
    assert scanned == set(SIX_LOADED_DIRECTORIES), (
        f"the scan reaches {sorted(scanned)}; the six directories are "
        f"{list(SIX_LOADED_DIRECTORIES)}. A directory the scan no longer "
        f"reaches is a surface this gate silently stopped checking."
    )


def test_control_tracked_census_population_excludes_untracked_files(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    plugin = repo / "pact-plugin"
    known_members = (
        ("agents", "pact-orchestrator.md"),
        ("agents", "known_module.py"),
        ("commands", "orchestrate.md"),
        ("protocols", "pact-protocols.md"),
        ("reference", "config.md"),
        ("skills", "pact-handoff-harvest/SKILL.md"),
        ("templates", "environment-model.md"),
    )
    for subdir, known in known_members:
        path = plugin / subdir / known
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    subprocess.run(
        ["git", "init", "--quiet", str(repo)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "add", "--", "pact-plugin"],
        check=True, capture_output=True)
    monkeypatch.setitem(globals(), "PLUGIN_ROOT", plugin)
    # The synthetic tree cannot hold the real declared sites, and the oracle
    # also rejects a stale entry, so the arm judges only the found half.
    monkeypatch.setitem(globals(), "ARM2_ALLOWLIST", [])

    for subdir, known in known_members:
        assert plugin / subdir / known in _tracked_census_files(subdir)
    before = _tracked_census_files("protocols")
    stray = plugin / "protocols" / "000_backend_prose_root_issue1714_probe.md"
    stray.write_text("~/.claude/backend-issue1714\n", encoding="utf-8")
    try:
        assert _tracked_census_files("protocols") == before
    finally:
        stray.unlink()

    # The probe carries the literal ARM 2 matches, so under the old working-tree
    # walk it enters the judged population and reddens the oracle.
    home_site = plugin / "protocols" / "000_issue1714_probe.py"
    home_site.write_text(
        'from pathlib import Path\nHOME = Path.home() / ".claude"\n',
        encoding="utf-8",
    )
    try:
        assert home_site not in _tracked_census_files("protocols")
        test_arm2_finds_no_unallowlisted_home_join()
    finally:
        home_site.unlink()


def test_control_tracked_census_population_omits_a_deleted_member(monkeypatch):
    known = PLUGIN_ROOT / "protocols" / "pact-protocols.md"
    is_file = Path.is_file
    monkeypatch.setattr(
        Path, "is_file", lambda path: False if path == known else is_file(path))
    assert known not in _tracked_census_files("protocols")
