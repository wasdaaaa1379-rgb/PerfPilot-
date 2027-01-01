"""Stage 5 tests: .perfproj.json storage, optimistic locking, snapshots, rollback, and migration."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from perfpilot.benchmarks import build_t1_divider_led
from perfpilot.models.layout import PrototypeVerification
from perfpilot.solver import solve_project
from perfpilot.storage import (
    ManualMigrationRequiredError,
    MigrationError,
    RevisionConflictError,
    load_project,
    migrate_project_file,
    record_prototype_verification,
    rollback_snapshot,
    save_project,
)


def test_save_load_revision_conflict_and_rollback(tmp_path: Path) -> None:
    """Save/load roundtrip, revision conflict detection, and byte-exact snapshot rollback."""
    proj_path = tmp_path / "t1.perfproj.json"
    proj = build_t1_divider_led()

    s1 = save_project(proj, proj_path, summary="Initial save")
    assert s1.revision == 1
    rev1_bytes = proj_path.read_bytes()
    rev1_sha = hashlib.sha256(rev1_bytes).hexdigest()

    # Solve and save rev 2
    cand = solve_project(s1)
    s2_in = s1.model_copy(update={"candidates": [cand], "active_candidate_id": cand.candidate_id})
    s2 = save_project(s2_in, proj_path, expected_project_revision=1, summary="Save solved")
    assert s2.revision == 2
    assert len(s2.audit_log) == 2
    snap_id = s2.audit_log[-1].snapshot_id
    assert snap_id is not None

    # Stale expected_project_revision raises RevisionConflictError
    with pytest.raises(RevisionConflictError):
        save_project(s2, proj_path, expected_project_revision=1)

    # Rollback to rev 1 snapshot restores exact bytes & SHA-256
    restored = rollback_snapshot(proj_path, snapshot_id=snap_id, expected_project_revision=2)
    assert restored.revision == 1
    assert hashlib.sha256(proj_path.read_bytes()).hexdigest() == rev1_sha


def test_schema_migration_2_0_to_2_2_and_fault_rollback(tmp_path: Path) -> None:
    """Chain migration 2.0.0 -> 2.1.0 -> 2.2.0 preserves unmapped fields and aborts safely on errors."""
    proj = build_t1_divider_led()
    cand = solve_project(proj)
    proj = proj.model_copy(update={"candidates": [cand], "active_candidate_id": cand.candidate_id})
    raw = json.loads(proj.model_dump_json())

    # Downgrade dict to synthetic 2.0.0 format
    raw["schema_version"] = "2.0.0"
    raw["legacy_bench_note"] = "preserved-note"
    for comp in raw["netlist"]["components"]:
        comp["value_or_part"] = comp.pop("value")
        comp.pop("part_number", None)
    for pl in raw["candidates"][0]["placements"]:
        pl["occupied_body_mm"] = pl.pop("occupied_body_rects_mm")[0]
        pl.pop("occupied_courtyard_mm", None)
    raw["candidates"][0]["evaluation"].pop("solderability_status", None)

    legacy_path = tmp_path / "legacy_v20.perfproj.json"
    legacy_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    # Loading without auto_migrate raises MigrationError
    with pytest.raises(MigrationError) as exc_info:
        load_project(legacy_path, auto_migrate=False)
    assert exc_info.value.code == "schema_version_outdated"

    doc, report = migrate_project_file(legacy_path)
    assert report.migrated is True
    assert report.from_version == "2.0.0"
    assert report.to_version == "2.2.0"
    assert report.applied_steps == ["2.0.0 -> 2.1.0", "2.1.0 -> 2.2.0"]
    assert report.backup_path is not None and report.backup_path.exists()
    assert report.unmapped_legacy_fields == {"legacy_bench_note": "preserved-note"}
    assert doc.schema_version == "2.2.0"

    # Fault injection 1: corrupt JSON preserves original bytes and creates backup
    corrupt_path = tmp_path / "corrupt.perfproj.json"
    corrupt_bytes = b"{not valid json"
    corrupt_path.write_bytes(corrupt_bytes)
    with pytest.raises(MigrationError) as corrupt_exc:
        migrate_project_file(corrupt_path)
    assert corrupt_exc.value.code == "corrupt_json"
    assert corrupt_exc.value.backup_path is not None and corrupt_exc.value.backup_path.exists()
    assert corrupt_path.read_bytes() == corrupt_bytes

    # Fault injection 2: ambiguous footprint/part split raises ManualMigrationRequiredError
    ambig_raw = json.loads(proj.model_dump_json())
    ambig_raw["schema_version"] = "2.0.0"
    ambig_raw["footprints"]["axial_0.25w"]["is_polarized"] = True
    ambig_raw["parts"].pop("res_generic", None)
    ambig_path = tmp_path / "ambig.perfproj.json"
    ambig_bytes = json.dumps(ambig_raw).encode("utf-8")
    ambig_path.write_bytes(ambig_bytes)
    with pytest.raises(ManualMigrationRequiredError) as ambig_exc:
        migrate_project_file(ambig_path)
    assert ambig_exc.value.code == "ambiguous_footprint_part_split"
    assert ambig_path.read_bytes() == ambig_bytes


def test_record_prototype_verification_consistency(tmp_path: Path) -> None:
    """PrototypeVerification cannot set prototype_verified=True unless both continuity & power_on passed."""
    proj_path = tmp_path / "verify.perfproj.json"
    proj = build_t1_divider_led()
    cand = solve_project(proj)
    proj = proj.model_copy(update={"candidates": [cand], "active_candidate_id": cand.candidate_id})
    saved = save_project(proj, proj_path)

    with pytest.raises(ValueError):
        PrototypeVerification(
            prototype_verified=True,
            continuity_passed=True,
            power_on_passed=False,
        )

    ver = PrototypeVerification(
        prototype_verified=True,
        verified_by="tester",
        continuity_passed=True,
        power_on_passed=True,
        iron_tip_mm=2.4,
        solder_wire_mm=0.8,
        bench_notes="T1 bench verified OK",
    )
    updated = record_prototype_verification(
        proj_path,
        candidate_id=cand.candidate_id,
        verification=ver,
        expected_project_revision=saved.revision,
    )
    assert updated.candidates[0].prototype_verification is not None
    assert updated.candidates[0].prototype_verification.prototype_verified is True
    assert updated.candidates[0].prototype_verification.candidate_content_hash == cand.candidate_content_hash
    assert updated.candidates[0].prototype_verification.drc_status_at_verification == cand.evaluation.solderability_status
    assert updated.candidates[0].prototype_verification.drc_software_solderable_at_verification is True
    assert len(updated.candidates[0].prototype_verification_history) == 1


def test_record_prototype_verification_partial_failed_history_and_blocked_drc(tmp_path: Path) -> None:
    """Partial and failed bench records preserve history with hash/DRC snapshot; blocked DRC refuses prototype_verified=True."""
    from perfpilot.models.common import GridRect

    proj_path = tmp_path / "verify_hist.perfproj.json"
    proj = build_t1_divider_led()
    cand = solve_project(proj)
    proj = proj.model_copy(update={"candidates": [cand], "active_candidate_id": cand.candidate_id})
    s1 = save_project(proj, proj_path)

    # 1. Partial bench record (continuity passed, power-on not yet tested)
    v_partial = PrototypeVerification(
        prototype_verified=False,
        verified_by="student_a",
        continuity_passed=True,
        power_on_passed=None,
        bench_notes="Continuity checked, awaiting power-on",
    )
    s2 = record_prototype_verification(proj_path, cand.candidate_id, v_partial, expected_project_revision=s1.revision)
    pv2 = s2.candidates[0].prototype_verification
    assert pv2 is not None
    assert pv2.prototype_verified is False
    assert pv2.continuity_passed is True
    assert pv2.power_on_passed is None
    assert pv2.candidate_content_hash == cand.candidate_content_hash
    assert pv2.drc_status_at_verification == "pass_clean"

    # 2. Failed bench record appends to history without discarding earlier record
    v_fail = PrototypeVerification(
        prototype_verified=False,
        verified_by="student_a",
        continuity_passed=True,
        power_on_passed=False,
        bench_notes="LED reversed on first try",
    )
    s3 = record_prototype_verification(proj_path, cand.candidate_id, v_fail, expected_project_revision=s2.revision)
    assert len(s3.candidates[0].prototype_verification_history) == 2
    assert s3.candidates[0].prototype_verification_history[0].power_on_passed is None
    assert s3.candidates[0].prototype_verification_history[1].power_on_passed is False

    # 3. Candidate failing live DRC cannot be marked prototype_verified=True
    pin_pt = next(iter(cand.placements[0].pin_grid_map.values()))
    blocked_board = s3.board.model_copy(
        update={
            "keepout_zones": [
                *s3.board.keepout_zones,
                GridRect(x_min=pin_pt.x, y_min=pin_pt.y, x_max=pin_pt.x, y_max=pin_pt.y),
            ]
        }
    )
    s4 = save_project(s3.model_copy(update={"board": blocked_board}), proj_path, expected_project_revision=s3.revision)
    with pytest.raises(ValueError, match="failed live DRC"):
        record_prototype_verification(
            proj_path,
            cand.candidate_id,
            PrototypeVerification(
                prototype_verified=True,
                verified_by="student_a",
                continuity_passed=True,
                power_on_passed=True,
            ),
            expected_project_revision=s4.revision,
        )
