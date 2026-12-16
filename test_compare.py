from itertools import combinations
from threading import get_ident
import unittest
from unittest.mock import patch

import numpy as np

from test_video import _frame, _item
from video_engine import matches


class ParallelMatchingTest(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(42)
        item = _item([_frame(rng) for _ in range(12)])
        self.items = {str(index): item for index in range(12)}

    @patch("video_engine.os.cpu_count", return_value=2)
    def test_order_and_progress(self, _):
        updates = []
        calling_thread = get_ident()

        def check():
            self.assertEqual(get_ident(), calling_thread)

        def progress(done, total):
            check()
            updates.append((done, total))

        result = list(matches(self.items, 0.80, check, progress))
        self.assertEqual([row[:2] for row in result], list(combinations(self.items, 2)))
        self.assertEqual(updates, [(0, 66), (32, 66), (64, 66), (66, 66)])

    @patch("video_engine.os.cpu_count", return_value=2)
    def test_progress_can_trigger_cancellation(self, _):
        updates = []

        def check():
            if len(updates) == 2:
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            list(matches(self.items, 0.80, check, lambda done, total: updates.append(done)))
        self.assertEqual(updates, [0, 32])
