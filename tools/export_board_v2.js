// 嘉立创 EDA 专业版 V2 通用工程导出脚本（schema: board-export/2）。
// 相比 V1（tools/export_board.js，冻结保留）：
//   1. 支持多页原理图（遍历全部 schematicPages 并按位号合并多子部件引脚）；
//   2. 支持多 PCB 工程（遍历全部 PCB 或按 pcbUuid/pcbName 筛选）；
//   3. 导出完整 BOM 属性（value/mpn/lcsc/manufacturer/addIntoBom/convertToPcb/dnp）；
//   4. Protel2 网表直接落盘并返回 sha256 + size，避免 JSON 整数数组 4-5x 体积膨胀。
// 入参（__CLI__.args）：
//   protel2Path   Protel2 网表落盘绝对路径（正斜杠）
//   netlistName   网表文件名（不含扩展名）
//   runId         正式运行 ID（可选，启用会话取证）
//   pcbUuid       指定导出的单个 PCB UUID（可选）
//   pcbName       指定导出的单个 PCB 名称（可选）
const A = (typeof __CLI__ !== 'undefined' && __CLI__.args) || {};
const out = { schema: 'board-export/2', errors: [] };
const note = (k, e) => out.errors.push({ step: k, message: String((e && e.message) || e) });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const poll = async (fn, pred, tries, gap) => {
  for (let i = 0; i < tries; i++) {
    let v = null;
    try { v = await fn(); } catch (e) { /* 未就绪时重试 */ }
    if (pred(v)) return v;
    await sleep(gap);
  }
  return null;
};

const sha256Hex = async (bytes) => {
  if (typeof crypto !== 'undefined' && crypto.subtle && typeof crypto.subtle.digest === 'function') {
    const digest = await crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
  }
  // Minimal pure-JS SHA-256 fallback when WebCrypto Subtle is unavailable.
  const K = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ];
  const rotr = (n, x) => (x >>> n) | (x << (32 - n));
  const msg = new Uint8Array(bytes);
  const bitLen = msg.length * 8;
  const paddedLen = Math.ceil((msg.length + 9) / 64) * 64;
  const padded = new Uint8Array(paddedLen);
  padded.set(msg);
  padded[msg.length] = 0x80;
  const dv = new DataView(padded.buffer);
  dv.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false);
  dv.setUint32(paddedLen - 4, bitLen >>> 0, false);
  let H = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
  const W = new Uint32Array(64);
  for (let offset = 0; offset < paddedLen; offset += 64) {
    for (let i = 0; i < 16; i++) W[i] = dv.getUint32(offset + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = rotr(7, W[i - 15]) ^ rotr(18, W[i - 15]) ^ (W[i - 15] >>> 3);
      const s1 = rotr(17, W[i - 2]) ^ rotr(19, W[i - 2]) ^ (W[i - 2] >>> 10);
      W[i] = (W[i - 16] + s0 + W[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, h] = H;
    for (let i = 0; i < 64; i++) {
      const S1 = rotr(6, e) ^ rotr(11, e) ^ rotr(25, e);
      const ch = (e & f) ^ (~e & g);
      const t1 = (h + S1 + ch + K[i] + W[i]) >>> 0;
      const S0 = rotr(2, a) ^ rotr(13, a) ^ rotr(22, a);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    H = [(H[0] + a) >>> 0, (H[1] + b) >>> 0, (H[2] + c) >>> 0, (H[3] + d) >>> 0,
         (H[4] + e) >>> 0, (H[5] + f) >>> 0, (H[6] + g) >>> 0, (H[7] + h) >>> 0];
  }
  return H.map((v) => v.toString(16).padStart(8, '0')).join('');
};

const safeCall = (fn, fallback = null) => {
  try { return typeof fn === 'function' ? fn() : fallback; } catch (_) { return fallback; }
};

const readBomAttrs = (comp) => {
  const other = safeCall(() => comp.getState_OtherProperty(), {}) || {};
  const addIntoBomRaw = safeCall(() => comp.getState_AddIntoBom(), true);
  const convertToPcbRaw = safeCall(() => comp.getState_AddIntoPcb(), true);
  const addIntoBom = addIntoBomRaw !== false && String(addIntoBomRaw).toLowerCase() !== 'no';
  const convertToPcb = convertToPcbRaw !== false && String(convertToPcbRaw).toLowerCase() !== 'no';
  const mpn = safeCall(() => comp.getState_ManufacturerId(), null)
    || other['Manufacturer Part'] || other['MPN'] || '';
  const lcsc = safeCall(() => comp.getState_SupplierId(), null)
    || other['Supplier Part'] || other['LCSC'] || '';
  const manufacturer = safeCall(() => comp.getState_Manufacturer(), null)
    || other['Manufacturer'] || '';
  const value = safeCall(() => comp.getState_Value(), null) || other['Value'] || '';
  const dnpProp = String(other['DNP'] || other['Do Not Populate'] || '').toLowerCase();
  const dnp = !addIntoBom || dnpProp === 'true' || dnpProp === 'yes' || dnpProp === '1';
  return {
    value: String(value || ''),
    mpn: String(mpn || ''),
    lcsc: String(lcsc || ''),
    manufacturer: String(manufacturer || ''),
    addIntoBom,
    convertToPcb,
    dnp,
    customProps: other,
  };
};

await eda.dmt_Project.waitForReady(undefined, 120000);
const info = await eda.dmt_Project.getCurrentProjectInfo();
out.project = info ? { name: info.friendlyName, uuid: info.uuid } : null;

let pages = await poll(() => eda.dmt_Schematic.getAllSchematicPagesInfo(), (v) => v && v.length, 60, 500);
if (!pages) {
  const blocks = (info && info.data) || [];
  pages = blocks.flatMap((b) => {
    const sch = b.schematic;
    if (!sch || !sch.page) return [];
    return Array.isArray(sch.page) ? sch.page : [sch.page];
  });
}
out.schematicPages = (pages || []).map((p) => ({
  uuid: p.uuid,
  name: p.name,
  parentSchematicUuid: p.parentSchematicUuid,
}));
if (!pages || !pages.length) throw new Error('工程里没有原理图图页');

const allPcbs = await (async () => {
  const found = await poll(() => eda.dmt_Pcb.getAllPcbsInfo(), (v) => v && v.length, 40, 500);
  if (found) return found;
  const blocks = (info && info.data) || [];
  return blocks.filter((b) => b.pcb).map((b) => b.pcb);
})();
out.pcbs = (allPcbs || []).map((p) => ({ uuid: p.uuid, name: p.name }));
const targetPcbs = (allPcbs || []).filter((p) => {
  if (A.pcbUuid && p.uuid !== A.pcbUuid) return false;
  if (A.pcbName && p.name !== A.pcbName) return false;
  return true;
});
if ((A.pcbUuid || A.pcbName) && !targetPcbs.length) {
  throw new Error(`未找到匹配筛选条件的 PCB: pcbUuid=${A.pcbUuid || ''} pcbName=${A.pcbName || ''}`);
}

let boardsInfo = [];
try {
  boardsInfo = (await eda.dmt_Board.getAllBoardsInfo()) || [];
} catch (e) { note('boardsInfo', e); }

const pcbToSchUuid = new Map();
for (const board of boardsInfo) {
  if (board && board.pcb && board.pcb.uuid) {
    pcbToSchUuid.set(board.pcb.uuid, (board.schematic && board.schematic.uuid) || null);
  }
}

out.capture = {
  runId: A.runId || null,
  client: await eda.sys_Environment.isClient(),
  editorVersion: await eda.sys_Environment.getEditorCurrentVersion(),
  schematicTabs: [],
  pcbTabs: [],
  boards: boardsInfo.map((board) => ({
    uuid: board.uuid,
    projectUuid: board.parentProjectUuid,
    schematicUuid: board.schematic?.uuid,
    pcbUuid: board.pcb?.uuid,
  })),
};

let targetPages = pages;
if ((A.pcbUuid || A.pcbName) && pcbToSchUuid.size > 0) {
  const allowedSch = new Set(targetPcbs.map((p) => pcbToSchUuid.get(p.uuid)).filter(Boolean));
  targetPages = pages.filter((p) => allowedSch.has(p.parentSchematicUuid));
}

const pageGroups = [];
const groupIndex = new Map();
for (const page of targetPages) {
  const schKey = page.parentSchematicUuid || '__default__';
  if (!groupIndex.has(schKey)) {
    groupIndex.set(schKey, pageGroups.length);
    pageGroups.push({ schematicUuid: page.parentSchematicUuid || null, pages: [] });
  }
  pageGroups[groupIndex.get(schKey)].pages.push(page);
}

out.schComponents = [];
const schNetlistBySch = {};
let lastSchUuid = null;

for (const group of pageGroups) {
  for (const page of group.pages) {
    const schTab = await eda.dmt_EditorControl.openDocument(page.uuid);
    const schReady = await eda.dmt_EditorControl.waitForDocumentReady(schTab, 60000);
    if (A.runId && schReady !== true) throw new Error(`原理图图页 ${page.name} 未就绪`);
    out.capture.schematicTabs.push({ pageUuid: page.uuid, pageName: page.name, schematicUuid: group.schematicUuid, tab: schTab });
    const schComps = (await eda.sch_PrimitiveComponent.getAll()) || [];
    for (const c of schComps) {
      if (c.getState_ComponentType() !== 'part') continue;
      const id = c.getState_PrimitiveId();
      let pins = [];
      try { pins = (await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id)) || []; } catch (e) { note('schPins:' + id, e); }
      const bom = readBomAttrs(c);
      out.schComponents.push({
        schematicUuid: group.schematicUuid,
        sheetUuid: page.uuid,
        sheetName: page.name,
        primitiveId: id,
        designator: c.getState_Designator(),
        name: c.getState_Name(),
        footprint: c.getState_Footprint(),
        x: c.getState_X(),
        y: c.getState_Y(),
        rotation: c.getState_Rotation(),
        ...bom,
        pins: pins.map((p) => ({
          pinNumber: String(p.pinNumber),
          pinName: String(p.pinName || ''),
          x: p.x,
          y: p.y,
          noConnected: !!p.noConnected,
          pinType: String(p.pinType || ''),
        })),
      });
    }
  }
  const schConsistent = await eda.sch_Document.waitForAllDocsConsistent();
  if (A.runId && schConsistent?.ok !== true) throw new Error('原理图一致性同步失败');
  try {
    const netJson = await eda.sch_Netlist.getNetlist();
    if (group.schematicUuid) schNetlistBySch[group.schematicUuid] = netJson;
    out.schNetlistJson = netJson;
    out.schNetlistSchematicUuid = group.schematicUuid;
    lastSchUuid = group.schematicUuid;
  } catch (e) { note('schNetlist', e); }
}

if (pageGroups.length > 0) {
  try {
    const f = await eda.sch_ManufactureData.getNetlistFile(A.netlistName || 'netlist', 'Protel2');
    if (f) {
      const buf = new Uint8Array(await f.arrayBuffer());
      const digest = await sha256Hex(buf);
      out.protel2 = { name: f.name, size: buf.byteLength, sha256: digest, saved: false, schematicUuid: lastSchUuid };
      if (A.protel2Path) {
        out.protel2.saved = await eda.sys_FileSystem.saveFileToFileSystem(
          A.protel2Path, f, A.protel2Path.split('/').pop()
        );
      }
    } else {
      out.protel2 = null;
    }
  } catch (e) { note('protel2', e); }
} else {
  out.protel2 = null;
}

out.pcbBoards = [];
for (const pcb of targetPcbs) {
  const pcbTab = await eda.dmt_EditorControl.openDocument(pcb.uuid);
  const pcbReady = await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 60000);
  if (A.runId && pcbReady !== true) throw new Error(`PCB ${pcb.name} 未就绪`);
  out.capture.pcbTabs.push({ pcbUuid: pcb.uuid, pcbName: pcb.name, tab: pcbTab });
  const pcbComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
  const components = [];
  for (const p of pcbComps) {
    const id = p.getState_PrimitiveId();
    let pads = [];
    try { pads = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id)) || []; } catch (e) { note('pcbPads:' + id, e); }
    components.push({
      primitiveId: id,
      designator: p.getState_Designator(),
      name: p.getState_Name(),
      footprint: p.getState_Footprint(),
      layer: p.getState_Layer(),
      x: p.getState_X(),
      y: p.getState_Y(),
      rotation: p.getState_Rotation(),
      pads: pads.map((d) => ({
        padNumber: String(d.padNumber),
        net: String(d.net || ''),
        x: d.x,
        y: d.y,
        layer: d.layer,
        pad: d.pad,
        hole: d.hole,
        metallization: d.metallization,
      })),
    });
  }
  const schUuid = pcbToSchUuid.get(pcb.uuid) || null;
  out.pcbBoards.push({
    uuid: pcb.uuid,
    name: pcb.name,
    schematicUuid: schUuid,
    schNetlistJson: schUuid ? (schNetlistBySch[schUuid] || null) : null,
    components,
  });
}

out.finishedAt = new Date().toISOString();
return out;
