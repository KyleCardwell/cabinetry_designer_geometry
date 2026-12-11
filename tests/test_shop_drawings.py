"""Letter shop drawing pagination, copies and request validation (SR2)."""

import base64
import io
import json
import subprocess
import sys

import pytest
from pydantic import ValidationError
from pypdf import PdfReader

from src.drawing import shop_drawings
from src.drawing.bundle import draw_shop
from src.drawing.models import DrawingPayload
from src.drawing.shop_drawings import paginate
from tests.test_drawing_frame import ELEVATIONS, PLAN
from tests.test_sheet import SHEET


SHOP = {"job": "JOB", "room": "KITCHEN", "revision": "REV A", "copies": [None, "SHOP COPY"]}


@pytest.mark.parametrize("sizes, expected", [[
    [(15, 6.625)], [(0, 1, .70, True, ((0,),))],
], [
    [(4, 3.625)], [(0, 1, 1.5, True, ((0,),))],
], [
    [(10, 5.625), (8, 5.625)], [(0, 2, .80, False, ((0,), (1,)))],
], [
    [(12, 5.625)] * 3,
    [(i, i + 1, .875, True, ((0,),)) for i in range(3)],
], [
    [(8, 4.625)] * 3,
    [(0, 2, 1.0, False, ((0,), (1,))), (2, 3, 1.3125, True, ((0,),))],
], [
    [(8, 4.625), (24, 6.625)],
    [(0, 1, 1.3125, True, ((0,),)), (1, 2, .4375, True, ((0,),))],
], [
    [(9, 6), *[(8, 4.625)] * 3],
    [(0, 2, .8889, False, ((0,), (1,))), (2, 4, 1.0, False, ((0,), (1,)))],
]])
def test_packs_consecutive_views_at_the_best_letter_page_factor_sr2(sizes, expected):
    actual = paginate(sizes)
    assert len(actual) == len(expected)
    for (start, end, fit), (a, b, factor, landscape, rows) in zip(actual, expected):
        assert (start, end, fit.landscape, fit.rows) == (a, b, landscape, rows)
        assert fit.factor == pytest.approx(factor, abs=.00005)


def test_renders_full_copy_sets_with_footers_and_visible_part_numbers_sr2(monkeypatch):
    elevations = [{**e, "partNumbers": [{
        "key": f"p{i}", "text": f"P{i}", "x": 24, "z": 24, "width": 12, "height": 6,
    }]} for i, e in enumerate(ELEVATIONS["elevations"][:2], start=1)]
    payload = {**ELEVATIONS, "elevations": elevations, "plan": PLAN, "shopDrawings": SHOP}
    rendered = []
    original = shop_drawings.render_pages

    def render(pages):
        rendered.extend(pages)
        return original(pages)

    monkeypatch.setattr(shop_drawings, "render_pages", render)
    result = draw_shop(payload)
    reader = PdfReader(io.BytesIO(base64.b64decode(result["pdf_base64"])))
    count = result["pages"]
    assert len(reader.pages) == 2 * count
    assert count > 0 and result["notes"] == []
    assert all(rendered[i].doc is rendered[count + i].doc for i in range(count))
    assert 'JOB · KITCHEN · SHOP COPY · REV A' in reader.pages[count].extract_text()
    assert f'Page 1 of {count}' in reader.pages[count].extract_text()
    assert 'JOB · KITCHEN · REV A' in reader.pages[0].extract_text()
    assert all('SCALE' not in page.extract_text() for page in reader.pages)
    props = reader.trailer['/Root']['/OCProperties']
    assert props['/OCGs'][0].get_object()['/Name'] == 'Part numbers'
    assert list(props['/D']['/ON']) == list(props['/OCGs'])
    assert [(p.width, p.height, p.scale) for p in rendered[:count]] == [
        (p.width, p.height, p.scale) for p in rendered[count:]]
    titles = [e.dxf.text for p in rendered[:count] for e in p.doc.modelspace().query('TEXT[layer=="TITLE"]')]
    assert titles == [e['title'] for e in elevations]
    assert draw_shop(payload) == result


def test_reports_under_floor_views_once_and_omits_single_elevation_title_sr2(monkeypatch):
    payload = {**ELEVATIONS, "plan": None, "elevations": [{
        **ELEVATIONS['elevations'][0], "length": 1000,
    }], "shopDrawings": SHOP}
    pages = []
    monkeypatch.setattr(shop_drawings, 'render_pages', lambda rendered: pages.extend(rendered) or b'PDF')
    result = draw_shop(payload)
    assert result['pages'] == 1 and len(pages) == 2
    assert result['notes'] == [{
        'kind': 'underFloor', 'view': payload['elevations'][0]['title'],
        'percent': round(24 / pages[0].scale * 100),
    }]
    assert result['notes'][0]['percent'] < 70
    assert not list(pages[0].doc.modelspace().query('TEXT[layer=="TITLE"]'))


def test_requires_shop_settings_and_validates_limits_and_sheet_exclusion_sr2():
    with pytest.raises(ValueError, match='shopDrawings is required'):
        draw_shop(ELEVATIONS)
    for value in [
        {**SHOP, 'copies': []}, {**SHOP, 'copies': ['A'] * 6},
        {**SHOP, 'copies': ['A' * 21]}, {**SHOP, 'job': 'A' * 81},
        {**SHOP, 'room': 'A' * 81}, {**SHOP, 'revision': 'A' * 121},
        {**SHOP, 'unknown': True},
    ]:
        with pytest.raises(ValidationError):
            DrawingPayload.model_validate({**ELEVATIONS, 'shopDrawings': value})
    with pytest.raises(ValidationError, match='shopDrawings and sheet'):
        DrawingPayload.model_validate({**ELEVATIONS, 'shopDrawings': SHOP, 'sheet': SHEET})
    invalid = subprocess.run([sys.executable, '-m', 'src', 'draw_shop'],
                             input=json.dumps({**ELEVATIONS, 'shopDrawings': {}}),
                             capture_output=True, text=True)
    assert invalid.returncode == 2
    assert json.loads(invalid.stderr)['error'] == 'Invalid drawing payload'
    valid = subprocess.run([sys.executable, '-m', 'src', 'draw_shop'],
                           input=json.dumps({**ELEVATIONS, 'elevations': ELEVATIONS['elevations'][:1],
                                             'shopDrawings': {**SHOP, 'copies': [None]}}),
                           capture_output=True, text=True)
    assert valid.returncode == 0, valid.stderr
    assert base64.b64decode(json.loads(valid.stdout)['pdf_base64']).startswith(b'%PDF-')
