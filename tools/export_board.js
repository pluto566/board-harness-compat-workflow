// 在编辑器内导出单块板卡的证据数据：原理图器件与引脚、工程网表、Protel2 网表文件、PCB 器件与焊盘。
// 入参（__CLI__.args）：
//   protel2Path   Protel2 网表落盘绝对路径（正斜杠）
//   netlistName   网表文件名（不含扩展名）
//   runId         正式运行 ID。启用会话取证并返回客户端生成的网表字节。
// 说明：只读接口；写文件的唯一动作是把官方导出的 Protel2 网表保存到调用方指定路径。
const A = (typeof __CLI__ !== 'undefined' && __CLI__.args) || {};
const out = { schema: 'board-export/1', errors: [] };
const note = (k, e) => out.errors.push({ step: k, message: String((e && e.message) || e) });
let netlistBytes;

const currentProject = async () => {
  const project = await eda.dmt_Project.getCurrentProjectInfo();
  if (!project?.uuid || !project.friendlyName) throw new Error('当前文档未报告项目身份');
  return { name: project.friendlyName, uuid: project.uuid };
};

await eda.dmt_Project.waitForReady(undefined, 120000);
const info = await eda.dmt_Project.getCurrentProjectInfo();
out.project = info ? { name: info.friendlyName, uuid: info.uuid, data: info.data } : null;

// 工程树是异步构建的：刚 open 完 waitForReady 可能已返回，但图页列表仍是空的。
// 这里轮询到非空为止；仍为空则退回工程属性 data 里登记的信息。
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const poll = async (fn, pred, tries, gap) => {
  for (let i = 0; i < tries; i++) {
    let v = null;
    try { v = await fn(); } catch (e) { /* 未就绪时可能抛错，继续等 */ }
    if (pred(v)) return v;
    await sleep(gap);
  }
  return null;
};

let pages = await poll(() => eda.dmt_Schematic.getAllSchematicPagesInfo(), (v) => v && v.length, 60, 500);
if (A.runId && pages?.length !== 1) throw new Error('正式导出需要唯一的原理图图页');
if (!pages) {
  const blocks = (info && info.data) || [];
  pages = blocks.flatMap((b) => {
    const sch = b.schematic;
    if (!sch || !sch.page) return [];
    return Array.isArray(sch.page) ? sch.page : [sch.page];
  });
  out.pagesFromProjectInfo = true;
}
out.schematicPages = (pages || []).map((p) => ({ uuid: p.uuid, name: p.name, parentSchematicUuid: p.parentSchematicUuid }));
if (!pages || !pages.length) throw new Error('工程里没有原理图图页');

const schTab = await eda.dmt_EditorControl.openDocument(pages[0].uuid);
const schReady = await eda.dmt_EditorControl.waitForDocumentReady(schTab, 60000);
const schConsistent = await eda.sch_Document.waitForAllDocsConsistent();
if (A.runId) {
  if (schReady !== true || schConsistent?.ok !== true) throw new Error('原理图未就绪或未同步');
  out.project = await currentProject();
  out.capture = {
    runId: A.runId, client: await eda.sys_Environment.isClient(),
    editorVersion: await eda.sys_Environment.getEditorCurrentVersion(),
    schematicTab: schTab,
  };
}

const schComps = (await eda.sch_PrimitiveComponent.getAll()) || [];
out.schComponents = [];
for (const c of schComps) {
  if (c.getState_ComponentType() !== 'part') continue;
  const id = c.getState_PrimitiveId();
  let pins = [];
  try { pins = (await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id)) || []; } catch (e) { note('schPins:' + id, e); }
  out.schComponents.push({
    primitiveId: id,
    designator: c.getState_Designator(),
    name: c.getState_Name(),
    footprint: c.getState_Footprint(),
    x: c.getState_X(),
    y: c.getState_Y(),
    rotation: c.getState_Rotation(),
    pins: pins.map((p) => ({
      pinNumber: p.pinNumber,
      pinName: p.pinName,
      x: p.x,
      y: p.y,
      noConnected: !!p.noConnected,
      pinType: p.pinType,
    })),
  });
}

try { out.schNetlistJson = await eda.sch_Netlist.getNetlist(); } catch (e) { note('schNetlist', e); }

try {
  const f = await eda.sch_ManufactureData.getNetlistFile(A.netlistName || 'netlist', 'Protel2');
  out.protel2 = f ? { name: f.name, size: f.size } : null;
  if (f && A.protel2Path) {
    if (A.runId) netlistBytes = Array.from(new Uint8Array(await f.arrayBuffer()));
    out.protel2.saved = await eda.sys_FileSystem.saveFileToFileSystem(A.protel2Path, f, A.protel2Path.split('/').pop());
  }
} catch (e) { note('protel2', e); }

const pcbs = await (async () => {
  const found = await poll(() => eda.dmt_Pcb.getAllPcbsInfo(), (v) => v && v.length, 40, 500);
  if (A.runId && found?.length !== 1) throw new Error('正式导出需要唯一的 PCB');
  if (found) return found;
  const blocks = (info && info.data) || [];
  return blocks.filter((b) => b.pcb).map((b) => b.pcb);
})();
out.pcbs = (pcbs || []).map((p) => ({ uuid: p.uuid, name: p.name }));
if (pcbs && pcbs.length) {
  const pcbTab = await eda.dmt_EditorControl.openDocument(pcbs[0].uuid);
  const pcbReady = await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 60000);
  if (A.runId) {
    if (pcbReady !== true) throw new Error('PCB 未就绪');
    out.capture.pcbTab = pcbTab;
    out.capture.pcbProject = await currentProject();
    out.capture.boards = (await eda.dmt_Board.getAllBoardsInfo() || []).map((board) => ({
      uuid: board.uuid,
      projectUuid: board.parentProjectUuid,
      schematicUuid: board.schematic?.uuid,
      pcbUuid: board.pcb?.uuid,
    }));
  }
  const pcbComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
  out.pcbComponents = [];
  for (const p of pcbComps) {
    const id = p.getState_PrimitiveId();
    let pads = [];
    try { pads = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id)) || []; } catch (e) { note('pcbPads:' + id, e); }
    out.pcbComponents.push({
      primitiveId: id,
      designator: p.getState_Designator(),
      name: p.getState_Name(),
      footprint: p.getState_Footprint(),
      layer: p.getState_Layer(),
      x: p.getState_X(),
      y: p.getState_Y(),
      rotation: p.getState_Rotation(),
      pads: pads.map((d) => ({
        padNumber: d.padNumber,
        net: d.net,
        x: d.x,
        y: d.y,
        layer: d.layer,
        pad: d.pad,
        hole: d.hole,
        metallization: d.metallization,
      })),
    });
  }
}

out.finishedAt = new Date().toISOString();
return A.runId ? { export: out, netlistBytes } : out;
