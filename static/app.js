"use strict";

const $ = (s) => document.querySelector(s);
const PAGE = 50;
const STORE_KEY = "radar.filters.v1";

const state = {
  view: "inbox",
  filters: { q: "", since: "", sort: "new", mincom: "", minscore: "", subs: [] },
  posts: [],
  total: 0,
  sel: -1,
  status: null,
  pendingNew: 0,
  unseen: 0,
  lastAction: null,
  subs: [],
};

// ---------- persistence (per-browser convenience only) ----------
try {
  const saved = JSON.parse(localStorage.getItem(STORE_KEY) || "null");
  if (saved) Object.assign(state.filters, saved.filters || {}), (state.view = saved.view || "inbox");
} catch {}
function persist() {
  try { localStorage.setItem(STORE_KEY, JSON.stringify({ view: state.view, filters: state.filters })); } catch {}
}
function notifPref() { try { return localStorage.getItem("radar.notif") === "1"; } catch { return false; } }
function setNotifPref(v) { try { localStorage.setItem("radar.notif", v ? "1" : "0"); } catch {} }

// ---------- helpers ----------
async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}
function ago(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}
function subColor(name) {
  let h = 0;
  for (const c of name.toLowerCase()) h = (h * 31 + c.charCodeAt(0)) % 360;
  return `hsl(${h} 55% 42%)`;
}
function esc(s) {
  return (s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function toast(msg, undo) {
  const t = $("#toast");
  t.innerHTML = `<span>${esc(msg)}</span>` + (undo ? `<button id="undo">Undo (u)</button>` : "");
  t.classList.remove("hidden");
  if (undo) $("#undo").onclick = undoLast;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), 5000);
}

// ---------- counts / title ----------
async function loadCounts() {
  const c = await api("/api/counts");
  document.querySelectorAll("[data-count]").forEach((el) => (el.textContent = c[el.dataset.count] ?? 0));
}
function updateTitle() {
  document.title = state.unseen ? `(${state.unseen}) Reddit Radar` : "Reddit Radar";
}
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) { state.unseen = 0; updateTitle(); }
});

// ---------- feed ----------
function queryString(offset) {
  const f = state.filters, p = new URLSearchParams({ status: state.view, sort: f.sort, limit: PAGE, offset });
  if (f.q) p.set("q", f.q);
  if (f.since) p.set("since_hours", f.since);
  if (f.mincom !== "") p.set("min_comments", f.mincom);
  if (f.minscore !== "" && state.status?.stats_supported) p.set("min_score", f.minscore);
  if (f.subs.length) p.set("subs", f.subs.join(","));
  return p.toString();
}

async function loadPosts(append = false) {
  const offset = append ? state.posts.length : 0;
  const token = (loadPosts.token = (loadPosts.token || 0) + 1);
  const data = await api(`/api/posts?${queryString(offset)}`);
  if (token !== loadPosts.token) return; // a newer request superseded this one
  state.total = data.total;
  state.posts = append ? state.posts.concat(data.posts) : data.posts;
  if (!append) { state.sel = -1; state.pendingNew = 0; $("#new-banner").classList.add("hidden"); }
  renderPosts();
}

function statsHtml(p) {
  const api = state.status?.stats_supported;
  const bits = [];
  if (p.score != null) bits.push(`<span title="Upvotes">⬆ ${p.score}</span>`);
  if (p.num_comments != null) bits.push(`<span title="Comments">💬 ${p.num_comments}</span>`);
  else bits.push(`<span title="Comments seen by the tracker since the post appeared (RSS mode can't see exact totals)">💬 ${p.seen_comments}${api ? "" : " seen"}</span>`);
  if (p.last_comment_utc) bits.push(`<span title="Latest comment seen">last reply ${ago(p.last_comment_utc)}</span>`);
  const ageH = (Date.now() / 1000 - p.created_utc) / 3600;
  const c = p.num_comments ?? p.seen_comments;
  if (ageH < 6 && c >= 5) bits.push(`<span class="hot">● active</span>`);
  return bits.join("");
}

function postHtml(p, i) {
  const fresh = Date.now() / 1000 - p.created_utc < 1800;
  const btn = (s, label) => `<button data-s="${s}" class="${p.status === s ? "cur" : ""}">${label}</button>`;
  const domain = p.link_url ? (() => { try { return new URL(p.link_url).hostname.replace(/^www\./, ""); } catch { return ""; } })() : "";
  return `
  <li class="post${fresh ? " fresh" : ""}${i === state.sel ? " sel" : ""}" data-i="${i}" data-id="${p.id}">
    <div class="head">
      <span class="sub" style="background:${subColor(p.subreddit)}">r/${esc(p.subreddit)}</span>
      <span title="${new Date(p.created_utc * 1000).toLocaleString()}">${ago(p.created_utc)}</span>
      ${p.author ? `<span>u/${esc(p.author)}</span>` : ""}
      ${p.flair ? `<span class="tag">${esc(p.flair)}</span>` : ""}
      ${state.view === "all" && p.status !== "inbox" ? `<span class="tag">${p.status}</span>` : ""}
    </div>
    <a class="title" href="${esc(p.permalink)}" target="_blank" rel="noopener">${esc(p.title)}${domain && !domain.includes("reddit") ? `<span class="ext">(${esc(domain)})</span>` : ""}</a>
    ${p.body ? `<div class="body" title="Click to expand">${esc(p.body)}</div>` : ""}
    <div class="stats">${statsHtml(p)}</div>
    <div class="actions">
      <a class="open" href="${esc(p.permalink)}" target="_blank" rel="noopener">Open ↗</a>
      ${btn("queue", "Queue")}${btn("acted", "Acted")}${btn("ignored", "Ignore")}
      ${p.status !== "inbox" ? btn("inbox", "↩ Inbox") : ""}
    </div>
  </li>`;
}

function renderPosts() {
  $("#posts").innerHTML = state.posts.map(postHtml).join("");
  $("#empty").classList.toggle("hidden", state.posts.length > 0);
  $("#load-more").classList.toggle("hidden", state.posts.length >= state.total);
  $("#result-count").textContent = `${state.total} post${state.total === 1 ? "" : "s"}`;
}

$("#posts").addEventListener("click", (e) => {
  const li = e.target.closest(".post");
  if (!li) return;
  const i = +li.dataset.i;
  if (e.target.matches("[data-s]")) return triage(i, e.target.dataset.s);
  if (e.target.matches(".body")) return e.target.classList.toggle("open");
  select(i);
});

async function triage(i, status) {
  const p = state.posts[i];
  if (!p || p.status === status) return;
  const prev = p.status;
  await api(`/api/posts/${p.id}/status`, { method: "POST", body: JSON.stringify({ status }) });
  state.lastAction = { id: p.id, prev };
  p.status = status;
  const label = { queue: "Queued", acted: "Marked acted", ignored: "Ignored", inbox: "Moved to inbox" }[status];
  toast(label, true);
  if (state.view !== "all" && state.view !== status) {
    const li = $(`.post[data-i="${i}"]`);
    li?.classList.add("leaving");
    await new Promise((r) => setTimeout(r, 180));
    state.posts.splice(i, 1);
    state.total -= 1;
    if (state.sel >= state.posts.length) state.sel = state.posts.length - 1;
  }
  renderPosts();
  loadCounts();
}

async function undoLast() {
  const a = state.lastAction;
  if (!a) return;
  state.lastAction = null;
  await api(`/api/posts/${a.id}/status`, { method: "POST", body: JSON.stringify({ status: a.prev }) });
  $("#toast").classList.add("hidden");
  await Promise.all([loadPosts(), loadCounts()]);
}

function select(i) {
  state.sel = Math.max(0, Math.min(i, state.posts.length - 1));
  document.querySelectorAll(".post.sel").forEach((el) => el.classList.remove("sel"));
  const li = $(`.post[data-i="${state.sel}"]`);
  if (li) { li.classList.add("sel"); li.scrollIntoView({ block: "nearest" }); }
}

document.addEventListener("keydown", (e) => {
  if (e.target.matches("input, select, textarea") || e.ctrlKey || e.metaKey || e.altKey) return;
  if (state.view === "settings") return;
  const k = e.key.toLowerCase();
  if (k === "j") select(state.sel + 1);
  else if (k === "k") select(state.sel - 1);
  else if (k === "u") undoLast();
  else if (state.sel >= 0) {
    const p = state.posts[state.sel];
    if (k === "o" && p) window.open(p.permalink, "_blank", "noopener");
    else if (k === "q") triage(state.sel, "queue");
    else if (k === "a") triage(state.sel, "acted");
    else if (k === "i") triage(state.sel, "ignored");
    else return;
  } else return;
  e.preventDefault();
});

// ---------- filters ----------
function renderChips() {
  const enabled = state.subs.filter((s) => s.enabled).map((s) => s.name);
  state.filters.subs = state.filters.subs.filter((s) => enabled.some((n) => n.toLowerCase() === s.toLowerCase()));
  const on = new Set(state.filters.subs.map((s) => s.toLowerCase()));
  $("#subchips").innerHTML =
    `<button class="chip all${on.size ? "" : " on"}" data-sub="">All subreddits</button>` +
    enabled.map((n) => `<button class="chip${on.has(n.toLowerCase()) ? " on" : ""}" data-sub="${esc(n)}">r/${esc(n)}</button>`).join("");
}
$("#subchips").addEventListener("click", (e) => {
  const b = e.target.closest(".chip");
  if (!b) return;
  const name = b.dataset.sub;
  if (!name) state.filters.subs = [];
  else {
    const i = state.filters.subs.findIndex((s) => s.toLowerCase() === name.toLowerCase());
    i >= 0 ? state.filters.subs.splice(i, 1) : state.filters.subs.push(name);
  }
  renderChips(); persist(); loadPosts();
});

function syncFilterInputs() {
  const f = state.filters;
  $("#f-q").value = f.q; $("#f-since").value = f.since; $("#f-sort").value = f.sort;
  $("#f-mincom").value = f.mincom; $("#f-minscore").value = f.minscore;
}
let qTimer;
$("#f-q").addEventListener("input", (e) => {
  clearTimeout(qTimer);
  qTimer = setTimeout(() => { state.filters.q = e.target.value.trim(); persist(); loadPosts(); }, 250);
});
for (const [id, key] of [["#f-since", "since"], ["#f-sort", "sort"], ["#f-mincom", "mincom"], ["#f-minscore", "minscore"]]) {
  $(id).addEventListener("change", (e) => { state.filters[key] = e.target.value; persist(); loadPosts(); });
}
$("#f-reset").onclick = () => {
  state.filters = { q: "", since: "", sort: "new", mincom: "", minscore: "", subs: [] };
  syncFilterInputs(); renderChips(); persist(); loadPosts();
};
$("#load-more").onclick = () => loadPosts(true);
$("#new-banner").onclick = () => { window.scrollTo({ top: 0 }); loadPosts(); };

// ---------- views ----------
function setView(view) {
  state.view = view;
  persist();
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $("#feed-view").classList.toggle("hidden", view === "settings");
  $("#settings-view").classList.toggle("hidden", view !== "settings");
  if (view === "settings") loadSettings();
  else loadPosts();
}
$("#tabs").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (b) setView(b.dataset.view);
});

// ---------- settings ----------
async function loadSubs() {
  state.subs = await api("/api/subreddits");
  renderChips();
}
async function loadSettings() {
  await loadSubs();
  const pending = new Set((state.status?.backfill_pending || []).map((s) => s.toLowerCase()));
  $("#sub-rows").innerHTML = state.subs.map((s) => {
    let health = `<span class="muted">waiting for first check</span>`;
    if (pending.has(s.name.toLowerCase())) health = "catching up…";
    else if (s.last_error) health = `<span class="bad">${esc(s.last_error)}</span>`;
    else if (s.last_ok_at) health = `<span class="good">ok</span> · backfilled ${ago(s.last_ok_at)}`;
    return `<tr>
      <td><a href="https://www.reddit.com/r/${esc(s.name)}/new/" target="_blank" rel="noopener">r/${esc(s.name)}</a></td>
      <td><label><input type="checkbox" data-toggle="${esc(s.name)}" ${s.enabled ? "checked" : ""}> ${s.enabled ? "on" : "paused"}</label></td>
      <td>${health}</td>
      <td><button class="link-btn" data-remove="${esc(s.name)}">remove</button></td>
    </tr>`;
  }).join("");
  renderSourceInfo();
}
$("#sub-rows").addEventListener("change", async (e) => {
  const name = e.target.dataset.toggle;
  if (!name) return;
  await api(`/api/subreddits/${encodeURIComponent(name)}`, { method: "PATCH", body: JSON.stringify({ enabled: e.target.checked }) });
  loadSettings();
});
$("#sub-rows").addEventListener("click", async (e) => {
  const name = e.target.dataset.remove;
  if (!name || !confirm(`Stop tracking r/${name}? Posts already collected stay in the database.`)) return;
  await api(`/api/subreddits/${encodeURIComponent(name)}`, { method: "DELETE" });
  loadSettings();
});
$("#add-sub").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#new-sub");
  try {
    const r = await api("/api/subreddits", { method: "POST", body: JSON.stringify({ name: input.value }) });
    input.value = "";
    toast(`Tracking r/${r.name} — backfilling now`);
    loadSettings();
  } catch (err) { toast(err.message); }
});

function renderSourceInfo() {
  const s = state.status;
  if (!s) return;
  $("#source-info").innerHTML = s.source === "api"
    ? `<p><b>Reddit API</b> — live upvotes and comment counts, checks every ${s.poll_interval}s, stats refreshed every 5 min for posts under 48h old.</p>`
    : `<p><b>RSS feeds</b> (no login). New posts are checked every ${Math.round(s.poll_interval / 60)} min. Upvotes aren't available, and comment counts only include comments the tracker has seen itself.</p>
       <p>Once your Reddit API app is approved, fill in <b>.env</b> in the project folder and restart the tool. It switches to the API automatically and adds live upvotes and comment counts.</p>`;
}

// ---------- status / live events ----------
function renderStatus() {
  const s = state.status;
  if (!s) return;
  const pill = $("#status-pill");
  pill.className = "pill " + (s.last_error ? "err" : s.state === "idle" ? "ok" : "busy");
  let txt = s.source.toUpperCase();
  if (s.state === "catching up") txt += ` · catching up (${s.backfill_pending.length} left)`;
  else if (s.state === "polling" || s.state === "starting") txt += " · checking…";
  else if (s.last_poll_ok) {
    txt += ` · checked ${ago(s.last_poll_ok)}`;
    if (s.next_poll) {
      const n = Math.max(0, Math.round(s.next_poll - Date.now() / 1000));
      txt += ` · next in ${n >= 60 ? Math.ceil(n / 60) + "m" : n + "s"}`;
    }
  }
  if (s.last_error) txt += ` · ${s.last_error}`;
  $("#status-text").textContent = txt;
  pill.title = s.last_error || "";
  document.querySelectorAll(".api-only").forEach((el) => el.classList.toggle("hidden", !s.stats_supported));
  const scoreOpt = $('#f-sort option[value="score"]');
  scoreOpt.disabled = !s.stats_supported;
  scoreOpt.textContent = s.stats_supported ? "Most upvotes" : "Most upvotes (needs API)";
}
setInterval(renderStatus, 15000);

function notify(ev) {
  if (!notifPref() || !("Notification" in window) || Notification.permission !== "granted") return;
  const make = (title, body, url) => {
    const n = new Notification(title, { body, tag: url || "radar-batch" });
    n.onclick = () => { window.focus(); if (url) window.open(url, "_blank", "noopener"); n.close(); };
  };
  if (ev.backfill && ev.count > 3) return make(`${ev.count} posts collected while you were away`, "Open Reddit Radar to go through them.");
  if (ev.count > 3) return make(`${ev.count} new posts`, ev.posts.map((p) => `r/${p.subreddit}: ${p.title}`).slice(0, 3).join("\n"));
  for (const p of ev.posts) make(`r/${p.subreddit}`, p.title, `https://www.reddit.com/comments/${p.id.replace("t3_", "")}/`);
}

function connect() {
  const es = new EventSource("/api/stream");
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type === "status") {
      const firstStatus = !state.status;
      state.status = ev.status;
      renderStatus();
      if (state.view === "settings") loadSettings();
      if (firstStatus) setView(state.view);
    } else if (ev.type === "new_posts") {
      loadCounts();
      notify(ev);
      if (document.hidden) { state.unseen += ev.count; updateTitle(); }
      if (state.view === "inbox" || state.view === "all") {
        if (!state.posts.length) return loadPosts();
        state.pendingNew += ev.count;
        const b = $("#new-banner");
        b.textContent = `↑ ${state.pendingNew} new post${state.pendingNew === 1 ? "" : "s"}. Click to show.`;
        b.classList.remove("hidden");
      }
    } else if (ev.type === "activity" || ev.type === "triaged") {
      loadCounts();
    }
  };
  es.onerror = () => {
    $("#status-pill").className = "pill err";
    $("#status-text").textContent = "Radar is not running. Start it with start.bat";
  };
}

// ---------- notifications toggle ----------
function renderNotifBtn() {
  const on = notifPref() && "Notification" in window && Notification.permission === "granted";
  $("#notif-btn").textContent = on ? "🔔 Alerts on" : "🔕 Alerts off";
}
$("#notif-btn").onclick = async () => {
  if (!("Notification" in window)) return toast("This browser doesn't support notifications");
  if (notifPref() && Notification.permission === "granted") { setNotifPref(false); return renderNotifBtn(); }
  const perm = await Notification.requestPermission();
  setNotifPref(perm === "granted");
  if (perm !== "granted") toast("Notifications are blocked. Allow them in the browser's site settings.");
  renderNotifBtn();
};
$("#poll-now").onclick = async () => { await api("/api/poll-now", { method: "POST" }); toast("Checking Reddit now…"); };

// ---------- boot ----------
syncFilterInputs();
renderNotifBtn();
loadSubs().then(loadCounts);
connect();
