"""Local .perfproj.json storage, .snapshots/ backup & rollback, and schema_version migration."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from perfpilot.drc import evaluate_candidate
from perfpilot.models.common import SCHEMA_VERSION
from perfpilot.models.layout import PrototypeVerification
from perfpilot.models.project import AuditLogEntry, ProjectDocument, compute_candidate_content_hash


class RevisionConflictError(RuntimeError):
    """Raised on optimistic concurrency revision mismatch (409 Conflict equivalent)."""


class MigrationError(RuntimeError):
    """Raised when schema migration fails; preserves lossless backup_path if created."""

    def __init__(self, code: str, message: str, backup_path: Path | None = None) -> None:
        self.code = code
        self.backup_path = backup_path
        super().__init__(f"[{code}] {message}")


class ManualMigrationRequiredError(MigrationError):
    """Raised when legacy schema contains ambiguous semantics requiring human mapping."""


@dataclass
class SnapshotInfo:
    """Metadata for a lossless .snapshots/ backup file."""

    snapshot_id: str
    path: Path
    created_at: str
    sha256: str


@dataclass
class MigrationReport:
    """Result summary of a schema_version migration run."""

    from_version: str
    to_version: str
    backup_path: Path | None
    applied_steps: list[str] = field(default_factory=list)
    unmapped_legacy_fields: dict[str, Any] = field(default_factory=dict)
    migrated: bool = False


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _timestamp_tag() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=path.suffix, dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def snapshots_dir_for(project_path: Path | str) -> Path:
    """Return the .snapshots directory alongside a .perfproj.json file."""
    return Path(project_path).resolve().parent / ".snapshots"


def create_snapshot(project_path: Path | str, prefix: str = "snap") -> SnapshotInfo:
    """Create a lossless raw-byte backup of project_path inside .snapshots/."""
    p = Path(project_path).resolve()
    if not p.exists():
        raise FileNotFoundError(f"Cannot snapshot non-existent project file: {p}")
    raw = p.read_bytes()
    snap_dir = snapshots_dir_for(p)
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_id = f"{prefix}_{_timestamp_tag()}_{uuid.uuid4().hex[:6]}"
    snap_path = (snap_dir / f"{snap_id}.perfproj.json").resolve()
    _atomic_write_bytes(snap_path, raw)
    return SnapshotInfo(
        snapshot_id=snap_id,
        path=snap_path,
        created_at=_now_iso(),
        sha256=_sha256_bytes(raw),
    )


def save_project(
    project: ProjectDocument,
    project_path: Path | str,
    expected_project_revision: int | None = None,
    actor_id: str = "cli",
    operation_type: str = "save_project",
    summary: str = "Save project document",
) -> ProjectDocument:
    """Persist ProjectDocument atomically with optimistic revision check and pre-write snapshot."""
    p = Path(project_path).resolve()
    snap_id: str | None = None
    next_revision = project.revision

    if p.exists():
        try:
            existing_data = json.loads(p.read_text(encoding="utf-8"))
            disk_rev = int(existing_data.get("revision", 1))
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(f"Existing project file {p} is unreadable or invalid JSON: {exc}") from exc

        if expected_project_revision is not None and disk_rev != expected_project_revision:
            raise RevisionConflictError(
                f"Expected project_revision={expected_project_revision}, but disk has revision={disk_rev}"
            )
        snap = create_snapshot(p, prefix="pre_save")
        snap_id = snap.snapshot_id
        next_revision = max(disk_rev, project.revision) + 1
    elif expected_project_revision is not None and expected_project_revision != 0:
        raise RevisionConflictError(
            f"Expected project_revision={expected_project_revision}, but {p} does not exist"
        )

    now_iso = _now_iso()
    entry = AuditLogEntry(
        operation_id=uuid.uuid4().hex[:12],
        actor_id=actor_id,
        operation_type=operation_type,
        timestamp=now_iso,
        summary=summary,
        snapshot_id=snap_id,
    )
    updated = project.model_copy(
        update={
            "revision": next_revision,
            "updated_at": now_iso,
            "audit_log": [*project.audit_log, entry],
        }
    )
    validated = ProjectDocument.model_validate(updated.model_dump(mode="python"))
    payload_bytes = (validated.model_dump_json(indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(p, payload_bytes)
    return validated


def _parse_semver(ver: str) -> tuple[int, int, int]:
    parts = ver.strip().split(".")
    if len(parts) != 3:
        raise ValueError(f"Invalid semantic version: {ver!r}")
    return int(parts[0]), int(parts[1]), int(parts[2])


def load_project(
    project_path: Path | str,
    auto_migrate: bool = False,
) -> ProjectDocument:
    """Load and validate a .perfproj.json file, optionally auto-migrating older schemas."""
    p = Path(project_path).resolve()
    raw_text = p.read_text(encoding="utf-8")
    data = json.loads(raw_text)
    if not isinstance(data, dict):
        raise ValueError(f"Project file {p} root must be a JSON object")

    ver = str(data.get("schema_version", "2.0.0"))
    if _parse_semver(ver) < _parse_semver(SCHEMA_VERSION):
        if not auto_migrate:
            raise MigrationError(
                code="schema_version_outdated",
                message=f"Project schema_version {ver} < {SCHEMA_VERSION}; run migrate_project_file first.",
            )
        doc, _ = migrate_project_file(p, target_version=SCHEMA_VERSION)
        return doc

    return ProjectDocument.model_validate(data)


def rollback_snapshot(
    project_path: Path | str,
    snapshot_id: str,
    expected_project_revision: int | None = None,
) -> ProjectDocument:
    """Atomically restore project_path from a .snapshots/ backup, preserving exact byte hash."""
    if not snapshot_id or ".." in snapshot_id or "/" in snapshot_id or "\\" in snapshot_id:
        raise ValueError(f"Invalid snapshot_id: {snapshot_id!r}")

    p = Path(project_path).resolve()
    snap_dir = snapshots_dir_for(p).resolve()
    filename = snapshot_id if snapshot_id.endswith(".perfproj.json") else f"{snapshot_id}.perfproj.json"
    snap_path = (snap_dir / filename).resolve()
    if not snap_path.is_relative_to(snap_dir) or not snap_path.exists():
        raise FileNotFoundError(f"Snapshot {snapshot_id!r} not found in {snap_dir}")

    if p.exists() and expected_project_revision is not None:
        disk_data = json.loads(p.read_text(encoding="utf-8"))
        disk_rev = int(disk_data.get("revision", 1))
        if disk_rev != expected_project_revision:
            raise RevisionConflictError(
                f"Expected project_revision={expected_project_revision}, but disk has revision={disk_rev}"
            )

    snap_bytes = snap_path.read_bytes()
    snap_data = json.loads(snap_bytes.decode("utf-8"))
    restored_doc = ProjectDocument.model_validate(snap_data)

    if p.exists():
        create_snapshot(p, prefix="pre_rollback")

    _atomic_write_bytes(p, snap_bytes)
    return restored_doc


def _extract_unknown_top_level_fields(
    data: dict[str, Any],
    unmapped: dict[str, Any],
) -> None:
    allowed = set(ProjectDocument.model_fields.keys())
    for key in list(data.keys()):
        if key not in allowed:
            unmapped[key] = data.pop(key)


def _migrate_2_0_to_2_1(data: dict[str, Any], unmapped: dict[str, Any], backup_path: Path) -> dict[str, Any]:
    out = dict(data)
    parts = out.get("parts") or {}
    footprints = out.get("footprints") or {}
    netlist = out.get("netlist") or {}
    components = netlist.get("components") or []

    # Detect ambiguous footprint/part split (4.10)
    legacy_electrical_keys = {"is_polarized", "swappable_pin_groups", "swappable_subunits"}
    for fp_id, fp_dict in footprints.items():
        if isinstance(fp_dict, dict) and any(k in fp_dict for k in legacy_electrical_keys):
            for comp in components:
                if comp.get("footprint_id") == fp_id and comp.get("part_def_id") not in parts:
                    raise ManualMigrationRequiredError(
                        code="ambiguous_footprint_part_split",
                        message=(
                            f"Legacy footprint {fp_id!r} mixes electrical attributes "
                            f"without an unambiguous PartDefinition for {comp.get('refdes')!r}"
                        ),
                        backup_path=backup_path,
                    )

    for comp in components:
        if isinstance(comp, dict) and "value" not in comp:
            if "value_or_part" in comp:
                comp["value"] = str(comp.pop("value_or_part"))
                comp.setdefault("part_number", None)

    for cand in out.get("candidates") or []:
        if not isinstance(cand, dict):
            continue
        for pl in cand.get("placements") or []:
            if not isinstance(pl, dict):
                continue
            if "occupied_body_rects_mm" not in pl and "occupied_body_mm" in pl:
                body_rect = pl.pop("occupied_body_mm")
                pl["occupied_body_rects_mm"] = [body_rect]
                pl.setdefault("occupied_courtyard_mm", body_rect)

    out.setdefault("audit_log", [])
    out.setdefault("constraints", {})
    _extract_unknown_top_level_fields(out, unmapped)
    out["schema_version"] = "2.1.0"
    return out


def _migrate_2_1_to_2_2(data: dict[str, Any], unmapped: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    for cand in out.get("candidates") or []:
        if not isinstance(cand, dict):
            continue
        ev = cand.get("evaluation")
        if isinstance(ev, dict):
            ev.setdefault("acknowledged_warning_ids", [])
            ev.setdefault("requires_risk_ack", False)
            if "solderability_status" not in ev:
                if not ev.get("software_solderable"):
                    ev["solderability_status"] = "blocked_invalid"
                elif ev.get("requires_risk_ack") or any(
                    isinstance(v, dict) and v.get("action_level") == "confirm_required"
                    for v in (ev.get("violations") or [])
                ):
                    ev["solderability_status"] = "pass_with_risk_confirmation"
                else:
                    ev["solderability_status"] = "pass_clean"
    guide = out.get("soldering_guide")
    if isinstance(guide, dict):
        guide.setdefault("unacknowledged_risks", [])
    _extract_unknown_top_level_fields(out, unmapped)
    out["schema_version"] = "2.2.0"
    return out


def migrate_project_file(
    project_path: Path | str,
    target_version: str = SCHEMA_VERSION,
) -> tuple[ProjectDocument, MigrationReport]:
    """Deterministically migrate a .perfproj.json file across schema versions with lossless backup & rollback."""
    p = Path(project_path).resolve()
    raw_bytes = p.read_bytes()

    # Check if already at target_version before creating backup
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        snap_dir = snapshots_dir_for(p)
        snap_dir.mkdir(parents=True, exist_ok=True)
        backup_path = (snap_dir / f"pre_migrate_corrupt_{_timestamp_tag()}.perfproj.json").resolve()
        _atomic_write_bytes(backup_path, raw_bytes)
        raise MigrationError(
            code="corrupt_json",
            message=f"Failed to parse project JSON: {exc}",
            backup_path=backup_path,
        ) from exc

    if not isinstance(parsed, dict):
        snap_dir = snapshots_dir_for(p)
        snap_dir.mkdir(parents=True, exist_ok=True)
        backup_path = (snap_dir / f"pre_migrate_invalid_{_timestamp_tag()}.perfproj.json").resolve()
        _atomic_write_bytes(backup_path, raw_bytes)
        raise MigrationError(
            code="invalid_root",
            message="Project JSON root must be an object",
            backup_path=backup_path,
        )

    from_ver = str(parsed.get("schema_version", "2.0.0"))
    if from_ver == target_version:
        doc = ProjectDocument.model_validate(parsed)
        return doc, MigrationReport(
            from_version=from_ver,
            to_version=target_version,
            backup_path=None,
            applied_steps=[],
            unmapped_legacy_fields={},
            migrated=False,
        )

    # Pre-migration lossless backup (4.10)
    snap_dir = snapshots_dir_for(p)
    snap_dir.mkdir(parents=True, exist_ok=True)
    backup_path = (snap_dir / f"pre_migrate_{from_ver}_{_timestamp_tag()}.perfproj.json").resolve()
    _atomic_write_bytes(backup_path, raw_bytes)

    if _parse_semver(from_ver) > _parse_semver(target_version):
        raise MigrationError(
            code="downgrade_unsupported",
            message=f"Cannot migrate newer schema {from_ver} to {target_version}",
            backup_path=backup_path,
        )

    unmapped: dict[str, Any] = {}
    applied_steps: list[str] = []
    cur = parsed
    cur_ver = from_ver

    if cur_ver == "2.0.0":
        cur = _migrate_2_0_to_2_1(cur, unmapped, backup_path)
        applied_steps.append("2.0.0 -> 2.1.0")
        cur_ver = "2.1.0"

    if cur_ver == "2.1.0" and target_version == "2.2.0":
        cur = _migrate_2_1_to_2_2(cur, unmapped)
        applied_steps.append("2.1.0 -> 2.2.0")
        cur_ver = "2.2.0"

    if cur_ver != target_version:
        raise MigrationError(
            code="unsupported_migration_path",
            message=f"No migration path from {from_ver} to {target_version}",
            backup_path=backup_path,
        )

    try:
        doc = ProjectDocument.model_validate(cur)
    except ValidationError as exc:
        raise MigrationError(
            code="validation_failed",
            message=f"Migrated document failed Pydantic validation: {exc}",
            backup_path=backup_path,
        ) from exc

    migrated_bytes = (doc.model_dump_json(indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(p, migrated_bytes)

    return doc, MigrationReport(
        from_version=from_ver,
        to_version=target_version,
        backup_path=backup_path,
        applied_steps=applied_steps,
        unmapped_legacy_fields=unmapped,
        migrated=True,
    )


def record_prototype_verification(
    project_path: Path | str,
    candidate_id: str,
    verification: PrototypeVerification,
    expected_project_revision: int | None = None,
    *,
    allow_blocked_drc: bool = False,
) -> ProjectDocument:
    """Attach a real-world PrototypeVerification record bound to live candidate hash & DRC snapshot."""
    project = load_project(project_path)
    updated_cands = []
    found = False
    for cand in project.candidates:
        if cand.candidate_id == candidate_id:
            found = True
            current_hash = compute_candidate_content_hash(
                project.board,
                project.netlist,
                project.parts,
                project.footprints,
                cand,
                project.constraints,
            )
            live_eval = evaluate_candidate(
                project,
                cand.placements,
                cand.routing,
                strategy_profile=cand.strategy_profile,
                acknowledged_warning_ids=cand.evaluation.acknowledged_warning_ids,
            )
            if verification.prototype_verified and not live_eval.software_solderable and not allow_blocked_drc:
                raise ValueError(
                    f"Candidate {candidate_id!r} failed live DRC "
                    f"(status={live_eval.solderability_status}); cannot record prototype_verified=True"
                )
            bound_ver = verification.model_copy(
                update={
                    "candidate_content_hash": verification.candidate_content_hash or current_hash,
                    "drc_status_at_verification": (
                        verification.drc_status_at_verification or live_eval.solderability_status
                    ),
                    "drc_score_at_verification": (
                        verification.drc_score_at_verification
                        if verification.drc_score_at_verification is not None
                        else live_eval.overall_score
                    ),
                    "drc_software_solderable_at_verification": (
                        verification.drc_software_solderable_at_verification
                        if verification.drc_software_solderable_at_verification is not None
                        else live_eval.software_solderable
                    ),
                }
            )
            history = list(cand.prototype_verification_history)
            if cand.prototype_verification is not None and cand.prototype_verification not in history:
                history.append(cand.prototype_verification)
            history.append(bound_ver)
            updated_cands.append(
                cand.model_copy(
                    update={
                        "prototype_verification": bound_ver,
                        "prototype_verification_history": history,
                    }
                )
            )
        else:
            updated_cands.append(cand)
    if not found:
        raise KeyError(f"Candidate {candidate_id!r} not found in {project_path}")

    updated = project.model_copy(update={"candidates": updated_cands})
    return save_project(
        updated,
        project_path,
        expected_project_revision=expected_project_revision,
        operation_type="record_prototype_verification",
        summary=f"Record prototype verification for {candidate_id} (verified={verification.prototype_verified})",
    )
