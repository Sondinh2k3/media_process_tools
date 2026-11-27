"""Frame extraction: spec Dac_ta_tool_cat_frame_video.md, tests T2–T11 on generated videos."""

import csv
import hashlib
import subprocess
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest
from PySide6.QtGui import QImage

from video_dataset_tool.core.frames import (
    VideoEntry,
    crop_rows,
    frame_name,
    merge_ranges,
    parse_clip_name,
    pick_nearest,
    still_intervals,
    target_range,
)
from video_dataset_tool.core.paths import find_binary, subprocess_options
from video_dataset_tool.services.frame_extractor import FrameExtractor, FrameOptions

CLIP_UUID = "344c3721-c38b-409e-8f16-59a58424aae6"


# ----------------------------------------------------------------------------- pure rules


def test_names_follow_spec():
    assert frame_name("VID_005", 251, Fraction(2)) == "VID_005_00125.5.png"
    assert frame_name("VID_005", 0, Fraction(2)) == "VID_005_00000.0.png"
    assert frame_name("VID_005", 7199, Fraction(2)) == "VID_005_03599.5.png"
    assert frame_name("V", 1, Fraction(3)) == "V_00000.33.png"
    assert frame_name("V", 2, Fraction(3)) == "V_00000.67.png"
    assert frame_name("V", 1, Fraction(4)) == "V_00000.25.png"
    # vnroad_build.py splits at the last underscore.
    assert "VID_005_00125.5".rsplit("_", 1) == ["VID_005", "00125.5"]


def test_target_grid_is_on_original_timeline():
    assert list(target_range(10250, 12000, Fraction(2))) == [21, 22, 23]  # 10.5, 11.0, 11.5
    assert list(target_range(0, 1000, Fraction(2))) == [0, 1]
    assert merge_ranges([(10000, 25000), (20000, 30000), (40000, 50000)], 500) == [
        (10000, 30000),
        (40000, 50000),
    ]


def test_crop_rows_exact_and_conflict():
    entry = VideoEntry("V", "train", None, None, Decimal("0.30"))
    assert crop_rows(entry, 1080) == 324  # floor(1080 × 0.30) with exact decimal arithmetic
    assert crop_rows(VideoEntry("V", "train", None, 325, None), 1080) == 325
    with pytest.raises(ValueError, match="không khớp"):
        crop_rows(VideoEntry("V", "train", None, 325, Decimal("0.30")), 1080)
    with pytest.raises(ValueError):
        crop_rows(VideoEntry("V", "train", None, 1080, None), 1080)


def test_clip_name_parsing():
    clip = parse_clip_name(Path(f"VID2_0611__00-01-55.000_00-02-05.000__{CLIP_UUID}.mp4"))
    assert (clip.video_id, clip.start_ms, clip.end_ms, clip.mode) == (
        "VID2_0611",
        115000,
        125000,
        "precise",
    )
    assert parse_clip_name(Path(f"A__B__00-00-01.000_00-00-02.000__{CLIP_UUID}.mkv")).mode == "fast"
    assert parse_clip_name(Path("VID2_0611.mp4")) is None


def test_pick_nearest_is_one_to_one():
    times = [0.0, 0.04, 0.08, 1.0]
    picks, missing = pick_nearest(times, [("a", 0.0), ("b", 0.5), ("c", 1.01)], 0.25)
    assert picks == [("a", 0.0), ("c", 1.0)]
    assert missing == ["b"]
    picks, missing = pick_nearest([0.0], [("a", 0.0), ("b", 0.01)], 0.25)
    assert picks == [("a", 0.0)] and missing == ["b"]


def test_still_intervals():
    samples = [(t / 2, 0.5 if 2 <= t / 2 <= 8 else 30) for t in range(0, 24)]
    assert still_intervals(samples) == [(2.0, 8.0)]


# ----------------------------------------------------------------------------- integration


@pytest.fixture(scope="module")
def ffmpeg():
    binary = find_binary("ffmpeg")
    if not binary or not find_binary("ffprobe"):
        pytest.skip("Cần FFmpeg/FFprobe cho integration test")
    return binary


def make(ffmpeg, output: Path, *args):
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args, str(output)],
        check=True,
        capture_output=True,
        timeout=60,
        **subprocess_options(),
    )
    return output


def two_band_video(ffmpeg, path: Path, *extra):
    """320×480: rows < 325 white (sky), rows ≥ 325 black. Lossless luma so edges stay exact."""
    return make(
        ffmpeg,
        path,
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=320x480:r=25:d=3,geq=lum='if(lt(Y,325),235,16)':cb=128:cr=128",
        "-c:v",
        "libx264",
        "-qp",
        "0",
        "-pix_fmt",
        "yuv420p",
        *extra,
    )


def write_videos(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["video_id", "tap", "file_goc", "cat_tren_px", "ty_le_cat_tren"])
        writer.writerows(rows)
    return path


def run(tmp_path, rows, **kwargs):
    options = FrameOptions(
        videos_csv=write_videos(tmp_path / "videos.csv", rows), out=tmp_path / "out", **kwargs
    )
    results = FrameExtractor(options, report=lambda message: None).run()
    frames = list(csv.DictReader((tmp_path / "out" / "frames.csv").open(encoding="utf-8-sig")))
    return results, frames


def pixel(path: Path, x: int, y: int) -> int:
    image = QImage(str(path))
    assert not image.isNull()
    return image.pixelColor(x, y).red()


def mean_difference(a: Path, b: Path) -> float:
    first, second = QImage(str(a)), QImage(str(b))
    assert first.size() == second.size()
    total = count = 0
    for y in range(0, first.height(), 8):
        for x in range(0, first.width(), 8):
            total += abs(first.pixelColor(x, y).red() - second.pixelColor(x, y).red())
            count += 1
    return total / count


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_odd_crop_exact_size_count_and_source_untouched(tmp_path, ffmpeg):
    source = two_band_video(ffmpeg, tmp_path / "src" / "VID_A.mp4")
    before = sha(source)
    results, frames = run(tmp_path, [["VID_A", "train", str(source), "325", ""]], still_mode="off")
    assert results[0].status == "ok"
    names = [row["ten_anh"] for row in frames]
    assert names == [f"VID_A_0000{s}.png" for s in ("0.0", "0.5", "1.0", "1.5", "2.0", "2.5")]  # T3
    first = tmp_path / "out" / "VID_A" / names[0]
    image = QImage(str(first))
    assert (image.width(), image.height()) == (320, 480 - 325)  # T2
    assert image.format() in (QImage.Format.Format_RGB32, QImage.Format.Format_RGB888)
    assert pixel(first, 160, 0) < 40  # T8: row 325 is the first kept row, not 324 (white)
    assert {row["cat_tren_px"] for row in frames} == {"325"}
    assert sha(source) == before  # T11

    # T10: running again neither rewrites nor duplicates rows.
    results, again = run(tmp_path, [["VID_A", "train", str(source), "325", ""]], still_mode="off")
    assert results[0].already == 6 and results[0].extracted == 0
    assert [row["ten_anh"] for row in again] == names


def test_rotation_metadata_is_applied_before_crop(tmp_path, ffmpeg):  # T7
    plain = two_band_video(ffmpeg, tmp_path / "plain.mp4")
    rotated = make(
        ffmpeg,
        tmp_path / "src" / "VID_R.mp4",
        "-display_rotation",
        "180",
        "-i",
        str(plain),
        "-c",
        "copy",
    )
    _, frames = run(tmp_path, [["VID_R", "train", str(rotated), "325", ""]], still_mode="off")
    image = tmp_path / "out" / "VID_R" / frames[0]["ten_anh"]
    # Upright, the white band is at the bottom (rows 155..479), so all 155 kept rows are white.
    assert QImage(str(image)).height() == 155
    assert pixel(image, 160, 0) > 200 and pixel(image, 160, 154) > 200


def test_start_time_offset_and_vfr(tmp_path, ffmpeg):  # T5, T6
    source = make(
        ffmpeg,
        tmp_path / "src" / "VID_V.ts",  # MPEG-TS starts at ~1.4 s
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=320x240:r=25:d=4,select='not(eq(mod(n\\,3)\\,0))'",
        "-fps_mode",
        "vfr",
        "-c:v",
        "libx264",
    )
    _, frames = run(tmp_path, [["VID_V", "val", str(source), "0", ""]], still_mode="off")
    assert frames[0]["ten_anh"] == "VID_V_00000.0.png"
    assert len(frames) == 8  # 4 s × 2 fps
    for row in frames:
        assert abs(float(row["giay_thuc"]) - float(row["giay"])) <= 0.05


def test_still_segment_keeps_one_frame(tmp_path, ffmpeg):  # T9
    source = make(
        ffmpeg,
        tmp_path / "src" / "VID_S.mp4",
        "-filter_complex",
        "color=c=gray:s=320x240:r=25:d=3[a];testsrc2=s=320x240:r=25:d=3[b];[a][b]concat=n=2:v=1",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
    )
    _, frames = run(tmp_path, [["VID_S", "train", str(source), "0", ""]])
    still = [row for row in frames if float(row["giay"]) < 3]
    moving = [row for row in frames if float(row["giay"]) >= 3]
    assert [row["giu"] for row in still] == ["1", "0", "0", "0", "0", "0"]
    assert {row["ly_do_loai"] for row in still[1:]} == {"dung_yen"}
    assert sum(row["giu"] == "1" for row in moving) >= 4
    kept = {p.name for p in (tmp_path / "out" / "VID_S").glob("*.png")}
    assert kept == {row["ten_anh"] for row in frames if row["giu"] == "1"}


def test_clip_source_maps_to_original_seconds(tmp_path, ffmpeg):
    original = make(
        ffmpeg,
        tmp_path / "src" / "VID_C.mp4",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=320x240:r=25:d=8",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
    )
    clip_dir = tmp_path / "clips"
    make(
        ffmpeg,
        clip_dir / f"VID_C__00-00-02.200_00-00-04.000__{CLIP_UUID}.mp4",
        "-ss",
        "2.2",
        "-i",
        str(original),
        "-t",
        "1.8",
        "-c:v",
        "libx264",
        "-crf",
        "12",
    )
    before = sha(original)
    common = dict(clips=(clip_dir,), still_mode="off")
    _, from_clip = run(tmp_path / "a", [["VID_C", "train", "", "0", ""]], **common)
    _, from_original = run(tmp_path / "b", [["VID_C", "train", str(original), "0", ""]], **common)
    expected = ["VID_C_00002.5.png", "VID_C_00003.0.png", "VID_C_00003.5.png"]
    assert [row["ten_anh"] for row in from_clip] == expected
    assert [row["ten_anh"] for row in from_original] == expected
    assert {row["nguon_trich"] for row in from_clip} == {"clip"}
    assert {row["nguon_trich"] for row in from_original} == {"goc"}
    for name in expected:  # T4: same scene at the same second whichever source was used
        a = tmp_path / "a" / "out" / "VID_C" / name
        b = tmp_path / "b" / "out" / "VID_C" / name
        assert mean_difference(a, b) < 6
    other = tmp_path / "b" / "out" / "VID_C" / expected[1]
    assert mean_difference(tmp_path / "a" / "out" / "VID_C" / expected[0], other) > 6
    assert sha(original) == before


def test_test_split_is_skipped_and_unknown_ids_rejected(tmp_path, ffmpeg):
    source = two_band_video(ffmpeg, tmp_path / "src" / "VID_T.mp4")
    options = FrameOptions(
        write_videos(tmp_path / "videos.csv", [["VID_T", "test", str(source), "10", ""]]),
        tmp_path / "out",
    )
    results = FrameExtractor(options, report=lambda message: None).run()
    assert results[0].status == "skipped"
    assert not list((tmp_path / "out").glob("VID_T/*.png"))
    clip_dir = tmp_path / "clips"
    clip_dir.mkdir()
    (clip_dir / f"VID_X__00-00-00.000_00-00-01.000__{CLIP_UUID}.mp4").write_bytes(b"x")
    with pytest.raises(ValueError, match="VID_X"):
        FrameExtractor(
            FrameOptions(options.videos_csv, tmp_path / "out", clips=(clip_dir,)), print
        ).run()


def test_cli_frames_dry_run_and_init(tmp_path, ffmpeg):
    clip_dir = tmp_path / "clips"
    two_band_video(ffmpeg, clip_dir / f"VID_K__00-00-00.000_00-00-02.000__{CLIP_UUID}.mp4")
    videos = tmp_path / "videos.csv"

    def cli(*args):
        return subprocess.run(
            [sys.executable, "-m", "video_dataset_tool", "frames", *map(str, args)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )

    created = cli("--videos", videos, "--clips", clip_dir, "--init-videos")
    assert created.returncode == 0, created.stderr
    assert "VID_K,train" in videos.read_text(encoding="utf-8-sig")
    missing_crop = cli("--videos", videos, "--clips", clip_dir, "--out", tmp_path / "out")
    assert missing_crop.returncode == 1 and "cat_tren_px" in missing_crop.stderr
    videos.write_text("video_id,tap,cat_tren_px\nVID_K,train,325\n", encoding="utf-8")
    dry = cli("--videos", videos, "--clips", clip_dir, "--out", tmp_path / "out", "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert "320x480 → cắt 325 hàng → 320x155" in dry.stderr
    assert not (tmp_path / "out").exists()
    real = cli("--videos", videos, "--clips", clip_dir, "--out", tmp_path / "out")
    assert real.returncode == 0, real.stderr
    assert len(list((tmp_path / "out" / "VID_K").glob("VID_K_0000?.?.png"))) >= 1
