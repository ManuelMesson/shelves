"""Synthetic CLI regressions: reads and miss logging survive the SQLite writer queue."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def binary() -> Path:
    configured = os.environ.get("SHELVES_BINARY")
    return Path(configured) if configured else _build_debug_binary()


def _build_debug_binary() -> Path:  # pragma: no cover - local runs; CI sets SHELVES_BINARY
    target_dir = ROOT / "target"
    build_env = {**os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    subprocess.run(
        ["cargo", "build", "-q"],
        cwd=ROOT,
        env=build_env,
        check=True,
    )
    return target_dir / "debug/shelves"


@pytest.fixture
def shelves_env(tmp_path: Path, binary: Path) -> dict[str, str]:
    (tmp_path / "system").mkdir()
    (tmp_path / "system/memory.md").write_text(
        "# Memory\n\n## Dispatch context\nLOCKED: Dispatch context keeps provenance.\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("SHELVES_")}
    env.update(
        AIOS_ROOT=str(tmp_path),
        SHELVES_DB_PATH=str(tmp_path / "system/shelves.db"),
        SHELVES_PROTECTED_ROOT=str(tmp_path / "protected-fixture"),
        HOME=str(tmp_path),
    )
    result = run(binary, env, "ingest", "--source", "system-memory")
    assert result.returncode == 0, result.stderr
    with sqlite3.connect(env["SHELVES_DB_PATH"]) as conn:
        conn.execute(
            "INSERT INTO locks(slug, title, body, scope, locked_on) "
            "VALUES('dispatch-provenance', 'Dispatch rule', 'Keep provenance', 'os', '2026-01-01')"
        )
        conn.execute("INSERT INTO locks_fts(locks_fts) VALUES('rebuild')")
        memory_id = conn.execute("SELECT id FROM memories LIMIT 1").fetchone()[0]
        conn.execute(
            "INSERT INTO links VALUES('memory', ?, 'memory', ?, 'wiki')", (memory_id, memory_id)
        )
    return env


def run(binary: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(binary), *args], env=env, capture_output=True, text=True, timeout=15, check=False
    )


def test_parallel_context_and_ingest_with_held_writer(
    binary: Path, shelves_env: dict[str, str]
) -> None:
    """Readers finish while an ingest waits on an actual SQLite write transaction."""
    writer = sqlite3.connect(shelves_env["SHELVES_DB_PATH"])
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("UPDATE meta SET value=value WHERE key='schema_version'")
    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            ingest = pool.submit(run, binary, shelves_env, "ingest", "--source", "system-memory")
            readers = [
                pool.submit(run, binary, shelves_env, "context", "engineer", "dispatch context")
                for _ in range(4)
            ]
            try:
                for reader in readers:
                    result = reader.result(timeout=2)
                    assert result.returncode == 0, result.stderr
                    assert "Dispatch context" in result.stdout
            finally:
                writer.rollback()
            result = ingest.result(timeout=10)
            assert result.returncode == 0, result.stderr
    finally:
        writer.close()


def test_context_on_read_only_database(binary: Path, shelves_env: dict[str, str]) -> None:
    path = Path(shelves_env["SHELVES_DB_PATH"])
    path.chmod(0o444)
    try:
        result = run(binary, shelves_env, "context", "engineer", "dispatch context")
        assert result.returncode == 0, result.stderr
        assert "Dispatch context" in result.stdout
    finally:
        path.chmod(0o600)


def test_context_missing_database_does_not_create_it(
    binary: Path, shelves_env: dict[str, str]
) -> None:
    path = Path(shelves_env["AIOS_ROOT"]) / "missing/shelves.db"
    result = run(
        binary,
        {**shelves_env, "SHELVES_DB_PATH": str(path)},
        "context",
        "engineer",
        "dispatch context",
    )
    assert result.returncode != 0
    assert "opening" in result.stderr and "read-only" in result.stderr
    assert not path.parent.exists()


READ_COMMANDS = [
    ("lock", "show", "dispatch-provenance"),
    ("lock", "list"),
    ("search", "dispatch context"),
    ("ask", "shared", "dispatch context"),
    ("context", "engineer", "dispatch context"),
    ("brief", "engineer"),
    ("related", "dispatch-context"),
    ("stats",),
    ("grants",),
    ("upcoming",),
    ("timeline",),
    ("today",),
    ("yesterday",),
    ("prune-report",),
    ("consolidate",),
    ("misses", "list"),
    ("dedupe-episodes",),
]


@pytest.mark.parametrize("args", READ_COMMANDS)
def test_read_commands_answer_before_writer_commits(
    binary: Path, shelves_env: dict[str, str], args: tuple[str, ...]
) -> None:
    with sqlite3.connect(shelves_env["SHELVES_DB_PATH"]) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE memories SET title='Uncommitted change'")
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(run, binary, shelves_env, *args, "--json")
                try:
                    result = future.result(timeout=2)
                finally:
                    writer.rollback()
            assert result.returncode == 0, result.stderr
            payload = json.loads(result.stdout)
            assert "Uncommitted change" not in result.stdout
            if args[0] in {"lock", "search", "ask", "context", "brief", "related"}:
                assert payload, result.stdout
            if args[0] in {"search", "ask"}:
                assert any(row["kind"] == "memory" for row in payload), payload
                assert "recall logging skipped" in result.stderr
        finally:
            writer.rollback()


@pytest.mark.parametrize("args", READ_COMMANDS)
def test_missing_database_contract_per_read_command(
    binary: Path, shelves_env: dict[str, str], args: tuple[str, ...]
) -> None:
    """`context` and `misses list` never create an index; every other read initializes a fresh
    install once (engine contract tests on main rely on it)."""
    path = Path(shelves_env["AIOS_ROOT"]) / "missing/shelves.db"
    result = run(binary, {**shelves_env, "SHELVES_DB_PATH": str(path)}, *args, "--json")
    if args[0] in {"context", "misses"}:
        assert result.returncode != 0
        assert "read-only" in result.stderr
        assert not path.parent.exists()
    else:
        assert "unable to open database file" not in result.stderr, result.stderr
        assert path.exists()


def test_search_preserves_recall_logging_when_writer_is_free(
    binary: Path, shelves_env: dict[str, str]
) -> None:
    with sqlite3.connect(shelves_env["SHELVES_DB_PATH"]) as conn:
        before = conn.execute("SELECT count(*) FROM recall_events").fetchone()[0]
    result = run(binary, shelves_env, "search", "dispatch context", "--json")
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    rows = json.loads(result.stdout)
    memories = sum(row["kind"] == "memory" for row in rows)
    assert memories > 0
    with sqlite3.connect(shelves_env["SHELVES_DB_PATH"]) as conn:
        after = conn.execute("SELECT count(*) FROM recall_events").fetchone()[0]
    assert after == before + memories


@pytest.mark.parametrize("release", ["commit", "rollback"])
def test_missed_outwaits_long_ingest_and_records_exactly_once(
    binary: Path, shelves_env: dict[str, str], release: str
) -> None:
    writer = sqlite3.connect(shelves_env["SHELVES_DB_PATH"])
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("UPDATE meta SET value=value WHERE key='schema_version'")
    proc = subprocess.Popen(
        [str(binary), "missed", "durable waiting miss", "--by", "engineer", "--json"],
        env=shelves_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # The original implementation exits with SQLITE_BUSY after five seconds.
        with pytest.raises(subprocess.TimeoutExpired):
            proc.communicate(timeout=6)
        stats = run(binary, shelves_env, "stats", "--json")
        assert stats.returncode == 0, stats.stderr
        assert json.loads(stats.stdout)["misses"] == 0
        getattr(writer, release)()
        stdout, stderr = proc.communicate(timeout=5)
        assert proc.returncode == 0, stderr
        row = json.loads(stdout)
        assert row["what"] == "durable waiting miss"
        with sqlite3.connect(shelves_env["SHELVES_DB_PATH"]) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM episodes WHERE kind='miss' AND summary=?",
                    (row["what"],),
                ).fetchone()[0]
                == 1
            )
            assert conn.execute(
                "SELECT rowid FROM episodes_fts WHERE episodes_fts MATCH 'durable'"
            ).fetchall() == [(row["id"],)]
    finally:
        writer.rollback()
        writer.close()
        if proc.poll() is None:  # pragma: no cover - only when an assertion failed mid-wait
            proc.kill()
        proc.communicate(timeout=5)


def test_missed_initializes_fresh_database(binary: Path, shelves_env: dict[str, str]) -> None:
    path = Path(shelves_env["AIOS_ROOT"]) / "fresh/shelves.db"
    result = run(
        binary,
        {**shelves_env, "SHELVES_DB_PATH": str(path)},
        "missed",
        "cold start miss",
        "--json",
    )
    assert result.returncode == 0, result.stderr
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT summary FROM episodes WHERE kind='miss'").fetchall() == [
            ("cold start miss",)
        ]


def test_missed_rolls_back_row_if_fts_write_fails(
    binary: Path, shelves_env: dict[str, str]
) -> None:
    with sqlite3.connect(shelves_env["SHELVES_DB_PATH"]) as conn:
        conn.execute("DROP TABLE episodes_fts")
        conn.execute(
            "CREATE TABLE episodes_fts(rowid INTEGER PRIMARY KEY, "
            "summary TEXT CHECK(summary != 'rejected miss'), body TEXT)"
        )
    result = run(binary, shelves_env, "missed", "rejected miss", "--json")
    assert result.returncode != 0
    assert "CHECK constraint failed" in result.stderr
    with sqlite3.connect(shelves_env["SHELVES_DB_PATH"]) as conn:
        assert conn.execute("SELECT count(*) FROM episodes WHERE kind='miss'").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM episodes_fts").fetchone()[0] == 0
