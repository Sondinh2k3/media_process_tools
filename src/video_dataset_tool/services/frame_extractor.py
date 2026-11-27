"""Extract labelling frames from clips / original videos (spec: Dac_ta_tool_cat_frame_video.md).

Pipeline per job (≤ 60 frames):
  ffprobe packet timestamps → choose the source frame nearest each target second →
  ffmpeg decodes with -copyts, `select`s exactly those frames, `showinfo` reports their real PTS,
  converts to rgb24 and crops on RGB (exact rows) → PNG files + small grey motion patches on a pipe.
Sources are only read (R3). Names are <video_id>_<seconds>.png on the original timeline (R2).
"""

import csv
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from ..core.frames import (
    FRAMES_COLUMNS,
    ClipFile,
    VideoEntry,
    crop_rows,
    find_clips,
    format_seconds,
    frame_name,
    load_gps,
    load_videos_csv,
    merge_ranges,
    motion_score,
    pick_nearest,
    seconds_decimals,
    still_intervals,
    target_range,
)
from ..core.paths import find_binary, io_path, subprocess_options

JOB_SIZE = 60
MOTION_WIDTH = 160
PNG_BYTES_PER_PIXEL = 1.8  # ~2–3 MB for 1920×756 RGB (spec §7); used only for estimates
SHOWINFO_RE = re.compile(
    r"Parsed_showinfo.*?\bn:\s*(\d+)\s+pts:\s*(-?\d+)\s+pts_time:(-?[\d.]+).*?\bs:(\d+)x(\d+)"
)


@dataclass(frozen=True)
class StreamInfo:
    width: int  # upright size, after the container rotation that FFmpeg applies by default
    height: int
    rotation: int
    start_time: float
    duration: float
    codec: str
    pix_fmt: str
    color_transfer: str


@dataclass(frozen=True)
class FrameOptions:
    videos_csv: Path
    out: Path
    clips: tuple[Path, ...] = ()
    fps: Fraction = Fraction(2)
    videos: tuple[str, ...] = ()
    include_test: bool = False
    still_mode: str = "diff"
    still_threshold: float = 2.0
    source: str = "auto"  # auto | original | clip
    overwrite: bool = False
    dry_run: bool = False


@dataclass
class Target:
    k: int
    name: str
    seconds: Fraction  # on the original video's timeline
    segment: int
    clip: ClipFile | None = None


@dataclass
class Job:
    kind: str  # goc | clip
    source: Path
    info: StreamInfo
    offset: float  # original-timeline second shown at the source's first frame
    targets: list[Target] = field(default_factory=list)

    def raw_time(self, seconds: Fraction) -> float:
        return self.info.start_time + float(seconds) - self.offset


@dataclass
class VideoResult:
    video_id: str
    status: str = "ok"  # ok | skipped | failed
    message: str = ""
    extracted: int = 0
    kept: int = 0
    dropped: dict = field(default_factory=dict)
    already: int = 0
    missing: int = 0


# ----------------------------------------------------------------------------- FFprobe / FFmpeg


def _run(args, timeout=120) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        **subprocess_options(),
    )


def probe_stream(path: Path, ffprobe: str) -> StreamInfo:
    result = _run(
        [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", io_path(path)]
    )
    if result.returncode:
        raise ValueError(f"FFprobe không đọc được {Path(path).name}.")
    data = json.loads(result.stdout)
    video = next(
        (
            s
            for s in data.get("streams", [])
            if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if video is None:
        raise ValueError(f"{Path(path).name} không có luồng video.")
    rotation = 0
    for side in video.get("side_data_list", []) or []:
        if "rotation" in side:
            rotation = int(round(float(side["rotation"])))
    if not rotation and video.get("tags", {}).get("rotate"):
        rotation = int(video["tags"]["rotate"])
    width, height = int(video["width"]), int(video["height"])
    if rotation % 180 and rotation % 90 == 0:
        width, height = height, width
    start = video.get("start_time") or data.get("format", {}).get("start_time") or 0
    duration = video.get("duration") or data.get("format", {}).get("duration") or 0
    return StreamInfo(
        width,
        height,
        rotation,
        float(start),
        float(duration),
        video.get("codec_name", "?"),
        video.get("pix_fmt", "?"),
        video.get("color_transfer", ""),
    )


def packet_times(path: Path, ffprobe: str, first: float, last: float) -> list[float]:
    """Presentation times (raw, in seconds) of video frames around [first, last]."""

    def read(interval):
        args = [ffprobe, "-v", "error", "-select_streams", "v:0"]
        if interval:
            args += ["-read_intervals", interval]
        args += ["-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", io_path(path)]
        result = _run(args, timeout=600)
        if result.returncode:
            raise ValueError(f"FFprobe không đọc được dấu thời gian của {Path(path).name}.")
        times = []
        for line in result.stdout.splitlines():
            value, _, flags = line.strip().partition(",")
            if value and value != "N/A" and "D" not in flags:
                times.append(float(value))
        return sorted(set(times))

    times = read(f"{max(0.0, first - 5):.6f}%{last + 5:.6f}")
    if not times or times[0] > first or times[-1] < last:
        times = read(None)  # Fall back to the whole file when seeking is unreliable.
    return times


def run_job(
    ffmpeg: str,
    job: Job,
    picks: list[float],
    *,
    top: int,
    width: int,
    height: int,
    xoay: int,
    motion: tuple[int, int, int, int],
    work: Path,
) -> list[tuple[int, float, bytes, Path]]:
    """Decode exactly `picks` (raw seconds). Returns (pts, pts_time, motion patch, png) in order."""
    count = len(picks)
    terms = "+".join(f"between(t\\,{t - 0.0005:.6f}\\,{t + 0.0005:.6f})" for t in picks)
    manual = {90: "transpose=1,", 180: "hflip,vflip,", 270: "transpose=2,"}.get(xoay, "")
    region_y, region_h, motion_w, motion_h = motion
    graph = (
        f"[0:v]select='{terms}',showinfo,{manual}format=rgb24,"
        f"crop={width}:{height - top}:0:{top}:exact=1,split=2[png][m];"
        f"[m]crop={width}:{region_h}:0:{region_y},"
        f"scale={motion_w}:{motion_h}:flags=area,format=gray[mo]"
    )
    seek = max(0.0, picks[0] - job.info.start_time - 3)
    args = [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info", "-copyts"]
    if seek > 0:
        args += ["-ss", f"{seek:.3f}", "-noaccurate_seek"]
    args += ["-i", io_path(job.source), "-filter_complex", graph]
    args += ["-map", "[png]", "-frames:v", str(count), "-fps_mode", "passthrough"]
    args += ["-f", "image2", "-c:v", "png", "-start_number", "0", str(work / "%06d.png")]
    args += ["-map", "[mo]", "-frames:v", str(count), "-fps_mode", "passthrough"]
    args += ["-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]
    lines: list[str] = []
    process = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        **subprocess_options(),
    )

    def read_errors():
        for raw in process.stderr:
            lines.append(raw.decode("utf-8", errors="replace").rstrip())

    reader = threading.Thread(target=read_errors, daemon=True)
    reader.start()
    patches = []
    try:
        size = motion_w * motion_h
        while len(patches) < count:
            chunk = process.stdout.read(size)
            if len(chunk) != size:
                break
            patches.append(chunk)
        process.stdout.read()
        process.wait()
        reader.join(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()
        process.stderr.close()
    infos = [m for m in map(SHOWINFO_RE.search, lines) if m]
    if process.returncode or len(patches) != count or len(infos) != count:
        tail = "\n".join(line for line in lines[-15:] if "showinfo" not in line)
        logging.error("FFmpeg frame extraction failed (%s):\n%s", job.source, tail)
        raise ValueError(
            f"FFmpeg trả về {len(infos)}/{count} frame cho {job.source.name}"
            f" (mã {process.returncode}). Xem extract_log.txt."
        )
    results = []
    for index, (match, patch) in enumerate(zip(infos, patches)):
        pts, pts_time = int(match[2]), float(match[3])
        if abs(pts_time - picks[index]) > 0.002:
            raise ValueError(
                f"{job.source.name}: frame thứ {index} có PTS {pts_time:.6f} khác dự kiến"
                f" {picks[index]:.6f}. Dừng để không đặt sai tên giây."
            )
        expected = (height, width) if xoay in (90, 270) else (width, height)
        if (int(match[4]), int(match[5])) != expected:
            raise ValueError(
                f"{job.source.name}: kích thước sau xoay {match[4]}x{match[5]} khác dự kiến"
                f" {expected[0]}x{expected[1]}. Kiểm tra metadata xoay."
            )
        png = work / f"{index:06d}.png"
        if not png.is_file():
            raise ValueError(f"FFmpeg không ghi được ảnh {png.name} cho {job.source.name}.")
        results.append((pts, pts_time, patch, png))
    return results


# ----------------------------------------------------------------------------- frames.csv


def read_frames_csv(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return {row["ten_anh"]: row for row in csv.DictReader(stream) if row.get("ten_anh")}


def write_frames_csv(path: Path, rows: dict[str, dict]):
    def order(row):
        try:
            return row["video_id"], float(row["giay"])
        except (KeyError, ValueError):
            return row.get("video_id", ""), math.inf

    fd, temporary = tempfile.mkstemp(prefix=".frames-", suffix=".csv.tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=FRAMES_COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(sorted(rows.values(), key=order))
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


# ----------------------------------------------------------------------------- orchestration


class FrameExtractor:
    def __init__(self, options: FrameOptions, report=print):
        self.options = options
        self.report = report
        self.ffmpeg = find_binary("ffmpeg")
        self.ffprobe = find_binary("ffprobe")
        if not self.ffmpeg or not self.ffprobe:
            raise ValueError(
                "Thiếu FFmpeg/FFprobe. Thêm vào PATH hoặc đặt VIDEO_DATASET_FFMPEG / VIDEO_DATASET_FFPROBE."
            )
        self.out = Path(options.out).expanduser().resolve()
        self.csv_path = self.out / "frames.csv"
        self.log_path = self.out / "extract_log.txt"
        self.rows: dict[str, dict] = {}
        self.log_lines: list[str] = []

    # -- logging
    def log(self, message: str, *, echo=True):
        self.log_lines.append(message)
        if echo:
            self.report(message)

    def flush_log(self):
        if self.options.dry_run or not self.log_lines:
            return
        with self.log_path.open("a", encoding="utf-8") as stream:
            stream.write("\n".join(self.log_lines) + "\n")
        self.log_lines.clear()

    # -- planning
    def video_ids(self, entries, clips) -> list[str]:
        ids = sorted({clip.video_id for clip in clips}) if clips is not None else sorted(entries)
        unknown = [video_id for video_id in ids if video_id not in entries]
        if unknown:
            raise ValueError(
                "Các video_id sau có clip nhưng chưa có trong videos.csv: "
                + ", ".join(unknown)
                + ". Thêm dòng cho chúng (hoặc chạy với --init-videos để tạo mẫu)."
            )
        if self.options.videos:
            wanted = set(self.options.videos)
            absent = wanted - set(ids)
            if absent:
                raise ValueError("Không có video/clip cho: " + ", ".join(sorted(absent)))
            ids = [video_id for video_id in ids if video_id in wanted]
        return ids

    def run(self) -> list[VideoResult]:
        options = self.options
        entries = load_videos_csv(options.videos_csv)
        clips = find_clips(options.clips) if options.clips else None
        if clips is not None and not clips:
            raise ValueError("Không tìm thấy clip nào theo mẫu <ID>__<IN>_<OUT>__<UUID>.mp4/.mkv.")
        ids = self.video_ids(entries, clips)
        if not options.dry_run:
            Path(io_path(self.out)).mkdir(parents=True, exist_ok=True)
            self.rows = read_frames_csv(self.csv_path)
        version = _run([self.ffmpeg, "-hide_banner", "-version"], timeout=30).stdout.split("\n")[0]
        self.log(
            f"=== {datetime.now().isoformat(timespec='seconds')} | fps={options.fps} "
            f"still={options.still_mode}({options.still_threshold}) source={options.source} "
            f"overwrite={options.overwrite} dry_run={options.dry_run}",
            echo=False,
        )
        self.log(f"ffmpeg: {version} ({self.ffmpeg})", echo=False)
        results = []
        try:
            for video_id in ids:
                entry = entries[video_id]
                if entry.tap == "test" and not options.include_test:
                    self.log(f"[{video_id}] bỏ qua: tập test (dùng --include-test nếu cần).")
                    results.append(VideoResult(video_id, "skipped", "tap=test"))
                    continue
                video_clips = (
                    [clip for clip in clips if clip.video_id == video_id] if clips else None
                )
                try:
                    results.append(self.process_video(entry, video_clips))
                except ValueError as exc:
                    self.log(f"[{video_id}] LỖI: {exc}")
                    results.append(VideoResult(video_id, "failed", str(exc)))
                finally:
                    self.flush_log()
        finally:
            self.flush_log()
        return results

    def process_video(self, entry: VideoEntry, clips: list[ClipFile] | None) -> VideoResult:
        options, video_id = self.options, entry.video_id
        result = VideoResult(video_id)
        original = entry.file_goc if entry.file_goc and entry.file_goc.is_file() else None
        if options.source == "original" and original is None:
            raise ValueError(f"--source original nhưng file_goc không tồn tại: {entry.file_goc}")
        use_original = options.source != "clip" and original is not None
        if clips is None and not use_original:
            raise ValueError(
                "Không có --clips nên cần trích cả video gốc, nhưng file_goc trống hoặc không tồn tại."
            )

        # Geometry and sources.
        clip_infos: dict[Path, StreamInfo] = {}
        if use_original:
            info = probe_stream(original, self.ffprobe)
            duration_ms = math.floor(info.duration * 1000)
            ranges = (
                [(c.start_ms, min(c.end_ms, duration_ms)) for c in clips]
                if clips
                else [(0, duration_ms)]
            )
            ranges = [(start, end) for start, end in ranges if end > start]
        else:
            fast = [c.path.name for c in clips if c.mode == "fast"]
            if fast:
                raise ValueError(
                    "Clip Fast (.mkv) có điểm đầu lệch theo keyframe nên không suy ra được giây gốc: "
                    + ", ".join(fast)
                    + ". Điền file_goc để trích từ video gốc, hoặc xuất lại clip Precise."
                )
            for clip in clips:
                clip_infos[clip.path] = probe_stream(clip.path, self.ffprobe)
            info = next(iter(clip_infos.values()))
            for clip, other in clip_infos.items():
                if (other.width, other.height) != (info.width, info.height):
                    raise ValueError(
                        f"Clip {clip.name} có kích thước {other.width}x{other.height} khác các clip khác."
                    )
            ranges = [(c.start_ms, c.end_ms) for c in clips]
        width, height = (
            (info.height, info.width) if entry.xoay in (90, 270) else (info.width, info.height)
        )
        top = crop_rows(entry, height)
        crop_h = height - top
        region_h = max(1, math.floor(crop_h * 0.4))
        motion_w = min(MOTION_WIDTH, width)
        motion = (crop_h - region_h, region_h, motion_w, max(1, round(motion_w * region_h / width)))

        # Targets on the original timeline, merged across overlapping clips.
        gap_ms = math.ceil(1000 / options.fps)
        segments = merge_ranges(ranges, gap_ms)
        ordered_clips = sorted(clips, key=lambda c: (c.start_ms, c.end_ms)) if clips else []
        targets: list[Target] = []
        names = set()
        for index, (start, end) in enumerate(segments):
            for k in target_range(start, end, options.fps):
                name = frame_name(video_id, k, options.fps)
                if name in names:
                    raise ValueError(f"Hai frame trùng tên {name}; kiểm tra --fps.")
                names.add(name)
                seconds = Fraction(k) / options.fps
                clip = None
                if not use_original:
                    clip = next(
                        (
                            c
                            for c in ordered_clips
                            if Fraction(c.start_ms, 1000) <= seconds < Fraction(c.end_ms, 1000)
                        ),
                        None,
                    )
                    if clip is None:
                        continue
                targets.append(Target(k, name, seconds, index, clip))
        if not options.overwrite:
            todo = [t for t in targets if t.name not in self.rows]
            result.already = len(targets) - len(todo)
            targets = todo

        source_label = f"video gốc {original}" if use_original else f"{len(clips)} clip"
        rotation = f", xoay metadata {info.rotation}°" if info.rotation else ""
        manual = f", xoay thủ công {entry.xoay}°" if entry.xoay else ""
        self.log(
            f"[{video_id}] tap={entry.tap}, nguồn: {source_label}{rotation}{manual}; "
            f"{width}x{height} → cắt {top} hàng → {width}x{crop_h}; "
            f"{len(segments)} đoạn, {len(targets)} frame cần trích"
            + (f", {result.already} frame đã có (bỏ qua)" if result.already else "")
        )
        if info.color_transfer in {"arib-std-b67", "smpte2084"} or re.search(
            r"p1[02]", info.pix_fmt
        ):
            self.log(
                f"[{video_id}] CẢNH BÁO: video {info.pix_fmt}/{info.color_transfer or 'sdr'} (10-bit/HDR). "
                "Ảnh RGB 8-bit được chuyển bằng swscale, không tone-map; cần so với cách AI box giải mã (T1)."
            )
        if not use_original:
            self.log(
                f"[{video_id}] CẢNH BÁO: trích từ clip đã mã hóa lại, không phải video gốc; giây gốc = IN + "
                "thời điểm trong clip (lệch ≤ 1 frame). Khi có video gốc, điền file_goc rồi chạy với --overwrite."
            )
        if options.dry_run:
            estimate = len(targets) * width * crop_h * PNG_BYTES_PER_PIXEL
            self.log(
                f"[{video_id}] dry-run: tối đa {len(targets)} ảnh, ~{estimate / 1e9:.2f} GB "
                "(trước khi bỏ frame đứng yên)."
            )
            return result
        if not targets:
            return result

        folder = self.out / video_id
        Path(io_path(folder)).mkdir(parents=True, exist_ok=True)
        estimate = len(targets) * width * crop_h * PNG_BYTES_PER_PIXEL
        free = shutil.disk_usage(io_path(folder)).free
        if free < estimate * 1.1:
            raise ValueError(
                f"Dung lượng trống {free / 1e9:.1f} GB < ước lượng {estimate / 1e9:.1f} GB."
            )
        if options.overwrite:
            for target in targets:
                old = self.rows.pop(target.name, None)
                if old and old.get("giu") == "1":
                    Path(io_path(folder / target.name)).unlink(missing_ok=True)

        # Jobs: consecutive targets from the same source and segment, ≤ JOB_SIZE each.
        jobs: list[Job] = []
        for target in targets:
            if use_original:
                key = ("goc", original, 0.0)
                job_info = info
            else:
                key = ("clip", target.clip.path, target.clip.start_ms / 1000)
                job_info = clip_infos[target.clip.path]
            last = jobs[-1] if jobs else None
            if (
                last is None
                or (last.kind, last.source, last.offset) != key
                or last.targets[-1].segment != target.segment
                or len(last.targets) >= JOB_SIZE
            ):
                jobs.append(Job(key[0], key[1], job_info, key[2]))
            jobs[-1].targets.append(target)

        gps_intervals = []
        if options.still_mode == "gps":
            if not entry.file_gps or not entry.file_gps.is_file():
                raise ValueError("--still-mode gps cần cột file_gps (CSV giay,toc_do) hợp lệ.")
            gps_intervals = still_intervals(load_gps(entry.file_gps))
        decimals = seconds_decimals(options.fps)
        reference, reference_segment, gps_used = None, None, set()
        work = Path(tempfile.mkdtemp(prefix=".tmp-", dir=io_path(folder)))
        started = time.monotonic()
        try:
            for number, job in enumerate(jobs, start=1):
                wanted = [(t, job.raw_time(t.seconds)) for t in job.targets]
                times = packet_times(
                    job.source, self.ffprobe, min(w for _, w in wanted), max(w for _, w in wanted)
                )
                picks, missing = pick_nearest(times, wanted, 0.5 / float(options.fps))
                for target in missing:
                    self.log(
                        f"[{video_id}] không có frame gần {target.name} trong {job.source.name}; bỏ qua.",
                        echo=False,
                    )
                result.missing += len(missing)
                if not picks:
                    continue
                for path in work.glob("*.png"):
                    path.unlink()
                frames = run_job(
                    self.ffmpeg,
                    job,
                    [t for _, t in picks],
                    top=top,
                    width=width,
                    height=height,
                    xoay=entry.xoay,
                    motion=motion,
                    work=work,
                )
                for (target, _), (pts, pts_time, patch, png) in zip(picks, frames):
                    actual = job.offset + pts_time - job.info.start_time
                    if reference_segment != target.segment:
                        reference, reference_segment = None, target.segment
                    score = None if reference is None else motion_score(patch, reference)
                    keep, reason = True, ""
                    if options.still_mode == "diff" and score is not None:
                        keep = score >= options.still_threshold
                    elif options.still_mode == "gps":
                        hit = next(
                            (i for i, (a, b) in enumerate(gps_intervals) if a <= actual <= b), None
                        )
                        if hit is not None:
                            keep = hit not in gps_used
                            gps_used.add(hit)
                    if keep:
                        reference = patch
                        destination = Path(io_path(folder / target.name))
                        if destination.exists() and not options.overwrite:
                            self.log(
                                f"[{video_id}] ghi lại {target.name} (file có sẵn nhưng chưa có trong frames.csv).",
                                echo=False,
                            )
                        os.replace(png, destination)
                        result.kept += 1
                    else:
                        reason = "dung_yen"
                        png.unlink(missing_ok=True)
                        result.dropped[reason] = result.dropped.get(reason, 0) + 1
                    result.extracted += 1
                    self.rows[target.name] = {
                        "ten_anh": target.name,
                        "video_id": video_id,
                        "tap": entry.tap,
                        "giay": str(Decimal(format_seconds(target.seconds, decimals))),
                        "pts": pts,
                        "rong": width,
                        "cao": crop_h,
                        "cat_tren_px": top,
                        "giu": 1 if keep else 0,
                        "ly_do_loai": reason,
                        "chuyen_dong": "" if score is None else f"{score:.2f}",
                        "giay_thuc": f"{actual:.3f}",
                        "nguon_trich": job.kind,
                        "file_nguon": str(job.source),
                    }
                write_frames_csv(self.csv_path, self.rows)
                self.report(
                    f"[{video_id}] {number}/{len(jobs)}: đã trích {result.extracted}, giữ {result.kept}"
                )
        finally:
            shutil.rmtree(work, ignore_errors=True)
        dropped = ", ".join(f"{k}={v}" for k, v in result.dropped.items()) or "0"
        self.log(
            f"[{video_id}] xong trong {time.monotonic() - started:.1f}s: trích {result.extracted}, "
            f"giữ {result.kept}, loại {dropped}, thiếu frame {result.missing}."
        )
        if (
            options.still_mode == "off"
            and abs(result.extracted + result.missing - len(targets)) > 0
        ):
            self.log(f"[{video_id}] CẢNH BÁO: số frame trích khác số mục tiêu {len(targets)}.")
        return result


def init_videos_csv(path: Path, clip_paths) -> list[str]:
    """Write a videos.csv template listing the video IDs found in clip names (never overwrites)."""
    path = Path(path)
    if path.exists():
        raise ValueError(f"{path} đã tồn tại; không ghi đè.")
    ids = sorted({clip.video_id for clip in find_clips(clip_paths)})
    if not ids:
        raise ValueError("Không tìm thấy clip nào để lập videos.csv.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["video_id", "tap", "file_goc", "cat_tren_px", "ty_le_cat_tren", "co_gps"])
        for video_id in ids:
            writer.writerow([video_id, "train", "", "", "", "không"])
    return ids
