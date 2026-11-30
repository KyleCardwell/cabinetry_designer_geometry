"""Sheet layout, title-block and bundle contracts (SL1)."""

import base64
import io
import json
from zipfile import ZipFile

import ezdxf
import pytest
from ezdxf.enums import TextEntityAlignment
from ezdxf.fonts import fonts
from matplotlib.backends.backend_pdf import PdfPages
from pydantic import ValidationError
from pypdf import PdfReader

from src.drawing.bundle import draw
from src.drawing.models import DrawingPayload, PayloadSheet
from src.drawing.pdf import fit_page
from src.drawing.sheet import (
    BlockItem, layout_room_block, make_sheet_doc, sheet_scale_label, spec_box_size,
)
from src.dxf.writer import (
    TEXT_FONT, TEXT_STYLE, TITLE_FONT, TITLE_STYLE, create_dxf_document, doc_to_bytes,
)
from tests.test_drawing_frame import ELEVATIONS, PLAN


SHEET = {"jobTitle": "", "jobAddress": "", "date": "", "page": "", "revisions": []}
PAYLOAD = {**ELEVATIONS, "elevations": ELEVATIONS["elevations"][:1], "plan": PLAN, "sheet": SHEET}


@pytest.mark.parametrize("case", ["border", "scale", "revisions", "newest revisions"])
def test_sheet_geometry_and_title_values_sl1(case):
    """Hand-checked sheet anchors (SL1)."""
    if case == "scale":
        for scale, label in [(32, '3/8" = 1\''), (20, "1:20")]:
            assert sheet_scale_label(scale) == label
            doc = make_sheet_doc([], PayloadSheet(**SHEET), scale)
            assert label in [e.dxf.text for e in doc.modelspace().query('TEXT[layer=="TITLE"]')]
        return

    revisions = {
        "border": [],
        "revisions": ["BR 11/5/26", "KC 11/24/26"],
        "newest revisions": [f"R{n}" for n in range(1, 26)],
    }[case]
    doc = make_sheet_doc([], PayloadSheet(**{**SHEET, "revisions": revisions}), 24)
    doc = ezdxf.read(io.StringIO(doc_to_bytes(doc).decode(doc.output_encoding)))
    if case == "border":
        lines = list(doc.modelspace().query('LINE[layer=="BORDER"]'))
        assert any(tuple(e.dxf.start) == (-417, 282, 0) and tuple(e.dxf.end) == (417, 282, 0) for e in lines)
        assert any(tuple(e.dxf.start) == (426, 273, 0) and tuple(e.dxf.end) == (426, -273, 0) for e in lines)
        assert tuple(doc.header["$EXTMIN"]) == pytest.approx((-426, -282, 0))
        assert tuple(doc.header["$EXTMAX"]) == pytest.approx((426, 282, 0))
        assert len(lines) == 19
        assert len(doc.modelspace().query('ARC[layer=="BORDER"]')) == 16
    else:
        texts = [e for e in doc.modelspace().query('TEXT[layer=="TITLE"]') if e.dxf.text in revisions]
        assert [e.dxf.text for e in texts] == revisions[-20:]
        assert len(texts) == (2 if case == "revisions" else 20)
        for n, entity in enumerate(texts):
            assert tuple(entity.dxf.align_point) == (400.5, 261 - 9 * n, 0)


def test_title_text_squeezes_to_the_slot_with_a_half_width_minimum_sl1():
    """Measure all title text at paper height before squeezing (SL1)."""
    sheet = PayloadSheet(**{**SHEET, "jobTitle": "TINGEY RESIDENCE ADDITION", "jobAddress": "W" * 120, "page": "1"})
    doc = make_sheet_doc([], sheet, 24)
    texts = {e.dxf.text: e for e in doc.modelspace().query('TEXT[layer=="TITLE"]')}
    for text, height, slot in [
        (sheet.jobTitle, .35, 5.5), (sheet.jobAddress, .1875, 5.5), ("1", .3, 1.5),
        ("REVISIONS", .3, 1.5), ("JOB NAME", .3, 5.5),
        ("DATE", .3, 1.5), ("SCALE", .3, 1.5), ("PAGE NO.", .3, 1.5),
        ("4311 WEST 8480 SOUTH, WEST JORDAN, UT 84088", .2, 6.5),
        ("PHONE (801) 280-5005     FAX (801) 280-5353", .2, 6.5),
    ]:
        measured = fonts.make_font(TEXT_FONT, height).text_width(text)
        assert texts[text].dxf.width == pytest.approx(max(.5, min(1, slot / measured)))
        assert texts[text].dxf.height == height * 24
        assert texts[text].dxf.style == TEXT_STYLE
    assert .5 < texts[sheet.jobTitle].dxf.width < 1
    assert texts[sheet.jobAddress].dxf.width == .5
    assert texts["1"].dxf.width == 1
    assert .5 < texts["REVISIONS"].dxf.width < 1


def test_sheet_pdf_is_one_arch_d_page_with_title_block_notes_sl1(monkeypatch):
    """Ignore the requested paper and omit renderer-added notes (SL1)."""
    original_save = PdfPages.savefig
    pages = []

    def save(pdf, fig, **kwargs):
        assert fig.texts == []
        assert tuple(fig.get_size_inches()) == (36, 24)
        assert fig.axes[0].get_xlim() == pytest.approx((-432, 432))
        assert fig.axes[0].get_ylim() == pytest.approx((-288, 288))
        pages.append(fig)
        return original_save(pdf, fig, **kwargs)

    monkeypatch.setattr(PdfPages, "savefig", save)
    result = draw({**PAYLOAD, "paperSize": "letter", "room": {**PAYLOAD["room"], "revision": "ROOM NOTE"}})
    with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
        reader = PdfReader(io.BytesIO(archive.read("drawings.pdf")))
    assert len(reader.pages) == len(pages) == 1
    assert (reader.pages[0].mediabox.width, reader.pages[0].mediabox.height) == (2592, 1728)
    assert "ROOM NOTE" not in reader.pages[0].extract_text()
    assert fit_page(852 + 1e-10, 564 + 1e-10, "archD", 24) == (36, 24, 24, True)


def test_bundle_adds_sheet_after_view_dxfs_with_full_size_view_blocks_sl1():
    """Keep the plan and elevation as single named inserts (SL1)."""
    result = draw(PAYLOAD)
    assert result["files"] == ["plan.dxf", "elevation-A.dxf", "sheet-1.dxf", "drawings.pdf"]
    with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
        assert archive.namelist() == ["payload.json", *result["files"]]
        assert json.loads(archive.read("payload.json"))["sheet"] == SHEET
        doc = ezdxf.read(io.StringIO(archive.read("sheet-1.dxf").decode("utf-8")))
    inserts = list(doc.modelspace().query("INSERT"))
    assert [e.dxf.name for e in inserts] == ["VIEW_PLAN", "VIEW_A"]
    assert all((e.dxf.xscale, e.dxf.yscale, e.dxf.zscale) == (1, 1, 1) for e in inserts)
    assert not doc.modelspace().query('*[layer=="FRAME"]')
    for name in ("VIEW_PLAN", "VIEW_A"):
        assert len(doc.blocks[name]) > 0
        assert not doc.blocks[name].query('*[layer=="FRAME"]')
    for name, weight in [("BORDER", 35), ("TITLE", 18)]:
        layer = doc.layers.get(name)
        assert (layer.dxf.color, layer.dxf.linetype, layer.dxf.lineweight) == (7, "CONTINUOUS", weight)


def test_sheet_payload_limits_values_and_rejects_unknown_keys_sl1():
    """Validate the optional title-block payload contract (SL1)."""
    limits = {"jobTitle": 80, "jobAddress": 120, "date": 20, "page": 10}
    valid = {**{key: "X" * limit for key, limit in limits.items()}, "revisions": ["R" * 80] * 50}
    assert DrawingPayload.model_validate({**PAYLOAD, "sheet": valid}).sheet.model_dump(exclude_none=True) == valid
    invalid = [
        *[{**SHEET, key: "X" * (limit + 1)} for key, limit in limits.items()],
        {**SHEET, "revisions": ["R"] * 51},
        {**SHEET, "revisions": ["R" * 81]},
        {**SHEET, "unknown": "value"},
    ]
    for sheet in invalid:
        with pytest.raises(ValidationError):
            DrawingPayload.model_validate({**PAYLOAD, "sheet": sheet})


@pytest.mark.parametrize("case", ["rows", "inserts", "titles", "size"])
def test_room_block_wraps_views_and_aligns_elevation_floors_sl3(case):
    """Hand-checked room-block layout at plot scale 24 (SL3)."""
    items = [
        BlockItem("VIEW_PLAN", "plan", "Plan", (-6, -30), (234, 150)),
        BlockItem("VIEW_A", "elevation", "Elevation A", (-18, -20), (282, 108)),
        BlockItem("VIEW_B", "elevation", "Elevation B", (0, -8), (240, 96)),
        BlockItem("VIEW_C", "elevation", "Elevation C", (0, -20), (360, 120)),
    ]
    layout = layout_room_block(items, (-420, 276), 793.5, 24)
    if case == "rows":
        rows = {}
        for item in items:
            floor = layout.inserts[item.name][1] + (item.low[1] if item.kind == "plan" else 0)
            rows.setdefault(floor, []).append(item.name)
        assert list(rows.values()) == [["VIEW_PLAN", "VIEW_A"], ["VIEW_B", "VIEW_C"]]
    elif case == "inserts":
        assert layout.inserts == {
            "VIEW_PLAN": (-414, 105), "VIEW_A": (-150, 75),
            "VIEW_B": (-420, -95), "VIEW_C": (-168, -95),
        }
    elif case == "titles":
        assert layout.titles == [
            ("Plan", (-300, 43)), ("Elevation A", (-18, 43)),
            ("Elevation B", (-300, -127)), ("Elevation C", (12, -127)),
        ]
    else:
        assert (layout.width, layout.height) == (612, 409)


def test_sheet_title_style_uses_the_shipped_architects_daughter_font_sl3():
    """Register the real font and add its style only to sheet documents (SL3)."""
    assert fonts.font_manager.get_font_face(TITLE_FONT).family == "Architects Daughter"
    sheet = create_dxf_document(include_sheet=True)
    assert sheet.styles.get(TITLE_STYLE).dxf.font == TITLE_FONT
    assert sheet.styles.get(TITLE_STYLE).get_extended_font_data() == ("Architects Daughter", False, False)
    assert TITLE_STYLE not in create_dxf_document().styles


def test_sheet_bundle_draws_underlined_room_and_view_titles_sl3():
    """Use sheet titles above title-free imported view blocks (SL3)."""
    result = draw({**PAYLOAD, "paperSize": "archD"})
    with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
        doc = ezdxf.read(io.StringIO(archive.read("sheet-1.dxf").decode("utf-8")))
    titles = list(doc.modelspace().query('TEXT[layer=="TITLE"]'))
    titles = [entity for entity in titles if entity.dxf.style == TITLE_STYLE]
    assert [entity.dxf.text for entity in titles] == [PAYLOAD["room"]["name"], "Plan", "Elevation A"]
    underlines = list(doc.modelspace().query('LINE[layer=="TITLE"]'))
    assert len(underlines) == len(titles) == 3
    for index, (title, line) in enumerate(zip(titles, underlines)):
        align, anchor, _ = title.get_placement()
        assert align == (TextEntityAlignment.LEFT if index == 0 else TextEntityAlignment.CENTER)
        height = .375 if index == 0 else .25
        assert title.dxf.height == height * 24
        assert title.dxf.width == 1
        width = fonts.make_font(TITLE_FONT, height).text_width(title.dxf.text) * 24
        left = anchor.x if index == 0 else anchor.x - width / 2
        y = anchor.y - .2 * height * 24
        assert tuple(line.dxf.start) == pytest.approx((left, y, 0))
        assert tuple(line.dxf.end) == pytest.approx((left + width, y, 0))
    assert tuple(titles[0].dxf.insert) == (-420, 267, 0)
    for name in ("VIEW_PLAN", "VIEW_A"):
        assert not doc.blocks[name].query('TEXT[layer=="TEXT"]')


@pytest.mark.parametrize("case", ["views wider than box", "box wider than views"])
def test_spec_box_centres_room_title_and_offsets_view_rows_sl4(case):
    """Hand-checked spec-box layout at plot scale 24 (SL4)."""
    items = [
        BlockItem("VIEW_PLAN", "plan", "Plan", (-6, -30), (234, 150)),
        BlockItem("VIEW_A", "elevation", "Elevation A", (-18, -20), (282, 108)),
        BlockItem("VIEW_B", "elevation", "Elevation B", (0, -8), (240, 96)),
        BlockItem("VIEW_C", "elevation", "Elevation C", (0, -20), (360, 120)),
    ]
    if case == "views wider than box":
        spec_size = (144, 54)
        origin, anchor, size = (-186, 255), (-114, 267), (612, 475)
        inserts = {
            "VIEW_PLAN": (-414, 39), "VIEW_A": (-150, 9),
            "VIEW_B": (-420, -161), "VIEW_C": (-168, -161),
        }
        titles = [
            ("Plan", (-300, -23)), ("Elevation A", (-18, -23)),
            ("Elevation B", (-300, -193)), ("Elevation C", (12, -193)),
        ]
    else:
        items = items[2:3]
        spec_size = (360, 54)
        origin, anchor, size = (-420, 255), (-240, 267), (360, 209)
        inserts = {"VIEW_B": (-360, 93)}
        titles = [("Elevation B", (-240, 73))]
    layout = layout_room_block(items, (-420, 276), 793.5, 24, spec_size=spec_size)
    assert layout.spec_origin == origin
    assert layout.title_anchor == anchor
    assert layout.title_align == TextEntityAlignment.CENTER
    assert layout.inserts == inserts
    assert layout.titles == titles
    assert (layout.width, layout.height) == size


def test_spec_box_draws_field_labels_and_uppercase_values_with_red_tbd_sl4():
    """Draw the multiline door detail as one field in the specification box (SL4)."""
    spec = {
        "wood": "maple - wire brushed", "finish": "",
        "doorDetail": ["A: 110 - OGEE EDGE", "B: Slab - SQUARE EDGE"],
        "interiors": "Prefinished maple ply", "drawers": "Baltic Birch",
    }
    sheet = PayloadSheet(**SHEET, spec=spec)
    doc = make_sheet_doc([], sheet, 24, room_name="Kitchen")
    width, height = spec_box_size(sheet.spec, 24)
    assert height == 54
    labels = list(doc.modelspace().query('TEXT[layer=="SPEC" & style=="FF_TITLE"]'))
    values = list(doc.modelspace().query('TEXT[layer=="SPEC" & style=="FF_TEXT"]'))
    assert [e.dxf.text for e in labels] == ["Wood", "Finish", "Door/Drawer Detail", "Interiors", "Drawers"]
    assert [e.dxf.text for e in values] == [
        "MAPLE - WIRE BRUSHED", "TBD", "A: 110 - OGEE EDGE", "B: SLAB - SQUARE EDGE",
        "PREFINISHED MAPLE PLY", "BALTIC BIRCH",
    ]
    assert [e.dxf.color for e in values] == [256, 1, 256, 256, 256, 256]
    layer = doc.layers.get("SPEC")
    assert (layer.dxf.color, layer.dxf.linetype, layer.dxf.lineweight) == (7, "CONTINUOUS", 18)
    borders = list(doc.modelspace().query('LWPOLYLINE[layer=="SPEC"]'))
    assert len(borders) == 1 and borders[0].closed
    label_width = max(fonts.make_font(TITLE_FONT, .1875).text_width(e.dxf.text) for e in labels) + .25
    value_width = min(9, max(3, max(
        fonts.make_font(TEXT_FONT, .1875).text_width(e.dxf.text) for e in values
    ) + .25))
    assert width == pytest.approx((label_width + value_width) * 24)
    left = -420
    for point, expected in zip(borders[0].get_points("xy"), [
        (left, 255), (left + width, 255), (left + width, 201), (left, 201),
    ]):
        assert point == pytest.approx(expected)
    lines = list(doc.modelspace().query('LINE[layer=="SPEC"]'))
    assert len(lines) == 5
    assert [e.dxf.start.y for e in lines[1:]] == [246, 237, 219, 210]
    for index, entity in enumerate(values):
        align, anchor, _ = entity.get_placement()
        assert align == TextEntityAlignment.LEFT
        assert tuple(anchor) == pytest.approx((left + (label_width + .125) * 24, 248.25 - index * 9, 0))
        assert entity.dxf.height == 4.5
    title = next(e for e in doc.modelspace().query('TEXT[layer=="TITLE"]') if e.dxf.text == "Kitchen")
    align, anchor, _ = title.get_placement()
    assert align == TextEntityAlignment.CENTER
    assert tuple(anchor) == pytest.approx((left + width / 2, 267, 0))


def test_spec_payload_requires_all_fields_and_limits_values_and_door_lines_sl4():
    """Validate required specification keys and field limits (SL4)."""
    spec = {"wood": "", "finish": "", "doorDetail": [], "interiors": "", "drawers": ""}
    assert PayloadSheet(**SHEET, spec=spec).spec.model_dump() == spec
    invalid = [
        *[{key: value for key, value in spec.items() if key != missing} for missing in spec],
        {**spec, "doorDetail": ["A"] * 11},
        {**spec, "doorDetail": ["A" * 121]},
        *[{**spec, key: "X" * 81} for key in ("wood", "finish", "interiors", "drawers")],
        {**spec, "unknown": "value"},
    ]
    for value in invalid:
        with pytest.raises(ValidationError):
            PayloadSheet(**SHEET, spec=value)
