/* Engram — Minimalist local desktop SPA */
(() => {
  "use strict";

  const TOKEN = document.querySelector('meta[name="engram-token"]')?.content || "";
  const VIEWS = ["dashboard", "search", "ask", "conversations", "review", "projects", "connections", "status"];

  const state = {
    view: "dashboard",
    dark: false,
    meta: {},
    dashboard: { data: null, selectedId: null },
    search: { q: "", source: "", since: "", until: "", project: "all", mode: "Words", results: [], projects: [], selectedIdx: 0, timer: null, request: 0, suggested: null },
    ask: { history: [], turns: [], sources: [], selectedSource: 0, busy: false, status: "", project: "all", since: "", until: "", draft: "", pending: "", request: null, projects: null },
    conv: { q: "", provider: "All providers", providers: ["All providers"], list: [], selectedKey: null, turnIdx: 0, timer: null, request: 0 },
    review: { data: null, selectedId: null, incomingIdx: 0, existingIdx: 0, openedAt: 0 },
    projects: { data: null, selectedPid: null, selectedItemId: null, evidenceIdx: 0 },
    connections: { data: null, filter: "all", selectedId: null, request: 0 },
    status: { data: null },
  };

  // Literal CR and CRLF normalize to LF during HTML parsing. A character
  // reference keeps the original text in DOM ranges used for privacy actions.
  const esc = (v) => String(v ?? "").replace(/[&<>"'\r]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "\r": "&#13;" }[c]));
  const $ = (sel, root = document) => root.querySelector(sel);
  const ico = (name, size = 15) => window.ENGRAM_ICON(name, size);
  const modalOpen = () => !$("#modal-root").classList.contains("hidden");
  let updating = false;
  let viewRefresh = false;
  let announcedConflicts = "";
  let exiting = false;
  let dialogFocus;
  let onDismiss;

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      ...opts,
      headers: {
        "X-Engram-Token": TOKEN,
        ...(opts.body ? { "Content-Type": "application/json" } : {}),
        ...(opts.headers || {}),
      },
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    if (!data.cancelled && !data.preview && ["/api/search/exclude", "/api/search/remember", "/api/search/purge",
        "/api/conversations/remember", "/api/items/forget", "/api/status/restore"].includes(path)) {
      invalidateEvidence();
    }
    return data;
  }

  function invalidateEvidence() {
    resetAsk("Evidence changed. Start a new conversation.");
    state.ask.draft = "";
    state.ask.projects = null;
    window.getSelection()?.removeAllRanges();
    state.search.request++;
    state.search.suggested = null;
    state.search.results = [];
    state.search.projects = [];
    state.conv.request++;
    state.conv.list = [];
    state.connections.request++;
    state.connections.data = state.dashboard.data = state.projects.data = state.review.data = null;
    viewRefresh = true;
  }

  function toast(msg, isError = false) {
    const stack = $("#toast-stack");
    const el = document.createElement("div");
    el.className = "toast" + (isError ? " error" : "");
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity 180ms"; setTimeout(() => el.remove(), 200); }, 3200);
  }

  function applyTheme(dark) {
    state.dark = Boolean(dark);
    document.documentElement.classList.toggle("dark", state.dark);
    const ti = $("#theme-icon");
    if (ti) ti.innerHTML = ico(state.dark ? "sun" : "moon", 16);
  }

  function updateSidebarChrome(meta) {
    state.meta = meta;
    const badge = $("#review-badge");
    const count = meta.review_count || 0;
    badge.textContent = count;
    badge.classList.toggle("hidden", count === 0);
    const dot = $("#status-dot");
    dot.className = "status-dot" + (!meta.ai_available || meta.paused ? " warn" : !meta.local_ai ? " off" : "");
    const idx = meta.index_stats;
    const indexingText = idx && idx.pending > 0 && idx.total > 0
      ? `Indexing ${meta.index_progress}% · ${idx.pending.toLocaleString()} left${idx.eta ? " · ~" + idx.eta : ""}`
      : "";
    $("#sidebar-status-text").textContent = meta.paused
      ? "Capture paused"
      : indexingText || meta.ai_status || (meta.local_ai ? "Ready" : "Local only");
    $("#sidebar-notice").textContent = $("#sidebar-notice").title = meta.model_warning || meta.footer_notice || "";
    if ($("#ask-warning")) $("#ask-warning").textContent = meta.model_warning || "";
    $("#sidebar-status").title = [meta.ai_status, meta.generation_status, meta.model_warning].filter(Boolean).join("\n");
    $("#tray-btn").classList.toggle("hidden", !meta.tray_available);
  }

  async function refreshChrome(live = false) {
    if (updating || exiting) return;
    updating = true;
    try {
      const previous = state.meta;
      const meta = await api("/api/state");
      const privacyChanged = previous.privacy_revision !== meta.privacy_revision;
      if (privacyChanged) {
        // These changes may also originate from a second window.
        if (modalOpen()) closeModal();
        invalidateEvidence();
        if (state.view === "ask") $("#stage").replaceChildren();
      } else if (previous.ai_epoch !== meta.ai_epoch && (state.ask.turns.length || state.ask.busy)) {
        resetAsk("Evidence changed. Start a new conversation.");
        if (state.view === "ask") viewRefresh = true;
      }
      if (previous.revision !== meta.revision || previous.review_count !== meta.review_count) viewRefresh = true;
      const query = state.search.q.trim();
      if (state.view === "search" && previous.index_revision !== meta.index_revision &&
          query.length >= 2 && !query.startsWith('"')) viewRefresh = true;
      updateSidebarChrome(meta);
      if (modalOpen()) return;
      if (state.view === "search" && meta.manual_review &&
          meta.manual_review.revision !== previous.manual_review?.revision &&
          meta.manual_review.source === state.search.suggested && meta.review_count &&
          !window.getSelection()?.toString()) {
        state.search.suggested = null;
        viewRefresh = false;
        await navigate("review");
      }
      if (live && state.view === "status") await renderStatus(true);
      if (viewRefresh && !modalOpen() && (privacyChanged || !window.getSelection()?.toString())) {
        viewRefresh = false;
        if (state.view === "review") await renderReview();
        if (state.view === "dashboard") await renderDashboard();
        if (state.view === "projects") await renderProjects();
        if (state.view === "connections") await renderConnections();
        if (state.view === "search") runSearch();
        if (state.view === "ask" && !state.ask.busy) await renderAsk({ focus: false, preserveScroll: true, refresh: true });
        if (state.view === "conversations" && privacyChanged) await loadConversations();
      }
      if (meta.view_conflicts?.length && !modalOpen() && JSON.stringify(meta.view_conflicts) !== announcedConflicts) {
        confirmViews(meta.view_conflicts);
      }
      if (!meta.view_conflicts?.length) announcedConflicts = "";
    } catch (error) {
      if (!exiting) $("#sidebar-status-text").textContent = error.message;
    } finally { updating = false; }
  }

  async function confirmViews(conflicts) {
    announcedConflicts = JSON.stringify(conflicts);
    const ok = await confirmModal("Edited Markdown views", "Copies are in Saved edits. Regenerate these pages? You can also rebuild them later in Status.\n\n" + conflicts.join("\n"), "Regenerate");
    if (ok) await rebuildViews(true);
  }

  async function rebuildViews(confirm = false) {
    const result = await api("/api/status/rebuild", { method: "POST", body: { confirm } });
    if (result.conflicts?.length) return confirmViews(result.conflicts);
    toast(result.notice);
    refreshChrome();
  }

  /* ---- Modal helper ---- */
  function openModal({ title, bodyHtml, footHtml = "", wide = false, onMount = null }) {
    if (!modalOpen()) dialogFocus = document.activeElement;
    onDismiss?.();
    onDismiss = null;
    $(".shell").inert = true;
    const root = $("#modal-root");
    const card = $("#modal-card");
    card.className = "modal-card" + (wide ? " modal-wide" : "");
    card.innerHTML = `
      <div class="modal-head">
        <h2 class="modal-title" id="modal-title">${esc(title)}</h2>
        <button type="button" class="icon-btn" id="modal-close" aria-label="Close">${ico("x", 16)}</button>
      </div>
      <div class="modal-body">${bodyHtml}</div>
      ${footHtml ? `<div class="modal-foot">${footHtml}</div>` : ""}
    `;
    root.classList.remove("hidden");
    root.setAttribute("aria-labelledby", "modal-title");
    $("#modal-close", card).focus({ preventScroll: true });
    $("#modal-close", card).onclick = closeModal;
    if (onMount) onMount(card);
  }

  function closeModal() {
    onDismiss?.();
    onDismiss = null;
    $(".shell").inert = false;
    $("#modal-root").classList.add("hidden");
    $("#modal-card").innerHTML = "";
    dialogFocus?.focus({ preventScroll: true });
    dialogFocus = null;
  }

  function confirmModal(title, message, confirmLabel = "Confirm", danger = false) {
    return new Promise((resolve) => {
      openModal({
        title,
        bodyHtml: `<p class="muted" style="margin:0;line-height:1.6;white-space:pre-wrap">${esc(message)}</p>`,
        footHtml: `
          <button type="button" class="btn" id="cf-cancel">Cancel</button>
          <button type="button" class="btn ${danger ? "btn-danger" : "btn-primary"}" id="cf-ok">${esc(confirmLabel)}</button>
        `,
        onMount: (card) => {
          onDismiss = () => resolve(false);
          $("#cf-cancel", card).onclick = closeModal;
          $("#cf-ok", card).onclick = () => { resolve(true); closeModal(); };
          $("#cf-cancel", card).focus();
        },
      });
    });
  }

  /* ---- Navigation ---- */
  function setActiveNav(view) {
    document.querySelectorAll(".nav-item").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === view);
    });
  }

  async function navigate(view, opts = {}) {
    if (exiting) return;
    if (!VIEWS.includes(view)) view = "dashboard";
    if (view !== state.view) {
      clearTimeout(state.search.timer);
      clearTimeout(state.conv.timer);
      state.search.request++;
      state.search.suggested = null;
      state.conv.request++;
      if (view === "review") {
        state.review.openedAt = performance.now();
        state.review.optional = false;
      }
      $("#stage").replaceChildren();
    }
    state.view = view;
    setActiveNav(view);
    if (view === "dashboard") await renderDashboard();
    else if (view === "search") await renderSearch(opts);
    else if (view === "ask") await renderAsk({ ...opts, refresh: true });
    else if (view === "conversations") await renderConversations(opts);
    else if (view === "review") await renderReview();
    else if (view === "projects") await renderProjects(opts);
    else if (view === "connections") await renderConnections();
    else if (view === "status") await renderStatus(false, true);
    if (state.view === view && !modalOpen() && opts.focus !== false) {
      if (view === "dashboard") ($("[data-pid].selected") || $("#dash-folders"))?.focus();
      if (view === "review") ($("[data-prop].selected") || $("#rev-activity"))?.focus();
      if (view === "projects") ($("[data-prid].selected") || $("#pr-new"))?.focus();
      if (view === "connections") $("#cn-scan")?.focus();
      if (view === "status") $("#st-add-folder")?.focus();
    }
    refreshChrome();
  }

  /* ---- View 1: Dashboard ---- */
  async function renderDashboard() {
    const stage = $("#stage");
    const data = await api("/api/dashboard");
    if (state.view !== "dashboard") return;
    const focused = document.activeElement;
    state.dashboard.data = data;
    if (!data.projects.some((p) => p.id === state.dashboard.selectedId)) {
      state.dashboard.selectedId = data.projects[0]?.id || null;
    }
    const sel = data.projects.find((p) => p.id === state.dashboard.selectedId) || null;
    stage.innerHTML = `
      <div class="view">
        <div class="view-header">
          <div>
            <h1 class="view-title">Dashboard</h1>
            <p class="view-subtitle">Active projects, open tasks, and quiet follow-ups.</p>
          </div>
          <div class="header-actions">
            <button type="button" class="btn" id="dash-folders">${ico("folder", 14)}<span>Project folders</span></button>
          </div>
        </div>

        <div class="metric-strip">
          <div class="metric-cell">
            <span class="metric-value">${data.metrics.active_projects.toLocaleString()}</span>
            <span class="metric-label">Active projects</span>
          </div>
          <div class="metric-cell">
            <span class="metric-value">${data.metrics.open_tasks.toLocaleString()}</span>
            <span class="metric-label">Open tasks</span>
          </div>
          <div class="metric-cell">
            <span class="metric-value">${data.metrics.unfinished_ideas.toLocaleString()}</span>
            <span class="metric-label">Unfinished ideas</span>
          </div>
        </div>

        <div class="split-2">
          <section class="card">
            <div class="pane-head">
              <h2 class="section-label">Active projects</h2>
              <span class="row-meta">${data.projects.length} tracked</span>
            </div>
            <div class="list-scroll" id="dash-project-list">
              ${data.projects.length ? data.projects.map((p) => `
                <button type="button" class="list-row ${p.id === state.dashboard.selectedId ? "selected" : ""}" data-pid="${esc(p.id)}">
                  <div style="min-width:0">
                    <div class="row-title">${esc(p.name)}</div>
                    <div class="row-meta">${esc(p.last_activity || "No recent activity")}</div>
                  </div>
                  <span class="pill tabular">${p.open_work} open</span>
                </button>
              `).join("") : `
                <div class="empty">
                  <p class="empty-title">No active projects</p>
                  <p class="empty-desc">Track a folder of projects or add one manually in Projects.</p>
                </div>
              `}
            </div>
          </section>

          <section class="card">
            <div class="pane-head">
              <h2 class="section-label">${sel ? "Selected project" : "Overview"}</h2>
              ${sel ? `<span class="pill">${esc(sel.status)}</span>` : ""}
            </div>
            <div class="pane-body">
              ${sel ? `
                <h3 style="margin:0 0 8px;font-family:var(--font-display);font-size:19px;font-weight:600;letter-spacing:-0.02em">${esc(sel.name)}</h3>
                <p class="muted" style="margin:0 0 20px;line-height:1.6">${esc(sel.summary)}</p>
                <div style="border-top:1px solid var(--line);padding-top:16px">
                  <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">
                    <h4 class="section-label">Forgotten work${sel.stale_count ? ` · ${sel.stale_count}` : ""}</h4>
                  </div>
                  ${sel.stale.length ? sel.stale.map((item) => `
                    <button type="button" class="list-row" style="padding:9px 10px;border:1px solid var(--line);border-radius:8px;margin-bottom:7px" data-open-item="${esc(item.item_id)}" data-item-pid="${esc(sel.id)}">
                      <span class="row-title">${item.likely_complete ? `<span class="pill pill-accent" style="margin-right:6px">Likely complete</span>` : ""}${esc(item.text)}</span>
                      <span class="row-meta">${esc(item.written)}</span>
                    </button>
                  `).join("") : `<p class="muted" style="margin:0;font-size:12.5px">No open work inactive for 30 days.</p>`}
                </div>
              ` : `
                <div class="empty">
                  <p class="empty-title">Your project overview</p>
                  <p class="empty-desc">Use Project folders to track a local workspace folder, or create a project in the Projects tab.</p>
                </div>
              `}
            </div>
            ${sel ? `
              <div class="pane-foot" style="justify-content:flex-start">
                <button type="button" class="btn btn-primary" id="dash-open-project">Open project</button>
                <button type="button" class="btn" id="dash-open-timeline">${ico("clock", 14)}<span>Timeline</span></button>
              </div>
            ` : ""}
          </section>
        </div>
      </div>
    `;

    if (focused.dataset.pid) $("[data-pid].selected")?.focus();
    $("#dash-folders").onclick = openWatchModal;
    stage.querySelectorAll("[data-pid]").forEach((btn) => {
      btn.onclick = () => {
        if (state.dashboard.selectedId === btn.dataset.pid) return;
        state.dashboard.selectedId = btn.dataset.pid;
        renderDashboard();
      };
      btn.ondblclick = () => navigate("projects", { projectId: btn.dataset.pid });
    });
    stage.querySelectorAll("[data-open-item]").forEach((btn) => {
      btn.onclick = () => navigate("projects", { projectId: btn.dataset.itemPid, itemId: btn.dataset.openItem });
    });
    if (sel) {
      $("#dash-open-project").onclick = () => navigate("projects", { projectId: sel.id });
      $("#dash-open-timeline").onclick = () => openTimelineModal(sel.id);
    }
  }

  /* ---- View 2: Search ---- */
  // DOM ranges count UTF-16 code units. SQLite and Python count Unicode characters.
  const charCount = (text) => Array.from(text).length;
  function selectedSpan(prose, body, revisionId, allowWhole = false) {
    const selection = window.getSelection();
    let before = "";
    let quote = body;
    if (selection?.rangeCount && !selection.isCollapsed) {
      const range = selection.getRangeAt(0);
      if (!prose.contains(range.commonAncestorContainer)) {
        toast("Select text inside the chosen passage.", true);
        return null;
      }
      const prefix = range.cloneRange();
      prefix.selectNodeContents(prose);
      prefix.setEnd(range.startContainer, range.startOffset);
      before = prefix.toString();
      quote = range.toString();
    } else if (!allowWhole) {
      toast("Select the exact wording in the preview first.");
      return null;
    }
    if (!quote.trim() || !body.startsWith(before + quote)) {
      toast("The selection does not match the stored passage.", true);
      return null;
    }
    const start = charCount(before);
    return { revision_id: revisionId, start, end: start + charCount(quote), quote };
  }

  async function excludePassage(span, refresh) {
    if (!span) return;
    const ok = await confirmModal("Exclude selected text", "Exclude this passage and copies from AI and withdraw dependent memories? The original stays searchable. Backups and exports may retain the text.\n\n" + span.quote.slice(0, 400), "Exclude", true);
    if (!ok) return;
    const result = await api("/api/search/exclude", { method: "POST", body: span });
    toast(result.notice);
    refresh();
    refreshChrome();
  }

  function highlightMatch(body, offset, passage) {
    if (!passage || offset < 0 || !body.startsWith(passage, offset)) return esc(body);
    return esc(body.slice(0, offset)) + `<mark>${esc(body.slice(offset, offset + passage.length))}</mark>` + esc(body.slice(offset + passage.length));
  }

  async function runSearch(semantic = false) {
    const s = state.search;
    const request = ++s.request;
    const current = () => s.request === request && state.view === "search";
    const qs = new URLSearchParams({
      q: s.q, source: s.source, since: s.since, until: s.until, project: s.project, semantic: semantic ? "1" : "0",
    });
    try {
      const data = await api(`/api/search?${qs}`);
      if (!current()) return;
      s.results = data.results;
      s.mode = data.mode;
      s.projects = data.projects;
      $("#f-project").innerHTML = `<option value="all">All projects</option>` + s.projects.map((p) => `<option value="${esc(p.id)}" ${p.id === s.project ? "selected" : ""}>${esc(p.name)}</option>`).join("");
      s.project = $("#f-project").value;
      if (s.selectedIdx >= s.results.length) s.selectedIdx = 0;
      paintSearchResults();
      if (!semantic && s.q.trim().length >= 2 && !s.q.trim().startsWith('"') && state.meta.local_ai && state.meta.ai_available) {
        const qSnap = s.q;
        const sem = await api(`/api/search?${new URLSearchParams({ q: qSnap, source: s.source, since: s.since, until: s.until, project: s.project, semantic: "1" })}`);
        if (current() && sem.mode === "Words + vectors" && !window.getSelection()?.toString() && !modalOpen()) {
          const selected = s.results[s.selectedIdx];
          s.selectedIdx = Math.max(0, sem.results.findIndex((r) => r.id === selected?.id && r.offset === selected?.offset));
          s.results = sem.results;
          s.mode = sem.mode;
          paintSearchResults();
        }
      }
    } catch (err) {
      if (current()) toast(err.message, true);
    }
  }

  function paintSearchResults() {
    const list = $("#search-list");
    const count = $("#search-count");
    const mode = $("#search-mode");
    const preview = $("#search-preview");
    if (!list || !preview) return;
    const s = state.search;
    const focused = list.contains(document.activeElement);
    count.textContent = `${s.results.length} ${s.results.length === 1 ? "result" : "results"}`;
    mode.textContent = s.mode;
    list.innerHTML = s.results.length ? s.results.map((r, i) => `
      <button type="button" class="list-row list-row-col ${i === s.selectedIdx ? "selected" : ""}" data-sidx="${i}">
        <div style="display:flex;align-items:center;gap:8px;width:100%">
          <span class="row-meta" ${r.uncertain ? 'title="Estimated date"' : ""}>${esc(r.card ? r.origin : r.written + (r.uncertain ? " ?" : ""))}</span>
          ${r.card ? `<span class="pill">Card</span>` : ""}
          ${r.deleted ? `<span class="pill pill-warn">Deleted</span>` : ""}
        </div>
        <div class="row-snippet">${esc((r.passage || r.body || "").slice(0, 220))}</div>
      </button>
    `).join("") : `
      <div class="empty">
        <p class="empty-title">No matching passages</p>
        <p class="empty-desc">Try different wording, import AI conversations, or add a folder in Status.</p>
      </div>
    `;
    list.querySelectorAll("[data-sidx]").forEach((btn) => {
      btn.onclick = () => { s.suggested = null; s.selectedIdx = Number(btn.dataset.sidx); paintSearchResults(); };
    });

    if (focused) $(".selected", list)?.focus();
    const row = s.results[s.selectedIdx] || null;
    const meta = $("#search-meta");
    const foot = $("#search-foot");
    if (!row) {
      meta.innerHTML = `<span class="muted">Select a result to inspect its passage.</span>`;
      preview.innerHTML = `<div class="empty"><p class="empty-desc">Search your projects, notes, and imported AI conversations.</p></div>`;
      foot.innerHTML = "";
      return;
    }
    const flags = (row.deleted ? " · Deleted" : "") + (row.warning ? " · Possible secret" : "");
    meta.innerHTML = `
      <div style="min-width:0">
        <div class="row-title">${esc(row.card ? `${row.origin} · Local library` : row.thread_label)}</div>
        ${!row.card && !row.threaded && row.path && row.path !== row.origin ? `<div class="row-meta">Current path · ${esc(row.path)}</div>` : ""}
        <div class="row-meta">${esc(row.card ? "Project or memory card" : `${row.speaker} · Captured ${row.captured}${flags}`)}</div>
      </div>
    `;
    const offset = row.card || row.offset < 0 ? -1 : Array.from(row.body).slice(0, row.offset).join("").length;
    preview.innerHTML = `<div class="prose" id="search-prose" tabindex="0">${row.card ? esc(row.body) : highlightMatch(row.body, offset, row.passage)}</div>`;
    preview.scrollTop = 0;
    $("mark", preview)?.scrollIntoView({ block: "nearest" });
    foot.innerHTML = `
      <div class="action-wrap">
        <button type="button" class="btn btn-sm" id="s-exclude" ${row.card ? "disabled" : ""}>Exclude selection</button>
        <button type="button" class="btn btn-sm" id="s-remember" ${row.can_remember ? "" : "disabled"}>Remember again</button>
      </div>
      <div class="action-wrap">
        <button type="button" class="btn btn-sm btn-danger" id="s-purge" ${row.card ? "disabled" : ""}>Purge</button>
        <button type="button" class="btn btn-sm" id="s-suggest" ${row.can_suggest ? "" : "disabled"}>Suggest</button>
        <button type="button" class="btn btn-sm" id="s-thread" ${row.threaded ? "" : "disabled"}>Conversation</button>
        <button type="button" class="btn btn-sm btn-primary" id="s-file">${row.card ? "Open project" : "File passage"}</button>
      </div>
    `;

    const getSelectedSpan = () => selectedSpan($("#search-prose"), row.body, row.id);
    $("#s-exclude").onclick = () => excludePassage(getSelectedSpan(), runSearch);
    $("#s-remember").onclick = async () => {
      const span = getSelectedSpan();
      if (!span) return;
      if (await confirmModal("Remember again", "Allow this new statement as evidence? Older copies will stay excluded.", "Allow")) {
        try { const r = await api("/api/search/remember", { method: "POST", body: span }); toast(r.notice); runSearch(); } catch (e) { toast(e.message, true); }
      }
    };
    $("#s-suggest").onclick = async () => {
      s.suggested = row.id;
      try { const r = await api("/api/search/suggest", { method: "POST", body: { revision_id: row.id } }); toast(r.notice); refreshChrome(); }
      catch (e) { s.suggested = null; toast(e.message, true); }
    };
    $("#s-thread").onclick = () => openThreadModal(row.id);
    $("#s-purge").onclick = async () => {
      if (await confirmModal("Permanently remove source", `Remove all stored versions and linked evidence for ${row.path}? Items supported only by this source disappear and future scans ignore this path. Originals, backups and exports may retain the text. This cannot be undone.`, "Purge source", true)) {
        try { const r = await api("/api/search/purge", { method: "POST", body: { source_id: row.source_id } }); toast(r.notice); runSearch(); refreshChrome(); } catch (e) { toast(e.message, true); }
      }
    };
    $("#s-file").onclick = () => {
      if (row.card) {
        navigate("projects", { projectId: row.project_id, itemId: row.id.startsWith("i:") ? row.id.slice(2) : null });
      } else {
        openItemModal({ row, projectId: s.project === "all" ? state.projects.selectedPid : s.project });
      }
    };
  }

  async function renderSearch(opts = {}) {
    const s = state.search;
    const stage = $("#stage");
    stage.innerHTML = `
      <div class="view">
        <div class="search-shell">
          <span class="search-ico">${ico("search", 16)}</span>
          <input type="text" class="input input-lg" id="search-input" placeholder='Search notes, projects, and conversations — use "quotes" for exact phrases' value="${esc(s.q)}">
          <span class="search-mode" id="search-mode">${esc(s.mode)}</span>
        </div>
        <div class="filter-bar">
          <input type="text" class="input" id="f-source" placeholder="Source contains…" value="${esc(s.source)}">
          <input type="text" class="input" id="f-since" placeholder="From YYYY-MM-DD" value="${esc(s.since)}" style="width:140px">
          <input type="text" class="input" id="f-until" placeholder="To YYYY-MM-DD" value="${esc(s.until)}" style="width:140px">
          <select class="select" id="f-project"><option value="all">All projects</option></select>
          <span class="spacer"></span>
          <span class="row-meta" id="search-count"></span>
        </div>
        <div class="master-detail">
          <section class="card">
            <div class="list-scroll" id="search-list"></div>
          </section>
          <section class="card">
            <div class="pane-head" id="search-meta"></div>
            <div class="pane-body" id="search-preview"></div>
            <div class="pane-foot" id="search-foot"></div>
          </section>
        </div>
      </div>
    `;

    const input = $("#search-input");
    const sched = () => {
      s.request++;
      s.suggested = null;
      s.selectedIdx = 0;
      clearTimeout(s.timer);
      s.timer = setTimeout(() => runSearch(false), 140);
    };
    input.oninput = () => { s.q = input.value; sched(); };
    $("#f-source").oninput = (e) => { s.source = e.target.value; sched(); };
    $("#f-since").oninput = (e) => { s.since = e.target.value; sched(); };
    $("#f-until").oninput = (e) => { s.until = e.target.value; sched(); };
    $("#f-project").onchange = (e) => { s.suggested = null; s.project = e.target.value; runSearch(false); };

    if (opts.focus !== false) { input.focus(); input.select(); }
    await runSearch(false);
  }

  /* ---- View 3: Ask Engram ---- */
  async function renderAsk(opts = {}) {
    const a = state.ask;
    const stage = $("#stage");
    if (opts.refresh || !a.projects) {
      const data = await api("/api/projects");
      if (state.view !== "ask") return;
      a.projects = data.projects.filter((p) => !p.unfiled);
      if (a.project !== "all" && !a.projects.some((p) => p.id === a.project)) {
        a.project = "all";
        resetAsk("Scope changed. Start a new conversation.");
      }
    }
    const focused = document.activeElement;
    const projects = a.projects;
    const oldScroll = $("#ask-thread")?.scrollTop;
    const selSrc = a.sources[a.selectedSource] || null;
    stage.innerHTML = `
      <div class="ask-layout">
        <section class="ask-main">
          <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:4px">
            <h2 class="section-label">Ask Engram</h2>
            ${a.turns.length ? `<button type="button" class="btn btn-sm btn-ghost" id="ask-clear">Clear conversation</button>` : ""}
          </div>
          <div class="ask-thread" id="ask-thread">
            ${a.turns.length ? `
              <div class="ask-column">
                ${a.turns.map((t, turn) => `
                  <div class="ask-turn-user">${esc(t.question)}</div>
                  <div class="ask-turn-assistant">
                    <span class="ask-role">Engram</span>
                    ${t.claims.length ? t.claims.map((c, claim) => `
                      <div class="ask-claim">${c.kind === "inference" ? '<span class="muted inference-label">Possible pattern · </span>' : ""}${esc(c.text)}${c.citations.map((ref) => `<button type="button" class="cite-pill" data-cite-turn="${turn}" data-cite-claim="${claim}" data-cite-src="${ref.passage}" title="Inspect citation">[${ref.source}]</button>`).join("")}</div>
                      ${c.missing ? `<div class="muted" style="font-size:12.5px">${esc(c.missing)}</div>` : ""}
                    `).join("") : `<div class="ask-claim muted">${esc(t.error || "I couldn't find enough evidence to answer this question.")}</div>`}
                  </div>
                `).join("")}
                ${a.busy ? `<div class="ask-turn-assistant"><span class="ask-role"><span class="pulse-dot"></span>Searching your library…</span></div>` : ""}
              </div>
            ` : `
              <div class="ask-welcome ${a.busy ? "hidden" : ""}">
                <h1>Ask your library</h1>
                <p>Answers stay grounded in exact citations from your local notes, projects, and conversations.</p>
                <div class="starter-grid">
                  <button type="button" class="btn btn-sm" data-starter="What changed in the last month?">What changed in the last month?</button>
                  <button type="button" class="btn btn-sm" data-starter="Which tasks are still open across my projects?">Open tasks across projects</button>
                  <button type="button" class="btn btn-sm" data-starter="Son bir ayda neler değişti?">Son bir ayda neler değişti?</button>
                </div>
              </div>
            `}
          </div>

          <div class="composer-wrap">
            <div class="composer">
              <textarea id="ask-input" rows="1" placeholder="Ask a question about your notes or projects…">${esc(a.draft)}</textarea>
              <div class="composer-bar">
                <select class="select" id="ask-project">
                  <option value="all">All projects</option>
                  ${projects.map((p) => `<option value="${esc(p.id)}" ${p.id === a.project ? "selected" : ""}>${esc(p.name)}</option>`).join("")}
                </select>
                <input type="text" class="input" id="ask-since" placeholder="From YYYY-MM-DD" value="${esc(a.since)}" style="width:128px">
                <input type="text" class="input" id="ask-until" placeholder="To YYYY-MM-DD" value="${esc(a.until)}" style="width:128px">
                <span class="spacer"></span>
                ${a.busy
                  ? `<button type="button" class="btn btn-sm" id="ask-cancel">Cancel</button>`
                  : `<button type="button" class="send-circle" id="ask-send" aria-label="Ask" ${a.draft.trim() ? "" : "disabled"}>${ico("arrowUp", 15)}</button>`
                }
              </div>
            </div>
            <div class="composer-status">${esc(a.status || (state.meta.local_ai ? "Sessions stay in memory and are excluded from your searchable library." : "Local AI is disabled in this session."))} <span id="ask-warning">${esc(state.meta.model_warning)}</span></div>
          </div>
        </section>

        <aside class="sources-drawer">
          <div class="pane-head">
            <h2 class="section-label">Sources</h2>
            <span class="row-meta">${a.sources.length}</span>
          </div>
          <div class="list-scroll" style="max-height:42%">
            ${a.sources.length ? a.sources.map((src, i) => `
              <button type="button" class="list-row ${i === a.selectedSource ? "selected" : ""}" data-src-idx="${i}">
                <span class="row-title"><span class="cite-pill" style="margin:0 6px 0 0">[${src.number}]</span>${esc(src.label)}</span>
              </button>
            `).join("") : `<div class="empty" style="padding:28px 16px"><p class="empty-desc">Cited passages appear here.</p></div>`}
          </div>
          <div class="pane-body" style="border-top:1px solid var(--line);background:var(--surface)">
            ${selSrc ? `
              <div class="row-meta" style="margin-bottom:8px">${esc([selSrc.speaker, selSrc.written].filter(Boolean).join(" · "))}</div>
              <div class="prose" style="font-size:13px">${esc(selSrc.quote || selSrc.text)}</div>
            ` : `<p class="muted" style="margin:0;font-size:12.5px">Select a source to read the exact excerpt.</p>`}
          </div>
          ${selSrc ? `
            <div class="pane-foot" style="justify-content:flex-end">
              <button type="button" class="btn btn-sm" id="ask-open-src">Open source</button>
            </div>
          ` : ""}
        </aside>
      </div>
    `;

    const input = $("#ask-input");
    const autoSize = () => { input.style.height = "auto"; input.style.height = Math.min(140, input.scrollHeight) + "px"; };
    autoSize();
    input.oninput = () => {
      a.draft = input.value;
      autoSize();
      const sendBtn = $("#ask-send");
      if (sendBtn) sendBtn.disabled = !a.draft.trim();
    };
    input.onkeydown = (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submitAsk(); }
    };
    for (const key of ["project", "since", "until"]) {
      const control = $(`#ask-${key}`);
      control.oninput = () => {
        a[key] = control.value;
        if (!a.turns.length && !a.busy) return;
        const position = control.selectionStart;
        a.draft ||= a.pending || "";
        resetAsk("Scope changed. Start a new conversation.");
        renderAsk({ focus: false });
        const updated = $(`#ask-${key}`);
        updated.focus();
        if (position !== null) updated.setSelectionRange(position, position);
      };
    }
    if ($("#ask-send")) $("#ask-send").onclick = submitAsk;
    if ($("#ask-cancel")) $("#ask-cancel").onclick = () => {
      a.draft ||= a.pending;
      stopQuestion();
      a.status = "Question canceled.";
      renderAsk();
    };
    if ($("#ask-clear")) $("#ask-clear").onclick = () => { a.draft = ""; resetAsk(); renderAsk(); };
    stage.querySelectorAll("[data-starter]").forEach((btn) => {
      btn.onclick = () => { a.draft = btn.dataset.starter; submitAsk(); };
    });
    stage.querySelectorAll("[data-src-idx]").forEach((btn) => {
      btn.onclick = () => { a.selectedSource = Number(btn.dataset.srcIdx); renderAsk({ focus: false, preserveScroll: true }); };
      btn.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); openSource(a.sources[Number(btn.dataset.srcIdx)]); } };
    });
    stage.querySelectorAll("[data-cite-src]").forEach((btn) => {
      btn.onclick = () => {
        const idx = Number(btn.dataset.citeSrc);
        const turn = a.turns[Number(btn.dataset.citeTurn)];
        a.sources = turn.sources;
        a.selectedSource = idx;
        renderAsk({ focus: false, preserveScroll: true });
        openSource(a.sources[idx]);
      };
    });
    if ($("#ask-open-src") && selSrc) {
      $("#ask-open-src").onclick = () => openSource(selSrc);
    }
    const thread = $("#ask-thread");
    if (thread) thread.scrollTop = opts.preserveScroll ? oldScroll : thread.scrollHeight;
    if (opts.focus !== false) input.focus();
    else if (opts.preserveScroll && ["ask-input", "ask-since", "ask-until", "ask-project"].includes(focused.id)) {
      const next = document.getElementById(focused.id);
      next.focus({ preventScroll: true });
      if (focused.id !== "ask-project") next.setSelectionRange(focused.selectionStart, focused.selectionEnd);
    }
  }

  function openSource(source) {
    if (source.revision_id) openEvidenceModal(source.revision_id, source.quote || source.text);
    else navigate("projects", { projectId: source.project_id, itemId: source.item_id });
  }

  function stopQuestion() {
    if (state.ask.busy) api("/api/ask/cancel", { method: "POST" }).catch((e) => toast(e.message, true));
    state.ask.request = null;
    state.ask.pending = "";
    state.ask.busy = false;
  }

  function resetAsk(statusMsg = "") {
    stopQuestion();
    state.ask.history = [];
    state.ask.turns = [];
    state.ask.sources = [];
    state.ask.selectedSource = 0;
    state.ask.status = statusMsg;
  }

  function askTurn(question, { claims = [], sources = [], error = "" }) {
    // Keep the original citation numbers, even when several quotes come from one source.
    const passages = [];
    const citations = claims.map((claim) => ({
      ...claim,
      citations: claim.citations.flatMap(({ source, quote }) => {
        const record = sources[source - 1];
        if (!Number.isInteger(source) || !record || !quote || !record.text.includes(quote)) return [];
        let passage = passages.findIndex((p) => p.number === source && p.quote === quote);
        if (passage < 0) {
          passage = passages.length;
          passages.push({ ...record, number: source, quote });
        }
        return [{ source, passage }];
      }),
    }));
    // An unanswered question can still offer matching passages for manual inspection.
    if (!claims.length) sources.forEach((s, i) => passages.push({ ...s, number: i + 1, quote: s.text }));
    return { question, claims: citations, sources: passages, error };
  }

  async function submitAsk() {
    const a = state.ask;
    const question = a.draft.trim();
    if (!question || a.busy) return;
    const since = a.since.trim(), until = a.until.trim();
    const validDate = (value) => !value || (/^\d{4}-\d\d-\d\d$/.test(value) && !isNaN(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value);
    if (!validDate(since) || !validDate(until) || (since && until && since > until)) {
      toast("Enter an ordered date range using YYYY-MM-DD.", true);
      return;
    }
    const request = Symbol("question");
    a.request = request;
    a.pending = question;
    a.busy = true;
    a.draft = "";
    a.status = "Searching your library and preparing an answer…";
    renderAsk({ focus: false });
    try {
      const res = await api("/api/ask", {
        method: "POST",
        body: { question, project_id: a.project, since, until, history: a.history },
      });
      if (a.request !== request) return;
      const turn = askTurn(question, res);
      a.turns.push(turn);
      a.sources = turn.sources;
      a.selectedSource = 0;
      if (res.claims?.length) {
        a.history.push([question, res.claims.map((c) => c.kind === "inference" ? "[Tentative inference] " + c.text : c.text).join("\n")]);
        a.status = "Ask a follow-up or inspect a citation.";
      } else {
        a.status = res.error || "Try another question.";
        if (res.error) a.draft ||= question;
      }
    } catch (err) {
      if (a.request !== request) return;
      a.status = err.message;
      a.draft ||= question;
    } finally {
      if (a.request === request) {
        a.busy = false;
        a.pending = "";
        if (state.view === "ask") renderAsk();
      }
    }
  }

  /* ---- View 4: Conversations ---- */
  async function loadConversations() {
    const c = state.conv;
    const request = ++c.request;
    const data = await api(`/api/conversations?${new URLSearchParams({ q: c.q, provider: c.provider })}`);
    if (request !== c.request || state.view !== "conversations") return;
    c.providers = data.providers;
    c.list = data.conversations;
    if (!c.list.some((g) => g.key === c.selectedKey)) {
      c.selectedKey = c.list[0]?.key || null;
      c.turnIdx = 0;
    }
    paintConversations();
  }

  function paintConversations() {
    const c = state.conv;
    const list = $("#conv-list");
    const count = $("#conv-count");
    const head = $("#conv-head");
    const body = $("#conv-body");
    const foot = $("#conv-foot");
    if (!list) return;
    const focused = list.contains(document.activeElement);
    count.textContent = `${c.list.length} ${c.list.length === 1 ? "conversation" : "conversations"}`;
    list.innerHTML = c.list.length ? c.list.map((g) => `
      <button type="button" class="list-row list-row-col ${g.key === c.selectedKey ? "selected" : ""}" data-ckey="${esc(g.key)}">
        <div class="row-title">${esc(g.title)}</div>
        <div class="row-meta">${esc(g.provider)} · ${esc(g.summary)}${g.history_only ? " · History only" : ""}</div>
      </button>
    `).join("") : `
      <div class="empty">
        <p class="empty-title">No conversations</p>
        <p class="empty-desc">Import a ChatGPT, Claude, or Gemini export to browse transcripts here.</p>
      </div>
    `;
    list.querySelectorAll("[data-ckey]").forEach((btn) => {
      btn.onclick = () => { c.selectedKey = btn.dataset.ckey; c.turnIdx = 0; body.scrollTop = 0; paintConversations(); };
    });

    if (focused) $(".selected", list)?.focus();
    const group = c.list.find((g) => g.key === c.selectedKey) || null;
    if (!group) {
      head.innerHTML = `<span class="muted">Select a conversation</span>`;
      body.innerHTML = `<div class="empty"><p class="empty-desc">Saved messages appear here for quiet reading.</p></div>`;
      foot.innerHTML = "";
      return;
    }
    if (!group.turns[c.turnIdx]) c.turnIdx = 0;
    head.innerHTML = `
      <div style="min-width:0">
        <div class="row-title" style="font-size:15px;font-family:var(--font-display)">${esc(group.title)}</div>
        <div class="row-meta">${esc(group.provider)} · ${esc(group.summary)}</div>
      </div>
      <button type="button" class="btn btn-sm" id="conv-history">${group.history_only ? "Include in search" : "Keep in history only"}</button>
    `;
    async function changeHistory(turn) {
      const hide = !(turn || group).history_only;
      const scope = turn ? "exchange" : "entire conversation";
      if (!await confirmModal(hide ? "Keep only in Conversations?" : "Include in search?",
          hide ? `This ${scope} will stay readable here. It will be excluded from Search, Ask, memories and AI indexing.`
               : `Engram can use this ${scope} in Search and Ask. Existing privacy exclusions still apply.`,
          hide ? "History only" : "Include")) return;
      try {
        await api("/api/conversations/history", {
          method: "POST", body: { key: group.key, enabled: hide, exchange: turn?.id }
        });
        await refreshChrome();
        if (state.view === "conversations" && !state.conv.list.length) await loadConversations();
        toast(hide ? "Kept in chat history only." : "Included in search.");
      } catch (e) { toast(e.message, true); }
    }
    $("#conv-history").onclick = () => changeHistory();
    body.innerHTML = group.turns.map((t, i) => `
      <article class="turn-block" id="turn-${i}">
        <div class="turn-head">
          <span class="turn-role">${esc(t.role)}</span>
          <span class="turn-meta">Turn ${t.turn} · ${esc(t.written)}${t.history_only ? " · History only" : ""}</span>
        </div>
        <div class="prose">${esc(t.body)}</div>
        <div class="turn-actions">
          <button type="button" class="link-btn" data-open-rev="${esc(t.id)}" data-open-idx="${i}">Open source</button>
          ${group.edit_exchanges ? `<button type="button" class="link-btn" data-history-idx="${i}">${t.history_only ? "Include exchange in search" : "Keep exchange in history only"}</button>` : ""}
          ${t.can_remember ? `<button type="button" class="link-btn" data-rem-rev="${esc(t.id)}" data-rem-idx="${i}">Remember again</button>` : ""}
        </div>
      </article>
    `).join("");

    body.querySelectorAll("[data-history-idx]").forEach((btn) => {
      btn.onclick = () => changeHistory(group.turns[Number(btn.dataset.historyIdx)]);
    });
    body.querySelectorAll("[data-open-rev]").forEach((btn) => {
      btn.onclick = () => {
        c.turnIdx = Number(btn.dataset.openIdx);
        $("#conv-jump").value = String(c.turnIdx);
        openEvidenceModal(btn.dataset.openRev);
      };
    });
    body.querySelectorAll("[data-rem-rev]").forEach((btn) => {
      btn.onclick = async () => {
        const idx = Number(btn.dataset.remIdx);
        const turn = group.turns[idx];
        const span = selectedSpan($(`#turn-${idx} .prose`, body), turn.body, turn.id, true);
        if (!span) return;
        if (await confirmModal("Remember again", "Allow AI to use this passage as new evidence? Older copies stay excluded.\n\n" + span.quote.slice(0, 400), "Allow")) {
          await api("/api/conversations/remember", { method: "POST", body: span });
          toast("Passage allowed as evidence.");
          loadConversations();
          refreshChrome();
        }
      };
    });

    foot.innerHTML = `
      <select class="select" id="conv-jump" style="max-width:260px;padding:4.5px 10px;font-size:12px">
        ${group.turns.map((t, i) => `<option value="${i}" ${i === c.turnIdx ? "selected" : ""}>Turn ${t.turn} · ${esc(t.role)}</option>`).join("")}
      </select>
      <button type="button" class="btn btn-sm" id="conv-open-cur">Open source</button>
    `;
    $("#conv-jump").onchange = (e) => {
      c.turnIdx = Number(e.target.value);
      const el = $(`#turn-${c.turnIdx}`, body);
      if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
    };
    $("#conv-open-cur").onclick = () => {
      const t = group.turns[c.turnIdx];
      if (t) openEvidenceModal(t.id);
    };
    $("#conv-jump").onkeydown = (e) => {
      if (e.key === "Enter") { e.preventDefault(); $("#conv-open-cur").click(); }
    };
  }

  async function renderConversations() {
    const c = state.conv;
    const stage = $("#stage");
    stage.innerHTML = `
      <div class="view">
        <div class="view-header">
          <div>
            <h1 class="view-title">Conversations</h1>
            <p class="view-subtitle">Browse and search imported ChatGPT, Claude, and Gemini threads.</p>
          </div>
          <div class="header-actions">
            <button type="button" class="btn btn-primary" id="conv-import">${ico("upload", 14)}<span>Import conversations</span></button>
          </div>
        </div>
        <div class="filter-bar">
          <input type="text" class="input" id="conv-search" placeholder="Filter conversations…" value="${esc(c.q)}" style="min-width:240px">
          <div style="display:flex;gap:4px;flex-wrap:wrap" id="conv-pills"></div>
          <span class="spacer"></span>
          <span class="row-meta" id="conv-count"></span>
        </div>
        <div class="master-detail">
          <section class="card"><div class="list-scroll" id="conv-list"></div></section>
          <section class="card">
            <div class="pane-head" id="conv-head"></div>
            <div class="pane-body" id="conv-body"></div>
            <div class="pane-foot" id="conv-foot"></div>
          </section>
        </div>
      </div>
    `;
    $("#conv-import").onclick = doImport;
    $("#conv-search").oninput = (e) => {
      c.q = e.target.value;
      c.request++;
      clearTimeout(c.timer);
      c.timer = setTimeout(loadConversations, 140);
    };
    $("#conv-search").focus();
    await loadConversations();
    const pills = $("#conv-pills");
    if (!pills) return;
    pills.innerHTML = c.providers.map((p) => `<button type="button" class="pill pill-btn ${p === c.provider ? "active" : ""}" data-prov="${esc(p)}">${esc(p === "All providers" ? "All" : p)}</button>`).join("");
    pills.querySelectorAll("[data-prov]").forEach((btn) => {
      btn.onclick = () => { c.provider = btn.dataset.prov; renderConversations(); };
    });
  }

  /* ---- View 5: Review ---- */
  function passagePanel(id, entries, index) {
    const entry = entries[index] || entries[0];
    if (!entry) return `<p class="muted">No source passage.</p>`;
    return `
      <div class="passage-controls">
        <select class="select" aria-label="Choose passage" id="${id}-sel" ${entries.length < 2 ? "disabled" : ""}>
          ${entries.map((e, i) => `<option value="${i}" ${e === entry ? "selected" : ""}>${esc([i + 1, e.written?.slice(0, 10), e.speaker, e.role].filter(Boolean).join(" · "))}</option>`).join("")}
        </select>
        <button type="button" class="link-btn" id="${id}-open">Open source</button>
        <button type="button" class="link-btn" id="${id}-forget" title="Exclude the selection, or this whole passage, from AI">Forget passage</button>
      </div>
      <div class="prose" id="${id}-text">${esc(entry.quote)}</div>
    `;
  }

  function wirePassage(id, entries, index, select, refresh) {
    const entry = entries[index] || entries[0];
    if (!entry) return;
    $(`#${id}-sel`).onchange = (event) => {
      const next = Number(event.target.value);
      select(next);
      const panel = $(`#${id}-text`).parentElement;
      panel.innerHTML = passagePanel(id, entries, next);
      wirePassage(id, entries, next, select, refresh);
      $(`#${id}-sel`).focus();
    };
    $(`#${id}-open`).onclick = () => openEvidenceModal(entry.revision_id, entry.quote);
    $(`#${id}-forget`).onclick = async () => {
      const span = selectedSpan($(`#${id}-text`), entry.quote, entry.revision_id, true);
      if (!span) return;
      let offset = entry.start;
      if (!Number.isInteger(offset)) {
        const source = await api(`/api/evidence/${encodeURIComponent(entry.revision_id)}`);
        const index = source.body.indexOf(entry.quote);
        if (index < 0) return toast("Evidence changed. Reopen the source.", true);
        offset = charCount(source.body.slice(0, index));
      }
      await excludePassage({ ...span, start: offset + span.start, end: offset + span.end }, refresh);
    };
  }

  function reviewQueue(data, selectedId) {
    const projects = new Map(data.projects.map(p => [p.id, p.name]));
    const groups = new Map();
    for (const p of data.proposals) {
      const topic = p.target?.title || projects.get(p.defaults.project_id) || "Unfiled";
      const label = `${topic} · ${p.defaults.kind}`;
      if (!groups.has(label)) groups.set(label, []);
      groups.get(label).push(p);
    }
    return [...groups].map(([label, group]) => {
      const rows = group.sort((a, b) => a.title.localeCompare(b.title)).map(p => `
        <button type="button" class="list-row list-row-col ${p.id === selectedId ? "selected" : ""}" data-prop="${esc(p.id)}">
          <span class="row-title">${esc(p.title)}</span>
          <span class="row-meta">${esc(group.length === 1 ? label : p.action)} · ${esc(p.incoming[0].speaker)}</span>
        </button>`).join("");
      if (group.length === 1) return rows;
      return `<details ${group.some(p => p.id === selectedId) ? "open" : ""}>
        <summary class="list-row" style="cursor:pointer"><span class="row-title">${esc(label)}</span>
          <span class="pill">${group.length}</span></summary>${rows}</details>`;
    }).join("");
  }

  async function renderReview() {
    const r = state.review;
    const optional = !!r.optional;
    const data = await api(optional ? "/api/review?optional=1" : "/api/review");
    if (state.view !== "review" || optional !== !!r.optional) return;
    if (!data.organizing) r.optional = false;
    const previousId = $("#rf-title")?.dataset.proposal;
    const same = r.data?.proposals.find((p) => p.id === previousId);
    const draft = same && $("#rf-title") ? ["title", "state", "kind", "project"].map((key) => [key, $(`#rf-${key}`).value]) : [];
    const focused = document.activeElement;
    r.data = data;
    if (!data.proposals.some((p) => p.id === r.selectedId)) {
      r.selectedId = data.proposals[0]?.id || null;
      r.incomingIdx = 0;
      r.existingIdx = 0;
      r.openedAt = performance.now();
    }
    const prop = data.proposals.find((p) => p.id === r.selectedId) || null;
    const stage = $("#stage");
    stage.innerHTML = `
      <div class="view">
        <div class="view-header">
          <div>
            <h1 class="view-title">${data.proposals.length} ${data.proposals.length === 1 ? "suggestion" : "suggestions"}</h1>
            <p class="view-subtitle">${r.optional ? "Optional assistant suggestions stay searchable in the original chats. No action needed."
              : data.organizing ? "Clear memories are filed automatically. Review ambiguous claims or changes here. Undo automatic filing in Activity."
              : "Confirm, edit, or dismiss proposed memories against their exact source passages."}</p>
          </div>
          <div class="header-actions">
            ${data.organizing ? `<button type="button" class="btn" id="rev-switch">${r.optional ? "Needs review · " + data.pending : "Optional · " + data.optional}</button>` : ""}
            <button type="button" class="btn" id="rev-trial">${ico("clock", 14)}<span>Local trial</span></button>
            <button type="button" class="btn" id="rev-activity">Activity</button>
          </div>
        </div>
        ${prop ? `
          <div class="review-grid">
            <section class="card">
              <div class="pane-head"><h2 class="section-label">${r.optional ? "Optional" : "Needs review"}</h2></div>
              <div class="list-scroll">${reviewQueue(data, r.selectedId)}</div>
            </section>

            <section class="card">
              <div class="pane-head">
                <h2 class="section-label">Source passage</h2>
              </div>
              <div class="pane-body">
                <div>${passagePanel("rev-inc", prop.incoming, r.incomingIdx)}</div>
                ${prop.target ? `
                  <div style="margin-top:20px;padding-top:16px;border-top:1px solid var(--line)">
                    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">
                      <span class="section-label">Existing item · ${esc(prop.target.state)}</span>
                    </div>
                    <div class="row-title" style="margin-bottom:6px">${esc(prop.target.title)}</div>
                    <div>${passagePanel("rev-ex", prop.target.evidence, r.existingIdx)}</div>
                  </div>
                ` : prop.target_id ? `<p class="muted">The original target is unavailable.</p>` : ""}
              </div>
            </section>

            <section class="card">
              <div class="pane-head"><h2 class="section-label">Proposed item</h2></div>
              <div class="pane-body">
                <p class="row-meta" style="margin:0 0 14px;line-height:1.5">${esc(prop.provenance)}</p>
                <div class="field-row">
                  <label class="field-label" for="rf-title">Title</label>
                  <input type="text" class="input" id="rf-title" data-proposal="${esc(prop.id)}" value="${esc(prop.defaults.title || "")}">
                </div>
                <div class="field-row">
                  <label class="field-label" for="rf-kind">Kind</label>
                  <select class="select" id="rf-kind">${data.kinds.map((k) => `<option value="${esc(k)}" ${k === prop.defaults.kind ? "selected" : ""}>${esc(k)}</option>`).join("")}</select>
                </div>
                <div class="field-row">
                  <label class="field-label" for="rf-state">State</label>
                  <select class="select" id="rf-state">${data.states.map((s) => `<option value="${esc(s)}" ${s === prop.defaults.state ? "selected" : ""}>${esc(s)}</option>`).join("")}</select>
                </div>
                <div class="field-row">
                  <label class="field-label" for="rf-project">Project</label>
                  <select class="select" id="rf-project">
                    <option value="">Unfiled</option>
                    ${data.projects.map((p) => `<option value="${esc(p.id)}" ${p.id === prop.defaults.project_id ? "selected" : ""}>${esc(p.name)}</option>`).join("")}
                  </select>
                </div>
                <button type="button" class="btn btn-sm" id="rf-resolve" style="margin-top:4px">Choose target or action…</button>
              </div>
              <div class="pane-foot" style="flex-wrap:wrap">
                <button type="button" class="btn btn-primary btn-sm" id="rf-accept" ${prop.review_only ? "disabled" : ""}>Accept</button>
                <button type="button" class="btn btn-sm" id="rf-unfiled" ${prop.review_only ? "disabled" : ""}>Keep unfiled</button>
                <button type="button" class="btn btn-ghost btn-sm" id="rf-dismiss">Dismiss</button>
              </div>
            </section>
          </div>
        ` : `
          <section class="card" style="flex:1">
            <div class="empty">
              <p class="empty-title">You’re all caught up</p>
              <p class="empty-desc">New suggestions appear here when Engram analyzes imported messages or notes.</p>
            </div>
          </section>
        `}
      </div>
    `;
    if ($("#rev-switch")) $("#rev-switch").onclick = () => {
      r.optional = !r.optional;
      r.selectedId = null;
      renderReview();
    };
    $("#rev-trial").onclick = openTrialModal;
    $("#rev-activity").onclick = openActivityModal;
    stage.querySelectorAll("[data-prop]").forEach((btn) => {
      btn.onclick = () => { r.selectedId = btn.dataset.prop; r.incomingIdx = 0; r.existingIdx = 0; r.openedAt = performance.now(); renderReview(); };
    });
    if (!prop) return;
    wirePassage("rev-inc", prop.incoming, r.incomingIdx, (i) => { r.incomingIdx = i; }, renderReview);
    if (prop.target) wirePassage("rev-ex", prop.target.evidence, r.existingIdx, (i) => { r.existingIdx = i; }, renderReview);
    if (same?.id === prop.id && draft.length && JSON.stringify(same.defaults) === JSON.stringify(prop.defaults)) {
      for (const [key, value] of draft) $(`#rf-${key}`).value = value;
      if (focused.id.startsWith("rf-")) {
        const input = document.getElementById(focused.id);
        input.focus();
        if (focused.id === "rf-title") input.setSelectionRange(focused.selectionStart, focused.selectionEnd);
      }
    }
    if (focused.dataset.prop) $("[data-prop].selected")?.focus();

    const collectEdits = () => {
      const edits = {};
      const cur = {
        title: $("#rf-title").value,
        kind: $("#rf-kind").value,
        state: $("#rf-state").value,
        project_id: $("#rf-project").value || null,
      };
      for (const k of Object.keys(cur)) if (cur[k] !== prop.defaults[k]) edits[k] = cur[k];
      return edits;
    };
    const elapsed = () => Math.max(0, (performance.now() - r.openedAt) / 1000);
    $("#rf-accept").onclick = async () => {
      try { await api("/api/review/accept", { method: "POST", body: { proposal_id: prop.id, edits: collectEdits(), elapsed: elapsed() } }); toast("Accepted."); renderReview(); refreshChrome(); } catch (e) { toast(e.message, true); }
    };
    $("#rf-unfiled").onclick = async () => {
      try { await api("/api/review/accept", { method: "POST", body: { proposal_id: prop.id, edits: { ...collectEdits(), project_id: null }, elapsed: elapsed() } }); toast("Saved as unfiled."); renderReview(); refreshChrome(); } catch (e) { toast(e.message, true); }
    };
    $("#rf-dismiss").onclick = async () => {
      try { await api("/api/review/dismiss", { method: "POST", body: { proposal_id: prop.id, elapsed: elapsed() } }); toast("Dismissed."); renderReview(); refreshChrome(); } catch (e) { toast(e.message, true); }
    };
    $("#rf-resolve").onclick = () => openResolveModal(prop, data.items, collectEdits, elapsed);
  }

  /* ---- View 6: Projects ---- */
  async function renderProjects(opts = {}) {
    const pr = state.projects;
    const data = await api("/api/projects");
    if (state.view !== "projects") return;
    const focused = document.activeElement;
    pr.data = data;
    if (opts.projectId !== undefined) pr.selectedPid = opts.projectId || "unfiled:";
    if (opts.itemId) {
      const target = data.all_items.find((item) => item.id === opts.itemId);
      if (target) pr.selectedPid = target.project_id || "unfiled:";
      else toast("This item is no longer available.", true);
      pr.evidenceIdx = 0;
    }
    if (!data.projects.some((p) => p.id === pr.selectedPid)) pr.selectedPid = data.projects[0]?.id || "unfiled:";
    const project = data.projects.find((p) => p.id === pr.selectedPid);
    const items = data.items_by_project[pr.selectedPid] || [];
    if (opts.itemId !== undefined) pr.selectedItemId = opts.itemId;
    if (!items.some((i) => i.id === pr.selectedItemId)) { pr.selectedItemId = items[0]?.id || null; pr.evidenceIdx = 0; }
    const item = items.find((i) => i.id === pr.selectedItemId) || null;

    const stage = $("#stage");
    stage.innerHTML = `
      <div class="view">
        <div class="view-header">
          <div>
            <h1 class="view-title">Projects</h1>
            <p class="view-subtitle">Organize tasks, decisions, ideas, and linked evidence.</p>
          </div>
          <div class="header-actions">
            <button type="button" class="btn" id="pr-watch">${ico("folder", 14)}<span>Track folders</span></button>
            <button type="button" class="btn btn-primary" id="pr-new">${ico("plus", 14)}<span>New project</span></button>
          </div>
        </div>
        <div class="master-detail">
          <section class="card">
            <div class="pane-head"><h2 class="section-label">Directory</h2></div>
            <div class="list-scroll">
              ${data.projects.map((p) => `
                <button type="button" class="list-row ${p.id === pr.selectedPid ? "selected" : ""}" data-prid="${esc(p.id)}">
                  <span class="row-title">${esc(p.name)}</span>
                  ${p.status ? `<span class="pill">${esc(p.status)}</span>` : ""}
                </button>
              `).join("")}
            </div>
          </section>

          <section class="card">
            <div class="pane-head">
              <div style="min-width:0">
                <h3 style="margin:0;font-family:var(--font-display);font-size:18px;font-weight:600;letter-spacing:-0.02em">${esc(project.name)}</h3>
                ${project.aliases.length ? `<div class="row-meta">Aliases: ${esc(project.aliases.join(", "))}</div>` : ""}
              </div>
              <div class="action-wrap">
                ${!project.unfiled ? `
                  <button type="button" class="btn btn-sm" id="pr-timeline">${ico("clock", 13)}<span>Timeline</span></button>
                  <button type="button" class="btn btn-sm" id="pr-edit">Edit</button>
                ` : ""}
                <button type="button" class="btn btn-sm btn-primary" id="pr-add-item">${ico("plus", 13)}<span>Add item</span></button>
              </div>
            </div>
            <div style="padding:12px 20px;border-bottom:1px solid var(--line);font-size:13px;color:var(--muted)">${esc(project.description || "No description.")}</div>
            <div class="list-scroll" style="min-height:140px">
              ${items.length ? items.map((it) => `
                <button type="button" class="list-row ${it.id === pr.selectedItemId ? "selected" : ""}" data-itid="${esc(it.id)}">
                  <span class="row-title">${esc(it.title)}</span>
                  <div class="action-wrap" style="flex-shrink:0">
                    ${it.speaker === "assistant" ? '<span class="pill">Assistant</span>' : ""}
                    <span class="pill">${esc(it.kind)}</span>
                    <span class="pill ${it.display_state === "Likely complete" ? "pill-accent" : ""}">${esc(it.display_state)}</span>
                    ${it.review_links ? `<span class="pill pill-warn">Review links</span>` : ""}
                  </div>
                </button>
              `).join("") : `<div class="empty" style="padding:28px"><p class="empty-desc">No items filed here yet.</p></div>`}
            </div>
            ${item ? `
              <div class="project-evidence">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
                  <span class="section-label">Item evidence${item.evidence.length ? ` · ${item.evidence.length}` : ""}</span>
                  <div class="action-wrap">
                    <button type="button" class="btn btn-sm" id="it-edit">Edit</button>
                    <button type="button" class="btn btn-sm" id="it-links">${item.review_links ? "Review links" : "Links"}</button>
                    <button type="button" class="btn btn-sm" id="it-merge" ${data.all_items.length > 1 ? "" : "disabled"}>Merge</button>
                    <button type="button" class="btn btn-sm btn-danger" id="it-forget" ${item.evidence.length ? "" : "disabled"}>Forget item</button>
                  </div>
                </div>
                <div>${passagePanel("it-ev", item.evidence, pr.evidenceIdx)}</div>
              </div>
            ` : ""}
          </section>
        </div>
      </div>
    `;

    $("#pr-watch").onclick = openWatchModal;
    $("#pr-new").onclick = () => openProjectModal(null);
    $("#pr-add-item").onclick = () => openItemModal({ projectId: project.unfiled ? null : project.id });
    if ($("#pr-edit")) $("#pr-edit").onclick = () => openProjectModal(project);
    if ($("#pr-timeline")) $("#pr-timeline").onclick = () => openTimelineModal(project.id);
    stage.querySelectorAll("[data-prid]").forEach((btn) => {
      btn.onclick = () => { pr.selectedPid = btn.dataset.prid; pr.selectedItemId = null; renderProjects(); };
    });
    stage.querySelectorAll("[data-itid]").forEach((btn) => {
      btn.onclick = () => {
        if (pr.selectedItemId === btn.dataset.itid) return;
        pr.selectedItemId = btn.dataset.itid;
        pr.evidenceIdx = 0;
        renderProjects();
      };
      btn.ondblclick = () => { const it = items.find((x) => x.id === btn.dataset.itid); if (it) openItemModal({ item: it }); };
    });
    if (focused.dataset.prid) $("[data-prid].selected")?.focus();
    if (focused.dataset.itid) $("[data-itid].selected")?.focus();
    if (item) {
      wirePassage("it-ev", item.evidence, pr.evidenceIdx, (i) => { pr.evidenceIdx = i; }, renderProjects);
      $("#it-edit").onclick = () => openItemModal({ item });
      $("#it-links").onclick = () => openLinksModal(item, data.all_items, data.relations);
      $("#it-merge").onclick = () => openMergeModal(item, data.all_items);
      $("#it-forget").onclick = async () => {
        if (await confirmModal("Forget memory", `Forget "${item.title}" and exclude all its supporting passages from AI? Originals remain searchable. Backups and exports may retain the text.`, "Forget", true)) {
          try { await api("/api/items/forget", { method: "POST", body: { item_id: item.id } }); toast("Memory forgotten."); renderProjects(); refreshChrome(); } catch (e) { toast(e.message, true); }
        }
      };
    }
  }

  /* ---- View 7: Connections ---- */
  async function renderConnections() {
    const cn = state.connections;
    const request = ++cn.request;
    const data = await api("/api/connections");
    if (request !== cn.request || state.view !== "connections") return;
    cn.data = data;
    const focused = document.activeElement;
    const findings = cn.data.findings.filter((f) => cn.filter === "all" || f.kind === cn.filter);
    if (!findings.some((f) => f.id === cn.selectedId)) cn.selectedId = findings[0]?.id || null;
    const sel = findings.find((f) => f.id === cn.selectedId) || null;
    const stage = $("#stage");
    stage.innerHTML = `
      <div class="view">
        <div class="view-header">
          <div>
            <h1 class="view-title">Connections</h1>
            <p class="view-subtitle">${esc(cn.data.message)}</p>
          </div>
          <div class="header-actions">
            <button type="button" class="btn btn-primary" id="cn-scan" ${cn.data.scanning ? "disabled" : ""}>${ico("refresh", 14)}<span>${cn.data.scanning ? "Scanning…" : "Find connections"}</span></button>
          </div>
        </div>
        <div class="filter-bar">
          ${["all", "repeat", "conflict", "connection"].map((k) => `<button type="button" class="pill pill-btn ${cn.filter === k ? "active" : ""}" data-cf="${k}">${k === "all" ? "All types" : k[0].toUpperCase() + k.slice(1)}</button>`).join("")}
        </div>
        <div class="master-detail">
          <section class="card">
            <div class="list-scroll">
              ${findings.length ? findings.map((f) => `
                <button type="button" class="list-row list-row-col ${f.id === cn.selectedId ? "selected" : ""}" data-fid="${esc(f.id)}">
                  <span class="pill">${esc(f.kind)}</span>
                  <div class="row-snippet">${esc(f.preview)}</div>
                </button>
              `).join("") : `<div class="empty"><p class="empty-desc">${cn.data.scanned ? "No matching findings." : "Run Find connections to compare saved passages."}</p></div>`}
            </div>
          </section>
          <section class="card" style="padding:18px 20px;gap:14px">
            ${sel ? `
              <p class="muted" style="margin:0;font-size:13px">${esc(sel.reason)}${sel.earlier.ambiguous || sel.later.ambiguous ? " Shared evidence belongs to multiple items. Review it in Projects." : ""}</p>
              <div class="compare-grid">
                <div class="card card-pad" style="background:var(--sidebar)">
                  <span class="section-label" style="margin-bottom:8px">Earlier passage</span>
                  <div class="row-title" style="margin-bottom:2px">${esc(sel.earlier.label)}</div>
                  <div class="row-meta" style="margin-bottom:10px">${esc(sel.earlier.written)} · ${esc(sel.earlier.project)}</div>
                  <div class="prose" style="font-size:13px;flex:1;overflow-y:auto">${esc(sel.earlier.text)}</div>
                  <div style="margin-top:10px"><button type="button" class="link-btn" id="cn-open-e">Open source</button></div>
                </div>
                <div class="card card-pad" style="background:var(--sidebar)">
                  <span class="section-label" style="margin-bottom:8px">Later passage</span>
                  <div class="row-title" style="margin-bottom:2px">${esc(sel.later.label)}</div>
                  <div class="row-meta" style="margin-bottom:10px">${esc(sel.later.written)} · ${esc(sel.later.project)}</div>
                  <div class="prose" style="font-size:13px;flex:1;overflow-y:auto">${esc(sel.later.text)}</div>
                  <div style="margin-top:10px"><button type="button" class="link-btn" id="cn-open-l">Open source</button></div>
                </div>
              </div>
              <div style="display:flex;justify-content:space-between">
                <button type="button" class="btn" id="cn-dismiss">Dismiss</button>
                <button type="button" class="btn btn-primary" id="cn-combine" ${sel.can_combine ? "" : "disabled"}>Combine repeat</button>
              </div>
            ` : `<div class="empty"><p class="empty-desc">Select a finding to compare its passages side by side.</p></div>`}
          </section>
        </div>
      </div>
    `;
    if (focused.dataset.fid) $("[data-fid].selected")?.focus();
    $("#cn-scan").onclick = async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        await api("/api/connections/scan", { method: "POST" });
        if (state.view === "connections") renderConnections();
      } finally { button.disabled = false; }
    };
    stage.querySelectorAll("[data-cf]").forEach((b) => { b.onclick = () => { cn.filter = b.dataset.cf; renderConnections(); }; });
    stage.querySelectorAll("[data-fid]").forEach((b) => { b.onclick = () => { cn.selectedId = b.dataset.fid; renderConnections(); }; });
    if (sel) {
      $("#cn-open-e").onclick = () => sel.earlier.revision_id ? openEvidenceModal(sel.earlier.revision_id, sel.earlier.text) : navigate("projects", { projectId: sel.earlier.project_id, itemId: sel.earlier.item_id });
      $("#cn-open-l").onclick = () => sel.later.revision_id ? openEvidenceModal(sel.later.revision_id, sel.later.text) : navigate("projects", { projectId: sel.later.project_id, itemId: sel.later.item_id });
      $("#cn-dismiss").onclick = async () => {
        try { await api("/api/connections/dismiss", { method: "POST", body: { finding_id: sel.id } }); renderConnections(); } catch (e) { toast(e.message, true); }
      };
      $("#cn-combine").onclick = async () => {
        const message = sel.earlier.item_id && sel.later.item_id
          ? "Merge the items and keep the earlier item's fields and both sets of evidence?"
          : sel.earlier.item_id || sel.later.item_id
            ? `Add the new passage as evidence to “${sel.earlier.item_title || sel.later.item_title}” and keep its fields?`
            : "Create an unfiled suggestion with both passages as evidence?";
        if (await confirmModal("Combine repeat", message, "Combine")) {
          try { const r = await api("/api/connections/combine", { method: "POST", body: { finding_id: sel.id } }); toast("Combined."); navigate("projects", { itemId: r.item_id }); } catch (e) { toast(e.message, true); }
        }
      };
    }
  }

  /* ---- View 8: Status ---- */
  async function confirmPath(endpoint, title, message, action, danger = false) {
    const choice = await api(endpoint, { method: "POST", body: { preview: true } });
    if (choice.cancelled || state.view !== "status" || modalOpen()) return;
    if (!await confirmModal(title, message + "\n\n" + choice.path, action, danger)) return;
    return api(endpoint, { method: "POST", body: { path: choice.path } });
  }

  async function renderStatus(live = false, checkModel = false) {
    const data = await api(checkModel ? "/api/status?check_model=1" : "/api/status");
    if (state.view !== "status" || (live && modalOpen())) return;
    const old = $("#st-exclusions");
    const focused = document.activeElement;
    const scroll = $(".view-scroll")?.scrollTop || 0;
    const draft = old && old.value !== old.defaultValue ? old.value : data.exclusions;
    if (live && old && JSON.stringify(data) === JSON.stringify(state.status.data)) return;
    state.status.data = data;
    const stage = $("#stage");
    stage.innerHTML = `
      <div class="view view-scroll">
        <div class="view-header">
          <div>
            <h1 class="view-title">Sources &amp; status</h1>
            <p class="view-subtitle">Local capture folders, exclusions, AI health, and library maintenance.</p>
          </div>
          <div class="header-actions">
            <button type="button" class="btn" id="st-pause">${data.paused ? "Resume capture" : "Pause capture"}</button>
            <button type="button" class="btn btn-primary" id="st-rescan" ${data.paused || data.capture_state === "Scanning…" || (!data.roots.length && !data.project_root) ? "disabled" : ""}>Rescan now</button>
          </div>
        </div>

        <div class="status-grid">
          <section class="card card-pad" style="gap:14px">
            <div style="display:flex;align-items:center;justify-content:space-between">
              <h2 class="section-label">Approved folders</h2>
              <button type="button" class="btn btn-sm" id="st-add-folder">${ico("plus", 13)}<span>Add folder</span></button>
            </div>
            <div style="border:1px solid var(--line);border-radius:9px;overflow:hidden">
              ${data.roots.length ? data.roots.map((r) => `
                <div class="list-row" style="padding:9px 12px">
                  <div style="min-width:0">
                    <div class="row-title mono" style="font-size:12px">${esc(r.path)}</div>
                    ${r.is_inbox ? `<span class="pill pill-accent" style="margin-top:3px">Phone inbox</span>` : ""}
                  </div>
                  <div class="action-wrap">
                    ${!r.is_inbox ? `<button type="button" class="link-btn" data-inbox="${esc(r.path)}">Set inbox</button>` : ""}
                    <button type="button" class="btn btn-ghost btn-sm" aria-label="Remove folder" data-rm-folder="${esc(r.path)}">${ico("trash", 13)}</button>
                  </div>
                </div>
              `).join("") : `<div style="padding:18px;font-size:12.5px" class="muted">No note folders approved yet.</div>`}
            </div>
            <div>
              <label class="section-label" style="display:block;margin-bottom:4px">Exclusions</label>
              <div class="muted" style="font-size:11.5px;margin-bottom:6px">One relative glob per line, e.g. <span class="mono">private/**</span></div>
              <textarea class="textarea mono" id="st-exclusions" rows="3" style="font-size:12px">${esc(data.exclusions)}</textarea>
              <div style="display:flex;justify-content:flex-end;margin-top:8px">
                <button type="button" class="btn btn-sm" id="st-save-excl">Save exclusions</button>
              </div>
            </div>
          </section>

          <section class="card card-pad" style="gap:14px">
            <h2 class="section-label">Capture status</h2>
            <div class="kv-list">
              <div class="kv-row"><span class="kv-key">Capture</span><span class="kv-val">${esc(data.capture_state)} · ${data.pending_files} pending</span></div>
              <div class="kv-row"><span class="kv-key">Last scan</span><span class="kv-val">${esc(data.last_scan)}</span></div>
              <div class="kv-row"><span class="kv-key">Project tracking</span><span class="kv-val">${esc(data.project_check)}</span></div>
              ${data.watch_status ? `<div class="kv-row"><span class="kv-key">Project scan</span><span class="kv-val">${esc(data.watch_status)}</span></div>` : ""}
              <div class="kv-row"><span class="kv-key">Phone inbox</span><span class="kv-val">${esc(data.inbox_captured)}</span></div>
              <div class="kv-row"><span class="kv-key">Last backup</span><span class="kv-val">${esc(data.last_backup)}</span></div>
              <div class="kv-row"><span class="kv-key">Sensitive warnings</span><span class="kv-val">${data.warnings}</span></div>
            </div>
            <label class="check-row"><input type="checkbox" id="st-startup" ${data.startup ? "checked" : ""}><span>Launch at Windows sign-in</span></label>
            <div>
              <h3 class="section-label" style="margin-bottom:6px">Last scan problems</h3>
              <div class="mono muted" style="font-size:11.5px;padding:10px 12px;border-radius:8px;background:var(--sidebar);border:1px solid var(--line);white-space:pre-wrap;min-height:48px">${esc(data.problems.join("\n") || "No problems reported.")}</div>
            </div>
          </section>
        </div>

        <div class="status-grid">
          <section class="card card-pad" style="gap:12px">
            <h2 class="section-label">Local AI &amp; background analysis</h2>
            <div class="kv-list">
              <div class="kv-row"><span class="kv-key">Embeddings</span><span class="kv-val">${esc(data.ai_status)}</span></div>
              ${Number.isFinite(data.index_progress) ? `<progress value="${data.index_progress}" max="100" aria-label="Indexing progress"></progress>` : ""}
              <div class="kv-row"><span class="kv-key">Analysis</span><span class="kv-val">${esc(data.generation_status)}</span></div>
              ${data.context_progress ? `<div class="kv-row"><span class="kv-key">Conversation context</span><span class="kv-val">${data.context_progress.complete}/${data.context_progress.total} processed · ${data.context_progress.failed} failed${data.context_progress.scanning ? " · Discovering turns" : ""}</span></div>` : ""}
              <div class="kv-row"><span class="kv-key">Background analysis</span><span class="kv-val">${data.ai_waiting} pending · ${data.ai_failed} failed</span></div>
              <div class="kv-row"><span class="kv-key">Auto-organize</span><span class="kv-val">${state.meta.organizing ? "On" : "Off"} · ${state.meta.review_count} need review</span></div>
              ${data.rescan ? `<div class="kv-row"><span class="kv-key">Historical pass</span><span class="kv-val">${esc(data.rescan.state)} · ${data.rescan.complete}/${data.rescan.total}</span></div>` : ""}
              ${data.privacy_pause ? `<div class="kv-row"><span class="kv-key">Privacy notice</span><span class="kv-val" style="color:var(--warn)">${esc(data.privacy_pause)}</span></div>` : ""}
            </div>
            <div class="action-wrap">
              <button type="button" class="btn btn-sm" id="st-ai-toggle">${data.privacy_pause ? "Review privacy & resume" : data.background_ai_paused ? "Resume background AI" : "Pause background AI"}</button>
              <button type="button" class="btn btn-sm" id="st-retry-ai" ${data.ai_failed || data.ai_waiting ? "" : "disabled"}>Retry analysis</button>
              <button type="button" class="btn btn-sm" id="st-reindex">Retry indexing</button>
              <button type="button" class="btn btn-sm" id="st-history" ${data.privacy_pause || (data.rescan && ["active", "paused"].includes(data.rescan.state)) ? "disabled" : ""}>Analyze older sources…</button>
              ${data.rescan && ["active", "paused"].includes(data.rescan.state) ? `
                <button type="button" class="btn btn-sm" id="st-hist-toggle">${data.rescan.state === "paused" ? "Resume pass" : "Pause pass"}</button>
                <button type="button" class="btn btn-sm btn-danger" id="st-hist-cancel">Cancel pass</button>
              ` : ""}
            </div>
          </section>

          <section class="card card-pad" style="gap:12px">
            <h2 class="section-label">Generation model</h2>
            <div style="font-size:13px;color:var(--ink-2)">${esc(data.model_status)}</div>
            ${data.model_warning ? `<span class="pill pill-warn">${esc(data.model_warning)}</span>` : ""}
            <div class="action-wrap" style="margin-top:auto">
              <button type="button" class="btn btn-sm" id="st-model">Model settings…</button>
              <button type="button" class="btn btn-sm" id="st-automation">Automation…</button>
            </div>
          </section>
        </div>

        <section class="card card-pad" style="gap:12px;margin-bottom:8px">
          <h2 class="section-label">Library maintenance</h2>
          <div class="action-wrap">
            <button type="button" class="btn btn-sm" id="st-backup">Back up…</button>
            <button type="button" class="btn btn-sm" id="st-restore" ${data.capture_state === "Scanning…" || state.meta.importing ? "disabled" : ""}>Restore…</button>
            <button type="button" class="btn btn-sm" id="st-rebuild">Rebuild views</button>
            <button type="button" class="btn btn-sm" id="st-export">Export…</button>
            <button type="button" class="btn btn-sm" id="st-idx-proj">Index projects…</button>
          </div>
          <p class="muted" style="margin:0;font-size:12px">Files must be UTF-8 and available offline. Engram’s database and backups contain private text — store them on encrypted disk.</p>
        </section>
      </div>
    `;

    $(".view-scroll").scrollTop = scroll;
    const editor = $("#st-exclusions");
    editor.value = draft;
    if (old && focused === old) {
      editor.focus({ preventScroll: true });
      editor.setSelectionRange(old.selectionStart, old.selectionEnd);
      editor.scrollTop = old.scrollTop;
    } else if (focused.id.startsWith("st-")) document.getElementById(focused.id)?.focus({ preventScroll: true });
    $("#st-pause").onclick = async () => { await api("/api/status/pause", { method: "POST" }); renderStatus(); refreshChrome(); };
    $("#st-rescan").onclick = async () => { await api("/api/status/rescan", { method: "POST" }); toast("Scan triggered."); setTimeout(renderStatus, 600); };
    $("#st-add-folder").onclick = async () => {
      const result = await confirmPath("/api/status/folders/add", "Approve folder",
        "Capture local UTF-8 Markdown and text files in this folder and its subfolders?", "Approve");
      if (result) { toast("Folder approved."); renderStatus(); }
    };
    stage.querySelectorAll("[data-rm-folder]").forEach((b) => {
      b.onclick = async () => {
        const path = b.dataset.rmFolder;
        if (!await confirmModal("Remove folder", "Stop capturing from this folder? Saved revisions will remain in Engram.\n\n" + path, "Remove")) return;
        await api("/api/status/folders/remove", { method: "POST", body: { path } });
        renderStatus();
      };
    });
    stage.querySelectorAll("[data-inbox]").forEach((b) => {
      b.onclick = async () => { await api("/api/status/folders/inbox", { method: "POST", body: { path: b.dataset.inbox } }); renderStatus(); };
    });
    $("#st-save-excl").onclick = async () => {
      const text = editor.value;
      try { await api("/api/status/exclusions", { method: "POST", body: { text } }); editor.defaultValue = text; toast("Exclusions saved."); renderStatus(); } catch (e) { toast(e.message, true); }
    };
    $("#st-startup").onchange = async (e) => {
      try { await api("/api/status/startup", { method: "POST", body: { enabled: e.target.checked } }); } catch (err) { toast(err.message, true); e.target.checked = !e.target.checked; }
    };
    $("#st-ai-toggle").onclick = async () => {
      if (data.privacy_pause && !(await confirmModal("Review privacy settings", `${data.privacy_pause}\n\nReview exclusions before resuming AI.`, "Resume AI"))) return;
      await api("/api/status/ai/toggle", { method: "POST" });
      renderStatus(); refreshChrome();
    };
    $("#st-retry-ai").onclick = openFailuresModal;
    $("#st-reindex").onclick = async () => { await api("/api/status/reindex", { method: "POST" }); toast("Embeddings queued."); refreshChrome(); };
    $("#st-history").onclick = () => openHistoryModal(data.projects);
    if ($("#st-hist-toggle")) $("#st-hist-toggle").onclick = async () => { await api("/api/status/history/toggle", { method: "POST" }); renderStatus(); };
    if ($("#st-hist-cancel")) $("#st-hist-cancel").onclick = async () => {
      if (await confirmModal("Cancel historical pass", "Stop processing remaining older records?", "Cancel pass", true)) {
        await api("/api/status/history/cancel", { method: "POST" }); renderStatus();
      }
    };
    $("#st-model").onclick = openModelModal;
    $("#st-automation").onclick = openAutomationModal;
    $("#st-backup").onclick = async () => {
      try { const r = await api("/api/status/backup", { method: "POST" }); if (!r.cancelled) toast(`Backup saved.`); renderStatus(); } catch (e) { toast(e.message, true); }
    };
    $("#st-restore").onclick = async () => {
      const result = await confirmPath("/api/status/restore", "Restore backup",
        "Replace your current library with this backup? Engram saves a pre-restore copy and pauses capture until you approve folders again.", "Restore", true);
      if (result) { toast(result.notice); $("#stage").replaceChildren(); renderStatus(); refreshChrome(); }
    };
    $("#st-rebuild").onclick = () => rebuildViews();
    $("#st-export").onclick = async () => {
      try { const r = await api("/api/status/export", { method: "POST" }); if (!r.cancelled) toast(`Exported to ${r.path}`); } catch (e) { toast(e.message, true); }
    };
    $("#st-idx-proj").onclick = async () => {
      const result = await confirmPath("/api/status/index_projects", "Index projects",
        "Add one project per subfolder and save each top-level README? This runs once and skips source code.", "Index projects");
      if (result) { toast(result.notice); refreshChrome(); }
    };
  }

  /* ---- Modals ---- */
  function openShortcutsModal() {
    const keys = [
      ...(state.meta.tray_available ? [["Ctrl + Alt + Space", "Show Search from Windows"], ["Esc", "Hide in the system tray when no dialog is open"]] : []),
      ["Ctrl + L", "Search your library"],
      ["Ctrl + K", "Ask Engram"],
      ["Ctrl + I", "Import AI conversations"],
      ["Ctrl + 1 … 8", "Jump to a view by position"],
      ["Ctrl + Tab", "Cycle views. Add Shift to go back."],
      ["Ctrl + F", "Filter Conversations or focus Search"],
      ["↓ / Enter", "Move from the search box to results"],
      ["↑ / ↓", "Select the previous or next result"],
      ["Ctrl + Shift + D", "Switch light and dark mode"],
      ["F1", "Show keyboard shortcuts"],
      ["Esc", "Close active dialog"],
    ];
    openModal({
      title: "Keyboard shortcuts",
      bodyHtml: `<div class="shortcut-grid">${keys.map(([k, l]) => `<kbd class="keycap">${esc(k)}</kbd><span class="muted">${esc(l)}</span>`).join("")}</div>`,
      footHtml: `<button type="button" class="btn btn-primary" id="sc-ok">Done</button>`,
      onMount: (c) => { $("#sc-ok", c).onclick = closeModal; },
    });
  }

  async function openEvidenceModal(revisionId, quote = "", fallback = null) {
    try {
      const ev = await api(`/api/evidence/${encodeURIComponent(revisionId)}`);
      const idx = quote ? ev.body.indexOf(quote) : -1;
      if (quote && idx < 0) throw new Error("This passage no longer matches the stored evidence.");
      const html = idx >= 0 ? highlightMatch(ev.body, idx, quote) : esc(ev.body);
      openModal({
        title: "Stored evidence",
        wide: true,
        bodyHtml: `
          <div class="row-meta mono" style="margin-bottom:12px">${esc(ev.origin)} · ${esc(ev.speaker)} · ${esc((ev.written || "").slice(0, 10))}</div>
          <div class="prose" id="ev-prose">${html}</div>
        `,
        footHtml: `<button type="button" class="btn btn-primary" id="ev-close">Close</button>`,
        onMount: (c) => {
          $("#ev-close", c).onclick = closeModal;
          const m = $("mark", c);
          if (m) m.scrollIntoView({ block: "center" });
        },
      });
    } catch (e) {
      if (fallback) fallback();
      else toast(e.message, true);
    }
  }

  async function openThreadModal(revisionId) {
    try {
      const t = await api(`/api/thread/${encodeURIComponent(revisionId)}`);
      openModal({
        title: t.title,
        wide: true,
        bodyHtml: `
          <div class="row-meta" style="margin-bottom:10px">${esc(t.provider)} · ${t.turns.length} ${t.turns.length === 1 ? "turn" : "turns"}</div>
          ${t.turns.map((turn) => `
            <div class="turn-block" ${turn.id === t.selected_id ? 'id="th-selected" style="background:var(--accent-soft);padding:12px 14px;border-radius:10px;border:none;margin:6px 0"' : ""}>
              <div class="turn-head">
                <span class="turn-role">${esc(turn.role)}</span>
                <span class="turn-meta">Turn ${esc(turn.turn)} · ${esc(turn.written)}${turn.id === t.selected_id ? " · Selected" : ""}</span>
              </div>
              <div class="prose">${esc(turn.body)}</div>
            </div>
          `).join("")}
        `,
        footHtml: `<button type="button" class="btn btn-primary" id="th-close">Close</button>`,
        onMount: (c) => {
          $("#th-close", c).onclick = closeModal;
          $("#th-selected", c)?.scrollIntoView({ block: "center" });
        },
      });
    } catch (e) { toast(e.message, true); }
  }

  async function openTimelineModal(pid) {
    const data = await api(`/api/projects/${encodeURIComponent(pid)}/timeline`);
    let mode = "entries";
    const renderBody = (card) => {
      const rows = data[mode] || [];
      const preview = $("#tl-preview", card);
      const open = $("#tl-open", card);
      preview.textContent = "";
      open.disabled = true;
      $("#tl-list", card).innerHTML = rows.length ? rows.map((entry, i) => `
        <button type="button" class="list-row" data-tli="${i}">
          <span class="row-title">${esc(entry.label)}${entry.text && entry.text !== entry.label ? ` · ${esc(entry.text)}` : ""}</span>
          <span class="row-meta">${esc((entry.written || "").slice(0, 10) || "Undated")}</span>
        </button>
      `).join("") : `<div class="empty"><p class="empty-desc">No items found.</p></div>`;
      const buttons = card.querySelectorAll("[data-tli]");
      buttons.forEach((btn) => {
        btn.onclick = () => {
          const entry = rows[Number(btn.dataset.tli)];
          buttons.forEach((row) => row.classList.toggle("selected", row === btn));
          preview.textContent = entry.text || entry.label;
          preview.scrollTop = 0;
          open.disabled = !(entry.revision_id || entry.item_id);
          open.onclick = () => {
            closeModal();
            const fallback = entry.item_id ? () => navigate("projects", { projectId: pid, itemId: entry.item_id }) : null;
            if (entry.revision_id) openEvidenceModal(entry.revision_id, entry.quote || entry.text, fallback);
            else fallback?.();
          };
        };
        btn.ondblclick = () => open.click();
        btn.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); btn.click(); open.click(); } };
      });
      buttons[0]?.click();
    };
    openModal({
      title: `${data.name} · Timeline`,
      wide: true,
      bodyHtml: `
        <p class="muted" style="margin:0 0 14px;line-height:1.6">${esc(data.summary)}</p>
        <div style="display:flex;gap:6px;margin-bottom:10px">
          <button type="button" class="pill pill-btn active" id="tl-recent">Recent activity</button>
          <button type="button" class="pill pill-btn" id="tl-stale">Forgotten work</button>
        </div>
        <div id="tl-list" style="border:1px solid var(--line);border-radius:10px;max-height:240px;overflow-y:auto"></div>
        <div class="prose compact-proof" style="margin-top:12px" id="tl-preview"></div>
      `,
      footHtml: `<button type="button" class="btn" id="tl-close">Close</button><button type="button" class="btn btn-primary" id="tl-open">Open source</button>`,
      onMount: (c) => {
        renderBody(c);
        $("#tl-recent", c).onclick = () => { mode = "entries"; $("#tl-recent", c).classList.add("active"); $("#tl-stale", c).classList.remove("active"); renderBody(c); };
        $("#tl-stale", c).onclick = () => { mode = "stale"; $("#tl-stale", c).classList.add("active"); $("#tl-recent", c).classList.remove("active"); renderBody(c); };
        $("#tl-close", c).onclick = closeModal;
      },
    });
  }

  function proofDetails(quotes) {
    if (!quotes.length) return "";
    return `<details class="item-proof"><summary class="row-meta">Supporting passages (${quotes.length})</summary>
      ${quotes.map((text) => `<div class="prose compact-proof">${esc(text)}</div>`).join("")}</details>`;
  }

  async function openActivityModal() {
    const data = await api("/api/activity");
    openModal({
      title: "Activity & undo history",
      wide: true,
      bodyHtml: data.entries.length ? data.entries.map((e) => `
        <div class="list-row" style="align-items:flex-start;padding:12px 4px">
          <div style="min-width:0;flex:1">
            <div class="row-title">${esc(e.action)} <span class="row-meta">· ${esc(e.actor)} · ${esc(e.at)}</span></div>
            <div class="muted" style="font-size:12.5px;margin-top:2px">${esc(e.summary)}</div>
            ${e.changes.map((ch) => `<div class="row-meta mono" style="margin-top:3px">${esc(ch.field)}: ${esc(ch.old)} → ${esc(ch.new)}</div>`).join("")}
            ${proofDetails(e.evidence.map((p) => [p.written?.slice(0, 10), p.role, p.quote].filter(Boolean).join(" · ")))}
          </div>
          <div class="action-wrap">
            ${e.status ? `<span class="pill">${esc(e.status)}</span>` : ""}
            ${e.active ? `<button type="button" class="btn btn-sm" data-undo="${e.seq}">Undo</button>` : ""}
          </div>
        </div>
      `).join("") : `<div class="empty"><p class="empty-desc">No activity recorded yet.</p></div>`,
      footHtml: `<button type="button" class="btn btn-primary" id="ac-close">Close</button>`,
      onMount: (c) => {
        $("#ac-close", c).onclick = closeModal;
        c.querySelectorAll("[data-undo]").forEach((btn) => {
          btn.onclick = async () => {
            const seq = Number(btn.dataset.undo);
            try {
              const prev = await api("/api/activity/undo_preview", { method: "POST", body: { seq } });
              if (prev.dependent.length) {
                if (prev.is_automation) {
                  openModal({
                    title: "Review dependent changes first",
                    bodyHtml: `<p>Undo these later changes before undoing this automatic change.</p>
                      <ul>${prev.summaries.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>`,
                    footHtml: '<button type="button" class="btn" id="ac-back">Back to activity</button>',
                    onMount: (card) => { $("#ac-back", card).onclick = openActivityModal; },
                  });
                  return;
                }
                const ok = await confirmModal("Undo dependent changes", `Also undo:\n${prev.summaries.join("\n")}`, "Undo all", true);
                if (!ok) return;
              }
              await api("/api/activity/undo", { method: "POST", body: { seq, cascade: prev.dependent.length > 0 } });
              toast("Change undone.");
              openActivityModal();
              if (state.view === "review") renderReview();
              refreshChrome();
            } catch (err) { toast(err.message, true); }
          };
        });
      },
    });
  }

  async function openTrialModal() {
    const data = await api("/api/trial");
    if (!data.started) {
      if (await confirmModal("Start a local seven-day trial?", "Track time spent reviewing suggestions locally. Only dates and elapsed seconds are stored; no data leaves your computer.", "Start trial")) {
        await api("/api/trial/start", { method: "POST" });
        state.review.openedAt = performance.now();
        toast("Local trial started.");
      }
      return;
    }
    const r = data.summary;
    const delay = r.queue.capture_to_classification_seconds;
    const samples = r.skipped_audit.samples || [];
    openModal({
      title: "Local seven-day trial",
      bodyHtml: `
        <div class="kv-list">
          <div class="kv-row"><span class="kv-key">Window</span><span class="kv-val">${esc(r.since.slice(0, 10))} – ${esc(r.until.slice(0, 10))}</span></div>
          <div class="kv-row"><span class="kv-key">Captures</span><span class="kv-val">${r.exposure.captures} · ${r.exposure.sources} sources</span></div>
          <div class="kv-row"><span class="kv-key">Analyzed</span><span class="kv-val">${r.exposure.classified_inputs}/${r.exposure.eligible_inputs} eligible</span></div>
          <div class="kv-row"><span class="kv-key">Median delay</span><span class="kv-val">${delay.count ? delay.median + " s" : "—"}</span></div>
          <div class="kv-row"><span class="kv-key">Proposals</span><span class="kv-val">${r.review.proposals_queued} · ${r.review.accepted} accepted · ${r.review.rejected} dismissed</span></div>
          <div class="kv-row"><span class="kv-key">Review changes</span><span class="kv-val">${r.review.accepted_with_edits} edited · ${r.review.changes_undone} undone</span></div>
          <div class="kv-row"><span class="kv-key">Median review time</span><span class="kv-val">${r.review.seconds.median ?? "—"} s</span></div>
          <div class="kv-row"><span class="kv-key">No suggestions</span><span class="kv-val">${r.skipped_audit.eligible_completed_without_proposals} eligible inputs</span></div>
          <div class="kv-row"><span class="kv-key">Trial</span><span class="kv-val">${r.seven_days_observed ? "Seven days observed" : "In progress"}</span></div>
          ${samples.length ? `<select id="tr-sample" class="select" aria-label="Inspect a sample of skipped inputs">${samples.map((sample, i) => `<option value="${i}">${esc(sample.revision_id)}</option>`).join("")}</select>` : ""}
        </div>
      `,
      footHtml: `${samples.length ? '<button type="button" class="btn" id="tr-open">Open sampled source</button>' : ""}<button type="button" class="btn btn-primary" id="tr-close">Close</button>`,
      onMount: (c) => {
        $("#tr-close", c).onclick = closeModal;
        if (samples.length) $("#tr-open", c).onclick = () => openSource(samples[Number($("#tr-sample", c).value)]);
      },
    });
  }

  function openResolveModal(prop, items, collectEdits, elapsed) {
    let selectedId = items.some((it) => it.id === prop.target_id) ? prop.target_id : null;
    openModal({
      title: "Choose target or action",
      wide: true,
      bodyHtml: `
        <p class="muted" style="margin:0 0 12px">Select an existing item to update or attach evidence, or create separately.</p>
        <div style="border:1px solid var(--line);border-radius:10px;max-height:300px;overflow-y:auto" id="rs-list">
          ${items.map((it) => `
            <button type="button" class="list-row ${it.id === selectedId ? "selected" : ""}" data-rsid="${esc(it.id)}">
              <span class="row-title">${esc(it.title)}</span>
              <span class="row-meta">${esc(it.project)} · ${esc(it.state)} · ${esc(it.date || "Undated")}</span>
            </button>
          `).join("")}
        </div>
      `,
      footHtml: `
        <button type="button" class="btn" id="rs-attach">Attach evidence</button>
        <button type="button" class="btn" id="rs-update">Update selected</button>
        <button type="button" class="btn btn-primary" id="rs-create">Create separately</button>
      `,
      onMount: (c) => {
        c.querySelectorAll("[data-rsid]").forEach((btn) => {
          btn.onclick = () => {
            selectedId = btn.dataset.rsid;
            c.querySelectorAll("[data-rsid]").forEach((x) => x.classList.toggle("selected", x === btn));
          };
        });
        const go = async (op) => {
          if (op !== "create" && !selectedId) return toast("Choose the item to change.", true);
          try {
            await api("/api/review/accept", {
              method: "POST",
              body: { proposal_id: prop.id, operation: op, target_id: op === "create" ? null : selectedId, edits: op === "attach" ? {} : collectEdits(), elapsed: elapsed() },
            });
            closeModal(); toast("Saved."); renderReview(); refreshChrome();
          } catch (e) { toast(e.message, true); }
        };
        $("#rs-attach", c).onclick = () => go("attach");
        $("#rs-update", c).onclick = () => go("update");
        $("#rs-create", c).onclick = () => go("create");
      },
    });
  }

  function openProjectModal(project) {
    openModal({
      title: project ? "Edit project" : "New project",
      bodyHtml: `
        <div class="field-row"><label class="field-label">Name</label><input class="input" id="pm-name" value="${esc(project?.name || "")}"></div>
        <div class="field-row"><label class="field-label">Description</label><textarea class="textarea" id="pm-desc" rows="3">${esc(project?.description || "")}</textarea></div>
        <div class="field-row"><label class="field-label">Aliases (comma separated)</label><input class="input" id="pm-alias" value="${esc((project?.aliases || []).join(", "))}"></div>
        <div class="field-row"><label class="field-label">Status</label>
          <select class="select" id="pm-status">${["active", "paused", "archived"].map((s) => `<option value="${s}" ${s === (project?.status || "active") ? "selected" : ""}>${s}</option>`).join("")}</select>
        </div>
      `,
      footHtml: `<button type="button" class="btn" id="pm-cancel">Cancel</button><button type="button" class="btn btn-primary" id="pm-save">Save project</button>`,
      onMount: (c) => {
        $("#pm-cancel", c).onclick = closeModal;
        $("#pm-save", c).onclick = async () => {
          try {
            const res = await api("/api/projects/save", {
              method: "POST",
              body: { project_id: project?.id || null, name: $("#pm-name", c).value, description: $("#pm-desc", c).value, aliases: $("#pm-alias", c).value, status: $("#pm-status", c).value },
            });
            closeModal(); toast("Project saved."); navigate("projects", { projectId: res.id });
          } catch (e) { toast(e.message, true); }
        };
        $("#pm-name", c).focus();
      },
    });
  }

  async function openItemModal({ item = null, row = null, projectId = null } = {}) {
    const pdata = state.view === "projects" && state.projects.data || await api("/api/projects");
    const projects = pdata.projects.filter((p) => !p.unfiled);
    const quote = row ? (row.passage || row.body) : null;
    const initTitle = item ? item.title : (quote ? quote.replace(/\s+/g, " ").slice(0, 120) : "");
    const initPid = item ? (item.project_id || "") : (projectId || "");
    openModal({
      title: item ? "Edit item" : "Add item",
      bodyHtml: `
        <div class="field-row"><label class="field-label">Title</label><input class="input" id="im-title" value="${esc(initTitle)}"></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
          <div class="field-row"><label class="field-label">Kind</label><select class="select" id="im-kind">${pdata.kinds.map((k) => `<option value="${esc(k)}" ${k === (item?.kind || "note") ? "selected" : ""}>${esc(k)}</option>`).join("")}</select></div>
          <div class="field-row"><label class="field-label">State</label><select class="select" id="im-state">${pdata.states.map((s) => `<option value="${esc(s)}" ${s === (item?.state || "mentioned") ? "selected" : ""}>${esc(s)}</option>`).join("")}</select></div>
        </div>
        <div class="field-row"><label class="field-label">Project</label><select class="select" id="im-proj"><option value="">Unfiled</option>${projects.map((p) => `<option value="${esc(p.id)}" ${p.id === initPid ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></div>
        <div class="field-row"><label class="field-label">Tags (comma separated)</label><input class="input" id="im-tags" value="${esc((item?.tags || []).join(", "))}"></div>
        ${quote ? `<div class="field-row"><label class="field-label">Source passage</label><div class="prose" style="font-size:12.5px;padding:10px 12px;border-radius:8px;background:var(--sidebar);border:1px solid var(--line);max-height:120px;overflow-y:auto">${esc(quote)}</div></div>` : ""}
      `,
      footHtml: `<button type="button" class="btn" id="im-cancel">Cancel</button><button type="button" class="btn btn-primary" id="im-save">Save item</button>`,
      onMount: (c) => {
        $("#im-cancel", c).onclick = closeModal;
        $("#im-save", c).onclick = async () => {
          try {
            const pid = $("#im-proj", c).value || null;
            const res = await api("/api/items/save", {
              method: "POST",
              body: { item_id: item?.id || null, title: $("#im-title", c).value, kind: $("#im-kind", c).value, state: $("#im-state", c).value, project_id: pid, tags: $("#im-tags", c).value, revision_id: row?.id || null, quote },
            });
            closeModal(); toast("Item saved."); navigate("projects", { projectId: pid || "unfiled:", itemId: res.id });
          } catch (e) { toast(e.message, true); }
        };
        $("#im-title", c).focus();
      },
    });
  }

  function openMergeModal(keep, allItems) {
    const others = allItems.filter((i) => i.id !== keep.id);
    let selId = others[0]?.id || null;
    openModal({
      title: "Merge items",
      wide: true,
      bodyHtml: `
        <p class="muted" style="margin:0 0 12px">Keep <strong>${esc(keep.title)}</strong> and merge evidence from the selected item.</p>
        <div style="border:1px solid var(--line);border-radius:10px;max-height:260px;overflow-y:auto">
          ${others.map((o) => `<button type="button" class="list-row ${o.id === selId ? "selected" : ""}" data-mg="${esc(o.id)}"><span class="row-title">${esc(o.title)}</span><span class="row-meta">${esc(o.kind)} · ${esc(o.project_name)}</span></button>`).join("")}
        </div>
      `,
      footHtml: `<button type="button" class="btn" id="mg-cancel">Cancel</button><button type="button" class="btn btn-primary" id="mg-ok" ${selId ? "" : "disabled"}>Merge</button>`,
      onMount: (c) => {
        c.querySelectorAll("[data-mg]").forEach((b) => { b.onclick = () => { selId = b.dataset.mg; c.querySelectorAll("[data-mg]").forEach((x) => x.classList.toggle("selected", x === b)); }; });
        $("#mg-cancel", c).onclick = closeModal;
        $("#mg-ok", c).onclick = async () => {
          try { await api("/api/items/merge", { method: "POST", body: { keep_id: keep.id, other_id: selId } }); closeModal(); toast("Items merged."); renderProjects(); } catch (e) { toast(e.message, true); }
        };
      },
    });
  }

  function openLinksModal(item, allItems, relations) {
    const others = allItems.filter((o) => o.id !== item.id && o.safe);
    openModal({
      title: `Links · ${item.title}`,
      wide: true,
      bodyHtml: `
        <div style="border:1px solid var(--line);border-radius:10px;margin-bottom:16px">
          ${item.links.length ? item.links.map((l) => `
            <div class="list-row">
              <div style="min-width:0"><div class="row-title">${esc(l.source_title)} <span class="pill" style="margin:0 4px">${esc(l.relation)}</span> ${esc(l.target_title)}</div>${proofDetails(l.evidence)}</div>
              <button type="button" class="btn btn-sm btn-danger" data-unlk="${esc(l.id)}">Remove</button>
            </div>
          `).join("") : `<div style="padding:18px" class="muted">No links yet.</div>`}
        </div>
        <h3 class="section-label" style="margin-bottom:8px">Add link</h3>
        <div style="display:grid;grid-template-columns:140px 1fr auto;gap:8px;align-items:center">
          <select class="select" id="lk-rel">${relations.map((r) => `<option value="${r}">${r}</option>`).join("")}</select>
          <select class="select" id="lk-target">${others.map((o) => `<option value="${esc(o.id)}">${esc(o.title)} (${esc(o.project_name)})</option>`).join("")}</select>
          <button type="button" class="btn btn-primary" id="lk-add" ${others.length ? "" : "disabled"}>Add</button>
        </div>
      `,
      footHtml: `<button type="button" class="btn" id="lk-close">Close</button>`,
      onMount: (c) => {
        $("#lk-close", c).onclick = closeModal;
        c.querySelectorAll("[data-unlk]").forEach((b) => {
          b.onclick = async () => { await api("/api/links/remove", { method: "POST", body: { link_id: b.dataset.unlk } }); closeModal(); toast("Link removed."); renderProjects(); };
        });
        $("#lk-add", c).onclick = async () => {
          try { await api("/api/links/add", { method: "POST", body: { source_id: item.id, target_id: $("#lk-target", c).value, relation: $("#lk-rel", c).value } }); closeModal(); toast("Link saved."); renderProjects(); } catch (e) { toast(e.message, true); }
        };
      },
    });
  }

  async function openWatchModal() {
    const s = await api("/api/status");
    openModal({
      title: "Project folders",
      bodyHtml: `
        <p class="muted" style="margin:0 0 12px;line-height:1.6">Every five minutes Engram checks each direct subfolder’s README and up to 100 recent local Git commit dates and subjects. It skips source code and remote fetches. Status exclusions and Pause capture apply. Stopping keeps previous snapshots.</p>
        <div class="mono" style="font-size:12px;padding:10px 12px;border-radius:8px;background:var(--sidebar);border:1px solid var(--line);margin-bottom:8px">${esc(s.project_root || "Tracking is off")}</div>
        ${s.watch_status ? `<div class="row-meta">${esc(s.watch_status)}</div>` : ""}
      `,
      footHtml: `
        ${s.project_root ? `<button type="button" class="btn" id="wt-stop">Stop tracking</button><button type="button" class="btn" id="wt-check" ${s.paused ? "disabled" : ""}>Check now</button>` : ""}
        <button type="button" class="btn btn-primary" id="wt-choose">Choose folder…</button>
      `,
      onMount: (c) => {
        $("#wt-choose", c).onclick = async () => {
          const choice = await api("/api/watch/choose", { method: "POST", body: { preview: true } });
          if (choice.cancelled || !$("#wt-choose")) return;
          if (!await confirmModal("Track projects", "Start watching this folder?\n\n" + choice.path, "Start tracking")) return;
          await api("/api/watch/choose", { method: "POST", body: { path: choice.path } });
          toast("Project folder updated.");
          if (state.view === "dashboard") renderDashboard();
        };
        if ($("#wt-stop", c)) $("#wt-stop", c).onclick = async () => { await api("/api/watch/stop", { method: "POST" }); closeModal(); toast("Tracking stopped."); };
        if ($("#wt-check", c)) $("#wt-check", c).onclick = async () => { await api("/api/watch/check", { method: "POST" }); closeModal(); toast("Project check started."); };
      },
    });
  }

  async function openAutomationModal() {
    const data = await api("/api/automation");
    openModal({
      title: "Automation",
      bodyHtml: `
        <h3 class="section-label">Imported chats</h3>
        <label class="check-row"><input id="au-index-only" type="checkbox" ${data.index_chats_only ? "checked" : ""}>
          <strong>Use chats for Search and Ask only</strong></label>
        <p class="muted" style="margin:6px 0 12px">Skip memory suggestions for imported chats. Your notes are handled separately.</p>
        <label class="check-row"><input id="au-filter" type="checkbox" ${data.filter_one_offs ? "checked" : ""}>
          <strong>Keep one-off questions in history only</strong></label>
        <p class="muted" style="margin:6px 0 16px">Exclude short, standalone questions and replies from Search, Ask and memories. Change individual chats in Conversations. Turning this off stops future filtering. ${data.history_messages} messages are history only.</p>
        <h3 class="section-label">Memory suggestions</h3>
        <label class="check-row"><input id="au-organize" type="checkbox" ${data.organizing ? "checked" : ""}>
          <strong>Auto-organize existing and new suggestions</strong></label>
        <p class="muted" style="margin:10px 0 16px;line-height:1.6">Save clear memories with their sources and combine matching evidence. Project matches need a name or alias in the passage. Conflicts and changes to existing memories stay in Review. Undo changes in Activity.</p>
        <div id="au-advanced" ${data.organizing ? "hidden" : ""}>
        <p class="muted" style="margin:0 0 14px;line-height:1.6">With auto-organize off, individual permissions require 100 human reviews with at most two edits or dismissals.</p>
        <div style="display:flex;flex-direction:column;gap:10px">
          ${data.actions.map((a) => `
            <label class="check-row" style="${a.eligible ? "" : "opacity:0.55"}">
              <input type="checkbox" data-auto="${esc(a.key)}" ${a.enabled ? "checked" : ""} ${a.eligible ? "" : "disabled"}>
              <span>${esc(a.label)} <span class="row-meta">· ${a.reviewed} reviewed, ${a.wrong} changed</span></span>
            </label>
          `).join("")}
        </div></div>
      `,
      footHtml: `<button type="button" class="btn" id="au-cancel">Cancel</button><button type="button" class="btn btn-primary" id="au-save">Save choices</button>`,
      onMount: (c) => {
        const organize = $("#au-organize", c);
        organize.onchange = () => { $("#au-advanced", c).hidden = organize.checked; };
        $("#au-cancel", c).onclick = closeModal;
        $("#au-save", c).onclick = async () => {
          const save = $("#au-save", c);
          save.disabled = true;
          try {
            const choices = { organize: organize.checked, index_chats_only: $("#au-index-only", c).checked,
              filter_one_offs: $("#au-filter", c).checked };
            if (!organize.checked) c.querySelectorAll("[data-auto]").forEach((el) => { choices[el.dataset.auto] = el.checked; });
            const result = await api("/api/automation", { method: "POST", body: { choices } });
            closeModal();
            toast(result.filed ? `Filed ${result.filed} suggestions. ${result.review_count} need review.` : "Automation settings saved.");
            await refreshChrome(true);
          } catch (e) { save.disabled = false; toast(e.message, true); }
        };
      },
    });
  }

  async function openModelModal() {
    const data = await api("/api/model");
    const choices = [...new Set([data.model, ...(data.models || [])])];
    openModal({
      title: "Local model settings",
      bodyHtml: `
        <div class="field-row">
          <label class="field-label">Generation model</label>
          <div style="display:flex;gap:8px">
            <select class="select" id="md-model">${choices.map((m) => `<option value="${esc(m)}" ${m === data.model ? "selected" : ""}>${esc(m)}</option>`).join("")}</select>
            <button type="button" class="btn btn-sm" id="md-refresh">Refresh</button>
          </div>
          <div class="row-meta" style="margin-top:6px" id="md-catalog"></div>
          <div class="row-meta" style="margin-top:6px" id="md-placement"></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px">
          <div class="field-row"><label class="field-label">Context</label><input class="input mono" id="md-ctx" value="${data.num_ctx}"></div>
          <div class="field-row"><label class="field-label">Batch size</label><input class="input mono" id="md-batch" value="${data.num_batch}"></div>
          <div class="field-row"><label class="field-label">Temperature</label><input class="input mono" id="md-temp" value="${data.temperature}"></div>
        </div>
        <label class="check-row"><input type="checkbox" id="md-think" ${data.think ? "checked" : ""}><span>Enable thinking for questions</span></label>
      `,
      footHtml: `<button type="button" class="btn" id="md-cancel">Cancel</button><button type="button" class="btn btn-primary" id="md-save">Save</button>`,
      onMount: (c) => {
        $("#md-cancel", c).onclick = closeModal;
        const chooser = $("#md-model", c);
        const placement = $("#md-placement", c);
        const catalog = $("#md-catalog", c);
        const preview = async (info) => {
          const model = chooser.value;
          catalog.textContent = !data.local_ai ? "Local AI is disabled." :
            !data.models ? "Could not list installed models. Check Ollama and refresh." :
            !data.models.length ? "No generation models installed." :
            data.models.includes(model) ? "" : "Selected model is not installed.";
          placement.textContent = "Checking model placement…";
          const result = info || await api("/api/model/refresh", { method: "POST", body: { model } });
          if (model === chooser.value) placement.textContent = result.placement + (result.uses_cpu ? " CPU fallback. Generation may be slower." : "");
        };
        preview(data);
        chooser.onchange = () => preview();
        $("#md-refresh", c).onclick = async (event) => {
          const refresh = event.currentTarget;
          refresh.disabled = true;
          try {
            data.models = (await api("/api/model")).models;
            const model = chooser.value;
            const models = [...new Set([model, data.model, ...(data.models || [])])];
            chooser.replaceChildren(...models.map((name) => new Option(name, name)));
            await preview();
          } finally { refresh.disabled = false; }
        };
        $("#md-save", c).onclick = async () => {
          try {
            if (!["#md-ctx", "#md-batch"].every((id) => /^\d+$/.test($(id, c).value.trim())) ||
                !$("#md-temp", c).value.trim() || !Number.isFinite(Number($("#md-temp", c).value))) {
              return toast("Use whole numbers for context and batch size, and a number for temperature.", true);
            }
            await api("/api/model/save", {
              method: "POST",
              body: { model: $("#md-model", c).value, num_ctx: Number($("#md-ctx", c).value), num_batch: Number($("#md-batch", c).value), temperature: Number($("#md-temp", c).value), think: $("#md-think", c).checked },
            });
            closeModal(); toast("Model settings saved."); if (state.view === "status") renderStatus();
          } catch (e) { toast(e.message, true); }
        };
      },
    });
  }

  async function openFailuresModal() {
    const data = await api("/api/status/ai/failures");
    if (!data.failures.length) {
      await api("/api/status/ai/retry", { method: "POST" });
      toast("Pending analysis re-queued.");
      renderStatus();
      return;
    }
    openModal({
      title: "Analysis failures",
      wide: true,
      bodyHtml: data.failures.map((f) => `
        <div class="list-row">
          <div style="min-width:0"><div class="row-title">${esc(f.path)}</div><div class="row-meta">${esc(f.reason)}</div></div>
          <button type="button" class="btn btn-sm" data-rf-id="${esc(f.revision_id)}" data-rf-op="${esc(f.operation)}">Retry</button>
        </div>
      `).join(""),
      footHtml: `<button type="button" class="btn" id="fl-close">Close</button><button type="button" class="btn btn-primary" id="fl-all">Retry all</button>`,
      onMount: (c) => {
        $("#fl-close", c).onclick = closeModal;
        $("#fl-all", c).onclick = async () => { await api("/api/status/ai/retry", { method: "POST" }); closeModal(); toast("All failures queued."); renderStatus(); };
        c.querySelectorAll("[data-rf-id]").forEach((b) => {
          b.onclick = async () => { await api("/api/status/ai/retry", { method: "POST", body: { revision_id: b.dataset.rfId, operation: b.dataset.rfOp } }); closeModal(); renderStatus(); };
        });
      },
    });
  }

  function openHistoryModal(projects) {
    let previewId = null;
    let version = 0;
    openModal({
      title: "Analyze older sources",
      bodyHtml: `
        <p class="muted">${state.meta.organizing ? "Auto-organize will file clear suggestions from this pass." : "Suggestions from this pass will go to Review."}</p>
        <div class="field-row"><label class="field-label">Source contains</label><input class="input" id="hi-src"></div>
        <div class="field-row"><label class="field-label">Project</label><select class="select" id="hi-proj"><option value="all">All projects</option>${projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}</select></div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
          <div class="field-row"><label class="field-label">From (YYYY-MM-DD)</label><input class="input" id="hi-since"></div>
          <div class="field-row"><label class="field-label">Through (YYYY-MM-DD)</label><input class="input" id="hi-until"></div>
        </div>
        <div id="hi-summary" class="muted" style="font-size:12.5px;min-height:36px">Leave filters empty to preview the eligible library.</div>
      `,
      footHtml: `<button type="button" class="btn" id="hi-prev">Preview</button><button type="button" class="btn btn-primary" id="hi-start" disabled>Start pass</button>`,
      onMount: (c) => {
        const start = $("#hi-start", c);
        const summary = $("#hi-summary", c);
        const invalidate = () => {
          version++;
          previewId = null;
          start.disabled = true;
          summary.textContent = "Preview the updated filters before starting.";
        };
        ["#hi-src", "#hi-proj", "#hi-since", "#hi-until"].forEach((id) => { $(id, c).oninput = invalidate; $(id, c).onchange = invalidate; });
        $("#hi-prev", c).onclick = async (event) => {
          const button = event.currentTarget;
          button.disabled = true;
          invalidate();
          const snapshot = version;
          summary.textContent = "Counting eligible saved revisions…";
          try {
            const r = await api("/api/status/history/preview", { method: "POST", body: { source: $("#hi-src", c).value, project_id: $("#hi-proj", c).value, since: $("#hi-since", c).value, until: $("#hi-until", c).value } });
            if (snapshot !== version || !summary.isConnected) return;
            summary.textContent = `${r.counts.matched} matched · ${r.counts.eligible} eligible · ${r.counts.excluded} excluded · ${r.counts.existing} already processed or queued. Estimated ${r.tokens.toLocaleString()} input tokens based on ${r.sample_size} revisions. Prompts and responses add tokens.`;
            previewId = r.selected_count > 0 ? r.preview_id : null;
            start.disabled = !previewId;
          } catch (e) { if (snapshot === version) summary.textContent = e.message; }
          finally { button.disabled = false; }
        };
        $("#hi-start", c).onclick = async () => {
          if (!previewId) return;
          start.disabled = true;
          try {
            await api("/api/status/history/start", { method: "POST", body: { preview_id: previewId } });
            closeModal();
            toast("Historical pass started.");
            renderStatus();
          } catch (e) { invalidate(); summary.textContent = e.message; }
        };
      },
    });
  }

  async function doImport() {
    const button = $("#import-btn");
    if (button.disabled) return;
    const label = button.querySelector("span:last-child");
    try {
      button.disabled = true;
      label.textContent = "Importing chats…";
      const r = await api("/api/import", { method: "POST" });
      if (r.cancelled) return;
      const res = r.result;
      // Opening Conversations automatically would send every transcript back
      // to the browser immediately after streaming a large import.
      const any = res.added || res.duplicates;
      const browse = any && !state.meta.index_chats_only;
      if (any) await navigate("search");
      openModal({
        title: !any ? "No messages imported" : res.failures || res.skipped ? "Partial import" : "Import report",
        bodyHtml: `<p>${res.format ? esc(res.format) + " · " : ""}${res.added} messages added · ${res.duplicates} already saved</p>
          <p>${res.conversations} identified threads · ${res.skipped} skipped · ${res.failures} failed</p>
          ${res.format === "gemini" && res.skipped ? "<p>Gemini activity also includes events such as feedback and Canvas updates. Engram skips entries without a recognized prompt or reply.</p>" : ""}
          ${any ? `<p class="muted">${esc(res.earliest || "Unknown date")} to ${esc(res.latest || "Unknown date")} · ${res.uncertain} uncertain dates</p>` : ""}
          ${res.error ? `<p>${esc(res.error)}</p>` : res.failures ? '<p>Check the export format and size limits in the README. You can retry the same export without duplicating saved messages.</p>' : ""}
          ${browse ? '<p>Open Conversations to browse saved text. Large histories may take time to load.</p>' : any ? '<p>Eligible messages will be indexed for Search and Ask. No review required.</p>' : ""}`,
        footHtml: `${browse ? '<button type="button" class="btn" id="import-browse">View conversations</button>' : ""}
          <button type="button" class="btn btn-primary" id="import-done">Done</button>`,
        onMount: (c) => {
          $("#import-done", c).onclick = closeModal;
          if (browse) $("#import-browse", c).onclick = () => { closeModal(); navigate("conversations"); };
        },
      });
      refreshChrome();
    } catch (e) {
      toast(e.message, true);
    } finally {
      button.disabled = false;
      label.textContent = "Import chats";
    }
  }

  /* ---- Bootstrap ---- */
  let polling = false;
  async function pollDesktop() {
    // Showing the dedicated window is asynchronous and Windows may leave
    // keyboard focus in another app. The tray request still belongs here.
    if (polling || exiting || !state.meta.tray_available || modalOpen()) return;
    polling = true;
    try {
      const { search_requested } = await api("/api/desktop/poll", { method: "POST" });
      if (search_requested && !modalOpen()) await navigate("search");
    } catch (error) {
      if (!exiting) $("#sidebar-status-text").textContent = error.message;
    } finally { polling = false; }
  }

  function keyboardNavigation(e) {
    if (e.isComposing || e.defaultPrevented || exiting) return;
    if (modalOpen()) {
      if (e.key === "Escape") { e.preventDefault(); closeModal(); }
      return;
    }
    const target = e.target;
    if (e.key === "Escape") {
      if (target.id === "conv-search" && target.value) {
        target.value = "";
        target.dispatchEvent(new Event("input"));
      } else if (state.meta.tray_available) $("#tray-btn").click();
      return;
    }
    if (e.key === "F1") { e.preventDefault(); openShortcutsModal(); return; }
    if (e.ctrlKey && !e.altKey) {
      const k = e.key.toLowerCase();
      if (k === "tab") {
        e.preventDefault();
        navigate(VIEWS[(VIEWS.indexOf(state.view) + (e.shiftKey ? -1 : 1) + VIEWS.length) % VIEWS.length]);
      } else if (e.shiftKey && k === "d") { e.preventDefault(); $("#theme-btn").click(); }
      else if (!e.shiftKey) {
        if (k === "l") { e.preventDefault(); navigate("search"); }
        else if (k === "k") { e.preventDefault(); navigate("ask"); }
        else if (k === "i") { e.preventDefault(); doImport(); }
        else if (k === "f" && ["search", "conversations"].includes(state.view)) {
          e.preventDefault();
          const input = $("#conv-search") || $("#search-input");
          input?.focus();
          input?.select();
        } else if (/^[1-8]$/.test(k)) { e.preventDefault(); navigate(VIEWS[Number(k) - 1]); }
      }
      return;
    }
    if (["search-input", "conv-search"].includes(target.id) && ["Enter", "ArrowDown"].includes(e.key)) {
      e.preventDefault();
      $("#search-list .selected, #conv-list .selected")?.focus();
      return;
    }
    if (!target.matches(".list-row")) return;
    if (["ArrowUp", "ArrowDown"].includes(e.key)) {
      e.preventDefault();
      const next = e.key === "ArrowUp" ? target.previousElementSibling : target.nextElementSibling;
      if (next?.matches(".list-row")) { next.focus(); next.click(); }
      else if (!next && e.key === "ArrowUp") $("#search-input, #conv-search")?.focus();
    } else if (e.key === "Enter" && target.matches(".selected")) {
      if (target.hasAttribute("data-sidx")) { e.preventDefault(); $("#search-prose")?.focus(); }
      else if (target.hasAttribute("data-ckey")) { e.preventDefault(); $("#conv-jump")?.focus(); }
      else if (target.hasAttribute("data-itid")) { e.preventDefault(); $("#it-edit")?.click(); }
      else if (target.hasAttribute("data-pid")) { e.preventDefault(); $("#dash-open-project")?.click(); }
    }
  }

  async function boot() {
    window.hydrateIcons();
    $("#modal-backdrop").onclick = closeModal;
    document.querySelectorAll(".nav-item").forEach((b) => { b.onclick = () => navigate(b.dataset.view); });
    $("#quick-search-btn").onclick = () => navigate("search");
    $("#sidebar-status").onclick = () => navigate("status");
    $("#tray-btn").onclick = () => api("/api/hide", { method: "POST" });
    $("#exit-btn").onclick = async () => {
      if (!await confirmModal("Exit Engram?", "This stops capture and background analysis until you reopen Engram.", "Exit")) return;
      exiting = true;
      try {
        await api("/api/shutdown", { method: "POST" });
        document.body.innerHTML = '<main class="empty"><p>Engram has exited. You can close this window.</p></main>';
        window.close();
      } catch (e) { exiting = false; toast(e.message, true); }
    };
    $("#import-btn").onclick = doImport;
    $("#shortcuts-btn").onclick = openShortcutsModal;
    $("#theme-btn").onclick = async () => {
      try { const r = await api("/api/theme", { method: "POST" }); applyTheme(r.dark); } catch (e) { toast(e.message, true); }
    };

    document.addEventListener("keydown", keyboardNavigation);
    // Keep the range available until these buttons have read it.
    document.addEventListener("mousedown", (e) => {
      if (e.target.closest('#s-exclude,#s-remember,[data-rem-rev],.passage-controls button[id$="-forget"]')) e.preventDefault();
    });
    window.addEventListener("unhandledrejection", (event) => {
      if (!exiting) toast(event.reason?.message || "Action failed. Please try again.", true);
    });

    try {
      const meta = await api("/api/state");
      applyTheme(meta.dark);
      updateSidebarChrome(meta);
      const hashView = (location.hash || "").replace("#", "");
      await navigate(VIEWS.includes(hashView) ? hashView : meta.initial_tab);
      window.addEventListener("focus", pollDesktop);
      document.addEventListener("visibilitychange", () => { if (!document.hidden) pollDesktop(); });
      setInterval(pollDesktop, 1000);
      setInterval(() => refreshChrome(true), 3000);
    } catch (err) {
      $("#stage").innerHTML = `<div class="empty"><p class="empty-title">Could not connect to Engram</p><p class="empty-desc">${esc(err.message)}</p></div>`;
    }
  }

  boot();
})();
