"""Shop DXF fixture dimensions, view conventions and profile topology (PL7)."""

import json
from pathlib import Path
import subprocess
import sys

import pytest


DXF = Path(__file__).parent / "fixtures" / "dxf" / "FAUCETS.dxf"
TOILET_DXF = DXF.with_name("TOILET.dxf")
OPTIONS = ["KITCHEN=Kitchen faucet:deck", "BATH=Bath faucet:deck",
           "BATH WALL=Wall-mount bath faucet:wall", "TOILET=Toilet:floor"]


def _command(options, paths=(DXF,)):
    return subprocess.run(
        [sys.executable, "-m", "src", "fixture_shapes", *map(str, paths),
         *[arg for option in options for arg in ("--fixture", option)]],
        capture_output=True, text=True, check=False,
        cwd=Path(__file__).resolve().parents[1],
    )


@pytest.fixture(scope="module")
def converted():
    result = _command(OPTIONS, (DXF, TOILET_DXF))
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("name,views,box,ranges", [
    ("Kitchen faucet", {"front", "back", "side", "left", "plan"},
     (-5.25, -9.65, 0, 10.5, 10.9, 16.632),
     [("side", 0, (-9.649, 1.25)), ("left", 0, (-9.649, 1.25)),
      ("back", 0, (-5.25, 5.25)), ("plan", 1, (-9.65, 1.25))]),
    ("Bath faucet", {"front", "side", "left", "plan"},
     (-7.375, -5.5, 0, 14.75, 6.5, 3.535), [("plan", 1, (-5.5, 1.0))]),
    ("Wall-mount bath faucet", {"front", "side", "left", "plan"},
     (-7.375, -6.5, -1, 14.75, 6.5, 2),
     [("side", 0, (-6.5, 0)), ("left", 0, (-6.5, 0)), ("plan", 1, (-6.5, 0))]),
    ("Toilet", {"front", "side", "left", "plan"},
     (-9.5, -29.5, 0, 19, 29.5, 31),
     [("side", 0, (-29.5, 0)), ("left", 0, (-29.5, 0)), ("plan", 1, (-29.5, 0))]),
], ids=["kitchen", "bath", "wall-mount bath", "toilet"])
def test_shop_fixture_dimensions_and_valid_view_loops_pl7(converted, name, views, box, ranges):
    assert converted["warnings"] == []
    fixture = next(f for f in converted["fixtures"] if f["name"] == name)
    assert set(fixture["views"]) == views
    assert [fixture["box"][key] for key in ("x", "y", "z", "w", "d", "h")] == pytest.approx(box, abs=0.01)
    for view, axis, expected in ranges:
        values = [p[axis] for p in fixture["views"][view]["points"].values()]
        assert (min(values), max(values)) == pytest.approx(expected, abs=0.01)
    for geometry in fixture["views"].values():
        assert geometry["units"] == "in"
        assert len(geometry["points"]) >= 2
        assert geometry["loops"]
        for loop in geometry["loops"]:
            segs = loop["segs"]
            assert segs
            for segment in segs:
                assert segment["type"] in ("line", "arc")
                assert segment["from"] != segment["to"]
                assert segment["from"] in geometry["points"]
                assert segment["to"] in geometry["points"]
            assert all(a["to"] == b["from"] for a, b in zip(segs, segs[1:]))
            start = geometry["points"][segs[0]["from"]]
            end = geometry["points"][segs[-1]["to"]]
            assert loop["closed"] == (segs[0]["from"] == segs[-1]["to"])
            assert loop["closed"] == (start == end)
            if loop["closed"]:
                assert len(segs) >= (2 if any(s["type"] == "arc" for s in segs) else 3)


def test_missing_fixture_option_names_the_unmapped_label_pl7():
    result = _command([OPTIONS[0], OPTIONS[2]])
    assert result.returncode != 0
    assert not result.stdout
    error = json.loads(result.stderr)["error"]
    assert "Missing --fixture for BATH;" in error
    assert "labels found: KITCHEN, BATH, BATH WALL" in error
