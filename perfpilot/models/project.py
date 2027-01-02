"""Section 4.2, 4.8, 4.10 & 4.11: ProjectDocument, cross-model invariants, and candidate_content_hash."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import Field, model_validator

from perfpilot import geometry_kernel
from perfpilot.models.board import BoardSpec
from perfpilot.models.common import SCHEMA_VERSION, GridPoint, PerfModel, compute_sha256_jcs
from perfpilot.models.constraints import DesignConstraints, LockedPlacement, normalize_pin_swap_map
from perfpilot.models.guide import SolderingGuide
from perfpilot.models.layout import LayoutCandidate, ScoringConfig
from perfpilot.models.netlist import CanonicalNetlist, InstanceOverrides
from perfpilot.models.parts import FootprintDef, MountingVariant, PartDefinition


class AuditLogEntry(PerfModel):
    """Audit and undo history entry on ProjectDocument."""

    operation_id: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    operation_type: str = Field(min_length=1)
    timestamp: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    snapshot_id: str | None = None


_STRUCTURAL_UNCERTAIN_PREFIXES: tuple[str, ...] = (
    "unc_multi_unit_conflict_",
    "unc_missing_power_unit_",
    "unc_model_conflict_",
)


def find_structural_netlist_errors(
    netlist: CanonicalNetlist,
    parts: Mapping[str, PartDefinition],
) -> list[str]:
    """Return structural netlist hard errors from uncertain_items and live topology."""
    errors: list[str] = []
    reported_missing_pwr_refs: set[str] = set()

    for item in netlist.uncertain_items:
        if item.blocking_kind == "structural_error" or item.item_id.startswith(
            _STRUCTURAL_UNCERTAIN_PREFIXES
        ):
            errors.append(f"[{item.item_id}] ({item.target_ref}): {item.message}")
            if item.item_id.startswith("unc_missing_power_unit_"):
                reported_missing_pwr_refs.add(item.target_ref)

    connected_pins_by_ref: dict[str, set[str]] = {}
    for net in netlist.nets:
        for node in net.nodes:
            connected_pins_by_ref.setdefault(node.refdes, set()).add(node.logical_pin)

    for comp in netlist.components:
        if comp.refdes in reported_missing_pwr_refs:
            continue
        part_def = parts.get(comp.part_def_id)
        if (
            part_def is None
            or not part_def.swappable_subunits
            or part_def.internal_shorted_pin_groups
        ):
            continue
        conn_pins = connected_pins_by_ref.get(comp.refdes, set())
        if not conn_pins:
            continue
        for group in part_def.swappable_subunits:
            if not group.shared_fixed_pins:
                continue
            has_active_subunit = any(
                len(set(unit.ordered_pins) & conn_pins) >= 2 for unit in group.units
            )
            if not has_active_subunit:
                continue
            missing_pwr = [p for p in group.shared_fixed_pins if p not in conn_pins]
            if missing_pwr:
                pin_names = {p.logical_pin: p.pin_name for p in part_def.pins}
                missing_desc = ", ".join(
                    f"pin {p}({pin_names.get(p, p)})" for p in missing_pwr
                )
                errors.append(
                    f"Multi-unit IC {comp.refdes} ({comp.part_def_id}) has active subunit(s) "
                    f"but is missing shared power/ground pin(s): {missing_desc}"
                )
                reported_missing_pwr_refs.add(comp.refdes)
                break

    return errors


def validate_pin_swap_map(
    part_def: PartDefinition,
    variant: MountingVariant,
    pin_swap_map: Mapping[str, str],
    instance_overrides: InstanceOverrides | None = None,
) -> None:
    """Enforce 4.11 #5.1-#5.4 pin-mapping invariants for a ComponentInstance placement."""
    logical_pin_set = {p.logical_pin for p in part_def.pins}
    physical_pin_set = {p.physical_pin for p in variant.pins}

    # 5.1: All keys in pin_swap_map must exist in PartDefinition.pins
    for lpin in pin_swap_map:
        if lpin not in logical_pin_set:
            raise ValueError(
                f"pin_swap_map key {lpin!r} does not exist in PartDefinition {part_def.part_def_id!r}"
            )

    effective_map: dict[str, str] = {lpin: pin_swap_map.get(lpin, lpin) for lpin in logical_pin_set}

    # 5.2: All target physical_pins must exist in MountingVariant.pins
    for lpin, ppin in effective_map.items():
        if ppin not in physical_pin_set:
            raise ValueError(
                f"Mapped physical_pin {ppin!r} (for logical_pin {lpin!r}) "
                f"does not exist in MountingVariant {variant.variant_id!r}"
            )

    # 5.4: Strict injectivity unless explicitly in allow_shared_physical_pin_groups
    shared_groups = [set(g) for g in part_def.allow_shared_physical_pin_groups]
    by_phys: dict[str, list[str]] = {}
    for lpin, ppin in effective_map.items():
        by_phys.setdefault(ppin, []).append(lpin)

    for ppin, lpins in by_phys.items():
        if len(lpins) > 1:
            allowed = any(set(lpins).issubset(sg) for sg in shared_groups)
            if not allowed:
                raise ValueError(
                    f"Multiple logical pins {lpins} mapped to same physical_pin {ppin!r} "
                    f"without allow_shared_physical_pin_groups in {part_def.part_def_id!r}"
                )

    # 5.3: Swaps must respect swappable_subunits, swappable_pin_groups, and instance_overrides
    disable_pin_swap = instance_overrides.disable_pin_swap if instance_overrides else False
    disable_subunit_swap = instance_overrides.disable_subunit_swap if instance_overrides else False

    pin_groups = [set(g) for g in part_def.swappable_pin_groups]
    accounted_swapped_pins: set[str] = set()

    for sg in part_def.swappable_subunits:
        unit_pin_lists = {u.unit_id: tuple(u.ordered_pins) for u in sg.units}
        unit_pin_sets = {u.unit_id: set(u.ordered_pins) for u in sg.units}
        all_sg_unit_pins = {p for pins in unit_pin_lists.values() for p in pins}
        any_swapped = any(effective_map[p] != p for p in all_sg_unit_pins)
        if not any_swapped:
            continue

        for fixed_pin in sg.shared_fixed_pins:
            if effective_map[fixed_pin] != fixed_pin:
                raise ValueError(
                    f"Shared fixed pin {fixed_pin!r} in SubunitSwapGroup {sg.group_id!r} cannot be swapped"
                )

        mapped_targets: list[str] = []
        any_subunit_moved = False
        any_intra_pin_swapped = False
        for u in sg.units:
            mapped_tuple = tuple(effective_map[p] for p in u.ordered_pins)
            mapped_set = set(mapped_tuple)
            matched_unit_id = next(
                (uid for uid, uset in unit_pin_sets.items() if uset == mapped_set),
                None,
            )
            if matched_unit_id is None:
                raise ValueError(
                    f"Partial or invalid subunit swap for unit {u.unit_id!r} in {sg.group_id!r}: "
                    f"mapped pins {mapped_tuple} do not match any complete unit"
                )
            mapped_targets.append(matched_unit_id)
            if matched_unit_id != u.unit_id:
                any_subunit_moved = True

            target_pins = unit_pin_lists[matched_unit_id]
            for src_pin, expected_target, actual_target in zip(
                u.ordered_pins, target_pins, mapped_tuple, strict=True
            ):
                if actual_target == expected_target:
                    continue
                any_intra_pin_swapped = True
                target_idx = target_pins.index(actual_target)
                src_counterpart = u.ordered_pins[target_idx]
                in_target_grp = any(
                    expected_target in g and actual_target in g for g in pin_groups
                )
                in_source_grp = any(
                    src_pin in g and src_counterpart in g for g in pin_groups
                )
                if not (in_target_grp and in_source_grp):
                    raise ValueError(
                        f"Illegal intra-unit pin swap {src_pin!r}->{actual_target!r} "
                        f"in unit {u.unit_id!r} of {sg.group_id!r}: "
                        "not in any swappable_pin_groups"
                    )

        if len(set(mapped_targets)) != len(sg.units):
            raise ValueError(f"Subunit swap in {sg.group_id!r} is not a bijection")

        if any_subunit_moved and disable_subunit_swap:
            raise ValueError(
                f"Subunit swap in group {sg.group_id!r} is disabled by instance_overrides"
            )
        if any_intra_pin_swapped and disable_pin_swap:
            raise ValueError(
                f"Pin swap in subunit group {sg.group_id!r} is disabled by instance_overrides"
            )

        accounted_swapped_pins.update(p for p in all_sg_unit_pins if effective_map[p] != p)

    for lpin, ppin in effective_map.items():
        if lpin == ppin or lpin in accounted_swapped_pins:
            continue
        if disable_pin_swap:
            raise ValueError(f"Pin swap {lpin!r}->{ppin!r} is disabled by instance_overrides")
        matching_group = next((g for g in pin_groups if lpin in g and ppin in g), None)
        if matching_group is None:
            raise ValueError(
                f"Illegal pin swap {lpin!r}->{ppin!r} in PartDefinition {part_def.part_def_id!r}: "
                "not in any swappable_pin_groups or swappable_subunits"
            )


def _dump_locked_placement(lp: LockedPlacement) -> dict[str, Any]:
    dumped = lp.model_dump(mode="json", exclude_none=True)
    if "pin_swap_map" in dumped:
        dumped["pin_swap_map"] = normalize_pin_swap_map(dumped["pin_swap_map"])
    return dumped


def _extract_effective_constraints(constraints: DesignConstraints) -> dict[str, Any]:
    """Filter DesignConstraints to only confirmed/effective rules for content hashing (4.8 A)."""
    return {
        "functional_groups": [
            g.model_dump(mode="json") for g in constraints.functional_groups if g.confirmed_by_user
        ],
        "proximity_rules": [
            r.model_dump(mode="json") for r in constraints.proximity_rules if r.confirmed_by_user
        ],
        "edge_preferences": [e.model_dump(mode="json") for e in constraints.edge_preferences],
        "isolation_rules": [
            r.model_dump(mode="json") for r in constraints.isolation_rules if r.confirmed_by_user
        ],
        "grounding_rules": [
            r.model_dump(mode="json") for r in constraints.grounding_rules if r.confirmed_by_user
        ],
        "net_routing_rules": [r.model_dump(mode="json") for r in constraints.net_routing_rules],
        "test_points": [t.model_dump(mode="json") for t in constraints.test_points],
        "locked_placements": [_dump_locked_placement(lp) for lp in constraints.locked_placements],
        "craft_preferences": constraints.craft_preferences.model_dump(mode="json"),
    }


def compute_candidate_content_hash(
    board: BoardSpec,
    netlist: CanonicalNetlist,
    parts: Mapping[str, PartDefinition],
    footprints: Mapping[str, FootprintDef],
    candidate: LayoutCandidate,
    constraints: DesignConstraints,
) -> str:
    """Compute RFC 8785 (JCS) + SHA-256 dependency hash for a LayoutCandidate (Section 4.8 A)."""
    referenced_part_ids = sorted({c.part_def_id for c in netlist.components if c.part_def_id in parts})
    referenced_fp_ids = sorted({c.footprint_id for c in netlist.components if c.footprint_id in footprints})

    payload = {
        "board": board.model_dump(mode="json"),
        "netlist": netlist.model_dump(mode="json"),
        "parts": {pid: parts[pid].model_dump(mode="json") for pid in referenced_part_ids},
        "footprints": {fid: footprints[fid].model_dump(mode="json") for fid in referenced_fp_ids},
        "placements": [p.model_dump(mode="json") for p in candidate.placements],
        "routing": candidate.routing.model_dump(mode="json"),
        "effective_constraints": _extract_effective_constraints(constraints),
    }
    return compute_sha256_jcs(payload)


class ProjectDocument(PerfModel):
    """Top-level .perfproj.json single-file project document (Section 4.2)."""

    schema_version: str = Field(default=SCHEMA_VERSION, pattern=r"^\d+\.\d+\.\d+$")
    project_id: str = Field(min_length=1)
    revision: int = Field(default=1, ge=1)
    name: str = Field(min_length=1)
    created_at: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)
    board: BoardSpec
    netlist: CanonicalNetlist
    parts: dict[str, PartDefinition] = Field(default_factory=dict)
    footprints: dict[str, FootprintDef] = Field(default_factory=dict)
    constraints: DesignConstraints = Field(default_factory=DesignConstraints)
    candidates: list[LayoutCandidate] = Field(default_factory=list)
    active_candidate_id: str | None = None
    soldering_guide: SolderingGuide | None = None
    scoring_config: ScoringConfig = Field(default_factory=ScoringConfig)
    audit_log: list[AuditLogEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_project_invariants(self) -> ProjectDocument:
        # 4.11 #1: Reference integrity
        comp_by_refdes = {c.refdes: c for c in self.netlist.components}
        for comp in self.netlist.components:
            if comp.part_def_id not in self.parts:
                raise ValueError(
                    f"Component {comp.refdes!r} references missing part_def_id {comp.part_def_id!r}"
                )
            if comp.footprint_id not in self.footprints:
                raise ValueError(
                    f"Component {comp.refdes!r} references missing footprint_id {comp.footprint_id!r}"
                )

            part_def = self.parts[comp.part_def_id]
            valid_logical_pins = {p.logical_pin for p in part_def.pins}
            for nc_pin in comp.nc_pins:
                if nc_pin not in valid_logical_pins:
                    raise ValueError(
                        f"Component {comp.refdes!r} nc_pin {nc_pin!r} not found in PartDefinition {part_def.part_def_id!r}"
                    )

        for net in self.netlist.nets:
            for node in net.nodes:
                comp = comp_by_refdes[node.refdes]
                part_def = self.parts[comp.part_def_id]
                valid_logical_pins = {p.logical_pin for p in part_def.pins}
                if node.logical_pin not in valid_logical_pins:
                    raise ValueError(
                        f"Net {net.net_id!r} node {node.refdes}.{node.logical_pin} "
                        f"not found in PartDefinition {part_def.part_def_id!r}"
                    )

        candidate_ids = {c.candidate_id for c in self.candidates}
        if self.active_candidate_id is not None and self.active_candidate_id not in candidate_ids:
            raise ValueError(
                f"active_candidate_id {self.active_candidate_id!r} not found in candidates"
            )

        for lp in self.constraints.locked_placements:
            comp = comp_by_refdes.get(lp.refdes)
            if comp is None:
                raise ValueError(
                    f"LockedPlacement references unknown refdes {lp.refdes!r}"
                )
            part_def = self.parts[comp.part_def_id]
            fp_def = self.footprints[comp.footprint_id]
            variant = next(
                (v for v in fp_def.mounting_variants if v.variant_id == lp.variant_id),
                None,
            )
            if variant is None:
                raise ValueError(
                    f"LockedPlacement {lp.refdes!r} references unknown variant_id {lp.variant_id!r} "
                    f"in footprint {fp_def.footprint_id!r}"
                )
            if lp.pin_swap_map is not None:
                validate_pin_swap_map(part_def, variant, lp.pin_swap_map, comp.instance_overrides)

        # 4.11 #5.1-#5.6: Validate every LayoutCandidate's placements & routing bindings against geometry_kernel
        pin_nets_by_ref_lpin: dict[tuple[str, str], set[str]] = {}
        for net in self.netlist.nets:
            for node in net.nodes:
                pin_nets_by_ref_lpin.setdefault((node.refdes, node.logical_pin), set()).add(net.net_id)
        for comp in self.netlist.components:
            pdef = self.parts[comp.part_def_id]
            for grp in pdef.internal_shorted_pin_groups:
                grp_nets: set[str] = set()
                for gp in grp:
                    grp_nets.update(pin_nets_by_ref_lpin.get((comp.refdes, gp), set()))
                if grp_nets:
                    for gp in grp:
                        pin_nets_by_ref_lpin.setdefault((comp.refdes, gp), set()).update(grp_nets)

        for candidate in self.candidates:
            occupied_holes: dict[GridPoint, tuple[str, str]] = {}
            pl_by_refdes = {pl.refdes: pl for pl in candidate.placements}
            for pl in candidate.placements:
                comp = comp_by_refdes.get(pl.refdes)
                if comp is None:
                    raise ValueError(
                        f"Candidate {candidate.candidate_id!r} placement references unknown refdes {pl.refdes!r}"
                    )
                part_def = self.parts[comp.part_def_id]
                fp_def = self.footprints[comp.footprint_id]
                variant = next((v for v in fp_def.mounting_variants if v.variant_id == pl.variant_id), None)
                if variant is None:
                    raise ValueError(
                        f"Placement {pl.refdes!r} references unknown variant_id {pl.variant_id!r} "
                        f"in footprint {fp_def.footprint_id!r}"
                    )

                validate_pin_swap_map(part_def, variant, pl.pin_swap_map, comp.instance_overrides)

                valid_logical_pins = {p.logical_pin for p in part_def.pins}
                phys_by_id = {p.physical_pin: p for p in variant.pins}

                for lpin, coord in pl.pin_grid_map.items():
                    if lpin not in valid_logical_pins:
                        raise ValueError(
                            f"Placement {pl.refdes!r} pin_grid_map key {lpin!r} "
                            f"not in PartDefinition {part_def.part_def_id!r}"
                        )
                    ppin = pl.pin_swap_map.get(lpin, lpin)
                    spec = phys_by_id.get(ppin)
                    if spec is None:
                        raise ValueError(
                            f"Placement {pl.refdes!r} mapped pin {ppin!r} not in variant {variant.variant_id!r}"
                        )
                    expected_coord = geometry_kernel.place_local_pin_to_grid(
                        pl.origin, spec.dx, spec.dy, pl.rotation
                    )
                    if coord != expected_coord:
                        raise ValueError(
                            f"Placement {pl.refdes!r} pin {lpin!r} grid {coord} does not match "
                            f"geometry_kernel expected {expected_coord}"
                        )

                    existing = occupied_holes.get(coord)
                    if existing is not None:
                        prev_refdes, prev_ppin = existing
                        if (prev_refdes, prev_ppin) != (pl.refdes, ppin):
                            raise ValueError(
                                f"Hole {coord} collision between {prev_refdes}.{prev_ppin} and {pl.refdes}.{ppin}"
                            )
                    else:
                        occupied_holes[coord] = (pl.refdes, ppin)

            # Validate BentLeadBridge source_refdes / source_physical_pin binding to path_points[0] and net_id
            for br in candidate.routing.bent_lead_bridges:
                src_pl = pl_by_refdes.get(br.source_refdes)
                if src_pl is None:
                    raise ValueError(
                        f"BentLeadBridge {br.bridge_id!r} references unplaced source_refdes {br.source_refdes!r}"
                    )
                matched_lpins = [
                    lpin
                    for lpin, pt in src_pl.pin_grid_map.items()
                    if src_pl.pin_swap_map.get(lpin, lpin) == br.source_physical_pin
                ]
                if not matched_lpins:
                    raise ValueError(
                        f"BentLeadBridge {br.bridge_id!r} source {br.source_refdes}.{br.source_physical_pin} "
                        "not found in placement pin_grid_map"
                    )
                src_coord = src_pl.pin_grid_map[matched_lpins[0]]
                if src_coord != br.path_points[0]:
                    raise ValueError(
                        f"BentLeadBridge {br.bridge_id!r} source {br.source_refdes} physical pin "
                        f"{br.source_physical_pin} is at {src_coord}, not path_points[0] ({br.path_points[0]})"
                    )
                src_nets: set[str] = set()
                for lp in matched_lpins:
                    src_nets.update(pin_nets_by_ref_lpin.get((br.source_refdes, lp), set()))
                if br.net_id not in src_nets:
                    raise ValueError(
                        f"BentLeadBridge {br.bridge_id!r} source {br.source_refdes} physical pin "
                        f"{br.source_physical_pin} belongs to nets {sorted(src_nets)}, not {br.net_id!r}"
                    )

        return self

    def is_soldering_guide_outdated(self) -> bool:
        """Return True if soldering_guide is missing, marked outdated, or its hash mismatches active candidate."""
        if self.soldering_guide is None:
            return True
        if self.soldering_guide.is_outdated:
            return True
        if self.active_candidate_id is None:
            return True
        active = next((c for c in self.candidates if c.candidate_id == self.active_candidate_id), None)
        if active is None:
            return True
        current_hash = compute_candidate_content_hash(
            self.board,
            self.netlist,
            self.parts,
            self.footprints,
            active,
            self.constraints,
        )
        return self.soldering_guide.candidate_content_hash != current_hash
