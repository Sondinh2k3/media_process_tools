"""Simple frame extraction: a folder of videos in, a folder of PNG frames out.

No videos.csv and no filename rules. For each video file found:
  <output>/<video name>/<video name>_<seconds>.png
where <seconds> is the time of the frame from the start of that video file.
Optional: crop N rows at the top (sky), drop near-identical frames (vehicle standing still).
Source videos are only read.
"""

import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from ..core.frames import frame_name
from ..core.paths import find_binary, io_path, subprocess_options

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".m4v", ".ts", ".mts", ".m2ts", ".webm", ".flv", ".wmv",
}


@dataclass(frozen=True)
class SimpleOptions:
    input: Path
    output: Path
    fps: Fraction = Fraction(2)
    crop_top: int = 0
    skip_still: bool = False
    recursive: bool = False
    overwrite: bool = False


@dataclass
class SimpleResult:
    video: Path
    status: str  # ok | skipped | failed
    frames: int = 0
    message: str = ""


def find_videos(folder: Path, recursive: bool) -> list[Path]:
    if folder.is_file():
        return [folder]
    if not folder.is_dir():
        raise ValueError(f"Không tìm thấy thư mục đầu vào: {folder}")
    pattern = "**/*" if recursive else "*"
    return sorted(
        p for p in folder.glob(pattern)
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    )


def build_filter(fps: Fraction, crop_top: int, skip_still: bool) -> str:
    parts = ["setpts=PTS-STARTPTS", f"fps={fps.numerator}/{fps.denominator}"]
    if skip_still:
        # Drops frames that barely differ from the last kept frame; timestamps are preserved.
        parts.append("mpdecimate")
    parts.append("format=rgb24")  # crop on RGB, so odd row counts are exact
    if crop_top:
        parts.append(f"crop=iw:ih-{crop_top}:0:{crop_top}")
    return ",".join(parts)


def extract_video(video: Path, out_dir: Path, options: SimpleOptions, ffmpeg: str) -> int:
    """Decode one video into out_dir; returns the number of PNG files written."""
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".tmp_", dir=out_dir.parent))
    try:
        command = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-i", io_path(video),
            "-map", "0:v:0", "-an", "-sn", "-dn",
            "-vf", build_filter(options.fps, options.crop_top, options.skip_still),
            "-fps_mode", "passthrough", "-frame_pts", "1",
            io_path(work / "%09d.png"),
        ]
        proc = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace",
            **subprocess_options(),
        )
        if proc.returncode != 0:
            detail = proc.stderr.strip().splitlines()
            raise RuntimeError(detail[-1] if detail else f"ffmpeg lỗi mã {proc.returncode}")
        frames = sorted(work.glob("*.png"))
        if not frames:
            raise RuntimeError("ffmpeg không xuất được frame nào.")
        stem = video.stem
        for frame in frames:
            frame.rename(work / frame_name(stem, int(frame.stem), options.fps))
        if out_dir.exists():
            shutil.rmtree(out_dir)
        work.rename(out_dir)
        return len(frames)
    finally:
        if work.exists():
            shutil.rmtree(work, ignore_errors=True)


def run_simple(options: SimpleOptions, report=print) -> list[SimpleResult]:
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        raise ValueError("Không tìm thấy ffmpeg. Đặt biến VIDEO_DATASET_FFMPEG hoặc thêm vào PATH.")
    if options.crop_top < 0:
        raise ValueError("--crop-top phải ≥ 0.")
    videos = find_videos(options.input, options.recursive)
    if not videos:
        raise ValueError(f"Không có file video nào trong {options.input}")
    output = options.output.resolve()
    results = []
    report(f"Tìm thấy {len(videos)} video. fps={options.fps}, cắt trên {options.crop_top} px"
           f"{', bỏ frame đứng yên' if options.skip_still else ''}.")
    for index, video in enumerate(videos, 1):
        out_dir = output / video.stem
        prefix = f"[{index}/{len(videos)}] {video.name}"
        if out_dir.exists() and any(out_dir.iterdir()) and not options.overwrite:
            report(f"{prefix}: bỏ qua, đã có {out_dir} (dùng --overwrite để trích lại)")
            results.append(SimpleResult(video, "skipped"))
            continue
        started = time.monotonic()
        try:
            count = extract_video(video, out_dir, options, ffmpeg)
        except (RuntimeError, OSError) as exc:
            report(f"{prefix}: LỖI {exc}")
            results.append(SimpleResult(video, "failed", message=str(exc)))
            continue
        report(f"{prefix}: {count} ảnh → {out_dir} ({time.monotonic() - started:.1f} s)")
        results.append(SimpleResult(video, "ok", count))
    return results
