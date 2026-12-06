"""
Disclosure, quoting and bounds of the repository-identity commands.

An arm per defect, among them:

- the rekey target must be CANONICAL, because moving rows into a basename
  bucket is the misfile the command exists to prevent;
- the save envelope's legacy-candidate disclosure must carry the candidate's
  memory AND file counts and the literal command, not just its id;
- a rendered command carries a STORE-INFLUENCED bucket id, so it must be
  shell-quoted;
- the override reader must not allocate an arbitrarily large file before
  checking its size.

The sync-help arm lives beside its existing pin in
`test_project_dir_resolution.py`, where the phrase it extends is asserted.
"""

import json
import shlex
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import memory_api, project_identity
from scripts.cli import main
from scripts.database import db_connection, ensure_initialized
from scripts.memory_api import PACTMemory, _DetectedIdentity

_LEGACY = "Legacy-Bucket"
_TARGET = "host/owner/repo"
_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "pact-memory" / "scripts"


# The placeholder ids prose uses to show the command's shape. Any other
# upper-case word after `--from=` is a bucket named by hand.
_PLACEHOLDER_IDS = ("FOLDER_NAME", "BUCKET")


def _hand_rolled_rekey_commands(directory: Path) -> list:
    """(file, line) of each rekey command a module in `directory` builds
    outside `render_rekey_command`. A command is: a string piece holding
    `project-id rekey` followed by a flag or by a value formatted in (an
    f-string field, `%s`, `{}`), or ending there with a space so the rest is
    joined on; a list or tuple holding the word "rekey"; or "rekey" appended
    or inserted into a list. Docstrings are skipped, and so is prose showing
    the shape with a placeholder id (`_PLACEHOLDER_IDS`, or `<...>`).

    KNOWN LIMIT: a command assembled from pieces none of which holds
    `project-id rekey` (the two words in separate strings joined later, a
    verb held in a variable), and a bucket literally named as a placeholder
    is, are not seen. The sentinel test below covers the surfaces it
    drives whatever their form."""
    return _rekey_command_census(directory)[0]


def _rekey_command_census(directory: Path) -> tuple:
    """(`_hand_rolled_rekey_commands`, files read, strings naming the verb)."""
    import ast
    import re

    command = re.compile(r"project-id rekey(?:\s+(?:-|%|\{)|\s+$)")
    placeholder = re.compile(r"--from=(?:(?:%s)\b|<)" % "|".join(_PLACEHOLDER_IDS))
    found, scanned, anchors = [], 0, 0
    for path in sorted(directory.glob("*.py")):
        scanned += 1
        tree = ast.parse(path.read_text(encoding="utf-8"))
        anchors += sum(
            isinstance(node, ast.Constant) and isinstance(node.value, str) and "project-id rekey" in node.value
            for node in ast.walk(tree)
        )
        skip = set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                    and isinstance(body[0].value, ast.Constant):
                skip.add(id(body[0].value))
            if isinstance(node, ast.FunctionDef) and node.name == "render_rekey_command":
                skip.update(id(sub) for sub in ast.walk(node))
        for node in ast.walk(tree):
            if id(node) in skip:
                continue
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and command.search(node.value) and not placeholder.search(node.value):
                found.append((path.name, node.lineno))
            elif isinstance(node, (ast.List, ast.Tuple)) and any(
                isinstance(item, ast.Constant) and item.value == "rekey" for item in node.elts
            ):
                found.append((path.name, node.lineno))
            elif isinstance(node, ast.Call) and getattr(node.func, "attr", None) in ("append", "insert") and any(
                isinstance(item, ast.Constant) and item.value == "rekey" for item in node.args
            ):
                found.append((path.name, node.lineno))
    return found, scanned, anchors


def _assert_rekey_argv(argv, from_id, store) -> None:
    """A runnable, targeted rekey command: one `--flag=value` per argument."""
    assert argv[0] == "python3", argv
    assert Path(argv[1]).is_absolute() and argv[1].endswith("cli.py"), argv
    assert argv[2:6] == [
        "project-id", "rekey", f"--from={from_id}", f"--to={_TARGET}",
    ], argv
    assert f"--db-path={store}" in argv, argv


def _make_store(store: Path) -> None:
    with db_connection(store) as conn:
        ensure_initialized(conn)


def _seed(store: Path, project_id: str, memory_id: str, path: str = "") -> None:
    """Insert one memory (and optionally one file row) under `project_id`."""
    with db_connection(store) as conn:
        ensure_initialized(conn)
        conn.execute(
            "INSERT INTO memories (id, context, project_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (memory_id, "seed", project_id,
             "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
        )
        if path:
            conn.execute(
                "INSERT INTO files (id, path, project_id, last_modified) "
                "VALUES (?, ?, ?, ?)",
                (memory_id[::-1], path, project_id, "2026-01-01T00:00:00+00:00"),
            )
        conn.commit()


class TestRekeyTargetMustBeCanonical:
    """A move target that names a folder rather than a repository is refused."""

    def test_a_supplied_non_canonical_target_is_bad_input(
        self, tmp_path, capfd
    ):
        store = tmp_path / "rekey.db"
        _make_store(store)
        with pytest.raises(SystemExit) as refused:
            main([
                "project-id", "rekey",
                "--from", "old-bucket",
                "--to", "not/../../a/canonical",  # contains .., so non-canonical
                "--apply",
                "--db-path", str(store),
            ])
        assert refused.value.code == 2, refused.value.code
        envelope = json.loads(capfd.readouterr().err)
        assert envelope["error"] == "INVALID_INPUT", envelope
        assert "canonical" in envelope["message"]

    def test_no_canonical_identity_refuses_with_exit_1(
        self, tmp_path, capfd, monkeypatch
    ):
        """A detected BASENAME is not a target; the command refuses."""
        store = tmp_path / "rekey-noid.db"
        _make_store(store)
        monkeypatch.setattr(
            PACTMemory,
            "_detect_project_identity_with_legacy",
            staticmethod(
                lambda: _DetectedIdentity(_LEGACY, "basename", _LEGACY, None, None)
            ),
        )
        with pytest.raises(SystemExit) as refused:
            main([
                "project-id", "rekey",
                "--from", "old-bucket",
                "--apply",
                "--db-path", str(store),
            ])
        assert refused.value.code == 1, refused.value.code
        envelope = json.loads(capfd.readouterr().err)
        assert envelope["error"] == "PROJECT_IDENTITY_UNRESOLVED", envelope


class TestRenderedRekeyCommandIsQuoted:
    """A bucket id is store-influenced, so it is never rendered raw."""

    def test_a_hostile_bucket_id_round_trips_through_the_rendered_command(
        self, tmp_path
    ):
        store = tmp_path / "candidates.db"
        hostile = "Legacy; rm -rf /tmp/x $(id)"
        command = memory_api.render_rekey_command(hostile, _TARGET, db_path=store)
        # The rendered command must be RUNNABLE (interpreter + absolute
        # script path, because no `pact-memory` executable exists) and survive
        # shlex parsing as ONE `--from` argument, against THIS store.
        _assert_rekey_argv(shlex.split(command), hostile, store)
        # And it must not contain the raw id as an UNQUOTED argument.
        assert f" --from={hostile}" not in command


class TestSaveEnvelopeDisclosesTheCandidate:
    """The save envelope carries the candidate's size and the literal command."""

    def test_the_legacy_scope_carries_counts_and_the_command(
        self, tmp_path, monkeypatch
    ):
        store = tmp_path / "envelope.db"
        _make_store(store)
        _seed(store, _LEGACY, "b" * 32, path="relative/linked.py")
        monkeypatch.setattr(
            PACTMemory,
            "_detect_project_identity_with_legacy",
            staticmethod(
                lambda: _DetectedIdentity(
                    "host/owner/repo", "canonical", _LEGACY, None, tmp_path / "repo"
                )
            ),
        )
        with patch("scripts.memory_api._ensure_ready"):
            memory = PACTMemory(session_id="s", db_path=store)
            memory.save({"context": "envelope"}, sync_to_claude=False)

        scope = memory.last_project_scope
        assert scope is not None
        legacy = scope["legacy_scope"]
        assert legacy["candidate"] == _LEGACY
        assert legacy["memory_count"] == 1, legacy
        # DISTINCT PATHS, via `count_project_file_paths`, not file rows.
        assert legacy["file_paths"] == 1, legacy
        _assert_rekey_argv(shlex.split(legacy["rekey"]), _LEGACY, store)
        assert legacy["canonical_count"] == 0, (
            "the disclosure exists because the canonical bucket was empty"
        )


class TestOverrideReadIsBounded:
    """A huge override file is classified without being allocated whole."""

    def test_an_oversized_file_reads_as_too_long(self, tmp_path):
        common = tmp_path / "common"
        common.mkdir()
        (common / "pact-project-id").write_bytes(b"a" * 8192)
        sizes = []
        real_open = open

        class _Unbounded(Exception):
            pass

        class _Recording:
            def __init__(self, handle):
                self._handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return self._handle.__exit__(*exc)

            def read(self, size=-1):
                if size is None or size < 0:
                    raise _Unbounded("the override file was read whole")
                sizes.append(size)
                return self._handle.read(size)

        def recording_open(*args, **kwargs):
            return _Recording(real_open(*args, **kwargs))

        with patch.object(project_identity, "open", recording_open, create=True):
            read = project_identity.read_override(common)
        assert read.value is None
        assert read.reason == "too_long"
        assert sizes == [project_identity._MAX_OVERRIDE_BYTES + 1], sizes

    def test_a_usable_file_still_reads(self, tmp_path):
        """Positive control: the bound must not break the ordinary file."""
        common = tmp_path / "common"
        common.mkdir()
        (common / "pact-project-id").write_text("host/Owner/Repo\n", encoding="utf-8")
        read = project_identity.read_override(common)
        assert read.value == "host/Owner/Repo"
        assert read.reason is None

class TestTheExclusionWarningRendersNoCommand:
    """The exclusion warning hands the reader no command to paste.

    A bucket id is store-influenced. Where the bucket's rows lie in another
    checkout no move is offered from here, so the warning holds no
    `project-id rekey` text and no `--from` at all, whatever the id holds
    (here one with a `;` in it): there is nothing to quote.
    """

    def test_the_exclusion_warning_renders_no_command(
        self, tmp_path, monkeypatch, caplog
    ):
        import logging

        from scripts import memory_api as memory_api_module

        hostile = "Legacy; echo PWNED"
        store = tmp_path / "excluded.db"
        _make_store(store)
        # An EXISTING file row in another checkout and nothing under the
        # identity root: the verdict excludes the bucket, which is what emits
        # the warning.
        from fixtures.identity_git import make_repo

        # Named like the bucket: a checkout with another name only
        # cross-references it.
        rival = make_repo(tmp_path / "elsewhere" / hostile)
        (rival / "f.py").write_text("x\n")
        _seed(store, hostile, "c" * 32, path=str(rival / "f.py"))

        monkeypatch.setattr(
            PACTMemory,
            "_detect_project_identity_with_legacy",
            staticmethod(
                lambda: _DetectedIdentity(
                    "host/owner/repo", "canonical", hostile, None, tmp_path / "repo"
                )
            ),
        )
        memory_api_module._EXCLUSION_WARNED.clear()
        memory = PACTMemory(session_id="s", db_path=store)
        with caplog.at_level(logging.WARNING):
            memory._read_project_scopes()

        text = caplog.text
        # The rows lie in another checkout, so the warning hands the reader no
        # command to paste here.
        assert "legacy project bucket" in text, text
        assert "project-id rekey" not in text and "--from" not in text, text
        assert memory._legacy_scope_state["rekey"] is None


class TestSuppliedIdentityDoesNotWiden:
    """A supplied id has no legacy candidate, so there is no gate root.

    PINNED, not coded around: the accessor returns the one-element scope and
    leaves the disclosure state unset.
    """

    def test_a_supplied_id_is_a_one_element_scope(self, tmp_path):
        store = tmp_path / "supplied.db"
        _make_store(store)
        memory = PACTMemory(project_id="supplied.example.com/me/x", db_path=store)
        assert memory._read_project_scopes() == ("supplied.example.com/me/x",)
        assert memory._legacy_scope_state is None


class TestEveryRenderSurfaceUsesTheHelper:
    """STRUCTURAL PIN: a sentinel in, the sentinel out, on five runtime
    surfaces; a source census for every other one.

    A hostile-id round-trip per surface cannot catch a future bypass: four
    spellings of a correct string all pass. Replacing the helper with a
    sentinel can, because a surface that hand-rolls the join renders the real
    command and the assertion reddens. The surfaces not driven here (the
    refusal's partial move, the list envelope's earlier ids) are covered by
    `test_no_memory_script_builds_a_rekey_command_by_hand`.
    """

    def test_no_memory_script_builds_a_rekey_command_by_hand(self):
        """RED WHEN a memory script outside `render_rekey_command` writes a
        rekey command itself: a string holding `project-id rekey` followed by
        a flag, or an argv list holding "rekey". Docstrings, and prose that
        shows the shape with a placeholder id, are not commands."""
        found, scanned, anchors = _rekey_command_census(_SCRIPTS_DIR)
        # Controls: the scripts were read and they name the verb, so a moved
        # or renamed directory cannot pass as one holding no command.
        assert scanned >= 10, scanned
        assert anchors >= 5, "no script string names `project-id rekey`: the census read no text"
        assert found == []

    @pytest.mark.parametrize("source, rolled", [
        ("def f(b):\n    return f'python3 cli.py project-id rekey --from={b}'\n", True),
        ("def f(b):\n    return ['python3', 'cli.py', 'project-id', 'rekey', '--from', b]\n", True),
        ("def render_rekey_command(b):\n    return ['project-id', 'rekey', b]\n", False),
        ("def f():\n    return {'rekey': None}\n", False),
        ("def f():\n    '''Run project-id rekey --from=X.'''\n", False),
        ("def f():\n    return 'no command: `project-id rekey` refuses it'\n", False),
        ("def f():\n    return 'preview `project-id rekey --from=FOLDER_NAME --to=x`'\n", False),
        ("def f(b):\n    return 'project-id rekey --from=' + b\n", True),
        ("def f(flag, b):\n    return f'python3 cli.py project-id rekey {flag}={b}'\n", True),
        ("def f(flag, b):\n    return 'python3 cli.py project-id rekey %s=%s' % (flag, b)\n", True),
        ("def f(b):\n    return 'python3 cli.py project-id rekey ' + b\n", True),
        ("def f(argv):\n    argv.append('rekey')\n    return argv\n", True),
        ("def f():\n    return 'run `project-id rekey --from=PROD --to=x`'\n", True),
        ("def f():\n    return 'preview `project-id rekey --from=BUCKET --to=x`'\n", False),
        ("def f():\n    return 'preview `project-id rekey --from=<id> --to=x`'\n", False),
    ])
    def test_the_census_sees_a_hand_rolled_command(self, tmp_path, source, rolled):
        """Control rows for the census: a command built in an f-string, by
        concatenation or formatting (its flag formatted in too), in an argv
        list or by appending the verb, and one naming an upper-case bucket,
        is found; the helper itself, a dict key, a docstring, prose naming
        the verb and prose with a placeholder id are not."""
        (tmp_path / "m.py").write_text(source, encoding="utf-8")
        assert bool(_hand_rolled_rekey_commands(tmp_path)) is rolled

    def test_a_sentinel_reaches_every_render_surface(
        self, tmp_path, monkeypatch, caplog, capfd
    ):
        import logging

        from scripts import cli as cli_module
        from scripts import memory_api as memory_api_module

        sentinel = "SENTINEL-REKEY-COMMAND"
        # Every call site may pass `db_path=`/`prog=`, so the stub accepts
        # keywords; a stub that took only the id would fail on the surfaces
        # that carry the store and redden for the wrong reason.
        monkeypatch.setattr(
            memory_api_module,
            "render_rekey_command",
            lambda _from, _to, **_kw: sentinel,
        )
        # `cli` imported the name into its own namespace, so the CLI surfaces
        # need their reference patched too.
        monkeypatch.setattr(
            cli_module, "render_rekey_command", lambda _from, _to, **_kw: sentinel
        )

        hostile = "Legacy; echo PWNED"
        store = tmp_path / "surfaces.db"
        _make_store(store)
        # A RELATIVE file row and no recorded session: the bucket is UNPROVEN,
        # the state that renders a command on every surface.
        _seed(store, hostile, "d" * 32, path="relative/f.py")
        monkeypatch.setattr(
            PACTMemory,
            "_detect_project_identity_with_legacy",
            staticmethod(
                lambda: _DetectedIdentity(
                    "host/owner/repo", "canonical", hostile, None, tmp_path / "repo"
                )
            ),
        )

        def _run(argv):
            with pytest.raises(SystemExit) as excinfo:
                main(argv)
            captured = capfd.readouterr()
            text = captured.out.strip() or captured.err.strip()
            return excinfo.value.code, json.loads(text)

        memory_api_module._UNPROVEN_WARNED.clear()
        memory = PACTMemory(session_id="s", db_path=store)

        # SITE 3 — the unproven warning (memory_api.py's state render).
        with caplog.at_level(logging.WARNING):
            memory._read_project_scopes()
        assert sentinel in caplog.text, (
            "the unproven warning bypassed the shared render helper"
        )

        # SITE 1 — the candidate list, driven through BOTH commands that
        # render it rather than by calling the helper's consumer directly.
        # A regression that hand-rolls the list inside `show` or inside
        # `rekey --candidates` would pass a direct `_project_candidates()`
        # assertion and reddens here.
        code, payload = _run(["project-id", "show", "--db-path", str(store)])
        assert code == 0
        assert [entry["rekey"] for entry in payload["result"]["candidates"]] == [
            sentinel
        ], "the show surface bypassed the shared render helper"
        code, payload = _run(
            ["project-id", "rekey", "--candidates", "--db-path", str(store)]
        )
        assert code == 0
        assert [entry["rekey"] for entry in payload["result"]["candidates"]] == [
            sentinel
        ], "the rekey --candidates surface bypassed the shared render helper"

        # SITE 4 — the save envelope.
        with patch("scripts.memory_api._ensure_ready"):
            memory.save({"context": "surface"}, sync_to_claude=False)
        legacy = memory.last_project_scope["legacy_scope"]
        assert legacy["rekey"] == sentinel, (
            "the save envelope bypassed the shared render helper"
        )

        # SITE 2 — the status envelope.
        with patch("scripts.memory_api._ensure_ready"):
            status = memory.get_status()
        rekeys = [
            entry["rekey"] for entry in status["project_candidates"]
            if entry["relation"] == "legacy_candidate"
        ]
        assert rekeys == [sentinel], (
            f"the status envelope bypassed the shared render helper: {rekeys!r}"
        )

        # SITE 5 — the CLI examples, a separate render call in build_parser.
        assert sentinel in cli_module.build_parser().format_help(), (
            "the CLI examples bypassed the shared render helper"
        )

    def test_the_save_envelope_quotes_a_hostile_bucket_id(
        self, tmp_path, monkeypatch
    ):
        """The RENDERING arm beside the sentinel's MECHANISM arm.

        The sentinel above proves every surface calls the helper; it is
        identity under quoting, so it cannot catch the helper itself losing
        the quotes. This arm seeds a hostile bucket id and requires the save
        envelope's command to survive `shlex.split` as ONE `--from`
        argument.
        """
        hostile = "Legacy; echo PWNED"
        store = tmp_path / "hostile-save.db"
        _make_store(store)
        _seed(store, hostile, "e" * 32, path="relative/linked.py")
        monkeypatch.setattr(
            PACTMemory,
            "_detect_project_identity_with_legacy",
            staticmethod(
                lambda: _DetectedIdentity(
                    "host/owner/repo", "canonical", hostile, None, tmp_path / "repo"
                )
            ),
        )

        with patch("scripts.memory_api._ensure_ready"):
            memory = PACTMemory(session_id="s", db_path=store)
            memory.save({"context": "hostile envelope"}, sync_to_claude=False)

        legacy = memory.last_project_scope["legacy_scope"]
        assert legacy["candidate"] == hostile
        _assert_rekey_argv(shlex.split(legacy["rekey"]), hostile, store)
        assert f" --from={hostile}" not in legacy["rekey"], (
            "the save envelope rendered the store-influenced id unquoted"
        )


class TestDeclaredRungDisclosesAnOperatorPin:
    """A pin that decides a DECLARED rung must disclose as `override file`.

    Reporting the declaration label tells a reader the environment chose the
    id, when in fact a human did.
    """

    def test_a_declared_repo_pinned_by_override_reports_override_file(
        self, tmp_path, monkeypatch
    ):
        repo = tmp_path / "repo"
        common = repo / ".git"
        common.mkdir(parents=True)
        (common / "pact-project-id").write_text(
            "operator/pinned-id\n", encoding="utf-8"
        )
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
        # Only a lookup that names the declared folder is answered. One with
        # no start is the process-repository rung, which answers nothing
        # here, so a declared rung that fell through could not read the same
        # pin from there and pass for it.
        asked = []

        def common_dir(start=None, *_a, **_k):
            asked.append(start)
            return None if start is None else common

        monkeypatch.setattr("scripts.memory_api.main_repo_common_dir", common_dir)
        monkeypatch.setattr(
            "scripts.memory_api.main_repo_root",
            lambda start=None, *_a, **_k: None if start is None else repo,
        )

        detected = PACTMemory._detect_project_identity_with_legacy()

        assert [start for start in asked if start is not None], asked  # control: the declared folder was asked
        assert detected.project_id == "operator/pinned-id"
        assert detected.source == "override file", (
            f"the declaration label leaked instead of the pin: {detected.source!r}"
        )


class TestCwdRungDisclosesAnOperatorPin:
    """A pin that decides the CWD rung must disclose as `override file`.

    The declared-rung arm above binds the disclosure for a declared folder;
    this one binds it for the cwd. Both rungs take their label through one
    call (`_disclosed_source` in `_detect_project_identity_with_legacy`).
    RED WHEN that call passes the rung's own label (`"cwd"`) through for a
    repository an override file pins.
    """

    def test_a_cwd_repo_pinned_by_override_reports_override_file(
        self, tmp_path, monkeypatch
    ):
        repo = tmp_path / "repo"
        repo.mkdir()
        # A REAL repository with a REAL override file:
        # the arm's value is that a reviewer can read why the cwd rung won.
        subprocess.run(
            ["git", "init", "-q", "."],
            cwd=str(repo),
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        common = repo / ".git"
        (common / "pact-project-id").write_text(
            "operator/cwd-pinned\n", encoding="utf-8"
        )
        # THE PROCESS CWD MOVES OUT OF THE MARKER TREE. The git rung now
        # DECLINES when the process cwd carries a `.git` marker git cannot
        # answer for, so leaving the cwd on this repo would make Strategy 3
        # unreachable by construction. The walk is pinned to the repo (its
        # subject here is the disclosure, not the walk), and the explicit
        # cwd-root lookup below still runs git for real.
        plain = tmp_path / "plain-cwd"
        plain.mkdir()
        monkeypatch.chdir(plain)
        monkeypatch.setattr(
            PACTMemory, "_find_project_root", staticmethod(lambda start, skipped_git=frozenset(): repo.resolve())
        )
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
        # NEUTRALISE THE HIGHER RUNGS so the cwd walk is the one that answers:
        # no session record and no user-scope setting. The PROCESS-repo
        # (Strategy 0) lookup must also fail, because a real repo at the
        # process cwd would otherwise read this pin FIRST and the cwd rung
        # would be unreachable by construction. Only the no-start call is
        # neutralised; the explicit cwd-root lookup below runs git for real.
        monkeypatch.setattr(
            "scripts.memory_api.get_project_dir_from_session_record", lambda: ""
        )
        monkeypatch.setattr(
            "scripts.memory_api.read_user_setting", lambda *a, **k: None
        )

        real_common_dir = memory_api.main_repo_common_dir

        def _process_repo_must_not_answer(start=None):
            return None if start is None else real_common_dir(start)

        monkeypatch.setattr(
            "scripts.memory_api.main_repo_common_dir",
            _process_repo_must_not_answer,
        )

        # POSITIVE PROOF OF THE RUNG: the explicit cwd-root lookup resolves
        # the REAL `.git`, so the source assertion cannot be satisfied by a
        # mocked common dir. (The walk itself is stubbed above to land on this
        # repo, so it is not checked here.)
        assert memory_api.main_repo_common_dir(str(repo)) == common.resolve()

        detected = PACTMemory._detect_project_identity_with_legacy()

        assert detected.project_id == "operator/cwd-pinned"
        assert detected.source == "override file", (
            f"the cwd label leaked instead of the pin: {detected.source!r}"
        )
