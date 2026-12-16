"""Group matches and perform only explicitly selected file operations."""
from collections import defaultdict
from datetime import datetime
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

BIN = ".SimilarFiles-Recycle"
_BATCH = re.compile(r"SF-\d{8}-\d{6}-[a-f0-9]{12}")


def stamp(path):
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise OSError("文件类型已变化，请重新扫描")
    return info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino, info.st_ctime_ns


def verify(name, original):
    path = Path(name)
    if stamp(path) != original:
        raise OSError(f"文件在扫描后已变化，请重新扫描。\n{name}")
    return path


def groups(pairs):
    """Connected components. Only explicit edges are presented as matches."""
    neighbors = defaultdict(list)
    for a, b, *_ in pairs:
        neighbors[a].append(b)
        neighbors[b].append(a)
    number = {}
    members = []
    for path in neighbors:
        if path in number:
            continue
        queue = [path]
        members.append(queue)
        number[path] = len(members)
        for node in queue:
            for other in neighbors[node]:
                if other not in number:
                    number[other] = len(members)
                    queue.append(other)
    return number, members


def remaining_pairs(original, removed):
    # The scanner compares one representative per byte-identical set. If it
    # leaves, another identical file may stand in for that same representative.
    replacement = {}
    for a, b, kind, *_ in original:
        if kind == "完全重复" and a in removed and b not in removed:
            replacement.setdefault(a, b)
    pairs = []
    for a, b, *detail in original:
        a, b = replacement.get(a, a), replacement.get(b, b)
        if a != b and a not in removed and b not in removed:
            pairs.append((a, b, *detail))
    return pairs


def check_selection(members, selected, stamps):
    if not selected or not set(selected) < set(members):
        raise ValueError("请勾选要删除的文件，并至少保留一份。")
    for name in members:
        verify(name, stamps[name])
    # Compare identities once per file, including mapped-drive aliases.
    deleting = {stamps[name][2:4] for name in selected}
    kept = set(members) - set(selected)
    if not any(stamps[name][2:4] not in deleting for name in kept):
        raise ValueError("保留项和删除项指向同一文件，请检查盘符或路径。")


def _safe_dir(path):
    return not path.is_symlink() and not path.is_junction() and path.is_dir()


def list_bin(folder, entries, errors, suffixes):
    try:
        if not _safe_dir(folder):
            return
        for batch in folder.iterdir():
            if not _BATCH.fullmatch(batch.name) or not _safe_dir(batch):
                continue
            for path in batch.iterdir():
                if path.suffix[1:].lower() in suffixes and path.is_file() and not path.is_symlink():
                    entries[str(path)] = stamp(path)
    except OSError as exc:
        errors.append(str(exc))


def recycle(name, original):
    path = verify(name, original)
    folder = path.parent / BIN
    folder.mkdir(exist_ok=True)
    if not _safe_dir(folder):
        raise OSError("回收区不是普通目录，已拒绝操作")
    batch = folder / (datetime.now().strftime("SF-%Y%m%d-%H%M%S-") + uuid4().hex[:12])
    batch.mkdir()
    target = batch / path.name
    try:
        verify(name, original)
        if os.path.lexists(target):
            raise FileExistsError(str(target))
        path.rename(target)
    except OSError:
        _remove_empty(batch)
        raise
    return str(target)


def _remove_empty(batch):
    try:
        batch.rmdir()
        batch.parent.rmdir()
    except OSError:
        pass  # Never remove other content or fail a completed file operation.


def destination(path):
    batch = path.parent
    if batch.parent.name.casefold() != BIN.casefold() or not _BATCH.fullmatch(batch.name):
        raise ValueError("不是本应用的回收区文件")
    return batch.parent.parent / path.name


def process_bin(name, original, *, permanent):
    path = Path(name)
    target = destination(path)
    if not _safe_dir(path.parent.parent) or not _safe_dir(path.parent):
        raise OSError("回收区路径发生变化，请重新扫描")
    verify(name, original)
    if permanent:
        path.unlink()
    else:
        if os.path.lexists(target):
            raise FileExistsError(f"原位置已有同名文件，未覆盖。\n{target}")
        path.rename(target)
    _remove_empty(path.parent)
    return str(target)


def video_choices(batches, result):
    """Recommend one keeper only if it matches all versions without clip edges."""
    numbers = {name: n for n, names in batches.items() for name in names}
    edges = defaultdict(list)
    for a, b, kind, *_ in result.pairs:
        if a in numbers and numbers[a] == numbers.get(b):
            edges[numbers[a]].append((a, b, kind))
    return {n: _choose_video(names, edges[n], result) for n, names in batches.items()}


def _choose_video(names, edges, result):
    if any(result.files[p][0] != "视频" for p in names):
        return None, "仅支持视频"
    # Exact copies form stars rooted at the file used for visual comparisons.
    copies = {b for _, b, kind in edges if kind == "完全重复"}
    versions = [p for p in names if p not in copies]
    if len(versions) == 1:
        return versions[0], "内容完全相同，保留首份"
    if any("片段" in kind for _, _, kind in edges):
        return None, "包含视频片段"

    ranking = {}
    durations = []
    for path in versions:
        _, size, info = result.files[path]
        # The v2 index stores dimensions at the start of the info field.
        dimensions = re.match(r"^(\d+)×(\d+)\s", info)
        seconds = result.video_durations.get(path, 0)
        if not dimensions or not seconds or seconds <= 0:
            return None, "缺少分辨率或时长"
        width, height = map(int, dimensions.groups())
        if not width or not height:
            return None, "缺少分辨率"
        durations.append(seconds)
        ranking[path] = (width * height, size * 8 / seconds)
    longest = max(durations)
    if longest - min(durations) > max(0.5, min(2, longest * 0.01)):
        return None, "时长差异较大"

    best = max(versions, key=ranking.get)
    direct = {b if a == best else a for a, b, _ in edges if best in (a, b)}
    if not set(versions) <= direct | {best}:
        return None, "存在未与首选版本直接匹配的文件"
    pixels, bitrate = ranking[best]
    if sum(value[0] == pixels for value in ranking.values()) == 1:
        reason = "分辨率最高"
    elif sum(value == ranking[best] for value in ranking.values()) == 1:
        reason = f"同分辨率，估算总码率较高（{bitrate / 1e6:.2f} Mb/s）"
    else:
        reason = "分辨率和估算总码率相同，保留首份"
    return best, reason
