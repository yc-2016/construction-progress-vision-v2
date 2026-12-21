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

    def test_before_after_and_thumbs_are_panorama_only(self):
        # 五期滑块与时间轴只能用真全景单图：全景-前期/全景-后期。
        # 06 四联裁出的单期竖幅、01/06 拼图、04/05 作业面都不得出现。
        pano = {"demo/全景-前期.jpg", "demo/全景-后期.jpg"}
        for item in demo_items():
            for slot in ("before", "after"):
                url = item["images"].get(slot)
                if url:
                    name = unquote(url.removeprefix("/demo-images/"))
                    self.assertIn(name, pano, f"{item['key']} {slot}")
        periods = [i for i in demo_items() if not i.get("capture_only")]
        for item in periods:
            self.assertIn("全景-前期", unquote(item["images"]["before"]))
            self.assertIn("全景-后期", unquote(item["images"]["after"]))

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
                self.assertIn("02-变化区域网格", unquote(item["images"]["grid"]))

    def test_demo_image_files_exist(self):
        for item in demo_items():
            for url in item["images"].values():
                name = unquote(url.removeprefix("/demo-images/"))
                self.assertTrue((DEMO_IMAGES_DIR / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
