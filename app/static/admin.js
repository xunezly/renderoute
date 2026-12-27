(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  let csrfToken = csrfMeta ? csrfMeta.getAttribute("content") || "" : "";

  function setCsrfToken(nextToken) {
    if (nextToken) {
      csrfToken = nextToken;
      if (csrfMeta) csrfMeta.setAttribute("content", nextToken);
    }
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatDateTime(ts) {
    if (!ts) return "-";
    return new Date(ts * 1000).toLocaleString([], {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  async function adminApi(url, options = {}) {
    const headers = Object.assign(
      { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
      options.headers || {}
    );
    const res = await fetch(url, Object.assign({}, options, { headers }));
    if (res.status === 401) {
      window.location.replace("/admin/login");
      throw new Error("Admin session expired.");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
  }

  function showBox(el, kind, message) {
    el.className = `alert alert-${kind}`;
    el.textContent = message;
    el.classList.remove("hidden");
  }

  function formatTokens(n) {
    const num = Number(n || 0);
    if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(2)}M`;
    if (num >= 10_000) return `${(num / 1_000).toFixed(1)}k`;
    return num.toLocaleString();
  }

  function renderUsers(users) {
    const tbody = $("adm-users-tbody");
    if (!users.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="table-empty">No users have signed up yet.</td></tr>`;
      return;
    }
    tbody.innerHTML = users
      .map((u) => {
        const statusPill = u.is_active
          ? `<span class="pill pill-green">Active</span>`
          : `<span class="pill pill-red">Disabled</span>`;
        const globalNote = u.global_router_count ? ` + ${u.global_router_count} global` : "";
        return `
          <tr>
            <td><strong>${escapeHtml(u.display_name || "User")}</strong></td>
            <td><code>${escapeHtml(u.email)}</code></td>
            <td>${Number(u.router_count || 0)}${escapeHtml(globalNote)}</td>
            <td><strong>${formatTokens(u.total_tokens || 0)}</strong></td>
            <td class="muted">${escapeHtml(formatDateTime(u.created_at))}</td>
            <td class="muted">${escapeHtml(formatDateTime(u.last_login_at))}</td>
            <td>${statusPill}</td>
          </tr>
        `;
      })
      .join("");
  }

  function renderAudit(logs) {
    const tbody = $("adm-audit-tbody");
    if (!logs.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="table-empty">No audit events recorded yet.</td></tr>`;
      return;
    }
    tbody.innerHTML = logs
      .map((a) => {
        const resultPill = a.success
          ? `<span class="pill pill-green">OK</span>`
          : `<span class="pill pill-red">Blocked</span>`;
        return `
          <tr>
            <td class="muted">${escapeHtml(formatDateTime(a.created_at))}</td>
            <td><code>${escapeHtml(a.event)}</code></td>
            <td>${escapeHtml(a.detail || "-")}</td>
            <td class="muted"><code>${escapeHtml(a.ip_address || "-")}</code></td>
            <td>${resultPill}</td>
          </tr>
        `;
      })
      .join("");
  }

  async function loadOverview() {
    try {
      const data = await adminApi("/api/admin/overview");
      const o = data.overview || {};
      $("admin-email-label").textContent = (data.admin && data.admin.email) || "";
      $("adm-email-input").value = (data.admin && data.admin.email) || "";
      $("adm-total-users").textContent = o.total_users ?? 0;
      $("adm-active-users").textContent = `${o.active_users ?? 0} active`;
      $("adm-total-routers").textContent = o.total_routers ?? 0;
      $("adm-active-routers").textContent = `${o.active_routers ?? 0} active · ${o.total_global_routers ?? 0} global`;
      $("adm-total-tokens").textContent = formatTokens(o.total_tokens ?? 0);
      $("adm-total-requests").textContent = `${o.total_requests ?? 0} reqs`;
      $("adm-total-errors").textContent = `${o.total_errors ?? 0} errors`;
      $("adm-storage-label").textContent = o.storage_backend || "sqlite";
      $("adm-storage-hint").textContent = o.storage_hint ? `Storage: ${o.storage_hint}` : "";
      renderUsers(o.users || []);
      renderAudit(o.audit_logs || []);
    } catch (err) {
      showBox($("adm-session-feedback"), "error", err.message || "Failed to load overview.");
    }
  }

  $("btn-refresh-overview").addEventListener("click", loadOverview);

  $("admin-logout").addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" }).catch(() => {});
    window.location.replace("/admin/login");
  });

  $("admin-credentials-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const feedback = $("adm-cred-feedback");
    const submitBtn = $("adm-cred-submit");
    feedback.classList.add("hidden");

    const email = $("adm-email-input").value.trim();
    const currentPassword = $("adm-current-password").value;
    const newPassword = $("adm-new-password").value;
    const confirmPassword = $("adm-confirm-password").value;

    if (newPassword && newPassword.length < 10) {
      showBox(feedback, "error", "New password must be at least 10 characters.");
      return;
    }
    if (newPassword && newPassword !== confirmPassword) {
      showBox(feedback, "error", "New password and confirmation do not match.");
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = "Updating...";
    try {
      const res = await adminApi("/api/auth/credentials", {
        method: "POST",
        body: JSON.stringify({
          email,
          current_password: currentPassword,
          new_password: newPassword || null,
          confirm_password: newPassword ? confirmPassword : null,
        }),
      });
      setCsrfToken(res.csrf_token);
      $("adm-current-password").value = "";
      $("adm-new-password").value = "";
      $("adm-confirm-password").value = "";
      showBox(
        feedback,
        "success",
        newPassword
          ? "Password updated. All other admin sessions have been signed out."
          : "Admin email updated and session token rotated."
      );
      await loadOverview();
    } catch (err) {
      showBox(feedback, "error", err.message || "Unable to update credentials.");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Update credentials";
    }
  });

  $("btn-revoke-sessions").addEventListener("click", async () => {
    const feedback = $("adm-session-feedback");
    const btn = $("btn-revoke-sessions");
    btn.disabled = true;
    try {
      const res = await adminApi("/api/admin/revoke-sessions", { method: "POST" });
      setCsrfToken(res.csrf_token);
      showBox(feedback, "success", "All other admin sessions have been revoked.");
      await loadOverview();
    } catch (err) {
      showBox(feedback, "error", err.message || "Failed to revoke sessions.");
    } finally {
      btn.disabled = false;
    }
  });

  loadOverview();
})();
