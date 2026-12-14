import json
import subprocess
import sys
from pathlib import Path
from datetime import UTC, datetime, timedelta

import pytest

from scripts.validate_update_snapshot import SnapshotValidationError, sync_collection_health, validate_yahoo_excluded


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def base_public_health():
    return {
        "schema_version": "1.0",
        "status": "ok",
        "enabled_sources": 5,
        "successful_sources": 5,
        "failed_sources": 0,
        "event_count": 3,
        "sources": [
            {"name": "repository_manual_events", "status": "ok", "count": 1},
            {"name": "vrchat_calendar_discovery", "status": "ok", "count": 0},
            {"name": "x_curated_events", "status": "ok", "count": 1},
            {"name": "yahoo_realtime_events", "status": "ok", "count": 1},
            {"name": "external_calendar_events", "status": "ok", "count": 0},
        ],
    }


def write_sidecars(root, generated_at):
    write_json(
        root / "data/discovery_health.json",
        {"status": "skipped", "generated_at": generated_at, "reason": "credential not configured", "event_count": 0},
    )
    write_json(
        root / "data/x_discovery_health.json",
        {"status": "skipped", "generated_at": generated_at, "reason": "token not configured", "event_count": 1},
    )
    write_json(
        root / "data/yahoo_realtime_health.json",
        {"status": "ok", "generated_at": generated_at, "event_count": 1},
    )
    write_json(
        root / "data/external_discovery_health.json",
        {"status": "ok", "generated_at": generated_at, "event_count": 0},
    )


def test_sync_collection_health_preserves_skipped_sources(tmp_path):
    now = datetime(2026, 8, 30, 12, 0, tzinfo=UTC)
    generated_at = "2026-08-30T11:30:00Z"
    write_json(tmp_path / "public/health.json", base_public_health())
    write_sidecars(tmp_path, generated_at)

    health = sync_collection_health(tmp_path, now=now)
    statuses = {row["name"]: row["status"] for row in health["sources"]}

    assert statuses["vrchat_calendar_discovery"] == "skipped"
    assert statuses["x_curated_events"] == "skipped"
    assert statuses["yahoo_realtime_events"] == "ok"
    assert health["status"] == "degraded"
    assert health["skipped_sources"] == 2
    assert health["failed_sources"] == 0


def test_sync_collection_health_rejects_stale_sidecar(tmp_path):
    now = datetime(2026, 8, 30, 12, 0, tzinfo=UTC)
    write_json(tmp_path / "public/health.json", base_public_health())
    write_sidecars(tmp_path, "2026-08-30T08:00:00Z")

    with pytest.raises(SnapshotValidationError, match="stale"):
        sync_collection_health(tmp_path, now=now, max_age=timedelta(hours=2))


def test_sync_collection_health_keeps_degraded_source_visible(tmp_path):
    now = datetime(2026, 8, 30, 12, 0, tzinfo=UTC)
    generated_at = "2026-08-30T11:30:00Z"
    write_json(tmp_path / "public/health.json", base_public_health())
    write_sidecars(tmp_path, generated_at)
    write_json(
        tmp_path / "data/x_discovery_health.json",
        {"status": "degraded", "generated_at": generated_at, "reason": "API request failed", "event_count": 1},
    )

    health = sync_collection_health(tmp_path, now=now)
    statuses = {row["name"]: row["status"] for row in health["sources"]}

    assert statuses["x_curated_events"] == "degraded"
    assert health["status"] == "degraded"
    assert health["degraded_sources"] == 1


def test_validator_direct_script_package_import_under_isolated_python():
    """The GH Actions CLI path must see scripts.yahoo_collection_permission."""
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable, "-I", "-c",
            "import runpy; runpy.run_path('scripts/validate_update_snapshot.py', "
            "run_name='isolated_import_check'); "
            "from scripts.yahoo_collection_permission import permission_status; "
            "assert callable(permission_status)",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_yahoo_excluded_does_not_read_stale_sidecar(tmp_path):
    now = datetime(2026, 12, 14, 8, 0, tzinfo=UTC)
    write_json(tmp_path / "public/health.json", base_public_health())
    write_sidecars(tmp_path, now.isoformat())
    (tmp_path / "data/yahoo_realtime_health.json").unlink()

    health = sync_collection_health(tmp_path, now=now, without_yahoo=True)
    assert health["enabled_sources"] == 4
    assert {row["name"] for row in health["sources"]} == {
        "repository_manual_events", "vrchat_calendar_discovery", "x_curated_events", "external_calendar_events",
    }


def test_yahoo_excluded_rejects_merged_provenance_and_old_cache(tmp_path):
    clean = {"events": [{"source": "repository_manual_events", "source_id": "manual:one"}]}
    validate_yahoo_excluded(tmp_path, clean)
    tainted = {"events": [{**clean["events"][0], "provenance": [{"source_id": "yahoo:x:123"}]}]}
    with pytest.raises(SnapshotValidationError, match="Yahoo data"):
        validate_yahoo_excluded(tmp_path, tainted)

    write_json(tmp_path / "public/yahoo-candidate-history.json", {})
    with pytest.raises(SnapshotValidationError, match="Yahoo artifact"):
        validate_yahoo_excluded(tmp_path, clean)
