"""
The instructions an agent follows after a team split, and when reading a
resumption claim past idle sessions.

PRESENCE PINS, NORMALISED. Backticks are stripped and whitespace runs
collapsed on both sides, so a re-wrap or an inline-code change does not fail
a pin and a re-word does. Bold markers are not stripped, so a bold lead-in is
pinned as its own fragment.

EXACT COUNTS. Each clause is pinned at the number of sites it occupies. The
state-recovery extract and its region in pact-protocols.md must both carry it
(the extract byte-equality gate checks they agree; this checks the clause is
in them). A presence check alone stays green when one of two sites is
reverted.

ABSENCE PINS. The one-hop wording the claim walk made false must not survive
in any instruction surface, where an agent would act on it.

Counter-test, measured by source-only revert in a scratch copy: restoring the
five instruction surfaces to the base tree -> 52 failed, 7 passed of 59. The
seven that stay green are the surface-walk control, the NORM clause (it
predates this change and must survive it), and the absence of five forms that
never shipped on the base tree: the realign command's retired form, the
secretary exception to the spawn rule, the two step-1 sentences the
refused-spawn route replaced, and the newest-store lookup the token replaced.
"""

import subprocess
from pathlib import Path

import pytest

from fixtures.tracked_files import tracked_glob as _shared_tracked_glob

PLUGIN = Path(__file__).resolve().parents[1]
RECOVERY = "protocols/pact-state-recovery.md"
PROTOCOLS = "protocols/pact-protocols.md"
BOOTSTRAP = "commands/bootstrap.md"
PERSONA = "agents/pact-orchestrator.md"
HARVEST = "skills/pact-handoff-harvest/SKILL.md"


def _norm(text: str) -> str:
    return " ".join(text.replace("`", "").split())


def _count(rel: str, phrase: str) -> int:
    return _norm((PLUGIN / rel).read_text(encoding="utf-8")).count(_norm(phrase))


# (file, phrase, exact count)
PINS = [
    # The team-split step, in the extract and its SSOT region.
    (RECOVERY, "**Team-split recovery**", 1),
    (PROTOCOLS, "**Team-split recovery**", 1),
    (RECOVERY, "(when a notice, a SessionStart line or a refused spawn says "
               "PACT moved this session to another team, says PACT cannot tell "
               "which team is this session's, or says PACT's recorded team has "
               "no config)", 1),
    (PROTOCOLS, "(when a notice, a SessionStart line or a refused spawn says "
                "PACT moved this session to another team, says PACT cannot tell "
                "which team is this session's, or says PACT's recorded team has "
                "no config)", 1),
    # The sanctioned recovery command when the census cannot decide.
    (RECOVERY, 'cd "{plugin_root}/hooks" && python3 -m shared.realign_team '
               "--team <chosen team>", 1),
    (PROTOCOLS, 'cd "{plugin_root}/hooks" && python3 -m shared.realign_team '
                "--team <chosen team>", 1),
    # A refused secretary spawn leads to the realign command, not a stop. The
    # store is found by a line only this attempt wrote, never by recency.
    (RECOVERY, "adding to the task's description the line `pact-recovery: "
               "<session id>-<UTC time as YYYYMMDDTHHMMSS>`, where the session id "
               "is the last part of `{session_dir}`.", 1),
    (RECOVERY, "If it is refused, run `grep -rlF --include='*.json' "
               "'<that line>' {config_dir}/tasks/`. Each match is a task file, and "
               "its parent directory is a team. When nothing matches, or the matches "
               "sit in more than one directory, report that to the user and stop.", 1),
    (RECOVERY, "Otherwise run the realign command in step 2 with the name of the "
               "one matching directory; on a nonzero exit, report its reason to the "
               "user and stop. Otherwise spawn the secretary. Then, if the command "
               "reported nothing to carry across, the recovery is done; if not, "
               "continue from step 3.", 1),
    (PROTOCOLS, "adding to the task's description the line `pact-recovery: "
                "<session id>-<UTC time as YYYYMMDDTHHMMSS>`, where the session id "
                "is the last part of `{session_dir}`.", 1),
    (PROTOCOLS, "If it is refused, run `grep -rlF --include='*.json' "
                "'<that line>' {config_dir}/tasks/`. Each match is a task file, and "
                "its parent directory is a team. When nothing matches, or the matches "
                "sit in more than one directory, report that to the user and stop.", 1),
    (PROTOCOLS, "Otherwise run the realign command in step 2 with the name of the "
                "one matching directory; on a nonzero exit, report its reason to the "
                "user and stop. Otherwise spawn the secretary. Then, if the command "
                "reported nothing to carry across, the recovery is done; if not, "
                "continue from step 3.", 1),
    # Only the lead runs the realign command.
    (RECOVERY, "Only the lead runs this command; a teammate never does.", 1),
    (PROTOCOLS, "Only the lead runs this command; a teammate never does.", 1),
    # The state with no live candidate team has its own first step.
    (RECOVERY, "1. Recorded team without a config, and no live candidate team "
               "that matches this session: run bootstrap Step 2's `TaskCreate` "
               "and `TaskUpdate` for the secretary,", 1),
    (PROTOCOLS, "1. Recorded team without a config, and no live candidate team "
                "that matches this session: run bootstrap Step 2's `TaskCreate` "
                "and `TaskUpdate` for the secretary,", 1),
    # A realign from a team that never existed leaves nothing to carry.
    (RECOVERY, "If it reports nothing to carry across, the recovery is done.", 1),
    (PROTOCOLS, "If it reports nothing to carry across, the recovery is done.", 1),
    (RECOVERY, "If this first spawn succeeds and a realign notice follows, continue "
               "from step 3; if it succeeds and none follows, the recovery is done.", 1),
    (PROTOCOLS, "If this first spawn succeeds and a realign notice follows, continue "
                "from step 3; if it succeeds and none follows, the recovery is done.", 1),
    # Carry-across.
    (RECOVERY, "re-create in `{team_name}` with `TaskCreate` each one whose "
               "work is still in flight", 1),
    (PROTOCOLS, "re-create in `{team_name}` with `TaskCreate` each one whose "
                "work is still in flight", 1),
    (RECOVERY, "Do not edit or delete the files in `tasks/{from}/`.", 1),
    (PROTOCOLS, "Do not edit or delete the files in `tasks/{from}/`.", 1),
    # Carry-across records the old id, which the post-compaction re-run keys on.
    (RECOVERY, "and citing its `tasks/{from}/` id in the new description", 1),
    (PROTOCOLS, "and citing its `tasks/{from}/` id in the new description", 1),
    # After a compaction, the recovery re-runs for tasks not yet re-created.
    (RECOVERY, "If the journal's latest `team_realigned` event names a `from` "
               "store whose in-flight tasks you have not re-created, run the "
               "team-split recovery below from its step 3. Skip tasks already "
               "re-created: their description cites the old id.", 1),
    (PROTOCOLS, "If the journal's latest `team_realigned` event names a `from` "
                "store whose in-flight tasks you have not re-created, run the "
                "team-split recovery below from its step 3. Skip tasks already "
                "re-created: their description cites the old id.", 1),
    (PERSONA, "After a compaction, do the same when the journal's latest "
              "`team_realigned` event names a `from` store whose in-flight "
              "tasks you have not re-created.", 1),
    # Re-created tasks keep their stamp, their payload pointers and their gate.
    (RECOVERY, "on a work task, its `variety` stamp", 1),
    (PROTOCOLS, "on a work task, its `variety` stamp", 1),
    (RECOVERY, "Reference a submitted teachback or handoff you still need by "
               "its old task-file path.", 1),
    (PROTOCOLS, "Reference a submitted teachback or handoff you still need by "
                "its old task-file path.", 1),
    (RECOVERY, "`TaskUpdate(<teachback id>, addBlocks=[<work id>])` and "
               "`TaskUpdate(<work id>, addBlockedBy=[<teachback id>])`", 1),
    (PROTOCOLS, "`TaskUpdate(<teachback id>, addBlocks=[<work id>])` and "
                "`TaskUpdate(<work id>, addBlockedBy=[<teachback id>])`", 1),
    (RECOVERY, "Finish steps 4 and 5 for every in-flight task before you spawn "
               "a specialist for any of them.", 1),
    (PROTOCOLS, "Finish steps 4 and 5 for every in-flight task before you spawn "
                "a specialist for any of them.", 1),
    # The quit-path consumption write, as a deviation clause.
    (BOOTSTRAP, "Normally a consumption write follows a confirmed resumption, "
                "as the refresh write does. This one follows surfacing alone", 1),
    # Old-store harvest.
    (HARVEST, "read `team_realigned` events the same way as source 1 "
              "(`--type team_realigned`)", 1),
    (HARVEST, "Those task ids belong to team `{from}`, not to your team", 1),
    # The bootstrap exception, beside the rule it qualifies.
    # The spawn rule: no specialist before the recovery; no one at all while
    # PACT cannot tell which team is this session's.
    (BOOTSTRAP, "The exception: when a notice, a SessionStart line or a refused "
                "spawn names a team split, follow the team-split recovery in "
                "`pact-state-recovery.md` before spawning any specialist, and "
                "when it says PACT cannot tell which team is this session's, "
                "spawn no one, the secretary included, until that recovery's "
                "realign command succeeds.", 1),
    (BOOTSTRAP, "An ABSENT config is the NORM", 1),
    # The persona's deviation line.
    (PERSONA, "Normally `TaskList` holds this session's work. If a notice, a "
              "SessionStart line or a refused spawn says PACT moved this session "
              "to another team, cannot tell which team is this session's, or has "
              "a recorded team with no config, follow the team-split recovery in "
              "`pact-state-recovery.md` before step 3", 1),
    # Claims read past sessions that did nothing.
    (RECOVERY, "or from an earlier one when the sessions in between did "
               "nothing (at most three back)", 1),
    (PROTOCOLS, "or from an earlier one when the sessions in between did "
                "nothing (at most three back)", 1),
    (RECOVERY, "or from an earlier session's when the sessions in between did "
               "nothing (at most three back)", 1),
    (PROTOCOLS, "or from an earlier session's when the sessions in between did "
                "nothing (at most three back)", 1),
    (BOOTSTRAP, "A claim is read from the previous session, or from the "
                "session before it when the previous one did nothing, up to "
                "three sessions back.", 1),
]


@pytest.mark.parametrize("rel,phrase,expected", PINS,
                         ids=[f"{rel}:{phrase[:40]}" for rel, phrase, _ in PINS])
def test_the_clause_is_at_each_of_its_sites(rel, phrase, expected):
    assert _count(rel, phrase) == expected


def _instruction_surfaces():
    """The instruction population from the git index, one glob per surface kind.

    An untracked note under any of these directories cannot enter an absence
    pin. Each glob carries the surface its own arm already requires, so an
    empty or misnamed root raises instead of passing silently.
    """
    name = PLUGIN.name
    return (
        _shared_tracked_glob(PLUGIN.parent, f"{name}/agents/*.md",
                             f"{name}/{PERSONA}")
        + _shared_tracked_glob(PLUGIN.parent, f"{name}/commands/*.md",
                               f"{name}/{BOOTSTRAP}")
        + _shared_tracked_glob(PLUGIN.parent, f"{name}/protocols/*.md",
                               f"{name}/{PROTOCOLS}")
        + _shared_tracked_glob(PLUGIN.parent, f"{name}/skills/*/SKILL.md",
                               f"{name}/{HARVEST}")
    )


def test_the_instruction_surfaces_are_found():
    """Control for the absence pins: the walk reaches every surface kind,
    including the ones whose wording the claim walk changed."""
    found = {p.relative_to(PLUGIN).as_posix() for p in _instruction_surfaces()}
    assert {RECOVERY, PROTOCOLS, BOOTSTRAP, PERSONA, HARVEST} <= found


@pytest.mark.parametrize("phrase", [
    "one hop back and no further",
    "the one-hop bound",
    "a harmless orphan record",
    "python3 -m shared.pact_context realign",
    "Why it is keyed that way",
    "What this write does and does not bound",
    "before spawning anyone but the secretary",
    "and PACT resolves the team from it",
    "If the spawn is refused, report the refusal to the user and stop",
    "the most recently modified directory",
    "{config_dir}/tasks/*/*.json",
])
def test_a_retired_phrase_is_in_no_instruction_surface(phrase):
    hits = [p.relative_to(PLUGIN).as_posix() for p in _instruction_surfaces()
            if _norm(phrase) in _norm(p.read_text(encoding="utf-8"))]
    assert hits == []


@pytest.mark.parametrize("relative", [
    "agents/zzprobe.md", "commands/zzprobe.md",
    "protocols/zzprobe.md", "skills/zzprobe/SKILL.md",
], ids=["agent", "command", "protocol", "skill"])
def test_untracked_surface_cannot_join_the_absence_pin(
        tmp_path, monkeypatch, relative):
    """Each surface kind reads the index; an untracked note cannot redden it.

    Reverting ``_instruction_surfaces`` to the four filesystem globs keeps the
    sweep control green; this arm drives the absence pin and reddens naming
    the untracked file. The seeded tracked surfaces are the positive control.
    """
    repo = tmp_path / "repo"
    plugin = repo / "pact-plugin"
    for known in (PERSONA, BOOTSTRAP, PROTOCOLS, HARVEST):
        path = plugin / known
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("clean surface\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    monkeypatch.setitem(globals(), "PLUGIN", plugin)

    assert {PERSONA, BOOTSTRAP, PROTOCOLS, HARVEST} <= {
        p.relative_to(PLUGIN).as_posix() for p in _instruction_surfaces()
    }, "positive control: the seeded surfaces are missing from the sweep"
    probe = plugin / relative
    probe.parent.mkdir(parents=True, exist_ok=True)
    probe.write_text("the one-hop bound\n", encoding="utf-8")

    test_a_retired_phrase_is_in_no_instruction_surface("the one-hop bound")
