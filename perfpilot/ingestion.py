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


def import_json_netlist(
    source: str | Path | Mapping[str, Any],
    parts_lib: dict[str, PartDefinition] | None = None,
    footprints_lib: dict[str, FootprintDef] | None = None,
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
    return IngestionResult(
        netlist=netlist,
        parts=parts,
        footprints=fps,
        warnings=warnings,
        constraints=constraints,
    )


def import_csv_netlist(
    components_csv: str | Path,
    nets_csv: str | Path,
    parts_lib: dict[str, PartDefinition] | None = None,
    footprints_lib: dict[str, FootprintDef] | None = None,
) -> IngestionResult:
    """Import component and net CSVs (supports both compact `nodes` column and long format)."""
    comp_text = _read_text_or_path(components_csv)
    net_text = _read_text_or_path(nets_csv)

    components: list[ComponentInstance] = []
    for row in csv.DictReader(io.StringIO(comp_text)):
        nc_raw = (row.get("nc_pins") or "").strip()
        nc_pins = [p.strip() for p in nc_raw.replace(";", ",").split(",") if p.strip()]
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
    return IngestionResult(netlist=netlist, parts=parts, footprints=fps, warnings=warnings)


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
    "ic_opa2140": ("OPA2140",),
    "ic_lm324": ("LM324",),
    "ic_ne555": ("NE555",),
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
    if any(tok in v for tok in ("OPA2140", "TL082", "LM358", "OPA2134")):
        return "ic_opa2140", "dip_8_socket", None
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
        if value and value.upper() != "UNKNOWN" and part_def_id.startswith(("ic_", "reg_")):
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
    raw_nets: list[dict[str, Any]] = []
    for net_node in _find_children(nets_node, "net"):
        name_n = _find_child(net_node, "name")
        code_n = _find_child(net_node, "code")
        net_name = str(name_n[1]) if name_n and len(name_n) > 1 else f"NET_{code_n[1] if code_n else '0'}"
        if net_name.startswith("/"):
            net_name = net_name[1:] or "ROOT"
        nodes = []
        for n in _find_children(net_node, "node"):
            r_n = _find_child(n, "ref")
            p_n = _find_child(n, "pin")
            if r_n and p_n and len(r_n) > 1 and len(p_n) > 1:
                nodes.append({"refdes": str(r_n[1]), "logical_pin": str(p_n[1])})
        raw_nets.append({"net_id": net_name, "name": net_name, "nodes": nodes})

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
    return IngestionResult(netlist=netlist, parts=parts, footprints=fps, warnings=warnings)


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
