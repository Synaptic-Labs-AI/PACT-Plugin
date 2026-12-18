"""
Location: pact-plugin/tests/test_readme_test_citations.py
Summary: Every test the README's "Host contract: handoff emit deferral"
section cites resolves to a test that exists, so renaming or deleting a cited
test fails here instead of leaving the contract pointing at nothing.
"""

import ast
import re
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
README = PLUGIN / "README.md"
HEADING = "## Host contract: handoff emit deferral"

# The section defines its own abbreviations: (`cov` = `tests/test_x.py`, ...).
_ABBREV = re.compile(r"`(\w+)` = `(tests/test_\w+\.py)`")
_CITATION = re.compile(r"(?<![\w/.])(tests/test_\w+\.py|\w+)((?:::\w+)+)")


def _section() -> str:
    text = README.read_text(encoding="utf-8")
    start = text.index(HEADING)
    end = text.find("\n## ", start + len(HEADING))
    return text[start:] if end == -1 else text[start:end]


def _citations() -> list[tuple[str, tuple[str, ...]]]:
    section = _section()
    abbrev = dict(_ABBREV.findall(section))
    found = []
    for prefix, chain in _CITATION.findall(section):
        if not prefix.startswith("tests/"):
            if prefix not in abbrev:
                continue
            prefix = abbrev[prefix]
        found.append((prefix, tuple(chain.strip(":").split("::"))))
    return found


def _resolves(path: str, names: tuple[str, ...]) -> bool:
    module = PLUGIN / path
    if not module.is_file():
        return False
    scope = ast.parse(module.read_text(encoding="utf-8")).body
    for name in names[:-1]:
        classes = [n for n in scope if isinstance(n, ast.ClassDef) and n.name == name]
        if not classes:
            return False
        scope = classes[0].body
    return any(
        isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == names[-1]
        for n in scope
    )


def test_the_section_defines_its_abbreviations_and_cites_tests():
    """A positive control: the parser finds the abbreviation map and the
    citations, so an empty parse cannot pass the check below."""
    assert {"cov", "nc", "te", "wp"} <= set(dict(_ABBREV.findall(_section())))
    assert len(_citations()) >= 50


@pytest.mark.parametrize(
    "path, names", sorted(set(_citations())),
    ids=lambda value: value if isinstance(value, str) else "::".join(value),
)
def test_every_cited_test_exists(path, names):
    assert _resolves(path, names), f"{path}::{'::'.join(names)} is cited but not defined"
