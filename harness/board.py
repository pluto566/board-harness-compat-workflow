"""Bind and cross-check the EDA representations of each sample board."""

import re
from dataclasses import dataclass

from .snapshot import ConfirmationRequired, export_paths, json_object, project_paths, require, sha256

COMPONENT_PINS = {"J1": frozenset("1234"), "U1": frozenset("1234"), "C1": frozenset("12")}
NET_MEMBER = re.compile(r"([A-Za-z]+\d+)-(\d+)\s+\S+\s+\S+")
SUM_ENTRY = re.compile(r"([0-9a-fA-F]{64})[ \t]+([A-Za-z0-9._-]+)")


@dataclass(frozen=True)
class BoardTopology:
    net_by_pin: dict
    pins: dict
    components: dict
    pads: dict
    digests: dict


def _verify_sums(snapshot, board):
    export, net, path = export_paths(board)
    expected = {f.rsplit("/", 1)[1]: f for f in (export, net)}
    digests = {}
    try:
        lines = snapshot.files[path].decode("utf-8").splitlines()
    except UnicodeError as exc:
        raise ConfirmationRequired("INVALID_SUMS", path, "摘要表需要 UTF-8 文本") from exc
    for number, line in enumerate(lines, 1):
        location = f"{path}:{number}"
        entry = SUM_ENTRY.fullmatch(line)
        require(entry is not None, "INVALID_SUMS", location, "需要 SHA-256 和文件名")
        checksum, name = entry.groups()
        require(name in expected and name not in digests, "INVALID_SUMS", location, f"多余或重复条目 {name}")
        raw_path = expected[name]
        actual = sha256(snapshot.files[raw_path])
        require(actual == checksum.lower(), "EXPORT_DIGEST", location,
                f"{raw_path} 摘要预期 {checksum}，实际 {actual}")
        digests[name] = actual
    require(digests.keys() == expected.keys(), "INVALID_SUMS", path,
            f"缺少条目 {sorted(expected.keys() - digests.keys())}")
    return {"export.json": digests["export.json"], "netlist": digests[f"{board}.net"]}


def _profile_entry(profile, key, uuid, index_path):
    location = f"{index_path}#profile.{key}"
    entries = profile.get(key)
    require(isinstance(entries, dict) and set(entries) == {uuid},
            "BOARD_IDENTITY", location, f"应只登记 {uuid}")
    entry = entries[uuid]
    require(isinstance(entry, dict) and entry.get("uuid") == uuid,
            "BOARD_IDENTITY", location, f"条目 uuid 应为 {uuid}")
    return entry


def _verify_native_document(data, path, doc_type, uuid):
    matched = []
    for number, line in enumerate(data.splitlines(), 1):
        if not line.startswith(b'{"type":"DOCHEAD",'):
            continue
        head = json_object(line.partition(b"||")[2].removesuffix(b"|"), f"{path}:{number}")
        if head.get("docType") == doc_type:
            matched.append(head.get("uuid"))
    require(matched == [uuid], "BOARD_IDENTITY", f"{path}#DOCHEAD",
            f"{doc_type} UUID 应为 {uuid}，实际 {matched}")


def _verify_identity(snapshot, board, data):
    index_path, sch_path, sheet_path, pcb_path, _ = project_paths(board)
    export = export_paths(board)[0]
    binding = snapshot.bindings[board]
    index = snapshot.json(index_path)
    profile = index.get("profile")
    require(index.get("name") == board and index.get("format") == "folder"
            and index.get("pcb_count") == 1 and isinstance(profile, dict),
            "BOARD_IDENTITY", index_path, f"应为 {board} 的单 PCB 文件夹工程")
    board_uuid, sch_uuid, sheet_uuid, pcb_uuid = (
        binding[key] for key in ("board_uuid", "schematic_uuid", "sheet_uuid", "pcb_uuid")
    )
    _profile_entry(profile, "boards", board_uuid, index_path)
    sch = _profile_entry(profile, "schematics", sch_uuid, index_path)
    sheet = _profile_entry(profile, "sheets", sheet_uuid, index_path)
    pcb = _profile_entry(profile, "pcbs", pcb_uuid, index_path)
    require(sch.get("board") == pcb.get("board") == board_uuid and sheet.get("schematic_uuid") == sch_uuid,
            "BOARD_IDENTITY", f"{index_path}#profile", "图页、原理图及 PCB 的归属与清单不一致")
    require((sch.get("name"), sheet.get("title"), pcb.get("title")) == ("Schematic1", "P1", "PCB1"),
            "BOARD_IDENTITY", f"{index_path}#profile", "文档名与冻结工程文件不一致")
    for path, doc_type, uuid in ((sch_path, "SCH", sch_uuid), (sheet_path, "SCH_PAGE", sheet_uuid),
                                 (pcb_path, "PCB", pcb_uuid)):
        _verify_native_document(snapshot.files[path], path, doc_type, uuid)
    if snapshot.source == "development-snapshot/1":
        source = data.get("_source")
        require(isinstance(source, dict) and source.get("project") == index_path
                and source.get("exporter") == "tools/export_board.js"
                and "project" in data and data["project"] is None,
                "BOARD_IDENTITY", f"{export}#_source", f"应为绑定 {index_path} 的首轮 project=null 导出")
    require(data.get("schematicPages") == [{"uuid": sheet_uuid, "name": "P1", "parentSchematicUuid": sch_uuid}],
            "BOARD_IDENTITY", f"{export}#schematicPages", f"应只导出 {board} 图页 {sheet_uuid}，上级 {sch_uuid}")
    require(data.get("pcbs") == [{"uuid": pcb_uuid, "name": "PCB1"}],
            "BOARD_IDENTITY", f"{export}#pcbs", f"应只导出 {board} PCB {pcb_uuid}")


def _protel_blocks(data, path):
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeError as exc:
        raise ConfirmationRequired("NETLIST_SYNTAX", path, "网表需要 UTF-8 文本") from exc
    require(lines and lines[0].strip() == "PROTEL NETLIST 2.0",
            "NETLIST_SYNTAX", f"{path}:1", "缺少 Protel2 网表头")
    opener = None
    block = []
    for number, raw in enumerate(lines[1:], 2):
        line = raw.strip()
        if not line:
            continue
        location = f"{path}:{number}"
        if opener is None:
            require(line in ("[", "("), "NETLIST_SYNTAX", location, f"未知网表条目 {line!r}")
            opener = line
        elif (opener, line) in (("[", "]"), ("(", ")")):
            yield opener, block
            opener, block = None, []
        else:
            require(line not in ("[", "]", "(", ")"), "NETLIST_SYNTAX", location, "网表块界限冲突")
            block.append((location, line))
    require(opener is None, "NETLIST_SYNTAX", path, "网表块没有结束")


def _parse_protel2(data, path):
    footprints = {}
    nets = set()
    members = {}
    for opener, block in _protel_blocks(data, path):
        require(block, "NETLIST_SYNTAX", path, "空网表块")
        location, first = block[0]
        if opener == "[":
            require(len(block) >= 4 and first == "DESIGNATOR" and block[2][1] == "FOOTPRINT",
                    "NETLIST_SYNTAX", location, "器件块缺少 DESIGNATOR 或 FOOTPRINT")
            designator, footprint = block[1][1], block[3][1]
            require(designator not in footprints, "DUPLICATE_COMPONENT", location, f"重复器件 {designator}")
            footprints[designator] = footprint
            continue
        require(first not in nets, "DUPLICATE_NET", location, f"重复网络 {first}")
        require(len(block) >= 2, "EMPTY_NET", location, f"网络 {first} 无成员")
        nets.add(first)
        for member_location, line in block[1:]:
            parsed = NET_MEMBER.fullmatch(line)
            require(parsed is not None, "NETLIST_SYNTAX", member_location, f"无法解析成员 {line!r}")
            key = parsed.groups()
            require(key not in members, "DUPLICATE_NET_PIN", member_location,
                    f"{'.'.join(key)} 已出现在网络 {members.get(key)}，又出现在 {first}")
            members[key] = first
    return footprints, members


def _component_records(value, output, field):
    source = f"{output}#{field}"
    require(isinstance(value, list), "EXPORT_SCHEMA", source, "需要器件数组")
    records = {}
    for i, component in enumerate(value):
        location = f"{source}[{i}].designator"
        name = component.get("designator") if isinstance(component, dict) else None
        require(isinstance(name, str) and name in COMPONENT_PINS,
                "COMPONENT_SET", location, f"非预期位号 {name!r}")
        require(name not in records, "DUPLICATE_COMPONENT", location, f"重复器件 {name}")
        records[name] = component
    require(records.keys() == COMPONENT_PINS.keys(), "COMPONENT_SET", source, "应有 J1、U1、C1")
    return records


def _terminal_records(components, collection, number_field, source):
    terminals = {}
    for name, component in components.items():
        location = f"{source}[{name}].{collection}"
        values = component.get(collection)
        require(isinstance(values, list), "EXPORT_SCHEMA", location, "需要引脚或焊盘数组")
        seen = set()
        for i, record in enumerate(values):
            field = f"{location}[{i}].{number_field}"
            number = record.get(number_field) if isinstance(record, dict) else None
            require(isinstance(number, str) and number in COMPONENT_PINS[name],
                    "PIN_SET", field, f"非预期脚号 {number!r}")
            require(number not in seen, "DUPLICATE_PIN", field, f"重复脚号 {name}.{number}")
            seen.add(number)
            terminals[name, number] = record
        require(seen == COMPONENT_PINS[name], "PIN_SET", location,
                f"缺脚 {sorted(COMPONENT_PINS[name] - seen)}")
    return terminals


def _verify_sch_netlist(data, output, pins, members):
    source = f"{output}#schNetlistJson"
    require(isinstance(data, str), "EXPORT_SCHEMA", source, "缺少原理图 JSON 网表")
    netlist = json_object(data, source)
    records = netlist.get("components")
    require(netlist.get("version") == "2.0.0" and isinstance(records, dict),
            "EXPORT_SCHEMA", source, "需要版本 2.0.0 的原理图网表器件")
    seen = set()
    for key, component in records.items():
        location = f"{source}.components.{key}"
        props = component.get("props") if isinstance(component, dict) else None
        name = props.get("Designator") if isinstance(props, dict) else None
        require(isinstance(name, str) and name in COMPONENT_PINS, "COMPONENT_SET", location, f"非预期位号 {name!r}")
        require(name not in seen, "DUPLICATE_COMPONENT", location, f"重复器件 {name}")
        seen.add(name)
        rows = component.get("pinInfoMap")
        require(isinstance(rows, dict) and rows.keys() == COMPONENT_PINS[name],
                "PIN_SET", f"{location}.pinInfoMap", f"{name} 的脚号集合不符")
        for number, pin in rows.items():
            actual = pins[name, number]
            net = members[name, number]
            require(isinstance(pin, dict) and pin.get("number") == number
                    and pin.get("name") == actual.get("pinName") and pin.get("net") == net,
                    "NET_MISMATCH", f"{location}.pinInfoMap.{number}",
                    f"{name}.{number} 应为 {actual.get('pinName')}，网络 {net}")
    require(seen == COMPONENT_PINS.keys(), "COMPONENT_SET", source, "应有 J1、U1、C1")


def read_board(snapshot, board):
    digests = _verify_sums(snapshot, board)
    output, net_path, _ = export_paths(board)
    data = snapshot.json(output)
    require(data.get("schema") == "board-export/1", "EXPORT_SCHEMA", f"{output}#schema", "不支持的导出格式")
    require(data.get("errors") == [], "EXPORT_ERRORS", f"{output}#errors", "需要完整且无错的导出")
    _verify_identity(snapshot, board, data)
    net_data = snapshot.files[net_path]
    meta = data.get("protel2")
    require(isinstance(meta, dict) and meta.get("saved") is True and type(meta.get("size")) is int
            and meta["size"] == len(net_data) and meta.get("name") == f"{board}_netlist.net",
            "EXPORT_NETLIST", f"{output}#protel2", f"保存状态、名称或字节数与 {net_path} 不一致")
    sch = _component_records(data.get("schComponents"), output, "schComponents")
    pcb = _component_records(data.get("pcbComponents"), output, "pcbComponents")
    pins = _terminal_records(sch, "pins", "pinNumber", f"{output}#schComponents")
    pads = _terminal_records(pcb, "pads", "padNumber", f"{output}#pcbComponents")
    footprints, members = _parse_protel2(net_data, net_path)
    require(footprints.keys() == COMPONENT_PINS.keys(), "COMPONENT_SET", net_path, "器件需为 J1、U1、C1")
    for name, footprint in footprints.items():
        for components, field in ((sch, "schComponents"), (pcb, "pcbComponents")):
            package = components[name].get("footprint")
            require(isinstance(package, dict) and package.get("name") == footprint,
                    "FOOTPRINT_MISMATCH", f"{output}#{field}[{name}].footprint",
                    f"应与 {net_path} 的 {footprint} 一致")
    require(members.keys() == pins.keys(), "NET_MEMBERSHIP", net_path,
            f"网表缺脚 {sorted(pins.keys() - members.keys())}，额外脚 {sorted(members.keys() - pins.keys())}")
    for (name, number), pin in pins.items():
        require(pin.get("noConnected") is False and isinstance(pin.get("pinName"), str) and pin["pinName"],
                "PIN_UNCONNECTED", f"{output}#schComponents[{name}].pins[{number}]", "需要已连接的命名引脚")
        net = members[name, number]
        require(pads[name, number].get("net") == net, "NET_MISMATCH",
                f"{output}#pcbComponents[{name}].pads[{number}].net", f"应与 {net_path} 的 {net} 一致")
    _verify_sch_netlist(data.get("schNetlistJson"), output, pins, members)
    return BoardTopology(members, pins, pcb, pads, digests)
