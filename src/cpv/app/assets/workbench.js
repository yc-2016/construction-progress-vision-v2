const $ = (id) => document.getElementById(id);
const {live, examples} = JSON.parse($("workbench-data").textContent);
const stageNames = {done: "已完成", in_progress: "进行中", not_started: "未开始", unclear: "看不清"};
const library = [...examples];
const latest = (items) => items.at(-1) ?? null;
const historyFor = (project) => library.filter((item) => item.project === project && !item.capture_only);
const photosFor = (project) => library.filter((item) => item.project === project && item.capture_only)
  .slice().sort((a, b) => a.after_date.localeCompare(b.after_date));
let project = library[0]?.project;
let selected = latest(historyFor(project));
let mode = "slider";
let taskPhoto = null;
let taskResult = null;
let taskState = null;
let activeJob = null;
let cancelPending = false;
let transferring = false;
let zoom = 1;
let panX = 0;
let panY = 0;
let panning = false;
let panStart = null;
let previewUrls = [];
const draft = {before: null, after: null};
const dialog = $("upload-dialog");
const form = $("upload-form");
const frame = $("image-frame");

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch]));
}

function dateLabel(value) {
  return /^\d{4}[-/]\d{2}[-/]\d{2}$/.test(value ?? "") ? value.replaceAll("/", "-") : "";
}

function shortDate(value, fallback = "日期未填") {
  return dateLabel(value).slice(5).replace("-", "/") || fallback;
}

function setText(id, text) {
  if ($(id).textContent !== text) $(id).textContent = text;
}

async function refreshModelStatus() {
  const button = $("refresh-model");
  const panel = $("model-status");
  button.hidden = !live;
  if (!live) {
    panel.textContent = "离线模式 · 可查看历史报告和对比本地照片，模型分析需启动本地服务。";
    return;
  }
  button.disabled = true;
  panel.setAttribute("aria-busy", "true");
  try {
    const config = await requestJson("/api/config/status");
    const model = (label, provider, name, configured, address) => {
      let host = "";
      try { host = new URL(address).host; } catch {}
      const info = [provider, name].filter(Boolean).join(" / ");
      const status = !info ? "未启用" : configured ? "密钥已配置" : "未配置密钥";
      return `<div class="model-item"><span>${label}</span><strong>${esc(info || "—")}</strong>`
        + `<span class="state-tag" data-state="${!info ? "preview" : configured ? "ready" : "warning"}">${status}</span>`
        + (host ? `<small>${esc(host)}</small>` : "") + `</div>`;
    };
    panel.innerHTML = model("主模型", config.provider, config.model, config.api_key_configured, config.base_url)
      + model("备用模型", config.fallback_provider, config.fallback_model, config.fallback_api_key_configured, config.fallback_base_url)
      + (Number.isFinite(config.job_concurrency) ? `<span>并发上限 ${config.job_concurrency}</span>` : "");
  } catch {
    panel.textContent = "无法读取模型配置，请检查本地分析服务后刷新。";
  } finally {
    panel.removeAttribute("aria-busy");
    button.disabled = false;
  }
}

$("refresh-model").onclick = refreshModelStatus;
$("guide-archive").hidden = !live;
$("guide-archive").onclick = () => {
  if ($("archive").hidden) $("open-archive").click();
  $("archive").scrollIntoView({block: "start"});
};
setText("guide-action", live ? "分析并复核" : "启用模型分析");
setText("guide-note", live ? "查看逐塔证据。需要保存历史和人工复核时，请先新建机位。" : "离线仅支持照片对比。启动本地分析服务后可识别楼层、下载报告。");

function select(item, reset = true) {
  selected = item;
  if (item && !item.preview && !item.camera_id) project = item.project;
  if (reset) {
    mode = "slider";
    focusedTower = "";
    resetZoom();
    setSplit(50);
  }
  renderHistory();
  renderPhotoHistory();
  renderViewer();
  renderOverview();
  renderTrend();
  renderDetails();
  renderTask();
  reviewSelection();
}

function renderHistory() {
  const rows = historyFor(project).slice().sort((a, b) => a.after_date.localeCompare(b.after_date));
  $("history").hidden = !rows.length || Boolean(selected?.camera_id && !$("archive").hidden);
  const options = [...new Set(library.map((item) => item.project))];
  if ([...$("project").options].map((option) => option.value).join("\0") !== options.join("\0")) {
    $("project").replaceChildren(...options.map((name) => new Option(name, name)));
  }
  $("project").value = project;
  $("periods").innerHTML = rows.map((item) => {
    if (item.demo) {
      return '<button type="button" class="period-button" data-key="' + esc(item.key)
        + '" aria-current="' + String(selected === item) + '" title="演示预置结果">'
        + '<strong>演示预置</strong><small>前期 → 后期</small><small>现成判读 · 差分网格</small></button>';
    }
    const date = shortDate(item.after_date, "日期未填");
    const number = item.count_scope === "site" && Number.isFinite(item.inc) ? String(item.count_tower) + " 新增 +" + item.inc + " 栋·层"
      : Number.isFinite(item.floors) ? String(item.count_tower || "楼层") + " " + item.floors + " 层" : "分析记录";
    const title = shortDate(item.before_date) + " → " + date;
    return '<button type="button" class="period-button" data-key="' + esc(item.key)
      + '" aria-current="' + String(selected === item) + '" title="' + esc(title) + '">'
      + '<strong>' + date + '</strong><small>' + title + '</small><small>' + esc(number) + '</small></button>';
  }).join("");
}

function renderPhotoHistory() {
  const photos = photosFor(project);
  $("photo-history").hidden = !photos.length || Boolean(selected?.camera_id && !$("archive").hidden);
  $("photo-history-list").innerHTML = photos.map((item) => {
    const count = Number.isFinite(item.floors)
      ? String(item.floors) + " / " + String(item.floors_total) + " 栋·层"
      : "待单图识别";
    const towers = (item.snapshot_towers || []).map((tower) => tower.tower_id + " " + tower.done + " 层").join(" · ");
    const historyJob = item.single_photo_job;
    const action = historyJob ? "<small class=\"single-photo-done\">"
      + (historyJob.status === "error" ? "单图识别失败" : "单图识别中 · " + esc(historyJob.completed) + "/" + esc(historyJob.total) + " 次") + "</small>"
      : item.single_photo_analysis ? "<small class=\"single-photo-done\">单图识别 · "
        + esc(item.samples) + " 次</small>"
      : live && item.camera_id && item.photo_id ? "<button type=\"button\" class=\"single-photo-run\" data-single-photo=\""
        + esc(item.key) + "\">单图识别</button>" : "";
    return "<div class=\"photo-point\" data-photo-key=\"" + esc(item.key)
      + "\" aria-current=\"" + String(selected === item) + "\" role=\"button\" tabindex=\"0\"><img loading=\"lazy\" src=\""
      + esc(item.images.after) + "\" alt=\"" + esc(item.after_date) + " 现场照片\">"
      + "<span class=\"photo-point-copy\"><strong>" + esc(item.after_date) + "</strong><b>" + count + "</b>"
      + "<small>" + esc(towers || "未能逐塔估算") + "</small>" + action + "</span></div>";
  }).join("");
}

function evidencePair(item) {
  const crop = item?.crops?.find((row) => row.tower_id === focusedTower) || item?.crops?.[0];
  if (crop?.before && crop?.after) return crop;
  const {face_before: before, face_after: after} = item?.images || {};
  return before || after ? {before, after} : null;
}

function photo(url, alt, classes = "") {
  return `<img class="${classes}" src="${esc(url)}" alt="${alt}" draggable="false">`;
}

function viewSides(before, after, labels) {
  const side = (src, caption, period) => src ? `<figure>${photo(src, period, "zoomable")}<figcaption class="photo-date">${esc(caption)}</figcaption></figure>`
    : `<figure><div class="viewer-empty">缺少${period}</div></figure>`;
  return `<div class="comparison-sides">${side(before, labels[0], "前期照片")}${side(after, labels[1], "后期照片")}</div>`;
}

function renderViewer() {
  const data = selected || {};
  const images = data.images || {};
  const dates = [dateLabel(data.before_date), dateLabel(data.after_date)];
  const context = data.preview && !data.camera_id ? (live ? "本机上传" : "本地预览") : [data.project, data.camera].filter(Boolean).join(" · ");
  const twoPhotos = Boolean(images.before && images.after);
  const period = twoPhotos && dates.some(Boolean) ? `${dates[0] || "前期"} → ${dates[1] || "后期"}` : dates.find(Boolean);
  setText("period-heading", [context, period].filter(Boolean).join("　·　") || "选择同一机位的两期照片开始对比");

  const face = evidencePair(data);
  const available = {slider: twoPhotos, side: twoPhotos, grid: Boolean(images.grid), face: Boolean(face),
    single: Boolean(images.before || images.after) && !twoPhotos};
  if (!available[mode]) mode = Object.keys(available).find((key) => available[key]) || "empty";
  $("view-tabs").hidden = ["empty", "single"].includes(mode);
  for (const button of $("view-tabs").querySelectorAll("button")) {
    const key = button.dataset.view;
    button.hidden = !available[key];
    button.setAttribute("aria-pressed", key === mode);
  }

  const captions = dates.map((date, i) => `${i === 0 ? "前期" : "后期"}${date ? ` · ${date}` : ""}`);
  frame.dataset.view = mode;
  $("scrub").hidden = mode !== "slider";
  $("zoom-tools").hidden = mode === "empty";
  if (mode === "slider") {
    frame.innerHTML = `<div class="photo-layer">${photo(images.after, "后期照片", "image-plane zoomable")}</div>`
      + `<div class="photo-layer before">${photo(images.before, "前期照片", "image-plane before zoomable")}</div>`
      + `<span class="photo-date">${esc(captions[0])}</span><span class="photo-date after">${esc(captions[1])}</span>`
      + `<span class="split-line" aria-hidden="true"></span><span class="split-knob" aria-hidden="true">↔</span>`;
  } else if (mode === "side") {
    frame.innerHTML = viewSides(images.before, images.after, captions);
  } else if (mode === "grid") {
    frame.innerHTML = photo(images.grid, "图像变化区域", "single-image zoomable");
  } else if (mode === "face") {
    frame.innerHTML = viewSides(face.before, face.after, ["前期作业面", "后期作业面"]);
  } else if (mode === "single") {
    const index = images.before ? 0 : 1;
    frame.innerHTML = photo(images.before || images.after, "机位照片", "single-image zoomable")
      + `<span class="photo-date">${esc(dates[index] || captions[index])}</span>`;
  } else {
    frame.innerHTML = data.key ? `<div class="viewer-empty">该期未保存可查看的照片</div>`
      : `<div class="viewer-empty"><strong>添加两期现场照片</strong><span>上传同一视角的前后照片，对比施工变化。</span><button class="button" type="button" data-upload>选择照片</button></div>`;
  }
  const notes = {
    slider: data.preview && !data.aligned ? "原图预览 · 拖动滑块查看两期照片" : "前期在左，后期在右 · 拖动分隔线查看变化",
    side: data.preview && !data.aligned ? "原图预览" : "前期在左，后期在右",
    grid: "红色网格标记像素变化区域",
    face: face?.tower_id ? `作业面 · ${face.tower_id}` : "作业面局部照片",
    single: "机位照片原图",
  };
  setText("viewer-note", notes[mode] || "");
}

function meter(id, value, label) {
  const bar = $(id);
  bar.hidden = !Number.isFinite(value);
  if (!bar.hidden) {
    bar.value = value;
    bar.setAttribute("aria-label", label);
  }
}

function renderOverview() {
  const data = selected || {};
  const hasCount = Number.isFinite(data.floors);
  const hasTotal = Number.isFinite(data.floors_total) && data.floors_total > 0;
  const siteCount = data.count_scope === "site";
  const towerRows = (data.towers || []).filter((tower) => tower.tower_id);
  const pct = (value) => Number.isFinite(value) ? `${value.toFixed(1)}%` : "—";
  const format = (number, unit) => `${number} <small>${unit}</small>`;
  const displayedCount = hasTotal ? String(data.floors) + " / " + String(data.floors_total) : data.floors;
  $("structure-count").innerHTML = hasCount ? format(displayedCount, siteCount ? "栋·层" : "层") : "—";
  $("tower-label").hidden = !data.count_tower;
  setText("tower-label", data.count_tower || "");
  setText("structure-percent", pct(data.struct_pct));
  meter("structure-bar", data.struct_pct, "主体结构完成度");
  const note = data.demo ? "演示预置判读：塔冠爬模上移约一层，核心筒新浇筑一段墙体。切到「变化区域」看差分网格，明细见下方判读。"
    : hasCount && !hasTotal ? "填写图纸总层数后可计算完成度" : (data.count_is_estimated ? "总层数为估计值" : "");
  $("structure-note").hidden = !note;
  setText("structure-note", note);
  setText("weighted-percent", pct(data.progress));
  meter("weighted-bar", data.progress, "加权进度（保守）");
  const hasIncrease = Number.isFinite(data.inc);
  const unit = siteCount ? "栋·层" : "层";
  setText("increment", hasIncrease ? "+" + data.inc + " " + unit : "—");
  setText("rate", hasIncrease && data.days > 0 ? (data.inc * 30 / data.days).toFixed(1) + " " + unit + "/月" : "—");
  $("tower-quick").hidden = !siteCount || towerRows.length < 2;
  if (!$("tower-quick").hidden) {
    const body = towerRows.map((tower) => "<tr><th scope=\"row\">" + esc(tower.tower_id) + "</th><td>"
      + esc(tower.before ?? "—") + "</td><td>" + esc(tower.done ?? "—") + "</td><td>"
      + (tower.inc == null ? "—" : "+" + esc(tower.inc)) + "</td></tr>").join("");
    $("tower-quick").innerHTML = "<table><thead><tr><th>塔楼</th><th>前期</th><th>后期</th><th>新增</th></tr></thead>"
      + "<tbody>" + body + "</tbody><tfoot><tr><th>合计</th><td>—</td><td>" + esc(data.floors ?? "—")
      + "</td><td>" + (data.inc == null ? "—" : "+" + esc(data.inc)) + "</td></tr></tfoot></table>";
  }
  const state = $("comparison-state");
  state.hidden = !data.key;
  state.dataset.state = data.preview ? "preview" : "ready";
  state.textContent = data.demo ? "演示预置结果" : data.capture_only ? "现场照片" : data.preview ? (data.aligned ? "配准完成" : "原图预览") : "已分析";
  $("getting-started").hidden = Boolean(selected);
  $("overview-metrics").hidden = !selected;
  $("overview-title").textContent = !selected ? "开始第一次对比" : data.capture_only
    ? (data.single_photo_analysis ? "单图楼层识别" : "现场照片 · 待识别") : "本期施工进度";
  const review = data.review || [];
  $("review").hidden = !review.length;
  $("review").open = false;
  setText("review-title", `${review.length} 项待复核`);
  $("review-list").innerHTML = review.map((reason) => `<li>${esc(reason)}</li>`).join("");
  setText("quality", data.quality && data.quality !== "—" ? `配准质量 ${data.quality}` : "");
  $("report-link").hidden = !data.report_url;
  if (data.report_url) $("report-link").href = data.report_url;
  const singleAction = $("single-photo-analyze");
  const isSingleCapture = Boolean(live && data.capture_only && data.camera_id && data.photo_id);
  singleAction.hidden = !isSingleCapture;
  singleAction.textContent = data.single_photo_analysis ? "重新单图识别" : "对这张照片单独做楼层识别";
  if (isSingleCapture) {
    singleAction.disabled = Boolean(activeJob || transferring);
    singleAction.onclick = () => startSinglePhoto(data);
  }
  $("single-photo-report").hidden = !data.single_photo_report_url;
  if (data.single_photo_report_url && data.single_photo_report_url === data.report_url) $("report-link").hidden = true;
  if (data.single_photo_report_url) $("single-photo-report").href = data.single_photo_report_url;
}

function trendRows() {
  const candidates = library.filter((item) => !item.preview && (selected.camera_id && item.camera_id
    ? item.camera_id === selected.camera_id : selected.camera && item.project === selected.project && item.camera === selected.camera));
  if (selected.camera_id && archiveDetail?.camera.id === selected.camera_id) {
    const dates = new Map(archiveDetail.photos.map((photo) => [photo.id, photo.date]));
    const runs = archiveDetail.comparisons.filter((run) => run.status === "done").sort((first, second) => first.started - second.started);
    for (const run of runs) candidates.push({...run, after_date: dates.get(run.after_id)});
  }
  candidates.push(selected);
  const valid = candidates.filter((item) => dateLabel(item.after_date) && Number.isFinite(item.floors));
  const reference = Number.isFinite(selected.floors) ? selected : latest(valid);
  const byDate = new Map();
  for (const item of valid) {
    if ((item.count_scope === "site") !== (reference.count_scope === "site") || (item.count_tower || "") !== (reference.count_tower || "")) continue;
    byDate.set(dateLabel(item.after_date), item.floors);
  }
  return {reference, rows: [...byDate].sort(([first], [second]) => first.localeCompare(second))};
}

function renderTrend() {
  $("trend").hidden = !selected?.camera_id && !selected?.camera;
  if ($("trend").hidden) return;
  const {reference, rows} = trendRows();
  const unit = reference?.count_scope === "site" ? "栋·层" : "层";
  setText("trend-scope", [selected.project, selected.camera, reference?.count_tower, unit].filter(Boolean).join(" · "));
  const plot = $("trend-plot");
  plot.hidden = rows.length < 2;
  $("trend-empty").hidden = !plot.hidden;
  if (plot.hidden) return;
  const canvas = $("trend-chart");
  const context = canvas.getContext("2d");
  const description = rows.map(([date, floors]) => `${date}：${floors} ${unit}`).join("；");
  canvas.setAttribute("aria-label", description);
  canvas.textContent = description;
  if (!context) return;
  const width = Math.max(plot.clientWidth, rows.length * 92 + 42);
  const height = 205;
  const ratio = window.devicePixelRatio || 1;
  canvas.style.width = `${width}px`;
  canvas.style.height = `${height}px`;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  context.scale(ratio, ratio);
  context.font = "12px system-ui, sans-serif";
  context.textAlign = "right";
  const step = Math.max(1, Math.ceil(Math.max(...rows.map(([, floors]) => floors)) / 4));
  const baseline = height - 38;
  const level = (value) => baseline - (baseline - 30) * value / (step * 4);
  for (let tick = 0; tick <= 4; tick++) {
    const top = level(tick * step);
    context.fillStyle = "#586c64";
    context.fillText(String(tick * step), 35, top + 4);
    context.fillStyle = "#e2ebe5";
    context.fillRect(44, top, width - 60, 1);
  }
  const points = rows.map(([date, floors], index) => ({date, floors, top: level(floors),
    left: 75 + (width - 124) * index / (rows.length - 1)}));
  context.beginPath();
  for (const point of points) context.lineTo(point.left, point.top);
  context.strokeStyle = "#196b52";
  context.lineWidth = 2.5;
  context.stroke();
  context.textAlign = "center";
  for (const point of points) {
    const current = point.date === dateLabel(selected.after_date);
    context.beginPath();
    context.arc(point.left, point.top, current ? 6 : 4, 0, Math.PI * 2);
    context.fillStyle = current ? "#ab5c10" : "#196b52";
    context.fill();
    context.fillText(String(point.floors), point.left, point.top - 12);
    if (!current) context.fillStyle = "#586c64";
    context.fillText(point.date, point.left, baseline + 23);
  }
  const focus = points.find((point) => point.date === dateLabel(selected.after_date)) || points.at(-1);
  plot.scrollLeft = focus.left - plot.clientWidth / 2;
}

new ResizeObserver(renderTrend).observe($("trend"));

function evidenceCard(crop, tower) {
  const name = crop.tower_id || "作业面";
  const figures = ["before", "after"].filter((period) => crop[period]).map((period) => {
    const before = period === "before";
    const date = dateLabel(before ? selected.before_date : selected.after_date);
    const count = before ? tower?.before : tower?.done;
    const caption = [before ? "前期" : "后期", date].filter(Boolean).join(" · ");
    return `<figure><img loading="lazy" src="${esc(crop[period])}" alt="${esc(name)} ${caption}作业面">`
      + `<figcaption>${caption}<strong>${count == null ? "" : `${esc(count)} 层`}</strong></figcaption></figure>`;
  }).join("");
  const increment = Number.isFinite(tower?.inc) ? `<span class="state-tag">本期 ${tower.inc >= 0 ? "+" : ""}${tower.inc} 层</span>` : "";
  return `<article class="evidence-card"><header><strong>${esc(name)}</strong>${increment}</header>`
    + `<div class="evidence-pair">${figures}</div>${tower?.part ? `<p>参照位置 · ${esc(tower.part)}</p>` : ""}</article>`;
}

function renderDetails() {
  const data = selected || {};
  const {stages = [], towers = [], snapshot_towers: snapshotTowers = [], summary, changes = [], risks = []} = data;
  const crops = data.crops?.length ? data.crops : (evidencePair(data) ? [evidencePair(data)] : []);
  const visible = Boolean(stages.length || towers.length || snapshotTowers.length || summary || crops.length || changes.length || risks.length);
  $("details").hidden = $("details-link").hidden = !visible;
  if (!visible) return;
  setText("details-meta", data.samples ? `${data.samples} 次采样` : "");
  const section = (title, body, open = false) => `<details${open ? " open" : ""}><summary>${title}</summary>${body}</details>`;
  const table = (head, rows) => `<div class="table-scroll"><table><thead><tr>${head.map((label) => `<th scope="col">${label}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>`;
  const stageTable = stages.length ? section("工序判读", table(["工序", "状态", "可见证据"], stages.map((entry) => {
    const status = Object.hasOwn(stageNames, entry.status) ? entry.status : "unclear";
    return `<tr><td>${esc(entry.name)}</td><td><span class="stage-status ${status}">${stageNames[status]}</span></td><td>${esc(entry.evidence) || "—"}</td></tr>`;
  }).join("")), true) : "";
  const towerTable = towers.length ? section("逐塔楼层（模型分别计数）", table(["塔楼", "前期", "后期", "本塔新增", "参照位置"], towers.map((entry) => `<tr>`
    + [entry.tower_id, entry.before, entry.done, entry.inc, entry.part].map((value) => `<td>${esc(value ?? "—")}</td>`).join("") + `</tr>`).join("")
      + (data.count_scope === "site" ? `<tr class="site-total"><th scope="row">${esc(data.count_tower)}</th><td>—</td><td>${data.floors}</td><td>+${data.inc}</td><td>全场逐塔相加</td></tr>` : ""))) : "";
  const snapshotTable = snapshotTowers.length ? section("逐塔楼层估算",
    table(["塔楼", "已完成"], snapshotTowers.map((tower) => "<tr><td>" + esc(tower.tower_id)
      + "</td><td>" + esc(String(tower.done) + " 层") + "</td></tr>").join(""))) : "";
  const towerById = new Map([...snapshotTowers, ...towers].map((tower) => [tower.tower_id, tower]));
  const evidence = crops.length ? section("作业面证据", `<div class="evidence-grid">${crops.map((crop) =>
    evidenceCard(crop, towerById.get(crop.tower_id))).join("")}</div>`, true) : "";
  const changeList = changes.length ? section("本期变化", `<ul>${changes.map((item) => `<li><strong>${esc(item.where)}</strong> ${esc(item.what)}</li>`).join("")}</ul>`) : "";
  const riskList = risks.length ? section("模型提示", `<ul>${risks.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>`) : "";
  const demoGallery = data.demo ? section("演示图集（全景 · 热力图 · 四期对照）",
    `<div class="evidence-grid">${[["前后对照全景", data.images?.panorama], ["相似度热力图", data.images?.heatmap],
      ["四期封顶进度对照", data.images?.four_periods]].filter(([, src]) => src).map(([label, src]) =>
      `<article class="evidence-card"><header><strong>${esc(label)}</strong></header>`
      + `<img src="${esc(src)}" alt="${esc(label)}" style="width:100%;border-radius:8px"></article>`).join("")}</div>`, true) : "";
  $("details-content").innerHTML = `${summary ? `<p>${esc(summary)}</p>` : ""}${demoGallery}${snapshotTable}${stageTable}${towerTable}${evidence}${changeList}${riskList}`;
}

function renderTask() {
  const current = taskState;
  const busy = Boolean(activeJob || transferring);
  $("open-upload").innerHTML = busy ? "查看本次分析" : '<span class="up-arrow" aria-hidden="true">↑</span> 上传两期照片';
  $("single-photo-analyze").disabled = busy;
  $("task").hidden = !current;
  if (!current) return;
  $("task").dataset.status = current.status;
  const cancelling = activeJob && (cancelPending || current.cancelRequested);
  const titles = {error: "分析失败", cancelled: "已取消", done: "分析完成"};
  setText("task-title", titles[current.status] || "分析进度");
  setText("task-message", cancelling ? "正在取消，等待当前步骤结束…" : current.message);
  $("cancel-task").hidden = !activeJob || !(current.cancelAvailable || cancelling);
  $("cancel-task").disabled = Boolean(cancelling);
  setText("cancel-task", cancelling ? "取消中…" : "取消任务");
  $("task-action-error").hidden = !activeJob || !$("task-action-error").textContent;
  $("sample-progress").hidden = !current.total;
  if (current.total) {
    $("sample-bar").max = current.total;
    $("sample-bar").value = current.completed;
    setText("sample-count", `${current.completed} / ${current.total} 次 · ${Math.round(current.completed / current.total * 100)}%`);
  }
  const elapsed = Math.floor(current.elapsed || 0);
  setText("task-elapsed", elapsed ? (elapsed < 60 ? `${elapsed} 秒` : `${Math.floor(elapsed / 60)} 分 ${elapsed % 60} 秒`) : "");
  $("view-task").hidden = !(taskPhoto || taskResult) || selected === (taskResult || taskPhoto);
  $("retry-task").hidden = busy || !current.retryId;
  $("dismiss-task").hidden = busy;
  const single = current.mode === "single_photo";
  const phases = single ? ["queued", "model", "report"] : ["upload", "align", "model", "report"];
  const phase = current.phase === "queued" && !single ? "align" : current.phase === "single_model" ? "model" : current.phase;
  const index = phase === "done" ? phases.length : Math.max(0, phases.indexOf(phase));
  const labels = single ? ["等待分析", "单图识别", "生成报告"]
    : ["上传照片", current.phase === "queued" ? "等待配准" : "配准差分", "模型判读", "生成报告"];
  $("task-steps").innerHTML = phases.map((key, i) => {
    const active = current.status === "error" ? "failed" : current.status === "cancelled" ? "cancelled" : "current";
    const state = i < index ? "done" : (i === index ? active : "pending");
    let value = i < index ? 100 : 0;
    if (i === index && state === "current") {
      if (key === "upload") value = current.uploadPercent;
      else if (key === "model" && current.completed > 0) value = 100 * current.completed / current.total;
      else value = undefined;
    }
    return `<li data-state="${state}"${state === "current" ? ' aria-current="step"' : ""}>`
      + `<progress class="meter structure" max="100"${value === undefined ? "" : ` value="${value}"`} aria-label="${labels[i]}"></progress>${labels[i]}</li>`;
  }).join("");
}

function setTask(update) {
  taskState = update;
  renderTask();
}

function setSplit(value) {
  $("split").value = value;
  frame.style.setProperty("--split", `${value}%`);
}

function setZoom(value, x = panX, y = panY) {
  zoom = Math.min(5, Math.max(1, value));
  const screen = frame.getBoundingClientRect();
  const bound = (delta, length) => Math.max(-length * zoom / 2, Math.min(length * zoom / 2, delta));
  panX = zoom === 1 ? 0 : bound(x, screen.width);
  panY = zoom === 1 ? 0 : bound(y, screen.height);
  if (zoom === 1) panning = false;
  for (const [name, css] of [["--zoom", zoom], ["--pan-x", `${panX}px`], ["--pan-y", `${panY}px`]]) frame.style.setProperty(name, css);
  frame.dataset.pan = panning;
  setText("zoom-label", `${Math.round(zoom * 100)}%`);
  $("zoom-out").disabled = $("pan-mode").disabled = zoom === 1;
  $("zoom-in").disabled = zoom === 5;
  $("pan-mode").setAttribute("aria-pressed", String(panning));
}

function resetZoom() {
  panning = false;
  panStart = null;
  setZoom(1);
}

function focusBox(box) {
  mode = "slider";
  resetZoom();
  renderViewer();
  const image = frame.querySelector(".image-plane.before");
  if (!image) return;
  const focus = () => {
    if (!image.isConnected) return;
    const fitted = imageDisplayRect(image);
    if (!fitted) return;
    const area = frame.getBoundingClientRect();
    const [x, y, w, h] = box;
    const factor = Math.min(5, Math.max(1.2, Math.min(area.width / (w * fitted.width), area.height / (h * fitted.height)) * .8));
    const dx = fitted.left - area.left + (x + w / 2) * fitted.width - area.width / 2;
    const dy = fitted.top - area.top + (y + h / 2) * fitted.height - area.height / 2;
    setSplit(50);
    setZoom(factor, -factor * dx, -factor * dy);
  };
  if (image.complete) focus();
  else image.addEventListener("load", focus, {once: true});
}

function splitFromPointer(event) {
  const bounds = frame.getBoundingClientRect();
  setSplit(Math.round(Math.min(100, Math.max(0, 100 * (event.clientX - bounds.left) / bounds.width))));
}

$("split").addEventListener("input", (event) => setSplit(event.target.value));
$("zoom-in").onclick = () => setZoom(zoom * 1.25);
$("zoom-out").onclick = () => setZoom(zoom / 1.25);
$("zoom-reset").onclick = resetZoom;
$("pan-mode").onclick = () => { panning = !panning; setZoom(zoom); };
frame.addEventListener("pointerdown", (event) => {
  if (panning && mode !== "empty" && event.button === 0) {
    panStart = {x: event.clientX - panX, y: event.clientY - panY};
    frame.setPointerCapture(event.pointerId);
  } else if (mode === "slider" && event.button === 0) {
    frame.setPointerCapture(event.pointerId);
    splitFromPointer(event);
  }
});
frame.addEventListener("pointermove", (event) => {
  if (!frame.hasPointerCapture(event.pointerId)) return;
  if (panStart) setZoom(zoom, event.clientX - panStart.x, event.clientY - panStart.y);
  else if (mode === "slider") splitFromPointer(event);
});
for (const event of ["pointerup", "pointercancel", "lostpointercapture"]) frame.addEventListener(event, () => { panStart = null; });
frame.addEventListener("click", (event) => { if (event.target.closest("[data-upload]")) openUpload(); });
$("view-tabs").addEventListener("click", (event) => {
  const button = event.target.closest("[data-view]");
  if (button) {
    mode = button.dataset.view;
    resetZoom();
    renderViewer();
  }
});
$("project").addEventListener("change", (event) => select(latest(historyFor(event.target.value))));
$("periods").addEventListener("click", (event) => {
  const button = event.target.closest("[data-key]");
  if (button) select(library.find((item) => item.key === button.dataset.key));
});
$("photo-history-list").addEventListener("click", (event) => {
  const analyze = event.target.closest("[data-single-photo]");
  if (analyze) {
    const item = library.find((entry) => entry.key === analyze.dataset.singlePhoto);
    if (item) startSinglePhoto(item);
    return;
  }
  const button = event.target.closest("[data-photo-key]");
  if (button) select(library.find((item) => item.key === button.dataset.photoKey));
});

function rememberJob(id) {
  try {
    if (id) localStorage.setItem("progress-job", id);
    else localStorage.removeItem("progress-job");
  } catch {}
}

function openUpload(cameraId) {
  if (activeJob || transferring) {
    showTask();
    return;
  }
  setFormError("");
  if (live) configureArchiveUpload(typeof cameraId === "string" ? cameraId : undefined);
  if (!dialog.open) dialog.showModal();
}

function showTask() {
  if (taskPhoto || taskResult) select(taskResult || taskPhoto, false);
  $("task").scrollIntoView({block: "nearest"});
}

function setFormError(message) {
  setText("form-error", message);
  $("form-error").hidden = !message;
}

function setFile(period, file) {
  if (file && ((!file.type.startsWith("image/") && file.type !== "" && file.type !== "application/octet-stream") || !file.size)) {
    setFormError("请选择可读取的图片文件");
    return;
  }
  setFormError("");
  if (draft[period]) URL.revokeObjectURL(draft[period].url);
  draft[period] = file ? {file, url: URL.createObjectURL(file)} : null;
  const slot = form.querySelector(`[data-period="${period}"]`);
  const img = slot.querySelector("img");
  img.hidden = !file;
  if (file) img.src = draft[period].url;
  else img.removeAttribute("src");
  slot.querySelector(".slot-placeholder").hidden = Boolean(file);
  const fileName = slot.querySelector(".file-name");
  fileName.hidden = !file;
  fileName.textContent = file?.name || "";
}

for (const period of ["before", "after"]) {
  const input = $(`${period}-file`);
  const slot = form.querySelector(`[data-period="${period}"]`);
  slot.addEventListener("click", () => input.click());
  input.addEventListener("change", () => { if (input.files[0]) setFile(period, input.files[0]); });
  slot.addEventListener("dragover", (event) => {
    event.preventDefault();
    if (!transferring) slot.dataset.drag = "true";
  });
  slot.addEventListener("dragleave", () => { delete slot.dataset.drag; });
  slot.addEventListener("drop", (event) => {
    event.preventDefault();
    delete slot.dataset.drag;
    if (!transferring && event.dataTransfer.files[0]) setFile(period, event.dataTransfer.files[0]);
  });
}

$("open-upload").addEventListener("click", openUpload);
$("close-upload").addEventListener("click", () => dialog.close());
$("view-task").addEventListener("click", showTask);
$("dismiss-task").addEventListener("click", () => setTask(null));

function updatePreview(pair, images, aligned, id, towers) {
  if (!images) return;
  const old = taskPhoto;
  if (old?.images.before === images.before && old?.images.after === images.after && old?.images.grid === images.grid && old?.job_id === id) return;
  taskPhoto = {...pair, key: "preview", preview: true, aligned, images, job_id: id, tower_template: towers || pair?.tower_template};
  if (selected === old || !selected) select(taskPhoto, false);
}

function releasePreviews() {
  previewUrls.forEach((url) => URL.revokeObjectURL(url));
  previewUrls = [];
}

function uploadPair(data) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/analyze");
    xhr.responseType = "json";
    xhr.upload.addEventListener("progress", (event) => {
      if (!event.lengthComputable) return;
      const pct = Math.min(100, Math.round(event.loaded / event.total * 100));
      $("transfer-bar").value = pct;
      setText("transfer-label", pct === 100 ? "照片上传完成，正在创建任务" : `正在上传照片 · ${pct}%`);
      setTask({phase: "upload", status: "uploading", message: $("transfer-label").textContent, uploadPercent: pct});
    });
    xhr.addEventListener("load", () => {
      if (xhr.status >= 200 && xhr.status < 300 && xhr.response) resolve(xhr.response);
      else reject(new Error(errorMessage(xhr.response?.detail || xhr.response, "上传失败，请检查照片和分析设置")));
    });
    xhr.addEventListener("error", () => reject(new Error("无法连接本地分析服务，请重试")));
    xhr.send(data);
  });
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (transferring || activeJob) return;
  const data = new FormData(form);
  const upload = archiveUploadPair(data);
  if ((!draft.before && upload.fromDisk) || !draft.after) {
    setFormError(upload.fromDisk ? "请各选择一张前期和后期照片" : "请选择新一期照片");
    return;
  }
  const pair = {before_date: upload.before_date, after_date: upload.after_date, before_id: upload.before_id,
    camera_id: upload.camera?.id, project: upload.camera?.project, camera: upload.camera?.name};
  if (pair.before_date && pair.after_date && pair.before_date > pair.after_date) {
    setFormError("请确认前期拍摄日期早于后期日期或与其相同");
    return;
  }
  setFormError("");
  taskResult = null;
  releasePreviews();
  const afterUrl = URL.createObjectURL(draft.after.file);
  const beforeUrl = upload.fromDisk ? URL.createObjectURL(draft.before.file) : upload.previous?.url;
  previewUrls = upload.fromDisk ? [beforeUrl, afterUrl] : [afterUrl];
  updatePreview(pair, {before: beforeUrl, after: afterUrl}, false);
  select(taskPhoto);
  if (!live) {
    dialog.close();
    return;
  }
  if (upload.fromDisk) data.set("before", draft.before.file);
  else data.delete("before_date");
  data.set("after", draft.after.file);
  data.delete("previous_photo");
  if (!upload.fromDisk && $("upload-previous").value) data.set("before_photo_id", $("upload-previous").value);
  if (!data.get("total_floors")) data.delete("total_floors");
  data.set("no_count", String(form.elements.no_count.checked));
  transferring = true;
  $("submit-upload").disabled = true;
  $("upload-transfer").hidden = false;
  $("transfer-bar").removeAttribute("value");
  setText("transfer-label", "正在上传照片");
  setTask({phase: "upload", status: "uploading", message: "正在上传照片"});
  try {
    const reply = await uploadPair(data);
    dialog.close();
    if (reply.photo) {
      const archived = photoPair(upload.camera, reply.before, reply.photo);
      updatePreview(archived, archived.images, false, reply.job_id);
      if (!reply.job_id) {
        releasePreviews();
        resetUpload();
        setTask(null);
        await syncArchiveJob(archived, null, true);
        archiveMessage("已保存该期照片。上传后续一期即可对比。");
        return;
      }
      syncArchiveJob(archived, reply.job_id, true);
    }
    startJob(reply.job_id, "照片已就绪，等待分析");
  } catch (error) {
    setFormError(error.message);
    setTask({phase: "upload", status: "error", message: error.message});
  } finally {
    transferring = false;
    $("submit-upload").disabled = false;
    $("upload-transfer").hidden = true;
    renderTask();
  }
});

function resetUpload() {
  form.reset();
  setFile("before", null);
  setFile("after", null);
}

function startJob(id, message = "等待分析", restore = false) {
  activeJob = id;
  cancelPending = false;
  setText("task-action-error", "");
  rememberJob(id);
  setTask({phase: "queued", status: "queued", message});
  setPairControls();
  poll(id, restore);
}

function errorMessage(error, fallback) {
  const hints = {
    UNSUPPORTED_VISION: "当前模型不支持图片，请改用视觉模型。",
    IMAGE_TOO_LARGE: "图片过大，请压缩后重新上传。",
    RATE_LIMIT: "模型请求过于频繁，请稍后重试。",
    TIMEOUT: "模型请求超时，请检查网络后重试。",
    SERVER_5XX: "模型服务暂不可用，请稍后重试。",
    JSON_INVALID: "模型返回的格式无效，请重试或检查模型配置。",
    AUTH: "模型认证失败，请检查接口密钥。",
    BAD_REQUEST: "模型请求参数有误，请检查模型和接口地址。",
    SOURCE_MISSING: "找不到原始照片，请重新上传。",
    ALIGNMENT_FAILED: "照片配准失败，请检查拍摄角度和固定参照物。",
    CONFIG_INVALID: "模型配置无效，请修正后重试。",
    INTERNAL: "分析服务出错，请检查服务日志。",
    NOT_FOUND: "任务不存在，请重新提交。",
    JOB_CONFLICT: "任务状态已变化，请刷新进度。",
  };
  const message = typeof error === "string" ? error : error?.message;
  if (/[\u4e00-\u9fff]/.test(message)) return [message, error?.action].filter(Boolean).join("；");
  return Object.hasOwn(hints, error?.error_code) ? hints[error.error_code] : fallback;
}

function jobStatus(job) {
  const state = job.state || job.status;
  return ({failed: "error", aligning: "running", reading: "running", aggregating: "running"})[state] || state;
}

function jobTask(id, job) {
  const progress = job.analysis || {};
  const state = job.state || job.status;
  const status = jobStatus(job);
  const phases = {aligning: "align", reading: "model", aggregating: "report", done: "done", queued: "queued"};
  const total = Math.max(0, Number(job.samples_total ?? progress.total_samples ?? progress.samples_total) || 0);
  const completed = Math.min(total, Math.max(0, Number(job.completed_samples ?? progress.completed_samples) || 0));
  const phase = phases[state] || progress.phase || job.phase || (completed ? "model" : "queued");
  const messages = {queued: "排队等待分析", align: "正在配准照片", model: "正在进行模型判读", report: "正在生成报告", done: "结果已就绪"};
  let message = progress.message || job.message || messages[phase] || "正在分析";
  if (status === "error") {
    const detail = {error_code: job.error_code, ...(typeof job.error === "string" ? {message: job.error} : job.error)};
    message = errorMessage(detail, errorMessage(job.message, "分析失败，请检查模型配置和照片后重试。"));
    if (job.error_code) message += `（${job.error_code}）`;
  } else if (status === "cancelled") {
    message = job.retry_available ? "任务已停止，可点击重试分析。" : "任务已停止。";
  }
  return {status, mode: job.mode || "pair", phase, elapsed: job.elapsed, completed, total, message,
    cancelAvailable: job.cancel_available, cancelRequested: job.cancel_requested, retryId: job.retry_available ? id : null};
}

function jobResult(id, job) {
  const result = job.result;
  return {...job.pair, ...result, key: `upload-${id}`, upload: true, job_id: id,
    project: job.pair?.project || "本机上传", tower_template: job.tower_template,
    floors_total: result.total, struct_pct: result.structure_pct};
}

async function applySinglePhotoResult(source, result, state, front = true) {
  const photoId = result.photo_id || source?.photo_id || source?.after_id;
  const old = library.findIndex((entry) => entry.capture_only && entry.photo_id === photoId);
  const row = {...source, ...result, key: library[old]?.key || result.key || photoId, photo_id: photoId,
    preview: false, capture_only: true, single_photo_analysis: true,
    snapshot_towers: result.snapshot_towers || result.towers || [], single_photo_report_url: result.report_url || source?.single_photo_report_url};
  if (old >= 0) library.splice(old, 1, row); else library.push(row);
  row.single_photo_job = null;
  taskResult = row;
  taskPhoto = null;
  activeJob = null;
  rememberJob(null);
  if (front) select(row, false);
  else renderPhotoHistory();
  setTask(state || {phase: "done", status: "done", mode: "single_photo", message: "单图识别完成"});
  setPairControls();
  if (!front && archiveDetail?.camera.id !== row.camera_id) return;
  try {
    await refreshCameras();
    await loadCamera(row.camera_id, {choice: front ? {before: "", after: row.photo_id} : archivePair, follow: false});
  } catch (error) { archiveMessage(error.message, true); }
}

async function startSinglePhoto(item) {
  if (activeJob || transferring || !item.camera_id || !item.photo_id) return;
  transferring = true;
  renderTask();
  setPairControls();
  try {
    const endpoint = cameraUrl(item.camera_id) + "/photos/" + encodeURIComponent(item.photo_id) + "/analyze";
    const floorTotal = Number($("archive-floors").value || 0);
    const result = await requestJson(endpoint, "POST", {samples: 3, total_floors: floorTotal,
      force: Boolean(item.single_photo_analysis)});
    if (result.cached) {
      await applySinglePhotoResult(item, result.photo);
      return;
    }
    taskPhoto = item;
    taskResult = null;
    select(item, false);
    startJob(result.job_id, "正在识别单张照片");
  } catch (error) { setTask({phase: "queued", mode: "single_photo", status: "error", message: error.message}); }
  finally {
    transferring = false;
    renderTask();
    setPairControls();
  }
}

async function continueJob(id) {
  if (!id || activeJob || transferring) return;
  transferring = true;
  renderTask();
  setPairControls();
  try {
    const result = await requestJson(`/api/job/${encodeURIComponent(id)}/retry`, "POST");
    taskResult = null;
    if (selected?.job_id === id && selected.preview) taskPhoto = selected;
    if (taskPhoto?.job_id === id) select(taskPhoto, false);
    startJob(result.job_id || id, "等待重新分析");
  } catch (error) {
    setTask({...taskState, status: "error", message: error.message, retryId: id});
  } finally {
    transferring = false;
    renderTask();
    setPairControls();
  }
}

$("retry-task").onclick = () => continueJob(taskState?.retryId);
$("cancel-task").onclick = async () => {
  const id = activeJob;
  if (!id || cancelPending || taskState?.cancelRequested || !taskState?.cancelAvailable) return;
  cancelPending = true;
  setText("task-action-error", "");
  renderTask();
  try {
    await requestJson(`/api/job/${encodeURIComponent(id)}/cancel`, "POST");
  } catch (error) {
    if (id !== activeJob) return;
    cancelPending = false;
    setText("task-action-error", `取消失败：${error.message}`);
    renderTask();
  }
};

async function poll(jobId, restore = false) {
  try {
    const response = await fetch(`/api/job/${encodeURIComponent(jobId)}`, {cache: "no-store"});
    if (activeJob !== jobId) return;
    if (response.status === 404) {
      activeJob = null;
      rememberJob(null);
      setTask({phase: "queued", status: "error", message: "该任务已无法读取，可重新上传"});
      setPairControls();
      return;
    }
    if (!response.ok) throw new Error("status unavailable");
    const job = await response.json();
    if (activeJob !== jobId) return;
    const state = jobTask(jobId, job);
    if (state.status === "done") {
      if (job.mode === "single_photo" && job.result?.photo) {
        await applySinglePhotoResult(taskPhoto || job.pair, job.result.photo, state, selected === taskPhoto || restore);
        return;
      }
      const front = selected === taskPhoto || restore;
      taskResult = jobResult(jobId, job);
      if (!taskResult.camera_id && !library.some((item) => item.key === taskResult.key)) library.push(taskResult);
      activeJob = null;
      if (front) select(taskResult, false);
      else renderHistory();
      taskPhoto = null;
      releasePreviews();
      resetUpload();
      if (taskResult.camera_id) {
        rememberJob(null);
        syncArchiveJob(job.pair, jobId, front);
      } else if (taskResult.capture_only && taskResult.photo_id) {
        taskResult.single_photo_analysis = true;
        taskResult.single_photo_report_url = taskResult.report_url;
        taskResult.snapshot_towers = taskResult.towers || [];
        taskResult.summary = "该日期现场照片已完成单图识别。";
      }
      setTask(state);
      setPairControls();
      return;
    }
    if (job.mode === "single_photo" && job.pair && !taskPhoto) {
      taskPhoto = {...job.pair, key: `single-${jobId}`, capture_only: true, photo_id: job.pair.after_id, job_id: jobId};
      if (restore) select(taskPhoto, false);
    } else if (job.mode !== "single_photo" && (job.comparison || job.pair?.images)) {
      updatePreview(job.pair, job.comparison || job.pair.images, Boolean(job.comparison), jobId, job.tower_template);
      if (restore && taskPhoto) select(taskPhoto, false);
    }
    if (["error", "cancelled"].includes(state.status)) {
      activeJob = null;
      if (!state.retryId) rememberJob(null);
      syncArchiveJob(job.pair, jobId, restore || selected === taskPhoto);
      setPairControls();
    } else {
      setTimeout(() => poll(jobId), 1200);
    }
    setTask(state);
  } catch {
    if (activeJob !== jobId) return;
    setTask({...taskState, phase: taskState?.phase || "queued", status: "running", message: "暂时无法读取进度，正在重连"});
    setTimeout(() => poll(jobId, restore), 2500);
  }
}

$("connection").dataset.live = live;
setText("connection-label", live ? "本地分析服务" : "离线工作台");
if (!live) {
  $("upload-options").hidden = true;
  $("launch-link").hidden = false;
  $("submit-upload").textContent = "查看本地对比";
}
refreshModelStatus();
select(selected);
if (live) {
  let saved;
  try { saved = localStorage.getItem("progress-job"); } catch {}
  initArchive(!saved);
  if (saved) startJob(saved, "正在读取上次任务", true);
}
