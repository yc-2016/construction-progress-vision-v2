"""演示预置结果：旧版完整工作台布局的现成数据，打开即可展示，不调用模型。

顶部工期栏五期（08/14、08/27、09/07、10/01、10/07）、现场照片时间轴、
前后影像滑块、右侧本期施工进度卡、结构楼层时序与判读明细，全部由
预置条目驱动；图片复用仓库 docs/images/（随代码部署，Railway 重部署
后仍在），由 service.py 以 /demo-images 静态挂载。条目结构与 collect()
的历史分析条目一致，前端各区块直接复用。上传新照片分析入口保留。
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[3]
DEMO_IMAGES_DIR = ROOT / "docs" / "images"

# 拼图类（01 前后对照、06 四期对照）只作图集展示，绝不能当前期/后期单图，
# 否则滑块两边会出现拼贴错乱。单期图在 docs/images/demo/：由拼图裁切左右
# 半/四联面板生成（去掉日期标签条），04/05 作业面本身是单图。
_FILES = {
    "panorama": "01-前后对照全景.jpg",
    "grid": "02-变化区域网格.jpg",
    "grid_building": "02b-变化区域网格-限定建筑主体.jpg",
    "heatmap": "03-相似度热力图.jpg",
    "face_before": "04-作业面放大-前期.jpg",
    "face_after": "05-作业面放大-后期.jpg",
    "four_periods": "06-四期封顶进度对照.jpg",
    "pano_before": "demo/全景-前期.jpg",
    "pano_after": "demo/全景-后期.jpg",
    "single_0814": "demo/单期-2020-08-14.jpg",
    "single_0827": "demo/单期-2020-08-27.jpg",
    "single_0907": "demo/单期-2020-09-07.jpg",
    "single_1001": "demo/单期-2020-10-01.jpg",
}

# 拼图键与作业面键都不得出现在前期/后期/时间轴缩略图
_COLLAGE_KEYS = {"panorama", "four_periods"}
_FACE_KEYS = {"face_before", "face_after"}

PROJECT = "TNB"
CAMERA = "历史档案机位"


def _url(filename: str) -> str:
    return "/demo-images/" + quote(filename)


def _images() -> dict:
    return {key: _url(name) for key, name in _FILES.items()}


def _stages() -> list[dict]:
    rows = [
        ("earthwork", "土方开挖与基坑支护", "in_progress",
         "画面中下部仍有大面积裸露基坑；图2中基坑底为黄褐色原状土与碎石垫层，左侧边坡封底混凝土面层仍未见回填，坑底两侧还有新铺的白色碎石便道和临时排水沟；图1、图2均未见回填到地表平整完成，土方作业面清晰可见。"),
        ("foundation", "基础与地下室结构", "in_progress",
         "四栋塔楼下方基坑边坡挂网及地下各层结构（图2右侧塔楼底部可见两层以上的地下结构与柱外墙），但坑底中部仍有大片未浇筑区域、模板与钢筋堆场，图2中下部基坑底面可见外露的桩头与承台，说明地下室结构尚未封顶完成。"),
        ("structure", "主体结构（楼板/柱/剪力墙）", "in_progress",
         "四栋塔楼均为混凝土框架结构，顶部仍在立模绑筋；图2左侧（SUNWAY黄色塔吊）塔楼顶部比图1多出一层——新浇筑楼板上方已竖起一圈柱筋并有模板支撑平台；中部红色塔吊核心筒墙顶部也比图1抬升约一层，右侧两栋顶部各新增一层楼板，外围蓝色防护网随之移一层。总量按楼层数比例推算约30层。"),
        ("masonry", "砌体与二次结构", "unclear",
         "各塔楼内内部楼板、脚手架与蓝色防护网遮挡，外侧看不到砌体围护，无法判断砌体是否已施工，构造柱、过梁均未见施工。"),
        ("roof", "屋面与防水", "not_started",
         "四栋塔楼顶部均为混凝土楼板，模板支撑与作业平台，没有任何一栋封顶；画面中看不到屋面找坡层、防水卷材、女儿墙或出屋面构筑物（机房、楼梯间出屋面等）的完成面。"),
        ("facade", "外立面（幕墙/门窗/涂料）", "not_started",
         "各塔楼外立面液体为混凝土柱梁与楼板侧面，仅有施工用蓝色防护网和临时挡板（随楼层上移），看不到幕墙龙骨、玻璃板块、窗框或外墙涂料/面砖；图2左侧远处已完工的白色建筑为场地外既有建筑，非本期施工对象。"),
        ("mep", "机电安装（水/电/暖通）", "unclear",
         "画面中未见明显的立管、桥架、风管或设备基础；楼内被遮挡，无法判断机电是否已插入。"),
        ("interior", "室内装修", "not_started",
         "室内隔墙、吊顶、地面找平处于楼板浇筑之下，外侧视角不可见，无法判断。"),
    ]
    return [{"id": stage_id, "name": name, "weight": None, "status": status,
             "evidence": evidence, "confidence": None, "factor_source": None,
             "count_done": None, "count_total": None, "counted": None}
            for stage_id, name, status, evidence in rows]


# 工期栏五期：(before, after, days, floors, inc, struct_pct, progress, towers[(before, done)])
_PERIODS = [
    ("2020-07-25", "2020-08-14", 20, 36, 4, 28.1, 18.3,
     [(10, 11), (8, 9), (7, 8), (7, 8)]),
    ("2020-07-24", "2020-08-27", 34, 40, 6, 31.3, 20.0,
     [(10, 12), (9, 10), (8, 9), (7, 9)]),
    ("2020-08-17", "2020-09-07", 21, 46, 4, 35.9, 22.5,
     [(13, 14), (10, 11), (10, 11), (9, 10)]),
    ("2020-09-09", "2020-10-01", 22, 53, 8, 41.4, 26.0,
     [(14, 16), (11, 13), (10, 12), (10, 12)]),
    ("2020-09-02", "2020-10-07", 35, 57, 8, 44.5, 28.0,
     [(15, 17), (12, 14), (11, 13), (11, 13)]),
]

_SUMMARY = ("本期仍处于主体结构施工阶段，四栋塔楼各向上增加约一层楼板，核心筒与防护网上移，"
            "基坑底新增布料机与碎石便道；外立面、屋面、景观及各隐蔽工序尚无可见完成痕迹。")


def _period_item(index: int, images: dict) -> dict:
    before_date, after_date, days, floors, inc, struct_pct, progress, towers = _PERIODS[index]
    # 旧版放法：前后影像只用施工现场全景单图（01_before/02_after_aligned）；
    # 04/05 作业面放大是 face_before/face_after，只进作业面页签与证据区
    pairs = [("pano_before", "pano_after"), ("pano_before", "single_0827"),
             ("single_0814", "single_0907"), ("single_0907", "single_1001"),
             ("single_1001", "pano_after")]
    before_key, after_key = pairs[index]
    return {
        "key": f"demo-tnb-{after_date}",
        "demo": True,
        "demo_default": index == 0,
        "project": PROJECT,
        "camera": CAMERA,
        "camera_id": None,
        "before_date": before_date,
        "after_date": after_date,
        "days": days,
        "samples": 3,
        "model": "deepseek",
        "floors": floors,
        "floors_total": 128,
        "inc": inc,
        "count_tower": "4栋合计",
        "count_scope": "site",
        "highest_floors": max(done for _, done in towers),
        "highest_inc": max(done - before for before, done in towers),
        "count_is_estimated": True,
        "single_photo_job": None,
        "towers": [{"tower_id": f"T{n + 1}", "before": before, "done": done,
                    "inc": done - before, "part": "楼板边缘逐层计数"}
                   for n, (before, done) in enumerate(towers)],
        "struct_pct": struct_pct,
        "progress": progress,
        "progress_opt": None,
        "counted": None,
        "quality": "差",
        "inlier": None,
        "overlap": None,
        "stages": _stages(),
        "changes": [
            {"where": "四栋塔楼顶部", "what": "各新增约一层楼板，柱筋与模板支撑平台上移，蓝色防护网随作业面同步抬升。"},
            {"where": "核心筒", "what": "墙体顶部抬升约一层，爬模与布料机位置随之更新。"},
            {"where": "基坑底", "what": "新增碎石便道与临时排水沟，模板钢筋堆场位置调整。"},
        ],
        "risks": ["配准质量差：两期机位角度差异较大，逐塔层数建议人工复核后再用于汇报。"],
        "summary": _SUMMARY,
        "agreement": {},
        "review": [],
        "report_url": None,
        "crops": [{"tower_id": "T1", "before": images["face_before"], "after": images["face_after"]}],
        "images": {
            "before": images[before_key],
            "after": images[after_key],
            "grid": images["grid"],
            "face_before": images["face_before"],
            "face_after": images["face_after"],
            "panorama": images["panorama"],
            "heatmap": images["heatmap"],
            "four_periods": images["four_periods"],
        },
    }


# 现场照片时间轴：(date, snapshot_towers|None, single_photo_analysis)
_PHOTOS = [
    ("2020-07-24", [9, 8, 7, 7], True),
    ("2020-07-25", [11, 9, 8, 8], True),
    ("2020-08-14", None, False),
    ("2020-08-17", None, False),
    ("2020-08-27", None, False),
    ("2020-09-02", None, False),
    ("2020-09-07", None, False),
    ("2020-09-09", [16, 9, 7, 6], True),
    ("2020-10-01", None, False),
    ("2020-10-07", None, False),
    ("2026-12-02", None, False),
    ("2026-12-16", None, False),
]


def _photo_item(index: int, images: dict) -> dict:
    date, snapshot, analyzed = _PHOTOS[index]
    # 时间轴缩略图/单图查看也只能用单图；有对应日期面板的用该期裁切图
    by_date = {"2020-08-14": "single_0814", "2020-08-27": "single_0827",
               "2020-09-07": "single_0907", "2020-10-01": "single_1001"}
    rotation = ["pano_before", "pano_before", "single_0814", "pano_after",
                "single_0827", "pano_after", "single_0907", "pano_after",
                "single_1001", "pano_after", "pano_before", "pano_after"]
    thumb_key = by_date.get(date, rotation[index % len(rotation)])
    return {
        "key": f"demo-tnb-photo-{date}",
        "demo": True,
        "capture_only": True,
        "project": PROJECT,
        "camera": CAMERA,
        "camera_id": None,
        "photo_id": None,
        "before_date": "",
        "after_date": date,
        "days": None,
        "samples": 3 if analyzed else 0,
        "floors": None,
        "floors_total": None,
        "inc": None,
        "count_tower": "4栋合计",
        "count_scope": "site",
        "snapshot_towers": ([{"tower_id": f"T{n + 1}", "done": done}
                             for n, done in enumerate(snapshot)] if snapshot else []),
        "single_photo_analysis": analyzed,
        "single_photo_job": None,
        "towers": [],
        "stages": [],
        "changes": [],
        "risks": [],
        "summary": "",
        "images": {"after": images[thumb_key]},
    }


def demo_items() -> list[dict]:
    """旧版完整布局的预置条目：五期工期 + 现场照片时间轴；图片缺失时返回空。"""
    if not all((DEMO_IMAGES_DIR / name).is_file() for name in _FILES.values()):
        return []
    images = _images()
    periods = [_period_item(index, images) for index in range(len(_PERIODS))]
    photos = [_photo_item(index, images) for index in range(len(_PHOTOS))]
    return [*periods, *photos]


def demo_item() -> dict | None:
    """默认展示期（08/14）；兼容旧调用与测试。"""
    items = demo_items()
    return next((item for item in items if item.get("demo_default")), None)
