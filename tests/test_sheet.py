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

from src.drawing.bundle import draw, room_sheet_views
from src.drawing.dimensions import add_dimensions
from src.drawing.models import DrawingPayload, PayloadDetail, PayloadDimension, PayloadSheet
from src.drawing.pdf import fit_page
from src.drawing.sheet import (
    Arrangement, BlockItem, DetailGroup, fill_tail, layout_room_block, make_sheet_doc, sheet_scale_label,
    choose_detail_groups, detail_group_shapes, detail_group_size, detail_size, loosen_room, room_block_options,
    pack_blocks, spec_box_size, spec_header_size, spread_page, view_cells,
    _detail_occupied_rows, _door_detail_rows, _tucked_detail_spot,
)
from src.dxf.writer import (
    TEXT_FONT, TEXT_STYLE, TITLE_FONT, TITLE_STYLE, create_dxf_document, doc_to_bytes,
)
from tests.test_drawing_frame import ELEVATIONS, PLAN


SHEET = {"jobTitle": "", "jobAddress": "", "date": "", "page": "", "revisions": []}
PAYLOAD = {**ELEVATIONS, "elevations": ELEVATIONS["elevations"][:1], "plan": PLAN, "sheet": SHEET}


@pytest.mark.parametrize("cases", [[
    ("above", False, {"Plan": (2, -8.90625), "A": (2, -18.40625)},
     (3.25, -0.40625), (6, -0.25), [], (12, 19.65625)),
    ("side", False, {"Plan": (2, -6.40625), "A": (2, -15.90625)},
     (13, -0.40625), (15.75, -0.25), [], (18.5, 17.15625)),
    ("side", True, {"Plan": (2, -6.40625), "A": (2, -15.90625), "B": (13.75, -15.90625)},
     (13, -0.40625), (15.75, -0.25),
     [("A", (6, -17.28125)), ("B", (15.75, -17.28125))], (18.5, 17.53125)),
]])
def test_lines_up_projection_pairs_with_above_or_side_specs_sl5_7(cases):
    """Check the hand-calculated pair layouts together (SL5.7)."""
    for spec, second, inserts, origin, anchor, titles, size in cases:
        items = [
            BlockItem("Plan", "plan", "Plan", (-2, -1), (10, 6)),
            BlockItem("A", "elevation", "A", (-1.5, -1), (9.5, 8), plan_x=0),
        ]
        if second:
            items.append(BlockItem("B", "elevation", "B", (0, 0), (4, 5)))
        layout = layout_room_block(items, (0, 0), 33.0625, 1, spec_size=(5.5, 2),
                                   arrangement=Arrangement(pair=1, spec=spec))
        assert layout.inserts == inserts
        assert layout.spec_origin == origin
        assert layout.title_anchor == anchor
        assert layout.title_align == TextEntityAlignment.CENTER
        assert layout.titles == titles
        assert (layout.width, layout.height) == size
        options = room_block_options(items, 1, (5.5, 2))
        pairs = [option for option in options if option[0].pair is not None]
        assert len(pairs) == 2
        assert options[:2] == pairs
        assert [option[0].spec for option in pairs] == ["above", "side"]
        assert (Arrangement(pair=1, spec=spec), size) in pairs


def test_bundle_lines_up_plan_and_elevation_inserts_sl5_7():
    """Carry a nonzero plan origin through validation and the final sheet DXF (SL5.7)."""
    elevation = {**PAYLOAD["elevations"][0], "planSpan": {"left": [12.5, 48], "right": [180.5, 48]}}
    result = draw({**PAYLOAD, "elevations": [elevation]})
    with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
        doc = ezdxf.read(io.StringIO(archive.read("sheet-1.dxf").decode("utf-8")))
    inserts = {entity.dxf.name: entity.dxf.insert for entity in doc.modelspace().query("INSERT")}
    assert inserts["VIEW_PLAN"].x + 12.5 == pytest.approx(inserts["VIEW_A"].x)


@pytest.mark.parametrize("count, markers", [(1, False), (2, True)])
def test_sheet_plan_drops_elevation_marker_when_room_has_one_elevation_sl5_7_1(count, markers):
    """A lone elevation's plan marker relates to nothing else on the sheet (SL5.7.1)."""
    plan = {**PLAN, "marks": [
        {"kind": "elevation", "at": [18, 12], "text": "A", "direction": [0, -1]},
        {"kind": "label", "at": [18, -30], "text": "W1"},
    ]}
    elevations = [{**ELEVATIONS["elevations"][0], "letter": chr(65 + index),
                   "title": f"Elevation {chr(65 + index)}"} for index in range(count)]
    model = DrawingPayload.model_validate({**PAYLOAD, "plan": plan, "elevations": elevations})
    views = room_sheet_views(model.room, model.plan, model.elevations, 24)
    plan_doc = next(view for item, view in views if item.kind == "plan")
    assert bool(plan_doc.modelspace().query('*[layer=="MARKERS"]')) is markers
    assert "W1" in [entity.dxf.text for entity in plan_doc.modelspace().query("TEXT")]
    assert model.plan.marks[0].kind == "elevation"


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
    # SL7.1: smaller job/date/scale/page text; job title in the title font.
    for text, height, slot, font, style in [
        (sheet.jobTitle, .3125, 5.25, TITLE_FONT, TITLE_STYLE),
        (sheet.jobAddress, .1875, 5.5, TEXT_FONT, TEXT_STYLE), ("1", .25, 1.5, TEXT_FONT, TEXT_STYLE),
        ("REVISIONS", .3, 1.5, TEXT_FONT, TEXT_STYLE), ("JOB NAME", .25, 5.5, TEXT_FONT, TEXT_STYLE),
        ("DATE", .2, 1.5, TEXT_FONT, TEXT_STYLE), ("SCALE", .2, 1.5, TEXT_FONT, TEXT_STYLE),
        ("PAGE NO.", .2, 1.5, TEXT_FONT, TEXT_STYLE),
        ("4311 WEST 8480 SOUTH, WEST JORDAN, UT 84088", .2, 6.5, TEXT_FONT, TEXT_STYLE),
        ("PHONE (801) 280-5005     FAX (801) 280-5353", .2, 6.5, TEXT_FONT, TEXT_STYLE),
    ]:
        measured = fonts.make_font(font, height).text_width(text)
        assert texts[text].dxf.width == pytest.approx(max(.5, min(1, slot / measured)))
        assert texts[text].dxf.height == pytest.approx(height * 24)
        assert texts[text].dxf.style == style
    assert .5 < texts[sheet.jobTitle].dxf.width < 1
    assert texts[sheet.jobAddress].dxf.width == .5
    assert texts["1"].dxf.width == 1
    assert .5 < texts["REVISIONS"].dxf.width < 1


def test_sheet_pdf_is_one_arch_d_page_with_title_block_notes_sl1(monkeypatch):
    """Use the requested Arch D paper and omit renderer-added notes (SL1)."""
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
    result = draw({**PAYLOAD, "paperSize": "archD", "room": {**PAYLOAD["room"], "revision": "ROOM NOTE"}})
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
            floor = layout.inserts["VIEW_A" if item.kind == "plan" else item.name][1]
            rows.setdefault(floor, []).append(item.name)
        assert list(rows.values()) == [["VIEW_PLAN", "VIEW_A"], ["VIEW_B", "VIEW_C"]]
    elif case == "inserts":
        assert layout.inserts == {
            "VIEW_PLAN": (-414, 105), "VIEW_A": (-150, 95),
            "VIEW_B": (-420, -66), "VIEW_C": (-168, -66),
        }
    elif case == "titles":
        assert layout.titles == [
            ("Elevation A", (-18, 66)),
            ("Elevation B", (-300, -95)), ("Elevation C", (12, -95)),
        ]
    else:
        assert (layout.width, layout.height) == (612, 377)


@pytest.mark.parametrize("items, rows, inserts, titles, size", [
    (
        [
            BlockItem("Plan", "plan", "Plan", (0, 0), (8, 10)),
            BlockItem("A", "elevation", "A", (0, -1.5), (6, 5)),
            BlockItem("B", "elevation", "B", (0, 0), (4, 4)),
        ],
        ((0, 1, 2),),
        {"Plan": (0, -10.875), "A": (8.5, -9.375), "B": (15, -9.375)},
        [("A", (11.5, -11.25)), ("B", (17, -11.25))],
        (19, 11.5),
    ),
    (
        [
            BlockItem("Plan", "plan", "Plan", (0, 0), (8, 5)),
            BlockItem("A", "elevation", "A", (0, 0), (6, 7)),
        ],
        ((0, 1),),
        {"Plan": (0, -5.875), "A": (8.5, -7.875)},
        [],
        (14.5, 8.125),
    ),
], ids=["taller plan", "one elevation"])
def test_sizes_rows_for_plans_and_omits_redundant_view_titles_sl5_5(
    items, rows, inserts, titles, size,
):
    """Place the hand-checked views and reserve space only for visible titles (SL5.5)."""
    layout = layout_room_block(items, (0, 0), 33.0625, 1, arrangement=Arrangement(rows))
    assert layout.inserts == inserts
    assert layout.titles == titles
    assert (layout.width, layout.height) == size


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
    assert [entity.dxf.text for entity in titles] == [PAYLOAD["room"]["name"].upper()]  # SL7.1 caps
    underlines = list(doc.modelspace().query('LINE[layer=="TITLE"]'))
    assert len(underlines) == len(titles) == 1
    for index, (title, line) in enumerate(zip(titles, underlines)):
        align, anchor, _ = title.get_placement()
        assert align == (TextEntityAlignment.LEFT if index == 0 else TextEntityAlignment.CENTER)
        height = .25
        assert title.dxf.height == height * 24
        assert title.dxf.width == 1
        width = fonts.make_font(TITLE_FONT, height).text_width(title.dxf.text) * 24
        left = anchor.x if index == 0 else anchor.x - width / 2
        y = anchor.y - .2 * height * 24
        assert tuple(line.dxf.start) == pytest.approx((left, y, 0))
        assert tuple(line.dxf.end) == pytest.approx((left + width, y, 0))
    assert tuple(titles[0].dxf.insert) == (-143.25, 258, 0)
    for name in ("VIEW_PLAN", "VIEW_A"):
        assert not doc.blocks[name].query('TEXT[layer=="TEXT"]')


@pytest.mark.parametrize("case", ["views wider than box", "box wider than views"])
def test_spec_box_centres_room_title_and_offsets_view_rows_sl4_1(case):
    """Hand-checked spec-box layout at plot scale 24 (SL4.1)."""
    items = [
        BlockItem("VIEW_PLAN", "plan", "Plan", (-6, -30), (234, 150)),
        BlockItem("VIEW_A", "elevation", "Elevation A", (-18, -20), (282, 108)),
        BlockItem("VIEW_B", "elevation", "Elevation B", (0, -8), (240, 96)),
        BlockItem("VIEW_C", "elevation", "Elevation C", (0, -20), (360, 120)),
    ]
    if case == "views wider than box":
        spec_size = (144, 54)
        origin, anchor, size = (-186, 266.25), (-114, 270), (612, 431.75)
        inserts = {
            "VIEW_PLAN": (-414, 50.25), "VIEW_A": (-150, 40.25),
            "VIEW_B": (-420, -120.75), "VIEW_C": (-168, -120.75),
        }
        titles = [
            ("Elevation A", (-18, 11.25)),
            ("Elevation B", (-300, -149.75)), ("Elevation C", (12, -149.75)),
        ]
    else:
        items = items[2:3]
        spec_size = (360, 54)
        origin, anchor, size = (-420, 266.25), (-240, 270), (360, 185.75)
        inserts = {"VIEW_B": (-360, 104.25)}
        titles = []
    layout = layout_room_block(items, (-420, 276), 793.5, 24, spec_size=spec_size)
    assert layout.spec_origin == origin
    assert layout.title_anchor == anchor
    assert layout.title_align == TextEntityAlignment.CENTER
    assert layout.inserts == inserts
    assert layout.titles == titles
    assert (layout.width, layout.height) == size


FULL_SPEC = {
    "wood": "MAPLE", "finish": "", "doorDetail": ["Slab - square edge"],
    "interiors": "WF442 Chique Velvet Melamine", "drawers": "Baltic Birch",
}
SHORT_SPEC = {"wood": "MAPLE", "finish": "CLEAR", "doorDetail": [], "interiors": None, "drawers": None}


@pytest.mark.parametrize("spec, expected", [
    (FULL_SPEC, (132, 48)),
    (SHORT_SPEC, (132, 24)),
    ({**FULL_SPEC, "doorDetail": ["SLAB", "REEDED", "SHAKER"]}, (132, 50.628)),
    ({**FULL_SPEC, "wood": "ECHO WOOD - RIFT WHITE OAK - WIRE BRUSHED"}, (162, 48)),
], ids=["full", "short", "tall", "wide"])
def test_spec_box_sizes_for_visible_sections_and_value_width_sl4_1(spec, expected):
    """Hand-checked shop box sizes in model inches at plot scale 24 (SL4.1)."""
    assert spec_box_size(PayloadSheet(**SHEET, spec=spec).spec, 24) == pytest.approx(expected)


@pytest.mark.parametrize("verify, oversized", [("VERIFY DOOR STYLE", "X" * 61)])
def test_door_verify_reserves_space_and_draws_below_the_box_dt4_2_1(verify, oversized):
    """Reserve nine model inches and centre the warning below the border (DT4.2.1)."""
    with pytest.raises(ValidationError):
        PayloadSheet(**SHEET, spec={**FULL_SPEC, "doorVerify": oversized})

    baseline = PayloadSheet(**SHEET, spec=FULL_SPEC)
    sheet = PayloadSheet(**SHEET, spec={**FULL_SPEC, "doorVerify": verify})
    width, height = spec_box_size(baseline.spec, 24)
    assert spec_box_size(sheet.spec, 24) == pytest.approx((width, height + 9))

    baseline_doc = make_sheet_doc([], baseline, 24)
    doc = make_sheet_doc([], sheet, 24)
    baseline_border, = baseline_doc.modelspace().query('LWPOLYLINE[layer=="SPEC"]')
    border, = doc.modelspace().query('LWPOLYLINE[layer=="SPEC"]')
    points = border.get_points("xy")
    bottom = min(y for _, y in points)
    assert bottom == pytest.approx(min(y for _, y in baseline_border.get_points("xy")))
    warning, = [entity for entity in doc.modelspace().query('TEXT[layer=="SPEC"]')
                if entity.dxf.text == verify]
    align, anchor, _ = warning.get_placement()
    assert align == TextEntityAlignment.MIDDLE_CENTER
    assert tuple(anchor) == pytest.approx((min(x for x, _ in points) + width / 2, bottom - 6, 0))
    assert warning.dxf.color == 1
    assert warning.dxf.style == TEXT_STYLE
    assert warning.dxf.height == 6


@pytest.mark.parametrize("spec", [FULL_SPEC, SHORT_SPEC], ids=["full", "short"])
def test_spec_box_draws_shop_outline_fill_ins_and_visible_sections_sl4_1(spec):
    """Match the rounded outline, wrapped values and shop baselines (SL4.1)."""
    sheet = PayloadSheet(**SHEET, spec=spec)
    doc = make_sheet_doc([], sheet, 24, room_name="Kitchen")
    width, height = spec_box_size(sheet.spec, 24)
    left, top = -420, 266.25
    right, bottom = left + width, top - height
    borders = list(doc.modelspace().query('LWPOLYLINE[layer=="SPEC"]'))
    assert len(borders) == 1 and borders[0].closed
    points = borders[0].get_points("xyb")
    assert len(points) == 8
    assert sum(bulge != 0 for _, _, bulge in points) == 4
    for point, expected in zip(points, [
        (left + 3, top, 2 ** .5 - 1), (left, top - 3, 0),
        (left, bottom + 3, 2 ** .5 - 1), (left + 3, bottom, 0),
        (right - 3, bottom, 2 ** .5 - 1), (right, bottom + 3, 0),
        (right, top - 3, 2 ** .5 - 1), (right - 3, top, 0),
    ]):
        assert point == pytest.approx(expected)
    lines = list(doc.modelspace().query('LINE[layer=="SPEC"]'))
    labels = list(doc.modelspace().query('TEXT[layer=="SPEC" & style=="FF_TITLE"]'))
    values = list(doc.modelspace().query('TEXT[layer=="SPEC" & style=="FF_TEXT"]'))
    if spec == FULL_SPEC:
        assert len(lines) == 3
        divider = lines.pop(0)
        assert tuple(divider.dxf.start) == pytest.approx((left + 4.25 * 24, top - 3, 0))
        assert tuple(divider.dxf.end) == pytest.approx((left + 4.25 * 24, bottom + 3, 0))
        assert divider.dxf.lineweight == 9
        fill_end = left + 4.25 * 24 - 3
        assert [e.dxf.text for e in labels] == [
            "Wood:", "Finish:", "Door/Drawer Detail:", "Interiors:", "Drawers:",
        ]
        assert [e.dxf.text for e in values] == [
            "MAPLE", "TBD", "SLAB - SQUARE EDGE", "WF442 CHIQUE", "VELVET", "MELAMINE", "BALTIC", "BIRCH",
        ]
        assert [e.dxf.color for e in values] == [256, 1, 256, 256, 256, 256, 256, 256]
        placements = [
            (.875, .370, 9 / 64, False), (.875, .745, 9 / 64, False),
            (2.25, 1.3185, 3 / 32, True),
            (4.875, .5875, 7 / 64, True), (4.875, .7955, 7 / 64, True),
            (4.875, 1.0035, 7 / 64, True),
            (4.875, 1.61, 9 / 64, True), (4.875, 1.82, 9 / 64, True),
        ]
        label_placements = [(.125, .388), (.125, .746), (.125, 1.113), (4.875, .388), (4.875, 1.388)]
    else:
        assert len(lines) == 2
        fill_end = right - 3
        assert [e.dxf.text for e in labels] == ["Wood:", "Finish:"]
        assert [e.dxf.text for e in values] == ["MAPLE", "CLEAR"]
        placements = [(.875, .370, 9 / 64, False), (.875, .745, 9 / 64, False)]
        label_placements = [(.125, .388), (.125, .746)]
    for line, down in zip(lines, [.376, .751]):
        assert tuple(line.dxf.start) == pytest.approx((left + .855 * 24, top - down * 24, 0))
        assert tuple(line.dxf.end) == pytest.approx((fill_end, top - down * 24, 0))
    for entity, (x, down, height, centered) in zip(values, placements):
        align, anchor, _ = entity.get_placement()
        assert align == (TextEntityAlignment.CENTER if centered else TextEntityAlignment.LEFT)
        assert tuple(anchor) == pytest.approx((left + x * 24, top - down * 24, 0))
        assert entity.dxf.height == height * 24
    for index, (entity, (x, down)) in enumerate(zip(labels, label_placements)):
        align, anchor, _ = entity.get_placement()
        assert align == (TextEntityAlignment.CENTER if index >= 3 else TextEntityAlignment.LEFT)
        assert tuple(anchor) == pytest.approx((left + x * 24, top - down * 24, 0))
        assert entity.dxf.height == .1875 * 24
    title = next(e for e in doc.modelspace().query('TEXT[layer=="TITLE"]') if e.dxf.text == "KITCHEN")  # SL7.1 caps
    align, anchor, _ = title.get_placement()
    assert align == TextEntityAlignment.CENTER
    assert tuple(anchor) == pytest.approx((left + width / 2, 270, 0))
    assert title.dxf.height == .25 * 24


def test_spec_payload_requires_all_fields_and_limits_values_and_door_lines_sl4_1():
    """Validate required specification keys, nullable sections and field limits (SL4.1)."""
    spec = {"wood": "", "finish": "", "doorDetail": [], "interiors": "", "drawers": ""}
    assert PayloadSheet(**SHEET, spec=spec).spec.model_dump() == {
        **spec, "doorVerify": "", "doorSketches": [], "doorLabels": [], "doorHeadings": [], "details": [],
    }
    nullable = {**spec, "interiors": None, "drawers": None}
    assert PayloadSheet(**SHEET, spec=nullable).spec.model_dump() == {
        **nullable, "doorVerify": "", "doorSketches": [], "doorLabels": [], "doorHeadings": [], "details": [],
    }
    invalid = [
        *[{key: value for key, value in spec.items() if key != missing} for missing in spec],
        *[{**spec, key: None} for key in ("wood", "finish", "doorDetail")],
        {**spec, "doorDetail": ["A"] * 11},
        {**spec, "doorDetail": ["A" * 121]},
        *[{**spec, key: "X" * 81} for key in ("wood", "finish", "interiors", "drawers")],
        {**spec, "unknown": "value"},
    ]
    for value in invalid:
        with pytest.raises(ValidationError):
            PayloadSheet(**SHEET, spec=value)


def _rectangle(x0, y0, x1, y1):
    return {"closed": True, "points": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]}


def _five_piece_sketch(stile=3):
    return {
        "body": [_rectangle(0, -.8125, stile, 0), _rectangle(stile - .5, -.8125, stile + 3, -.3125)],
        "cuts": [], "applied": [], "openX": stile + 3,
        "dims": [
            {"side": "left", "start": -.8125, "end": 0, "text": '13/16"'},
            {"side": "right", "start": -.8125, "end": -.3125, "text": '1/2"'},
            {"side": "bottom", "start": 0, "end": stile, "text": f'{stile}"'},
        ],
        "labels": [
            {"text": "E1", "x0": -.1, "x1": .1, "top": 0},
            {"text": "STEP BEVEL", "x0": 2.625, "x1": 3, "top": 0},
        ],
    }


def _slab_sketch():
    return {
        "body": [_rectangle(0, -.75, 3, 0)], "cuts": [], "applied": [], "openX": 3,
        "dims": [{"side": "left", "start": -.75, "end": 0, "text": '3/4"'}],
        "labels": [],
    }


def _top_chain_sketch():
    sketch = _five_piece_sketch()
    sketch["dims"] += [
        {"side": "top", "start": 0, "end": 2.625, "text": '2 5/8"'},
        {"side": "top", "start": 2.625, "end": 3, "text": '3/8"'},
    ]
    return sketch


@pytest.mark.parametrize("sketches, expected", [
    ([_five_piece_sketch()], (132, 51.837)),
    ([_top_chain_sketch()], (132, 55.587)),
    ([_top_chain_sketch(), _slab_sketch()], (132, 70.587)),
    ([None, _five_piece_sketch()], (132, 60.087)),
    ([_slab_sketch()], (132, 48)),
    ([], (132, 48)),
])
def test_spec_box_sizes_follow_detail_content_and_minimum_height_sl4_5(sketches, expected):
    spec = {**FULL_SPEC, "doorDetail": ["STYLE"] * (len(sketches) or 1), "doorSketches": sketches}
    assert spec_box_size(PayloadSheet(**SHEET, spec=spec).spec, 24) == pytest.approx(expected)


@pytest.mark.parametrize("cases", [[
    ([_five_piece_sketch()], [], (132, 51.837)),
    ([_five_piece_sketch()], ["Door Detail:"], (132, 51.837)),
    ([_top_chain_sketch(), _slab_sketch()], ["Door Detail:", "Drawer Detail:"], (132, 78.087)),
    ([_five_piece_sketch()], ["Door Detail:", "Drawer Detail:"], None),
]])
def test_door_headings_title_each_row_and_match_detail_counts_dt8(cases):
    """At scale 24 the extra row heading adds (.375 + .1875 - .25) * 24 = 7.5."""
    for sketches, headings, expected_size in cases:
        spec = {**FULL_SPEC, "doorDetail": ["STYLE"] * len(sketches),
                "doorSketches": sketches}
        if expected_size is None:
            with pytest.raises(ValidationError, match="doorHeadings must be empty or match doorDetail length"):
                PayloadSheet(**SHEET, spec={**spec, "doorHeadings": headings})
            continue
        sheet = PayloadSheet(**SHEET, spec={**spec, "doorHeadings": headings})
        assert spec_box_size(sheet.spec, 24) == pytest.approx(expected_size)
        doc = make_sheet_doc([], sheet, 24)
        titles = [e for e in doc.modelspace().query('TEXT[layer=="SPEC"]')
                  if e.dxf.text in ("Door Detail:", "Drawer Detail:", "Door/Drawer Detail:")]
        assert [e.dxf.text for e in titles] == (headings or ["Door/Drawer Detail:"])
        border = next(iter(doc.modelspace().query('LWPOLYLINE[layer=="SPEC"]')))
        left = min(x for x, _ in border.get_points("xy"))
        top = max(y for _, y in border.get_points("xy"))
        assert tuple(titles[0].get_placement()[1]) == pytest.approx((left + 3, top - 1.113 * 24, 0))
        for title in titles:
            assert title.dxf.style == TITLE_STYLE
            assert title.dxf.height == 4.5
            assert title.get_placement()[0] == TextEntityAlignment.LEFT
            assert 0.5 <= title.dxf.width <= 1
        if not headings:
            baseline_doc = make_sheet_doc([], PayloadSheet(**SHEET, spec=spec), 24)
            assert [e.dxfattribs() for e in doc.modelspace()] == [
                e.dxfattribs() for e in baseline_doc.modelspace()
            ]
        else:
            rows, _ = _door_detail_rows(sheet.spec)
            assert rows[0][1] - rows[0][3].top == pytest.approx(rows[0][4] + 3 / 16)
            if len(headings) == 2:
                first_bottom = (rows[0][1] - rows[0][3].bottom) * 24
                assert first_bottom == pytest.approx(51.087)
                second_down = top - titles[1].get_placement()[1].y
                assert second_down == pytest.approx(first_bottom + 9)
                assert second_down == pytest.approx(rows[1][4] * 24)


def _section_segments(doc):
    # The rounded spec outline is the first polyline; the remainder are sections.
    for entity in list(doc.modelspace().query('LWPOLYLINE[layer=="SPEC"]'))[1:]:
        points = list(entity.get_points("xy"))
        yield from zip(points, points[1:] + (points[:1] if entity.closed else []))


def test_style_labels_identify_sketch_rows_and_require_matching_counts_dt4_2_1():
    spec = {**FULL_SPEC, "doorSketches": [_slab_sketch()]}
    baseline = PayloadSheet(**SHEET, spec=spec)
    sheet = PayloadSheet(**SHEET, spec={**spec, "doorLabels": ["A"]})
    assert spec_box_size(sheet.spec, 24) == spec_box_size(baseline.spec, 24)
    doc = make_sheet_doc([], sheet, 24)
    border = next(iter(doc.modelspace().query('LWPOLYLINE[layer=="SPEC"]')))
    left = min(x for x, _ in border.get_points("xy"))
    label, = [e for e in doc.modelspace().query("TEXT") if e.dxf.text == "A"]
    alignment, at, _ = label.get_placement()
    assert alignment == TextEntityAlignment.MIDDLE_LEFT
    assert label.dxf.layer == "SPEC" and label.dxf.style == TEXT_STYLE
    assert label.dxf.color == 256 and label.dxf.height == 2.25
    assert at.x == pytest.approx(left + 3)
    sketch_ys = [point[1] for segment in _section_segments(doc) for point in segment]
    assert min(sketch_ys) < at.y < max(sketch_ys)
    with pytest.raises(ValidationError, match="doorLabels must be empty or match doorDetail length"):
        PayloadSheet(**SHEET, spec={**spec, "doorLabels": ["A", "B"]})


def test_door_section_profile_labels_and_centred_dimensions_with_half_size_ticks_dt8_1():
    spec = {**FULL_SPEC, "doorDetail": ["B: 110 - SQUARE EDGE"], "doorSketches": [_five_piece_sketch()]}
    doc = make_sheet_doc([], PayloadSheet(**SHEET, spec=spec), 24)
    box_left, box_top = -420, 266.25
    left, top = box_left + 16.5, box_top - 1.4255 * 24
    segments = list(_section_segments(doc))
    assert not any(abs(a[0] - (left + 72)) < 1e-6 and abs(b[0] - (left + 72)) < 1e-6
                   for a, b in segments)
    assert any(a == pytest.approx((left, top - 9.75)) and b == pytest.approx((left, top))
               or b == pytest.approx((left, top - 9.75)) and a == pytest.approx((left, top))
               for a, b in segments)
    dims = list(doc.modelspace().query('DIMENSION[layer=="SPEC"]'))
    assert len(dims) == 3
    style = doc.dimstyles.get("FF")
    assert style.dxf.dimtsz == 1 / 16
    add_dimensions(doc.modelspace(), [PayloadDimension(
        row="overall", kind="overall", start=0, end=36, base=0, at=-6, text='36"',
    )])
    elevation_dim, = doc.modelspace().query('DIMENSION[layer=="DIMENSIONS"]')
    assert elevation_dim.override().get("dimtsz") == style.dxf.dimtsz
    for dim, text, midpoint, angle in [
        (dims[0], '13/16"', (left - 6, top - 4.875), 90),
        (dims[1], '1/2"', (left + 72 + 4.5, top - 6.75), 90),
        (dims[2], '3"', (left + 18, top - 9.75 - 2.25), 0),
    ]:
        assert dim.dxf.text == "<>"
        assert dim.dxf.dimstyle == "FF"
        assert dim.override().get("dimtsz") == style.dxf.dimtsz / 2 == 1 / 32
        assert dim.override().get("dimtxt") == 3 / 32
        assert dim.override().get("dimlfac") == pytest.approx(1 / 12)
        assert dim.override().get("dimtih") == dim.override().get("dimtoh") == 1
        assert dim.override().get("dimtix") == 1
        assert not dim.dxf.dimtype & 128
        block_text, = doc.blocks[dim.dxf.geometry].query("MTEXT")
        assert block_text.text == text
        assert tuple(block_text.dxf.insert)[:2] == pytest.approx(midpoint)
        assert tuple(block_text.dxf.text_direction) == pytest.approx((1, 0, 0))
        assert dim.dxf.angle == angle
        axis = 0 if angle == 90 else 1
        assert dim.dxf.defpoint[axis] == pytest.approx(midpoint[axis])
        # No dimension-line segment crosses the centred text, and both sides remain.
        lines = [line for line in doc.blocks[dim.dxf.geometry].query("LINE")
                 if abs(line.dxf.start[axis] - midpoint[axis]) < 1e-6
                 and abs(line.dxf.end[axis] - midpoint[axis]) < 1e-6]
        spans = [sorted((line.dxf.start[1 - axis], line.dxf.end[1 - axis])) for line in lines]
        assert not any(a < midpoint[1 - axis] < b for a, b in spans)
        assert any(b < midpoint[1 - axis] for a, b in spans)
        assert any(a > midpoint[1 - axis] for a, b in spans)
    texts = {e.dxf.text: e for e in doc.modelspace().query('TEXT[layer=="SPEC"]')}
    assert not any("110" in value or "B:" in value for value in texts)
    label_font = fonts.make_font(TEXT_FONT, 3 / 32 * 24)
    for name, x, alignment in [("E1", left - label_font.text_width("E1") / 2, TextEntityAlignment.LEFT),
                                ("STEP BEVEL", left + 2.8125 * 12, TextEntityAlignment.CENTER)]:
        label = texts[name]
        assert label.get_placement()[0] == alignment
        assert tuple(label.get_placement()[1])[:2] == pytest.approx((x, top + .75))
        assert label.dxf.style == TEXT_STYLE
        assert label.dxf.height == 2.25
    assert (box_top - 1.113 * 24) - (top + .75 + 2.25) == pytest.approx(3 / 16 * 24)
    bottom_text, = doc.blocks[dims[2].dxf.geometry].query("MTEXT")
    assert bottom_text.dxf.insert.y - 3 / 64 * 24 - (box_top - 51.837) == pytest.approx(3 / 16 * 24)
    doc = make_sheet_doc([], PayloadSheet(**SHEET, spec={**FULL_SPEC, "doorSketches": [_slab_sketch()]}), 24)
    assert max(p[1] for segment in _section_segments(doc) for p in segment) == pytest.approx(box_top - 1.369 * 24)
    # Applied profiles keep true bulges and contribute to the placement bounds.
    applied = {"closed": True, "points": [[0, 0, 1], [1, 0, 1]]}
    sketch = {**_slab_sketch(), "applied": [applied]}
    doc = make_sheet_doc([], PayloadSheet(**SHEET, spec={**FULL_SPEC, "doorSketches": [sketch]}), 24)
    outline = list(doc.modelspace().query('LWPOLYLINE[layer=="SPEC"]'))[-1]
    assert outline.closed
    assert [p[2] for p in outline.get_points("xyb")] == [1, 1]
    assert outline.get_points("xy")[0] == pytest.approx((left, box_top - (1.113 + 3 / 16 + .25) * 24))


def test_top_dimension_chains_place_short_text_and_raise_labels_and_lanes_sl4_5():
    sketch = _top_chain_sketch()
    doc = make_sheet_doc([], PayloadSheet(**SHEET, spec={**FULL_SPEC, "doorSketches": [sketch]}), 24)
    left = -403.5
    top = max(p[1] for segment in _section_segments(doc) for p in segment)
    dims = list(doc.modelspace().query('DIMENSION[layer=="SPEC"]'))[-2:]
    font = fonts.make_font(TEXT_FONT, 3 / 32 * 24)
    for dim, text, x in [
        (dims[0], '2 5/8"', left + 2.625 / 2 * 12),
        (dims[1], '3/8"', left + 3 * 12 + 1 / 16 * 24 + font.text_width('3/8"') / 2),
    ]:
        rendered, = doc.blocks[dim.dxf.geometry].query("MTEXT")
        assert rendered.text == text
        assert tuple(rendered.dxf.insert)[:2] == pytest.approx((x, top + 3 / 32 * 24))
        assert tuple(rendered.dxf.text_direction) == pytest.approx((1, 0, 0))
        assert dim.dxf.text == "<>"
        assert dim.override().get("dimlfac") == pytest.approx(1 / 12)
        assert dim.override().get("dimtih") == dim.override().get("dimtoh") == 1
        assert dim.dxf.defpoint.y == pytest.approx(top + 3 / 32 * 24)
    assert dims[1].override().get("dimtmove") == 2
    # Touching dimensions render just one architectural tick at their common end.
    ticks = [tick for dim in dims for tick in doc.blocks[dim.dxf.geometry].query("INSERT")]
    assert len(ticks) == 3
    labels = {e.dxf.text: e for e in doc.modelspace().query('TEXT[layer=="SPEC"]')}
    for name in ("E1", "STEP BEVEL"):
        assert labels[name].get_placement()[1].y == pytest.approx(top + 3 / 16 * 24)

    # A leading fitting piece puts both following short pieces to the right.
    sketch["dims"][-2:] = [
        {"side": "top", "start": 0, "end": 2.5, "text": '2 1/2"'},
        {"side": "top", "start": 2.5, "end": 2.75, "text": '1/4"'},
        {"side": "top", "start": 2.75, "end": 3, "text": '1/4"'},
    ]
    doc = make_sheet_doc([], PayloadSheet(**SHEET, spec={**FULL_SPEC, "doorSketches": [sketch]}), 24)
    dims = list(doc.modelspace().query('DIMENSION[layer=="SPEC"]'))[-2:]
    texts = [list(doc.blocks[dim.dxf.geometry].query("MTEXT"))[0] for dim in dims]
    assert texts[1].dxf.insert.y - texts[0].dxf.insert.y == pytest.approx(5 / 32 * 24)
    labels = {e.dxf.text: e for e in doc.modelspace().query('TEXT[layer=="SPEC"]')}
    assert labels["STEP BEVEL"].get_placement()[1].y >= texts[1].dxf.insert.y + (3 / 64 + 1 / 32) * 24


def test_door_section_boundary_follows_profile_cut_sl4_5():
    slab = {**_slab_sketch(), "cuts": [_rectangle(0, -.25, .25, 0)]}
    spec = {**FULL_SPEC, "doorDetail": ["FIVE PIECE", "SLAB"],
            "doorSketches": [_five_piece_sketch(), slab]}
    doc = make_sheet_doc([], PayloadSheet(**SHEET, spec=spec), 24)
    left, top = -403.5, 266.25 - 2.222375 * 24
    segments = list(_section_segments(doc))
    for a, b in [((left, top - 3), (left + 3, top - 3)),
                 ((left + 3, top - 3), (left + 3, top))]:
        assert any(start == pytest.approx(a) and end == pytest.approx(b)
                   or start == pytest.approx(b) and end == pytest.approx(a)
                   for start, end in segments)
    assert not any(p == pytest.approx((left, top)) for segment in segments for p in segment)


def test_door_sketch_payload_requires_matching_rows_closed_loops_and_valid_spans_sl4_5():
    sketch = _five_piece_sketch()
    invalid = [
        {**FULL_SPEC, "doorDetail": ["A", "B"], "doorSketches": [sketch]},
        {**FULL_SPEC, "doorSketches": [sketch] * 11},
    ]
    bad_sketches = [
        {**sketch, "extra": 1},
        {**sketch, "body": []},
        {**sketch, "body": sketch["body"] * 5},
        *[{**sketch, key: [{"closed": False, "points": [[0, 0], [1, 0]]}]}
          for key in ("body", "cuts", "applied")],
        *[{**sketch, key: [_rectangle(0, 0, 1, 1)] * 17} for key in ("cuts", "applied")],
        {**sketch, "dims": sketch["dims"][:1] * 17},
        *[{**sketch, "dims": [{**sketch["dims"][0], **change}]} for change in (
            {"end": -.8125}, {"end": -1}, {"side": "above"}, {"text": "X" * 17},
            {"extra": 1}, {"bottom": -.8125, "top": 0},
        )],
        {**sketch, "labels": sketch["labels"] * 5},
        *[{**sketch, "labels": [{**sketch["labels"][0], **change}]} for change in (
            {"x1": -.2}, {"text": "X" * 41}, {"extra": 1},
        )],
    ]
    invalid.extend({**FULL_SPEC, "doorSketches": [value]} for value in bad_sketches)
    for value in invalid:
        with pytest.raises(ValidationError):
            PayloadSheet(**SHEET, spec=value)
    for dims, labels in [([], []), (_top_chain_sketch()["dims"][:1] * 16, []), (sketch["dims"], [
        {"text": "X" * 40, "x0": 1, "x1": 1, "top": 0},
    ] * 8)]:
        PayloadSheet(**SHEET, spec={**FULL_SPEC, "doorSketches": [{
            **sketch, "dims": dims, "labels": labels,
        }]})


@pytest.mark.parametrize("texts, next_x", [
    (('5/16" FLUSH BEAD', "SQUARE"), 2 + 3 / 16),
    (('5/16" FLUSH BEAD', "SQUARE"), 1),
    (("FIRSTPROFILE", "SECONDPROFILE"), None),
], ids=["nudges outside label left", "wraps before next label stacks", "stacks single words beyond limit"])
def test_profile_labels_nudge_scoot_and_wrap_before_stacking_dt8_1_dt8_3(texts, next_x):
    font = fonts.make_font(TEXT_FONT, 3 / 32)
    widths = [font.text_width(text) for text in texts]
    spans = [(-5 / 16, 0), (next_x, next_x)] if next_x else [(2.95, 2.95)] * 2
    sketch = {**_five_piece_sketch(stile=2 + 3 / 16), "labels": [
        {"text": text, "x0": x0, "x1": x1, "top": 0} for text, (x0, x1) in zip(texts, spans)
    ]}
    doc = make_sheet_doc([], PayloadSheet(**SHEET, spec={**FULL_SPEC, "doorSketches": [sketch]}), 24)
    labels = {e.dxf.text: e for e in doc.modelspace().query('TEXT[layer=="SPEC"]')}
    second_alignment, second, _ = labels[texts[1]].get_placement()
    assert second_alignment == TextEntityAlignment.CENTER
    if next_x:
        bead_lines = [e for text, e in labels.items() if text != "SQUARE" and text in texts[0]]
        assert " ".join(e.dxf.text for e in bead_lines) == texts[0]
        if next_x == 1:
            assert len(bead_lines) >= 2
        else:
            assert len(bead_lines) == 1  # SQUARE scoots right instead (DT8.3)
        for line in bead_lines:
            alignment, at, _ = line.get_placement()
            assert alignment == TextEntityAlignment.LEFT
            assert at.x == pytest.approx(-403.5 - 6)
            assert line.dxf.height == 2.25
        for upper, lower in zip(bead_lines, bead_lines[1:]):
            assert upper.get_placement()[1].y - lower.get_placement()[1].y == pytest.approx(3.375)
        bottom = bead_lines[-1].get_placement()[1]
        assert second.y == pytest.approx(bottom.y)
        bead_right = max(e.get_placement()[1].x + font.text_width(e.dxf.text) * 24 for e in bead_lines)
        assert second.x - widths[1] / 2 * 24 >= bead_right + 3 / 16 * 24 - 1e-6
        assert second.x >= -403.5 + next_x / 2 * 24
        sketch_top = max(p[1] for segment in _section_segments(doc) for p in segment)
        assert bottom.y == pytest.approx(sketch_top + 1 / 32 * 24)
    else:
        _, first, _ = labels[texts[0]].get_placement()
        assert (widths[0] + widths[1]) / 2 + 1 / 16 > 1 / 2
        assert second.x == pytest.approx(first.x)
        assert second.y - first.y == pytest.approx(5 / 32 * 24)


@pytest.mark.parametrize("c_size, b_size, rows, expected", [
    ((5, 3), (12, 6), ((0, 1), (2,), (3, 4)), ((0, 1, 3, 4), (2,))),
    ((20, 3), (12, 6), ((0, 1), (2,), (3, 4)), ((0, 1), (2,), (3, 4))),
    ((5, 3), (6, 12), ((0, 1), (2,)), ((0, 1), (2,))),
], ids=["fills", "keeps order", "too tall"])
def test_fills_whole_tail_rows_without_growing_earlier_rows_sl5_6(c_size, b_size, rows, expected):
    items = [
        BlockItem("P", "plan", "Plan", (0, 0), (8, 10)),
        BlockItem("A", "elevation", "A", (0, 0), (6, 7)),
        BlockItem("B", "elevation", "B", (0, 0), b_size),
        BlockItem("C", "elevation", "C", (0, 0), c_size),
        BlockItem("D", "elevation", "D", (0, 0), (4, 3)),
    ]
    assert fill_tail(items, rows, 33.0625, 1) == expected


def test_tucks_specs_into_the_clear_plan_corner_sl5_6():
    cells = frozenset((col, row) for col in range(80) for row in range(40)
                      if col < 48 or row >= 20)
    view = create_dxf_document()
    view.modelspace().add_lwpolyline([(0, 0), (12, 0), (12, 10), (0, 10)], close=True)
    view.modelspace().add_lwpolyline([(12, 0), (20, 0), (20, 5), (12, 5)], close=True)
    view.modelspace().add_lwpolyline([(0, 0), (20, 10)], dxfattribs={"layer": "FRAME"})
    assert view_cells(view, (0, 0), (20, 10), 1) == cells
    item = BlockItem("P", "plan", "Plan", (0, 0), (20, 10), cells)
    layout = layout_room_block([item], (0, 0), 33.0625, 1, spec_size=(5.5, 2),
                               arrangement=Arrangement(((0,),), "tucked"))
    assert layout.spec_origin == (12.5, -0.40625)
    assert layout.title_anchor == (15.25, -0.25)
    assert layout.inserts == {"P": (0, -10.40625)}
    assert (layout.width, layout.height) == (20, 10.65625)


@pytest.mark.parametrize("cases", [[
    ([(8, 6)], [11]),
    ([(20, 6), (20, 6)], [11, 2.5]),
    ([(8, 22.5)], [11.25]),
]])
def test_caps_first_shelf_gap_and_keeps_smaller_shares_dt3_1(cases):
    for sizes, expected_tops in cases:
        packed, _ = pack_blocks(sizes)
        positions, _ = spread_page(sizes, packed, [0] * len(sizes))
        assert [top for _, top in positions] == pytest.approx(expected_tops)


def test_caps_spread_view_gaps_and_centres_shorter_rows_under_specs_sl7_4():
    scale = 24
    items = [BlockItem(name, "elevation", name, (0, 0), (width * scale, 5 * scale))
             for name, width in [("A", 8), ("B", 6), ("C", 4), ("D", 4)]]
    arrangement = Arrangement(((0, 1, 2), (3,)))
    spec_size = (5.5 * scale, 2 * scale)
    tight = layout_room_block(items, (-420, 276), 793.5, scale,
                              spec_size=spec_size, arrangement=arrangement)
    assert loosen_room(items, scale, spec_size, arrangement) == 2
    spread = layout_room_block(items, (-420, 276), 793.5, scale,
                               spec_size=spec_size, arrangement=arrangement,
                               spread_width=tight.width + 3 * scale)
    assert spread.width == tight.width + 2 * scale
    for left, right in zip(items[:2], items[1:3]):
        gap = spread.inserts[right.name][0] - (spread.inserts[left.name][0] + left.high[0])
        assert gap / scale == 1.5
    centre = -420 + spread.width / 2
    assert spread.inserts["D"][0] + items[3].high[0] / 2 == centre
    assert spread.spec_origin[0] + spec_size[0] / 2 == centre
    assert spread.title_anchor[0] == centre


@pytest.mark.parametrize("paper, inches, top_line, date_x", [
    ("ledger", (17, 11), ((-8.0625, 5.3125), (8.0625, 5.3125)), 7.8125),
    ("letter", (8.5, 11), ((-3.8125, 5.3125), (3.8125, 5.3125)), 3.5625),
])
def test_draws_small_sheet_templates_at_plot_scale_with_fitted_logo_sl7_2(
    paper, inches, top_line, date_x, monkeypatch,
):
    from ezdxf import bbox

    original_save = PdfPages.savefig
    saved = []

    def save(pdf, fig, **kwargs):
        result = original_save(pdf, fig, **kwargs)
        assert tuple(fig.get_size_inches()) == inches
        assert fig.axes[0].get_xlim() == pytest.approx((-inches[0] * 12, inches[0] * 12))
        assert fig.axes[0].get_ylim() == pytest.approx((-132, 132))
        assert fig.texts == []
        saved.append(fig)
        return result

    monkeypatch.setattr(PdfPages, "savefig", save)
    revisions = [f"R{n}" for n in range(20)]
    result = draw({
        **PAYLOAD, "paperSize": paper, "plotScale": 24, "plan": None,
        "elevations": [{**PAYLOAD["elevations"][0], "length": 1000}],
        "sheet": {**SHEET, "date": "12/03/26", "jobTitle": "Tingey Residence",
                  "jobAddress": "123 Main Street", "page": "1", "revisions": revisions,
                  "logoSvg": '<svg xmlns="http://www.w3.org/2000/svg"><rect width="160" height="30"/></svg>'},
    })
    with ZipFile(io.BytesIO(base64.b64decode(result["zip_base64"]))) as archive:
        doc = ezdxf.read(io.StringIO(archive.read("sheet-1.dxf").decode()))
        pdf = PdfReader(io.BytesIO(archive.read("drawings.pdf")))
    assert len(pdf.pages) == len(saved) == 1
    assert (float(pdf.pages[0].mediabox.width), float(pdf.pages[0].mediabox.height)) == (
        inches[0] * 72, inches[1] * 72,
    )
    lines = list(doc.modelspace().query('LINE[layer=="BORDER"]'))
    assert len(lines) == 19
    assert len(doc.modelspace().query('ARC[layer=="BORDER"]')) == 16
    assert any(tuple(line.dxf.start) == (*[v * 24 for v in top_line[0]], 0)
               and tuple(line.dxf.end) == (*[v * 24 for v in top_line[1]], 0) for line in lines)
    texts = {entity.dxf.text: entity for entity in doc.modelspace().query('TEXT[layer=="TITLE"]')}
    assert tuple(texts["12/03/26"].dxf.align_point) == pytest.approx((date_x * 24, -4.3573 * 24, 0))
    assert texts["12/03/26"].dxf.height == pytest.approx(.14 * 24)
    assert texts["TINGEY RESIDENCE"].dxf.style == TITLE_STYLE
    assert texts["TINGEY RESIDENCE"].dxf.height == pytest.approx(.15 * 24)
    assert [text for text in texts if text in revisions] == revisions[-16:]
    for n, text in enumerate(revisions[-16:]):
        assert tuple(texts[text].dxf.align_point) == pytest.approx((date_x * 24, (4.8594 - .1875 * n) * 24, 0))
    logo = bbox.extents(doc.blocks["LOGO"])
    assert ((logo.extmin.x + logo.extmax.x) / 48, (logo.extmin.y + logo.extmax.y) / 48) == pytest.approx((date_x - .125, 0))
    assert logo.size.x / 24 == pytest.approx(.4375)
    assert logo.size.y / 24 <= 2.375
    # The room extends beyond the paper: it must not move or shrink the PDF view.
    assert doc.header["$EXTMAX"][0] > inches[0] * 12
    assert all(insert.dxf.xscale == insert.dxf.yscale == 1 for insert in doc.modelspace().query("INSERT"))


def _toe_kick_detail():
    return {
        "kind": "toe_kick", "title": "Toe Kick Detail", "subtitle": '4" TOE KICK - 3" SETBACK',
        "window": {"minX": 18, "minY": 0, "maxX": 26.3125, "maxY": 9},
        "parts": [
            {"loop": _rectangle(20.25, 0, 21, 4), "fill": "grey"},
            {"loop": _rectangle(0, 4, 24, 34.5), "fill": "none"},
            {"loop": _rectangle(0, 4, 24, 4.75), "fill": "none"},
            {"loop": _rectangle(24.0625, 4.125, 24.8125, 34.5), "fill": "none"},
        ],
        "lines": [{"start": [18, 0], "end": [26.3125, 0]}],
        "labels": [
            {"text": "TOE KICK", "at": [19.25, 2], "align": "right", "target": [20.625, 2.5]},
            {"text": "CABINET BOTTOM", "at": [21.5, 6.5], "align": "right", "target": [22, 4.375]},
            {"text": "CABINET DOOR", "at": [25.3125, 7], "align": "left", "target": [24.4375, 6.5]},
        ],
        "dims": [
            {"p1": [21, 4], "p2": [24, 4], "angle": 0, "at": 3.25, "text": '3"'},
            {"p1": [24, 0], "p2": [24, 4], "angle": 90, "at": 25.5625, "text": '4"'},
        ],
    }


@pytest.mark.parametrize("count, subtitle, expected_height", [
    (0, '4" TOE KICK - 3" SETBACK', 2),
    (1, '4" TOE KICK - 3" SETBACK', 2.9375),
    (2, '4" TOE KICK - 3" SETBACK', 2.9375),
    (1, "", 2.6875),
])
def test_detail_header_sizes_include_each_drawing_and_caption_dt1(count, subtitle, expected_height):
    detail = PayloadDetail(**{**_toe_kick_detail(), "subtitle": subtitle})
    spec = PayloadSheet(**SHEET, spec={**FULL_SPEC, "details": [detail] * count}).spec
    box_width, box_height = spec_box_size(spec, 24)
    width, height = detail_size(detail)
    assert spec_header_size(spec, 24) == pytest.approx((
        box_width + count * (0.5 + width) * 24, expected_height * 24,
    ))
    if count:
        assert height == pytest.approx(expected_height)
        font = fonts.make_font(TEXT_FONT, 3 / 32)
        text_left = min(0, .3125 - font.text_width("TOE KICK"),
                        .875 - font.text_width("CABINET BOTTOM"))
        text_right = max(2.078125, 1.828125 + font.text_width("CABINET DOOR"))
        assert width == pytest.approx(max(
            text_right - text_left,
            fonts.make_font(TITLE_FONT, 1 / 4).text_width(detail.title),
            fonts.make_font(TEXT_FONT, 1 / 8).text_width(subtitle),
        ))
    else:
        assert spec_header_size(spec, 24) == (box_width, box_height)


@pytest.mark.parametrize("case", ["size", "subtitle", "title"])
def test_flagged_detail_reserves_space_and_draws_red_verify_below_its_captions_dt4_2_1(case):
    fixture = _toe_kick_detail()
    if case == "title":
        fixture["subtitle"] = ""
    width, height = detail_size(PayloadDetail(**fixture))
    detail = PayloadDetail(**fixture, verify=True)
    assert detail_size(detail) == pytest.approx((width, height + 0.375))
    if case == "size":
        return
    scale = 24
    sheet = PayloadSheet(**SHEET, spec={**FULL_SPEC, "details": [detail]})
    msp = make_sheet_doc([], sheet, scale).modelspace()
    marker, = [e for e in msp.query("TEXT") if e.dxf.text == "VERIFY"]
    assert marker.dxf.layer == "SPEC" and marker.dxf.color == 1
    assert marker.dxf.style == TEXT_STYLE and marker.dxf.height == 6
    alignment, at, _ = marker.get_placement()
    assert alignment == TextEntityAlignment.CENTER
    caption, = [e for e in msp.query("TEXT")
                if e.dxf.text == (detail.subtitle or detail.title)]
    _, caption_at, _ = caption.get_placement()
    assert tuple(at)[:2] == pytest.approx((caption_at.x, caption_at.y - 9))


def test_detail_draws_clipped_parts_fill_leaders_and_section_dimensions_dt1():
    detail = _toe_kick_detail()
    sheet = PayloadSheet(**SHEET, spec={**FULL_SPEC, "details": [detail]})
    doc = make_sheet_doc([], sheet, 24)
    msp = doc.modelspace()
    hatch, = msp.query('HATCH[layer=="SPEC"]')
    assert hatch.dxf.color == 9 and hatch.dxf.solid_fill == 1
    labels = {e.dxf.text: e for e in msp.query('TEXT[layer=="SPEC"]')
              if e.dxf.text in {label["text"] for label in detail["labels"]}}
    assert len(labels) == 3
    # Use the label's section position to recover the window transform.
    _, at, _ = labels["TOE KICK"].get_placement()
    window_left, window_top = at.x - 1.25 * 6, at.y + 7 * 6

    def point(x, y):
        return window_left + (x - 18) * 6, window_top + (y - 9) * 6

    polylines = list(msp.query('LWPOLYLINE[layer=="SPEC"]'))[1:]
    leaders = [e for e in polylines if any(p[2] != 0 for p in e.get_points("xyb"))]
    assert len(leaders) == 3
    for label, leader in zip(detail["labels"], leaders):
        text = labels[label["text"]]
        align, at, _ = text.get_placement()
        assert align == (TextEntityAlignment.MIDDLE_RIGHT if label["align"] == "right"
                         else TextEntityAlignment.MIDDLE_LEFT)
        assert text.dxf.style == TEXT_STYLE and text.dxf.height == 3 / 32 * 24
        assert tuple(at)[:2] == pytest.approx(point(*label["at"]))
        vertices = leader.get_points("xyb")
        assert vertices[0][2] == .3
        assert tuple(vertices[1][:2]) == pytest.approx(point(*label["target"]))
        text_width = fonts.make_font(TEXT_FONT, 3 / 32).text_width(label["text"]) * 24
        text_left = at.x - text_width if label["align"] == "right" else at.x
        start_x = text_left - .75 if label["target"][0] < label["at"][0] else text_left + text_width + .75
        assert tuple(vertices[0][:2]) == pytest.approx((start_x, at.y))
    outlines = [e for e in polylines if e not in leaders]
    assert all(list(msp).index(hatch) < list(msp).index(e) for e in outlines)
    segments = []
    for entity in outlines:
        points = list(entity.get_points("xy"))
        segments.extend(zip(points, points[1:] + (points[:1] if entity.closed else [])))
    assert not any(abs(a[0] - window_left) < 1e-6 and abs(b[0] - window_left) < 1e-6
                   or abs(a[1] - window_top) < 1e-6 and abs(b[1] - window_top) < 1e-6
                   for a, b in segments)
    for start, end in [((24, 4), (24, 9)), ((18, 4), (24, 4))]:
        assert any(a == pytest.approx(point(*start)) and b == pytest.approx(point(*end))
                   or b == pytest.approx(point(*start)) and a == pytest.approx(point(*end))
                   for a, b in segments)
    assert any(tuple(line.dxf.start)[:2] == pytest.approx(point(18, 0))
               and tuple(line.dxf.end)[:2] == pytest.approx(point(26.3125, 0))
               for line in msp.query('LINE[layer=="SPEC"]'))
    dimensions = list(msp.query('DIMENSION[layer=="SPEC"]'))
    assert len(dimensions) == 2
    for entity, dim in zip(dimensions, detail["dims"]):
        assert entity.dxf.text == "<>" and entity.dxf.dimstyle == "FF"
        assert entity.override().get("dimlfac") == pytest.approx(1 / 6)
        assert entity.override().get("dimtih") == entity.override().get("dimtoh") == 1
        text, = doc.blocks[entity.dxf.geometry].query("MTEXT")
        assert text.text == dim["text"]
        assert entity.dxf.angle == dim["angle"]
        base = (dim["p1"][0], dim["at"]) if dim["angle"] == 0 else (dim["at"], dim["p1"][1])
        assert tuple(entity.dxf.defpoint)[:2] == pytest.approx(point(*base))
    caption, = [e for e in msp.query('TEXT[layer=="TITLE"]') if e.dxf.text == detail["title"]]
    assert caption.dxf.style == TITLE_STYLE
    subtitle, = [e for e in msp.query('TEXT[layer=="SPEC"]') if e.dxf.text == detail["subtitle"]]
    assert subtitle.dxf.height == 1 / 8 * 24


@pytest.mark.parametrize("unknown_at", [None, (22, 2)], ids=["omitted", "unknown"])
def test_detail_marks_unknown_shapes_at_the_section_point_dt2(unknown_at):
    detail = _toe_kick_detail()
    baseline_size = detail_size(PayloadDetail(**detail))
    if unknown_at is not None:
        detail["unknownAt"] = unknown_at
    sheet = PayloadSheet(**SHEET, spec={**FULL_SPEC, "details": [detail]})
    assert detail_size(sheet.spec.details[0]) == baseline_size
    msp = make_sheet_doc([], sheet, 24).modelspace()
    markers = [e for e in msp.query("TEXT") if e.dxf.text == "?"]
    if unknown_at is None:
        assert sheet.spec.details[0].unknownAt is None
        assert not markers
    else:
        marker, = markers
        assert marker.dxf.layer == "SPEC" and marker.dxf.color == 1
        assert marker.dxf.style == TEXT_STYLE and marker.dxf.height == 4.5
        alignment, at, _ = marker.get_placement()
        assert alignment == TextEntityAlignment.MIDDLE_CENTER
        label, = [e for e in msp.query('TEXT[layer=="SPEC"]') if e.dxf.text == "TOE KICK"]
        _, label_at, _ = label.get_placement()
        assert tuple(at)[:2] == pytest.approx((label_at.x + (22 - 19.25) * 6, label_at.y))


def test_detail_label_leads_from_below_the_text_centre_dt1_1():
    detail = _toe_kick_detail()
    detail["labels"][1]["leader"] = "below"
    sheet = PayloadSheet(**SHEET, spec={**FULL_SPEC, "details": [detail]})
    doc = make_sheet_doc([], sheet, 24)
    msp = doc.modelspace()
    labels = {e.dxf.text: e for e in msp.query('TEXT[layer=="SPEC"]')
              if e.dxf.text in {label["text"] for label in detail["labels"]}}
    leaders = [e for e in msp.query('LWPOLYLINE[layer=="SPEC"]')
               if any(p[2] != 0 for p in e.get_points("xyb")) and not e.closed]
    assert len(leaders) == 3
    for label, leader in zip(detail["labels"], leaders):
        text = labels[label["text"]]
        _, at, _ = text.get_placement()
        text_width = fonts.make_font(TEXT_FONT, 3 / 32).text_width(label["text"]) * 24
        if label["text"] == "CABINET BOTTOM":
            start = (at.x - text_width / 2, at.y - (3 / 64 + 1 / 32) * 24)
        else:
            text_left = at.x - text_width if label["align"] == "right" else at.x
            start_x = text_left - .75 if label["target"][0] < label["at"][0] else text_left + text_width + .75
            start = (start_x, at.y)
        target = (at.x + (label["target"][0] - label["at"][0]) * 6,
                  at.y + (label["target"][1] - label["at"][1]) * 6)
        vertices = leader.get_points("xyb")
        assert len(vertices) == 2
        assert vertices[0] == pytest.approx((*start, .3))
        assert vertices[1] == pytest.approx((*target, 0))


def test_detail_label_leads_from_above_the_text_over_the_target_dt1_3_1():
    detail = _toe_kick_detail()
    label = {**detail["labels"][1], "at": [23, 2], "leader": "above"}
    detail["labels"] = [label]
    sheet = PayloadSheet(**SHEET, spec={**FULL_SPEC, "details": [detail]})
    msp = make_sheet_doc([], sheet, 24).modelspace()
    text, = [e for e in msp.query('TEXT[layer=="SPEC"]') if e.dxf.text == label["text"]]
    _, at, _ = text.get_placement()
    target = (at.x + (label["target"][0] - label["at"][0]) * 6,
              at.y + (label["target"][1] - label["at"][1]) * 6)
    leader, = [e for e in msp.query('LWPOLYLINE[layer=="SPEC"]')
               if any(p[2] != 0 for p in e.get_points("xyb")) and not e.closed]
    vertices = leader.get_points("xyb")
    assert len(vertices) == 2
    assert vertices[0] == pytest.approx((target[0], at.y + (3 / 64 + 1 / 32) * 24, .3))
    assert vertices[1] == pytest.approx((*target, 0))


def test_room_title_is_centred_over_the_box_beside_details_dt1():
    sheet = PayloadSheet(**SHEET, spec={**FULL_SPEC, "details": [{**_toe_kick_detail(), "subtitle": "TBD"}]})
    doc = make_sheet_doc([], sheet, 24, room_name="Kitchen")
    layout = layout_room_block([], (-420, 276), 793.5, 24,
                               spec_size=spec_box_size(sheet.spec, 24),
                               details=[tuple(value * 24 for value in detail_size(sheet.spec.details[0]))])
    title, = [e for e in doc.modelspace().query('TEXT[layer=="TITLE"]') if e.dxf.text == "KITCHEN"]
    alignment, anchor, _ = title.get_placement()
    assert alignment == TextEntityAlignment.CENTER
    assert anchor.x == pytest.approx(layout.spec_origin[0] + spec_box_size(sheet.spec, 24)[0] / 2)
    subtitle, = [e for e in doc.modelspace().query('TEXT[layer=="SPEC"]')
                 if e.dxf.text == "TBD" and e.dxf.height == 1 / 8 * 24]
    assert subtitle.dxf.color == 1


def test_detail_payload_rejects_open_parts_invalid_windows_and_limits_dt1():
    detail = _toe_kick_detail()
    invalid = [
        {**detail, "parts": [{"loop": {**_rectangle(0, 0, 1, 1), "closed": False}, "fill": "grey"}]},
        *[{**detail, "window": {**detail["window"], key: value}} for key, value in
          [("maxX", 18), ("maxX", 17), ("maxY", 0), ("maxY", -1)]],
        *[{**detail, "unknownAt": at} for at in [(30, 2), (17, 2), (22, -1), (22, 10)]],
        {**detail, "kind": "unknown"},
        {**detail, "title": ""}, {**detail, "title": "X" * 41},
        {**detail, "subtitle": "X" * 61},
        *[{**detail, key: detail[key][:1] * (limit + 1)}
          for key, limit in [("parts", 24), ("lines", 8), ("labels", 8), ("dims", 6)]],
        {**detail, "parts": [{**detail["parts"][0], "fill": "black"}]},
        *[{**detail, key: [{**detail[key][0], "text": text}]} for key, text in
          [("labels", ""), ("labels", "X" * 25), ("dims", ""), ("dims", "X" * 17)]],
        {**detail, "labels": [{**detail["labels"][0], "align": "center"}]},
        {**detail, "dims": [{**detail["dims"][0], "angle": 45}]},
        {**detail, "unknown": True},
        {**detail, "window": {**detail["window"], "unknown": True}},
        *[{**detail, key: [{**detail[key][0], "unknown": True}]}
          for key in ("parts", "lines", "labels", "dims")],
    ]
    for value in invalid:
        with pytest.raises(ValidationError):
            PayloadDetail(**value)
    for at in (None, (18, 0), (18, 9), (26.3125, 0), (26.3125, 9)):
        assert PayloadDetail(**{**detail, "unknownAt": at}).unknownAt == at
    with pytest.raises(ValidationError):
        PayloadSheet(**SHEET, spec={**FULL_SPEC, "details": [detail] * 13})


@pytest.mark.parametrize("count, expected", [
    (1, [(1,)]),
    (3, [(3,), (2, 1), (1, 1, 1)]),
    (4, [(4,), (2, 2), (1, 1, 1, 1)]),
    (5, [(5,), (2, 2, 1), (3, 2), (1, 1, 1, 1, 1)]),
])
def test_detail_groups_offer_ordered_deduplicated_shapes_dt1_2(count, expected):
    assert detail_group_shapes(count) == expected


def test_detail_rows_are_centred_with_horizontal_and_vertical_gaps_dt1_2():
    assert detail_group_size([(2.6, 2.9375)] * 3, (2, 1)) == pytest.approx((5.7, 6.25))


def _detail_room_items(sizes):
    scale = 24
    return [BlockItem(str(index), "plan" if len(sizes) > 1 and index == 0 else "elevation",
                      str(index), (0, 0), (width * scale, height * scale),
                      frozenset((col, row) for col in range(round(width / .25))
                                for row in range(round(height / .25))))
            for index, (width, height) in enumerate(sizes)]


@pytest.mark.parametrize("room_height, detail_height, place", [(24, 2.9375, "right"), (4, 3.5, "tucked")])
def test_details_stay_near_the_box_within_five_percent_of_the_smallest_block_dt1_3(
    room_height, detail_height, place,
):
    scale = 24
    items = _detail_room_items([(20, 1), (6, 4), (20, room_height)])
    box = (5.5 * scale, 2 * scale)
    details = [(2.6 * scale, detail_height * scale)]
    rows = ((0,), (1,), (2,))
    plain = layout_room_block(items, (0, 0), 793.5, scale, box, Arrangement(rows))
    tucked = layout_room_block(items, (0, 0), 793.5, scale, box,
                               Arrangement(rows, details=(
                                   DetailGroup("tucked", 1, (1,), 6.5 * scale, 4.5 * scale),)),
                               details=details)
    right = layout_room_block(items, (0, 0), 793.5, scale, box,
                              Arrangement(rows, details=(DetailGroup("right", 1, (1,)),)),
                              details=details)
    assert (tucked.width, tucked.height) == (plain.width, plain.height)
    assert (right.width * right.height <= tucked.width * tucked.height * 1.05) == (place == "right")
    groups = choose_detail_groups(items, 793.5, scale, box, details, Arrangement(rows))
    assert tuple(group.place for group in groups) == (place,)


@pytest.mark.parametrize("detail_height, title_width, detail_top, elevation_top, block_height", [
    (2.9375, 0, 0, -3.4375, 11.6875),
    (1.5, 0, -0.40625, -2.90625, 11.15625),
    (2.25, 0, -0.15625, -2.90625, 11.15625),
    (2.9375, 6, -0.40625, -3.84375, 12.09375),
])
def test_side_details_rise_within_the_title_band_when_the_title_fits_the_box_dt1_4(
    detail_height, title_width, detail_top, elevation_top, block_height,
):
    scale = 24
    item, = _detail_room_items([(20, 8)])
    box = (5.5 * scale, 2 * scale)
    layout = layout_room_block(
        [item], (0, 0), 793.5, scale, box,
        Arrangement(((0,),), details=(DetailGroup("right", 1, (1,)),)),
        details=[(2.6 * scale, detail_height * scale)], title_width=title_width * scale,
    )
    assert layout.details[0] == pytest.approx((layout.spec_origin[0] + box[0] + .5 * scale,
                                              detail_top * scale))
    assert layout.inserts[item.name][1] + item.high[1] == pytest.approx(elevation_top * scale)
    assert layout.height / scale == pytest.approx(block_height)


def test_tucked_details_can_start_in_the_title_band_beside_the_box_dt1_4():
    scale = 24
    items = _detail_room_items([(20, 8)])
    box = (5.5 * scale, 2 * scale)
    layout = layout_room_block(items, (0, 0), 793.5, scale, box, Arrangement(((0,),)))
    occupied = _detail_occupied_rows(items, layout, box, (0, 0), scale, title_width=0)
    x, y = _tucked_detail_spot((2.6 * scale, 2.4 * scale), layout, box, occupied, [], (0, 0), scale)
    assert y == 0
    assert x >= layout.spec_origin[0] + box[0] + .5 * scale


@pytest.mark.parametrize("places, detail_width, box_x, detail_xs, block_width, view_x", [
    (("right",), 2.6, 7.25, (13.25,), 20, 0),
    (("right",), 7.5, 6.5, (12.5,), 20, 0),
    (("left",), 7.5, 8, (0,), 20, 0),
    (("left", "right"), 7.5, 8, (0, 14), 21.5, .75),
])
def test_box_and_side_details_slide_the_least_distance_into_the_views_dt1_5(
    places, detail_width, box_x, detail_xs, block_width, view_x,
):
    scale = 24
    items = _detail_room_items([(20, 8)])
    box = (5.5 * scale, 2 * scale)
    arrangement = Arrangement(((0,),), details=tuple(DetailGroup(place, 1, (1,)) for place in places))
    layout = layout_room_block(items, (0, 0), 793.5, scale, box, arrangement,
                               details=[(detail_width * scale, 1.5 * scale)] * len(places))
    assert layout.spec_origin[0] / scale == pytest.approx(box_x)
    assert [x / scale for x, _ in layout.details] == pytest.approx(detail_xs)
    assert layout.width / scale == pytest.approx(block_width)
    assert layout.inserts["0"][0] / scale == pytest.approx(view_x)
    assert layout.title_anchor[0] / scale == pytest.approx(box_x + 2.75)


def test_side_groups_that_fit_after_sliding_are_valid_choices_dt1_5():
    scale = 24
    items = _detail_room_items([(20, 8)])
    box = (5.5 * scale, 2 * scale)
    details = [(7.5 * scale, 1.5 * scale)]
    arrangement = Arrangement(((0,),))
    groups = choose_detail_groups(items, 793.5, scale, box, details, arrangement)
    assert len(groups) == 1
    assert groups[0].place in ("right", "left")
    layout = layout_room_block(items, (0, 0), 793.5, scale, box,
                               Arrangement(arrangement.rows, details=groups), details=details)
    assert layout.width / scale == pytest.approx(20)


def test_spreading_centres_the_box_when_its_side_unit_fits_the_widened_views_dt1_5():
    scale = 24
    # Three views give the 20-inch tight row two inches of spread capacity.
    items = _detail_room_items([(6, 8), (6, 8), (7, 8)])
    box = (5.5 * scale, 2 * scale)
    details = [(7.5 * scale, 1.5 * scale)]
    arrangement = Arrangement(((0, 1, 2),), details=(DetailGroup("right", 1, (1,)),))
    tight = layout_room_block(items, (0, 0), 793.5, scale, box, arrangement, details=details)
    spread = layout_room_block(items, (0, 0), 793.5, scale, box, arrangement,
                               spread_width=22 * scale, details=details)
    assert tight.width / scale == pytest.approx(20)
    assert spread.width / scale == pytest.approx(22)
    view_right = spread.inserts["2"][0] + items[2].high[0]
    assert view_right / scale == pytest.approx(22)
    assert spread.spec_origin[0] / scale == pytest.approx(8.25)
    assert spread.details[0][0] / scale == pytest.approx(14.25)
    assert (spread.details[0][0] + details[0][0]) / scale == pytest.approx(21.75)
    assert spread.title_anchor[0] == pytest.approx(spread.spec_origin[0] + box[0] / 2)


@pytest.mark.parametrize("sizes, count, box_x", [
    ([(20, 8)], 1, 7.25),
    ([(7, 5), (9, 8)], 1, .4),
    ([(6, 5), (11, 8)], 1, 2.4),
    ([(30, 8)], 3, 12.25),
    ([(16, 8)], 2, 4.3),
    ([(12, 6), (20, 8)], 3, 5.2),
])
def test_details_choose_side_groups_and_centre_the_title_on_the_box_dt1_2_dt1_5(sizes, count, box_x):
    scale = 24
    items = _detail_room_items(sizes)
    box = (5.5 * scale, 2 * scale)
    details = [(2.6 * scale, 2.9375 * scale)] * count
    arrangement = Arrangement(tuple((index,) for index in range(len(items))))
    # Measure options and replay their stored choice at a translated drawing origin.
    options = room_block_options(items, scale, box, details=details)
    chosen, measured = next(option for option in options if option[0].rows == arrangement.rows
                            and option[0].spec == "above")
    assert tuple(group.place for group in chosen.details) == ("right",)
    assert tuple(group.rows for group in chosen.details) == ((count,),)
    layout = layout_room_block(items, (0, 0), 793.5, scale, box, chosen, details=details)
    automatic = layout_room_block(items, (0, 0), 793.5, scale, box, arrangement, details=details)
    assert automatic == layout
    translated = layout_room_block(items, (-420, 276), 793.5, scale, box, chosen, details=details)
    assert (layout.width / scale, layout.height / scale) == pytest.approx(measured)
    for origin, at in zip(layout.details, translated.details):
        assert at == pytest.approx((origin[0] - 420, origin[1] + 276))
    plain = layout_room_block(items, (0, 0), 793.5, scale, box, arrangement)
    assert layout.spec_origin == pytest.approx((box_x * scale, plain.spec_origin[1]))
    assert layout.title_anchor[0] == pytest.approx((box_x + 2.75) * scale)
    assert layout.width == plain.width
    assert layout.details[0] == pytest.approx((layout.spec_origin[0] + box[0] + .5 * scale, 0))
    assert layout.inserts[items[0].name][1] + items[0].high[1] == pytest.approx(
        layout.spec_origin[1] - (2 + .53125 + .5) * scale)


def test_drawing_centres_the_room_title_on_the_box_with_a_detail_to_its_right_dt1_2():
    sheet = PayloadSheet(**SHEET, spec={**FULL_SPEC, "details": [_toe_kick_detail()]})
    item, = _detail_room_items([(20, 8)])
    view = create_dxf_document()
    view.modelspace().add_line((0, 0), item.high)
    doc = make_sheet_doc([(item, view)], sheet, 24, room_name="Kitchen")
    texts = list(doc.modelspace().query('TEXT[layer=="TITLE"]'))
    title, = [text for text in texts if text.dxf.text == "KITCHEN"]
    caption, = [text for text in texts if text.dxf.text == "Toe Kick Detail"]
    align, anchor, _ = title.get_placement()
    assert align == TextEntityAlignment.CENTER
    assert anchor.x == pytest.approx(-420 + 10 * 24)
    _, caption_at, _ = caption.get_placement()
    assert caption_at.x > anchor.x + spec_box_size(sheet.spec, 24)[0] / 2


def test_spreading_recentres_the_box_and_keeps_side_groups_half_an_inch_away_dt1_2():
    items = _detail_room_items([(7, 8), (7, 8)])
    box = (132, 48)
    for place in ("right", "left", "wide_right", "wide_left"):
        count = 3 if place.startswith("wide_") else 1
        details = [(2.6 * 24, 2.9375 * 24)] * count
        arrangement = Arrangement(((0, 1),), details=(DetailGroup(place, count, (count,)),))
        tight = layout_room_block(items, (0, 0), 793.5, 24, box, arrangement, details=details)
        capacity = loosen_room(items, 24, box, arrangement) * 24
        spread = layout_room_block(items, (0, 0), 793.5, 24, box, arrangement,
                                   spread_width=tight.width + capacity, details=details)
        assert tight.width < spread.width <= tight.width + capacity
        view_left = spread.inserts["0"][0]
        view_right = spread.inserts["1"][0] + items[1].high[0]
        assert spread.spec_origin[0] + box[0] / 2 == pytest.approx((view_left + view_right) / 2)
        assert spread.title_anchor[0] == pytest.approx((view_left + view_right) / 2)
        if place.endswith("right"):
            assert spread.details[0][0] - spread.spec_origin[0] - box[0] == pytest.approx(12)
        else:
            group_width, _ = detail_group_size(details, (count,), 24)
            assert spread.spec_origin[0] - spread.details[0][0] - group_width == pytest.approx(12)


def test_side_groups_may_stack_rows_beside_the_box_to_stay_within_the_views_dt1_6():
    scale = 24
    items = _detail_room_items([(15, 16)])
    box = (5.5 * scale, 2 * scale)
    details = [(2.6 * scale, 2 * scale)] * 4
    arrangement = Arrangement(((0,),))
    groups = choose_detail_groups(items, 793.5, scale, box, details, arrangement)
    assert [(group.place, group.rows) for group in groups] == [("right", (2, 2))]
    layout = layout_room_block(items, (0, 0), 793.5, scale, box,
                               Arrangement(arrangement.rows, details=groups), details=details)
    assert layout.width / scale == pytest.approx(15)
    assert layout.spec_origin[0] / scale == pytest.approx(3.3)
    assert layout.height / scale == pytest.approx(19.15625 + 1.96875)
