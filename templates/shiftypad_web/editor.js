"use strict";
const $ = (id) => document.getElementById(id);
let csrf = "";

const msg = (text, cls = "") => {
  const el = $("msg");
  el.textContent = text;
  el.className = cls ? "muted " + cls : "muted";
};

async function api(path, body) {
  const options = {
    method: body === undefined ? "GET" : "POST",
    credentials: "same-origin",
    headers: {},
  };
  if (body !== undefined) {
    options.headers = {
      "Content-Type": "application/json",
      "X-Shiftypad-CSRF": csrf,
    };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  let data = {};
  try {
    data = await response.json();
  } catch (_err) {
    data = {ok: false, message: "响应格式错误"};
  }
  if (!response.ok || data.ok === false) {
    const err = new Error(data.message || data.error || ("HTTP " + response.status));
    err.status = response.status;
    err.data = data;
    throw err;
  }
  return data;
}

async function load() {
  try {
    const s = await api("/shiftypad/api/state");
    csrf = s.csrf || "";
    const ownership = s.community_ownership || {};
    $("ownership-revoke").hidden = !ownership.can_revoke;
    $("game-unbind").hidden = !s.can_remove_game_snapshot;
    $("session-revoke").hidden = false;
    if (ownership.verified) {
      msg("已验证社区账号归属。游戏资料尚未启用。", "ok");
    } else {
      msg("填写社区 UID 或官方分享链接，检查公开档案。");
    }
  } catch (e) {
    msg("入口读取失败：" + e.message, "err");
    if ([401, 404, 410].includes(e.status)) {
      $("form-wrap").hidden = true;
      $("ownership-revoke").hidden = true;
      $("game-unbind").hidden = true;
      $("session-revoke").hidden = true;
    }
  }
}

async function doPreview(requestOwnership = false) {
  if (!$("confirm").checked) {
    msg("请先勾选公开与授权确认", "err");
    return;
  }
  const btn = $("preview");
  btn.disabled = true;
  msg("正在检查公开档案…");
  try {
    const d = await api("/shiftypad/api/preview", {
      uid: $("uid").value.trim(),
      server: $("server").value,
      public_ref: $("public_ref").value.trim(),
      confirmed_public: true,
      request_ownership: requestOwnership === true,
    });
    const box = $("preview-box");
    box.hidden = false;
    box.textContent = "";
    const title = document.createElement("div");
    title.className = "ok";
    title.textContent = "社区档案：" + (d.nickname || "未知");
    box.appendChild(title);
    const challenge = d.ownership_challenge;
    const button = document.createElement("button");
    button.type = "button";
    if (challenge) {
      const instruction = document.createElement("p");
      instruction.textContent = "请在 BlaBlaLink 把个人签名完整改为 " + challenge.code + "，十分钟内回来核对。";
      button.textContent = "核对已发布签名";
      button.addEventListener("click", () => verifyOwnership(challenge.id, button));
      box.appendChild(instruction);
      $("ownership-revoke").hidden = false;
    } else {
      button.textContent = "生成归属验证码";
      button.addEventListener("click", () => doPreview(true));
    }
    box.appendChild(button);
    msg(d.message, "ok");
  } catch (e) {
    msg(e.message, "err");
    if (e.data && e.data.fallback_url) {
      const a = document.createElement("a");
      a.href = e.data.fallback_url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = "打开官方 ShiftyPad";
      msg(e.message + " ", "err");
      $("msg").appendChild(a);
    }
  } finally {
    btn.disabled = false;
  }
}

async function verifyOwnership(id, button) {
  button.disabled = true;
  try {
    await api("/shiftypad/api/ownership/verify", {challenge_id: id});
    $("preview-box").hidden = true;
    $("ownership-revoke").hidden = false;
    msg("社区账号归属已验证。现在可恢复原来的个人签名。", "ok");
  } catch (e) {
    msg(e.message, "err");
  } finally {
    button.disabled = false;
  }
}

async function revokeOwnership() {
  if (!window.confirm("解除社区账号关联并取消待验证挑战？")) return;
  try {
    await api("/shiftypad/api/ownership/revoke", {});
    $("preview-box").hidden = true;
    $("preview-box").textContent = "";
    $("ownership-revoke").hidden = true;
    msg("已解除社区账号关联。可以验证新的社区账号。", "ok");
  } catch (e) {
    msg(e.message, "err");
  }
}

async function doUnbind() {
  if (!window.confirm("确认解绑只读资料？不会影响原账号登录绑定。")) return;
  try {
    await api("/shiftypad/api/unbind", {});
    $("game-unbind").hidden = true;
    msg("已解绑只读资料");
  } catch (e) {
    msg(e.message, "err");
  }
}

async function doRevoke() {
  try {
    await api("/shiftypad/api/revoke", {});
    $("ownership-revoke").hidden = true;
    $("game-unbind").hidden = true;
    $("session-revoke").hidden = true;
    $("form-wrap").hidden = true;
    msg("已结束本次网页会话；如需继续操作，请回私聊重新获取入口。");
  } catch (e) {
    msg(e.message, "err");
  }
}

$("preview").addEventListener("click", doPreview);
$("ownership-revoke").addEventListener("click", revokeOwnership);
$("game-unbind").addEventListener("click", doUnbind);
$("session-revoke").addEventListener("click", doRevoke);
load();
