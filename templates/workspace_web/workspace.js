import { mountRoster } from "./roster.js";

(() => {
  const state = {
    csrf: "",
    binding: null,
    expired: false,
    shareTargetAvailable: false,
  };

  const shareResults = Object.fromEntries(Object.entries({
    profile: "btn-share-profile", solo_raid: "btn-sr-share",
    arena: "btn-arena-share", sync: "btn-ws-sync-share",
  }).map(([kind, button]) => [kind, { button, revision: 0, text: "" }]));
  // These portal errors explicitly precede any QQ delivery; an arbitrary HTTP error is not a receipt.
  const SHARE_NOT_SENT = new Set([
    "SENDER_UNAVAILABLE", "INVALID_CONFIRM_PARAMS", "CONFIRM_EXPIRED",
    "FORBIDDEN_CSRF", "FORBIDDEN_ORIGIN", "UNAUTHORIZED", "RATE_LIMITED",
  ]);
  let preview = null;
  let bindingRevision = 0;
  let lastSavedPush = null;
  let bindAttempt = null;
  let bindStarting = false;

  function el(id) {
    return document.getElementById(id);
  }

  function showToast(msg) {
    const toast = el("toast");
    toast.textContent = msg;
    toast.hidden = false;
    setTimeout(() => { toast.hidden = true; }, 2200);
  }

  function newKey(prefix) {
    return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
  }

  async function apiFetch(url, options = {}) {
    const headers = Object.assign({ "Accept": "application/json" }, options.headers || {});
    if (options.method && options.method !== "GET" && state.csrf) {
      headers["X-Workspace-CSRF"] = state.csrf;
    }
    const resp = await fetch(url, Object.assign({ credentials: "same-origin" }, options, { headers }));
    const data = await resp.json().catch(() => ({ ok: false, error: "响应解析失败" }));
    if (resp.status === 401 && data?.code === "UNAUTHORIZED" && !state.expired) {
      // Drop the private view immediately. GET /workspace already serves recovery when the session has expired.
      state.expired = true;
      state.shareTargetAvailable = false;
      state.csrf = "";
      state.binding = null;
      Object.keys(shareResults).forEach(invalidateResult);
      document.body.hidden = true;
      window.location.replace("/workspace");
    }
    if (!resp.ok || data?.ok === false || !data) {
      const err = new Error(data?.message || data?.error || `请求失败 (${resp.status})`);
      err.status = resp.status;
      err.code = data?.code;
      err.deliveryStatus = data?.delivery_status;
      throw err;
    }
    return data;
  }

  let soloContextLoaded = false;
  let raidUsesAccount = false;

  async function loadSoloRaidContext() {
    const banner = el("sr-season-banner");
    if (!banner) return;
    try {
      const d = await apiFetch("/workspace/api/solo-raid/context");
      soloContextLoaded = true;
      if (d.latest) {
        const b = d.latest.bosses && d.latest.bosses[0];
        const parts = [`${d.latest.name}（${d.latest.status || "核验赛季"}）`];
        if (b) {
          parts.push(`首领：${b.name} | 弱点：${b.weakness}`);
          if (b.element) parts.push(`属性：${b.element}`);
          if (b.mechanics) parts.push(b.mechanics);
          if (b.weakness_code && el("sr-boss-element") && !el("sr-boss-element").value) {
            el("sr-boss-element").value = b.weakness_code;
          }
        }
        if (d.latest.note) parts.push(d.latest.note);
        banner.textContent = parts.join(" ｜ ");
      } else {
        banner.textContent = "暂无已同步赛季，可在下方手动选择 Boss 弱点属性估算伤害。";
      }
    } catch (err) {
      banner.textContent = err.message;
    }
  }

  const raidBurst = new Map([
    ["Step1", "B1"], ["Step2", "B2"], ["Step3", "B3"], ["AllStep", "全阶"],
  ]);
  const asText = (value) => typeof value === "string" ? value.trim() : "";
  const raidIssues = (value) => Array.isArray(value) ? value.map(asText).filter(Boolean) : [];

  function raidElement(tag, text, className) {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function raidDamage(value, verified) {
    if (!Number.isSafeInteger(value) || value < 0) return "未知";
    return verified ? `${value.toLocaleString("zh-CN")}（模型参考）` : "未核验";
  }

  function clearRaidPlan() {
    el("sr-plan").hidden = true;
    el("sr-teams").replaceChildren();
    el("sr-jumps").replaceChildren();
    el("sr-issues").replaceChildren();
    el("sr-plan-meta").textContent = "";
    el("sr-text").open = true;
  }

  function renderRaidPlan({ plan, version_ok: verified, saved }) {
    if (!Array.isArray(plan?.teams)) return;
    const byIndex = new Map();
    for (const team of plan.teams) {
      const index = team?.index;
      if (Number.isInteger(index) && index >= 1 && index <= 5 && !byIndex.has(index)) {
        byIndex.set(index, team);
      }
    }
    if (!byIndex.size) return;

    const teamCards = [];
    const jumps = [];
    let firstAttention = null;
    for (let index = 1; index <= 5; ++index) {
      const team = byIndex.get(index);
      const slots = Array.isArray(team?.members) ? team.members : [];
      const names = Array.from({ length: 5 }, (_, i) => asText(slots[i]?.name) || asText(slots[i]?.name_code));
      const filled = names.filter(Boolean).length;
      const issues = raidIssues(team?.issues);
      const chain = team?.chain_ok === true ? "爆裂链完整"
        : team?.chain_ok === false ? "爆裂链不完整" : "爆裂链未知";
      const details = raidElement("details", "", "sr-team");
      details.id = `sr-team-${index}`;
      details.append(raidElement("summary", `第 ${index} 队 · ${team ? `${filled}/5 人 · ${chain}` : "队伍资料未返回"}`));
      if (!team || filled < 5 || team.chain_ok !== true || issues.length) {
        details.classList.add("sr-attention");
        firstAttention ??= details;
        const jump = raidElement("a", `第 ${index} 队`);
        jump.href = `#${details.id}`;
        jump.addEventListener("click", (event) => {
          event.preventDefault();
          details.open = true;
          details.firstElementChild.focus({ preventScroll: true });
          details.scrollIntoView({ block: "start" });
        });
        jumps.push(jump);
      }
      if (team) {
        const roster = document.createElement("ol");
        roster.className = "sr-members";
        for (let slot = 0; slot < names.length; ++slot) {
          const item = raidElement("li", names[slot] || "待补位", names[slot] ? "" : "sr-empty");
          if (names[slot]) item.append(raidElement("small", raidBurst.get(slots[slot].burst) || "爆裂未知"));
          roster.append(item);
        }
        details.append(roster);
        if (issues.length) {
          const list = document.createElement("ul");
          list.className = "sr-team-issues";
          list.append(...issues.map((issue) => raidElement("li", issue)));
          details.append(list);
        }
      }
      details.append(raidElement("p", `预估伤害：${raidDamage(team?.damage, verified === true)}`, "sr-damage muted"));
      teamCards.push(details);
    }
    (firstAttention ?? teamCards[0]).open = true;
    el("sr-teams").replaceChildren(...teamCards);
    el("sr-jumps").replaceChildren(...jumps);
    el("sr-jumps").hidden = !jumps.length;
    const issues = raidIssues(plan.issues);
    el("sr-issues").replaceChildren(...issues.map((issue) => raidElement("li", issue)));
    el("sr-issues").hidden = !issues.length;
    el("sr-issues-empty").hidden = Boolean(issues.length || jumps.length);
    el("sr-plan-meta").textContent = [
      asText(plan.season_name),
      `五队总预估：${raidDamage(plan.damage_total, verified === true)}`,
      saved === true ? "已保存" : saved === false ? "未保存" : "保存状态未知",
    ].filter(Boolean).join(" ｜ ");
    el("sr-plan").hidden = false;
    el("sr-text").open = false;
  }

  function switchTab(tabId) {
    document.querySelectorAll(".tab").forEach((b) => {
      const active = b.dataset.tab === tabId;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tabId}`);
    });
    if (tabId === "solo-raid" && !soloContextLoaded) {
      loadSoloRaidContext();
    }
  }

  function renderBindSummary(b) {
    const box = el("bind-summary");
    if (!b || !b.bound) {
      box.textContent = "当前尚未绑定 BlaBlaLink 账号。点击右上角「生成 / 刷新绑定链接」按向导自助绑定。";
      return;
    }
    box.textContent = `已绑定：${b.nickname} | 服务器 ${b.area_id || "?"} | 尾号 ${b.masked_uid || "***"} | 凭据状态：${b.cookie_valid ? "有效" : "已过期需重绑"} | 每日汇总：${b.push_enabled ? "开启" : "关闭"}`;
  }

  function setBindingSummary(binding) {
    state.binding = binding;
    renderBindSummary(binding);
    el("push-current").textContent = binding?.bound
      ? `当前每日汇总：${binding.push_enabled ? "开启" : "关闭"}` : "未绑定账号，无法保存每日汇总设置。";
  }

  function retireBindAttempt(message) {
    clearTimeout(bindAttempt?.timer);
    bindAttempt = null;
    el("bind-flow").hidden = false;
    el("bind-links").hidden = true;
    el("bind-link").removeAttribute("href");
    const check = el("btn-bind-status");
    check.hidden = check.disabled = true;
    el("bind-poll-status").textContent = message;
  }

  async function startBind() {
    if (bindStarting || state.expired || !state.csrf) return;
    bindStarting = true;
    el("btn-start-bind").disabled = true;
    // Retire the old link even while requesting its replacement.
    retireBindAttempt("正在生成绑定链接…");
    const requestedAt = Date.now();
    try {
      const d = await apiFetch("/workspace/api/bind/start", { method: "POST", signal: AbortSignal.timeout(12000) });
      if (state.expired) return;
      const token = d.token;
      const ttl = d.expires_in;
      if (typeof token !== "string" || !/^[A-Za-z0-9_-]{32,128}$/.test(token)
          || !Number.isInteger(ttl) || ttl <= 0 || ttl > 86400
          || new URL(d.bind_url, location.origin).href !== new URL(`/bind/${token}`, location.origin).href
          || new URL(d.download_url, location.origin).href !== new URL("/download", location.origin).href) {
        throw new Error("未收到有效的绑定链接。");
      }
      const expiresAt = requestedAt + ttl * 1000;
      const remaining = expiresAt - Date.now();
      if (remaining <= 0) {
        retireBindAttempt("绑定链接已过期，请重新生成。");
        return;
      }
      const attempt = { token, expiresAt, checking: false };
      bindAttempt = attempt;
      attempt.timer = setTimeout(() => {
        if (bindAttempt === attempt) retireBindAttempt("绑定链接已过期，请重新生成。");
      }, remaining);
      el("bind-link").href = d.bind_url;
      el("bind-ext").href = d.download_url;
      el("bind-links").hidden = false;
      el("btn-bind-status").hidden = el("btn-bind-status").disabled = false;
      el("bind-poll-status").textContent = "请在绑定页完成扩展提交，再回来检查状态。";
    } catch (err) {
      if (!state.expired) retireBindAttempt(`未能生成绑定链接：${err.message} 请重试。`);
    } finally {
      bindStarting = false;
      el("btn-start-bind").disabled = state.expired;
    }
  }

  async function checkBindStatus() {
    const attempt = bindAttempt;
    if (!attempt || attempt.checking || state.expired) return;
    if (Date.now() >= attempt.expiresAt) {
      retireBindAttempt("绑定链接已过期，请重新生成。");
      return;
    }
    const output = el("bind-poll-status");
    const check = el("btn-bind-status");
    const confirmedPushAtStart = lastSavedPush;
    attempt.checking = check.disabled = true;
    output.textContent = "正在检查这次绑定…";
    try {
      const query = new URLSearchParams({ token: attempt.token });
      const d = await apiFetch(`/workspace/api/bind/status?${query}`, { signal: AbortSignal.timeout(12000) });
      if (bindAttempt !== attempt || state.expired) return;
      if (Date.now() >= attempt.expiresAt || d.expired || d.status === "expired") {
        retireBindAttempt("绑定链接已过期，请重新生成。");
      } else if (["success", "consumed", "bound"].includes(d.status) && d.binding?.bound === true) {
        bindingRevision += 1;
        setBindingSummary(confirmedPushAtStart === lastSavedPush
          ? d.binding : { ...d.binding, push_enabled: lastSavedPush.enabled });
        // Account-derived data must not remain shareable after another bind.
        invalidateResult("profile");
        el("profile-output").textContent = "绑定状态已更新，点击「读取我的进度」加载当前档案。";
        if (raidUsesAccount) {
          raidUsesAccount = false;
          invalidateResult("solo_raid");
          clearRaidPlan();
          el("sr-trust-badge").textContent = "";
          el("sr-output").textContent = "绑定状态已更新，请重新编组。";
        }
        retireBindAttempt(d.binding.cookie_valid === false
          ? "此次绑定已提交，但当前凭据不可用，请重新生成链接绑定。"
          : "绑定已完成，已刷新账号摘要。档案仍按需读取。");
      } else if (d.status === "pending") {
        output.textContent = "这次绑定尚未完成。请在绑定页提交后再检查。";
      } else if (d.status === "failed") {
        output.textContent = `这次绑定未通过：${d.error || "请在绑定页核对后重新提交。"}`;
      } else {
        output.textContent = "暂未核实绑定结果，请稍后再检查。";
      }
    } catch (err) {
      if (bindAttempt !== attempt || state.expired) return;
      if (err.code === "BIND_SESSION_MISSING" || err.status === 410) {
        retireBindAttempt("这次绑定链接已失效，请重新生成。");
      } else {
        output.textContent = `这次状态未查到：${err.message} 请重试。`;
      }
    } finally {
      if (bindAttempt === attempt && !state.expired) attempt.checking = check.disabled = false;
    }
  }

  function dismissPreview() {
    preview = null;
    const dialog = el("share-dialog");
    if (dialog.open) dialog.close();
    for (const id of ["share-target-line", "share-redaction-line", "share-preview-box", "share-confirm-status"]) {
      el(id).textContent = "";
    }
    el("btn-share-confirm").disabled = true;
  }

  function invalidateResult(kind) {
    const result = shareResults[kind];
    result.revision += 1;
    result.text = "";
    el(result.button).disabled = true;
    if (preview?.kind === kind) dismissPreview();
    return result.revision;
  }

  // An older request may finish after a refresh; it must not restore its text or share button.
  async function runResult(kind, outputId, loading, request, render) {
    const revision = invalidateResult(kind);
    const result = shareResults[kind];
    const output = el(outputId);
    output.textContent = loading;
    try {
      const data = await request();
      if (result.revision !== revision || state.expired) return;
      const text = render(data);
      if (typeof text !== "string" || !text.trim()) throw new Error("本次查询没有可显示的结果。");
      output.textContent = result.text = text;
      el(result.button).disabled = !state.shareTargetAvailable;
    } catch (err) {
      if (result.revision === revision) output.textContent = err.message;
    }
  }

  async function openSharePreview(kind) {
    const result = shareResults[kind];
    if (!result.text || !state.shareTargetAvailable || el(result.button).disabled) return;
    dismissPreview();
    const current = { kind, revision: result.revision, token: "", key: newKey("share"), submitted: false };
    preview = current;
    try {
      // The server accepts ordinary text under "custom"; sync is a UI result, not a wire kind.
      const data = await apiFetch("/workspace/api/share/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: kind === "sync" ? "custom" : kind, text: result.text }),
      });
      if (preview !== current || current.revision !== result.revision) return;
      if (!data.confirm_token || !data.target_label || !data.preview_text) throw new Error("分享预览不完整，尚未发送。");
      current.token = data.confirm_token;
      el("share-target-line").textContent = `发送目标：${data.target_label}`;
      el("share-redaction-line").textContent = data.redaction_notes?.length
        ? `自动脱敏：${data.redaction_notes.join("、")}`
        : "未检测到敏感凭据或长数字 UID。";
      el("share-preview-box").textContent = data.preview_text;
      el("btn-share-confirm").disabled = false;
      el("share-dialog").showModal();
      el("btn-share-cancel").focus();
    } catch (err) {
      if (preview === current) {
        dismissPreview();
        showToast(err.message);
      }
    }
  }

  async function confirmShare() {
    const current = preview;
    if (!current?.token || current.submitted) return;
    const result = shareResults[current.kind];
    if (result.revision !== current.revision) return;
    current.submitted = true;
    el("btn-share-confirm").disabled = true;
    // Do not let closing the dialog silently create another delivery while this one is in flight.
    el(result.button).disabled = true;
    const status = el("share-confirm-status");
    status.textContent = "正在发送…";
    try {
      const d = await apiFetch("/workspace/api/share/confirm", {
        method: "POST", signal: AbortSignal.timeout(25000),
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirm_token: current.token, idempotency_key: current.key }),
      });
      if (d.delivery_status !== "sent") {
        const err = new Error("服务端没有确认送达。");
        err.deliveryStatus = d.delivery_status;
        throw err;
      }
      if (preview === current) status.textContent = `已发送至：${d.target_label}`;
      else showToast("已发送到 QQ 会话");
    } catch (err) {
      const notSent = err.deliveryStatus ? err.deliveryStatus === "failed" : SHARE_NOT_SENT.has(err.code);
      if (notSent && result.revision === current.revision) el(result.button).disabled = !state.shareTargetAvailable;
      const message = notSent ? `未发送：${err.message}` : "投递结果未确认。请先到 QQ 核实，不要重复发送。";
      if (preview === current) status.textContent = message;
      else showToast(message);
    }
  }

  async function init() {
    const revision = ++bindingRevision;
    const data = await apiFetch("/workspace/api/bootstrap");
    if (bindingRevision !== revision || state.expired) return;
    state.csrf = data.csrf || "";
    el("btn-start-bind").disabled = !state.csrf || bindStarting;
    state.shareTargetAvailable = Boolean(data.share_target?.available);
    el("session-meta").textContent = `指挥官 ${data.actor_label} ｜ QQ 分享目标：${data.share_target?.label || "无"}`;
    setBindingSummary(data.binding);
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".tab").forEach((b) => {
      b.addEventListener("click", () => switchTab(b.dataset.tab));
    });

    el("btn-revoke")?.addEventListener("click", async () => {
      await apiFetch("/workspace/api/revoke", { method: "POST" });
      window.location.replace("/hall");
    });

    el("btn-start-bind").addEventListener("click", startBind);
    el("btn-bind-status").addEventListener("click", checkBindStatus);

    el("btn-load-profile")?.addEventListener("click", () => runResult(
      "profile", "profile-output", "正在拉取个人进度…",
      () => apiFetch("/workspace/api/profile/load", { method: "POST" }),
      ({ profile: p }) => {
        const lines = [
          `指挥官：${p.commander_name} (Lv.${p.commander_level ?? "?"})`,
          `队伍总战力：${p.team_combat ?? "?"} ｜ 同步器：Lv.${p.synchro_level ?? "?"} ｜ 前哨基地：Lv.${p.outpost_battle_level ?? "?"}`,
          `主线：普通 ${p.normal_campaign || "?"} / 困难 ${p.hard_campaign || "?"}`,
          `无限塔：${p.progress_tribe_tower || "?"} ｜ 已收录角色：${p.character_count ?? "?"}`,
          `拉取时间：${p.fetched_at}`,
        ];
        if (p.growth_diff) lines.push("", p.growth_diff);
        return lines.join("\n");
      },
    ));

    mountRoster(apiFetch);

    async function buildSoloRaid(source) {
      const members = source === "manual" ? el("sr-manual-pool").value : "";
      raidUsesAccount = source === "account";
      el("sr-trust-badge").textContent = "";
      clearRaidPlan();
      return runResult("solo_raid", "sr-output", "正在编组与调用固定估伤引擎…",
        () => apiFetch("/workspace/api/solo-raid/build", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            source,
            members,
            boss_element: el("sr-boss-element")?.value || "",
            save: el("sr-save-plan").checked,
          }),
        }), (d) => {
          if (asText(d.text)) {
            el("sr-trust-badge").textContent = d.version_ok === true
              ? "估伤引擎已核验，伤害仍仅供参考。"
              : "估伤引擎未核验，请勿将估伤用于排名。";
            renderRaidPlan(d);
          }
          return d.text;
        },
      );
    }
    el("btn-sr-account")?.addEventListener("click", () => buildSoloRaid("account"));
    el("btn-sr-manual")?.addEventListener("click", () => buildSoloRaid("manual"));

    async function openArenaMode(mode) {
      try {
        const d = await apiFetch("/workspace/api/arena/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mode }),
        });
        const linkBox = el("arena-web-link");
        linkBox.textContent = "已签发一次性编辑器链接（15 分钟有效）：";
        const link = document.createElement("a");
        link.href = d.url;
        link.target = "_blank";
        link.rel = "noopener";
        link.textContent = d.url;
        linkBox.append(link);
      } catch (err) {
        el("arena-web-link").textContent = err.message;
      }
    }
    el("btn-arena-single-web")?.addEventListener("click", () => openArenaMode("single"));
    el("btn-arena-three-web")?.addEventListener("click", () => openArenaMode("three"));

    el("btn-arena-analyze")?.addEventListener("click", () => runResult(
      "arena", "arena-output", "正在分析阵容…",
      () => apiFetch("/workspace/api/arena/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lineup: el("arena-lineup").value, owned: true }),
      }), (d) => d.text,
    ));

    el("btn-ws-wishlist")?.addEventListener("click", async () => {
      try {
        const d = await apiFetch("/workspace/api/tools/wishlist", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            strategy: el("ws-wl-strategy").value,
            owned: el("ws-wl-owned").value,
          }),
        });
        el("ws-wl-output").textContent = d.text;
      } catch (err) {
        el("ws-wl-output").textContent = err.message;
      }
    });

    function collectCases() {
      const cases = { core_dust: {}, credits: {}, battle_data: {} };
      document.querySelectorAll(".case-inp").forEach((inp) => {
        const res = inp.dataset.res;
        const hr = inp.dataset.hr;
        if (cases[res] && hr) {
          cases[res][hr] = Number(inp.value || 0);
        }
      });
      return cases;
    }

    function renderSyncVisual(plan) {
      const visual = el("ws-sync-visual");
      const kpi = el("ws-sync-kpi");
      const cards = el("ws-sync-cards");
      if (!visual || !kpi || !cards || !plan) return;
      visual.hidden = false;

      const kpiItems = [
        {
          label: "预计达成日期",
          val: plan.eta || "无法估算",
          sub: plan.overall_days === null ? "存在零产量瓶颈" : `约需 ${plan.overall_days} 天（${plan.current} → ${plan.target}）`,
        },
        {
          label: "主要资源瓶颈",
          val: (plan.bottlenecks && plan.bottlenecks.length) ? plan.bottlenecks.join(" / ") : "无",
          sub: plan.outpost_level ? `前哨 Lv.${plan.outpost_level} · 每日歼灭 ${plan.wipeout_count ?? 1} 次` : "手动日产量模式",
        },
        {
          label: "当前库存立即升级",
          val: plan.reachable_level ? `Lv.${plan.reachable_level} (+${plan.gainable_levels})` : "-",
          sub: (plan.gainable_without_cases !== null && plan.gainable_without_cases !== plan.gainable_levels)
            ? `不含箱子 Lv.${plan.reachable_without_cases} (+${plan.gainable_without_cases})`
            : "已含背包资源箱统计",
        },
        {
          label: "再升 1 级还差",
          val: plan.next_level_missing
            ? `芯尘 ${Number(plan.next_level_missing.core_dust || 0).toLocaleString()}`
            : "—",
          sub: plan.next_level_missing
            ? `信用点 ${Number(plan.next_level_missing.credits || 0).toLocaleString()} / 数据 ${Number(plan.next_level_missing.battle_data || 0).toLocaleString()}`
            : "",
        },
      ];
      kpi.replaceChildren(...kpiItems.map((item) => {
        const box = document.createElement("div");
        box.className = "kpi-card";
        const lb = document.createElement("div");
        lb.className = "kpi-label";
        lb.textContent = item.label;
        const val = document.createElement("div");
        val.className = "kpi-val";
        val.textContent = item.val;
        const sub = document.createElement("div");
        sub.className = "kpi-sub";
        sub.textContent = item.sub;
        box.append(lb, val, sub);
        return box;
      }));

      cards.replaceChildren(...(plan.resources || []).map((r) => {
        const card = document.createElement("div");
        card.className = "res-card";
        const head = document.createElement("div");
        head.className = "res-head";
        const strong = document.createElement("strong");
        strong.textContent = r.label;
        const status = document.createElement("span");
        status.className = "tag";
        status.textContent = r.days === null ? "无法估算" : `${r.days} 天 · ${r.status}`;
        head.append(strong, status);

        const pct = r.required > 0 ? Math.min(100, Math.round((r.stock / r.required) * 100)) : 100;
        const bar = document.createElement("progress");
        bar.className = "res-progress";
        bar.max = 100;
        bar.value = pct;

        const meta = document.createElement("div");
        meta.className = "res-meta";
        const direct = plan.direct_inventory ? Number(plan.direct_inventory[r.resource] || 0) : r.stock;
        const cYield = plan.case_yields ? Number(plan.case_yields[r.resource] || 0) : 0;
        const lines = [
          `需要：${Number(r.required).toLocaleString()} (${pct}%)`,
          cYield > 0
            ? `总库存：${Number(r.stock).toLocaleString()}（直存 ${direct.toLocaleString()} + 箱子 ${cYield.toLocaleString()}）`
            : `库存：${Number(r.stock).toLocaleString()}`,
          `缺口：${Number(r.missing).toLocaleString()} ｜ 日产：${Math.round(Number(r.production || 0)).toLocaleString()}`,
        ];
        for (const text of lines) {
          const line = document.createElement("div");
          line.textContent = text;
          meta.append(line);
        }
        card.append(head, bar, meta);
        return card;
      }));
    }

    document.querySelectorAll(".sync-quick-tgt").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cur = Number(el("ws-sync-cur")?.value || 200);
        const target = btn.dataset.target ? Number(btn.dataset.target) : cur + Number(btn.dataset.delta || 10);
        if (el("ws-sync-tgt")) {
          el("ws-sync-tgt").value = String(Math.max(cur + 1, target));
        }
      });
    });

    el("btn-ws-sync-autofill")?.addEventListener("click", async () => {
      const box = el("ws-sync-status");
      box.textContent = "正在读取绑定账号同步器、库存与前哨资料…";
      try {
        const d = await apiFetch("/workspace/api/sync/context", { method: "POST" });
        if (!d.bound) {
          box.textContent = d.message || "尚未绑定账号，可直接在下方手工填写参数计算。";
          return;
        }
        if (d.synchro_level) el("ws-sync-cur").value = String(d.synchro_level);
        if (d.suggested_target) el("ws-sync-tgt").value = String(d.suggested_target);
        if (d.outpost_level) el("ws-sync-outpost").value = String(d.outpost_level);
        if (d.inventory) {
          el("ws-sync-inv-dust").value = String(d.inventory.core_dust ?? 0);
          el("ws-sync-inv-cred").value = String(d.inventory.credits ?? 0);
          el("ws-sync-inv-data").value = String(d.inventory.battle_data ?? 0);
        }
        if (d.academy_boosts) {
          el("ws-sync-boost-dust").value = String(d.academy_boosts.core_dust ?? 45);
          el("ws-sync-boost-cred").value = String(d.academy_boosts.credits ?? 60);
          el("ws-sync-boost-data").value = String(d.academy_boosts.battle_data ?? 45);
        }
        const parts = [
          `已自动填充：同步器 Lv.${d.synchro_level ?? "?"}`,
          `前哨 Lv.${d.outpost_level ?? "?"}`,
          d.academy_note || "",
          d.rate_note || "",
        ].filter(Boolean);
        box.textContent = parts.join(" ｜ ");
        showToast("已填充绑定账号数据");
      } catch (err) {
        box.textContent = err.message;
      }
    });

    el("btn-ws-sync")?.addEventListener("click", () => {
      el("ws-sync-visual").hidden = true;
      return runResult("sync", "ws-sync-output", "正在计算升级规划…", () => {
        const hrDust = el("ws-sync-hr-dust")?.value;
        const hrCred = el("ws-sync-hr-cred")?.value;
        const hrData = el("ws-sync-hr-data")?.value;
        return apiFetch("/workspace/api/tools/sync", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            current: el("ws-sync-cur").value,
            target: el("ws-sync-tgt").value,
            outpost_level: el("ws-sync-outpost").value,
            wipeout_count: el("ws-sync-wipeout").value,
            academy_boosts: {
              core_dust: el("ws-sync-boost-dust").value,
              credits: el("ws-sync-boost-cred").value,
              battle_data: el("ws-sync-boost-data").value,
            },
            hourly_override: {
              core_dust: hrDust === "" ? null : hrDust,
              credits: hrCred === "" ? null : hrCred,
              battle_data: hrData === "" ? null : hrData,
            },
            inventory: {
              core_dust: el("ws-sync-inv-dust").value,
              credits: el("ws-sync-inv-cred").value,
              battle_data: el("ws-sync-inv-data").value,
            },
            cases: collectCases(),
            extra_daily: {
              core_dust: el("ws-sync-extra-dust").value,
              credits: el("ws-sync-extra-cred").value,
              battle_data: el("ws-sync-extra-data").value,
            },
          }),
        });
      }, (d) => {
        renderSyncVisual(d.plan);
        return d.text;
      });
    });

    async function runOverloadCompare(simulateFlag) {
      el("ws-ol-output").textContent = "正在读取角色装备并分析…";
      try {
        const d = await apiFetch("/workspace/api/tools/overload", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            character_query: el("ws-ol-char").value,
            preset: el("ws-ol-preset").value,
            targets: el("ws-ol-targets").value,
            simulate: simulateFlag,
          }),
        });
        el("ws-ol-output").textContent = d.text;
      } catch (err) {
        el("ws-ol-output").textContent = err.message;
      }
    }
    el("btn-ws-overload")?.addEventListener("click", () => runOverloadCompare(false));
    el("btn-ws-overload-sim")?.addEventListener("click", () => runOverloadCompare(true));

    let saving = false;
    async function savePush(enabled) {
      if (saving) return;
      saving = true;
      const buttons = [el("btn-toggle-push-on"), el("btn-toggle-push-off")];
      buttons.forEach((button) => { button.disabled = true; });
      const output = el("settings-output");
      el("btn-check-binding").hidden = true;
      output.textContent = "正在保存每日汇总设置…";
      try {
        const d = await apiFetch("/workspace/api/settings", {
          method: "POST", signal: AbortSignal.timeout(15000),
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "toggle_push", enabled }),
        });
        if (d.updated !== true || d.push_enabled !== enabled) {
          output.textContent = "每日汇总未保存。请检查账号绑定后再试。";
          el("btn-check-binding").hidden = false;
          return;
        }
        bindingRevision += 1;
        lastSavedPush = { enabled };
        if (state.binding?.bound) {
          state.binding.push_enabled = enabled;
          renderBindSummary(state.binding);
        }
        el("push-current").textContent = `当前每日汇总：${enabled ? "开启" : "关闭"}`;
        output.textContent = `已保存：每日汇总${enabled ? "已开启" : "已关闭"}。`;
      } catch (err) {
        output.textContent = err.status === 409 ? err.message : `保存结果未确认：${err.message}。请检查状态。`;
        el("btn-check-binding").hidden = false;
      } finally {
        saving = false;
        buttons.forEach((button) => { button.disabled = false; });
      }
    }
    el("btn-toggle-push-on").addEventListener("click", () => savePush(true));
    el("btn-toggle-push-off").addEventListener("click", () => savePush(false));
    el("btn-check-binding").addEventListener("click", () => {
      switchTab("binding");
      init().catch((err) => { if (!state.expired) showToast(`无法刷新绑定状态：${err.message}`); });
    });

    const clearDialog = el("clear-growth-dialog");
    let clearing = false;
    el("btn-clear-growth").addEventListener("click", () => {
      if (clearing || clearDialog.open) return;
      clearDialog.showModal();
      el("btn-clear-cancel").focus();
    });
    el("btn-clear-cancel").addEventListener("click", () => clearDialog.close());
    el("btn-clear-confirm").addEventListener("click", async () => {
      if (!clearDialog.open || clearing) return;
      clearing = true;
      el("btn-clear-growth").disabled = true;
      clearDialog.close();
      const output = el("clear-growth-status");
      output.textContent = "正在清空养成历史…";
      output.focus({ preventScroll: true });
      try {
        const d = await apiFetch("/workspace/api/settings", {
          method: "POST", signal: AbortSignal.timeout(20000),
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "clear_growth", confirm_all: true }),
        });
        output.textContent = d.message;
      } catch (err) {
        output.textContent = `未确认全部清空：${err.message}。请先核对记录，不会自动重试。`;
      } finally {
        invalidateResult("profile");
        el("profile-output").textContent = "历史记录可能已更新，请重新读取进度。";
        clearing = false;
        el("btn-clear-growth").disabled = false;
      }
    });

    for (const [kind, result] of Object.entries(shareResults)) {
      el(result.button).addEventListener("click", () => openSharePreview(kind));
    }
    el("btn-share-cancel").addEventListener("click", dismissPreview);
    el("share-dialog").addEventListener("cancel", (event) => {
      event.preventDefault();
      dismissPreview();
    });
    el("btn-share-confirm").addEventListener("click", confirmShare);

    init().catch((err) => {
      el("session-meta").textContent = err.message;
    });
  });
})();
