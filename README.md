# 施工进度影像分析

输入同一机位的两期工地照片，输出照片对比、已完成结构楼层数和工序判读。报告提供楼层增量、局部照片和待复核项。

## 它能做什么

- **照片配准**使用 SIFT 和 RANSAC。结果记录内点覆盖率、重投影误差和重叠率，配准证据不足时终止分析。
- **变化定位**在共视区做亮度归一化和 SSIM 差分。红格标出需重点查看的区域。
- **楼层判读**分别保留每栋塔楼的前后计数。全场新增按各塔新增层数相加，以「栋·层」表示；最高塔数字单独标明。固定机位可保存逐塔裁剪区域，采样分歧较大时标记待复核。
- **进度报告**保存分析时的工序配置和计算结果。上传页、汇总和静态工作台读取同一份结果。

## 安装

需要 Python 3.10 或更高版本。仅跑配准、汇总或离线评测时可以直接使用本地样本。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

运行模型判读前，在 `.env` 配置 `VLM_PROVIDER`、`VLM_API_KEY`、`VLM_BASE_URL`、`VLM_MODEL`，并确认模型支持 `image_url`。未设置 `VLM_*` 时兼容原有 `DEEPSEEK_*`（默认 `deepseek-flash` 与 `https://api.deepseek.com/v1`）；可用 `VLM_FALLBACK_*` 配置可选备用模型。重试次数、图片边长/数量和请求负载上限也可通过 `.env.example` 中的 `VLM_*` 变量调整，超出张数上限会明确报错，不会丢弃图片证据。

## 四个入口

**1. 单组分析**

```powershell
.\.venv\Scripts\python.exe src\run_compare.py --before 前期.jpg --after 后期.jpg --out output\siteA_07
.\.venv\Scripts\python.exe src\vlm_report.py --before 前期.jpg `
    --after-aligned output\siteA_07\02_after_aligned.png `
    --diff output\siteA_07\07_change_grid.png `
    --change-mask output\siteA_07\09_change_mask.png --cv-result output\siteA_07\result.json `
    --out output\siteA_07_vlm --before-date 2025-11-01 --after-date 2025-12-01 --samples 3 --face-crop
```

有图纸时用 `--total-floors` 传入总层数。总层数未知时，报告仍可显示观测层数。已有报告可用 `vlm_report.py --from-json <vlm_raw.json>` 离线重渲染。

**2. 批量跑（推荐）**

脚本按 `xxx_1/xxx_2` 或 `xxx_before/xxx_after` 发现照片对，根据照片内容、配置和处理代码复用完整产物。`--force` 可重新处理，`--only-cv` 只跑配准差分。每组状态、耗时、缓存命中和模型用量写入 `run_log.jsonl`。

```powershell
.\.venv\Scripts\python.exe src\run_all.py --dir 照片目录 --dates dates.json --samples 3
.\.venv\Scripts\python.exe src\summarize.py output
```

`dates.json` 支持一组两个日期的数组，也支持以下对象。`roi` 用于限制全图差分。`tower_rois` 指向以塔楼编号为键的 JSON 文件，路径相对日期清单。同一机位的两期照片使用相同的塔楼编号。`no_count: true` 可用于只判工序状态的样本。

```json
{
  "siteA_07": {
    "dates": ["2025-11-01", "2025-12-01"],
    "project": "siteA",
    "camera": "east",
    "total_floors": 48,
    "roi": [0.12, 0.03, 0.80, 0.88],
    "tower_rois": "siteA-east-towers.json"
  }
}
```

塔楼 ROI 示例为 `{"A": [0.12, 0.03, 0.36, 0.88], "B": [0.49, 0.03, 0.43, 0.88]}`。坐标 `x,y,w,h` 均为图宽、图高的相对比例，建议覆盖能看到的楼层基准与顶板。

**3. 静态工作台**（HTML 和配套图片）

```powershell
.\.venv\Scripts\python.exe src\build_workbench.py
```

打开 `workbench/index.html` 查看历史期次。也可通过右上角「上传两期照片」选择本机文件，立即用滑块或并排模式预览。需要打包给他人时可用 `--out <新目录>` 生成独立副本。

**4. 本地工作台**（上传照片并自动分析）

```powershell
.\.venv\Scripts\python.exe -m uvicorn src.app:app --port 8000
```

打开 `http://127.0.0.1:8000/`，点击「上传两期照片」，可选择或拖入前后照片并填写拍摄日期。提交后可查看配准和模型采样进度。配准完成后可先查看对齐图与变化区域。分析完成后，图旁会显示主体结构完成度、加权进度和本期新增，并提供 Markdown 报告下载。

### 按机位持续记录

1. 打开右上角「机位档案」，按项目新建一个固定机位。上传第一期照片时填写拍摄日期，新机位也可一次上传前后两期。
2. 下一次点「上传新一期」，选择新照片并填写日期。系统会匹配同机位在该日期之前最近的一张照片。前期也可手动改选。档案里的日期下拉框支持任选两期，已保存的报告可以从「分析记录」打开。
3. 在「塔楼区域」输入编号并在参考照片上拖动框选。后续同机位分析会复用这些区域。未建塔楼框选模板时，系统暂以同一张照片内从左到右的次序配对四栋楼，并在结果里标记需要复核。对比图可同步缩放和平移。进入「逐塔复核」后，点击塔楼查看对应局部，填写人工确认的楼层和复核依据。原始判读与每次人工记录均可查阅。
4. 在「标注与评测」查看楼层误差、±1 层命中率和预测覆盖率。评测使用每组照片的最近一次完成判读和每栋塔最近一次复核。下载的 ZIP 包含原图、`labels.json`、照片日期清单和模型结果。在解包目录可用 `src/evaluate.py --results <解包目录>/results --truth <解包目录>/labels.json` 复算。
5. 分析失败时点「继续分析」。已保存的配准通过文件检查后会直接复用，服务重启后也可继续有任务记录的分析。档案照片与复核数据库在 `output/_archive/`，配准与分析记录在 `output/_jobs/`。

## 离线评测与公开数据

```powershell
.\.venv\Scripts\python.exe src\evaluate.py --results output --json output\_evaluation\floor_baseline.json
.\.venv\Scripts\python.exe src\stress_test.py --before baseline-terrsoshi\Resources\TNB_5_2.jpg `
    --pairs baseline-terrsoshi\Resources --oxford output\_evaluation\public\oxford `
    --max-width 1000 --json output\_evaluation\cv_benchmark.json
```

| 数据来源 | 适用的评测 |
|---|---|
| 现有 TNB / PNLC 样本 | 10 对施工照片可测配准通过率和耗时。已有识别结果可测重复判读差异。 [原始样本仓库](https://github.com/terrsoshi/construction-progress-monitoring-image-processing) |
| Oxford VGG `graf` 和 `leuven` | 两组共 10 对公开参考单应矩阵。解包后分别放在 `--oxford` 指定目录的 `graf` 与 `leuven` 子目录。 [官方数据页](https://www.robots.ox.ac.uk/~vgg/research/affine/) |
| iVISION-2DCD | 由实测 LiDAR 点云渲染的双期影像和像素标注。用 `--change-manifest` 接入前期图、后期图和标注掩膜，评估变化 IoU、召回率及标注覆盖率。 [数据集项目页](https://danielmao2019.github.io/iVISION-2DCD-dataset.github.io/) |
| IITU 长期施工延时影像 | 固定机位拍摄 12 个月，结构层数始终为 6。可抽帧评估光照、天气和外立面变化下的楼层稳定性，以及零增量误报。V1 视频压缩包约 5.1 GB。 [Mendeley Data](https://data.mendeley.com/datasets/ww7rt2rnk6/1) |

`--change-manifest` 示例为 `{"case01": {"before": "old.jpg", "after": "new.jpg", "mask": "label.png"}}`。三个路径相对清单。掩膜使用前期照片坐标，白色为变化，黑色为背景。

有监理台账或独立人工标注后，可给 `evaluate.py` 传 `--truth labels.json`。示例中的 `highest_after` 用于只保存了整组最高塔结果的历史文件，逐塔 `before` 和 `after` 用于楼层和增量误差。两种标注均可按实际覆盖填写。评测会同时输出 MAE、±1 层命中率和有效预测覆盖率，缺失的模型结果也计入覆盖率分母。

```json
{
  "siteA_07": {
    "highest_after": 16,
    "towers": {"A": {"before": 14, "after": 16}, "B": {"before": 11, "after": 12}}
  }
}
```

## 目录

```
src/
  cpm_core.py        配准 + 差分 + 变化网格
  face_crop.py       定位作业面并裁剪放大（数楼层的关键）
  vlm_report.py      调用视觉模型、渲染报告
  aggregate.py       多次采样投票（状态多数票、楼层取中位数）
  stages.py          工序清单、权重与进度快照读取
  summarize.py       多组汇总、单调性与速率校验
  run_all.py         批量入口（重试 + 续跑）
  build_workbench.py 生成静态工作台
  app.py             上传服务
  stress_test.py     配准、错配拒绝与变化定位评测
  evaluate.py        楼层重复性与真值评测
```

## 几点要知道的

- 工序和权重定义在 `stages.py`。需要跨工地使用时，为每组指定项目、机位和设计总层数。
- 历史时间轴按日期正序排列。只有前期照片的日期显示为「现场照片」，不会冒充独立分析期次。四栋楼分别计数，并显示逐塔增量与全场「栋·层」合计。
- 总层数沿用已有报告中的估计值并标注估计状态。楼层和栋层的预测精度可结合台账复核。外部照片看不清的室内工序在报告中标记为「看不清」。
- 5 组历史 TNB 报告可比较三次采样，楼层极差中位数为 5 层，最大为 10 层。现场绝对误差需要独立真值。

## 历史样本输出（TNB 项目，2020 年 7—10 月）

| 后期日期 | 封顶层数 | 结构完成 | 本期新增 | 层/月 |
|---|---|---|---|---|
| 08-14 | 11/32 | 34.4% | +1 | 1.5 |
| 08-27 | 13/32 | 40.6% | +2 | 1.8 |
| 09-07 | 15/32 | 46.9% | +1 | 1.4 |
| 10-01 | 17/32 | 53.1% | +2 | 2.7 |
| 10-07 | 20/32 | 62.5% | +3 | 2.6 |

表格保留历史最高塔 32 层估计口径；全场结果按四栋楼分别显示。

> 参考实现（GPL-3.0）未包含在仓库中，算法为独立重写。
