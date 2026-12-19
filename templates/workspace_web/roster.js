// SPDX-License-Identifier: GPL-3.0-or-later
const PAGE_SIZE = 15;
const STAGES = new Map([
  ["step1", "B1"], ["b1", "B1"], ["1", "B1"],
  ["step2", "B2"], ["b2", "B2"], ["2", "B2"],
  ["step3", "B3"], ["b3", "B3"], ["3", "B3"],
  ["allstep", "all"], ["all", "all"],
]);
const STAGE_LABELS = { B1: "Ⅰ 阶", B2: "Ⅱ 阶", B3: "Ⅲ 阶", all: "全阶", unknown: "未知阶段" };
const normalize = (s) => String(s ?? "").normalize("NFKC").trim().toLowerCase();
const shown = (s) => (s === null || s === undefined || s === "" ? "暂无" : s);
const stage = (c) => STAGES.get(normalize(c.burst)) || "unknown";
const summary = (c) =>
  `${STAGE_LABELS[stage(c)]} · ${c.element || "属性未知"} · 战力 ${shown(c.combat)} · 突破 ${shown(c.grade)}`;

export function mountRoster(apiFetch) {
  const byId = (id) => document.getElementById(id);
  const list = byId("roster-list");
  const count = byId("roster-count");
  const query = byId("roster-query");
  const burst = byId("roster-burst");
  const load = byId("btn-load-roster");
  const pages = byId("roster-pages");
  const detail = byId("roster-detail");
  const gear = byId("roster-gear");
  const gearOutput = byId("roster-gear-output");
  let characters = [], page = 0, pageCount = 0;
  let selected = null, returnPoint = null, detailRequest = 0;

  async function readCard(q) {
    const d = await apiFetch("/workspace/api/character/load", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q }),
    });
    if (!d.character) throw new Error("单卡数据不完整，请重试。");
    return d.character;
  }

  function openDetail(c, trigger) {
    selected = c;
    ++detailRequest;
    returnPoint = { trigger, scrollY: window.scrollY };
    byId("roster-detail-name").textContent = c.name || c.name_code || "未命名角色";
    byId("roster-detail-meta").textContent = `编码 ${shown(c.name_code)} · ${summary(c)}`;
    byId("roster-detail-skills").textContent =
      `技能一 ${shown(c.skill1)} · 技能二 ${shown(c.skill2)} · 爆裂技能 ${shown(c.burst_lvl)}`;
    gear.disabled = !c.name_code;
    gearOutput.textContent = c.name_code ? "尚未请求装备数据。" : "缺少角色编码，无法读取装备。";
    detail.showModal();
  }

  byId("roster-close").addEventListener("click", () => detail.close());
  detail.addEventListener("close", () => {
    if (detail.open) return;
    ++detailRequest;
    selected = null;
    gearOutput.textContent = "";
    if (returnPoint?.trigger.isConnected) {
      returnPoint.trigger.focus({ preventScroll: true });
      window.scrollTo(0, returnPoint.scrollY);
    }
    returnPoint = null;
  });

  gear.addEventListener("click", async () => {
    if (gear.disabled || !selected?.name_code) return;
    const version = ++detailRequest;
    gear.disabled = true;
    gearOutput.textContent = "正在读取装备…";
    try {
      // Identical localized names can refer to different characters. Always use the selected code.
      const c = await readCard(selected.name_code);
      if (version !== detailRequest || !detail.open) return;
      gearOutput.textContent = c.overload_lines?.join("\n") || "未返回超限词条。";
    } catch (err) {
      if (version === detailRequest && detail.open) gearOutput.textContent = err.message;
    } finally {
      if (version === detailRequest && detail.open) gear.disabled = false;
    }
  });

  function makeRow(c) {
    const row = document.createElement("li");
    row.className = "list-row";
    const identity = document.createElement("div");
    identity.className = "roster-identity";
    const name = document.createElement("strong");
    name.textContent = c.name || c.name_code || "未命名角色";
    const meta = document.createElement("small");
    meta.textContent = `编码 ${shown(c.name_code)} · ${summary(c)}`;
    identity.append(name, meta);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn";
    button.textContent = "查看详情";
    button.setAttribute("aria-haspopup", "dialog");
    button.setAttribute("aria-controls", detail.id);
    button.setAttribute("aria-label", `查看${name.textContent}的详情（编码 ${shown(c.name_code)}）`);
    button.addEventListener("click", () => openDetail(c, button));
    row.append(identity, button);
    return row;
  }

  function render() {
    const q = normalize(query.value);
    // The API already sorts by combat, grade and name. Filter that entire ordered response first.
    const matches = characters.filter((c) => (!burst.value || burst.value === stage(c))
      && (!q || normalize(c.name).includes(q) || normalize(c.name_code).includes(q)));
    pageCount = Math.ceil(matches.length / PAGE_SIZE);
    page = Math.min(Math.max(0, page), Math.max(0, pageCount - 1));
    const start = page * PAGE_SIZE;
    const visible = matches.slice(start, start + PAGE_SIZE);
    list.replaceChildren(...visible.map(makeRow));
    if (!characters.length) {
      count.textContent = "已读取角色库，共 0 名角色。";
    } else if (!matches.length) {
      count.textContent = `共 ${characters.length} 名角色，匹配 0 名。请换个名称、编码或爆裂阶段。`;
    } else {
      count.textContent = `共 ${characters.length} 名角色，匹配 ${matches.length} 名。第 ${page + 1} / ${pageCount} 页，显示第 ${start + 1}–${start + visible.length} 名。`;
    }
    pages.hidden = pageCount < 2;
    byId("roster-first").disabled = byId("roster-prev").disabled = page === 0;
    byId("roster-next").disabled = byId("roster-last").disabled = page + 1 >= pageCount;
  }

  load.addEventListener("click", async () => {
    if (load.disabled) return;
    load.disabled = true;
    count.textContent = "正在读取已持有的角色…";
    characters = [];
    list.replaceChildren();
    byId("roster-controls").hidden = pages.hidden = true;
    try {
      const d = await apiFetch("/workspace/api/roster/load", { method: "POST" });
      if (!Array.isArray(d.characters)) throw new Error("角色列表格式异常，请重新加载。");
      characters = d.characters;
      byId("roster-controls").hidden = !characters.length;
      // 只保留页码，不保留旧角色数据；新结果变少时由 render 收缩到最近的有效页。
      render();
    } catch (err) {
      page = 0;
      count.textContent = `未能读取角色库：${err.message}`;
    } finally {
      load.disabled = false;
    }
  });
  const filter = () => { page = 0; render(); };
  query.addEventListener("input", filter);
  burst.addEventListener("change", filter);
  const visit = (index) => {
    page = index;
    render();
    count.focus({ preventScroll: true });
    count.scrollIntoView({ block: "start" });
  };
  byId("roster-first").addEventListener("click", () => visit(0));
  byId("roster-prev").addEventListener("click", () => visit(page - 1));
  byId("roster-next").addEventListener("click", () => visit(page + 1));
  byId("roster-last").addEventListener("click", () => visit(pageCount - 1));

  // Keep the explicit single-card lookup usable without first downloading the roster.
  const manual = byId("btn-load-card");
  const cardQuery = byId("char-card-q");
  const output = byId("card-output");
  let manualRequest = 0;
  cardQuery.addEventListener("input", () => {
    ++manualRequest;
    manual.disabled = false;
    output.textContent = "";
  });
  byId("roster-card-search").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (manual.disabled) return;
    const q = cardQuery.value.trim();
    if (!q) { output.textContent = "请先填写角色名或编码。"; return; }
    const version = ++manualRequest;
    manual.disabled = true;
    output.textContent = "查询单卡中…";
    try {
      const ch = await readCard(q);
      if (version !== manualRequest) return;
      output.textContent = [`${ch.name} (Lv.${ch.level ?? "?"}) | 战力 ${ch.combat ?? "?"}`,
        ch.skills, ...(ch.overload_lines || [])].filter(Boolean).join("\n");
    } catch (err) {
      if (version === manualRequest) output.textContent = err.message;
    } finally {
      if (version === manualRequest) manual.disabled = false;
    }
  });
}
