"""Verify the entire three-board bundle before exposing solve inputs."""

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from types import MappingProxyType

from .board import read_board
from .m2_snapshot import read_eda_snapshot
from .snapshot import (
    BOARDS, CAVITIES, CONNECTOR_TABLE, INVENTORY, PIN_TABLE, POLICY, ROLE_TABLE, ROOT, VIEW_TABLE,
    ConfirmationRequired, Issue, csv_rows, export_paths, inventory_path, read_snapshot, require,
)

HEADER = "B4B-XH-A"
HOUSING = "XHP-4"
FOOTPRINT = "JST_XH_B4B-XH-A"
MOUNTING_VIEW = "安装面（元件面 / top view）"
SOLDER_VIEW = "焊接面（solder side / bottom view）"
PITCH_MIL = 98.425
GEOMETRY_TOL_MIL = 1.0
ROLE_DIRECTIONS = {"PWR": "pwr", "GND": "gnd", "TX": "out", "RX": "in"}
PIN_COLUMNS = "board,connector,cavity,net,signal,direction,expected_device_pin,source"
CONNECTOR_COLUMNS = "part_number,series,circuits,role,view,cavity,pcb_pad,source,source_page,note"
VIEW_COLUMNS = "part_number,face,key_orientation,position_from_left,cavity,source"


@dataclass(frozen=True)
class Endpoint:
    board: str
    cavity: int
    pad: str
    net: str
    device_pin: str
    pin_name: str
    signal: str
    direction: str
    power_role: str | None
    voltage_mv: int | None
    source: str
    connector_source: str


@dataclass(frozen=True)
class Wire:
    wire_id: str
    a_cavity: int
    b_cavity: int


@dataclass(frozen=True)
class Stock:
    harness_id: str
    wires: tuple[Wire, ...]
    source: str

    @property
    def mapping(self):
        return tuple(wire.b_cavity for wire in self.wires)


@dataclass(frozen=True)
class View:
    cavity: int
    source: str


@dataclass(frozen=True)
class BoardProof:
    digests: Mapping[str, str]
    nets: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class VerifiedEvidence:
    snapshot_id: str
    endpoints: Mapping[str, tuple[Endpoint, ...]]
    board_proofs: Mapping[str, BoardProof]
    inventory: Mapping[str, Stock]
    views: Mapping[tuple[str, str, str, int], View]
    protected_signals: frozenset[str]
    source: str


def _connector_mapping(snapshot):
    pads = {}
    for source, row in csv_rows(snapshot.files[CONNECTOR_TABLE], CONNECTOR_TABLE, CONNECTOR_COLUMNS):
        require(row["part_number"] == HEADER and row["series"] == "XH" and row["circuits"] == "4"
                and row["role"] == "board_header" and row["source_page"]
                and row["view"] in (MOUNTING_VIEW, SOLDER_VIEW),
                "CONNECTOR_TABLE", source, "缺少正确的四芯针座型号、视图或资料页")
        require(row["cavity"] in ("1", "2", "3", "4") and row["pcb_pad"] == row["cavity"],
                "CONNECTOR_TABLE", source, "物理孔与焊盘应在 1–4 内一一对应")
        if row["view"] == MOUNTING_VIEW:
            cavity = int(row["cavity"])
            require(cavity not in pads, "CONNECTOR_TABLE", source, f"安装面重复孔 {cavity}")
            pads[cavity] = (row["pcb_pad"], f"{source} / {row['source_page']}")
    require(pads.keys() == set(CAVITIES), "CONNECTOR_TABLE", CONNECTOR_TABLE, "安装面映射必须覆盖四孔")
    return pads


def _read_views(snapshot):
    views = {}
    for location, row in csv_rows(snapshot.files[VIEW_TABLE], VIEW_TABLE, VIEW_COLUMNS):
        position = row["position_from_left"]
        require(row["part_number"] == HEADER and row["face"] == "mounting_surface"
                and row["key_orientation"] == "boss_right" and position in ("1", "2", "3", "4")
                and row["cavity"] == str(5 - int(position)) and row["source"],
                "VIEW_TABLE", location, "当前资料只确认防呆凸台朝右的板端安装面")
        key = (HEADER, row["face"], row["key_orientation"], int(position))
        require(key not in views, "VIEW_TABLE", location, "重复位置映射")
        views[key] = View(int(row["cavity"]), f"{location} / {row['source']}")
    require(len(views) == len(CAVITIES), "VIEW_TABLE", VIEW_TABLE, "安装面映射必须覆盖四个观察位置")
    return MappingProxyType(views)


def _read_roles(snapshot):
    doc = snapshot.json(ROLE_TABLE)
    pins, power = doc.get("u1_pins"), doc.get("power")
    require(doc.get("schema") == "sample-roles/1" and doc.get("device") == "UART_MCU" and doc.get("source")
            and isinstance(pins, dict) and pins.keys() == set("1234")
            and isinstance(power, dict) and power.keys() == set(BOARDS),
            "ROLE_SCHEMA", ROLE_TABLE, "需要样例 U1 的四脚角色、三板供受电角色及来源")
    signals = set()
    for number, row in pins.items():
        signal = row.get("signal") if isinstance(row, dict) else None
        require(isinstance(signal, str) and signal in ROLE_DIRECTIONS and signal not in signals
                and row.get("direction") == ROLE_DIRECTIONS[signal]
                and isinstance(row.get("name"), str) and row["name"],
                "ROLE_SCHEMA", f"{ROLE_TABLE}#u1_pins.{number}", "U1 的 PWR/GND/TX/RX 角色须唯一且方向明确")
        signals.add(signal)
    for board, row in power.items():
        expected = {"role": "source" if board == "mainA" else "sink", "voltage_mv": 3300}
        require(row == expected, "POWER_ROLE", f"{ROLE_TABLE}#power.{board}", f"样例板需声明 {expected}")
    return doc


def _pin_rows(snapshot):
    rows = {}
    for source, row in csv_rows(snapshot.files[PIN_TABLE], PIN_TABLE, PIN_COLUMNS):
        board, cavity = row["board"], row["cavity"]
        require(board in BOARDS and cavity in ("1", "2", "3", "4") and row["connector"] == "J1" and row["source"],
                "ENDPOINT_TABLE", source, "需要受控板号、连接器 J1、物理孔号及来源")
        key = (board, int(cavity))
        require(key not in rows, "DUPLICATE_ENDPOINT", source, f"{board} J1 孔 {cavity} 已存在")
        rows[key] = (source, row)
    missing = [(b, c) for b in BOARDS for c in CAVITIES if (b, c) not in rows]
    require(not missing, "ENDPOINT_TABLE", PIN_TABLE, f"缺少板卡及孔位 {missing}")
    return rows


def _finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _verify_geometry(topology, board, connector):
    location = f"{export_paths(board)[0]}#pcbComponents[J1]"
    header = topology.components["J1"]
    require(header.get("name") == FOOTPRINT and header["footprint"].get("name") == FOOTPRINT
            and type(header.get("layer")) is int and header["layer"] == 1
            and type(header.get("rotation")) is int and header["rotation"] == 0,
            "CONNECTOR_PLACEMENT", location, f"需要顶层、0° 的 {FOOTPRINT} 简化针座")
    xs, ys = [], []
    for cavity in CAVITIES:
        number, _ = connector[cavity]
        pad = topology.pads["J1", number]
        x, y, hole = pad.get("x"), pad.get("y"), pad.get("hole")
        require(_finite_number(x) and _finite_number(y) and isinstance(hole, list)
                and len(hole) == 2 and hole[0] == "ROUND" and _finite_number(hole[1]) and hole[1] > 0
                and pad.get("layer") == 12 and pad.get("metallization") is True,
                "CONNECTOR_GEOMETRY", f"{location}.pads[{number}]", "需要有效坐标及带镀层通孔")
        xs.append(x)
        ys.append(y)
    require(max(ys) - min(ys) <= GEOMETRY_TOL_MIL and all(
        abs(right - left - PITCH_MIL) <= GEOMETRY_TOL_MIL for right, left in zip(xs, xs[1:])
    ), "CONNECTOR_GEOMETRY", f"{location}.pads",
        f"安装面要求 1 孔在右端、焊盘共线、节距 2.50 mm，实际 x={xs}，y={ys} mil")


def _verify_endpoint(board, cavity, source, row, topology, connector, roles):
    pad, connector_source = connector
    export, net_path, _ = export_paths(board)
    net = topology.net_by_pin["J1", pad]
    require(row["net"] == net and topology.pins["J1", pad]["pinName"] == net,
            "ENDPOINT_NET", source, f"{board} J1.{pad} 在 {net_path} 的网络为 {net}，针表/引脚名不符")
    device, _, number = row["expected_device_pin"].partition(".")
    role = roles["u1_pins"].get(number)
    require(device == "U1" and role is not None, "ENDPOINT_DEVICE", source, "需要明确 U1 的器件脚号")
    signal, direction = role["signal"], role["direction"]
    require((row["signal"], row["direction"]) == (signal, direction),
            "ROLE_MISMATCH", source,
            f"{board} J1 孔 {cavity} → U1.{number}，{ROLE_TABLE} 声明 {signal}/{direction}，"
            f"针表给出 {row['signal']}/{row['direction']}")
    require(topology.pins[device, number]["pinName"] == role["name"],
            "ROLE_MISMATCH", f"{export}#schComponents[U1].pins[{number}].pinName",
            f"{ROLE_TABLE} 要求 U1.{number} 的引脚名为 {role['name']}")
    expected = {("J1", pad), (device, number)}
    extra = {"PWR": ("C1", "1"), "GND": ("C1", "2")}.get(signal)
    if extra:
        expected.add(extra)
    members = {key for key, value in topology.net_by_pin.items() if value == net}
    require(members == expected, "ENDPOINT_TOPOLOGY", source,
            f"{net_path} 网络 {net} 成员为 {sorted(members)}，预期 {sorted(expected)}")
    power = roles["power"][board] if signal == "PWR" else {}
    return Endpoint(board, cavity, pad, net, f"{device}.{number}", role["name"], signal, direction,
                    power.get("role"), power.get("voltage_mv"), source, connector_source)


def _verify_endpoints(snapshot, rows, connector, roles, board):
    topology = read_board(snapshot, board)
    _verify_geometry(topology, board, connector)
    require(topology.components["U1"].get("name") == roles["device"], "ROLE_MISMATCH",
            f"{export_paths(board)[0]}#pcbComponents[U1].name", f"应与 {ROLE_TABLE} 的器件类型一致")
    endpoints = tuple(_verify_endpoint(board, cavity, *rows[board, cavity], topology, connector[cavity], roles)
                      for cavity in CAVITIES)
    require({e.signal for e in endpoints} == ROLE_DIRECTIONS.keys(), "ENDPOINT_ROLES",
            PIN_TABLE, f"{board} 需要各一个 PWR/GND/TX/RX")
    nets = {}
    for (device, number), net in topology.net_by_pin.items():
        nets.setdefault(net, []).append(f"{device}.{number}")
    proof = BoardProof(MappingProxyType(topology.digests),
                       MappingProxyType({net: tuple(pins) for net, pins in nets.items()}))
    return endpoints, proof


def parse_wires(records, source):
    require(isinstance(records, list) and len(records) == len(CAVITIES),
            "WIRE_MAPPING", source, "需要四根显式导线记录")
    wires = []
    for i, record in enumerate(records):
        location = f"{source}[{i}]"
        require(isinstance(record, dict) and record.keys() == {"wire_id", "a_cavity", "b_cavity"},
                "WIRE_MAPPING", location, "需要 wire_id、a_cavity、b_cavity")
        wire, a, b = record["wire_id"], record["a_cavity"], record["b_cavity"]
        require(isinstance(wire, str) and wire.strip() and type(a) is int and type(b) is int
                and a in CAVITIES and b in CAVITIES,
                "WIRE_MAPPING", location, "导线标识必填，两端使用 1–4 的物理孔号")
        require(all(wire != w.wire_id and a != w.a_cavity and b != w.b_cavity for w in wires),
                "WIRE_MAPPING", location, "导线标识或一端孔号重复")
        wires.append(Wire(wire, a, b))
    return tuple(sorted(wires, key=lambda w: w.a_cavity))


def _read_stock(snapshot, harness_id):
    path = inventory_path(harness_id)
    stock = snapshot.json(path)
    require(stock.get("schema") == "harness-inventory/1" and stock.get("harness_id") == harness_id
            and stock.get("a_board") == "mainA" and stock.get("housing") == HOUSING
            and isinstance(stock.get("source"), str) and stock["source"],
            "INVENTORY_SCHEMA", path, f"需要 {harness_id} 的四芯库存线序及声明来源")
    return Stock(harness_id, parse_wires(stock.get("wires"), f"{path}#wires"), stock["source"])


def verify_snapshot(snapshot):
    policy = snapshot.json(POLICY)
    require(policy == {"schema": "solver-policy/1", "protected_signals": ["PWR", "GND"],
                       "scope": "design_connectivity"},
            "POLICY", POLICY, "首版固定保护电源和地")
    connector = _connector_mapping(snapshot)
    roles, rows = _read_roles(snapshot), _pin_rows(snapshot)
    endpoints, proofs = {}, {}
    for board in BOARDS:
        endpoints[board], proofs[board] = _verify_endpoints(snapshot, rows, connector, roles, board)
    inventory = {h: _read_stock(snapshot, h) for h in INVENTORY}
    return VerifiedEvidence(snapshot.snapshot_id, MappingProxyType(endpoints), MappingProxyType(proofs),
                            MappingProxyType(inventory), _read_views(snapshot),
                            frozenset(policy["protected_signals"]), snapshot.source)


def normalized_boards(evidence):
    return {board: {
        "endpoints": [asdict(pin) for pin in evidence.endpoints[board]],
        "nets": {net: sorted(pins) for net, pins in sorted(evidence.board_proofs[board].nets.items())},
    } for board in BOARDS}


def verify_evidence(root=ROOT, *, trusted_id=None, snapshot_path=None) -> VerifiedEvidence | Issue:
    try:
        if snapshot_path is not None:
            return verify_snapshot(read_eda_snapshot(snapshot_path, read_snapshot(root)))
        snapshot = read_snapshot(root, trusted_id=trusted_id)
        return verify_snapshot(snapshot)
    except ConfirmationRequired as exc:
        return exc.issue
