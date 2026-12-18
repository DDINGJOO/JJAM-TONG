"use strict";
const byId = id => document.getElementById(id);
const profile = "jjamtong.history-public-record.v1";
const opaque = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
const digest = /^[a-f0-9]{64}$/;
const steps = ["서비스", "변경", "빌드", "분석본", "API · 메서드"];
const ids = ["serviceId", "changeId", "buildId", "analysisRunId", "entryId"];
const states = {
  AUTHORIZATION_RESTRICTED:"조회 권한이 제한됐습니다.", MISSING:"선택한 근거를 찾지 못했습니다.",
  NOT_COLLECTED:"수집하지 않은 근거입니다.", PARTIAL:"일부만 수집했습니다.",
  UNRESOLVED:"정확한 연결을 확인할 수 없습니다.", STALE:"최신성을 확인할 수 없습니다.",
  HIDDEN_BY_VIEW:"표시 설정으로 숨겼습니다.", TRUNCATED:"표시 상한에 도달했습니다.",
  CURSOR_EXPIRED:"페이지가 만료됐습니다. 위에서 범위를 다시 선택하세요.",
  CURSOR_SCOPE_MISMATCH:"이 페이지는 현재 범위와 맞지 않습니다.",
  INVALID_HISTORY_QUERY:"고정한 버전이 달라졌습니다. 서비스부터 다시 선택하세요."
};
const message = status => states[status?.reasons?.[0]] || states[status?.state] || "근거를 읽지 못했습니다.";
const label = (level, r) => [
  r.serviceId,
  (r.kind === "PR" ? "PR" : "커밋") + " · " + r.changeId + " · " + (r.commitSha || "").slice(0, 10),
  r.buildId, r.analysisRunId, (r.apiId || "메서드") + " → " + r.methodId
][level];
function node(tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}
function info(item) {
  const box = node("details", "");
  box.append(node("summary", "출처와 정확한 식별자"), node("pre", JSON.stringify(item, null, 2)));
  return box;
}
function status(text, failed=false) {
  byId("status").textContent = text;
  byId("status").dataset.failed = String(failed);
}
async function read(path) {
  const response = await fetch("/api/history/" + path, {cache:"no-store"});
  if (!response.ok) throw new Error("read");
  return response.json();
}
let epoch = 0;
let traceEpoch = 0;
async function render() {
  const ticket = ++epoch;
  const active = () => ticket === epoch;
  ++traceEpoch;
  const list = byId("items"), nav = byId("path"), more = byId("more");
  list.replaceChildren();
  nav.replaceChildren();
  byId("evidence").hidden = true;
  byId("trace").value = byId("result").textContent = byId("selection").textContent = "";
  more.hidden = true;
  byId("step").textContent = steps[0];
  status("고정한 버전을 확인하고 있습니다.");
  function fail(text) {
    if (!active()) return;
    list.replaceChildren();
    more.hidden = byId("evidence").hidden = true;
    status(text, true);
  }
  try {
    const ctx = await read("context");
    if (!active()) return;
    if (ctx.profile !== profile || !digest.test(ctx.pin)) throw new Error("context");
    const query = new URLSearchParams({authorizationContextRef:ctx.authorizationContextRef, pageSize:"25"});
    for (const [name, value] of Object.entries(ctx.selection))
      for (const [field, id] of Object.entries(value)) query.set(name + "." + field, id);
    byId("selection").textContent = JSON.stringify(ctx.selection, null, 2);
    const parts = location.hash.slice(1).split("/");
    const pin = parts.shift();
    if (!pin && !parts.length) history.replaceState(null, "", "#" + ctx.pin);
    function choose(path) {
      const fragment = "#" + [ctx.pin, ...path].join("/");
      if (location.hash === fragment) render();
      else location.hash = fragment;
    }
    function crumb(name, path) {
      const button = node("button", name);
      button.onclick = () => choose(path);
      nav.append(button);
    }
    crumb("전체 서비스", []);
    if ((!pin && parts.length) || (pin && pin !== ctx.pin) || parts.length > 6 || parts.some(id => !opaque.test(id)) ||
        (parts.length > 4 && !digest.test(parts[4]))) return fail(states.INVALID_HISTORY_QUERY);
    async function get(route, cursor) {
      const params = new URLSearchParams(query);
      if (cursor) params.set("cursor", cursor);
      const data = await read(route + "?" + params);
      if (!active()) throw new Error("superseded");
      const result = data.status?.state;
      if (!["AVAILABLE", "TRUNCATED"].includes(result)) return {failure:message(data.status)};
      if (JSON.stringify(data.selection) !== JSON.stringify(ctx.selection) ||
          !Array.isArray(data.items) || data.items.length > 25 ||
          data.items.some(item => item.schema !== profile || !item.record || !item.provenance) ||
          (result === "TRUNCATED" && !data.page?.nextCursor)) throw new Error("contract");
      return data;
    }
    const selected = [];
    const routes = ["services", "services/" + parts[0] + "/changes", "changes/" + parts[1] + "/builds",
                    "builds/" + parts[2] + "/analyses", "analyses/" + parts[3] + "/entries"];
    function draw(item, level) {
      const r = item.record, article = node("article", "");
      const button = node("button", label(level, r));
      const next = selected.concat(r[ids[level]]);
      if (level === 3) next.push(r.indexSha256);
      button.onclick = () => choose(next);
      button.disabled = item.status.state !== "AVAILABLE";
      article.append(button);
      if (button.disabled) article.append(node("p", message(item.status)));
      article.append(node("p", item.provenance.origin + " · 관측 " + (item.provenance.observedAt || "시각 미상")), info(item));
      list.append(article);
    }
    for (let i = 0; i < steps.length; ++i) {
      const wanted = parts[i === 4 ? 5 : i];
      let page = await get(routes[i]);
      if (!active()) return;
      if (page.failure) return fail(page.failure);
      if (!wanted) {
        byId("step").textContent = steps[i];
        byId("step").focus();
        const show = data => {
          if (data.failure) return fail(data.failure);
          data.items.forEach(item => draw(item, i));
          more.hidden = !data.page.nextCursor;
          status(more.hidden ? (list.childElementCount ? "표시한 항목 " + list.childElementCount + "개" : "이 범위에는 항목이 없습니다.")
            : "일부만 표시했습니다. 다음 페이지가 있습니다.");
          more.onclick = async () => {
            more.hidden = true;
            try {
              const next = await get(routes[i], data.page.nextCursor);
              if (active()) show(next);
            } catch { fail("다음 페이지를 가져오지 못했습니다."); }
          };
        };
        show(page);
        break;
      }
      let found;
      for (let fetched = 0; fetched < 40; ++fetched) {
        found = page.items.find(item => item.record[ids[i]] === wanted);
        if (found || !page.page.nextCursor || fetched === 39) break;
        page = await get(routes[i], page.page.nextCursor);
        if (!active()) return;
        if (page.failure) return fail(page.failure);
      }
      if (!found) return fail(page.page.nextCursor ? states.TRUNCATED : states.INVALID_HISTORY_QUERY);
      if (found.status.state !== "AVAILABLE") return fail(message(found.status));
      const r = found.record;
      selected.push(wanted);
      if (i === 3) {
        if (parts[4] !== r.indexSha256 || r.buildId !== parts[2]) return fail(states.INVALID_HISTORY_QUERY);
        selected.push(r.indexSha256);
      }
      crumb(label(i, r), selected.slice());
      if (i === 4) {
        if (r.indexSha256 !== parts[4] || r.analysisRunId !== parts[3] || r.buildId !== parts[2])
          return fail(states.INVALID_HISTORY_QUERY);
        byId("step").textContent = label(i, r);
        byId("step").focus();
        status("정적 호출 후보입니다. 실행 여부는 요청 기록으로 확인하세요.");
        list.append(node("p", "모듈 · " + r.moduleId), info(found));
      }
      if (i === 3) {
        const evidence = byId("evidence");
        evidence.hidden = false;
        byId("build").textContent = "BUILD · 그래프 " + (r.buildGraphRef || "미수집") +
          " · SBOM " + (r.buildSbomRef || "미수집") + " · 로그 " + (r.buildLogRef || "미수집");
        byId("verify").onclick = async () => {
          const check = ++traceEpoch;
          const output = byId("result");
          const id = byId("trace").value.trim();
          output.textContent = "";
          if (!opaque.test(id)) { output.textContent = "유효한 참조 ID를 입력하세요."; return; }
          try {
            const trace = await get("traces/" + id);
            if (!active() || check !== traceEpoch) return;
            if (trace.failure) { output.textContent = trace.failure; return; }
            if (trace.items.length !== 1 || trace.items[0].status?.state !== "AVAILABLE") {
              output.textContent = trace.items.length === 1 ? message(trace.items[0].status) : states.UNRESOLVED;
              return;
            }
            const record = trace.items[0].record;
            output.textContent = record && record.traceRef === id && record.buildId === r.buildId &&
              record.analysisRunId === r.analysisRunId && record.indexSha256 === r.indexSha256
              ? "TRACE · " + id + " · 요청 로그 " + (record.traceLogRef || "미수집") + " · 같은 빌드의 기록이며 이 메서드의 실행은 별도 확인이 필요합니다."
              : "선택한 빌드 또는 분석본과 일치하지 않습니다.";
          } catch { if (active() && check === traceEpoch) output.textContent = "기록을 읽지 못했습니다."; }
        };
      }
    }
  } catch { fail("이력을 불러오지 못했습니다. 같은 버전에서 다시 시도하세요."); }
}
byId("trace").oninput = () => { ++traceEpoch; byId("result").textContent = ""; };
byId("trace").onkeydown = event => { if (event.key === "Enter") byId("verify").click(); };
window.addEventListener("hashchange", render);
render();
