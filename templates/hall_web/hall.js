"use strict";

(() => {
  const state = {
    catalog: [],
    catalogLoaded: false,
    calendarOpened: false,
    guidesOpened: false,
    groupContext: { active: false, label: "", csrf: "" },
    lastTarot: null,
    tarotSending: false,
  };

  function el(id) {
    return document.getElementById(id);
  }

  let toastTimer;
  function showToast(msg) {
    const toast = el("toast");
    if (!toast) return;
    toast.textContent = msg;
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.hidden = true; }, 3200);
  }

  async function apiFetch(url, options = {}) {
    const headers = Object.assign({ "Accept": "application/json" }, options.headers || {});
    if (options.method && options.method !== "GET" && state.groupContext.csrf) {
      headers["X-Hall-CSRF"] = state.groupContext.csrf;
    }
    let resp;
    try {
      resp = await fetch(url, Object.assign({ credentials: "same-origin" }, options, { headers }));
    } catch {
      throw new Error("无法连接大厅，请检查网络。");
    }
    const data = await resp.json().catch(() => null);
    if (!resp.ok || !data || data.ok === false) {
      throw new Error(data?.message || data?.error ||
        (resp.ok ? "未收到有效的大厅数据。" : `请求失败（HTTP ${resp.status}）`));
    }
    return data;
  }

  // Only for read-only lookups. Never retry a QQ feedback/send operation here.
  const pending = new WeakMap();
  function showProblem(out, message, retry) {
    const text = document.createElement("span");
    text.textContent = message;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn retry";
    btn.textContent = "重试";
    btn.addEventListener("click", () => {
      out.focus({ preventScroll: true });
      retry();
    });
    out.replaceChildren(text, btn);
  }

  function readView(id, query, render) {
    const out = el(id);
    const run = async () => {
      const ticket = {};
      pending.set(out, ticket);
      out.setAttribute("aria-busy", "true");
      out.textContent = "正在读取…";
      try {
        const data = await query();
        if (pending.get(out) === ticket) {
          out.replaceChildren();
          render(out, data, run);
        }
      } catch (err) {
        if (pending.get(out) === ticket) showProblem(out, `读取失败：${err.message}`, run);
      } finally {
        if (pending.get(out) === ticket) out.setAttribute("aria-busy", "false");
      }
    };
    return run();
  }

  function renderText(out, data, retry) {
    if (data.available === false) {
      showProblem(out, data.text || "这项资料暂不可用。", retry);
    } else {
      out.textContent = data.text || "暂未返回内容。";
    }
  }

  function switchTab(tabId, focus = false) {
    const tabs = [...document.querySelectorAll(".tab")];
    const target = tabs.find((btn) => btn.dataset.tab === tabId);
    if (!target) return;
    tabs.forEach((btn) => {
      const active = btn === target;
      btn.classList.toggle("active", active);
      btn.tabIndex = active ? 0 : -1;
      btn.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabId}`);
    });
    if (focus) target.focus();
    if (tabId === "calendar" && !state.calendarOpened) {
      state.calendarOpened = true;
      loadCalendar();
    }
    if (tabId === "guides" && !state.guidesOpened) {
      state.guidesOpened = true;
      loadGuides();
    }
  }

  let lastCopyAttempt = 0;
  function copyAction(command) {
    const row = document.createElement("div");
    row.className = "cmd-row";
    const code = document.createElement("code");
    code.textContent = command;
    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "btn";
    copy.textContent = "复制口令";
    copy.setAttribute("aria-label", `复制口令：${command}`);
    const manual = document.createElement("div");
    manual.className = "copy-manual";
    manual.hidden = true;
    const label = document.createElement("label");
    label.append("浏览器没能复制。请长按或按 Ctrl/Cmd+C 复制，再到 QQ 发送。");
    const field = document.createElement("input");
    field.readOnly = true;
    field.value = command;
    label.append(field);
    manual.append(label);
    copy.addEventListener("click", async () => {
      const attempt = ++lastCopyAttempt;
      el("toast").hidden = true;
      try {
        await navigator.clipboard.writeText(command);
        if (attempt !== lastCopyAttempt) return;
        manual.hidden = true;
        showToast("已复制，请到 QQ 发送。");
      } catch {
        if (attempt !== lastCopyAttempt) return;
        manual.hidden = false;
        field.focus();
        field.select();
      }
    });
    row.append(code, copy, manual);
    return row;
  }

  function newIdempotencyKey(prefix) {
    const rand = Math.random().toString(36).slice(2, 10);
    return `${prefix}_${Date.now().toString(36)}_${rand}`;
  }

  function renderCatalog() {
    if (!state.catalogLoaded) return;
    const container = el("catalog-list");
    const q = (el("catalog-search")?.value || "").trim().toLowerCase();
    const modeFilter = el("catalog-entry-filter")?.value || "all";
    const filtered = state.catalog.filter((item) => {
      if (modeFilter !== "all" && item.entry_mode !== modeFilter) return false;
      if (!q) return true;
      return (
        item.name.toLowerCase().includes(q) ||
        item.summary.toLowerCase().includes(q) ||
        item.example_command.toLowerCase().includes(q)
      );
    });
    container.replaceChildren();
    if (!filtered.length) {
      container.textContent = "没有匹配的功能条目。";
      return;
    }
    for (const item of filtered) {
      const card = document.createElement("article");
      card.className = "feature-card";

      const head = document.createElement("header");
      const title = document.createElement("strong");
      title.textContent = `${item.name} (${item.category})`;
      const tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = item.entry_mode === "hall" ? "大厅可用" : "大厅 / QQ";
      head.append(title, tag);

      const desc = document.createElement("p");
      desc.className = "muted";
      desc.textContent = item.summary;

      card.append(head, desc, copyAction(item.example_command));
      if (item.web_tab && item.web_tab !== "overview") {
        const goBtn = document.createElement("button");
        goBtn.className = "btn";
        goBtn.type = "button";
        goBtn.textContent = "在当前大厅打开";
        goBtn.addEventListener("click", () => switchTab(item.web_tab, true));
        card.append(goBtn);
      }
      container.append(card);
    }
  }

  function renderBootstrap(_out, data) {
    if (!Array.isArray(data.catalog?.features)) throw new Error("未收到有效的功能目录。");
    state.catalogLoaded = true;
    state.catalog = data.catalog.features;
    state.groupContext = data.group_context || { active: false, label: "", csrf: "" };
    const banner = el("group-ctx-banner");
    if (state.groupContext.active) {
      banner.classList.add("active");
      banner.textContent = `已连接群聊反馈上下文：${state.groupContext.label}（可推送日程 / 随机塔罗）`;
      el("btn-push-calendar").hidden = false;
      el("btn-push-tarot").hidden = false;
    }
    if (data.flags?.counsel_available) {
      const counselCard = el("card-counsel");
      if (counselCard) counselCard.hidden = false;
    }
    renderCatalog();
  }

  function renderCalendar(box, data, retry) {
    if (typeof data.available !== "boolean") throw new Error("未收到有效的日程状态。");
    if (!data.available) {
      const msg = data.snapshot_state === "no_snapshot" ? "还没有日程快照，暂不能判断是否有活动。" :
        (data.text || data.fallback_text || "日程暂不可用，不能据此判断没有活动。");
      showProblem(box, msg, retry);
      return;
    }
    if (!Array.isArray(data.items)) throw new Error("未收到有效的日程列表。");
    const items = data.items;
    const messages = [];
    if (data.sync_warning || ["STALE", "EXPIRED"].includes(data.freshness)) {
      messages.push("这是已有快照，日程可能已变动。");
    }
    if (!items.length) {
      if (data.coverage && data.coverage !== "COMPLETE") {
        messages.push("现有资料未记录这个范围的活动，覆盖不全，暂不能确认没有活动。");
      } else if (data.unconfirmed_time_count > 0) {
        messages.push("当前范围没有日期已确认的活动。");
      } else if (!data.coverage && (data.fallback_text || data.text)) {
        messages.push(data.fallback_text || data.text);
      } else {
        messages.push("当前快照在所选范围内没有已记录的活动。");
      }
    } else if (data.total_in_range > items.length) {
      messages.push(`该范围共 ${data.total_in_range} 项，当前展示前 ${items.length} 项。`);
    }
    if (data.unconfirmed_time_count > 0) {
      messages.push(`另有 ${data.unconfirmed_time_count} 项时间待确认，未计入本范围。`);
    }
    if (messages.length) {
      const note = document.createElement("p");
      note.className = "muted";
      note.textContent = messages.join(" ");
      box.append(note);
    }
    for (const row of items) {
      const div = document.createElement("div");
      div.className = "list-row calendar-row";
      const heading = document.createElement("strong");
      heading.textContent = row.title || "未命名活动";
      div.append(heading);
      if (row.remaining) {
        const countdown = document.createElement("span");
        countdown.className = "calendar-remaining";
        countdown.textContent = row.remaining;
        div.append(countdown);
      }
      const details = document.createElement("span");
      details.className = "muted calendar-meta";
      details.textContent = [row.bucket, row.category, row.time_range || "时间待确认"]
        .filter(Boolean).join(" · ");
      div.append(details);
      box.append(div);
    }
  }

  function loadCalendar() {
    return readView("calendar-items",
      () => apiFetch(`/hall/api/calendar?horizon=${encodeURIComponent(el("calendar-horizon").value)}`),
      renderCalendar);
  }

  function drawTarot(mode) {
    const grid = el("tarot-cards");
    const share = el("btn-push-tarot");
    return readView("tarot-output", () => {
      state.lastTarot = null;
      share.disabled = true;
      grid.replaceChildren();
      return apiFetch("/hall/api/tarot", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
    }, (out, data) => {
      if (!Array.isArray(data.cards) || !data.cards.length) throw new Error("未收到有效的抽牌结果。");
      const cards = document.createDocumentFragment();
      for (const card of data.cards) {
        const wrap = document.createElement("div");
        wrap.className = `tarot-card ${card.orientation === "reversed" ? "reversed" : ""}`;
        if (card.image_url) {
          const img = document.createElement("img");
          img.src = card.image_url;
          img.alt = card.name_zh;
          wrap.append(img);
        }
        const title = document.createElement("div");
        const strong = document.createElement("strong");
        strong.textContent = card.name_zh;
        title.append(strong, document.createTextNode(` · ${card.orientation_label}`));
        wrap.append(title);
        cards.append(wrap);
      }
      grid.replaceChildren(cards);
      out.textContent = data.text;
      state.lastTarot = data;
      share.disabled = !state.groupContext.active || state.tarotSending;
    });
  }

  async function pushCalendarToGroup() {
    const status = el("calendar-feedback-status");
    const btn = el("btn-push-calendar");
    btn.disabled = true;
    status.textContent = "正在发送日程到当前群聊…";
    try {
      const data = await apiFetch("/hall/api/feedback/calendar", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          horizon: Number(el("calendar-horizon").value || 14),
          idempotency_key: newIdempotencyKey("cal"),
        }),
      });
      status.textContent = `发送成功：${data.target}`;
      showToast("日程已推送至 QQ 群");
    } catch (err) {
      status.textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  }

  async function pushTarotToGroup() {
    if (!state.lastTarot || state.tarotSending) return;
    state.tarotSending = true;
    const status = el("tarot-feedback-status");
    const btn = el("btn-push-tarot");
    btn.disabled = true;
    status.textContent = "正在将本次占卜结果发送到当前群聊…";
    try {
      const data = await apiFetch("/hall/api/feedback/tarot", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          mode: state.lastTarot.mode,
          cards: state.lastTarot.cards,
          idempotency_key: newIdempotencyKey("tarot"),
        }),
      });
      status.textContent = `发送成功：${data.target}`;
      showToast("塔罗占卜结果已推送至 QQ 群");
    } catch (err) {
      status.textContent = err.message;
    } finally {
      state.tarotSending = false;
      btn.disabled = !state.lastTarot;
    }
  }

  function loadGuides(category = "") {
    return readView("guide-output", () => apiFetch(`/hall/api/guides?category=${encodeURIComponent(category)}`),
      (out, data, retry) => {
        const pills = el("guide-categories");
        if (!pills.children.length) {
          for (const cat of data.categories || []) {
            const b = document.createElement("button");
            b.className = "btn";
            b.type = "button";
            b.textContent = cat.label;
            b.addEventListener("click", () => loadGuides(cat.id));
            pills.append(b);
          }
        }
        if (data.available === false) return showProblem(out, data.text || "攻略服务暂不可用。", retry);
        if (!category) { out.textContent = "选择分类查看已登记的攻略与链接。"; return; }
        if (!data.entries?.length) { out.textContent = "该分类暂无已登记攻略条目。"; return; }
        for (const entry of data.entries) {
          const div = document.createElement("div");
          div.className = "list-row";
          div.textContent = [entry.caption, ...(entry.links || [])].join(" | ");
          out.append(div);
        }
      });
  }

  function bindEvents() {
    const tabs = [...document.querySelectorAll(".tab")];
    tabs.forEach((btn, index) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
      btn.addEventListener("keydown", (event) => {
        const next = {
          ArrowRight: (index + 1) % tabs.length, ArrowLeft: (index - 1 + tabs.length) % tabs.length,
          Home: 0, End: tabs.length - 1,
        }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        switchTab(tabs[next].dataset.tab, true);
      });
    });
    el("catalog-search")?.addEventListener("input", renderCatalog);
    el("catalog-entry-filter")?.addEventListener("change", renderCatalog);
    el("btn-load-calendar")?.addEventListener("click", loadCalendar);
    el("calendar-horizon")?.addEventListener("change", loadCalendar);
    el("btn-push-calendar")?.addEventListener("click", pushCalendarToGroup);
    el("btn-tarot-single")?.addEventListener("click", () => drawTarot("single"));
    el("btn-tarot-three")?.addEventListener("click", () => drawTarot("three"));
    el("btn-push-tarot")?.addEventListener("click", pushTarotToGroup);

    const val = (id) => el(id).value;
    const get = (path, params = {}) => apiFetch(path + (Object.keys(params).length ? "?" + new URLSearchParams(params) : ""));
    const post = (path, body) => apiFetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    function lookup(btnId, outId, query, render = renderText) {
      const button = el(btnId);
      const run = () => readView(outId, query, render);
      if (button.form) {
        button.form.addEventListener("submit", (event) => { event.preventDefault(); run(); });
      } else {
        button.addEventListener("click", run);
      }
    }
    lookup("btn-load-gacha", "gacha-output", () => get("/hall/api/gacha", { group: val("gacha-group") }));
    lookup("btn-tower-query", "tower-output", () => get("/hall/api/tower",
      { tower: val("tower-name"), floor: val("tower-floor") }));
    lookup("btn-load-ann", "ann-output", () => get("/hall/api/announcements",
      { locale: val("ann-locale"), q: val("ann-query") }));
    lookup("btn-load-ranking", "ranking-output", () => get("/hall/api/ranking"));
    lookup("btn-char-query", "char-output", () => get("/hall/api/character", { q: val("char-query") }),
      (out, data, retry) => {
        if (data.available === false) return showProblem(out, data.text || "角色资料暂不可用。", retry);
        if (!data.matches?.length) { out.textContent = data.query === "" ? "请输入角色名或别名。" : "未找到匹配角色。"; return; }
        for (const m of data.matches) {
          const div = document.createElement("div");
          div.className = "list-row";
          div.textContent = `${m.name} | ${m.rarity} | B${m.burst} | ${m.element} | ${m.company} / ${m.squad}`;
          out.append(div);
        }
      });
    lookup("btn-counsel", "counsel-output", () => post("/hall/api/tools/counsel",
      { character: val("counsel-char"), keyword: val("counsel-kw") }));
    lookup("btn-ol-rec", "ol-rec-output", () => post("/hall/api/tools/overload-recommend",
      { character: val("ol-char-q") }));

    function collectHallCases() {
      const cases = { core_dust: {}, credits: {}, battle_data: {} };
      document.querySelectorAll(".hall-case-inp").forEach((inp) => {
        const res = inp.dataset.res;
        const hr = inp.dataset.hr;
        if (cases[res] && hr) {
          cases[res][hr] = Number(inp.value || 0);
        }
      });
      return cases;
    }

    function renderHallSyncVisual(plan) {
      const visual = el("sync-visual");
      const kpi = el("sync-kpi");
      const cards = el("sync-cards");
      if (!visual || !kpi || !cards || !plan) return;
      visual.hidden = false;
      const kpiItems = [
        {
          label: "预计达成日期",
          val: plan.eta || "无法估算",
          sub: plan.overall_days === null ? "存在零产量瓶颈" : `约需 ${plan.overall_days} 天`,
        },
        {
          label: "主要资源瓶颈",
          val: (plan.bottlenecks && plan.bottlenecks.length) ? plan.bottlenecks.join(" / ") : "无",
          sub: plan.outpost_level ? `前哨 Lv.${plan.outpost_level}` : "",
        },
        {
          label: "当前库存立即升级",
          val: plan.reachable_level ? `Lv.${plan.reachable_level} (+${plan.gainable_levels})` : "-",
          sub: "含直存与箱子",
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
        const tag = document.createElement("span");
        tag.className = "tag";
        tag.textContent = r.days === null ? "无法估算" : `${r.days} 天`;
        head.append(strong, tag);

        const pct = r.required > 0 ? Math.min(100, Math.round((r.stock / r.required) * 100)) : 100;
        const bar = document.createElement("progress");
        bar.className = "res-progress";
        bar.max = 100;
        bar.value = pct;

        const meta = document.createElement("div");
        meta.className = "res-meta";
        for (const text of [
          `需要 ${Number(r.required).toLocaleString()} ｜ 库存 ${Number(r.stock).toLocaleString()}`,
          `缺口 ${Number(r.missing).toLocaleString()} ｜ 日产 ${Math.round(Number(r.production || 0)).toLocaleString()}`,
        ]) {
          const line = document.createElement("div");
          line.textContent = text;
          meta.append(line);
        }
        card.append(head, bar, meta);
        return card;
      }));
    }

    lookup("btn-sync-calc", "sync-output", () => {
      el("sync-visual").hidden = true;
      return post("/hall/api/tools/sync", {
        current: val("sync-cur"), target: val("sync-tgt"), outpost_level: val("sync-outpost"),
        wipeout_count: val("sync-wipeout"),
        inventory: { core_dust: val("sync-inv-dust"), credits: val("sync-inv-cred"), battle_data: val("sync-inv-data") },
        cases: collectHallCases(),
        extra_daily: { core_dust: val("sync-extra-dust"), credits: val("sync-extra-cred"), battle_data: val("sync-extra-data") },
      });
    }, (out, data) => {
      renderHallSyncVisual(data.plan);
      out.textContent = data.text;
    });
    lookup("btn-wishlist", "wl-output", () => post("/hall/api/tools/wishlist",
      { strategy: val("wl-strategy"), owned: val("wl-owned") }));
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    readView("catalog-list", () => apiFetch("/hall/api/bootstrap"), renderBootstrap);
  });
})();
