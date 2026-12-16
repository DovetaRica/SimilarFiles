from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import video_engine


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
class SeekingTests(unittest.TestCase):
    def test_long_video_single_decoder_and_cancellation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "长 视频.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=128x96:rate=3", "-t", "245",
                            "-c:v", "mpeg4", "-g", "12", str(path)], check=True)
            with patch.object(video_engine, "_samples", side_effect=AssertionError("CLI fallback")):
                data = video_engine.fingerprint(path, False, lambda: None)
                self.assertEqual(len(data["frames"]), 192)
                self.assertEqual(data["frames"][-1][0], 244)
                def stop(_):
                    if "2/48" in _:
                        raise InterruptedError()
                with self.assertRaises(InterruptedError):
                    video_engine._seek_samples(str(path), 0, 245, False, lambda: None, stop)
