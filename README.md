# SimilarFiles · 相似文件查找

A local Windows desktop tool for finding near-duplicate Chinese text and videos. Review matched pairs, see why they matched and recover files from an application-managed recycle area. The interface is in Simplified Chinese.

离线比较文本和视频。简繁、编码、标点及换行不同的文本可以一起比较。视频结合抽帧、画面指纹、时间偏移与音频证据，支持转码、镜像和片段匹配。扫描只读，文件操作需要手动确认。

## Run from source

Use Windows x64, Python 3.12 and FFmpeg with Chromaprint. Put ffmpeg and ffprobe on PATH. In PowerShell 7 run

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Run the isolated tests with `python -B -m unittest -q` in the activated environment. For a local Windows build, run `./build.ps1` with a static FFmpeg toolchain. This repository distributes source only. Review third-party redistribution requirements before sharing packaged builds.

## 使用和数据保护

1. 先用可丢弃的副本试扫。拖入文件夹，选文本或视频，按 F5。默认相似度为 80%。
2. 打开匹配组逐对核实。相似分数不能证明两份文件可以互换。组内可能只有间接关联。
3. “自动选择”按分辨率、估算码率建议保留视频，片段和不确定的组留给人工判断。请另行检查字幕、音轨和实际清晰度。
4. 勾选表示准备移入应用回收区。确认后可从应用回收区还原。永久删除前请核对备份。

The local SQLite index stores fingerprints. CSV exports contain full paths. Keep indexes, exports, original media and recovery data private. For large or slow disks, start with automatic concurrency and reuse the index between scans.
