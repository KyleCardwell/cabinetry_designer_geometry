"""Consecutive room specs, details and views on letter shop drawing pages (SR3)."""

from dataclasses import dataclass, replace
from math import inf

from ezdxf import xref
from ezdxf.document import Drawing
from ezdxf.enums import TextEntityAlignment

from src.dxf.writer import add_dimstyle, create_dxf_document

from .dimensions import DEFAULT_PLOT_SCALE
from .models import DrawingPayload, PayloadDetail, PayloadSheetSpec
from .pdf import PdfPage, render_pages
from .sheet import (
    VIEW_TITLE_DROP, VIEW_TITLE_HEIGHT, detail_size, draw_detail, draw_spec_box,
    room_block_title, spec_box_size,
)


SHOP_MARGIN = 0.25
FOOTER_BAND = 0.1875
SHOP_GAP = 0.5
SHOP_FLOOR = 0.70
SHOP_CAP = 1.5
PAGE_BLOCK_LIMIT = 8
PORTRAIT_USABLE = (8.0, 10.3125)
LANDSCAPE_USABLE = (10.5, 7.8125)


@dataclass(frozen=True)
class ShopBlock:
    """A spec box, detail or view and its full-size paper footprint, including titles."""

    name: str
    kind: str
    title: str
    draw_title: bool
    width: float
    height: float
    content: Drawing | PayloadSheetSpec | PayloadDetail
    low: tuple[float, float] = (0, 0)


@dataclass(frozen=True)
class PageFit:
    """Print factor, orientation and consecutive zero-based block indices per row."""

    factor: float
    landscape: bool
    rows: tuple[tuple[int, ...], ...]


def _row_sizes(sizes, rows):
    return [(sum(sizes[i][0] for i in row) + SHOP_GAP * (len(row) - 1),
             max(sizes[i][1] for i in row)) for row in rows]


def page_fit(sizes: list[tuple[float, float]]) -> PageFit:
    """Find the largest print factor across every row split and both orientations."""
    if not 1 <= len(sizes) <= PAGE_BLOCK_LIMIT:
        raise ValueError(f"A page requires 1–{PAGE_BLOCK_LIMIT} blocks")
    best = None
    for mask in range(1 << (len(sizes) - 1)):
        ends = [i + 1 for i in range(len(sizes) - 1) if mask & (1 << i)] + [len(sizes)]
        starts = [0, *ends[:-1]]
        rows = tuple(tuple(range(start, end)) for start, end in zip(starts, ends))
        row_sizes = _row_sizes(sizes, rows)
        width = max(w for w, _ in row_sizes)
        height = sum(h for _, h in row_sizes) + SHOP_GAP * (len(rows) - 1)
        for landscape, (w, h) in ((False, PORTRAIT_USABLE), (True, LANDSCAPE_USABLE)):
            factor = min(w / width if width else inf, h / height if height else inf, SHOP_CAP)
            rank = (factor, -len(rows), landscape, tuple(map(len, rows)))
            if best is None or rank > best[0]:
                best = (rank, PageFit(factor, landscape, rows))
    return best[1]


def paginate(sizes: list[tuple[float, float]]) -> list[tuple[int, int, PageFit]]:
    """Minimize pages, maximize their minimum factor, then fill earlier pages first."""
    count = len(sizes)
    fits = {(start, end): page_fit(sizes[start:end])
            for start in range(count)
            for end in range(start + 1, min(start + PAGE_BLOCK_LIMIT, count) + 1)}
    # Compute the optimal page count and bottleneck for each suffix.
    pages, bottleneck = [count + 1] * count + [0], [0.0] * count + [inf]
    for start in range(count - 1, -1, -1):
        for end in range(start + 1, min(start + PAGE_BLOCK_LIMIT, count) + 1):
            fit = fits[start, end]
            if end > start + 1 and fit.factor < SHOP_FLOOR:
                continue
            candidate = (1 + pages[end], min(fit.factor, bottleneck[end]))
            if (candidate[0], -candidate[1]) < (pages[start], -bottleneck[start]):
                pages[start], bottleneck[start] = candidate
    # A prior page can set the bottleneck. Keep that global threshold when breaking
    # ties, so a suffix's locally larger factor cannot beat a fuller earlier page.
    threshold = bottleneck[0]
    result, start = [], 0
    while start < count:
        for end in range(min(start + PAGE_BLOCK_LIMIT, count), start, -1):
            fit = fits[start, end]
            if (end > start + 1 and fit.factor < SHOP_FLOOR
                    or fit.factor < threshold or bottleneck[end] < threshold
                    or pages[start] != 1 + pages[end]):
                continue
            result.append((start, end, fit))
            start = end
            break
    return result


def make_shop_page_doc(blocks: list[ShopBlock], fit: PageFit,
                       plot_scale: float) -> tuple[Drawing, tuple[float, float]]:
    """Center full-size rows; align tops for specs/details, bottoms for view-only rows."""
    doc = create_dxf_document(include_sheet=True)
    add_dimstyle(doc, plot_scale)
    sizes = [(block.width, block.height) for block in blocks]
    row_sizes = _row_sizes(sizes, fit.rows)
    width = max(w for w, _ in row_sizes)
    height = sum(h for _, h in row_sizes) + SHOP_GAP * (len(fit.rows) - 1)
    top = height
    for row, (row_width, row_height) in zip(fit.rows, row_sizes):
        left, bottom = (width - row_width) / 2, top - row_height
        align_top = any(blocks[index].kind in ("spec", "detail") for index in row)
        for index in row:
            item = blocks[index]
            item_top = top if align_top else bottom + item.height
            if item.kind == "spec":
                draw_spec_box(doc, item.content, (left * plot_scale, item_top * plot_scale), plot_scale)
            elif item.kind == "detail":
                draw_detail(doc, item.content, left * plot_scale, item_top * plot_scale, plot_scale)
            else:
                item_bottom = top - item.height if align_top else bottom
                _draw_view(doc, item, left, item_bottom, plot_scale)
            left += item.width + SHOP_GAP
        top = bottom - SHOP_GAP
    return doc, (width * plot_scale / 2, height * plot_scale / 2)


def _draw_view(doc: Drawing, item: ShopBlock, left: float, bottom: float,
              plot_scale: float) -> None:
    """Insert a view above its optional title band at full model size."""
    band = VIEW_TITLE_DROP + VIEW_TITLE_HEIGHT if item.draw_title else 0
    view_bottom = bottom + band
    block = doc.blocks.new(item.name)
    loader = xref.Loader(item.content, doc, conflict_policy=xref.ConflictPolicy.KEEP)
    loader.load_modelspace(target_layout=block, filter_fn=lambda e: e.dxf.layer != "FRAME")
    loader.execute()
    doc.modelspace().add_blockref(item.name, (
        left * plot_scale - item.low[0], view_bottom * plot_scale - item.low[1],
    ))
    if item.draw_title:
        room_block_title(
            doc, item.title,
            ((left + item.width / 2) * plot_scale,
             (view_bottom - VIEW_TITLE_DROP) * plot_scale),
            VIEW_TITLE_HEIGHT, plot_scale, align=TextEntityAlignment.CENTER,
        )


def draw_shop_pdf(model: DrawingPayload) -> tuple[bytes, int, list[dict]]:
    """Build each page once and render ordered full sets with copy-specific footers."""
    from .bundle import room_sheet_views

    shop = model.shopDrawings
    if shop is None:
        raise ValueError("shopDrawings is required")
    plot_scale = model.plotScale or DEFAULT_PLOT_SCALE
    blocks = []
    if shop.spec is not None:
        width, height = spec_box_size(shop.spec, plot_scale)
        blocks.append(ShopBlock(
            "SPEC", "spec", "Spec box", False,
            width / plot_scale, height / plot_scale, shop.spec,
        ))
        for index, detail in enumerate(shop.spec.details, start=1):
            blocks.append(ShopBlock(
                f"DETAIL_{index}", "detail", detail.title, False, *detail_size(detail), detail,
            ))
    if shop.views:
        for item, view in room_sheet_views(model.room, model.plan, model.elevations, plot_scale):
            titled = item.kind == "elevation" and len(model.elevations) > 1
            blocks.append(ShopBlock(
                item.name, item.kind, item.title, titled,
                (item.high[0] - item.low[0]) / plot_scale,
                (item.high[1] - item.low[1]) / plot_scale
                + (VIEW_TITLE_DROP + VIEW_TITLE_HEIGHT if titled else 0),
                view, item.low,
            ))
    documents, notes = [], []
    for start, end, fit in paginate([(b.width, b.height) for b in blocks]):
        doc, center = make_shop_page_doc(blocks[start:end], fit, plot_scale)
        w, h = (11, 8.5) if fit.landscape else (8.5, 11)
        documents.append(PdfPage(
            doc, w, h, plot_scale / fit.factor, center,
            (w / 2, (h + FOOTER_BAND) / 2),
        ))
        if fit.factor < SHOP_FLOOR:
            notes.extend({"kind": "underFloor", "view": "Plan" if block.kind == "plan" else block.title,
                          "percent": round(fit.factor * 100)} for block in blocks[start:end])
    pages = []
    for label in shop.copies:
        footer = " · ".join(part for part in (shop.job, shop.room, label, shop.revision) if part)
        pages.extend(replace(page, footer_left=footer, footer_right=f"Page {i} of {len(documents)}")
                     for i, page in enumerate(documents, start=1))
    return render_pages(pages), len(documents), notes
