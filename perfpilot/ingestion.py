"""M1: Netlist ingestion (JSON / CSV / KiCad .net) and mandatory verification gate."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import uuid
from collections.abc import Iterable, Mapping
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
from perfpilot.models.project import (
    _STRUCTURAL_UNCERTAIN_PREFIXES,
    ProjectDocument,
    find_structural_netlist_errors,
)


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
    r"|(?<![A-Z0-9])(?:D_SMA|D_SMB|D_SMC|SOD-(?:123|128|323|523|923)[A-Z]?|DO-214(?:AA|AB|AC)?)(?![A-Z0-9])"
    r"|(?<![A-Z0-9])(?:[RC])?(?:0201|0402|0603|0805|1206|1210|2010|2512)(?![A-Z0-9])",
    re.IGNORECASE,
)

_PART_MODEL_CANONICAL_TOKENS: dict[str, tuple[str, ...]] = {
    "ic_ne5532": ("NE5532",),
    "ic_lm311": ("LM311",),
    "ic_lm358": ("LM358",),
    "ic_opa2140": ("OPA2140",),
    "ic_lm324": ("LM324",),
    "ic_tl072": ("TL072",),
    "ic_lm393": ("LM393",),
    "ic_74hc00": ("74HC00", "SN74HC00", "CD74HC00"),
    "ic_ne555": ("NE555",),
    "reg_ams1117": ("AMS1117",),
    "reg_7805": ("7805", "LM7805", "L7805"),
    "reg_lm317": ("LM317",),
    "npn_s8050": ("S8050",),
    "pnp_s8550": ("S8550",),
    "nmos_2n7000": ("2N7000",),
    "nmos_irfz44n": ("IRFZ44N",),
    "diode_1n4007": ("1N4007",),
    "diode_1n5819": ("1N5819",),
    "diode_1n4148": ("1N4148",),
}

_GENERIC_DIODE_VALUES: frozenset[str] = frozenset(
    {
        "D",
        "DIODE",
        "D_SMALL",
        "D_SCHOTTKY",
        "D_SCHOTTKY_SMALL",
        "D_ALT",
        "D_FILL",
        "D_ZENER",
        "D_ZENER_SMALL",
        "UNKNOWN",
    }
)

_MULTI_UNIT_REF_RE = re.compile(r"^([A-Za-z]+\d+)(?:([A-Za-z])|\.(\d+))$")
_PASSIVE_VALUE_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?\s*(?:[PNU\u03bcUMKG]?[\u03a9RFH]?|OHM|OHMS|KOHM|MOHM|NF|UF|PF|MF)?|\d+[RKM]\d+)$",
    re.IGNORECASE,
)
_SMA_TOKEN_RE = re.compile(r"(?<![A-Z0-9])SMA(?![A-Z0-9])")
_WORD_7400_RE = re.compile(r"(?<![A-Z0-9])7400(?![A-Z0-9])")
_WORD_7805_RE = re.compile(r"(?<![A-Z0-9])7805(?![A-Z0-9])")
_FOUR_PIN_SWITCH_PART_RE = re.compile(
    r"(?:4PIN|4_PIN|DUAL|MEC|DPST|DPDT|SPDT|2X2|TACT|3PIN)",
    re.IGNORECASE,
)
_FOUR_PIN_SWITCH_FP_RE = re.compile(
    r"(?:4PIN|4_PIN|4P(?![A-Z0-9])|TACT.*6X6|SW_PUSH_6MM|SW_TACT|DUAL|MEC)",
    re.IGNORECASE,
)


def _is_smd_footprint(footprint_name: str) -> bool:
    """Return True if a source footprint string matches common surface-mount (SMD) markers."""
    if not footprint_name:
        return False
    upper = footprint_name.upper()
    if ("_THT" in upper or "THT:" in upper) and "_SMD" not in upper and "SMD:" not in upper:
        return False
    return _SMD_FOOTPRINT_RE.search(footprint_name) is not None


def _detect_reused_part_alias(
    refdes: str, value: str, part_def_id: str, kicad_part: str = ""
) -> str | None:
    """Return a confirmation message when a source part value reuses another part's pinout model."""
    canonical_tokens = _PART_MODEL_CANONICAL_TOKENS.get(part_def_id)
    if not canonical_tokens:
        return None
    upper_val = value.strip().upper()
    upper_part = kicad_part.strip().upper()
    if part_def_id.startswith("diode_") and upper_val in _GENERIC_DIODE_VALUES:
        return None
    if any(tok in upper_val or tok in upper_part for tok in canonical_tokens):
        return None
    return (
        f"Component {refdes} ({value}) reused shared pinout model {part_def_id!r} "
        f"(canonical: {'/'.join(canonical_tokens)}); please manually confirm pinout and supply ratings"
    )


def _resolve_component_categories(
    refdes: str,
    kicad_fp: str,
    kicad_lib: str,
    kicad_part: str,
) -> tuple[str | None, str | None]:
    """Independently resolve (symbol_or_fp_category, refdes_category)."""
    r = refdes.strip().upper()
    fp = kicad_fp.strip().upper()
    lib = kicad_lib.strip().upper()
    kp = kicad_part.strip().upper()

    symbol_cat: str | None = None
    if (
        "3296" in fp
        or "POTENTIOMETER" in fp
        or "POTENTIOMETER" in kp
        or kp.startswith("R_POTENTIOMETER")
    ):
        symbol_cat = "potentiometer"
    elif (
        kp in ("R", "R_SMALL", "R_US", "R_SMALL_US")
        or kp.startswith(("R_NETWORK", "R_PACK"))
        or any(tok in fp for tok in ("RESISTOR_THT", "RESISTOR_SMD", "R_AXIAL"))
    ):
        symbol_cat = "resistor"
    elif (
        kp in ("C", "C_SMALL", "CP", "CP1", "C_POLARIZED", "C_POLARIZED_SMALL", "C_POLARIZED_US", "C_POLARIZED_SMALL_US")
        or kp.startswith(("C_POLARIZED", "CP_", "CP1"))
        or any(tok in fp for tok in ("CAPACITOR_THT", "CAPACITOR_SMD", "CP_RADIAL", "C_DISC", "C_RADIAL", "C_AXIAL"))
    ):
        symbol_cat = "capacitor"
    elif "LED" in kp or "LED" in fp or lib == "LED":
        symbol_cat = "led"
    elif (
        kp in ("D", "D_SMALL", "D_SCHOTTKY", "D_SCHOTTKY_SMALL", "D_ZENER", "D_ZENER_SMALL", "D_ALT", "D_FILL", "D_TVS")
        or kp.startswith(("D_", "DIODE"))
        or any(tok in fp for tok in ("DIODE_THT", "DIODE_SMD", "D_DO-", "D_SMA", "D_SMB", "D_SMC", "D_SOD"))
        or lib.startswith("DIODE")
    ):
        symbol_cat = "diode"
    elif lib == "SWITCH" or kp.startswith(("SW_", "SWITCH")) or "BUTTON_SWITCH" in fp or "TACT" in fp:
        symbol_cat = "switch"
    elif (
        "CONNECTOR" in lib
        or "CONNECTOR" in fp
        or "RF_CONNECTOR" in lib
        or "RF_CONNECTOR" in fp
        or "PINHEADER" in fp
        or "PINSOCKET" in fp
        or "TERMINALBLOCK" in fp
        or "COAXIAL" in fp
        or kp.startswith(("CONN_", "CON_"))
    ):
        symbol_cat = "connector"
    elif lib.startswith("TRANSISTOR") or kp.startswith(("Q_NPN", "Q_PNP", "Q_NMOS", "Q_PMOS")):
        symbol_cat = "transistor"
    elif lib.startswith("REGULATOR"):
        symbol_cat = "regulator"
    elif "BLUEPILL" in fp or "OLED" in fp or "ADS1115" in fp:
        symbol_cat = "module"
    elif (
        lib in ("74XX", "4XXX", "AMPLIFIER_OPERATIONAL", "COMPARATOR", "TIMER", "ANALOG_ADC", "INTERFACE", "LOGIC_LEVELTRANSLATOR")
        or lib.startswith(("AMPLIFIER_", "MCU_", "TIMER", "COMPARATOR", "74", "ANALOG_", "LOGIC_"))
        or any(tok in fp for tok in ("PACKAGE_DIP", "DIP-", "PACKAGE_SO", "SOIC", "TSSOP", "SSOP", "QFP", "QFN"))
    ):
        symbol_cat = "ic"

    ref_cat: str | None = None
    if r.startswith("RV"):
        ref_cat = "potentiometer"
    elif r.startswith(("SW", "BTN")):
        ref_cat = "switch"
    elif r.startswith("R"):
        ref_cat = "resistor"
    elif r.startswith("C"):
        ref_cat = "capacitor"
    elif r.startswith(("LD", "LED")):
        ref_cat = "led"
    elif r.startswith("D"):
        ref_cat = "diode"
    elif r.startswith("Q"):
        ref_cat = "transistor"
    elif r.startswith(("J", "P", "H", "CN", "CON")):
        ref_cat = "connector"
    elif r.startswith(("U", "IC")):
        ref_cat = "ic"

    return symbol_cat, ref_cat


def _parse_specific_model(
    text: str,
    *,
    is_ic_context: bool,
    is_connector_context: bool,
    is_passive_category: bool,
) -> tuple[str, str, str] | None:
    """Parse a single field (value OR kicad_part) into (part_def_id, footprint_id, model_category)."""
    t = text.strip().upper()
    if not t:
        return None
    if is_passive_category and _PASSIVE_VALUE_RE.match(t):
        return None

    if "NE5532" in t:
        return "ic_ne5532", "dip_8_socket", "ic"
    if "LM311" in t:
        return "ic_lm311", "dip_8_socket", "ic"
    if "LM358" in t:
        return "ic_lm358", "dip_8_socket", "ic"
    if "TL072" in t:
        return "ic_tl072", "dip_8_socket", "ic"
    if "LM393" in t:
        return "ic_lm393", "dip_8_socket", "ic"
    if any(tok in t for tok in ("OPA2140", "TL082", "OPA2134")):
        return "ic_opa2140", "dip_8_socket", "ic"
    if "LM324" in t:
        return "ic_lm324", "dip_14_socket", "ic"
    if any(tok in t for tok in ("74HC00", "74LS00", "74HCT00")):
        return "ic_74hc00", "dip_14_socket", "ic"
    if _WORD_7400_RE.search(t) and is_ic_context:
        return "ic_74hc00", "dip_14_socket", "ic"
    if "NE555" in t:
        return "ic_ne555", "dip_8_socket", "ic"
    if "STM32" in t:
        return "mod_stm32_bluepill", "mod_stm32_bluepill", "module"
    if "OLED" in t or "SSD1306" in t:
        return "mod_oled_i2c", "mod_oled_096_4p", "module"
    if "ADS1115" in t:
        return "mod_ads1115", "mod_adc_ads1115", "module"
    if "AMS1117" in t:
        return "reg_ams1117", "mod_buck_ams1117", "regulator"
    if any(tok in t for tok in ("LM7805", "L7805", "MC7805")) or (
        _WORD_7805_RE.search(t) and not is_passive_category
    ):
        return "reg_7805", "to220_vertical", "regulator"
    if "LM317" in t:
        return "reg_lm317", "to220_vertical", "regulator"
    if _SMA_TOKEN_RE.search(t) and is_connector_context:
        return "conn_sma", "sma_edge_th", "connector"
    if "LED" in t:
        return "led_generic", "led_5mm", "led"
    if any(tok in t for tok in ("1N5819", "SS14", "1N5817", "1N5818")):
        return "diode_1n5819", "axial_diode_do41", "diode"
    if any(
        tok in t
        for tok in ("1N4001", "1N4002", "1N4003", "1N4004", "1N4005", "1N4006", "1N4007")
    ):
        return "diode_1n4007", "axial_diode_do41", "diode"
    if any(tok in t for tok in ("1N4148", "1N914")):
        return "diode_1n4148", "axial_diode_do35", "diode"
    if any(tok in t for tok in ("2N7000", "BS170")):
        return "nmos_2n7000", "to92_transistor", "transistor"
    if any(tok in t for tok in ("IRFZ44N", "IRF540", "IRLZ44N")):
        return "nmos_irfz44n", "to220_vertical", "transistor"
    if any(tok in t for tok in ("S8550", "2N3906", "2N2905", "BC557")):
        return "pnp_s8550", "to92_transistor", "transistor"
    if any(tok in t for tok in ("S8050", "2N2222", "2N3904", "BC547")):
        return "npn_s8050", "to92_transistor", "transistor"
    return None


def _categories_compatible(symbol_cat: str, model_cat: str) -> bool:
    if symbol_cat == model_cat:
        return True
    if symbol_cat == "ic" and model_cat in ("ic", "regulator", "module"):
        return True
    if symbol_cat == "module" and model_cat in ("module", "regulator", "ic"):
        return True
    return False


def _fallback_for_category(
    cat: str | None,
    refdes: str,
    value: str,
    kicad_fp: str,
    kicad_part: str,
) -> tuple[str, str, str | None]:
    v = value.strip().upper()
    fp = kicad_fp.strip().upper()
    kp = kicad_part.strip().upper()
    vp = f"{v} {kp}".strip()
    fp_kp = f"{fp} {kp}".strip()

    if cat == "led":
        return "led_generic", "led_5mm", None
    if cat == "diode":
        return "diode_1n4148", "axial_diode_do35", None
    if cat == "transistor" or "TO-92" in fp or "TO92" in fp:
        if "PNP" in vp:
            return "pnp_s8550", "to92_transistor", None
        if "NPN" in vp:
            return "npn_s8050", "to92_transistor", None
        return (
            "npn_s8050",
            "to92_transistor",
            f"Unrecognized transistor {refdes} ({value}, {kicad_fp}); "
            "defaulted to npn_s8050/to92_transistor and requires manual NPN/PNP and EBC pinout confirmation",
        )
    if cat == "potentiometer":
        return "trimmer_pot", "trimmer_3296", None
    if cat == "switch":
        return "switch_tact", "tact_switch_6x6", None
    if cat == "resistor":
        if v in ("0", "0R", "0OHM", "0\u03a9"):
            return "res_zero_ohm_bridge", "axial_0.25w", None
        return "res_generic", "axial_0.25w", None
    if cat == "capacitor":
        if "ELEC" in fp or "UF" in v or "CP" in fp or kp.startswith(("C_POLARIZED", "CP")):
            return "cap_electrolytic", "radial_cap_elec_5mm", None
        return "cap_ceramic", "radial_cap_ceramic", None
    if cat == "connector":
        for n_pins in (1, 2, 3, 4, 5, 6, 8):
            if re.search(rf"1X0?{n_pins}(?![0-9])", fp_kp):
                return f"conn_header_{n_pins}p", f"header_1x{n_pins}", None
        if "TERMINAL" in fp_kp or "KF301" in fp_kp:
            return "conn_terminal_2p", "terminal_2p_5mm", None
        return (
            "conn_header_2p",
            "header_1x2",
            f"Connector {refdes} ({value}, {kicad_fp}) defaulted to conn_header_2p/header_1x2; please verify pin count",
        )
    return (
        "res_generic",
        "axial_0.25w",
        f"Unrecognized component {refdes} (value={value!r}, footprint={kicad_fp!r}); "
        "defaulted to res_generic/axial_0.25w and requires manual confirmation",
    )


def _analyze_kicad_component(
    refdes: str,
    value: str,
    kicad_fp: str,
    kicad_lib: str = "",
    kicad_part: str = "",
) -> tuple[str, str, str | None, str | None, str | None]:
    """Independently resolve symbol category, value model, libsource model, and footprint; cross-check consistency.

    Returns (part_def_id, footprint_id, uncertain_msg, model_conflict_msg, model_source).
    """
    fp = kicad_fp.strip().upper()
    lib = kicad_lib.strip().upper()
    symbol_cat, ref_cat = _resolve_component_categories(refdes, kicad_fp, kicad_lib, kicad_part)
    eff_cat = symbol_cat or ref_cat

    is_passive_category = eff_cat in ("resistor", "capacitor", "potentiometer")
    is_ic_context = (
        symbol_cat == "ic"
        or ref_cat == "ic"
        or lib in ("74XX", "4XXX")
        or any(tok in fp for tok in ("DIP-14", "SOIC-14", "SO-14", "TSSOP-14"))
    ) and not is_passive_category and symbol_cat not in ("diode", "led", "switch", "connector")
    is_connector_context = (
        symbol_cat == "connector"
        or (symbol_cat is None and ref_cat == "connector")
        or (symbol_cat is None and ref_cat is None)
        or any(tok in fp for tok in ("COAX", "RF_", "CONNECTOR_COAXIAL", "SMA_AMP", "SMA_EDGE", "SMA_SAMTEC"))
    ) and symbol_cat not in (
        "diode",
        "led",
        "resistor",
        "capacitor",
        "potentiometer",
        "switch",
        "ic",
        "transistor",
        "regulator",
    )

    kp_model = _parse_specific_model(
        kicad_part,
        is_ic_context=is_ic_context or (symbol_cat == "ic"),
        is_connector_context=is_connector_context,
        is_passive_category=False,
    )
    value_model = _parse_specific_model(
        value,
        is_ic_context=is_ic_context,
        is_connector_context=is_connector_context,
        is_passive_category=is_passive_category,
    )

    # Cross-check 1: concrete value model vs concrete symbol model conflict
    if value_model is not None and kp_model is not None and value_model[0] != kp_model[0]:
        sym_desc = f"{kicad_lib}:{kicad_part}" if kicad_lib else kicad_part
        conflict_msg = (
            f"Component {refdes} has conflicting value {value!r} ({value_model[0]}) and "
            f"symbol {sym_desc!r} ({kp_model[0]}); fix the schematic value or symbol before routing"
        )
        return kp_model[0], kp_model[1], None, conflict_msg, "kp"

    # Cross-check 2: explicit symbol/footprint category vs concrete value model conflict
    if (
        symbol_cat is not None
        and value_model is not None
        and not _categories_compatible(symbol_cat, value_model[2])
    ):
        sym_desc = f"{kicad_lib}:{kicad_part}" if (kicad_lib or kicad_part) else kicad_fp
        conflict_msg = (
            f"Component {refdes} has conflicting value {value!r} ({value_model[0]}, category={value_model[2]}) "
            f"and symbol/footprint {sym_desc!r} (category={symbol_cat}); fix the schematic before routing"
        )
        fb_part, fb_fp, _ = _fallback_for_category(symbol_cat, refdes, value, kicad_fp, kicad_part)
        return fb_part, fb_fp, None, conflict_msg, "symbol_fallback"

    if kp_model is not None:
        return kp_model[0], kp_model[1], None, None, "kp"
    if value_model is not None:
        return value_model[0], value_model[1], None, None, "value"

    if "BLUEPILL" in fp:
        return "mod_stm32_bluepill", "mod_stm32_bluepill", None, None, "fp"
    if is_connector_context and _SMA_TOKEN_RE.search(fp):
        return "conn_sma", "sma_edge_th", None, None, "fp"

    fb_part, fb_fp, fb_unc = _fallback_for_category(eff_cat, refdes, value, kicad_fp, kicad_part)
    return fb_part, fb_fp, fb_unc, None, None


def _infer_part_and_footprint(
    refdes: str,
    value: str,
    kicad_fp: str,
    kicad_lib: str = "",
    kicad_part: str = "",
) -> tuple[str, str, str | None]:
    """Infer (part_def_id, footprint_id, uncertainty_message) from KiCad/EasyEDA fields."""
    part_id, fp_id, unc_msg, conflict_msg, _ = _analyze_kicad_component(
        refdes, value, kicad_fp, kicad_lib=kicad_lib, kicad_part=kicad_part
    )
    return part_id, fp_id, conflict_msg or unc_msg


def import_kicad_netlist(
    source: str | Path,
    parts_lib: dict[str, PartDefinition] | None = None,
    footprints_lib: dict[str, FootprintDef] | None = None,
    part_overrides: Mapping[str, str] | None = None,
    footprint_overrides: Mapping[str, str] | None = None,
    *,
    split_bare_headers: bool = False,
    mated_plug_refdes: set[str] | None = None,
    external_supply_nets: Iterable[str] | None = None,
    independent_refdes: Iterable[str] | None = None,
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
    ext_supply_set = {s.strip() for s in (external_supply_nets or ()) if s and s.strip()}
    indep_set = {r.strip() for r in (independent_refdes or ()) if r and r.strip()}
    components: list[ComponentInstance] = []
    kicad_meta: dict[str, tuple[str, str, str]] = {}
    uncertains: list[UncertainItem] = []
    warnings: list[str] = []

    for comp_node in _find_children(comps_node, "comp"):
        ref_n = _find_child(comp_node, "ref")
        val_n = _find_child(comp_node, "value")
        fp_n = _find_child(comp_node, "footprint")
        libsrc_n = _find_child(comp_node, "libsource")
        if ref_n is None or len(ref_n) < 2:
            raise ValueError("KiCad (comp ...) missing (ref ...)")

        refdes = str(ref_n[1])
        value = str(val_n[1]) if val_n and len(val_n) > 1 else "UNKNOWN"
        kicad_fp = str(fp_n[1]) if fp_n and len(fp_n) > 1 else ""
        kicad_lib = ""
        kicad_part = ""
        if libsrc_n is not None:
            lib_n = _find_child(libsrc_n, "lib")
            part_n = _find_child(libsrc_n, "part")
            if lib_n and len(lib_n) > 1:
                kicad_lib = str(lib_n[1])
            if part_n and len(part_n) > 1:
                kicad_part = str(part_n[1])

        kicad_meta[refdes] = (kicad_lib, kicad_part, kicad_fp)

        inferred_part, inferred_fp, uncertain_msg, conflict_msg, model_source = (
            _analyze_kicad_component(
                refdes, value, kicad_fp, kicad_lib=kicad_lib, kicad_part=kicad_part
            )
        )
        part_def_id = p_ovr.get(refdes, inferred_part)
        footprint_id = f_ovr.get(refdes, inferred_fp)

        if conflict_msg and refdes not in p_ovr:
            uncertains.append(
                UncertainItem(
                    item_id=f"unc_model_conflict_{refdes}",
                    target_ref=refdes,
                    message=conflict_msg,
                    resolved=False,
                    blocking_kind="structural_error",
                )
            )
            warnings.append(conflict_msg)
        elif uncertain_msg and refdes not in p_ovr:
            uncertains.append(
                UncertainItem(
                    item_id=f"unc_{refdes}",
                    target_ref=refdes,
                    message=uncertain_msg,
                    resolved=False,
                )
            )

        if refdes not in p_ovr and not conflict_msg:
            alias_msg = _detect_reused_part_alias(refdes, value, part_def_id, kicad_part=kicad_part)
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
        upper_val_clean = value.strip().upper()
        if upper_val_clean and upper_val_clean != "UNKNOWN":
            if part_def_id.startswith(("ic_", "reg_", "npn_", "pnp_", "nmos_")):
                if model_source == "kp" and kicad_part and not conflict_msg:
                    # Value is a business alias (e.g. OpAmp_Stage1) while kicad_part holds the concrete model
                    inferred_part_number = kicad_part
                else:
                    inferred_part_number = value
            elif part_def_id.startswith("diode_") and upper_val_clean not in _GENERIC_DIODE_VALUES:
                inferred_part_number = value

        components.append(
            ComponentInstance(
                refdes=refdes,
                part_def_id=part_def_id,
                footprint_id=footprint_id,
                value=value,
                part_number=inferred_part_number,
                source_footprint=kicad_fp or None,
                independent_refdes=(refdes in indep_set),
            )
        )

    comp_map = {c.refdes: c for c in components}
    eff_parts_lib = parts_lib or PART_LIBRARY

    _DIODE_ANODE_TOKENS = {"A", "ANODE", "+", "POS", "POSITIVE", "P"}
    _DIODE_CATHODE_TOKENS = {"K", "C", "CATHODE", "-", "NEG", "NEGATIVE", "N"}
    _CAP_POS_TOKENS = {"+", "POS", "POSITIVE", "P", "A", "ANODE"}
    _CAP_NEG_TOKENS = {"-", "NEG", "NEGATIVE", "N", "K", "CATHODE"}
    _REG_IN_TOKENS = {"VI", "VIN", "IN", "INPUT", "V_IN"}
    _REG_ADJ_TOKENS = {"ADJ", "ADJUST"}
    _REG_GND_TOKENS = {"GND", "GROUND", "ADJ", "ADJ/GND", "GND/ADJ", "COM", "COMMON"}
    _REG_OUT_TOKENS = {"VO", "VOUT", "OUT", "OUTPUT", "V_OUT"}
    _BJT_EMITTER_TOKENS = {"E", "EMITTER"}
    _BJT_BASE_TOKENS = {"B", "BASE"}
    _BJT_COLLECTOR_TOKENS = {"C", "COLLECTOR"}
    _MOSFET_GATE_TOKENS = {"G", "GATE"}
    _MOSFET_DRAIN_TOKENS = {"D", "DRAIN"}
    _MOSFET_SOURCE_TOKENS = {"S", "SOURCE"}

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
            if "ADJ" in pin_by_name:
                if tok in _REG_ADJ_TOKENS:
                    return pin_by_name["ADJ"]
                if tok in _REG_OUT_TOKENS:
                    return pin_by_name.get("VOUT", pin_by_name.get("OUT", "2"))
                if tok in _REG_IN_TOKENS:
                    return pin_by_name.get("VIN", pin_by_name.get("IN", "3"))
            else:
                if tok in _REG_IN_TOKENS:
                    return pin_by_name.get("VIN", pin_by_name.get("IN", "1"))
                if tok in _REG_GND_TOKENS:
                    return pin_by_name.get("GND", "2")
                if tok in _REG_OUT_TOKENS:
                    return pin_by_name.get("VOUT", pin_by_name.get("OUT", "3"))
        elif part_def.part_family == "transistor":
            if {"G", "D", "S"}.issubset(pin_by_name):
                if tok in _MOSFET_GATE_TOKENS:
                    return pin_by_name["G"]
                if tok in _MOSFET_DRAIN_TOKENS:
                    return pin_by_name["D"]
                if tok in _MOSFET_SOURCE_TOKENS:
                    return pin_by_name["S"]
            else:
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
                    expected_desc = ", ".join(f"{p.logical_pin}={p.pin_name}" for p in part_def.pins)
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

    # Pass 2b: 2-terminal vs 4-pin tactile switch pinout mapping check
    for comp in components:
        if comp.part_def_id != "switch_tact":
            continue
        pin_to_nets: dict[str, set[str]] = {}
        for entry in raw_nets_with_fn:
            upper_net = str(entry["name"]).upper()
            if upper_net.startswith("UNCONNECTED-(") or upper_net == "NC":
                continue
            for ref_s, pin_s, _ in entry["nodes_fn"]:
                if ref_s == comp.refdes:
                    pin_to_nets.setdefault(pin_s, set()).add(str(entry["net_id"]))

        used_pins = set(pin_to_nets.keys())
        if used_pins != {"1", "2"} or pin_to_nets["1"] == pin_to_nets["2"]:
            continue

        _klib, kpart, kfp = kicad_meta.get(comp.refdes, ("", "", ""))
        kp_u = kpart.strip().upper()
        fp_u = kfp.strip().upper()

        is_explicit_2pin = bool(
            kp_u
            and (
                kp_u in ("SW_PUSH", "SW_SPST", "SW_PUSH_OPEN", "SW_PUSH_SMALL", "SW_SPST_SMALL")
                or (
                    kp_u.startswith(("SW_PUSH", "SW_SPST"))
                    and _FOUR_PIN_SWITCH_PART_RE.search(kp_u) is None
                )
            )
        )
        is_explicit_4pin = (
            bool(kp_u and _FOUR_PIN_SWITCH_PART_RE.search(kp_u) is not None)
            or (not is_explicit_2pin and bool(fp_u and _FOUR_PIN_SWITCH_FP_RE.search(fp_u) is not None))
        )

        if is_explicit_2pin:
            kicad_pin_remap[(comp.refdes, "2")] = "3"
            comp.pin_aliases["3"] = "kicad_pin_2"
            for unused_p in ("2", "4"):
                if unused_p not in comp.nc_pins:
                    comp.nc_pins.append(unused_p)
            warnings.append(
                f"Mapped 2-terminal switch {comp.refdes} ({kpart}) KiCad pin 2 -> logical pin 3 "
                "(pole B) on 4-pin tact_switch_6x6; unused duplicate pins ['2', '4'] marked as nc_pins"
            )
        elif is_explicit_4pin:
            # Explicit 4-pin tactile switch with pins 1 & 2 on different nets: preserve true short for DRC
            continue
        else:
            sw_msg = (
                f"Switch {comp.refdes} ({comp.value}) connects pins 1 and 2 to different nets without "
                "explicit 2-pin/4-pin libsource metadata; confirm whether it is a 2-terminal switch or "
                "a 4-pin tactile switch miswired across internally shorted pins 1-2"
            )
            uncertains.append(
                UncertainItem(
                    item_id=f"unc_switch_pinout_{comp.refdes}",
                    target_ref=comp.refdes,
                    message=sw_msg,
                    resolved=False,
                    blocking_kind="confirmable",
                )
            )
            warnings.append(sw_msg)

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

    # Pass 3: collect ALL split-refdes components per base_ref (excluding independent_refdes), then validate/merge
    unit_groups: dict[str, list[ComponentInstance]] = {}
    for comp in components:
        if comp.independent_refdes:
            continue
        m = _MULTI_UNIT_REF_RE.match(comp.refdes)
        if m:
            unit_groups.setdefault(m.group(1), []).append(comp)

    merged_multi_unit_refs: set[str] = set()
    ref_rewrite: dict[str, str] = {}
    merged_components_by_first: dict[str, ComponentInstance] = {}
    dropped_member_refs: set[str] = set()

    for base_ref, group_comps in unit_groups.items():
        if len(group_comps) < 2:
            continue
        has_multi_unit_member = any(
            (pdef := eff_parts_lib.get(c.part_def_id)) is not None
            and bool(pdef.swappable_subunits)
            and not pdef.internal_shorted_pin_groups
            for c in group_comps
        )
        if not has_multi_unit_member:
            continue

        member_refs = [c.refdes for c in group_comps]
        member_set = set(member_refs)
        conflict_reasons: list[str] = []

        if base_ref in comp_map:
            conflict_reasons.append(f"base refdes {base_ref!r} already exists alongside split units {member_refs}")
        part_ids = sorted({c.part_def_id for c in group_comps})
        fp_ids = sorted({c.footprint_id for c in group_comps})
        if len(part_ids) > 1:
            conflict_reasons.append(f"mismatched part_def_id across units: {part_ids}")
        if len(fp_ids) > 1:
            conflict_reasons.append(f"mismatched footprint_id across units: {fp_ids}")

        pin_nets: dict[str, set[str]] = {}
        for raw_net in raw_nets:
            upper_name = str(raw_net["name"]).upper()
            if upper_name.startswith("UNCONNECTED-(") or upper_name == "NC":
                continue
            for node in raw_net["nodes"]:
                if node["refdes"] in member_set:
                    pin_nets.setdefault(str(node["logical_pin"]), set()).add(str(raw_net["net_id"]))
        conflicting_pins = {p: sorted(ns) for p, ns in pin_nets.items() if len(ns) > 1}
        if conflicting_pins:
            conflict_reasons.append(f"same pin connected to different nets: {conflicting_pins}")

        if conflict_reasons:
            conflict_msg = (
                f"Cannot merge multi-unit symbols {member_refs} into {base_ref}: "
                + "; ".join(conflict_reasons)
            )
            uncertains.append(
                UncertainItem(
                    item_id=f"unc_multi_unit_conflict_{base_ref}",
                    target_ref=base_ref,
                    message=conflict_msg,
                    resolved=False,
                    blocking_kind="structural_error",
                )
            )
            warnings.append(conflict_msg)
            continue

        primary = group_comps[0]
        merged_nc: list[str] = []
        merged_aliases: dict[str, str] = {}
        for mc in group_comps:
            for p in mc.nc_pins:
                if p not in merged_nc:
                    merged_nc.append(p)
            merged_aliases.update(mc.pin_aliases)

        merged_comp = primary.model_copy(
            update={
                "refdes": base_ref,
                "nc_pins": merged_nc,
                "pin_aliases": merged_aliases,
            }
        )
        merged_multi_unit_refs.add(base_ref)
        merged_components_by_first[primary.refdes] = merged_comp
        for r_old in member_refs:
            ref_rewrite[r_old] = base_ref
            if r_old != primary.refdes:
                dropped_member_refs.add(r_old)
        warnings.append(
            f"Merged multi-unit KiCad symbols {', '.join(member_refs)} into single physical component "
            f"{base_ref} ({merged_comp.part_def_id})"
        )

    if ref_rewrite:
        new_components: list[ComponentInstance] = []
        for comp in components:
            if comp.refdes in dropped_member_refs:
                continue
            if comp.refdes in merged_components_by_first:
                new_components.append(merged_components_by_first[comp.refdes])
            else:
                new_components.append(comp)
        components = new_components
        comp_map = {c.refdes: c for c in components}

        for raw_net in raw_nets:
            deduped_nodes: list[dict[str, str]] = []
            seen_pairs: set[tuple[str, str]] = set()
            for node in raw_net["nodes"]:
                mapped_ref = ref_rewrite.get(node["refdes"], node["refdes"])
                pair = (mapped_ref, str(node["logical_pin"]))
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    deduped_nodes.append({"refdes": mapped_ref, "logical_pin": pair[1]})
            raw_net["nodes"] = deduped_nodes

        remapped_uncertains: list[UncertainItem] = []
        seen_unc_ids: set[str] = set()
        for item in uncertains:
            if item.target_ref in ref_rewrite:
                new_ref = ref_rewrite[item.target_ref]
                new_id = item.item_id
                if new_id.endswith(f"_{item.target_ref}"):
                    new_id = f"{new_id[: -len(item.target_ref)]}{new_ref}"
                if new_id not in seen_unc_ids:
                    seen_unc_ids.add(new_id)
                    remapped_uncertains.append(
                        item.model_copy(update={"item_id": new_id, "target_ref": new_ref})
                    )
            else:
                if item.item_id not in seen_unc_ids:
                    seen_unc_ids.add(item.item_id)
                    remapped_uncertains.append(item)
        uncertains = remapped_uncertains

    nets = _finalize_nets_and_nc(raw_nets, comp_map, warnings)

    # Pass 4: auto-mark unused subunits as nc_pins, guard missing power units, and check single-pin floating supplies
    connected_pins_by_ref: dict[str, set[str]] = {}
    for net in nets:
        for node in net.nodes:
            connected_pins_by_ref.setdefault(node.refdes, set()).add(node.logical_pin)

    existing_unc_ids = {u.item_id for u in uncertains}

    for net in nets:
        if net.net_status == "single_pin_floating" and net.net_class in ("power", "ground"):
            if net.net_id in ext_supply_set or net.name in ext_supply_set:
                net.external_supply_confirmed = True
            else:
                node = net.nodes[0]
                comp = comp_map.get(node.refdes)
                part_def = eff_parts_lib.get(comp.part_def_id) if comp is not None else None
                if part_def is not None and len(part_def.pins) >= 4:
                    pin_def = next((p for p in part_def.pins if p.logical_pin == node.logical_pin), None)
                    is_pwr_pin = (
                        pin_def is not None and pin_def.electrical_type in ("power", "ground")
                    ) or any(node.logical_pin in sg.shared_fixed_pins for sg in part_def.swappable_subunits)
                    if is_pwr_pin and len(connected_pins_by_ref.get(node.refdes, set())) >= 2:
                        unc_id = f"unc_floating_supply_{node.refdes}_{net.net_id}"
                        if unc_id not in existing_unc_ids:
                            existing_unc_ids.add(unc_id)
                            fl_msg = (
                                f"Active IC {node.refdes} ({comp.part_def_id}) power/ground pin "
                                f"{node.logical_pin} connects only to single-pin floating net {net.net_id!r}; "
                                "connect a power header/source or explicitly mark it with --external-supply-net"
                            )
                            uncertains.append(
                                UncertainItem(
                                    item_id=unc_id,
                                    target_ref=node.refdes,
                                    message=fl_msg,
                                    resolved=False,
                                    blocking_kind="confirmable",
                                )
                            )
                            warnings.append(fl_msg)

    for comp in components:
        part_def = eff_parts_lib.get(comp.part_def_id)
        if part_def is None or not part_def.swappable_subunits or part_def.internal_shorted_pin_groups:
            continue
        conn_pins = connected_pins_by_ref.get(comp.refdes, set())
        if not conn_pins:
            continue
        for group in part_def.swappable_subunits:
            has_active_subunit = any(
                len(set(unit.ordered_pins) & conn_pins) >= 2 for unit in group.units
            )
            if not (has_active_subunit or comp.refdes in merged_multi_unit_refs):
                continue

            unused_unit_ids: list[str] = []
            added_nc: list[str] = []
            for unit in group.units:
                if not (set(unit.ordered_pins) & conn_pins):
                    newly_marked = [p for p in unit.ordered_pins if p not in comp.nc_pins]
                    if newly_marked:
                        comp.nc_pins.extend(newly_marked)
                        unused_unit_ids.append(unit.unit_id)
                        added_nc.extend(newly_marked)
            if added_nc:
                warnings.append(
                    f"Auto-marked unused subunit(s) {', '.join(unused_unit_ids)} of "
                    f"{comp.refdes} ({comp.part_def_id}) as nc_pins: {added_nc}"
                )

            if group.shared_fixed_pins:
                missing_pwr = [p for p in group.shared_fixed_pins if p not in conn_pins]
                if missing_pwr:
                    unc_id = f"unc_missing_power_unit_{comp.refdes}"
                    if unc_id not in existing_unc_ids:
                        existing_unc_ids.add(unc_id)
                        pin_names = {p.logical_pin: p.pin_name for p in part_def.pins}
                        missing_desc = ", ".join(
                            f"pin {p}({pin_names.get(p, p)})" for p in missing_pwr
                        )
                        pwr_msg = (
                            f"Multi-unit IC {comp.refdes} ({comp.part_def_id}) is missing shared "
                            f"power/ground pin(s) {missing_desc}; check whether the KiCad power unit "
                            "(e.g. Unit C/E) was omitted from the schematic"
                        )
                        uncertains.append(
                            UncertainItem(
                                item_id=unc_id,
                                target_ref=comp.refdes,
                                message=pwr_msg,
                                resolved=False,
                                blocking_kind="structural_error",
                            )
                        )
                        warnings.append(pwr_msg)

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
    """Enforce mandatory verification of structural errors, floating supply nets, power/ground, ICs, polarity, and uncertains."""
    reasons: list[str] = []

    structural_errors = find_structural_netlist_errors(netlist, parts)
    for err in structural_errors:
        reasons.append(f"Structural error: {err}")

    comp_by_ref = {c.refdes: c for c in netlist.components}
    unresolved_floating_supply_nets: set[str] = set()
    for item in netlist.uncertain_items:
        if not item.resolved and item.item_id.startswith("unc_floating_supply_"):
            prefix = f"unc_floating_supply_{item.target_ref}_"
            if item.item_id.startswith(prefix):
                unresolved_floating_supply_nets.add(item.item_id[len(prefix) :])

    unconfirmed_floating_pg: list[str] = []
    for n in netlist.nets:
        if (
            n.net_status == "single_pin_floating"
            and n.net_class in ("power", "ground")
            and not n.external_supply_confirmed
        ):
            node = n.nodes[0]
            comp = comp_by_ref.get(node.refdes)
            part_def = parts.get(comp.part_def_id) if comp is not None else None
            pin_def = (
                next((p for p in part_def.pins if p.logical_pin == node.logical_pin), None)
                if part_def is not None
                else None
            )
            is_power_ground_pin = (
                pin_def is not None and pin_def.electrical_type in ("power", "ground")
            )
            if is_power_ground_pin or n.net_id in unresolved_floating_supply_nets:
                unconfirmed_floating_pg.append(n.net_id)
    if unconfirmed_floating_pg:
        reasons.append(
            "Single-pin floating power/ground net(s) require explicit external supply confirmation "
            f"(external_supply_confirmed=True or --external-supply-net): {unconfirmed_floating_pg}"
        )

    if confirm_verified:
        return VerificationGateReport(passed=len(reasons) == 0, blocking_reasons=reasons)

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


def apply_confirm_verified(
    netlist: CanonicalNetlist,
    external_supply_nets: Iterable[str] | None = None,
) -> CanonicalNetlist:
    """Return a copy of netlist with confirmable verification flags confirmed (never bypassing structural errors)."""
    updated = netlist.model_copy(deep=True)
    ext_supply_set = {s.strip() for s in (external_supply_nets or ()) if s and s.strip()}

    for comp in updated.components:
        comp.polarity_verified = True
    for net in updated.nets:
        if net.net_class in ("power", "ground"):
            net.verified_by_user = True
            if net.net_status == "single_pin_floating" and (
                net.net_id in ext_supply_set or net.name in ext_supply_set
            ):
                net.external_supply_confirmed = True

    confirmed_ext_supply_ids = {
        n.net_id
        for n in updated.nets
        if n.net_status == "single_pin_floating"
        and n.net_class in ("power", "ground")
        and n.external_supply_confirmed
    }
    unconfirmed_floating_supply_ids = {
        n.net_id
        for n in updated.nets
        if n.net_status == "single_pin_floating"
        and n.net_class in ("power", "ground")
        and not n.external_supply_confirmed
    }

    for item in updated.uncertain_items:
        if item.blocking_kind == "structural_error" or item.item_id.startswith(
            _STRUCTURAL_UNCERTAIN_PREFIXES
        ):
            item.resolved = False
            continue
        if item.item_id.startswith("unc_floating_supply_"):
            prefix = f"unc_floating_supply_{item.target_ref}_"
            if item.item_id.startswith(prefix):
                target_net = item.item_id[len(prefix) :]
                if target_net in confirmed_ext_supply_ids:
                    item.resolved = True
            elif not unconfirmed_floating_supply_ids:
                item.resolved = True
            continue
        item.resolved = True

    updated.verification_checklist = VerificationChecklist(
        power_nets_checked=True,
        ic_pins_checked=True,
        polarity_checked=True,
        all_uncertains_resolved=all(u.resolved for u in updated.uncertain_items),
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
