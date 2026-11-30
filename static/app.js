const $ = (s) => document.querySelector(s);

const fileInput = $("#file-input");
const pickBtn = $("#pick-btn");
const dropzone = $("#dropzone");
const statusEl = $("#status");
const galleryPanel = $("#gallery-panel");
const gallery = $("#gallery");
const galleryTitle = $("#gallery-title");
const galleryMeta = $("#gallery-meta");
const galleryInfo = $("#gallery-info");
const galleryDir = $("#gallery-dir");
const videoList = $("#video-list");
const inboxList = $("#inbox-list");
const historySearch = $("#history-search");
const sourceWrap = $("#source-wrap");
const sourceVideo = $("#source-video");
const statsBar = $("#stats-bar");
const progressWrap = $("#progress-wrap");
const progressBar = $("#progress-bar");

const lb = $("#lightbox");
const lbImg = $("#lb-img");
const lbCaption = $("#lb-caption");

let currentDir = null;
let allPhotos = [];        // 当前视频全部照片（未排序筛选）
let viewPhotos = [];       // 当前视图（排序筛选后）
let selected = new Set();
let selectMode = false;
let compact = false;
let grouped = false;

// ---------- 参数持久化 ----------
const PARAM_KEY = "photo-webui-params";
function saveParams() {
  localStorage.setItem(PARAM_KEY, JSON.stringify(readParams()));
}
function restoreParams() {
  try {
    const p = JSON.parse(localStorage.getItem(PARAM_KEY) || "{}");
    if (p.fps) $("#param-fps").value = p.fps;
    if (p.hash_thresh != null) $("#param-hash").value = p.hash_thresh;
    if (p.blur_min != null) $("#param-blur").value = p.blur_min;
  } catch (e) { /* 忽略损坏缓存 */ }
  $("#param-hash-val").textContent = $("#param-hash").value;
  $("#param-blur-val").textContent = $("#param-blur").value;
}

function readParams() {
  return {
    fps: parseInt($("#param-fps").value, 10),
    hash_thresh: parseInt($("#param-hash").value, 10),
    blur_min: parseFloat($("#param-blur").value),
  };
}
$("#param-fps").addEventListener("change", saveParams);
$("#param-hash").addEventListener("input", (e) => { $("#param-hash-val").textContent = e.target.value; saveParams(); });
$("#param-blur").addEventListener("input", (e) => { $("#param-blur-val").textContent = e.target.value; saveParams(); });

// ---------- 工具 ----------
function fmtTime(sec) {
  if (sec == null) return "--:--";
  const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}
function fmtBytes(n) {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i ? 1 : 0)} ${u[i]}`;
}
function escapeHtml(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
function setStatus(msg, isError = false) {
  statusEl.textContent = msg;
  statusEl.classList.toggle("error", isError);
}

// ---------- 画廊 ----------
function renderGallery(data) {
  currentDir = data.dir;
  galleryPanel.classList.remove("hidden");
  allPhotos = data.photos || [];
  selected = new Set();
  galleryTitle.textContent = data.original_name;
  galleryMeta.textContent = `共 ${data.photo_count} 张照片（抽帧 ${data.frame_count} 帧） · ${data.created_at}`;
  const info = [];
  if (data.duration_sec) info.push(`时长 ${fmtTime(data.duration_sec)}`);
  if (data.width && data.height) info.push(`${data.width}×${data.height}`);
  if (data.size_bytes) info.push(`源文件 ${fmtBytes(data.size_bytes)}`);
  galleryInfo.textContent = info.join(" · ");
  galleryDir.textContent = `存储目录：outputs/${data.dir}`;

  if (data.source_url) {
    sourceVideo.src = data.source_url;
    sourceWrap.classList.remove("hidden");
  } else {
    sourceWrap.classList.add("hidden");
    sourceVideo.removeAttribute("src");
  }
  applyView();
}

function applyView() {
  const floor = parseFloat($("#blur-floor").value) || 0;
  const sortBy = $("#sort-select").value;
  let list = allPhotos.filter((p) => (p.blur || 0) >= floor);
  if (sortBy === "blur-desc") list = [...list].sort((a, b) => b.blur - a.blur);
  else if (sortBy === "blur-asc") list = [...list].sort((a, b) => a.blur - b.blur);
  else list = [...list].sort((a, b) => a.frame - b.frame);
  viewPhotos = list;

  gallery.innerHTML = "";
  if (!viewPhotos.length) {
    gallery.innerHTML = '<div class="ph-empty">没有符合条件的照片</div>';
    updateBatchBar();
    return;
  }
  if (grouped) {
    renderGroups(list);
  } else {
    list.forEach((p, i) => gallery.appendChild(buildCard(p, i)));
  }
  updateBatchBar();
}

function renderGroups(list) {
  const span = 30; // 每 30 秒一组
  const groups = new Map();
  list.forEach((p) => {
    const start = Math.floor((p.time || 0) / span) * span;
    if (!groups.has(start)) groups.set(start, []);
    groups.get(start).push(p);
  });
  groups.forEach((items, start) => {
    const head = document.createElement("div");
    head.className = "group-head";
    head.textContent = `${fmtTime(start)} – ${fmtTime(start + span)} · ${items.length} 张`;
    gallery.appendChild(head);
    const grid = document.createElement("div");
    grid.className = "group-grid";
    items.forEach((p) => grid.appendChild(buildCard(p, viewPhotos.indexOf(p))));
    gallery.appendChild(grid);
  });
}

function buildCard(p, i) {
  const card = document.createElement("div");
  card.className = "card";

  if (selectMode) {
    const box = document.createElement("input");
    box.type = "checkbox";
    box.className = "card-check";
    box.checked = selected.has(p.file);
    box.addEventListener("change", () => {
      box.checked ? selected.add(p.file) : selected.delete(p.file);
      updateBatchBar();
    });
    card.appendChild(box);
  }

  const img = document.createElement("img");
  img.src = p.thumb || p.url;   // 网格用缩略图，灯箱点开再加载原图
  img.alt = p.file;
  img.loading = "lazy";
  img.addEventListener("click", () => {
    if (selectMode) { boxToggle(card, p); } else { openLightbox(i); }
  });
  card.appendChild(img);

  const badge = document.createElement("div");
  badge.className = "card-badge";
  badge.textContent = `${fmtTime(p.time)} · 清晰 ${p.blur}`;
  card.appendChild(badge);

  const del = document.createElement("button");
  del.className = "card-del";
  del.title = "删除这张照片";
  del.textContent = "×";
  del.addEventListener("click", (e) => { e.stopPropagation(); deletePhoto(currentDir, p.file, card); });
  card.appendChild(del);
  return card;
}

function boxToggle(card, p) {
  const box = card.querySelector(".card-check");
  box.checked = !box.checked;
  box.checked ? selected.add(p.file) : selected.delete(p.file);
  updateBatchBar();
}

function updateBatchBar() {
  const n = selected.size;
  $("#batch-count").textContent = `已选 ${n} 张`;
  $("#btn-batch-zip").disabled = n === 0;
  $("#btn-batch-del").disabled = n === 0;
  $("#batch-bar").classList.toggle("hidden", !selectMode);
}

// ---------- 历史 / inbox ----------
async function refreshVideos(activeDir) {
  const res = await fetch("/api/videos");
  const data = await res.json();
  historyCache = data.videos || [];
  renderHistoryList(activeDir);
  loadStats();
  if (!currentDir && historyCache.length) {
    loadVideo(historyCache[0].dir);
  }
}

let historyCache = [];
function renderHistoryList(activeDir) {
  const kw = (historySearch.value || "").trim().toLowerCase();
  const items = historyCache.filter((v) => !kw || v.original_name.toLowerCase().includes(kw));
  videoList.innerHTML = "";
  if (!items.length) { videoList.innerHTML = '<li class="empty">暂无记录</li>'; return; }
  items.forEach((v) => {
    const li = document.createElement("li");
    li.className = "video-item" + (v.dir === activeDir ? " active" : "");
    const info = document.createElement("div");
    const res = v.width && v.height ? ` · ${v.width}×${v.height}` : "";
    info.innerHTML = `<div class="v-name">${escapeHtml(v.original_name)}</div>
      <div class="v-count">${v.photo_count} 张${res} · ${escapeHtml(v.created_at)}</div>`;
    info.addEventListener("click", () => loadVideo(v.dir));
    li.appendChild(info);

    const actions = document.createElement("div");
    actions.className = "v-actions";
    const btnDl = document.createElement("button");
    btnDl.className = "btn tiny"; btnDl.textContent = "打包";
    btnDl.addEventListener("click", (e) => { e.stopPropagation(); downloadZip(v.dir); });
    const btnRep = document.createElement("button");
    btnRep.className = "btn tiny"; btnRep.textContent = "重处理";
    btnRep.addEventListener("click", (e) => { e.stopPropagation(); reprocess(v.dir, btnRep); });
    const btnDel = document.createElement("button");
    btnDel.className = "btn tiny danger"; btnDel.textContent = "删除";
    btnDel.addEventListener("click", (e) => { e.stopPropagation(); deleteVideo(v.dir, li); });
    actions.append(btnDl, btnRep, btnDel);
    li.appendChild(actions);
    videoList.appendChild(li);
  });
}
historySearch.addEventListener("input", () => renderHistoryList(currentDir));

async function refreshInbox() {
  const res = await fetch("/api/inbox");
  const data = await res.json();
  inboxList.innerHTML = "";
  if (!data.videos.length) {
    inboxList.innerHTML = '<li class="empty">目录为空，可先把视频放入 data/inbox</li>';
    return;
  }
  data.videos.forEach((v) => {
    const li = document.createElement("li");
    li.className = "video-item";
    li.innerHTML = `<div class="v-name">${escapeHtml(v.filename)}</div>
      <div class="v-count">${v.size_mb} MB · ${escapeHtml(v.mtime)}</div>`;
    const btn = document.createElement("button");
    btn.className = "btn small"; btn.textContent = "处理";
    btn.addEventListener("click", () => processExisting(v.filename, btn));
    li.appendChild(btn);
    inboxList.appendChild(li);
  });
}

async function loadStats() {
  const res = await fetch("/api/stats");
  if (!res.ok) return;
  const d = await res.json();
  statsBar.innerHTML = `<div class="stat-line">${d.video_count} 个视频 · ${d.photo_count} 张照片</div>
    <div class="stat-line dim">占用 ${fmtBytes(d.total_bytes)}</div>`;
}

// ---------- 数据操作 ----------
async function loadVideo(dir) {
  const res = await fetch(`/api/video/${encodeURIComponent(dir)}`);
  if (!res.ok) return;
  renderGallery(await res.json());
  refreshVideos(dir);
}

// ---------- 任务轮询 ----------
let pollTimer = null;

function showProgress(pct) {
  progressWrap.classList.remove("hidden");
  if (pct == null) {
    progressBar.classList.add("indeterminate");
    progressBar.style.width = "100%";
  } else {
    progressBar.classList.remove("indeterminate");
    progressBar.style.width = `${pct}%`;
  }
}
function hideProgress() {
  progressWrap.classList.add("hidden");
}

function pollTask(taskId, { afterDone, refreshInbox: needInbox, settle } = {}) {
  if (pollTimer) clearInterval(pollTimer);
  const tick = async () => {
    let data;
    try {
      const res = await fetch(`/api/task/${taskId}`);
      data = await res.json();
      if (!res.ok) throw new Error(data.error || "状态查询失败");
    } catch (e) { return; }
    if (data.status === "done") {
      clearInterval(pollTimer); pollTimer = null;
      setStatus(`完成：提取 ${data.result.photo_count} 张照片`);
      hideProgress();
      renderGallery(data.result);
      refreshVideos(data.dir);
      if (needInbox) refreshInbox();
      afterDone && afterDone();
      settle && settle();
    } else if (data.status === "error") {
      clearInterval(pollTimer); pollTimer = null;
      setStatus(data.error || "处理失败", true);
      hideProgress();
      settle && settle();
    } else {
      setStatus(`${data.stage}：${data.message}`);
      showProgress(null);
    }
  };
  tick();
  pollTimer = setInterval(tick, 800);
}

function uploadVideo(file) {
  if (!file) return;
  pickBtn.disabled = true;
  setStatus("正在上传视频…");
  showProgress(0);
  const fd = new FormData();
  fd.append("video", file);
  fd.append("name", $("#video-name").value.trim());
  Object.entries(readParams()).forEach(([k, v]) => fd.append(k, v));
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/upload");
  xhr.upload.onprogress = (e) => {
    if (e.lengthComputable) showProgress(Math.round(e.loaded / e.total * 100));
  };
  xhr.onload = () => {
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch { /* 忽略解析失败 */ }
    if (xhr.status < 200 || xhr.status >= 300) {
      setStatus(data.error || "上传失败", true); hideProgress(); pickBtn.disabled = false; return;
    }
    pollTask(data.task_id, {
      refreshInbox: true,
      afterDone: () => { $("#video-name").value = ""; },
      settle: () => { pickBtn.disabled = false; },
    });
  };
  xhr.onerror = () => { setStatus("网络错误，上传失败", true); hideProgress(); pickBtn.disabled = false; };
  xhr.send(fd);
}

async function processExisting(filename, btn) {
  btn.disabled = true;
  setStatus(`正在提交目录内视频：${filename} …`);
  try {
    const res = await fetch("/api/process-existing", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename, ...readParams() }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "处理失败");
    pollTask(data.task_id, { refreshInbox: true, settle: () => { btn.disabled = false; } });
  } catch (e) { setStatus(e.message, true); btn.disabled = false; }
}

async function reprocess(dir, btn) {
  btn.disabled = true;
  setStatus("重新抽帧处理中…");
  try {
    const res = await fetch(`/api/video/${encodeURIComponent(dir)}/reprocess`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(readParams()),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "处理失败");
    pollTask(data.task_id, { settle: () => { btn.disabled = false; } });
  } catch (e) { setStatus(e.message, true); btn.disabled = false; }
}

async function deletePhoto(dir, file, cardEl) {
  if (!confirm(`删除照片 ${file}？`)) return;
  const res = await fetch(`/api/video/${encodeURIComponent(dir)}/photo/${encodeURIComponent(file)}`, { method: "DELETE" });
  if (!res.ok) { setStatus("删除失败", true); return; }
  allPhotos = allPhotos.filter((p) => p.file !== file);
  selected.delete(file);
  applyView();
  refreshVideos(dir);
}

async function deleteVideo(dir, liEl) {
  if (!confirm("删除整个视频目录及其源文件、全部照片？此操作不可恢复。")) return;
  const res = await fetch(`/api/video/${encodeURIComponent(dir)}`, { method: "DELETE" });
  if (!res.ok) { setStatus("删除失败", true); return; }
  if (currentDir === dir) {
    currentDir = null; allPhotos = []; viewPhotos = [];
    galleryPanel.classList.add("hidden");
  }
  liEl.remove();
  refreshVideos();
  setStatus("已删除");
}

// ---------- 批量 ----------
$("#btn-select-mode").addEventListener("click", () => {
  selectMode = !selectMode;
  $("#btn-select-mode").classList.toggle("active", selectMode);
  if (!selectMode) selected.clear();
  applyView();
});

$("#btn-batch-del").addEventListener("click", async () => {
  if (!selected.size) return;
  if (!confirm(`删除选中的 ${selected.size} 张照片？`)) return;
  const res = await fetch(`/api/video/${encodeURIComponent(currentDir)}/photos`, {
    method: "DELETE", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ files: [...selected] }),
  });
  if (!res.ok) { setStatus("批量删除失败", true); return; }
  const data = await res.json();
  allPhotos = allPhotos.filter((p) => !selected.has(p.file));
  selected.clear();
  applyView();
  refreshVideos(currentDir);
  setStatus(`已删除 ${data.removed} 张，剩余 ${data.photo_count} 张`);
});

$("#btn-batch-zip").addEventListener("click", () => {
  if (!selected.size) return;
  const files = [...selected].map(encodeURIComponent).join(",");
  const withVideo = $("#zip-with-video").checked ? 1 : 0;
  window.location.href = `/api/video/${encodeURIComponent(currentDir)}/zip?files=${files}&include_video=${withVideo}`;
});

// ---------- 下载 / 导出 ----------
function downloadZip(dir) {
  const withVideo = $("#zip-with-video").checked ? 1 : 0;
  window.location.href = `/api/video/${encodeURIComponent(dir)}/zip?include_video=${withVideo}`;
}
$("#btn-zip").addEventListener("click", () => currentDir && downloadZip(currentDir));
$("#btn-zip-all")?.addEventListener("click", () => { window.location.href = "/api/videos/zip-all"; });
$("#btn-csv").addEventListener("click", () => {
  if (currentDir) window.location.href = `/api/video/${encodeURIComponent(currentDir)}/csv`;
});

// 排序 / 筛选 / 密度
$("#sort-select").addEventListener("change", applyView);
$("#blur-floor").addEventListener("input", (e) => { $("#blur-floor-val").textContent = e.target.value; applyView(); });
$("#btn-density").addEventListener("click", () => { compact = !compact; gallery.classList.toggle("compact", compact); });
$("#btn-group").addEventListener("click", () => {
  grouped = !grouped;
  $("#btn-group").classList.toggle("active", grouped);
  gallery.classList.toggle("grouped", grouped);
  applyView();
});

// ---------- 灯箱 ----------
function openLightbox(i) { lbIndex = i; showLightbox(); lb.classList.remove("hidden"); }
let lbIndex = 0;
function showLightbox() {
  const p = viewPhotos[lbIndex];
  if (!p) return;
  lbImg.src = p.url;
  lbCaption.textContent = `${p.file} · ${fmtTime(p.time)} · 清晰 ${p.blur}（${lbIndex + 1}/${viewPhotos.length}）`;
  $("#lb-download").href = p.url;
  $("#lb-download").setAttribute("download", p.file);
}
function stepLightbox(d) {
  if (!viewPhotos.length) return;
  lbIndex = (lbIndex + d + viewPhotos.length) % viewPhotos.length;
  showLightbox();
}
$("#lb-close").addEventListener("click", () => lb.classList.add("hidden"));
$("#lb-prev").addEventListener("click", () => stepLightbox(-1));
$("#lb-next").addEventListener("click", () => stepLightbox(1));
lb.addEventListener("click", (e) => { if (e.target === lb) lb.classList.add("hidden"); });
document.addEventListener("keydown", (e) => {
  if (lb.classList.contains("hidden")) return;
  if (e.key === "Escape") lb.classList.add("hidden");
  if (e.key === "ArrowLeft") stepLightbox(-1);
  if (e.key === "ArrowRight") stepLightbox(1);
});

// ---------- 上传区 ----------
pickBtn.addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => uploadVideo(fileInput.files[0]));
["dragover", "dragenter"].forEach((ev) =>
  dropzone.addEventListener(ev, (e) => { e.preventDefault(); dropzone.classList.add("dragover"); }));
["dragleave", "drop"].forEach((ev) =>
  dropzone.addEventListener(ev, (e) => { e.preventDefault(); dropzone.classList.remove("dragover"); }));
dropzone.addEventListener("drop", (e) => uploadVideo(e.dataTransfer.files[0]));

// ---------- 初始化 ----------
restoreParams();
refreshVideos();
refreshInbox();
