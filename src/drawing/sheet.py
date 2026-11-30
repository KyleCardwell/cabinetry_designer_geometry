"""Room blocks on a centred Arch D sheet (SL1, SL3)."""

import logging
from dataclasses import dataclass
from typing import Literal

from ezdxf import xref
from ezdxf.document import Drawing
from ezdxf.enums import TextEntityAlignment
from ezdxf.fonts import fonts

from src.dxf.writer import (
    TEXT_FONT, TEXT_STYLE, TITLE_FONT, TITLE_STYLE, create_dxf_document, frame_drawing,
)

from .logo import add_logo
from .models import PayloadSheet


logger = logging.getLogger(__name__)

# Room-block distances in paper inches.
ROOM_TITLE_HEIGHT = 0.375
ROOM_TITLE_BAND = 0.875
VIEW_TITLE_HEIGHT = 0.25
VIEW_TITLE_DROP = 0.5
VIEW_GAP = 0.5
ROW_GAP = 0.75
BLOCK_BOTTOM = 0.25


@dataclass(frozen=True)
class BlockItem:
    """A named view's drawn extents in model inches, without frame padding."""

    name: str
    kind: Literal["plan", "elevation"]
    title: str
    low: tuple[float, float]
    high: tuple[float, float]


@dataclass(frozen=True)
class BlockLayout:
    """View inserts, title baseline centres and total block size in model inches."""

    inserts: dict[str, tuple[float, float]]
    titles: list[tuple[str, tuple[float, float]]]
    width: float
    height: float


def layout_room_block(
    items: list[BlockItem], top_left: tuple[float, float], max_width: float, plot_scale: float,
) -> BlockLayout:
    """Wrap items in order and align each row's elevations on their model floor."""
    block_left, block_top = top_left
    rows: list[list[BlockItem]] = []
    left = block_left
    for item in items:
        width = item.high[0] - item.low[0]
        if not rows or (rows[-1] and left + width > block_left + max_width):
            rows.append([])
            left = block_left
        rows[-1].append(item)
        left += width + VIEW_GAP * plot_scale

    inserts, titles = {}, []
    rightmost = block_left
    row_top = block_top - ROOM_TITLE_BAND * plot_scale
    baseline = row_top
    for row in rows:
        floor = row_top - max(
            item.high[1] - item.low[1] if item.kind == "plan" else item.high[1]
            for item in row
        )
        lowest = floor - max(
            0 if item.kind == "plan" else max(0, -item.low[1]) for item in row
        )
        baseline = lowest - VIEW_TITLE_DROP * plot_scale
        left = block_left
        for item in row:
            width = item.high[0] - item.low[0]
            inserts[item.name] = (
                left - item.low[0], floor - item.low[1] if item.kind == "plan" else floor,
            )
            titles.append((item.title, (left + width / 2, baseline)))
            rightmost = max(rightmost, left + width)
            left += width + VIEW_GAP * plot_scale
        row_top = baseline - ROW_GAP * plot_scale
    return BlockLayout(inserts, titles, rightmost - block_left,
                       block_top - (baseline - BLOCK_BOTTOM * plot_scale))


# Paper inches, copied from the shop's 24 x 36 template; arcs run counter-clockwise.
BORDER_LINES = (
    ((-17.375, 11.75), (17.375, 11.75)),
    ((-17.375, -11.75), (17.375, -11.75)),
    ((-17.75, 11.375), (-17.75, -11.375)),
    ((17.75, 11.375), (17.75, -11.375)),
    ((17.5625, 11.375), (17.5625, 3.75)),
    ((17.375, 11.5625), (16, 11.5625)),
    ((15.8125, 11.375), (15.8125, 3.75)),
    ((16, 3.5625), (17.375, 3.5625)),
    ((16, 3.375), (17.375, 3.375)),
    ((16, -3.375), (17.375, -3.375)),
    ((15.8125, 3.1875), (15.8125, -3.1875)),
    ((17.5625, -3.1875), (17.5625, 3.1875)),
    ((17.5625, -3.75), (17.5625, -11.375)),
    ((17.375, -3.5625), (16, -3.5625)),
    ((15.8125, -3.75), (15.8125, -11.375)),
    ((16, -11.5625), (17.375, -11.5625)),
    *(((15.8125, y), (17.5625, y)) for y in (-9.3125, -10.0625, -10.8125)),
)
BORDER_ARCS = (
    ((-17.375, 11.375), .375, 90, 180),
    ((17.375, 11.375), .375, 0, 90),
    ((17.375, -11.375), .375, 270, 360),
    ((-17.375, -11.375), .375, 180, 270),
    ((17.375, 11.375), .1875, 0, 90),
    ((16, 11.375), .1875, 90, 180),
    ((16, 3.75), .1875, 180, 270),
    ((17.375, 3.75), .1875, 270, 360),
    ((17.375, 3.1875), .1875, 0, 90),
    ((16, 3.1875), .1875, 90, 180),
    ((16, -3.1875), .1875, 180, 270),
    ((17.375, -3.1875), .1875, 270, 360),
    ((17.375, -3.75), .1875, 0, 90),
    ((16, -3.75), .1875, 90, 180),
    ((16, -11.375), .1875, 180, 270),
    ((17.375, -11.375), .1875, 270, 360),
)


def sheet_scale_label(plot_scale: float) -> str:
    """The shop's scale value, without the separate SCALE label."""
    architectural = {12: '1', 16: '3/4', 24: '1/2', 32: '3/8', 48: '1/4'}
    if plot_scale in architectural:
        return f'{architectural[plot_scale]}" = 1\''
    return f"1:{plot_scale:g}"


def _title_text(doc, text, anchor, height, plot_scale, *, slot, rotation=0,
                align=TextEntityAlignment.CENTER):
    if not text:
        return
    width = 1.0
    measured = fonts.make_font(TEXT_FONT, height).text_width(text)
    if measured > slot:
        width = max(0.5, slot / measured)
    entity = doc.modelspace().add_text(text, dxfattribs={
        "layer": "TITLE", "style": TEXT_STYLE, "height": height * plot_scale,
        "rotation": rotation, "width": width,
    })
    entity.set_placement(tuple(value * plot_scale for value in anchor), align=align)


def _draw_template(doc: Drawing, sheet: PayloadSheet, plot_scale: float) -> None:
    msp = doc.modelspace()
    for start, end in BORDER_LINES:
        msp.add_line(tuple(v * plot_scale for v in start), tuple(v * plot_scale for v in end),
                     dxfattribs={"layer": "BORDER"})
    for center, radius, start, end in BORDER_ARCS:
        msp.add_arc(tuple(v * plot_scale for v in center), radius * plot_scale, start, end,
                    dxfattribs={"layer": "BORDER"})

    for text, anchor, height, rotation, slot in (
        ("REVISIONS", (16.6875, 11.25), .3, 0, 1.5),
        ("JOB NAME", (16.125, -6.4375), .3, 90, 5.5),
        ("DATE", (16.6875, -9.5625), .3, 0, 1.5),
        ("SCALE", (16.6875, -10.3125), .3, 0, 1.5),
        ("PAGE NO.", (16.6875, -11.0625), .3, 0, 1.5),
        ("4311 WEST 8480 SOUTH, WEST JORDAN, UT 84088", (17.227, 0), .2, 90, 6.5),
        ("PHONE (801) 280-5005     FAX (801) 280-5353", (17.468, 0), .2, 90, 6.5),
    ):
        _title_text(doc, text, anchor, height, plot_scale, rotation=rotation, slot=slot)
    for text, x, height in ((sheet.jobTitle, 16.5625, .35), (sheet.jobAddress, 17.023, .1875)):
        _title_text(doc, text, (x, -6.4375), height, plot_scale, rotation=90,
                    align=TextEntityAlignment.TOP_CENTER, slot=5.5)
    for text, y in ((sheet.date, -9.929), (sheet_scale_label(plot_scale), -10.683),
                    (sheet.page, -11.437)):
        _title_text(doc, text, (16.6875, y), .3, plot_scale, slot=1.5)
    for n, text in enumerate(sheet.revisions[-20:]):
        _title_text(doc, text, (16.6875, 10.875 - .375 * n), .3, plot_scale, slot=1.5)


def _room_block_title(doc, text, anchor, height, plot_scale, *, align):
    if not text:
        return
    msp = doc.modelspace()
    msp.add_text(text, dxfattribs={
        "layer": "TITLE", "style": TITLE_STYLE, "height": height * plot_scale,
    }).set_placement(anchor, align=align)
    width = fonts.make_font(TITLE_FONT, height).text_width(text) * plot_scale
    left = anchor[0] - width / 2 if align == TextEntityAlignment.CENTER else anchor[0]
    y = anchor[1] - 0.2 * height * plot_scale
    msp.add_line((left, y), (left + width, y), dxfattribs={"layer": "TITLE"})


def make_sheet_doc(
    views: list[tuple[BlockItem, Drawing]], sheet: PayloadSheet, plot_scale: float,
    *, room_name: str = "",
) -> Drawing:
    """Import title-free views and draw their room block at the drawable area's top left."""
    doc = create_dxf_document(include_sheet=True)
    _draw_template(doc, sheet, plot_scale)
    if sheet.logoSvg is not None:
        add_logo(doc, sheet.logoSvg, plot_scale)
    top_left = (-17.5 * plot_scale, 11.5 * plot_scale)
    max_width = 33.0625 * plot_scale
    layout = layout_room_block([item for item, _ in views], top_left, max_width, plot_scale)
    if layout.width > max_width or layout.height > 23 * plot_scale:
        logger.warning("Sheet room block %s exceeds the drawable area; keeping it full size", room_name)
    for item, view in views:
        block = doc.blocks.new(item.name)
        loader = xref.Loader(view, doc, conflict_policy=xref.ConflictPolicy.KEEP)
        loader.load_modelspace(target_layout=block, filter_fn=lambda e: e.dxf.layer != "FRAME")
        loader.execute()
        doc.modelspace().add_blockref(item.name, layout.inserts[item.name])
    _room_block_title(
        doc, room_name, (top_left[0], top_left[1] - ROOM_TITLE_HEIGHT * plot_scale),
        ROOM_TITLE_HEIGHT, plot_scale, align=TextEntityAlignment.LEFT,
    )
    for title, anchor in layout.titles:
        _room_block_title(doc, title, anchor, VIEW_TITLE_HEIGHT, plot_scale,
                          align=TextEntityAlignment.CENTER)
    frame_drawing(doc, plot_scale, padding=0)
    doc.update_extents()
    return doc
