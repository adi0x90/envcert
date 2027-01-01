"use strict";

// Text from PRs, reports and API failures always becomes a text node.
const $ = id => document.getElementById(id);
const main = $("main");
function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (typeof attrs === "string") node.className = attrs;
  else for (const [key, value] of Object.entries(attrs || {})) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== null && value !== false) node.setAttribute(key, value);
  }
  node.append(...children.flat().filter(item => item != null && item !== false));
  return node;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  return svg;
}
const div = (cls, ...items) => el("div", cls, ...items);
const p = (...items) => el("p", "", ...items);
const code = text => el("code", "", text);
// Color a bounded number of Python tokens. Source and diff content always stays text.
function python(text) {
  const tokens = /#[^\n]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\b(?:True|False|None|\d+(?:\.\d+)?)\b|\b(?:and|as|assert|async|await|break|class|continue|def|elif|else|except|finally|for|from|if|import|in|is|lambda|not|or|pass|raise|return|try|while|with|yield)\b|\b[A-Za-z_]\w*(?=\s*\()/g;
  const parts = [];
  let offset = 0;
  for (const m of text.slice(0, 12000).matchAll(tokens)) {
    const word = m[0];
    const kind = word[0] === "#" ? "comment" : /^["']/.test(word) ? "string" :
      /^(True|False|None|\d)/.test(word) ? "number" : /^\s*\(/.test(m.input.slice(m.index + word.length)) &&
        !/^(assert|if|not|return|and|or|in|is|while|yield|for|with|from|import)$/.test(word) ? "call" : "keyword";
    parts.push(text.slice(offset, m.index), el("span", "tok-" + kind, word));
    offset = m.index + word.length;
    if (parts.length >= 800) break;
  }
  return [...parts, text.slice(offset)];
}
function diffView(text) {
  const lines = text.split("\n");
  const pre = el("pre", "diff");
  for (const [i,line] of lines.entries()) {
    if (i >= 400) { pre.append(lines.slice(i).join("\n")); break; }
    const kind = /^-(?!--)/.test(line) ? "removed" : /^\+(?!\+\+)/.test(line) ? "added" : "";
    pre.append(el("span", kind, python(line), i < lines.length - 1 ? "\n" : ""));
  }
  return pre;
}
const link = (href, text, cls = "", sym = "") => el("a", {href, class: cls}, sym && icon(sym), text);
const button = (text, onclick, sym = "", cls = "") => el("button", {type:"button", onclick, class:cls}, sym && icon(sym), text);
const empty = (title, note) => div("empty", el("h3", "", title), p(note));
const baseURL = repo => "#/repos/" + repo.id;
const prURL = (repo, pr) => baseURL(repo) + "/pr/" + pr.number;
const short = hash => hash ? hash.slice(0, 8) : "—";
const day = date => date && Number.isFinite(Date.parse(date)) ? new Date(date).toLocaleDateString(undefined, {month:"short",day:"numeric"}) : "—";
const time = date => date && Number.isFinite(Date.parse(date)) ? new Date(date).toLocaleString(undefined, {
  month:"short", day:"numeric", year:"numeric", hour:"numeric", minute:"2-digit"
}) : "No timestamp";
const old = (pr, run) => pr.head && run?.head && run.head !== pr.head;
const onGitHub = repo => !repo.sample && !repo.local;
const variantLabel = status => status === "killed" ? "Caught by PR tests" :
  status === "survived" ? "Missed by PR tests" : status[0].toUpperCase() + status.slice(1);
const list = items => el("ul", "", items.map(item => el("li", "", item)));
function badge(status) {
  let tone = "";
  if (["eligible", "pass", "confirmed", "reviewed", "killed", "completed", "Caught", "Enabled", "installed", "In sync"].includes(status)) tone = "good";
  if (["unknown", "incomplete", "unverified", "survived", "Missed", "pending", "missing", "Changes pending","Inconclusive"].includes(status)) tone = "warn";
  if (["fail", "failed", "error", "unavailable", "conflict"].includes(status)) tone = "bad";
  if (status?.startsWith("Caught ")) tone = "good";
  const label = ["killed","survived"].includes(status) ? variantLabel(status) :
    status ? status[0].toUpperCase() + status.slice(1) : "Unknown";
  return el("span", "badge " + tone, label);
}
function select(label, options, selected, change) {
  return el("select", {"aria-label":label, onchange:change}, options.map(([value, title]) =>
    el("option", {value, selected:value === selected}, title)));
}
function table(headers, rows, cls = "") {
  return div("scroll", el("table", cls,
    el("thead", "", el("tr", "", headers.map(h => el("th", {scope:"col"}, h)))),
    el("tbody", "", rows.map(row => el("tr", "", row.map(cell => el("td", "", cell)))))));
}
function stats(items, variants = false) {
  const line = div("stats", items.filter(([,count],i) => !variants || i < 3 || count).map(([title, count, color]) =>
    div(count && color ? color : "", el("strong", "", count), title)));
  if (variants) {
    const total = items.slice(1).reduce((sum,item) => sum + item[1], 0);
    if (!total) return line;
    const meter = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    meter.setAttribute("viewBox", "0 0 150 7");
    meter.setAttribute("class", "variant-meter");
    meter.setAttribute("aria-hidden", "true");
    let offset = 0;
    for (const [,count] of items.slice(1)) {
      const segment = document.createElementNS(meter.namespaceURI, "rect");
      segment.setAttribute("x", offset);
      segment.setAttribute("width", 150 * count / total);
      segment.setAttribute("height", 7);
      meter.append(segment);
      offset += 150 * count / total;
    }
    line.firstChild.after(meter);
  }
  return line;
}
let repos = [], page = 0, busy = false;
let session = null, viewer = false;
const nonceKey = "envcert-tab";
function lock() {
  session = null;
  for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
  clearCommands();
  $("workspace-repo").replaceChildren();
  $("workspace-name").textContent = $("privileges").textContent = "";
  sessionStorage.removeItem(nonceKey);
  document.body.classList.add("locked");
  location.reload();
}
async function api(path, data, html = false) {
  const headers = {"X-EnvCert-Tab":sessionStorage.getItem(nonceKey) || ""};
  if (data !== undefined) Object.assign(headers, {"Content-Type":"application/json", "X-EnvCert":"dashboard"});
  const response = await fetch("/api/" + path, {
    method:data === undefined ? "GET" : "POST", headers, body:JSON.stringify(data), redirect:"error"
  });
  if (response.status === 401 && path !== "pair") {
    lock();
    throw new Error("Session expired.");
  }
  if (html && response.ok) return response.text();
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Request failed.");
  return result;
}
async function unlock() {
  session = await api("session");
  viewer = session.role === "viewer";
  $("workspace-name").textContent = session.workspace + " workspace";
  $("privileges").textContent = viewer ? "Read-only access" : "GitHub writes need confirmation";
  $("viewer").hidden = !viewer;
  document.body.classList.remove("locked");
  refresh();
}
$("pair").onsubmit = async event => {
  event.preventDefault();
  const submit = event.submitter;
  const value = $("pair-code").value.trim();
  $("pair-code").value = "";
  $("pair-error").textContent = "";
  submit.disabled = true;
  try {
    const result = await api("pair", {code:value});
    sessionStorage.setItem(nonceKey, result.nonce);
    await unlock();
  } catch (error) {
    $("pair-error").textContent = error.message;
    $("pair-code").focus();
  } finally { submit.disabled = false; }
};
$("lock").onclick = async () => {
  try { await api("logout", {}); } finally { lock(); }
};
function checkSession() {
  if (session) api("session").catch(lock);
}
setInterval(checkSession, 60000);
window.addEventListener("pageshow", e => { if (e.persisted) checkSession(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) checkSession(); });
function projectInfo(profile) {
  if (!profile) return "";
  return el("details", "profile", el("summary", "", "Project inputs · ", code(profile.image)),
    p("Configured by the workspace operator. Profile ", code(profile.sha256.slice(0,12))),
    profile.files.length > 0 && list(profile.files.map(code)));
}
function message(text, error = false) {
  $("message").replaceChildren(div("notice split" + (error ? " error" : ""), text,
    button("Dismiss", () => $("message").replaceChildren(), "", "quiet")));
}
async function load() {
  repos = (await api("state")).repos;
  const sample = repos.find(repo => repo.sample);
  if (!location.hash) {
    const target = sample && !repos.some(r => !r.sample && r.prs.length) ? baseURL(sample) : "#/all";
    history.replaceState(null, "", target);
  }
  render();
}
async function save(path, payload, redirect = false) {
  if (busy) return;
  busy = true;
  document.body.classList.add("busy");
  $("connection-error").textContent = "";
  try {
    const result = await api(path, payload);
    $("connect").close();
    if (redirect) history.pushState(null, "", "#/repos/" + result.repo_id);
    await load();
    message(result.message || "Saved.");
  } catch (error) {
    if ($("connect").open) $("connection-error").textContent = error.message;
    else message(error.message, true);
  } finally {
    busy = false;
    document.body.classList.remove("busy");
  }
}
function connectionInfo() {
  $("connection-info").textContent = $("offline").checked ?
    "Use a local workspace for imported reports. No requests to GitHub." :
    "Use the server’s GitHub access to read PRs and review artifacts. This does not install a workflow or change GitHub settings.";
}
function connect() {
  $("add-form").reset();
  $("connection-error").textContent = "";
  connectionInfo();
  $("connect").showModal();
  $("repo-name").focus();
}
const palette = $("palette"), commandSearch = $("command-search"), workspaceDialog = $("workspace-dialog");
let currentRepo;
function closeNav() {
  document.body.classList.remove("menu");
  $("toggle").setAttribute("aria-expanded", "false");
}
function workspaceSettings() {
  closeNav();
  const repo = currentRepo;
  $("workspace-repo").replaceChildren(...(repo && !viewer ? [
    link(baseURL(repo) + "/settings", "Repository settings · " + repo.name, "button quiet", "repo")
  ] : []));
  workspaceDialog.showModal();
}
$("workspace-settings").onclick = workspaceSettings;
$("close-settings").onclick = () => workspaceDialog.close();
$("workspace-repo").onclick = () => workspaceDialog.close();
if (!/Mac|iPhone|iPad/.test(navigator.platform)) $("shortcut").textContent = "Ctrl K";

function commands() {
  if (!session || busy || document.querySelector("dialog[open]")) return;
  closeNav();
  const repo = currentRepo;
  const options = [];
  const add = (group, symbol, label, run, hint = "") => options.push({group,symbol,label,run,hint});
  const go = href => () => { location.hash = href; };
  // Reuse the page's existing buttons and their confirmations. No direct write commands.
  for (const control of main.querySelectorAll(".replay button[data-command]:not([hidden]):enabled")) {
    if (viewer) continue;
    add("This review", control.dataset.command, control.textContent, () => control.click());
  }
  for (const tab of main.querySelectorAll(".tabs a:not(.selected)")) {
    add("This review", "right", tab.textContent, go(tab.hash));
  }
  if (repo && !viewer) add("Workspace", "settings", "Repository settings", go(baseURL(repo) + "/settings"), repo.name);
  add("Workspace", "all", "All repositories", go("#/all"));
  if (!viewer) add("Workspace", "plus", "Connect repository", connect);
  add("Workspace", "sync", "Reload local data", refresh);
  add("Workspace", "laptop", "Workspace settings", workspaceSettings);
  for (const r of repos) add("Repositories", r.sample ? "sample" : "repo", r.name, go(baseURL(r)), r.sample ? "Sample" : "");
  const results = $("choices");
  let index, matches;
  function selectRow(next) {
    if (!matches.length) return;
    index = (next + matches.length) % matches.length;
    results.querySelector('[aria-selected="true"]')?.setAttribute("aria-selected","false");
    const row = $("option-" + index);
    row.setAttribute("aria-selected","true");
    commandSearch.setAttribute("aria-activedescendant", row.id);
    row.scrollIntoView({block:"nearest"});
  }
  function choose(i) {
    if (!matches[i]) return;
    palette.close();
    matches[i].run();
  }
  function search() {
    const words = commandSearch.value.trim().toLowerCase().split(/\s+/);
    const match = title => words.every(word => title.toLowerCase().includes(word));
    matches = options.filter(o => match(o.label + " " + o.hint));
    if (words[0]) {
      for (const r of repos) {
        for (const pr of r.prs) {
          const label = "#" + pr.number + "  " + pr.title;
          if (match(label + " " + r.name)) matches.push({group:"Pull requests",symbol:"pull",label,
            hint:r.name,run:go(prURL(r,pr))});
          if (matches.length >= 60) break;
        }
        if (matches.length >= 60) break;
      }
    }
    commandSearch.removeAttribute("aria-activedescendant");
    results.replaceChildren();
    index = 0;
    matches.forEach(({group,symbol,label,hint}, i) => {
      if (matches[i-1]?.group !== group) results.append(el("h3",{role:"presentation"},group));
      results.append(el("div",{id:"option-"+i,role:"option","aria-selected":"false",onclick:()=>choose(i)},
        icon(symbol), el("span","",label), hint && el("small","",hint)));
    });
    if (!matches.length) results.append(p("No matches. Try a PR number or repository name."));
    results.scrollTop = 0;
    selectRow(0);
  }
  commandSearch.value = "";
  commandSearch.oninput = search;
  commandSearch.onkeydown = event => {
    if (event.isComposing || !["Enter","ArrowDown","ArrowUp"].includes(event.key)) return;
    event.preventDefault();
    if (event.key === "Enter") choose(index);
    else selectRow(index + (event.key === "ArrowDown" ? 1 : -1));
  };
  palette.showModal();
  commandSearch.focus();
  search();
}
function clearCommands() {
  $("choices").replaceChildren();
  commandSearch.value = "";
  commandSearch.oninput = commandSearch.onkeydown = null;
  commandSearch.removeAttribute("aria-activedescendant");
}
palette.onclose = () => {
  // A queued close event can arrive after the user has reopened Commands.
  if (!palette.open) clearCommands();
};
$("commands").onclick = commands;
$("close-palette").onclick = () => palette.close();
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && document.body.classList.contains("menu")) {
    closeNav();
    $("toggle").focus();
  }
  if (session && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    if (palette.open) palette.close();
    else commands();
  }
});
$("offline").onchange = connectionInfo;
$("cancel").onclick = () => $("connect").close();
$("add-form").onsubmit = event => {
  event.preventDefault();
  save("connect", {name:$("repo-name").value.trim(), local:$("offline").checked}, true);
};
async function importReport(repo, file) {
  if (!file) return;
  try {
    if (file.size > 8388608) throw new Error("Reports must be at most 8 MiB.");
    const report = JSON.parse(await file.text());
    await save("repos/" + repo.id + "/import", {report});
  } catch (error) {
    message("Could not read review JSON. " + error.message, true);
  }
}
function actions(repo) {
  if (viewer) return null;
  const chooser = el("input", {type:"file", accept:".json,application/json", hidden:true,
    onchange:() => { importReport(repo, chooser.files[0]); chooser.value = ""; }});
  return div("actions",
    !repo.sample && chooser, !repo.sample && button("Import review", () => chooser.click(), "import", onGitHub(repo) ? "quiet" : "primary"),
    link(baseURL(repo) + "/settings", onGitHub(repo) ? "GitHub Actions setup" : "Settings", "button", "settings"),
    onGitHub(repo) && button("Sync GitHub", () => save("repos/" + repo.id + "/sync", {}), "sync", "primary"));
}
function navigation(repo, pr, settings) {
  currentRepo = repo;
  const item = r => {
    const row = link(baseURL(r), el("span", "", r.name), repo === r ? "selected" : "", r.sample ? "sample" : "folder");
    row.title = r.name;
    if (repo === r) row.setAttribute("aria-current","page");
    return row;
  };
  const real = repos.filter(r => !r.sample);
  const sample = repos.filter(r => r.sample);
  $("repositories").replaceChildren(
    link("#/all", "All repositories", repo ? "" : "selected", "all"),
    ...(!viewer ? [button("Connect repository", connect, "plus", "add")] : []),
    el("h3", "", "Repositories"), ...real.map(item),
    ...(sample.length ? [el("h3", "", "Sample workspace"), ...sample.map(item)] : []));
  $("crumbs").replaceChildren(...(repo ? [
    repo.sample ? icon("sample") : icon("repo"), link(baseURL(repo), repo.name)
  ] : [icon("all"),"All repositories"]), ...(pr || settings ? [icon("right"), settings ? "Settings" : "#" + pr.number] : []));
  closeNav();
}
function workflowLink(repo, id) {
  return el("a", {href:"https://github.com/" + repo.name + "/actions/runs/" + id,
    target:"_blank",rel:"noopener noreferrer"}, "GitHub run ↗");
}
function activity(repo, pr) {
  if (!pr.activity) return el("span", "muted", "No evidence");
  const state = pr.activity.status;
  return div("", state === "review skipped" ? badge("Review skipped") :
    p("Workflow · ", state.replaceAll("_"," ")), p(workflowLink(repo,pr.activity.id)));
}
function listing(repo, params) {
  const rows = (repo ? [repo] : repos.filter(r => !r.sample))
    .flatMap(r => r.prs.map(pr => ({r, pr, run:pr.runs[0], reviewed:pr.runs.find(run => run.status === "reviewed")})))
    .sort((a,b) => (b.pr.updated_at || "").localeCompare(a.pr.updated_at || ""));
  const sample = repo?.sample;
  const note = !repo ? "Real repositories only. Sample data stays separate." : sample ?
    "Sample data only. Explore a recorded review without connecting GitHub." : repo.local ?
    "Local imports only. GitHub metadata is unavailable." :
    (repo.synced_at ? "Synced " + time(repo.synced_at) : "No GitHub sync recorded.");
  main.append(div("split page-top", div("", el("h1", "", "Pull requests"), (repo || !rows.length) && p(note)),
    repo ? actions(repo) : !viewer && !rows.length && button("Connect repository", connect, "plus", "primary")));
  if (repo?.notice) main.append(div("notice warning", repo.notice));
  if (repo) main.append(el("details", "policy",
    el("summary", "", onGitHub(repo) ? "Local selection" : "Local rules",
      badge(repo.enabled ? "Enabled" : "Disabled")),
    div("inline", "Labels", ...repo.labels.map(code),
      repo.min_lines ? "≥ " + repo.min_lines + " lines changed" : "Line threshold off",
      !viewer && onGitHub(repo) && link(baseURL(repo) + "/settings", "Check live GitHub status")),
    !viewer && onGitHub(repo) && p("Open a merged or closed PR to run EnvCert locally, independent of selection rules.")));
  if (!rows.length) {
    main.append(empty("No pull requests here yet", viewer ? "This workspace has no saved pull requests." : repo ? (sample ? "No sample history available." :
      repo.local ? "Import a review.json file to begin." : "Sync GitHub to check for recent PRs.") :
      "Connect a repository or open a connected workspace to sync or import reviews."));
    return;
  }
  const totals = stats([
    ["PRs", rows.length], ["With reports", rows.filter(x => x.run).length],
    ["With PR test misses", rows.filter(x => x.run?.survived).length, "missed-count"]
  ]);
  if (repo) totals.append(main.querySelector(".policy"));
  main.append(totals);
  if (rows.some(({r,pr}) => historical(r,pr))) {
    const progress = div("");
    main.append(progress);
    async function checkQueue() {
      if (!progress.isConnected) return;
      try {
        const {jobs} = await api("history");
        if (!progress.isConnected) return;
        const visible = jobs.filter(job => rows.some(({r,pr}) => r.id === job.repo && pr.number === job.number));
        if (visible.some(job => job.run && !rows.some(({pr}) => pr.runs.some(run => run.id === job.run)))) {
          await load();
          return;
        }
        const active = visible.filter(job => job.active);
        progress.replaceChildren(...active.map(job => {
          const r = repos.find(item => item.id === job.repo);
          return div("notice", link(prURL(r,job), r.name + " #" + job.number), " · ", job.detail);
        }));
        if (active.length) setTimeout(checkQueue, 2500);
      } catch (error) { progress.textContent = "Unable to refresh local review progress."; }
    }
    checkQueue();
  }
  const results = div("results");
  const search = el("input", {type:"search", "aria-label":"Search pull requests", placeholder:"Search title, number, label, repo…", value:params.get("q") || "", oninput:update});
  const state = select("PR state", [["","All states"],["open","Open"],["merged","Merged"],["closed","Closed"],["unknown","Unknown"]], params.get("state"), update);
  const eligibility = select("Eligibility", [["","Any eligibility"],["eligible","Eligible"],["skipped","Skipped"],["disabled","Disabled"],["closed","Closed"],["unknown","Unknown"]], params.get("eligibility"), update);
  const historyFilter = select("Review history", [["","Any review"],["local","Local replays"],["ever","Ever reviewed"],["reviewed","Latest reviewed"],
    ["incomplete","Latest incomplete"],["skipped","Latest skipped"],["none","No review report"],
    ["old","Older revision"],["miss","Missed by PR tests"]], params.get("review"), update);
  function update() {
    const query = new URLSearchParams();
    const values = {q:search.value, state:state.value, eligibility:eligibility.value, review:historyFilter.value};
    for (const [key,value] of Object.entries(values)) if (value) query.set(key, value);
    history.replaceState(null, "", location.hash.split("?")[0] + (query.size ? "?" + query : ""));
    const found = rows.filter(({r,pr,run,reviewed}) => {
      const text = [r.name,pr.title,"#" + pr.number,pr.head,...pr.runs.map(run => run.head),...pr.labels,...pr.issues.flatMap(i => ["#" + i.number,...i.labels])].join(" ");
      if (!text.toLowerCase().includes(values.q.trim().toLowerCase())) return false;
      if (state.value && pr.state !== state.value) return false;
      if (eligibility.value && pr.eligibility !== eligibility.value) return false;
      const f = historyFilter.value;
      if (f === "local") return pr.runs.some(r => r.source === "Local replay");
      if (f === "ever") return reviewed;
      if (f === "skipped" && !run) return pr.activity?.status === "review skipped";
      return !f || (f === "none" ? !run : f === "old" ? old(pr,run) : f === "miss" ? run?.survived : run?.status === f);
    });
    const body = found.map(({r,pr,run,reviewed}) => [
      div("pr-title", icon("pull"), div("", link(prURL(r,pr), pr.title || "Untitled PR"),
        p((repo ? "" : r.name + " · ") + "#" + pr.number + " · " + pr.state),
        (old(pr,run) || old(pr,reviewed)) && p(r.local ? "Latest import · " : "Current head · ", code(short(pr.head))))),
      el("details", "why", el("summary", "", badge(pr.eligibility)), p(pr.reasons.join(" · "))),
      run ? div("latest", badge(run.status), old(pr,run) ?
        el("p", "missed-count", "Older revision · ", code(short(run.head))) : "",
        run.source === "Local OMP" ? p(run.provider === "openrouter" ? "OMP · OpenRouter" : "Local OMP") :
          ["Local replay","Local import"].includes(run.source) && p(run.source),
        reviewed && run !== reviewed && p(link(prURL(r,pr) + "/runs/" + reviewed.id + "/tests", "Prior review · " + short(reviewed.head)))) : activity(r,pr),
      run && run.status !== "skipped" ? div("outcomes", link(prURL(r,pr) + "/runs/" + run.id + "/tests",
        run.tests + (run.tests === 1 ? " test" : " tests")),
        p(run.killed + " caught · ", el("span", run.survived ? "missed-count" : "", run.survived + " missed"),
          (run.unknown ? " · " + run.unknown + " unknown" : "") + (run.equivalent ? " · " + run.equivalent + " equivalent" : "")),
        run.source === "Local OMP" && p(link(prURL(r,pr) + "/runs/" + run.id + "/suggestions",
          "OMP caught " + run.caught + " of " + run.survived + (run.survived === 1 ? " miss" : " misses"),
          run.caught === run.survived ? "omp-link" : "omp-link partial", "spark")),
        run.diagnostics > 0 && p("Collection or runner issue")) : "—",
      div("date", el("span", {title:time(pr.updated_at)}, day(pr.updated_at)),
        pr.runs.length > 0 && p(pr.runs.length + (pr.runs.length === 1 ? " report" : " reports"))),
      link(prURL(r,pr), el("span", "sr", "Open PR #" + pr.number), "go", "right")
    ]);
    clear.hidden = !query.size;
    results.replaceChildren(body.length ? table(["Pull request","Local rules","Latest run","Evidence","Updated",""], body, "history") :
      empty("No matching PRs", "Try another search or clear the filters."));
  }
  const clear = button("Clear", () => {
    search.value = state.value = eligibility.value = historyFilter.value = "";
    update();
  }, "", "quiet");
  const filter = (symbol,input) => div("filter", icon(symbol), input);
  main.append(div("filters", div("search", icon("search"), search), filter("pull",state),
    filter("settings",eligibility), filter("history-clock",historyFilter), clear), results);
  if (!viewer && repo?.has_more && onGitHub(repo)) {
    main.append(div("split older", p("Sync refreshes the 100 most recently updated PRs."),
      button("Load older PRs", () => save("repos/" + repo.id + "/older", {}), "import")));
  }
  update();
}

function preview(pr, rules) {
  if (!rules.enabled) return ["disabled", "Review selection is off."];
  if (["closed","merged"].includes(pr.state)) return ["closed", "PR is " + pr.state + "."];
  if (pr.state === "unknown" || pr.complete === false) return ["unknown", "Missing GitHub metadata."];
  const matches = [];
  const wanted = new Set(rules.labels.map(label => label.toLowerCase()));
  for (const item of [pr, ...pr.issues]) {
    for (const label of item.labels) if (wanted.has(label.toLowerCase())) {
      matches.push((item === pr ? "PR" : "Issue #" + item.number) + " label · " + label);
    }
  }
  const lines = pr.additions != null && pr.deletions != null;
  if (rules.min_lines && lines && pr.additions + pr.deletions >= rules.min_lines) {
    matches.push((pr.additions + pr.deletions) + " lines changed");
  }
  if (matches.length) return ["eligible", matches.join(" · ")];
  if (rules.min_lines && !lines) return ["unknown", "Line count unavailable."];
  return ["skipped", "No rule matched."];
}
const variableNames = ["ENVCERT_REVIEW","ENVCERT_LABELS","ENVCERT_MIN_LINES"];
const operationNames = {install:"Open setup PR", merge:"Merge setup PR", apply:"Apply saved settings",
  "omp-on":"Enable paid OMP", "omp-off":"Disable OMP"};
const inferenceNote = "OMP generation starts off. It requires separate approval and a protected GitHub environment.";

function variableTable(status, changedOnly = false) {
  const names = variableNames.filter(name => !changedOnly || status.changes.includes(name));
  return table(["Variable","GitHub","Saved draft"], names.map(name => [
    code(name),
    status.variables ? code(status.variables[name] ?? "Unset") : "Unknown",
    el("code", status.changes.includes(name) ? "changed" : "", status.draft[name])
  ]), "variables");
}
function setupPR(repo, pr) {
  if (!Number.isSafeInteger(pr?.number) || pr.number < 1) return null;
  const slug = repo.name.split("/").map(encodeURIComponent).join("/");
  return el("a", {href:"https://github.com/" + slug + "/pull/" + pr.number, target:"_blank", rel:"noopener noreferrer"},
    "Setup PR #" + pr.number + " · " + pr.state + " ↗");
}
function confirmChange(repo, status, op, submit) {
  const modal = el("dialog", {class:"confirmation","aria-labelledby":"confirm-title"});
  const target = el("input", {required:true, autocomplete:"off", spellcheck:"false", placeholder:repo.name});
  const verb = {install:"open PR", merge:"merge", apply:"apply", "omp-on":"enable paid OMP", "omp-off":"disable OMP"}[op];
  const confirm = el("button", {type:"submit", class:"primary", disabled:true}, "Confirm and " + verb);
  target.oninput = () => { confirm.disabled = target.value !== repo.name; };
  const plan = op.startsWith("omp-") ? div("",
    p("Change only ", code("ENVCERT_OMP_APPROVAL"), op === "omp-on" ? " to approve " : " to off.",
      op === "omp-on" && code(status.omp.model)),
    op === "omp-on" ? div("notice warning", "After environment approval, eligible same-repository PRs can send code, tests and issue text to OpenAI and incur charges. Check your provider budget first.") :
      p("Future runs use deterministic checks only. Running jobs may finish.")) :
    op === "apply" ? div("",
    status.changes.length > 0 && variableTable(status, true),
    el("ol", "", status.steps.map(step => el("li", "", step)))) :
    div("", p(code(status.setup_branch), " → ", code(status.branch)),
      op === "merge" ? p(setupPR(repo, status.pr), " · ", status.pr.method, " · ", code(status.pr.head),
        ". Required checks and branch protections still apply.") :
        p("Create or reuse the verified setup branch and open a pull request against the default branch."),
      div("files", status.files.map(path => code(path))));
  modal.append(el("form", {onsubmit:event => {
    event.preventDefault();
    if (target.value !== repo.name || busy || !modal.open) return;
    modal.close();
    submit();
  }}, el("h2", {id:"confirm-title"}, operationNames[op]), p("GitHub repository · ", el("b", "", repo.name)),
    plan, status.warnings.length > 0 && div("notice warning", list(status.warnings)),
    !op.startsWith("omp-") && !status.omp?.enabled && p(inferenceNote),
    el("label", "", "Type " + repo.name + " to confirm", target),
    div("actions", button("Cancel", () => modal.close()), confirm)));
  modal.onclose = () => modal.remove();
  main.append(modal);
  modal.showModal();
  target.focus();
}

// Remote reads and writes replace only the status panel, never the draft editor.
function actionsPanel(repo) {
  const panel = div("panel setup");
  const path = "repos/" + repo.id + "/actions";
  const reload = button("Refresh status", () => request(), "sync");
  const content = el("div", {"aria-live":"polite"});
  const unsaved = p("Save the local draft before applying changes.");
  unsaved.hidden = true;
  panel.append(div("split", el("h2", "", "GitHub Actions"), reload), content);
  let apply;
  function edited(dirty) {
    unsaved.hidden = !dirty;
    if (apply) apply.disabled = dirty;
  }
  async function request(op, statusBefore) {
    if (reload.disabled || (op && busy)) return;
    if (op) busy = true;
    $("message").replaceChildren();
    reload.disabled = true;
    content.replaceChildren(p(op ? "Waiting for GitHub…" : "Checking GitHub status…"));
    try {
      const approval = op === "omp-on" ? {model:statusBefore.omp.model, approve_paid:true} : {};
      const status = op ? await api(path + "/" + op, {name:repo.name, token:statusBefore.token, ...approval}) : await api(path);
      if (status.name.toLowerCase() !== repo.name.toLowerCase()) throw new Error("Repository identity changed. Refresh the local data.");
      display(status);
    } catch (error) {
      content.replaceChildren(div("notice error", error.message, p("Refresh status before retrying.")));
    } finally {
      reload.disabled = false;
      if (op) busy = false;
    }
  }
  function display(status) {
    function action(op) {
      if (status[op] !== true || !status.token || status.private !== true) return null;
      const start = () => confirmChange(repo, status, op, () => request(op, status));
      return button(operationNames[op], start, op === "apply" ? "settings" : "pull", "primary");
    }
    apply = status.variables && action("apply");
    edited(!unsaved.hidden);
    const drift = status.variables ? (status.changes.length ? "Changes pending" : "In sync") : "unknown";
    const selection = status.selection_enabled === true ? "Enabled" : status.selection_enabled === false ? "Disabled" : "unknown";
    const policy = status.actions_enabled === false ? "Repository Actions disabled" :
      status.actions_enabled !== true ? "Repository Actions policy unconfirmed" :
      status.workflow ? "Workflow state · " + status.workflow.replaceAll("_", " ") : "Repository Actions enabled";
    content.replaceChildren(div("setup-grid",
      div("", div("inline", el("h3", "", "Workflow"), badge(status.state), setupPR(repo,status.pr)),
        p(status.detail), p("Default branch · ", code(status.branch || "Unknown")),
        el("p", status.actions_enabled === true ? "" : "policy-alert", policy),
        status.state === "pending" && p("Merging requires the repository’s branch checks."),
        div("actions", action("install"), action("merge"))),
      div("", div("inline", el("h3", "", "Repository variables"), badge(drift)),
        p("GitHub review selection · ", badge(selection)),
        variableTable(status), div("actions", apply, unsaved))),
      status.omp ? el("details", {class:"omp-settings", open:status.omp.enabled},
        el("summary", "", "Optional OMP generation · ", status.omp.enabled ? "Approved" : "Off"),
        status.omp.model && p("Model · ", code(status.omp.model)), p(status.omp.detail),
        p("Keep credentials in GitHub. Approved runs can share code and incur charges."),
        div("actions", action("omp-on"), action("omp-off"))) : p(inferenceNote));
    if (status.warnings.length) content.append(div("notice warning", list(status.warnings)));
    if (status.error || status.message) content.append(div(status.error ? "notice error" : "notice", status.error || status.message));
  }
  request();
  return {panel, edited};
}

function settings(repo) {
  const enabled = el("input", {type:"checkbox", checked:repo.enabled, role:"switch"});
  const labels = el("input", {value:repo.labels.join(", "), placeholder:"envcert, test-review"});
  const threshold = el("input", {type:"number", min:0, max:1000000000, step:1, required:true, value:repo.min_lines});
  const result = div("panel");
  const remote = onGitHub(repo) ? actionsPanel(repo) : null;
  const submit = el("button", {type:"submit", class:"primary"}, remote ? "Save draft" : "Save settings");
  function read() {
    return {enabled:enabled.checked, labels:labels.value.split(",").map(s => s.trim()).filter(Boolean),
      min_lines:Number(threshold.value)};
  }
  function change() {
    const rules = read();
    const dirty = rules.enabled !== repo.enabled || rules.labels.join(",") !== repo.labels.join(",") ||
      rules.min_lines !== repo.min_lines || !threshold.validity.valid;
    form.toggleAttribute("data-edited", dirty);
    remote?.edited(dirty);
    const invalid = !rules.labels.length || rules.labels.length > 30 || rules.labels.some(label => [...label].length > 50);
    labels.setCustomValidity(invalid ? "Set 1–30 labels, up to 50 characters each." : "");
    submit.disabled = !labels.validity.valid || !threshold.validity.valid;
    const rows = repo.prs.map(pr => {
      const [outcome,reason] = preview(pr,rules);
      return [link(prURL(repo,pr), "#" + pr.number + " " + pr.title), badge(outcome), reason];
    });
    result.replaceChildren(el("h2", "", "Eligibility preview"),
      p("Uses the latest local metadata. Saved runs stay unchanged."),
      submit.disabled ? el("p", "error", invalid ? labels.validationMessage : threshold.validationMessage) :
        rows.length ? table(["PR","Preview","Reason"], rows) : empty("No PRs to preview", "Sync or import a review first."));
  }
  const form = el("form", {class:"panel", oninput:change, onsubmit:async event => {
    event.preventDefault();
    if (busy) return;
    form.inert = true;
    try { await save("repos/" + repo.id + "/settings", read()); }
    finally { form.inert = false; }
  }}, el("h2", "", remote ? "Selection draft" : "Selection rules"),
    remote && p("Saving is local. Apply the saved draft separately to change GitHub."),
    el("label", "check", enabled, "Enable review selection"),
    el("label", "", "Labels", labels), p("Comma-separated. Match any label on the PR or a linked issue."),
    el("label", "", "Minimum changed lines", threshold),
    p("Optional. Additions plus deletions across the PR. Meeting this threshold also qualifies an unlabeled PR. Use 0 to turn it off."),
    div("actions", submit, link(baseURL(repo), "Cancel", "button")));
  main.append(div("split page-top", div("", el("h1", "", "Repository settings"), p(repo.name)),
    link(baseURL(repo), "Back to pull requests", "button")));
  if (remote) main.append(remote.panel);
  main.append(div("settings", form, result));
  change();
}

function testView(report) {
  const tests = report.tests || [];
  const changes = Object.entries(report.test_changes || {}).filter(([name]) => !tests.some(t => t.name === name || t.name.startsWith(name + "[")));
  const scope = [
    ["Functions", report.targets], ["Test files", report.test_files], ["Packs", report.packs],
    ["Runner", report.runner ? [report.runner] : []]
  ];
  const passed = tests.filter(t => t.head === "pass").length;
  const regressions = tests.filter(t => t.base === "fail" && t.head === "pass").length;
  return div("evidence", div("panel",
    tests.length > 0 && div("inline test-total", el("b", "", passed + " of " + tests.length + " passed on patch"),
      el("span", "muted", regressions + " failed an assertion on base and passed on patch")),
    Array.isArray(report.diagnostics) && report.diagnostics.length > 0 && el("details", "", el("summary", "", "Collection and runner diagnostics"),
      report.diagnostics.map(t => el("pre", "note", t?.detail))),
    tests.length || changes.length ? table(["Test","Change","Base","Patch"], [
      ...tests.map(t => [div("", code(t.name), t.detail && el("details", "", el("summary", "", "Details"), el("pre", "note", t.detail))), t.change || "—", badge(t.base), badge(t.head)]),
      ...changes.map(([name,change]) => [code(name), change, "—", "—"])
    ]) : empty("No test results", "See the run status and gaps above.")),
    el("details", "panel scope-info", el("summary", "", "Review scope"), scope.map(([label,items]) =>
      div("scope", el("h3", "", label), items?.length ? items.map(item => code(item)) : "None recorded"))));
}
function assertionLine(suggestion) {
  return suggestion.code?.split("\n").find(line => line.trim().startsWith("assert "))?.trim();
}
function variantView(report) {
  const variants = report.variants || [];
  const order = ["survived","unknown","killed","equivalent"];
  const rows = div("variant-list");
  const tests = new Map((report.tests || []).map(t => [t.name, t.head]));
  const filter = select("Variant result", [["","All variants"], ...order.map(s => [s, variantLabel(s)])], "", draw);
  function draw() {
    const matching = variants.filter(v => !filter.value || v.status === filter.value)
      .sort((a,b) => order.indexOf(a.status) - order.indexOf(b.status));
    rows.replaceChildren(...matching.map((v,i) => {
      const actual = new Map(Object.entries(v.tests || {}));
      const names = new Set([...tests.keys(), ...actual.keys()]);
      const outcomes = Array.from(names, name => {
        const [status, detail] = actual.get(name) || ["missing",""];
        const patch = tests.get(name) || "missing";
        const outcome = patch !== "pass" ? "Not comparable" : status === "fail" ? "Caught" : status === "pass" ? "Missed" : "Not comparable";
        return [div("", code(name), detail && el("details", "", el("summary", "", "Details"), el("pre", "note", detail))), badge(patch), badge(status), badge(outcome)];
      });
      const caught = (report.suggestions || []).filter(s => s.kills?.includes(v.id));
      const unresolved = (report.suggestions || []).filter(s => s.variants?.[v.id] && !["pass","fail"].includes(s.variants[v.id][0]));
      const diff = v.change && diffView(v.change);
      const original = (v.detail || "").replace(v.witness || "", "").trim();
      return el("details", {class:"panel", open:i === 0}, el("summary", "", badge(v.status), v.description,
        caught.length > 0 ? el("span", "rerun", icon("spark"), "Caught on rerun") :
          unresolved.length > 0 && el("span", "rerun pending", icon("alert"), "Inconclusive rerun")),
        p(code(v.target), " · ", code(v.id)), diff,
        v.witness && div("notice warning", el("b", "", "Observed difference"), p(v.witness)),
        (!caught.length || !actual.size) && original && p(original),
        unresolved.length > 0 && el("details", "trace", el("summary", "", "Inconclusive reruns · " + unresolved.length),
          unresolved.map(s => div("", s.title, " · ", badge(s.variants[v.id][0]), el("pre", "note", s.variants[v.id][1])))),
        actual.size ? el("details", "observations", el("summary", "", "PR test outcomes · " + outcomes.length),
          caught.length > 0 && original && p("Original measurement · ", original),
          table(["PR test","Patch","Variant","Result"], outcomes)) : p("No per-test execution data recorded."),
        caught.length > 0 && div("notice", "Caught by suggested tests", list(caught.map(s => {
          const check = report.agent?.protocol === "independent-assertions" && assertionLine(s);
          return check ? el("code", "", python(check)) : s.title;
        }))));
    }));
    if (!matching.length) rows.append(empty("No matching variants", "No variant results in this selection."));
  }
  draw();
  return div("", div("split variant-heading", p("Caught means a passing patch test failed an assertion on the variant. A miss alone does not prove a bug."), filter), rows);
}
function testPull(repo, pr, run, selected, saved) {
  const path = "repos/" + repo.id + "/prs/" + pr.number + "/runs/" + run.id + "/tests/";
  const target = {name:repo.name, selected};
  const modal = el("dialog", {class:"test-pull", "aria-labelledby":"pull-title"});
  const title = el("h2", {id:"pull-title"}, "Check selected tests");
  const body = div("");
  const cancel = button("Cancel", () => modal.close());
  const controls = div("actions", cancel);
  const close = () => modal.close();
  let creating = false;
  modal.append(title, p(el("b", "", repo.name), " · From #" + pr.number + " · Run " + run.id), body, controls);
  modal.onclose = () => modal.remove();
  modal.oncancel = e => { if (creating) e.preventDefault(); };
  main.append(modal);
  modal.showModal();

  function existing(number, created) {
    title.textContent = created ? "Pull request opened" : "Pull request already exists";
    body.replaceChildren(div("notice", "Verified the selected tests on the GitHub branch. Review checks and approvals on GitHub."));
    controls.replaceChildren(button("Done", close), link("https://github.com/" + repo.name + "/pull/" + number,
      "View PR #" + number, "button primary"));
    saved({number,selected});
  }
  async function create(plan) {
    creating = true;
    controls.replaceChildren(p("Opening and verifying the PR on GitHub…"));
    try {
      const result = await api(path + "create", {...target, confirm:repo.name, token:plan.token, expires:plan.expires});
      existing(result.number, true);
    } catch (err) {
      body.append(div("notice error", err.message, p("Check GitHub before retrying. A branch or PR may already exist.")));
      controls.replaceChildren(cancel, button("Check again", preview));
    } finally { creating = false; }
  }
  async function preview() {
    controls.replaceChildren(cancel);
    body.replaceChildren(div("notice", "Checking the default branch and running the selected tests in offline Docker…",
      p("No GitHub writes or model calls.")));
    try {
      const plan = await api(path + "preview", target);
      if (!modal.isConnected || !modal.open) return;
      if (plan.existing) return existing(plan.existing, false);
      title.textContent = "Review pull request";
      const passed = Boolean(plan.token);
      body.replaceChildren(
        div("notice" + (passed ? " success" : " error"),
          el("b", "", passed ? selected.length + " of " + selected.length + " selected tests passed" : "Unable to verify the selection"),
          p("Checked on ", code(plan.base), " at ", code(short(plan.sha)), " in offline Docker. Only this file ran."),
          el("details", "", el("summary", "", "Test results"), plan.results.map(t =>
            div("test-outcome", badge(t.status), code(t.name), t.note && el("pre","note", t.note))))),
        projectInfo(plan.project),
        div("inline", code(plan.branch), " → ", code(plan.base)),
        el("h3", "", plan.title), p(plan.body),
        div("split", el("b", "", "New file"), code(plan.path)),
        diffView(plan.diff),
        passed ? p((plan.reuse ? "Reuse the verified branch" : "Create a branch and one commit") +
          " and open a PR in " + repo.name + ". GitHub may run CI and notify reviewers. No automatic merge.") :
          p("Review the test results and change your selection before opening a PR."));
      controls.replaceChildren(button("Back to tests", close));
      if (passed) controls.append(button("Open PR in " + repo.name, () => create(plan), "pull", "primary"));
    } catch (err) {
      body.replaceChildren(div("notice error", err.message));
      controls.replaceChildren(cancel, button("Retry preview", preview));
    }
  }
  preview();
}

function suggestionView(report, repo, pr, run) {
  const suggestions = report.suggestions || [];
  const selectable = !viewer && onGitHub(repo) && run.source === "Local OMP" && !old(pr,run) &&
    report.agent?.protocol === "independent-assertions";
  const choices = new Map();
  const indices = () => Array.from(choices.keys()).filter(i => choices.get(i).checked);
  const hits = ids => new Set(ids.flatMap(i => suggestions[i].kills || []));
  const info = el("div", {class:"pick-info","aria-live":"polite"});
  const bar = div("panel split picks");
  const preview = button("Preview PR", () => testPull(repo, pr, run, indices(), saved => {
    run.test_pr = saved;
    draw();
  }), "pull", "primary");
  function select(ids) {
    choices.forEach((box,i) => { box.checked = ids.includes(i); });
    draw();
  }
  function draw() {
    const ids = indices();
    choices.forEach(box => box.closest(".proposal").classList.toggle("chosen", box.checked));
    preview.disabled = ids.length === 0;
    info.replaceChildren(el("b", "", ids.length ? ids.length + " selected · " + hits(ids).size + " of " + run.survived +
      (run.survived === 1 ? " miss caught" : " misses caught") : "Select tests for a PR"),
      p("Preview checks the selection on today’s default branch. No model call."));
    if (run.test_pr) info.append(link("https://github.com/" + repo.name + "/pull/" + run.test_pr.number,
      "View PR #" + run.test_pr.number + " · " + run.test_pr.selected.length + " tests"));
  }
  const cards = suggestions.map((s,i) => {
    const variants = Object.entries(s.variants || {});
    const inconclusive = variants.some(([, [outcome]]) => !["pass","fail"].includes(outcome));
    const rows = variants.map(([id,[outcome,note]]) => [code(id), badge(outcome),
      div("", s.kills?.includes(id) ? badge("Caught") : outcome === "pass" ? "No catch" : badge("Inconclusive"),
        note && el("details", "trace", el("summary", "", "Details"), el("pre", "note", note)))]);
    const box = el("input", {type:"checkbox", onchange:draw});
    const eligible = selectable && s.head === "pass";
    if (eligible) choices.set(i, box);
    const assertion = assertionLine(s);
    const heading = eligible ? el("label", "check", box, s.title) : el("h3", "", s.title);
    return div("proposal",
      div("split", heading, div("inline", s.kills?.length > 0 && badge("Caught " + s.kills.length),
        inconclusive && badge("Inconclusive"),
        (!s.kills?.length || s.status !== "confirmed") && !inconclusive && badge(s.status))),
      assertion && el("code", "assertion", python(assertion)),
      selectable && !eligible && p("Excluded because it did not pass on the patch."),
      el("details", {open:!selectable || !eligible}, el("summary", "", "Code and evidence",
        el("span", "inline", "Base", badge(s.base), "Patch", badge(s.head))),
        s.code && el("pre", "source", python(s.code)), p(s.rationale),
        s.detail && el("details", "trace", el("summary", "", "Execution details"), el("pre","note",s.detail)),
        variants.length > 0 && table(["Rerun on variant","Test result","Evidence"], rows),
        !variants.length && s.kills?.length > 0 && div("notice", "Caught on rerun", list(s.kills))));
  });
  if (choices.size) {
    // At most nine independent assertions. Find a smallest subset covering every recorded catch.
    const all = Array.from(choices.keys());
    const count = hits(all).size;
    let best = all;
    for (let mask = 1; count && mask < 2 ** all.length; mask++) {
      const subset = all.filter((_,i) => mask & (1 << i));
      if (subset.length < best.length && hits(subset).size === count) best = subset;
    }
    bar.append(info, div("actions", button("Clear", () => select([]), "", "quiet"),
      count > 0 && best.length < all.length && button("Select " + best.length + " for " + count +
        (count === 1 ? " catch" : " catches"), () => select(best)),
      button("Select all", () => select(all)), preview));
    draw();
  }
  const skipped = report.agent?.duplicates_skipped;
  return div("", el("details", {class:"generation",open:!selectable || !suggestions.length},
    el("summary", "", "Test generation", badge(report.agent?.status), report.agent?.model && code(report.agent.model),
      skipped > 0 && (skipped + (skipped === 1 ? " duplicate skipped" : " duplicates skipped"))),
    p(report.agent?.detail),
    suggestions.length > 0 && !viewer && !selectable && p("PR creation requires individual tests from a current dashboard OMP run."),
    viewer && run.test_pr && link("https://github.com/" + repo.name + "/pull/" + run.test_pr.number,
      "View PR #" + run.test_pr.number + " · " + run.test_pr.selected.length + " tests")),
    !suggestions.length && (skipped > 0
      ? empty("No new tests to run", "Only repeated checks were recognized. Review the missed variants.")
      : empty("No suggestions recorded", "Review the PR tests and variant outcomes.")),
    choices.size > 0 && bar, cards.length > 0 && div("proposals", cards));
}
// Explicit local replays are separate from GitHub Actions selection and configuration.
const historical = (repo, pr) => !viewer && onGitHub(repo) && ["merged", "closed"].includes(pr.state) && pr.head;
function historyPanel(repo, pr, run) {
  const panel = div("replay");
  const note = el("p", {"aria-live":"polite"}, "Checking the local queue…");
  const measurement = run?.source === "Local replay" ? run.id : run?.measurement;
  const baseline = pr.runs.find(r => r.source === "Local replay" && r.head === pr.head &&
    r.base === run?.base && r.survived && (!measurement || r.id === measurement));
  const start = button("Run EnvCert", () => confirm(false), "play", "primary");
  const generate = button("Generate & run tests", () => confirm(true), "spark", "primary");
  const repeat = button("Replay assertions", () => confirm(true, true), "history-clock");
  start.disabled = generate.hidden = repeat.hidden = repeat.disabled = true;
  start.dataset.command = "play";
  repeat.dataset.command = "history-clock";
  generate.dataset.command = "spark";
  const more = button("", commands, "more");
  more.title = "More review actions";
  more.setAttribute("aria-label", more.title);
  more.setAttribute("aria-haspopup", "dialog");
  more.hidden = true;
  const secondary = div("", repeat);
  secondary.hidden = true;
  const actions = div("actions", start, generate, more, secondary);
  panel.append(actions, note);
  let image, omp, project, watching = false;
  function confirm(onlyMisses, saved = false) {
    const modal = el("dialog", {class:"confirmation historical","aria-labelledby":"history-title"});
    const auto = el("input", {type:"checkbox"});
    const paid = !saved && omp?.provider === "openrouter";
    const paidLabel = "Run with paid OpenRouter";
    const launch = button(saved ? "Replay locally" : onlyMisses ? (paid ? paidLabel : "Run OMP locally") : "Run locally", async () => {
      modal.close();
      start.disabled = repeat.disabled = generate.disabled = true;
      note.textContent = "Starting local review…";
      const request = {name:repo.name, head:pr.head};
      if (project) request.project = project.sha256;
      if (saved) request.saved = run.id;
      else if (onlyMisses || auto.checked) request.omp = omp;
      if (paid && request.omp) request.confirmation = crypto.randomUUID();
      if (onlyMisses) request.measurement = baseline.id;
      try {
        await api("repos/" + repo.id + "/prs/" + pr.number + "/review", request);
        watching = true;
        poll();
      } catch (error) { failed(error.message); }
    }, "", "primary");
    if (paid && !onlyMisses) auto.onchange = () => {
      launch.textContent = auto.checked ? paidLabel : "Run locally";
    };
    modal.append(el("h2", {id:"history-title"}, saved ? "Replay saved assertions" : onlyMisses ? "Test missed variants with OMP" : "Run EnvCert locally?"),
      p(el("b", "", repo.name + " #" + pr.number), " · ", code(short(pr.head)), " · ", pr.state),
      onlyMisses ? p("Rebuild the ", el("b", "", baseline.survived + " missed variants"),
        " from local measurement #" + baseline.id + ". Earlier suggestions stay out of the prompt.") :
        p("Fetch the original PR and merge base from GitHub. Execute changed Python tests on both revisions and generated variants in offline Docker containers. Image · ", code(image)),
      projectInfo(project),
      saved ? div("notice", "Run each assertion from OMP run #" + run.id + " independently in offline Docker. No new model call. Failed patch assertions stay visible and receive no credit.") :
      omp ? div("notice", !onlyMisses && el("label", "check", auto, "Automatically test missed variants with OMP"),
        paid ? div("", p(el("b", "", "Paid OpenRouter · "), code(omp.model)),
          p("Generating tests sends private source, test, PR and issue excerpts, missed diffs and probe observations to OpenRouter and Modal. One paid request, up to 3,072 output tokens. Zero data retention requested. No automatic retry.")) :
          div("", p("Local model · ", code(omp.model), " on port " + omp.port),
            p("OMP uses PR and issue excerpts, functions, tests, variant changes and probe observations to write assertions.")),
        p("EnvCert filters repeated checks and tests up to three new assertions per function. Tests that pass on the patch run against the base and each miss in offline Docker.")) :
        p("OMP is off. Start the dashboard with --history-omp-model or --history-openrouter-model."),
      p("No GitHub writes or hosted workflows. Reports stay on this computer."),
      div("actions", button("Cancel", () => modal.close()), launch));
    modal.onclose = () => modal.remove();
    main.append(modal);
    modal.showModal();
  }
  function failed(text) {
    note.textContent = text;
    note.classList.add("missed-count");
    start.disabled = repeat.disabled = generate.disabled = !image;
  }
  async function poll() {
    if (!panel.isConnected) return;
    try {
      const status = await api("history");
      if (!panel.isConnected) return;
      if (status.projects && !image) {
        project = (await api("repos/" + repo.id + "/project")).project;
        if (!panel.isConnected) return;
      }
      image = project?.image || status.image;
      omp = status.omp;
      const job = status.jobs.find(j => j.repo === repo.id && j.number === pr.number);
      note.classList.remove("missed-count");
      start.disabled = repeat.disabled = generate.disabled = Boolean(job?.active);
      generate.hidden = !baseline || !omp || job?.active === true;
      more.hidden = generate.hidden;
      if (!generate.hidden) secondary.append(start);
      else actions.prepend(start);
      if (job?.active) {
        watching = true;
        start.textContent = "In progress";
        note.textContent = job.detail + ". You can leave this page.";
        setTimeout(poll, 2000);
        return;
      }
      start.textContent = pr.runs.some(r => r.source === "Local replay") ? "Run again" : "Run EnvCert";
      if (watching && !job) return failed("Review interrupted. Check saved history before retrying.");
      if (job?.run && (watching || !pr.runs.some(r => r.id === job.run))) {
        history.replaceState(null, "", prURL(repo,pr) + "/runs/" + job.run + (job.generated ? "/suggestions" : "/tests"));
        await load();
        return;
      }
      if (job?.error) return failed(job.error);
      const provider = omp?.provider === "openrouter" ? "Paid OpenRouter" : "Local OMP";
      note.textContent = baseline && omp ? "Next run · " + provider : baseline ?
        "OMP is off. Configure a model to generate tests." : "";
      more.hidden = generate.hidden && repeat.hidden;
    } catch (error) { failed("Unable to check the local queue. Refresh to retry. " + error.message); }
  }
  main.querySelector(".page-top").append(panel);
  poll();
  return baseline && run?.source === "Local OMP" ? repeat : null;
}

async function detail(repo, pr, path, current) {
  const run = path[4] === "runs" ? pr.runs.find(r => String(r.id) === path[5]) : pr.runs[0];
  const tab = path[6] || "tests";
  const root = prURL(repo,pr) + "/runs/";
  const currentHead = (repo.local ? "Latest import · " : "Current head · ") + short(pr.head);
  const metadata = [pr.state, (!run || old(pr,run)) && currentHead, pr.additions != null && pr.deletions != null &&
    "+" + pr.additions + " −" + pr.deletions].filter(Boolean).join(" · ");
  main.append(div("split page-top", div("", el("h1", "", pr.title), p(metadata),
    el("details", "current", el("summary", "", "Local eligibility", badge(pr.eligibility)), p(pr.reasons.join(" · ")),
      p("PR labels · " + (pr.labels.join(", ") || "None recorded") +
        pr.issues.map(i => "   /   Issue #" + i.number + " · " + (i.labels.join(", ") || "No labels")).join("")),
      !viewer && link(baseURL(repo) + "/settings", "Selection rules", "", "settings")))));
  const repeat = historical(repo, pr) && historyPanel(repo, pr, run);
  if (!run) {
    if (!pr.runs.length && pr.activity) {
      main.append(div("panel", activity(repo,pr), p(pr.activity.status === "review skipped" ?
        "GitHub completed selection and skipped the review job. No tests or model ran in that workflow." :
        "No matching report is saved. Workflow status alone cannot establish test results.")));
    } else {
      main.append(empty(pr.runs.length ? "Run unavailable" : "No review evidence here",
        viewer ? "No report saved in this workspace." : historical(repo, pr) ? "Run EnvCert above to save a local review, or import an existing report." :
        "A run may exist elsewhere. Check GitHub Actions or import the matching review.json."));
    }
    if (pr.runs.length) main.append(link(prURL(repo,pr), "Latest available run", "button"));
    if (!viewer) main.append(actions(repo));
    return;
  }
  const pick = select("Saved review run", pr.runs.map(r => {
    const revision = (old(pr,r) ? "Older revision · " : "") + short(r.head);
    const label = r.source === "Local OMP" ?
      ["#" + r.id, r.caught + "/" + r.survived + " caught",
        r.provider === "openrouter" ? "OMP · OpenRouter" : "Local OMP", old(pr,r) && revision, day(r.created_at)] :
      [time(r.created_at), revision, r.status, r.stage, r.source,
        r.run_id ? "#" + r.run_id + " attempt " + r.attempt : "local " + r.id];
    return [String(r.id), label.filter(Boolean).join(" · ")];
  }), String(run.id), e => { location.hash = root + e.target.value + "/" + tab; });
  const runPicker = div("inline run", icon("history-clock"), pick);
  const report = await api("runs/" + run.id + "/view");
  if (current !== page) return;
  if (repeat && report.suggestions?.length && ["assertions-v2","independent-assertions"].includes(report.agent?.protocol)) {
    repeat.hidden = false;
    main.querySelector(".replay [aria-haspopup]").hidden = false;
  }
  const canSelect = !viewer && tab === "suggestions" && report.agent?.protocol === "independent-assertions" &&
    run.source === "Local OMP" && !old(pr,run) && report.suggestions?.some(s => s.head === "pass");
  main.querySelector(".replay")?.classList.toggle("secondary", Boolean(canSelect));
  const tabs = [["tests","PR tests"],["variants","Variants"],["suggestions","Suggested tests"],["report","Full report"]];
  const confirmed = (report.suggestions || []).filter(s => s.status === "confirmed");
  const caughtAgain = new Set(confirmed.flatMap(s => s.kills || []));
  const variants = report.variants || [];
  const counts = key => variants.filter(v => v.status === key).length;
  const newCatches = variants.filter(v => v.status === "survived" && caughtAgain.has(v.id)).length;
  const allMissesCaught = newCatches > 0 && newCatches === counts("survived");
  const gaps = report.gaps?.length;
  const details = el("details", "review-notes", el("summary", "", icon(gaps ? "alert" : "report"),
    gaps ? "Needs attention · " + gaps : "Review details"),
    p(time(run.created_at), " · ", (report.reasons || []).join(" · ")), gaps ? list(report.gaps) : "");
  main.append(div("split report-line", runPicker, div("inline", badge(report.status),
    old(pr,run) ? [code("Base " + short(run.base) + " →"), el("span", "badge warn", "Older revision · " + short(run.head))] :
      code(short(run.base) + " → " + short(run.head)),
      run.source === "GitHub Actions" && workflowLink(repo,run.run_id)),details),
    projectInfo(["Local replay", "Local OMP"].includes(run.source) && report.historical?.project),
    report.title !== pr.title ? p("Recorded title · " + report.title) : "",
    stats([["PR tests", (report.tests || []).length], [variantLabel("killed"),counts("killed"),"caught-count"],
      [variantLabel("survived"),counts("survived"),"missed-count"],
      ["Unknown",counts("unknown")], ["Equivalent",counts("equivalent")]], true),
    run.source === "Local OMP" ? div("omp-result split" + (allMissesCaught ? "" : " partial"),
      div("inline", icon(allMissesCaught ? "done" : "alert"),
      el("b", "", "OMP caught " + newCatches + " of " + counts("survived") +
        (counts("survived") === 1 ? " missed variant" : " missed variants")),
      el("span", "", (counts("killed") + newCatches) + " of " + variants.length + " variants caught across both runs"),
      el("span", "sr", "Original PR outcomes are shown above. Each variant counts once.")),
      link(root + run.measurement + "/variants", "Original measurement"),
      tab !== "suggestions" && link(root + run.id + "/suggestions", "Generated tests"),
      report.agent.generated_by && link(root + report.agent.generated_by + "/suggestions", "Source assertions")) :
    caughtAgain.size > 0 ? div("notice", link(root + run.id + "/suggestions", "Suggested tests"),
      " caught " + caughtAgain.size + " variant" + (caughtAgain.size === 1 ? "" : "s") + " on a separate rerun. Original PR results are shown above.") : "",
    el("nav", {class:"tabs","aria-label":"Review sections"}, tabs.map(([key,label]) =>
      link(root + run.id + "/" + key, label, key === tab ? "selected" : "",
        {tests:"tests",variants:"branch",suggestions:"spark",report:"report"}[key]))));
  if (tab === "report") {
    const srcdoc = await api("runs/" + run.id + "/report", undefined, true);
    if (current === page) main.append(el("iframe", {title:"Standalone review report", sandbox:"", srcdoc}));
  }
  else main.append(tab === "variants" ? variantView(report) : tab === "suggestions" ? suggestionView(report, repo, pr, run) : testView(report));
}

async function render() {
  if (!session) return;
  if (palette.open) palette.close();
  if (workspaceDialog.open) workspaceDialog.close();
  const current = ++page;
  const [route, query] = location.hash.slice(2).split("?");
  const path = route.split("/");
  const repo = path[0] === "repos" && repos.find(r => String(r.id) === path[1]);
  const pr = path[2] === "pr" && repo && repo.prs.find(p => String(p.number) === path[3]);
  const config = path[2] === "settings";
  navigation(repo, pr, config);
  main.replaceChildren();
  main.classList.toggle("review", Boolean(pr));
  $("message").replaceChildren();
  document.title = (pr ? "#" + pr.number + " · " : "") + (repo?.name || "All repositories") + " · EnvCert";
  try {
    if (route === "all" || (repo && path.length === 2)) listing(repo, new URLSearchParams(query));
    else if (!viewer && repo && config) settings(repo);
    else if (pr) await detail(repo, pr, path, current);
    else main.append(empty("Page unavailable", "Choose a repository from the navigation."));
  } catch (error) {
    if (current === page) message("Unable to display the review. " + error.message, true);
  }
}
$("toggle").onclick = () => $("toggle").setAttribute("aria-expanded", document.body.classList.toggle("menu"));
$("repositories").onclick = closeNav;
window.onhashchange = async event => {
  const previous = new URL(event.oldURL).hash.split("/runs/")[0];
  const samePR = previous.includes("/pr/") && location.hash.split("/runs/")[0] === previous;
  const position = samePR ? window.scrollY : 0;
  await render();
  const tabs = main.querySelector(".tabs");
  window.scrollTo(0, tabs ? Math.min(position, tabs.offsetTop - 10) : 0);
};
function refresh() {
  if (main.querySelector("form[data-edited]")) {
    message("Save or cancel your edits before reloading local data.");
    return;
  }
  load().catch(error => {
    main.replaceChildren(empty("Cannot load the dashboard", error.message), button("Retry", refresh, "sync"));
  });
}
$("refresh").onclick = () => { workspaceDialog.close(); refresh(); };
if (sessionStorage.getItem(nonceKey)) unlock().catch(error => {
  $("pair-error").textContent = error.message;
});
