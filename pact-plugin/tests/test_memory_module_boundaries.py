"""
Location: pact-plugin/tests/test_memory_module_boundaries.py
Summary: Pins the pact-memory module import boundaries with an AST scan: the
store layer (database.py) never imports the identity canonicaliser
(project_identity.py), and the canonicaliser never imports the API layer
(memory_api.py). Function-level (lazy) imports count, because a lazy import
crosses the boundary exactly as a top-level one does, and so does a call of
`importlib.import_module` or `__import__` with the name written out. A name
computed at run time (`import_module(prefix + name)`) is not read.
Used by: the test suite; no production code imports it.

database.py's pre-existing lazy import of memory_api (the CLAUDE.md sync
helper) is outside both rules and is not checked here.

The scan reads each module's own import statements only. At runtime,
importing `scripts.database` runs the package `__init__`, which loads
every module, project_identity and memory_api included; that load is not
what these rules govern.
"""

import ast
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "pact-memory" / "scripts"


def imported_modules(source: str) -> set:
    """Every module name `source` imports, at any depth, as the last dotted
    part: `from .project_identity import x`, `from scripts.project_identity
    import x`, `import project_identity`, `from . import project_identity`
    and `from scripts import project_identity` all give `project_identity`.
    A from-import's imported names are kept too, since any of them may be a
    submodule; that can only add names. A call of `import_module` or
    `__import__`, under any qualifier, gives the name its first argument
    writes out as a string; any other argument gives nothing."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name.rsplit(".", 1)[-1] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module.rsplit(".", 1)[-1])
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Call) and node.args:
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            first = node.args[0]
            if (
                called in ("import_module", "__import__")
                and isinstance(first, ast.Constant) and isinstance(first.value, str)
            ):
                names.add(first.value.rsplit(".", 1)[-1])
    return names


@pytest.mark.parametrize(
    "importer, forbidden",
    [
        ("database.py", "project_identity"),
        ("project_identity.py", "memory_api"),
    ],
)
def test_module_does_not_import_across_its_boundary(importer, forbidden):
    # POSITIVE CONTROL: the forbidden module exists under that name, so a
    # rename turns this red instead of leaving a boundary on a name nothing
    # could import.
    assert (_SCRIPTS / f"{forbidden}.py").is_file(), forbidden
    found = imported_modules((_SCRIPTS / importer).read_text(encoding="utf-8"))
    assert forbidden not in found, (
        f"{importer} imports {forbidden}; import the helper from its own "
        "layer (shared.git_helpers for git file readers) instead"
    )


@pytest.mark.parametrize(
    "source",
    [
        "from .project_identity import gitfile_target\n",
        "def f():\n    from .project_identity import read_git_file\n",
        "from scripts.project_identity import x\n",
        "import project_identity\n",
        "from . import project_identity\n",
        "def f():\n    import scripts.project_identity as p\n",
        "from scripts import project_identity\n",
        "def f():\n    from scripts import config, project_identity as p\n",
        "import importlib\nm = importlib.import_module('scripts.project_identity')\n",
        "from importlib import import_module\nm = import_module('.project_identity', 'scripts')\n",
        "def f():\n    return __import__('project_identity')\n",
    ],
)
def test_scanner_finds_every_import_form(source):
    """Positive control: each spelling of the import, top-level or lazy, is
    found, so a clean answer above is a scan that could have fired."""
    assert "project_identity" in imported_modules(source)


def test_scanner_does_not_read_a_computed_name():
    """The stated limit: a module named by an expression is not found."""
    source = "import importlib\nm = importlib.import_module('scripts.' + 'project_identity')\n"
    assert "project_identity" not in imported_modules(source)


def test_scanner_reads_the_real_files():
    """Positive control on the real inputs: a module each file is known to
    import is found."""
    assert "config" in imported_modules((_SCRIPTS / "database.py").read_text(encoding="utf-8"))
    assert "contextvars" in imported_modules(
        (_SCRIPTS / "project_identity.py").read_text(encoding="utf-8")
    )


# The exact-text pins this module keeps: a function here that reads Python
# source or a docstring and looks a literal up in it must be listed with why
# a behaviour check cannot stand in for it.
_KEPT_TEXT_PINS = {
    "test_scanner_reads_the_real_files": (
        "no wording is pinned: the lookup is in the set of module names the scanner returns for the real "
        "file, a control that the scanner reads it"
    ),
}

def test_each_kept_text_pin_names_a_pin_here():
    """Every function here that pins Python source or docstring text is in
    `_KEPT_TEXT_PINS` with a reason, and every function listed there still
    pins it."""
    import sys

    from fixtures.code_readers import kept_pin_mismatch

    assert kept_pin_mismatch(sys.modules[__name__], _KEPT_TEXT_PINS) == {"unlisted": [], "stale": []}
