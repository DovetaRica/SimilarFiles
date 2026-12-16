import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scanner import Cancelled, scan


class ScannerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.nested = self.root / "样本 文件"
        self.nested.mkdir()
        self.db = self.root / "cache.db"

    def run_scan(self, check=lambda: None):
        return scan([self.root, self.nested], ["文本"], .80, False, self.db,
                    check, lambda *_: None)

    def test_overlap_rename_cache_and_same_size_change(self):
        a = self.root / "first.txt"
        b = self.nested / "副本.TXT"
        a.write_bytes(b"first")
        b.write_bytes(a.read_bytes())
        c = self.root / "ignored.mp4"
        c.write_bytes(a.read_bytes())
        first = self.run_scan()
        self.assertEqual(len(first.files), 2)
        self.assertEqual([p[2] for p in first.pairs], ["完全重复"])
        a.rename(self.root / "changed_name.md")
        old = b.stat()
        b.write_bytes(b"other")
        os.utime(b, ns=(old.st_atime_ns, old.st_mtime_ns))
        second = self.run_scan()
        self.assertEqual((second.hits, second.pairs), (1, []))
        self.assertEqual(self.run_scan().hits, 2)

    def test_unreadable_content_keeps_exact_match(self):
        for name in ("bad.txt", "copy.txt"):
            (self.root / name).write_bytes(b"abc\0\0\0\x01")
        result = self.run_scan()
        self.assertTrue(result.errors)
        self.assertEqual([p[2] for p in result.pairs], ["完全重复"])

    def test_cancel_during_hash_releases_cache(self):
        (self.root / "a.txt").write_bytes(b"a")
        with patch("scanner.sha256", side_effect=Cancelled):
            with self.assertRaises(Cancelled):
                self.run_scan()
        self.assertEqual(len(self.run_scan().files), 1)

    def video_scan(self, **options):
        return scan([self.root], ["视频"], .80, True, self.db, lambda: None,
                    lambda *_: None, **options)

    @patch("scanner.video_engine.fingerprint", return_value={"info": "sample", "frames": []})
    def test_quick_cache_and_full_verification(self, fingerprint):
        file = self.root / "unique.mp4"
        with file.open("wb") as stream:
            stream.truncate(6 * 1024**2)
        with patch("scanner.sha256", side_effect=AssertionError("unexpected full scan")):
            self.video_scan()
            self.assertEqual(self.video_scan().hits, 1)
            old = file.stat()
            with file.open("r+b") as stream:
                stream.seek(old.st_size // 2)
                stream.write(b"changed")
            os.utime(file, ns=(old.st_atime_ns, old.st_mtime_ns))
            self.assertEqual(self.video_scan().hits, 0)
        self.assertEqual(self.video_scan(strict=True).hits, 0)
        self.assertEqual(self.video_scan(strict=True).hits, 1)
        self.assertEqual(fingerprint.call_count, 3)

    @patch("scanner.video_engine.fingerprint", return_value={"info": "sample", "frames": []})
    def test_same_size_never_uses_sample_for_equality(self, fingerprint):
        for name in ("a.mp4", "b.mp4", "c.mp4"):
            with (self.root / name).open("wb") as stream:
                stream.truncate(6 * 1024**2)
                if name == "b.mp4":
                    stream.seek(1024**2)
                    stream.write(b"outside samples")
        result = self.video_scan(workers=3)
        self.assertEqual(fingerprint.call_count, 2)
        self.assertEqual([(Path(a).name, Path(b).name, label)
                          for a, b, label, *_ in result.pairs],
                         [("a.mp4", "c.mp4", "完全重复")])

    def test_parallelism_and_change_during_extraction(self):
        from threading import Barrier
        barrier = Barrier(2)
        for name in ("left.mp4", "right.mp4"):
            (self.root / name).write_bytes(name.encode())

        def extract(path, *_):
            barrier.wait(timeout=5)
            if path.name == "left.mp4":
                path.write_bytes(b"other")
            return {"info": "sample", "frames": []}
        with patch("scanner.video_engine.fingerprint", side_effect=extract):
            result = self.video_scan(workers=2)
        self.assertEqual(len(result.errors), 1)
        self.assertEqual([Path(p).name for p in result.files], ["right.mp4"])
