"""Clean modular routing orchestrator (M4): NetTie setup, PathFinder routing, Lead-Routing, TestPoints, and SolderJoints."""

from __future__ import annotations

from collections.abc import Sequence

from perfpilot import geometry_kernel as gk
from perfpilot.drc.grid_state import expand_routing_to_segments, project_board_state
from perfpilot.models.common import GridPoint
from perfpilot.models.layout import (
    NetTieRealization,
    PlacementItem,
    RoutingSolution,
    StrategyProfile,
    TestPointPad,
)
from perfpilot.models.project import ProjectDocument
from perfpilot.solver.lead_router import promote_traces_to_bent_leads
from perfpilot.solver.pathfinder import run_pathfinder_routing


def _assign_stack_orders(routing: RoutingSolution, project: ProjectDocument) -> None:
    """Assign ascending stack_order (0, 1, ...) to crossing insulated segments on the same layer."""
    for layer_name in ("top_insulated", "bottom_insulated"):
        segs = [s for s in routing.physical_segments if s.layer == layer_name]
        if len(segs) < 2:
            continue
        stacks = gk.find_insulated_wire_stacks(
            [(s.waypoints, s.net_id, s.height_mm) for s in segs],
            project.board,
        )
        for _pt, idxs, _tot_h in stacks:
            for order_rank, seg_i in enumerate(idxs):
                if segs[seg_i].stack_order < order_rank:
                    segs[seg_i].stack_order = order_rank


def _realize_net_ties(project: ProjectDocument) -> list[NetTieRealization]:
    out: list[NetTieRealization] = []
    for tie in project.netlist.net_ties:
        if not tie.confirmed_by_user:
            continue
        if tie.implementation == "single_pad_bridge":
            out.append(
                NetTieRealization(
                    tie_id=tie.tie_id,
                    implementation="single_pad_bridge",
                    pad=tie.anchor_pad,
                )
            )
        else:
            out.append(
                NetTieRealization(
                    tie_id=tie.tie_id,
                    implementation="zero_ohm_resistor",
                    bound_resistor_refdes=tie.bound_resistor_refdes,
                )
            )
    return out


def _realize_test_points(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    routing: RoutingSolution,
) -> list[TestPointPad]:
    if not project.constraints.test_points:
        return []
    state = project_board_state(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        placements,
        routing,
    )
    gnd_nets = {n.net_id for n in project.netlist.nets if n.net_class == "ground"}
    gnd_pads = [pt for pt, nets in state.pad_nets.items() if nets & gnd_nets]

    out: list[TestPointPad] = []
    for req in project.constraints.test_points:
        net_pads = [pt for pt, nets in state.pad_nets.items() if req.net_id in nets]
        if not net_pads:
            continue
        best_pad = net_pads[0]
        paired_gnd: GridPoint | None = None
        if req.require_adjacent_gnd and gnd_pads:
            best_pair = min(
                ((p, gp) for p in net_pads for gp in gnd_pads),
                key=lambda pair: gk.manhattan_distance(pair[0], pair[1]),
            )
            best_pad, paired_gnd = best_pair
        out.append(
            TestPointPad(
                net_id=req.net_id,
                label=req.label,
                pad=best_pad,
                paired_gnd_pad=paired_gnd,
            )
        )
    return out


def route_board(
    project: ProjectDocument,
    placements: Sequence[PlacementItem],
    strategy_profile: StrategyProfile = "easy_solder",
    seed: int = 42,
    *,
    deadline: float | None = None,
    max_rr_rounds: int = 12,
) -> RoutingSolution:
    """Route all nets onto the 7-layer perfboard model via PathFinder + factory long-lead direct folding."""
    _ = seed  # deterministic PathFinder tie-breaking
    pf = run_pathfinder_routing(
        board=project.board,
        netlist=project.netlist,
        parts=project.parts,
        footprints=project.footprints,
        constraints=project.constraints,
        placements=placements,
        strategy_profile=strategy_profile,
        critical_solder_attachments=project.scoring_config.critical_solder_attachments,
        deadline=deadline,
        max_negotiation_iters=max(4, max_rr_rounds),
    )

    bare_traces, bent_bridges = promote_traces_to_bent_leads(
        bare_traces=pf.bare_traces,
        placements=placements,
        netlist=project.netlist,
        footprints=project.footprints,
        craft=project.constraints.craft_preferences,
        occupied_holes=pf.occupied_holes,
    )

    routing = RoutingSolution(
        bottom_bare_traces=bare_traces,
        bent_lead_bridges=bent_bridges,
        top_insulated_jumpers=pf.top_jumpers,
        bottom_insulated_wires=pf.bottom_ok_wires,
        net_tie_realizations=_realize_net_ties(project),
        unrouted_nets=pf.unrouted_nets,
    )

    routing.test_point_pads = _realize_test_points(project, placements, routing)
    routing.physical_segments = expand_routing_to_segments(
        placements,
        routing,
        project.netlist,
        project.parts,
        project.footprints,
    )
    _assign_stack_orders(routing, project)

    projected = project_board_state(
        project.board,
        project.netlist,
        project.parts,
        project.footprints,
        placements,
        routing,
    )
    routing.solder_joints = sorted(
        projected.board_grid_state.solder_joint_occupancy.values(),
        key=lambda sj: (sj.coord.y, sj.coord.x),
    )
    return routing
