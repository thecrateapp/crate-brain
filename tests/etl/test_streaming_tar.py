"""Reading one member of a tar.zst archive, by the end of its name."""
from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest
import zstandard

from src.etl.streaming_tar import iter_jsonl_member_zstd

ROOT = "listenbrainz-statistics-dump-20261115-000003/lbdump/statistics"


def make_tar_zst(path: Path, members: dict[str, list[dict | str]], frames: int = 1) -> Path:
    """A tar.zst of ``members`` (name -> JSONL lines), compressed in ``frames`` frames."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, lines in members.items():
            payload = "".join((line if isinstance(line, str) else json.dumps(line)) + "\n"
                              for line in lines).encode()
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    data = buffer.getvalue()
    step = -(-len(data) // frames)
    compressor = zstandard.ZstdCompressor()
    path.write_bytes(b"".join(compressor.compress(data[start:start + step])
                              for start in range(0, len(data), step)))
    return path


def test_zstd_member_is_read_by_suffix_and_resumes(tmp_path):
    dump = make_tar_zst(tmp_path / "stats.tar.zst", {
        f"{ROOT}/artists_all_time.jsonl": [{"user_id": 1}, {"user_id": 2}, {"user_id": 3}],
        f"{ROOT}/recordings_all_time.jsonl": [{"user_id": 9}]})
    everything = list(iter_jsonl_member_zstd(dump, "statistics/artists_all_time.jsonl"))
    assert [(n, row["user_id"]) for n, row in everything] == [(1, 1), (2, 2), (3, 3)]
    resumed = iter_jsonl_member_zstd(dump, "statistics/artists_all_time.jsonl", start_after=2)
    assert [(n, row["user_id"]) for n, row in resumed] == [(3, 3)]
    other = iter_jsonl_member_zstd(dump, "statistics/recordings_all_time.jsonl")
    assert [row["user_id"] for _, row in other] == [9]


def test_a_suffix_does_not_match_the_middle_of_a_name(tmp_path):
    dump = make_tar_zst(tmp_path / "stats.tar.zst", {f"{ROOT}/artists_all_time.jsonl": [{}]})
    with pytest.raises(FileNotFoundError):
        list(iter_jsonl_member_zstd(dump, "artists_all_time"))


def test_an_archive_without_the_member_raises(tmp_path):
    dump = make_tar_zst(tmp_path / "stats.tar.zst", {f"{ROOT}/other.jsonl": [{}]})
    with pytest.raises(FileNotFoundError):
        list(iter_jsonl_member_zstd(dump, "statistics/artists_all_time.jsonl"))


def test_several_zstd_frames_read_as_one_stream(tmp_path):
    lines = [{"user_id": number} for number in range(50)]
    dump = make_tar_zst(tmp_path / "stats.tar.zst", {f"{ROOT}/artists_all_time.jsonl": lines},
                        frames=7)
    rows = list(iter_jsonl_member_zstd(dump, "statistics/artists_all_time.jsonl"))
    assert [row["user_id"] for _, row in rows] == list(range(50))


def test_bad_lines_are_reported_and_skipped(tmp_path):
    dump = make_tar_zst(tmp_path / "stats.tar.zst", {
        f"{ROOT}/artists_all_time.jsonl": [{"user_id": 1}, "{not json", {"user_id": 3}]})
    bad: list[int] = []
    rows = iter_jsonl_member_zstd(dump, "statistics/artists_all_time.jsonl", on_error=bad.append)
    assert [row["user_id"] for _, row in rows] == [1, 3] and bad == [2]
