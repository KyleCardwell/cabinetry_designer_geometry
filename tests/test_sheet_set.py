"""Ordered room packing and phase sheet-set bundles (SL5)."""

import base64
import io
import json
from zipfile import ZipFile

import ezdxf
import pytest
from pydantic import ValidationError
from pypdf import PdfReader

from src.drawing.bundle import draw_sheets, sheet_file_stem
from src.drawing.models import SheetSetPayload
from src.drawing.sheet import block_dividers, pack_blocks
from tests.test_sheet import PAYLOAD, SHEET


@pytest.mark.parametrize("sizes, expected, flags, dividers", [
    (
        [(20, 10), (12, 8), (15, 9), (30, 12)],
        [(1, -17.5, 11.5), (1, 3.5, 11.5), (1, -17.5, .5), (2, -17.5, 11.5)],
        [],
        {1: [((3, 11.5), (3, 1.5)), ((-17.5, 1), (15.5625, 1))], 2: []},
    ),
    (
        [(10, 5), (40, 10), (10, 5)],
        [(1, -17.5, 11.5), (2, -17.5, 11.5), (3, -17.5, 11.5)],
        [(1, 2, "tooBig")],
        {1: [], 2: [], 3: []},
    ),
    (
        [(20, 24), (5, 5)],
        [(1, -17.5, 11.5), (2, -17.5, 11.5)],
        [(0, 1, "tooBig")],
        {1: [], 2: []},
    ),
])
def test_packs_shelves_and_isolates_oversized_blocks_with_dividers_sl5(sizes, expected, flags, dividers):
    """Pack hand-checked room sizes and divide only neighbouring blocks (SL5)."""
    placements, actual_flags = pack_blocks(sizes)
    assert placements == expected
    assert actual_flags == flags
    assert block_dividers(sizes, placements) == dividers


def test_names_pages_with_sanitized_job_and_ordered_full_room_names_sl5():
    """Use hand-checked filenames and fallbacks for blank names (SL5)."""
    for job, page, rooms, expected in [
        ("Tingey", 2, ["Pantry", "Laundry"], "Tingey_2_Pantry-Laundry"),
        ("  ", 1, ["Bath #2 / Main"], "Sheets_1_Bath #2 Main"),
        ("Tingey", 1, [""], "Tingey_1_Room"),
    ]:
        assert sheet_file_stem(job, page, rooms) == expected


def test_bundles_ordered_rooms_on_numbered_pages_and_validates_payload_shape_sl5():
    """Bundle full-size room views, page metadata and strict sheet inputs (SL5)."""
    rooms = [
        {
            "room": {"id": name.lower(), "name": name, "revision": "IGNORED ROOM REVISION"},
            "plan": PAYLOAD["plan"], "elevations": PAYLOAD["elevations"], "spec": None,
        }
        for name in ("Pantry", "Laundry")
    ]
    title = {key: value for key, value in SHEET.items() if key != "page"}
    payload = {"payloadVersion": 1, "units": "in", "sheet": {**title, "jobName": "Tingey"}, "rooms": rooms}
    result = draw_sheets(payload)
    stem = "Tingey_1_Pantry-Laundry"
    assert result["payloadVersion"] == 1
    assert result["files"] == [f"{stem}.dxf", f"{stem}.pdf", "sheets.json"]
    assert result["pages"] == [{"page": 1, "roomIds": ["pantry", "laundry"], "file": stem}]
    assert result["flags"] == []
    with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
        assert archive.namelist() == ["payload.json", *result["files"]]
        assert json.loads(archive.read("payload.json"))["rooms"] == [
            {key: value for key, value in room.items() if key != "spec"} for room in rooms
        ]
        assert archive.read("sheets.json").decode() == json.dumps(
            {"pages": result["pages"], "flags": result["flags"]}, indent=2,
        )
        doc = ezdxf.read(io.StringIO(archive.read(f"{stem}.dxf").decode("utf-8")))
        pdf = PdfReader(io.BytesIO(archive.read(f"{stem}.pdf")))
    assert len(pdf.pages) == 1
    assert (pdf.pages[0].mediabox.width, pdf.pages[0].mediabox.height) == (2592, 1728)
    assert "IGNORED ROOM REVISION" not in pdf.pages[0].extract_text()
    assert [insert.dxf.name for insert in doc.modelspace().query("INSERT")] == [
        "R1_VIEW_PLAN", "R1_VIEW_A", "R2_VIEW_PLAN", "R2_VIEW_A",
    ]
    for name in ("R1_VIEW_PLAN", "R1_VIEW_A", "R2_VIEW_PLAN", "R2_VIEW_A"):
        assert len(doc.blocks[name]) > 0
    assert len(doc.modelspace().query('LINE[layer=="DIVIDER"]')) == 1
    layer = doc.layers.get("DIVIDER")
    assert (layer.dxf.color, layer.dxf.linetype, layer.dxf.lineweight) == (7, "CONTINUOUS", 25)
    assert "1" in [text.dxf.text for text in doc.modelspace().query('TEXT[layer=="TITLE"]')]
    for invalid in [
        {**payload, "rooms": []},
        {**payload, "unknown": True},
        {**payload, "sheet": {**payload["sheet"], "page": "1"}},
        {**payload, "rooms": [{**rooms[0], "unknown": True}]},
    ]:
        with pytest.raises(ValidationError):
            SheetSetPayload.model_validate(invalid)
