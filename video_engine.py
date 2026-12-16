"""Bounded visual fingerprints with optional audio confirmation."""

from collections.abc import Callable, Iterator
import json
import math
import os
import re
from pathlib import Path
import subprocess
import sys
import time

import numpy as np


_SIZE = 16
_MAX_FRAMES = 192
_WINDOW = 4
_FORMATS = (
    "mov,matroska,avi,mpeg,mpegts,mpegtsraw,m4v,h264,hevc,av1,ivf,"
    "flv,asf,rm,ogg,wmv,vc1,mpegvideo,nut,yuv4mpegpipe,swf,dv,mxf,gxf"
)
_FILE_INPUT = ["-protocol_whitelist", "file", "-format_whitelist", _FORMATS]
_BIT_COUNT = np.array([i.bit_count() for i in range(256)], dtype=np.uint8)
_ORIENTATIONS = ("", "水平镜像", "垂直镜像", "旋转 180°")
_AUDIO_LIMIT = 90


class _MediaError(RuntimeError):
    pass


def _run(tool, args, check, timeout=60, loglevel="error"):
    check()
    bundle = getattr(sys, "_MEIPASS", None)
    executable = str(Path(bundle) / f"{tool}.exe") if bundle else tool
    command = [executable, "-hide_banner", "-loglevel", loglevel]
    if tool == "ffmpeg":
        command += ["-nostdin"]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        process = subprocess.Popen(
            command + args, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags,
        )
    except OSError as exc:
        raise _MediaError(f"无法启动 {tool}：{exc}") from exc
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                output, error = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                check()
                if time.monotonic() >= deadline:
                    raise _MediaError(f"{tool} 处理超时")
        check()
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    if process.returncode:
        lines = error.decode("utf-8", errors="replace").strip().splitlines()
        raise _MediaError(" · ".join(lines[-2:]) if lines else f"{tool} 处理失败")
    return output, error


def _duration(*values):
    for value in values:
        try:
            seconds = float(value)
        except (ValueError, TypeError):
            continue
        if seconds > 0 and math.isfinite(seconds):
            return seconds
    return 0.0


def _frame_hash(frame):
    reduced = frame.reshape(8, 2, 8, 2).mean(axis=(1, 3))
    if reduced.std() < 7 or reduced.mean() < 12:
        return None
    hashes = []
    for pixels in (reduced, reduced[:, ::-1], reduced[::-1], reduced[::-1, ::-1]):
        bits = np.concatenate((
            (pixels[:, 1:] > pixels[:, :-1]).ravel(),
            (pixels[1:, :] > pixels[:-1, :]).ravel(),
            (pixels >= np.median(pixels)).ravel(),
        ))
        hashes.append(np.packbits(bits).tobytes().hex())
    return hashes


def _seek_samples(path, stream_index, duration, hardware, check, report):
    """Reuse the demuxer and decoder for all 48 spans of a long video."""
    import av
    from av.codec.hwaccel import HWAccel
    from av.video.reformatter import VideoReformatter

    accel = HWAccel("d3d11va", allow_software_fallback=False) if hardware else None
    options = {"protocol_whitelist": "file", "format_whitelist": _FORMATS}
    scaler = VideoReformatter()
    frames = []
    windows = np.linspace(0, duration - _WINDOW, _MAX_FRAMES // _WINDOW)
    with av.open(path, options=options, hwaccel=accel, timeout=(15, 20)) as source:
        stream = source.streams[stream_index]
        stream.codec_context.thread_count = 2 if hardware else 4
        origin = stream.start_time or 0
        unit = float(stream.time_base)
        for pos, start in enumerate(windows):
            check()
            if pos:
                source.seek(origin + int(start / unit), stream=stream, backward=True)
            index = 0
            for frame in source.decode(stream):
                check()
                if frame.pts is None or frame.rotation:
                    raise _MediaError("使用兼容解码处理时间戳或画面方向")
                stamp = (frame.pts - origin) * unit
                if stamp + 0.0001 < start + index:
                    continue
                if hardware and not stream.codec_context.is_hwaccel:
                    raise _MediaError("硬解不可用")
                if stamp - start - index > 0.6:
                    raise _MediaError("定位偏差过大")
                if report:
                    report(f"{'D3D11VA 硬解' if hardware else 'CPU 解码'}  {pos+1}/{len(windows)}")
                gray = scaler.reformat(frame, width=_SIZE, height=_SIZE, format="gray",
                                       interpolation="AREA")
                hashes = _frame_hash(gray.to_ndarray())
                if hashes is not None:
                    frames.append([round(float(start) + index, 3), hashes])
                index += 1
                if index == _WINDOW:
                    break
            if index != _WINDOW:
                raise _MediaError("视频采样不完整")
    return frames


def _samples(path, stream_index, duration, hardware, check):
    if duration <= _MAX_FRAMES:
        windows = [(0.0, _MAX_FRAMES)]
        rate = 2 if 0 < duration <= 32 else 1
    else:
        windows = [(start, _WINDOW) for start in np.linspace(
            0, duration - _WINDOW, _MAX_FRAMES // _WINDOW,
        )]
        rate = 1

    frames = []
    decoded = False
    for start, count in windows:
        args = ["-xerror", "-filter_threads", "1", *_FILE_INPUT, "-threads", "4"]
        if start:
            args += ["-ss", f"{start:.3f}"]
        if hardware:
            args += ["-hwaccel", "d3d11va"]
        args += [
            "-i", path, "-map", f"0:{stream_index}", "-an", "-sn", "-dn",
            "-vf", f"fps={rate}:start_time=0:round=up,scale={_SIZE}:{_SIZE}:flags=area,format=gray",
            "-frames:v", str(count), "-threads", "1", "-f", "rawvideo", "pipe:1",
        ]
        output, log = _run("ffmpeg", args, check, loglevel="debug" if hardware else "error")
        if not output:
            continue
        if hardware:
            formats = re.findall(rb"Format (\w+) chosen by get_format", log)
            if not formats or formats[-1] not in {b"d3d11", b"d3d11va_vld"}:
                raise _MediaError("FFmpeg 未启用 D3D11VA 解码")
        decoded = True
        sampled = np.frombuffer(output, dtype=np.uint8).reshape(-1, _SIZE, _SIZE)
        for index, frame in enumerate(sampled):
            hashes = _frame_hash(frame)
            if hashes is not None:
                frames.append([round(start + index / rate, 3), hashes])
    if not decoded:
        raise _MediaError("未能解码视频画面")
    return frames


def _audio(path, stream_index, check):
    try:
        output, _ = _run("ffmpeg", [
            *_FILE_INPUT, "-i", path, "-map", f"0:{stream_index}",
            "-vn", "-sn", "-dn", "-t", str(_AUDIO_LIMIT), "-ac", "1",
            "-f", "chromaprint", "-algorithm", "3", "-silence_threshold", "32",
            "-fp_format", "raw", "pipe:1",
        ], check, timeout=30)
    except _MediaError:
        return ""
    return output.hex() if len(output) % 4 == 0 else ""


def fingerprint(path: Path, hw: bool, check: Callable[[], None], report=None) -> dict:
    path = str(Path(path).resolve())
    data, _ = _run("ffprobe", [
        *_FILE_INPUT, "-show_entries",
        "stream=index,codec_type,width,height,duration:stream_disposition=attached_pic:format=duration",
        "-of", "json", path,
    ], check, timeout=25)
    metadata = json.loads(data)
    streams = metadata.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"
                  and not stream.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise _MediaError("找不到视频轨")
    duration = _duration(video.get("duration"), metadata.get("format", {}).get("duration"))
    hardware = hw and os.name == "nt"
    def extract(use_hw):
        if report:
            report("尝试硬解" if use_hw else "CPU 解码")
        if duration > _MAX_FRAMES:
            try:
                return _seek_samples(path, video["index"], duration, use_hw, check, report)
            except (OSError, ValueError, _MediaError, RuntimeError, ImportError):
                # Exotic timestamps and unsupported backends use the CLI path.
                check()
        return _samples(path, video["index"], duration, use_hw, check)

    decoder = "CPU"
    if hardware:
        try:
            frames = extract(True)
        except _MediaError:
            frames = extract(False)
            decoder = "CPU（硬解回退）"
        else:
            decoder = "D3D11VA 硬解"
    else:
        frames = extract(False)
    if not duration and frames:
        duration = frames[-1][0] + 1
    audio_stream = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    audio = _audio(path, audio_stream["index"], check) if audio_stream is not None else ""
    length = f"{duration:.1f} 秒" if duration else "时长未知"
    return {
        "duration": duration,
        "frames": frames,
        "audio": audio,
        "info": f'{video["width"]}×{video["height"]} · {length} · {decoder}',
    }


def _unpack(frames):
    times = np.array([frame[0] for frame in frames], dtype=np.float64)
    hashes = np.frombuffer(bytes.fromhex("".join(
        value for _, orientations in frames for value in orientations
    )), dtype=np.uint8).reshape(len(frames), len(_ORIENTATIONS), 22)
    return times, hashes


def _distinct(hashes):
    representatives = [hashes[0]]
    for candidate in hashes[1:]:
        differences = _BIT_COUNT[np.bitwise_xor(representatives, candidate)].sum(axis=1)
        if differences.min() >= 10:
            representatives.append(candidate)
            if len(representatives) == 3:
                return True
    return False


def _signed_bits(hashes):
    bits = np.unpackbits(hashes.transpose(1, 0, 2), axis=-1).astype(np.float32)
    bits *= 2
    bits -= 1
    return bits


def _compare(first, second, threshold, check):
    short_times, short_hashes, short_duration, short_bits = first
    long_times, long_duration, long_bits = second
    offsets = long_times[None, :] - short_times[:, None]
    # Compare from the sparser timeline so that nearby frames are used once.
    sparse_short = len(short_times) * long_duration <= len(long_times) * short_duration
    alignments = {}
    strongest = None
    for orientation in range(len(_ORIENTATIONS)):
        check()
        similarity = (short_bits @ long_bits[orientation].T) / (2 * short_bits.shape[1]) + 0.5
        anchors = offsets[similarity >= max(0.75, threshold - 0.03)]
        if len(anchors) < 3:
            continue
        anchors.sort()
        rounded = np.rint(anchors * 2)
        starts = np.r_[0, np.flatnonzero(rounded[1:] != rounded[:-1]) + 1]
        votes = np.diff(np.r_[starts, len(anchors)])
        for bucket in rounded[starts[np.argsort(votes)[-16:][::-1]]]:
            nearby = anchors[np.abs(anchors - bucket / 2) <= 0.25]
            offset = float(np.median(nearby))
            if offset not in alignments:
                error = np.abs(offsets - offset)
                if sparse_short:
                    i = np.arange(len(short_times))
                    j = error.argmin(axis=1)
                else:
                    j = np.arange(len(long_times))
                    i = error.argmin(axis=0)
                aligned_short = long_times[j] - offset
                aligned_long = short_times[i] + offset
                available = (
                    (error[i, j] <= 0.56)
                    & (aligned_short >= -0.25) & (aligned_short < short_duration)
                    & (aligned_long >= -0.25) & (aligned_long < long_duration)
                )
                alignments[offset] = i[available], j[available]
            i, j = alignments[offset]
            if len(i) < 3:
                continue
            values = similarity[i, j]
            good = values >= max(0.72, threshold - 0.08)
            count = int(np.count_nonzero(good))
            if count / len(good) < 0.70:
                continue
            score = float(np.mean(values))
            if score < threshold or (strongest is not None and (score, count) <= strongest[:2]):
                continue
            i, j = i[good], j[good]
            if min(len(np.unique(i)), len(np.unique(j))) < 3:
                continue
            span = float(np.ptp(short_times[i])) + 1.0
            if span >= 0.60 * short_duration and _distinct(short_hashes[i, 0]):
                strongest = (score, count, orientation, offset, min(span, short_duration))

    return strongest


def _audio_similar(short, long, offset):
    if not short or not long:
        return False
    a = np.frombuffer(bytes.fromhex(short), dtype=np.uint8).reshape(-1, 4)
    b = np.frombuffer(bytes.fromhex(long), dtype=np.uint8).reshape(-1, 4)
    # Chromaprint advances by approximately 0.124 seconds per 32-bit subfingerprint.
    center = round(offset / 0.124)
    for lag in range(center - 5, center + 6):
        start_a, start_b = max(0, -lag), max(0, lag)
        size = min(len(a) - start_a, len(b) - start_b)
        if size < 24:
            continue
        left = a[start_a:start_a + size]
        right = b[start_b:start_b + size]
        if len(np.unique(left, axis=0)) < 8:
            continue
        if _BIT_COUNT[left ^ right].sum() <= size * 32 * 0.19:
            return True
    return False


def matches(
    items: dict[str, dict], threshold: float, check: Callable[[], None],
    progress: Callable[[int, int], None] | None = None,
) -> Iterator[tuple[str, str, str, float, str]]:
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor
    from functools import lru_cache
    from itertools import combinations, islice
    from threading import Event

    candidates = []
    for path, item in items.items():
        check()
        if len(item["frames"]) < 3:
            continue
        times, hashes = _unpack(item["frames"])
        if _distinct(hashes[:, 0]):
            candidates.append((item["duration"], path, times, hashes, item["audio"]))
    candidates.sort(key=lambda candidate: candidate[0])

    # The cache uses at most about 34 MiB for 64 fingerprints of 192 frames.
    @lru_cache(maxsize=64)
    def bits(index):
        return _signed_bits(candidates[index][3])

    total = len(candidates) * (len(candidates) - 1) // 2
    done = 0
    if progress is not None:
        progress(done, total)
    stop = Event()

    def compare_pair(index, other, check_pair):
        length_a, path_a, times_a, hashes_a, audio_a = candidates[index]
        length_b, path_b, times_b, _, audio_b = candidates[other]
        result = _compare(
            (times_a, hashes_a, length_a, bits(index)[0]),
            (times_b, length_b, bits(other)), threshold, check_pair,
        )
        return length_b, path_a, path_b, audio_a, audio_b, result

    def check_batch():
        if stop.is_set():
            raise InterruptedError

    def compare_batch(batch):
        output = []
        for index, other in batch:
            if stop.is_set():
                break
            output.append(compare_pair(index, other, check_batch))
        return output

    def comparisons():
        pairs = combinations(range(len(candidates)), 2)
        if total < 64 or (os.cpu_count() or 1) < 2:
            for index, other in pairs:
                check()
                yield compare_pair(index, other, check)
            return
        batches = iter(lambda: tuple(islice(pairs, 8)), ())
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = deque(pool.submit(compare_batch, batch) for batch in islice(batches, 4))
            try:
                while pending:
                    check()
                    records = pending.popleft().result()
                    if batch := next(batches, None):
                        pending.append(pool.submit(compare_batch, batch))
                    yield from records
            finally:
                stop.set()
                for future in pending:
                    future.cancel()

    for length_b, path_a, path_b, audio_a, audio_b, result in comparisons():
        check()
        done += 1
        if progress is not None and (done % 32 == 0 or done == total):
            progress(done, total)
        if result is None:
            continue
        score, count, orientation, offset, span = result
        labels = []
        if orientation:
            labels.append(_ORIENTATIONS[orientation])
        if span < 0.8 * length_b or abs(offset) > 2.0:
            labels.append("片段相似")
        if not labels:
            labels.append("画面相似")
        detail = f"{count} 帧对齐，覆盖约 {span:.1f} 秒"
        if _audio_similar(audio_a, audio_b, offset):
            detail += "，音频相符"
            score += (1 - score) * 0.1
        yield path_a, path_b, " · ".join(labels), score, detail
