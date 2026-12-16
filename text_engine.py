"""Offline text normalization, candidate indexing and overlap verification."""

import base64
import codecs
import hashlib
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path

import numpy as np
from charset_normalizer import from_bytes
from datasketch import MinHash, MinHashLSH, MinHashLSHEnsemble
from opencc import OpenCC

MAX_BYTES = 64 * 1024 * 1024
SHINGLE_WIDTH = 4
SKETCH_SIZE = 8192
PERMUTATIONS = 128

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")
_COMMON = frozenset(
    "的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可主发年"
    "动同工也能下过子说产种面而方后多定行学法所民得经十三之进着等部度家电力里如水化"
    "高自二理起小物现实加量都两体制机当使点从业本去把性好应开它合还因由其些然前外天"
    "政四日社义事平形相全表间样与关各重新内数正心反你明看又么利比但问果很最做名向道"
    "文书考试阅读测试简繁传统编码档案内容欢迎世界天气快乐欢迎使用苹果软件资料记录报告整理附录段落"
)


@lru_cache(maxsize=1)
def _converter():
    return OpenCC("t2s")


def _valid(text):
    return _CONTROL.search(text) is None


def _decode(raw):
    for bom, encoding in (
        (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    ):
        if raw.startswith(bom):
            text = raw.decode(encoding)
            if _valid(text):
                return text, encoding.upper()
            raise UnicodeError("文本包含二进制控制字符")

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    else:
        if _valid(text):
            return text, "UTF-8"

    if re.search(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]", raw):
        if len(raw) % 2 == 0:
            sample = raw[:65536]
            even, odd = sample[::2].count(0), sample[1::2].count(0)
            if max(even, odd) >= max(2, len(sample) * 0.15) and min(even, odd) == 0:
                encoding = "utf-16-le" if even < odd else "utf-16-be"
                text = raw.decode(encoding)
                if _valid(text):
                    return text, encoding.upper()
        raise UnicodeError("文本包含二进制控制字符")

    # Short GB18030 and Big5 samples may both decode cleanly. Common Chinese
    # characters after simplification help distinguish them when confidence is low.
    candidates = []
    detected = from_bytes(raw[:65536]).best()
    encodings = {"gb18030": "GB18030", "big5": "Big5", "cp950": "CP950"}
    if detected is not None:
        encodings.setdefault(detected.encoding, detected.encoding.upper())
    for encoding, label in encodings.items():
        try:
            text = raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        if not _valid(text):
            continue
        sample = text[:8192]
        simplified = _converter().convert(sample)
        cjk = sum("㐀" <= char <= "鿿" for char in simplified)
        common = sum(char in _COMMON for char in simplified)
        unexpected = sum(unicodedata.category(char) in {"Co", "Cn"} for char in sample)
        score = (4 * common + cjk - 5 * unexpected) / max(1, len(sample))
        if detected is not None and encoding == detected.encoding:
            score += 0.3 + detected.coherence
        candidates.append((score, text, label))
    if candidates:
        _, text, label = max(candidates, key=lambda item: item[0])
        return text, label
    raise UnicodeError("无法识别文本编码，或文件含有二进制内容")


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pack(values):
    return base64.b64encode(values.astype("<u4", copy=False).tobytes()).decode("ascii")


def _unpack(value):
    return np.frombuffer(base64.b64decode(value), dtype="<u4")


def _shingles(text):
    retained = np.empty(0, dtype=np.uint32)
    count = len(text) - SHINGLE_WIDTH + 1
    for start in range(0, count, 32768):
        width = min(32768, count - start)
        chunk = text[start:start + width + SHINGLE_WIDTH - 1]
        chars = np.frombuffer(chunk.encode("utf-32-le"), dtype="<u4")
        hashes = chars[:width].copy()
        for offset in range(1, SHINGLE_WIDTH):
            hashes *= 16777619
            hashes ^= chars[offset:width + offset]
        # Mix the polynomial hash so a numerical cutoff samples the full set.
        hashes ^= hashes >> 16
        hashes *= 0x7FEB352D
        hashes ^= hashes >> 15
        hashes *= 0x846CA68B
        hashes ^= hashes >> 16
        retained = np.union1d(retained, hashes)[:SKETCH_SIZE]
    return retained


def fingerprint(path: Path) -> dict:
    with path.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"文本超过 {MAX_BYTES // (1024 * 1024)} MiB 上限")
    text, encoding = _decode(raw)
    del raw
    result = {"info": f"{encoding} · {len(text):,} 字符"}
    if not text.strip():
        return result

    simplified = _converter().convert(text)
    normalized = unicodedata.normalize("NFKC", simplified)
    ignored = {ord(char): None for char in set(normalized)
               if char.isspace() or unicodedata.category(char)[0] in "PZ"}
    compact = normalized.translate(ignored)
    result.update(decoded=_digest(text), simplified=_digest(simplified))
    if not compact:
        return result
    shingles = _shingles(compact)
    result.update(compact=_digest(compact), length=len(compact))
    if len(shingles):
        sketch = MinHash(num_perm=PERMUTATIONS)
        for start in range(0, len(shingles), 1024):
            sketch.update_batch(shingles[start:start + 1024])
        result.update(shingles=_pack(shingles), minhash=_pack(sketch.hashvalues))
    return result


def _overlap(first, second):
    # Compare both samples over the same hash range if either set was capped.
    cutoff = min(values[-1] if len(values) == SKETCH_SIZE else 0xFFFFFFFF
                 for values in (first, second))
    first = first[:first.searchsorted(cutoff, side="right")]
    second = second[:second.searchsorted(cutoff, side="right")]
    common = len(np.intersect1d(first, second, assume_unique=True))
    union = len(first) + len(second) - common
    return (common / union if union else 0.0,
            common / len(first) if len(first) >= 6 else 0.0)


def matches(
    items: dict[str, dict], threshold: float, check: Callable[[], None]
) -> Iterator[tuple[str, str, str, float, str]]:
    exact_layers = (
        ("decoded", "文本内容相同", "解码后的字符完全相同"),
        ("simplified", "繁简归一后相同", "转为简体后的字符完全相同"),
        ("compact", "标点排版归一后相同", "统一字符宽度并忽略标点及空白后相同"),
    )
    groups = {field: defaultdict(list) for field, _, _ in exact_layers}
    indexed = {}
    for path, data in items.items():
        check()
        for layer, (field, reason, detail) in enumerate(exact_layers):
            if field not in data:
                continue
            group = groups[field][data[field]]
            for other in group:
                check()
                if not any(data.get(earlier) == items[other].get(earlier)
                           for earlier, _, _ in exact_layers[:layer]):
                    yield other, path, reason, 1.0, detail
            group.append(path)
        if "shingles" in data:
            shingles = _unpack(data["shingles"])
            sketch = MinHash(hashvalues=_unpack(data["minhash"]).astype(np.uint64))
            indexed[path] = (shingles, sketch)

    if len(indexed) < 2:
        return
    candidate_threshold = max(0.1, threshold - 0.15)
    similarity = MinHashLSH(threshold=min(0.85, candidate_threshold), num_perm=PERMUTATIONS)
    containment = MinHashLSHEnsemble(
        threshold=candidate_threshold, num_perm=PERMUTATIONS, num_part=8
    )
    def entries():
        for path, (shingles, sketch) in indexed.items():
            check()
            yield path, sketch, len(shingles)

    containment.index(entries())

    # A short excerpt may retain only a few hashes in a large document's
    # sample, which can hide it from the MinHash indexes.
    anchors = defaultdict(list)
    order = {path: position for position, path in enumerate(indexed)}
    for path, (shingles, _) in indexed.items():
        check()
        if items[path]["length"] >= 24 and len(shingles) >= 6:
            for value in shingles[:8]:
                anchors[int(value)].append(path)

    reported = set()
    for path, (shingles, sketch) in indexed.items():
        check()
        data = items[path]
        candidates = set(similarity.query(sketch))
        candidates.update(
            other for other in containment.query(sketch, len(shingles))
            if items[other]["length"] > data["length"]
        )
        if len(shingles) == SKETCH_SIZE:
            for value in shingles:
                candidates.update(other for other in anchors.get(int(value), ())
                                  if len(indexed[other][0]) < SKETCH_SIZE)
        for other in sorted(candidates, key=order.__getitem__):
            check()
            other_data = items[other]
            if other == path or data["compact"] == other_data["compact"]:
                continue
            pair = tuple(sorted((order[other], order[path])))
            if pair in reported:
                continue
            shorter, longer = sorted((path, other), key=lambda key: items[key]["length"])
            score, coverage = _overlap(indexed[shorter][0], indexed[longer][0])
            short_length = items[shorter]["length"]
            long_length = items[longer]["length"]
            if score >= threshold:
                reported.add(pair)
                yield other, path, "文本近似", score, f"字符片段重合度 {score:.1%}"
            elif short_length >= 24 and long_length >= 1.2 * short_length and coverage >= threshold:
                reported.add(pair)
                yield other, path, "文本包含", coverage, f"较短文本片段覆盖率 {coverage:.1%} · {shorter}"
        similarity.insert(path, sketch)
