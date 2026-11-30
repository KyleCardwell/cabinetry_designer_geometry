"""Full-size view blocks on a centred Arch D sheet (SL1)."""

import logging

from ezdxf import xref
from ezdxf.document import Drawing
from ezdxf.enums import TextEntityAlignment
from ezdxf.fonts import fonts

from src.dxf.writer import TEXT_FONT, TEXT_STYLE, create_dxf_document, frame_drawing

from .logo import add_logo
from .models import PayloadSheet


logger = logging.getLogger(__name__)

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


def make_sheet_doc(views: list[tuple[str, Drawing]], sheet: PayloadSheet, plot_scale: float) -> Drawing:
    """Import views once in payload order and frame all sheet geometry without padding."""
    doc = create_dxf_document(include_sheet=True)
    _draw_template(doc, sheet, plot_scale)
    if sheet.logoSvg is not None:
        add_logo(doc, sheet.logoSvg, plot_scale)
    left_edge, right_edge = -17.5 * plot_scale, 15.5625 * plot_scale
    left, top = left_edge, 11.5 * plot_scale
    row_height = 0.0
    for name, view in views:
        low, high = view.header["$EXTMIN"], view.header["$EXTMAX"]
        width, height = high[0] - low[0], high[1] - low[1]
        if left != left_edge and left + width > right_edge:
            left, top = left_edge, top - row_height
            row_height = 0.0
        if left + width > right_edge or top - height < -11.5 * plot_scale:
            logger.warning("Sheet view %s exceeds the drawable area; keeping it full size", name)
        block = doc.blocks.new(name)
        loader = xref.Loader(view, doc, conflict_policy=xref.ConflictPolicy.KEEP)
        loader.load_modelspace(target_layout=block, filter_fn=lambda e: e.dxf.layer != "FRAME")
        loader.execute()
        doc.modelspace().add_blockref(name, (left - low[0], top - high[1]))
        left += width
        row_height = max(row_height, height)
    frame_drawing(doc, plot_scale, padding=0)
    doc.update_extents()
    return doc
