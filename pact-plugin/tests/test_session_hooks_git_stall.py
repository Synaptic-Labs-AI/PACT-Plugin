"""
Location: pact-plugin/tests/test_session_hooks_git_stall.py
Summary: The note `run_git` keeps of a directory that timed out is off
         outside a hook process: a main script outside the plugin's hooks
         directory asks git again after a timeout.
Used by: pytest. One real 1 s wait: the fake git never answers its first
         launch and refuses at once after.
"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
from pathlib import Path

from helpers import CHILD_PYTHON, logging_git_wrapper

_HOOKS = Path(__file__).resolve().parent.parent / "hooks"

# A main script OUTSIDE the hooks directory, asking what session_init asks.
_ASK_THRICE = """\
import json, sys
sys.path.insert(0, sys.argv[1])
from shared import git_helpers

answers = [git_helpers.run_git(["rev-parse", flag], timeout=1)
           for flag in ("--git-dir", "--git-dir", "--git-common-dir")]
print(json.dumps([None if answer is None else answer.returncode for answer in answers]))
"""


def test_a_script_outside_the_hooks_directory_asks_git_again_after_a_timeout(tmp_path):
    log = tmp_path / "git.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "git"
    # Every launch is logged first; only the first one never answers, so one
    # wait shows whether each later question is still launched.
    fake.write_text(logging_git_wrapper(
        log, shutil.which("git"),
        before_exec=(
            f'if [ "$(wc -l < "{log}")" -le 1 ]; then exec sleep 30; fi\n'
            'echo "fatal: fake git refuses at once" >&2\n'
            'exit 128\n'
        ),
    ), encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    script = tmp_path / "ask_git.py"
    script.write_text(_ASK_THRICE, encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()

    proc = subprocess.run(
        [CHILD_PYTHON, str(script), str(_HOOKS)], cwd=str(project),
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path / "home")},
        capture_output=True, text=True, timeout=60,
    )

    assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    assert json.loads(proc.stdout) == [None, 128, 128], proc.stdout
    assert len(log.read_text(encoding="utf-8").splitlines()) == 3
