"""演示预置结果：旧版完整布局数据随仓库、结构与前端约定一致。"""

import unittest
from urllib.parse import unquote

from src.cpv.app.demo import DEMO_IMAGES_DIR, demo_item, demo_items


class DemoPresetTest(unittest.TestCase):
    def test_demo_images_ship_with_repo(self):
        self.assertTrue(DEMO_IMAGES_DIR.is_dir())
        self.assertEqual(DEMO_IMAGES_DIR.name, "images")
        self.assertEqual(DEMO_IMAGES_DIR.parent.name, "docs")

    def test_period_bar_five_periods(self):
        periods = [item for item in demo_items() if not item.get("capture_only")]
        self.assertEqual([item["after_date"] for item in periods],
                         ["2020-08-14", "2020-08-27", "2020-09-07", "2020-10-01", "2020-10-07"])
        self.assertTrue(all(item["project"] == "TNB" for item in periods))
        self.assertTrue(all(item["count_tower"] == "4栋合计" for item in periods))
        self.assertEqual([item["inc"] for item in periods], [4, 6, 4, 8, 8])
        self.assertEqual([item["floors"] for item in periods], [36, 40, 46, 53, 57])

    def test_default_period_matches_old_layout(self):
        item = demo_item()
        self.assertIsNotNone(item)
        self.assertTrue(item["demo_default"])
        self.assertEqual((item["before_date"], item["after_date"]), ("2020-07-25", "2020-08-14"))
        self.assertEqual((item["floors"], item["floors_total"]), (36, 128))
        self.assertEqual(item["struct_pct"], 28.1)
        self.assertEqual(item["progress"], 18.3)
        self.assertEqual(item["inc"], 4)
        self.assertEqual(round(item["inc"] * 30 / item["days"], 1), 6.0)
        self.assertEqual([(t["tower_id"], t["before"], t["done"]) for t in item["towers"]],
                         [("T1", 10, 11), ("T2", 8, 9), ("T3", 7, 8), ("T4", 7, 8)])
        self.assertEqual(sum(t["done"] for t in item["towers"]), item["floors"])
        self.assertEqual(len(item["stages"]), 8)
        self.assertTrue(item["summary"])

    def test_photo_timeline(self):
        photos = [item for item in demo_items() if item.get("capture_only")]
        self.assertEqual(photos[0]["after_date"], "2020-07-24")
        self.assertEqual(photos[-1]["after_date"], "2026-12-16")
        self.assertEqual(len(photos), 12)
        self.assertTrue(all(item["images"]["after"].startswith("/demo-images/") for item in photos))

    def test_photo_single_card_data(self):
        # 单图楼层识别卡片：2020 十张真照片须有主体结构/加权进度/本期新增，
        # 逐塔合计与 floors 一致且与所属期判读不矛盾；2026 占位保持待识别
        photos = {i["after_date"]: i for i in demo_items() if i.get("capture_only")}
        expect = {"2020-07-24": 34, "2020-07-25": 32, "2020-08-14": 36,
                  "2020-08-17": 42, "2020-08-27": 40, "2020-09-02": 49,
                  "2020-09-07": 46, "2020-09-09": 45, "2020-10-01": 53,
                  "2020-10-07": 57}
        for date, floors in expect.items():
            item = photos[date]
            self.assertEqual(item["floors"], floors, date)
            self.assertEqual(item["floors_total"], 128, date)
            self.assertEqual(sum(t["done"] for t in item["snapshot_towers"]), floors, date)
            self.assertEqual(sum(t["done"] for t in item["towers"]), floors, date)
            self.assertAlmostEqual(item["struct_pct"], floors / 128 * 100, delta=0.1, msg=date)
            self.assertIsNotNone(item["progress"], date)
            self.assertIn(item["inc"], (4, 6, 8), date)
            self.assertGreater(item["days"], 0, date)
        self.assertEqual(photos["2020-08-14"]["progress"], 18.3)
        for date in ("2026-12-02", "2026-12-16"):
            self.assertIsNone(photos[date]["floors"], date)

    def test_before_after_and_thumbs_are_real_site_photos(self):
        # 五期滑块用 dates.json 对应真实照片对，时间轴用该日期真照片；
        # 01/06 拼图、06 裁出竖幅、04/05 作业面不得出现
        expect = [("TNB_3", "2020-07-25", "2020-08-14"),
                  ("TNB_1", "2020-07-24", "2020-08-27"),
                  ("TNB_4", "2020-08-17", "2020-09-07"),
                  ("TNB_5", "2020-09-09", "2020-10-01"),
                  ("TNB_2", "2020-09-02", "2020-10-07")]
        periods = [i for i in demo_items() if not i.get("capture_only")]
        for item, (code, d1, d2) in zip(periods, expect):
            self.assertEqual(unquote(item["images"]["before"].removeprefix("/demo-images/")),
                             f"site/{code}_{d1}.jpg")
            self.assertEqual(unquote(item["images"]["after"].removeprefix("/demo-images/")),
                             f"site/{code}_{d2}.jpg")
            self.assertIn(f"{code}_grid", item["images"]["grid"])
            self.assertIn(f"{code}_heatmap", item["images"]["heatmap"])
        for item in demo_items():
            for slot in ("before", "after"):
                url = item["images"].get(slot)
                if url:
                    name = unquote(url.removeprefix("/demo-images/"))
                    self.assertNotIn("单期-", name)
                    self.assertNotIn("01-", name)
                    self.assertNotIn("06-", name)

    def test_face_images_only_in_face_tab_and_evidence(self):
        # 旧版放法：04/05 作业面放大只在 images.face_before/face_after 与
        # crops 证据区，绝不能当前后影像或时间轴缩略图
        face = {"04-作业面放大-前期.jpg", "05-作业面放大-后期.jpg"}
        for item in demo_items():
            for slot in ("before", "after"):
                url = item["images"].get(slot)
                if url:
                    self.assertNotIn(unquote(url.removeprefix("/demo-images/")), face,
                                     f"{item['key']} {slot}")
            if not item.get("capture_only"):
                self.assertIn("04-作业面放大", unquote(item["images"]["face_before"]))
                self.assertIn("05-作业面放大", unquote(item["images"]["face_after"]))
                self.assertIn("04-作业面放大", unquote(item["crops"][0]["before"]))
                self.assertIn("05-作业面放大", unquote(item["crops"][0]["after"]))
                self.assertIn("_grid", item["images"]["grid"])

    def test_demo_image_files_exist(self):
        for item in demo_items():
            for url in item["images"].values():
                name = unquote(url.removeprefix("/demo-images/"))
                self.assertTrue((DEMO_IMAGES_DIR / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
