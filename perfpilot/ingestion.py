"""M1: Netlist ingestion (JSON / CSV / KiCad .net) and mandatory verification gate."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from perfpilot.library import FOOTPRINT_LIBRARY, PART_LIBRARY, resolve_libraries_for_netlist
from perfpilot.models.board import BoardSpec
from perfpilot.models.common import SCHEMA_VERSION
from perfpilot.models.constraints import DesignConstraints
from perfpilot.models.netlist import (
    CanonicalNetlist,
    ComponentInstance,
    NetClass,
    NetDef,
    NetNode,
    NetTieDef,
    UncertainItem,
    VerificationChecklist,
)
from perfpilot.models.parts import FootprintDef, PartDefinition
from perfpilot.models.project import ProjectDocument


@dataclass
class IngestionResult:
    """Normalized ingestion output with resolved part/footprint snapshots."""

    netlist: CanonicalNetlist
    parts: dict[str, PartDefinition]
    footprints: dict[str, FootprintDef]
    warnings: list[str] = field(default_factory=list)
    constraints: DesignConstraints | None = None


@dataclass
class VerificationGateReport:
    """Result of mandatory netlist verification gate check."""

    passed: bool
    blocking_reasons: list[str] = field(default_factory=list)


def infer_net_class(net_name: str) -> NetClass:
    """Infer NetClass from net name conventions."""
    upper = net_name.upper()
    if any(tok in upper for tok in ("GND", "AGND", "DGND", "VSS", "VEE")):
        return "ground"
    if any(tok in upper for tok in ("V_HOLD", "V_PEAK", "VIN_OUT", "HOLD", "PEAK", "FB")):
        return "analog_sensitive"
    if any(
        tok in upper
        for tok in (
            "VCC",
            "VDD",
            "AVCC",
            "AVDD",
            "VPOS",
            "VNEG",
            "+10V",
            "-10V",
            "10V",
            "15V",
            "9V",
            "5V",
            "3V3",
            "3.3V",
            "12V",
            "VIN",
            "VOUT",
            "PWR",
        )
    ):
        return "power"
    if any(tok in upper for tok in ("CLK", "SCL", "SDA", "SPI", "MOSI", "MISO", "SCK", "PWM", "SWDIO", "SWCLK")):
        return "high_freq"
    if any(tok in upper for tok in ("AIN", "SIG", "VREF", "OP_", "FILTER", "DIV", "IN_", "OUT_")):
        return "analog_sensitive"
    return "signal"


def _read_text_or_path(source: str | Path) -> str:
    if isinstance(source, Path):
        return source.read_text(encoding="utf-8")
    if "\n" not in source and len(source) < 260 and Path(source).exists():
        return Path(source).read_text(encoding="utf-8")
    return source


def _finalize_nets_and_nc(
    raw_nets: list[dict[str, Any]],
    comp_map: dict[str, ComponentInstance],
    warnings: list[str],
) -> list[NetDef]:
    """Normalize raw net dicts into NetDef list, moving NC/unconnected nets to nc_pins."""
    final_nets: list[NetDef] = []
    for raw in raw_nets:
        net_name = str(raw.get("name") or raw.get("net_id") or "")
        net_id = str(raw.get("net_id") or net_name)
        nodes_raw = list(raw.get("nodes", []))
        if not nodes_raw:
            warnings.append(f"Skipped empty net {net_name!r} with 0 nodes")
            continue

        upper_name = net_name.upper()
        is_unconnected = upper_name.startswith("UNCONNECTED-(") or upper_name == "NC"
        if is_unconnected:
            for node in nodes_raw:
                ref = str(node["refdes"])
                pin = str(node["logical_pin"])
                if ref in comp_map and pin not in comp_map[ref].nc_pins:
                    comp_map[ref].nc_pins.append(pin)
            continue

        nodes = [NetNode(refdes=str(n["refdes"]), logical_pin=str(n["logical_pin"])) for n in nodes_raw]
        net_status = "single_pin_floating" if len(nodes) == 1 else "normal"
        if net_status == "single_pin_floating":
            warnings.append(
                f"Net {net_name!r} ({nodes[0].refdes}.{nodes[0].logical_pin}) has only 1 pin; "
                "marked as single_pin_floating"
            )

        net_class = raw.get("net_class") or infer_net_class(net_name)
        final_nets.append(
            NetDef(
                net_id=net_id,
                name=net_name,
                net_class=net_class,
                nodes=nodes,
                net_status=net_status,
                electrical_spec=raw.get("electrical_spec"),
                verified_by_user=bool(raw.get("verified_by_user", False)),
            )
        )
    return final_nets


def _header_connected_net_groups(
    comp: ComponentInstance,
    pin_to_net: Mapping[tuple[str, str], str],
    parts_map: Mapping[str, PartDefinition],
) -> list[tuple[str, list[str]]]:
    """Return ordered (net_id, [logical_pin, ...]) groups for connected non-NC pins on a component."""
    part = parts_map.get(comp.part_def_id)
    nc_set = set(comp.nc_pins)
    pin_order = [p.logical_pin for p in part.pins] if part is not None else []
    grouped: dict[str, list[str]] = {}
    order: list[str] = []
    for lpin in pin_order:
        if lpin in nc_set:
            continue
        nid = pin_to_net.get((comp.refdes, lpin))
        if nid is None:
            continue
        if nid not in grouped:
            grouped[nid] = []
            order.append(nid)
        grouped[nid].append(lpin)
    return [(nid, grouped[nid]) for nid in order]


def split_mixed_bare_headers(
    result: IngestionResult,
    *,
    mated_plug_refdes: set[str] | None = None,
    parts_lib: dict[str, PartDefinition] | None = None,
    footprints_lib: dict[str, FootprintDef] | None = None,
) -> IngestionResult:
    """Split multi-net bare_clip pin headers into single-net headers (header_1x1 or single-net 1xN strips)."""
    p_lib = {**PART_LIBRARY, **(parts_lib or {}), **result.parts}
    f_lib = {**FOOTPRINT_LIBRARY, **(footprints_lib or {}), **result.footprints}
    mated_set = set(mated_plug_refdes or ())

    netlist = result.netlist.model_copy(deep=True)
    constraints = result.constraints.model_copy(deep=True) if result.constraints is not None else None
    warnings = list(result.warnings)

    for comp in netlist.components:
        if comp.refdes in mated_set:
            comp.header_interface_mode = "mated_plug"

    pin_to_net: dict[tuple[str, str], str] = {}
    for net in netlist.nets:
        for node in net.nodes:
            pin_to_net[(node.refdes, node.logical_pin)] = net.net_id

    used_refdes = {c.refdes for c in netlist.components}

    def _alloc_ref(base: str) -> str:
        cand = base
        idx = 2
        while cand in used_refdes:
            cand = f"{base}_{idx}"
            idx += 1
        used_refdes.add(cand)
        return cand

    new_components: list[ComponentInstance] = []
    pin_remap: dict[tuple[str, str], tuple[str, str]] = {}
    split_children_by_ref: dict[str, list[str]] = {}
    split_old_refs: set[str] = set()

    for comp in netlist.components:
        fp = f_lib.get(comp.footprint_id)
        if fp is None or fp.category != "header" or comp.header_interface_mode != "bare_clip":
            new_components.append(comp)
            continue

        net_groups = _header_connected_net_groups(comp, pin_to_net, p_lib)
        if len(net_groups) <= 1:
            new_components.append(comp)
            continue

        split_old_refs.add(comp.refdes)
        children: list[str] = []
        summary_parts: list[str] = []
        for nid, old_pins in net_groups:
            k = len(old_pins)
            pid_k = f"conn_header_{k}p"
            fid_k = f"header_1x{k}"
            if pid_k in p_lib and fid_k in f_lib:
                new_ref = _alloc_ref(f"{comp.refdes}_P{old_pins[0]}")
                children.append(new_ref)
                summary_parts.append(f"{new_ref}[{nid}:{fid_k}]")
                new_components.append(
                    ComponentInstance(
                        refdes=new_ref,
                        part_def_id=pid_k,
                        footprint_id=fid_k,
                        value=f"{comp.value}[{nid}]",
                        part_number=comp.part_number,
                        source_footprint=comp.source_footprint,
                        role_hint=comp.role_hint,
                        polarity_verified=comp.polarity_verified,
                        header_interface_mode="bare_clip",
                        header_group_id=comp.refdes,
                    )
                )
                for idx_p, old_pin in enumerate(old_pins, start=1):
                    pin_remap[(comp.refdes, old_pin)] = (new_ref, str(idx_p))
            else:
                for old_pin in old_pins:
                    new_ref = _alloc_ref(f"{comp.refdes}_P{old_pin}")
                    children.append(new_ref)
                    summary_parts.append(f"{new_ref}[{nid}:header_1x1]")
                    new_components.append(
                        ComponentInstance(
                            refdes=new_ref,
                            part_def_id="conn_header_1p",
                            footprint_id="header_1x1",
                            value=f"{comp.value}[{nid}]",
                            part_number=comp.part_number,
                            source_footprint=comp.source_footprint,
                            role_hint=comp.role_hint,
                            polarity_verified=comp.polarity_verified,
                            header_interface_mode="bare_clip",
                            header_group_id=comp.refdes,
                        )
                    )
                    pin_remap[(comp.refdes, old_pin)] = (new_ref, "1")

        split_children_by_ref[comp.refdes] = children
        warnings.append(
            f"已按裸排针防短路规则将混网排针 {comp.refdes} ({comp.footprint_id}) "
            f"拆分为独立单网排针: {', '.join(summary_parts)}（异网排针至少间隔 2 个空孔 / 7.62mm）"
        )

    if not split_old_refs:
        parts, fps = resolve_libraries_for_netlist(netlist, p_lib, f_lib)
        return IngestionResult(
            netlist=netlist,
            parts=parts,
            footprints=fps,
            warnings=warnings,
            constraints=constraints,
        )

    new_nets: list[NetDef] = []
    for net in netlist.nets:
        remapped_nodes = [
            NetNode(
                refdes=pin_remap[(n.refdes, n.logical_pin)][0],
                logical_pin=pin_remap[(n.refdes, n.logical_pin)][1],
            )
            if (n.refdes, n.logical_pin) in pin_remap
            else n
            for n in net.nodes
        ]
        new_nets.append(net.model_copy(update={"nodes": remapped_nodes}))

    filtered_uncertains = [
        u
        for u in netlist.uncertain_items
        if not (u.target_ref in split_old_refs and u.item_id.startswith("unc_bare_header_mixed_"))
    ]
    new_netlist = netlist.model_copy(
        update={
            "components": new_components,
            "nets": new_nets,
            "uncertain_items": filtered_uncertains,
        }
    )

    if constraints is not None:
        new_edge_prefs = []
        for ep in constraints.edge_preferences:
            if ep.refdes in split_children_by_ref:
                for child_ref in split_children_by_ref[ep.refdes]:
                    new_edge_prefs.append(ep.model_copy(update={"refdes": child_ref}))
            else:
                new_edge_prefs.append(ep)

        new_groups = []
        for fg in constraints.functional_groups:
            expanded_members: list[str] = []
            for mem in fg.member_refdes:
                if mem in split_children_by_ref:
                    expanded_members.extend(split_children_by_ref[mem])
                else:
                    expanded_members.append(mem)
            new_groups.append(fg.model_copy(update={"member_refdes": expanded_members}))

        new_prox = []
        for pr in constraints.proximity_rules:
            if pr.source_refdes in split_children_by_ref:
                for child_ref in split_children_by_ref[pr.source_refdes]:
                    new_prox.append(pr.model_copy(update={"source_refdes": child_ref}))
            elif pr.target_refdes in split_children_by_ref:
                if pr.target_pins:
                    by_child: dict[str, list[str]] = {}
                    for tp in pr.target_pins:
                        mapped = pin_remap.get((pr.target_refdes, tp))
                        if mapped is not None:
                            by_child.setdefault(mapped[0], []).append(mapped[1])
                    for child_ref, child_pins in by_child.items():
                        new_prox.append(pr.model_copy(update={"target_refdes": child_ref, "target_pins": child_pins}))
                else:
                    for child_ref in split_children_by_ref[pr.target_refdes]:
                        new_prox.append(pr.model_copy(update={"target_refdes": child_ref}))
            else:
                new_prox.append(pr)

        new_locked = []
        for lp in constraints.locked_placements:
            if lp.refdes in split_old_refs:
                warnings.append(
                    f"Dropped locked_placement for split bare header {lp.refdes}; re-lock split children if needed"
                )
                continue
            new_locked.append(lp)

        constraints = constraints.model_copy(
            update={
                "edge_preferences": new_edge_prefs,
                "functional_groups": new_groups,
                "proximity_rules": new_prox,
                "locked_placements": new_locked,
            }
        )

    parts, fps = resolve_libraries_for_netlist(new_netlist, p_lib, f_lib)
    return IngestionResult(
        netlist=new_netlist,
        parts=parts,
        footprints=fps,
        warnings=warnings,
        constraints=constraints,
    )


def _finalize_header_policy(
    result: IngestionResult,
    *,
    split_bare_headers: bool = False,
    mated_plug_refdes: set[str] | None = None,
    parts_lib: dict[str, PartDefinition] | None = None,
    footprints_lib: dict[str, FootprintDef] | None = None,
) -> IngestionResult:
    if mated_plug_refdes:
        updated_nl = result.netlist.model_copy(deep=True)
        for comp in updated_nl.components:
            if comp.refdes in mated_plug_refdes:
                comp.header_interface_mode = "mated_plug"
        result = IngestionResult(
            netlist=updated_nl,
            parts=result.parts,
            footprints=result.footprints,
            warnings=list(result.warnings),
            constraints=result.constraints,
        )

    if split_bare_headers:
        return split_mixed_bare_headers(
            result,
            mated_plug_refdes=mated_plug_refdes,
            parts_lib=parts_lib,
            footprints_lib=footprints_lib,
        )

    pin_to_net: dict[tuple[str, str], str] = {}
    for net in result.netlist.nets:
        for node in net.nodes:
            pin_to_net[(node.refdes, node.logical_pin)] = net.net_id

    existing_unc_ids = {u.item_id for u in result.netlist.uncertain_items}
    extra_uncertains: list[UncertainItem] = []
    warnings = list(result.warnings)
    for comp in result.netlist.components:
        fp = result.footprints.get(comp.footprint_id)
        if fp is None or fp.category != "header" or comp.header_interface_mode != "bare_clip":
            continue
        net_groups = _header_connected_net_groups(comp, pin_to_net, result.parts)
        if len(net_groups) > 1:
            nets_desc = ", ".join(nid for nid, _ in net_groups)
            msg = (
                f"Bare pin header {comp.refdes} ({comp.footprint_id}) mixes multiple nets ({nets_desc}) on "
                "contiguous 2.54mm pins; split into single-net headers spaced >= 2 empty holes (7.62mm) apart "
                "or set header_interface_mode='mated_plug' if using an insulated housing plug"
            )
            warnings.append(msg)
            uid = f"unc_bare_header_mixed_{comp.refdes}"
            if uid not in existing_unc_ids:
                extra_uncertains.append(
                    UncertainItem(item_id=uid, target_ref=comp.refdes, message=msg, resolved=False)
                )

    if not extra_uncertains and len(warnings) == len(result.warnings):
        return result

    updated_nl = result.netlist.model_copy(
        update={"uncertain_items": [*result.netlist.uncertain_items, *extra_uncertains]}
    )
    return IngestionResult(
        netlist=updated_nl,
        parts=result.parts,
        footprints=result.footprints,
        warnings=warnings,
        constraints=result.constraints,
    )


def import_json_netlist(
    source: str | Path | Mapping[str, Any],
    parts_lib: dict[str, PartDefinition] | None = None,
    footprints_lib: dict[str, FootprintDef] | None = None,
    *,
    split_bare_headers: bool = False,
    mated_plug_refdes: set[str] | None = None,
) -> IngestionResult:
    """Import a JSON netlist (dict, JSON string, or file path) into CanonicalNetlist."""
    if isinstance(source, Mapping):
        data = dict(source)
    else:
        data = json.loads(_read_text_or_path(source))

    warnings: list[str] = []
    components = [ComponentInstance.model_validate(c) for c in data.get("components", [])]
    comp_map = {c.refdes: c for c in components}

    nets = _finalize_nets_and_nc(data.get("nets", []), comp_map, warnings)
    net_ties = [NetTieDef.model_validate(t) for t in data.get("net_ties", [])]
    uncertains = [UncertainItem.model_validate(u) for u in data.get("uncertain_items", [])]
    checklist = (
        VerificationChecklist.model_validate(data["verification_checklist"])
        if "verification_checklist" in data
        else VerificationChecklist()
    )

    netlist = CanonicalNetlist(
        source_type=data.get("source_type", "csv_json"),
        components=components,
        nets=nets,
        net_ties=net_ties,
        uncertain_items=uncertains,
        verification_checklist=checklist,
    )
    constraints = (
        DesignConstraints.model_validate(data["constraints"])
        if data.get("constraints") is not None
        else None
    )
    parts, fps = resolve_libraries_for_netlist(netlist, parts_lib, footprints_lib)
    res = IngestionResult(
        netlist=netlist,
        parts=parts,
        footprints=fps,
        warnings=warnings,
        constraints=constraints,
    )
    return _finalize_header_policy(
        res,
        split_bare_headers=split_bare_headers,
        mated_plug_refdes=mated_plug_refdes,
        parts_lib=parts_lib,
        footprints_lib=footprints_lib,
    )


def import_csv_netlist(
    components_csv: str | Path,
    nets_csv: str | Path,
    parts_lib: dict[str, PartDefinition] | None = None,
    footprints_lib: dict[str, FootprintDef] | None = None,
    *,
    split_bare_headers: bool = False,
    mated_plug_refdes: set[str] | None = None,
) -> IngestionResult:
    """Import component and net CSVs (supports both compact `nodes` column and long format)."""
    comp_text = _read_text_or_path(components_csv)
    net_text = _read_text_or_path(nets_csv)

    components: list[ComponentInstance] = []
    for row in csv.DictReader(io.StringIO(comp_text)):
        nc_raw = (row.get("nc_pins") or "").strip()
        nc_pins = [p.strip() for p in nc_raw.replace(";", ",").split(",") if p.strip()]
        hdr_mode = (row.get("header_interface_mode") or "bare_clip").strip() or "bare_clip"
        components.append(
            ComponentInstance(
                refdes=row["refdes"].strip(),
                part_def_id=row["part_def_id"].strip(),
                footprint_id=row["footprint_id"].strip(),
                value=row["value"].strip(),
                part_number=(row.get("part_number") or "").strip() or None,
                preferred_variant_id=(row.get("preferred_variant_id") or "").strip() or None,
                role_hint=(row.get("role_hint") or "generic").strip(),  # type: ignore[arg-type]
                nc_pins=nc_pins,
                header_interface_mode=hdr_mode,  # type: ignore[arg-type]
            )
        )
    comp_map = {c.refdes: c for c in components}

    nets_by_id: dict[str, dict[str, Any]] = {}
    reader = csv.DictReader(io.StringIO(net_text))
    fieldnames = set(reader.fieldnames or [])
    for row in reader:
        net_id = row["net_id"].strip()
        name = (row.get("name") or net_id).strip()
        net_class = (row.get("net_class") or "").strip() or None
        entry = nets_by_id.setdefault(
            net_id, {"net_id": net_id, "name": name, "net_class": net_class, "nodes": []}
        )
        if "nodes" in fieldnames and row.get("nodes"):
            for token in row["nodes"].replace(",", ";").split(";"):
                tok = token.strip()
                if not tok:
                    continue
                if "." in tok:
                    ref, pin = tok.split(".", 1)
                elif ":" in tok:
                    ref, pin = tok.split(":", 1)
                else:
                    raise ValueError(f"Invalid node token {tok!r} in CSV net {net_id!r}; expected Ref.Pin")
                entry["nodes"].append({"refdes": ref.strip(), "logical_pin": pin.strip()})
        elif "refdes" in fieldnames and "logical_pin" in fieldnames:
            entry["nodes"].append(
                {"refdes": row["refdes"].strip(), "logical_pin": row["logical_pin"].strip()}
            )
        else:
            raise ValueError("nets CSV must have either a 'nodes' column or 'refdes'+'logical_pin' columns")

    warnings: list[str] = []
    nets = _finalize_nets_and_nc(list(nets_by_id.values()), comp_map, warnings)
    netlist = CanonicalNetlist(source_type="csv_json", components=components, nets=nets)
    parts, fps = resolve_libraries_for_netlist(netlist, parts_lib, footprints_lib)
    res = IngestionResult(netlist=netlist, parts=parts, footprints=fps, warnings=warnings)
    return _finalize_header_policy(
        res,
        split_bare_headers=split_bare_headers,
        mated_plug_refdes=mated_plug_refdes,
        parts_lib=parts_lib,
        footprints_lib=footprints_lib,
    )


# --- KiCad / EasyEDA S-expression parser ---


def _tokenize_sexpr(text: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
        elif ch in "()":
            tokens.append(ch)
            i += 1
        elif ch == '"':
            i += 1
            buf: list[str] = []
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    buf.append(text[i + 1])
                    i += 2
                elif c == '"':
                    i += 1
                    break
                else:
                    buf.append(c)
                    i += 1
            tokens.append("".join(buf))
        else:
            start = i
            while i < n and not text[i].isspace() and text[i] not in "()\"":
                i += 1
            tokens.append(text[start:i])
    return tokens


def _parse_sexpr(text: str) -> list[Any]:
    tokens = _tokenize_sexpr(text)
    stack: list[list[Any]] = [[]]
    for tok in tokens:
        if tok == "(":
            new_list: list[Any] = []
            stack[-1].append(new_list)
            stack.append(new_list)
        elif tok == ")":
            if len(stack) == 1:
                raise ValueError("Unexpected ')' in KiCad netlist S-expression")
            stack.pop()
        else:
            stack[-1].append(tok)
    if len(stack) != 1:
        raise ValueError("Unclosed '(' in KiCad netlist S-expression")
    return stack[0]


def _find_child(node: list[Any], tag: str) -> list[Any] | None:
    for item in node[1:]:
        if isinstance(item, list) and item and item[0] == tag:
            return item
    return None


def _find_children(node: list[Any], tag: str) -> list[list[Any]]:
    return [item for item in node[1:] if isinstance(item, list) and item and item[0] == tag]


_SMD_FOOTPRINT_RE = re.compile(
    r"PACKAGE_(?:SO|DFN|QFP|QFN|CSP|BGA|SON|LCC)(?![A-Z0-9])"
    r"|PACKAGE_TO_SOT_SMD"
    r"|(?<![A-Z0-9])(?:SOIC|SOP|SSOP|TSSOP|HTSSOP|MSOP|VSSOP|QSOP|"
    r"QFN|VQFN|WQFN|TQFN|QFP|LQFP|TQFP|PQFP|DFN|WSON|USON|BGA|WLCSP|CSP|SMD)(?:-?\d+)?(?![A-Z0-9])"
    r"|(?<![A-Z0-9])(?:SOT(?:-?\d+)?(?![A-Z0-9]|_THT)|SO-\d+(?![A-Z0-9])|SC-?70(?![A-Z0-9]))"
    r"|(?<![A-Z0-9])(?:[RC])?(?:0201|0402|0603|0805|1206|1210|2010|2512)(?![A-Z0-9])",
    re.IGNORECASE,
)

_PART_MODEL_CANONICAL_TOKENS: dict[str, tuple[str, ...]] = {
    "ic_ne5532": ("NE5532",),
    "ic_lm311": ("LM311",),
    "ic_lm358": ("LM358",),
    "ic_opa2140": ("OPA2140",),
    "ic_lm324": ("LM324",),
    "ic_ne555": ("NE555",),
    "reg_ams1117": ("AMS1117",),
    "reg_7805": ("7805", "LM7805", "L7805"),
    "npn_s8050": ("S8050",),
    "pnp_s8550": ("S8550",),
}


def _is_smd_footprint(footprint_name: str) -> bool:
    """Return True if a source footprint string matches common surface-mount (SMD) markers."""
    if not footprint_name:
        return False
    return _SMD_FOOTPRINT_RE.search(footprint_name) is not None


def _detect_reused_part_alias(refdes: str, value: str, part_def_id: str) -> str | None:
    """Return a confirmation message when a source IC value reuses another IC's pinout model."""
    canonical_tokens = _PART_MODEL_CANONICAL_TOKENS.get(part_def_id)
    if not canonical_tokens:
        return None
    upper_val = value.upper()
    if any(tok in upper_val for tok in canonical_tokens):
        return None
    return (
        f"Component {refdes} ({value}) reused shared pinout model {part_def_id!r} "
        f"(canonical: {'/'.join(canonical_tokens)}); please manually confirm pinout and supply ratings"
    )


def _infer_part_and_footprint(
    refdes: str, value: str, kicad_fp: str
) -> tuple[str, str, str | None]:
    """Infer (part_def_id, footprint_id, uncertainty_message) from KiCad/EasyEDA fields."""
    v = value.upper()
    fp = kicad_fp.upper()
    r = refdes.upper()

    if "NE5532" in v:
        return "ic_ne5532", "dip_8_socket", None
    if "LM311" in v:
        return "ic_lm311", "dip_8_socket", None
    if "LM358" in v:
        return "ic_lm358", "dip_8_socket", None
    if any(tok in v for tok in ("OPA2140", "TL082", "OPA2134")):
        return "ic_opa2140", "dip_8_socket", None
    if "LM324" in v:
        return "ic_lm324", "dip_14_socket", None
    if "NE555" in v:
        return "ic_ne555", "dip_8_socket", None
    if "STM32" in v or "BLUEPILL" in fp:
        return "mod_stm32_bluepill", "mod_stm32_bluepill", None
    if "OLED" in v or "SSD1306" in v:
        return "mod_oled_i2c", "mod_oled_096_4p", None
    if "ADS1115" in v:
        return "mod_ads1115", "mod_adc_ads1115", None
    if "AMS1117" in v:
        return "reg_ams1117", "mod_buck_ams1117", None
    if "7805" in v:
        return "reg_7805", "to220_vertical", None
    if "SMA" in v or "SMA" in fp:
        return "conn_sma", "sma_edge_th", None
    if r.startswith("D") or "LED" in v or "LED" in fp:
        if "LED" in v or "LED" in fp:
            return "led_generic", "led_5mm", None
        return "diode_1n4148", "axial_diode_do35", None
    if (
        r.startswith("Q")
        or any(
            tok in v
            for tok in ("S8050", "S8550", "2N2222", "2N3904", "2N3906", "2N2905", "BC547", "BC557")
        )
        or "TO-92" in fp
        or "TO92" in fp
    ):
        if any(tok in v for tok in ("S8550", "2N3906", "2N2905", "BC557", "PNP")):
            return "pnp_s8550", "to92_transistor", None
        if any(tok in v for tok in ("S8050", "2N2222", "2N3904", "BC547", "NPN")):
            return "npn_s8050", "to92_transistor", None
        return (
            "npn_s8050",
            "to92_transistor",
            f"Unrecognized transistor {refdes} ({value}, {kicad_fp}); "
            "defaulted to npn_s8050/to92_transistor and requires manual NPN/PNP and EBC pinout confirmation",
        )
    if r.startswith("RV") or "3296" in fp or "POTENTIOMETER" in fp:
        return "trimmer_pot", "trimmer_3296", None
    if r.startswith("R"):
        if v in ("0", "0R", "0OHM", "0Ω"):
            return "res_zero_ohm_bridge", "axial_0.25w", None
        return "res_generic", "axial_0.25w", None
    if r.startswith("C"):
        if "ELEC" in fp or "UF" in v or "CP" in fp:
            return "cap_electrolytic", "radial_cap_elec_5mm", None
        return "cap_ceramic", "radial_cap_ceramic", None
    if r.startswith("J") or r.startswith("P") or r.startswith("H"):
        if "1X01" in fp or "1X1" in fp:
            return "conn_header_1p", "header_1x1", None
        if "1X02" in fp or "1X2" in fp:
            return "conn_header_2p", "header_1x2", None
        if "1X03" in fp or "1X3" in fp:
            return "conn_header_3p", "header_1x3", None
        if "1X04" in fp or "1X4" in fp:
            return "conn_header_4p", "header_1x4", None
        if "1X06" in fp or "1X6" in fp:
            return "conn_header_6p", "header_1x6", None
        if "TERMINAL" in fp or "KF301" in fp:
            return "conn_terminal_2p", "terminal_2p_5mm", None
        return (
            "conn_header_2p",
            "header_1x2",
            f"Connector {refdes} ({value}, {kicad_fp}) defaulted to conn_header_2p/header_1x2; please verify pin count",
        )
    if r.startswith("SW"):
        return "switch_tact", "tact_switch_6x6", None

    return (
        "res_generic",
        "axial_0.25w",
        f"Unrecognized component {refdes} (value={value!r}, footprint={kicad_fp!r}); "
        "defaulted to res_generic/axial_0.25w and requires manual confirmation",
    )


def import_kicad_netlist(
    source: str | Path,
    parts_lib: dict[str, PartDefinition] | None = None,
    footprints_lib: dict[str, FootprintDef] | None = None,
    part_overrides: Mapping[str, str] | None = None,
    footprint_overrides: Mapping[str, str] | None = None,
    *,
    split_bare_headers: bool = False,
    mated_plug_refdes: set[str] | None = None,
) -> IngestionResult:
    """Import a KiCad .net (or EasyEDA-exported KiCad .net) S-expression file."""
    text = _read_text_or_path(source)
    parsed = _parse_sexpr(text)
    if not parsed or not isinstance(parsed[0], list) or parsed[0][0] != "export":
        raise ValueError("Invalid KiCad .net file: missing top-level (export ...) block")

    root = parsed[0]
    comps_node = _find_child(root, "components")
    nets_node = _find_child(root, "nets")
    if comps_node is None or nets_node is None:
        raise ValueError("Invalid KiCad .net file: missing (components ...) or (nets ...)")

    p_ovr = part_overrides or {}
    f_ovr = footprint_overrides or {}
    components: list[ComponentInstance] = []
    uncertains: list[UncertainItem] = []
    warnings: list[str] = []

    for comp_node in _find_children(comps_node, "comp"):
        ref_n = _find_child(comp_node, "ref")
        val_n = _find_child(comp_node, "value")
        fp_n = _find_child(comp_node, "footprint")
        if ref_n is None or len(ref_n) < 2:
            raise ValueError("KiCad (comp ...) missing (ref ...)")

        refdes = str(ref_n[1])
        value = str(val_n[1]) if val_n and len(val_n) > 1 else "UNKNOWN"
        kicad_fp = str(fp_n[1]) if fp_n and len(fp_n) > 1 else ""

        inferred_part, inferred_fp, uncertain_msg = _infer_part_and_footprint(refdes, value, kicad_fp)
        part_def_id = p_ovr.get(refdes, inferred_part)
        footprint_id = f_ovr.get(refdes, inferred_fp)

        if uncertain_msg and refdes not in p_ovr:
            uncertains.append(
                UncertainItem(
                    item_id=f"unc_{refdes}",
                    target_ref=refdes,
                    message=uncertain_msg,
                    resolved=False,
                )
            )

        if refdes not in p_ovr:
            alias_msg = _detect_reused_part_alias(refdes, value, part_def_id)
            if alias_msg:
                uncertains.append(
                    UncertainItem(
                        item_id=f"unc_part_alias_{refdes}",
                        target_ref=refdes,
                        message=alias_msg,
                        resolved=False,
                    )
                )
                warnings.append(alias_msg)

        if (
            kicad_fp
            and _is_smd_footprint(kicad_fp)
            and not _is_smd_footprint(footprint_id)
            and refdes not in f_ovr
        ):
            smd_msg = (
                f"Component {refdes} ({value}) has SMD source footprint {kicad_fp!r} "
                f"mapped to through-hole/socket footprint {footprint_id!r}; "
                "please confirm an SMD-to-THT adapter board or switch to a through-hole substitute"
            )
            uncertains.append(
                UncertainItem(
                    item_id=f"unc_smd_fp_{refdes}",
                    target_ref=refdes,
                    message=smd_msg,
                    resolved=False,
                )
            )
            warnings.append(smd_msg)

        inferred_part_number: str | None = None
        if value and value.upper() != "UNKNOWN" and part_def_id.startswith(("ic_", "reg_", "npn_", "pnp_")):
            inferred_part_number = value

        components.append(
            ComponentInstance(
                refdes=refdes,
                part_def_id=part_def_id,
                footprint_id=footprint_id,
                value=value,
                part_number=inferred_part_number,
                source_footprint=kicad_fp or None,
            )
        )

    comp_map = {c.refdes: c for c in components}
    eff_parts_lib = parts_lib or PART_LIBRARY

    _DIODE_ANODE_TOKENS = {"A", "ANODE", "+", "POS", "POSITIVE", "P"}
    _DIODE_CATHODE_TOKENS = {"K", "C", "CATHODE", "-", "NEG", "NEGATIVE", "N"}
    _CAP_POS_TOKENS = {"+", "POS", "POSITIVE", "P", "A", "ANODE"}
    _CAP_NEG_TOKENS = {"-", "NEG", "NEGATIVE", "N", "K", "CATHODE"}
    _REG_IN_TOKENS = {"VI", "VIN", "IN", "INPUT", "V_IN"}
    _REG_GND_TOKENS = {"GND", "GROUND", "ADJ", "ADJ/GND", "GND/ADJ", "COM", "COMMON"}
    _REG_OUT_TOKENS = {"VO", "VOUT", "OUT", "OUTPUT", "V_OUT"}
    _BJT_EMITTER_TOKENS = {"E", "EMITTER"}
    _BJT_BASE_TOKENS = {"B", "BASE"}
    _BJT_COLLECTOR_TOKENS = {"C", "COLLECTOR"}

    def _resolve_polarized_pin_from_func(part_def: PartDefinition, pin_func: str) -> str | None:
        tok = pin_func.strip().upper()
        if not tok:
            return None
        pin_by_name = {p.pin_name.upper(): p.logical_pin for p in part_def.pins}
        if part_def.part_family in ("diode", "led"):
            if tok in _DIODE_ANODE_TOKENS:
                return pin_by_name.get("A", "1")
            if tok in _DIODE_CATHODE_TOKENS:
                return pin_by_name.get("K", "2")
        elif part_def.part_family == "capacitor" and part_def.is_polarized:
            if tok in _CAP_POS_TOKENS:
                return pin_by_name.get("POS", "1")
            if tok in _CAP_NEG_TOKENS:
                return pin_by_name.get("NEG", "2")
        elif part_def.part_family == "regulator":
            if tok in _REG_IN_TOKENS:
                return pin_by_name.get("VIN", pin_by_name.get("IN", "1"))
            if tok in _REG_GND_TOKENS:
                return pin_by_name.get("GND", "2")
            if tok in _REG_OUT_TOKENS:
                return pin_by_name.get("VOUT", pin_by_name.get("OUT", "3"))
        elif part_def.part_family == "transistor":
            if tok in _BJT_EMITTER_TOKENS:
                return pin_by_name.get("E", "1")
            if tok in _BJT_BASE_TOKENS:
                return pin_by_name.get("B", "2")
            if tok in _BJT_COLLECTOR_TOKENS:
                return pin_by_name.get("C", "3")
        return None

    # Pass 1: collect raw KiCad nodes including optional (pinfunction ...) metadata
    raw_nets_with_fn: list[dict[str, Any]] = []
    kicad_pin_funcs: dict[str, dict[str, str | None]] = {}
    for net_node in _find_children(nets_node, "net"):
        name_n = _find_child(net_node, "name")
        code_n = _find_child(net_node, "code")
        net_name = str(name_n[1]) if name_n and len(name_n) > 1 else f"NET_{code_n[1] if code_n else '0'}"
        if net_name.startswith("/"):
            net_name = net_name[1:] or "ROOT"
        nodes_fn: list[tuple[str, str, str | None]] = []
        for n in _find_children(net_node, "node"):
            r_n = _find_child(n, "ref")
            p_n = _find_child(n, "pin")
            pf_n = _find_child(n, "pinfunction")
            if r_n and p_n and len(r_n) > 1 and len(p_n) > 1:
                ref_s = str(r_n[1])
                pin_s = str(p_n[1])
                pfunc_s = str(pf_n[1]).strip() if pf_n and len(pf_n) > 1 else None
                nodes_fn.append((ref_s, pin_s, pfunc_s))
                kicad_pin_funcs.setdefault(ref_s, {})[pin_s] = pfunc_s
        raw_nets_with_fn.append({"net_id": net_name, "name": net_name, "nodes_fn": nodes_fn})

    # Pass 2: resolve 2-pin and 3-pin polarized component pinouts from KiCad (pinfunction ...)
    # Standard KiCad Device:D/LED use Pin 1=K, Pin 2=A; AMS1117 uses 1=GND,2=VO,3=VI; BJTs vary (CBE/EBC/BCE).
    kicad_pin_remap: dict[tuple[str, str], str] = {}
    for comp in components:
        part_def = eff_parts_lib.get(comp.part_def_id)
        if part_def is None or not part_def.is_polarized:
            continue
        is_2pin_pol = len(part_def.pins) == 2 and part_def.part_family in ("diode", "led", "capacitor")
        is_3pin_pol = len(part_def.pins) == 3 and part_def.part_family in ("regulator", "transistor")
        if not (is_2pin_pol or is_3pin_pol):
            continue
        seen_raw = kicad_pin_funcs.get(comp.refdes, {})
        if not seen_raw:
            continue

        proposed: dict[str, str] = {}
        missing_or_unknown: list[str] = []
        for raw_pin, pfunc in seen_raw.items():
            if not pfunc:
                missing_or_unknown.append(raw_pin)
                continue
            mapped = _resolve_polarized_pin_from_func(part_def, pfunc)
            if mapped is None:
                missing_or_unknown.append(f"{raw_pin}({pfunc})")
            else:
                proposed[raw_pin] = mapped

        if len(proposed) == len(seen_raw) and len(set(proposed.values())) == len(proposed):
            for raw_pin, mapped_pin in proposed.items():
                kicad_pin_remap[(comp.refdes, raw_pin)] = mapped_pin
                if mapped_pin != raw_pin:
                    pfunc_val = seen_raw[raw_pin] or ""
                    comp.pin_aliases[mapped_pin] = f"kicad_pin_{raw_pin}({pfunc_val})"
            if any(m != r for r, m in proposed.items()):
                mapping_desc = ", ".join(
                    f"KiCad pin {r}({seen_raw[r]})->{m}" for r, m in sorted(proposed.items())
                )
                warnings.append(
                    f"Remapped polarized component {comp.refdes} ({comp.part_def_id}) using KiCad pinfunction: {mapping_desc}"
                )
        else:
            if (
                part_def.part_family in ("diode", "led", "regulator", "transistor")
                or (proposed and len(set(proposed.values())) < len(proposed))
            ):
                if part_def.part_family in ("regulator", "transistor"):
                    expected_desc = (
                        "1=VIN/IN, 2=GND, 3=VOUT/OUT"
                        if part_def.part_family == "regulator"
                        else "1=E, 2=B, 3=C"
                    )
                    pol_msg = (
                        f"Polarized 3-pin {part_def.part_family} {comp.refdes} ({comp.part_def_id}) in KiCad .net has "
                        f"missing, unknown, or conflicting pinfunction ({', '.join(missing_or_unknown) or seen_raw}); "
                        f"PerfPilot expects {expected_desc} — verify pinout before routing"
                    )
                else:
                    pol_msg = (
                        f"Polarized component {comp.refdes} ({comp.part_def_id}) in KiCad .net has missing or ambiguous "
                        f"pinfunction ({', '.join(missing_or_unknown) or seen_raw}); note KiCad Device:D/LED defaults to "
                        "Pin 1=K, Pin 2=A whereas PerfPilot uses Pin 1=A, Pin 2=K — verify anode/cathode mapping"
                    )
                uncertains.append(
                    UncertainItem(
                        item_id=f"unc_polarity_pinout_{comp.refdes}",
                        target_ref=comp.refdes,
                        message=pol_msg,
                        resolved=False,
                    )
                )
                warnings.append(pol_msg)

    raw_nets: list[dict[str, Any]] = []
    for entry in raw_nets_with_fn:
        nodes = [
            {
                "refdes": ref_s,
                "logical_pin": kicad_pin_remap.get((ref_s, pin_s), pin_s),
            }
            for ref_s, pin_s, _ in entry["nodes_fn"]
        ]
        raw_nets.append({"net_id": entry["net_id"], "name": entry["name"], "nodes": nodes})

    nets = _finalize_nets_and_nc(raw_nets, comp_map, warnings)
    netlist = CanonicalNetlist(
        source_type="kicad_net",
        components=components,
        nets=nets,
        uncertain_items=uncertains,
    )
    parts, fps = resolve_libraries_for_netlist(
        netlist,
        parts_lib or PART_LIBRARY,
        footprints_lib or FOOTPRINT_LIBRARY,
    )
    res = IngestionResult(netlist=netlist, parts=parts, footprints=fps, warnings=warnings)
    return _finalize_header_policy(
        res,
        split_bare_headers=split_bare_headers,
        mated_plug_refdes=mated_plug_refdes,
        parts_lib=parts_lib,
        footprints_lib=footprints_lib,
    )


def check_verification_gate(
    netlist: CanonicalNetlist,
    parts: Mapping[str, PartDefinition],
    confirm_verified: bool = False,
) -> VerificationGateReport:
    """Enforce mandatory verification of power/ground nets, multi-pin ICs, polarity, and uncertains."""
    if confirm_verified:
        return VerificationGateReport(passed=True, blocking_reasons=[])

    reasons: list[str] = []
    pg_nets = [n for n in netlist.nets if n.net_class in ("power", "ground")]
    if pg_nets:
        if not netlist.verification_checklist.power_nets_checked:
            reasons.append("verification_checklist.power_nets_checked is False")
        unverified_pg = [n.net_id for n in pg_nets if not n.verified_by_user]
        if unverified_pg:
            reasons.append(f"Power/ground nets not verified_by_user: {unverified_pg}")

    has_ic = any(len(parts[c.part_def_id].pins) >= 4 for c in netlist.components if c.part_def_id in parts)
    if has_ic and not netlist.verification_checklist.ic_pins_checked:
        reasons.append("verification_checklist.ic_pins_checked is False")

    polarized_comps = [
        c for c in netlist.components if c.part_def_id in parts and parts[c.part_def_id].is_polarized
    ]
    if polarized_comps:
        if not netlist.verification_checklist.polarity_checked:
            reasons.append("verification_checklist.polarity_checked is False")
        unverified_pol = [c.refdes for c in polarized_comps if not c.polarity_verified]
        if unverified_pol:
            reasons.append(f"Polarized components missing polarity_verified=True: {unverified_pol}")

    unresolved = [u.item_id for u in netlist.uncertain_items if not u.resolved]
    if unresolved or (netlist.uncertain_items and not netlist.verification_checklist.all_uncertains_resolved):
        reasons.append(f"Unresolved uncertain items: {unresolved}")

    return VerificationGateReport(passed=len(reasons) == 0, blocking_reasons=reasons)


def apply_confirm_verified(netlist: CanonicalNetlist) -> CanonicalNetlist:
    """Return a copy of netlist with all mandatory verification flags confirmed."""
    updated = netlist.model_copy(deep=True)
    for comp in updated.components:
        comp.polarity_verified = True
    for net in updated.nets:
        if net.net_class in ("power", "ground"):
            net.verified_by_user = True
    for item in updated.uncertain_items:
        item.resolved = True
    updated.verification_checklist = VerificationChecklist(
        power_nets_checked=True,
        ic_pins_checked=True,
        polarity_checked=True,
        all_uncertains_resolved=True,
    )
    return updated


def build_project_document(
    ingestion: IngestionResult,
    board: BoardSpec,
    name: str,
    project_id: str | None = None,
    constraints: DesignConstraints | None = None,
) -> ProjectDocument:
    """Wrap an IngestionResult and BoardSpec into a validated ProjectDocument."""
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    effective_constraints = (
        constraints
        if constraints is not None
        else (ingestion.constraints if ingestion.constraints is not None else DesignConstraints())
    )
    return ProjectDocument(
        schema_version=SCHEMA_VERSION,
        project_id=project_id or str(uuid.uuid4()),
        revision=1,
        name=name,
        created_at=now_iso,
        updated_at=now_iso,
        board=board,
        netlist=ingestion.netlist,
        parts=ingestion.parts,
        footprints=ingestion.footprints,
        constraints=effective_constraints,
    )
