(() => {
  "use strict";

  const state = {
    routers: [],
    globalRouters: [],
    selectedGlobalIds: [],
    logs: [],
    meta: {
      base_url: window.location.origin,
      email: "",
      display_name: "Your account",
      photo_url: "",
      router_limit: 5,
      global_router_limit: 10,
      storage_hint: "",
    },
    revealedKeys: new Set(),
    // Modal draft state for Create / Edit router
    draftModels: [],
    draftDefaultModel: null,
    fetchedModels: [],
    // Active router for connect / test modals
    activeRouter: null,
    activeSnippetTab: "claude-bash",
    toastTimer: null,
  };

  // --- DOM Helpers ---
  const $ = (id) => document.getElementById(id);

  function icon(name, className = "") {
    return `<svg class="icon ${className}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><use href="/static/icons.svg#${name}"></use></svg>`;
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(msg) {
    const toast = $("toast");
    toast.textContent = msg;
    toast.classList.remove("hidden");
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => toast.classList.add("hidden"), 2600);
  }

  async function api(url, options = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
    const res = await fetch(url, Object.assign({}, options, { headers }));
    if (res.status === 401 && !url.startsWith("/api/auth/login")) {
      window.location.href = "/login";
      throw new Error("Session expired.");
    }
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { detail: text || "Unexpected server response" };
    }
    if (!res.ok) {
      throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
  }

  function openModal(id) {
    $(id).classList.remove("hidden");
  }

  function closeModal(id) {
    $(id).classList.add("hidden");
  }

  async function copyText(text, label = "Copied to clipboard") {
    try {
      await navigator.clipboard.writeText(text);
      showToast(label);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      showToast(label);
    }
  }

  function formatTimeAgo(ts) {
    if (!ts) return "Never";
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    if (diff < 60) return `${diff}s ago`;
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return new Date(ts * 1000).toLocaleDateString();
  }

  function formatClock(ts) {
    if (!ts) return "-";
    return new Date(ts * 1000).toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function formatTokens(n) {
    const num = Number(n || 0);
    if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(2)}M`;
    if (num >= 10_000) return `${(num / 1_000).toFixed(1)}k`;
    return num.toLocaleString();
  }

  // --- Data loading ---
  async function loadAll() {
    try {
      const [me, routersRes, globalsRes, logsRes] = await Promise.all([
        api("/api/auth/me"),
        api("/api/routers"),
        api("/api/global-routers"),
        api("/api/logs"),
      ]);
      state.meta.email = me.email || "";
      state.meta.display_name = me.display_name || me.email || "Your account";
      state.meta.photo_url = me.photo_url || "";
      state.meta.router_limit = me.router_limit || 5;
      state.meta.global_router_limit = me.global_router_limit || globalsRes.limit || 10;
      state.meta.base_url = (me.public_base_url || window.location.origin).replace(/\/$/, "");
      state.meta.storage_hint = (routersRes.stats && routersRes.stats.storage_hint) || "";

      state.routers = routersRes.routers || [];
      state.globalRouters = globalsRes.global_routers || [];
      state.selectedGlobalIds = state.selectedGlobalIds.filter((id) => state.routers.some((r) => r.id === id));
      state.logs = logsRes.logs || [];

      renderMeta(routersRes.stats || {});
      renderRouters();
      renderGlobalBuilder();
      renderGlobalRouters();
      renderLogFilter();
      renderLogs();
    } catch (err) {
      showToast(err.message || "Failed to load dashboard");
    }
  }

  async function refreshLogs() {
    const routerId = $("log-router-filter").value;
    const qs = routerId ? `?router_id=${encodeURIComponent(routerId)}` : "";
    try {
      const res = await api(`/api/logs${qs}`);
      state.logs = res.logs || [];
      renderLogs();
    } catch (err) {
      showToast(err.message);
    }
  }

  // --- Renderers ---
  function updateRouterQuota() {
    const used = state.routers.length;
    const limit = state.meta.router_limit;
    const remaining = Math.max(0, limit - used);
    $("router-quota-label").textContent = `${used} of ${limit} router slots used`;
    $("router-slots-left").textContent = `${remaining} available`;
    $("router-quota-meter").style.width = `${Math.min(100, (used / limit) * 100)}%`;
    $("router-quota-meter").classList.toggle("is-full", used >= limit);
    $("btn-new-router").disabled = used >= limit;
    $("btn-new-router").title = used >= limit ? `Router limit reached (${limit} per account)` : "Create a new router";
    $("btn-empty-create").disabled = used >= limit;
  }

  function renderMeta(stats) {
    $("stat-active").textContent = stats.active_routers ?? 0;
    $("stat-total").textContent = `${stats.total_routers ?? 0} total`;
    $("stat-models").textContent = stats.total_models ?? 0;
    $("stat-tokens").textContent = formatTokens(stats.total_tokens ?? 0);
    $("stat-requests-inline").textContent = `${stats.total_requests ?? 0} reqs · ${stats.total_errors ?? 0} err`;
    $("stat-tokens-breakdown").textContent = `${formatTokens(stats.total_prompt_tokens ?? 0)} in · ${formatTokens(stats.total_completion_tokens ?? 0)} out`;
    $("stat-storage").textContent = stats.storage_backend || "sqlite";
    $("gateway-origin-label").textContent = `Gateway · ${state.meta.base_url}`;
    $("admin-username-display").textContent = state.meta.display_name;
    $("current-user-email").textContent = state.meta.email;
    const userPhoto = $("user-photo");
    if (userPhoto && state.meta.photo_url) userPhoto.src = state.meta.photo_url;
    $("router-count-label").textContent = `${state.routers.length} router${state.routers.length === 1 ? "" : "s"}`;
    updateRouterQuota();

    const gUsed = state.globalRouters.length;
    const gLimit = state.meta.global_router_limit || 10;
    $("global-count-label").textContent = `${gUsed} global route${gUsed === 1 ? "" : "s"}`;
    $("global-quota-label").textContent = `${gUsed} of ${gLimit} global routes used`;
    $("global-slots-left").textContent = `${Math.max(0, gLimit - gUsed)} available`;
    $("global-quota-meter").style.width = `${Math.min(100, (gUsed / gLimit) * 100)}%`;
    $("global-quota-meter").classList.toggle("is-full", gUsed >= gLimit);
    $("btn-create-global").disabled = gUsed >= gLimit;
  }

  function renderRouters() {
    const container = $("routers-container");
    const emptyState = $("empty-state");
    const q = $("router-search").value.trim().toLowerCase();

    const filtered = state.routers.filter((r) => {
      if (!q) return true;
      return (
        r.name.toLowerCase().includes(q) ||
        r.base_url.toLowerCase().includes(q) ||
        r.provider.toLowerCase().includes(q) ||
        r.models.some((m) => m.toLowerCase().includes(q))
      );
    });

    if (state.routers.length === 0) {
      container.innerHTML = "";
      emptyState.classList.remove("hidden");
      return;
    }

    emptyState.classList.add("hidden");

    if (filtered.length === 0) {
      container.innerHTML = `<div class="empty-state" style="grid-column:1/-1;"><p class="muted">No routers match "${escapeHtml(q)}".</p></div>`;
      return;
    }

    const baseUrl = state.meta.base_url;

    container.innerHTML = filtered
      .map((r) => {
        const revealed = state.revealedKeys.has(r.id);
        const keyDisplay = revealed ? r.router_api_key : r.router_api_key_masked;
        const statusPill = r.is_active
          ? `<span class="pill pill-green">Active</span>`
          : `<span class="pill pill-amber">Paused</span>`;
        const maxChips = 6;
        const visibleModels = r.models.slice(0, maxChips);
        const extraCount = r.models.length - visibleModels.length;

        const modelChips = visibleModels
          .map(
            (m) =>
              `<span class="model-chip ${m === r.default_model ? "is-default" : ""}" title="${m === r.default_model ? "Default model" : escapeHtml(m)}">${m === r.default_model ? icon("star") : ""}${escapeHtml(m)}</span>`
          )
          .join("");

        return `
        <article class="router-card ${r.is_active ? "" : "is-paused"}" data-router-id="${escapeHtml(r.id)}">
          <div class="router-card-head">
            <div>
              <div class="router-card-title">
                <h3>${escapeHtml(r.name)}</h3>
                ${statusPill}
                <span class="pill pill-subtle">${escapeHtml(r.provider)}</span>
              </div>
              <div class="router-upstream">${escapeHtml(r.base_url)}</div>
            </div>
            <span class="pill pill-accent">${r.models.length} model${r.models.length === 1 ? "" : "s"}</span>
          </div>

          <div class="cred-strip">
            <div class="cred-line">
              <span class="cred-line-label">Base URL</span>
              <code>${escapeHtml(baseUrl)}</code>
              <button class="icon-btn btn-xs" type="button" title="Copy base URL" aria-label="Copy base URL" data-action="copy-url" data-value="${escapeHtml(baseUrl)}">${icon("copy")}</button>
            </div>
            <div class="cred-line">
              <span class="cred-line-label">API Key</span>
              <code>${escapeHtml(keyDisplay)}</code>
              <button class="icon-btn btn-xs" type="button" title="${revealed ? "Hide" : "Show"} API key" aria-label="${revealed ? "Hide" : "Show"} API key" data-action="toggle-key" data-id="${escapeHtml(r.id)}">${icon(revealed ? "eye-off" : "eye")}</button>
              <button class="icon-btn btn-xs" type="button" title="Copy API key" aria-label="Copy API key" data-action="copy-key" data-value="${escapeHtml(r.router_api_key)}">${icon("copy")}</button>
            </div>
          </div>

          <div class="models-preview">
            ${modelChips}
            ${extraCount > 0 ? `<span class="model-chip">+${extraCount} more</span>` : ""}
          </div>

          <div class="router-stats-row">
            <span>${icon("activity")}<strong>${r.request_count}</strong> reqs</span>
            <span>${icon("zap")}<strong>${formatTokens(r.total_tokens)}</strong> tokens</span>
            ${r.max_output_tokens ? `<span>${icon("shield-check")}max <strong>${Number(r.max_output_tokens).toLocaleString()}</strong></span>` : ""}
            <span>${escapeHtml(formatTimeAgo(r.last_used_at))}</span>
          </div>

          <div class="router-actions">
            <button class="btn btn-dark btn-sm" type="button" data-action="connect" data-id="${escapeHtml(r.id)}">${icon("plug-zap")} Connect</button>
            <button class="btn btn-dark btn-sm" type="button" data-action="test" data-id="${escapeHtml(r.id)}">${icon("flask-conical")} Test</button>
            <span class="router-actions-spacer"></span>
            <button class="icon-btn btn-sm" type="button" title="Edit router" aria-label="Edit router" data-action="edit" data-id="${escapeHtml(r.id)}">${icon("pencil")}</button>
            <button class="icon-btn btn-sm" type="button" title="${r.is_active ? "Pause" : "Resume"} router" aria-label="${r.is_active ? "Pause" : "Resume"} router" data-action="toggle-active" data-id="${escapeHtml(r.id)}">${icon(r.is_active ? "pause" : "play")}</button>
            <button class="icon-btn btn-sm" type="button" title="Rotate API key" aria-label="Rotate API key" data-action="rotate" data-id="${escapeHtml(r.id)}">${icon("refresh-cw")}</button>
            <button class="icon-btn btn-sm icon-btn-danger" type="button" title="Delete router" aria-label="Delete router" data-action="delete" data-id="${escapeHtml(r.id)}">${icon("trash-2")}</button>
          </div>
        </article>`;
      })
      .join("");
  }

  // --- Global Route (Merge) Builder ---
  function suggestGlobalName() {
    if (!state.selectedGlobalIds.length) return "";
    if (state.selectedGlobalIds.length === state.routers.length && state.routers.length > 1) {
      return "GLOBAL_ALL";
    }
    return state.selectedGlobalIds
      .map((id) => state.routers.find((r) => r.id === id))
      .filter(Boolean)
      .map((r) => r.name.trim().replace(/\s+/g, "_"))
      .join("_")
      .slice(0, 80);
  }

  function drawGlobalConnectors() {
    const canvas = $("global-canvas");
    const svg = $("global-svg-layer");
    const hub = $("global-hub-card");
    if (!canvas || !svg || !hub) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;
    svg.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`);
    svg.setAttribute("width", String(rect.width));
    svg.setAttribute("height", String(rect.height));

    const hubRect = hub.getBoundingClientRect();
    const endX = hubRect.left - rect.left;
    const endY = hubRect.top - rect.top + hubRect.height / 2;

    const paths = [];
    canvas.querySelectorAll(".merge-node-box").forEach((box) => {
      const bRect = box.getBoundingClientRect();
      const startX = bRect.right - rect.left;
      const startY = bRect.top - rect.top + bRect.height / 2;
      if (Math.abs(endX - startX) < 12) return; // stacked mobile layout
      const cpOffset = Math.max(42, (endX - startX) * 0.5);
      const selected = box.classList.contains("is-selected");
      const d = `M ${startX} ${startY} C ${startX + cpOffset} ${startY}, ${endX - cpOffset} ${endY}, ${endX} ${endY}`;
      paths.push(`<path d="${d}" class="${selected ? "connector-active" : "connector-idle"}" />`);
    });
    svg.innerHTML = paths.join("");
  }

  function renderGlobalBuilder() {
    const col = $("global-nodes-col");
    if (!col) return;
    if (!state.routers.length) {
      col.innerHTML = `<div class="muted small" style="padding:18px;">Create at least one router above to start merging routes.</div>`;
      $("global-preview-name").textContent = "No routers yet";
      $("global-preview-meta").textContent = "0 connected · 0 models";
      $("global-preview-models").innerHTML = "";
      $("global-svg-layer").innerHTML = "";
      return;
    }

    col.innerHTML = state.routers
      .map((r) => {
        const selected = state.selectedGlobalIds.includes(r.id);
        const orderIdx = selected ? state.selectedGlobalIds.indexOf(r.id) + 1 : 0;
        return `
          <button type="button" class="merge-node-box ${selected ? "is-selected" : ""}" data-global-toggle="${escapeHtml(r.id)}">
            <span class="merge-node-check">${selected ? orderIdx : "+"}</span>
            <span class="merge-node-info">
              <strong>${escapeHtml(r.name)}</strong>
              <span class="muted small">${escapeHtml(r.provider)} · ${r.models.length} model${r.models.length === 1 ? "" : "s"} · ${formatTokens(r.total_tokens)} tok</span>
            </span>
            <span class="pill ${r.is_active ? "pill-green" : "pill-amber"}">${r.is_active ? "Active" : "Paused"}</span>
          </button>
        `;
      })
      .join("");

    const selectedRouters = state.selectedGlobalIds
      .map((id) => state.routers.find((r) => r.id === id))
      .filter(Boolean);
    const mergedModels = [];
    selectedRouters.forEach((r) => {
      if (!r.is_active) return;
      r.models.forEach((m) => {
        if (!mergedModels.includes(m)) mergedModels.push(m);
      });
    });

    const suggested = suggestGlobalName();
    $("global-preview-name").textContent = suggested || "Select routers";
    $("global-preview-meta").textContent = `${selectedRouters.length} connected · ${mergedModels.length} model${mergedModels.length === 1 ? "" : "s"}`;
    $("global-preview-models").innerHTML = mergedModels
      .slice(0, 6)
      .map((m) => `<span class="mini-api-tag">${escapeHtml(m)}</span>`)
      .join("") + (mergedModels.length > 6 ? `<span class="mini-api-tag">+${mergedModels.length - 6}</span>` : "");
    $("global-hub-card").classList.toggle("has-selection", selectedRouters.length > 0);
    if (!$("g-name").dataset.custom) {
      $("g-name").value = suggested;
    }
    requestAnimationFrame(drawGlobalConnectors);
  }

  function renderGlobalRouters() {
    const container = $("global-routers-container");
    if (!container) return;
    if (!state.globalRouters.length) {
      container.innerHTML = "";
      return;
    }
    const baseUrl = state.meta.base_url;
    container.innerHTML = state.globalRouters
      .map((g) => {
        const revealed = state.revealedKeys.has(`g:${g.id}`);
        const keyDisplay = revealed ? g.router_api_key : g.router_api_key_masked;
        const memberPills = (g.members || [])
          .map((m) => `<span class="pill pill-subtle">${escapeHtml(m.name)}</span>`)
          .join("");
        return `
          <article class="router-card global-route-card ${g.is_active ? "" : "is-paused"}" data-global-id="${escapeHtml(g.id)}">
            <div class="router-card-head">
              <div>
                <div class="router-card-title">
                  <h3>${escapeHtml(g.name)}</h3>
                  <span class="pill pill-accent">GLOBAL</span>
                  <span class="pill ${g.is_active ? "pill-green" : "pill-amber"}">${g.is_active ? "Active" : "Paused"}</span>
                </div>
                <div class="router-upstream">${(g.members || []).length} merged router${(g.members || []).length === 1 ? "" : "s"}</div>
              </div>
              <span class="pill pill-subtle">${g.models.length} model${g.models.length === 1 ? "" : "s"}</span>
            </div>

            <div class="models-preview">${memberPills || `<span class="muted small">No active routers connected</span>`}</div>

            <div class="cred-strip">
              <div class="cred-line">
                <span class="cred-line-label">Base URL</span>
                <code>${escapeHtml(baseUrl)}</code>
                <button class="icon-btn btn-xs" type="button" title="Copy base URL" data-gaction="copy-url" data-value="${escapeHtml(baseUrl)}">${icon("copy")}</button>
              </div>
              <div class="cred-line">
                <span class="cred-line-label">Global Key</span>
                <code>${escapeHtml(keyDisplay)}</code>
                <button class="icon-btn btn-xs" type="button" title="${revealed ? "Hide" : "Show"} key" data-gaction="toggle-key" data-id="${escapeHtml(g.id)}">${icon(revealed ? "eye-off" : "eye")}</button>
                <button class="icon-btn btn-xs" type="button" title="Copy global key" data-gaction="copy-key" data-value="${escapeHtml(g.router_api_key)}">${icon("copy")}</button>
              </div>
            </div>

            <div class="router-stats-row">
              <span>${icon("activity")}<strong>${g.request_count}</strong> reqs</span>
              <span>${icon("zap")}<strong>${formatTokens(g.total_tokens)}</strong> tokens</span>
              ${g.max_output_tokens ? `<span>${icon("shield-check")}max <strong>${Number(g.max_output_tokens).toLocaleString()}</strong></span>` : ""}
              <span>${escapeHtml(formatTimeAgo(g.last_used_at))}</span>
            </div>

            <div class="router-actions">
              <button class="btn btn-dark btn-sm" type="button" data-gaction="connect" data-id="${escapeHtml(g.id)}">${icon("plug-zap")} Connect</button>
              <button class="btn btn-dark btn-sm" type="button" data-gaction="test" data-id="${escapeHtml(g.id)}">${icon("flask-conical")} Test</button>
              <span class="router-actions-spacer"></span>
              <button class="icon-btn btn-sm" type="button" title="${g.is_active ? "Pause" : "Resume"} global route" data-gaction="toggle-active" data-id="${escapeHtml(g.id)}">${icon(g.is_active ? "pause" : "play")}</button>
              <button class="icon-btn btn-sm" type="button" title="Rotate global key" data-gaction="rotate" data-id="${escapeHtml(g.id)}">${icon("refresh-cw")}</button>
              <button class="icon-btn btn-sm icon-btn-danger" type="button" title="Delete global route" data-gaction="delete" data-id="${escapeHtml(g.id)}">${icon("trash-2")}</button>
            </div>
          </article>
        `;
      })
      .join("");
  }

  function renderLogFilter() {
    const sel = $("log-router-filter");
    const prev = sel.value;
    sel.innerHTML =
      `<option value="">All routers</option>` +
      state.routers.map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.name)}</option>`).join("");
    if (prev && state.routers.some((r) => r.id === prev)) {
      sel.value = prev;
    }
  }

  function renderLogs() {
    const tbody = $("logs-tbody");
    if (!state.logs.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="table-empty">No requests routed yet. Your gateway is ready.</td></tr>`;
      return;
    }
    tbody.innerHTML = state.logs
      .map((l) => {
        const ok = l.status_code < 400;
        const epClass = l.endpoint.includes("messages")
          ? "pill-green"
          : l.endpoint.includes("responses")
            ? "pill-purple"
            : "pill-blue";
        const tokens =
          l.prompt_tokens != null || l.completion_tokens != null
            ? `${l.prompt_tokens ?? 0} → ${l.completion_tokens ?? 0}`
            : "-";
        return `
          <tr title="${escapeHtml(l.error_message || "")}">
            <td class="muted">${escapeHtml(formatClock(l.created_at))}</td>
            <td>${escapeHtml(l.router_name || "-")}</td>
            <td><span class="pill ${epClass}">${escapeHtml(l.endpoint)}</span>${l.stream ? ' <span class="pill pill-subtle">stream</span>' : ""}</td>
            <td><code>${escapeHtml(l.model || "-")}</code></td>
            <td><span class="pill ${ok ? "pill-green" : "pill-red"}">${l.status_code}</span></td>
            <td class="muted">${l.latency_ms} ms</td>
            <td class="muted">${escapeHtml(tokens)}</td>
          </tr>
        `;
      })
      .join("");
  }

  // --- Create / Edit Modal ---
  function resetRouterModal() {
    $("router-edit-id").value = "";
    $("router-modal-title").textContent = "Create Router";
    $("btn-save-router").textContent = "Create";
    $("r-name").value = "";
    $("r-provider").value = "openai";
    $("r-base-url").value = "";
    $("r-api-key").value = "";
    $("r-api-key").required = true;
    $("r-api-key-hint").textContent = "Saved to your account's database for upstream requests.";
    $("r-max-output-tokens").value = "";
    $("manual-model-input").value = "";
    $("fetched-search").value = "";
    $("fetch-status").classList.add("hidden");
    $("router-form-error").classList.add("hidden");
    $("fetched-models-panel").classList.add("hidden");
    state.draftModels = [];
    state.draftDefaultModel = null;
    state.fetchedModels = [];
    renderSelectedModels();
    renderFetchedModels();
  }

  function openCreateModal() {
    if (state.routers.length >= state.meta.router_limit) {
      showToast(`You've used all ${state.meta.router_limit} router slots. Delete one to create another.`);
      return;
    }
    resetRouterModal();
    openModal("router-modal");
  }

  function openEditModal(router) {
    resetRouterModal();
    $("router-edit-id").value = router.id;
    $("router-modal-title").textContent = `Edit Router · ${router.name}`;
    $("btn-save-router").textContent = "Save Changes";
    $("r-name").value = router.name;
    $("r-provider").value = router.provider || "openai";
    $("r-base-url").value = router.base_url;
    $("r-api-key").required = false;
    $("r-api-key-hint").textContent = `Current key: ${router.router_api_key_masked ? router.upstream_api_key_masked : "set"}. Leave blank to keep existing key.`;
    $("r-max-output-tokens").value = router.max_output_tokens || "";
    state.draftModels = [...router.models];
    state.draftDefaultModel = router.default_model || router.models[0] || null;
    renderSelectedModels();
    openModal("router-modal");
  }

  function addDraftModel(modelId) {
    const clean = modelId.trim();
    if (!clean) return;
    if (!state.draftModels.includes(clean)) {
      state.draftModels.push(clean);
      if (!state.draftDefaultModel) state.draftDefaultModel = clean;
      renderSelectedModels();
      renderFetchedModels();
    }
  }

  function removeDraftModel(modelId) {
    state.draftModels = state.draftModels.filter((m) => m !== modelId);
    if (state.draftDefaultModel === modelId) {
      state.draftDefaultModel = state.draftModels[0] || null;
    }
    renderSelectedModels();
    renderFetchedModels();
  }

  function renderSelectedModels() {
    const list = $("selected-models-list");
    $("selected-count").textContent = state.draftModels.length;
    if (!state.draftModels.length) {
      list.innerHTML = `<span class="muted small">No models added yet. Click "Fetch Model" or add one above.</span>`;
      return;
    }
    list.innerHTML = state.draftModels
      .map((m) => {
        const isDef = m === state.draftDefaultModel;
        return `
          <span class="model-chip ${isDef ? "is-default" : ""}">
            <button class="chip-control" type="button" data-chip-default="${escapeHtml(m)}" title="${isDef ? "Default model" : "Set as default model"}" aria-label="${isDef ? "Default model" : "Set as default model"}">${icon("star")}</button>
            <span>${escapeHtml(m)}</span>
            <button class="chip-control chip-remove" type="button" data-chip-remove="${escapeHtml(m)}" title="Remove model">${icon("x")}</button>
          </span>
        `;
      })
      .join("");
  }

  function renderFetchedModels() {
    const panel = $("fetched-models-panel");
    const list = $("fetched-models-list");
    if (!state.fetchedModels.length) {
      panel.classList.add("hidden");
      list.innerHTML = "";
      return;
    }
    panel.classList.remove("hidden");
    const q = $("fetched-search").value.trim().toLowerCase();
    const visible = state.fetchedModels.filter((m) => !q || m.toLowerCase().includes(q));
    $("fetched-count").textContent = `${visible.length} of ${state.fetchedModels.length} shown`;

    list.innerHTML = visible
      .map((m) => {
        const selected = state.draftModels.includes(m);
        return `
          <button type="button" class="fetched-item ${selected ? "is-selected" : ""}" data-toggle-model="${escapeHtml(m)}" title="${escapeHtml(m)}">
            <span>${escapeHtml(m)}</span>
            <span>${selected ? icon("check") + " Added" : icon("plus") + " Add"}</span>
          </button>
        `;
      })
      .join("");
  }

  async function handleFetchModels() {
    const statusBox = $("fetch-status");
    const btn = $("btn-fetch-models");
    const baseUrl = $("r-base-url").value.trim();
    const apiKey = $("r-api-key").value.trim();
    const provider = $("r-provider").value;
    const routerId = $("router-edit-id").value || null;

    statusBox.classList.add("hidden");
    if (!baseUrl) {
      statusBox.className = "alert alert-error";
      statusBox.textContent = "Enter the upstream Base URL first.";
      statusBox.classList.remove("hidden");
      return;
    }
    if (!apiKey && !routerId) {
      statusBox.className = "alert alert-error";
      statusBox.textContent = "Enter the upstream API Key first.";
      statusBox.classList.remove("hidden");
      return;
    }

    btn.disabled = true;
    btn.textContent = "Fetching...";
    try {
      const res = await api("/api/routers/fetch-models", {
        method: "POST",
        body: JSON.stringify({
          base_url: baseUrl,
          api_key: apiKey || null,
          provider,
          router_id: routerId,
        }),
      });
      state.fetchedModels = res.models || [];
      renderFetchedModels();
      statusBox.className = "alert alert-success";
      statusBox.textContent = `Fetched ${state.fetchedModels.length} models from ${res.source_url}. Click any model below to add or remove it.`;
      statusBox.classList.remove("hidden");
    } catch (err) {
      statusBox.className = "alert alert-error";
      statusBox.textContent = err.message || "Failed to fetch models.";
      statusBox.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Fetch Model";
    }
  }

  async function handleSaveRouter(e) {
    e.preventDefault();
    const errBox = $("router-form-error");
    errBox.classList.add("hidden");

    const editId = $("router-edit-id").value;
    const rawMaxTokens = $("r-max-output-tokens").value.trim();
    const payload = {
      name: $("r-name").value.trim(),
      provider: $("r-provider").value,
      base_url: $("r-base-url").value.trim(),
      api_key: $("r-api-key").value.trim(),
      models: state.draftModels,
      default_model: state.draftDefaultModel,
      max_output_tokens: rawMaxTokens ? parseInt(rawMaxTokens, 10) : null,
    };

    if (!payload.models.length) {
      errBox.textContent = "Add at least one model before saving.";
      errBox.classList.remove("hidden");
      return;
    }

    const saveBtn = $("btn-save-router");
    saveBtn.disabled = true;
    saveBtn.textContent = editId ? "Saving..." : "Creating...";

    try {
      let saved;
      if (editId) {
        saved = await api(`/api/routers/${encodeURIComponent(editId)}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        showToast(`Updated router "${saved.name}"`);
      } else {
        saved = await api("/api/routers", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        showToast(`Created router "${saved.name}"`);
      }
      closeModal("router-modal");
      await loadAll();
      if (!editId) {
        openConnectModal(saved);
      }
    } catch (err) {
      errBox.textContent = err.message || "Failed to save router.";
      errBox.classList.remove("hidden");
    } finally {
      saveBtn.disabled = false;
      saveBtn.textContent = editId ? "Save Changes" : "Create";
    }
  }

  // --- Connect / Snippets Modal ---
  function buildSnippet(router, model, tab) {
    const base = state.meta.base_url;
    const key = router.router_api_key;
    const openaiBase = `${base}/v1`;
    switch (tab) {
      case "claude-bash":
        return `export ANTHROPIC_BASE_URL="${base}"
export ANTHROPIC_AUTH_TOKEN="${key}"
export ANTHROPIC_MODEL="${model}"
claude`;
      case "claude-ps":
        return `$env:ANTHROPIC_BASE_URL = "${base}"
$env:ANTHROPIC_AUTH_TOKEN = "${key}"
$env:ANTHROPIC_MODEL = "${model}"
claude`;
      case "openai-chat":
        return `# Python (openai SDK)
from openai import OpenAI

client = OpenAI(base_url="${openaiBase}", api_key="${key}")
resp = client.chat.completions.create(
    model="${model}",
    messages=[{"role": "user", "content": "Hello from renderoute!"}],
)
print(resp.choices[0].message.content)

# cURL
curl ${openaiBase}/chat/completions \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "model": "${model}",
    "messages": [{"role": "user", "content": "Hello from renderoute!"}]
  }'`;
      case "openai-responses":
        return `# Python (openai SDK Responses API)
from openai import OpenAI

client = OpenAI(base_url="${openaiBase}", api_key="${key}")
resp = client.responses.create(
    model="${model}",
    input="Hello from renderoute!",
)
print(resp.output_text)

# cURL
curl ${openaiBase}/responses \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "model": "${model}",
    "input": "Hello from renderoute!"
  }'`;
      case "anthropic-curl":
        return `curl ${base}/v1/messages \\
  -H "x-api-key: ${key}" \\
  -H "anthropic-version: 2023-06-01" \\
  -H "Content-Type: application/json" \\
  -d '{
    "model": "${model}",
    "max_tokens": 512,
    "messages": [{"role": "user", "content": "Hello from renderoute!"}]
  }'`;
      default:
        return "";
    }
  }

  function renderSnippet() {
    if (!state.activeRouter) return;
    const model = $("conn-model-select").value || state.activeRouter.default_model || state.activeRouter.models[0] || "";
    $("conn-snippet-code").textContent = buildSnippet(state.activeRouter, model, state.activeSnippetTab);
  }

  function openConnectModal(router) {
    state.activeRouter = router;
    const base = state.meta.base_url;
    $("connect-modal-title").textContent = `Connect · ${router.name}`;
    $("conn-base-url").textContent = base;
    $("conn-openai-url").textContent = `${base}/v1`;
    $("conn-api-key").textContent = router.router_api_key;
    $("conn-scoped-url").textContent = `${base}/r/${router.slug}`;
    $("conn-model-select").innerHTML = router.models
      .map(
        (m) =>
          `<option value="${escapeHtml(m)}" ${m === router.default_model ? "selected" : ""}>${escapeHtml(m)}</option>`
      )
      .join("");
    renderSnippet();
    openModal("connect-modal");
  }

  // --- Test Playground Modal ---
  function openTestModal(router) {
    state.activeRouter = router;
    $("test-modal-title").textContent = `Test Router · ${router.name}`;
    $("test-model").innerHTML = router.models
      .map(
        (m) =>
          `<option value="${escapeHtml(m)}" ${m === router.default_model ? "selected" : ""}>${escapeHtml(m)}</option>`
      )
      .join("");
    $("test-result-wrap").classList.add("hidden");
    $("test-meta").textContent = "";
    openModal("test-modal");
  }

  async function runTest() {
    if (!state.activeRouter) return;
    const btn = $("btn-run-test");
    const fmt = $("test-format").value;
    const model = $("test-model").value;
    const prompt = $("test-prompt").value.trim();
    const includeTool = $("test-include-tool").checked;

    btn.disabled = true;
    btn.textContent = "Sending through your router...";
    $("test-meta").textContent = "";

    try {
      const testPath = state.activeRouter.is_global
        ? `/api/global-routers/${encodeURIComponent(state.activeRouter.id)}/test`
        : `/api/routers/${encodeURIComponent(state.activeRouter.id)}/test`;
      const res = await api(testPath, {
        method: "POST",
        body: JSON.stringify({
          format: fmt,
          model,
          prompt,
          include_tool: includeTool,
        }),
      });
      $("test-result-wrap").classList.remove("hidden");
      const pill = $("test-status-pill");
      const ok = res.status_code >= 200 && res.status_code < 300;
      pill.className = `pill ${ok ? "pill-green" : "pill-red"}`;
      pill.textContent = `HTTP ${res.status_code}`;
      $("test-meta").textContent = `Latency: ${res.latency_ms} ms`;
      $("test-result-code").textContent = JSON.stringify(res.response, null, 2);
      await loadAll();
    } catch (err) {
      $("test-result-wrap").classList.remove("hidden");
      const pill = $("test-status-pill");
      pill.className = "pill pill-red";
      pill.textContent = "Error";
      $("test-result-code").textContent = err.message;
    } finally {
      btn.disabled = false;
      btn.textContent = "Send Test Request";
    }
  }

  // --- Events ---
  $("btn-new-router").addEventListener("click", openCreateModal);
  $("btn-empty-create").addEventListener("click", openCreateModal);
  $("btn-logout").addEventListener("click", async () => {
    $("btn-logout").disabled = true;
    await api("/api/auth/logout", { method: "POST" }).catch(() => {});
    try {
      const { auth } = await import("/static/firebase-client.js");
      const { signOut } = await import("https://www.gstatic.com/firebasejs/11.10.0/firebase-auth.js");
      await signOut(auth);
    } catch {
      // The revoked HTTP-only session is cleared even if the CDN is unavailable.
    }
    window.location.href = "/";
  });

  $("router-search").addEventListener("input", renderRouters);
  $("btn-fetch-models").addEventListener("click", handleFetchModels);
  $("router-form").addEventListener("submit", handleSaveRouter);
  $("btn-add-manual-model").addEventListener("click", () => {
    const input = $("manual-model-input");
    input.value
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
      .forEach(addDraftModel);
    input.value = "";
  });
  $("manual-model-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      $("btn-add-manual-model").click();
    }
  });
  $("btn-clear-selected").addEventListener("click", () => {
    state.draftModels = [];
    state.draftDefaultModel = null;
    renderSelectedModels();
    renderFetchedModels();
  });
  $("fetched-search").addEventListener("input", renderFetchedModels);
  $("btn-add-all-fetched").addEventListener("click", () => {
    const q = $("fetched-search").value.trim().toLowerCase();
    state.fetchedModels
      .filter((m) => !q || m.toLowerCase().includes(q))
      .forEach(addDraftModel);
  });

  $("selected-models-list").addEventListener("click", (e) => {
    const rem = e.target.closest("[data-chip-remove]");
    if (rem) {
      removeDraftModel(rem.dataset.chipRemove);
      return;
    }
    const def = e.target.closest("[data-chip-default]");
    if (def) {
      state.draftDefaultModel = def.dataset.chipDefault;
      renderSelectedModels();
    }
  });

  $("fetched-models-list").addEventListener("click", (e) => {
    const item = e.target.closest("[data-toggle-model]");
    if (!item) return;
    const model = item.dataset.toggleModel;
    if (state.draftModels.includes(model)) {
      removeDraftModel(model);
    } else {
      addDraftModel(model);
    }
  });

  $("routers-container").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    if (action === "copy-url") {
      copyText(btn.dataset.value, "Base URL copied");
      return;
    }
    if (action === "copy-key") {
      copyText(btn.dataset.value, "Router API key copied");
      return;
    }
    const id = btn.dataset.id;
    const router = state.routers.find((r) => r.id === id);
    if (!router) return;

    if (action === "toggle-key") {
      if (state.revealedKeys.has(id)) state.revealedKeys.delete(id);
      else state.revealedKeys.add(id);
      renderRouters();
    } else if (action === "connect") {
      openConnectModal(router);
    } else if (action === "test") {
      openTestModal(router);
    } else if (action === "edit") {
      openEditModal(router);
    } else if (action === "toggle-active") {
      try {
        await api(`/api/routers/${encodeURIComponent(id)}`, {
          method: "PUT",
          body: JSON.stringify({ is_active: !router.is_active }),
        });
        showToast(router.is_active ? `Paused "${router.name}"` : `Resumed "${router.name}"`);
        await loadAll();
      } catch (err) {
        showToast(err.message);
      }
    } else if (action === "rotate") {
      if (!confirm(`Rotate API key for "${router.name}"? Any existing clients using the old key will stop working.`)) return;
      try {
        const updated = await api(`/api/routers/${encodeURIComponent(id)}/rotate-key`, { method: "POST" });
        state.revealedKeys.add(id);
        showToast("API key rotated");
        await loadAll();
        openConnectModal(updated);
      } catch (err) {
        showToast(err.message);
      }
    } else if (action === "delete") {
      if (!confirm(`Delete router "${router.name}"? This cannot be undone.`)) return;
      try {
        await api(`/api/routers/${encodeURIComponent(id)}`, { method: "DELETE" });
        showToast(`Deleted "${router.name}"`);
        await loadAll();
      } catch (err) {
        showToast(err.message);
      }
    }
  });

  // Connect modal tabs & copy buttons
  document.querySelectorAll("[data-snippet-tab]").forEach((tabBtn) => {
    tabBtn.addEventListener("click", () => {
      document.querySelectorAll("[data-snippet-tab]").forEach((b) => b.classList.remove("active"));
      tabBtn.classList.add("active");
      state.activeSnippetTab = tabBtn.dataset.snippetTab;
      renderSnippet();
    });
  });
  $("conn-model-select").addEventListener("change", renderSnippet);
  $("btn-test-from-connect").addEventListener("click", () => {
    closeModal("connect-modal");
    if (state.activeRouter) openTestModal(state.activeRouter);
  });

  document.querySelectorAll("[data-copy-target]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = $(btn.dataset.copyTarget);
      if (target) copyText(target.textContent, "Copied!");
    });
  });

  // Close modals
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });
  document.querySelectorAll(".modal-overlay").forEach((overlay) => {
    overlay.addEventListener("click", (e) => {
      if (e.target === overlay) overlay.classList.add("hidden");
    });
  });

  // Global Route Builder events
  $("global-nodes-col").addEventListener("click", (e) => {
    const box = e.target.closest("[data-global-toggle]");
    if (!box) return;
    const id = box.dataset.globalToggle;
    if (state.selectedGlobalIds.includes(id)) {
      state.selectedGlobalIds = state.selectedGlobalIds.filter((x) => x !== id);
    } else {
      state.selectedGlobalIds.push(id);
    }
    delete $("g-name").dataset.custom;
    renderGlobalBuilder();
  });
  $("g-name").addEventListener("input", () => {
    if ($("g-name").value.trim()) $("g-name").dataset.custom = "1";
    else delete $("g-name").dataset.custom;
  });
  $("btn-global-select-all").addEventListener("click", () => {
    state.selectedGlobalIds = state.routers.map((r) => r.id);
    delete $("g-name").dataset.custom;
    renderGlobalBuilder();
  });
  $("btn-global-clear").addEventListener("click", () => {
    state.selectedGlobalIds = [];
    delete $("g-name").dataset.custom;
    $("g-name").value = "";
    $("g-max-tokens").value = "";
    $("global-form-error").classList.add("hidden");
    renderGlobalBuilder();
  });
  $("global-create-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errBox = $("global-form-error");
    errBox.classList.add("hidden");
    if (!state.selectedGlobalIds.length) {
      errBox.textContent = "Select at least one router box above to create a Global Route.";
      errBox.classList.remove("hidden");
      return;
    }
    const btn = $("btn-create-global");
    btn.disabled = true;
    try {
      const rawMax = $("g-max-tokens").value.trim();
      const created = await api("/api/global-routers", {
        method: "POST",
        body: JSON.stringify({
          name: $("g-name").value.trim(),
          member_router_ids: state.selectedGlobalIds,
          max_output_tokens: rawMax ? parseInt(rawMax, 10) : null,
        }),
      });
      state.selectedGlobalIds = [];
      delete $("g-name").dataset.custom;
      $("g-name").value = "";
      $("g-max-tokens").value = "";
      showToast(`Created global route "${created.name}"`);
      await loadAll();
      openConnectModal(created);
    } catch (err) {
      errBox.textContent = err.message || "Failed to create global route.";
      errBox.classList.remove("hidden");
    } finally {
      btn.disabled = state.globalRouters.length >= state.meta.global_router_limit;
    }
  });
  $("global-routers-container").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-gaction]");
    if (!btn) return;
    const action = btn.dataset.gaction;
    if (action === "copy-url") { copyText(btn.dataset.value, "Base URL copied"); return; }
    if (action === "copy-key") { copyText(btn.dataset.value, "Global API key copied"); return; }
    const id = btn.dataset.id;
    const g = state.globalRouters.find((x) => x.id === id);
    if (!g) return;
    if (action === "toggle-key") {
      const key = `g:${id}`;
      if (state.revealedKeys.has(key)) state.revealedKeys.delete(key);
      else state.revealedKeys.add(key);
      renderGlobalRouters();
    } else if (action === "connect") {
      openConnectModal(g);
    } else if (action === "test") {
      openTestModal(g);
    } else if (action === "toggle-active") {
      try {
        await api(`/api/global-routers/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify({ is_active: !g.is_active }) });
        showToast(g.is_active ? `Paused "${g.name}"` : `Resumed "${g.name}"`);
        await loadAll();
      } catch (err) { showToast(err.message); }
    } else if (action === "rotate") {
      if (!confirm(`Rotate API key for global route "${g.name}"?`)) return;
      try {
        const updated = await api(`/api/global-routers/${encodeURIComponent(id)}/rotate-key`, { method: "POST" });
        state.revealedKeys.add(`g:${id}`);
        showToast("Global API key rotated");
        await loadAll();
        openConnectModal(updated);
      } catch (err) { showToast(err.message); }
    } else if (action === "delete") {
      if (!confirm(`Delete global route "${g.name}"? Member routers will not be deleted.`)) return;
      try {
        await api(`/api/global-routers/${encodeURIComponent(id)}`, { method: "DELETE" });
        showToast(`Deleted global route "${g.name}"`);
        await loadAll();
      } catch (err) { showToast(err.message); }
    }
  });
  window.addEventListener("resize", () => requestAnimationFrame(drawGlobalConnectors));

  $("btn-run-test").addEventListener("click", runTest);
  $("log-router-filter").addEventListener("change", refreshLogs);
  $("btn-refresh-logs").addEventListener("click", refreshLogs);
  $("btn-clear-logs").addEventListener("click", async () => {
    if (!confirm("Clear all activity logs?")) return;
    await api("/api/logs", { method: "DELETE" });
    state.logs = [];
    renderLogs();
    showToast("Logs cleared");
  });

  loadAll();
})();
