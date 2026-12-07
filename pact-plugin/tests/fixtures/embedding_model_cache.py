"""The cold-cache check behind the `requires_embedding_backend` marker.

Consumed by tests/conftest.py `pytest_runtest_setup`. A test carrying the
marker embeds with the real model, read from the local HuggingFace cache.
With that cache cold each such test either downloads the model in the middle
of the run or fails on whatever it asserted first, and how many do which
depends on the order the workers reach them.

So the cache is read once per process, before the first marked test runs.
Cold: that test is refused at setup with the command that warms the cache,
which pytest counts as one error, and the marked tests after it in the same
process are skipped with a reason naming it. The run is red either way; the
skips keep one cause from printing as a dozen unrelated assertion failures.
The refusal is at setup because a marked test's fixtures embed too. Under xdist each worker that reaches a marked
test reports once.

Per the thin-conftest rule this is a direct-import helper, not a fixture.
"""

import pytest

MARKER = "requires_embedding_backend"

# The Python the warm command runs: the load the CI workflows make before the
# suite, with the model named in full so it runs from any directory.
_WARM_BODY = (
    "from model2vec import StaticModel; "
    "StaticModel.from_pretrained({model!r}).encode(['warm the cache'])"
)

_cached = []  # the one reading of the cache, made by the first marked test
_reported_by = []  # the test that was refused with the warm command


def warm_command() -> str:
    """The shell command that loads the model the embedding service loads,
    which fills the cache."""
    from scripts.embeddings import MODEL_NAME

    return f'python3 -c "{_WARM_BODY.format(model=MODEL_NAME)}"'


def model_is_cached() -> bool:
    """Whether the cache holds the model the embedding service loads, asked
    of the function that service resolves its snapshot with."""
    from scripts.embeddings import MODEL_NAME, _cache_snapshot_for

    return _cache_snapshot_for(MODEL_NAME) is not None


def refuse_a_cold_cache(nodeid: str) -> None:
    if not _cached:
        _cached.append(model_is_cached())
    if _cached[0]:
        return
    if _reported_by:
        pytest.skip(
            f"the embedding model cache is cold: {_reported_by[0]} reports "
            "the command that warms it"
        )
    _reported_by.append(nodeid)
    pytest.fail(
        "the embedding model is not in the local cache, and this test embeds "
        "with it. Warm the cache once:\n"
        f"  {warm_command()}\n"
        f"The other `{MARKER}` tests of this process are skipped.",
        pytrace=False,
    )
