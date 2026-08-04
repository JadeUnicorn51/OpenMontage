const $ = (selector) => document.querySelector(selector);

const state = {
  config: null,
  file: null,
  fileUrl: null,
  activeJob: null,
  pollTimer: null,
};

const form = $("#generationForm");
const mediaInput = $("#mediaInput");
const dropZone = $("#dropZone");
const modelInput = $("#model");
const modeInputs = [...document.querySelectorAll('input[name="mode"]')];

async function request(url, options) {
  const response = await fetch(url, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
}

async function bootstrap() {
  try {
    state.config = await request("/api/config");
    renderConfig();
    await loadJobs();
  } catch (error) {
    setConnection(false, "Studio offline");
    showFormError(error.message);
  }
}

function renderConfig() {
  setConnection(state.config.atlascloud_available, state.config.atlascloud_available ? "AtlasCloud ready" : "Key not configured");
  $("#backlotLink").href = state.config.backlot_url;
  $("#maxUpload").textContent = state.config.max_upload_mb;
  updateModelDefault();
  updateMode();
}

function setConnection(online, label) {
  const badge = $("#connectionBadge");
  badge.className = `connection-badge ${online ? "online" : "offline"}`;
  badge.querySelector("span:last-child").textContent = label;
}

function currentMode() {
  return modeInputs.find((input) => input.checked)?.value || "quick";
}

function currentInputType() {
  if (!state.file) return "text";
  return state.file.type.startsWith("image/") ? "image" : "video";
}

function updateMode() {
  const full = currentMode() === "full";
  document.querySelectorAll(".full-setting").forEach((field) => { field.hidden = !full; });
  $("#modeCost").textContent = full ? "Full pipeline" : "Quick mode";
  $("#generateLabel").textContent = full ? "Start full production" : "Generate video";
  $("#timelineMode").textContent = full ? "OpenMontage pipeline" : "Quick generation";
  renderTimeline(full);
  if (full && state.config && !state.config.full_mode_available) {
    showFormError("Full Production 需要在服务器配置 OPENMONTAGE_AGENT_COMMAND；Quick 模式可直接使用。", false);
  } else {
    hideFormError();
  }
}

function renderTimeline(full) {
  const stages = full
    ? [
        ["research", "Research", "References & direction"],
        ["proposal", "Proposal", "Concept & decisions"],
        ["script", "Script", "Narrative & timing"],
        ["scene_plan", "Scene plan", "Shots & assets"],
        ["assets", "Assets", "AtlasCloud generation"],
        ["edit", "Edit", "Timeline & audio"],
        ["compose", "Compose", "Final render"],
        ["publish", "Publish", "Delivery package"],
      ]
    : [["queued", "Request", "Brief received"], ["atlascloud", "Generate", "AtlasCloud model"], ["complete", "Deliver", "Preview & download"]];
  const timeline = $("#timeline");
  timeline.classList.toggle("full-pipeline", full);
  timeline.innerHTML = stages.map(([stage, name, desc], index) =>
    `<li data-stage="${stage}" class="${index === 0 ? "active" : ""}"><i></i><span>${name}<small>${desc}</small></span></li>`
  ).join("");
}

function updateModelDefault() {
  if (!state.config) return;
  const type = currentInputType();
  const defaults = state.config.defaults;
  modelInput.placeholder = type === "text" ? defaults.text_model : type === "image" ? defaults.image_model : (defaults.video_model || "输入视频转视频模型 ID");
  $("#uploadHint").textContent = type === "text" ? "可选 · 图片或视频" : type === "image" ? "Image → Video" : "Video → Video / Hybrid";
}

function acceptFile(file) {
  if (!file) return;
  const valid = file.type.startsWith("image/") || file.type.startsWith("video/");
  if (!valid) return showFormError("请上传图片或视频文件。", false);
  clearFile();
  state.file = file;
  state.fileUrl = URL.createObjectURL(file);
  $("#dropEmpty").hidden = true;
  $("#dropPreview").hidden = false;
  $("#fileName").textContent = file.name;
  $("#fileMeta").textContent = `${file.type.startsWith("image/") ? "IMAGE" : "VIDEO"} · ${formatBytes(file.size)}`;
  $("#mediaThumb").innerHTML = file.type.startsWith("image/")
    ? `<img src="${state.fileUrl}" alt="上传预览">`
    : `<video src="${state.fileUrl}" muted></video>`;
  mediaInput.files = fileList(file);
  updateModelDefault();
  hideFormError();
}

function fileList(file) {
  const transfer = new DataTransfer();
  transfer.items.add(file);
  return transfer.files;
}

function clearFile() {
  if (state.fileUrl) URL.revokeObjectURL(state.fileUrl);
  state.file = null;
  state.fileUrl = null;
  mediaInput.value = "";
  $("#dropEmpty").hidden = false;
  $("#dropPreview").hidden = true;
  $("#mediaThumb").innerHTML = "";
  updateModelDefault();
}

function formatBytes(bytes) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

async function submitJob(event) {
  event.preventDefault();
  hideFormError();
  const button = $("#generateButton");
  button.disabled = true;
  const payload = new FormData(form);
  if (state.file) payload.set("media", state.file, state.file.name);
  else payload.delete("media");
  try {
    const job = await request("/api/jobs", { method: "POST", body: payload });
    state.activeJob = job;
    renderJob(job);
    await loadJobs();
    startPolling(job.project_id);
  } catch (error) {
    showFormError(error.message);
  } finally {
    button.disabled = false;
  }
}

function startPolling(projectId) {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    try {
      const job = await request(`/api/jobs/${projectId}`);
      state.activeJob = job;
      renderJob(job);
      if (["completed", "failed"].includes(job.status)) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        await loadJobs();
      }
    } catch (error) {
      clearInterval(state.pollTimer);
      showResultError(error.message);
    }
  }, 1600);
}

function renderJob(job) {
  $("#stageTitle").textContent = job.title;
  $("#jobBacklotLink").href = job.backlot_url;
  $("#jobBacklotLink").hidden = false;
  $("#previewStage").className = `preview-stage ratio-${job.aspect_ratio.replace(":", "-")}`;
  updateTimeline(job.stage, job.status);

  $("#emptyState").hidden = true;
  $("#progressState").hidden = job.status === "completed" || job.status === "failed";
  $("#resultState").hidden = job.status !== "completed";
  $("#errorState").hidden = job.status !== "failed";

  if (job.status === "completed") {
    const url = `${job.result_url}?v=${encodeURIComponent(job.updated_at)}`;
    $("#resultVideo").src = url;
    $("#downloadLink").href = job.result_url;
    $("#downloadLink").hidden = false;
  } else if (job.status === "failed") {
    $("#errorMessage").textContent = job.error || job.message;
    $("#downloadLink").hidden = true;
  } else {
    $("#progressNumber").textContent = Math.round(job.progress || 0);
    $("#progressBar").style.width = `${job.progress || 0}%`;
    $("#progressStage").textContent = (job.stage || "queued").replaceAll("_", " ");
    $("#progressMessage").textContent = job.message || "Working";
    $("#progressMeta").textContent = job.mode === "full" ? "OpenMontage is advancing through the production stages." : "AtlasCloud media generation can take several minutes.";
    $("#downloadLink").hidden = true;
  }
}

function showEmpty() {
  $("#emptyState").hidden = false;
  $("#progressState").hidden = true;
  $("#resultState").hidden = true;
  $("#errorState").hidden = true;
  $("#downloadLink").hidden = true;
  $("#jobBacklotLink").hidden = true;
  $("#stageTitle").textContent = "Ready for direction";
}

function showResultError(message) {
  $("#emptyState").hidden = true;
  $("#progressState").hidden = true;
  $("#resultState").hidden = true;
  $("#errorState").hidden = false;
  $("#errorMessage").textContent = message;
}

function updateTimeline(stage, status) {
  const items = [...document.querySelectorAll("#timeline li")];
  let activeIndex = items.findIndex((item) => item.dataset.stage === stage);
  if (activeIndex < 0) {
    const order = ["queued", "research", "proposal", "script", "scene_plan", "assets", "edit", "compose", "publish", "complete"];
    const stageRank = order.indexOf(stage);
    activeIndex = items.reduce((best, item, index) => order.indexOf(item.dataset.stage) <= stageRank ? index : best, 0);
  }
  items.forEach((item, index) => {
    item.classList.toggle("done", index < activeIndex || status === "completed");
    item.classList.toggle("active", index === activeIndex && status !== "completed");
  });
}

async function loadJobs() {
  const { jobs } = await request("/api/jobs");
  const history = $("#jobHistory");
  if (!jobs.length) {
    history.innerHTML = '<div class="history-empty">No Studio jobs yet.</div>';
    return;
  }
  history.innerHTML = jobs.slice(0, 6).map((job) => `
    <article class="job-card" data-project="${job.project_id}" tabindex="0">
      <strong>${escapeHtml(job.title)}</strong>
      <div><span>${job.mode} · ${job.input_type}</span><span class="${job.status}">${job.status}</span></div>
    </article>`).join("");
  history.querySelectorAll(".job-card").forEach((card) => {
    const open = async () => {
      const job = await request(`/api/jobs/${card.dataset.project}`);
      state.activeJob = job;
      renderJob(job);
      if (["queued", "running"].includes(job.status)) startPolling(job.project_id);
    };
    card.addEventListener("click", open);
    card.addEventListener("keydown", (event) => { if (event.key === "Enter") open(); });
  });
}

function escapeHtml(value) {
  return String(value).replace(/[&<>'"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[char]);
}

function showFormError(message, scroll = true) {
  const node = $("#formError");
  node.textContent = message;
  node.hidden = false;
  if (scroll) node.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function hideFormError() { $("#formError").hidden = true; }

mediaInput.addEventListener("change", () => acceptFile(mediaInput.files[0]));
dropZone.addEventListener("dragover", (event) => { event.preventDefault(); dropZone.classList.add("dragging"); });
dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dragging"));
dropZone.addEventListener("drop", (event) => { event.preventDefault(); dropZone.classList.remove("dragging"); acceptFile(event.dataTransfer.files[0]); });
$("#removeFile").addEventListener("click", (event) => { event.preventDefault(); clearFile(); });
modeInputs.forEach((input) => input.addEventListener("change", updateMode));
$("#aspectRatio").addEventListener("change", (event) => { $("#previewStage").className = `preview-stage ratio-${event.target.value.replace(":", "-")}`; });
$("#surprisePrompt").addEventListener("click", () => { $("#prompt").value = "一台透明的未来相机悬浮在黑色镜面上，冷色电影灯光缓慢扫过机身，镜头微距推进，空气中有细微粒子，奢华产品广告质感"; $("#prompt").focus(); });
$("#tryAgain").addEventListener("click", showEmpty);
$("#refreshJobs").addEventListener("click", loadJobs);
form.addEventListener("submit", submitJob);
document.addEventListener("keydown", (event) => { if ((event.metaKey || event.ctrlKey) && event.key === "Enter") form.requestSubmit(); });

bootstrap();
