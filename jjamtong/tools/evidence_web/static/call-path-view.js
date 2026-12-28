"use strict";
const byId = id => document.getElementById(id);
const statusLine = byId("status");
const results = byId("results");
const query = byId("query");
const labels = {READY:"선택 가능", FOUND:"경로 있음", NO_PATH:"경로 없음", UNKNOWN:"미확인",
  PARTIAL:"부분 분석", MISMATCH:"불일치", UNSUPPORTED:"미지원"};
const names = {javaparser:"JavaParser · 선언 경로", wala:"WALA · 가능 경로"};
const title = m => m.name + m.descriptor + " · " + m.class + " · " + m.module;
function node(tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}
function picker(side, root, label) {
  const box = byId(root);
  const row = node("div", "");
  row.className = "row";
  const filter = node("input", "");
  filter.type = "search";
  filter.id = side + "-filter";
  filter.autocomplete = "off";
  filter.placeholder = "이름, 클래스, 모듈 또는 서술자";
  filter.setAttribute("aria-label", label + " 검색");
  const search = node("button", "검색");
  row.append(filter, search);
  const select = node("select", "");
  select.id = side;
  select.setAttribute("aria-label", label);
  const nav = node("div", "");
  nav.className = "row";
  const prev = node("button", "이전");
  const next = node("button", "다음");
  const page = node("span", "");
  nav.append(prev, page, next);
  const exact = node("code", "");
  box.append(row, select, nav, exact);
  let offset = 0, term = "", methods = [];
  const selected = () => methods[select.selectedIndex];
  function change() {
    exact.textContent = selected() ? title(selected()) : "일치하는 메서드 없음";
    results.replaceChildren();
    statusLine.textContent = "";
    query.disabled = !pickers.every(p => p.selected());
  }
  function show(data, value, start) {
    methods = data.methods.map((m,i) => ({...m, index:data.indices[i], publication:data.analysisSha256}));
    term = value;
    offset = start;
    select.replaceChildren(...methods.map(m => node("option", title(m))));
    prev.disabled = !offset;
    next.disabled = !data.more;
    page.textContent = methods.length ? (offset + 1) + "–" + (offset + methods.length) : "0건";
    change();
  }
  function clear() {
    methods = [];
    filter.value = term = page.textContent = exact.textContent = "";
    select.replaceChildren();
    offset = 0;
    next.disabled = prev.disabled = true;
  }
  function load(value, start) {
    run(async () => {
      const data = await get("methods", {search:value, offset:start});
      show(data, value, start);
      describe(data);
      return select;
    });
  }
  search.onclick = () => {
    if (Array.from(filter.value).length > 256) {
      statusLine.textContent = "검색어를 256자 이내로 줄여 주세요. 기존 선택은 유지됩니다.";
      filter.focus();
      return;
    }
    load(filter.value, 0);
  };
  filter.onkeydown = event => { if (event.key === "Enter") search.click(); };
  prev.onclick = () => load(term, Math.max(0, offset - 60));
  next.onclick = () => load(term, offset + methods.length);
  select.onchange = change;
  clear();
  return {selected, show, clear};
}
const pickers = [picker("from","start","출발 메서드"), picker("to","end","도착 메서드")];
function reset() {
  pickers.forEach(p => p.clear());
  results.replaceChildren();
  query.disabled = true;
  byId("publication").textContent = "";
}
function describe(data) {
  byId("publication").textContent = "분석본 SHA-256 · " + (data.analysisSha256 || data.provenance?.analysisSha256 || "미확인");
  const gaps = Object.entries(data.reasons || {}).map(([k,v]) => names[k] + " · " + v.join(", "));
  statusLine.textContent = [labels[data.status], data.reason, ...gaps].filter(Boolean).join(" · ");
}
async function get(route, params) {
  const response = await fetch("/api/" + route + "?" + new URLSearchParams(params),
    {cache:"no-store", mode:"same-origin", redirect:"error"});
  if (!response.ok) {
    await response.text();
    throw {denied:[401,403].includes(response.status)};
  }
  const data = await response.json();
  if (!data.methods && !data.analyzers) throw {outcome:data};
  return data;
}
let active = false;
async function run(action) {
  if (active) return;
  active = true;
  results.replaceChildren();
  statusLine.textContent = "조회 중…";
  document.querySelector(".pair").inert = true;
  query.disabled = true;
  try {
    const target = await action();
    document.querySelector(".pair").inert = false;
    if (target) target.focus();
  } catch (error) {
    reset();
    if (error.outcome) describe(error.outcome);
    else statusLine.textContent = error.denied ? "조회 권한이 없습니다. 계정과 승인을 확인하세요." : "조회 실패 · 화면을 다시 열어 주세요.";
    statusLine.focus();
  } finally {
    document.querySelector(".pair").inert = false;
    query.disabled = !pickers.every(p => p.selected());
    active = false;
  }
}
function render(name, graph) {
  const panel = node("section", "");
  panel.append(node("h2", names[name]), node("p", graph.source.version + " · " + labels[graph.status]));
  if (graph.reasons.length) panel.append(node("p", graph.reasons.join(", ")));
  for (const [index,path] of (graph.paths || []).entries()) {
    const detail = node("details", "");
    detail.append(node("summary", "경로 " + (index + 1) + " · " + path.edges.length + "단계"));
    const chain = node("ol", "");
    path.methods.forEach((method,i) => {
      const item = node("li", "");
      item.append(node("code", title(method)));
      const edge = path.edges[i];
      if (edge) {
        const proof = node("details", "");
        proof.append(node("summary", edge.commonEvidence ? "↓ 공통 근거" : "↓ 호출 근거"),
          node("span", (edge.commonEvidence ? "JavaParser + WALA" : names[name]) + " · " + edge.kind));
        item.append(proof);
      }
      chain.append(item);
    });
    detail.append(chain);
    panel.append(detail);
  }
  results.append(panel);
}
query.onclick = () => run(async () => {
  const [from, to] = pickers.map(p => p.selected());
  if (from.publication !== to.publication) throw {outcome:{status:"MISMATCH"}};
  const params = {from:from.index, to:to.index, publication:from.publication};
  const data = await get("paths", params);
  describe(data);
  for (const name of Object.keys(names)) render(name, data.analyzers[name]);
  statusLine.focus();
});
run(async () => {
  const data = await get("methods", {});
  pickers.forEach(p => p.show(data, "", 0));
  describe(data);
});

window.addEventListener("pagehide", reset);
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
