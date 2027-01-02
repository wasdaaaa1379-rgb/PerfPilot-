"""Unit tests for Stage 10B-1: LockedPlacement.pin_swap_map closed loop & backward compatibility."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from perfpilot import geometry_kernel as gk
from perfpilot.drc import evaluate_candidate
from perfpilot.library.boards import get_board_preset
from perfpilot.library.parts import resolve_libraries_for_netlist
from perfpilot.models.common import GridPoint
from perfpilot.models.constraints import (
    DesignConstraints,
    LockedPlacement,
    normalize_pin_swap_map,
)
from perfpilot.models.netlist import (
    CanonicalNetlist,
    ComponentInstance,
    NetDef,
    NetNode,
    VerificationChecklist,
)
from perfpilot.models.project import ProjectDocument
from perfpilot.solver import solve_project


def _make_verified_multi_part_project(
    locked_placements: list[LockedPlacement],
) -> ProjectDocument:
    """Build a valid multi-component project containing LM358, 74HC00, switch_tact, R1, and R2."""
    components = [
        ComponentInstance(
            refdes="U1",
            value="LM358",
            part_def_id="ic_lm358",
            footprint_id="dip_8_socket",
            polarity_verified=True,
        ),
        ComponentInstance(
            refdes="U2",
            value="74HC00",
            part_def_id="ic_74hc00",
            footprint_id="dip_14_socket",
            polarity_verified=True,
        ),
        ComponentInstance(
            refdes="SW1",
            value="TACT",
            part_def_id="switch_tact",
            footprint_id="tact_switch_6x6",
            polarity_verified=True,
        ),
        ComponentInstance(
            refdes="R1",
            value="10k",
            part_def_id="res_generic",
            footprint_id="axial_0.25w",
            polarity_verified=True,
        ),
        ComponentInstance(
            refdes="R2",
            value="10k",
            part_def_id="res_generic",
            footprint_id="axial_0.25w",
            polarity_verified=True,
        ),
    ]
    nets = [
        NetDef(
            net_id="VCC",
            name="VCC",
            net_class="power",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="U1", logical_pin="8"),
                NetNode(refdes="U2", logical_pin="14"),
                NetNode(refdes="R1", logical_pin="1"),
            ],
        ),
        NetDef(
            net_id="GND",
            name="GND",
            net_class="ground",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="U1", logical_pin="4"),
                NetNode(refdes="U2", logical_pin="7"),
                NetNode(refdes="SW1", logical_pin="3"),
                NetNode(refdes="R2", logical_pin="2"),
            ],
        ),
        NetDef(
            net_id="SIG_A",
            name="SIG_A",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="R1", logical_pin="2"),
                NetNode(refdes="SW1", logical_pin="1"),
                NetNode(refdes="U1", logical_pin="3"),
            ],
        ),
        NetDef(
            net_id="SIG_B",
            name="SIG_B",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="U1", logical_pin="1"),
                NetNode(refdes="U1", logical_pin="2"),
                NetNode(refdes="U2", logical_pin="1"),
                NetNode(refdes="U2", logical_pin="2"),
            ],
        ),
        NetDef(
            net_id="SIG_OUT",
            name="SIG_OUT",
            net_class="signal",
            verified_by_user=True,
            nodes=[
                NetNode(refdes="U2", logical_pin="3"),
                NetNode(refdes="R2", logical_pin="1"),
            ],
        ),
    ]
    netlist = CanonicalNetlist(
        source_type="manual",
        components=components,
        nets=nets,
        verification_checklist=VerificationChecklist(
            power_nets_checked=True,
            ic_pins_checked=True,
            polarity_checked=True,
            all_uncertains_resolved=True,
        ),
    )
    parts, footprints = resolve_libraries_for_netlist(netlist)
    return ProjectDocument(
        project_id="locked_pin_swap_test",
        name="Locked Pin Swap Test",
        created_at="2027-01-02T00:00:00+00:00",
        updated_at="2027-01-02T00:00:00+00:00",
        board=get_board_preset("perf_7x9cm"),
        netlist=netlist,
        parts=parts,
        footprints=footprints,
        constraints=DesignConstraints(locked_placements=locked_placements),
    )


def test_locked_pin_swap_preserved_through_solve_project() -> None:
    """Locking LM358, 74HC00, tact switch, and resistor with non-empty pin_swap_map survives solve_project + DRC."""
    lm358_swap = {"1": "7", "2": "6", "3": "5", "7": "1", "6": "2", "5": "3"}
    hc00_swap = {"1": "2", "2": "1", "4": "5", "5": "4"}
    tact_swap = {"1": "3", "2": "4", "3": "1", "4": "2"}
    res_swap = {"1": "2", "2": "1"}

    locked = [
        LockedPlacement(
            refdes="U1",
            origin=GridPoint(x=3, y=3),
            rotation=0,
            variant_id="standard",
            pin_swap_map=lm358_swap,
        ),
        LockedPlacement(
            refdes="U2",
            origin=GridPoint(x=12, y=3),
            rotation=0,
            variant_id="standard",
            pin_swap_map=hc00_swap,
        ),
        LockedPlacement(
            refdes="SW1",
            origin=GridPoint(x=4, y=12),
            rotation=90,
            variant_id="standard",
            pin_swap_map=tact_swap,
        ),
        LockedPlacement(
            refdes="R1",
            origin=GridPoint(x=12, y=14),
            rotation=0,
            variant_id="axial_flat_3",
            pin_swap_map=res_swap,
        ),
    ]
    doc = _make_verified_multi_part_project(locked)
    cand = solve_project(
        doc,
        strategy_profile="easy_solder",
        timeout_sec=12.0,
        seed=42,
        confirm_verified=True,
    )

    assert cand.evaluation.drc_passed is True, [v.message for v in cand.evaluation.violations]
    assert cand.evaluation.software_solderable is True
    assert not any(v.code == "locked_placement_violation" for v in cand.evaluation.violations)

    pl_by_ref = {pl.refdes: pl for pl in cand.placements}
    for lp in locked:
        pl = pl_by_ref[lp.refdes]
        assert pl.is_locked is True
        assert pl.origin == lp.origin
        assert pl.rotation == lp.rotation
        assert pl.variant_id == lp.variant_id
        assert normalize_pin_swap_map(pl.pin_swap_map) == normalize_pin_swap_map(lp.pin_swap_map)

        comp = next(c for c in doc.netlist.components if c.refdes == lp.refdes)
        part_def = doc.parts[comp.part_def_id]
        fp_def = doc.footprints[comp.footprint_id]
        var = next(v for v in fp_def.mounting_variants if v.variant_id == lp.variant_id)
        expected_pins, _, _ = gk.compute_placement_geometry(
            var,
            lp.origin,
            lp.rotation,
            doc.board,
            logical_pins=[p.logical_pin for p in part_def.pins],
            pin_swap_map=normalize_pin_swap_map(lp.pin_swap_map),
        )
        assert pl.pin_grid_map == expected_pins

    assert pl_by_ref["R2"].is_locked is False


def test_tampered_locked_pin_swap_triggers_drc_violation() -> None:
    """Tampering a locked component's pin_swap_map triggers locked_placement_violation (error)."""
    res_swap = {"1": "2", "2": "1"}
    locked = [
        LockedPlacement(
            refdes="R1",
            origin=GridPoint(x=12, y=14),
            rotation=0,
            variant_id="axial_flat_3",
            pin_swap_map=res_swap,
        )
    ]
    doc = _make_verified_multi_part_project(locked)
    cand = solve_project(
        doc,
        strategy_profile="easy_solder",
        timeout_sec=10.0,
        seed=42,
        confirm_verified=True,
    )
    assert cand.evaluation.drc_passed is True

    # Identity entries in LockedPlacement should normalize cleanly without false positive
    doc_with_identity = doc.model_copy(
        update={
            "constraints": DesignConstraints(
                locked_placements=[
                    LockedPlacement(
                        refdes="R1",
                        origin=GridPoint(x=12, y=14),
                        rotation=0,
                        variant_id="axial_flat_3",
                        pin_swap_map={"1": "2", "2": "1"},
                    )
                ]
            )
        }
    )
    clean_eval = evaluate_candidate(doc_with_identity, cand.placements, cand.routing)
    assert not any(v.code == "locked_placement_violation" for v in clean_eval.violations)

    # Tamper R1's pin_swap_map back to {} while keeping geometry_kernel-consistent pin_grid_map
    comp_r1 = next(c for c in doc.netlist.components if c.refdes == "R1")
    var_r1 = next(
        v for v in doc.footprints[comp_r1.footprint_id].mounting_variants if v.variant_id == "axial_flat_3"
    )
    tampered_pins, _, _ = gk.compute_placement_geometry(
        var_r1,
        GridPoint(x=12, y=14),
        0,
        doc.board,
        logical_pins=["1", "2"],
        pin_swap_map={},
    )
    tampered_placements = [
        (
            pl.model_copy(update={"pin_swap_map": {}, "pin_grid_map": tampered_pins})
            if pl.refdes == "R1"
            else pl
        )
        for pl in cand.placements
    ]
    tampered_eval = evaluate_candidate(doc, tampered_placements, cand.routing)
    lock_viols = [v for v in tampered_eval.violations if v.code == "locked_placement_violation"]
    assert len(lock_viols) == 1
    assert lock_viols[0].severity == "error"
    assert lock_viols[0].action_level == "blocking_error"
    assert "R1" in lock_viols[0].involved_refdes
    assert tampered_eval.drc_passed is False


def test_invalid_locked_placement_raises_value_error() -> None:
    """Invalid pin_swap_map, unknown variant_id, or unknown refdes on LockedPlacement fails validation."""
    # 1. Illegal pin swap on LM358 fixed power pins (4 <-> 8)
    with pytest.raises((ValueError, ValidationError), match="Shared fixed pin|Illegal pin swap"):
        _make_verified_multi_part_project(
            [
                LockedPlacement(
                    refdes="U1",
                    origin=GridPoint(x=3, y=3),
                    rotation=0,
                    variant_id="standard",
                    pin_swap_map={"4": "8", "8": "4"},
                )
            ]
        )

    # 2. Non-existent pin key in pin_swap_map
    with pytest.raises((ValueError, ValidationError), match="pin_swap_map key"):
        _make_verified_multi_part_project(
            [
                LockedPlacement(
                    refdes="R1",
                    origin=GridPoint(x=12, y=14),
                    rotation=0,
                    variant_id="axial_flat_3",
                    pin_swap_map={"99": "99"},
                )
            ]
        )

    # 3. Unknown variant_id
    with pytest.raises((ValueError, ValidationError), match="unknown variant_id"):
        _make_verified_multi_part_project(
            [
                LockedPlacement(
                    refdes="R1",
                    origin=GridPoint(x=12, y=14),
                    rotation=0,
                    variant_id="nonexistent_variant",
                )
            ]
        )

    # 4. Unknown refdes
    with pytest.raises((ValueError, ValidationError), match="unknown refdes"):
        _make_verified_multi_part_project(
            [
                LockedPlacement(
                    refdes="R999",
                    origin=GridPoint(x=12, y=14),
                    rotation=0,
                    variant_id="axial_flat_3",
                )
            ]
        )


def test_legacy_locked_placement_without_pin_swap_map_backward_compatible() -> None:
    """Legacy LockedPlacement JSON omitting pin_swap_map deserializes with None and does not false-trigger DRC."""
    legacy_json = json.dumps(
        {
            "refdes": "R1",
            "origin": {"x": 12, "y": 14},
            "rotation": 0,
            "variant_id": "axial_flat_3",
        }
    )
    lp = LockedPlacement.model_validate_json(legacy_json)
    assert lp.pin_swap_map is None

    doc = _make_verified_multi_part_project([lp])
    assert doc.schema_version == "2.2.0"

    cand = solve_project(
        doc,
        strategy_profile="easy_solder",
        timeout_sec=10.0,
        seed=42,
        confirm_verified=True,
    )
    assert cand.evaluation.drc_passed is True

    # Even if placement has a non-empty swap map, legacy lp.pin_swap_map=None must not report swap mismatch
    comp_r1 = next(c for c in doc.netlist.components if c.refdes == "R1")
    var_r1 = next(
        v for v in doc.footprints[comp_r1.footprint_id].mounting_variants if v.variant_id == "axial_flat_3"
    )
    swapped_pins, _, _ = gk.compute_placement_geometry(
        var_r1,
        GridPoint(x=12, y=14),
        0,
        doc.board,
        logical_pins=["1", "2"],
        pin_swap_map={"1": "2", "2": "1"},
    )
    swapped_placements = [
        (
            pl.model_copy(
                update={"pin_swap_map": {"1": "2", "2": "1"}, "pin_grid_map": swapped_pins}
            )
            if pl.refdes == "R1"
            else pl
        )
        for pl in cand.placements
    ]
    eval_res = evaluate_candidate(doc, swapped_placements, cand.routing)
    assert not any(v.code == "locked_placement_violation" for v in eval_res.violations)
