"""Protel2 netlist parser, role-table loader, and deterministic electrical attribute inference."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..contracts import ElectricalAttr
from ..io_utils import (
    ConfirmationRequiredV2,
    is_exact_int,
    require,
    strict_json_object,
)

PROTEL_MEMBER_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_$.]*)-([A-Za-z0-9_+#]+)(?:\s+(.*))?$")
_RAIL_VOLTAGE_RE = re.compile(
    r"^[+]?(?:(?:VDD|VCC|VIN|VBUS|VOUT|PWR|SYS|MAIN|SUB)[_-]?)?(?:(\d+)V(\d+)|(\d+(?:\.\d+)?)V)(?:[A-Z]|[_-].*)?$",
    re.IGNORECASE,
)
_GND_NET_RE = re.compile(r"^(?:[APDC]?GND|VSS|COM|REF_GND)(?:[_-][A-Z0-9]+)?$", re.IGNORECASE)
_SHIELD_NET_RE = re.compile(r"^(?:SHIELD|SHLD|CHASSIS|FG|PE|EARTH)(?:[_-][A-Z0-9]+)?$", re.IGNORECASE)
_NC_NET_RE = re.compile(r"^(?:NC|N\.C\.|NO_CONNECT|UNCONNECTED.*)$", re.IGNORECASE)
_ANON_NET_RE = re.compile(r"^(?:\$\d*N\d+|NET[A-Za-z0-9]+_[A-Za-z0-9]+)$")
_PCB_MECH_FP_RE = re.compile(r"(?:孔|HOLE|MOUNT|FIDUCIAL|FID|MARK|SHIELD_PAD)", re.IGNORECASE)


def is_anonymous_eda_net(net_name: str) -> bool:
    """Return True if `net_name` is an auto-generated unnamed EDA net like `$4N68`."""
    return bool(_ANON_NET_RE.match(net_name.strip()))


def nets_equivalent(
    net_a: str,
    members_a: set[tuple[str, str]],
    net_b: str,
    members_b: set[tuple[str, str]],
) -> bool:
    """True when two net names match, or both are anonymous `$...` nets with identical pin sets."""
    if net_a == net_b:
        return True
    return bool(
        is_anonymous_eda_net(net_a)
        and is_anonymous_eda_net(net_b)
        and members_a
        and members_a == members_b
    )


def is_pcb_mechanical_footprint(comp: Mapping[str, Any]) -> bool:
    """True when a PCB-only component is a mounting hole or fiducial rather than an electrical part."""
    fp = comp.get("footprint")
    fp_name = str(fp.get("name") or "") if isinstance(fp, dict) else str(fp or "")
    name = str(comp.get("name") or "")
    return bool(_PCB_MECH_FP_RE.search(f"{fp_name} {name}"))


def parse_sch_netlist_json(
    raw_json: Any,
    source: str,
) -> dict[tuple[str, str], tuple[str, str]]:
    """Return {(designator, pin_number): (pin_name, net_name)} from schNetlistJson if present."""
    if not raw_json:
        return {}
    require(isinstance(raw_json, str), "EXPORT_SCHEMA", f"{source}#schNetlistJson", "schNetlistJson 需为字符串")
    doc = strict_json_object(raw_json, f"{source}#schNetlistJson")
    comps = doc.get("components")
    require(isinstance(comps, dict), "EXPORT_SCHEMA", f"{source}#schNetlistJson.components", "缺少 components 对象")
    result: dict[tuple[str, str], tuple[str, str]] = {}
    for comp in comps.values():
        if not isinstance(comp, dict):
            continue
        props = comp.get("props")
        des = props.get("Designator") if isinstance(props, dict) else None
        if not isinstance(des, str) or not des:
            continue
        pin_map = comp.get("pinInfoMap")
        if not isinstance(pin_map, dict):
            continue
        for pin_num, pinfo in pin_map.items():
            if not isinstance(pinfo, dict):
                continue
            num = str(pinfo.get("number") or pin_num)
            pname = str(pinfo.get("name") or "")
            net = str(pinfo.get("net") or "")
            result[(des, num)] = (pname, net)
    return result


def parse_protel2_netlist(
    data: bytes,
    source: str,
) -> tuple[dict[str, dict[str, str]], dict[tuple[str, str], str], dict[str, tuple[tuple[str, str], ...]]]:
    """Parse general Protel2 netlists supporting alphanumeric designators and pin IDs."""
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise ConfirmationRequiredV2("NETLIST_SYNTAX", source, f"网表需要 UTF-8 文本: {exc}") from exc
    if not lines or lines[0].strip() != "PROTEL NETLIST 2.0":
        raise ConfirmationRequiredV2("NETLIST_SYNTAX", f"{source}:1", "缺少 Protel2 网表头")

    opener: str | None = None
    expected_close = ""
    block: list[tuple[int, str]] = []
    blocks: list[tuple[str, list[tuple[int, str]]]] = []
    for lineno, raw in enumerate(lines[1:], 2):
        line = raw.strip()
        if not line:
            continue
        if opener is None:
            if line == "[":
                opener, expected_close = "[", "]"
            elif line == "(":
                opener, expected_close = "(", ")"
            else:
                raise ConfirmationRequiredV2("NETLIST_SYNTAX", f"{source}:{lineno}", f"未知网表块起始符号 {line!r}")
        elif line == expected_close:
            blocks.append((opener, block))
            opener, block = None, []
        elif line in ("[", "]", "(", ")"):
            raise ConfirmationRequiredV2("NETLIST_SYNTAX", f"{source}:{lineno}", "网表块界限冲突")
        else:
            block.append((lineno, line))
    if opener is not None:
        raise ConfirmationRequiredV2("NETLIST_SYNTAX", source, "网表块未闭合")

    components: dict[str, dict[str, str]] = {}
    net_by_pin: dict[tuple[str, str], str] = {}
    nets_mut: dict[str, list[tuple[str, str]]] = {}
    member_match = PROTEL_MEMBER_RE.match

    for kind, rows in blocks:
        if not rows:
            raise ConfirmationRequiredV2("NETLIST_SYNTAX", source, "空网表块")
        first_ln, first = rows[0]
        if kind == "[":
            props: dict[str, str] = {}
            idx = 0
            n_rows = len(rows)
            while idx < n_rows:
                key = rows[idx][1]
                if key == "*":
                    break
                val = rows[idx + 1][1] if idx + 1 < n_rows and rows[idx + 1][1] != "*" else ""
                props[key] = val
                idx += 2
            designator = props.get("DESIGNATOR") or props.get("Designator") or ""
            if not designator:
                raise ConfirmationRequiredV2("NETLIST_SYNTAX", f"{source}:{first_ln}", "器件块缺少 DESIGNATOR")
            if designator in components:
                raise ConfirmationRequiredV2("DUPLICATE_COMPONENT", f"{source}:{first_ln}", f"重复器件 {designator}")
            components[designator] = props
            continue

        net_name = first
        if net_name in nets_mut:
            raise ConfirmationRequiredV2("DUPLICATE_NET", f"{source}:{first_ln}", f"重复网络 {net_name}")
        if len(rows) < 2:
            raise ConfirmationRequiredV2("EMPTY_NET", f"{source}:{first_ln}", f"网络 {net_name} 无成员")
        members: list[tuple[str, str]] = []
        for mem_ln, line in rows[1:]:
            match = member_match(line)
            if match is None:
                raise ConfirmationRequiredV2("NETLIST_SYNTAX", f"{source}:{mem_ln}", f"无法解析网表成员 {line!r}")
            des, pin_num = match.group(1), match.group(2)
            key = (des, pin_num)
            prev_net = net_by_pin.get(key)
            if prev_net is not None:
                raise ConfirmationRequiredV2(
                    "DUPLICATE_NET_PIN",
                    f"{source}:{mem_ln}",
                    f"{des}.{pin_num} 已出现在网络 {prev_net}，又出现在 {net_name}",
                )
            net_by_pin[key] = net_name
            members.append(key)
        nets_mut[net_name] = members

    nets = {name: tuple(members) for name, members in sorted(nets_mut.items())}
    return components, net_by_pin, nets


def _opt_int_from_text(val: Any) -> int | None:
    if val is None or val == "":
        return None
    if is_exact_int(val):
        return val
    if isinstance(val, str):
        text = val.strip()
        if not text:
            return None
        return int(text)
    raise ValueError(f"期望整数，收到 {val!r}")


EXTRA_ROLE_FIELDS = {
    "voltage_min_mv": "最低电压 (mV)", "voltage_max_mv": "最高电压 (mV)",
    "bus_group": "总线组", "isolation_domain": "隔离域", "diff_pair_id": "差分对",
    "active_low": "低有效 (true / false)", "pull_type": "上下拉", "pinmux_group": "复用组",
    "direction": "方向",
}
_REQUIRED_ROLE_COLS = ("protocol", "role", "voltage_nom_mv", "max_tolerant_mv", "current_ma", *EXTRA_ROLE_FIELDS)


def _validate_role_row(row: Mapping[str, Any], loc: str) -> None:
    status = str(row.get("confirm_status") or "").strip().upper()
    if "confirm_status" in row and status not in {"CONFIRMED", "AUTO_SAFE"}:
        raise ConfirmationRequiredV2(
            "UNCONFIRMED_ROLE_TABLE",
            loc,
            f"角色表存在未确认行 (confirm_status={status})，请人工核对电气参数并将 confirm_status 改为 CONFIRMED",
        )
    for col in _REQUIRED_ROLE_COLS:
        if str(row.get(col) or "").strip().upper() == "TODO":
            raise ConfirmationRequiredV2(
                "UNCONFIRMED_ROLE_TABLE",
                loc,
                f"角色表存在未确认占位 {col}=TODO，请人工核对补全后再加载",
            )
    protocol = str(row.get("protocol") or "").strip()
    role = str(row.get("role") or "").strip().lower()
    if status == "AUTO_SAFE" and (protocol.upper(), role) not in {
        ("NC", "nc"), ("SHIELD", "chassis_shield"), ("GND", "gnd"),
    }:
        raise ConfirmationRequiredV2("UNCONFIRMED_ROLE_TABLE", loc, "该电气角色不允许通过 AUTO_SAFE 自动确认")
    if status and not role:
        raise ConfirmationRequiredV2("UNCONFIRMED_ROLE_TABLE", loc, "已确认的角色行必须明确角色")
    if protocol and protocol.upper() != "PWR" and role in {"source", "sink"}:
        raise ConfirmationRequiredV2(
            "ROLE_DIRECTION_INVALID",
            loc,
            f"非 PWR 信号（protocol={protocol}）不支持 role={role}；"
            "请使用 out/in（或 tx/rx），source/sink 仅用于电源轨",
        )


def parse_role_table(role_source: Path | Mapping[str, Any] | None, *, raw: bytes | None = None) -> dict[str, Any]:
    """Load optional pin/net electrical role overrides from JSON or CSV."""
    if role_source is None:
        return {"by_pin": {}, "by_net": {}}
    if isinstance(role_source, Mapping):
        if "by_pin" in role_source or "by_net" in role_source:
            by_pin = dict(role_source.get("by_pin", {}))
            by_net = dict(role_source.get("by_net", {}))
        else:
            by_pin, by_net = {}, dict(role_source)
        for k, v in (*by_pin.items(), *by_net.items()):
            if isinstance(v, Mapping):
                _validate_role_row(v, f"role_table[{k}]")
        return {"by_pin": by_pin, "by_net": by_net}

    path = Path(role_source)
    if raw is None:
        raw = path.read_bytes()
    if path.suffix.lower() == ".json":
        obj = strict_json_object(raw, str(path))
        by_pin = dict(obj.get("by_pin", {}))
        by_net = dict(obj.get("by_net", {}))
        for k, v in (*by_pin.items(), *by_net.items()):
            if isinstance(v, Mapping):
                _validate_role_row(v, f"{path}#{k}")
        return {"by_pin": by_pin, "by_net": by_net}

    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    columns = [name.strip() for name in reader.fieldnames or ()]
    require(len(columns) == len(set(columns)), "ROLE_TABLE_SCHEMA", str(path), "角色表含重复列")
    by_pin = {}
    by_net = {}
    for row_idx, row in enumerate(reader, start=2):
        cleaned = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
        _validate_role_row(cleaned, f"{path}:{row_idx}")
        conn = cleaned.get("connector") or cleaned.get("connector_ref") or ""
        cav = cleaned.get("cavity") or cleaned.get("cavity_id") or cleaned.get("pin") or ""
        net = cleaned.get("net") or cleaned.get("net_name") or ""
        if conn and cav:
            require(f"{conn}.{cav}" not in by_pin, "DUPLICATE_ENDPOINT", f"{path}:{row_idx}", f"角色表重复引脚 {conn}.{cav}")
            by_pin[f"{conn}.{cav}"] = cleaned
        elif net:
            require(net not in by_net, "DUPLICATE_NET", f"{path}:{row_idx}", f"角色表重复网络 {net}")
            by_net[net] = cleaned
    return {"by_pin": by_pin, "by_net": by_net}


def _parse_rail_voltage_mv(net_name: str) -> int | None:
    match = _RAIL_VOLTAGE_RE.match(net_name.strip())
    if not match:
        return None
    if match.group(1) is not None and match.group(2) is not None:
        whole = int(match.group(1))
        frac = match.group(2)
        scale = 1000 // (10 ** len(frac))
        return whole * 1000 + int(frac) * scale
    if match.group(3) is not None:
        return int(round(float(match.group(3)) * 1000.0))
    return None


def _attr_from_override(override: Mapping[str, Any], default_net: str) -> ElectricalAttr:
    protocol = str(override.get("protocol") or "CUSTOM")
    bus_group = str(override.get("bus_group") or protocol)
    role = str(override.get("role") or override.get("direction") or "bidir_pp")
    v_nom = _opt_int_from_text(override.get("voltage_nom_mv"))
    v_min = _opt_int_from_text(override.get("voltage_min_mv"))
    v_max = _opt_int_from_text(override.get("voltage_max_mv"))
    v_tol = _opt_int_from_text(override.get("max_tolerant_mv"))
    curr = _opt_int_from_text(override.get("current_ma"))
    active_low_raw = override.get("active_low")
    if active_low_raw in (None, ""):
        active_low = None
    elif isinstance(active_low_raw, str) and active_low_raw.lower() in ("true", "false"):
        active_low = active_low_raw.lower() == "true"
    elif isinstance(active_low_raw, bool):
        active_low = active_low_raw
    else:
        raise ConfirmationRequiredV2("INVALID_ATTRIBUTE", default_net, "active_low 须为 true 或 false")
    return ElectricalAttr(
        bus_group=bus_group,
        protocol=protocol,
        role=role,
        voltage_nom_mv=v_nom,
        voltage_min_mv=v_min if v_min is not None else v_nom,
        voltage_max_mv=v_max if v_max is not None else v_nom,
        max_tolerant_mv=v_tol if v_tol is not None else v_max,
        current_ma=curr,
        isolation_domain=str(override.get("isolation_domain") or "ISO0"),
        diff_pair_id=str(override["diff_pair_id"]) if override.get("diff_pair_id") else None,
        active_low=active_low,
        pull_type=str(override["pull_type"]) if override.get("pull_type") else None,
        pinmux_group=str(override["pinmux_group"]) if override.get("pinmux_group") else None,
        signal_name=str(override.get("signal") or override.get("signal_name") or default_net),
        direction=str(override.get("direction") or role),
    )


def infer_electrical_attr(
    net_name: str,
    *,
    pin_name: str = "",
    no_connected: bool = False,
    override: Mapping[str, Any] | None = None,
) -> ElectricalAttr:
    """Resolve electrical attributes deterministically from override or safe rail/NC rules."""
    if override:
        return _attr_from_override(override, net_name or "NC")
    if no_connected or not net_name or _NC_NET_RE.match(net_name):
        return ElectricalAttr(
            bus_group="NC",
            protocol="NC",
            role="nc",
            signal_name="NC",
            direction="nc",
        )
    if _SHIELD_NET_RE.match(net_name) or _SHIELD_NET_RE.match(pin_name):
        return ElectricalAttr(
            bus_group="SHIELD",
            protocol="SHIELD",
            role="chassis_shield",
            voltage_nom_mv=0,
            signal_name="SHIELD",
            direction="gnd",
        )
    if _GND_NET_RE.match(net_name):
        return ElectricalAttr(
            bus_group="GND_SYS",
            protocol="GND",
            role="gnd",
            voltage_nom_mv=0,
            voltage_min_mv=0,
            voltage_max_mv=0,
            max_tolerant_mv=0,
            signal_name="GND",
            direction="gnd",
        )
    rail_mv = _parse_rail_voltage_mv(net_name)
    if rail_mv is not None:
        return ElectricalAttr(
            bus_group=f"PWR_{rail_mv}MV",
            protocol="PWR",
            role="bidir_pwr",
            voltage_nom_mv=rail_mv,
            voltage_min_mv=rail_mv,
            voltage_max_mv=rail_mv,
            max_tolerant_mv=rail_mv,
            signal_name="PWR",
            direction="pwr",
        )
    return ElectricalAttr(
        bus_group=net_name,
        protocol="CUSTOM",
        role="bidir_pp",
        signal_name=net_name,
        direction="bidir",
    )
