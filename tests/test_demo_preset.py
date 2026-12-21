"""演示预置结果：图片随仓库、条目结构与前端约定一致。"""

import unittest
from pathlib import Path

from src.cpv.app.demo import DEMO_IMAGES_DIR, demo_item


class DemoPresetTest(unittest.TestCase):
    def test_demo_images_ship_with_repo(self):
        self.assertTrue(DEMO_IMAGES_DIR.is_dir())
        self.assertEqual(DEMO_IMAGES_DIR.name, "images")
        self.assertEqual(DEMO_IMAGES_DIR.parent.name, "docs")

    def test_demo_item_structure(self):
        item = demo_item()
        self.assertIsNotNone(item)
        self.assertTrue(item["demo"])
        self.assertEqual(item["project"], "演示预置结果")
        for key in ("before", "after", "grid", "face_before", "face_after",
                    "panorama", "heatmap", "four_periods"):
            url = item["images"][key]
            self.assertTrue(url.startswith("/demo-images/"), key)
        self.assertTrue(item["summary"])
        self.assertTrue(item["changes"])
        self.assertTrue(item["stages"])

    def test_demo_image_files_exist(self):
        from urllib.parse import unquote
        for url in demo_item()["images"].values():
            name = unquote(url.removeprefix("/demo-images/"))
            self.assertTrue((DEMO_IMAGES_DIR / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
