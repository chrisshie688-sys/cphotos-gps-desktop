const state = {
  offset: 0,
  limit: 50,
  total: 0,
  scanState: "idle",
  timer: null,
  complete: false,
  view: "inventory",
  matchOffset: 0,
  matchLimit: 24,
  matchTotal: 0,
  matchRunId: null,
  matchTimer: null,
  matchItems: [],
  writeBusy: false,
  workflow: "loading",
  previewReturnFocus: null,
  manualPageSize: 750,
  manualRenderChunk: 120,
  manualRenderCount: 0,
  manualTotal: 0,
  manualFolder: null,
  manualFolders: [],
  manualExpanded: new Set(),
  manualSelectionMode: "explicit",
  manualFolderSelection: null,
  manualItems: [],
  manualSelected: new Set(),
  manualKnown: new Map(),
  manualActiveId: null,
  manualPreviewId: null,
  manualLastIndex: null,
  manualLocation: null,
  manualBusy: false,
  manualLoadToken: 0,
  manualFolderLoadToken: 0,
  manualBatches: [],
  manualDraftSummary: { count: 0, batch_count: 0, queueable_count: 0, queueable_replace_existing_count: 0 },
  manualBatchTimer: null,
  manualWriteEnabled: false,
  manualWriterUrl: null,
  manualWriterStatus: null,
  manualQueueBlocker: null,
  manualHighlightBatchId: null,
};
const $ = (selector) => document.querySelector(selector);
const number = new Intl.NumberFormat("zh-TW");
const esc = (value) => String(value ?? "").replace(/[&<>'"]/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"})[char]);

async function api(path, options) {
  const response = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function toast(message) {
  const element = $("#toast");
  element.textContent = message;
  element.classList.remove("hidden");
  clearTimeout(toast.timeout);
  toast.timeout = setTimeout(() => element.classList.add("hidden"), 3500);
}

function badge(value, mode = "") { return `<span class="badge ${mode}">${esc(value)}</span>`; }
function statusLabel(value) {
  const labels = { indexed:["已索引","good"], pending:["待索引","warn"], excluded:["已排除",""], unsupported:["非媒體",""], unreadable:["無法讀取","bad"], missing:["已移除","bad"] };
  return badge(...(labels[value] || [value, ""]));
}

function renderRoots(roots, scan) {
  const busy = ["starting", "running", "cancelling"].includes(scan.state);
  $("#root-list").innerHTML = roots.map((root) => {
    const counts = root.counts || {};
    const active = busy && Number(scan.root_id) === Number(root.id);
    const disabled = busy ? "disabled" : "";
    const label = active ? "掃描中" : root.status === "complete" ? "重新掃描" : "開始建庫";
    return `<article class="root-card">
      <div class="root-title"><h3 title="${esc(root.label)}">${esc(root.label)}</h3><span class="root-role">${esc(root.role_hint)}</span></div>
      <div class="root-path" title="${esc(root.path)}">${esc(root.path)}</div>
      <div class="root-stats"><div><span>總檔案</span><strong>${number.format(root.files)}</strong></div><div><span>已索引</span><strong>${number.format(counts.indexed || 0)}</strong></div><div><span>GPS</span><strong>${number.format(root.gps)}</strong></div></div>
      <div class="root-footer"><span class="root-status ${esc(root.status)}">${esc({idle:"尚未掃描",scanning:"掃描中",complete:"已完成",cancelled:"可續跑",failed:"失敗"}[root.status] || root.status)}</span><button class="button ${root.status === "complete" ? "" : "primary"}" data-scan-root="${root.id}" ${disabled}>${label}</button></div>
    </article>`;
  }).join("");
  document.querySelectorAll("[data-scan-root]").forEach((button) => button.addEventListener("click", () => startScan(Number(button.dataset.scanRoot))));
}

function renderScan(scan) {
  state.scanState = scan.state || "idle";
  const busy = ["starting", "running", "cancelling"].includes(state.scanState);
  $("#scan-banner").classList.toggle("hidden", !busy);
  $("#cancel-scan").classList.toggle("hidden", !busy);
  $("#scan-all").disabled = busy;
  if (!busy) return;
  $("#scan-title").textContent = scan.root_label ? `正在掃描「${scan.root_label}」` : "正在準備掃描";
  $("#scan-detail").textContent = `${number.format(scan.enumerated || 0)} 已列舉・${number.format(scan.metadata || 0)} 已讀取・${number.format(scan.skipped_unchanged || 0)} 未變更${scan.queue_remaining ? `・後續 ${number.format(scan.queue_remaining)} 個來源` : ""}`;
}

function renderPhaseGate(complete) {
  state.complete = complete;
  const nav = $("#nav-matching");
  const button = $("#open-matching");
  nav.disabled = !complete;
  nav.classList.toggle("locked", !complete);
  const manualNav = $("#nav-manual");
  manualNav.disabled = !complete;
  manualNav.classList.toggle("locked", !complete);
  button.disabled = !complete;
  button.textContent = complete ? "進入配對預覽" : "尚未解鎖";
  button.classList.toggle("primary", complete);
  $("#matching-gate").classList.toggle("unlocked", complete);
}

async function loadStatus() {
  try {
    const data = await api("/api/status");
    const totals = data.inventory.totals;
    $("#metric-files").textContent = number.format(totals.files);
    $("#metric-indexed").textContent = `${number.format(totals.indexed)} 已索引・${number.format(totals.pending)} 待處理`;
    $("#metric-gps").textContent = number.format(totals.gps);
    $("#metric-screenshots").textContent = number.format(totals.screenshots);
    $("#metric-review").textContent = number.format(totals.screenshot_unknown + totals.unreadable);
    const complete = data.inventory.roots.length > 0 && data.inventory.roots.every((root) => root.status === "complete") && totals.pending === 0 && data.inventory.balanced;
    $("#db-health").innerHTML = `<span class="status-dot ${complete ? "good" : totals.unreadable ? "warn" : "neutral"}"></span><div><small>資料庫狀態</small><strong>${complete ? "完整，可進入下一步" : "建庫尚未完成"}</strong></div>`;
    renderPhaseGate(complete);
    renderScan(data.scan);
    renderRoots(data.inventory.roots, data.scan);
    scheduleStatus();
  } catch (error) { toast(error.message); scheduleStatus(); }
}

function scheduleStatus() {
  clearTimeout(state.timer);
  state.timer = setTimeout(async () => { await loadStatus(); if (["running", "complete", "complete_all", "failed", "cancelled"].includes(state.scanState)) await loadMedia(); }, ["starting", "running", "cancelling"].includes(state.scanState) ? 1800 : 8000);
}

async function startScan(rootId) {
  try { await api("/api/scan", { method: "POST", body: JSON.stringify({ root_id: rootId }) }); await loadStatus(); }
  catch (error) { toast(error.message); }
}
async function cancelScan() {
  try { await api("/api/scan/cancel", { method: "POST", body: "{}" }); toast("正在安全停止；已完成批次會保留"); await loadStatus(); }
  catch (error) { toast(error.message); }
}
async function scanAll() {
  try { await api("/api/scan/all", { method: "POST", body: "{}" }); await loadStatus(); }
  catch (error) { toast(error.message); }
}

async function loadMedia(reset = false) {
  if (reset) state.offset = 0;
  const params = new URLSearchParams({ limit: state.limit, offset: state.offset });
  const status = $("#status-filter").value;
  const query = $("#search-input").value.trim();
  if (status) params.set("status", status);
  if (query) params.set("q", query);
  try {
    const data = await api(`/api/media?${params}`);
    state.total = data.total;
    $("#media-count").textContent = data.total ? `${number.format(state.offset + 1)}–${number.format(Math.min(state.offset + state.limit, data.total))}／${number.format(data.total)}` : "0 筆";
    $("#prev-page").disabled = state.offset === 0;
    $("#next-page").disabled = state.offset + state.limit >= data.total;
    $("#media-body").innerHTML = data.items.length ? data.items.map((item) => `<tr>
      <td><div class="path-cell"><strong title="${esc(item.relative_path)}">${esc(item.relative_path)}</strong><small>${esc(item.root_label)}</small></div></td>
      <td>${esc(item.detected_file_type || "—")}</td><td>${esc([item.make,item.model].filter(Boolean).join(" ") || "—")}</td><td>${esc(item.capture_time_normalized || "—")}</td>
      <td>${item.has_gps ? badge("有","good") : badge("無","")}</td><td>${item.status !== "indexed" ? "—" : item.screenshot_state === "yes" ? badge("是","warn") : item.screenshot_state === "unknown" ? badge("待查核","warn") : "—"}</td><td>${statusLabel(item.status)}</td>
    </tr>`).join("") : '<tr><td colspan="7" class="empty">沒有符合的資料</td></tr>';
  } catch (error) { toast(error.message); }
}

function switchView(view) {
  if (["matching", "manual"].includes(view) && !state.complete) return;
  if (view !== "manual") clearTimeout(state.manualBatchTimer);
  state.view = view;
  $("#inventory-view").classList.toggle("hidden", view !== "inventory");
  $("#matching-view").classList.toggle("hidden", view !== "matching");
  $("#manual-view").classList.toggle("hidden", view !== "manual");
  document.querySelectorAll("[data-view]").forEach((button) => {
    const active = button.dataset.view === view;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  });
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  window.scrollTo({ top: 0, behavior: reducedMotion ? "auto" : "smooth" });
  if (view === "matching") loadMatchStatus(true);
  if (view === "manual") {
    $("#phase-label").textContent = "人工 GPS 草稿";
    setTone($("#phase-pill"), "neutral");
    $("#sidebar-status-title").textContent = "人工地圖草稿";
    $("#sidebar-status-caption").textContent = "草稿按批次保存；可一次排程全部，也可單獨管理。";
    setTone($("#sidebar-status-note"), "neutral");
    loadManualWorkspace();
    window.setTimeout(() => manualMap?.resize(), 0);
  }
  if (view === "inventory") loadMatchStatus(false);
}

function rate(value, total) {
  return total ? `${(value / total * 100).toFixed(1)}%` : "0%";
}

function renderCoverage(latest) {
  const coverage = latest?.coverage || {};
  const total = latest?.target_count || 0;
  for (const minutes of [60, 180, 360]) {
    const value = coverage[`within_${minutes}`] || 0;
    $(`#coverage-${minutes}`).textContent = latest ? number.format(value) : "—";
    $(`#coverage-${minutes}-rate`).textContent = latest ? `${rate(value, total)} 的相機 JPEG` : "尚未計算";
  }
  const sameDay = coverage.same_day || 0;
  $("#coverage-same-day").textContent = latest ? number.format(sameDay) : "—";
  $("#coverage-same-day-rate").textContent = latest ? `${rate(sameDay, total)} 的相機 JPEG` : "尚未計算";
}

function durationLabel(seconds) {
  if (seconds == null || !Number.isFinite(Number(seconds))) return "正在估算";
  const totalMinutes = Math.max(0, Math.ceil(Number(seconds) / 60));
  if (totalMinutes < 60) return `${number.format(totalMinutes)} 分鐘`;
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return minutes ? `${number.format(hours)} 小時 ${number.format(minutes)} 分` : `${number.format(hours)} 小時`;
}

function completionLabel(value) {
  if (!value) return "正在估算";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "正在估算";
  return new Intl.DateTimeFormat("zh-TW", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function deriveWorkflow(latest, writes, matchProgress, writeProgress, stale) {
  const writeBusy = ["starting", "running"].includes(writeProgress?.state);
  const matchBusy = ["starting", "running"].includes(matchProgress?.state);
  const run = writes?.latest;
  const currentRun = Boolean(latest && run && Number(run.match_run_id) === Number(latest.id));
  const persistentFailure = currentRun && (run.state === "completed_with_errors" || Number(run.failed_count || 0) > 0);
  const eligible = Number(latest?.eligible_write_count ?? latest?.suggested_count ?? 0);

  if (writeBusy) return "writing";
  if (writeProgress?.state === "failed" || persistentFailure) return "write_failed";
  if (currentRun && run.mode === "full" && run.state === "complete" && eligible === 0) return "complete";
  if (latest && Number(latest.suggested_count || 0) > 0 && eligible === 0 && Number(writes?.verified || 0) > 0) return "complete";
  if (!state.complete) return "inventory";
  if (matchBusy) return "matching";
  if (!latest) return "needs_match";
  if (stale) return "stale";
  if (!Number(latest.suggested_count || 0)) return "no_matches";
  return "ready";
}

function setTone(element, tone) {
  element.classList.remove("neutral", "ready", "running", "complete", "failed", "warn");
  element.classList.add(tone);
}

function renderWorkflow(workflow, latest, writes) {
  const suggested = Number(latest?.suggested_count || 0);
  const eligible = Number(latest?.eligible_write_count ?? suggested);
  const verified = Number(writes?.verified || 0);
  const failed = Number(writes?.failed || 0);
  const backups = Number(writes?.backups || 0);
  const copies = {
    inventory: ["資料庫待完成", "neutral", "先完成媒體資料庫", "完成所有來源掃描與對帳後，才會開放 GPS 配對。", "等待資料庫", "尚未進入配對作業", "資料庫尚未完成", "目前不會修改照片。"],
    matching: ["正在建立配對", "running", "正在計算同日最近位置", "系統正在建立配對建議；此時不會修改任何照片。", "配對進行中", "正在建立建議", "正在建立 GPS 配對", "照片仍保持原狀。"],
    needs_match: ["等待建立配對", "ready", "建立 GPS 配對", "資料庫已完成；下一步是建立同一天內最近的手機 GPS 建議。", "尚未建立配對", "可以開始計算", "尚未寫入照片", "先建立配對預覽，再決定是否寫入。"],
    stale: ["配對需要更新", "warn", "資料庫已經變更", "目前配對結果已過期，請重新建立後再決定是否寫入。", "配對已過期", "需要重新計算", "配對結果需要更新", "照片不會使用過期結果寫入。"],
    ready: ["等待寫入核准", "ready", "GPS 配對已完成", `找到 ${number.format(eligible)} 張尚無 GPS 的相機 JPEG；照片目前仍未修改。`, "等待明確核准", `${number.format(eligible)} 張可安全寫入`, `可寫入 ${number.format(eligible)} 張`, "只有按下開始並再次確認後，才會修改 JPEG。"],
    writing: ["正在安全寫入", "running", "正在寫入並逐張驗證", "每張 JPEG 都會暫存原檔、寫入 GPS、驗證影像資料，再清除暫存。", "寫入進行中", "請保持 NAS 運作", "GPS 寫入進行中", "發生任何錯誤會還原該張照片並停止。"],
    complete: ["全部完成", "complete", "GPS 寫入已完成", `${number.format(verified)} 張相機 JPEG 已驗證 GPS 與影像資料；${failed ? `${number.format(failed)} 張失敗。` : "沒有失敗。"}`, "作業已完成", `${number.format(verified)} 張成功・${number.format(failed)} 張失敗`, `全部完成：${number.format(verified)} 張`, backups ? `仍保留 ${number.format(backups)} 份暫存原檔，請檢查。` : "GPS 與影像資料已驗證；暫存原檔均已清除。"],
    write_failed: ["寫入已停止", "failed", "GPS 寫入遇到錯誤", "系統已停止後續處理；失敗照片會還原，請先檢查錯誤紀錄。", "需要處理", `${number.format(failed)} 張失敗`, "寫入已安全停止", backups ? `保留 ${number.format(backups)} 份暫存原檔供復原。` : "沒有遺留暫存原檔。"],
    no_matches: ["沒有可寫入照片", "neutral", "目前沒有同日 GPS 建議", "沒有尚待寫入且符合規則的相機 JPEG；照片保持不動。", "沒有待辦項目", "不需要寫入", "沒有可寫入照片", "需要時可回資料庫檢查新照片。"],
  };
  const [label, tone, title, description, healthLabel, healthText, noteTitle, noteCaption] = copies[workflow] || copies.inventory;
  state.workflow = workflow;
  $("#phase-label").textContent = label;
  setTone($("#phase-pill"), tone);
  $("#match-page-title").textContent = title;
  $("#match-page-description").textContent = description;
  $("#match-health").innerHTML = `<span class="status-dot ${tone === "failed" ? "bad" : tone === "warn" ? "warn" : tone === "complete" || tone === "ready" ? "good" : "neutral"}"></span><div><small>${esc(healthLabel)}</small><strong>${esc(healthText)}</strong></div>`;
  $("#result-strip-title").textContent = noteTitle;
  $("#write-status-caption").textContent = noteCaption;
  setTone($("#result-strip"), tone);
  $("#sidebar-status-title").textContent = label;
  $("#sidebar-status-caption").textContent = noteCaption;
  setTone($("#sidebar-status-note"), tone);
  $("#nav-inventory-state").textContent = state.complete ? "✓" : "1";
  $("#nav-matching-state").textContent = workflow === "complete" ? "✓" : workflow === "writing" || workflow === "matching" ? "…" : workflow === "write_failed" ? "!" : "2";

  const completed = workflow === "complete";
  $("#match-targets-label").textContent = completed ? "本次檢查 JPEG" : "相機 JPEG 目標";
  $("#match-targets-caption").textContent = completed ? "寫入前符合時間與排除規則" : "無 GPS、非截圖、具有時間";
  $("#match-suggested-label").textContent = completed ? "已成功寫入" : "同日建議";
  $("#match-outside-label").textContent = completed ? "保持不動" : "當日無 GPS";
  $("#match-outside-caption").textContent = completed ? "當日沒有 GPS 錨點，未修改" : "保持不動，不跨日借用位置";
  if (completed) $("#match-suggested").textContent = number.format(verified);

  const history = $("#match-history");
  if (history.dataset.workflow !== workflow) {
    history.open = workflow !== "complete";
    history.dataset.workflow = workflow;
  }
  $("#history-summary-count").textContent = latest ? `${number.format(suggested)} 筆` : "尚無紀錄";
  $("#history-summary-caption").textContent = completed ? "已完成批次使用的歷史配對依據" : "查看縮圖、時間差與 GPS 來源";
  $("#next-step-panel").classList.toggle("hidden", !completed);
}

function renderWriteProgress(progress, latest, writes, workflow) {
  const enabled = Boolean(progress?.enabled);
  const busy = ["starting", "running"].includes(progress?.state);
  const failed = workflow === "write_failed";
  const complete = workflow === "complete";
  const run = writes?.latest || {};
  const currentRun = Boolean(latest && run && Number(run.match_run_id) === Number(latest.id));
  const eligible = Number(latest?.eligible_write_count ?? latest?.suggested_count ?? 0);
  const total = complete ? Number(writes?.verified || 0) : Number(progress?.total || (currentRun ? run.planned_count : 0) || 0);
  const processed = complete ? total : Number(progress?.processed ?? (currentRun ? run.processed_count : 0) ?? 0);
  const percent = total ? Math.min(100, processed / total * 100) : 0;
  state.writeBusy = busy;
  const showPanel = enabled && ["ready", "writing", "complete", "write_failed"].includes(workflow);
  $("#write-panel").classList.toggle("hidden", !showPanel);
  if (!enabled) return;

  const button = $("#start-write");
  button.classList.toggle("hidden", !["ready", "writing"].includes(workflow));
  button.disabled = workflow !== "ready";
  button.textContent = workflow === "writing" ? "正在寫入…" : `開始寫入 ${number.format(eligible)} 張`;
  $("#write-panel-title").textContent = complete ? "寫入結果" : failed ? "寫入已停止" : "在 NAS 端批次寫入 GPS";
  $("#write-panel-description").textContent = complete
    ? "這次批次已完成逐張寫入與驗證；完成狀態不提供重複寫入按鈕。"
    : failed
      ? "後續照片已停止處理；請先查看錯誤並確認復原狀態。"
      : "逐張暫存原檔、寫入、驗證；成功立即清除暫存，失敗則還原並停止。";
  const showProgress = busy || failed || complete;
  $("#write-progress-panel").classList.toggle("hidden", !showProgress);
  $("#write-progress-panel").classList.toggle("failed", failed);
  $("#write-progress-panel").classList.toggle("complete", complete);
  if (!showProgress) return;

  $("#write-progress-title").textContent = failed ? "寫入已安全停止" : complete ? "全部 GPS 寫入完成" : progress.state === "starting" ? "正在建立安全寫入清單" : "正在逐張寫入與驗證";
  $("#write-progress-count").textContent = `${number.format(processed)}／${number.format(total)}`;
  $("#write-progress-bar").style.width = `${percent}%`;
  $("#write-progress-track").setAttribute("aria-valuenow", String(Math.round(percent)));
  $("#write-rate-label").textContent = complete ? "驗證成功" : "處理速度";
  $("#write-eta-label").textContent = complete ? "失敗" : "預估剩餘";
  $("#write-completion-label").textContent = complete ? "完成時間" : "預計完成";
  $("#write-current-label").textContent = complete ? "暫存備份" : "目前檔案";
  $("#write-rate").textContent = complete ? `${number.format(Number(writes?.verified || 0))} 張` : progress.rate_per_minute ? `${number.format(Math.round(progress.rate_per_minute))} 張／分鐘` : busy ? "正在估算" : "—";
  $("#write-eta").textContent = complete ? `${number.format(Number(writes?.failed || 0))} 張` : failed ? "已停止" : durationLabel(progress.eta_seconds);
  $("#write-completion").textContent = complete ? completionLabel(run.completed_at || progress.estimated_completion_at) : failed ? "—" : completionLabel(progress.estimated_completion_at);
  $("#write-current").textContent = failed ? String(progress.message || run.error || "請查看錯誤紀錄") : complete ? `${number.format(Number(writes?.backups || 0))} 個` : filename(progress.current || "正在準備");
  $("#write-current").title = String(progress.current || "");
}

async function loadMatchStatus(loadRows = false) {
  clearTimeout(state.matchTimer);
  try {
    const data = await api("/api/match/status");
    const progress = data.progress || { state: "idle" };
    const latest = data.latest;
    const writes = data.writes || { verified: 0, failed: 0, backups: 0, latest: null };
    const writeProgress = data.write_progress || { state: "idle", enabled: false };
    const stale = Boolean(latest?.stale);
    const busy = ["starting", "running"].includes(progress.state);
    const workflow = deriveWorkflow(latest, writes, progress, writeProgress, stale);
    renderWorkflow(workflow, latest, writes);
    renderWriteProgress(writeProgress, latest, writes, workflow);
    $("#match-targets").textContent = number.format(latest?.target_count ?? data.roles.targets);
    $("#match-anchors").textContent = number.format(latest?.anchor_count ?? data.roles.anchors);
    $("#match-suggested").textContent = latest ? number.format(latest.suggested_count) : "—";
    $("#match-outside").textContent = latest ? number.format(latest.unmatched_count ?? latest.outside_window_count) : "—";
    $("#match-window-caption").textContent = latest?.policy === "same_day_nearest" ? "只使用相同拍攝日期" : latest ? `前後 ${number.format(latest.window_seconds / 3600)} 小時` : "只使用相同拍攝日期";
    $("#match-banner").classList.toggle("hidden", !busy);
    const buildVisible = !["complete", "writing", "write_failed"].includes(workflow);
    $("#build-preview").classList.toggle("hidden", !buildVisible);
    $("#build-preview").disabled = busy || state.writeBusy;
    $("#build-preview").textContent = busy ? "正在建立…" : latest ? "重新建立配對" : "建立 GPS 配對";
    $("#open-inventory-from-match").classList.toggle("hidden", workflow !== "complete");
    $("#match-control-title").textContent = workflow === "complete" ? "本次配對摘要" : "建立同日最近位置預覽";
    $("#match-control-description").textContent = workflow === "complete"
      ? "以下數字是這次已完成批次所使用的配對依據；需要處理新照片時，先回資料庫重新掃描。"
      : "以相機 JPEG 為目標，先依本地拍攝日期分組，再從當天手機 GPS 時間軸找最近一筆。";
    if (busy) $("#match-progress-detail").textContent = progress.total ? `${number.format(progress.processed || 0)}／${number.format(progress.total)}` : "正在準備資料";
    const failed = progress.state === "failed";
    renderCoverage(latest);
    if (latest && (state.view === "matching" || loadRows) && (loadRows || state.matchRunId !== latest.id || progress.state === "complete")) {
      state.matchRunId = latest.id;
      state.matchOffset = 0;
      await loadMatches();
    }
    if (failed) toast(progress.message || "配對預覽建立失敗");
    if (busy || state.writeBusy) state.matchTimer = setTimeout(() => loadMatchStatus(true), 1200);
  } catch (error) { toast(error.message); }
}

async function buildPreview() {
  try {
    await api("/api/match/preview", { method: "POST", body: "{}" });
    toast("開始建立配對預覽；不會寫入照片");
    await loadMatchStatus(true);
  } catch (error) { toast(error.message); }
}

async function startWrite() {
  if (!state.matchRunId) return;
  const confirmed = window.confirm("將依照最新同日配對直接修改 NAS 上尚無 GPS 的 JPEG。每張照片都會先保留暫存原檔，驗證成功才清除；任何失敗都會停止。確定開始？");
  if (!confirmed) return;
  try {
    await api("/api/write/start", {
      method: "POST",
      body: JSON.stringify({
        match_run_id: state.matchRunId,
        confirmation: "WRITE_SAME_DAY_GPS",
      }),
    });
    toast("已開始 NAS 端 GPS 寫入；完成 10 張後顯示預估時間");
    await loadMatchStatus(true);
  } catch (error) { toast(error.message); }
}

function deltaLabel(seconds) {
  if (seconds == null) return "—";
  const minutes = Math.round(Number(seconds) / 60);
  if (minutes < 60) return `${number.format(minutes)} 分鐘`;
  const hours = minutes / 60;
  return `${hours.toFixed(hours < 10 ? 1 : 0)} 小時`;
}

function matchStateLabel(value) {
  const labels = { suggested:["同日建議","good"], no_same_day_anchor:["當日無 GPS","warn"], outside_window:["超過範圍","warn"], no_anchor:["無 GPS 錨點","bad"] };
  return badge(...(labels[value] || [value, ""]));
}

function filename(path) {
  if (!path) return "—";
  return String(path).split(/[\\/]/).pop() || String(path);
}

function thumbnailUrl(mediaId, variant = "grid") {
  return `/api/media/${encodeURIComponent(mediaId)}/thumbnail?variant=${variant}&v=4`;
}

function lazyImage(mediaId, alt, variant = "grid") {
  if (mediaId == null) return '<div class="thumb-missing"><span>沒有 GPS 錨點</span></div>';
  return `<img class="lazy-thumb" data-src="${thumbnailUrl(mediaId, variant)}" alt="${esc(alt)}" loading="lazy" decoding="async" />`;
}

let thumbnailObserver;
function observeThumbnails(root = document, reset = true) {
  if (reset && thumbnailObserver) thumbnailObserver.disconnect();
  const images = root.querySelectorAll("img[data-src]");
  if (!("IntersectionObserver" in window)) {
    images.forEach((image) => { image.src = image.dataset.src; image.removeAttribute("data-src"); });
    return;
  }
  if (!thumbnailObserver || reset) {
    thumbnailObserver = new IntersectionObserver((entries, observer) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        const image = entry.target;
        if (!image.dataset.src) return;
        image.addEventListener("load", () => image.classList.add("loaded"), { once: true });
        image.src = image.dataset.src;
        image.removeAttribute("data-src");
        observer.unobserve(image);
      });
    }, { rootMargin: "320px 0px" });
  }
  images.forEach((image) => thumbnailObserver.observe(image));
}

function renderMatchGallery(items) {
  const gallery = $("#match-gallery");
  if (!items.length) {
    gallery.innerHTML = '<div class="gallery-empty">沒有符合的配對建議</div>';
    return;
  }
  gallery.innerHTML = items.map((item) => {
    const targetName = filename(item.target_path);
    const anchorName = filename(item.anchor_path);
    const coordinates = item.latitude == null ? "尚無位置" : `${Number(item.latitude).toFixed(5)}, ${Number(item.longitude).toFixed(5)}`;
    const anchorType = item.anchor_kind === "video" ? "手機影片" : "手機照片";
    return `<article class="match-card" data-match-id="${Number(item.id)}" role="button" tabindex="0" aria-label="查看 ${esc(targetName)} 與 ${esc(anchorName)} 的配對比較">
      <div class="compare-thumbs">
        <div class="thumb-frame target-thumb">${lazyImage(item.target_media_id, `${targetName} 相機照片縮圖`)}<span>相機 JPEG</span></div>
        <div class="thumb-frame anchor-thumb">${lazyImage(item.anchor_media_id, `${anchorName} ${anchorType}縮圖`)}<span>${esc(anchorType)}</span></div>
      </div>
      <div class="match-card-body">
        <div class="match-card-title"><strong title="${esc(item.target_path)}">${esc(targetName)}</strong>${matchStateLabel(item.state)}</div>
        <div class="match-card-meta"><span>${esc(item.target_time || "時間不明")}</span><b aria-label="相差時間">± ${esc(deltaLabel(item.delta_seconds))}</b></div>
        <div class="anchor-line" title="${esc(item.anchor_path || "")}"><span>GPS 來源</span><strong>${esc(anchorName)}</strong></div>
        <div class="gps-line"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2a7 7 0 0 0-7 7c0 5.25 7 13 7 13s7-7.75 7-13a7 7 0 0 0-7-7Zm0 4.5A2.5 2.5 0 1 1 9.5 9 2.5 2.5 0 0 1 12 6.5Z" /></svg><span>${esc(coordinates)}</span></div>
      </div>
    </article>`;
  }).join("");
  gallery.querySelectorAll("[data-match-id]").forEach((card) => {
    card.addEventListener("click", () => openPreview(Number(card.dataset.matchId), card));
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        openPreview(Number(card.dataset.matchId), card);
      }
    });
  });
  observeThumbnails();
}

function openPreview(matchId, trigger) {
  const item = state.matchItems.find((candidate) => Number(candidate.id) === Number(matchId));
  if (!item) return;
  state.previewReturnFocus = trigger;
  const targetName = filename(item.target_path);
  const anchorName = filename(item.anchor_path);
  $("#preview-modal-title").textContent = `${targetName} ↔ ${anchorName}`;
  $("#detail-target-name").textContent = targetName;
  $("#detail-target-time").textContent = item.target_time || "時間不明";
  $("#detail-target-path").textContent = item.target_path || "—";
  $("#detail-anchor-name").textContent = anchorName;
  $("#detail-anchor-time").textContent = item.anchor_time || "時間不明";
  $("#detail-anchor-path").textContent = item.anchor_path || "—";
  $("#detail-delta").textContent = deltaLabel(item.delta_seconds);
  $("#detail-gps").textContent = item.latitude == null ? "尚無位置" : `${Number(item.latitude).toFixed(6)}, ${Number(item.longitude).toFixed(6)}`;
  const targetImage = $("#detail-target-image");
  const anchorImage = $("#detail-anchor-image");
  targetImage.src = thumbnailUrl(item.target_media_id, "detail");
  targetImage.alt = `${targetName} 相機 JPEG 大圖預覽`;
  if (item.anchor_media_id != null) {
    anchorImage.src = thumbnailUrl(item.anchor_media_id, "detail");
    anchorImage.alt = `${anchorName} GPS 錨點大圖預覽`;
  } else {
    anchorImage.removeAttribute("src");
    anchorImage.alt = "沒有 GPS 錨點";
  }
  $("#preview-modal").classList.remove("hidden");
  document.body.classList.add("modal-open");
  $("#close-preview").focus();
}

function closePreview() {
  const modal = $("#preview-modal");
  if (modal.classList.contains("hidden")) return;
  modal.classList.add("hidden");
  document.body.classList.remove("modal-open");
  $("#detail-target-image").removeAttribute("src");
  $("#detail-anchor-image").removeAttribute("src");
  state.previewReturnFocus?.focus();
  state.previewReturnFocus = null;
}

async function loadMatches(reset = false) {
  if (!state.matchRunId) return;
  if (reset) state.matchOffset = 0;
  const params = new URLSearchParams({ run_id: state.matchRunId, limit: state.matchLimit, offset: state.matchOffset });
  const filter = $("#match-state-filter").value;
  const query = $("#match-search-input").value.trim();
  if (filter) params.set("state", filter);
  if (query) params.set("q", query);
  try {
    const data = await api(`/api/matches?${params}`);
    state.matchTotal = data.total;
    state.matchItems = data.items;
    $("#match-count").textContent = data.total ? `${number.format(state.matchOffset + 1)}–${number.format(Math.min(state.matchOffset + state.matchLimit, data.total))}／${number.format(data.total)}` : "0 筆";
    $("#match-prev-page").disabled = state.matchOffset === 0;
    $("#match-next-page").disabled = state.matchOffset + state.matchLimit >= data.total;
    renderMatchGallery(data.items);
    $("#match-body").innerHTML = data.items.length ? data.items.map((item) => `<tr>
      <td><div class="path-cell"><strong title="${esc(item.target_path)}">${esc(item.target_path)}</strong><small>${esc([item.target_make,item.target_model].filter(Boolean).join(" ") || "相機 JPEG")}</small></div></td>
      <td>${esc(item.target_time || "—")}</td>
      <td><div class="path-cell"><strong title="${esc(item.anchor_path || "")}">${esc(item.anchor_path || "—")}</strong><small>${item.anchor_path ? esc(`${item.anchor_kind === "video" ? "影片" : "照片"}・${[item.anchor_make,item.anchor_model].filter(Boolean).join(" ") || "手機備份"}`) : ""}</small></div></td>
      <td>${esc(deltaLabel(item.delta_seconds))}</td>
      <td>${item.latitude == null ? "—" : `<span class="coordinate">${Number(item.latitude).toFixed(5)}, ${Number(item.longitude).toFixed(5)}</span>`}</td>
      <td>${matchStateLabel(item.state)}</td>
    </tr>`).join("") : '<tr><td colspan="6" class="empty">沒有符合的配對建議</td></tr>';
  } catch (error) { toast(error.message); }
}

class LightweightMapPicker {
  constructor(element, onChange) {
    this.element = element;
    this.tiles = element.querySelector(".map-tiles");
    this.marker = element.querySelector(".map-marker");
    this.onChange = onChange;
    this.center = { latitude: 23.72, longitude: 120.96 };
    this.position = null;
    this.zoom = 7;
    this.pointer = null;
    const [zoomIn, zoomOut] = element.querySelectorAll(".map-controls button");
    zoomIn.addEventListener("click", (event) => { event.stopPropagation(); this.setZoom(this.zoom + 1); });
    zoomOut.addEventListener("click", (event) => { event.stopPropagation(); this.setZoom(this.zoom - 1); });
    element.addEventListener("pointerdown", (event) => this.startPan(event));
    element.addEventListener("pointermove", (event) => this.movePan(event));
    element.addEventListener("pointerup", (event) => this.endPan(event));
    element.addEventListener("pointercancel", () => this.cancelPan());
    this.marker.addEventListener("pointerdown", (event) => this.startMarkerDrag(event));
    window.addEventListener("resize", () => this.resize());
    this.render();
  }

  worldSize() { return 256 * 2 ** this.zoom; }
  project(latitude, longitude) {
    const size = this.worldSize();
    const lat = Math.max(-85.05112878, Math.min(85.05112878, Number(latitude)));
    const sin = Math.sin(lat * Math.PI / 180);
    return {
      x: (Number(longitude) + 180) / 360 * size,
      y: (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * size,
    };
  }

  unproject(x, y) {
    const size = this.worldSize();
    const longitude = x / size * 360 - 180;
    const n = Math.PI - 2 * Math.PI * y / size;
    const latitude = 180 / Math.PI * Math.atan(Math.sinh(n));
    return { latitude, longitude: ((longitude + 540) % 360) - 180 };
  }

  pointToCoordinate(clientX, clientY) {
    const rect = this.element.getBoundingClientRect();
    const center = this.project(this.center.latitude, this.center.longitude);
    return this.unproject(
      center.x + clientX - rect.left - rect.width / 2,
      center.y + clientY - rect.top - rect.height / 2,
    );
  }

  setZoom(value) {
    this.zoom = Math.max(2, Math.min(19, value));
    this.render();
  }

  setPosition(latitude, longitude, center = true) {
    this.position = { latitude: Number(latitude), longitude: Number(longitude) };
    if (center) this.center = { ...this.position };
    if (center && this.zoom < 14) this.zoom = 14;
    this.marker.classList.remove("hidden");
    this.render();
  }

  clearPosition() {
    this.position = null;
    this.marker.classList.add("hidden");
    this.render();
  }

  startPan(event) {
    if (event.target.closest(".map-controls, .map-attribution, .map-marker")) return;
    const center = this.project(this.center.latitude, this.center.longitude);
    this.pointer = { id: event.pointerId, x: event.clientX, y: event.clientY, center, moved: false, marker: false };
    this.element.setPointerCapture(event.pointerId);
    this.element.classList.add("dragging");
  }

  movePan(event) {
    if (!this.pointer || this.pointer.id !== event.pointerId || this.pointer.marker) return;
    const dx = event.clientX - this.pointer.x;
    const dy = event.clientY - this.pointer.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) this.pointer.moved = true;
    if (!this.pointer.moved) return;
    this.center = this.unproject(this.pointer.center.x - dx, this.pointer.center.y - dy);
    this.render();
  }

  endPan(event) {
    if (!this.pointer || this.pointer.id !== event.pointerId || this.pointer.marker) return;
    const moved = this.pointer.moved;
    this.cancelPan();
    if (!moved) {
      const value = this.pointToCoordinate(event.clientX, event.clientY);
      this.setPosition(value.latitude, value.longitude, false);
      this.onChange(value.latitude, value.longitude, "地圖標記");
    }
  }

  cancelPan() {
    this.pointer = null;
    this.element.classList.remove("dragging");
  }

  startMarkerDrag(event) {
    event.preventDefault();
    event.stopPropagation();
    this.pointer = { id: event.pointerId, marker: true };
    this.marker.setPointerCapture(event.pointerId);
    const move = (moveEvent) => {
      if (!this.pointer || moveEvent.pointerId !== this.pointer.id) return;
      const value = this.pointToCoordinate(moveEvent.clientX, moveEvent.clientY);
      this.position = value;
      this.renderMarker();
      this.onChange(value.latitude, value.longitude, "拖曳地圖標記");
    };
    const finish = () => {
      this.pointer = null;
      this.marker.removeEventListener("pointermove", move);
      this.marker.removeEventListener("pointerup", finish);
      this.marker.removeEventListener("pointercancel", finish);
    };
    this.marker.addEventListener("pointermove", move);
    this.marker.addEventListener("pointerup", finish);
    this.marker.addEventListener("pointercancel", finish);
  }

  resize() { this.render(); }

  render() {
    const width = this.element.clientWidth;
    const height = this.element.clientHeight;
    if (!width || !height) return;
    const size = this.worldSize();
    const tileCount = 2 ** this.zoom;
    const center = this.project(this.center.latitude, this.center.longitude);
    const left = center.x - width / 2;
    const top = center.y - height / 2;
    const minX = Math.floor(left / 256);
    const maxX = Math.floor((left + width) / 256);
    const minY = Math.max(0, Math.floor(top / 256));
    const maxY = Math.min(tileCount - 1, Math.floor((top + height) / 256));
    const fragment = document.createDocumentFragment();
    for (let y = minY; y <= maxY; y += 1) {
      for (let x = minX; x <= maxX; x += 1) {
        const wrappedX = ((x % tileCount) + tileCount) % tileCount;
        const image = document.createElement("img");
        image.className = "map-tile";
        image.alt = "";
        image.draggable = false;
        image.src = `https://tile.openstreetmap.org/${this.zoom}/${wrappedX}/${y}.png`;
        image.style.left = `${x * 256 - left}px`;
        image.style.top = `${y * 256 - top}px`;
        fragment.appendChild(image);
      }
    }
    this.tiles.replaceChildren(fragment);
    this.renderMarker(center, size);
  }

  renderMarker(center = this.project(this.center.latitude, this.center.longitude), size = this.worldSize()) {
    if (!this.position) return;
    const width = this.element.clientWidth;
    const height = this.element.clientHeight;
    const point = this.project(this.position.latitude, this.position.longitude);
    let dx = point.x - center.x;
    if (dx > size / 2) dx -= size;
    if (dx < -size / 2) dx += size;
    this.marker.style.left = `${width / 2 + dx}px`;
    this.marker.style.top = `${height / 2 + point.y - center.y}px`;
  }
}

let manualMap;

function itemCoordinates(item) {
  if (!item) return null;
  if (item.draft_latitude != null && item.draft_longitude != null) {
    return { latitude: Number(item.draft_latitude), longitude: Number(item.draft_longitude), draft: true };
  }
  if (item.has_gps && item.latitude != null && item.longitude != null) {
    return { latitude: Number(item.latitude), longitude: Number(item.longitude), draft: false };
  }
  return null;
}

function setManualLocation(latitude, longitude, sourceLabel, options = {}) {
  const lat = Number(latitude);
  const lng = Number(longitude);
  if (!Number.isFinite(lat) || !Number.isFinite(lng) || lat < -90 || lat > 90 || lng < -180 || lng > 180) {
    toast("請輸入有效的 GPS 經緯度");
    return;
  }
  const locationLabel = String(options.locationLabel || sourceLabel || "地圖選點").trim() || "地圖選點";
  state.manualLocation = {
    latitude: lat,
    longitude: lng,
    sourceKind: options.sourceKind || "coordinates",
    sourceMediaId: options.sourceMediaId ?? null,
    label: locationLabel,
    detail: String(options.locationDetail || "").trim(),
    sourceLabel: String(sourceLabel || "").trim(),
  };
  if (options.updateMap !== false) manualMap?.setPosition(lat, lng, options.center !== false);
  updateManualControls();
}

function clearManualLocation() {
  state.manualLocation = null;
  const active = state.manualKnown.get(Number(state.manualActiveId));
  const coordinates = itemCoordinates(active);
  if (coordinates) {
    manualMap?.setPosition(coordinates.latitude, coordinates.longitude, true);
  } else {
    manualMap?.clearPosition();
  }
  updateManualControls();
}

function manualFolderName(path) {
  if (!path || path === ".") return "相片根目錄";
  return String(path).split("/").filter(Boolean).pop() || String(path);
}

function manualBatchState(batch) {
  const states = {
    draft: ["草稿待排程", "draft"],
    queued: ["已排程", "queued"],
    running: ["寫入中", "running"],
    complete: ["已完成", "complete"],
    failed: ["失敗・佇列已停止", "failed"],
    transferred: ["已移交 NAS 寫入", "complete"],
    cancelled: ["已取消", "muted"],
    superseded: ["已被新草稿取代", "muted"],
    cleared: ["草稿已清除", "muted"],
  };
  return states[batch.state] || [String(batch.state), "muted"];
}

function manualBatchDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-TW", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function renderManualBatches(payload) {
  const batches = payload.items || [];
  state.manualBatches = batches;
  state.manualWriteEnabled = Boolean(payload.write_enabled);
  state.manualWriterUrl = payload.writer_url || null;
  state.manualWriterStatus = payload.writer_status || null;
  state.manualQueueBlocker = payload.queue_blocker || null;
  state.manualDraftSummary = payload.drafts || { count: 0, batch_count: 0, queueable_count: 0, queueable_replace_existing_count: 0 };
  const writerConnected = state.manualWriteEnabled || state.manualWriterStatus?.state === "connected";
  const writerReady = state.manualWriteEnabled || Boolean(state.manualWriterStatus?.write_enabled);
  const queuePaused = Boolean(state.manualQueueBlocker);
  const blockerId = queuePaused ? Number(state.manualQueueBlocker.id) : null;
  const draftBatches = batches.filter((batch) => batch.state === "draft" && Number(batch.draft_count || 0));
  const draftPhotos = Number(payload.drafts?.queueable_count ?? draftBatches.reduce((total, batch) => total + Number(batch.draft_count || 0), 0));
  const draftBatchCount = Number(payload.drafts?.batch_count ?? draftBatches.length);
  const activeBatches = batches.filter((batch) => ["queued", "running"].includes(batch.state));
  const failedBatches = batches.filter((batch) => batch.state === "failed");
  const summaryParts = [];
  if (draftBatchCount) summaryParts.push(`${number.format(draftBatchCount)} 批待寫入・${number.format(draftPhotos)} 張`);
  if (activeBatches.length) summaryParts.push(`${number.format(activeBatches.length)} 批執行中`);
  if (failedBatches.length) summaryParts.push(`${number.format(failedBatches.length)} 批失敗待處理`);
  if (!summaryParts.length) summaryParts.push("目前沒有待寫入草稿");
  $("#manual-batch-summary-text").textContent = summaryParts.join("・");
  if (activeBatches.length || failedBatches.length) $("#manual-batch-panel").open = true;
  const environment = $("#manual-write-environment");
  environment.textContent = !state.manualWriteEnabled
    ? writerReady
      ? "NAS 寫入器・已連線"
      : writerConnected
        ? "NAS 寫入器・未開放寫入"
        : "NAS 寫入器・無法連線"
    : queuePaused
      ? "NAS 寫入端・佇列已停止"
      : "NAS 寫入端・可排程";
  environment.classList.toggle("enabled", writerReady && !queuePaused);
  environment.classList.toggle("blocked", queuePaused || (!state.manualWriteEnabled && !writerReady));
  const scheduleAll = $("#schedule-all-manual");
  const allRemoteDraftsVisible = state.manualWriteEnabled || draftBatches.length === draftBatchCount;
  const canScheduleAll = draftBatchCount > 0 && !queuePaused && allRemoteDraftsVisible && (state.manualWriteEnabled || writerReady);
  scheduleAll.disabled = !canScheduleAll;
  scheduleAll.textContent = draftBatchCount
    ? `排程全部 ${number.format(draftBatchCount)} 批・${number.format(draftPhotos)} 張`
    : "目前沒有草稿";
  $("#manual-execution-title").textContent = !state.manualWriteEnabled
    ? writerReady
      ? "NAS 寫入器已就緒"
      : "NAS 寫入器目前無法接收排程"
    : queuePaused
      ? `寫入佇列因批次 #${blockerId} 失敗而停止`
      : draftBatchCount
        ? "可一次將全部草稿加入安全寫入佇列"
        : "目前沒有待寫入草稿";
  $("#manual-execution-caption").textContent = !state.manualWriteEnabled
    ? writerReady
      ? "按一次即可依批次順序傳送；遇到失敗會停止後續佇列。"
      : "草稿仍安全保留在本機；NAS 恢復連線前不會修改任何照片。"
    : queuePaused
      ? "先檢查並關閉失敗批次，後續草稿才可繼續排程。"
      : "送出前會確認總張數；仍可在下方單獨管理每一批。";
  const target = $("#manual-batch-list");
  if (!batches.length) {
    target.innerHTML = '<div class="batch-empty"><strong>目前沒有草稿批次</strong><span>選取照片並套用位置後，會在這裡出現一個可獨立排程的批次。</span></div>';
    return;
  }
  target.innerHTML = batches.map((batch) => {
    const remoteBatch = batch.state === "transferred" && batch.remote_batch ? batch.remote_batch : null;
    const effectiveBatch = remoteBatch || batch;
    let [statusLabel, tone] = manualBatchState(effectiveBatch);
    if (remoteBatch) statusLabel = `NAS・${statusLabel}`;
    if (queuePaused && batch.state === "queued") statusLabel = "已排程・因失敗暫停";
    const planned = Number(effectiveBatch.planned_count || batch.planned_count || 0);
    const draftCount = Number(batch.draft_count || 0);
    const processed = Number(effectiveBatch.processed_count || 0);
    const verified = Number(effectiveBatch.verified_count || 0);
    const failed = Number(effectiveBatch.failed_count || 0);
    const replaceCount = Number(batch.replace_existing_count || 0);
    const backupCount = Number(effectiveBatch.backup_count || 0);
    const percent = planned ? Math.min(100, processed / planned * 100) : 0;
    const coordinate = batch.latitude != null && batch.longitude != null
      ? `${Number(batch.latitude).toFixed(5)}, ${Number(batch.longitude).toFixed(5)}`
      : "座標已封存在批次內";
    const locationName = String(batch.location_label || "").trim();
    const scope = batch.folder_path
      ? `整個資料夾・${manualFolderName(batch.folder_path)}`
      : `${number.format(batch.state === "draft" ? draftCount : planned)} 張所選照片`;
    let detail = `建立 ${manualBatchDate(batch.created_at)}・${locationName ? `${esc(locationName)}・` : ""}${coordinate}`;
    if (batch.state === "queued") detail = queuePaused
      ? `排程 ${manualBatchDate(batch.queued_at)}・後續佇列未執行`
      : `排程 ${manualBatchDate(batch.queued_at)}・等待前一批完成`;
    if (batch.state === "running") detail = `${number.format(processed)}／${number.format(planned)} 已處理`;
    if (batch.state === "complete") detail = backupCount
      ? `${number.format(verified)} 張已寫入並驗證・仍保留 ${number.format(backupCount)} 份暫存原檔待檢查`
      : `${number.format(verified)} 張已寫入並驗證・完成 ${manualBatchDate(batch.completed_at)}`;
    if (batch.state === "failed") detail = `${number.format(verified)} 張完成・${number.format(failed)} 張失敗；${esc(batch.error || "後續批次未執行")}`;
    if (batch.state === "transferred" && !remoteBatch) detail = `已移交至 NAS 批次 #${number.format(Number(batch.remote_batch_id || 0))}・等待讀取狀態`;
    if (remoteBatch?.state === "queued") detail = `NAS 批次 #${number.format(Number(batch.remote_batch_id || 0))}・等待前一批完成`;
    if (remoteBatch?.state === "running") detail = `NAS 批次 #${number.format(Number(batch.remote_batch_id || 0))}・${number.format(processed)}／${number.format(planned)} 已處理`;
    if (remoteBatch?.state === "complete") detail = `NAS 批次 #${number.format(Number(batch.remote_batch_id || 0))}・${number.format(verified)} 張已寫入並驗證`;
    if (remoteBatch?.state === "failed") detail = `NAS 批次 #${number.format(Number(batch.remote_batch_id || 0))}・${number.format(verified)} 張完成、${number.format(failed)} 張失敗；${esc(remoteBatch.error || "後續批次未執行")}`;
    if (["superseded", "cleared", "cancelled"].includes(batch.state)) detail = `此批不會寫入・${manualBatchDate(batch.completed_at)}`;
    const active = ["queued", "running", "complete", "failed"].includes(effectiveBatch.state);
    const progress = active ? `<div class="batch-progress"><span style="width:${percent}%"></span></div>` : "";
    let action = "";
    if (batch.state === "draft" && draftCount) {
      const canSchedule = state.manualWriteEnabled && !queuePaused;
      const canHandoff = !state.manualWriteEnabled && writerReady && Boolean(state.manualWriterUrl);
      const buttonLabel = !state.manualWriteEnabled
        ? canHandoff ? "傳送並排程寫入本批" : "NAS 寫入器目前不可用"
        : queuePaused
          ? `先處理失敗批次 #${blockerId}`
          : "排程寫入本批";
      const actionAttribute = canSchedule
        ? `data-schedule-manual="${Number(batch.id)}"`
        : canHandoff ? `data-handoff-manual="${Number(batch.id)}"` : "disabled";
      action = `<button class="button ${canSchedule || canHandoff ? "write-action" : ""}" ${actionAttribute}>${buttonLabel}</button><button class="button danger" data-discard-manual="${Number(batch.id)}">刪除草稿</button>`;
    } else if (batch.state === "queued") action = `<span class="batch-action-note">${queuePaused ? "佇列已暫停" : "等待寫入"}</span><button class="button danger" data-discard-manual="${Number(batch.id)}">取消排程</button>`;
    else if (batch.state === "running") action = '<span class="batch-action-note running">正在逐張驗證</span>';
    else if (batch.state === "complete") action = '<span class="batch-action-note complete">不會再次寫入</span>';
    else if (batch.state === "failed") action = `<button class="button write-action" data-retry-manual="${Number(batch.id)}">重新讀取並繼續</button><button class="button danger" data-discard-manual="${Number(batch.id)}">關閉失敗批次</button>`;
    else if (remoteBatch?.state === "failed") action = `<button class="button write-action" data-retry-manual="${Number(batch.id)}">重新讀取並繼續</button>`;
    return `<article class="manual-batch ${tone} ${Number(batch.id) === Number(state.manualHighlightBatchId) ? "highlight" : ""}">
      <div class="batch-number"><span>批次</span><strong>#${number.format(Number(batch.id))}</strong></div>
      <div class="batch-main"><div class="batch-title"><strong>${esc(scope)}</strong><span class="batch-status ${tone}">${esc(statusLabel)}</span></div><p>${detail}</p>${replaceCount ? `<small>包含 ${number.format(replaceCount)} 張既有 GPS 改寫</small>` : ""}${progress}</div>
      <div class="batch-action">${action}</div>
    </article>`;
  }).join("");
  target.querySelectorAll("[data-schedule-manual]").forEach((button) => button.addEventListener("click", () => scheduleManualBatch(Number(button.dataset.scheduleManual))));
  target.querySelectorAll("[data-handoff-manual]").forEach((button) => button.addEventListener("click", () => handoffManualBatch(Number(button.dataset.handoffManual))));
  target.querySelectorAll("[data-retry-manual]").forEach((button) => button.addEventListener("click", () => retryManualBatch(Number(button.dataset.retryManual))));
  target.querySelectorAll("[data-discard-manual]").forEach((button) => button.addEventListener("click", () => discardManualBatch(Number(button.dataset.discardManual))));
  state.manualHighlightBatchId = null;
}

async function loadManualBatches() {
  clearTimeout(state.manualBatchTimer);
  try {
    const payload = await api("/api/manual/batches?limit=100");
    renderManualBatches(payload);
    const active = payload.items.some((batch) => ["queued", "running"].includes(batch.remote_batch?.state || batch.state));
    if (state.view === "manual") {
      state.manualBatchTimer = setTimeout(loadManualBatches, active ? 1200 : 8000);
    }
  } catch (error) {
    toast(error.message);
    if (state.view === "manual") state.manualBatchTimer = setTimeout(loadManualBatches, 8000);
  }
}

async function handoffManualBatch(batchId) {
  const batch = state.manualBatches.find((item) => Number(item.id) === Number(batchId));
  if (!batch || batch.state !== "draft" || !state.manualWriterUrl) return;
  const count = Number(batch.draft_count || batch.planned_count || 0);
  const replaceCount = Number(batch.replace_existing_count || 0);
  const locationName = batch.location_label ? `位置「${batch.location_label}」` : "批次內的位置";
  const warning = replaceCount ? `NAS 將依照片目前狀態重新檢查，其中可能包含 ${number.format(replaceCount)} 張既有 GPS 改寫。\n` : "";
  if (!window.confirm(`將人工 GPS 批次 #${batchId} 的 ${number.format(count)} 張草稿（${locationName}）傳送到 NAS，並立即加入寫入佇列？\n\n${warning}NAS 會逐張暫存原檔、寫入 GPS 並驗證；成功才刪除暫存，失敗會還原該張並停止後續批次。\n\n傳送成功後，本機草稿會標記為「已移交」，不會再次排程。`)) return;
  const button = document.querySelector(`[data-handoff-manual="${batchId}"]`);
  const originalLabel = button?.textContent;
  if (button) {
    button.disabled = true;
    button.textContent = "正在傳送 NAS…";
  }
  try {
    const result = await api(`/api/manual/batches/${batchId}/handoff`, {
      method: "POST",
      body: JSON.stringify({ confirmation: "HANDOFF_AND_QUEUE_MANUAL_GPS_BATCH" }),
    });
    toast(`批次 #${batchId} 已移交 NAS，遠端批次 #${result.remote_batch.id} 已排程`);
    await Promise.all([loadManualBatches(), loadManualFolders()]);
    if (state.manualFolder) await loadManualMedia();
  } catch (error) {
    if (button) {
      button.disabled = false;
      button.textContent = originalLabel;
    }
    toast(error.message);
  }
}

async function scheduleManualBatch(batchId) {
  const batch = state.manualBatches.find((item) => Number(item.id) === Number(batchId));
  if (!batch || batch.state !== "draft" || !state.manualWriteEnabled || state.manualQueueBlocker) return;
  const count = Number(batch.draft_count || batch.planned_count || 0);
  const replaceCount = Number(batch.replace_existing_count || 0);
  const locationName = batch.location_label ? `，位置「${batch.location_label}」` : "";
  const warning = replaceCount ? `其中 ${number.format(replaceCount)} 張會改寫既有 GPS。\n` : "";
  if (!window.confirm(`將人工 GPS 批次 #${batchId} 的 ${number.format(count)} 張 JPEG${locationName} 加入 NAS 寫入佇列？\n\n${warning}系統會逐張暫存原檔、寫入 GPS、驗證影像資料；成功才刪除暫存，失敗會還原該張並停止後續批次。\n\n只有這一批會被排程。`)) return;
  try {
    await api(`/api/manual/batches/${batchId}/schedule`, {
      method: "POST",
      body: JSON.stringify({ confirmation: "QUEUE_MANUAL_GPS_BATCH" }),
    });
    toast(`批次 #${batchId} 已加入寫入佇列`);
    await loadManualBatches();
    await loadManualFolders();
    if (state.manualFolder) await loadManualMedia();
  } catch (error) { toast(error.message); }
}

async function scheduleAllManualBatches() {
  const draftBatches = state.manualBatches.filter((batch) => batch.state === "draft" && Number(batch.draft_count || 0));
  const batchCount = Number(state.manualDraftSummary.batch_count || draftBatches.length);
  const photoCount = Number(state.manualDraftSummary.queueable_count || draftBatches.reduce((total, batch) => total + Number(batch.draft_count || 0), 0));
  if (!batchCount || state.manualQueueBlocker) return;
  const replaceCount = Number(state.manualDraftSummary.queueable_replace_existing_count || 0);
  const replacement = replaceCount ? `\n其中 ${number.format(replaceCount)} 張草稿會改寫既有 GPS。` : "";
  if (!window.confirm(`將全部 ${number.format(batchCount)} 個草稿批次、共 ${number.format(photoCount)} 張照片加入寫入佇列？${replacement}\n\n系統會依批次順序逐張暫存、寫入並驗證；任一張失敗就會還原該張並停止後續佇列。`)) return;
  const button = $("#schedule-all-manual");
  button.disabled = true;
  button.textContent = "正在排程全部草稿…";
  let handedOff = 0;
  try {
    if (state.manualWriteEnabled) {
      const result = await api("/api/manual/batches/schedule-all", {
        method: "POST",
        body: JSON.stringify({ confirmation: "QUEUE_ALL_MANUAL_GPS_BATCHES" }),
      });
      toast(`已排程 ${number.format(result.batch_count)} 批・${number.format(result.planned_count)} 張`);
    } else {
      if (draftBatches.length !== batchCount) throw new Error("草稿批次超過目前可讀範圍；請改在 NAS 頁面一次排程全部草稿");
      const orderedBatches = [...draftBatches].sort((left, right) => Number(left.id) - Number(right.id));
      for (const batch of orderedBatches) {
        await api(`/api/manual/batches/${Number(batch.id)}/handoff`, {
          method: "POST",
          body: JSON.stringify({ confirmation: "HANDOFF_AND_QUEUE_MANUAL_GPS_BATCH" }),
        });
        handedOff += 1;
      }
      toast(`已將 ${number.format(orderedBatches.length)} 批草稿依序傳送到 NAS`);
    }
    await Promise.all([loadManualBatches(), loadManualFolders()]);
    if (state.manualFolder) await loadManualMedia();
  } catch (error) {
    toast(handedOff ? `已傳送 ${number.format(handedOff)} 批後停止：${error.message}` : error.message);
    await loadManualBatches();
  }
}

async function retryManualBatch(batchId) {
  const batch = state.manualBatches.find((item) => Number(item.id) === Number(batchId));
  const effectiveBatch = batch?.remote_batch || batch;
  if (!batch || effectiveBatch?.state !== "failed") return;
  const remaining = Math.max(0, Number(effectiveBatch.planned_count || 0) - Number(effectiveBatch.verified_count || 0));
  if (!window.confirm(`重新讀取失敗批次尚未完成的 ${number.format(remaining)} 張照片狀態，然後從中斷處繼續？\n\n已驗證完成的照片不會再次寫入。若 GPS 內容真的已改變，系統仍會拒絕覆蓋並再次停止。`)) return;
  const button = document.querySelector(`[data-retry-manual="${batchId}"]`);
  if (button) {
    button.disabled = true;
    button.textContent = "正在重新驗證…";
  }
  try {
    await api(`/api/manual/batches/${batchId}/retry`, {
      method: "POST",
      body: JSON.stringify({ confirmation: "RETRY_FAILED_MANUAL_GPS_BATCH" }),
    });
    toast(`批次 #${batchId} 已從中斷處繼續`);
    await loadManualBatches();
  } catch (error) {
    if (button) {
      button.disabled = false;
      button.textContent = "重新讀取並繼續";
    }
    toast(error.message);
  }
}

async function discardManualBatch(batchId) {
  const batch = state.manualBatches.find((item) => Number(item.id) === Number(batchId));
  if (!batch || !["draft", "queued", "failed"].includes(batch.state)) return;
  const count = Number(batch.draft_count || batch.queued_count || batch.planned_count || 0);
  const verified = Number(batch.verified_count || 0);
  const messages = {
    draft: `刪除人工 GPS 批次 #${batchId} 的 ${number.format(count)} 張草稿？\n\n只會刪除 GPS 草稿，不會刪除照片或照片內既有 GPS。`,
    queued: `取消人工 GPS 批次 #${batchId}，並刪除其中 ${number.format(count)} 張尚未開始的草稿？\n\n若本批已開始寫入，系統會拒絕取消；照片不會被刪除。`,
    failed: `關閉失敗批次 #${batchId}，並刪除尚未寫入的 GPS 草稿？\n\n已完成驗證的 ${number.format(verified)} 張照片不會回復。關閉後，後續已排程批次會恢復執行。`,
  };
  if (!window.confirm(messages[batch.state])) return;
  const button = document.querySelector(`[data-discard-manual="${batchId}"]`);
  const originalLabel = button?.textContent;
  if (button) {
    button.disabled = true;
    button.textContent = batch.state === "queued" ? "取消中…" : "刪除中…";
  }
  try {
    await api(`/api/manual/batches/${batchId}/discard`, {
      method: "POST",
      body: JSON.stringify({ confirmation: "DISCARD_MANUAL_GPS_BATCH" }),
    });
    toast(batch.state === "queued" ? `批次 #${batchId} 已取消排程` : `批次 #${batchId} 的未寫入草稿已刪除`);
    await Promise.all([loadManualBatches(), loadManualFolders()]);
    if (state.manualFolder) await loadManualMedia();
  } catch (error) {
    if (button) {
      button.disabled = false;
      button.textContent = originalLabel;
    }
    toast(error.message);
  }
}

function visibleManualItems() {
  const filter = $("#manual-gps-filter").value;
  return state.manualItems.filter((item) => {
    if (filter === "draft") return item.draft_latitude != null;
    if (filter === "has") return Boolean(item.has_gps);
    if (filter === "missing") return !item.has_gps && item.draft_latitude == null;
    return true;
  });
}

function annotateManualLocationGroups(items) {
  let previous = null;
  let group = -1;
  items.forEach((item) => {
    const coordinates = itemCoordinates(item);
    if (!coordinates) {
      previous = null;
      delete item.location_group;
      item.location_changed_from_previous = false;
      return;
    }
    const current = [coordinates.latitude, coordinates.longitude];
    const changed = previous != null && (current[0] !== previous[0] || current[1] !== previous[1]);
    if (previous == null || changed) group += 1;
    item.location_group = group;
    item.location_changed_from_previous = changed;
    previous = current;
  });
}

function folderTree(folders) {
  const root = { path: "", name: "相片", children: new Map(), direct: null, total: 0, gpsTotal: 0 };
  for (const folder of folders) {
    const folderPath = String(folder.folder_path || ".");
    const segments = folderPath === "." ? ["相片根目錄"] : folderPath.split("/").filter(Boolean);
    let node = root;
    let built = "";
    node.total += Number(folder.count || 0);
    node.gpsTotal += Number(folder.gps_count || 0);
    for (const segment of segments) {
      built = folderPath === "." ? "." : built ? `${built}/${segment}` : segment;
      if (!node.children.has(segment)) {
        node.children.set(segment, { path: built, name: segment, children: new Map(), direct: null, total: 0, gpsTotal: 0 });
      }
      node = node.children.get(segment);
      node.total += Number(folder.count || 0);
      node.gpsTotal += Number(folder.gps_count || 0);
    }
    node.direct = folder;
  }
  return root;
}

function expandFolderAncestors(path) {
  if (!path || path === ".") return;
  const segments = String(path).split("/").filter(Boolean);
  for (let index = 1; index <= segments.length; index += 1) {
    state.manualExpanded.add(segments.slice(0, index).join("/"));
  }
}

function renderFolderTree() {
  const target = $("#manual-folder-tree");
  if (!state.manualFolders.length) {
    target.innerHTML = '<div class="folder-empty">找不到符合的相機資料夾</div>';
    return;
  }
  const tree = folderTree(state.manualFolders);
  const sortNodes = (nodes) => [...nodes.values()].sort((a, b) => a.name.localeCompare(b.name, "zh-TW", { numeric: true }));
  const renderNodes = (nodes, depth) => sortNodes(nodes).map((node) => {
    const hasChildren = node.children.size > 0;
    const expanded = state.manualExpanded.has(node.path);
    const active = state.manualFolder === node.path;
    const exactCount = Number(node.direct?.count || 0);
    const childCount = node.children.size;
    const gpsCoverage = node.total ? node.gpsTotal / node.total : 0;
    const gpsPercent = Math.round(gpsCoverage * 100);
    const highGps = gpsCoverage >= 0.8;
    const roleLabel = hasChildren ? "母資料夾" : depth > 0 ? "子資料夾" : "獨立資料夾";
    const countLabel = hasChildren
      ? exactCount
        ? `本層 ${number.format(exactCount)} 張・總計 ${number.format(node.total)} 張`
        : `${number.format(childCount)} 個子資料夾・總計 ${number.format(node.total)} 張`
      : `${number.format(exactCount)} 張`;
    const disclosure = hasChildren
      ? `<button class="folder-disclosure" data-folder-toggle="${esc(node.path)}" aria-label="${expanded ? "收合" : "展開"} ${esc(node.name)}" aria-expanded="${expanded}"><span>${expanded ? "−" : "+"}</span></button>`
      : '<span class="folder-disclosure-spacer" aria-hidden="true"></span>';
    const childRows = hasChildren && expanded ? renderNodes(node.children, depth + 1) : "";
    return `<div class="folder-branch">
      <div class="folder-row ${hasChildren ? "parent" : "leaf"} ${highGps ? "high-gps" : ""} ${active ? "active" : ""}" data-folder-depth="${depth}" data-gps-coverage="${gpsPercent}">
        ${disclosure}
        <button class="folder-open" data-folder-open="${esc(node.path)}" title="${esc(node.path)}・GPS 覆蓋率 ${gpsPercent}%" aria-label="${esc(roleLabel)} ${esc(node.name)}，${esc(countLabel)}，GPS 覆蓋率 ${gpsPercent}%${highGps ? "，GPS 已大致完整" : ""}${active ? "，目前資料夾" : ""}" ${active ? 'aria-current="page"' : ""}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 5h7l2 2h9v12H3V5Z" /></svg>
          <span class="folder-copy"><span class="folder-title-line"><strong>${esc(node.name)}</strong><em>${active ? "目前" : roleLabel}</em>${highGps ? `<i class="folder-gps-complete">GPS ${gpsPercent}%</i>` : ""}</span><small>${countLabel}</small></span>
        </button>
      </div>${childRows ? `<div class="folder-children" role="group">${childRows}</div>` : ""}
    </div>`;
  }).join("");
  target.innerHTML = renderNodes(tree.children, 0);
  target.querySelectorAll("[data-folder-toggle]").forEach((button) => button.addEventListener("click", () => toggleManualFolder(button.dataset.folderToggle)));
  target.querySelectorAll("[data-folder-open]").forEach((button) => button.addEventListener("click", () => openManualFolder(button.dataset.folderOpen)));
}

function toggleManualFolder(path) {
  if (state.manualExpanded.has(path)) state.manualExpanded.delete(path); else state.manualExpanded.add(path);
  renderFolderTree();
}

function manualFolderAggregate(path = state.manualFolder) {
  if (!path) return { total: 0, gps: 0, drafts: 0, hasDescendants: false };
  const prefix = path === "." ? "" : `${path}/`;
  return state.manualFolders.reduce((summary, folder) => {
    const folderPath = String(folder.folder_path || ".");
    const direct = folderPath === path;
    const descendant = path === "." ? folderPath !== "." : folderPath.startsWith(prefix);
    if (!direct && !descendant) return summary;
    summary.total += Number(folder.count || 0);
    summary.gps += Number(folder.gps_count || 0);
    summary.drafts += Number(folder.draft_count || 0);
    summary.hasDescendants ||= descendant;
    return summary;
  }, { total: 0, gps: 0, drafts: 0, hasDescendants: false });
}

function manualSelectionCount() {
  return state.manualSelectionMode === "folder"
    ? Number(state.manualFolderSelection?.total || 0)
    : state.manualSelected.size;
}

function renderManualLocation() {
  const breadcrumb = $("#manual-breadcrumb");
  if (!state.manualFolder) {
    breadcrumb.textContent = "尚未選擇資料夾";
    $("#manual-count").textContent = "—";
    $("#manual-select-folder").disabled = true;
    return;
  }
  const parts = state.manualFolder === "." ? ["相片根目錄"] : state.manualFolder.split("/").filter(Boolean);
  breadcrumb.innerHTML = [`<span class="breadcrumb-root"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 5h7l2 2h9v12H3V5Z" /></svg>相片</span>`, ...parts.map((part, index) => `<b aria-hidden="true">›</b><span class="${index === parts.length - 1 ? "current" : ""}">${esc(part)}</span>`)].join("");
  const aggregate = manualFolderAggregate();
  $("#manual-count").textContent = aggregate.total > state.manualTotal
    ? `本層 ${number.format(state.manualTotal)} 張・含子資料夾共 ${number.format(aggregate.total)} 張相機 JPEG`
    : `${number.format(state.manualTotal)} 張相機 JPEG・一次全部列出`;
  $("#manual-select-folder").textContent = aggregate.hasDescendants
    ? `全選此資料夾（含子資料夾 ${number.format(aggregate.total)} 張）`
    : "全選此資料夾照片";
  $("#manual-select-folder").disabled = !aggregate.total || state.manualBusy;
}

function itemLocationLabel(item) {
  if (!item) return null;
  if (item.draft_location_label) return String(item.draft_location_label);
  if (item.location_label) return String(item.location_label);
  const coordinates = itemCoordinates(item);
  return coordinates ? `${coordinates.latitude.toFixed(3)}, ${coordinates.longitude.toFixed(3)}` : null;
}

function itemLocationDetailedLabel(item) {
  const label = itemLocationLabel(item);
  if (!label) return null;
  if (item?.draft_location_label) return label;
  const english = String(item?.location_city_english || "").trim();
  const city = String(item?.location_city || "").trim();
  if (!english || !city || english.localeCompare(city, undefined, { sensitivity: "accent" }) === 0) return label;
  return label.includes(city) ? label.replace(city, `${city}（${english}）`) : `${label}（${english}）`;
}

function itemLocationTitle(item) {
  const coordinates = itemCoordinates(item);
  if (!coordinates) return "這張照片沒有 GPS";
  const place = item?.draft_location_label
    ? `${item.draft_location_label}${item.draft_location_detail ? `・${item.draft_location_detail}` : ""}`
    : item?.location_city
    ? `${itemLocationDetailedLabel(item)}${item.location_country ? `・${item.location_country}` : ""}`
    : "尚無城市名稱";
  const transition = item?.location_changed_from_previous ? "・與前一張使用不同 GPS" : "";
  return `${place}${transition}・${coordinates.latitude.toFixed(6)}, ${coordinates.longitude.toFixed(6)}`;
}

function renderManualDestination() {
  const container = $("#manual-destination");
  const location = state.manualLocation;
  container.classList.toggle("empty", !location);
  $("#clear-manual-location").classList.toggle("hidden", !location);
  if (!location) {
    $("#manual-destination-label").textContent = "尚未選擇";
    $("#manual-destination-detail").textContent = "請選擇搜尋結果、點地圖，或複製照片 GPS。";
    return;
  }
  $("#manual-destination-label").textContent = location.label;
  $("#manual-destination-detail").textContent = location.detail || location.sourceLabel || "已從地圖指定";
}

function renderActivePhotoLocation(item) {
  const coordinates = itemCoordinates(item);
  const container = $("#active-photo-location");
  container.classList.toggle("has-location", Boolean(coordinates));
  container.classList.toggle("missing", Boolean(item && !coordinates));
  if (!item) {
    $("#active-photo-place").textContent = "尚未選取照片";
    $("#active-photo-coordinates").textContent = "點擊縮圖後會顯示照片目前 GPS；沒有待套用位置時，地圖也會移到該處。";
    return;
  }
  if (!coordinates) {
    $("#active-photo-place").textContent = "這張照片沒有 GPS";
    $("#active-photo-coordinates").textContent = state.manualLocation
      ? "地圖目前保留的是待套用位置，不是這張照片的位置。"
      : "可從其他照片複製位置，或直接在地圖上指定。";
    return;
  }
  const kind = coordinates.draft ? "GPS 草稿" : "照片原有 GPS";
  $("#active-photo-place").textContent = `${itemLocationDetailedLabel(item)}・${kind}`;
  $("#active-photo-coordinates").textContent = `${coordinates.latitude.toFixed(6)}, ${coordinates.longitude.toFixed(6)}`;
}

function renderActivePhotoPreview(item) {
  const preview = $("#active-photo-preview");
  const image = $("#active-photo-preview-image");
  const empty = $("#active-photo-preview-empty");
  const loading = $("#active-photo-preview-loading");
  const mediaId = item ? Number(item.id) : null;
  $("#active-photo-preview-name").textContent = item ? filename(item.relative_path) : "尚未選取照片";
  $("#active-photo-preview-time").textContent = item?.capture_time_normalized || "—";

  if (!item) {
    state.manualPreviewId = null;
    preview.classList.add("is-empty");
    image.classList.add("hidden");
    image.removeAttribute("src");
    image.alt = "";
    loading.classList.add("hidden");
    empty.classList.remove("hidden");
    empty.textContent = "點選左側縮圖後，在這裡查看清晰預覽";
    return;
  }
  if (state.manualPreviewId === mediaId && image.getAttribute("src")) return;

  state.manualPreviewId = mediaId;
  preview.classList.remove("is-empty", "load-failed");
  image.classList.add("hidden");
  empty.classList.add("hidden");
  loading.classList.remove("hidden");
  image.alt = `${filename(item.relative_path)} 清晰預覽`;

  // Reuse the already-loaded gallery tile immediately, then replace it with
  // the 960 px preview after that request finishes.  This keeps NAS latency
  // from presenting an empty inspector while preserving the clearer preview.
  const galleryImage = document.querySelector(`#manual-gallery [data-manual-id="${mediaId}"] img`);
  const tileSource = galleryImage?.currentSrc || galleryImage?.src || thumbnailUrl(mediaId, "tile");
  let tileVisible = false;
  const showPreviewImage = () => {
    if (state.manualPreviewId !== mediaId) return;
    tileVisible = true;
    loading.classList.add("hidden");
    image.classList.remove("hidden");
  };
  image.onerror = () => {
    if (state.manualPreviewId !== mediaId) return;
    image.classList.add("hidden");
  };
  image.onload = showPreviewImage;
  image.src = tileSource;
  if (image.complete && image.naturalWidth > 0) showPreviewImage();

  const clearPreview = new Image();
  clearPreview.decoding = "async";
  clearPreview.onload = () => {
    if (state.manualPreviewId !== mediaId) return;
    image.onload = showPreviewImage;
    image.onerror = () => {
      if (state.manualPreviewId !== mediaId || tileVisible) return;
      preview.classList.add("load-failed");
      loading.classList.add("hidden");
      empty.textContent = "這張照片目前無法產生預覽";
      empty.classList.remove("hidden");
    };
    image.src = clearPreview.src;
    if (image.complete && image.naturalWidth > 0) showPreviewImage();
  };
  clearPreview.onerror = () => {
    if (state.manualPreviewId !== mediaId || tileVisible) return;
    preview.classList.add("load-failed");
    loading.classList.add("hidden");
    empty.textContent = "這張照片目前無法產生預覽";
    empty.classList.remove("hidden");
  };
  clearPreview.src = thumbnailUrl(mediaId, "grid");
}

let manualGalleryObserver;

function manualCardHTML(item) {
  const selected = state.manualSelectionMode === "folder" || state.manualSelected.has(Number(item.id));
  const active = Number(state.manualActiveId) === Number(item.id);
  const location = itemLocationLabel(item);
  const locationTone = item.location_group != null ? ` location-tone-${Math.abs(Number(item.location_group)) % 6}` : "";
  const status = item.draft_latitude != null
    ? [`draft${locationTone}`, `${item.draft_replace_existing ? "改寫" : "草稿"}${location ? `・${location}` : ""}`]
    : item.has_gps ? [`has${locationTone}`, location ? `GPS・${location}` : "有 GPS"] : ["missing", "無 GPS"];
  const name = filename(item.relative_path);
  const transitionLabel = item.location_changed_from_previous ? "，與前一張使用不同 GPS" : "";
  return `<article class="manual-card ${selected ? "selected" : ""} ${active ? "active" : ""}" data-manual-id="${Number(item.id)}" role="button" tabindex="0" aria-pressed="${selected}" aria-label="${selected ? "取消選取" : "選取"} ${esc(name)}${location ? `，位置 ${esc(location)}` : "，沒有 GPS"}${esc(transitionLabel)}">
    <div class="manual-thumb">
      ${lazyImage(item.id, `${name} 縮圖`, "tile")}
      <span class="manual-check" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="m9 16.2-3.5-3.5L4 14.2l5 5 11-11-1.5-1.4L9 16.2Z" /></svg></span>
      <span class="gps-state-tag ${status[0]}" title="${esc(itemLocationTitle(item))}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2a7 7 0 0 0-7 7c0 5.25 7 13 7 13s7-7.75 7-13a7 7 0 0 0-7-7Zm0 4.5A2.5 2.5 0 1 1 9.5 9 2.5 2.5 0 0 1 12 6.5Z" /></svg><span>${esc(status[1])}</span></span>
    </div>
    <div class="manual-card-body"><strong title="${esc(item.relative_path)}">${esc(name)}</strong><span class="manual-folder-label" title="${esc(item.folder_path)}">${esc(manualFolderName(item.folder_path))}</span><span>${esc(item.capture_time_normalized || "拍攝時間不明")}</span></div>
  </article>`;
}

function syncRenderedManualCards() {
  const folderMode = state.manualSelectionMode === "folder";
  $("#manual-gallery").querySelectorAll("[data-manual-id]").forEach((card) => {
    const mediaId = Number(card.dataset.manualId);
    const selected = folderMode || state.manualSelected.has(mediaId);
    card.classList.toggle("selected", selected);
    card.classList.toggle("active", Number(state.manualActiveId) === mediaId);
    card.setAttribute("aria-pressed", String(selected));
    const item = state.manualKnown.get(mediaId);
    const name = filename(item?.relative_path);
    card.setAttribute("aria-label", `${selected ? "取消選取" : "選取"} ${name}`);
  });
}

function appendManualGalleryChunk() {
  const gallery = $("#manual-gallery");
  const sentinel = gallery.querySelector("[data-gallery-sentinel]");
  if (!sentinel) return;
  const items = visibleManualItems();
  const start = state.manualRenderCount;
  const end = Math.min(start + state.manualRenderChunk, items.length);
  if (end > start) {
    sentinel.insertAdjacentHTML("beforebegin", items.slice(start, end).map(manualCardHTML).join(""));
    state.manualRenderCount = end;
    observeThumbnails(gallery, false);
  }
  if (state.manualRenderCount >= items.length) {
    manualGalleryObserver?.disconnect();
    sentinel.remove();
  } else {
    sentinel.textContent = `向下捲動繼續載入・已顯示 ${number.format(state.manualRenderCount)}／${number.format(items.length)} 張`;
  }
}

function renderManualGallery(items = visibleManualItems()) {
  const gallery = $("#manual-gallery");
  manualGalleryObserver?.disconnect();
  state.manualRenderCount = 0;
  if (!items.length) {
    gallery.innerHTML = `<div class="gallery-empty">${state.manualFolder ? "這個資料夾沒有符合顯示條件的相機 JPEG" : "請先從左側打開旅行資料夾"}</div>`;
    return;
  }
  const supportsProgressiveLoading = "IntersectionObserver" in window;
  const initialCount = supportsProgressiveLoading ? Math.min(state.manualRenderChunk, items.length) : items.length;
  state.manualRenderCount = initialCount;
  const sentinel = initialCount < items.length
    ? `<div class="manual-gallery-sentinel" data-gallery-sentinel>向下捲動繼續載入・已顯示 ${number.format(initialCount)}／${number.format(items.length)} 張</div>`
    : "";
  gallery.innerHTML = items.slice(0, initialCount).map(manualCardHTML).join("") + sentinel;
  observeThumbnails(gallery);
  const sentinelElement = gallery.querySelector("[data-gallery-sentinel]");
  if (sentinelElement) {
    manualGalleryObserver = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) appendManualGalleryChunk();
    }, { rootMargin: "700px 0px" });
    manualGalleryObserver.observe(sentinelElement);
  }
}

function selectManualItem(mediaId, event) {
  const visibleItems = visibleManualItems();
  const index = visibleItems.findIndex((item) => Number(item.id) === mediaId);
  state.manualSelectionMode = "explicit";
  state.manualFolderSelection = null;
  if (event.shiftKey && state.manualLastIndex != null && index >= 0) {
    const [start, end] = [state.manualLastIndex, index].sort((a, b) => a - b);
    for (let cursor = start; cursor <= end; cursor += 1) state.manualSelected.add(Number(visibleItems[cursor].id));
  } else if (event.metaKey || event.ctrlKey) {
    if (state.manualSelected.has(mediaId)) state.manualSelected.delete(mediaId); else state.manualSelected.add(mediaId);
    state.manualLastIndex = index;
  } else {
    state.manualSelected.clear();
    state.manualSelected.add(mediaId);
    state.manualLastIndex = index;
  }
  state.manualActiveId = mediaId;
  const item = state.manualKnown.get(mediaId);
  const coordinates = itemCoordinates(item);
  renderActivePhotoPreview(item);
  renderActivePhotoLocation(item);
  // Selecting a photo is preview-only.  It must never silently replace the
  // destination chosen for the next draft batch.
  if (!state.manualLocation) {
    if (coordinates) {
      manualMap?.setPosition(coordinates.latitude, coordinates.longitude, true);
    } else {
      manualMap?.clearPosition();
    }
  }
  syncRenderedManualCards();
  updateManualControls();
}

function updateManualControls() {
  const folderMode = state.manualSelectionMode === "folder";
  const count = manualSelectionCount();
  const includesChildren = folderMode && Boolean(state.manualFolderSelection?.hasDescendants);
  $("#manual-selection-count").textContent = count ? `${folderMode ? `已選取整個資料夾${includesChildren ? "與子資料夾" : ""}` : "已選取"}・${number.format(count)} 張` : "尚未選取";
  $("#manual-clear-selection").disabled = count === 0;
  const active = state.manualKnown.get(Number(state.manualActiveId));
  renderActivePhotoPreview(active);
  renderActivePhotoLocation(active);
  $("#copy-active-gps").disabled = !itemCoordinates(active);
  const knownSelected = [...state.manualSelected].map((id) => state.manualKnown.get(id)).filter(Boolean);
  const containsExisting = folderMode
    ? Number(state.manualFolderSelection?.gps || 0) > 0
    : knownSelected.some((item) => Boolean(item.has_gps));
  const apply = $("#apply-manual-draft");
  apply.disabled = state.manualBusy || count === 0 || !state.manualLocation;
  apply.textContent = count && state.manualLocation
    ? `套用「${state.manualLocation.label}」到 ${number.format(count)} 張`
    : count ? `請先選擇套用位置` : "套用為草稿";
  apply.title = containsExisting && !folderMode ? "所選內容包含已有 GPS 的照片；確認後會建立改寫草稿" : "";
  const hasDraft = folderMode
    ? Number(state.manualFolderSelection?.drafts || 0) > 0
    : knownSelected.some((item) => item.draft_latitude != null);
  $("#clear-manual-draft").classList.toggle("hidden", !hasDraft);
  $("#clear-manual-draft").disabled = state.manualBusy || !hasDraft;
  const replaceCount = folderMode
    ? Number(state.manualFolderSelection?.gps || 0)
    : knownSelected.filter((item) => Boolean(item.has_gps)).length;
  $("#draft-action-title").textContent = count
    ? `${state.manualLocation ? `準備套用「${state.manualLocation.label}」` : "尚未選擇套用位置"}・${number.format(count)} 張照片${folderMode && replaceCount ? `・其中 ${number.format(replaceCount)} 張將標示改寫 GPS` : ""}`
    : "尚未選取照片";
  renderManualDestination();
  renderManualLocation();
}

async function loadManualFolders() {
  const token = ++state.manualFolderLoadToken;
  const params = new URLSearchParams();
  const query = $("#manual-search").value.trim();
  if (query) params.set("q", query);
  const data = await api(`/api/manual/folders?${params}`);
  if (token !== state.manualFolderLoadToken) return null;
  state.manualFolders = data.items;
  $("#manual-folder-count").textContent = `${number.format(data.folder_count)} 個資料夾`;
  $("#manual-draft-count").textContent = `${number.format(data.drafts?.count || 0)} 張`;
  $("#nav-manual-state").textContent = data.drafts?.count ? number.format(data.drafts.count) : "3";
  renderFolderTree();
  return data.items;
}

async function loadManualMedia() {
  if (!state.manualFolder) return;
  const token = ++state.manualLoadToken;
  const requestedFolder = state.manualFolder;
  try {
    const items = [];
    let total = null;
    let offset = 0;
    while (total == null || offset < total) {
      const params = new URLSearchParams({
        limit: state.manualPageSize,
        offset,
        gps: "all",
        folder: requestedFolder,
      });
      const query = $("#manual-search").value.trim();
      if (query) params.set("q", query);
      const data = await api(`/api/manual/media?${params}`);
      if (token !== state.manualLoadToken || requestedFolder !== state.manualFolder) return;
      total = Number(data.total || 0);
      items.push(...data.items);
      offset = items.length;
      if (offset < total) {
        $("#manual-gallery").innerHTML = `<div class="gallery-empty">正在讀取照片清單・${number.format(offset)}／${number.format(total)} 張</div>`;
      }
      if (!data.items.length) break;
    }
    if (items.length !== total) throw new Error(`資料夾有 ${number.format(total)} 張，但目前只讀到 ${number.format(items.length)} 張`);
    state.manualTotal = total;
    state.manualItems = items;
    annotateManualLocationGroups(items);
    items.forEach((item) => state.manualKnown.set(Number(item.id), item));
    renderManualGallery();
    renderManualLocation();
    updateManualControls();
  } catch (error) { toast(error.message); }
}

async function loadManualWorkspace() {
  try {
    const [folders] = await Promise.all([loadManualFolders(), loadManualBatches()]);
    if (!folders) return;
    if (!folders.length) {
      state.manualFolder = null;
      state.manualItems = [];
      renderManualLocation();
      renderManualGallery([]);
      return;
    }
    if (!folders.some((item) => item.folder_path === state.manualFolder)) {
      state.manualFolder = folders[0].folder_path;
      expandFolderAncestors(state.manualFolder);
      renderFolderTree();
    }
    await loadManualMedia();
  } catch (error) { toast(error.message); }
}

async function openManualFolder(path) {
  if (!path) return;
  clearManualSelection(false);
  state.manualFolder = path;
  state.manualTotal = 0;
  state.manualItems = [];
  expandFolderAncestors(path);
  renderFolderTree();
  renderManualLocation();
  $("#manual-gallery").innerHTML = '<div class="gallery-empty">正在一次讀取這個資料夾的照片清單…</div>';
  await loadManualMedia();
}

async function selectWholeManualFolder(path = state.manualFolder) {
  if (!path || state.manualBusy) return;
  if ($("#manual-search").value) {
    $("#manual-search").value = "";
    if (!await loadManualFolders()) return;
  }
  if (state.manualFolder !== path) await openManualFolder(path); else if (!state.manualItems.length) await loadManualMedia();
  $("#manual-gps-filter").value = "all";
  state.manualSelectionMode = "folder";
  state.manualFolderSelection = manualFolderAggregate(path);
  state.manualSelected.clear();
  state.manualActiveId = null;
  syncRenderedManualCards();
  updateManualControls();
}

function clearManualSelection(render = true) {
  state.manualSelected.clear();
  state.manualSelectionMode = "explicit";
  state.manualFolderSelection = null;
  state.manualActiveId = null;
  state.manualLastIndex = null;
  if (render) syncRenderedManualCards();
  updateManualControls();
}

function copyActiveGPS() {
  const item = state.manualKnown.get(Number(state.manualActiveId));
  const coordinates = itemCoordinates(item);
  if (!item || !coordinates) return;
  setManualLocation(
    coordinates.latitude,
    coordinates.longitude,
    `從 ${filename(item.relative_path)} 複製`,
    {
      sourceKind: coordinates.draft ? "coordinates" : "copied",
      sourceMediaId: coordinates.draft ? null : Number(item.id),
      locationLabel: itemLocationLabel(item),
      locationDetail: item.draft_location_detail || `從 ${filename(item.relative_path)} 複製`,
    },
  );
  state.manualSelected.clear();
  state.manualSelectionMode = "explicit";
  state.manualFolderSelection = null;
  syncRenderedManualCards();
  updateManualControls();
  toast("位置已保留；現在可改選尚無 GPS 的照片批量套用");
}

async function applyManualDraft() {
  if (!state.manualLocation || !manualSelectionCount() || state.manualBusy) return;
  state.manualBusy = true;
  $(".map-inspector").classList.add("manual-busy");
  updateManualControls();
  try {
    const folderMode = state.manualSelectionMode === "folder";
    const selectionCount = manualSelectionCount();
    const selectedItems = folderMode
      ? state.manualItems
      : [...state.manualSelected].map((id) => state.manualKnown.get(id)).filter(Boolean);
    const replaceCount = folderMode
      ? Number(state.manualFolderSelection?.gps || 0)
      : selectedItems.filter((item) => item.has_gps).length;
    const includesChildren = folderMode && Boolean(state.manualFolderSelection?.hasDescendants);
    const location = state.manualLocation;
    const target = folderMode
      ? `「${manualFolderName(state.manualFolder)}」${includesChildren ? "及其所有子資料夾" : ""}的 ${number.format(selectionCount)} 張照片`
      : `所選 ${number.format(selectionCount)} 張照片`;
    const replaceWarning = replaceCount
      ? `\n其中 ${number.format(replaceCount)} 張已有 GPS，會建立改寫草稿。`
      : "";
    if (!window.confirm(`確認把「${location.label}」套用到${target}？\n${location.latitude.toFixed(6)}, ${location.longitude.toFixed(6)}${replaceWarning}\n\n這一步只建立草稿，不會修改照片。`)) return;
    const result = await api("/api/manual/drafts/apply", {
      method: "POST",
      body: JSON.stringify({
        selection_mode: folderMode ? "folder" : "explicit",
        folder: folderMode ? state.manualFolder : undefined,
        include_descendants: folderMode,
        confirmation: folderMode
          ? "DRAFT_REPLACE_FOLDER_GPS"
          : replaceCount ? "DRAFT_REPLACE_SELECTED_GPS" : undefined,
        media_ids: folderMode ? undefined : [...state.manualSelected],
        replace_existing: !folderMode && replaceCount > 0,
        latitude: state.manualLocation.latitude,
        longitude: state.manualLocation.longitude,
        source_kind: state.manualLocation.sourceKind,
        source_media_id: state.manualLocation.sourceMediaId,
        location_label: state.manualLocation.label,
        location_detail: state.manualLocation.detail,
      }),
    });
    state.manualHighlightBatchId = Number(result.batch?.id);
    toast(`已建立批次 #${number.format(result.batch?.id || 0)}・${number.format(result.updated)} 張草稿；尚未寫入`);
    clearManualSelection(false);
    state.manualKnown.clear();
    await Promise.all([loadManualFolders(), loadManualBatches()]);
    await loadManualMedia();
  } catch (error) { toast(error.message); }
  finally {
    state.manualBusy = false;
    $(".map-inspector").classList.remove("manual-busy");
    updateManualControls();
  }
}

async function clearManualDrafts() {
  if (!manualSelectionCount() || state.manualBusy) return;
  state.manualBusy = true;
  $(".map-inspector").classList.add("manual-busy");
  try {
    const folderMode = state.manualSelectionMode === "folder";
    const includesChildren = folderMode && Boolean(state.manualFolderSelection?.hasDescendants);
    if (folderMode && !window.confirm(`清除「${manualFolderName(state.manualFolder)}」${includesChildren ? "及所有子資料夾" : ""}內的全部 GPS 草稿？\n\n照片檔案不會被修改。`)) return;
    const result = await api("/api/manual/drafts/clear", {
      method: "POST",
      body: JSON.stringify({
        selection_mode: folderMode ? "folder" : "explicit",
        folder: folderMode ? state.manualFolder : undefined,
        include_descendants: folderMode,
        confirmation: folderMode ? "CLEAR_FOLDER_GPS_DRAFTS" : undefined,
        media_ids: folderMode ? undefined : [...state.manualSelected],
      }),
    });
    toast(`已清除 ${number.format(result.cleared)} 張草稿；照片本身未變更`);
    clearManualSelection(false);
    state.manualKnown.clear();
    await Promise.all([loadManualFolders(), loadManualBatches()]);
    await loadManualMedia();
  } catch (error) { toast(error.message); }
  finally {
    state.manualBusy = false;
    $(".map-inspector").classList.remove("manual-busy");
    updateManualControls();
  }
}

function addressResultLabel(item, fallback) {
  const details = item?.namedetails || {};
  const address = item?.address || {};
  const candidates = [
    details["name:zh-Hant"],
    details["name:zh-TW"],
    details["name:zh"],
    item?.name,
    address.city,
    address.town,
    address.village,
    String(item?.display_name || "").split(",")[0],
    fallback,
  ];
  return String(candidates.find((value) => String(value || "").trim()) || "搜尋位置").trim();
}

async function searchAddress(event) {
  event.preventDefault();
  const query = $("#address-search").value.trim();
  if (!query) return;
  const button = event.currentTarget.querySelector("button");
  const results = $("#address-results");
  button.disabled = true;
  button.textContent = "搜尋中";
  try {
    const params = new URLSearchParams({ format: "jsonv2", limit: "5", q: query, addressdetails: "1", namedetails: "1", "accept-language": "zh-TW,en" });
    const response = await fetch(`https://nominatim.openstreetmap.org/search?${params}`, { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error(`地址服務暫時無法使用（${response.status}）`);
    const items = await response.json();
    results.innerHTML = items.length ? items.map((item, index) => {
      const label = addressResultLabel(item, query);
      return `<button class="address-result" type="button" role="option" data-address-index="${index}"><strong>${esc(label)}</strong><span>${esc(item.display_name)}</span></button>`;
    }).join("") : '<div class="address-result">找不到符合地址；可直接在地圖上放置標記。</div>';
    results.classList.remove("hidden");
    results.querySelectorAll("[data-address-index]").forEach((result) => result.addEventListener("click", () => {
      const item = items[Number(result.dataset.addressIndex)];
      setManualLocation(Number(item.lat), Number(item.lon), "OpenStreetMap 搜尋結果", {
        sourceKind: "map",
        locationLabel: addressResultLabel(item, query),
        locationDetail: String(item.display_name || ""),
      });
      results.classList.add("hidden");
    }));
  } catch (error) { toast(error.message); }
  finally { button.disabled = false; button.textContent = "搜尋"; }
}

let searchTimer;
let matchSearchTimer;
let manualSearchTimer;
$("#cancel-scan").addEventListener("click", cancelScan);
$("#scan-all").addEventListener("click", scanAll);
$("#status-filter").addEventListener("change", () => loadMedia(true));
$("#search-input").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => loadMedia(true), 300); });
$("#prev-page").addEventListener("click", () => { state.offset = Math.max(0, state.offset - state.limit); loadMedia(); });
$("#next-page").addEventListener("click", () => { state.offset += state.limit; loadMedia(); });
$("#nav-inventory").addEventListener("click", () => switchView("inventory"));
$("#nav-matching").addEventListener("click", () => switchView("matching"));
$("#nav-manual").addEventListener("click", () => switchView("manual"));
$("#open-matching").addEventListener("click", () => switchView("matching"));
$("#open-inventory-from-match").addEventListener("click", () => switchView("inventory"));
$("#next-step-inventory").addEventListener("click", () => switchView("inventory"));
$("#build-preview").addEventListener("click", buildPreview);
$("#start-write").addEventListener("click", startWrite);
$("#match-state-filter").addEventListener("change", () => loadMatches(true));
$("#match-search-input").addEventListener("input", () => { clearTimeout(matchSearchTimer); matchSearchTimer = setTimeout(() => loadMatches(true), 300); });
$("#match-prev-page").addEventListener("click", () => { state.matchOffset = Math.max(0, state.matchOffset - state.matchLimit); loadMatches(); });
$("#match-next-page").addEventListener("click", () => { state.matchOffset += state.matchLimit; loadMatches(); });
$("#close-preview").addEventListener("click", closePreview);
$("#preview-modal").addEventListener("click", (event) => { if (event.target === event.currentTarget) closePreview(); });
$("#manual-gps-filter").addEventListener("change", () => { clearManualSelection(false); renderManualGallery(); updateManualControls(); });
$("#manual-search").addEventListener("input", () => {
  clearTimeout(manualSearchTimer);
  manualSearchTimer = setTimeout(() => { clearManualSelection(false); loadManualWorkspace(); }, 300);
});
$("#manual-select-folder").addEventListener("click", () => selectWholeManualFolder());
$("#manual-clear-selection").addEventListener("click", clearManualSelection);
$("#schedule-all-manual").addEventListener("click", scheduleAllManualBatches);
$("#copy-active-gps").addEventListener("click", copyActiveGPS);
$("#clear-manual-location").addEventListener("click", clearManualLocation);
$("#apply-manual-draft").addEventListener("click", applyManualDraft);
$("#clear-manual-draft").addEventListener("click", clearManualDrafts);
$("#address-search-form").addEventListener("submit", searchAddress);
$("#manual-gallery").addEventListener("click", (event) => {
  const card = event.target.closest("[data-manual-id]");
  if (card) selectManualItem(Number(card.dataset.manualId), event);
});
$("#manual-gallery").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" && event.key !== " ") return;
  const card = event.target.closest("[data-manual-id]");
  if (!card) return;
  event.preventDefault();
  selectManualItem(Number(card.dataset.manualId), event);
});
document.addEventListener("click", (event) => {
  if (!event.target.closest(".address-search")) $("#address-results").classList.add("hidden");
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closePreview();
    $("#address-results").classList.add("hidden");
  }
});
manualMap = new LightweightMapPicker($("#map-picker"), (latitude, longitude, label) => {
  setManualLocation(latitude, longitude, label, {
    sourceKind: "map",
    updateMap: false,
    locationLabel: "地圖選點",
    locationDetail: `${Number(latitude).toFixed(6)}, ${Number(longitude).toFixed(6)}`,
  });
});
loadStatus();
loadMedia();
loadMatchStatus(false);
