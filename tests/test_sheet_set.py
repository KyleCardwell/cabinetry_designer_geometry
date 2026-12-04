"""Ordered room packing and phase sheet-set bundles (SL5)."""

import base64
import io
import json
from zipfile import ZipFile

import ezdxf
import pytest
from pydantic import ValidationError
from pypdf import PdfReader

from src.drawing.bundle import draw_sheets, room_sheet_views, sheet_file_stem
from src.drawing.models import DrawingPayload, SheetSetPayload
from src.drawing.sheet import (
    Arrangement, BlockItem, block_dividers, keep_pages, pack_blocks, pack_pages, room_block_options,
    spread_page,
)
from src.drawing.sheet_templates import SHEET_TEMPLATES
from tests.test_sheet import PAYLOAD, SHEET


@pytest.mark.parametrize("cases", [[
    ({"left": [-4, 2], "right": [140, 2]}, 1, -4),
    ({"left": [140, 2], "right": [-4, 2]}, 1, None),
    ({"left": [-4, 2], "right": [140, 3]}, 1, None),
    (None, 1, None),
    ({"left": [-4, 2], "right": [140, 2]}, 3, -4),
]])
def test_offers_projection_pairs_only_for_level_increasing_spans_in_small_rooms_sl5_7(cases):
    """Measure eligible faces and exclude rooms with three elevations (SL5.7)."""
    for span, count, expected in cases:
        elevations = [{**PAYLOAD["elevations"][0], "letter": chr(65 + index),
                       "title": f"Elevation {chr(65 + index)}", "planSpan": span}
                      for index in range(count)]
        model = DrawingPayload.model_validate({**PAYLOAD, "elevations": elevations})
        items = [item for item, _ in room_sheet_views(model.room, model.plan, model.elevations, 24)]
        assert [item.plan_x for item in items if item.kind == "elevation"] == [expected] * count
        options = room_block_options(items, 24)
        pairs = [option for option in options if option[0].pair is not None]
        if expected is not None and count <= 2:
            assert len(pairs) == 1
            assert options[:1] == pairs
            assert pairs[0][0] == Arrangement(pair=1)
        else:
            assert not pairs


def test_offers_ordered_room_row_breaks_and_sizes_sl5_2():
    """Measure the hand-checked layouts in paper inches (SL5.2)."""
    items = [
        BlockItem("Plan", "plan", "Plan", (0, 0), (8, 5)),
        BlockItem("A", "elevation", "A", (0, 0), (6, 7)),
        BlockItem("B", "elevation", "B", (0, 0), (10, 6)),
    ]
    assert room_block_options(items, 1, None) == [
        (Arrangement(((0, 1, 2),)), (25, 8.625)),
        (Arrangement(((0,), (1, 2))), (16.5, 14.375)),
        (Arrangement(((0, 1), (2,))), (14.5, 15.875)),
        (Arrangement(((0,), (1,), (2,))), (10, 21.625)),
    ]


@pytest.mark.parametrize("options, choices, placements, flags", [
    (
        [[(31.8, 11.8), (15.8, 20.6)], [(25.7, 11.3), (19.9, 15.2), (15.9, 18.4)]],
        [1, 2], [(1, -17.5, 11.5), (1, -0.7, 11.5)], [],
    ),
    (
        [[(20, 10), (12, 15)], [(12, 8), (8, 12)]],
        [0, 0], [(1, -17.5, 11.5), (1, 3.5, 11.5)], [],
    ),
    (
        [[(20, 12)], [(20, 12)]],
        [0, 0], [(1, -17.5, 11.5), (2, -17.5, 11.5)], [],
    ),
    (
        [[(40, 10)], [(10, 5)]],
        [0, 0], [(1, -17.5, 11.5), (2, -17.5, 11.5)], [(0, 1, "tooBig")],
    ),
])
def test_chooses_room_layouts_per_page_in_room_order_sl5_2(options, choices, placements, flags):
    """Choose and pack the hand-checked room options (SL5.2)."""
    actual_choices, actual_placements, actual_flags = pack_pages(options)
    assert actual_choices == choices
    for actual, expected in zip(actual_placements, placements, strict=True):
        assert actual == pytest.approx(expected)
    assert actual_flags == flags


@pytest.mark.parametrize("cases", [[
    (
        [(1, ["A"]), (2, ["B"])], [("A", "H", False), ("B", "S", False), ("N", "S", False)],
        [(1, ["A"]), (2, ["B", "N"])], [], {2},
        {"A": (0, 1, -17.5, 11.5), "B": (0, 2, -17.5, 11.5), "N": (0, 2, -1.5, 11.5)},
    ),
    (
        [(1, ["A"])], [("A", "H", False), ("N", "H", False)],
        [(1, ["A"]), (2, ["N"])], [], {2},
        {"A": (0, 1, -17.5, 11.5), "N": (0, 2, -17.5, 11.5)},
    ),
    (
        [(1, ["A", "B"]), (2, ["C"])], [("A", "H", True), ("B", "H", False), ("C", "S", False)],
        [(1, ["B"]), (2, ["C"]), (3, ["A"])],
        [{"kind": "moved", "roomId": "A", "page": 3, "from": 1}], {1, 3},
        {"A": (0, 3, -17.5, 11.5), "B": (0, 1, -17.5, 11.5), "C": (0, 2, -17.5, 11.5)},
    ),
    (
        [(1, ["A", "B"]), (2, ["C"])], [("A", "H", False), ("B", "H", False), ("C", "S", False)],
        [(1, ["A"]), (2, ["C"]), (3, ["B"])],
        [{"kind": "moved", "roomId": "B", "page": 3, "from": 1}], {1, 3},
        {"A": (0, 1, -17.5, 11.5), "B": (0, 3, -17.5, 11.5), "C": (0, 2, -17.5, 11.5)},
    ),
    (
        [(1, ["A"]), (2, [])], [("A", "S", False), ("N", "S", False)],
        [(1, ["A"]), (2, []), (3, ["N"])],
        [{"kind": "emptyPage", "roomId": None, "page": 2}], {3},
        {"A": (0, 1, -17.5, 11.5), "N": (0, 3, -17.5, 11.5)},
    ),
    (
        [(1, ["A", "B"])], [("A", "T", True), ("B", "S", False)],
        [(1, ["B"]), (2, ["A"])],
        [{"kind": "moved", "roomId": "A", "page": 2, "from": 1},
         {"kind": "tooBig", "roomId": "A", "page": 2}], {1, 2},
        {"A": (0, 2, -17.5, 11.5), "B": (0, 1, -17.5, 11.5)},
    ),
    (
        [(1, ["A"])], [("A", "T", False)], [(1, ["A"])],
        [{"kind": "tooBig", "roomId": "A", "page": 1}], set(),
        {"A": (0, 1, -17.5, 11.5)},
    ),
    (
        [(1, ["X"]), (2, ["B"])], [("B", "S", False), ("N", "S", False)],
        [(1, ["X"]), (2, ["B", "N"])], [], {2},
        {"B": (0, 2, -17.5, 11.5), "N": (0, 2, -1.5, 11.5)},
    ),
    (
        [(1, ["A", "M"])], [("A", "H", True), ("M", "H", False, True)],
        [(1, ["A"]), (2, ["M"])],
        [{"kind": "moved", "roomId": "M", "page": 2, "from": 1}], {1, 2},
        {"A": (0, 1, -17.5, 11.5), "M": (0, 2, -17.5, 11.5)},
    ),
    (
        [(1, ["A", "M"])], [("A", "S", True), ("M", "S", False, True)],
        [(1, ["A", "M"])], [], set(),
        {"A": (0, 1, -17.5, 11.5), "M": (0, 1, -1.5, 11.5)},
    ),
    (
        [(1, ["B", "A"])], [("A", "S", False), ("B", "S", False)],
        [(1, ["A", "B"])], [], set(),
        {"A": (0, 1, -17.5, 11.5), "B": (0, 1, -1.5, 11.5)},
    ),
    (
        [(1, ["B"])], [("N", "S", False), ("B", "S", False)],
        [(1, ["N", "B"])], [], {1},
        {"N": (0, 1, -17.5, 11.5), "B": (0, 1, -1.5, 11.5)},
    ),
]])
def test_keeps_saved_pages_and_moves_overflow_in_phase_order_sl6_5(cases):
    """Place hand-checked assignments and report page changes (SL6.2, SL6.2.1, SL6.5)."""
    sizes = {"S": (15, 10), "H": (30, 12), "T": (30, 24)}
    for saved, sent, pages, flags, changed_pages, placements in cases:
        assert keep_pages(saved, [
            (room_id, [sizes[size]], changed, moved_in)
            for room_id, size, changed, moved_in in (((*room, False))[:4] for room in sent)
        ]) == (
            pages, placements, flags, changed_pages,
        )


@pytest.mark.parametrize("sizes, expected, flags, dividers", [
    (
        [(20, 10), (12, 8), (15, 9), (30, 12)],
        [(1, -17.5, 11.5), (1, 3.5, 11.5), (1, -17.5, .5), (2, -17.5, 11.5)],
        [],
        {1: [((3, 11.25), (3, 1.5)), ((-17.25, 1), (15.3125, 1))], 2: []},
    ),
    (
        [(20, 10), (12, 8), (15, 9), (16, 9)],
        [(1, -17.5, 11.5), (1, 3.5, 11.5), (1, -17.5, .5), (1, -1.5, .5)],
        [],
        {1: [
            ((3, 11.25), (3, 1.5)), ((-17.25, 1), (15.3125, 1)),
            ((-2, .5), (-2, -11.25)),
        ]},
    ),
    (
        [(15.8, 20.6), (15.9, 18.4)],
        [(1, -17.5, 11.5), (1, -.7, 11.5)],
        [],
        {1: [((-1.2, 11.25), (-1.2, -11.25))]},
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
def test_packs_shelves_with_dividers_clear_of_borders_and_isolates_oversized_blocks_sl5_2_1(
    sizes, expected, flags, dividers,
):
    """Pack hand-checked sizes with dividers clear of borders and shelves (SL5.2.1)."""
    placements, actual_flags = pack_blocks(sizes)
    for actual, wanted in zip(placements, expected, strict=True):
        assert actual == pytest.approx(wanted)
    assert actual_flags == flags
    actual_dividers = block_dividers(sizes, placements)
    assert actual_dividers.keys() == dividers.keys()
    for page, expected_lines in dividers.items():
        for actual, wanted in zip(actual_dividers[page], expected_lines, strict=True):
            for point, expected_point in zip(actual, wanted, strict=True):
                assert point == pytest.approx(expected_point)


def test_names_pages_with_sanitized_job_and_ordered_full_room_names_sl5():
    """Use hand-checked filenames and fallbacks for blank names (SL5)."""
    for job, page, rooms, expected in [
        ("Tingey", 2, ["Pantry", "Laundry"], "Tingey_2_Pantry-Laundry"),
        ("  ", 1, ["Bath #2 / Main"], "Sheets_1_Bath #2 Main"),
        ("Tingey", 1, [""], "Tingey_1_Room"),
    ]:
        assert sheet_file_stem(job, page, rooms) == expected


@pytest.fixture
def sheet_set_payload():
    """The two small rooms used by the sheet bundle anchors."""
    rooms = [
        {
            "room": {"id": name.lower(), "name": name, "revision": "IGNORED ROOM REVISION"},
            "plan": PAYLOAD["plan"], "elevations": PAYLOAD["elevations"], "spec": None,
        }
        for name in ("Pantry", "Laundry")
    ]
    title = {key: value for key, value in SHEET.items() if key != "page"}
    return {"payloadVersion": 1, "units": "in", "sheet": {**title, "jobName": "Tingey"}, "rooms": rooms}


def test_bundles_ordered_rooms_on_numbered_pages_and_validates_payload_shape_sl5(sheet_set_payload):
    """Bundle full-size room views, page metadata and strict sheet inputs (SL5)."""
    payload = sheet_set_payload
    rooms = payload["rooms"]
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


@pytest.mark.parametrize("cases", [[
    (None, None, ["pantry", "laundry"], {},
     [{"page": 1, "roomIds": ["pantry", "laundry"]}], "Tingey_1_Pantry-Laundry", []),
    ([{"page": 1, "roomIds": ["pantry"]}, {"page": 2, "roomIds": ["laundry"]}],
     [2], ["laundry"], {"2": ["KC 12/1/26", "DRAFT"]},
     [{"page": 1, "roomIds": ["pantry"]}, {"page": 2, "roomIds": ["laundry"]}],
     "Tingey_2_Laundry", []),
    ([{"page": 1, "roomIds": ["pantry"]}, {"page": 2, "roomIds": []}],
     None, ["pantry"], {}, [{"page": 1, "roomIds": ["pantry"]}, {"page": 2, "roomIds": []}],
     "Tingey_1_Pantry", [{"roomId": None, "page": 2, "kind": "emptyPage"}]),
]])
def test_prints_saved_page_numbers_and_revisions_and_returns_all_pages_sl6_2(sheet_set_payload, cases):
    """Check the saved-page bundle anchors together (SL6.2)."""
    for saved, requested, sent, revisions, expected, stem, flags in cases:
        assignment = None if saved is None else {"format": 1, "pages": saved}
        result = draw_sheets({
            **sheet_set_payload, "assignment": assignment, "printPages": requested,
            "rooms": [room for room in sheet_set_payload["rooms"] if room["room"]["id"] in sent],
            "pageRevisions": revisions,
        })
        assert result["files"] == [f"{stem}.dxf", f"{stem}.pdf", "sheets.json"]
        assert result["assignment"] == {"format": 1, "paperSize": "archD", "pages": expected}
        if assignment is not None:
            assert result["assignment"] == {**assignment, "paperSize": "archD"}
        printed = next(page for page in expected if page["roomIds"] == sent)
        assert result["pages"] == [{**printed, "file": stem}]
        assert result["flags"] == flags
        with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
            assert json.loads(archive.read("sheets.json")) == {"pages": result["pages"], "flags": flags}
            doc = ezdxf.read(io.StringIO(archive.read(f"{stem}.dxf").decode()))
        text = [entity.dxf.text for entity in doc.modelspace().query('TEXT[layer=="TITLE"]')]
        assert str(printed["page"]) in text
        assert all(line in text for line in revisions.get(str(printed["page"]), []))


@pytest.mark.parametrize("cases", [[
    ({"pages": [{"page": 1, "roomIds": ["pantry", "laundry"]}]}, [], ["pantry"],
     "all its rooms sent or none"),
    (None, [1], ["pantry", "laundry"], "printPages requires assignment"),
    ({"pages": [{"page": 1, "roomIds": ["pantry"]}, {"page": 2, "roomIds": ["laundry"]}]},
     [2], ["pantry"], "page to be printed must have its rooms sent"),
    ({"pages": [{"page": 1, "roomIds": ["pantry"]}, {"page": 2, "roomIds": ["unsent"]}]},
     [1], ["pantry", "laundry"], "new rooms require the highest page"),
]])
def test_rejects_partial_saved_pages_and_unavailable_prints_or_new_room_targets_sl6_2(
    sheet_set_payload, cases,
):
    """Reject one payload for each saved-page availability rule (SL6.2)."""
    for saved, requested, sent, message in cases:
        with pytest.raises(ValidationError, match=message):
            SheetSetPayload.model_validate({
                **sheet_set_payload,
                "assignment": None if saved is None else {"format": 1, **saved},
                "printPages": requested,
                "rooms": [room for room in sheet_set_payload["rooms"] if room["room"]["id"] in sent],
            })
    for invalid in [
        {"rooms": [sheet_set_payload["rooms"][0]] * 2},
        {"assignment": {"format": 1, "pages": [
            {"page": 1, "roomIds": ["pantry", "pantry"]}]}},
        *({"assignment": {"format": 1, "pages": [
            {"page": number, "roomIds": []} for number in numbers]}}
          for numbers in ([0], [2, 1], [1, 1])),
        {"assignment": {"format": 1, "pages": [], "unknown": True}},
        {"assignment": {"format": 1, "pages": [{"page": 1, "roomIds": [], "unknown": True}]}},
        {"assignment": {"format": 1, "pages": []}, "printPages": [1]},
        {"pageRevisions": {"1": ["line"] * 51}},
        {"pageRevisions": {"1": ["x" * 81]}},
    ]:
        with pytest.raises(ValidationError):
            SheetSetPayload.model_validate({**sheet_set_payload, **invalid})


def test_prints_pages_affected_by_moves_and_uses_phase_room_order_sl6_5(sheet_set_payload):
    """Include moved pages, omit measurement-only pages and arrange phase order (SL6.5)."""
    pantry, laundry = sheet_set_payload["rooms"]
    measured = {**pantry, "room": {"id": "measured", "name": "Measured"}}
    result = draw_sheets({
        **sheet_set_payload, "plotScale": 8,
        "sheet": {**sheet_set_payload["sheet"], "revisions": ["SHARED REVISION"]},
        "pageRevisions": {"1": []},
        "rooms": [{**pantry, "changed": True}, laundry, measured],
        "assignment": {"format": 1, "pages": [
            {"page": 1, "roomIds": ["pantry", "laundry"]},
            {"page": 3, "roomIds": ["measured"]},
        ]}, "printPages": [],
    })
    assert result["assignment"]["pages"] == [
        {"page": 1, "roomIds": ["laundry"]}, {"page": 3, "roomIds": ["measured"]},
        {"page": 4, "roomIds": ["pantry"]},
    ]
    assert [page["page"] for page in result["pages"]] == [1, 4]
    assert [flag for flag in result["flags"] if flag["roomId"] == "pantry"] == [
        {"kind": "moved", "roomId": "pantry", "page": 4, "from": 1},
    ]
    with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
        for page in result["pages"]:
            doc = ezdxf.read(io.StringIO(archive.read(f'{page["file"]}.dxf').decode()))
            text = [entity.dxf.text for entity in doc.modelspace().query('TEXT[layer=="TITLE"]')]
            assert ("SHARED REVISION" in text) == (page["page"] == 4)
    for assignment in (None, {"format": 1, "pages": [{"page": 1, "roomIds": ["laundry", "pantry"]}]}):
        result = draw_sheets({
            **sheet_set_payload, "assignment": assignment, "pageRevisions": {"1": ["PAGE REVISION"]},
        })
        assert result["pages"][0]["roomIds"] == ["pantry", "laundry"]
        stem = result["pages"][0]["file"]
        with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
            doc = ezdxf.read(io.StringIO(archive.read(f"{stem}.dxf").decode()))
        assert len(doc.modelspace().query('LINE[layer=="DIVIDER"]')) == 1
        assert "PAGE REVISION" in [entity.dxf.text for entity in doc.modelspace().query('TEXT[layer=="TITLE"]')]
        assert [insert.dxf.name for insert in doc.modelspace().query("INSERT")] == [
            f"{prefix}_VIEW_{view}" for prefix in ("R1", "R2") for view in ("PLAN", "A")
        ]


def test_offers_greedy_and_tail_filled_arrangements_without_specs_sl5_6():
    items = [
        BlockItem("P", "plan", "Plan", (0, 0), (8, 10)),
        BlockItem("A", "elevation", "A", (0, 0), (6, 7)),
        BlockItem("B", "elevation", "B", (0, 0), (12, 6)),
        BlockItem("C", "elevation", "C", (0, 0), (5, 3)),
        BlockItem("D", "elevation", "D", (0, 0), (4, 3)),
    ]
    options = room_block_options(items, 1)
    assert options[0] == (Arrangement(((0, 1, 2, 3), (4,))), (32.5, 15.875))
    assert (Arrangement(((0, 3, 4), (1, 2))), (18.5, 19.875)) in options
    assert all(arrangement.spec == "above" for arrangement, _ in options)


@pytest.mark.parametrize("cases", [[
    ([(6.5, 6), (6.5, 6)], [(1, -3.8125, 5.0625), (2, -3.8125, 5.0625)], []),
    ([(7, 1)], [(1, -3.8125, 5.0625)], [(0, 1, "tooBig")]),
]])
def test_packs_letter_rooms_and_isolates_blocks_wider_than_the_drawable_area_sl7_2(cases):
    template = SHEET_TEMPLATES["letter"]
    for sizes, expected, flags in cases:
        assert pack_blocks(sizes, template=template) == (expected, flags)
        choices, placements, actual_flags = pack_pages([[size] for size in sizes], template=template)
        assert choices == [0] * len(sizes)
        assert placements == expected
        assert actual_flags == flags
        room_ids = [f"room-{index}" for index in range(len(sizes))]
        pages, placed, kept_flags, _ = keep_pages(
            [(1, room_ids)], [(room_id, [size], False, False) for room_id, size in zip(room_ids, sizes)],
            template=template,
        )
        assert pages == [(page, [room_id]) for room_id, (page, _, _) in zip(room_ids, expected)]
        assert [placed[room_id] for room_id in room_ids] == [(0, *position) for position in expected]
        assert [(flag["roomId"], flag["page"]) for flag in kept_flags if flag["kind"] == "tooBig"] == [
            (room_ids[index], page) for index, page, _ in flags
        ]


def test_returns_selected_paper_in_sheet_assignment_and_ignores_saved_paper_sl7_2(sheet_set_payload):
    for paper in (None, "archD", "ledger", "letter"):
        for saved in (None, {"format": 1, "paperSize": "archD", "pages": [
            {"page": 1, "roomIds": ["pantry", "laundry"]},
        ]}):
            result = draw_sheets({**sheet_set_payload, "paperSize": paper, "assignment": saved})
            assert result["assignment"]["paperSize"] == (paper or "archD")
            with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
                for page in result["pages"]:
                    pdf = PdfReader(io.BytesIO(archive.read(f'{page["file"]}.pdf')))
                    expected = {None: (2592, 1728), "archD": (2592, 1728),
                                "ledger": (1224, 792), "letter": (612, 792)}[paper]
                    assert (pdf.pages[0].mediabox.width, pdf.pages[0].mediabox.height) == expected


@pytest.mark.parametrize("cases", [[
    ([(8, 6)], [0], [(-4.96875, 11)], [8], []),
    ([(18, 20), (10, 18)], [0, 0],
     [(-16.1458333333, 11), (4.2083333333, 11)], [18, 10],
     [((3.03125, 11.25), (3.03125, -11.25))]),
    ([(18, 20), (10, 18)], [3, 0],
     [(-16.5972222222, 11), (4.6597222222, 11)], [19.3541666667, 10],
     [((3.7083333333, 11.25), (3.7083333333, -11.25))]),
    ([(18, 10), (10, 8), (18, 10), (10, 8)], [0, 0, 0, 0],
     [(-16.1458333333, 11), (4.2083333333, 11),
      (-16.1458333333, -.6666666667), (4.2083333333, -.6666666667)], [18, 10, 18, 10],
     [((3.03125, 11.25), (3.03125, .6666666667)),
      ((-17.25, .1666666667), (15.3125, .1666666667)),
      ((3.03125, -.3333333333), (3.03125, -11.25))]),
]])
def test_spreads_rooms_and_shelves_with_mid_gap_dividers_sl7_4(cases):
    for sizes, loosen, expected, widths, lines in cases:
        packed, _ = pack_blocks(sizes)
        positions, drawn = spread_page(sizes, packed, loosen)
        assert drawn == pytest.approx(widths)
        for position, wanted in zip(positions, expected, strict=True):
            assert position == pytest.approx(wanted)
        dividers = block_dividers([(width, height) for width, (_, height) in zip(drawn, sizes)],
                                  [(1, *position) for position in positions])[1]
        for actual, wanted in zip(dividers, lines, strict=True):
            for point, expected_point in zip(actual, wanted, strict=True):
                assert point == pytest.approx(expected_point)


def test_draws_spread_dividers_for_saved_pages_with_their_assigned_names_sl7_4(sheet_set_payload):
    assignment = {"format": 1, "paperSize": "archD", "pages": [
        {"page": 3, "roomIds": ["pantry", "laundry"]},
    ]}
    result = draw_sheets({**sheet_set_payload, "assignment": assignment, "printPages": [3]})
    stem = "Tingey_3_Pantry-Laundry"
    assert result["assignment"] == assignment
    assert result["pages"] == [{"page": 3, "roomIds": ["pantry", "laundry"], "file": stem}]
    assert result["files"] == [f"{stem}.dxf", f"{stem}.pdf", "sheets.json"]
    assert result["flags"] == []
    with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
        doc = ezdxf.read(io.StringIO(archive.read(f"{stem}.dxf").decode()))

    model = SheetSetPayload.model_validate(sheet_set_payload)
    inserts = {entity.dxf.name: entity.dxf.insert for entity in doc.modelspace().query("INSERT")}
    edges = []
    for index, room in enumerate(model.rooms, start=1):
        views = room_sheet_views(room.room, room.plan, room.elevations, 24, prefix=f"R{index}_")
        edges.append((min(inserts[item.name].x + item.low[0] for item, _ in views) / 24,
                      max(inserts[item.name].x + item.high[0] for item, _ in views) / 24))
    left_space = edges[0][0] + 17.5
    between = edges[1][0] - edges[0][1]
    right_space = 15.5625 - edges[1][1]
    assert left_space > 0
    assert (left_space, between - 1) == pytest.approx((right_space, right_space))
    divider, = doc.modelspace().query('LINE[layer=="DIVIDER"]')
    assert divider.dxf.start.x / 24 == pytest.approx((edges[0][1] + edges[1][0]) / 2)
    assert divider.dxf.end.x == divider.dxf.start.x
