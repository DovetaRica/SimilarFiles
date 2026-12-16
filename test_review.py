from pathlib import Path
import tempfile
import unittest

from review import BIN, check_selection, groups, process_bin, recycle, remaining_pairs, stamp
from scanner import scan


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.files = [self.root / f"测试 {i}.txt" for i in range(3)]
        for path in self.files:
            path.write_bytes(b"identical data")
        self.names = [str(p) for p in self.files]
        self.result = self.scan()

    def scan(self):
        return scan([self.root], ["文本"], .8, True, self.root / "cache.db", lambda: None,
                    lambda *_: None)

    def test_group_replacement_does_not_infer_similarity(self):
        pairs = self.result.pairs + [(self.names[0], "another", "近似", .91, ""),
                                     ("another", "indirect", "近似", .95, "")]
        self.assertEqual(len(groups(pairs)[1]), 1)
        remaining = remaining_pairs(pairs, {self.names[0]})
        self.assertEqual([x[:2] for x in remaining],
                         [(self.names[1], self.names[2]), (self.names[1], "another"),
                          ("another", "indirect")])
        remaining = remaining_pairs(pairs, {"another"})
        self.assertEqual(remaining, self.result.pairs)

    def test_block_group_and_stale_keep_or_delete(self):
        with self.assertRaises(ValueError):
            check_selection(self.names, self.names, self.result.stamps)
        self.files[0].write_bytes(b"changed")
        for selected in self.names[:2]:
            with self.assertRaises(OSError):
                check_selection(self.names, [selected], self.result.stamps)
        with self.assertRaises(OSError):
            recycle(self.names[0], self.result.stamps[self.names[0]])
        self.assertTrue(all(p.exists() for p in self.files))

    def test_recover_after_rescan_and_refuse_overwrite(self):
        name = self.names[0]
        check_selection(self.names, [name], self.result.stamps)
        moved = recycle(name, self.result.stamps[name])
        after = self.scan()
        self.assertEqual(len(after.pairs), 1)
        self.assertEqual(list(after.recycled), [moved])
        self.assertNotIn(moved, after.files)
        self.files[0].write_bytes(b"new")
        with self.assertRaises(FileExistsError):
            process_bin(moved, after.recycled[moved], permanent=False)
        self.assertEqual(self.files[0].read_bytes(), b"new")
        self.files[0].rename(self.root / "other.txt")
        self.assertEqual(process_bin(moved, after.recycled[moved], permanent=False), name)
        self.assertEqual(self.files[0].read_bytes(), b"identical data")
        self.assertFalse((self.root / BIN).exists())

    def test_only_exact_selected_bin_entry_can_be_purged(self):
        a, b = [Path(recycle(n, self.result.stamps[n])) for n in self.names[:2]]
        after = self.scan()
        a.write_bytes(b"changed")
        with self.assertRaises(OSError):
            process_bin(str(a), after.recycled[str(a)], permanent=True)
        with self.assertRaises(ValueError):
            process_bin(self.names[2], stamp(self.files[2]), permanent=True)
        process_bin(str(b), after.recycled[str(b)], permanent=True)
        self.assertFalse(b.exists())
        self.assertTrue(a.exists() and self.files[2].exists())

    def test_reject_bin_symbolic_link(self):
        other = self.root / "different"
        other.mkdir()
        try:
            (self.root / BIN).symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest("directory symlinks unavailable")
        with self.assertRaises(OSError):
            recycle(self.names[0], self.result.stamps[self.names[0]])
        self.assertTrue(self.files[0].exists())
        self.assertEqual(list(other.iterdir()), [])
