from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.dataset.schema import ArtistProfile
from src.etl.streaming_tar import iter_jsonl_member


def test_tar_stream_resumes_after_line(tmp_path, make_tar_xz):
    dump = make_tar_xz(tmp_path / "a.tar.xz", "mbdump/artist", [{"id": "a"}, {"id": "b"}])
    rows = iter_jsonl_member(dump, "mbdump/artist", start_after=1)
    assert [(n, r["id"]) for n, r in rows] == [(2, "b")]


def test_profile_rejects_unknown_field(empty_profile):
    with pytest.raises(ValidationError):
        ArtistProfile.model_validate({**empty_profile, "extra": 1})
