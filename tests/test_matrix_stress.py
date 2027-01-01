"""Stage 6.2 slow stress tests (DESIGN.md Section 6.2 categories 2 & 7)."""

from __future__ import annotations

import ctypes
import os
import platform
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

from perfpilot.drc import evaluate_candidate
from perfpilot.library import get_board_preset, resolve_libraries_for_netlist
from perfpilot.models import (
    SCHEMA_VERSION,
    EdgeMarginMM,
    BoardSizeMM,
    BoardSpec,
    CanonicalNetlist,
    ComponentInstance,
    DesignConstraints,
    NetDef,
    NetNode,
    ProjectDocument,
)
from perfpilot.solver import solve_project
from perfpilot.storage import save_project


def _machine_env_summary() -> str:
    cpu = platform.processor() or platform.machine() or "unknown_cpu"
    cores = os.cpu_count() or 0
    ram_gb = "unknown"
    if sys.platform == "win32":
        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
            ram_gb = f"{stat.ullTotalPhys / (1024 ** 3):.1f} GB"
    return f"cpu={cpu} ({cores} cores), ram={ram_gb}"


def _build_30x40_high_density_project() -> ProjectDocument:
    """Build a 30x40 board with 42 components and 85 real multi-terminal nets (>=2 nodes each, zero floating nets)."""
    board = BoardSpec(
        preset_id=None,
        board_type="isolated_pad",
        cols=30,
        rows=40,
        pitch_mm=2.54,
        board_size_mm=BoardSizeMM(width_mm=2.54 * 2 + 29 * 2.54, height_mm=2.54 * 2 + 39 * 2.54),
        edge_margin_mm=EdgeMarginMM(top=2.54, bottom=2.54, left=2.54, right=2.54),
        hole_diameter_mm=1.0,
        pad_outer_diameter_mm=1.8,
        manufacturing_tolerance_mm=0.2,
    )

    comps: list[ComponentInstance] = [
        ComponentInstance(refdes="MCU1", part_def_id="mod_stm32_bluepill", footprint_id="mod_stm32_bluepill", value="STM32F103"),
        ComponentInstance(refdes="ADC1", part_def_id="mod_ads1115", footprint_id="mod_adc_ads1115", value="ADS1115"),
    ]
    # 4x DIP-8 opamps (U1..U4)
    for i in range(1, 5):
        comps.append(ComponentInstance(refdes=f"U{i}", part_def_id="ic_ne5532", footprint_id="dip_8_socket", value="NE5532"))
    # 2x 7805 regulators (VR1..VR2)
    for i in range(1, 3):
        comps.append(ComponentInstance(refdes=f"VR{i}", part_def_id="reg_7805", footprint_id="to220_vertical", value="7805"))
    # 10x 6-pin headers (J1..J10)
    for i in range(1, 11):
        comps.append(ComponentInstance(refdes=f"J{i}", part_def_id="conn_header_6p", footprint_id="header_1x6", value="HDR6", header_interface_mode="mated_plug"))
    # 12x resistors (R1..R12)
    for i in range(1, 13):
        comps.append(ComponentInstance(refdes=f"R{i}", part_def_id="res_generic", footprint_id="axial_0.25w", value="10k"))
    # 10x ceramic caps (C1..C10)
    for i in range(1, 11):
        comps.append(ComponentInstance(refdes=f"C{i}", part_def_id="cap_ceramic", footprint_id="radial_cap_ceramic", value="100nF"))
    # 2x LEDs (D1..D2)
    for i in range(1, 3):
        comps.append(ComponentInstance(refdes=f"D{i}", part_def_id="led_generic", footprint_id="led_5mm", value="GREEN"))
    assert len(comps) == 42

    # Build 85 real multi-terminal nets (>= 2 pins each):
    vcc_nodes = [
        NetNode(refdes="VR1", logical_pin="3"),
        NetNode(refdes="MCU1", logical_pin="19"),
        NetNode(refdes="ADC1", logical_pin="1"),
        NetNode(refdes="U1", logical_pin="8"),
        NetNode(refdes="U2", logical_pin="8"),
        NetNode(refdes="U3", logical_pin="8"),
        NetNode(refdes="U4", logical_pin="8"),
        NetNode(refdes="J1", logical_pin="1"),
        NetNode(refdes="C1", logical_pin="1"),
        NetNode(refdes="C2", logical_pin="1"),
    ]
    gnd_nodes = [
        NetNode(refdes="VR1", logical_pin="2"),
        NetNode(refdes="VR2", logical_pin="2"),
        NetNode(refdes="MCU1", logical_pin="20"),
        NetNode(refdes="ADC1", logical_pin="2"),
        NetNode(refdes="U1", logical_pin="4"),
        NetNode(refdes="U2", logical_pin="4"),
        NetNode(refdes="U3", logical_pin="4"),
        NetNode(refdes="U4", logical_pin="4"),
        NetNode(refdes="J1", logical_pin="2"),
        NetNode(refdes="C1", logical_pin="2"),
        NetNode(refdes="C2", logical_pin="2"),
        NetNode(refdes="D1", logical_pin="2"),
        NetNode(refdes="D2", logical_pin="2"),
    ]
    v_in_nodes = [
        NetNode(refdes="J1", logical_pin="3"),
        NetNode(refdes="VR1", logical_pin="1"),
        NetNode(refdes="VR2", logical_pin="1"),
        NetNode(refdes="C3", logical_pin="1"),
    ]

    # Collect remaining free pins to form 82 distinct 2-pin signal nets (total 85 real nets)
    used_pins = {(n.refdes, n.logical_pin) for n in (vcc_nodes + gnd_nodes + v_in_nodes)}
    free_pins: list[NetNode] = []
    for c in comps:
        if c.refdes == "MCU1":
            plist = [str(p) for p in range(1, 41)]
        elif c.refdes == "ADC1":
            plist = [str(p) for p in range(1, 11)]
        elif c.refdes.startswith("VR"):
            plist = ["3"]
        elif c.refdes.startswith("U"):
            plist = ["1", "2", "3", "5", "6", "7"]
        elif c.refdes.startswith("J"):
            plist = ["1", "2", "3", "4", "5", "6"]
        elif c.refdes.startswith("R") or c.refdes.startswith("C"):
            plist = ["1", "2"]
        else:
            plist = ["1"]
        for p in plist:
            if (c.refdes, p) not in used_pins:
                free_pins.append(NetNode(refdes=c.refdes, logical_pin=p))

    nets: list[NetDef] = [
        NetDef(net_id="VCC_5V", name="VCC_5V", net_class="power", nodes=vcc_nodes, verified_by_user=True),
        NetDef(net_id="GND", name="GND", net_class="ground", nodes=gnd_nodes, verified_by_user=True),
        NetDef(net_id="VIN_9V", name="VIN_9V", net_class="power", nodes=v_in_nodes, verified_by_user=True),
    ]

    # Pair up free_pins from distinct components into 82 2-pin signal nets
    sig_seq = 1
    while len(nets) < 85 and len(free_pins) >= 2:
        a = free_pins.pop(0)
        partner_i = next((k for k, cand in enumerate(free_pins) if cand.refdes != a.refdes), None)
        if partner_i is None:
            continue
        b = free_pins.pop(partner_i)
        nets.append(
            NetDef(
                net_id=f"SIG_{sig_seq:02d}",
                name=f"SIG_{sig_seq:02d}",
                net_class="signal",
                nodes=[a, b],
                verified_by_user=True,
            )
        )
        sig_seq += 1

    assert len(nets) == 85, f"expected 85 nets, got {len(nets)}"

    nl = CanonicalNetlist(source_type="manual", components=comps, nets=nets)
    parts, fps = resolve_libraries_for_netlist(nl)
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id="cat2-30x40-stress",
        name="Cat2 30x40 High-Density Stress",
        created_at="2026-12-14T12:00:00+08:00",
        updated_at="2026-12-14T12:00:00+08:00",
        board=board,
        netlist=nl,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )


def _generate_random_project(seed: int) -> ProjectDocument:
    """Generate a valid random circuit (10..30 components, all multi-terminal >=2-pin nets)."""
    rng = random.Random(seed)
    n_comps = rng.randint(10, 30)
    board = get_board_preset("perf_7x9cm" if n_comps <= 20 else "perf_9x15cm")

    comps: list[ComponentInstance] = [
        ComponentInstance(refdes="J1", part_def_id="conn_header_4p", footprint_id="header_1x4", value="PWR_IO", header_interface_mode="mated_plug"),
        ComponentInstance(refdes="U1", part_def_id="ic_ne5532", footprint_id="dip_8_socket", value="NE5532"),
    ]
    if n_comps >= 18:
        comps.append(ComponentInstance(refdes="U2", part_def_id="ic_ne555", footprint_id="dip_8_socket", value="NE555"))

    pool_specs = [
        ("R", "res_generic", "axial_0.25w", "10k"),
        ("C", "cap_ceramic", "radial_cap_ceramic", "100nF"),
        ("D", "diode_1n4148", "axial_diode_do35", "1N4148"),
        ("L", "led_generic", "led_5mm", "LED"),
    ]
    counters = {"R": 1, "C": 1, "D": 1, "L": 1}
    while len(comps) < n_comps:
        prefix, pdef, fp, val = rng.choice(pool_specs)
        idx = counters[prefix]
        counters[prefix] += 1
        comps.append(ComponentInstance(refdes=f"{prefix}{idx}", part_def_id=pdef, footprint_id=fp, value=val))

    # Assign VCC & GND multi-terminal nets first
    vcc_nodes = [NetNode(refdes="J1", logical_pin="1"), NetNode(refdes="U1", logical_pin="8")]
    gnd_nodes = [NetNode(refdes="J1", logical_pin="2"), NetNode(refdes="U1", logical_pin="4")]
    if any(c.refdes == "U2" for c in comps):
        vcc_nodes.append(NetNode(refdes="U2", logical_pin="8"))
        gnd_nodes.append(NetNode(refdes="U2", logical_pin="1"))

    used = {(n.refdes, n.logical_pin) for n in (vcc_nodes + gnd_nodes)}
    free_pins: list[NetNode] = []
    for c in comps:
        if c.part_def_id == "ic_ne5532":
            plist = ["1", "2", "3", "5", "6", "7"]
        elif c.part_def_id == "ic_ne555":
            plist = ["2", "3", "4", "5", "6", "7"]
        elif c.part_def_id == "conn_header_4p":
            plist = ["3", "4"]
        else:
            plist = ["1", "2"]
        for p in plist:
            if (c.refdes, p) not in used:
                free_pins.append(NetNode(refdes=c.refdes, logical_pin=p))

    rng.shuffle(free_pins)
    nets: list[NetDef] = [
        NetDef(net_id="VCC", name="VCC", net_class="power", nodes=vcc_nodes, verified_by_user=True),
        NetDef(net_id="GND", name="GND", net_class="ground", nodes=gnd_nodes, verified_by_user=True),
    ]

    # Partition free_pins into 2-pin or 3-pin nets (every net >= 2 nodes from distinct components)
    sig_idx = 1
    while len(free_pins) >= 2:
        a = free_pins.pop()
        partner_i = next((k for k, cand in enumerate(free_pins) if cand.refdes != a.refdes), None)
        if partner_i is None:
            # Attach remaining pin to an existing signal net that doesn't contain a.refdes
            attached = False
            for net in nets[2:]:
                if all(n.refdes != a.refdes for n in net.nodes):
                    net.nodes.append(a)
                    attached = True
                    break
            if not attached:
                gnd_nodes.append(a)
            continue
        b = free_pins.pop(partner_i)
        nodes = [a, b]
        if len(free_pins) >= 3 and rng.random() < 0.25:
            third_i = next(
                (k for k, cand in enumerate(free_pins) if cand.refdes not in (a.refdes, b.refdes)),
                None,
            )
            if third_i is not None:
                nodes.append(free_pins.pop(third_i))
        nets.append(
            NetDef(
                net_id=f"N_{sig_idx:03d}",
                name=f"N_{sig_idx:03d}",
                net_class="signal",
                nodes=nodes,
                verified_by_user=True,
            )
        )
        sig_idx += 1

    # Any 1 leftover pin attaches to GND or an existing net without duplicate refdes
    if free_pins:
        rem = free_pins.pop()
        for net in nets[2:]:
            if all(n.refdes != rem.refdes for n in net.nodes):
                net.nodes.append(rem)
                break

    nl = CanonicalNetlist(source_type="manual", components=comps, nets=nets)
    parts, fps = resolve_libraries_for_netlist(nl)
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id=f"rand-{seed}",
        name=f"Random Circuit {seed}",
        created_at="2026-12-14T12:00:00+08:00",
        updated_at="2026-12-14T12:00:00+08:00",
        board=board,
        netlist=nl,
        parts=parts,
        footprints=fps,
        constraints=DesignConstraints(),
    )


@pytest.mark.slow
def test_cat2_high_density_30x40_stress() -> None:
    """Category 2: 30x40 high-density board (42 components, 85 real multi-pin nets)."""
    proj = _build_30x40_high_density_project()
    assert len(proj.netlist.components) == 42
    assert len(proj.netlist.nets) == 85
    assert all(len(n.nodes) >= 2 for n in proj.netlist.nets)

    t0 = time.perf_counter()
    cand = solve_project(proj, strategy_profile="easy_solder", timeout_sec=15.0, confirm_verified=True)
    dt = time.perf_counter() - t0

    assert cand.solve_status in ("success", "partial", "failed")
    if cand.solve_status == "success":
        recheck = evaluate_candidate(proj, cand.placements, cand.routing)
        assert recheck.drc_passed is True
        assert recheck.software_solderable is True
    else:
        assert cand.evaluation.software_solderable is False

    print(
        f"\n[Cat2 30x40] env=({_machine_env_summary()}) | "
        f"status={cand.solve_status} time={dt:.3f}s drc={cand.evaluation.drc_passed} "
        f"unrouted={len(cand.routing.unrouted_nets)} score={cand.evaluation.overall_score}"
    )

    assert len(cand.routing.unrouted_nets) <= 10, (
        f"High-density routing capability regressed: {len(cand.routing.unrouted_nets)} unrouted nets (> 10)"
    )
    assert dt <= 18.0, f"High-density solver exceeded time budget guardrail: {dt:.3f}s (> 18.0s)"


@pytest.mark.slow
def test_cat7_random_50_circuits_stability(tmp_path: Path) -> None:
    """Category 7: 50 deterministic random circuits (10..30 components, >=2-pin nets) + 1 CLI E2E check."""
    times: list[float] = []
    status_counts = {"success": 0, "partial": 0, "failed": 0}
    crashes = 0
    recheck_mismatches = 0

    for i in range(50):
        seed = 20261214 + i
        proj = _generate_random_project(seed)
        assert all(len(n.nodes) >= 2 for n in proj.netlist.nets)

        t0 = time.perf_counter()
        try:
            cand = solve_project(
                proj,
                strategy_profile="easy_solder",
                max_iterations=2,
                timeout_sec=3.0,
                seed=seed,
                confirm_verified=True,
            )
            dt = time.perf_counter() - t0
            times.append(dt)
            status_counts[cand.solve_status] += 1

            recheck = evaluate_candidate(proj, cand.placements, cand.routing)
            if cand.solve_status == "success":
                if not (recheck.drc_passed and recheck.software_solderable):
                    recheck_mismatches += 1
            elif cand.evaluation.software_solderable:
                recheck_mismatches += 1
        except Exception as exc:  # pragma: no cover
            crashes += 1
            pytest.fail(f"Crash on random circuit seed={seed}: {exc!r}")

    # End-to-end Headless CLI check on 1 sampled random circuit
    cli_proj = _generate_random_project(20261214)
    cli_file = tmp_path / "rand_cli.perfproj.json"
    save_project(cli_proj, cli_file)
    proc_solve = subprocess.run(
        [sys.executable, "-m", "perfpilot", "solve", str(cli_file), "--timeout", "3.0", "--confirm-verified"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        check=False,
    )
    assert proc_solve.returncode == 0, proc_solve.stderr
    proc_drc = subprocess.run(
        [sys.executable, "-m", "perfpilot", "drc", str(cli_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        check=False,
    )
    assert proc_drc.returncode == 0, proc_drc.stderr

    times_sorted = sorted(times)
    p50 = statistics.median(times_sorted)
    p95 = times_sorted[min(len(times_sorted) - 1, int(0.95 * len(times_sorted)))]
    success_rate = status_counts["success"] / 50.0 * 100.0
    partial_rate = status_counts["partial"] / 50.0 * 100.0
    crash_rate = crashes / 50.0 * 100.0
    consistency_rate = (50 - recheck_mismatches) / 50.0 * 100.0

    print(
        f"\n[Cat7 50-Random] env=({_machine_env_summary()}) | "
        f"success_rate={success_rate:.1f}% ({status_counts['success']}/50) "
        f"partial_rate={partial_rate:.1f}% ({status_counts['partial']}/50) "
        f"failed={status_counts['failed']}/50 crash_rate={crash_rate:.1f}% "
        f"p50={p50:.3f}s p95={p95:.3f}s drc_consistency={consistency_rate:.1f}%"
    )

    assert crash_rate == 0.0
    assert recheck_mismatches == 0
    assert success_rate >= 94.0, f"Random 50-circuit success_rate regressed: {success_rate:.1f}% (< 94.0%)"
