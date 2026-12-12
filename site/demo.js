"use strict";

const find = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const menu = find("#menu");
const nav = find("#nav");

function toggleMenu(open) {
  menu.setAttribute("aria-expanded", String(open));
  nav.classList.toggle("open", open);
}

menu.addEventListener("click", () => toggleMenu(!nav.classList.contains("open")));
document.addEventListener("click", event => {
  if (!menu.contains(event.target)) toggleMenu(false);
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && nav.classList.contains("open")) {
    toggleMenu(false);
    menu.focus();
  }
});
document.addEventListener("focusin", event => {
  if (!event.target.closest("header")) toggleMenu(false);
});

const links = all("#nav a");
function markLocation() {
  const edge = find("header").offsetHeight + window.innerHeight * 0.27;
  const bottom = window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2;
  const active = bottom ? links.at(-1) : links.findLast(link => find(link.hash).getBoundingClientRect().top < edge);
  for (const link of links) {
    if (link === active) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  }
}

window.addEventListener("scroll", markLocation, {passive: true});
window.addEventListener("resize", markLocation);
markLocation();

const copy = find("#copy-command");
let resetCopy;
copy.addEventListener("click", async () => {
  const code = find("#commands");
  const label = find("#copy-command span");
  try {
    await navigator.clipboard.writeText(code.textContent);
    label.textContent = "已复制";
  } catch {
    const range = document.createRange();
    range.selectNodeContents(code);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    label.textContent = "请手动复制选中内容";
  }
  clearTimeout(resetCopy);
  resetCopy = setTimeout(() => { label.textContent = "复制命令"; }, 3000);
});

// Present the three reviewed fixture results. No browser-side electrical decisions.
const textByVerdict = {
  PASS: {
    board: "B0",
    title: "旧线束可以直接沿用",
    reason: "主板的发送端 TX 正好接到 B0 的接收端 RX，另一根信号线也能正确配对。电源和地保持原位。",
    limits: "两端均不可动"
  },
  REPIN: {
    board: "B1",
    title: "对调子板端的 2、3 号针",
    reason: "B1 互换了收发引脚，原线序会让两个 TX 直接相连。锁定电源和地，只需在子板端交换两根信号线。",
    limits: "仅子板端 2、3 号针"
  },
  UNSAT: {
    board: "B0 / B1",
    title: "一根固定线束无法共用",
    reason: "两版子板的 2、3 号针功能相反。直连只适配 B0，交叉只适配 B1。两端都禁止改针时，没有共用方案。",
    limits: "两端均不可动"
  }
};
const palette = ["#e8482c", "#1874d6", "#049365", "#333b40"];
const straight = [1, 2, 3, 4];
const wiring = find("#wiring");
const hint = find("#wire-hint");
const tabs = all("[data-case]");
const modes = all("[data-mode]");
const repo = "https://github.com/pluto566/board-harness-compat-workflow/blob/main/";
const baseHint = "选择一根线，查看两端针号与信号";
let pinned = null;
let data;
let selected = 1;
let mode = "after";

function node(name, attributes, label = "") {
  const element = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  element.textContent = label;
  return element;
}

function connector(svg, x, label) {
  svg.append(
    node("text", {x, y: 26, class: "endpoint"}, label),
    node("rect", {x: x - 58, y: 44, width: 116, height: 212, rx: 12, class: "shell"})
  );
  for (const y of [98, 150, 202]) {
    svg.append(node("path", {d: `M${x - 48} ${y}h96`, stroke: "#e2e6e1"}));
  }
}

function terminal(group, x, y, number, signal, side) {
  group.append(
    node("text", {x: x + 53 * side, y: y + 6}, signal),
    node("rect", {x: x - 16, y: y - 16, width: 32, height: 32, rx: 7, class: "port"}),
    node("text", {x, y: y + 6, class: "pin"}, number)
  );
}

function drawWire(svg, wire) {
  const {index, to, label, right, conflict, width} = wire;
  const y = 72 + index * 52;
  const end = 72 + (to - 1) * 52;
  const group = node("g", {class: "wire", role: "button", tabindex: "0", "aria-label": label, "aria-pressed": "false"});
  group.style.setProperty("--color", palette[index]);
  const mid = width / 2;
  const d = `M110 ${y}H${mid - 85} C${mid - 14} ${y} ${mid + 14} ${end} ${mid + 85} ${end}H${width - 110}`;
  const path = node("g", {class: "path"});
  for (const name of ["track", "copper", "target"]) path.append(node("path", {d, class: name}));
  group.append(path);
  terminal(group, 110, y, index + 1, data.pins.mainA[index], -1);
  terminal(group, width - 110, end, to, right, 1);
  if (conflict) {
    group.append(
      node("circle", {cx: mid, cy: y, r: 13, class: "issue", stroke: "white", "stroke-width": 2}),
      node("text", {x: mid, y: y + 6, class: "issue-text"}, "×")
    );
  }
  svg.append(group);
}

function traceWire(current) {
  for (const line of all(".wire")) {
    line.classList.toggle("dim", Boolean(current && current !== line));
    line.classList.toggle("active", current === line);
    line.setAttribute("aria-pressed", String(pinned === line));
  }
  hint.textContent = current ? current.getAttribute("aria-label") : baseHint;
}

function bindLine(line) {
  line.addEventListener("click", () => {
    pinned = pinned === line ? null : line;
    traceWire(pinned);
  });
  line.addEventListener("pointerenter", event => {
    if (event.pointerType === "mouse") traceWire(line);
  });
  line.addEventListener("pointerleave", () => traceWire(pinned));
  line.addEventListener("focus", () => traceWire(line));
  line.addEventListener("blur", () => traceWire(pinned));
  line.addEventListener("keydown", event => {
    if ([" ", "Enter"].includes(event.key)) {
      event.preventDefault();
      line.dispatchEvent(new Event("click"));
    } else if (event.key === "Escape") {
      pinned = null;
      traceWire(null);
    }
  });
}

function drawDiagram({mapping, verdict}, board) {
  const both = verdict === "UNSAT";
  const showOriginal = both || mode === "before";
  const wiringMap = showOriginal ? straight : mapping;
  const width = matchMedia("(max-width: 720px)").matches ? 452 : 620;
  const title = `主板 A 到子板 ${board}，${showOriginal ? "原线序" : "复核线序"}`;
  const svg = node("svg", {viewBox: `0 0 ${width} 272`, "text-anchor": "middle", role: "group", "aria-label": title});
  connector(svg, 78, "主板 A");
  connector(svg, width - 78, both ? "B0 / B1" : `子板 ${board}`);
  wiringMap.forEach((to, index) => {
    const {mainA, subB0, subB1} = data.pins;
    const conflict = showOriginal && index > 0 && index < 3;
    const right = both && conflict ? `${subB0[to - 1]}/${subB1[to - 1]}` : data.pins[both ? "subB0" : "sub" + board][to - 1];
    const issue = conflict ? (both ? " · 两版冲突" : " · 信号冲突") : "";
    const label = `A 端 ${index + 1} (${mainA[index]}) ↔ B 端 ${to} (${right})${issue}`;
    drawWire(svg, {index, to, label, right, conflict, width});
  });
  pinned = null;
  wiring.replaceChildren(svg);
  all(".wire").forEach(bindLine);
  traceWire(null);
}

function render() {
  const item = data.cases[selected];
  const result = textByVerdict[item.verdict];
  tabs.forEach((button, i) => button.setAttribute("aria-pressed", String(i === selected)));
  modes.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.mode === mode)));
  find("#mode").hidden = item.verdict !== "REPIN";
  find("#status").textContent = item.verdict;
  find("#status").dataset.status = item.verdict;
  find("#outcome").textContent = result.title;
  find("#explanation").textContent = result.reason;
  find("#moves").textContent = item.moved === null ? "无可行方案" : `${item.moved} 个`;
  find("#limits").textContent = result.limits;
  find("#case-link").href = `${repo}cases/${item.id}.json`;
  drawDiagram(item, result.board);
}

async function init() {
  try {
    const request = await fetch("cases.json");
    if (!request.ok) throw new Error(`HTTP ${request.status}`);
    data = await request.json();
    render();
    tabs.forEach((button, index) => button.addEventListener("click", () => {
      selected = index;
      mode = "after";
      render();
    }));
    modes.forEach(button => button.addEventListener("click", () => {
      mode = button.dataset.mode;
      render();
    }));
    matchMedia("(max-width: 720px)").addEventListener("change", render);
  } catch (error) {
    wiring.textContent = location.protocol === "file:"
      ? "请通过 GitHub Pages 或本地 HTTP 服务打开演示。"
      : "案例载入失败，请刷新重试，或查看原始工单。";
    [...tabs, ...modes].forEach(button => { button.disabled = true; });
    console.error("无法加载接线示例", error);
  }
}

init();
