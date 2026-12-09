"use strict";

// 令牌和草稿只在当前页面中保存；服务保持任务与审批的唯一事实来源。
const $ = id => document.getElementById(id);
const state = { token: "", server: "", version: 0, selected: null, session: null, epoch: 0, poll: null, pending: null, sending: false };
const labels = { idle: "空闲", running: "运行中", awaiting_confirmation: "等待确认", awaiting_input: "等待回答", completed: "已完成", partial: "部分完成", failed: "失败", interrupted: "已中断", cancelled: "已取消", limit_reached: "已达预算上限" };
const text = value => typeof value === "string" ? value : JSON.stringify(value, null, 2);
const show = (id, visible) => { $(id).hidden = !visible; };
function announce(message) { $("notice").textContent = message; }
function fail(error) { $("error").textContent = error.message || String(error); show("error", true); }
function clearError() { $("error").textContent = ""; show("error", false); }

async function api(path, options = {}) {
  const response = await fetch(`/api/v1${path}`, { cache: "no-store", credentials: "omit", ...options,
    headers: { "Authorization": `Bearer ${state.token}`, ...(options.body ? { "Content-Type": "application/json" } : {}) } });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error?.message || `请求失败（${response.status}），请重新连接或刷新状态后重试。`);
    error.status = response.status;
    throw error;
  }
  return data;
}

function renderSessions(snapshot) {
  const nav = $("sessions");
  const existing = new Map([...nav.querySelectorAll("button")].map(button => [button.dataset.session, button]));
  if (!existing.size) nav.replaceChildren();
  for (const session of snapshot.sessions) {
    let button = existing.get(session.id);
    if (!button) {
      button = document.createElement("button");
      button.type = "button"; button.className = "session-button"; button.dataset.session = session.id;
      button.append(document.createElement("span"), document.createElement("small"));
      button.addEventListener("click", () => selectSession(session.id)); nav.append(button);
    }
    existing.delete(session.id);
    button.setAttribute("aria-current", String(session.id === state.selected));
    const [name, detail] = button.children;
    name.textContent = session.workspace?.split(/[\\/]/).filter(Boolean).at(-1) || "会话";
    detail.textContent = `${labels[session.status] || session.status} · ${session.id}`;
  }
  for (const button of existing.values()) button.remove();
  if (!snapshot.sessions.length) nav.textContent = "还没有会话，从下方创建一个。";
  const config = snapshot.config;
  if (config) {
    $("model-info").textContent = `${config.provider} / ${config.model} · ${config.credential_available ? "凭据已就绪" : "请在服务终端配置密钥"}`;
    if (!$("config-form").contains(document.activeElement)) { $("provider").value = config.provider; $("model").value = config.model; }
  }
}

function messageBody(content) {
  if (Array.isArray(content)) return content.filter(part => part.type === "text").map(part => part.text || "").join("\n");
  return typeof content === "string" ? content : text(content);
}
function renderSession(session) {
  state.session = session;
  $("session-path").textContent = session.workspace;
  $("session-status").textContent = labels[session.status] || session.status;
  show("composer", true); show("session-controls", true);
  if (document.activeElement !== $("permissions")) $("permissions").value = session.permission_mode;
  show("resume", (session.status === "interrupted" || session.recovery_required) && !session.busy);
  show("cancel", session.busy || ["awaiting_confirmation", "awaiting_input", "interrupted"].includes(session.status));
  show("steer", session.busy);
  $("send").textContent = session.busy || ["running", "awaiting_confirmation", "awaiting_input", "interrupted"].includes(session.status) ? "加入队列" : "发送任务";
  const messages = (session.messages || []).filter(m => ["user", "assistant"].includes(m.role) && messageBody(m.content));
  show("history-truncated", Boolean(session.messages_truncated));
  if (session.answer && !session.busy && messages.at(-1)?.content !== session.answer) messages.push({role:"assistant",content:session.answer});
  const container = $("messages");
  const signature = JSON.stringify(messages);
  if (container.dataset.signature !== signature) {
    container.dataset.signature = signature; container.replaceChildren();
    for (const message of messages) {
      const article = document.createElement("article"); article.className = `message ${message.role}`;
      const heading = document.createElement("header"); heading.textContent = message.role === "user" ? "你" : "GenesisAI";
      const body = document.createElement("div"); body.className = "body"; body.textContent = messageBody(message.content);
      article.append(heading, body); container.append(article);
    }
    if (!messages.length) { const empty = document.createElement("p"); empty.className = "empty"; empty.textContent = "会话已就绪。描述一个任务，开始工作。"; container.append(empty); }
  }
  const approval = session.pending_confirmation;
  show("approval", Boolean(approval));
  if (approval) { $("approval-tool").textContent = `即将执行：${approval.name}`; $("approval-preview").textContent = text(approval.preview); }
  const question = session.pending_question;
  show("question", Boolean(question));
  const questionKey = `${session.id}:${question?.call_id || ""}`;
  if ($("answer").dataset.question !== questionKey) { $("answer").value = ""; $("answer").dataset.question = questionKey; }
  if (question) {
    $("question-prompt").textContent = question.prompt;
    $("question-choices").replaceChildren(...(question.choices || []).map(choice => { const li = document.createElement("li"); li.textContent = text(choice); return li; }));
  }
  const queue = session.queue || [];
  show("queue-panel", queue.length > 0); $("queue-title").textContent = `等待执行的消息（${queue.length}）`;
  const queueSignature = JSON.stringify([session.id, queue]);
  if ($("queue").dataset.signature !== queueSignature) {
    $("queue").dataset.signature = queueSignature;
    $("queue").replaceChildren(...queue.map(item => {
    const li = document.createElement("li"); li.append(document.createTextNode(item.text));
    const button = document.createElement("button"); button.type = "button"; button.textContent = "移出队列";
    button.addEventListener("click", () => command("queue_remove", { request_id: item.request_id })); li.append(button); return li;
    }));
  }
  const ownUsage = Number.isFinite(session.usage?.total_tokens) ? `${session.usage.total_tokens.toLocaleString()} tokens` : "用量尚未记录";
  const budget = session.request_budget || {};
  const budgetNumber = key => Number.isFinite(budget[key]) ? budget[key].toLocaleString() : "未记录";
  $("usage").textContent = `${session.rounds || 0} 轮 · 当前会话：${ownUsage}`;
  if (Object.keys(budget).length) $("usage").textContent += `；整项任务（含子任务）已确认 ${budgetNumber("known_usage_tokens")} tokens，待结算或未知用量预留 ${budgetNumber("retained_tokens")}，历史保守基线 ${budgetNumber("baseline_tokens")}。任务统计已包含当前会话，请勿相加。`;
  if (session.last_error) fail(new Error(text(session.last_error)));
  if (!session.busy) $("progress").textContent = labels[session.status] || session.status;
}

async function refresh() {
  const epoch = state.epoch;
  const snapshot = await api("/state");
  if (epoch !== state.epoch) return;
  if (!state.selected && snapshot.sessions.length) state.selected = snapshot.sessions[0].id;
  renderSessions(snapshot);
  const selected = state.selected;
  if (selected) {
    const response = await api(`/sessions/${encodeURIComponent(selected)}`);
    if (epoch === state.epoch && selected === state.selected) renderSession(response.session);
  }
  await refreshSchedules();
}
async function selectSession(id) {
  state.selected = id; state.session = null;
  show("approval", false); show("question", false); show("composer", false);
  try { await refresh(); } catch (error) { fail(error); }
}

async function poll(epoch) {
  while (epoch === state.epoch && state.token) {
    try {
      const controller = new AbortController(); state.poll = controller;
      const result = await api(`/events?after=${state.version}&wait=20&server_id=${encodeURIComponent(state.server)}`, { signal: controller.signal });
      if (epoch !== state.epoch) return;
      state.server = result.server_id; state.version = result.version;
      if (result.reset || result.events.length) await refresh();
      $("connection").textContent = "已连接 · 自动同步";
      const progress = result.events.filter(event => event.type === "progress" && event.session_id === state.selected).at(-1);
      if (progress && state.session?.busy) $("progress").textContent = ({ model: "正在思考…", tool: "正在执行工具…", job_wait: "正在等待作业结果…", recovery: "正在检查并恢复任务…" })[progress.payload.kind] || "任务正在进行…";
    } catch (error) {
      if (epoch !== state.epoch) return;
      if (error.status === 401) { disconnect(); fail(new Error("访问令牌已失效，请重新输入令牌连接。")); return; }
      $("connection").textContent = "连接中断 · 正在重连";
      await new Promise(resolve => setTimeout(resolve, 2000));
    }
  }
}

async function command(operation, payload, sessionId = state.selected, savedRequest = null) {
  if (state.sending) return;
  if (state.pending && !savedRequest) { fail(new Error("上次提交结果尚未确认，请先点击‘核对并重试上次提交’。")); return null; }
  state.sending = true; clearError();
  $("workspace").setAttribute("aria-busy", "true");
  announce("正在提交操作…");
  const request = savedRequest || { request_id: crypto.randomUUID(), operation, payload, ...(sessionId ? { session_id: sessionId } : {}) };
  const epoch = state.epoch;
  state.pending = request;
  let receipt;
  try {
    receipt = await api("/commands", { method: "POST", body: JSON.stringify(request) });
    state.pending = null; show("retry", false);
  } catch (error) {
    if (error.status && error.status < 500) state.pending = null;
    show("retry", Boolean(state.pending) && Boolean(state.token));
    fail(state.pending ? new Error("尚未确认提交结果。请核对并重试上次提交，避免重复创建任务。") : error);
    return null;
  } finally { state.sending = false; $("workspace").setAttribute("aria-busy", "false"); }
  if (["failed", "interrupted"].includes(receipt.status)) { fail(new Error(receipt.error?.message || "操作结果未能确认，请检查当前会话及文件状态后再决定下一步。")); return null; }
  if (epoch !== state.epoch) return receipt;
  if (receipt.result?.session_id) state.selected = receipt.result.session_id;
  announce("操作已受理，结果将同步显示。");
  try { await refresh(); } catch (error) { fail(new Error("操作已受理，暂未刷新状态；连接恢复后会自动同步，请勿重复提交。")); }
  return receipt;
}

function disconnect() {
  state.epoch++; state.poll?.abort(); state.token = ""; state.session = null; state.selected = null;
  show("retry", false); $("token").value = ""; announce("");
  show("workspace", false); show("disconnect", false); show("login", true);
  $("connection").textContent = "已断开 · 服务中的任务继续运行"; $("token").focus();
}
$("login-form").addEventListener("submit", async event => {
  event.preventDefault(); clearError(); const button = event.submitter; button.disabled = true;
  state.token = $("token").value.trim(); const epoch = ++state.epoch;
  try {
    const snapshot = await api("/state"); state.server = snapshot.server_id; state.version = snapshot.version;
    show("login", false); show("workspace", true); show("disconnect", true); $("token").value = "";
    show("retry", Boolean(state.pending));
    await refresh(); $("main").focus(); poll(epoch);
    $("connection").textContent = "已连接 · 自动同步";
  } catch (error) { disconnect(); fail(error); }
  finally { button.disabled = false; }
});
$("disconnect").addEventListener("click", disconnect);
$("retry").addEventListener("click", () => { if (state.pending) command(null, null, null, state.pending); });
$("create-form").addEventListener("submit", async event => { event.preventDefault(); await command("create_session", { ...($("directory").value.trim() ? { workspace: $("directory").value.trim() } : {}), permission_mode: $("initial-permissions").value }, null); });
$("config-form").addEventListener("submit", event => { event.preventDefault(); command("configure", { provider: $("provider").value, model: $("model").value.trim() }, null); });
$("save-permissions").addEventListener("click", () => command("permissions", { mode: $("permissions").value }));
$("resume").addEventListener("click", () => command("resume", {}));
$("cancel").addEventListener("click", () => { if (state.session && confirm("取消当前任务？已经完成的文件改动会保留。")) command("cancel", { run_id: state.session.run_id }); });
for (const [id, approve] of [["approve", true], ["reject", false]]) $(id).addEventListener("click", () => {
  const session = state.session, pending = session?.pending_confirmation;
  if (pending) command("approve", { run_id: session.run_id, call_id: pending.call_id, digest: pending.digest, approve });
});
$("answer-form").addEventListener("submit", async event => {
  event.preventDefault(); const session = state.session, pending = session?.pending_question;
  if (pending && await command("answer", { run_id: session.run_id, call_id: pending.call_id, text: $("answer").value })) $("answer").value = "";
});
async function send(steering) {
  if (!$("message").reportValidity()) return;
  const draft = $("message").value, sessionId = state.selected;
  const receipt = await command(steering ? "steer" : "submit", { text: draft, ...(steering ? { run_id: state.session.run_id } : {}) });
  if (receipt && state.selected === sessionId && $("message").value === draft) $("message").value = "";
}
$("composer").addEventListener("submit", event => { event.preventDefault(); send(false); });
$("steer").addEventListener("click", () => send(true));
$("message").addEventListener("keydown", event => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing) { event.preventDefault(); send(false); } });
