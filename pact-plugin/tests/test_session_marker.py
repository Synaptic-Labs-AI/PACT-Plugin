"""
Location: pact-plugin/tests/test_session_marker.py
Summary: Pins that fixtures/session_marker.py names the same embedding marker
         path that memory_init composes, so the fixture's cleanup removes the
         file memory_init writes.
Used by: the suite.
"""
import uuid
from unittest.mock import patch

from fixtures.session_marker import embedding_marker


def test_the_fixture_names_the_marker_memory_init_writes():
    from scripts.memory_init import _get_embedding_attempted_path

    # Only [0-9a-z-], as the fixture's callers build, so the sanitiser keeps it.
    session_id = f"marker-pin-{uuid.uuid4().hex}"
    with patch("scripts.memory_init.get_session_id_from_context_file",
               return_value=session_id):
        assert _get_embedding_attempted_path() == embedding_marker(session_id)


# Imported at collection, before any test's fixture runs, as a test module
# that uses the bare name would be: its directory is bound from the
# session-wide value then.
import memory_init as _bare_memory_init  # noqa: E402


def test_the_bare_module_writes_where_the_importer_guard_looks():
    """The bare `memory_init` writes its markers in the directory the
    importer-id guard reads (`scripts.memory_init._MARKER_DIR`). RED WHEN
    the suite confines only the package module, so a marker the bare module
    writes under an importer id escapes the guard."""
    from scripts import memory_init

    assert _bare_memory_init is not memory_init, "control: two module objects"
    assert _bare_memory_init._MARKER_DIR == memory_init._MARKER_DIR
