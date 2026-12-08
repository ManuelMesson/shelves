"""Freshness follows canonical bytes and sources, with no deployment data."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.environ.get("SHELVES_BINARY", ROOT / "target/release/shelves"))


@pytest.fixture(scope="module", autouse=True)
def release_binary() -> None:
    subprocess.run(["cargo", "build", "--release"], cwd=ROOT, check=True, timeout=600)


@pytest.fixture
def workspace(tmp_path: Path) -> dict[str, str]:
    root = tmp_path / "workspace"
    (root / "system").mkdir(parents=True)
    (root / "system/memory.md").write_text("## Canonical fact\nKeep the source visible.\n")
    env = {key: value for key, value in os.environ.items() if not key.startswith("SHELVES_")}
    env.update(
        AIOS_ROOT=str(root),
        SHELVES_DB_PATH=str(root / "system/shelves.db"),
        SHELVES_PROTECTED_ROOT=str(root / "protected"),
        HOME=str(tmp_path),
    )
    call(env, "ingest")
    return env


def call(env: dict[str, str], *args: str) -> dict:
    result = subprocess.run(
        [str(BINARY), *args, "--json"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_freshness_uses_content_and_age(workspace: dict[str, str]) -> None:
    source = Path(workspace["AIOS_ROOT"]) / "system/memory.md"
    future = time.time() + 3600
    os.utime(source, (future, future))
    assert call(workspace, "stats")["stale"] is False
    assert call(workspace, "stats")["stale_reason"] is None
    call(workspace, "ingest")
    assert call(workspace, "stats")["stale"] is False
    source.write_text(source.read_text() + "\n## Changed fact\nKeep revised bytes.\n")
    os.utime(source, (1, 1))
    changed = call(workspace, "stats")
    assert changed["stale"] is True
    assert changed["stale_reason"] == "canonical source changed: " + str(source)
    call(workspace, "ingest")
    assert call(workspace, "stats")["stale"] is False
    with sqlite3.connect(workspace["SHELVES_DB_PATH"]) as conn:
        conn.execute(
            "UPDATE meta SET value=? WHERE key='last_ingest_ts'",
            ((datetime.now(UTC) - timedelta(hours=4)).isoformat(),),
        )
    assert call(workspace, "stats")["stale_reason"] == "ingest older than 3 hours"


@pytest.mark.parametrize("change", ["added", "removed", "skipped"])
def test_freshness_explains_source_set_and_skips(workspace: dict[str, str], change: str) -> None:
    root = Path(workspace["AIOS_ROOT"])
    if change == "added":
        extra = root / "system/handoffs/new.md"
        extra.parent.mkdir(parents=True)
        extra.write_text("DATE: 2026-10-12\nNew decision\n")
        os.utime(extra, (1, 1))
    elif change == "removed":
        (root / "system/memory.md").unlink()
    else:
        protected = Path(workspace["SHELVES_PROTECTED_ROOT"])
        protected.mkdir()
        denied = protected / "synthetic.md"
        denied.write_text("Synthetic protected fixture")
        link = root / "system/handoffs/denied.md"
        link.parent.mkdir(parents=True)
        link.symlink_to(denied)
        assert call(workspace, "ingest")["skipped"] == 1
    result = call(workspace, "stats")
    assert result["stale"] is True
    expected = (
        "last ingest skipped source files"
        if change == "skipped"
        else "canonical source set changed"
    )
    assert result["stale_reason"] == expected
