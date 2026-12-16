import json
import random
import string
import tempfile
import unittest
from pathlib import Path

from text_engine import fingerprint, matches


class TextEngineTests(unittest.TestCase):
    def compare(self, *files, threshold=0.8):
        with tempfile.TemporaryDirectory() as folder:
            items = {}
            for index, (text, encoding) in enumerate(files):
                path = Path(folder, f"{index}.txt")
                path.write_bytes(text.encode(encoding))
                items[path.name] = json.loads(json.dumps(fingerprint(path)))
            return list(matches(items, threshold, lambda: None))

    def test_equal_content_in_different_encodings(self):
        text = "今天天气不错，欢迎使用文本查重软件。"
        results = self.compare((text, "utf-8"), (text, "gbk"), (text, "utf-16"),
                               (text, "utf-8-sig"), (text, "utf-32"))
        self.assertEqual(len(results), 10)
        self.assertTrue(all(result[2:4] == ("文本内容相同", 1.0) for result in results))

    def test_short_traditional_big5(self):
        results = self.compare(("档案整理", "utf-8"), ("檔案整理", "big5"))
        self.assertEqual([result[2] for result in results], ["繁简归一后相同"])

    def test_punctuation_and_spacing(self):
        results = self.compare(("档案，整理完成。", "utf-8"), ("檔案　整理\n完成！", "utf-8"))
        self.assertEqual([result[2] for result in results], ["标点排版归一后相同"])

    def test_no_whitespace_only_match(self):
        self.assertEqual(self.compare((" \r\n", "utf-8"), ("　", "utf-16")), [])

    def test_binary_controls_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "binary.txt")
            path.write_bytes(b"hello\x00world\x01\x00\xff")
            with self.assertRaises(UnicodeError):
                fingerprint(path)

    def test_near_match_and_threshold(self):
        text = ("今早我沿着河边慢慢散步，看见几只燕子飞过水面。 "
                "远处有一座老桥，附近的人经常在那里聊天或者垂钓。 "
                "下午回到家里以后，我们一起读书，准备第二天的旅行。")
        changed = text.replace("燕子", "水鸟")
        results = self.compare((text, "utf-8"), (changed, "utf-8"))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0][2], "文本近似")
        self.assertEqual(self.compare((text, "utf-8"), (changed, "utf-8"), threshold=0.95), [])

    def test_excerpts_are_found_in_both_input_orders(self):
        excerpt = "远处有一座古老的石桥，附近居住的人每天早晨都会在那里交谈或者垂钓。"
        full = "星期六早晨我骑车沿着河堤前往图书馆，准备为下周的学习寻找参考资料。"
        full += excerpt + "午后下起了大雨，雨伞被门外的风吹得东倒西歪，队伍依旧耐心等待。"
        for a, b in ((excerpt, full), (full, excerpt)):
            results = self.compare((a, "utf-8"), (b, "utf-8"))
            self.assertEqual([(result[2], result[3]) for result in results], [("文本包含", 1.0)])

    def test_excerpt_in_document_with_many_unique_shingles(self):
        rand = random.Random(3)
        excerpt = "".join(rand.choices(string.ascii_lowercase, k=1000))
        full = "".join(rand.choices(string.ascii_lowercase, k=100000)) + excerpt
        results = self.compare((excerpt, "utf-8"), (full, "utf-8"))
        self.assertEqual([(result[2], result[3]) for result in results], [("文本包含", 1.0)])

    def test_cancellation_callback(self):
        def cancel():
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            list(matches({"a": {}}, 0.8, cancel))


if __name__ == "__main__":
    unittest.main()
