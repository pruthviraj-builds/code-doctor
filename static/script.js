"use strict";

const byId = id => document.getElementById(id);
const editor = byId("codeInput");
const language = byId("language");
const dialog = byId("dialog");
const modifier = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl";
const maxCharacters = 100000;
const extensions = { py: "Python", js: "JavaScript", java: "Java", cpp: "C++", html: "HTML", css: "CSS" };
const selectWidths = { Python: 114, JavaScript: 140, Java: 102, "C++": 100, HTML: 108, CSS: 98 };

let state = {
  user: null,
  languages: [],
  samples: {},
  symbols: {},
  aiConfigured: document.body.dataset.ai === "1",
  dbBackend: document.body.dataset.db || "sqlite",
  demoEnabled: document.body.dataset.demo === "1",
  currentPage: "analyzer",
  dirty: false,
  previousLanguage: "Python",
  activeSnippet: null, // { id, title }
  currentAnalysisId: null,
  compareIds: [],
  authMode: "login",
  pendingAuthAction: null,
  acceptAction: null,
  noticeTimer: null,
};

function el(tag, text = "", className = "") {
  const node = document.createElement(tag);
  if (text !== null && text !== undefined && text !== "") node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function notify(message) {
  clearTimeout(state.noticeTimer);
  byId("notice").textContent = message;
  state.noticeTimer = setTimeout(() => { byId("notice").textContent = ""; }, 3600);
}

function fmtDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" }) + " " +
    d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

function scoreTier(score) {
  return score >= 90 ? "good" : score >= 70 ? "warn" : "bad";
}

function iconNode(id) {
  const src = document.getElementById(id);
  if (!src) return el("span");
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", "#" + id);
  svg.append(use);
  return svg;
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  let body = options.body;
  if (body && typeof body === "object") {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const resp = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers,
    body,
  });
  let data = {};
  try { data = await resp.json(); } catch { /* empty body */ }
  if (!resp.ok) {
    const err = new Error(data.error || `Request failed (${resp.status})`);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

/* --- Dialogs --- */

function openDialog(title, contents, onAccept = null, label = "Continue") {
  byId("dialogTitle").textContent = title;
  byId("dialogBody").replaceChildren(contents);
  byId("confirmActions").hidden = !onAccept;
  byId("confirm").textContent = label;
  state.acceptAction = onAccept;
  dialog.showModal();
}
byId("confirm").onclick = () => {
  dialog.close();
  if (state.acceptAction) state.acceptAction();
};
byId("cancel").onclick = byId("closeDialog").onclick = () => dialog.close();
document.querySelectorAll(".js-close-dialog").forEach(btn => {
  btn.onclick = () => byId(btn.dataset.target)?.close();
});
document.querySelectorAll("dialog").forEach(dlg => {
  dlg.addEventListener("click", event => {
    if (event.target !== dlg) return;
    const b = dlg.getBoundingClientRect();
    if (event.clientX < b.left || event.clientX > b.right || event.clientY < b.top || event.clientY > b.bottom) {
      dlg.close();
    }
  });
});

function confirmChange(action, label = "Replace") {
  if (!state.dirty || !editor.value) return action();
  const message = label === "Clear"
    ? "This will remove your current code from the editor."
    : "This will replace the current contents of your editor.";
  openDialog(label + " code?", el("p", message), action, label);
}

/* --- Auth --- */

function setAuthMode(mode) {
  state.authMode = mode;
  byId("tabLogin").classList.toggle("active", mode === "login");
  byId("tabRegister").classList.toggle("active", mode === "register");
  byId("nameField").hidden = mode !== "register";
  byId("authTitle").textContent = mode === "register" ? "Create your account" : "Sign in to Code Doctor";
  byId("authSubmit").textContent = mode === "register" ? "Create account" : "Sign in";
  byId("authPassword").autocomplete = mode === "register" ? "new-password" : "current-password";
  byId("authError").hidden = true;
}

function openAuth(mode = "login", afterAuth = null) {
  state.pendingAuthAction = afterAuth;
  setAuthMode(mode);
  byId("authError").hidden = true;
  byId("authDialog").showModal();
  (mode === "register" ? byId("authName") : byId("authEmail")).focus();
}

function updateUserUI() {
  const user = state.user;
  byId("accountLabel").textContent = user ? (user.is_demo ? "Demo" : user.full_name.split(" ")[0]) : "Sign in";
  byId("acctName").textContent = user ? user.full_name : "";
  byId("acctEmail").textContent = user ? user.email : "";
  byId("acctDemoBadge").hidden = !(user && user.is_demo);

  for (const key of ["dashboard", "snippets", "history"]) {
    byId(key + "Locked").hidden = !!user;
    byId(key + "Content").hidden = !user;
  }
  byId("aiStatusPill").classList.toggle("ai-ready", state.aiConfigured);
  byId("aiStatusText").textContent = state.aiConfigured ? "Groq AI Ready" : "Static + AST Mode";
  byId("printReportLink").hidden = !(user && state.currentAnalysisId);
}

async function onAuthSuccess(user) {
  state.user = user;
  byId("authDialog").close();
  updateUserUI();
  notify("Signed in as " + user.full_name);
  const next = state.pendingAuthAction;
  state.pendingAuthAction = null;
  if (next) next();
  else refreshCurrentPage();
}

byId("tabLogin").onclick = () => setAuthMode("login");
byId("tabRegister").onclick = () => setAuthMode("register");
document.querySelectorAll(".js-open-auth").forEach(btn => { btn.onclick = () => openAuth("login"); });
document.querySelectorAll(".js-demo-login").forEach(btn => {
  btn.onclick = async () => {
    try {
      const data = await api("/api/auth/demo", { method: "POST" });
      onAuthSuccess(data.user);
    } catch (err) {
      notify(err.message);
    }
  };
});

byId("accountBtn").onclick = () => {
  if (!state.user) openAuth("login");
  else byId("accountDialog").showModal();
};

byId("authForm").onsubmit = async event => {
  event.preventDefault();
  const errBox = byId("authError");
  errBox.hidden = true;
  const email = byId("authEmail").value.trim();
  const password = byId("authPassword").value;
  const full_name = byId("authName").value.trim();
  const endpoint = state.authMode === "register" ? "/api/auth/register" : "/api/auth/login";
  try {
    const data = await api(endpoint, {
      method: "POST",
      body: state.authMode === "register" ? { full_name, email, password } : { email, password },
    });
    byId("authPassword").value = "";
    onAuthSuccess(data.user);
  } catch (err) {
    errBox.textContent = err.message;
    errBox.hidden = false;
  }
};

byId("logoutBtn").onclick = async () => {
  try { await api("/api/auth/logout", { method: "POST" }); } catch { /* ignore */ }
  state.user = null;
  state.activeSnippet = null;
  state.currentAnalysisId = null;
  state.compareIds = [];
  updateLinkedChip();
  byId("accountDialog").close();
  updateUserUI();
  resetReport();
  refreshCurrentPage();
  notify("Signed out");
};

/* --- Editor & syntax highlighting --- */

const keywords = new Set(("def return if else elif while for in is not and or import from with as try except pass None True False class " +
  "async await break continue new function const let var of true false null undefined public private static void int double float " +
  "String boolean using namespace include debugger throw catch finally yield switch case export default").split(" "));
const builtins = new Set("sum len print range str list dict max min enumerate input abs round open console log cout endl".split(" "));

function colorize(code) {
  const pattern = language.value === "Python"
    ? /#[^\n]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\b\d+(?:\.\d+)?\b|\b[A-Za-z_]\w*\b/g
    : /\/\/[^\n]*|\/\*[\s\S]*?\*\/|<!--[\s\S]*?-->|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\x60[^\x60]*\x60|\b\d+(?:\.\d+)?\b|\b[A-Za-z_]\w*\b/g;
  const layer = document.createDocumentFragment();
  let offset = 0;
  for (const match of code.matchAll(pattern)) {
    const word = match[0];
    let type = "";
    if (/^(#|\/|<!--)/.test(word)) type = "comment";
    else if (/^['"\x60]/.test(word)) type = "string";
    else if (/^\d/.test(word)) type = "num";
    else if (keywords.has(word)) type = "keyword";
    else if (builtins.has(word)) type = "builtin";
    else if (code[match.index + word.length] === "(" || code[match.index - 1] === "<") type = "call";
    if (!type) continue;
    layer.append(code.slice(offset, match.index), el("span", word, type));
    offset = match.index + word.length;
  }
  layer.append(code.slice(offset) + "\n");
  byId("highlight").replaceChildren(layer);
}

function syncScroll() {
  byId("highlight").scrollTop = editor.scrollTop;
  byId("highlight").scrollLeft = editor.scrollLeft;
  byId("gutter").scrollTop = editor.scrollTop;
}

function updatePosition() {
  const end = editor.selectionDirection === "backward" ? editor.selectionStart : editor.selectionEnd;
  const prefix = editor.value.slice(0, end);
  const number = prefix.split("\n").length;
  byId("position").textContent = "Ln " + number + ", Col " + (end - prefix.lastIndexOf("\n"));
  const active = byId("gutter").querySelector(".current");
  if (active) active.classList.remove("current");
  byId("gutter").children[number - 1]?.classList.add("current");
}

function clearGutterFlags() {
  for (const row of byId("gutter").children) {
    row.classList.remove("flag-error", "flag-warning", "flag-idea");
  }
}

function updateLinkedChip() {
  const chip = byId("linkedChip");
  if (state.activeSnippet) {
    byId("linkedName").textContent = state.activeSnippet.title;
    chip.hidden = false;
  } else {
    chip.hidden = true;
  }
}
byId("unlinkSnippet").onclick = () => {
  state.activeSnippet = null;
  updateLinkedChip();
  notify("Detached from saved snippet");
};

function updateEditor(preserveReport = false) {
  const code = editor.value;
  const lines = code.split("\n").length;
  const chars = Array.from(code).length;
  byId("lineCount").textContent = lines + (lines === 1 ? " line" : " lines");
  byId("charCount").textContent = chars + (chars === 1 ? " character" : " characters");
  const gutter = byId("gutter");
  if (gutter.children.length !== Math.min(lines, 5000)) {
    const numbers = document.createDocumentFragment();
    for (let i = 1; i <= Math.min(lines, 5000); i++) numbers.append(el("div", i));
    gutter.replaceChildren(numbers);
  }
  if (code.length <= maxCharacters) colorize(code);
  else byId("highlight").textContent = code + "\n";

  byId("pythonIcon").toggleAttribute("hidden", language.value !== "Python");
  byId("langIcon").hidden = language.value === "Python";
  byId("langIcon").textContent = state.symbols[language.value] || "";
  language.style.setProperty("--select-width", (selectWidths[language.value] || 114) + "px");
  state.previousLanguage = language.value;
  updatePosition();
  syncScroll();
  if (!preserveReport) resetReport();
}

editor.oninput = () => { state.dirty = true; updateEditor(); };
editor.onscroll = syncScroll;
document.addEventListener("selectionchange", () => { if (document.activeElement === editor) updatePosition(); });
editor.onkeyup = editor.onclick = updatePosition;

function loadCode(code, lang, userCode, linkedSnippet = null, preserveReport = false) {
  editor.value = code;
  language.value = lang;
  editor.setSelectionRange(0, 0);
  editor.scrollTop = editor.scrollLeft = 0;
  state.dirty = userCode;
  state.activeSnippet = linkedSnippet;
  updateLinkedChip();
  updateEditor(preserveReport);
}

language.onchange = () => {
  const prevSample = state.samples[state.previousLanguage];
  if (!state.dirty && !state.activeSnippet && editor.value === prevSample) {
    loadCode(state.samples[language.value] || "", language.value, false);
  } else {
    updateEditor();
  }
};

byId("sample").onclick = () => confirmChange(() => {
  loadCode(state.samples[language.value] || "", language.value, false);
  notify(language.value + " sample loaded");
});

byId("clear").onclick = () => confirmChange(() => {
  loadCode("", language.value, false);
  editor.focus();
}, "Clear");

byId("copy").onclick = async () => {
  if (!editor.value) return notify("The editor is empty.");
  try {
    await navigator.clipboard.writeText(editor.value);
    notify("Code copied");
  } catch {
    editor.focus();
    editor.select();
    notify(document.execCommand("copy") ? "Code copied" : "Press " + modifier + " + C to copy.");
  }
};

function expandEditor(expand) {
  document.body.classList.toggle("expanded", expand);
  const control = byId("expand");
  control.setAttribute("aria-pressed", String(expand));
  control.title = expand ? "Restore editor" : "Expand editor";
  control.setAttribute("aria-label", control.title);
  for (const selector of [".topbar", ".intro", ".results", ".underbar"]) {
    const node = document.querySelector(selector);
    if (node) node.inert = expand;
  }
  if (expand) editor.focus();
}
byId("expand").onclick = () => expandEditor(!document.body.classList.contains("expanded"));

async function loadFile(file) {
  if (!file) return;
  const suffix = file.name.toLowerCase().split(".").pop();
  if (!Object.hasOwn(extensions, suffix)) return notify("Choose a .py, .js, .java, .cpp, .html or .css file.");
  if (file.size > maxCharacters) return notify("Please choose a file up to 100 KB.");
  let code;
  try { code = await file.text(); } catch { return notify("Could not read this file."); }
  if (code.includes("\0")) return notify("Choose a UTF-8 text file.");
  confirmChange(() => {
    location.hash = "analyzer";
    loadCode(code, extensions[suffix], true);
    notify("Opened " + file.name);
  });
}
byId("upload").onclick = () => byId("fileInput").click();
byId("fileInput").onchange = event => { loadFile(event.target.files[0]); event.target.value = ""; };
const dropZone = byId("dropZone");
dropZone.ondragover = event => { event.preventDefault(); if (event.dataTransfer.types.includes("Files")) dropZone.classList.add("drag"); };
dropZone.ondragleave = () => dropZone.classList.remove("drag");
dropZone.ondrop = event => { event.preventDefault(); dropZone.classList.remove("drag"); loadFile(event.dataTransfer.files[0]); };

/* --- Report rendering --- */

function resetReport() {
  state.currentAnalysisId = null;
  byId("printReportLink").hidden = true;
  byId("spoken").textContent = "";
  const result = byId("result");
  result.classList.remove("complete");
  delete result.dataset.tier;
  result.style.setProperty("--score-pct", "0%");
  byId("report").hidden = true;
  byId("empty").hidden = false;
  byId("score").textContent = "—";
  byId("issuesList").replaceChildren();
  byId("aiSummaryBox").hidden = true;
  byId("aiErrorBox").hidden = true;
  byId("engineBadge").hidden = true;
  clearGutterFlags();
  byId("errors").textContent = "—";
  byId("warnings").textContent = "—";
  byId("suggestions").textContent = "—";
}

function jumpToLine(number) {
  const lines = editor.value.split("\n");
  const idx = Math.max(0, Math.min(lines.length - 1, number - 1));
  const start = lines.slice(0, idx).reduce((n, line) => n + line.length + 1, 0);
  editor.focus({ preventScroll: true });
  editor.setSelectionRange(start, start + lines[idx].length);
  const lineHeight = parseFloat(getComputedStyle(editor).lineHeight) || 21;
  editor.scrollTop = idx * lineHeight - editor.clientHeight / 3;
  editor.scrollLeft = 0;
  editor.scrollIntoView({ block: "nearest" });
  syncScroll();
}

function showReport(report) {
  const findings = report.findings || [];
  const score = report.score ?? 100;
  const count = findings.length;
  state.currentAnalysisId = report.id || null;

  const printLink = byId("printReportLink");
  if (state.user && report.id) {
    printLink.href = "/reports/" + report.id;
    printLink.hidden = false;
  } else {
    printLink.hidden = true;
  }

  const result = byId("result");
  result.classList.add("complete");
  result.dataset.tier = scoreTier(score);
  result.style.setProperty("--score-pct", score + "%");
  byId("empty").hidden = true;
  byId("report").hidden = false;
  byId("score").textContent = score;
  byId("reportTitle").textContent = count + (count === 1 ? " issue found" : " issues found");
  byId("spoken").textContent = "Score " + score + " out of 100. " + byId("reportTitle").textContent;

  const badge = byId("engineBadge");
  badge.hidden = false;
  badge.textContent = report.engine === "hybrid" ? "Hybrid · AI" : "Static + AST";
  badge.className = "engine-badge " + (report.engine === "hybrid" ? "hybrid" : "");

  const aiErrBox = byId("aiErrorBox");
  if (report.ai_error) {
    aiErrBox.textContent = report.ai_error;
    aiErrBox.hidden = false;
  } else {
    aiErrBox.hidden = true;
  }

  const aiSumBox = byId("aiSummaryBox");
  if (report.ai_summary) {
    byId("aiSummaryText").textContent = report.ai_summary + (report.ai_model ? " (" + report.ai_model + ")" : "");
    aiSumBox.hidden = false;
  } else {
    aiSumBox.hidden = true;
  }

  byId("errors").textContent = report.error_count ?? findings.filter(i => i.severity === "error").length;
  byId("warnings").textContent = report.warning_count ?? findings.filter(i => i.severity === "warning").length;
  byId("suggestions").textContent = report.suggestion_count ?? findings.filter(i => i.severity === "idea").length;

  clearGutterFlags();
  const rank = { error: 3, warning: 2, idea: 1 };
  const lineSeverity = new Map();
  for (const issue of findings) {
    const ln = issue.line ?? issue.line_number ?? 1;
    if (!lineSeverity.has(ln) || rank[issue.severity] > rank[lineSeverity.get(ln)]) {
      lineSeverity.set(ln, issue.severity);
    }
  }
  for (const [line, sev] of lineSeverity) {
    byId("gutter").children[line - 1]?.classList.add("flag-" + sev);
  }

  const list = byId("issuesList");
  list.replaceChildren();
  for (const issue of findings.slice(0, 100)) {
    const ln = issue.line ?? issue.line_number ?? 1;
    const li = el("li", "", "issue-card " + issue.severity + (issue.status && issue.status !== "open" ? " is-muted" : ""));
    const head = el("div", "", "issue-head");
    const typeSpan = el("span", "", "issue-type");
    typeSpan.append(iconNode("i-" + issue.severity), issue.severity === "idea" ? "Suggestion" : issue.severity);
    const srcLabel = (issue.source || "static").toUpperCase();
    const srcBadge = el("span", srcLabel === "STATIC" ? "RULE" : srcLabel, "badge-pill " + (issue.source || "static"));
    const right = el("div", "", "issue-head-right");
    const lineBtn = el("button", "Line " + ln, "line-btn");
    lineBtn.type = "button";
    lineBtn.onclick = () => jumpToLine(ln);
    right.append(lineBtn);

    if (state.user && issue.id) {
      const sel = el("select", "", "status-select");
      sel.setAttribute("aria-label", "Finding status");
      for (const [val, lbl] of [["open", "Open"], ["resolved", "Resolved"], ["ignored", "Ignored"]]) {
        const opt = el("option", lbl);
        opt.value = val;
        if (issue.status === val) opt.selected = true;
        sel.append(opt);
      }
      sel.onchange = async () => {
        try {
          await api("/api/findings/" + issue.id, { method: "PATCH", body: { status: sel.value } });
          issue.status = sel.value;
          li.classList.toggle("is-muted", sel.value !== "open");
          notify("Finding marked as " + sel.value);
        } catch (err) {
          notify(err.message);
          sel.value = issue.status || "open";
        }
      };
      right.append(sel);
    }

    head.append(typeSpan, srcBadge, right);

    const bodyBtn = el("button", "", "issue-body");
    bodyBtn.type = "button";
    if (issue.title) bodyBtn.append(el("strong", issue.title));
    bodyBtn.append(document.createTextNode(issue.message || ""));
    bodyBtn.onclick = () => jumpToLine(ln);

    li.append(head, bodyBtn);
    if (issue.suggestion) {
      const fix = el("div", "", "issue-fix");
      fix.append(el("strong", "Fix: "), document.createTextNode(issue.suggestion));
      li.append(fix);
    }
    list.append(li);
  }

  if (!count) {
    list.append(el("li", "No rules matched this snippet. Run automated tests to verify runtime behavior.", "note"));
  } else {
    const suffix = report.saved ? " Saved to History." : " Sign in to save runs permanently.";
    list.append(el("li", "Click any finding to jump to its line." + suffix, "note"));
  }
  byId("report").scrollTop = 0;
}

async function runAnalyze(useAI = false) {
  if (!editor.value.trim()) {
    editor.focus();
    return notify("Paste code, upload a file, or load a sample first.");
  }
  if (editor.value.length > maxCharacters || editor.value.split("\n").length > 5000) {
    return notify("Use a snippet up to 100,000 characters and 5,000 lines.");
  }
  if (useAI && !state.user) {
    return openAuth("login", () => runAnalyze(true));
  }
  expandEditor(false);
  const runBtn = byId("analyzeButton");
  const aiBtn = byId("aiAnalyzeBtn");
  runBtn.disabled = aiBtn.disabled = true;
  if (useAI) aiBtn.lastChild.textContent = "Reviewing…";

  try {
    const data = await api(useAI ? "/api/analyze-ai" : "/api/analyze", {
      method: "POST",
      body: {
        code: editor.value,
        language: language.value,
        title: state.activeSnippet ? state.activeSnippet.title : language.value + (useAI ? " AI Review" : " Check"),
        snippet_id: state.activeSnippet ? state.activeSnippet.id : null,
      },
    });
    showReport(data);
    if (useAI && data.ai_error) notify("Static checks saved (AI unavailable)");
    else if (useAI) notify("Hybrid AI review complete");
    else notify(data.saved ? "Analysis saved to History" : "Analysis complete");
    if (matchMedia("(max-width: 960px)").matches) byId("result").scrollIntoView({ block: "start" });
  } catch (err) {
    if (err.status === 401) openAuth("login", () => runAnalyze(useAI));
    else notify(err.message);
  } finally {
    runBtn.disabled = aiBtn.disabled = false;
    aiBtn.lastChild.textContent = "AI Review";
  }
}

byId("analyzeButton").onclick = () => runAnalyze(false);
byId("aiAnalyzeBtn").onclick = () => runAnalyze(true);
byId("how").onclick = () => openDialog("How scoring works", el(
  "p",
  "Checks start at 100 and deduct 15 points per error, 5 per warning, and 2 per suggestion (or the penalty configured on a custom rule). Python runs real stdlib AST inspection plus active database rules; AI Review optionally adds Groq LLM findings."
));

/* --- Save snippet shortcut from Analyzer --- */

byId("saveSnippetBtn").onclick = () => {
  if (!state.user) return openAuth("login", () => byId("saveSnippetBtn").click());
  if (!editor.value.trim()) return notify("Write or paste code before saving.");
  if (state.activeSnippet) {
    openSnippetForm({
      id: state.activeSnippet.id,
      title: state.activeSnippet.title,
      language: language.value,
      source_code: editor.value,
    }, true);
  } else {
    openSnippetForm({
      title: "",
      language: language.value,
      category: "General",
      description: "",
      source_code: editor.value,
    });
  }
};

/* --- Dashboard --- */

async function loadDashboard() {
  if (!state.user) return;
  try {
    const d = await api("/api/dashboard");
    byId("kpiSnippets").textContent = d.total_snippets;
    byId("kpiAnalyses").textContent = d.total_analyses;
    byId("kpiAiSub").textContent = d.ai_analyses + " AI-assisted · " + d.custom_rules + (d.custom_rules === 1 ? " custom rule" : " custom rules");
    byId("kpiAvg").textContent = d.avg_score !== null ? d.avg_score + "/100" : "—";
    byId("kpiResolved").textContent = d.resolved_findings + " / " + (d.open_findings + d.resolved_findings + d.ignored_findings);
    byId("kpiOpenSub").textContent = d.open_findings + " open · " + d.ignored_findings + " ignored";

    const chart = byId("trendChart");
    chart.replaceChildren();
    if (!d.score_trend.length) {
      chart.append(el("p", "Run an analysis to populate your score trend.", "empty-inline"));
    } else {
      for (const run of d.score_trend) {
        const wrap = el("div", "", "trend-bar-wrap");
        wrap.append(el("span", run.score, "trend-bar-val"));
        const bar = el("div", "", "trend-bar " + scoreTier(run.score));
        bar.style.height = Math.max(6, run.score) + "%";
        bar.title = run.title + " (" + run.language + ") — " + run.score + "/100";
        bar.onclick = () => openSavedAnalysis(run.id);
        wrap.append(bar, el("span", "#" + run.id, "trend-label"));
        chart.append(wrap);
      }
    }

    const langBody = byId("langTableBody");
    langBody.replaceChildren();
    if (!d.by_language.length) {
      const tr = el("tr");
      const td = el("td", "No runs recorded yet.");
      td.colSpan = 4;
      tr.append(td);
      langBody.append(tr);
    } else {
      for (const row of d.by_language) {
        const tr = el("tr");
        tr.append(el("td", row.language), el("td", row.runs));
        const scoreTd = el("td");
        scoreTd.append(el("span", row.avg_score, "score-pill " + scoreTier(row.avg_score)));
        tr.append(scoreTd, el("td", row.issues));
        langBody.append(tr);
      }
    }

    const topList = byId("topIssuesList");
    topList.replaceChildren();
    if (!d.top_issues.length) {
      topList.append(el("li", "No findings recorded yet."));
    } else {
      for (const item of d.top_issues) {
        const li = el("li");
        const left = el("span");
        left.append(el("span", item.title + " "), el("span", item.severity === "idea" ? "suggestion" : item.severity, "badge-pill " + item.severity));
        li.append(left, el("strong", item.count + "×"));
        topList.append(li);
      }
    }

    const recList = byId("recentRunsList");
    recList.replaceChildren();
    if (!d.recent_analyses.length) {
      recList.append(el("li", "No recent runs."));
    } else {
      for (const run of d.recent_analyses) {
        const li = el("li");
        const btn = el("button", "");
        btn.type = "button";
        const span = el("span", run.title);
        span.append(el("small", run.language + " · " + fmtDate(run.analyzed_at)));
        btn.append(span);
        btn.onclick = () => openSavedAnalysis(run.id);
        li.append(btn, el("span", run.score + "/100", "score-pill " + scoreTier(run.score)));
        recList.append(li);
      }
    }
  } catch (err) {
    notify(err.message);
  }
}

/* --- Snippets CRUD --- */

async function loadSnippets() {
  if (!state.user) return;
  const q = byId("snippetSearch").value.trim();
  const lang = byId("snippetLangFilter").value;
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (lang) params.set("language", lang);
  try {
    const data = await api("/api/snippets?" + params.toString());
    const tbody = byId("snippetsTableBody");
    tbody.replaceChildren();
    byId("noSnippets").hidden = data.snippets.length > 0;
    for (const s of data.snippets) {
      const tr = el("tr");
      const titleTd = el("td");
      titleTd.append(el("span", s.title, "row-title"));
      if (s.description) titleTd.append(el("span", s.description, "row-sub"));
      const acts = el("div", "", "cell-actions");
      const openBtn = el("button", "Open", "outline btn-sm");
      openBtn.onclick = async () => {
        const full = await api("/api/snippets/" + s.id);
        loadCode(full.snippet.source_code, full.snippet.language, false, { id: s.id, title: s.title });
        location.hash = "analyzer";
      };
      const editBtn = el("button", "", "icon-button");
      editBtn.title = "Edit snippet";
      editBtn.setAttribute("aria-label", "Edit snippet");
      editBtn.append(iconNode("i-edit"));
      editBtn.onclick = async () => {
        const full = await api("/api/snippets/" + s.id);
        openSnippetForm(full.snippet);
      };
      const delBtn = el("button", "", "icon-button btn-danger");
      delBtn.title = "Delete snippet";
      delBtn.setAttribute("aria-label", "Delete snippet");
      delBtn.append(iconNode("i-trash"));
      delBtn.onclick = () => openDialog("Delete snippet?", el("p", `Delete "${s.title}" permanently?`), async () => {
        await api("/api/snippets/" + s.id, { method: "DELETE" });
        if (state.activeSnippet?.id === s.id) { state.activeSnippet = null; updateLinkedChip(); }
        notify("Snippet deleted");
        loadSnippets();
      }, "Delete");
      acts.append(openBtn, editBtn, delBtn);
      const actTd = el("td", "", "col-actions");
      actTd.append(acts);

      tr.append(
        titleTd,
        el("td", s.language),
        el("td", s.category),
        el("td", s.line_count + " ln"),
        el("td", s.analysis_count),
        el("td", fmtDate(s.updated_at)),
        actTd
      );
      tbody.append(tr);
    }
  } catch (err) {
    notify(err.message);
  }
}

async function openSnippetForm(snippet = {}, fromEditor = false) {
  let full = snippet;
  if (fromEditor && snippet.id) {
    try {
      const existing = await api("/api/snippets/" + snippet.id);
      full = { ...existing.snippet, language: snippet.language, source_code: snippet.source_code };
    } catch { /* fallback to passed data */ }
  }
  byId("snippetError").hidden = true;
  byId("snipId").value = full.id || "";
  byId("snippetDialogTitle").textContent = full.id ? "Edit snippet" : "New snippet";
  byId("snipSubmit").textContent = full.id ? "Update snippet" : "Save snippet";
  byId("snipTitle").value = full.title || "";
  byId("snipLang").value = full.language || "Python";
  byId("snipCategory").value = full.category || "General";
  byId("snipDesc").value = full.description || "";
  byId("snipCode").value = full.source_code || "";
  byId("snippetDialog").showModal();
  byId("snipTitle").focus();
}

byId("newSnippetBtn").onclick = () => openSnippetForm({ language: language.value });
byId("snippetSearch").oninput = () => loadSnippets();
byId("snippetLangFilter").onchange = () => loadSnippets();

byId("snippetForm").onsubmit = async event => {
  event.preventDefault();
  const errBox = byId("snippetError");
  errBox.hidden = true;
  const id = byId("snipId").value;
  const body = {
    title: byId("snipTitle").value.trim(),
    language: byId("snipLang").value,
    category: byId("snipCategory").value.trim() || "General",
    description: byId("snipDesc").value.trim(),
    source_code: byId("snipCode").value,
  };
  try {
    const res = id
      ? await api("/api/snippets/" + id, { method: "PUT", body })
      : await api("/api/snippets", { method: "POST", body });
    byId("snippetDialog").close();
    if (state.currentPage === "analyzer") {
      state.activeSnippet = { id: res.snippet.id, title: res.snippet.title };
      state.dirty = false;
      updateLinkedChip();
    } else {
      loadSnippets();
    }
    notify(id ? "Snippet updated" : "Snippet saved");
  } catch (err) {
    errBox.textContent = err.message;
    errBox.hidden = false;
  }
};

/* --- History CRUD & Compare --- */

function updateCompareButton() {
  const btn = byId("compareBtn");
  btn.textContent = "";
  btn.append(iconNode("i-compare"), `Compare (${state.compareIds.length}/2)`);
  btn.disabled = state.compareIds.length !== 2;
}

async function openSavedAnalysis(id) {
  try {
    const data = await api("/api/analyses/" + id);
    const run = data.analysis;
    loadCode(run.source_code, run.language, false, run.snippet_id ? { id: run.snippet_id, title: run.title } : null, true);
    showReport({ ...run, saved: true });
    location.hash = "analyzer";
  } catch (err) {
    notify(err.message);
  }
}

async function loadHistory() {
  if (!state.user) return;
  const q = byId("historySearch").value.trim();
  const lang = byId("historyLangFilter").value;
  const engine = byId("historyEngineFilter").value;
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (lang) params.set("language", lang);
  if (engine) params.set("engine", engine);
  try {
    const data = await api("/api/analyses?" + params.toString());
    const tbody = byId("historyTableBody");
    tbody.replaceChildren();
    byId("noHistory").hidden = data.analyses.length > 0;
    byId("clearHistory").hidden = data.analyses.length === 0;
    const validIds = new Set(data.analyses.map(a => a.id));
    state.compareIds = state.compareIds.filter(id => validIds.has(id));
    updateCompareButton();

    for (const a of data.analyses) {
      const tr = el("tr");
      const checkTd = el("td", "", "col-check");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = state.compareIds.includes(a.id);
      cb.setAttribute("aria-label", "Select run " + a.id + " for comparison");
      cb.onchange = () => {
        if (cb.checked) {
          if (state.compareIds.length >= 2) {
            cb.checked = false;
            return notify("Select at most 2 runs to compare.");
          }
          state.compareIds.push(a.id);
        } else {
          state.compareIds = state.compareIds.filter(x => x !== a.id);
        }
        updateCompareButton();
      };
      checkTd.append(cb);

      const titleTd = el("td");
      titleTd.append(el("span", a.title, "row-title"));
      if (a.notes) titleTd.append(el("span", a.notes, "row-sub"));

      const engTd = el("td");
      engTd.append(el("span", a.engine === "hybrid" ? "Hybrid AI" : "Static/AST", "badge-pill " + (a.engine === "hybrid" ? "ai" : "ast")));
      const scoreTd = el("td");
      scoreTd.append(el("span", a.score + "/100", "score-pill " + scoreTier(a.score)));

      const acts = el("div", "", "cell-actions");
      const openBtn = el("button", "Open", "outline btn-sm");
      openBtn.onclick = () => openSavedAnalysis(a.id);
      const editBtn = el("button", "", "icon-button");
      editBtn.title = "Edit title & notes";
      editBtn.setAttribute("aria-label", "Edit title and notes");
      editBtn.append(iconNode("i-edit"));
      editBtn.onclick = () => {
        byId("noteError").hidden = true;
        byId("noteAnalysisId").value = a.id;
        byId("noteTitle").value = a.title;
        byId("noteBody").value = a.notes || "";
        byId("noteDialog").showModal();
      };
      const printLink = el("a", "", "icon-button");
      printLink.href = "/reports/" + a.id;
      printLink.target = "_blank";
      printLink.rel = "noopener";
      printLink.title = "Printable report";
      printLink.setAttribute("aria-label", "Printable report");
      printLink.append(iconNode("i-print"));
      const delBtn = el("button", "", "icon-button btn-danger");
      delBtn.title = "Delete run";
      delBtn.setAttribute("aria-label", "Delete run");
      delBtn.append(iconNode("i-trash"));
      delBtn.onclick = () => openDialog("Delete analysis?", el("p", `Remove "${a.title}" from history?`), async () => {
        await api("/api/analyses/" + a.id, { method: "DELETE" });
        if (state.currentAnalysisId === a.id) resetReport();
        notify("Analysis deleted");
        loadHistory();
      }, "Delete");
      acts.append(openBtn, editBtn, printLink, delBtn);
      const actTd = el("td", "", "col-actions");
      actTd.append(acts);

      tr.append(
        checkTd,
        titleTd,
        el("td", a.language),
        engTd,
        scoreTd,
        el("td", a.total_findings),
        el("td", fmtDate(a.analyzed_at)),
        actTd
      );
      tbody.append(tr);
    }
  } catch (err) {
    notify(err.message);
  }
}

byId("historySearch").oninput = () => loadHistory();
byId("historyLangFilter").onchange = () => loadHistory();
byId("historyEngineFilter").onchange = () => loadHistory();
byId("clearHistory").onclick = () => openDialog(
  "Clear all history?",
  el("p", "This permanently deletes all saved analysis runs for your account. Your saved snippets stay intact."),
  async () => {
    await api("/api/analyses", { method: "DELETE" });
    state.compareIds = [];
    resetReport();
    loadHistory();
    notify("History cleared");
  },
  "Clear all"
);

byId("noteForm").onsubmit = async event => {
  event.preventDefault();
  const id = byId("noteAnalysisId").value;
  try {
    await api("/api/analyses/" + id, {
      method: "PATCH",
      body: { title: byId("noteTitle").value.trim(), notes: byId("noteBody").value.trim() },
    });
    byId("noteDialog").close();
    loadHistory();
    notify("Analysis updated");
  } catch (err) {
    byId("noteError").textContent = err.message;
    byId("noteError").hidden = false;
  }
};

byId("compareBtn").onclick = async () => {
  if (state.compareIds.length !== 2) return;
  const [left, right] = state.compareIds.slice().sort((a, b) => a - b);
  try {
    const data = await api(`/api/analyses/compare?left=${left}&right=${right}`);
    const summary = byId("compareSummary");
    summary.replaceChildren();
    const mk = (label, val, sub) => {
      const c = el("div", "", "compare-card");
      c.append(el("span", label), el("strong", val), el("small", sub));
      return c;
    };
    const deltaSign = data.score_delta > 0 ? "+" : "";
    const issueSign = data.issue_delta > 0 ? "+" : "";
    const issueWord = n => n + (n === 1 ? " issue" : " issues");
    summary.append(
      mk("Earlier (#" + data.left.id + ")", data.left.score + "/100", data.left.title + " · " + issueWord(data.left.total_findings)),
      mk("Score delta", deltaSign + data.score_delta + " pts", "Issues change: " + issueSign + data.issue_delta),
      mk("Later (#" + data.right.id + ")", data.right.score + "/100", data.right.title + " · " + issueWord(data.right.total_findings))
    );
    const diff = byId("compareDiff");
    diff.replaceChildren();
    if (!data.diff.length) {
      diff.append(el("span", "No line differences between these two snippets.", "diff-line"));
    } else {
      for (const line of data.diff) {
        let cls = "diff-line";
        if (line.startsWith("+") && !line.startsWith("+++")) cls += " diff-add";
        else if (line.startsWith("-") && !line.startsWith("---")) cls += " diff-del";
        else if (line.startsWith("@@")) cls += " diff-hunk";
        diff.append(el("span", line + "\n", cls));
      }
    }
    byId("compareDialog").showModal();
  } catch (err) {
    notify(err.message);
  }
};

/* --- Rules CRUD --- */

async function loadRules() {
  const scope = byId("ruleScopeFilter").value;
  const lang = byId("ruleLangFilter").value;
  const params = new URLSearchParams();
  if (scope) params.set("scope", scope);
  if (lang) params.set("language", lang);
  try {
    const data = await api("/api/rules?" + params.toString());
    const tbody = byId("rulesTableBody");
    tbody.replaceChildren();
    byId("noRules").hidden = data.rules.length > 0;
    for (const r of data.rules) {
      const tr = el("tr");
      const titleTd = el("td");
      titleTd.append(el("span", r.title, "row-title"));
      const sub = el("span", "", "row-sub");
      sub.append(el("code", r.pattern));
      titleTd.append(sub);

      const engTd = el("td");
      engTd.append(el("span", r.is_builtin ? r.engine.toUpperCase() : "CUSTOM", "badge-pill " + (r.is_builtin ? (r.engine === "ast" ? "ast" : "") : "custom")));
      const sevTd = el("td");
      sevTd.append(el("span", r.severity === "idea" ? "Suggestion" : r.severity, "badge-pill " + r.severity));
      const statTd = el("td");
      statTd.append(el("span", r.is_active ? "Active" : "Disabled", "badge-pill"));

      const acts = el("div", "", "cell-actions");
      if (r.is_builtin) {
        if (r.engine === "regex") {
          const cloneBtn = el("button", "Clone", "outline btn-sm");
          cloneBtn.onclick = async () => {
            if (!state.user) return openAuth("login", () => cloneBtn.click());
            await api("/api/rules/" + r.id + "/clone", { method: "POST" });
            notify("Rule cloned to your custom rules");
            loadRules();
          };
          acts.append(cloneBtn);
        } else {
          acts.append(el("span", "System", "badge-pill"));
        }
      } else {
        const togBtn = el("button", r.is_active ? "Disable" : "Enable", "outline btn-sm");
        togBtn.onclick = async () => {
          await api("/api/rules/" + r.id + "/toggle", { method: "PATCH" });
          loadRules();
        };
        const editBtn = el("button", "", "icon-button");
        editBtn.title = "Edit rule";
        editBtn.setAttribute("aria-label", "Edit rule");
        editBtn.append(iconNode("i-edit"));
        editBtn.onclick = () => openRuleForm(r);
        const delBtn = el("button", "", "icon-button btn-danger");
        delBtn.title = "Delete rule";
        delBtn.setAttribute("aria-label", "Delete rule");
        delBtn.append(iconNode("i-trash"));
        delBtn.onclick = () => openDialog("Delete custom rule?", el("p", `Delete "${r.title}"?`), async () => {
          await api("/api/rules/" + r.id, { method: "DELETE" });
          notify("Custom rule deleted");
          loadRules();
        }, "Delete");
        acts.append(togBtn, editBtn, delBtn);
      }

      const actTd = el("td", "", "col-actions");
      actTd.append(acts);
      tr.append(titleTd, el("td", r.language), engTd, sevTd, el("td", "-" + r.penalty_points), statTd, actTd);
      tbody.append(tr);
    }
  } catch (err) {
    notify(err.message);
  }
}

function openRuleForm(rule = {}) {
  if (!state.user) return openAuth("login", () => openRuleForm(rule));
  byId("ruleError").hidden = true;
  byId("ruleTestResult").textContent = "";
  byId("ruleTestResult").className = "tester-result";
  byId("ruleId").value = rule.id || "";
  byId("ruleDialogTitle").textContent = rule.id ? "Edit custom rule" : "New custom rule";
  byId("ruleSubmit").textContent = rule.id ? "Update rule" : "Create rule";
  byId("ruleTitle").value = rule.title || "";
  byId("ruleLang").value = rule.language || "All Languages";
  byId("ruleSeverity").value = rule.severity || "warning";
  byId("rulePenalty").value = rule.penalty_points ?? 5;
  byId("rulePattern").value = rule.pattern || "";
  byId("ruleMessage").value = rule.message || "";
  byId("ruleSample").value = "";
  byId("ruleDialog").showModal();
  byId("ruleTitle").focus();
}

byId("newRuleBtn").onclick = () => openRuleForm();
byId("ruleScopeFilter").onchange = () => loadRules();
byId("ruleLangFilter").onchange = () => loadRules();
byId("ruleSeverity").onchange = () => {
  if (!byId("ruleId").value) {
    const map = { error: 15, warning: 5, idea: 2 };
    byId("rulePenalty").value = map[byId("ruleSeverity").value] ?? 5;
  }
};
byId("testRuleBtn").onclick = async () => {
  const resEl = byId("ruleTestResult");
  try {
    const data = await api("/api/rules/test", {
      method: "POST",
      body: { pattern: byId("rulePattern").value, sample: byId("ruleSample").value },
    });
    resEl.className = "tester-result ok";
    resEl.textContent = data.matched_lines.length
      ? "Matched lines: " + data.matched_lines.join(", ")
      : "Valid pattern · no matches in sample text.";
  } catch (err) {
    resEl.className = "tester-result err";
    resEl.textContent = err.message;
  }
};

byId("ruleForm").onsubmit = async event => {
  event.preventDefault();
  const errBox = byId("ruleError");
  errBox.hidden = true;
  const id = byId("ruleId").value;
  const body = {
    title: byId("ruleTitle").value.trim(),
    language: byId("ruleLang").value,
    severity: byId("ruleSeverity").value,
    penalty_points: Number(byId("rulePenalty").value),
    pattern: byId("rulePattern").value.trim(),
    message: byId("ruleMessage").value.trim(),
  };
  try {
    if (id) await api("/api/rules/" + id, { method: "PUT", body });
    else await api("/api/rules", { method: "POST", body });
    byId("ruleDialog").close();
    loadRules();
    notify(id ? "Rule updated" : "Custom rule created");
  } catch (err) {
    errBox.textContent = err.message;
    errBox.hidden = false;
  }
};

/* --- Navigation & Theme --- */

const pages = {
  dashboard: ["Dashboard", "Score trends, recurring issues, and language breakdowns."],
  analyzer: ["Code Analyzer", "Static pattern rules, Python AST inspection, and optional Groq AI review."],
  snippets: ["Snippets", "Create, search, edit, and delete saved source files."],
  history: ["History", "Persistent run history, side-by-side comparison, and printable reports."],
  rules: ["Rules", "Inspect built-in AST & pattern rules or manage custom regex rules."],
  about: ["About", "Architecture, scoring rubric, and data privacy overview."],
};

function menuOpen(isOpen) {
  byId("nav").classList.toggle("open", isOpen);
  byId("menu").setAttribute("aria-expanded", String(isOpen));
}

function refreshCurrentPage() {
  if (state.currentPage === "dashboard") loadDashboard();
  if (state.currentPage === "snippets") loadSnippets();
  if (state.currentPage === "history") loadHistory();
  if (state.currentPage === "rules") loadRules();
}

function navigate() {
  const name = location.hash.slice(1);
  state.currentPage = Object.hasOwn(pages, name) ? name : "analyzer";
  document.body.dataset.page = state.currentPage;
  expandEditor(false);
  menuOpen(false);
  for (const page of Object.keys(pages)) byId(page).hidden = state.currentPage !== page;
  for (const link of byId("nav").children) {
    if (link.hash === "#" + state.currentPage) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  byId("pageTitle").textContent = pages[state.currentPage][0];
  byId("tagline").textContent = pages[state.currentPage][1];
  document.title = "Code Doctor · " + pages[state.currentPage][0];
  refreshCurrentPage();
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", navigate);
byId("menu").onclick = () => menuOpen(!byId("nav").classList.contains("open"));
document.addEventListener("click", event => {
  if (!event.target.closest("#menu") && !event.target.closest("#nav")) menuOpen(false);
});

function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  byId("theme").title = "Switch to " + (theme === "dark" ? "light" : "dark") + " mode";
  byId("theme").setAttribute("aria-label", byId("theme").title);
}
byId("theme").onclick = () => {
  const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  setTheme(theme);
  try { localStorage.setItem("codeDoctor.theme", theme); } catch { /* optional */ }
};

byId("shortcuts").onclick = () => {
  const list = document.createDocumentFragment();
  for (const [title, key] of [
    ["Analyze code (Static + AST)", modifier + " + Enter"],
    ["Expand or restore editor", modifier + " + Shift + F"],
    ["Close dialog or exit focus", "Esc"],
  ]) {
    const row = el("div", title, "shortcut");
    row.append(el("kbd", key));
    list.append(row);
  }
  openDialog("Analyzer shortcuts", list);
};

document.addEventListener("keydown", event => {
  if (document.querySelector("dialog[open]")) return;
  if (event.key === "Escape") { menuOpen(false); expandEditor(false); }
  if (state.currentPage !== "analyzer" || (!event.ctrlKey && !event.metaKey)) return;
  if (event.key === "Enter") { event.preventDefault(); runAnalyze(false); }
  if (event.shiftKey && event.key.toLowerCase() === "f") { event.preventDefault(); byId("expand").click(); }
});

/* --- Bootstrap --- */

async function init() {
  let theme = "dark";
  try { if (localStorage.getItem("codeDoctor.theme") === "light") theme = "light"; } catch { /* ignore */ }
  setTheme(theme);
  document.querySelector(".mod").textContent = modifier;

  try {
    const boot = await api("/api/bootstrap");
    state.user = boot.user;
    state.languages = boot.languages || [];
    state.aiConfigured = !!boot.ai_configured;
    state.dbBackend = boot.db_backend || state.dbBackend;
    state.demoEnabled = !!boot.demo_enabled;

    for (const lang of state.languages) {
      state.samples[lang.name] = lang.sample_code;
      state.symbols[lang.name] = lang.monogram;
      for (const selId of ["snippetLangFilter", "historyLangFilter", "ruleLangFilter", "snipLang", "ruleLang"]) {
        const opt = el("option", lang.name);
        opt.value = lang.name;
        byId(selId).append(opt);
      }
    }
    byId("demoWrap").hidden = !state.demoEnabled;
    byId("dbBadge").textContent = state.dbBackend === "postgresql" ? "PostgreSQL" : "SQLite";
    byId("aboutDb").textContent = state.dbBackend === "postgresql" ? "PostgreSQL (cloud)" : "SQLite (local file)";
    byId("aboutAi").textContent = state.aiConfigured ? "Configured (" + boot.ai_model + ")" : "Not configured (optional)";
  } catch (err) {
    notify("Could not load server metadata: " + err.message);
  }

  updateUserUI();
  loadCode(state.samples.Python || "", "Python", false);
  navigate();
}

init();
