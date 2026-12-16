from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

import video_engine


def _check():
    pass


def _frame(rng):
    return rng.integers(30, 230, size=(8, 8), dtype=np.uint8).repeat(2, 0).repeat(2, 1)


def _item(frames, step=0.5, audio=""):
    return {
        "duration": len(frames) * step,
        "frames": [[i * step, video_engine._frame_hash(frame)] for i, frame in enumerate(frames)],
        "audio": audio,
    }


class VideoMatchingTest(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(42)
        self.frames = [_frame(self.rng) for _ in range(24)]

    def test_fragment_with_different_sampling_rates(self):
        results = list(video_engine.matches({
            "clip": _item(self.frames[8:20]),
            "original": _item(self.frames[::2], 1),
        }, 0.80, _check))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0][:3], ("clip", "original", "片段相似"))
        self.assertGreaterEqual(results[0][3], 0.99)

    def test_mirror(self):
        results = list(video_engine.matches({
            "source": _item(self.frames),
            "mirror": _item([frame[:, ::-1] for frame in self.frames]),
        }, 0.80, _check))
        self.assertEqual(len(results), 1)
        self.assertIn("水平镜像", results[0][2])

    def test_static_or_soundtrack_alone_does_not_match(self):
        audio = self.rng.integers(0, 256, size=384, dtype=np.uint8).tobytes().hex()
        results = list(video_engine.matches({
            "static1": _item([self.frames[0]] * 24, audio=audio),
            "static2": _item([self.frames[0]] * 24, audio=audio),
            "video1": _item(self.frames, audio=audio),
            "video2": _item([_frame(self.rng) for _ in range(24)], audio=audio),
        }, 0.80, _check))
        self.assertEqual(results, [])
        self.assertIsNone(video_engine._frame_hash(np.zeros((16, 16), dtype=np.uint8)))

    def test_audio_confirmation_requires_visual_match(self):
        audio = self.rng.integers(0, 256, size=384, dtype=np.uint8).tobytes().hex()
        results = list(video_engine.matches({
            "one": _item(self.frames, audio=audio),
            "two": _item(self.frames, audio=audio),
        }, 0.80, _check))
        self.assertEqual(len(results), 1)
        self.assertIn("音频相符", results[0][4])

    def test_cancellation_propagates_during_matching(self):
        def cancel():
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            list(video_engine.matches({"test": _item(self.frames)}, 0.80, cancel))

    def test_hardware_retries_on_cpu(self):
        metadata = b'{"streams":[{"codec_type":"video","index":0,"width":100,"height":50,"duration":"10"}]}'
        with patch.object(video_engine, "_run", return_value=(metadata, b"")):
            with patch.object(video_engine, "_samples", side_effect=[
                video_engine._MediaError("unsupported codec"), [],
            ]) as samples:
                path = Path("video.mp4")
                with patch.object(video_engine, "os", SimpleNamespace(name="nt")):
                    result = video_engine.fingerprint(path, True, _check)
                self.assertEqual([call.args[3] for call in samples.call_args_list], [True, False])
        self.assertIn("CPU（硬解回退）", result["info"])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
class VideoExtractionTest(unittest.TestCase):
    def _encode(self, args, data=None):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args], input=data, check=True)

    def test_transcoded_resized_mirrored_clip_without_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            original = directory / "原视频.mp4"
            clip = directory / "片段.mp4"
            rng = np.random.default_rng(21)
            frames = b"".join(_frame(rng).tobytes() for _ in range(28))
            self._encode([
                "-f", "rawvideo", "-pixel_format", "gray", "-video_size", "16x16",
                "-framerate", "2", "-i", "pipe:0", "-vf", "scale=160:120:flags=neighbor",
                "-c:v", "mpeg4", "-q:v", "2", str(original),
            ], data=frames)
            self._encode([
                "-ss", "3", "-i", str(original), "-t", "8", "-vf", "hflip,scale=88:66",
                "-c:v", "mpeg4", "-q:v", "5", str(clip),
            ])
            items = {
                "original": video_engine.fingerprint(original, False, _check),
                "clip": video_engine.fingerprint(clip, False, _check),
            }
            self.assertEqual(items["clip"]["audio"], "")
            self.assertIn("88×66", items["clip"]["info"])
            results = list(video_engine.matches(items, 0.80, _check))
            self.assertEqual(len(results), 1)
            self.assertIn("水平镜像", results[0][2])
            self.assertIn("片段相似", results[0][2])

    def test_external_media_list_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            playlist = Path(directory) / "external.mp4"
            playlist.write_text("ffconcat version 1.0\nfile 'other.mp4'\n", encoding="ascii")
            with self.assertRaisesRegex(video_engine._MediaError, "whitelist"):
                video_engine.fingerprint(playlist, False, _check)


if __name__ == "__main__":
    unittest.main()
