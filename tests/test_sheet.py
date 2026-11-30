"""Sheet layout, title-block and bundle contracts (SL1)."""

import base64
import io
import json
from zipfile import ZipFile

import ezdxf
import pytest
from ezdxf.fonts import fonts
from matplotlib.backends.backend_pdf import PdfPages
from pydantic import ValidationError
from pypdf import PdfReader

from src.drawing.bundle import draw
from src.drawing.models import DrawingPayload, PayloadSheet
from src.drawing.pdf import fit_page
from src.drawing.sheet import make_sheet_doc, sheet_scale_label
from src.dxf.writer import TEXT_FONT, TEXT_STYLE, create_dxf_document, doc_to_bytes
from tests.test_drawing_frame import ELEVATIONS, PLAN


SHEET = {"jobTitle": "", "jobAddress": "", "date": "", "page": "", "revisions": []}
PAYLOAD = {**ELEVATIONS, "elevations": ELEVATIONS["elevations"][:1], "plan": PLAN, "sheet": SHEET}


@pytest.mark.parametrize("case", ["border", "placement", "scale", "revisions", "newest revisions"])
def test_sheet_geometry_and_title_values_sl1(case):
    """Hand-checked sheet anchors (SL1)."""
    if case == "scale":
        for scale, label in [(32, '3/8" = 1\''), (20, "1:20")]:
            assert sheet_scale_label(scale) == label
            doc = make_sheet_doc([], PayloadSheet(**SHEET), scale)
            assert label in [e.dxf.text for e in doc.modelspace().query('TEXT[layer=="TITLE"]')]
        return
    if case == "placement":
        views = []
        for name, low, high in [
            ("VIEW_A", (0, 0), (240, 120)),
            ("VIEW_B", (-12, -6), (228, 114)),
            ("VIEW_C", (0, 0), (400, 100)),
        ]:
            view = create_dxf_document()
            view.modelspace().add_line(low, high)
            view.header["$EXTMIN"] = (*low, 0)
            view.header["$EXTMAX"] = (*high, 0)
            views.append((name, view))
        doc = make_sheet_doc(views, PayloadSheet(**SHEET), 24)
        inserts = list(doc.modelspace().query("INSERT"))
        assert [e.dxf.name for e in inserts] == ["VIEW_A", "VIEW_B", "VIEW_C"]
        for entity, expected in zip(inserts, [(-420, 156, 0), (-168, 162, 0), (-420, 56, 0)]):
            assert tuple(entity.dxf.insert) == expected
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
