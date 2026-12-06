"""
Embedding Catch-up Module

Location: pact-plugin/skills/pact-memory/scripts/embedding_catchup.py

Summary: Handles background embedding recovery for memories that failed to
embed at save time. Provides functions to find unembedded memories and
process them serially with RAM pressure awareness.

Used by:
- session_init.py: Calls embed_pending_memories() on session start
- memory_api.py: May use for manual catch-up operations
"""

from __future__ import annotations

import logging
import os
import platform
import struct
import subprocess
from contextlib import nullcontext
from pathlib import Path
from typing import Any, List, Optional

# Configure logging
logger = logging.getLogger(__name__)

from .config import catchup_projects_bound, read_only_scope, read_only_scope_active
from .database import (
    db_connection,
    ensure_initialized,
    get_memory,
    load_sqlite_vec,
    SQLITE_EXTENSIONS_ENABLED,
)
from .embeddings import (
    generate_embedding,
    generate_embedding_text,
    MIN_CATCHUP_RAM_MB,
)


def get_available_ram_mb() -> float:
    """
    Get available RAM in MB.

    Uses psutil if available, otherwise falls back to platform-specific methods.

    Returns:
        Available RAM in megabytes, or -1.0 if unable to determine.
    """
    # Try psutil first (most reliable)
    try:
        import psutil
        return psutil.virtual_memory().available / (1024 * 1024)
    except ImportError:
        pass

    # Fallback for macOS: use vm_stat
    if platform.system() == "Darwin":
        try:
            result = subprocess.run(
                ["vm_stat"],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0:
                # Parse vm_stat output
                # Count free + speculative + inactive pages as available.
                # Inactive pages are reclaimable by the OS on demand.
                lines = result.stdout.strip().split("\n")
                page_size = 4096  # Default page size on macOS
                free_pages = 0
                speculative_pages = 0
                inactive_pages = 0

                for line in lines:
                    if "page size of" in line:
                        # Extract page size from first line
                        parts = line.split()
                        for i, part in enumerate(parts):
                            if part == "of":
                                try:
                                    page_size = int(parts[i + 1])
                                except (IndexError, ValueError):
                                    pass
                    elif "Pages free:" in line:
                        try:
                            free_pages = int(line.split(":")[1].strip().rstrip("."))
                        except (ValueError, IndexError):
                            pass
                    elif "Pages speculative:" in line:
                        try:
                            speculative_pages = int(line.split(":")[1].strip().rstrip("."))
                        except (ValueError, IndexError):
                            pass
                    elif "Pages inactive:" in line:
                        try:
                            inactive_pages = int(line.split(":")[1].strip().rstrip("."))
                        except (ValueError, IndexError):
                            pass

                free_bytes = (free_pages + speculative_pages + inactive_pages) * page_size
                return free_bytes / (1024 * 1024)
        except (subprocess.TimeoutExpired, OSError):
            pass

    # Fallback for Linux: read /proc/meminfo
    if platform.system() == "Linux":
        try:
            with open("/proc/meminfo", "r") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        # Value is in kB
                        kb = int(line.split()[1])
                        return kb / 1024
        except (IOError, ValueError, IndexError):
            pass

    # Unable to determine
    return -1.0


class UnembeddedResult(list):
    """The IDs needing embedding, and WHETHER THE QUESTION WAS ANSWERABLE.

    This is a `list`, so every existing use is unchanged: iteration, `len`,
    truthiness, indexing, and a test that patches this function with a plain
    `[]` all keep working. `.reason` is the channel a bare list could not carry.

    THE DEFECT IT CLOSES. Three of this function's four exits return no IDs
    because it COULD NOT LOOK, and one returns none because there are none. All
    four used to be an indistinguishable `[]`, and the caller reads empty as
    nothing-to-do -- so in the degraded state, which is the exact condition the
    recovery sweep exists for, the sweep reported nothing to do precisely when
    it could do nothing.

    SAME SHAPE AS `SyncResult`, DELIBERATELY, AND NOT THE OTHER SIBLING. The
    `_store_embedding` convention returns None-or-value, which here would mean
    None-or-list and would break every caller that iterates. Preserving what
    callers already rely on and adding discrimination beside it is the whole
    pattern; changing the shape they rely on is not.
    """

    # ANSWERED is the only reason for which an empty result means "nothing to do".
    ANSWERED = "answered"
    NO_EXTENSIONS = "extensions_unavailable"
    NO_VECTOR_TABLE = "vector_table_missing"
    QUERY_FAILED = "query_failed"

    def __init__(self, ids=(), reason: str = ANSWERED) -> None:
        super().__init__(ids)
        self.reason = reason

    @property
    def answerable(self) -> bool:
        """True when the emptiness of this list is INFORMATION rather than a gap."""
        return self.reason == self.ANSWERED

    def __repr__(self) -> str:
        return f"UnembeddedResult({list(self)!r}, reason={self.reason!r})"


def get_unembedded_memories(
    project_id: Optional[str] = None,
    limit: int = 50
) -> "UnembeddedResult":
    """
    Find memory IDs that exist in memories table but not in vec_memories.

    These are memories that were saved but embedding generation failed or
    was not available at save time.

    Args:
        project_id: Optional project filter.
        limit: Maximum number of IDs to return.

    Returns:
        An `UnembeddedResult` -- a list of memory_ids that need embedding, plus
        `.reason` saying whether the question could be answered at all.

        AN EMPTY RESULT DOES NOT MEAN THERE IS NOTHING TO DO. It means that
        only when `.reason` is `answered`. The other three reasons report that
        this function could not look: the vector extension is unavailable, the
        vector table does not exist, or the query raised. Read `.answerable`
        before reading emptiness as an answer.
    """
    # Check if extensions are available - no point checking if we can't embed
    if not SQLITE_EXTENSIONS_ENABLED:
        logger.debug("SQLite extensions unavailable, skipping unembedded check")
        return UnembeddedResult(reason=UnembeddedResult.NO_EXTENSIONS)

    try:
        # ON AN EXISTING STORE THIS QUERY IS A READ, AND IT MUST WRITE NOTHING.
        # The integrity check runs only after this query finds work, so this
        # query is what a corrupt store meets first: under the read-only
        # scope `ensure_initialized` creates no vector table and runs no
        # migration. The embeddings that follow write only vector rows, and
        # only into a table that already exists: a read verb's initializer
        # runs this sweep only when that table exists at the current
        # dimension, and postpones it otherwise
        # (`memory_init._read_can_catch_up`). Outside the read scope,
        # `embed_single_memory` creates the table if it is missing. A store
        # with no `memories` table yet is a first use, and is still
        # initialised here as before.
        with db_connection() as conn:
            schema = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='memories'"
            ).fetchone()
            has_schema = schema is not None
            with read_only_scope() if has_schema else nullcontext():
                ensure_initialized(conn)

            # Check if vec_memories table exists
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='vec_memories'"
            )
            has_vector_table = cursor.fetchone() is not None
            try:
                import sqlite_vec
            except ImportError:
                sqlite_vec = None
            if sqlite_vec is None and not has_vector_table:
                # No table, and no extension to make one with.
                logger.debug("vec_memories table doesn't exist, skipping")
                return UnembeddedResult(
                    reason=UnembeddedResult.NO_VECTOR_TABLE
                )

            # Find memories without embeddings
            # THE JOIN MATCHES THE PARTITION, NOT JUST THE ID. A vector stored
            # under a DIFFERENT project is not this row's embedding: a re-key
            # that could not move it (embedding fault, or a process that
            # cannot open the vector table) leaves the old partition
            # populated, and an id-only join then reports the memory as
            # embedded forever. `IS` is null-safe on purpose so a legacy
            # NULL-project memory still joins its own NULL partition instead
            # of being reported unembedded on every sweep.
            query = """
                SELECT m.id
                FROM memories m
                LEFT JOIN vec_memories v
                    ON m.id = v.memory_id AND v.project_id IS m.project_id
                WHERE v.memory_id IS NULL
            """
            if has_vector_table:
                # A vec0 virtual table: the read needs the extension that
                # `_init_vector_table` loads on a writing connection.
                if sqlite_vec is not None:
                    load_sqlite_vec(conn)
            else:
                # No vector table yet: every memory is unembedded.
                query = "SELECT m.id FROM memories m WHERE 1"
            params: List[Any] = []

            # A MEMORY WITH NO TEXT IS NOT PENDING: it never gets a vector, so
            # listing it would put it ahead of every later memory forever.
            query += _has_text_clause(schema[0] if schema else None)
            if project_id is not None:
                query += " AND m.project_id = ?"
                params.append(project_id)
            # A read's catch-up embeds only the projects that read covers.
            scope = catchup_projects_bound()
            if scope is not None:
                if not scope:
                    return UnembeddedResult()
                query += f" AND m.project_id IN ({', '.join('?' for _ in scope)})"
                params.extend(scope)

            query += " ORDER BY m.created_at ASC LIMIT ?"
            params.append(limit)

            cursor = conn.execute(query, params)
            rows = cursor.fetchall()

            # The ONLY exit whose emptiness is an answer.
            return UnembeddedResult(row[0] for row in rows)

    except Exception as e:
        logger.debug(f"Error getting unembedded memories: {e}")
        return UnembeddedResult(reason=UnembeddedResult.QUERY_FAILED)


# The columns `MemoryObject.get_searchable_text` draws embedding text from.
# The last three list columns were added by a migration, which a read does
# not run, so an older store may lack them.
_TEXT_COLUMNS = ("context", "goal")
_LIST_TEXT_COLUMNS = ("active_tasks", "lessons_learned", "decisions", "entities")
_MIGRATED_LIST_TEXT_COLUMNS = (
    "reasoning_chains", "agreements_reached", "disagreements_resolved",
)


def _has_text_clause(schema_sql: Optional[str]) -> str:
    """SQL keeping only memories that may hold text to embed: a non-empty
    context or goal, or a list column that is not empty. `schema_sql` is the
    stored CREATE TABLE text of `memories`; a migrated column is named only
    when that text holds it (None: a store about to be created, which gets
    them all). Whitespace alone is not text. A list column is judged only by
    being empty or not: one whose items yield no text is still listed here,
    and `embed_pending_memories` steps over it."""
    lists = _LIST_TEXT_COLUMNS + tuple(
        column for column in _MIGRATED_LIST_TEXT_COLUMNS
        if schema_sql is None or column in str(schema_sql)
    )
    tests = [
        f"trim(coalesce(m.{column}, ''), char(9, 10, 13, 32)) != ''"
        for column in _TEXT_COLUMNS
    ]
    tests += [f"coalesce(m.{column}, '') NOT IN ('', '[]', 'null')" for column in lists]
    return f" AND ({' OR '.join(tests)})"


def _has_vector_table(conn: Any) -> bool:
    """Whether the store has its vector table. Asked before the housekeeping
    that reads it, which runs on every pass: a store with no vector table has
    nothing to move or remove, and asking it anyway raised on each pass."""
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vec_memories'"
    ).fetchone() is not None


def _move_stranded_vectors(project_id: Optional[str] = None) -> int:
    """Move each vector stored under a project id other than its memory's to
    the memory's id, with the SAME stored blob: no model runs and no batch
    size applies. Covers `project_id` when given and the projects a read
    covers, as the pending query does. A store that fails its integrity
    check is not written. Returns how many moved; a failure moves none
    (nothing is committed) and never raises."""
    moved = 0
    try:
        with db_connection() as conn:
            if not _has_vector_table(conn):
                return 0
            load_sqlite_vec(conn)
            query = (
                "SELECT m.id, m.project_id FROM memories m "
                "JOIN vec_memories v ON v.memory_id = m.id "
                "WHERE v.project_id IS NOT m.project_id"
            )
            params: List[Any] = []
            if project_id is not None:
                query += " AND m.project_id = ?"
                params.append(project_id)
            scope = catchup_projects_bound()
            if scope is not None:
                if not scope:
                    return 0
                query += f" AND m.project_id IN ({', '.join('?' for _ in scope)})"
                params.extend(scope)
            stranded = conn.execute(query, params).fetchall()
            if not stranded or _store_integrity_fault() is not None:
                return 0
            for memory_id, project in stranded:
                vector = conn.execute(
                    "SELECT embedding FROM vec_memories WHERE memory_id = ?", (memory_id,)
                ).fetchone()
                if vector is None:
                    continue
                # A vec0 partition key cannot be updated in place.
                conn.execute("DELETE FROM vec_memories WHERE memory_id = ?", (memory_id,))
                conn.execute(
                    "INSERT INTO vec_memories (memory_id, project_id, embedding) VALUES (?, ?, ?)",
                    (memory_id, project, vector[0]),
                )
                moved += 1
            conn.commit()
    except Exception as exc:  # noqa: BLE001 - the model path still repairs them
        logger.debug(f"Stranded vectors not moved: {exc}")
        return 0
    return moved


def _vectors_without_memory(
    conn: Any, project_id: Optional[str], limit: int
) -> List[str]:
    """Ids of up to `limit` vector rows whose memory row is gone, in
    `project_id` when given and in the projects a read covers."""
    query = (
        "SELECT v.memory_id FROM vec_memories v "
        "LEFT JOIN memories m ON m.id = v.memory_id WHERE m.id IS NULL"
    )
    params: List[Any] = []
    if project_id is not None:
        query += " AND v.project_id = ?"
        params.append(project_id)
    scope = catchup_projects_bound()
    if scope is not None:
        if not scope:
            return []
        query += f" AND v.project_id IN ({', '.join('?' for _ in scope)})"
        params.extend(scope)
    return [row[0] for row in conn.execute(query + " LIMIT ?", (*params, limit))]


def _remove_vectors_without_memory(project_id: Optional[str], limit: int) -> int:
    """Remove up to `limit` vector rows whose memory row is gone (a delete
    made where the vector table could not be opened leaves one). No model
    runs. EACH REMOVAL RE-CHECKS IN ITS OWN STATEMENT that the memory is
    still absent, so a memory saved after the scan keeps its vector. A store
    that fails its integrity check is not written. Returns how many were
    removed; a failure removes none and never raises."""
    removed = 0
    try:
        with db_connection() as conn:
            if not _has_vector_table(conn):
                return 0
            load_sqlite_vec(conn)
            found = _vectors_without_memory(conn, project_id, limit)
            if not found or _store_integrity_fault() is not None:
                return 0
            for memory_id in found:
                removed += conn.execute(
                    "DELETE FROM vec_memories WHERE memory_id = ? "
                    "AND NOT EXISTS (SELECT 1 FROM memories WHERE id = ?)",
                    (memory_id, memory_id),
                ).rowcount
            conn.commit()
    except Exception as exc:  # noqa: BLE001 - housekeeping; the next pass retries
        logger.debug(f"Vectors without a memory not removed: {exc}")
        return 0
    return removed


def embed_single_memory(memory_id: str) -> bool:
    """
    Generate and store embedding for a single memory by ID.

    Loads the memory from DB, generates embedding, stores in vec_memories.

    Args:
        memory_id: The memory ID to embed.

    Returns:
        True if successful, False if failed.
    """
    if not SQLITE_EXTENSIONS_ENABLED:
        return False

    try:
        with db_connection() as conn:
            ensure_initialized(conn)

            # Load the memory
            memory_dict = get_memory(conn, memory_id)
            if memory_dict is None:
                logger.debug(f"Memory {memory_id!r} not found")
                return False

            # Generate text for embedding
            text = generate_embedding_text(memory_dict)
            if not text:
                logger.debug(f"No text to embed for memory {memory_id!r}")
                return False

            # Generate embedding
            embedding = generate_embedding(text)
            if embedding is None:
                logger.debug(f"Embedding generation failed for {memory_id!r}")
                return False

            # Store embedding
            try:
                load_sqlite_vec(conn)

                embedding_blob = struct.pack(f'{len(embedding)}f', *embedding)
                # DROP A ROW IN ANOTHER PARTITION FIRST. A vec0 primary key is
                # GLOBAL across partitions: a plain INSERT and an OR REPLACE
                # both RAISE `UNIQUE constraint failed` when a row for this
                # memory id exists under a different project (measured), so a
                # replace alone cannot repair a stranded vector — it fails and
                # the sweep reports the memory unembedded forever. DELETE spans
                # partitions, so this is the move.
                conn.execute(
                    "DELETE FROM vec_memories WHERE memory_id = ?",
                    (memory_id,),
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO vec_memories (memory_id, project_id, embedding)
                    VALUES (?, ?, ?)
                    """,
                    (memory_id, memory_dict.get("project_id"), embedding_blob)
                )
                conn.commit()

                logger.debug(f"Embedded memory {memory_id!r}")
                return True

            except ImportError:
                logger.debug("sqlite-vec not available")
                return False

    except Exception as e:
        logger.debug(f"Error embedding memory {memory_id!r}: {e}")
        return False


def _load_vector_extension(connection: Any) -> None:
    """Load sqlite-vec on `connection` when it can be; never raise.

    A failure to load is not a fault in the store, so it must not read as
    one: the check then runs without the extension, which `quick_check`
    does not need (it walks the shadow tables as ordinary b-trees).
    """
    try:
        load_sqlite_vec(connection)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"sqlite-vec not loaded for the integrity check: {exc}")


def _store_integrity_fault() -> Optional[str]:
    """Why the bound store must not be written, or None when it may be.

    Runs `PRAGMA quick_check` on a READ-ONLY connection, so the check writes
    no page. On a WAL store SQLite's read-only open still creates the `-wal`
    and `-shm` files beside it, as the catch-up's own writes that follow a
    pass do. A store whose pages are corrupt can still answer the
    pending-work query, and the catch-up's vector inserts would then write
    into it. The check reads the whole file, so it runs only once there is
    work to do, never on the common no-pending path, and a pass is kept for
    the process (`_INTEGRITY_PASSED`), so it runs at most once per store.

    THE STORE'S OWN DRIVER, WITH ITS OWN EXTENSION. The connection comes from
    the module `database` reads the store with (pysqlite3 when installed),
    with sqlite-vec loaded as the pending-work query loads it. A check on a
    different driver can link a different SQLite library and judge the file
    differently from the engine that writes it.
    """
    from .config import resolve_db_path
    from .database import _harden_sidecars, sqlite3 as store_sqlite3

    store = resolve_db_path()
    key = os.path.realpath(store)
    if key in _INTEGRITY_PASSED:
        return None
    try:
        connection = store_sqlite3.connect(
            Path(store).resolve().as_uri() + "?mode=ro", uri=True
        )
        try:
            _load_vector_extension(connection)
            rows = connection.execute("PRAGMA quick_check").fetchall()
        finally:
            connection.close()
            # The read-only open of a WAL store can create its sidecars (SQLite
            # gives them the store file's mode); they get 0600, as every other
            # site that opens the store in WAL makes them.
            _harden_sidecars(store)
    except store_sqlite3.OperationalError as exc:
        # Locked, or the file will not open: no verdict on the store's pages.
        return f"the store's integrity could not be checked ({exc}); catch-up skipped"
    except store_sqlite3.DatabaseError as exc:
        return f"the store failed its integrity check ({exc}); catch-up skipped"
    if rows != [("ok",)]:
        first = rows[0][0] if rows and rows[0] else "unknown"
        return f"the store failed its integrity check ({first}); catch-up skipped"
    _INTEGRITY_PASSED.add(key)
    return None


# Stores whose `PRAGMA quick_check` passed in this process. The check reads
# the whole file, and a read's scoped catch-up and the store-wide catch-up
# after it would otherwise scan it twice; a failed or unanswered check is not
# kept, so it runs again. A pass is not re-checked later in the process: the
# check guards against embedding into a store that was already corrupt when
# the process opened it, and corruption that happens afterwards surfaces as a
# sqlite error on the next write.
_INTEGRITY_PASSED: set = set()


def _vector_table_ready() -> bool:
    """Whether the store has its vector table, creating it first when it can
    (`ensure_initialized`, outside a read)."""
    with db_connection() as conn:
        if _has_vector_table(conn):
            return True
        ensure_initialized(conn)
        return _has_vector_table(conn)


def embed_pending_memories(
    project_id: Optional[str] = None,
    limit: int = 20,
    min_ram_mb: float = MIN_CATCHUP_RAM_MB
) -> dict:
    """
    Process pending embeddings serially. Stops on first failure.

    This is a catch-up mechanism for memories that failed embedding at save time.
    Processes one at a time to reduce memory pressure.

    Args:
        project_id: Optional project filter.
        limit: Max memories to process.
        min_ram_mb: Minimum free RAM required to proceed (default MIN_CATCHUP_RAM_MB).

    Returns:
        dict with keys:
            - processed: int - Number successfully embedded
            - failed: bool - Whether we stopped due to a failure
            - skipped_ram: bool - Whether we skipped due to low RAM
            - error: Optional[str] - Error message if failed
    """
    result = {
        "processed": 0,
        "failed": False,
        "skipped_ram": False,
        "error": None,
        # None means the outstanding-work question WAS answered. A string names
        # why it could not be, so a caller can tell "no work" from "no answer".
        "unembedded_unknown": None,
    }

    # Housekeeping that needs no model, so it runs whatever the RAM is. A
    # VECTOR STRANDED UNDER ANOTHER PROJECT ID (a rekey that could not open
    # the vector table) is moved, not re-embedded; what is still pending after
    # the move is what the model runs for.
    _remove_vectors_without_memory(project_id, limit)
    _move_stranded_vectors(project_id)

    # Check RAM before starting
    available_ram = get_available_ram_mb()
    if available_ram >= 0 and available_ram < min_ram_mb:
        logger.debug(
            f"Skipping embedding catch-up: {available_ram:.0f}MB available, "
            f"{min_ram_mb:.0f}MB required"
        )
        result["skipped_ram"] = True
        return result

    # Get unembedded memories
    unembedded = get_unembedded_memories(project_id=project_id, limit=limit)
    # READ THE REASON BEFORE READING THE EMPTINESS. An unanswerable result is
    # empty for a reason that has nothing to do with how much work is
    # outstanding, so reporting it as a clean no-op is the defect: it says
    # "nothing to do" in exactly the state where the sweep can do nothing.
    #
    # `getattr` WITH A True DEFAULT, NOT A BARE ATTRIBUTE READ. A PLAIN list
    # from any other producer keeps its historical meaning -- these ids, and
    # the question was answered -- so nothing that already returns a list
    # changes behaviour or has to learn a new type. Reading the attribute
    # directly made this function reject a plain list, which broke callers the
    # channel was supposed to leave untouched. Preserving what callers already
    # rely on is the point of the shape; a read that only accepts the new type
    # abandons it.
    if not getattr(unembedded, "answerable", True):
        result["unembedded_unknown"] = unembedded.reason
        return result
    if not unembedded:
        return result

    # NO WRITE INTO A CORRUPT STORE. The pending query above can succeed on
    # a store with corrupt pages, and each embedding below inserts vectors.
    fault = _store_integrity_fault()
    if fault is not None:
        result["failed"] = True
        result["error"] = fault
        return result

    # A STORE WITH NO VECTOR TABLE gets one here, past the integrity check,
    # as `ensure_initialized` creates it outside a read. When it still has
    # none the extension cannot make one, so the model is not run for inserts
    # that would fail. A read runs this sweep only into an existing table.
    if not read_only_scope_active() and not _vector_table_ready():
        result["unembedded_unknown"] = UnembeddedResult.NO_VECTOR_TABLE
        return result

    logger.debug(f"Found {len(unembedded)} unembedded memories to process")

    # Process serially, stop on first failure. A MEMORY WITH NOTHING TO EMBED
    # IS NOT A FAILURE: it is stepped over, and because it stays pending and
    # would fill the next batch too, a full batch that held any is followed by
    # a wider one. The pass ends once `limit` memories are embedded, so the
    # model runs at most `limit` times however many batches that takes.
    batch, seen, without_text = list(unembedded), set(), 0
    asked, got = limit, len(batch)
    while batch:
        stepped_over = without_text
        for memory_id in batch:
            seen.add(memory_id)
            try:
                success = embed_single_memory(memory_id)
                if success:
                    result["processed"] += 1
                    if result["processed"] >= limit:
                        return result
                elif _nothing_to_embed(memory_id):
                    without_text += 1
                else:
                    result["failed"] = True
                    result["error"] = f"Failed to embed memory {memory_id}"
                    return result
            except Exception as e:
                result["failed"] = True
                result["error"] = str(e)[:100]
                return result
        if without_text == stepped_over or got < asked:
            break
        asked = limit + without_text
        wider = get_unembedded_memories(project_id=project_id, limit=asked)
        if not getattr(wider, "answerable", True):
            # The wider question could not be answered: what is still pending
            # is unknown, not nothing.
            result["unembedded_unknown"] = wider.reason
            return result
        got = len(wider)
        batch = [memory_id for memory_id in wider if memory_id not in seen]

    return result


def _nothing_to_embed(memory_id: str) -> bool:
    """True when the stored memory reads back and its embedding text is
    empty. A memory that cannot be read is not judged text-less."""
    try:
        with db_connection() as conn:
            memory = get_memory(conn, memory_id)
        return memory is not None and generate_embedding_text(memory) == ""
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"Could not read memory {memory_id!r} for its text: {exc}")
        return False
