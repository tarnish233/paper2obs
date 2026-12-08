from pathlib import Path
import runpy

import pytest

BUILD = runpy.run_path(str(Path(__file__).resolve().parents[1] / "packaging/macos/build.py"))


@pytest.mark.parametrize("tag", ["v0.1.1", "v0.1.0-rc1", "0.1.0"])
def test_mismatched_tag_is_rejected_before_building(tmp_path, monkeypatch, tag):
    build = BUILD["build"]
    monkeypatch.setitem(build.__globals__, "version", lambda _: "0.1.0")
    out = tmp_path / "dist"
    with pytest.raises(SystemExit, match="标签.*版本.*不一致"):
        build(out, tag=tag)
    assert not out.exists()


def test_matching_tag_has_a_matching_archive_name():
    assert BUILD["release_name"]("0.1.0", "v0.1.0") == "paper2obs-0.1.0-macos-arm64"
