let archiveCameras = [];
let archiveDetail = null;
let archivePair = {before: "", after: "", run: ""};
let cameraRequest = 0;
let pairRequest = 0;
let uploadPhotos = [];
let uploadRequest = 0;
let evaluationRequest = 0;
let reviewKey = "";
let reviewRows = [];
let reviewTowers = [];
let reviewLoading = false;
let reviewEdited = false;
const reviewDrafts = new Map();
let focusedTower = "";
let drawing = null;
let templateCamera = null;
let templateDraft = {};

async function requestJson(url, method = "GET", data) {
  const options = {method, cache: "no-store"};
  if (data !== undefined) {
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(data);
  }
  let response;
  try { response = await fetch(url, options); }
  catch { throw new Error("无法连接本地分析服务，请检查网络后重试。"); }
  if (response.status === 204) return {};
  const value = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = Array.isArray(value?.detail) ? value.detail[0]?.msg : value?.detail || value;
    throw new Error(errorMessage(detail, `请求失败（${response.status}），请检查输入或稍后重试。`));
  }
  if (!value) throw new Error("服务返回的数据无效，请稍后重试。");
  return value;
}

function cameraUrl(id) {
  return `/api/archive/cameras/${encodeURIComponent(id)}`;
}

function readStored(key) {
  try { return JSON.parse(localStorage.getItem(key)); } catch { return null; }
}

function persistArchivePair() {
  try { localStorage.setItem("workbench-camera", JSON.stringify({id: archiveDetail.camera.id, ...archivePair})); } catch {}
}

function showArchive(open = true) {
  $("archive").hidden = !open;
  $("open-archive").setAttribute("aria-expanded", String(open));
  renderHistory();
}

function archiveMessage(text, error = false) {
  setText("archive-status", text);
  $("archive-status").classList.toggle("message-error", error);
}

async function refreshCameras() {
  ({cameras: archiveCameras} = await requestJson("/api/archive"));
  $("archive-camera").replaceChildren(new Option("选择项目和机位", ""), ...archiveCameras.map((camera) =>
    new Option(`${camera.project} · ${camera.name}（${camera.photo_count} 期）`, camera.id)));
  $("archive-camera").value = archiveDetail?.camera.id || "";
}

function pairedRuns() {
  return (archiveDetail?.comparisons || []).filter((run) => run.before_id === archivePair.before && run.after_id === archivePair.after);
}

function previousPhoto(photos, after) {
  return after ? photos.findLast((photo) => photo.date < after) : undefined;
}

function archivePhotos() {
  const photos = archiveDetail?.photos || [];
  return [photos.find((photo) => photo.id === archivePair.before), photos.find((photo) => photo.id === archivePair.after)];
}

function setPairControls() {
  const floors = new Map();
  for (const run of archiveDetail?.comparisons || []) {
    if (run.status === "done" && Number.isFinite(run.floors) && !floors.has(run.after_id)) {
      const increment = Number.isFinite(run.inc) ? "，新增 +" + run.inc + " 栋层" : "";
      floors.set(run.after_id, run.floors + " 栋层" + increment);
    }
  }
  const [before, after] = archivePhotos();
  const runs = pairedRuns();
  if (!runs.some((run) => run.job_id === archivePair.run)) archivePair.run = runs[0]?.job_id || "";
  $("archive-run-field").hidden = !runs.length;
  const labels = {done: "已完成", error: "分析失败", cancelled: "已取消", queued: "排队中", running: "分析中"};
  $("archive-run").replaceChildren(...runs.map((run) => {
    const time = run.started ? new Date(run.started * 1000).toLocaleString("zh-CN", {hour12: false}) : "";
    return new Option([labels[run.status] || run.status, time].filter(Boolean).join(" · "), run.job_id);
  }));
  $("archive-run").value = archivePair.run;
  const current = runs.find((run) => run.job_id === archivePair.run);
  const valid = before && after && before.id !== after.id && before.date <= after.date;
  const canAnalyzeSingle = !before && Boolean(after);
  $("archive-view").hidden = !after || Boolean(before && !valid);
  $("analyze-archive").disabled = (!valid && !canAnalyzeSingle) || transferring || Boolean(activeJob && activeJob !== current?.job_id);
  const retryable = current && ["error", "cancelled"].includes(current.status) && current.retry_available !== false;
  $("archive-settings").hidden = (!valid && !canAnalyzeSingle) || Boolean(retryable || ["queued", "running"].includes(current?.status));
  setText("analyze-archive", canAnalyzeSingle ? "单图识别"
    : retryable ? "重试分析" : ({queued: "查看分析进度", running: "查看分析进度"}[current?.status] || (current ? "重新分析" : "分析所选期次")));
  for (const button of $("archive-timeline").querySelectorAll("button")) {
    const role = button.dataset.photo === archivePair.before ? "前期" : (button.dataset.photo === archivePair.after ? "后期" : "");
    button.setAttribute("aria-pressed", String(Boolean(role)));
    const measured = floors.get(button.dataset.photo);
    button.querySelector("small").textContent = [role, measured != null ? String(measured) : ""].filter(Boolean).join(" · ") || "查看";
  }
}

function renderArchive() {
  const photos = archiveDetail?.photos || [];
  $("archive-camera").value = archiveDetail?.camera.id || "";
  $("archive-tools").hidden = !archiveDetail;
  $("edit-towers").disabled = !photos.length;
  $("archive-pair").hidden = !photos.length;
  $("archive-timeline").hidden = !photos.length;
  $("archive-timeline").innerHTML = photos.map((photo) =>
    `<button type="button" class="period-button" data-photo="${esc(photo.id)}" title="${esc(photo.name)}"><strong>${esc(photo.date)}</strong><small></small></button>`).join("");
  for (const name of ["before", "after"]) {
    const list = $("archive-" + name);
    const empty = name === "before" ? [new Option("仅查看后期", "")] : [];
    list.replaceChildren(...empty, ...photos.map((photo) => new Option(`${photo.date} · ${photo.name}`, photo.id)));
    list.value = archivePair[name];
  }
  setPairControls();
  const reportCount = archiveDetail?.comparisons.filter((item) => item.status === "done").length || 0;
  archiveMessage(archiveDetail ? (photos.length ? `${photos.length} 期照片 · ${reportCount} 份已完成报告` : "上传第一期作为后续对照，也可以同时上传前后两期。")
    : (archiveCameras.length ? "选择机位查看历史照片。" : "新建机位，开始保存每一期现场照片。"));
}

async function loadCamera(id, {choice, follow = true, keep = false} = {}) {
  const request = ++cameraRequest;
  if (!id) {
    archiveDetail = null;
    archivePair = {before: "", after: "", run: ""};
    $("archive-evaluation").hidden = true;
    renderArchive();
    renderTrend();
    return;
  }
  try {
    const detail = await requestJson(cameraUrl(id));
    if (request !== cameraRequest) return;
    const photos = detail.photos;
    const prior = choice || (keep && archiveDetail?.camera.id === id ? archivePair : null);
    const after = photos.find((photo) => photo.id === prior?.after) || photos.at(-1);
    const before = prior?.before === "" ? null : photos.find((photo) => photo.id === prior?.before) || previousPhoto(photos, after?.date);
    archiveDetail = detail;
    for (const run of detail.comparisons) run.status = jobStatus(run);
    archivePair = {before: before?.id || "", after: after?.id || "", run: prior?.run || ""};
    renderArchive();
    persistArchivePair();
    loadEvaluation(id);
    if (follow && after) await showArchivePair();
    else if (follow && selected?.camera_id) select(null);
    else renderTrend();
  } catch (error) {
    if (request === cameraRequest) archiveMessage(error.message, true);
  }
}

function photoPair(camera, before, after) {
  return {camera_id: camera.id, project: camera.project, camera: camera.name,
    before_id: before?.id, after_id: after.id, before_date: before?.date, after_date: after.date,
    images: {before: before?.url, after: after.url}, tower_template: camera.towers};
}

async function showArchivePair() {
  const request = ++pairRequest;
  const [before, after] = archivePhotos();
  setPairControls();
  if (!after) return;
  if (before && (before.id === after.id || before.date > after.date)) {
    archiveMessage("请选择不同照片，且后期日期在前期之后或同一天。", true);
    return;
  }
  const captured = photoPair(archiveDetail.camera, before, after);
  const chosen = archivePair.run;
  const preview = {...captured, key: `archive-${after.id}-${before?.id || "photo"}`, preview: true};
  persistArchivePair();
  select(preview);
  if (!activeJob) setTask(null);
  archiveMessage(before ? `${before.date} 至 ${after.date}` : `已入档 · ${after.date}`);
  if (!chosen) return;
  if (!before) {
    const single = pairedRuns().find((run) => run.single_photo && run.job_id === chosen);
    if (single?.photo) {
      const saved = library.find((item) => item.capture_only && item.photo_id === after.id);
      const item = {...saved, ...single.photo, key: saved?.key || single.photo.key,
        capture_only: true, single_photo_analysis: true, images: saved?.images || single.photo.images};
      if (saved) Object.assign(saved, item); else library.push(item);
      select(item, false);
    }
    return;
  }
  try {
    const job = await requestJson(`/api/job/${encodeURIComponent(chosen)}`);
    if (request !== pairRequest || selected !== preview) return;
    const state = jobTask(chosen, job);
    const run = pairedRuns().find((entry) => entry.job_id === chosen);
    if (run) {
      run.status = state.status;
      run.retry_available = job.retry_available;
      setPairControls();
    }
    if (state.status === "done") {
      select(jobResult(chosen, job), false);
    } else if (["error", "cancelled"].includes(state.status) && !activeJob) {
      taskPhoto = {...preview, images: job.comparison || preview.images, aligned: Boolean(job.comparison), job_id: chosen};
      taskResult = null;
      select(taskPhoto, false);
      setTask(state);
    } else if (job.comparison) {
      select({...preview, images: job.comparison, aligned: true}, false);
    }
  } catch (error) {
    if (request === pairRequest) archiveMessage(error.message, true);
  }
}

async function analyzeArchivePair() {
  const [before, after] = archivePhotos();
  if (!after) return;
  const previous = pairedRuns().find((item) => item.job_id === archivePair.run);
  if (previous?.job_id === activeJob) {
    showTask();
    return;
  }
  if (activeJob || transferring) return;
  const button = $("analyze-archive");
  const camera = archiveDetail.camera;
  button.disabled = true;
  try {
    if (!before) {
      const cached = (archiveDetail.comparisons || []).find((item) => item.single_photo && item.after_id === after.id);
      if (cached?.photo && previous?.single_photo) {
        const item = library.find((entry) => entry.capture_only && entry.photo_id === after.id);
        const photo = {...item, ...cached.photo, key: item?.key || cached.photo.key,
          capture_only: true, single_photo_analysis: true, images: item?.images || cached.photo.images};
        if (item) Object.assign(item, photo); else library.push(photo);
        select(photo, false);
        return;
      }
      const samples = $("archive-samples");
      const total = $("archive-floors");
      if (!samples.reportValidity() || !total.reportValidity()) return;
      const response = await requestJson(cameraUrl(camera.id) + "/photos/" + encodeURIComponent(after.id) + "/analyze",
        "POST", {samples: Number(samples.value || 3), total_floors: Number(total.value || 0), force: Boolean(cached)});
      if (response.cached) {
        const item = library.find((entry) => entry.capture_only && entry.photo_id === after.id);
        const photo = {...item, ...response.photo, key: item?.key || response.photo.key,
          capture_only: true, single_photo_analysis: true, images: item?.images || response.photo.images};
        if (item) Object.assign(item, photo); else library.push(photo);
        select(photo, false);
        return;
      }
      taskPhoto = library.find((entry) => entry.capture_only && entry.photo_id === after.id)
        || {...photoPair(camera, null, after), capture_only: true, photo_id: after.id, key: `single-${after.id}`};
      taskResult = null;
      select(taskPhoto, false);
      startJob(response.job_id, "正在识别单张照片");
      return;
    }
    if (["error", "cancelled"].includes(previous?.status) && previous.retry_available !== false) {
      await continueJob(previous.job_id);
      return;
    }
    const samples = $("archive-samples");
    const floors = $("archive-floors");
    if (!samples.reportValidity() || !floors.reportValidity()) return;
    const result = previous && ["queued", "running"].includes(previous.status) ? {job_id: previous.job_id}
      : await requestJson(cameraUrl(camera.id) + "/compare", "POST", {before_id: before.id, after_id: after.id,
        samples: Number(samples.value || 3), total_floors: Number(floors.value || 0), no_count: $("archive-no-count").checked,
        rerun: Boolean(previous)});
    const pair = photoPair(camera, before, after);
    taskResult = null;
    taskPhoto = {...pair, key: `archive-${before.id}-${after.id}`, preview: true};
    select(taskPhoto);
    startJob(result.job_id);
  } catch (error) {
    archiveMessage(error.message, true);
  } finally {
    setPairControls();
  }
}

function updateUploadOptions() {
  const cameraId = $("upload-camera").value;
  const fromDisk = !cameraId || $("upload-previous").value === "file";
  $("upload-previous-label").hidden = !cameraId;
  $("upload-before-period").hidden = !fromDisk;
  $("upload-pair").classList.toggle("single-upload", !fromDisk);
  form.elements.before_date.required = Boolean(cameraId && fromDisk);
  form.elements.after_date.required = Boolean(cameraId);
  setText("upload-intro", cameraId && !fromDisk ? "上传新一期照片。自动匹配会使用拍摄日期之前最近一期。" : "请选择同一机位的前期和后期照片。");
}

async function selectUploadCamera(id) {
  const request = ++uploadRequest;
  $("upload-camera").value = id || "";
  $("upload-previous").replaceChildren(new Option("自动匹配上一期", ""), new Option("上传一张前期照片", "file"));
  uploadPhotos = [];
  updateUploadOptions();
  if (!id) return;
  try {
    const detail = archiveDetail?.camera.id === id ? archiveDetail : await requestJson(cameraUrl(id));
    if (request !== uploadRequest) return;
    uploadPhotos = detail.photos;
    for (const photo of detail.photos.slice().reverse()) $("upload-previous").add(new Option(`${photo.date} · ${photo.name}`, photo.id));
  } catch (error) {
    if (request === uploadRequest) setFormError(error.message);
  }
}

function configureArchiveUpload(id) {
  $("upload-archive").hidden = !archiveCameras.length;
  $("upload-camera").replaceChildren(new Option("临时对比", ""), ...archiveCameras.map((camera) => new Option(`${camera.project} · ${camera.name}`, camera.id)));
  selectUploadCamera(id ?? selected?.camera_id ?? (!$("archive").hidden ? archiveDetail?.camera.id : ""));
}

function archiveUploadPair(data) {
  const id = live && data.get("camera_id");
  const camera = archiveCameras.find((item) => item.id === id);
  const later = data.get("after_date");
  const prior = data.get("previous_photo");
  const fromDisk = !camera || prior === "file";
  const previous = fromDisk ? null : (prior ? uploadPhotos.find((photo) => photo.id === prior) : previousPhoto(uploadPhotos, later));
  return {camera, fromDisk, previous, before_id: previous?.id, after_date: later,
    before_date: fromDisk ? data.get("before_date") : previous?.date};
}

async function syncArchiveJob(pair, id, follow = false) {
  if (!pair?.camera_id || (!follow && archiveDetail?.camera.id !== pair.camera_id)) return;
  try { await refreshCameras(); } catch (error) { archiveMessage(error.message, true); }
  if (!follow && archiveDetail?.camera.id !== pair.camera_id) return;
  const choice = follow || selected?.job_id === id ? {before: pair.before_id || "", after: pair.after_id, run: id} : archivePair;
  await loadCamera(pair.camera_id, {choice, follow: false});
  if (follow) showArchive();
}

async function loadEvaluation(cameraId) {
  const request = ++evaluationRequest;
  $("archive-evaluation").hidden = true;
  try {
    const data = await requestJson(cameraUrl(cameraId) + "/evaluation");
    if (request !== evaluationRequest || archiveDetail?.camera.id !== cameraId || !data.towers) return;
    setText("evaluation-count", `· ${data.pairs} 组照片，${data.towers} 条逐塔标注`);
    const names = {tower_before: "前期楼层", tower_after: "后期楼层", tower_increment: "新增楼层"};
    $("evaluation-metrics").innerHTML = Object.entries(names).map(([metric, label]) => {
      const stat = data.accuracy[metric];
      const hit = stat.within_one_floor == null ? "—" : `${Math.round(stat.within_one_floor * 100)}%`;
      return `<div><span>${label}</span><strong>${stat.mae_floors ?? "—"}</strong><small>平均绝对误差 · ±1 层 ${hit} · 有预测 ${stat.scored}/${stat.labeled}</small></div>`;
    }).join("");
    $("export-evaluation").href = cameraUrl(cameraId) + "/evaluation.zip";
    $("archive-evaluation").hidden = false;
  } catch (error) {
    if (archiveDetail?.camera.id === cameraId) archiveMessage(error.message, true);
  }
}

function activeTemplate() {
  const current = archiveDetail?.camera.id === selected?.camera_id ? archiveDetail?.camera.towers : {};
  return {...selected?.tower_template, ...current};
}

function towerReviews() {
  const byTower = new Map();
  for (const row of reviewRows) if (!byTower.has(row.tower)) byTower.set(row.tower, row);
  return byTower;
}

function renderTowerReviews() {
  const selectedPair = selected;
  const original = new Map((selectedPair?.towers || []).filter((item) => item.tower_id).map((item) => [item.tower_id, item]));
  const corrections = towerReviews();
  const crops = (selectedPair.crops || []).map((crop) => crop.tower_id).filter(Boolean);
  const towers = new Set([...Object.keys(activeTemplate()), ...original.keys(), ...crops, ...corrections.keys()]);
  reviewTowers = [...towers];
  $("review-nav").hidden = !reviewTowers.length;
  $("prev-tower").disabled = $("next-tower").disabled = reviewTowers.length < 2;
  const count = (before, after) => `${before ?? "—"} → ${after ?? "—"}`;
  $("tower-options").replaceChildren(...[...towers].map((tower) => new Option(tower, tower)));
  $("tower-review-table").innerHTML = towers.size ? `<table><thead><tr><th>塔楼</th><th>模型前期 → 后期</th><th>人工前期 → 后期</th><th>人工确认新增</th></tr></thead><tbody>${[...towers].map((tower) => {
    const model = original.get(tower);
    const corrected = corrections.get(tower);
    const inc = corrected?.before_count != null && corrected.after_count != null ? `+${corrected.after_count - corrected.before_count} 层` : "—";
    return `<tr><td><button class="tower-link" type="button" data-tower="${esc(tower)}">${esc(tower)}</button></td>`
      + `<td>${esc(count(model?.before, model?.done))}</td><td>${count(corrected?.before_count, corrected?.after_count)}</td><td>${inc}</td></tr>`;
  }).join("")}</tbody></table>` : "";
  $("review-history").hidden = !reviewRows.length;
  $("review-history-items").innerHTML = reviewRows.map((row) => `<li><strong>${esc(row.tower)}</strong> ${count(row.before_count, row.after_count)} 层 · `
    + `${esc(new Date(row.saved_at).toLocaleString("zh-CN", {hour12: false}))}${row.note ? ` · ${esc(row.note)}` : ""}</li>`).join("");
  setText("review-pair", [selectedPair.project, selectedPair.camera, `${selectedPair.before_date} → ${selectedPair.after_date}`].join(" · "));
  const current = $("tower-review-form").elements.tower.value;
  if (!reviewEdited && !reviewLoading && reviewTowers.length) fillReview(towers.has(current) ? current : reviewTowers[0]);
  else highlightReview(current);
}

function reviewSelection() {
  const pair = selected;
  const key = live && pair?.camera_id && pair.before_id && pair.after_id ? `${pair.camera_id}/${pair.before_id}/${pair.after_id}` : "";
  $("tower-review").hidden = !key;
  $("review-jump").hidden = !key;
  $("review-link").hidden = !key;
  if (reviewKey !== key) {
    reviewKey = key;
    reviewRows = [];
    reviewDrafts.clear();
    reviewEdited = false;
    reviewLoading = Boolean(key);
    $("tower-review-form").reset();
    setText("review-message", "");
    if (key) refreshReviews(pair, key);
  }
  if (key) renderTowerReviews();
}

async function refreshReviews(pair, key = reviewKey) {
  try {
    const search = new URLSearchParams({before_id: pair.before_id, after_id: pair.after_id});
    const data = await requestJson(`${cameraUrl(pair.camera_id)}/reviews?${search}`);
    if (key !== reviewKey) return;
    reviewRows = data.reviews;
  } catch (error) {
    if (key === reviewKey) setText("review-message", error.message);
  } finally {
    if (key === reviewKey) {
      reviewLoading = false;
      renderTowerReviews();
    }
  }
}

async function submitReview(event) {
  event.preventDefault();
  if (!reviewKey) return;
  const pair = selected;
  const key = reviewKey;
  const button = event.target.querySelector("button[type=submit]");
  if (button.disabled || reviewLoading) return;
  const fields = new FormData(event.target);
  const draft = reviewDrafts.get(fields.get("tower"));
  if (!fields.get("before_count") && !fields.get("after_count")) {
    setText("review-message", "请填写至少一期已完成层数，再确认复核。");
    return;
  }
  const int = (name) => fields.get(name) ? Number(fields.get(name)) : null;
  button.disabled = true;
  try {
    await requestJson(cameraUrl(pair.camera_id) + "/reviews", "POST", {before_id: pair.before_id, after_id: pair.after_id,
      tower: fields.get("tower"), before_count: int("before_count"), after_count: int("after_count"), note: fields.get("note"),
      source_job_id: pair.job_id || null});
    if (key === reviewKey) {
      if (draft === reviewDrafts.get(fields.get("tower"))) {
        reviewDrafts.delete(fields.get("tower"));
        if (event.target.elements.tower.value === fields.get("tower")) reviewEdited = false;
      }
      setText("review-message", `${fields.get("tower")} 已保存人工复核，可在修改记录中查看。`);
      await refreshReviews(pair, key);
    }
    if (archiveDetail?.camera.id === pair.camera_id) loadEvaluation(pair.camera_id);
  } catch (error) {
    if (key === reviewKey) setText("review-message", error.message);
  } finally {
    button.disabled = false;
  }
}

function highlightReview(tower) {
  const index = reviewTowers.indexOf(tower);
  setText("review-current", index < 0 ? "选择塔楼" : `${tower} · ${index + 1} / ${reviewTowers.length}`);
  for (const button of $("tower-review-table").querySelectorAll("[data-tower]")) {
    button.setAttribute("aria-current", String(button.dataset.tower === tower));
  }
  const crop = selected?.crops?.find((item) => item.tower_id === tower);
  $("review-evidence").hidden = !crop;
  $("review-evidence").innerHTML = crop ? evidenceCard(crop, selected.towers?.find((row) => row.tower_id === tower)) : "";
}

function fillReview(tower) {
  const fields = $("tower-review-form").elements;
  const original = selected?.towers?.find((row) => row.tower_id === tower);
  const corrected = reviewDrafts.get(tower) || towerReviews().get(tower);
  fields.tower.value = tower;
  fields.before_count.value = corrected ? (corrected.before_count ?? "") : (original?.before ?? "");
  fields.after_count.value = corrected ? (corrected.after_count ?? "") : (original?.done ?? "");
  fields.note.value = corrected?.note || "";
  reviewEdited = reviewDrafts.has(tower);
  highlightReview(tower);
}

function showTower(tower, scroll = true) {
  fillReview(tower);
  focusedTower = tower;
  const crop = selected?.crops?.find((item) => item.tower_id === tower);
  const box = activeTemplate()[tower];
  if (crop?.before && crop?.after) {
    mode = "face";
    resetZoom();
    renderViewer();
  } else if (box && selected.images?.before && selected.images.after) {
    focusBox(box);
  } else {
    if (mode === "face" || zoom !== 1) {
      mode = "slider";
      resetZoom();
      renderViewer();
    }
    setText("review-message", "可以先框选该塔楼区域，再从此处查看局部。");
    return;
  }
  setText("review-message", reviewEdited ? "已恢复本塔未保存的修改。" : "");
  if (scroll) frame.scrollIntoView({block: "center"});
}

function moveTower(offset) {
  if (!reviewKey || !reviewTowers.length || reviewLoading) return;
  const index = reviewTowers.indexOf($("tower-review-form").elements.tower.value);
  const next = index < 0 ? 0 : (index + offset + reviewTowers.length) % reviewTowers.length;
  showTower(reviewTowers[next], false);
  $("tower-review").focus({preventScroll: true});
}

function reviewShortcut(event) {
  const section = $("tower-review");
  if (!reviewKey || section.hidden || reviewLoading || event.defaultPrevented || event.isComposing
      || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || document.querySelector("dialog[open]")) return;
  const target = event.target;
  if (target.isContentEditable || target.closest("input, textarea, select, summary, a")) return;
  if (!section.contains(target)) {
    const bounds = section.getBoundingClientRect();
    if (target !== document.body || bounds.bottom <= 0 || bounds.top >= window.innerHeight) return;
  }
  if (["ArrowLeft", "ArrowRight"].includes(event.key) && reviewTowers.length) {
    event.preventDefault();
    moveTower(event.key === "ArrowRight" ? 1 : -1);
  } else if (event.key === "Enter" && !event.repeat && !target.closest("button") && $("tower-review-form").elements.tower.value) {
    event.preventDefault();
    $("tower-review-form").requestSubmit();
  }
}

function imageDisplayRect(image) {
  const bounds = image.getBoundingClientRect();
  if (!image.naturalWidth || !bounds.width || !bounds.height) return null;
  const ratio = Math.min(bounds.width / image.naturalWidth, bounds.height / image.naturalHeight);
  const width = image.naturalWidth * ratio;
  const height = image.naturalHeight * ratio;
  return {left: bounds.left + (bounds.width - width) / 2, top: bounds.top + (bounds.height - height) / 2, width, height};
}

function updateTemplateBoxes() {
  const rect = imageDisplayRect($("roi-image"));
  const stage = $("roi-stage").getBoundingClientRect();
  const current = $("template-tower").value.trim();
  $("roi-overlays").innerHTML = !rect ? "" : Object.entries(templateDraft).map(([tower, box]) => {
    const [x, y, w, h] = box;
    return `<span class="roi-box${current === tower ? " active" : ""}" style="left:${rect.left - stage.left + x * rect.width}px;top:${rect.top - stage.top + y * rect.height}px;width:${w * rect.width}px;height:${h * rect.height}px"><b>${esc(tower)}</b></span>`;
  }).join("");
  $("template-list").innerHTML = Object.keys(templateDraft).map((tower) => `<button class="button secondary" type="button" data-edit="${esc(tower)}">${esc(tower)}</button>`).join("");
  $("template-tower-options").replaceChildren(...Object.keys(templateDraft).map((tower) => new Option(tower, tower)));
  $("remove-tower").disabled = !Object.hasOwn(templateDraft, current);
}

function templateError(message) {
  setText("template-error", message);
  $("template-error").hidden = !message;
}

function openTemplate(useSelection = false) {
  const item = useSelection ? selected : null;
  const camera = item?.camera_id ? (archiveDetail?.camera.id === item.camera_id ? archiveDetail.camera : archiveCameras.find((cam) => cam.id === item.camera_id)) : archiveDetail?.camera;
  const source = item?.images?.before || item?.images?.after || archiveDetail?.photos.at(-1)?.url;
  if (!camera || !source) return;
  templateCamera = camera;
  templateDraft = Object.assign(Object.create(null), camera.towers);
  drawing = null;
  $("template-tower").value = useSelection ? ($("tower-review-form").elements.tower.value || Object.keys(templateDraft)[0] || "") : Object.keys(templateDraft)[0] || "";
  $("roi-image").src = source;
  setText("template-caption", `${camera.project} · ${camera.name}。输入塔楼编号，在照片上拖动框选。`);
  templateError("");
  $("template-dialog").showModal();
  updateTemplateBoxes();
}

function roiPoint(event, clamp = false) {
  const rect = imageDisplayRect($("roi-image"));
  if (!rect) return null;
  const point = [(event.clientX - rect.left) / rect.width, (event.clientY - rect.top) / rect.height];
  return clamp ? point.map((v) => Math.max(0, Math.min(1, v))) : (point.every((v) => v >= 0 && v <= 1) ? point : null);
}

function updateDrawing(event) {
  if (!drawing || drawing.pointer !== event.pointerId) return;
  const point = roiPoint(event, true);
  if (!point) return;
  const [x, y] = drawing.origin;
  templateDraft[drawing.tower] = [Math.min(x, point[0]), Math.min(y, point[1]), Math.abs(x - point[0]), Math.abs(y - point[1])];
  updateTemplateBoxes();
}

function finishDrawing(event) {
  if (!drawing || drawing.pointer !== event.pointerId) return;
  if (event.type === "pointerup") updateDrawing(event);
  if (!templateDraft[drawing.tower] || Math.min(...templateDraft[drawing.tower].slice(2)) < .005 || event.type === "pointercancel") {
    if (drawing.previous) templateDraft[drawing.tower] = drawing.previous;
    else delete templateDraft[drawing.tower];
  }
  drawing = null;
  updateTemplateBoxes();
}

async function initArchive(restore) {
  $("open-archive").hidden = false;
  $("open-archive").onclick = () => {
    showArchive($("archive").hidden);
    if (!$("archive").hidden && !archiveDetail && archiveCameras.length) loadCamera(archiveCameras[0].id);
  };
  $("archive-camera").onchange = (event) => loadCamera(event.target.value);
  $("new-camera").onclick = () => $("camera-dialog").showModal();
  $("archive-upload").onclick = () => openUpload(archiveDetail?.camera.id);
  $("edit-towers").onclick = () => openTemplate();
  $("review-template").onclick = () => openTemplate(true);
  $("analyze-archive").onclick = analyzeArchivePair;
  $("upload-camera").onchange = (event) => selectUploadCamera(event.target.value);
  $("upload-previous").onchange = updateUploadOptions;
  $("tower-review-form").onsubmit = submitReview;
  $("tower-review-form").oninput = (event) => {
    reviewEdited = true;
    const fields = event.currentTarget.elements;
    const tower = fields.tower.value;
    if (event.target.name === "tower") highlightReview(tower);
    else if (tower) reviewDrafts.set(tower, {before_count: fields.before_count.value,
      after_count: fields.after_count.value, note: fields.note.value});
  };
  $("prev-tower").onclick = () => moveTower(-1);
  $("next-tower").onclick = () => moveTower(1);
  document.addEventListener("keydown", reviewShortcut);
  $("tower-review-table").onclick = (event) => {
    const tower = event.target.closest("[data-tower]");
    if (tower) {
      showTower(tower.dataset.tower);
      $("tower-review").focus({preventScroll: true});
    }
  };
  const choosePair = (name, value) => {
    archivePair[name] = value;
    if (name !== "run") archivePair.run = "";
    showArchivePair();
  };
  for (const name of ["before", "after", "run"]) $("archive-" + name).onchange = (event) => choosePair(name, event.target.value);
  $("archive-timeline").onclick = (event) => {
    const button = event.target.closest("[data-photo]");
    if (!button) return;
    const photo = archiveDetail.photos.find((item) => item.id === button.dataset.photo);
    archivePair.before = previousPhoto(archiveDetail.photos, photo.date)?.id || "";
    $("archive-before").value = archivePair.before;
    $("archive-after").value = photo.id;
    choosePair("after", photo.id);
  };
  document.querySelectorAll("[data-close]").forEach((button) => { button.onclick = () => $(button.dataset.close).close(); });
  $("camera-form").onsubmit = async (event) => {
    event.preventDefault();
    $("camera-error").hidden = true;
    try {
      const camera = await requestJson("/api/archive/cameras", "POST", Object.fromEntries(new FormData(event.target)));
      event.target.reset();
      $("camera-dialog").close();
      await refreshCameras();
      await loadCamera(camera.id);
    } catch (error) {
      setText("camera-error", error.message);
      $("camera-error").hidden = false;
    }
  };
  const editor = $("roi-stage");
  editor.onpointerdown = (event) => {
    const origin = roiPoint(event);
    if (!origin || event.button !== 0) return;
    const tower = $("template-tower").value.trim();
    if (!tower) { templateError("请先填写塔楼编号。"); $("template-tower").focus(); return; }
    templateError("");
    drawing = {origin, tower, pointer: event.pointerId, previous: Object.hasOwn(templateDraft, tower) ? templateDraft[tower] : null};
    editor.setPointerCapture(event.pointerId);
  };
  editor.onpointermove = updateDrawing;
  editor.onpointerup = editor.onpointercancel = finishDrawing;
  $("roi-image").onload = updateTemplateBoxes;
  new ResizeObserver(updateTemplateBoxes).observe(editor);
  $("template-tower").oninput = updateTemplateBoxes;
  $("template-list").onclick = (event) => {
    const button = event.target.closest("[data-edit]");
    if (button) { $("template-tower").value = button.dataset.edit; updateTemplateBoxes(); }
  };
  $("remove-tower").onclick = () => { delete templateDraft[$("template-tower").value.trim()]; updateTemplateBoxes(); };
  $("template-form").onsubmit = async (event) => {
    event.preventDefault();
    try {
      const camera = await requestJson(cameraUrl(templateCamera.id) + "/template", "PUT", {towers: templateDraft});
      if (archiveDetail?.camera.id === camera.id) archiveDetail.camera = camera;
      if (selected?.camera_id === camera.id && selected.preview) selected.tower_template = camera.towers;
      await refreshCameras();
      $("template-dialog").close();
      reviewSelection();
      archiveMessage("已保存塔楼区域，后续同机位分析会复用。");
    } catch (error) { templateError(error.message); }
  };
  try {
    await refreshCameras();
    const saved = readStored("workbench-camera");
    if (restore && saved && archiveCameras.some((item) => item.id === saved.id)) {
      showArchive();
      await loadCamera(saved.id, {choice: saved});
    } else renderArchive();
  } catch (error) { archiveMessage(error.message, true); }
}
