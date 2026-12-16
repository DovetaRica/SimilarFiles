import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget

from review import video_choices
from review_ui import ReviewDialog
from scanner import Results


def pair(a, b, kind="画面相似"):
    return a, b, kind, .96, "test"


def sample():
    return Results(
        files={"sd": ("视频", 8000, "854×480 · 18 秒"),
               "hd": ("视频", 7000, "1920×1080 · 18 秒"),
               "copy": ("视频", 7000, "1920×1080 · 18 秒"),
               "full": ("视频", 7800, "1920×1080 · 18 秒"),
               "clip": ("视频", 5500, "3840×2160 · 8 秒")},
        video_durations={"sd": 18, "hd": 18, "copy": 18, "full": 18, "clip": 8},
        pairs=[pair("hd", "copy", "完全重复"), pair("sd", "hd"),
               pair("clip", "full", "水平镜像 · 片段相似")],
        stamps={p: (100, 0, 0, i, 0) for i, p in enumerate(["sd", "hd", "copy", "full", "clip"])},
    )


class VideoChoiceTests(unittest.TestCase):
    def setUp(self):
        self.data = sample()

    def keeper(self, *names):
        return video_choices({1: names}, self.data)[1][0]

    def test_resolution_beats_size_and_avoids_indirect_clip(self):
        self.assertEqual(self.keeper("sd", "hd", "copy"), "hd")
        self.assertIsNone(self.keeper("clip", "full"))
        self.data.pairs[-1] = pair("full", "clip")
        self.assertIsNone(self.keeper("clip", "full"))

    def test_same_pixels_use_rate_and_stable_first_for_exact_copy(self):
        self.data.pairs.append(pair("hd", "full"))
        self.assertEqual(self.keeper("hd", "full"), "full")
        self.data.video_durations.clear()
        self.assertEqual(self.keeper("hd", "copy"), "hd")
        self.assertIsNone(self.keeper("hd", "full"))

    def test_indirect_and_missing_metadata_require_review(self):
        self.data.pairs.append(pair("sd", "full"))
        self.assertIsNone(self.keeper("hd", "sd", "full"))
        self.data.files["hd"] = ("视频", 7000, "无信息")
        self.assertIsNone(self.keeper("sd", "hd"))

    def test_batch_preview_cancel_override_and_per_group_guard(self):
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        window.result = self.data
        batches = {2: ["sd", "hd", "copy"], 4: ["full", "clip"]}
        dialog = ReviewDialog(window, list(self.data.files), batches=batches)
        self.assertEqual(dialog.selection(), ["sd", "copy"])
        self.assertTrue(dialog.remove.isEnabled())
        dialog.checks[1].click()
        self.assertFalse(dialog.remove.isEnabled())
        dialog.clear_checks()
        self.assertFalse(dialog.selection())
        dialog.auto.click()
        dialog.checks[0].click()
        dialog.checks[4].click()
        with patch("review_ui.confirm", return_value=False) as confirm, patch("review_ui.recycle") as move:
            dialog.remove.click()
            preview = "\n".join(confirm.call_args.args[3])
            self.assertIn("【保留】 sd", preview)
            self.assertIn("【待删除】 copy", preview)
            self.assertIn("【待删除】 clip", preview)
            move.assert_not_called()
        self.assertFalse(dialog.changed)
        dialog.close()
        window.close()
        app.processEvents()
