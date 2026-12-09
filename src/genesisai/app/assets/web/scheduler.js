"use strict";

// 调度定义和执行状态来自宿主；网页仅展示、编辑并发送幂等指令。
const schedules = { editing: null, selected: null, signature: "" };
const scheduleLabels = { ...labels, disabled: "已暂停", ready: "等待触发", blocked: "需要核对", dispatching: "正在安排", queued: "排队中", unknown: "结果未知" };
function scheduleTime(value, timezone) {
  if (!value) return "无";
  try { return new Date(value).toLocaleString("zh-CN", { timeZone: timezone, hour12: false }); }
  catch { return value; }
}
function scheduleButton(label, callback, key) {
  const button = document.createElement("button"); button.type = "button"; button.textContent = label;
  button.dataset.scheduleAction = key; button.addEventListener("click", callback); return button;
}
function resetSchedule() {
  schedules.editing = null; $("schedule-form").reset();
  $("schedule-editor-title").textContent = "新建定时任务"; $("schedule-save").textContent = "创建定时任务";
  scheduleKind();
}
function scheduleKind() {
  const kind = $("schedule-kind").value;
  show("schedule-at-fields", kind !== "daily"); $("schedule-at").required = kind !== "daily";
  show("schedule-interval-fields", kind === "interval"); $("schedule-seconds").required = kind === "interval";
  show("schedule-daily-fields", kind === "daily"); $("schedule-time").required = kind === "daily";
}
async function refreshSchedules() {
  const epoch = state.epoch;
  const response = await api("/schedules");
  if (epoch !== state.epoch) return;
  const signature = JSON.stringify(response.schedules);
  if (signature !== schedules.signature) {
    schedules.signature = signature;
    const focusKey = document.activeElement?.dataset.scheduleAction;
    const rows = response.schedules.map(schedule => {
      const article = document.createElement("article"); article.className = "schedule-row";
      const heading = document.createElement("h3"); heading.textContent = schedule.name;
      const status = document.createElement("p"); status.textContent = `${scheduleLabels[schedule.status] || schedule.status} · 下次：${scheduleTime(schedule.next_at, schedule.timing.timezone)}（${schedule.timing.timezone}）`;
      const scope = document.createElement("p"); scope.className = "hint"; scope.textContent = `${schedule.scope.workspace} · ${schedule.scope.permission_mode === "auto" ? "自动模式（可访问宿主范围）" : "需要时询问"}`;
      const actions = document.createElement("div"); actions.className = "actions";
      actions.append(scheduleButton("查看执行记录", () => showSchedule(schedule.id).catch(fail), schedule.id + ":view"),
        scheduleButton(schedule.enabled ? "暂停规则" : "启用规则", () => command("schedule_enabled", {schedule_id:schedule.id, enabled:!schedule.enabled}, null), schedule.id + ":enabled"),
        scheduleButton("编辑规则", () => editSchedule(schedule), schedule.id + ":edit"));
      if (schedule.active_occurrence) actions.append(scheduleButton("取消本次执行", () => {
        if (confirm("取消这次执行？已完成的改动会保留；规则仍按当前启用状态运行。")) command("schedule_cancel", {schedule_id:schedule.id, occurrence_id:schedule.active_occurrence.id}, null);
      }, schedule.id + ":cancel"));
      article.append(heading, status, scope, actions);
      if (schedule.pending_count) { const pending = document.createElement("p"); pending.className = "hint"; pending.textContent = `当前执行尚未结束，期间的 ${schedule.pending_count} 次触发将合并处理。`; article.append(pending); }
      return article;
    });
    $("schedule-list").replaceChildren(...rows);
    if (!rows.length) $("schedule-list").textContent = "还没有定时任务。";
    if (focusKey) [...$("schedule-list").querySelectorAll("button")].find(button => button.dataset.scheduleAction === focusKey)?.focus();
  }
  if (schedules.selected && !response.schedules.some(schedule => schedule.id === schedules.selected)) {
    schedules.selected = null; show("schedule-detail", false);
  }
  if (schedules.selected) await showSchedule(schedules.selected);
}
function editSchedule(schedule) {
  schedules.editing = schedule.id;
  $("schedule-name").value = schedule.name; $("schedule-text").value = schedule.text;
  $("schedule-workspace").value = schedule.scope.workspace; $("schedule-permissions").value = schedule.scope.permission_mode;
  $("schedule-kind").value = schedule.timing.kind; $("schedule-timezone").value = schedule.timing.timezone;
  $("schedule-at").value = schedule.timing.at || schedule.timing.start_at || "";
  $("schedule-seconds").value = schedule.timing.seconds || 3600; $("schedule-time").value = schedule.timing.time || "09:00";
  $("schedule-enabled").checked = schedule.enabled; $("schedule-editor").open = true;
  $("schedule-editor-title").textContent = "编辑定时任务"; $("schedule-save").textContent = "保存规则";
  scheduleKind(); $("schedule-name").focus();
}
async function showSchedule(id) {
  schedules.selected = id;
  const epoch = state.epoch;
  const response = await api(`/schedules/${encodeURIComponent(id)}`);
  if (epoch !== state.epoch || schedules.selected !== id) return;
  show("schedule-detail", true); $("schedule-detail-title").textContent = `${response.schedule.name} · 最近执行记录`;
  const focused = document.activeElement?.dataset.scheduleAction;
  const rows = response.runs.map(run => {
    const article = document.createElement("article"); article.className = "schedule-row";
    const status = document.createElement("p"); status.textContent = `${scheduleLabels[run.status] || run.status} · ${scheduleTime(run.scheduled_at, response.schedule.timing.timezone)} · 合并省略 ${run.missed_count} 次`;
    const answer = document.createElement("p"); answer.className = "schedule-answer"; answer.textContent = run.error ? text(run.error) : run.answer || "尚无最终结果";
    const usage = document.createElement("p"); usage.className = "hint";
    usage.textContent = Number.isFinite(run.usage?.total_tokens) ? `本次会话用量：${run.usage.total_tokens.toLocaleString()} tokens` : "本次会话用量：尚未记录";
    article.append(status, answer, usage);
    if (run.session_id) article.append(scheduleButton("打开执行会话", () => selectSession(run.session_id), run.id + ":session"));
    return article;
  });
  $("schedule-runs").replaceChildren(...rows);
  if (!rows.length) $("schedule-runs").textContent = "尚未触发。";
  if (focused) [...$("schedule-runs").querySelectorAll("button")].find(button => button.dataset.scheduleAction === focused)?.focus();
}
function scheduleDefinition() {
  const kind = $("schedule-kind").value;
  const timing = {kind, timezone:$("schedule-timezone").value.trim()};
  if (kind === "once") timing.at = $("schedule-at").value.trim();
  if (kind === "interval") { timing.start_at = $("schedule-at").value.trim(); timing.seconds = Number($("schedule-seconds").value); }
  if (kind === "daily") timing.time = $("schedule-time").value;
  return {name:$("schedule-name").value.trim(), text:$("schedule-text").value.trim(),
    scope:{workspace:$("schedule-workspace").value.trim(),permission_mode:$("schedule-permissions").value}, timing, enabled:$("schedule-enabled").checked};
}
async function saveSchedule(event) {
  event.preventDefault();
  const definition = scheduleDefinition(), editing = schedules.editing, epoch = state.epoch;
  const receipt = await command(editing ? "schedule_update" : "schedule_create",
    editing ? {schedule_id:editing, definition} : definition, null);
  if (receipt && epoch === state.epoch) {
    // 请求期间新增的草稿或切换后的编辑内容必须保留。
    if (editing === schedules.editing && JSON.stringify(definition) === JSON.stringify(scheduleDefinition())) resetSchedule();
    announce("定时规则已保存，可在列表中核对下一次执行时间。");
  }
}
$("schedule-kind").addEventListener("change", scheduleKind);
$("schedule-reset").addEventListener("click", resetSchedule);
$("schedule-form").addEventListener("submit", saveSchedule);
