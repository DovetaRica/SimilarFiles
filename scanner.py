"""Read-only discovery, exact hashing and content-addressed feature cache."""
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import zlib

from hardware import automatic_workers, bytes_read
from review import BIN, list_bin, stamp as _stamp

import text_engine
import video_engine

TEXT = set("txt md markdown log csv tsv srt vtt lrc ass json xml rst".split())
VIDEO = set("mp4 mkv avi mov webm flv m4v wmv mpg mpeg ts mts m2ts 3gp asf vob".split())
ENGINES = {"文本": text_engine, "视频": video_engine}
VERSION = 2


class Cancelled(Exception):
    pass


@dataclass
class Results:
    files: dict = field(default_factory=dict)
    pairs: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    hits: int = 0
    elapsed: float = 0.0
    stamps: dict = field(default_factory=dict)
    video_durations: dict = field(default_factory=dict)
    recycled: dict = field(default_factory=dict)
    removed: dict = field(default_factory=dict)


def discover(roots, kinds, check, errors, recycled):
    seen = set()
    for root in roots:
        if any(part.casefold() == BIN.casefold() for part in root.parts):
            errors.append(f"{root}  ·  请扫描回收区的上级目录")
            continue
        for folder, dirs, names in os.walk(root, onerror=lambda e: errors.append(str(e))):
            check()
            directory = Path(folder)
            for child in dirs.copy():
                if child.casefold() == BIN.casefold():
                    dirs.remove(child)
                    list_bin(directory / child, recycled, errors, TEXT | VIDEO)
            dirs[:] = sorted(d for d in dirs if not (directory / d).is_junction())
            for name in sorted(names):
                check()
                suffix = Path(name).suffix.lower()[1:]
                kind = "文本" if suffix in TEXT else "视频" if suffix in VIDEO else None
                if kind not in kinds:
                    continue
                path = directory / name
                if path in seen:
                    continue
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    size = path.stat().st_size
                except OSError as exc:
                    errors.append(str(exc))
                    continue
                seen.add(path)
                yield path, kind, size


def sha256(path, check):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(2 ** 20):
            check()
            digest.update(chunk)
    return digest.hexdigest()


def _key(path, kind, size, full, check):
    before = _stamp(path)
    if before[0] != size:
        raise OSError("扫描时文件大小变化，请重新扫描")
    if full or kind == "文本" or size <= 4 * 1024**2:
        key = sha256(path, check)
    else:
        # Only sizes unique in this scan qualify. This key is never used as
        # evidence of equality. Distant blocks guard against replaced files.
        block = 128 * 1024
        digest = hashlib.sha256(str(before[:2]).encode())
        with path.open("rb", buffering=0) as source:
            for i in range(5):
                check()
                source.seek((size - block) * i // 4)
                data = source.read(block)
                if len(data) != block:
                    raise OSError("视频读取不完整")
                digest.update(data)
        key = "sample/" + digest.hexdigest()
    if _stamp(path) != before:
        raise OSError("扫描时文件发生变化，请重新扫描")
    return f"{VERSION}/{kind}/{key}", before


def _extract(path, kind, hw, check, report):
    try:
        if kind == "视频":
            return video_engine.fingerprint(path, hw, check, report), None
        return text_engine.fingerprint(path), None
    except (Cancelled, MemoryError):
        raise
    except Exception as exc:
        return None, str(exc) or type(exc).__name__


def _remaining(start, done, total):
    if not done:
        return "估算中"
    seconds = (time.monotonic() - start) * (total - done) / done
    return f"预计还需 {int(seconds // 60)} 分 {int(seconds % 60)} 秒"


def _index(files, db, hw, check, progress, result, workers, strict):
    """Keep control of SQLite and result order in a single coordinator."""
    counts = Counter((kind, size) for _, kind, size in files)
    pending = {}
    stages = {}
    keys = {}
    features = {}
    seen = set()
    iterator = iter(enumerate(files))
    started = last_report = last_read = time.monotonic()
    read = bytes_read()
    speed = ""
    pool = ThreadPoolExecutor(max_workers=workers)

    def submit():
        entry = next(iterator, None)
        if entry is None:
            return
        i, (path, kind, size) = entry
        full = strict or counts[kind, size] > 1
        stages[i] = "校验文件"
        pending[pool.submit(_key, path, kind, size, full, check)] = (i, None, None)

    try:
        for _ in range(min(len(files), workers)):
            submit()
        while pending:
            check()
            now = time.monotonic()
            if now - last_report >= 0.25 or last_report == started:
                if read is not None and now - last_read >= 0.75:
                    current = bytes_read()
                    if current is not None:
                        speed = f"主进程读取 {(current-read)/(now-last_read)/2**20:.1f} MiB/s    "
                        read, last_read = current, now
                done = len(keys)
                eta = _remaining(started, done, len(files))
                active = sorted(stages)
                lines = [f"{stages[i]}   ·   {files[i][0].name}" for i in active]
                rate = done * 60 / max(0.1, now - started)
                progress(done, len(files), f"{len(active)} 路并行    复用 {result.hits} 份    {eta}\n"
                         f"{speed}{rate:.1f} 个/分\n" + "\n".join(lines))
                last_report = now
            ready, _ = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            for future in ready:
                check()
                i, key, before = pending.pop(future)
                path, kind, size = files[i]
                try:
                    if key is None:
                        key, before = future.result()
                        if key not in seen and size:
                            seen.add(key)
                            row = db.execute("SELECT data FROM features WHERE key=?", (key,)).fetchone()
                            if row:
                                features[key] = json.loads(zlib.decompress(row[0]))
                                result.hits += 1
                            else:
                                stages[i] = "提取指纹"
                                def report(stage, index=i):
                                    stages[index] = stage
                                job = pool.submit(_extract, path, kind, hw, check, report)
                                pending[job] = (i, key, before)
                                continue
                    else:
                        feature, error = future.result()
                        if _stamp(path) != before:
                            raise OSError("提取时文件发生变化，请重新扫描")
                        if error:
                            result.errors.append(f"{path}  ·  {error}")
                        if feature is not None:
                            data = zlib.compress(json.dumps(feature, ensure_ascii=False).encode(), 1)
                            db.execute("INSERT OR REPLACE INTO features VALUES (?,?)", (key, data))
                            features[key] = feature
                    keys[i] = key
                    result.stamps[str(path)] = before
                except OSError as exc:
                    keys[i] = None
                    result.errors.append(f"{path}  ·  {exc}")
                stages.pop(i)
                submit()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return keys, features


def scan(roots, kinds, threshold, hw, database, check, progress, *, workers=0, strict=False):
    started = time.monotonic()
    result = Results()
    progress(0, 0, "正在查找文件…")
    files = list(discover(roots, kinds, check, result.errors, result.recycled))
    database.parent.mkdir(parents=True, exist_ok=True)
    workers = min(8, workers or automatic_workers(roots))
    db = sqlite3.connect(database, isolation_level=None)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS features (key TEXT PRIMARY KEY, data BLOB)")
        keys, features = _index(files, db, hw, check, progress, result, workers, strict)
    finally:
        db.close()

    items = {kind: {} for kind in kinds}
    first = {}
    for i, (path, kind, size) in enumerate(files):
        check()
        key = keys[i]
        if key is None:
            continue
        name = str(path)
        if key in first:
            other = first[key]
            result.files[name] = result.files[other]
            if other in result.video_durations:
                result.video_durations[name] = result.video_durations[other]
            result.pairs.append((other, name, "完全重复", 1.0, "两份文件的 SHA-256 相同"))
            continue
        first[key] = name
        info = "空文件" if not size else "仅完成字节比对"
        if key in features:
            items[kind][name] = features[key]
            info = features[key]["info"]
            if kind == "视频":
                result.video_durations[name] = features[key].get("duration", 0)
        result.files[name] = (kind, size, info)

    for kind, group in items.items():
        check()
        if len(group) < 2:
            continue
        progress(0, 0, f"正在比对{kind}指纹…")
        if kind == "视频":
            start = time.monotonic()
            def compared(n, total):
                progress(n, total, f"视频比对 · {_remaining(start, n, total)}\n正在对齐视频画面与音频")
            result.pairs.extend(video_engine.matches(group, threshold, check, compared))
        else:
            result.pairs.extend(text_engine.matches(group, threshold, check))
    result.pairs.sort(key=lambda pair: -pair[3])
    result.elapsed = time.monotonic() - started
    return result
