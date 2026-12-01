import struct
import subprocess

import pytest

from video_dataset_tool.cli import main
from video_dataset_tool.core.paths import find_binary

FFMPEG = find_binary("ffmpeg")
pytestmark = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")


def png_size(path):
    data = path.read_bytes()[:24]
    return struct.unpack(">II", data[16:24])


@pytest.fixture
def video_folder(tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    # 3 s moving pattern + 3 s static frame, container start offset 0.4 s.
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=3",
         "-f", "lavfi", "-i", "color=gray:size=320x240:rate=30:duration=3",
         "-filter_complex", "[0][1]concat=n=2:v=1[v]", "-map", "[v]",
         "-pix_fmt", "yuv420p", "-output_ts_offset", "0.4", str(folder / "my clip.mp4")],
        check=True,
    )
    (folder / "notes.txt").write_text("not a video")
    return folder


def test_extract_names_count_and_odd_crop(video_folder, tmp_path):
    out = tmp_path / "out"
    assert main(["extract", "--input", str(video_folder), "--output", str(out),
                 "--crop-top", "25"]) == 0
    frames = sorted((out / "my clip").iterdir())
    assert [p.name for p in frames][:3] == [
        "my clip_00000.0.png", "my clip_00000.5.png", "my clip_00001.0.png",
    ]
    assert len(frames) == 12
    assert png_size(frames[0]) == (320, 215)
    assert not [p for p in out.iterdir() if p.name.startswith(".tmp_")]


def test_skip_still_keeps_real_timestamps(video_folder, tmp_path):
    out = tmp_path / "out"
    assert main(["extract", "--input", str(video_folder), "--output", str(out),
                 "--skip-still"]) == 0
    names = sorted(p.name for p in (out / "my clip").iterdir())
    assert names[-1] == "my clip_00003.0.png"
    assert len(names) < 12


def test_existing_output_is_skipped_unless_overwrite(video_folder, tmp_path):
    out = tmp_path / "out"
    args = ["extract", "--input", str(video_folder), "--output", str(out)]
    assert main(args) == 0
    marker = out / "my clip" / "my clip_00000.0.png"
    before = marker.stat().st_mtime_ns
    assert main(args) == 0
    assert marker.stat().st_mtime_ns == before
    assert main([*args, "--overwrite", "--crop-top", "40"]) == 0
    assert png_size(marker) == (320, 200)


def test_empty_folder_is_an_error(tmp_path):
    (tmp_path / "in").mkdir()
    assert main(["extract", "--input", str(tmp_path / "in"), "--output", str(tmp_path / "o")]) == 1
