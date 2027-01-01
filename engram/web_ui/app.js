/* Engram — Lean 4-tab local RAG desktop UI */
(() => {
  "use strict";

  const TOKEN = document.querySelector('meta[name="engram-token"]')?.content || "";
  const VIEWS = ["ask", "search", "conversations", "status"];

  const state = {
    view: "ask",
    dark: false,
    meta: {},
    search: { q: "", source: "", since: "", until: "", mode: "Words", results: [], selectedIdx: 0, timer: null, request: 0 },
    ask: { history: [], turns: [], sources: [], selectedSource: 0, busy: false, status: "", since: "", until: "", draft: "", pending: "", request: null },
    conv: { q: "", provider: "All providers", providers: ["All providers"], list: [], selectedKey: null, turnIdx: 0, timer: null, request: 0 },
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
        "/api/conversations/remember", "/api/status/restore"].includes(path)) {
      invalidateEvidence();
    }
    return data;
  }

  function invalidateEvidence() {
    resetAsk("Evidence changed. Start a new conversation.");
    state.ask.draft = "";
    window.getSelection()?.removeAllRanges();
    state.search.request++;
    state.search.results = [];
    state.conv.request++;
    state.conv.list = [];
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
        if (modalOpen()) closeModal();
        invalidateEvidence();
        if (state.view === "ask") $("#stage").replaceChildren();
      } else if (previous.ai_epoch !== meta.ai_epoch && (state.ask.turns.length || state.ask.busy)) {
        resetAsk("Evidence changed. Start a new conversation.");
        if (state.view === "ask") viewRefresh = true;
      }
      if (previous.revision !== meta.revision) viewRefresh = true;
      const query = state.search.q.trim();
      if (state.view === "search" && previous.index_revision !== meta.index_revision &&
          query.length >= 2 && !query.startsWith('"')) viewRefresh = true;
      updateSidebarChrome(meta);
      if (modalOpen()) return;
      if (live && state.view === "status") await renderStatus(true);
      if (viewRefresh && !modalOpen() && (privacyChanged || !window.getSelection()?.toString())) {
        viewRefresh = false;
        if (state.view === "search") runSearch();
        if (state.view === "ask" && !state.ask.busy) await renderAsk({ focus: false, preserveScroll: true });
        if (state.view === "conversations" && privacyChanged) await loadConversations();
      }
    } catch (error) {
      if (!exiting) $("#sidebar-status-text").textContent = error.message;
    } finally { updating = false; }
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
    if (!VIEWS.includes(view)) view = "ask";
    if (view !== state.view) {
      clearTimeout(state.search.timer);
      clearTimeout(state.conv.timer);
      state.search.request++;
      state.conv.request++;
      $("#stage").replaceChildren();
    }
    state.view = view;
    setActiveNav(view);
    if (view === "ask") await renderAsk(opts);
    else if (view === "search") await renderSearch(opts);
    else if (view === "conversations") await renderConversations(opts);
    else if (view === "status") await renderStatus(false, true);
    if (state.view === view && !modalOpen() && opts.focus !== false) {
      if (view === "status") $("#st-add-folder")?.focus();
    }
    refreshChrome();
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
      q: s.q, source: s.source, since: s.since, until: s.until, semantic: semantic ? "1" : "0",
    });
    try {
      const data = await api(`/api/search?${qs}`);
      if (!current()) return;
      s.results = data.results;
      s.mode = data.mode;
      if (s.selectedIdx >= s.results.length) s.selectedIdx = 0;
      paintSearchResults();
      if (!semantic && s.q.trim().length >= 2 && !s.q.trim().startsWith('"') && state.meta.local_ai && state.meta.ai_available) {
        const qSnap = s.q;
        const sem = await api(`/api/search?${new URLSearchParams({ q: qSnap, source: s.source, since: s.since, until: s.until, semantic: "1" })}`);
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
          <span class="row-meta" ${r.uncertain ? 'title="Estimated date"' : ""}>${esc(r.written + (r.uncertain ? " ?" : ""))}</span>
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
      btn.onclick = () => { s.selectedIdx = Number(btn.dataset.sidx); paintSearchResults(); };
    });

    if (focused) $(".selected", list)?.focus();
    const row = s.results[s.selectedIdx] || null;
    const meta = $("#search-meta");
    const foot = $("#search-foot");
    if (!row) {
      meta.innerHTML = `<span class="muted">Select a result to inspect its passage.</span>`;
      preview.innerHTML = `<div class="empty"><p class="empty-desc">Search your notes and imported AI conversations.</p></div>`;
      foot.innerHTML = "";
      return;
    }
    const flags = (row.deleted ? " · Deleted" : "") + (row.warning ? " · Possible secret" : "");
    meta.innerHTML = `
      <div style="min-width:0">
        <div class="row-title">${esc(row.thread_label)}</div>
        ${!row.threaded && row.path && row.path !== row.origin ? `<div class="row-meta">Current path · ${esc(row.path)}</div>` : ""}
        <div class="row-meta">${esc(`${row.speaker} · Captured ${row.captured}${flags}`)}</div>
      </div>
    `;
    const offset = row.offset < 0 ? -1 : Array.from(row.body).slice(0, row.offset).join("").length;
    preview.innerHTML = `<div class="prose" id="search-prose" tabindex="0">${highlightMatch(row.body, offset, row.passage)}</div>`;
    preview.scrollTop = 0;
    $("mark", preview)?.scrollIntoView({ block: "nearest" });
    foot.innerHTML = `
      <div class="action-wrap">
        <button type="button" class="btn btn-sm" id="s-exclude">Exclude selection</button>
        <button type="button" class="btn btn-sm" id="s-remember" ${row.can_remember ? "" : "disabled"}>Remember again</button>
      </div>
      <div class="action-wrap">
        <button type="button" class="btn btn-sm btn-danger" id="s-purge">Purge</button>
        <button type="button" class="btn btn-sm" id="s-thread" ${row.threaded ? "" : "disabled"}>Conversation</button>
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
    $("#s-thread").onclick = () => openThreadModal(row.id);
    $("#s-purge").onclick = async () => {
      if (await confirmModal("Permanently remove source", `Remove all stored versions for ${row.path}? Future scans ignore this path. Originals, backups and exports may retain the text. This cannot be undone.`, "Purge source", true)) {
        try { const r = await api("/api/search/purge", { method: "POST", body: { source_id: row.source_id } }); toast(r.notice); runSearch(); refreshChrome(); } catch (e) { toast(e.message, true); }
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
          <input type="text" class="input input-lg" id="search-input" placeholder='Search notes and conversations — use "quotes" for exact phrases' value="${esc(s.q)}">
          <span class="search-mode" id="search-mode">${esc(s.mode)}</span>
        </div>
        <div class="filter-bar">
          <input type="text" class="input" id="f-source" placeholder="Source contains…" value="${esc(s.source)}">
          <input type="text" class="input" id="f-since" placeholder="From YYYY-MM-DD" value="${esc(s.since)}" style="width:140px">
          <input type="text" class="input" id="f-until" placeholder="To YYYY-MM-DD" value="${esc(s.until)}" style="width:140px">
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
      s.selectedIdx = 0;
      clearTimeout(s.timer);
      s.timer = setTimeout(() => runSearch(false), 140);
    };
    input.oninput = () => { s.q = input.value; sched(); };
    $("#f-source").oninput = (e) => { s.source = e.target.value; sched(); };
    $("#f-since").oninput = (e) => { s.since = e.target.value; sched(); };
    $("#f-until").oninput = (e) => { s.until = e.target.value; sched(); };

    if (opts.focus !== false) { input.focus(); input.select(); }
    await runSearch(false);
  }

  /* ---- View 2: Ask Engram ---- */
  async function renderAsk(opts = {}) {
    const a = state.ask;
    const stage = $("#stage");
    const focused = document.activeElement;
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
                <p>Answers stay grounded in exact citations from your local notes and conversations.</p>
                <div class="starter-grid">
                  <button type="button" class="btn btn-sm" data-starter="What did we discuss in the last month?">What changed in the last month?</button>
                  <button type="button" class="btn btn-sm" data-starter="What technical decisions came up in my chats?">Technical decisions in my chats</button>
                  <button type="button" class="btn btn-sm" data-starter="Son bir ayda neler değişti?">Son bir ayda neler değişti?</button>
                </div>
              </div>
            `}
          </div>

          <div class="composer-wrap">
            <div class="composer">
              <textarea id="ask-input" rows="1" placeholder="Ask a question about your notes or conversations…">${esc(a.draft)}</textarea>
              <div class="composer-bar">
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
    for (const key of ["since", "until"]) {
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
    else if (opts.preserveScroll && ["ask-input", "ask-since", "ask-until"].includes(focused?.id)) {
      const next = document.getElementById(focused.id);
      next.focus({ preventScroll: true });
      next.setSelectionRange(focused.selectionStart, focused.selectionEnd);
    }
  }

  function openSource(source) {
    if (source.revision_id) openEvidenceModal(source.revision_id, source.quote || source.text);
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
        body: { question, since, until, history: a.history },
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


  /* ---- View 4: Status ---- */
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
            <button type="button" class="btn btn-primary" id="st-rescan" ${data.paused || data.capture_state === "Scanning…" || (!data.roots.length) ? "disabled" : ""}>Rescan now</button>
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
              <div class="kv-row"><span class="kv-key">Phone inbox</span><span class="kv-val">${esc(data.inbox_captured)}</span></div>
              <div class="kv-row"><span class="kv-key">Last backup</span><span class="kv-val">${esc(data.last_backup)}</span></div>
              <div class="kv-row"><span class="kv-key">Sensitive warnings</span><span class="kv-val">${data.warnings}</span></div>
            </div>
            <label class="check-row"><input type="checkbox" id="st-startup" ${data.startup ? "checked" : ""}><span>Launch at Windows sign-in</span></label>
            <div>
              <h3 class="section-label" style="margin-bottom:6px">Last scan problems</h3>
              <div class="mono muted" style="font-size:11.5px;padding:10px 12px;border-radius:8px;background:var(--sidebar);border:1px solid var(--line);white-space:pre-wrap;min-height:48px">${esc(data.problems.join("\n") || "No problems reported.")}</div>
            </div>

        <div class="status-grid">
          <section class="card card-pad" style="gap:12px">
            <h2 class="section-label">Local AI &amp; embeddings</h2>
            <div class="kv-list">
              <div class="kv-row"><span class="kv-key">Embeddings</span><span class="kv-val">${esc(data.ai_status)}</span></div>
              ${Number.isFinite(data.index_progress) ? `<progress value="${data.index_progress}" max="100" aria-label="Indexing progress"></progress>` : ""}
              <div class="kv-row"><span class="kv-key">Background</span><span class="kv-val">${esc(data.generation_status)}</span></div>
              ${data.context_progress ? `<div class="kv-row"><span class="kv-key">Conversation context</span><span class="kv-val">${data.context_progress.complete}/${data.context_progress.total} processed · ${data.context_progress.failed} failed${data.context_progress.scanning ? " · Discovering turns" : ""}</span></div>` : ""}
              ${data.privacy_pause ? `<div class="kv-row"><span class="kv-key">Privacy notice</span><span class="kv-val" style="color:var(--warn)">${esc(data.privacy_pause)}</span></div>` : ""}
            </div>
            <label class="check-row"><input type="checkbox" id="st-filter-one-offs" ${data.filter_one_offs ? "checked" : ""}><span>Hide one-off trivial chats as History only (${data.history_messages} hidden)</span></label>
            <div class="action-wrap">
              <button type="button" class="btn btn-sm" id="st-ai-toggle">${data.privacy_pause ? "Review privacy & resume" : data.background_ai_paused ? "Resume background AI" : "Pause background AI"}</button>
              <button type="button" class="btn btn-sm" id="st-reindex">Retry indexing</button>
              <button type="button" class="btn btn-sm" id="st-retry-ai" ${data.ai_failed ? "" : "disabled"}>Context failures</button>
            </div>
          </section>

          <section class="card card-pad" style="gap:12px">
            <h2 class="section-label">Generation model</h2>
            <div style="font-size:13px;color:var(--ink-2)">${esc(data.model_status)}</div>
            ${data.model_warning ? `<span class="pill pill-warn">${esc(data.model_warning)}</span>` : ""}
            <div class="action-wrap" style="margin-top:auto">
              <button type="button" class="btn btn-sm" id="st-model">Model settings…</button>
            </div>
          </section>
        </div>

        <section class="card card-pad" style="gap:12px;margin-bottom:8px">
          <h2 class="section-label">Library backups</h2>
          <div class="action-wrap">
            <button type="button" class="btn btn-sm" id="st-backup">Back up…</button>
            <button type="button" class="btn btn-sm" id="st-restore" ${data.capture_state === "Scanning…" || state.meta.importing ? "disabled" : ""}>Restore…</button>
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
    $("#st-filter-one-offs").onchange = async (e) => {
      try { await api("/api/status/filter_one_offs", { method: "POST" }); renderStatus(); refreshChrome(); }
      catch (err) { toast(err.message, true); e.target.checked = !e.target.checked; }
    };
    $("#st-ai-toggle").onclick = async () => {
      if (data.privacy_pause && !(await confirmModal("Review privacy settings", `${data.privacy_pause}\n\nReview exclusions before resuming AI.`, "Resume AI"))) return;
      await api("/api/status/ai/toggle", { method: "POST" });
      renderStatus(); refreshChrome();
    };
    $("#st-retry-ai").onclick = openFailuresModal;
    $("#st-reindex").onclick = async () => { await api("/api/status/reindex", { method: "POST" }); toast("Embeddings queued."); refreshChrome(); };
    $("#st-model").onclick = openModelModal;
    $("#st-backup").onclick = async () => {
      try { const r = await api("/api/status/backup", { method: "POST" }); if (!r.cancelled) toast(`Backup saved.`); renderStatus(); } catch (e) { toast(e.message, true); }
    };
    $("#st-restore").onclick = async () => {
      const result = await confirmPath("/api/status/restore", "Restore backup",
        "Replace your current library with this backup? Engram saves a pre-restore copy and pauses capture until you approve folders again.", "Restore", true);
      if (result) { toast(result.notice); $("#stage").replaceChildren(); renderStatus(); refreshChrome(); }
    };
  }

  /* ---- Modals ---- */
  function openShortcutsModal() {
    const keys = [
      ...(state.meta.tray_available ? [["Ctrl + Alt + Space", "Show Search from Windows"], ["Esc", "Hide in the system tray when no dialog is open"]] : []),
      ["Ctrl + K", "Ask Engram"],
      ["Ctrl + L", "Search your library"],
      ["Ctrl + I", "Import AI conversations"],
      ["Ctrl + 1 … 4", "Jump to Ask, Search, Conversations, or Status"],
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
        } else if (/^[1-4]$/.test(k)) { e.preventDefault(); navigate(VIEWS[Number(k) - 1]); }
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
      if (e.target.closest('#s-exclude,#s-remember,[data-rem-rev]')) e.preventDefault();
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
