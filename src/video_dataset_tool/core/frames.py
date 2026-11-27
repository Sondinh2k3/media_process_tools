"""Pure rules for frame extraction (spec: Dac_ta_tool_cat_frame_video.md).

Nothing here touches FFmpeg, so naming, cropping and selection can be unit-tested exactly.
"""

import bisect
import csv
import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path

VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_]+")
TAPS = ("train", "val", "test")
_TIME = r"(\d{2,})-([0-5]\d)-([0-5]\d)\.(\d{3})"
# Names produced by core/filenames.py: <ID>__<HH-MM-SS.mmm>_<HH-MM-SS.mmm>__<UUID>.<mp4|mkv>
CLIP_NAME_RE = re.compile(
    rf"(?P<id>.+)__{_TIME}_{_TIME}__(?P<uuid>[0-9a-fA-F-]{{36}})\.(?P<ext>mp4|mkv)", re.I
)
FRAMES_COLUMNS = [
    "ten_anh",
    "video_id",
    "tap",
    "giay",
    "pts",
    "rong",
    "cao",
    "cat_tren_px",
    "giu",
    "ly_do_loai",
    "chuyen_dong",
    # Extra traceability columns (after the columns defined by the spec).
    "giay_thuc",
    "nguon_trich",
    "file_nguon",
]
MAX_FPS = Fraction(30)


@dataclass(frozen=True)
class ClipFile:
    path: Path
    video_id: str
    start_ms: int
    end_ms: int
    mode: str  # precise (MP4, re-encoded from IN) or fast (MKV, keyframe-approximate start)


@dataclass(frozen=True)
class VideoEntry:
    video_id: str
    tap: str
    file_goc: Path | None
    cat_tren_px: int | None
    ty_le_cat_tren: Decimal | None
    file_gps: Path | None = None
    xoay: int = 0


def _ms(groups) -> int:
    hours, minutes, seconds, millis = map(int, groups)
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


def parse_clip_name(path: Path) -> ClipFile | None:
    match = CLIP_NAME_RE.fullmatch(Path(path).name)
    if not match:
        return None
    groups = match.groups()
    start, end = _ms(groups[1:5]), _ms(groups[5:9])
    if end <= start:
        return None
    mode = "fast" if match["ext"].lower() == "mkv" else "precise"
    return ClipFile(Path(path), match["id"], start, end, mode)


def find_clips(paths) -> list[ClipFile]:
    """Accept clip files or folders (scanned recursively); ignore files that are not clips."""
    found = {}
    for path in paths:
        path = Path(path)
        if path.is_dir():
            candidates = [p for p in path.rglob("*") if p.suffix.lower() in {".mp4", ".mkv"}]
        elif path.is_file():
            candidates = [path]
        else:
            raise ValueError(f"Không tìm thấy clip hoặc thư mục clip: {path}")
        for candidate in candidates:
            candidate = candidate.resolve()
            clip = parse_clip_name(candidate)
            if clip is None:
                if path.is_file():
                    raise ValueError(
                        f"Tên file không theo mẫu clip <ID>__<IN>_<OUT>__<UUID>: {path.name}"
                    )
                continue
            found[str(candidate).lower()] = clip
    return sorted(found.values(), key=lambda c: (c.video_id, c.start_ms, c.end_ms, c.path.name))


def parse_ratio(text: str) -> Decimal:
    try:
        value = Decimal(text.strip().replace(",", "."))
    except InvalidOperation:
        raise ValueError(f"ty_le_cat_tren không phải số: {text!r}") from None
    if not value.is_finite() or not 0 <= value < 1:
        raise ValueError(f"ty_le_cat_tren phải trong [0, 1): {text!r}")
    return value


def load_videos_csv(path: Path) -> dict[str, VideoEntry]:
    path = Path(path)
    base = path.resolve().parent
    entries: dict[str, VideoEntry] = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        columns = set(reader.fieldnames or [])
        missing = {"video_id", "tap"} - columns
        if missing:
            raise ValueError(f"videos.csv thiếu cột bắt buộc: {', '.join(sorted(missing))}")
        for line, row in enumerate(reader, start=2):
            row = {key: (value or "").strip() for key, value in row.items() if key}
            video_id = row.get("video_id", "")
            if not video_id:
                continue
            where = f"videos.csv dòng {line} ({video_id})"
            if not VIDEO_ID_RE.fullmatch(video_id):
                raise ValueError(f"{where}: video_id chỉ được chứa chữ, số, gạch dưới.")
            if video_id in entries:
                raise ValueError(f"{where}: video_id bị lặp.")
            tap = row.get("tap", "").lower()
            if tap not in TAPS:
                raise ValueError(f"{where}: tap phải là train / val / test.")
            px = ratio = None
            if row.get("cat_tren_px"):
                if not re.fullmatch(r"\d+", row["cat_tren_px"]):
                    raise ValueError(f"{where}: cat_tren_px phải là số nguyên không âm.")
                px = int(row["cat_tren_px"])
            if row.get("ty_le_cat_tren"):
                try:
                    ratio = parse_ratio(row["ty_le_cat_tren"])
                except ValueError as exc:
                    raise ValueError(f"{where}: {exc}") from None
            if px is None and ratio is None:
                raise ValueError(f"{where}: cần cat_tren_px hoặc ty_le_cat_tren.")
            xoay = row.get("xoay") or "0"
            if xoay not in {"0", "90", "180", "270"}:
                raise ValueError(f"{where}: xoay chỉ nhận 0, 90, 180, 270.")

            def resolve(value):
                return (
                    (Path(value) if Path(value).is_absolute() else base / value) if value else None
                )

            entries[video_id] = VideoEntry(
                video_id,
                tap,
                resolve(row.get("file_goc", "")),
                px,
                ratio,
                resolve(row.get("file_gps", "")),
                int(xoay),
            )
    return entries


def crop_rows(entry: VideoEntry, height: int) -> int:
    """Rows removed at the top of the upright frame (R1). Integer px wins over the ratio."""
    from_ratio = (
        math.floor(Decimal(height) * entry.ty_le_cat_tren)
        if entry.ty_le_cat_tren is not None
        else None
    )
    if entry.cat_tren_px is not None and from_ratio is not None and from_ratio != entry.cat_tren_px:
        raise ValueError(
            f"{entry.video_id}: cat_tren_px={entry.cat_tren_px} không khớp "
            f"floor({height} × {entry.ty_le_cat_tren}) = {from_ratio}. Sửa videos.csv cho thống nhất."
        )
    rows = entry.cat_tren_px if entry.cat_tren_px is not None else from_ratio
    if not 0 <= rows < height:
        raise ValueError(f"{entry.video_id}: cần 0 ≤ cat_tren_px < chiều cao ({height}).")
    return rows


def parse_fps(text: str) -> Fraction:
    try:
        fps = Fraction(text.strip().replace(",", "."))
    except (ValueError, ZeroDivisionError):
        raise ValueError("--fps phải là số dương, ví dụ 2") from None
    if not 0 < fps <= MAX_FPS:
        raise ValueError(f"--fps phải trong (0, {MAX_FPS}]")
    return fps


def seconds_decimals(fps: Fraction) -> int:
    """%07.1f when the 1/fps grid fits one decimal (fps 1, 2, 5, 10), otherwise %08.2f."""
    return 1 if (Fraction(10) / fps).denominator == 1 else 2


def format_seconds(seconds: Fraction, decimals: int) -> str:
    scale = 10**decimals
    scaled = math.floor(seconds * scale + Fraction(1, 2))
    whole, fraction = divmod(scaled, scale)
    if whole >= 100_000:
        raise ValueError("Thời điểm vượt 99999 giây, không đặt tên theo mẫu 5 chữ số được.")
    return f"{whole:05d}.{fraction:0{decimals}d}"


def frame_name(video_id: str, k: int, fps: Fraction) -> str:
    return f"{video_id}_{format_seconds(Fraction(k) / fps, seconds_decimals(fps))}.png"


def target_range(start_ms: int, end_ms: int, fps: Fraction) -> range:
    """Grid indices k with start ≤ k/fps < end, on the original video's timeline."""
    first = math.ceil(Fraction(start_ms, 1000) * fps)
    stop = math.ceil(Fraction(end_ms, 1000) * fps)
    return range(first, max(first, stop))


def merge_ranges(ranges, gap_ms: int = 0) -> list[tuple[int, int]]:
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1] + gap_ms:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def pick_nearest(times: list[float], wanted: list[tuple[object, float]], tolerance: float):
    """Pick the frame nearest each wanted time. One frame serves at most one target.

    Returns (picks [(key, frame_time)], missing [key]) with picks in ascending frame time.
    """
    chosen: dict[float, tuple[object, float]] = {}
    missing = []
    for key, want in wanted:
        index = bisect.bisect_left(times, want)
        near = [times[i] for i in (index - 1, index) if 0 <= i < len(times)]
        if not near:
            missing.append(key)
            continue
        best = min(near, key=lambda t: (abs(t - want), t))
        distance = abs(best - want)
        if distance > tolerance:
            missing.append(key)
            continue
        previous = chosen.get(best)
        if previous is None or distance < previous[1]:
            if previous is not None:
                missing.append(previous[0])
            chosen[best] = (key, distance)
        else:
            missing.append(key)
    picks = sorted(((key, time) for time, (key, _) in chosen.items()), key=lambda p: p[1])
    return picks, missing


def motion_score(current: bytes, reference: bytes) -> float:
    """Mean absolute difference on the 0–255 grey scale."""
    if len(current) != len(reference) or not current:
        raise ValueError("Vùng đo chuyển động khác kích thước.")
    return sum(abs(a - b) for a, b in zip(current, reference)) / len(current)


def load_gps(path: Path) -> list[tuple[float, float]]:
    """CSV with columns giay (seconds from the start of the original) and toc_do (km/h)."""
    samples = []
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        for line, row in enumerate(csv.DictReader(stream), start=2):
            try:
                samples.append((float(row["giay"]), float(row["toc_do"])))
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"{path}: dòng {line} cần cột giay, toc_do (km/h).") from None
    return sorted(samples)


def still_intervals(samples, speed_limit=2.0, min_duration=3.0) -> list[tuple[float, float]]:
    """Intervals where speed stays below the limit for longer than min_duration seconds."""
    intervals, start, last = [], None, None
    for second, speed in samples:
        if speed < speed_limit:
            start = second if start is None else start
            last = second
        else:
            if start is not None and last - start > min_duration:
                intervals.append((start, last))
            start = None
    if start is not None and last - start > min_duration:
        intervals.append((start, last))
    return intervals
