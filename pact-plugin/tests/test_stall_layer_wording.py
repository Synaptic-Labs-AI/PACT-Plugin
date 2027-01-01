"""Pins for the stall layers' wording about whether a job is still running.

Location: pact-plugin/tests/test_stall_layer_wording.py
Summary: the launch advisory says nothing wakes "an in-process or cloud teammate", and
         the Layer 2 advisory and Layer 3 surface no longer call a launched job
         "outstanding", since it may already have finished. The launch advisory
         names the two kinds it is true for: a separate-process (tmux) teammate
         is woken by its own job, and the gate does not send it the advisory.
Used by: the suite. Path setup is conftest-owned.

Both arms are REVERT PROOFS: each fails against the texts as they were before.
"""

from __future__ import annotations


def test_the_launch_advisory_scopes_nothing_wakes_you_to_a_teammate():
    import wait_filler_gate

    text = wait_filler_gate._BACKGROUND_ADVISORY
    assert "As an in-process or cloud teammate, NOTHING WILL WAKE YOU when it finishes" in text
    assert "default" not in text.lower(), (
        "no teammate mode is the default everywhere; name the kinds"
    )


def test_the_unflagged_texts_do_not_call_a_finished_job_outstanding():
    import missed_wake_scan as mw
    import teammate_idle

    advisory = teammate_idle.UNFLAGGED_ADVISORY
    assert "You launched background work and have no flagged wait; it may already have finished." in advisory
    assert "outstanding" not in advisory

    surface = mw.build_unflagged_surface([{"agent_name": "inproc-coder", "task_ids": ["2"]}])
    assert "these teammates launched background work and have no flagged wait:" in surface
    assert "The job may already have finished." in surface
    assert "outstanding" not in surface
