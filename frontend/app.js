import { trimSelection, parseSource, partsToText, linkProblems, wordDiff } from "./canvas_helpers.js";

// ---------------------------------------------------------------- config
// Default to the page's OWN origin, not a hardcoded hostname: the frontend is served by the same
// FastAPI app the API lives on (main.py mounts it at "/"), so whatever host/port/protocol the
// browser actually used to load this page is always correct and always same-origin. A hardcoded
// "http://localhost:8000" silently diverges the moment the page is reached any other way — e.g.
// start.bat opens the browser at http://127.0.0.1:8000, a different origin from "localhost" as far
// as the browser's own connection/keepalive handling is concerned, even though both route to the
// same loopback server. That mismatch was traced to heartbeat POSTs never registering at all
// (autoshutdown's "ever_connected" stayed false for the whole session) while ordinary step calls
// still worked — consistent with keepalive fetches to a cross-origin hostname behaving differently
// from the page's own already-open connection.
const API_BASE = window.API_BASE
  || (window.location.protocol === "file:" ? "http://localhost:8000" : window.location.origin);

// ---------------------------------------------------------------- tab heartbeat
// Lets a server started by start.bat notice when the last tab closes and stop itself. A
// reload sends "closing" then a fresh heartbeat within seconds, well inside the server's grace
// period. Harmless against a server that doesn't use it (errors are swallowed).
const TAB_ID = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Math.random()).slice(2);
const heartbeatUrl = (extra = "") => `${API_BASE}/app/heartbeat?tab=${TAB_ID}${extra}`;
function sendHeartbeat() {
  fetch(heartbeatUrl(), { method: "POST", keepalive: true }).catch(() => {});
}
sendHeartbeat();
setInterval(sendHeartbeat, 10000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) sendHeartbeat(); });
window.addEventListener("pageshow", sendHeartbeat);
window.addEventListener("pagehide", () => { navigator.sendBeacon(heartbeatUrl("&closing=1")); });

// ---------------------------------------------------------------- theme
const THEME_KEY = "cmi-revamp-theme";

function applyTheme(theme) {
  document.body.dataset.theme = theme;
  const label = document.getElementById("theme-toggle-label");
  if (label) label.textContent = theme === "dark" ? "Dark mode" : "Light mode";
  localStorage.setItem(THEME_KEY, theme);
}

function initTheme() {
  const saved = localStorage.getItem(THEME_KEY);
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  applyTheme(saved || (prefersDark ? "dark" : "light"));
}

document.getElementById("theme-toggle").addEventListener("click", () => {
  const current = document.body.dataset.theme === "dark" ? "dark" : "light";
  applyTheme(current === "dark" ? "light" : "dark");
});

// ---------------------------------------------------------------- mobile sidebar
const sidebar = document.getElementById("sidebar");
const overlay = document.getElementById("sidebar-overlay");

function openSidebar() {
  sidebar.classList.add("open");
  overlay.classList.add("visible");
}
function closeSidebar() {
  sidebar.classList.remove("open");
  overlay.classList.remove("visible");
}

document.getElementById("menu-toggle").addEventListener("click", openSidebar);
overlay.addEventListener("click", closeSidebar);

// ---------------------------------------------------------------- app state
const state = {
  article: null,        // { title, paragraphs: [{index, text, links: [{anchor, url, isExternal, isClientLink}]}] }
  filename: null,
  sponsorIdx: 0,
  clientPicks: {},          // host -> {on, paraIdx}: the clients the editor ticked and the paragraph chosen for each
  run: null,             // { stage, orient, candidates, hits, selection, report, evidence, title, sections, pickedCmi, pickedMarkets, foundReports, foundPick, compLink,
                         //   sheets: {cmi, competitor}, reportTab, activeKind, ... } (see "Reports step" below)
  result: null,          // final RevampResult-equivalent from the backend
  nav: "article",        // article | reports | evidence | facts | write | final
};

function iconify(root = document) {
  if (window.lucide) window.lucide.createIcons({ nameAttr: "data-lucide", attrs: { "stroke-width": 2 } });
}

// ---------------------------------------------------------------- run persistence (survive a page reload)
// Only a pointer is kept client-side — the actual run (article, orient, selection, draft…)
// lives server-side in _RUNS, keyed by run_token. On reload we just ask the server for it back.
const RUN_KEY = "cmi-revamp-run";

// The server keeps a finalized run around (bounded by its own TTL/eviction, see _prune_runs)
// so the final page's regenerate button can still resend /step4+/finalize on it, but a page
// reload has no other way to recover the finished draft — so the result itself, not just a
// pointer to it, is what gets persisted client-side.
const RESULT_KEY = "cmi-revamp-result";

function saveResult() {
  if (state.result) {
    localStorage.setItem(RESULT_KEY, JSON.stringify({ article: state.article, result: state.result, run: state.run }));
  } else {
    localStorage.removeItem(RESULT_KEY);
  }
}

function restoreResultIfAny() {
  let saved;
  try {
    saved = JSON.parse(localStorage.getItem(RESULT_KEY) || "null");
  } catch {
    saved = null;
  }
  if (!saved || !saved.result) return false;
  state.article = saved.article;
  state.result = saved.result;
  state.run = saved.run || null;
  state.nav = "final";
  return true;
}

// The restored draft may belong to another install; if this server has no such run, start fresh.
async function verifyRestoredResult() {
  if (!(state.run && state.run.token)) return;
  try {
    await apiGetRun(state.run.token);
  } catch (err) {
    if (err && err.status === 404) {
      localStorage.removeItem(RUN_KEY);
      localStorage.removeItem(RESULT_KEY);
      resetForNewUpload();
      render();
    } else {
      console.warn("Could not verify the saved draft:", err);
    }
  }
}

function saveRunPointer() {
  if (state.run && state.run.token) {
    localStorage.setItem(RUN_KEY, JSON.stringify({ token: state.run.token, nav: state.nav }));
  } else {
    localStorage.removeItem(RUN_KEY);
  }
}

async function resumeRunIfAny() {
  let pointer;
  try {
    pointer = JSON.parse(localStorage.getItem(RUN_KEY) || "null");
  } catch {
    pointer = null;
  }
  if (!pointer || !pointer.token) return;

  try {
    const data = await apiGetRun(pointer.token);
    state.filename = data.filename;
    state.article = data.article;
    state.sponsorIdx = sponsorCandidatesFrom(data.article).findIndex((p) => p.index === data.sponsor_index);
    if (state.sponsorIdx < 0) state.sponsorIdx = 0;
    restoreClientPicks(data.sponsor_indexes || [data.sponsor_index], (data.clients || []).map((c) => c.host));

    const run = { token: data.run_token, orient: data.orient, ownMarket: data.own_market || "", candidates: data.candidates, hits: data.hits, claimHits: data.claim_hits || {}, timings: data.timings || null, questions: data.questions || {}, longtails: data.long_tail_keywords || [],
      factSheet: data.fact_sheet || null, demand: data.demand || null, publisher: data.publisher || null, plan: data.plan || null,
      pickedCmi: (data.candidates || []).find((c) => (data.picked_report_ids || []).includes(c.news_id)) || null, cmiUrl: "",
      pickedMarkets: data.picked_markets || [], reportMode: data.report_mode || null, warnings: data.warnings || [], clients: data.clients || [],
      sheets: { cmi: null, competitor: null }, reportTab: "cmi", activeKind: null, foundReports: data.found_reports || [], foundPick: "", compLink: "" };
    // The Competitor screen's own choice (a market and the report found for it, or one pasted link) comes back as it was left.
    const choice = data.competitor_choice || {};
    if (choice.link || choice.market) {
      run.compLink = choice.link || "";
      run.pickedMarkets = choice.market ? [choice.market] : [];
      run.foundReports = choice.market ? (data.found_reports || []).filter((r) => r.market === choice.market) : [];
      run.foundSearched = !!choice.market && (data.picked_markets || [])[0] === choice.market;
      run.foundPick = run.foundReports.some((r) => r.url === choice.found_url) ? choice.found_url : "";
    }
    // The CMI screen's own pick (a listed report or a pasted link), saved before any fetch, comes back as it was left.
    const cmiChoice = data.cmi_choice || {};
    if (cmiChoice.report_id) run.pickedCmi = (data.candidates || []).find((c) => c.news_id === cmiChoice.report_id) || run.pickedCmi;
    if (cmiChoice.cmi_report_url) { run.cmiUrl = cmiChoice.cmi_report_url; run.pickedCmi = null; }
    // Both Reports tabs' fact sheets come back from the server, so a reload loses neither.
    Object.entries(data.report_tabs || {}).forEach(([kind, t]) => {
      run.sheets[kind] = { report: t.report, factSheet: t.fact_sheet, reportMode: t.report_mode, warnings: t.warnings || [], confirmed: false };
    });
    if (data.report_kind && run.sheets[data.report_kind]) {
      run.activeKind = run.reportTab = data.report_kind;
      run.sheets[data.report_kind].confirmed = !!data.fact_sheet_confirmed;
    }
    if (data.report) run.report = data.report;
    // the Evidence step's section layer (the two fixed sub-segments, hits found and facts kept per section)
    run.subsegments = data.subsegments || [];
    run.sectionHits = (data.evidence_sections && data.evidence_sections.hits) || {};
    run.chain_mode = data.chain_mode || "sections";
    run.sectionCounts = run.chain_mode === "topics" ? {} : ((data.evidence_sections && data.evidence_sections.selected) || {});
    run.cmiMatch = data.cmi_match || null;
    run.cmiDecision = data.cmi_decision || "";
    run.cmiPick = (data.picked_report_ids || [])[0] ?? (run.cmiMatch ? run.cmiMatch.news_id : null);
    run.reportMode = run.reportMode || null;
    run.topics = data.topics || null;
    run.factSheetWarnings = (data.topics && data.topics.fact_sheet_warnings) || [];
    run.topicsConfirmed = false;
    if (data.sections && data.sections.length) {
      run.stage = "write_done";
      run.selection = data.selection;
      run.title = data.title;
      run.sections = data.sections;
    } else if (data.selection) {
      run.stage = "select_done";
      run.selection = data.selection;
    } else if (data.evidence_done) {
      run.stage = "search_done";
    } else if (run.chain_mode === "topics" && data.topics && data.topics.result) {
      run.topicsConfirmed = !!data.topics.confirmed;
      run.stage = run.topicsConfirmed ? "topics_done" : "topics_ready";
    } else if (data.report_kind && run.chain_mode !== "topics") {
      run.stage = "reports_ready";
    } else {
      run.stage = "orient_done";
    }
    // A pasted CMI report link survives a reload too: the run records it among the picked urls (a saved choice wins).
    run.cmiUrl = run.cmiUrl || (data.picked_urls || []).find((u) => isCmiLink(u)) || "";
    state.run = run;
    // a pointer saved before the merge holds an old key ("step1"...): start from the run's own stage instead
    const stageNav = { orient_done: run.chain_mode === "topics" ? "topics" : "reports", reports: "reports", reports_ready: "reports", search_done: "evidence", select_done: "facts", write_done: "write", topics_ready: "topics", topics_done: "evidence" };
    state.nav = NAV_ORDER.includes(pointer.nav) ? pointer.nav : (stageNav[run.stage] || "reports");
    // a reload during the evidence search leaves the run at its confirmed Reports step
    if (run.stage === "reports_ready" && ["evidence", "facts", "write", "final"].includes(state.nav)) state.nav = "reports";
    if (run.chain_mode !== "topics" && state.nav === "topics") state.nav = "reports";
    if (run.chain_mode === "topics" && state.nav === "reports") state.nav = "topics";
    if (run.stage === "topics_ready" && ["evidence", "facts", "write", "final"].includes(state.nav)) state.nav = "topics";

    document.getElementById("sponsor-section").hidden = false;
    document.getElementById("run-controls").hidden = false;
  } catch (e) {
    console.warn("Could not resume previous run:", e.message);
    localStorage.removeItem(RUN_KEY);
  }
}

// A link that can be a client's paid backlink (the server's Link.is_client_link: outside, has words, not an image credit);
// an article saved before the flag existed falls back to any outside link.
function isClientLink(l) {
  return l.isClientLink ?? l.isExternal;
}

function sponsorCandidatesFrom(article) {
  return article.paragraphs.filter((p) => p.links.some(isClientLink));
}

// Builds an Error carrying the backend's structured failure info (error_code/message/technical)
// when present, so showError() can render a plain-language banner instead of raw JSON/exc text.
async function _apiError(resp) {
  // the body is read ONCE: most errors are plain text, and a failed resp.json() has already used the body up
  const raw = await resp.text().catch(() => "");
  let detail;
  try {
    const body = JSON.parse(raw);
    detail = body.detail ?? body;
  } catch {
    detail = raw || resp.statusText;
  }
  const err = new Error(typeof detail === "string" ? detail : detail.message || resp.statusText);
  if (detail && typeof detail === "object") {
    err.errorCode = detail.error_code;
    err.where = detail.where;
    err.technical = detail.technical;
  } else {
    err.technical = `${resp.status}: ${typeof detail === "string" ? detail : resp.statusText}`;
  }
  err.status = resp.status;
  return err;
}

async function apiGetRun(token) {
  const resp = await fetch(`${API_BASE}/run/${encodeURIComponent(token)}`);
  if (!resp.ok) throw await _apiError(resp);
  return resp.json();
}

// ---------------------------------------------------------------- API helpers
async function apiPost(path, body) {
  // dev-only: frontend/devtools/canvas_mock.js (loaded by ?canvasMock) answers /canvas/* without a backend
  if (window.CANVAS_MOCK && path.startsWith("/canvas/")) return window.CANVAS_MOCK(path, body);
  const resp = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: body instanceof FormData ? undefined : { "Content-Type": "application/json" },
    body: body instanceof FormData ? body : JSON.stringify(body),
  });
  if (!resp.ok) throw await _apiError(resp);
  return resp.json();
}

// Plain-language banner for the end user, with the technical detail tucked away (collapsed)
// for them to copy into a bug report — see index.html's #error-banner.
function showError(stepLabel, err) {
  const banner = document.getElementById("error-banner");
  if (!banner) { alert(`${stepLabel}: ${err.message}`); console.error(err); return; }
  const message = err.status >= 500 || err.errorCode ? err.message : `${stepLabel}: ${err.message}`;
  const technical = [
    `Step: ${err.where || stepLabel}`,
    err.errorCode ? `Error code: ${err.errorCode}` : null,
    `Detail: ${err.technical || err.message}`,
    `Time: ${new Date().toISOString()}`,
  ].filter(Boolean).join("\n");
  banner.hidden = false;
  banner.querySelector(".error-banner-message").textContent = message;
  banner.querySelector(".error-banner-technical").textContent = technical;
  banner.querySelector(".error-banner-technical").hidden = true;
  banner.querySelector(".error-banner-toggle").textContent = "Show technical details";
  banner.dataset.technical = technical;
  console.error(stepLabel, err);
}

function hideError() {
  const banner = document.getElementById("error-banner");
  if (banner) banner.hidden = true;
}

(() => {
  const banner = document.getElementById("error-banner");
  if (!banner) return;
  banner.querySelector("#error-banner-close").addEventListener("click", hideError);
  banner.querySelector(".error-banner-toggle").addEventListener("click", () => {
    const pre = banner.querySelector(".error-banner-technical");
    pre.hidden = !pre.hidden;
    banner.querySelector(".error-banner-toggle").textContent = pre.hidden ? "Show technical details" : "Hide technical details";
  });
  banner.querySelector(".error-banner-copy").addEventListener("click", async () => {
    const btn = banner.querySelector(".error-banner-copy");
    try {
      await navigator.clipboard.writeText(banner.dataset.technical || "");
      btn.textContent = "Copied!";
    } catch {
      btn.textContent = "Couldn't copy";
    }
    setTimeout(() => { btn.textContent = "Copy for support"; }, 1500);
  });
})();

// ---------------------------------------------------------------- file upload
const fileInput = document.getElementById("file-input");
const fileDrop = document.getElementById("file-drop");
const fileChip = document.getElementById("file-chip");
const fileChipName = document.getElementById("file-chip-name");

fileInput.addEventListener("change", () => {
  if (fileInput.files.length) handleFile(fileInput.files[0]);
});

// Single unified drag-and-drop path: all drag/drop handling lives on window, so a file can be
// dropped anywhere — the small box or the rest of the page — without two competing listener
// sets fighting over propagation. (A previous version had the box's own listeners call
// stopPropagation(), which silently broke the page-wide overlay's enter/leave counter whenever
// a drop landed on the box, leaving it stuck visible.)
// dragenter/dragleave fire on every element the pointer crosses, so a naive show-on-enter /
// hide-on-leave flickers constantly — track depth with a counter instead, only hiding at 0.
const pageDropOverlay = document.getElementById("page-drop-overlay");
let dragDepth = 0;

function isFileDrag(e) {
  return e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
}

window.addEventListener("dragenter", (e) => {
  if (!isFileDrag(e)) return;
  e.preventDefault();
  dragDepth++;
  showDropOverlay();
  fileDrop.classList.toggle("drag-over", fileDrop.contains(e.target));
});

window.addEventListener("dragover", (e) => {
  if (!isFileDrag(e)) return;
  e.preventDefault();
  fileDrop.classList.toggle("drag-over", fileDrop.contains(e.target));
});

window.addEventListener("dragleave", (e) => {
  if (!isFileDrag(e)) return;
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) {
    hideDropOverlay();
    fileDrop.classList.remove("drag-over");
  }
});

window.addEventListener("drop", (e) => {
  if (!isFileDrag(e)) return;
  e.preventDefault();
  dragDepth = 0;
  hideDropOverlay();
  fileDrop.classList.remove("drag-over");
  if (e.dataTransfer.files.length) {
    // A file dropped on the final screen is a humanized draft to recheck, never a new upload: a new
    // upload would wipe the very run it is meant to be checked against.
    if (dropTarget() === "sop") runSopCheck(e.dataTransfer.files[0]);
    else if (dropTarget() === "recheck") runRecheck(e.dataTransfer.files[0]);
    else handleFile(e.dataTransfer.files[0]);
  }
});

const DROP_TEXT = {
  revamp: "Drop your .docx file anywhere to upload",
  sop: "Drop your final draft anywhere to check its SOP compliance",
  recheck: "Drop your humanized draft anywhere to recheck its SOPs",
};

function dropTarget() {
  if (sopOpen) return "sop";
  return canRecheck() ? "recheck" : "revamp";
}

function showDropOverlay() {
  document.getElementById("page-drop-text").textContent = DROP_TEXT[dropTarget()];
  pageDropOverlay.hidden = false;
  // Force a layout flush before adding .visible, so the display:none -> flex change and the
  // opacity transition don't collapse into a single un-animated jump.
  void pageDropOverlay.offsetWidth;
  pageDropOverlay.classList.add("visible");
}

function hideDropOverlay() {
  pageDropOverlay.classList.remove("visible");
  pageDropOverlay.hidden = true;
}

document.getElementById("file-remove").addEventListener("click", () => resetForNewUpload());
document.getElementById("file-replace").addEventListener("click", () => fileInput.click());

async function handleFile(file) {
  resetForNewUpload();
  state.filename = file.name;
  fileChipName.textContent = file.name;

  const formData = new FormData();
  formData.append("file", file);
  try {
    const data = await apiPost("/upload", formData);
    showUploadedArticle(data);
  } catch (e) {
    showError("Could not read this file", e);
  }
}

function showUploadedArticle(data) {
  state.article = data.article; // { title, paragraphs }
  renderSponsorCandidates();
  renderArticlePanel();
  document.getElementById("sponsor-section").hidden = false;
  document.getElementById("run-controls").hidden = false;
  setNav("article");
  render();
}

const blogUrlForm = document.getElementById("blog-url-form");
const blogUrlInput = document.getElementById("blog-url-input");
const blogUrlBtn = document.getElementById("blog-url-btn");
blogUrlForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const url = blogUrlInput.value.trim();
  if (url) handleBlogUrl(url);
});

async function handleBlogUrl(url) {
  blogUrlBtn.disabled = true;
  document.getElementById("blog-url-label").textContent = "Fetching…";
  try {
    const data = await apiPost("/upload-url", { url });
    resetForNewUpload();
    state.filename = data.filename;
    fileChipName.textContent = data.filename;
    showUploadedArticle(data);
    blogUrlInput.value = "";
  } catch (e) {
    showError("Could not fetch this blog", e);
  } finally {
    blogUrlBtn.disabled = false;
    document.getElementById("blog-url-label").textContent = "Fetch blog";
  }
}

function resetForNewUpload() {
  state.article = null;
  state.filename = null;
  state.sponsorIdx = -1;
  state.clientPicks = {};
  state.run = null;
  state.result = null;
  localStorage.removeItem(RUN_KEY);
  localStorage.removeItem(RESULT_KEY);
  for (const key of Object.keys(_lastIconCls)) delete _lastIconCls[key];
  document.getElementById("sponsor-section").hidden = true;
  document.getElementById("run-controls").hidden = true;
  setNav("article");
  render();
}

// ---------------------------------------------------------------- client paragraph picker
function sponsorCandidates() {
  if (!state.article) return [];
  return state.article.paragraphs.filter((p) => p.links.some(isClientLink));
}

// The client's own domain: 'shop.acme.com' and 'www.acme.com' are one client, 'acme.co.uk' keeps three labels (as clients.py does).
function registrableHost(url) {
  let host = "";
  try { host = new URL(url).hostname.toLowerCase().replace(/^www\./, ""); } catch { return String(url); }
  const parts = host.split(".");
  if (parts.length >= 3 && parts[parts.length - 1].length === 2 && ["co", "com", "org", "net", "ac", "gov", "edu"].includes(parts[parts.length - 2])) {
    return parts.slice(-3).join(".");
  }
  return parts.length >= 2 ? parts.slice(-2).join(".") : host;
}

// The article's outside links grouped by the client they belong to: [{host, anchors, paragraphs}].
function clientGroups() {
  const groups = new Map();
  for (const p of sponsorCandidates()) {
    for (const l of p.links.filter(isClientLink)) {
      const host = registrableHost(l.url);
      if (!groups.has(host)) groups.set(host, { host, anchors: [], paragraphs: [] });
      const g = groups.get(host);
      if (l.anchor && !g.anchors.includes(l.anchor)) g.anchors.push(l.anchor);
      if (!g.paragraphs.includes(p)) g.paragraphs.push(p);
    }
  }
  return [...groups.values()];
}

function clientPick(host) {
  if (!state.clientPicks[host]) state.clientPicks[host] = { on: false, paraIdx: null };
  return state.clientPicks[host];
}

function selectedClientHosts() {
  return clientGroups().filter((g) => clientPick(g.host).on && clientPick(g.host).paraIdx !== null).map((g) => g.host);
}

function selectedParagraphIndexes() {
  const out = [];
  for (const g of clientGroups()) {
    const pick = clientPick(g.host);
    if (pick.on && pick.paraIdx !== null && !out.includes(pick.paraIdx)) out.push(pick.paraIdx);
  }
  return out;
}

function restoreClientPicks(indexes, hosts) {
  state.clientPicks = {};
  for (const g of clientGroups()) {
    if ((hosts || []).length && !hosts.includes(g.host)) continue;
    const hit = g.paragraphs.find((p) => (indexes || []).includes(p.index));
    if (hit) state.clientPicks[g.host] = { on: true, paraIdx: hit.index };
  }
}

function renderSponsorCandidates() {
  const container = document.getElementById("sponsor-candidates");
  const groups = clientGroups();
  container.innerHTML = "";

  if (!groups.length) {
    container.innerHTML = `<p class="field-hint" style="color:var(--danger)">No paragraph has a hyperlink outside coherentmarketinsights.com. The agent needs this to know what to preserve.</p>`;
    document.getElementById("start-btn").disabled = true;
    return;
  }

  const runActive = state.run && !state.result;
  const several = groups.length > 1;
  groups.forEach((g) => {
    const pick = clientPick(g.host);
    // One client is unambiguous. With several outside domains the editor ticks the clients: some links are an author's own
    // site or a plain citation, and a silent default once locked in the wrong paragraph.
    if (!several) pick.on = true;
    if (pick.on && g.paragraphs.length === 1) pick.paraIdx = g.paragraphs[0].index;
    const wrap = document.createElement("div");
    wrap.className = "client-group" + (pick.on ? " on" : "");
    const head = document.createElement("label");
    head.className = "radio-option" + (pick.on ? " selected" : "") + (runActive ? " disabled" : "");
    const name = `<strong>${escapeHtml(g.host)}</strong> &middot; ${escapeHtml(g.anchors.join(", "))}`;
    head.innerHTML = several
      ? `<input type="checkbox" ${pick.on ? "checked" : ""} ${runActive ? "disabled" : ""}><span>${name}</span>`
      : `<span>${name}</span>`;
    if (several) {
      head.querySelector("input").addEventListener("change", (ev) => {
        pick.on = ev.target.checked;
        if (!pick.on) pick.paraIdx = null;
        renderSponsorCandidates();
      });
    }
    wrap.appendChild(head);
    if (pick.on && g.paragraphs.length > 1) {
      const sub = document.createElement("div");
      sub.className = "client-paragraphs";
      sub.innerHTML = `<p class="field-hint">Choose the paragraph that suits the post best:</p>`;
      g.paragraphs.forEach((p) => {
        const opt = document.createElement("label");
        opt.className = "radio-option" + (pick.paraIdx === p.index ? " selected" : "") + (runActive ? " disabled" : "");
        opt.innerHTML = `<input type="radio" name="client-${escapeHtml(g.host)}" ${pick.paraIdx === p.index ? "checked" : ""} ${runActive ? "disabled" : ""}>`
          + `<span>&para;${p.index + 1} &middot; ${escapeHtml(p.text.slice(0, 90))}&hellip;</span>`;
        opt.querySelector("input").addEventListener("change", () => { pick.paraIdx = p.index; renderSponsorCandidates(); });
        sub.appendChild(opt);
      });
      wrap.appendChild(sub);
    }
    container.appendChild(wrap);
  });

  const incomplete = groups.some((g) => clientPick(g.host).on && clientPick(g.host).paraIdx === null);
  const needsChoice = selectedParagraphIndexes().length === 0 || incomplete;
  const hint = document.getElementById("sponsor-choice-hint");
  if (hint) hint.hidden = !needsChoice;

  updateSponsorPreview();
  document.getElementById("start-btn").disabled = runActive || needsChoice;
  document.getElementById("sponsor-locked-note").hidden = !runActive;
}

function updateSponsorPreview() {
  const paras = selectedParagraphIndexes()
    .map((i) => (state.article ? state.article.paragraphs.find((p) => p.index === i) : null))
    .filter(Boolean);
  document.getElementById("sponsor-preview-text").textContent = paras.length
    ? paras.map((p) => p.text).join("\n\n")
    : "Select the client paragraph(s) above to preview them.";
}

// The first chosen client paragraph (the run's primary one); every chosen paragraph travels in selectedParagraphIndexes().
function currentSponsor() {
  const idx = selectedParagraphIndexes()[0];
  if (idx === undefined || !state.article) return null;
  return state.article.paragraphs.find((p) => p.index === idx) || null;
}

// What each client really offers (read from its own website), the notes the editor should read, and the client's original
// paragraph to compare the restated opening with.
function clientCheckHtml(clients) {
  return (clients || []).map((c) => {
    const b = c.brief || {};
    const links = (c.links || []).map((l) => `<a href="${escapeHtml(l.url)}" target="_blank" rel="noopener">${escapeHtml(l.anchor)}</a>`).join(", ");
    const offer = b.offer ? escapeHtml(b.offer) : `<span class="option-caption">not available &mdash; the client's website could not be read</span>`;
    const notes = (c.notes || []).map((n) => `<p class="option-caption">${escapeHtml(n)}</p>`).join("");
    return `<div class="client-card">
      <p><strong>${escapeHtml(b.name || c.host)}</strong> &middot; ${escapeHtml(c.host)}</p>
      <p class="option-caption">Linked words: ${links}</p>
      <p>What the client offers (from its website): ${offer}</p>${notes}
      <details><summary>Original client paragraph (&para;${(c.paragraph_index || 0) + 1})</summary><p>${escapeHtml(c.paragraph || "")}</p></details>
    </div>`;
  }).join("");
}

// ---------------------------------------------------------------- article panel
function renderArticlePanel() {
  if (!state.article) return;
  document.getElementById("article-title").textContent = state.article.title;
  document.getElementById("article-meta").textContent = `${state.article.paragraphs.length} paragraphs · original article`;
  const body = document.getElementById("article-body");
  body.innerHTML = state.article.paragraphs.map((p) => `<p>${renderParagraphWithLinks(p)}</p>`).join("");
}

// Splices each link's anchor text (a literal substring of p.text) into an <a>, so the
// reviewer can click straight through to a cited/sponsor link without opening the .docx.
function renderParagraphWithLinks(p) {
  const links = (p.links || [])
    .map((l) => ({ ...l, start: p.text.indexOf(l.anchor) }))
    .filter((l) => l.anchor && l.start !== -1)
    .sort((a, b) => a.start - b.start);

  let html = "";
  let cursor = 0;
  for (const l of links) {
    if (l.start < cursor) continue; // overlapping/duplicate anchor match — skip, keep it safe
    html += escapeHtml(p.text.slice(cursor, l.start));
    const cls = isClientLink(l) ? "sponsor-link" : "";
    html += `<a href="${escapeHtml(l.url)}" target="_blank" rel="noopener" class="${cls}">${escapeHtml(l.anchor)}</a>`;
    cursor = l.start + l.anchor.length;
  }
  html += escapeHtml(p.text.slice(cursor));
  return html;
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str;
  return div.innerHTML;
}

// True when the link is a page on CMI's own site (the host itself or a subdomain, dot boundary):
// the dedicated CMI report link box takes only these; the competitor rows refuse them.
function isCmiLink(url) {
  const host = String(url || "").trim().replace(/^https?:\/\//i, "").split(/[/?#]/)[0].replace(/:\d+$/, "").toLowerCase().replace(/^www\./, "");
  return host === "coherentmarketinsights.com" || host.endsWith(".coherentmarketinsights.com");
}

// ---------------------------------------------------------------- run controls
document.getElementById("start-btn").addEventListener("click", async () => {
  const sponsor = currentSponsor();
  if (!sponsor) return;
  state.run = { stage: "pending", sponsor, pickedCmi: null, cmiUrl: "", pickedMarkets: [], foundReports: [], foundPick: "", compLink: "", sheets: { cmi: null, competitor: null }, reportTab: "cmi" };
  // Step 1 (orient + market tiering) runs while the merged Market & Reports screen shows its spinner;
  // the run lands directly there, the summary card and the two report tabs appear when it finishes.
  setNav("reports");
  render();
  await runStep1();
});

document.getElementById("cancel-btn").addEventListener("click", () => {
  state.run = null;
  saveRunPointer();
  render();
});
document.getElementById("new-run-btn").addEventListener("click", resetForNewUpload);
document.getElementById("reports-cancel-btn").addEventListener("click", () => { state.run = null; saveRunPointer(); render(); });
document.getElementById("step2-cancel-btn").addEventListener("click", () => { state.run = null; saveRunPointer(); render(); });
document.getElementById("step3-cancel-btn").addEventListener("click", () => { state.run = null; saveRunPointer(); render(); });
document.getElementById("step4-cancel-btn").addEventListener("click", () => { state.run = null; saveRunPointer(); render(); });

async function runStep1() {
  try {
    const data = await apiPost("/step1", {
      filename: state.filename,
      article: state.article,
      sponsor_index: currentSponsorIndexInParagraphs(),
      sponsor_indexes: selectedParagraphIndexes(),
      client_hosts: selectedClientHosts(),
    });
    state.run.stage = "orient_done";
    state.run.token = data.token || data.run_token;
    state.run.orient = data.orient;
    state.run.ownMarket = data.own_market || "";
    state.run.candidates = data.candidates;
    state.run.warnings = data.warnings || [];
    if (data.chain_mode) state.run.chain_mode = data.chain_mode;
    state.run.cmiMatch = data.cmi_match || null;
    state.run.cmiDecision = "";
    if (state.run.chain_mode === "topics") setNav("topics");
    saveRunPointer();
  } catch (e) {
    showError("Market & Reports (identify market)", e);
    state.run = null;
    saveRunPointer();
    setNav("article");   // nothing to show on the Market & Reports screen without a run
  }
  render();
}

function currentSponsorIndexInParagraphs() {
  const sponsor = currentSponsor();
  return sponsor ? sponsor.index : null;
}

// Every "continue"/"regenerate" button below guards against firing its request twice
// concurrently (a double-click, a stray repeat event, or two browser tabs on the same run) by
// bailing out immediately if the run is already mid-flight on ANY step — found live: a /step3
// call landing while /step2's own search was still running server-side, which the backend
// correctly rejected (400) but which should never have been sent in the first place.
function _runBusy() {
  return !!state.run && typeof state.run.stage === "string" && state.run.stage.endsWith("_pending");
}

// The CMI report link box's input and its last check message, without a re-render (typing must not lose focus).
function clearCmiUrlInput() {
  const input = document.getElementById("reports-cmi-url");
  const status = document.getElementById("reports-cmi-url-status");
  if (input) input.value = "";
  if (status) { status.hidden = true; status.textContent = ""; status.className = "url-check-result"; }
}

function clearCmiPick() {
  if (!state.run) return;
  state.run.pickedCmi = null;
  state.run.cmiUrl = "";
  clearCmiUrlInput();
  renderReportsPickers();
}

document.getElementById("reports-cmi-clear").addEventListener("click", () => { clearCmiPick(); saveCmiChoice(); });

// Remembers the CMI screen's pick on the server (POST /reports/cmi_choice) so a reload before Fetch restores it.
let cmiChoiceTimer = null;
function saveCmiChoice() {
  const run = state.run;
  if (!run || !run.token) return;
  clearTimeout(cmiChoiceTimer);
  cmiChoiceTimer = setTimeout(() => {
    apiPost("/reports/cmi_choice", {
      run_token: run.token, report_id: run.pickedCmi ? run.pickedCmi.news_id : null, cmi_report_url: (run.cmiUrl || "").trim(),
    }).catch(() => {});
  }, 300);
}

// The CMI report link box: typing there is a CMI pick of its own, so it clears the picked CMI report from the list;
// picking from the list clears the link again.
document.getElementById("reports-cmi-url").addEventListener("input", (e) => {
  if (!state.run) return;
  state.run.cmiUrl = e.target.value;
  showCmiRowError(e.target.value);
  if (e.target.value.trim()) {
    state.run.pickedCmi = null;
    document.querySelectorAll("#reports-cmi-list .market-option").forEach((el) => {
      el.classList.remove("selected");
      el.querySelector("input").checked = false;
    });
  }
  updateReportsControls();
  saveCmiChoice();
});
document.getElementById("reports-cmi-url-check").addEventListener("click", () => checkReportUrl(document.getElementById("reports-cmi-url-block"), true));

// The Competitor screen holds ONE choice: a suggested market (then one of the reports found for it) or one pasted link.
// state.run.pickedMarkets = [market] | [], state.run.foundPick = the chosen found report's url, state.run.compLink = the pasted link.
function clearCompetitorMarket() {
  const run = state.run;
  run.pickedMarkets = [];
  run.foundReports = [];
  run.foundPick = "";
  run.foundSearched = false;
  document.querySelectorAll("#step1-suggested .market-option").forEach((el) => {
    el.classList.remove("selected");
    el.querySelector("input").checked = false;
  });
  renderFoundReports();
}

function clearCompetitorLink() {
  const run = state.run;
  run.compLink = "";
  const input = document.getElementById("reports-competitor-url");
  const status = document.getElementById("reports-competitor-url-status");
  if (input) input.value = "";
  if (status) { status.hidden = true; status.textContent = ""; status.className = "url-check-result"; }
}

// Remembers the screen's choice on the server (POST /reports/competitor_choice) so a reload restores it.
let compChoiceTimer = null;
function saveCompetitorChoice() {
  const run = state.run;
  if (!run || !run.token) return;
  clearTimeout(compChoiceTimer);
  compChoiceTimer = setTimeout(() => {
    apiPost("/reports/competitor_choice", {
      run_token: run.token, market: (run.pickedMarkets || [])[0] || "", found_url: run.foundPick || "", link: (run.compLink || "").trim(),
    }).catch(() => {});
  }, 300);
}

document.getElementById("step1-agent-clear").addEventListener("click", () => {
  if (!state.run) return;
  clearCompetitorMarket();
  updateReportsControls();
  saveCompetitorChoice();
});

// Typing a link is the "or" choice: it clears the market and the report found for it.
document.getElementById("reports-competitor-url").addEventListener("input", (e) => {
  const run = state.run;
  if (!run) return;
  run.compLink = e.target.value;
  if (e.target.value.trim() && (run.pickedMarkets.length || run.foundReports.length || run.foundSearched)) clearCompetitorMarket();
  showCompetitorRowError(document.getElementById("reports-competitor-url-block"), e.target.value);
  updateReportsControls();
  saveCompetitorChoice();
});
document.getElementById("reports-competitor-url-check").addEventListener("click", () => checkReportUrl(document.getElementById("reports-competitor-url-block")));
document.getElementById("reports-competitor-url-clear").addEventListener("click", () => {
  if (!state.run) return;
  clearCompetitorLink();
  showCompetitorRowError(document.getElementById("reports-competitor-url-block"), "");
  updateReportsControls();
  saveCompetitorChoice();
});

// ---------------------------------------------------------------- Reports step (Step 1 · Market & Reports)
// state.run.sheets = { cmi: sheet|null, competitor: sheet|null } holds BOTH tabs' fact sheets, so switching tabs never loses
// either. A sheet is { report: {name, url, ...}, factSheet, reportMode, warnings: [], confirmed }. state.run.reportTab is the tab
// on screen (and the one "Continue to Evidence" confirms); state.run.activeKind is the tab whose sheet the server holds as the
// run's active one (run.report / run.factSheet / run.reportMode / run.warnings mirror it for the later steps).
// Stages: "reports" (nothing fetched yet), "reports_pending" (a fetch runs; state.run.fetching is its kind), "reports_ready".
const REPORT_KINDS = ["cmi", "competitor"];

function ensureReportState(run) {
  if (!run.sheets) run.sheets = { cmi: null, competitor: null };
  if (!REPORT_KINDS.includes(run.reportTab)) run.reportTab = "cmi";
  if (!Array.isArray(run.pickedMarkets)) run.pickedMarkets = [];
  if (!Array.isArray(run.foundReports)) run.foundReports = [];
  if (typeof run.foundPick !== "string") run.foundPick = "";
  if (typeof run.compLink !== "string") run.compLink = "";
}

function hasAnyReportSheet() {
  return !!state.run && !!state.run.sheets && REPORT_KINDS.some((k) => !!state.run.sheets[k]);
}

// What POST /reports/fetch gets for one tab: the CMI tab sends its report id / link, the competitor tab its market, ticked
// reports (with the market each was found for) and pasted links.
function reportsFetchBody(kind) {
  const run = state.run;
  if (kind === "cmi") {
    return { run_token: run.token, kind, report_ids: run.pickedCmi ? [run.pickedCmi.news_id] : [], cmi_report_url: cmiLink() };
  }
  // exactly one report: the pasted link (no market), or the one report chosen among those found for the picked market
  const link = competitorLink();
  if (link) return { run_token: run.token, kind, markets: [], report_urls: [link], url_markets: {} };
  const found = (run.foundReports || []).find((r) => r.url === run.foundPick);
  const market = (found && found.market) || (run.pickedMarkets || [])[0] || "";
  return { run_token: run.token, kind, markets: market ? [market] : [], report_urls: found ? [found.url] : [], url_markets: found ? { [found.url]: market } : {} };
}

function canFetchReport(kind) {
  const run = state.run;
  if (!run) return false;
  if (kind === "cmi") return !!(run.pickedCmi || cmiLink());
  return !!competitorLink() || (run.foundReports || []).some((r) => r.url === run.foundPick);
}

// Keeps a /reports/fetch or /reports/confirm answer under its tab and makes that tab's sheet the active one.
function storeReportSheet(kind, data) {
  const run = state.run;
  ensureReportState(run);
  run.sheets[kind] = {
    report: data.report, factSheet: data.fact_sheet, reportMode: data.report_mode,
    warnings: data.warnings || [], confirmed: !!data.confirmed,
  };
  run.activeKind = kind;
  run.report = data.report;
  run.factSheet = data.fact_sheet;
  run.reportMode = data.report_mode;
  run.warnings = data.warnings || [];
}

async function runReportsFetch(kind) {
  const run = state.run;
  if (_runBusy() || !run || !canFetchReport(kind)) return;
  run.fetching = kind;
  run.reportTab = kind;
  run.stage = "reports_pending";
  render();
  try {
    storeReportSheet(kind, await apiPost("/reports/fetch", reportsFetchBody(kind)));
    run.stage = "reports_ready";
  } catch (e) {
    showError(`Market & Reports (fetch the ${kind === "cmi" ? "CMI" : "competitor"} report)`, e);
    run.stage = hasAnyReportSheet() ? "reports_ready" : "reports";
  }
  run.fetching = null;
  saveRunPointer();
  render();
}

// The editor's edits to one tab's fact sheet (the shapes POST /reports/confirm documents; see draftToEdits). Throws on failure.
async function saveFactSheetEdits(kind, edits) {
  const data = await apiPost("/reports/confirm", { run_token: state.run.token, kind, fact_sheet_edits: edits });
  storeReportSheet(kind, data);
  render();
}

for (const kind of REPORT_KINDS) {
  document.getElementById(`reports-${kind}-fetch-btn`).addEventListener("click", () => runReportsFetch(kind));
  document.getElementById(`reports-${kind}-link-fetch-btn`).addEventListener("click", () => runReportsFetch(kind));
}

// "Build my own fact sheet": no report covers the market, so the editor starts from an empty sheet for it and fills it in.
document.getElementById("reports-own-btn").addEventListener("click", async () => {
  const run = state.run;
  if (_runBusy() || !run) return;
  if (run.sheets.competitor && !confirm("This replaces the competitor fact sheet you have with an empty one. Continue?")) return;
  run.fetching = "competitor";
  run.reportTab = "competitor";
  run.stage = "reports_pending";
  render();
  try {
    storeReportSheet("competitor", await apiPost("/reports/fetch", {
      run_token: run.token, kind: "competitor", markets: (run.pickedMarkets || []).slice(0, 1), report_urls: [], url_markets: {}, own_sheet: true }));
    run.stage = "reports_ready";
  } catch (e) {
    showError("Market & Reports (build your own fact sheet)", e);
    run.stage = hasAnyReportSheet() ? "reports_ready" : "reports";
  }
  run.fetching = null;
  saveRunPointer();
  render();
  // open the empty sheet straight in edit mode
  const el = document.getElementById("reports-competitor-factsheet");
  if (el && el._fs && el._fs.fs && el._fs.fs.built_by_editor && !el._fs.editing) {
    el._fs.draft = buildFactSheetDraft(el._fs.fs);
    el._fs.editing = true;
    fsRender(el);
  }
});

document.getElementById("reports-find-btn").addEventListener("click", async () => {
  const run = state.run;
  if (_runBusy() || !run || !(run.pickedMarkets || []).length || run.finding) return;
  run.finding = true;
  render();
  try {
    const data = await apiPost("/step2/find_reports", { run_token: run.token, markets: run.pickedMarkets });
    run.foundReports = data.reports || [];
    run.foundPick = "";
    run.foundSearched = true;
  } catch (e) {
    showError("Market & Reports (find competitor reports)", e);
  }
  run.finding = false;
  saveCompetitorChoice();
  render();
});

// "Continue to Evidence": confirms the tab on screen (the editor's edits were already sent by its Save button) and runs the
// evidence search from that confirmed fact sheet.
document.getElementById("reports-confirm-btn").addEventListener("click", async () => {
  const run = state.run;
  if (_runBusy() || !run) return;
  const kind = run.reportTab;
  if (!run.sheets[kind]) return;
  if (isFactSheetEditing(kind)) {
    document.getElementById("reports-confirm-hint").textContent = "Save or cancel your edits to the fact sheet first.";
    return;
  }
  if (!run.chain_mode) {
    try { run.chain_mode = (await fetch(`${API_BASE}/run/${encodeURIComponent(run.token)}`).then((r) => r.json())).chain_mode || "sections"; }
    catch (e) { run.chain_mode = "sections"; }
  }
  if (run.chain_mode === "topics") {
    try {
      storeReportSheet(kind, await apiPost("/reports/confirm", { run_token: run.token, kind, fact_sheet_edits: {} }));
    } catch (e) { showError("Market & Reports (confirm the fact sheet)", e); return; }
    setNav("topics");
    saveRunPointer();
    render();
    return;
  }
  await runEvidence(kind);
});

// The evidence search itself (Step 2), driven by the confirmed fact sheet. POST /step2 (alias /evidence) reads the sheet off the run.
async function runEvidence(kind) {
  const run = state.run;
  run.stage = "search_pending";
  setNav("evidence");
  render();
  try {
    if (run.chain_mode !== "topics") {
      storeReportSheet(kind, await apiPost("/reports/confirm", { run_token: run.token, kind, fact_sheet_edits: {} }));
    }
    const data = await apiPost("/step2", { run_token: run.token });
    run.stage = "search_done";
    run.report = data.report;
    run.hits = data.hits;
    run.timings = data.timings || null;
    run.factSheet = data.fact_sheet || null;
    run.demand = data.demand || null;
    run.publisher = data.publisher || null;
    run.reportMode = data.report_mode || null;
    run.warnings = data.warnings || [];
    run.clients = data.clients || [];
    run.subsegments = data.subsegments || [];
    run.sectionHits = data.sections || {};
    run.sectionCounts = {};
    if (data.report_mode) run.reportMode = data.report_mode;
    if (data.topics) run.topics = data.topics;
  } catch (e) {
    showError("Step 2 (fetch market evidence)", e);
    if (run.chain_mode === "topics") {
      run.stage = "topics_done";
      setNav("topics");
    } else {
      run.stage = "reports_ready";
      setNav("reports");
    }
  }
  saveRunPointer();
  render();
}

// Applies a /step3 or /topics/replace response to the run.
function applyStep3Data(data) {
  state.run.selection = data.selection;
  state.run.questions = data.questions || {};
  state.run.sectionCounts = data.sections || {};
  state.run.sectionMinimums = data.minimums || {};
  if (data.subsegments) state.run.subsegments = data.subsegments;
  // the thin-section warnings (computed from the one SELECT) join the screen's warnings
  if (data.hits) state.run.hits = data.hits;
  state.run.warnings = (state.run.warnings || []).filter((w) => !w.startsWith("Thin evidence for")).concat(data.warnings || []);
  if (data.demand) state.run.demand = data.demand;   // market-first: answerability is now marked
  if (data.long_tail_keywords) state.run.longtails = data.long_tail_keywords;   // market-first: they arrive with the picked facts, not at the evidence search
  state.run.droppedTopics = data.dropped_topics || [];
  state.run.backupTopics = data.backup_topics || [];
  state.run.backupPick = [];
}

// Step 2 (Evidence) -> Step 3 (Pick the Facts): select usable facts from the gathered evidence.
document.getElementById("step2-confirm-btn").addEventListener("click", async () => {
  if (_runBusy()) return;
  state.run.stage = "select_pending";
  setNav("facts");
  render();
  try {
    const data = await apiPost("/step3", { run_token: state.run.token });
    state.run.stage = "select_done";
    applyStep3Data(data);
  } catch (e) {
    showError("Step 3 (filter the evidence)", e);
    state.run.stage = "search_done";
  }
  saveRunPointer();
  render();
});

// Backup topics: tick boxes only toggle the button (no re-render, so the ticks stay put).
document.getElementById("step3-backup-list").addEventListener("change", () => {
  state.run.backupPick = [...document.querySelectorAll("#step3-backup-list [data-backup-id]:checked")].map((el) => el.dataset.backupId);
  document.getElementById("step3-backup-btn").disabled = state.run.backupPick.length === 0;
});

// Search the ticked backup topics in place of the topics that had no facts.
document.getElementById("step3-backup-btn").addEventListener("click", async () => {
  if (_runBusy()) return;
  state.run.stage = "select_pending";
  render();
  try {
    const data = await apiPost("/topics/replace", { run_token: state.run.token, topic_ids: state.run.backupPick });
    applyStep3Data(data);
    state.run.stage = "select_done";
  } catch (e) {
    showError("Backup topics", e);
    state.run.stage = "select_done";
  }
  saveRunPointer();
  render();
});

// Step 3 -> Step 4: write the article.
document.getElementById("step3-confirm-btn").addEventListener("click", async () => {
  if (_runBusy()) return;
  state.run.stage = "write_pending";
  setNav("write");
  render();
  try {
    const data = await apiPost("/step4", { run_token: state.run.token });
    state.run.stage = "write_done";
    state.run.title = data.title;
    state.run.sections = data.sections;
    state.run.clients = data.clients || state.run.clients;
  } catch (e) {
    showError("Step 4 (write)", e);
    state.run.stage = "select_done";
  }
  saveRunPointer();
  render();
});

// Resends the SAME write request (two LLM calls: publisher block, then market block) against the run's already-frozen
// evidence (run.evidence never changes here) to get a different draft from the LLM — lets a user
// reroll Step 4's output without re-running Steps 1-3 if the first draft wasn't a good fit.
document.getElementById("step4-regenerate-btn").addEventListener("click", async () => {
  if (_runBusy()) return;
  state.run.stage = "write_pending";
  render();
  try {
    const data = await apiPost("/step4", { run_token: state.run.token });
    state.run.stage = "write_done";
    state.run.title = data.title;
    state.run.sections = data.sections;
    state.run.clients = data.clients || state.run.clients;
  } catch (e) {
    showError("Step 4 (regenerate draft)", e);
    state.run.stage = "write_done";
  }
  saveRunPointer();
  render();
});

document.getElementById("step4-confirm-btn").addEventListener("click", async () => {
  if (_runBusy()) return;
  state.run.stage = "finalize_pending";
  setNav("final");
  render();
  try {
    const data = await apiPost("/finalize", { run_token: state.run.token });
    state.result = data.result;
    // Keep state.run (not null) so Steps 1-4 can still show their own content read-only after
    // finalize, and so the final page's regenerate button still has a run_token to resend —
    // nulling it here was why those tabs went blank after finalizing and then navigating back
    // (or reloading, since RESULT_KEY persists this same run object).
    state.run.stage = "finalized";
    saveResult();
  } catch (e) {
    showError("Final checks", e);
  }
  saveRunPointer();
  render();
});

// Resends /step4 (write) then /finalize against the same frozen evidence, to get a
// different finished draft without re-running Steps 1-3 — same idea as step4-regenerate-btn,
// just one step further along, for when the issue only became visible after seeing the final
// SOP-checked/highlighted version.
document.getElementById("final-regenerate-btn").addEventListener("click", async () => {
  if (_runBusy()) return;
  state.run.stage = "write_pending";
  render();
  try {
    const written = await apiPost("/step4", { run_token: state.run.token });
    state.run.title = written.title;
    state.run.sections = written.sections;
    state.run.clients = written.clients || state.run.clients;
    state.run.stage = "finalize_pending";
    render();
    const data = await apiPost("/finalize", { run_token: state.run.token });
    state.result = data.result;
    state.run.stage = "finalized";
    // the server dropped the old draft's canvas history with it
    state.run.canvas = { can_undo: false, edits: 0, saved: !!(state.run.canvas && state.run.canvas.saved) };
    canvasUi.pending = null;
    canvasUi.editor = null;
    saveResult();
  } catch (e) {
    showError("Final checks (regenerate draft)", e);
    state.run.stage = "finalized";
  }
  saveRunPointer();
  render();
});

// ---------------------------------------------------------------- step nav
// Nav keys / panels: reports = Step 1 Market & Reports (orient + the report tabs, merged), evidence = Step 2 Evidence,
// facts = Step 3 Pick the Facts, write = Step 4 Write the Article, final. (The old DOM ids step2-* / step3-* / step4-*
// belong to the evidence / facts / write panels, and the old "step1" nav key is gone with the old confirm screen.)
const NAV_ORDER = ["article", "reports", "topics", "evidence", "facts", "write", "final"];

function isTopicsMode() { return !!state.run && state.run.chain_mode === "topics"; }

function stepDoneFlags() {
  const stage = state.run ? state.run.stage : null;
  const atLeast = (stages) => stages.includes(stage) || !!state.result;
  const topicsOn = isTopicsMode();
  return {
    reports: atLeast(["topics_pending", "topics_ready", "topics_done", "search_pending", "search_done", "select_pending", "select_done", "write_pending", "write_done"]),
    topics: topicsOn && ((!!state.run.topics?.result && !!state.run.topicsConfirmed) || atLeast(["topics_done", "search_pending", "search_done", "select_pending", "select_done", "write_pending", "write_done"])),
    evidence: atLeast(["search_done", "select_pending", "select_done", "write_pending", "write_done"]),
    facts: atLeast(["select_done", "write_pending", "write_done"]),
    write: stage === "write_done" || !!state.result,
    final: !!state.result,
  };
}

// The SOP Check tool sits outside the revamp steps: opening it never touches the run, and any
// step navigation (including a new upload) closes it again.
let sopOpen = false;

function setNav(target) {
  sopOpen = false;
  if (state.nav !== target) window.scrollTo({ top: 0, behavior: "smooth" });
  state.nav = target;
  closeSidebar();
  saveRunPointer();
}

document.querySelectorAll(".step-item:not(.sop-item)").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (btn.disabled) return;
    setNav(btn.dataset.nav);
    render();
  });
});

// Tracks each step's last-rendered icon class, so the "done" pop animation only plays on the
// render where a step actually BECOMES done, not on every re-render (e.g. clicking the nav
// re-renders all steps, which previously replayed icon-pop on every already-done icon at once).
const _lastIconCls = {};

function renderStepNav() {
  const done = stepDoneFlags();
  const started = !!state.run;
  const stage = state.run ? state.run.stage : null;
  const hasConfirmedSheet = !!state.run && REPORT_KINDS.some((k) => state.run.sheets && state.run.sheets[k] && state.run.sheets[k].confirmed);

  // "unlocked" (can be navigated to) and "actively running" (its own API call is in flight)
  // are different things — a step becomes unlocked the instant the previous one finishes,
  // well before the user has even clicked into it, so the spinner must key off the specific
  // pending stage for THAT step, not just "some run exists".
  const specs = {
    article: { always: true },
    // Market & Reports opens as soon as a run exists (the start button runs /step1 while the
    // spinner on that very screen is up); Evidence once a fact sheet is confirmed
    reports: { unlocked: started, done: done.reports, pending: stage === "pending" },
    topics: { unlocked: isTopicsMode() && started && stage !== "pending", done: done.topics, pending: stage === "topics_pending" },
    evidence: { unlocked: isTopicsMode() ? done.topics : (done.reports || hasConfirmedSheet), done: done.evidence, pending: stage === "search_pending" },
    facts: { unlocked: done.evidence, done: done.facts, pending: stage === "select_pending" },
    write: { unlocked: done.facts, done: done.write, pending: stage === "write_pending" },
    final: { unlocked: done.write, done: done.final, pending: stage === "finalize_pending" },
  };

  NAV_ORDER.forEach((key) => {
    const btn = document.querySelector(`.step-item[data-nav="${key}"]`);
    const spec = specs[key];
    const unlocked = spec.always || spec.unlocked;
    btn.disabled = !unlocked;
    btn.classList.toggle("active", state.nav === key);
    if (key === "topics") btn.hidden = !isTopicsMode();
    if (key === "reports") btn.hidden = isTopicsMode();

    const iconEl = btn.querySelector(".step-icon");
    if (iconEl) {
      let iconName = "lock";
      let cls = "locked";
      if (spec.done) { iconName = "check-circle-2"; cls = "done"; }
      else if (spec.pending) { iconName = "loader-circle"; cls = "in-progress"; }
      // iconEl may already be the <svg> Lucide swapped in on a previous render, and SVG
      // elements expose a read-only SVGAnimatedString for .className — setAttribute works
      // uniformly on both the original <i> and the replaced <svg>.
      iconEl.setAttribute("data-lucide", iconName);
      // Only replay the "done" pop animation on the render where this step actually just
      // became done — re-setting the same class on every render would restart the CSS
      // animation for every already-done icon simultaneously on each unrelated nav click.
      // A step with NO prior recorded state (first render, e.g. on page load/reload/resume)
      // must NOT pop even though it looks like a fresh transition — it was already done before
      // this session's renders began, there's just no history for it yet.
      const prior = _lastIconCls[key];
      const justBecameDone = cls === "done" && prior !== undefined && prior !== "done";
      iconEl.setAttribute("class", `step-icon ${cls}`
        + (cls === "in-progress" ? " spin" : "")
        + (justBecameDone ? "" : " no-pop"));
      _lastIconCls[key] = cls;
    }
  });
  iconify();
}

// ---------------------------------------------------------------- panel visibility
function showPanel(name) {
  document.querySelectorAll(".panel").forEach((p) => {
    p.hidden = p.dataset.panel !== name;
  });
}

// ---------------------------------------------------------------- render: sidebar run-state controls
function renderRunControls() {
  const startBtn = document.getElementById("start-btn");
  const cancelBtn = document.getElementById("cancel-btn");
  const activeBanner = document.getElementById("run-active-banner");
  const completeBanner = document.getElementById("run-complete-banner");
  const newRunBtn = document.getElementById("new-run-btn");

  const runActive = !!state.run && !state.result;

  startBtn.hidden = runActive || !!state.result;
  cancelBtn.hidden = !runActive;
  activeBanner.hidden = !runActive;
  completeBanner.hidden = !state.result;
  newRunBtn.hidden = !state.result;

  if (runActive) {
    const stageLabel = {
      pending: "Market & Reports", orient_done: "Market & Reports",
      reports: "Market & Reports", reports_pending: "Market & Reports", reports_ready: "Market & Reports",
      topics_pending: "Step 1 · Most Searched Topics (MSTs)", topics_ready: "Step 1 · Most Searched Topics (MSTs)", topics_done: "Step 1 · Most Searched Topics (MSTs)",
      search_pending: "Step 2 · Evidence for MSTs", search_done: "Step 2 · Evidence for MSTs",
      select_pending: "Step 3 · Filtered Evidence", select_done: "Step 3 · Filtered Evidence",
      write_pending: "Step 4 · Write the Article", write_done: "Step 4 · Write the Article",
      finalize_pending: "Final · SOP Verification & Download",
    }[state.run.stage] || "Market & Reports";
    document.getElementById("run-active-text").textContent = `Run in progress — see ${stageLabel}`;
  }
}

// ---------------------------------------------------------------- step 1 helpers (report pick + own links)
// The hard check on the two own-link boxes ('' when the link may be used): both take only web links; the CMI box takes only
// pages on CMI's own site, the competitor box only pages on other sites (a CMI report's figures would be adjusted as a
// competitor's). A link that fails cannot be fetched; the backend refuses it too.
function reportLinkError(url, kind) {
  const link = String(url || "").trim();
  if (!link) return "";
  if (!/^https?:\/\/[^\s/]+\.[^\s/]+/i.test(link)) return "That does not look like a web link. It should start with http:// or https://.";
  if (kind === "cmi" && !isCmiLink(link)) return "Only coherentmarketinsights.com report links go here. Paste a competitor link in the Competitor tab.";
  if (kind === "competitor" && isCmiLink(link)) return "This is a CMI report link. Paste it in the CMI tab, not here.";
  return "";
}

// The CMI link the editor pasted, trimmed ('' when none or when it fails the hard check).
function cmiLink() {
  const link = String((state.run && state.run.cmiUrl) || "").trim();
  return reportLinkError(link, "cmi") ? "" : link;
}

// The competitor link the editor pasted, trimmed ('' when none or when it fails the hard check).
function competitorLink() {
  const link = String((state.run && state.run.compLink) || "").trim();
  return reportLinkError(link, "competitor") ? "" : link;
}

// Shows a box's hard-check error inline under it (and hides an old one once the link passes).
function showLinkRowError(entry, url, kind) {
  const el = entry.querySelector(".url-check-result");
  const err = reportLinkError(url, kind);
  if (!err) { if (el.classList.contains("hard")) { el.hidden = true; el.textContent = ""; el.className = "url-check-result"; } return; }
  el.hidden = false;
  el.className = "url-check-result fail hard";
  el.textContent = err;
}

function showCompetitorRowError(entry, url) { showLinkRowError(entry, url, "competitor"); }
function showCmiRowError(url) { showLinkRowError(document.getElementById("reports-cmi-url-block"), url, "cmi"); }

// What each tier means, shown with its group so the editor sees why a market is offered.
const TIER_INFO = {
  1: { label: "Tier 1", name: "Direct match", note: "The market's core subject is your topic, or something your article names directly." },
  2: { label: "Tier 2", name: "Adjacent match", note: "Directly upstream, downstream, or a component of your topic." },
  3: { label: "Tier 3", name: "Shared driver", note: "A different market driven by the same demand, rule or end-use industry." },
  0: { label: "Matches", name: "Closest matches", note: "Not graded; shown in order of match strength." },
};

// Groups [{tier, items}] -> HTML-free DOM: one block per non-empty tier with a coloured badge and its description.
function renderTierGroups(container, groups, renderItem, emptyText) {
  container.innerHTML = "";
  const filled = groups.filter((g) => g.items.length);
  if (!filled.length) {
    container.innerHTML = `<p class="market-empty">${escapeHtml(emptyText)}</p>`;
    return;
  }
  filled.forEach((g) => {
    const info = TIER_INFO[g.tier] || TIER_INFO[0];
    const block = document.createElement("div");
    block.className = "tier-group";
    block.innerHTML = `
      <div class="tier-head">
        <span class="tier-badge tier-${g.tier}">${escapeHtml(info.label)}</span>
        <span class="tier-name">${escapeHtml(info.name)}</span>
      </div>
      <p class="tier-note">${escapeHtml(info.note)}</p>
      <div class="tier-items"></div>`;
    const list = block.querySelector(".tier-items");
    g.items.forEach((item) => list.appendChild(renderItem(item)));
    container.appendChild(block);
  });
}

function suggestedGroups() {
  const s = ((state.run.orient || {}).suggested_markets) || {};
  return [1, 2, 3].map((t) => ({ tier: t, items: (s[`tier${t}`] || []).filter(Boolean) }));
}

function cmiGroups() {
  const cands = (state.run.candidates || []).slice(0, 25);
  const groups = [1, 2, 3].map((t) => ({ tier: t, items: cands.filter((c) => c.tier === t) }));
  groups.push({ tier: 0, items: cands.filter((c) => ![1, 2, 3].includes(c.tier)) });
  return groups;
}

// Everything on the Reports step that depends on what is chosen: clear buttons, the Find / Fetch / Continue buttons and
// their hints. Typing in a link box calls this directly (a re-render would drop the input's focus).
function updateReportsControls() {
  const run = state.run;
  if (!run) return;
  ensureReportState(run);
  const busy = _runBusy() || !!run.finding;
  const hasCmi = !!(run.pickedCmi || (run.cmiUrl || "").trim());
  const hasMarket = (run.pickedMarkets || []).length > 0;
  document.getElementById("reports-cmi-clear").hidden = !hasCmi;
  document.getElementById("step1-agent-clear").hidden = !hasMarket;
  document.getElementById("reports-find-btn").disabled = busy || !hasMarket;
  document.getElementById("reports-own-btn").disabled = busy;
  document.getElementById("reports-own-hint").textContent = hasMarket
    ? `Starts as ${run.pickedMarkets[0]}; you can rename it in the sheet.` : "You name the market in the sheet.";
  document.getElementById("reports-find-spinner").hidden = !run.finding;
  // the hint beside "Fetch selected report" speaks of the list only; a bad pasted link is reported in its own row
  const hints = {
    cmi: (run.cmiUrl || "").trim() ? "A link is pasted below: Fetch link reads it instead."
      : run.pickedCmi ? `Report chosen: ${run.pickedCmi.keyword}` : "Pick a CMI report, or paste its link below.",
    competitor: (run.compLink || "").trim() ? "A link is pasted below: Fetch link reads it instead."
      : canFetchReport("competitor") ? "The chosen report will be read." : "Choose one of the reports found.",
  };
  document.getElementById("reports-competitor-url-clear").hidden = !(run.compLink || "").trim();
  // Each source has its own fetch button next to it: "Fetch selected report" under the list (enabled while the link box is
  // empty) and "Fetch link" in the link row (enabled when the box holds a usable link). Both call runReportsFetch(kind).
  const listPick = {
    cmi: !!run.pickedCmi && !(run.cmiUrl || "").trim(),
    competitor: !competitorLink() && (run.foundReports || []).some((r) => r.url === run.foundPick),
  };
  const linkOk = { cmi: !!cmiLink(), competitor: !!competitorLink() };
  for (const kind of REPORT_KINDS) {
    const sheet = run.sheets[kind];
    const btn = document.getElementById(`reports-${kind}-fetch-btn`);
    btn.disabled = busy || !listPick[kind];
    btn.querySelector("span").textContent = sheet ? "Fetch selected report again" : "Fetch selected report";
    document.getElementById(`reports-${kind}-link-fetch-btn`).disabled = busy || !linkOk[kind];
    document.getElementById(`reports-${kind}-fetch-hint`).textContent = hints[kind];
  }
  document.getElementById("reports-competitor-list-fetch").hidden = !(run.foundReports || []).length;
  const sheet = run.sheets[run.reportTab];
  document.getElementById("reports-confirm-btn").disabled = busy || !sheet;
  document.getElementById("reports-confirm-hint").textContent = sheet
    ? `Continue uses the ${run.reportTab === "cmi" ? "CMI" : "competitor"} fact sheet shown on this tab, with any edits you saved.`
    : "Fetch a report on this tab to continue.";
}

// Search-engine titles can be very long; the full title stays in the link's tooltip.
function clip(text, max) {
  const s = String(text || "").replace(/\s+/g, " ").trim();
  return s.length > max ? s.slice(0, max - 1).replace(/\s+\S*$/, "") + "\u2026" : s;
}

// The pasted link's box follows state.run.compLink (typing writes back to state and never re-renders: that would drop focus).
function syncCompetitorLinkInput() {
  const input = document.getElementById("reports-competitor-url");
  if (!state.run || !input) return;
  if (input.value !== state.run.compLink) input.value = state.run.compLink;
  showCompetitorRowError(document.getElementById("reports-competitor-url-block"), state.run.compLink);
}

// Optional early feedback on one own link — asks the backend to look at it. Whatever the check
// says, it never gates anything: Confirm stays enabled and the decision stays with the editor.
// cmi=True checks a link from the CMI report link box (only coherentmarketinsights.com pages pass).
async function checkReportUrl(entry, cmi = false) {
  if (!state.run) return;
  const resultEl = entry.querySelector(".url-check-result");
  const url = String(entry.querySelector("input").value || "").trim();
  const hardError = reportLinkError(url, cmi ? "cmi" : "competitor");
  resultEl.hidden = false;
  if (hardError) {
    resultEl.className = "url-check-result fail hard";
    resultEl.textContent = hardError;
    return;
  }
  if (!url) {
    resultEl.className = "url-check-result";
    resultEl.textContent = "Paste a link first, then check it.";
    return;
  }
  resultEl.className = "url-check-result";
  resultEl.innerHTML = `<i data-lucide="loader-circle" class="spin"></i> Checking this link...`;
  iconify();
  try {
    const data = await apiPost("/check_report_url", { run_token: state.run.token, url, market: (state.run.pickedMarkets || [])[0] || "", cmi });
    resultEl.className = `url-check-result ${data.ok ? "ok" : "fail"}`;
    resultEl.textContent = data.message || (data.ok ? "This link looks usable." : "This link could not be checked.");
  } catch (e) {
    resultEl.className = "url-check-result fail";
    resultEl.textContent = e.message || `The check could not run just now. You can still continue.`;
  }
}

// ---------------------------------------------------------------- render: the Market & Reports summary card
// The orient + tier summary at the top of the merged Step 1 · Market & Reports screen: what the
// article is about, how it bridges to a market, and the market the agent identified (the same
// helper the backend uses — external_reports.own_market, sent with /step1 as own_market and
// falling back here to the first suggested market, which the tiering puts first).
function ownMarketName() {
  const run = state.run;
  if (!run) return "";
  if (run.ownMarket) return run.ownMarket;
  const t1 = ((run.orient || {}).suggested_markets || {}).tier1 || [];
  return t1[0] || "";
}

function renderMarketSummary() {
  const orient = (state.run && state.run.orient) || {};
  document.getElementById("step1-topic").textContent = orient.topic_summary || "";
  document.getElementById("step1-bridge").textContent = orient.bridge_angle || "";
  const market = ownMarketName();
  document.getElementById("step1-market").innerHTML = market
    ? `<strong>${escapeHtml(market)}</strong>`
    : `<span class="field-hint">No market name was identified — pick from the lists below.</span>`;
}

// ---------------------------------------------------------------- render: Step 1 · Market & Reports: tabs, the report choice, the fact sheets
// The tab shell (shadcn-style Tabs, plain DOM): a tablist of role=tab buttons and one role=tabpanel per tab. Each panel holds
// a screen container for its tab (#reports-cmi-screen / #reports-competitor-screen), a Fetch button area and its own fact
// sheet container (#reports-cmi-factsheet / #reports-competitor-factsheet, filled by renderFactSheet).
function renderReportsTabs() {
  const tab = state.run && REPORT_KINDS.includes(state.run.reportTab) ? state.run.reportTab : "cmi";
  document.querySelectorAll("#reports-tablist [role=tab]").forEach((t) => {
    const on = t.dataset.tab === tab;
    t.setAttribute("aria-selected", on ? "true" : "false");
    t.tabIndex = on ? 0 : -1;
    t.classList.toggle("has-sheet", !!(state.run && state.run.sheets && state.run.sheets[t.dataset.tab]));
  });
  document.querySelectorAll("#reports-tabs [role=tabpanel]").forEach((p) => { p.hidden = p.dataset.tab !== tab; });
}

function selectReportsTab(kind, focus = false) {
  if (!state.run || !REPORT_KINDS.includes(kind)) return;
  state.run.reportTab = kind;
  renderReportsTabs();
  updateReportsControls();
  if (focus) document.getElementById(`reports-tab-${kind}`).focus();
}

document.getElementById("reports-tablist").addEventListener("click", (e) => {
  const tab = e.target.closest("[role=tab]");
  if (tab) selectReportsTab(tab.dataset.tab);
});
// Arrow keys move between tabs (and select them, as a shadcn Tabs with automatic activation does); Home / End jump to the ends.
document.getElementById("reports-tablist").addEventListener("keydown", (e) => {
  const tabs = REPORT_KINDS;
  const at = tabs.indexOf(e.target.closest("[role=tab]") ? e.target.closest("[role=tab]").dataset.tab : "");
  if (at < 0) return;
  const to = { ArrowRight: (at + 1) % tabs.length, ArrowLeft: (at + tabs.length - 1) % tabs.length, Home: 0, End: tabs.length - 1 }[e.key];
  if (to === undefined) return;
  e.preventDefault();
  selectReportsTab(tabs[to], true);
});

// The CMI market list and the agent-suggested market list, as they were in Step 1 but each inside its own tab (so a pick on
// one tab no longer clears the other's). Rebuilt on every render from state.run.
function renderReportsPickers() {
  const run = state.run;
  if (!run) return;
  if (!Array.isArray(run.pickedMarkets)) run.pickedMarkets = [];
  const cmiInput = document.getElementById("reports-cmi-url");
  if (cmiInput.value !== (run.cmiUrl || "")) cmiInput.value = run.cmiUrl || "";
  showCmiRowError(run.cmiUrl || "");

  // Agent-suggested markets: radio buttons, ONE market at most, none pre-selected. Picking one means "find competitor reports for it".
  renderTierGroups(document.getElementById("step1-suggested"), suggestedGroups(), (name) => {
    const label = document.createElement("label");
    const on = run.pickedMarkets.includes(name);
    label.className = "market-option" + (on ? " selected" : "");
    label.innerHTML = `<input type="radio" name="agent-pick" value="${escapeHtml(name)}" ${on ? "checked" : ""}><span class="market-name">${escapeHtml(name)}</span>`;
    label.querySelector("input").addEventListener("change", () => {
      if (run.pickedMarkets[0] !== name) { run.foundReports = []; run.foundPick = ""; run.foundSearched = false; }
      run.pickedMarkets = [name];
      clearCompetitorLink();      // a market and a pasted link are alternatives: choosing one clears the other
      showCompetitorRowError(document.getElementById("reports-competitor-url-block"), "");
      document.querySelectorAll("#step1-suggested .market-option").forEach((el) => el.classList.remove("selected"));
      label.classList.add("selected");
      renderFoundReports();
      updateReportsControls();
      saveCompetitorChoice();
    });
    return label;
  }, "The agent has no market names to suggest for this article. Paste a competitor report link below.");

  // CMI markets: radio buttons, one report at most (its link goes into the article).
  renderTierGroups(document.getElementById("reports-cmi-list"), cmiGroups(), (c) => {
    const label = document.createElement("label");
    const on = !!run.pickedCmi && run.pickedCmi.news_id === c.news_id;
    label.className = "market-option" + (on ? " selected" : "");
    label.innerHTML = `<input type="radio" name="cmi-pick" value="${c.news_id}" ${on ? "checked" : ""}>
      <span class="market-name">${escapeHtml(c.keyword)}<span class="option-caption">report id ${c.news_id} &middot; <a href="${escapeHtml(c.url)}" target="_blank" rel="noopener">open report</a></span></span>`;
    label.querySelector("input").addEventListener("change", () => {
      run.pickedCmi = c;
      run.cmiUrl = "";                 // picking from the list clears the pasted CMI report link
      clearCmiUrlInput();
      document.querySelectorAll("#reports-cmi-list .market-option").forEach((el) => el.classList.remove("selected"));
      label.classList.add("selected");
      updateReportsControls();
      saveCmiChoice();
    });
    return label;
  }, "No CMI report fits this article closely enough to suggest. Paste a CMI report link below, or use the Competitor reports tab.");
  // Step 1's own warning (e.g. no CMI report carries the article's own market name), shown above the report list.
  (run.warnings || []).filter((w) => !run.sheets || !REPORT_KINDS.some((k) => run.sheets[k] && (run.sheets[k].warnings || []).includes(w)))
    .slice().reverse().forEach((w) => {
      const note = document.createElement("p");
      note.className = "market-empty";
      note.textContent = w;
      document.getElementById("reports-cmi-list").prepend(note);
    });

  renderFoundReports();
  syncCompetitorLinkInput();
  updateReportsControls();
}

// What a found report covers, from its title: the market it names (flagged when that is not the picked market), or a note
// that the title names no market at all (never the picked market's name, which would read as if the page covered it).
function foundMarketCaption(r) {
  if (r.covers) {
    return `<span class="found-market">${escapeHtml(r.covers)}</span>`
      + (r.exact === false ? `<span class="found-market related">related market, not ${escapeHtml(r.market)}</span>` : "");
  }
  if (r.exact === false) return `<span class="found-market related">title names no market</span>`;
  return r.market ? `<span class="found-market">${escapeHtml(r.market)}</span>` : "";
}

// The competitor reports /step2/find_reports found for the picked market, as radio rows: the editor chooses exactly ONE.
function renderFoundReports() {
  const run = state.run;
  const block = document.getElementById("reports-found-block");
  const found = run.foundReports || [];
  block.hidden = !found.length && !run.foundSearched;
  if (block.hidden) return;
  const list = document.getElementById("reports-found-list");
  list.innerHTML = "";
  document.getElementById("reports-found-hint").hidden = !found.length;
  if (!found.length) {
    list.innerHTML = `<p class="market-empty">No readable competitor report was found for this market. Paste a report link of your own below instead.</p>`;
    return;
  }
  found.forEach((r) => {
    const label = document.createElement("label");
    const on = run.foundPick === r.url;
    label.className = "market-option" + (on ? " selected" : "");
    label.innerHTML = `<input type="radio" name="found-pick" value="${escapeHtml(r.url)}" ${on ? "checked" : ""}>
      <span class="market-name"><a href="${escapeHtml(r.url)}" target="_blank" rel="noopener" title="${escapeHtml(r.title || r.host)}">${escapeHtml(clip(r.title || r.host, 110))}</a>
      <span class="option-caption"><span class="host-chip">${escapeHtml(r.host)}</span>${foundMarketCaption(r)}${r.snippet ? escapeHtml(clip(r.snippet, 150)) : ""}</span></span>`;
    label.querySelector("input").addEventListener("change", () => {
      run.foundPick = r.url;
      list.querySelectorAll(".market-option").forEach((el) => el.classList.remove("selected"));
      label.classList.add("selected");
      updateReportsControls();
      saveCompetitorChoice();
    });
    list.appendChild(label);
  });
}

function renderReportsPanel() {
  const run = state.run;
  // While /step1 (orient + market tiering) is in flight the run has no token yet: the merged
  // screen shows only its spinner, and the summary card + report tabs appear with the answer.
  const starting = !!run && run.stage === "pending";
  document.getElementById("reports-start-spinner").hidden = !starting;
  const body = document.getElementById("reports-body");
  body.hidden = starting || !run || !run.token;
  if (!run || !run.token) return;
  ensureReportState(run);
  renderMarketSummary();
  renderReportsTabs();
  renderReportsPickers();
  for (const kind of REPORT_KINDS) {
    const sheet = run.sheets[kind];
    const fetching = run.stage === "reports_pending" && run.fetching === kind;
    document.getElementById(`reports-${kind}-spinner`).hidden = !fetching;
    const el = document.getElementById(`reports-${kind}-factsheet`);
    el.hidden = !sheet;
    if (sheet) {
      renderFactSheet(el, sheet.factSheet, {
        kind, editable: true, warnings: sheet.warnings, report: sheet.report, confirmed: sheet.confirmed,
        onSave: (edits) => saveFactSheetEdits(kind, edits),
      });
    }
  }
  updateReportsControls();
}

// ---------------------------------------------------------------- render: evidence panel (Step 2: the web search from the confirmed facts)
function formatDuration(totalSeconds) {
  const s = Math.round(Number(totalSeconds) || 0);
  return s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`;
}

// ---------------------------------------------------------------- shared fact sheet panel (Reports tabs and the Evidence step)
// renderFactSheet(container, factSheet, { kind, editable, warnings, report, confirmed, onSave })
//   kind      "cmi" | "competitor": a competitor sheet shows the source's ORIGINAL value beside the ADJUSTED one (3-5%) the article uses
//   editable  shows the Edit button; the whole sheet then switches to edit mode and EVERY value (filled or missing) can be changed.
//             Save calls onSave(edits) (edits in the shapes POST /reports/confirm documents) and awaits it.
//   warnings  strings shown in a warning box above the sheet
//   report    {name, url} the sheet was read from
//   confirmed true shows a "confirmed" badge
// Every fact is listed with its source; a fact the report did not give is shown as "not found in the report". The editor's own
// values are marked "edited by editor" with the agent's reading kept beside them. Edit state lives on the container (container._fs),
// so a re-render of the page never loses an edit in progress.
const FS_HEADLINES = [["size", "Market size", "year"], ["forecast", "Forecast", "year"], ["cagr", "Growth rate (CAGR)", "period"]];
const FS_STATEMENTS = [["us", "U.S. market"], ["drivers", "Drivers"], ["opportunities", "Opportunities"], ["segment_drivers", "Segment drivers"]];
const FS_GAP = `<span class="fs-gap">not found in the report</span>`;
// A sheet the editor builds themselves has no report behind it: an empty part is simply not given yet.
const fsGap = (fs) => (fs && fs.built_by_editor ? `<span class="fs-gap">not added</span>` : FS_GAP);
const FS_LEAD_BASIS = { stated: "stated by the source", derived: "worked out from its figures", editor: "set by the editor" };

function fsSourceHtml(fs, entry) {
  if (entry && entry.source) {
    return entry.url ? `<a href="${escapeHtml(entry.url)}" target="_blank" rel="noopener">${escapeHtml(entry.source)}</a>` : escapeHtml(entry.source);
  }
  const link = (src) => {
    const name = src.kind === "cmi" ? "CMI report" : src.name;
    return src.url ? `<a href="${escapeHtml(src.url)}" target="_blank" rel="noopener">${escapeHtml(name)}</a>` : escapeHtml(name);
  };
  const sources = fs.sources || [];
  if (sources.length) return sources.map(link).join(" + ");
  if (fs.built_by_editor) return "your own figures";
  return fs.report_mode === "external" ? escapeHtml((fs.external || {}).name || "competitor report") : "CMI report";
}

// What the report itself states for a figure that was moved to the article's forecast period.
function fsReportStates(e) {
  return `Report states: ${escapeHtml(e.report_value || "")}${e.report_when ? ` (${escapeHtml(e.report_when)})` : ""}`;
}

function factSheetViewHtml(fs, kind, compact = false) {
  const competitor = kind === "competitor" && !fs.built_by_editor;   // an own sheet has no original to compare with
  const cols = competitor ? 4 : 3;
  const base = fsSourceHtml(fs, null);
  // One table per section: the section title band first (the darkest surface), then the
  // column-header row a step lighter, then the body rows (subtle zebra). Each table sits in its
  // own .fs-block so the bands follow the rounded corners and the tables never stick together.
  const COLS_HEAD = `<tr class="fs-cols"><th>Fact</th>${competitor ? "<th>Original (competitor)</th>" : ""}`
    + `<th>${competitor ? "Adjusted (used in the article)" : "Value"}</th><th>Source</th></tr>`;
  const blocks = [];
  let rows = [];
  let zebra = 0;
  const block = (title) => {
    if (!rows.length) return;
    blocks.push(`<div class="fs-block"><table class="fs-table${competitor ? " fs-table-competitor" : ""}">`
      + `<thead><tr class="fs-band"><th colspan="${cols}">${escapeHtml(title)}</th></tr>${COLS_HEAD}</thead>`
      + `<tbody>${rows.join("")}</tbody></table></div>`);
    rows = [];
    zebra = 0;
  };
  const row = (label, used, original, source, cls = "") => {
    zebra++;
    return `<tr class="fs-row${zebra % 2 === 0 ? " fs-row-alt" : ""}${cls ? ` ${cls}` : ""}"><th scope="row">${label}</th>`
      + `${competitor ? `<td class="fs-orig">${original || "&mdash;"}</td>` : ""}`
      + `<td class="fs-used">${used}</td><td class="fs-source">${source}</td></tr>`;
  };
  const gapRow = (label) => row(escapeHtml(label), fsGap(fs), "", "", "fs-gap-row");
  const badge = (e) => (e && e.edited_by_editor ? ' <span class="fs-badge">edited by editor</span>' : "");
  const agent = (text) => (text ? `<div class="fs-agent">Agent read: ${escapeHtml(text)}</div>` : "");
  const quote = (q) => (q ? `<div class="fs-quote">&ldquo;${escapeHtml(q)}&rdquo;</div>` : "");
  const dated = (e) => (e && e.historical ? ' <span class="fs-note">(dated)</span>' : "");

  for (const [key, label, whenLabel] of FS_HEADLINES) {
    const e = fs[key];
    if (!e || !e.value) { rows.push(gapRow(label)); continue; }
    const when = e.when ? ` <span class="option-caption">(${whenLabel} ${escapeHtml(e.when)})</span>` : "";
    const agentValue = e.agent_value ? `${e.agent_value}${e.agent_when ? ` (${e.agent_when})` : ""}` : "";
    const origWhen = e.rolled ? (e.report_when ? ` <span class="option-caption">(${whenLabel} ${escapeHtml(e.report_when)})</span>` : "") : when;
    const states = !competitor && e.rolled && (key !== "cagr" || e.value !== e.report_value || e.when !== e.report_when) ? fsReportStates(e) : "";
    rows.push(row(label, `<strong>${escapeHtml(e.value)}</strong>${when}${badge(e)}${e.stale ? ' <span class="fs-note">(older figure)</span>' : ""}${states ? `<div class="fs-agent">${states}</div>` : ""}${agent(agentValue)}`,
      e.original_value ? `${escapeHtml(e.original_value)}${origWhen}` : "", fsSourceHtml(fs, e)));
  }
  if (fs.figure_source) {
    const f = fs.figure_source;
    rows.push(row("Figures filled from an outside page", `<strong>${escapeHtml((f.figures || []).join(", "))}</strong>`, "",
      `<a href="${escapeHtml(f.url)}" target="_blank" rel="noopener">${escapeHtml(f.name)}</a>`));
  }
  block("Headline figures");

  const segs = compact ? [] : (fs.segments || []);
  if (!segs.length && !compact) rows.push(gapRow("Segmentation"));
  for (const seg of segs) {
    const was = seg.agent_original ? `<div class="fs-agent">Agent read this split as: ${escapeHtml(seg.agent_original.type)} (${escapeHtml((seg.agent_original.items || []).join(", "))})</div>` : "";
    rows.push(`<tr class="fs-subsection"><th colspan="${cols}">${escapeHtml(seg.type)}${badge(seg)}${was}</th></tr>`);
    const figs = seg.figures || {};
    for (const name of seg.items || []) {
      const f = figs[name];
      const lead = !!seg.dominant && seg.dominant.name === name;
      rows.push(row(escapeHtml(name) + (lead ? ' <span class="fs-badge fs-badge-lead">leading category</span>' : ""),
        (f ? `<strong>${escapeHtml(f.figure)}</strong>` : '<span class="fs-note">no figure stated</span>') + badge(f) + agent(f && f.agent_figure)
          + (lead ? `<div class="fs-agent">${escapeHtml(FS_LEAD_BASIS[seg.dominant.basis] || "")}</div>${quote(seg.dominant.quote)}` : ""),
        f && f.original_figure ? escapeHtml(f.original_figure) : "", base));
    }
    if (!seg.dominant) rows.push(gapRow(`Leading category (${seg.type})`));
  }
  block("Segmentation");

  for (const [k, label] of compact ? [] : [["leader", "Leading region"], ["fastest", "Fastest-growing region"]]) {
    const r = (fs.regions || {})[k];
    if (!r) { rows.push(gapRow(label)); continue; }
    const was = r.agent_value ? `${r.agent_value.name}${r.agent_value.basis ? ` (${r.agent_value.basis})` : ""}` : "";
    rows.push(row(label, `<strong>${escapeHtml(r.name)}</strong>${r.basis ? ` <span class="option-caption">(${escapeHtml(r.basis)})</span>` : ""}${dated(r)}${badge(r)}${agent(was)}${quote(r.quote)}`, "", base));
  }
  block("Regions");

  for (const [key, title] of FS_STATEMENTS) {
    if (compact && key !== "drivers") continue;
    const items = fs[key] || [];
    if (!items.length) { rows.push(gapRow(title)); block(title); continue; }
    items.forEach((e, i) => rows.push(row(String(i + 1),
      `${escapeHtml(e.text)}${key === "segment_drivers" && e.name ? ` <span class="option-caption">(${escapeHtml(e.name)}, ${escapeHtml(e.split)})</span>` : ""}${dated(e)}${badge(e)}${agent(e.agent_text)}${quote(e.quote)}`,
      e.original_text ? escapeHtml(e.original_text) : "", base)));
    block(title);
  }

  if (!compact) {
    if ((fs.players || []).length) {
      rows.push(row("Players", `<strong>${escapeHtml(fs.players.join(", "))}</strong>${fs.agent_players ? agent(fs.agent_players.join(", ")) : ""}`, "", base));
    } else {
      rows.push(gapRow("Key players"));
    }
    block("Key players");
  }

  const removed = (fs.editor_removed || []).map((r) => `<li>${escapeHtml(r.text)} <span class="option-caption">(${escapeHtml(r.kind)})</span></li>`).join("");
  return `<div class="fs-tables">${blocks.join("")}</div>`
    + (competitor ? `<p class="field-hint fs-variance-note">Competitor figures are moved by 3-5%; the article uses the adjusted value. The competitor's own value is shown beside each. Values you edit yourself are used as entered, never adjusted.</p>` : "")
    + (removed ? `<div class="fs-removed"><strong>Removed by the editor</strong><ul class="plain-list">${removed}</ul></div>` : "");
}

// The edit form works on a draft in the shapes POST /reports/confirm takes, so Save sends the draft nearly as it is.
function buildFactSheetDraft(fs) {
  const val = (e) => ({ value: (e && e.value) || "", when: (e && e.when) || "" });
  const list = (arr, extra = []) => (arr || []).map((e) => ({ id: e.id, text: e.text, ...Object.fromEntries(extra.map((k) => [k, e[k] || ""])) }));
  const region = (r) => ({ name: (r && r.name) || "", basis: (r && r.basis) || "" });
  return {
    size: val(fs.size), forecast: val(fs.forecast), cagr: val(fs.cagr),
    regions: { leader: region((fs.regions || {}).leader), fastest: region((fs.regions || {}).fastest) },
    segments: (fs.segments || []).map((g) => ({
      id: g.id, type: g.type,
      items: (g.items || []).map((n) => ({ name: n, figure: ((g.figures || {})[n] || {}).figure || "" })),
      leadIdx: g.dominant ? (g.items || []).indexOf(g.dominant.name) : -1,
    })),
    us: list(fs.us), drivers: list(fs.drivers), opportunities: list(fs.opportunities), segment_drivers: list(fs.segment_drivers, ["split", "name"]),
    players: [...(fs.players || [])],
    ...(fs.built_by_editor ? { market: fs.market_name || "" } : {}),
  };
}

function draftToEdits(d) {
  const texts = (arr) => arr.map(({ id, text, split, name }) => ({ id, text, ...(split !== undefined ? { split, name } : {}) }));
  return {
    size: { ...d.size }, forecast: { ...d.forecast }, cagr: { ...d.cagr },
    regions: { leader: { ...d.regions.leader }, fastest: { ...d.regions.fastest } },
    segments: d.segments.map((g) => ({
      id: g.id, type: g.type, items: g.items.map((i) => ({ name: i.name, figure: i.figure })),
      dominant: g.leadIdx >= 0 && g.items[g.leadIdx] ? g.items[g.leadIdx].name : "",
    })),
    us: texts(d.us), drivers: texts(d.drivers), opportunities: texts(d.opportunities), segment_drivers: texts(d.segment_drivers),
    players: [...d.players],
    ...(d.market !== undefined ? { market_name: d.market } : {}),
  };
}

function factSheetEditHtml(d, fs, kind, compact = false) {
  const inp = (path, value, placeholder) =>
    `<input type="text" class="text-input fs-input" data-path="${path}" value="${escapeHtml(value || "")}" placeholder="${escapeHtml(placeholder || "")}">`;
  const btn = (act, label, attrs = "", cls = "btn btn-secondary btn-small") => `<button type="button" class="${cls}" data-act="${act}" ${attrs}>${label}</button>`;
  const x = (act, attrs) => `<button type="button" class="report-url-remove fs-remove" data-act="${act}" ${attrs} title="Remove">&times;</button>`;
  const gapHint = fs && fs.built_by_editor ? "enter it here" : "not found in the report: enter it here";
  const out = [];

  if (d.market !== undefined) {
    // an own sheet: the editor names the market; the evidence search and the article use this name
    out.push(`<section class="fs-edit-group"><h4>Market</h4><div class="fs-edit-row"><label class="fs-edit-label">Market name</label>`
      + `${inp("market", d.market, "e.g. Direct Mail Retargeting Market")}</div>`
      + `<div class="fs-hint">The evidence search and the article use this name. Write it the way the market is commonly called.</div></section>`);
  }
  out.push(`<section class="fs-edit-group"><h4>Headline figures</h4>`);
  for (const [key, label, whenLabel] of FS_HEADLINES) {
    const e = fs[key];
    const note = kind === "competitor" && e && e.original_value ? `<div class="fs-hint">Competitor original: ${escapeHtml(e.original_value)} &middot; adjusted: ${escapeHtml(e.value)}</div>` : "";
    const states = kind !== "competitor" && e && e.rolled && (key !== "cagr" || e.value !== e.report_value || e.when !== e.report_when)
      ? `<div class="fs-hint">${fsReportStates(e)}</div>` : "";
    out.push(`<div class="fs-edit-row"><label class="fs-edit-label">${label}</label>${inp(`${key}.value`, d[key].value, gapHint)}${inp(`${key}.when`, d[key].when, whenLabel)}</div>${note}${states}`);
  }
  out.push(`</section>`);
  if (!compact) out.push(`<section class="fs-edit-group"><h4>Segmentation</h4>`);
  (compact ? [] : d.segments).forEach((g, i) => {
    out.push(`<div class="fs-edit-card"><div class="fs-edit-row">${inp(`segments.${i}.type`, g.type, "Split name, e.g. By Type")}${x("remove-seg", `data-i="${i}"`)}</div>`);
    g.items.forEach((it, j) => {
      out.push(`<div class="fs-edit-row"><input type="radio" class="fs-lead" name="fs-lead-${i}" data-lead="${i}" value="${j}" ${g.leadIdx === j ? "checked" : ""} title="Leading category">`
        + `${inp(`segments.${i}.items.${j}.name`, it.name, "Category")}${inp(`segments.${i}.items.${j}.figure`, it.figure, "Share or amount (optional)")}${x("remove-cat", `data-i="${i}" data-j="${j}"`)}</div>`);
      const was = kind === "competitor" ? (((fs.segments || []).find((s) => s.id === g.id) || {}).figures || {})[it.name] : null;
      if (was && was.original_figure) out.push(`<div class="fs-hint">Competitor original: ${escapeHtml(was.original_figure)} &middot; adjusted: ${escapeHtml(was.figure)}</div>`);
    });
    out.push(`<div class="btn-row">${btn("add-cat", "Add a category", `data-i="${i}"`)}${btn("no-lead", "No leading category", `data-i="${i}"`)}</div></div>`);
  });
  if (!compact) {
    out.push(`<div class="btn-row">${btn("add-seg", "Add a segment split")}</div></section><section class="fs-edit-group"><h4>Regions</h4>`);
    for (const [k, label] of [["leader", "Leading region"], ["fastest", "Fastest-growing region"]]) {
      out.push(`<div class="fs-edit-row"><label class="fs-edit-label">${label}</label>${inp(`regions.${k}.name`, d.regions[k].name, gapHint)}${inp(`regions.${k}.basis`, d.regions[k].basis, "Basis (a year, a share, a reason)")}</div>`);
    }
    out.push(`</section>`);
  }
  for (const [key, title] of FS_STATEMENTS) {
    if (compact && key !== "drivers") continue;
    out.push(`<section class="fs-edit-group"><h4>${title}</h4>`);
    d[key].forEach((e, i) => {
      out.push(`<div class="fs-edit-row">${inp(`${key}.${i}.text`, e.text, "Statement")}`
        + (key === "segment_drivers" ? `${inp(`${key}.${i}.split`, e.split, "Split")}${inp(`${key}.${i}.name`, e.name, "Category")}` : "")
        + `${x("remove-item", `data-key="${key}" data-i="${i}"`)}</div>`);
      const was = kind === "competitor" ? (fs[key] || []).find((s) => s.id === e.id) : null;
      if (was && was.original_text) out.push(`<div class="fs-hint">Competitor original: ${escapeHtml(was.original_text)}</div>`);
    });
    if (!d[key].length) out.push(`<p class="fs-note">${fsGap(fs)}</p>`);
    out.push(`<div class="btn-row">${btn("add-item", "Add one", `data-key="${key}"`)}</div></section>`);
  }
  if (!compact) {
    out.push(`<section class="fs-edit-group"><h4>Key players</h4>`);
    d.players.forEach((name, i) => out.push(`<div class="fs-edit-row">${inp(`players.${i}`, name, "Company")}${x("remove-player", `data-i="${i}"`)}</div>`));
    if (!d.players.length) out.push(`<p class="fs-note">${fsGap(fs)}</p>`);
    out.push(`<div class="btn-row">${btn("add-player", "Add a company")}</div></section>`);
  }
  return `<div class="fs-edit">${out.join("")}</div>`;
}

function fsSetPath(draft, path, value) {
  const keys = path.split(".");
  const last = keys.pop();
  const target = keys.reduce((o, k) => o[k], draft);
  target[last] = value;
}

function fsAct(container, act, el) {
  const st = container._fs;
  const d = st.draft;
  const i = Number(el.dataset.i);
  const j = Number(el.dataset.j);
  if (act === "edit") { st.draft = buildFactSheetDraft(st.fs); st.editing = true; }
  else if (act === "cancel") { st.editing = false; st.draft = null; }
  else if (act === "save") { fsSave(container); return; }
  else if (act === "add-seg") d.segments.push({ id: undefined, type: "", items: [{ name: "", figure: "" }, { name: "", figure: "" }], leadIdx: -1 });
  else if (act === "remove-seg") d.segments.splice(i, 1);
  else if (act === "add-cat") d.segments[i].items.push({ name: "", figure: "" });
  else if (act === "remove-cat") {
    const g = d.segments[i];
    g.items.splice(j, 1);
    g.leadIdx = g.leadIdx === j ? -1 : g.leadIdx > j ? g.leadIdx - 1 : g.leadIdx;
  } else if (act === "no-lead") d.segments[i].leadIdx = -1;
  else if (act === "add-item") d[el.dataset.key].push({ id: undefined, text: "", ...(el.dataset.key === "segment_drivers" ? { split: "", name: "" } : {}) });
  else if (act === "remove-item") d[el.dataset.key].splice(i, 1);
  else if (act === "add-player") d.players.push("");
  else if (act === "remove-player") d.players.splice(i, 1);
  fsRender(container);
}

async function fsSave(container) {
  const st = container._fs;
  st.saving = true;
  fsRender(container);
  try {
    let edits = draftToEdits(st.draft);
    if (st.opts.compact) {
      const { size, forecast, cagr, drivers } = edits;
      edits = { size, forecast, cagr, drivers };
    }
    await st.opts.onSave(edits);
    st.editing = false;
    st.draft = null;
  } catch (e) {
    showError(st.opts.errorLabel || "Market & Reports (save the fact sheet edits)", e);
  }
  st.saving = false;
  fsRender(container);
}

function bindFactSheetEvents(container) {
  container.addEventListener("input", (e) => {
    const path = e.target.dataset && e.target.dataset.path;
    if (path && container._fs.draft) fsSetPath(container._fs.draft, path, e.target.value);
  });
  container.addEventListener("change", (e) => {
    if (e.target.dataset && e.target.dataset.lead !== undefined && container._fs.draft) {
      container._fs.draft.segments[Number(e.target.dataset.lead)].leadIdx = Number(e.target.value);
    }
  });
  container.addEventListener("click", (e) => {
    const el = e.target.closest("[data-act]");
    if (el && container.contains(el) && !el.disabled) fsAct(container, el.dataset.act, el);
  });
}

function fsRender(container) {
  const st = container._fs;
  const { fs, opts } = st;
  const kind = opts.kind || "cmi";
  const label = opts.title || (kind === "competitor" ? "Competitor fact sheet" : "CMI fact sheet");
  const tools = !opts.editable ? ""
    : st.editing
      ? `<button type="button" class="btn btn-primary btn-small" data-act="save" ${st.saving ? "disabled" : ""}><i data-lucide="check"></i> ${st.saving ? "Saving…" : "Save changes"}</button>`
        + `<button type="button" class="btn btn-ghost btn-small" data-act="cancel" ${st.saving ? "disabled" : ""}>Cancel</button>`
      : `<button type="button" class="btn btn-secondary btn-small" data-act="edit"><i data-lucide="pencil"></i> Edit</button>`;
  const warnings = (opts.warnings || []).length
    ? `<div class="warning-box"><p class="warning-box-title"><i data-lucide="alert-triangle"></i> <span>Please verify before continuing</span></p>`
      + `<div class="warning-box-list">${opts.warnings.map((w) => `<p>${escapeHtml(w)}</p>`).join("")}</div></div>` : "";
  // An outside report may cover a related market that stands in for the picked one (report.covers_market, from report.host).
  const covers = opts.report && opts.report.covers_market && opts.report.covers_market !== opts.report.name ? opts.report.covers_market : "";
  const readFrom = !opts.report ? ""
    : fs && fs.built_by_editor ? `your own figures for ${escapeHtml(opts.report.name)} (no report)`
    : covers ? `${escapeHtml(covers)} report${opts.report.host ? ` (${escapeHtml(opts.report.host)})` : ""}, standing in for ${escapeHtml(opts.report.name)}`
    : opts.report.url ? `<a href="${escapeHtml(opts.report.url)}" target="_blank" rel="noopener">${escapeHtml(opts.report.name)}</a>${opts.report.host ? ` (${escapeHtml(opts.report.host)})` : ""}`
    : `${escapeHtml(opts.report.name)}${opts.report.host ? ` (${escapeHtml(opts.report.host)})` : ""}`;
  const report = readFrom ? `<p class="fs-report">Read from: ${readFrom}</p>` : "";
  container.innerHTML = `${warnings}<div class="fs-toolbar"><div class="fs-title">${label}`
    + `${opts.confirmed ? ' <span class="fs-badge fs-badge-ok">confirmed</span>' : ""}</div><div class="fs-tools">${tools}</div></div>${report}`
    + (st.editing
      ? `<p class="field-hint">${fs && fs.built_by_editor ? "Add the figures and facts you have for this market." : "Change any value, or fill one the report did not give."} What you enter is used exactly as typed (never adjusted) and marked as yours; the agent's reading stays on record.</p>${factSheetEditHtml(st.draft, fs, kind, !!opts.compact)}`
      : factSheetViewHtml(fs, kind, !!opts.compact));
  iconify();
}

function renderFactSheet(container, fs, opts = {}) {
  if (!container._fs) {
    container._fs = { editing: false, draft: null, saving: false, fs: null, opts: {} };
    bindFactSheetEvents(container);
  }
  const st = container._fs;
  if (st.fs !== fs) { st.editing = false; st.draft = null; }   // a newly fetched or saved sheet ends any edit in progress
  st.fs = fs;
  st.opts = opts;
  fsRender(container);
}

function isFactSheetEditing(kind) {
  const el = document.getElementById(`reports-${kind}-factsheet`);
  return !!(el && el._fs && el._fs.editing);
}

// One evidence result per row: title link, then kind, date and source, then a short snippet.
function hitListHtml(hits) {
  return hits.map((h) => {
    let host = "web";
    try { host = new URL(h.url).hostname.replace(/^www\./, ""); } catch { /* keep "web" */ }
    const kind = h.is_news ? "News" : "Web";
    const date = h.date ? h.date.slice(0, 10) : "undated";
    const snippet = (h.snippet || "").trim();
    return `<li><a href="${escapeHtml(h.url)}" target="_blank" rel="noopener">${escapeHtml(h.title)}</a>`
      + ` <span class="option-caption">${kind} &middot; ${escapeHtml(date)} &middot; ${escapeHtml(h.source || host)}</span>`
      + (snippet ? `<span class="option-caption">${escapeHtml(snippet.length > 220 ? snippet.slice(0, 220) + "…" : snippet)}</span>` : "")
      + `</li>`;
  }).join("");
}

const STEP2_STAGE_LABELS = {
  "Fetch CMI reports and fact sheets": "Reading the CMI report",
  "Outside reports": "Reading the competitor report",
  "Headline figures from web": "Looking up the market's headline figures",
  "Keyword research": "Finding what people type into search",
  "Search demand": "Finding the questions people ask most",
  "Client check": "Reading each client's own site",
  "Publisher points": "Reading the article's own points",
  "Plan market search queries": "Planning the evidence searches",
  "Evidence prep call": "Writing the questions, article points and evidence searches",
  "Market web search": "Searching the web for evidence",
};

// One poll serves both long steps: the Reports fetch (list under the tabs) and the Evidence search (list in its own panel).
const PROGRESS_LISTS = { reports_pending: "reports-live", search_pending: "step2-live" };
let progressPoll = null;
function stopProgressPoll() {
  if (progressPoll) { clearTimeout(progressPoll); progressPoll = null; }
  Object.values(PROGRESS_LISTS).forEach((id) => {
    const live = document.getElementById(id);
    if (live) live.hidden = true;
  });
}

function renderStepProgress(stage, p) {
  const row = (name, cls) => `<li class="${cls}">${cls === "done" ? "&#10003; " : "&hellip; "}${escapeHtml(STEP2_STAGE_LABELS[name] || name)}</li>`;
  const live = document.getElementById(PROGRESS_LISTS[stage]);
  live.innerHTML = (p.done || []).map((n) => row(n, "done")).concat((p.active || []).map((n) => row(n, "active"))).join("");
  live.hidden = !live.innerHTML;
}

function pollStepProgress() {
  if (progressPoll) return;   // already polling: a re-render must not stack timers
  const run = state.run;
  const stage = run.stage;
  const tick = async () => {
    progressPoll = null;
    if (!state.run || state.run !== run || run.stage !== stage) return;
    try {
      const data = await fetch(`${API_BASE}/step2/progress?run_token=${encodeURIComponent(run.token)}`).then((r) => r.json());
      if (state.run === run && run.stage === stage) renderStepProgress(stage, data);
    } catch { /* keep polling */ }
    if (state.run === run && run.stage === stage) progressPoll = setTimeout(tick, 2000);
  };
  progressPoll = setTimeout(tick, 1000);
}

function syncProgressPoll() {
  const stage = state.run ? state.run.stage : null;
  if (PROGRESS_LISTS[stage]) pollStepProgress(); else stopProgressPoll();
}

// The Evidence step's sections: labels for the hit chips and the fact groups, and the fewest facts a section should have (the
// server sends its own minimums with Step 3; these cover a reloaded run).
const SECTION_HIT_LABEL = { trends: "Trends", subsegment: "Sub-segments", us: "U.S.", key_players: "Key players", market: "General market" };
const SECTION_MIN = { trends: 6, subsegment: 1, us: 2, key_players: 3 };
function sectionHeading(key) {
  const [head, name] = [key.split(":")[0], key.includes(":") ? key.slice(key.indexOf(":") + 1) : ""];
  return head === "subsegment" ? `Sub-segment: ${name}` : (SECTION_HIT_LABEL[head] || head);
}

// ---------------------------------------------------------------- Topics step (topics chain only)
async function saveTopicSheetEdits(edits) {
  const run = state.run;
  const data = await apiPost("/reports/confirm", { run_token: run.token, fact_sheet_edits: edits });
  run.factSheet = data.fact_sheet || run.factSheet;
  saveRunPointer();
  render();
}

async function runTopics(refresh) {
  const run = state.run;
  if (_runBusy() || !run) return;
  const prev = run.stage;
  run.stage = "topics_pending";
  render();
  try {
    const T = await apiPost("/topics", { run_token: run.token, refresh: !!refresh });
    run.topics = T;
    if (T.fact_sheet) run.factSheet = T.fact_sheet;
    run.factSheetWarnings = T.fact_sheet_warnings || [];
    if (T.report_mode) run.reportMode = T.report_mode;
    run.topicsConfirmed = true;
    run.stage = "topics_done";
  } catch (e) {
    showError("Step 1 · MSTs (find topics)", e);
    run.stage = prev === "topics_pending" ? (run.chain_mode === "topics" ? "orient_done" : "reports_ready") : prev;
  }
  saveRunPointer();
  render();
}

function cmiSuggestions(run) {
  const out = [];
  const seen = new Set();
  [run.cmiMatch, ...(run.candidates || [])].forEach((c) => {
    if (c && c.news_id != null && !seen.has(c.news_id) && out.length < 5) { seen.add(c.news_id); out.push(c); }
  });
  return out;
}

async function chooseCmi(useCmi) {
  const run = state.run;
  if (_runBusy() || !run) return;
  const pastedUrl = (run.cmiUrl || "").trim();
  if (useCmi && run.cmiPick == null && !pastedUrl) return;
  const prev = run.stage;
  run.stage = "topics_pending";
  render();
  try {
    const d = await apiPost("/topics/cmi", useCmi
      ? { run_token: run.token, use_cmi: true, report_id: pastedUrl ? null : run.cmiPick, report_url: pastedUrl, market: "" }
      : { run_token: run.token, use_cmi: false, report_id: null, market: (run.marketInput || "").trim() });
    run.cmiDecision = d.cmi_decision;
    run.report = d.report;
    run.reportMode = d.report_mode;
    run.topicsMarket = d.market;
  } catch (e) {
    showError("Step 1 · MSTs (CMI report choice)", e);
    run.stage = prev;
    saveRunPointer();
    render();
    return;
  }
  run.topics = null; run.topicsConfirmed = false;
  run.stage = prev;          // runTopics sets its own pending stage
  await runTopics(false);
}

document.getElementById("topics-cmi-yes-btn").addEventListener("click", () => chooseCmi(true));
document.getElementById("topics-cmi-no-btn").addEventListener("click", () => chooseCmi(false));

function updateNoBtnLabel() {
  const run = state.run;
  const noBtn = document.getElementById("topics-cmi-no-btn");
  if (!run || !run.token) { noBtn.disabled = true; return; }
  const shown = (run.marketInput || "").trim() || run.ownMarket || "";
  noBtn.textContent = `Proceed without CMI report (market: ${shown || "agent's market"})`;
  noBtn.disabled = run.stage === "topics_pending" || !shown;
}

let _marketCheckTimer = null;
let _marketCheckSeq = 0;
let _marketCheckLast = null;

async function checkMarketName() {
  const el = document.getElementById("topics-market-check");
  const run = state.run;
  const name = run ? (run.marketInput || "").trim() : "";
  const seq = ++_marketCheckSeq;
  if (!run || !run.token || !name) { _marketCheckLast = null; el.hidden = true; el.textContent = ""; return; }
  let d = null;
  try { d = await apiPost("/market/check", { run_token: run.token, market: name }); } catch (e) { d = null; }
  if (seq !== _marketCheckSeq) return;   // a newer request owns the hint
  _marketCheckLast = name;
  if (!d || d.real === null || d.real === undefined) { el.hidden = true; el.textContent = ""; return; }
  el.hidden = false;
  if (d.real) { el.textContent = `✓ ${d.firms} research firms publish this market.`; return; }
  const sugg = d.suggestions || [];
  el.innerHTML = `⚠ No research firm publishes a report under this name, so the agent may find no topics for it.${sugg.length ? " Real markets close to it:" : ""}`
    + (sugg.length ? "<div>" + sugg.map((s, i) => `<button type="button" class="market-check-chip" data-i="${i}">${escapeHtml(s.name)} (${s.firms})</button>`).join("") + "</div>" : "");
  el.querySelectorAll(".market-check-chip").forEach((b) => b.addEventListener("click", () => {
    const pick = sugg[Number(b.dataset.i)];
    if (!pick || !state.run) return;
    state.run.marketInput = pick.name;
    document.getElementById("topics-market-input").value = pick.name;
    saveRunPointer();
    updateNoBtnLabel();
    checkMarketName();
  }));
}

document.getElementById("topics-market-input").addEventListener("input", (e) => {
  if (!state.run) return;
  state.run.marketInput = e.target.value;
  saveRunPointer();
  updateNoBtnLabel();
  clearTimeout(_marketCheckTimer);
  _marketCheckTimer = setTimeout(checkMarketName, 600);
});
document.getElementById("topics-cmi-url-input").addEventListener("input", (e) => {
  if (!state.run) return;
  state.run.cmiUrl = e.target.value;
  saveRunPointer();
  renderTopicsPanel();
});
document.getElementById("topics-market-input").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  e.preventDefault();
  if (!document.getElementById("topics-cmi-no-btn").disabled) chooseCmi(false);
});
document.getElementById("topics-continue-btn").addEventListener("click", async () => {
  const run = state.run;
  if (_runBusy() || !run || !run.topics || !run.topics.result) return;
  const fsEl = document.getElementById("topics-factsheet");
  if (fsEl && fsEl._fs && fsEl._fs.editing) {
    showError("Step 1 · MSTs", new Error("Save or cancel your edits to the market facts first."));
    return;
  }
  run.topicsConfirmed = true;
  run.stage = "topics_done";
  await runEvidence(run.cmiDecision || "cmi");
});


function renderTopicsPanel() {
  const run = state.run;
  const spinner = document.getElementById("topics-spinner");
  const T = run && run.topics;
  const R = T && T.result;
  const busy = !!run && run.stage === "topics_pending";
  spinner.hidden = !(busy || run?.stage === "pending");
  const yesBtn = document.getElementById("topics-cmi-yes-btn");
  const noBtn = document.getElementById("topics-cmi-no-btn");
  const listEl = document.getElementById("topics-cmi-list");
  const currentEl = document.getElementById("topics-cmi-current");
  const marketInput = document.getElementById("topics-market-input");
  const urlInput = document.getElementById("topics-cmi-url-input");
  if (run && run.token) {
    if (run.cmiUrl === undefined) run.cmiUrl = "";
    if (document.activeElement !== urlInput) urlInput.value = run.cmiUrl;
    urlInput.disabled = busy;
    if (run.cmiPick === undefined) run.cmiPick = run.cmiMatch ? run.cmiMatch.news_id : null;
    const sugg = cmiSuggestions(run);
    listEl.innerHTML = sugg.length
      ? sugg.map((s) => `<label class="cmi-option-card${run.cmiPick === s.news_id ? " checked" : ""}"><input type="radio" name="topics-cmi" value="${s.news_id}" ${run.cmiPick === s.news_id ? "checked" : ""} ${busy ? "disabled" : ""}> <span class="cmi-option-name"><a href="${escapeHtml(s.url || "")}" target="_blank" rel="noopener">${escapeHtml(s.keyword || "")}</a></span>${run.cmiMatch && run.cmiMatch.news_id === s.news_id ? '<span class="cmi-option-badge">Exact match</span>' : ""}</label>`).join("")
      : `<p class="market-empty">No CMI report suggestions for this market.</p>`;
    listEl.querySelectorAll('input[name="topics-cmi"]').forEach((input) => {
      input.addEventListener("change", () => { run.cmiPick = Number(input.value); saveRunPointer(); renderTopicsPanel(); });
    });
    const picked = sugg.find((s) => s.news_id === run.cmiPick);
    currentEl.textContent = run.cmiDecision === "cmi" ? "Using the CMI report " + (run.topicsMarket || (picked ? picked.keyword : "")) + "."
      : run.cmiDecision === "none" ? `Proceeding without a CMI report (market: ${run.topicsMarket || run.ownMarket || ""}).`
      : "";
    yesBtn.hidden = !sugg.length && !(run.cmiUrl || "").trim();
    yesBtn.disabled = busy || (run.cmiPick == null && !(run.cmiUrl || "").trim());
    if (run.marketInput === undefined) run.marketInput = run.ownMarket || "";
    if (document.activeElement !== marketInput) marketInput.value = run.marketInput;
    marketInput.disabled = busy;
    updateNoBtnLabel();
    if (!busy && (run.marketInput || "").trim() !== _marketCheckLast) { clearTimeout(_marketCheckTimer); checkMarketName(); }
  } else {
    marketInput.value = "";
    marketInput.disabled = true;
    urlInput.value = "";
    urlInput.disabled = true;
    listEl.innerHTML = "";
    currentEl.textContent = "";
    yesBtn.hidden = true;
    noBtn.disabled = true;
  }
  document.getElementById("topics-chosen").hidden = !(run && R && !busy);
  const chosenEl = document.getElementById("topics-chosen-list");
  if (run && R && !busy) {
    const byId = new Map((R.topics || []).map((t) => [t.id, t]));
    const chosen = (T.pick || []).map((id) => byId.get(id)).filter(Boolean);
    chosenEl.innerHTML = chosen.length
      ? chosen.map((t) => `<div class="topic-card"><div class="topic-head"><div class="topic-head-text"><div class="topic-title">${escapeHtml(t.topic)}</div>${t.analyst_question ? `<p class="topic-question">${escapeHtml(t.analyst_question)}</p>` : ""}</div></div></div>`).join("")
      : `<p class="market-empty">The agent found no market-research topics for this market: the searches people make about it are personal (finding a provider, filing a claim) or about something else. Try a broader or better-known market name.</p>`;
    const fsBlock = document.getElementById("topics-factsheet-block");
    fsBlock.hidden = !run.factSheet;
    if (run.factSheet) renderFactSheet(document.getElementById("topics-factsheet"), run.factSheet, { kind: run.cmiDecision === "none" ? "competitor" : "cmi", editable: true, compact: true, title: "Market facts", warnings: run.factSheetWarnings || [], report: run.cmiDecision === "cmi" ? run.report : null, onSave: saveTopicSheetEdits, errorLabel: "Step 1 · MSTs (save the market facts)" });
  } else {
    chosenEl.innerHTML = "";
    document.getElementById("topics-factsheet-block").hidden = true;
  }
  document.getElementById("topics-continue").hidden = !(run && ["topics_ready", "topics_done"].includes(run.stage));
}

function renderEvidencePanel() {
  const spinner = document.getElementById("step2-spinner");
  const content = document.getElementById("step2-content");
  if (!state.run || !["search_pending", "search_done", "select_pending", "select_done", "write_pending", "write_done", "finalized"].includes(state.run.stage)) {
    spinner.hidden = true; content.hidden = true;
    return;
  }

  const reading = state.run.stage === "search_pending";
  spinner.hidden = !reading;
  content.hidden = reading;
  if (reading) return;

  // Report-source warnings (e.g. when the agent had to find the report itself on the internet):
  // the very first thing on this screen, above the confirmed report and the fact sheet, so the
  // editor reads them before any figure.
  const warnings = state.run.warnings || [];
  const warnBox = document.getElementById("step2-warnings");
  warnBox.hidden = warnings.length === 0;
  document.getElementById("step2-warnings-list").innerHTML =
    warnings.map((w) => `<p>${escapeHtml(w)}</p>`).join("");
  const clientList = state.run.clients || [];
  document.getElementById("step2-clients-card").hidden = clientList.length === 0;
  document.getElementById("step2-clients-list").innerHTML = clientCheckHtml(clientList);

  const report = state.run.report;
  document.getElementById("step2-report-label").textContent =
    state.run.reportMode && state.run.reportMode !== "cmi" ? "Market (no CMI report)" : "Confirmed CMI report";
  const link = document.getElementById("step2-report-link");
  if (report) {
    link.textContent = report.name;
    if (report.url) link.href = report.url; else link.removeAttribute("href");
  }

  const hits = state.run.hits || [];
  document.getElementById("step2-hits-count").textContent = hits.length;
  const subs = state.run.subsegments || [];
  const sectionHits = state.run.sectionHits || {};
  const topicMode = state.run.chain_mode === "topics";
  const topicCounts = (state.run.topics && state.run.topics.evidence_counts) || {};
  const sectionLabels = document.querySelectorAll("#step2-sections-block .kv-label");
  const sectionHint = document.querySelector("#step2-sections-block .field-hint");
  if (sectionLabels.length > 1 && sectionHint) {
    if (topicMode) {
      sectionLabels[0].textContent = "Picked topics";
      sectionHint.textContent = "Several searches ran per picked topic; the number is how many results were kept.";
    }
    sectionLabels[1].hidden = topicMode;
    document.getElementById("step2-section-hits").hidden = topicMode;
  }
  if (topicMode) {
    document.getElementById("step2-sections-block").hidden = false;
    document.getElementById("step2-subsegments").innerHTML = Object.entries(topicCounts).length
      ? Object.entries(topicCounts).map(([id, n]) => `<li><strong>${escapeHtml(topicNameById(id))}</strong> <span class="option-caption">${escapeHtml(String(n))} result${n === 1 ? "" : "s"}</span></li>`).join("")
      : `<li class="empty-note">No topic results yet.</li>`;
  } else {
  document.getElementById("step2-sections-block").hidden = !subs.length && !Object.keys(sectionHits).length;
  document.getElementById("step2-subsegments").innerHTML = subs.length
    ? subs.map((s) => `<li><strong>${escapeHtml(s.name)}</strong> <span class="option-caption">${escapeHtml(s.split)}</span></li>`).join("")
    : `<li class="empty-note">The report names no segment split, so there is no sub-segment to search.</li>`;
  document.getElementById("step2-section-hits").innerHTML = Object.entries(sectionHits).map(([k, n]) =>
    `<span class="section-chip">${escapeHtml(SECTION_HIT_LABEL[k] || k)} <strong>${n}</strong></span>`).join("");
  }
  const timings = state.run.timings;
  document.getElementById("step2-timing").hidden = !timings;
  document.getElementById("step2-timing-stages").hidden = !timings;
  if (timings) {
    document.getElementById("step2-timing-total").textContent = `Evidence collected in ${formatDuration(timings.total_s)} (stages overlap, so they do not add up to the total).`;
    document.getElementById("step2-timing-stages").innerHTML = (timings.stages || []).map((s) =>
      `<li>${escapeHtml(s.name)} — ${formatDuration(s.seconds)} <span class="field-hint">(started at +${formatDuration(s.start_s)})</span></li>`
    ).join("");
  }
  document.getElementById("step2-hits").innerHTML = hits.length
    ? hitListHtml(hits)
    : `<li class="empty-note">No results survived filtering for this market (too old, off-topic, or the search returned nothing). You can still continue — the writer will rely on the CMI report alone.</li>`;

  const claimList = (state.run.orient && state.run.orient.claims_to_back) || [];
  const claimHits = state.run.claimHits || {};
  document.getElementById("step2-claims-block").hidden = claimList.length === 0;
  document.getElementById("step2-claim-hits").innerHTML = claimList.map((c) => {
    const pages = claimHits[c.id] || [];
    const pageLis = pages.length
      ? pages.map((h) => {
          let host = h.source || "web";
          return `<span class="option-caption"><a href="${escapeHtml(h.url)}" target="_blank" rel="noopener">${escapeHtml(h.title)}</a> &middot; ${escapeHtml(host)}</span>`;
        }).join("")
      : `<span class="option-caption">No usable page found for this claim.</span>`;
    return `<li><strong>${escapeHtml(c.id)}</strong> ${escapeHtml(c.claim)}${pageLis}</li>`;
  }).join("");

  const sectionLabel = { report_context: "Market overview", trends: "Market trends", segmentation: "Segmentation", country_us: "U.S. market analysis", key_players: "Key players" };
  const subheadingQuestions = (state.run.questions && state.run.questions.subheading_questions) || [];
  document.getElementById("step2-questions-block").hidden = subheadingQuestions.length === 0;
  document.getElementById("step2-questions").innerHTML = subheadingQuestions.map((q) => `
    <li><strong>${escapeHtml(sectionLabel[q.section] || q.section)}</strong> section — ${escapeHtml(q.question)}</li>
  `).join("");

  // Market-first chain (restructure plan §3.11): the built fact sheet — with gaps highlighted and
  // the source of every figure — and the most-searched questions. The old chain never sends these
  // keys, so both blocks stay hidden on an old run.
  if (state.run.chain_mode === "topics") {
    const fsT = state.run.factSheet;
    const hasFact = !!fsT && ["size", "forecast", "cagr"].some((k) => fsT[k] && fsT[k].value) || !!fsT && (!!(fsT.drivers || []).length);
    document.getElementById("step2-factsheet-block").hidden = !hasFact;
    if (hasFact) renderFactSheet(document.getElementById("step2-factsheet"), fsT, { kind: state.run.cmiDecision === "none" ? "competitor" : "cmi", editable: false, compact: true, title: "Market facts", report: state.run.cmiDecision === "cmi" ? report : null });
  } else {
    const factSheet = state.run.cmiDecision === "none" ? null : state.run.factSheet;
    document.getElementById("step2-factsheet-block").hidden = !factSheet;
    if (factSheet) renderFactSheet(document.getElementById("step2-factsheet"), factSheet, { kind: state.run.activeKind || "cmi", editable: false, report });
  }

  // How the keywords were found: the real phrases people type, and the keyword forms in the order they will be offered to the planner.
  const kw = (state.run.demand && state.run.demand.keyword_research) || null;
  document.getElementById("step2-keywords-block").hidden = !kw;
  if (kw) {
    const sourceLabel = { search: "typed in searches", "ranking pages": "used by the pages that rank", standard: "standard keyword" };
    document.getElementById("step2-keywords-method").textContent = kw.method || "";
    document.getElementById("step2-keywords-pool").innerHTML = (kw.pool || []).slice(0, 10).map((r) =>
      `<li><strong>${escapeHtml(r.key)}</strong> <span class="option-caption">${escapeHtml(sourceLabel[r.source] || r.source)} &middot; fits the ${escapeHtml(r.section.replace("_", " "))} section</span></li>`).join("");
    const phrases = (kw.suggestions || []).slice(0, 12);
    document.getElementById("step2-keywords-phrases").innerHTML = phrases.length
      ? phrases.map((s) => `<li>${escapeHtml(s.query)} <span class="option-caption">${(s.engines || []).length > 1 ? "both Google and Bing" : escapeHtml(((s.engines || [])[0] || "search").replace(/^./, (c) => c.toUpperCase()))}</span></li>`).join("")
      : `<li class="empty-note">The search boxes returned nothing for this market, so the standard keyword forms are used.</li>`;
  }

  const msqs = (state.run.demand && state.run.demand.questions) || [];
  document.getElementById("step2-msqs-block").hidden = msqs.length === 0;
  const answerableLabel = { size: "size", growth: "growth", trends: "trend", drivers: "drivers",
    technology_impact: "technology", segments: "segments", region: "region", us: "U.S.", players: "players",
    outlook: "outlook", opportunities: "opportunities" };
  document.getElementById("step2-msqs").innerHTML = msqs.map((q) => {
    // answerable appears only once Step 3 ran mark_answerability; before that the badge says so.
    const badge = typeof q.answerable === "boolean"
      ? (q.answerable
          ? `<span class="msq-badge">answerable</span>`
          : `<span class="msq-badge" title="No fact in the fact sheet and no selected evidence can answer this kind of question. It can never become a heading, and the FAQ never invents one.">not answerable</span>`)
      : `<span class="msq-badge" title="Checked once Step 3 has finished deciding which facts are usable.">answerability checked in Step 3</span>`;
    return `<li><strong>${escapeHtml(q.question)}</strong> <span class="option-caption">${escapeHtml(answerableLabel[q.intent] || q.intent)} &middot; could head the ${escapeHtml(sectionLabel[q.section] || q.section)} section</span>${badge}</li>`;
  }).join("");

  const isSearchDone = state.run.stage === "search_done";
  document.getElementById("step2-confirm-block").hidden = !isSearchDone;
}

// A topic's display name from the topics payload ("kp" is the fixed Key players topic, "why" the Growth drivers topic,
// "geo" the major-countries section and "geo1".."geo4" its per-country searches).
function topicNameById(id) {
  if (id === "kp") return "Key players";
  if (id === "why") return "Growth drivers";
  if (id === "geo") return "Major countries";
  if (/^geo\d+$/.test(String(id))) {
    const country = ((state.run && state.run.topics && state.run.topics.geo_countries) || {})[id];
    return country ? `Country: ${country}` : "Country search";
  }
  const list = (state.run && state.run.topics && state.run.topics.result && state.run.topics.result.topics) || [];
  const t = list.find((x) => String(x.id) === String(id));
  return (t && (t.name || t.title || t.topic)) || String(id);
}

// ---------------------------------------------------------------- render: step3 panel (fetch market report facts)
function renderStep3Panel() {
  const spinner = document.getElementById("step3-spinner");
  const content = document.getElementById("step3-content");
  if (!state.run || !["select_pending", "select_done", "write_pending", "write_done", "finalized"].includes(state.run.stage)) {
    spinner.hidden = true; content.hidden = true; return;
  }

  const pending = state.run.stage === "select_pending";
  spinner.hidden = !pending;
  content.hidden = pending;
  if (pending) return;

  const dropped = state.run.droppedTopics || [];
  const backups = state.run.backupTopics || [];
  const backupPick = state.run.backupPick || [];
  document.getElementById("step3-backup-block").hidden = dropped.length === 0;
  document.getElementById("step3-dropped-note").textContent = `No facts were found for ${dropped.map((t) => `"${t.topic}"`).join(", ")}, so ${dropped.length === 1 ? "it is" : "they are"} left out of the post. Tick a backup topic to search instead (CMI does not cover these, and fewer than 3 rival firms cover them fully).`;
  document.getElementById("step3-backup-list").innerHTML = backups.length
    ? backups.map((b) => `<label class="option-row"><input type="checkbox" data-backup-id="${escapeHtml(String(b.id))}" ${backupPick.includes(String(b.id)) || backupPick.includes(b.id) ? "checked" : ""}> ${escapeHtml(b.topic)} <span class="option-caption">rival firms: ${escapeHtml(String(b.rivals_full))} full, ${escapeHtml(String(b.rivals_partial))} partial</span></label>`).join("")
    : `<p class="empty-note">No backup topics left for this market.</p>`;
  document.getElementById("step3-backup-btn").disabled = backupPick.length === 0;

  const report = state.run.report;
  // With no CMI report the figures come from competitor reports (moved a few percent) and the article names none of them.
  const outside = !!state.run.reportMode && state.run.reportMode !== "cmi";
  document.getElementById("step3-report-label").textContent = outside ? "Market (no CMI report)" : "CMI report used by the writer";
  document.getElementById("step3-report-hint").textContent = outside
    ? "The writer takes market sizing, segmentation and trend language from the competitor reports you chose (their figures are adjusted by a few percent). The article names no report and links none."
    : "The writer draws market sizing, segmentation and trend language directly from this report.";
  const link = document.getElementById("step3-report-link");
  if (report) {
    link.textContent = report.name;
    if (report.url) link.href = report.url; else link.removeAttribute("href");
  }
  const reportTextEl = document.getElementById("step3-report-text");
  reportTextEl.innerHTML = report && report.text
    ? report.text.split(/\n+/).filter((p) => p.trim()).map((p) => `<p>${escapeHtml(p)}</p>`).join("")
    : `<p class="empty-note">No report text available.</p>`;

  const evidenceList = document.getElementById("step3-evidence");
  const facts = (state.run.selection && state.run.selection.evidence) || [];
  const hits = state.run.hits || [];
  const useForLabel = { trends: "Trend", us: "U.S. market", players: "Key player", context: "Context" };
  const factLi = (e, withTag) => {
    const idx = parseInt(String(e.id || "").replace(/\D/g, ""), 10) - 1;
    const hit = hits[idx];
    let sourceLabel = "web";
    if (hit) {
      sourceLabel = hit.source || (() => { try { return new URL(hit.url).hostname.replace(/^www\./, ""); } catch { return "web"; } })();
    }
    const tag = (e.use_for_all && e.use_for_all.length ? e.use_for_all : [e.use_for])
      .map((t) => useForLabel[t] || "Context").join(" + ");
    const sourceEl = hit && hit.url
      ? `<a href="${escapeHtml(hit.url)}" target="_blank" rel="noopener">${escapeHtml(sourceLabel)}</a>`
      : escapeHtml(sourceLabel);
    return `<li>${escapeHtml(e.fact)} <span class="option-caption">${withTag ? escapeHtml(tag) + " &middot; " : ""}source: ${sourceEl}</span></li>`;
  };
  // Market-first chain: every fact sits in exactly one section; show them grouped, with the count and a "thin" badge below the minimum.
  const topicFacts = state.run.selection?.mode === "topics";
  document.getElementById("step3-confirm-btn").disabled = topicFacts && facts.length === 0;
  const topicFactLi = (e) => `<li>${e.country ? `<strong>${escapeHtml(e.country)}:</strong> ` : ""}${escapeHtml(e.text)} <span class="option-caption">source: ${e.url ? `<a href="${escapeHtml(e.url)}" target="_blank" rel="noopener">${escapeHtml(e.source || "web")}</a>` : escapeHtml(e.source || "web")}${e.date ? ` &middot; ${escapeHtml(e.date)}` : ""}</span>${e.passage ? `<details class="fact-passage"><summary>source paragraph${e.title ? ` — ${escapeHtml(e.title)}` : ""}</summary><p>${escapeHtml(e.passage)}</p></details>` : ""}</li>`;
  const sectionCounts = topicFacts ? {} : (state.run.sectionCounts || {});
  const grouped = topicFacts || Object.keys(sectionCounts).length > 0;
  let topicGroupsHtml = "";
  if (topicFacts) {
    const order = [];
    facts.forEach((e) => { if (!order.includes(e.topic)) order.push(e.topic); });
    topicGroupsHtml = order.map((tid) => {
      const mine = facts.filter((e) => e.topic === tid);
      return `<div class="evidence-group"><h4 class="evidence-group-title">${escapeHtml(topicNameById(tid))} <span class="section-chip">${mine.length}</span></h4><ul class="plain-list">${mine.map(topicFactLi).join("")}</ul></div>`;
    }).join("") || `<p class="empty-note">No supporting web facts survived review for the picked topics. You can still continue.</p>`;
  }
  document.getElementById("step3-sections").innerHTML = topicFacts ? topicGroupsHtml : grouped ? Object.entries(sectionCounts).map(([key, n]) => {
    const [head, name] = [key.split(":")[0], key.includes(":") ? key.slice(key.indexOf(":") + 1) : ""];
    const mine = facts.filter((e) => (head === "subsegment" ? e.section === "subsegment" && e.subsegment === name : e.section === head));
    const min = (state.run.sectionMinimums || {})[key] ?? SECTION_MIN[head] ?? 0;
    const thin = n < min;
    return `<div class="evidence-group"><h4 class="evidence-group-title">${escapeHtml(sectionHeading(key))} <span class="section-chip">${n}</span>`
      + (thin ? ` <span class="msq-badge thin-badge" title="Fewer than ${min} fact(s) found; the section leans on the report's own facts.">thin</span>` : "")
      + `</h4><ul class="plain-list">`
      + (mine.length ? mine.map((e) => factLi(e, false)).join("") : `<li class="empty-note">No fact found for this section.</li>`)
      + `</ul></div>`;
  }).join("") : "";
  evidenceList.hidden = grouped;
  evidenceList.innerHTML = grouped ? "" : facts.length
    ? facts.map((e) => factLi(e, true)).join("")
    : `<li class="empty-note">No supporting web facts survived review — the writer will rely on the confirmed CMI report alone. You can still continue.</li>`;

  const claimsForBacking = (state.run.orient && state.run.orient.claims_to_back) || [];
  const backing = (state.run.selection && state.run.selection.claim_backing) || [];
  const stanceLabel = { supports: "Supports", qualifies: "Qualifies", contradicts: "Contradicts" };
  document.getElementById("step3-claims-block").hidden = topicFacts || claimsForBacking.length === 0;
  document.getElementById("step3-claim-backing").innerHTML = claimsForBacking.map((c) => {
    const items = backing.filter((b) => b.claim_id === c.id);
    const body = items.length
      ? items.map((b) => {
          const src = b.url
            ? `<a href="${escapeHtml(b.url)}" target="_blank" rel="noopener">${escapeHtml(b.source || "web")}</a>`
            : escapeHtml(b.source || "web");
          return `<span class="option-caption"><strong>${escapeHtml(stanceLabel[b.stance] || b.stance)}:</strong> ${escapeHtml(b.fact)} &middot; source: ${src}</span>`;
        }).join("")
      : `<span class="option-caption">No outside backing found. The writer will soften this claim or drop it.</span>`;
    return `<li><strong>${escapeHtml(c.id)}</strong> ${escapeHtml(c.claim)}${body}</li>`;
  }).join("");

  const subheadingQuestions = (state.run.questions && state.run.questions.subheading_questions) || [];
  const questionBacking = (state.run.selection && state.run.selection.question_backing) || [];
  document.getElementById("step3-questions-block").hidden = topicFacts || subheadingQuestions.length === 0;
  document.getElementById("step3-question-backing").innerHTML = subheadingQuestions.map((q) => {
    const items = questionBacking.filter((b) => b.question_id === q.id);
    const body = items.length
      ? items.map((b) => {
          const src = b.url
            ? `<a href="${escapeHtml(b.url)}" target="_blank" rel="noopener">${escapeHtml(b.source || "web")}</a>`
            : escapeHtml(b.source || "web");
          return `<span class="option-caption">${escapeHtml(b.fact)} &middot; source: ${src}</span>`;
        }).join("")
      : `<span class="option-caption">No outside source found — answered from the CMI report/article content only.</span>`;
    return `<li><strong>${escapeHtml(q.question)}</strong>${body}</li>`;
  }).join("");

  // Long-tail keywords: generated at Step 2 (reused from Step 1's orient guess when the confirmed
  // market matched it, regenerated otherwise), handed to the writer in Step 4. This screen shows
  // the pool the writer will pick from — intent cluster and reader intent per phrase — so a human
  // can sanity-check what will be woven into the draft before it is written. Nothing is editable
  // here by design: an untouched pool is what the writer's caps (at most 3, skip-if-no-fit) are for.
  const longtails = state.run.longtails || [];
  const longtailIntentLabel = {
    commercial_review: "Commercial / review",
    niche_b2b: "Niche / B2B",
    research_b2b: "Research / B2B",
    commercial_pricing: "Commercial / pricing",
    vendor_comparison: "Vendor comparison",
  };
  document.getElementById("step3-longtails-block").hidden = topicFacts || longtails.length === 0;
  document.getElementById("step3-longtails").innerHTML = longtails.map((t) => {
    const intent = longtailIntentLabel[t.intent] || t.intent;
    const why = t.why ? ` &middot; ${escapeHtml(t.why)}` : "";
    return `<li><strong>${escapeHtml(t.keyword)}</strong> <span class="option-caption">${escapeHtml(intent)}${why}</span></li>`;
  }).join("");

  // Exact tally of what the selector kept, so "how many did the LLM find useful" never has to be counted by eye.
  const claimsBacked = new Set(backing.map((b) => b.claim_id)).size;
  const countParts = [`<strong>${facts.length}</strong> of ${hits.length} gathered market items judged useful`];
  if (claimsForBacking.length) {
    countParts.push(`<strong>${backing.length}</strong> backing source${backing.length === 1 ? "" : "s"} chosen, covering ${claimsBacked} of ${claimsForBacking.length} claim${claimsForBacking.length === 1 ? "" : "s"}`);
  }
  document.getElementById("step3-counts").innerHTML = countParts.join(" &middot; ");

  const isSelectDone = state.run.stage === "select_done";
  document.getElementById("step3-confirm-block").hidden = !isSelectDone;
  document.getElementById("step3-done-note").hidden = isSelectDone;
}

// ---------------------------------------------------------------- render: step4 panel (write)
function renderStep4Panel() {
  const spinner = document.getElementById("step4-spinner");
  const content = document.getElementById("step4-content");
  if (!state.run || !["write_pending", "write_done", "finalized"].includes(state.run.stage)) {
    spinner.hidden = true; content.hidden = true; return;
  }

  const pending = state.run.stage === "write_pending";
  spinner.hidden = !pending;
  content.hidden = pending;
  if (pending) return;

  document.getElementById("step4-title").textContent = state.run.title || "";
  document.getElementById("step4-sections").innerHTML = renderSections(state.run.sections || []);
  const step4Clients = state.run.clients || [];
  document.getElementById("step4-clients-card").hidden = step4Clients.length === 0;
  document.getElementById("step4-clients-list").innerHTML = clientCheckHtml(step4Clients);

  // Once finalized, this step4 tab becomes read-only history — Finish/Cancel no longer apply,
  // and regenerating from here on is done via final-regenerate-btn on the final page instead.
  const isFinalized = state.run.stage === "finalized";
  document.getElementById("step4-confirm-btn").hidden = isFinalized;
  document.getElementById("step4-regenerate-btn").hidden = isFinalized;
  document.getElementById("step4-cancel-btn").hidden = isFinalized;
}

// Each paragraph arrives as [{text, url}] segments (the backend already spliced in the
// sponsor's original links and the CMI report citation) — render real <a> tags, same as
// the original-article preview, so a reviewer never has to leave this screen to check a link.
function renderSegments(segments) {
  return (segments || [])
    .map((seg) => (seg.url ? `<a href="${escapeHtml(seg.url)}" target="_blank" rel="noopener">${escapeHtml(seg.text)}</a>` : escapeHtml(seg.text)))
    .join("");
}

// A paragraph can be a lead-in sentence followed by "\n- " bulleted lines (trends, segmentation —
// see docx_io.py's _split_bullet_lines, the source of truth for this convention) instead of plain
// prose, in the SAME segments array the backend already sent (the CMI-link splitting in
// main.py:_segment_dicts only breaks on the link token, so a "\n" inside a segment's own text
// survives untouched). Splits that one segments array into (leadSegments, [bulletSegments, ...])
// by cutting each segment's text at its own "\n" boundaries and re-tagging which output line each
// slice landed on — a segment whose url carries into a bullet (e.g. a link embedded in a bullet
// line) stays attached to the right line, not just the first one.
const _BULLET_LINE_RE = /^-\s+/;

function _splitBulletSegments(segments) {
  const full = (segments || []).map((s) => s.text).join("");
  if (!full.includes("\n- ") && !_BULLET_LINE_RE.test(full)) return null;
  const lines = [];
  let current = [];
  for (const seg of segments || []) {
    const parts = seg.text.split("\n");
    parts.forEach((part, i) => {
      if (i > 0) { lines.push(current); current = []; }
      // kw (the backend's keyword-highlight label) must travel with the piece: dropping it here made every
      // keyword mark inside a bulleted paragraph disappear while the legend still counted it.
      if (part) current.push({ text: part, url: seg.url, kw: seg.kw });
    });
  }
  lines.push(current);
  const lead = lines[0] || [];
  const bullets = lines.slice(1)
    .map((line) => {
      if (!line.length) return null;
      const first = { ...line[0], text: line[0].text.replace(_BULLET_LINE_RE, "") };
      return [first, ...line.slice(1)];
    })
    .filter((line) => line && line.some((s) => s.text.trim()));
  return bullets.length ? { lead, bullets } : null;
}

// Shared by the plain and highlighted renderers: `renderInline(segments)` turns one line's
// segments into inline HTML (escaping/highlighting is the caller's job), this just decides
// whether a paragraph becomes <p> or <p>+<ul><li>.
// A trend's own heading travels as a paragraph starting with "### " (the backend's subheads.SUBHEAD_PREFIX).
const SUBHEAD_PREFIX = "### ";
function _renderParagraph(segments, renderInline) {
  const first = (segments && segments[0] && segments[0].text) || "";
  if (first.startsWith(SUBHEAD_PREFIX)) {
    const text = segments.map((s) => s.text).join("").slice(SUBHEAD_PREFIX.length);
    return `<h5 class="trend-head">${escapeHtml(text)}</h5>`;
  }
  const split = _splitBulletSegments(segments);
  if (!split) return `<p>${renderInline(segments)}</p>`;
  const leadHtml = split.lead.some((s) => s.text.trim()) ? `<p>${renderInline(split.lead)}</p>` : "";
  const items = split.bullets.map((line) => `<li>${renderInline(line)}</li>`).join("");
  return `${leadHtml}<ul>${items}</ul>`;
}

function renderSections(sections) {
  return sections.map((s) => {
    const heading = s.heading ? `<h4>${escapeHtml(s.heading)}</h4>` : "";
    const paras = (s.paragraphs || []).map((p) => _renderParagraph(p, renderSegments)).join("");
    return heading + paras;
  }).join("");
}

// ---------------------------------------------------------------- keyword/evidence highlighting (final panel only)
//
// Highlighting runs on the PLAIN text of each segment, before it becomes HTML — splitting a
// string already containing <a> tags would risk matching inside tag attributes or breaking the
// markup. Each segment's text is cut into alternating plain/highlighted runs first, THEN each run
// is escaped and wrapped, so escaping and highlighting never fight each other.

// Finds every non-overlapping, case-insensitive occurrence of `phrase` in `text` and returns
// [{start, end}, ...] in the text's own coordinates — used to merge matches from several
// matchers (primary, each secondary keyword, each evidence paragraph) into one pass per segment.
function _findMatches(text, phrase) {
  if (!phrase) return [];
  const hay = text.toLowerCase();
  const needle = phrase.toLowerCase();
  const out = [];
  let from = 0;
  while (true) {
    const i = hay.indexOf(needle, from);
    if (i < 0) break;
    out.push({ start: i, end: i + needle.length });
    from = i + needle.length;
  }
  return out;
}

// Merges matches from multiple phrases/classes into disjoint, priority-ordered spans: earlier
// entries in `matchers` win on overlap (primary keyword is checked before secondary, so a
// secondary keyword that happens to be a substring of the primary phrase never steals its span).
function _highlightRuns(text, matchers) {
  const taken = new Array(text.length).fill(null);
  for (const { phrase, cls, title } of matchers) {
    // One mark object per MATCH (not per character) — _highlightRuns below merges consecutive
    // positions into a single <mark> only when they share the exact same object reference, so
    // creating a fresh object per character here would silently defeat that merge and wrap every
    // character in its own tag.
    for (const { start, end } of _findMatches(text, phrase)) {
      let free = true;
      for (let i = start; i < end; i++) if (taken[i]) { free = false; break; }
      if (!free) continue;
      const mark = { cls, title };
      for (let i = start; i < end; i++) taken[i] = mark;
    }
  }
  const runs = [];
  let i = 0;
  while (i < text.length) {
    const mark = taken[i];
    let j = i + 1;
    while (j < text.length && taken[j] === mark) j++;
    runs.push({ text: text.slice(i, j), mark });
    i = j;
  }
  return runs;
}

function _renderHighlightedText(text, matchers) {
  if (!matchers.length) return escapeHtml(text);
  return _highlightRuns(text, matchers).map((run) => {
    const safe = escapeHtml(run.text);
    if (!run.mark) return safe;
    const titleAttr = run.mark.title ? ` title="${escapeHtml(run.mark.title)}"` : "";
    return `<mark class="${run.mark.cls}"${titleAttr}>${safe}</mark>`;
  }).join("");
}

// Maps a segment's server-assigned "kw" label (checks.find_keyword_spans ran concept-matching
// there, not a literal phrase search — see main.py's _apply_keyword_spans) to its highlight class.
const _KW_LABEL_CLASS = { primary: "hl-primary", secondary: "hl-secondary", longtail: "hl-longtail", tertiary: "hl-tertiary" };
const _KW_LABEL_TITLE = { primary: "Primary keyword", secondary: "Secondary keyword", longtail: "Long-tail keyword", tertiary: "Related term" };

function renderSegmentsHighlighted(segments, matchers) {
  return (segments || [])
    .map((seg) => {
      // A segment already labeled by the backend is rendered as its own single mark — no
      // client-side phrase search needed (and none would work: the matched words may be a
      // reworded form of the keyword, not the literal phrase).
      const inner = seg.kw
        ? `<mark class="${_KW_LABEL_CLASS[seg.kw] || ""}" title="${escapeHtml(_KW_LABEL_TITLE[seg.kw] || "")}">${escapeHtml(seg.text)}</mark>`
        : _renderHighlightedText(seg.text, matchers);
      return seg.url
        ? `<a href="${escapeHtml(seg.url)}" target="_blank" rel="noopener">${inner}</a>`
        : inner;
    })
    .join("");
}

// Builds the matcher list for one run's result: one matcher per cited evidence paragraph.
// Primary/secondary keywords are NOT included here — they arrive pre-highlighted per segment
// (seg.kw, set server-side by main.py's _apply_keyword_spans using the same concept-matching
// algorithm the pipeline itself judges keyword usage with) since a client-side literal-phrase
// search would miss almost every real use once a keyword has been naturally reworded. Matching
// the evidence FACT text isn't possible (WRITE paraphrases it), so citations instead highlight
// whichever paragraph the model itself reported using that evidence in (see pipeline.run_write's
// evidence_citations, verified server-side against the real draft before being sent here).
function _buildHighlightMatchers(result) {
  const matchers = [];
  for (const c of result.evidence_citations || []) {
    if (c.paragraph) matchers.push({ phrase: c.paragraph, cls: "hl-evidence", title: c.fact ? `Evidence ${c.id}: ${c.fact}` : `Evidence ${c.id}` });
  }
  return matchers;
}

// Canvas: marks a rendered paragraph with its target (JSON in data-target). A plain <p> carries the
// attribute itself and is selectable word by word; a bullet list or sub-heading is wrapped in a block
// that can be double-click edited but not highlighted (its shown text is not the stored text).
function _canvasTag(html, target) {
  const attr = `data-target="${JSON.stringify(target).replace(/"/g, "&quot;")}"`;
  if (html.startsWith("<p>") && !html.includes("<ul>")) return `<p ${attr}>${html.slice(3)}`;
  return `<div class="canvas-block" ${attr} data-nosel="1">${html}</div>`;
}

function renderSectionsHighlighted(sections, result, canvas = false) {
  const matchers = _buildHighlightMatchers(result);
  const msqHeadings = new Set((result.msq_headings || []).map((h) => h.trim().toLowerCase()));
  return sections.map((s, si) => {
    // A heading the plan built from a Most Searched Question carries a small tag — the reader sees
    // which headings are also real search phrases at a glance (§3.11 final view).
    const isMsq = s.heading && msqHeadings.has(s.heading.trim().toLowerCase())
      ? `<span class="msq-badge" title="This heading is one of the article's Most Searched Questions.">MSQ</span>`
      : "";
    const heading = s.heading ? `<h4>${escapeHtml(s.heading)}${isMsq}</h4>` : "";
    const paras = (s.paragraphs || [])
      .map((p, pi) => {
        const html = _renderParagraph(p, (segs) => renderSegmentsHighlighted(segs, matchers));
        return canvas ? _canvasTag(html, { kind: "body", section: si, paragraph: pi }) : html;
      })
      .join("");
    return heading + paras;
  }).join("");
}

// Counts actual occurrences for the legend — independent of which spans "won" an overlap above,
// so the legend's numbers always reflect genuine keyword presence in the text, not rendering
// priority. Evidence count is simply how many citations came back from the backend.
function _countOccurrences(sections, phrase) {
  if (!phrase) return 0;
  const full = (sections || []).flatMap((s) => s.paragraphs || []).map((p) => (p || []).map((seg) => seg.text).join("")).join("\n");
  return _findMatches(full.toLowerCase(), phrase.toLowerCase()).length;
}

// ---------------------------------------------------------------- shared result rendering
function faqHtml(faq, canvas = false) {
  return faq.map((qa, k) => `
    <div class="faq-item">
      <p class="faq-question"><strong>${escapeHtml(qa.question)}</strong>${qa.intent
        ? `<span class="faq-intent" title="Every FAQ entry here is a Most Searched Question from the search-demand pass, answered from the article's own facts.">MSQ &middot; ${escapeHtml(qa.intent)}</span>` : ""}</p>
      <p class="faq-answer"${canvas ? ` data-target="${JSON.stringify({ kind: "faq", index: k }).replace(/"/g, "&quot;")}"` : ""}>${escapeHtml(qa.answer)}</p>
    </div>
  `).join("");
}

// The legend's count text for one result's keyword_counts. Tertiary (related) terms exist only on the
// market-first chain, so that row stays hidden when no terms were ever sent.
function keywordLegend(result) {
  const counts = result.keyword_counts || {};
  const sum = (o) => Object.values(o || {}).reduce((total, n) => total + n, 0);
  const tertiaryTerms = result.tertiary_terms || [];
  const longtails = result.long_tail_keywords || [];
  return {
    primary: `(${counts.primary || 0}x)`,
    secondary: `(${sum(counts.secondary)}x, ${Object.keys(counts.secondary || {}).length}/${(result.secondary_keywords || []).length} used)`,
    tertiary: tertiaryTerms.length ? `(${sum(counts.tertiary)}x, ${Object.keys(counts.tertiary || {}).length}/${tertiaryTerms.length} used)` : "",
    longtail: `(${sum(counts.longtail)}x, ${Object.keys(counts.longtail || {}).length}/${longtails.length} used)`,
    hasTertiary: tertiaryTerms.length > 0,
    hasLongtail: longtails.length > 0,
  };
}

// ---------------------------------------------------------------- render: final panel
function renderFinalPanel() {
  const spinner = document.getElementById("final-spinner");
  const content = document.getElementById("final-content");

  // write_pending is included here too: the regenerate button on this page drives the run
  // through /step4 again before /finalize, and both legs should read as one continuous spinner
  // rather than flashing the stale draft back in between the two requests.
  const finalizing = state.run && (state.run.stage === "finalize_pending" || state.run.stage === "write_pending");
  spinner.hidden = !finalizing;
  content.hidden = finalizing || !state.result;
  if (finalizing || !state.result) return;

  const result = state.result;
  if (recheckEls.forResult !== result) { // a new draft makes an earlier recheck stale
    recheckEls.forResult = result;
    recheckEls.result.hidden = true;
    recheckEls.fileName.textContent = "";
  }
  const passed = result.checks.filter((c) => c.passed).length;
  document.getElementById("final-checks-passed").textContent = `${passed} / ${result.checks.length}`;
  document.getElementById("final-report-name").textContent = result.report.name;

  const titleEl = document.getElementById("final-title");
  titleEl.textContent = result.title;
  titleEl.dataset.target = JSON.stringify({ kind: "title" });
  document.getElementById("final-caption").innerHTML =
    `Revised from: <em>${escapeHtml(state.article.title)}</em> &middot; Report: <a href="${result.report.url}" target="_blank" rel="noopener">${escapeHtml(result.report.name)}</a>`;

  document.getElementById("final-article").innerHTML = renderSectionsHighlighted(result.sections, result, true);

  const faq = result.faq || [];
  document.getElementById("final-faq-block").hidden = faq.length === 0;
  document.getElementById("final-faq-hint").textContent =
    `Generated from the finished article and the ${state.run.reportMode && state.run.reportMode !== "cmi" ? "fact sheet" : "CMI report"} — outside the article's word limit, appended after the conclusion in the downloaded .docx.`;
  document.getElementById("final-faq").innerHTML = faqHtml(faq, true);

  // The legend's numbers come from the backend's own highlighting pass (result.keyword_counts, filled by the
  // same spans that produce the marks in the text) so they always match what is highlighted. A literal phrase
  // search here cannot: it misses every secondary keyword the writer reordered or split across a sentence.
  const legend = keywordLegend(result);
  document.getElementById("legend-tertiary").hidden = !legend.hasTertiary;
  document.getElementById("legend-count-tertiary").textContent = legend.tertiary;
  document.getElementById("legend-longtail").hidden = !legend.hasLongtail;
  document.getElementById("legend-count-primary").textContent = legend.primary;
  document.getElementById("legend-count-secondary").textContent = legend.secondary;
  document.getElementById("legend-count-longtail").textContent = legend.longtail;
  document.getElementById("legend-count-evidence").textContent =
    `(${(result.evidence_citations || []).length})`;

  const checklist = document.getElementById("final-checklist");
  checklist.innerHTML = result.checks.map((c) => `
    <li><i data-lucide="${c.passed ? "check" : "x"}" class="${c.passed ? "pass" : "fail"}"></i>
    <span>${escapeHtml(c.name)}${c.detail ? " — " + escapeHtml(c.detail) : ""}</span></li>
  `).join("");

  const downloadBtn = document.getElementById("final-download-btn");
  downloadBtn.onclick = async () => {
    // fetch instead of navigating, so an error never replaces the app page
    downloadBtn.disabled = true;
    try {
      const resp = await fetch(`${API_BASE}/download/${encodeURIComponent(result.output_filename)}`);
      if (!resp.ok) throw await _apiError(resp);
      const url = URL.createObjectURL(await resp.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = result.output_filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      showError("Download", err);
    } finally {
      downloadBtn.disabled = false;
    }
  };

  renderCanvasToolbar();
  paintPending();
}

// ---------------------------------------------------------------- Canvas: highlight-and-redraft (final panel)
// Every body paragraph, FAQ answer and the title carries data-target (see _canvasTag / faqHtml). Highlighting
// words opens the suggest bubble; the server answers with a suggestion that stays pending (struck-through
// before, highlighted after) until Accept. Double-click edits a target by hand. Accept, undo, revert and manual
// saves all answer with the refreshed result, which replaces state.result and goes through the normal render.
const canvasUi = {
  bubble: null,    // the open suggest bubble's element
  pending: null,   // { req, data }: the one suggestion awaiting Accept / Reject / Try again
  editor: null,    // the open manual edit box
  busy: false,
};

const CANVAS_QUICK_ACTIONS = [
  ["Shorten", "Shorten this."],
  ["Expand", "Expand this with a little more detail."],
  ["More formal", "Make this more formal."],
  ["Simplify", "Simplify the wording."],
  ["Add a figure from the report", "Add a figure from the report that supports this."],
  ["Add evidence", "Add supporting evidence from the listed facts."],
];

const canvasTargetKey = (t) => `${t.kind}:${t.section ?? ""}:${t.paragraph ?? t.index ?? ""}`;
const canvasEl = (node) => (node.nodeType === 1 ? node : node.parentElement);
const canvasTargetEl = (node) => (canvasEl(node) ? canvasEl(node).closest("[data-target]") : null);
const canvasRun = () => ({ run_token: state.run.token });

function canvasFind(target) {
  const key = canvasTargetKey(target);
  return [...document.querySelectorAll("#final-content [data-target]")]
    .find((el) => canvasTargetKey(JSON.parse(el.dataset.target)) === key) || null;
}

function canvasSegsHtml(segs) {
  return (segs || []).map((s) => (s.url
    ? `<a href="${escapeHtml(s.url)}" target="_blank" rel="noopener">${escapeHtml(s.text)}</a>`
    : escapeHtml(s.text))).join("");
}

// The suggestion as one paragraph: unchanged words plain, removed words struck through, added words highlighted.
function canvasDiffHtml(before, after) {
  const text = (segs) => (segs || []).map((x) => x.text).join("").replace(/(^|\n)### /g, "$1");
  return wordDiff(text(before), text(after)).map((d) => (d.op === "same" ? escapeHtml(d.text)
    : `<span class="canvas-${d.op === "del" ? "del" : "ins"}">${escapeHtml(d.text)}</span>`)).join("");
}

// 409 = the draft moved on under this page; 400/422 carry a sentence the editor can act on.
function canvasFail(err, el) {
  const text = [400, 404, 409, 422].includes(err.status)
    ? (err.message && !/^(Conflict|Not Found|Bad Request|Unprocessable)/.test(err.message) ? err.message
      : err.status === 409 ? "The draft changed. Reload the page." : err.message)
    : null;
  if (text && el) { el.textContent = text; el.hidden = false; return; }
  showError("Canvas", text ? Object.assign(new Error(text), { status: err.status }) : err);
}

function canvasApplied(resp) {
  state.result = resp.result;
  state.run.canvas = resp.canvas;
  saveResult();
  render();
}

// -- selection -> bubble
// Character offsets of a range boundary inside one target, counted in the target's own text.
function canvasOffset(el, container, offset) {
  const r = document.createRange();
  r.selectNodeContents(el);
  r.setEnd(container, offset);
  return r.toString().length;
}

function onCanvasMouseUp(e) {
  if (canvasUi.pending || canvasUi.editor || e.detail >= 2) return;
  if (e.target.closest(".canvas-bubble")) return;
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) return;
  const range = sel.getRangeAt(0);
  const el = canvasTargetEl(range.startContainer);
  if (!el || el.dataset.nosel || el.id === "final-title") return;
  const text = el.textContent;
  const start = canvasOffset(el, range.startContainer, range.startOffset);
  const endEl = canvasTargetEl(range.endContainer);
  let end = text.length;
  let clipped = false;
  if (endEl === el) {
    end = canvasOffset(el, range.endContainer, range.endOffset);
  } else {
    // a triple-click ends at the start of the next block: only real words beyond this target count
    const rest = document.createRange();
    rest.setStart(el, el.childNodes.length);
    rest.setEnd(range.endContainer, range.endOffset);
    clipped = rest.toString().trim() !== "";
  }
  const t = trimSelection(text, start, end);
  if (!t) return;
  openBubble({ target: JSON.parse(el.dataset.target), ...t }, clipped, range.getBoundingClientRect());
}

function closeBubble() {
  if (canvasUi.bubble) canvasUi.bubble.remove();
  canvasUi.bubble = null;
}

function openBubble(sel, clipped, rect) {
  closeBubble();
  const isBody = sel.target.kind === "body";
  const bubble = document.createElement("div");
  bubble.className = "canvas-bubble";
  bubble.setAttribute("role", "dialog");
  bubble.innerHTML = `
    <div class="canvas-quote"></div>
    <p class="canvas-clip" ${clipped ? "" : "hidden"}>Only the first paragraph's words are used.</p>
    <div class="canvas-scope" role="group" aria-label="What to rewrite">
      <button type="button" class="active" data-scope="selection">Words</button>
      <button type="button" data-scope="paragraph">Paragraph</button>
      ${isBody ? `<button type="button" data-scope="section">Section</button>` : ""}
    </div>
    <div class="canvas-chips">${CANVAS_QUICK_ACTIONS.map(([label], i) => `<button type="button" class="canvas-chip-btn" data-quick="${i}">${escapeHtml(label)}</button>`).join("")}</div>
    <textarea class="canvas-instruction" rows="3"placeholder="What should change? e.g. make this more formal"></textarea>
    <p class="canvas-error" hidden></p>
    <div class="btn-row">
      <button type="button" class="btn btn-primary btn-small canvas-send"><i data-lucide="loader-circle" class="spin" hidden></i> <span>Suggest</span></button>
      <button type="button" class="btn btn-ghost btn-small canvas-close">Close</button>
    </div>`;
  const quote = sel.quote.length > 140 ? `${sel.quote.slice(0, 137)}...` : sel.quote;
  bubble.querySelector(".canvas-quote").textContent = `“${quote}”`;
  document.body.appendChild(bubble);
  canvasUi.bubble = bubble;

  const area = bubble.querySelector(".canvas-instruction");
  const errEl = bubble.querySelector(".canvas-error");
  const sendBtn = bubble.querySelector(".canvas-send");
  let scope = "selection";
  bubble.querySelectorAll("[data-scope]").forEach((b) => b.addEventListener("click", () => {
    scope = b.dataset.scope;
    bubble.querySelectorAll("[data-scope]").forEach((o) => o.classList.toggle("active", o === b));
  }));
  bubble.querySelectorAll("[data-quick]").forEach((b) => b.addEventListener("click", () => {
    area.value = CANVAS_QUICK_ACTIONS[Number(b.dataset.quick)][1];
    area.focus();
  }));
  bubble.querySelector(".canvas-close").addEventListener("click", closeBubble);
  const send = async () => {
    const instruction = area.value.trim();
    if (!instruction) { errEl.textContent = "Say what should change, or pick a quick action."; errEl.hidden = false; return; }
    errEl.hidden = true;
    sendBtn.disabled = true;
    sendBtn.querySelector("svg, i").hidden = false;
    try {
      const req = { target: sel.target, start: sel.start, end: sel.end, quote: sel.quote, instruction, scope };
      const data = await canvasPost("/canvas/suggest", req);
      closeBubble();
      canvasUi.pending = { req, data };
      renderFinalPanel();
      const block = document.querySelector(".canvas-pending");
      if (block) block.scrollIntoView({ block: "nearest", behavior: "smooth" });
    } catch (e) {
      sendBtn.disabled = false;
      sendBtn.querySelector("svg, i").hidden = true;
      canvasFail(e, errEl);
    }
  };
  sendBtn.addEventListener("click", send);
  area.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send(); });

  iconify();
  sendBtn.querySelector("svg, i").hidden = true;
  const w = bubble.offsetWidth;
  const h = bubble.offsetHeight;
  // placed in page coordinates (the bubble is position:absolute), so it scrolls with the words it belongs to
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - w - 8));
  const below = rect.bottom + 10;
  const top = below + h > window.innerHeight && rect.top - h - 10 > 0 ? rect.top - h - 10 : below;
  bubble.style.left = `${left + window.scrollX}px`;
  bubble.style.top = `${top + window.scrollY}px`;
  area.focus({ preventScroll: true });
}

function canvasPost(path, extra) {
  return apiPost(path, { ...canvasRun(), ...extra });
}

// -- pending suggestion, shown in place of its paragraph
function paintPending() {
  document.getElementById("final-content").classList.toggle("canvas-locked", !!(canvasUi.pending || canvasUi.editor));
  if (!canvasUi.pending) return;
  const { req, data } = canvasUi.pending;
  const target = data.target || req.target;
  const el = canvasFind(target);
  if (!el) return;
  const block = document.createElement("div");
  block.className = "canvas-pending";
  block.innerHTML = `
    <div class="canvas-pending-head"><strong>Suggested change</strong>
      <span class="canvas-wc">${data.words_before} &rarr; ${data.words_after} words</span></div>
    <p class="canvas-diff">${canvasDiffHtml(data.before, data.after)}</p>
    ${data.note ? `<div class="canvas-note">${escapeHtml(data.note)}</div>` : ""}
    <p class="canvas-error" hidden></p>
    <div class="btn-row">
      <button type="button" class="btn btn-primary btn-small canvas-accept"><i data-lucide="check"></i> Accept</button>
      <button type="button" class="btn btn-secondary btn-small canvas-reject"><i data-lucide="x"></i> Reject</button>
      <button type="button" class="btn btn-ghost btn-small canvas-retry"><i data-lucide="refresh-cw"></i> Try again</button>
    </div>`;
  // a section-wide suggestion stands in for every paragraph of that section
  if (target.kind === "body" && req.scope === "section") {
    document.querySelectorAll("#final-article [data-target]").forEach((o) => {
      const t = JSON.parse(o.dataset.target);
      if (o !== el && t.kind === "body" && t.section === target.section) o.hidden = true;
    });
  }
  el.replaceWith(block);

  const errEl = block.querySelector(".canvas-error");
  const buttons = block.querySelectorAll("button");
  const run = async (fn) => {
    buttons.forEach((b) => { b.disabled = true; });
    errEl.hidden = true;
    try { await fn(); } catch (e) { canvasFail(e, errEl); } finally { buttons.forEach((b) => { b.disabled = false; }); }
  };
  block.querySelector(".canvas-accept").addEventListener("click", () => run(async () => {
    let resp;
    try {
      resp = await canvasPost("/canvas/apply", { suggestion_id: data.suggestion_id });
    } catch (e) {
      if (e.status !== 404 && e.status !== 409) throw e;
      // the draft moved on since this suggestion was made: drop it and show the draft as it is now
      canvasUi.pending = null;
      renderFinalPanel();
      showError("Canvas", e);
      return;
    }
    canvasUi.pending = null;
    canvasApplied(resp);
  }));
  block.querySelector(".canvas-reject").addEventListener("click", () => {
    canvasUi.pending = null;
    renderFinalPanel();
  });
  block.querySelector(".canvas-retry").addEventListener("click", () => run(async () => {
    const next = await canvasPost("/canvas/suggest", { ...req, retry_of: data.suggestion_id });
    canvasUi.pending = { req, data: next };
    renderFinalPanel();
  }));
  iconify();
}

// -- manual edit: the text with each link as a locked chip
function canvasChip(part, removable) {
  const chip = document.createElement("span");
  chip.className = "canvas-edit-chip";
  chip.contentEditable = "false";
  chip.dataset.linkId = part.id;
  chip.title = part.url || "";
  chip.appendChild(document.createTextNode(part.words));
  if (removable) {
    const x = document.createElement("button");
    x.type = "button";
    x.className = "canvas-edit-chip-x";
    x.textContent = "×";
    x.title = "Remove this link";
    x.addEventListener("click", () => {
      canvasUi.editor.removed.add(part.id);
      chip.remove();
    });
    chip.appendChild(x);
  }
  return chip;
}

// Back from the edit box to parts: text, line breaks and chips (a chip's × label is never read).
function canvasReadEditor(area) {
  const parts = [];
  const pushText = (v) => {
    const last = parts[parts.length - 1];
    if (last && last.type === "text") last.value += v; else parts.push({ type: "text", value: v });
  };
  const walk = (node) => {
    node.childNodes.forEach((n) => {
      if (n.nodeType === 3) pushText(n.nodeValue.replace(/ /g, " "));
      else if (n.nodeType === 1) {
        if (n.dataset.linkId) parts.push({ type: "chip", id: n.dataset.linkId });
        else if (n.tagName === "BR") pushText("\n");
        else {
          if (/^(DIV|P)$/.test(n.tagName) && parts.length) pushText("\n");
          walk(n);
        }
      }
    });
  };
  walk(area);
  return parts;
}

function closeEditor() {
  if (!canvasUi.editor) return;
  canvasUi.editor.box.remove();
  canvasUi.editor.el.hidden = false;
  canvasUi.editor = null;
  document.getElementById("final-content").classList.remove("canvas-locked");
}

async function openEditor(el) {
  const target = JSON.parse(el.dataset.target);
  let src;
  try {
    src = await canvasPost("/canvas/source", { target });
  } catch (e) {
    canvasFail(e);
    return;
  }
  if (canvasUi.editor || canvasUi.pending) return;
  const links = src.links || [];
  const box = document.createElement("div");
  box.className = "canvas-editor";
  box.innerHTML = `
    <div class="canvas-edit-area" contenteditable="true" spellcheck="true"></div>
    <p class="field-hint">${links.length ? "Highlighted chips are links and stay in place. " : ""}Save keeps your wording as typed.</p>
    <p class="canvas-error" hidden></p>
    <div class="btn-row">
      <button type="button" class="btn btn-primary btn-small canvas-edit-save"><i data-lucide="check"></i> Save</button>
      <button type="button" class="btn btn-ghost btn-small canvas-edit-cancel">Cancel</button>
    </div>`;
  const area = box.querySelector(".canvas-edit-area");
  const cmiLink = (l) => (l.kind ? l.kind === "cmi" : isCmiLink(l.url));
  parseSource(src.text, links).forEach((p) => {
    if (p.type === "text") area.appendChild(document.createTextNode(p.value));
    else area.appendChild(canvasChip(p, cmiLink(links.find((l) => l.id === p.id))));
  });
  el.hidden = true;
  el.after(box);
  canvasUi.editor = { el, box, links, removed: new Set() };
  document.getElementById("final-content").classList.add("canvas-locked");
  iconify();

  const errEl = box.querySelector(".canvas-error");
  area.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    if (target.kind !== "title") document.execCommand("insertText", false, "\n");
  });
  area.addEventListener("paste", (e) => {
    e.preventDefault();
    document.execCommand("insertText", false, e.clipboardData.getData("text/plain"));
  });
  box.querySelector(".canvas-edit-cancel").addEventListener("click", closeEditor);
  const saveBtn = box.querySelector(".canvas-edit-save");
  saveBtn.addEventListener("click", async () => {
    const parts = canvasReadEditor(area);
    const { lost, doubled } = linkProblems(links, parts, [...canvasUi.editor.removed]);
    if (lost.length || doubled.length) {
      const words = (ids) => ids.map((id) => `“${links.find((l) => l.id === id).words}”`).join(", ");
      errEl.textContent = lost.length
        ? `A link was deleted: ${words(lost)}. Cancel and edit again (only CMI links can be removed, with the ×).`
        : `A link appears twice: ${words(doubled)}.`;
      errEl.hidden = false;
      return;
    }
    const newText = partsToText(parts).trim();
    if (!newText) { errEl.textContent = "The text cannot be empty."; errEl.hidden = false; return; }
    if (newText === src.text) { closeEditor(); return; }
    saveBtn.disabled = true;
    errEl.hidden = true;
    try {
      const resp = await canvasPost("/canvas/apply", { target, new_text: newText });
      closeEditor();
      canvasApplied(resp);
    } catch (e) {
      saveBtn.disabled = false;
      canvasFail(e, errEl);
    }
  });
  area.focus();
}

// -- toolbar (undo / revert / edit count / saved)
function renderCanvasToolbar() {
  const bar = document.getElementById("canvas-toolbar");
  const c = (state.run && state.run.canvas) || null;
  const idle = !canvasUi.pending && !canvasUi.editor && !canvasUi.busy;
  document.getElementById("canvas-undo-btn").disabled = !(c && c.can_undo) || !idle;
  document.getElementById("canvas-revert-btn").disabled = !(c && c.edits > 0) || !idle;
  document.getElementById("canvas-edits").textContent = `${c ? c.edits : 0} edit${c && c.edits === 1 ? "" : "s"}`;
  const saved = document.getElementById("canvas-saved");
  saved.hidden = !c || c.saved === undefined;
  if (c) {
    saved.textContent = c.saved ? "Saved" : "Not saved";
    saved.classList.toggle("is-saved", !!c.saved);
  }
  bar.hidden = !state.run || !state.run.token;
}

async function canvasToolbarAction(path) {
  canvasUi.busy = true;
  renderCanvasToolbar();
  hideError();
  try {
    canvasApplied(await canvasPost(path, {}));
  } catch (e) {
    canvasFail(e);
  } finally {
    canvasUi.busy = false;
    renderCanvasToolbar();
  }
}

document.getElementById("canvas-undo-btn").addEventListener("click", () => canvasToolbarAction("/canvas/undo"));
document.getElementById("canvas-revert-btn").addEventListener("click", () => {
  if (confirm("Throw away every edit and go back to the agent's draft?")) canvasToolbarAction("/canvas/revert");
});

const canvasRoot = document.getElementById("final-content");
canvasRoot.addEventListener("mouseup", onCanvasMouseUp);
canvasRoot.addEventListener("dblclick", (e) => {
  if (canvasUi.pending || canvasUi.editor || e.target.closest(".canvas-bubble, .canvas-pending, .canvas-editor")) return;
  const el = canvasTargetEl(e.target);
  if (!el || !state.run || !state.run.token) return;
  closeBubble();
  window.getSelection().removeAllRanges();
  openEditor(el);
});
document.addEventListener("mousedown", (e) => {
  if (canvasUi.bubble && !canvasUi.bubble.contains(e.target)) closeBubble();
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (canvasUi.bubble) closeBubble();
  else if (canvasUi.editor) closeEditor();
});

// dev only: ?canvasMock answers /canvas/* from canned data (no backend needed)
if (/[?&]canvasMock\b/.test(window.location.search)) {
  window.__canvasDebug = { state };
  const mock = document.createElement("script");
  mock.src = "devtools/canvas_mock.js";
  document.head.appendChild(mock);
}

// ---------------------------------------------------------------- Recheck a humanized draft (final panel)
// The run's context lives on the server, so this works only while the run is still open in the app: the
// server maps the uploaded draft back onto the run's own sections and applies the run's checks to it.
const recheckEls = {
  input: document.getElementById("recheck-input"),
  spinner: document.getElementById("recheck-spinner"),
  result: document.getElementById("recheck-result"),
  fileName: document.getElementById("recheck-file-name"),
};

document.getElementById("recheck-btn").addEventListener("click", () => recheckEls.input.click());
recheckEls.input.addEventListener("change", () => {
  if (recheckEls.input.files.length) runRecheck(recheckEls.input.files[0]);
  recheckEls.input.value = ""; // the same file can be chosen again after edits
});

function canRecheck() {
  return !sopOpen && state.nav === "final" && !!state.run && !!state.result;
}

async function runRecheck(file) {
  hideError();
  recheckEls.fileName.textContent = file.name;
  recheckEls.result.hidden = true;
  recheckEls.spinner.hidden = false;
  const formData = new FormData();
  formData.append("file", file);
  try {
    const data = await apiPost(`/recheck?run_token=${encodeURIComponent(state.run.token)}`, formData);
    renderRecheck(data.result);
  } catch (e) {
    showError("Could not recheck this file", e);
  } finally {
    recheckEls.spinner.hidden = true;
  }
}

function renderRecheck(result) {
  const passed = result.checks.filter((c) => c.passed).length;
  document.getElementById("recheck-passed").textContent = `${passed} / ${result.checks.length}`;
  const before = state.result.checks;
  document.getElementById("recheck-before").textContent =
    `${before.filter((c) => c.passed).length} / ${before.length}`;

  const notes = document.getElementById("recheck-notes");
  notes.hidden = !(result.notes || []).length;
  notes.innerHTML = (result.notes || []).map((n) => `<li>${escapeHtml(n)}</li>`).join("");

  document.getElementById("recheck-title").textContent = result.title;
  document.getElementById("recheck-article").innerHTML = renderSectionsHighlighted(result.sections, result);
  const faq = result.faq || [];
  document.getElementById("recheck-faq-block").hidden = faq.length === 0;
  document.getElementById("recheck-faq").innerHTML = faqHtml(faq);

  const l = keywordLegend(result);
  document.getElementById("recheck-legend").innerHTML = `
    <span class="legend-item"><i class="legend-swatch legend-swatch--primary"></i> Primary keyword <span class="legend-count">${l.primary}</span></span>
    <span class="legend-item"><i class="legend-swatch legend-swatch--secondary"></i> Secondary keyword <span class="legend-count">${l.secondary}</span></span>
    ${l.hasTertiary ? `<span class="legend-item"><i class="legend-swatch legend-swatch--tertiary"></i> Related term <span class="legend-count">${l.tertiary}</span></span>` : ""}
    ${l.hasLongtail ? `<span class="legend-item"><i class="legend-swatch legend-swatch--longtail"></i> Long-tail keyword <span class="legend-count">${l.longtail}</span></span>` : ""}`;

  // Failures first, so what needs fixing is the first thing read.
  const rows = [...result.checks.filter((c) => !c.passed), ...result.checks.filter((c) => c.passed)];
  document.getElementById("recheck-checklist").innerHTML = rows.map((c) => `
    <li><i data-lucide="${c.passed ? "check" : "x"}" class="${c.passed ? "pass" : "fail"}"></i>
    <span>${escapeHtml(c.name)}${c.detail ? " — " + escapeHtml(c.detail) : ""}</span></li>
  `).join("");
  recheckEls.result.hidden = false;
  iconify();
}

// ---------------------------------------------------------------- SOP Check tool
const sopEls = {
  input: document.getElementById("sop-file-input"),
  text: document.getElementById("sop-file-text"),
  spinner: document.getElementById("sop-spinner"),
  result: document.getElementById("sop-result"),
};

function openSopCheck() {
  sopOpen = true;
  closeSidebar();
  render();
}

document.getElementById("sop-nav-btn").addEventListener("click", openSopCheck);
document.getElementById("sop-link").addEventListener("click", openSopCheck);
sopEls.input.addEventListener("change", () => {
  if (sopEls.input.files.length) runSopCheck(sopEls.input.files[0]);
  sopEls.input.value = ""; // the same file can be chosen again after edits
});

async function runSopCheck(file) {
  hideError();
  sopEls.text.textContent = file.name;
  sopEls.result.hidden = true;
  sopEls.spinner.hidden = false;
  const formData = new FormData();
  formData.append("file", file);
  try {
    renderSopResult(await apiPost("/sop-check", formData));
  } catch (e) {
    showError("Could not check this file", e);
  } finally {
    sopEls.spinner.hidden = true;
  }
}

function renderSopResult(data) {
  const hardFails = data.checks.filter((c) => !c.passed && !c.soft);
  const softFails = data.checks.filter((c) => !c.passed && c.soft);
  const passes = data.checks.filter((c) => c.passed);
  document.getElementById("sop-passed").textContent = `${passes.length} / ${data.checks.length}`;
  document.getElementById("sop-failed").textContent = String(hardFails.length + softFails.length);
  document.getElementById("sop-words").textContent = String(data.word_count);
  const row = (c, icon, cls) => `
    <li><i data-lucide="${icon}" class="${cls}"></i>
    <span>${escapeHtml(c.name)}${c.detail ? " — " + escapeHtml(c.detail) : ""}</span></li>`;
  document.getElementById("sop-checklist").innerHTML =
    hardFails.map((c) => row(c, "x", "fail")).join("")
    + softFails.map((c) => row(c, "alert-triangle", "warn")).join("")
    + passes.map((c) => row(c, "check", "pass")).join("");
  document.getElementById("sop-skipped").innerHTML = data.skipped.map((s) => `
    <li><i data-lucide="minus" class="skip"></i>
    <span>${escapeHtml(s.name)} — ${escapeHtml(s.reason)}</span></li>`).join("");
  sopEls.result.hidden = false;
  iconify();
}

// ---------------------------------------------------------------- master render
function render() {
  renderRunControls();
  renderStepNav();
  document.querySelectorAll(".step-item:not(.sop-item)").forEach((b) => { if (sopOpen) b.classList.remove("active"); });
  document.getElementById("sop-nav-btn").classList.toggle("active", sopOpen);
  showPanel(sopOpen ? "sopcheck" : state.article ? state.nav : "empty");
  if (state.article) { renderArticlePanel(); renderSponsorCandidates(); }
  renderReportsPanel();
  renderTopicsPanel();
  renderEvidencePanel();
  renderStep3Panel();
  renderStep4Panel();
  renderFinalPanel();
  syncProgressPoll();
  iconify();
}

// ---------------------------------------------------------------- display name
// The name the user types here is what the usage dashboard shows for this install. It is asked for on
// the very first launch (the dialog can't be dismissed until a valid name is saved) and can be
// changed afterwards from the sidebar. Validation mirrors telemetry.normalize_name on the server.
const NAME_MIN = 2;
const NAME_MAX = 60;
const nameEls = {
  modal: document.getElementById("name-modal"),
  form: document.getElementById("name-form"),
  input: document.getElementById("name-input"),
  error: document.getElementById("name-error"),
  save: document.getElementById("name-save"),
  saveLabel: document.getElementById("name-save-label"),
  cancel: document.getElementById("name-cancel"),
  title: document.getElementById("name-modal-title"),
  hint: document.getElementById("name-modal-hint"),
  chip: document.getElementById("user-chip"),
  chipName: document.getElementById("user-chip-name"),
};
let currentUserName = null;
let nameRequired = false;

function normalizeName(raw) {
  const cleaned = String(raw ?? "").replace(/\s+/g, " ").replace(/[\u0000-\u001f\u007f]/g, "").replace(/\s+/g, " ").trim();
  return cleaned.length >= NAME_MIN && cleaned.length <= NAME_MAX ? cleaned : null;
}

function paintUserChip() {
  nameEls.chip.hidden = !currentUserName;
  nameEls.chipName.textContent = currentUserName || "";
  iconify();
}

function showNameError(message) {
  nameEls.error.textContent = message || "";
  nameEls.error.hidden = !message;
}

function openNameModal({ required }) {
  nameRequired = required;
  nameEls.title.textContent = required ? "Welcome! What should we call you?" : "Change your name";
  nameEls.hint.textContent = required
    ? "Enter your name. It is shown to the team that manages this tool in its usage dashboard, so your work can be attributed to you. You can change it any time from the sidebar."
    : "The dashboard keeps your new name as current and remembers the previous one.";
  nameEls.saveLabel.textContent = required ? "Continue" : "Save name";
  nameEls.cancel.hidden = required;
  nameEls.input.value = required ? "" : (currentUserName || "");
  showNameError("");
  nameEls.modal.hidden = false;
  nameEls.input.focus();
  nameEls.input.select();
}

function closeNameModal() {
  nameEls.modal.hidden = true;
  nameRequired = false;
  if (!nameEls.chip.hidden) nameEls.chip.focus();
}

async function submitName() {
  const name = normalizeName(nameEls.input.value);
  if (!name) {
    showNameError(`Enter a name of ${NAME_MIN}-${NAME_MAX} characters.`);
    nameEls.input.focus();
    return;
  }
  if (name === currentUserName) { closeNameModal(); return; }  // unchanged: nothing to record
  nameEls.save.disabled = true;
  showNameError("");
  try {
    const resp = await fetch(`${API_BASE}/app/user`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_name: name }),
    });
    if (!resp.ok) {
      showNameError((await resp.text().catch(() => "")) || "Could not save the name. Try again.");
      return;
    }
    currentUserName = (await resp.json()).user_name;
    paintUserChip();
    closeNameModal();
  } catch {
    showNameError("Could not reach the app. Check that it is still running, then try again.");
  } finally {
    nameEls.save.disabled = false;
  }
}

async function initUserName() {
  let name;
  try {
    const resp = await fetch(`${API_BASE}/app/user`);
    if (!resp.ok) return;                 // older/unreachable backend: never block the app over this
    name = (await resp.json()).user_name;
  } catch { return; }
  currentUserName = name || null;
  paintUserChip();
  if (!currentUserName) openNameModal({ required: true });
}

nameEls.form.addEventListener("submit", (e) => { e.preventDefault(); submitName(); });
nameEls.cancel.addEventListener("click", closeNameModal);
nameEls.chip.addEventListener("click", () => openNameModal({ required: false }));
nameEls.modal.addEventListener("mousedown", (e) => { if (e.target === nameEls.modal && !nameRequired) closeNameModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !nameEls.modal.hidden && !nameRequired) closeNameModal(); });

// ---------------------------------------------------------------- init
initTheme();
iconify();
initUserName();
render();
if (restoreResultIfAny()) {
  document.getElementById("sponsor-section").hidden = false;
  document.getElementById("run-controls").hidden = false;
  render();
  verifyRestoredResult();
} else {
  resumeRunIfAny().then(render);
}
