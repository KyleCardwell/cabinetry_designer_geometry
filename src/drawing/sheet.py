"""Room blocks and specification boxes on a centred sheet (SL1, SL3, SL4.1)."""

import logging
from dataclasses import dataclass, replace
from itertools import product
from math import ceil, floor, hypot, pi, tan
from typing import Literal

from ezdxf import bbox, xref
from ezdxf.document import Drawing
from ezdxf.enums import TextEntityAlignment
from ezdxf.fonts import fonts
from shapely.geometry import LineString, Polygon, box
from shapely.ops import linemerge, unary_union

from src.dxf.writer import (
    DIMSTYLE, TEXT_FONT, TEXT_STYLE, TITLE_FONT, TITLE_STYLE, add_dimstyle,
    create_dxf_document, frame_drawing,
)

from .arcs import flatten_outline
from .logo import add_logo
from .marks import LEADER_BULGE
from .models import PayloadDetail, PayloadDoorSketch, PayloadSheet, PayloadSheetSpec
from .sheet_templates import ARCH_D, SheetTemplate


logger = logging.getLogger(__name__)

# Drawable area and packing distances in paper inches.
BLOCK_GAP = 1
DIVIDER_CLEAR = 0.5
PACK_TOLERANCE = 1e-6
OPTION_LIMIT = 6
PAGE_ROOM_LIMIT = 6

# Room-block distances in paper inches.
ROOM_TITLE_HEIGHT = 0.25
ROOM_TITLE_BAND = 0.875
VIEW_TITLE_HEIGHT = 0.25
VIEW_TITLE_DROP = 0.375
VIEW_GAP = 0.5
MAX_VIEW_GAP = 1.5
MAX_SHELF_SPACE = 1.5
FIRST_SHELF_SPACE = 0.5
COLUMN_GAP = 1
ROW_GAP = 0.5
BLOCK_BOTTOM = 0.25
SPEC_WIDTH = 5.5
SPEC_WIDE_WIDTH = 6.75
SPEC_TEXT = 0.1875
SPEC_VALUE_HEIGHT = 9 / 64
SPEC_RADIUS = 0.125
SPEC_COLUMN_WIDTH = 1.25
SPEC_TOP = 0.40625
SPEC_GAP = 0.5
VERIFY_TEXT_HEIGHT = 1 / 4
DETAIL_VERIFY_ALLOWANCE = 3 / 8
SPEC_VERIFY_ALLOWANCE = 3 / 8
SKETCH_LABEL_HEIGHT = 3 / 32
SKETCH_LABEL_GAP = 3 / 16  # clear space between labels on one line (DT8.3)
SKETCH_LABEL_SCOOT = 1 / 4  # next label may slide this far before the earlier one wraps (DT8.3)
GRID = 0.25
CLEAR_CELLS = 2


@dataclass(frozen=True)
class DetailGroup:
    """Consecutive details arranged in centred rows; tucked offsets are model inches."""

    place: Literal["right", "left", "tucked", "wide_right", "wide_left", "header"]
    count: int
    rows: tuple[int, ...]
    x: float = 0
    y: float = 0


@dataclass(frozen=True)
class Arrangement:
    """Item rows or a projection-pair elevation index, and the spec box placement."""

    rows: tuple[tuple[int, ...], ...] = ()
    spec: Literal["above", "tucked", "side"] = "above"
    pair: int | None = None
    details: tuple[DetailGroup, ...] | None = None


@dataclass(frozen=True)
class BlockItem:
    """View extents without padding, and optional elevation x = 0 in plan inches."""

    name: str
    kind: Literal["plan", "elevation"]
    title: str
    low: tuple[float, float]
    high: tuple[float, float]
    cells: frozenset[tuple[int, int]] = frozenset()
    plan_x: float | None = None


@dataclass(frozen=True)
class RoomBlock:
    """Title-free views, title and optional specs for one room on a sheet-set page."""

    views: list[tuple[BlockItem, Drawing]]
    room_name: str
    spec: PayloadSheetSpec | None
    arrangement: Arrangement | None = None


@dataclass(frozen=True)
class BlockLayout:
    """View inserts, titles, optional spec origin and block size in model inches."""

    inserts: dict[str, tuple[float, float]]
    titles: list[tuple[str, tuple[float, float]]]
    width: float
    height: float
    spec_origin: tuple[float, float] | None
    title_anchor: tuple[float, float]
    title_align: TextEntityAlignment
    details: tuple[tuple[float, float], ...] = ()


def pack_blocks(
    sizes: list[tuple[float, float]],
    *, template: SheetTemplate = ARCH_D,
) -> tuple[list[tuple[int, float, float]], list[tuple[int, int, str]]]:
    """Shelf-pack paper-inch sizes in payload order, isolating oversized blocks."""
    placements, flags = [], []
    page, top, x, shelf_h, page_used = 1, template.drawable_top, template.drawable_left, 0, False
    for index, (width, height) in enumerate(sizes):
        if width > template.drawable_width + PACK_TOLERANCE or height > template.drawable_height + PACK_TOLERANCE:
            if page_used:
                page += 1
            placements.append((page, template.drawable_left, template.drawable_top))
            flags.append((index, page, "tooBig"))
            page += 1
            top, x, shelf_h, page_used = template.drawable_top, template.drawable_left, 0, False
            continue
        if x > template.drawable_left and x + width > template.drawable_right + PACK_TOLERANCE:
            top -= shelf_h + BLOCK_GAP
            x, shelf_h = template.drawable_left, 0
        if top - height < template.drawable_bottom - PACK_TOLERANCE:
            page += 1
            top, x, shelf_h = template.drawable_top, template.drawable_left, 0
        placements.append((page, x, top))
        x += width + BLOCK_GAP
        shelf_h = max(shelf_h, height)
        page_used = True
    return placements, flags


def spread_page(
    sizes: list[tuple[float, float]], placements: list[tuple[int, float, float]],
    loosen: list[float], *, template: SheetTemplate = ARCH_D,
) -> tuple[list[tuple[float, float]], list[float]]:
    """Loosen blocks, then spread one packed page's shelves in paper inches."""
    positions = [(left, top) for _, left, top in placements]
    widths = [width for width, _ in sizes]
    if any(width > template.drawable_width + PACK_TOLERANCE
           or height > template.drawable_height + PACK_TOLERANCE
           for width, height in sizes):
        return positions, widths

    shelves = {}
    for index, (_, _, top) in enumerate(placements):
        shelves.setdefault(top, []).append(index)
    heights = [max(sizes[index][1] for index in shelf) for shelf in shelves.values()]
    free_h = template.drawable_height - sum(heights) - (len(shelves) - 1) * BLOCK_GAP
    space_y = min(max(0, free_h) / (len(shelves) + 1), MAX_SHELF_SPACE)
    top = template.drawable_top - min(space_y, FIRST_SHELF_SPACE)
    for shelf, height in zip(shelves.values(), heights):
        free = max(0, template.drawable_width - sum(widths[index] for index in shelf)
                   - (len(shelf) - 1) * BLOCK_GAP)
        share = free / (len(shelf) + 1)
        growth = [min(loosen[index], share) for index in shelf]
        space_x = (free - sum(growth)) / (len(shelf) + 1)
        left = template.drawable_left + space_x
        for index, extra in zip(shelf, growth):
            widths[index] += extra
            positions[index] = (left, top)
            left += widths[index] + BLOCK_GAP + space_x
        top -= height + BLOCK_GAP + space_y
    return positions, widths


def block_dividers(
    sizes: list[tuple[float, float]], placements: list[tuple[int, float, float]],
    *, template: SheetTemplate = ARCH_D,
) -> dict[int, list[tuple[tuple[float, float], tuple[float, float]]]]:
    """Return paper-inch mid-gap dividers for tight or spread placements and sizes."""
    shelves = {}
    lines = {page: [] for page, _, _ in placements}
    for (width, height), (page, left, top) in zip(sizes, placements):
        shelves.setdefault((page, top), []).append((left, width, height))
    page_tops = {}
    for page, top in shelves:
        page_tops.setdefault(page, []).append(top)
    next_top = {(page, top): following
                for page, tops in page_tops.items()
                for top, following in zip(tops, tops[1:])}
    border_top = template.border_top - DIVIDER_CLEAR
    border_bottom = template.border_bottom + DIVIDER_CLEAR
    border_left = template.border_left + DIVIDER_CLEAR
    title_left = template.strip_left - DIVIDER_CLEAR
    previous_bottom = {}
    for (page, top), blocks in shelves.items():
        bottom = top - max(height for _, _, height in blocks)
        divider_top = border_top
        if page in previous_bottom:
            y = (previous_bottom[page] + top) / 2
            lines[page].append(((border_left, y), (title_left, y)))
            divider_top = y - DIVIDER_CLEAR
        divider_bottom = (
            border_bottom if (page, top) not in next_top
            else (bottom + next_top[page, top]) / 2 + DIVIDER_CLEAR
        )
        for (left, width, _), (following_left, _, _) in zip(blocks, blocks[1:]):
            x = (left + width + following_left) / 2
            lines[page].append(((x, divider_top), (x, divider_bottom)))
        previous_bottom[page] = bottom
    return lines


def _fit_page(
    options: list[list[tuple[float, float]]],
    *, template: SheetTemplate = ARCH_D,
) -> tuple[tuple[int, ...], list[tuple[int, float, float]]] | None:
    """Choose the best layouts fitting one page, with the packer's room limit."""
    if len(options) > PAGE_ROOM_LIMIT:
        return None
    if not options:
        return (), []
    rooms = options
    best_key, best_fit = None, None
    for indexes in product(*(range(len(room)) for room in rooms)):
        sizes = [room[choice] for room, choice in zip(rooms, indexes)]
        packed, packed_flags = pack_blocks(sizes, template=template)
        if packed_flags or any(number != 1 for number, _, _ in packed):
            continue
        used_height = template.drawable_top - min(
            top - height for (_, _, top), (_, height) in zip(packed, sizes)
        )
        key = (sum(indexes), used_height, indexes)
        if best_key is None or key < best_key:
            best_key, best_fit = key, (indexes, packed)
    return best_fit


def pack_pages(
    options: list[list[tuple[float, float]]],
    *, template: SheetTemplate = ARCH_D,
) -> tuple[list[int], list[tuple[int, float, float]], list[tuple[int, int, str]]]:
    """Choose layouts for the longest ordered group that fits each sheet page."""
    choices, placements, flags = [], [], []
    index, page = 0, 1
    while index < len(options):
        best = None
        for count in range(1, min(PAGE_ROOM_LIMIT, len(options) - index) + 1):
            rooms = options[index:index + count]
            best_fit = _fit_page(rooms, template=template)
            if best_fit is None:
                break
            best = best_fit
        if best is None:
            choices.append(0)
            placements.append((page, template.drawable_left, template.drawable_top))
            flags.append((index, page, "tooBig"))
            index += 1
        else:
            indexes, packed = best
            choices.extend(indexes)
            placements.extend((page, left, top) for _, left, top in packed)
            index += len(indexes)
        page += 1
    return choices, placements, flags


def keep_pages(
    saved: list[tuple[int, list[str]]],
    sent: list[tuple[str, list[tuple[float, float]], bool, bool]],
    *, template: SheetTemplate = ARCH_D,
) -> tuple[
    list[tuple[int, list[str]]], dict[str, tuple[int, int, float, float]],
    list[dict[str, str | int | None]], set[int],
]:
    """Keep valid saved assignments and return pages, placements, flags and changes.

    Sent rooms are (roomId, options, changed, movedIn), in phase order. Fit tests,
    placements and returned sent pages follow phase order. When a saved page no
    longer fits, unchanged rooms are kept first, then changed ones, then rooms
    moved there by hand, so a hand-moved room is the one that leaves (SL6.2.1).
    Placements map sent room IDs to (choice, page, left, top), in paper inches.
    Unsent pages pass through; empty saved pages remain reserved. Inputs are
    assumed valid and are never mutated.
    """
    pages = [(page, list(room_ids)) for page, room_ids in saved]
    order = {room_id: index for index, (room_id, *_) in enumerate(sent)}
    rooms = {room_id: (options, (moved_in, changed))
             for room_id, options, changed, moved_in in sent}
    origins = {room_id: page for page, room_ids in saved for room_id in room_ids}
    placed, too_big, queue = {}, set(), []

    def fit(room_ids):
        return _fit_page([rooms[room_id][0] for room_id in room_ids], template=template)

    def place(page, room_ids, fitted):
        choices, positions = fitted
        for room_id, choice, (_, left, top) in zip(room_ids, choices, positions):
            placed[room_id] = (choice, page, left, top)

    for index, (page, room_ids) in enumerate(pages):
        if not room_ids or room_ids[0] not in rooms:
            continue
        room_ids.sort(key=order.__getitem__)
        fitted = fit(room_ids)
        if fitted is not None:
            place(page, room_ids, fitted)
            continue
        kept = set()
        for room_id in sorted(room_ids, key=lambda room_id: rooms[room_id][1]):
            candidates = [candidate for candidate in room_ids if candidate in kept or candidate == room_id]
            candidate_fit = fit(candidates)
            if candidate_fit is not None:
                kept.add(room_id)
                fitted = candidate_fit
        if kept:
            kept_ids = [room_id for room_id in room_ids if room_id in kept]
            place(page, kept_ids, fitted)
        else:
            kept_ids = room_ids[:1]
            placed[room_ids[0]] = (0, page, template.drawable_left, template.drawable_top)
            too_big.add(room_ids[0])
        pages[index] = (page, kept_ids)
        queue.extend(room_id for room_id in room_ids if room_id not in kept_ids)

    new_rooms = [room_id for room_id, *_ in sent if room_id not in origins]
    for index, room_id in enumerate(new_rooms):
        if not pages or not pages[-1][1]:
            queue.extend(new_rooms[index:])
            break
        page, room_ids = pages[-1]
        candidates = sorted([*room_ids, room_id], key=order.__getitem__)
        fitted = fit(candidates)
        if fitted is None:
            queue.extend(new_rooms[index:])
            break
        pages[-1] = (page, candidates)
        place(page, candidates, fitted)

    queue.sort(key=order.__getitem__)
    choices, positions, packed_flags = pack_pages([rooms[room_id][0] for room_id in queue], template=template)
    last_saved = saved[-1][0] if saved else 0
    for room_id, choice, (page, left, top) in zip(queue, choices, positions):
        page += last_saved
        if not pages or pages[-1][0] != page:
            pages.append((page, []))
        pages[-1][1].append(room_id)
        placed[room_id] = (choice, page, left, top)
    too_big.update(queue[index] for index, _, _ in packed_flags)

    flags = [{"kind": "emptyPage", "roomId": None, "page": page}
             for page, room_ids in pages if not room_ids]
    changed_pages = set()
    for room_id, (_, page, _, _) in placed.items():
        origin = origins.get(room_id)
        if origin != page:
            changed_pages.add(page)
            if origin is not None:
                changed_pages.add(origin)
                flags.append({"kind": "moved", "roomId": room_id, "page": page, "from": origin})
        if room_id in too_big:
            flags.append({"kind": "tooBig", "roomId": room_id, "page": page})
    flags.sort(key=lambda flag: flag["page"])
    return pages, placed, flags, changed_pages


def _grid_box(
    left: float, top: float, right: float, bottom: float, cell: float,
) -> set[tuple[int, int]]:
    """Cells overlapped by a box, excluding mere contact with cell edges."""
    return {(col, row)
            for col in range(floor(left / cell), ceil(right / cell))
            for row in range(floor(top / cell), ceil(bottom / cell))}


def view_cells(
    view: Drawing, low: tuple[float, float], high: tuple[float, float], plot_scale: float,
) -> frozenset[tuple[int, int]]:
    """Rasterize individual non-frame entity bounds relative to the view's top left."""
    cells = set()
    for entity in view.modelspace():
        if entity.dxf.layer == "FRAME":
            continue
        bounds = bbox.extents([entity])
        if bounds.has_data:
            cells.update(_grid_box(
                bounds.extmin.x - low[0], high[1] - bounds.extmax.y,
                bounds.extmax.x - low[0], high[1] - bounds.extmin.y, GRID * plot_scale,
            ))
    return frozenset(cells)


def _greedy_room_rows(
    items: list[BlockItem], max_width: float, plot_scale: float, block_left: float = 0,
) -> tuple[tuple[int, ...], ...]:
    """Group view indexes using the original full-width greedy wrap."""
    rows: list[list[int]] = []
    left = block_left
    for index, item in enumerate(items):
        width = item.high[0] - item.low[0]
        if not rows or (rows[-1] and left + width > block_left + max_width):
            rows.append([])
            left = block_left
        rows[-1].append(index)
        left += width + VIEW_GAP * plot_scale
    return tuple(tuple(row) for row in rows)


def _row_height(row: list[BlockItem]) -> float:
    elevations = [item for item in row if item.kind == "elevation"]
    above = max((item.high[1] for item in elevations), default=0)
    below = max((max(0, -item.low[1]) for item in elevations), default=0)
    plan_h = max((item.high[1] - item.low[1] for item in row if item.kind == "plan"),
                 default=0)
    return max(plan_h, above + below)


def fill_tail(
    items: list[BlockItem], rows: tuple[tuple[int, ...], ...],
    max_width: float, plot_scale: float,
) -> tuple[tuple[int, ...], ...]:
    """Remove whole last rows by appending their items without increasing row heights."""
    tolerance = PACK_TOLERANCE * plot_scale
    while len(rows) > 1:
        earlier = [list(row) for row in rows[:-1]]
        lowest = 0
        for index in rows[-1]:
            for r in range(lowest, len(earlier)):
                row = [items[i] for i in earlier[r]]
                extended = row + [items[index]]
                width = sum(item.high[0] - item.low[0] for item in extended)
                width += (len(extended) - 1) * VIEW_GAP * plot_scale
                if (width <= max_width + tolerance
                        and abs(_row_height(extended) - _row_height(row)) <= tolerance):
                    earlier[r].append(index)
                    lowest = r
                    break
            else:
                return rows
        rows = tuple(tuple(row) for row in earlier)
    return rows


def _occupied_view_cells(
    items: list[BlockItem], inserts: dict[str, tuple[float, float]],
    titles: list[tuple[str, tuple[float, float]]],
    top_left: tuple[float, float], plot_scale: float,
) -> set[tuple[int, int]]:
    """Rasterize placed views and view titles for spec and detail free-space searches."""
    block_left, grid_top = top_left
    cell = GRID * plot_scale
    occupied = set()
    for item in items:
        cells = item.cells or _grid_box(
            0, 0, item.high[0] - item.low[0], item.high[1] - item.low[1], cell,
        )
        x, y = inserts[item.name]
        dx = round((x + item.low[0] - block_left) / cell)
        dy = round((grid_top - y - item.high[1]) / cell)
        occupied.update((col + dx, row + dy) for col, row in cells)
    font = fonts.make_font(TITLE_FONT, VIEW_TITLE_HEIGHT)
    for title, (x, y) in titles:
        text_width = font.text_width(title) * plot_scale
        occupied.update(_grid_box(
            x - text_width / 2 - block_left,
            grid_top - y - VIEW_TITLE_HEIGHT * plot_scale,
            x + text_width / 2 - block_left,
            grid_top - y + plot_scale / 16, cell,
        ))
    return occupied


def _tucked_spec_x(
    items: list[BlockItem], inserts: dict[str, tuple[float, float]],
    titles: list[tuple[str, tuple[float, float]]], width: float,
    spec_size: tuple[float, float], top_left: tuple[float, float], plot_scale: float,
) -> float | None:
    """Find the nearest clear quarter-inch spec position to the block centre."""
    block_left, grid_top = top_left
    cell = GRID * plot_scale
    spec_cols, spec_rows = (ceil(length / cell) for length in spec_size)
    occupied = _occupied_view_cells(items, inserts, titles, top_left, plot_scale)
    # Only dilated cells in the spec's vertical band can block a candidate.
    dilated = {(col + dx, row + dy)
               for col, row in occupied if -CLEAR_CELLS <= row < spec_rows + CLEAR_CELLS
               for dx in range(-CLEAR_CELLS, CLEAR_CELLS + 1)
               for dy in range(-CLEAR_CELLS, CLEAR_CELLS + 1)
               if 0 <= row + dy < spec_rows}
    candidates = [col for col in range(floor((width - spec_size[0]) / cell) + 1)
                  if not any((c, r) in dilated
                             for c in range(col, col + spec_cols)
                             for r in range(spec_rows))]
    if not candidates:
        return None
    col = min(candidates, key=lambda c: (abs(c * cell + spec_size[0] / 2 - width / 2), c))
    return col * cell


def _layout_projection_pair(
    items: list[BlockItem], top_left: tuple[float, float], plot_scale: float,
    spec_size: tuple[float, float] | None, arrangement: Arrangement,
) -> BlockLayout:
    """Place a plan over its aligned elevation, with optional specs and a second elevation."""
    block_left, block_top = top_left
    plan = next(item for item in items if item.kind == "plan")
    elevation = items[arrangement.pair]
    other = next((item for item in items if item.kind == "elevation" and item is not elevation), None)
    side_spec = spec_size is not None and arrangement.spec == "side"

    plan_x = block_left - min(plan.low[0], elevation.plan_x + elevation.low[0])
    elevation_x = plan_x + elevation.plan_x
    pair_right = max(plan_x + plan.high[0], elevation_x + elevation.high[0])
    pair_top = block_top - (SPEC_TOP if spec_size is not None else ROOM_TITLE_BAND) * plot_scale
    if spec_size is not None and not side_spec:
        pair_top -= spec_size[1] + SPEC_GAP * plot_scale
    floor = pair_top - (plan.high[1] - plan.low[1]) - ROW_GAP * plot_scale - elevation.high[1]
    inserts = {
        plan.name: (plan_x, pair_top - plan.high[1]),
        elevation.name: (elevation_x, floor),
    }
    width = pair_right - block_left
    spec_origin = None
    if side_spec:
        column_left = pair_right + COLUMN_GAP * plot_scale
        other_width = other.high[0] - other.low[0] if other is not None else 0
        column_width = max(spec_size[0], other_width)
        spec_origin = (column_left + (column_width - spec_size[0]) / 2,
                       block_top - SPEC_TOP * plot_scale)
        if other is not None:
            other_floor = min(floor, spec_origin[1] - spec_size[1]
                              - SPEC_GAP * plot_scale - other.high[1])
            inserts[other.name] = (column_left + (column_width - other_width) / 2 - other.low[0],
                                   other_floor)
        width = column_left + column_width - block_left
    else:
        if other is not None:
            inserts[other.name] = (pair_right + VIEW_GAP * plot_scale - other.low[0], floor)
            width += VIEW_GAP * plot_scale + other.high[0] - other.low[0]
        if spec_size is not None:
            block_width = max(width, spec_size[0])
            shift = (block_width - width) / 2
            inserts = {name: (x + shift, y) for name, (x, y) in inserts.items()}
            width = block_width
            spec_origin = (block_left + (width - spec_size[0]) / 2,
                           block_top - SPEC_TOP * plot_scale)

    titles = []
    if other is not None:
        baseline = min(inserts[item.name][1] + item.low[1] for item in (elevation, other))
        baseline -= VIEW_TITLE_DROP * plot_scale
        titles = [(item.title, (inserts[item.name][0] + (item.low[0] + item.high[0]) / 2, baseline))
                  for item in (elevation, other)]
    bottom = min(inserts[item.name][1] + item.low[1] for item in items)
    if titles:
        bottom = min(bottom, titles[0][1][1])
    if spec_origin is not None:
        bottom = min(bottom, spec_origin[1] - spec_size[1])
    title_anchor = (block_left, block_top - ROOM_TITLE_HEIGHT * plot_scale)
    title_align = TextEntityAlignment.LEFT
    if spec_origin is not None:
        title_anchor = (spec_origin[0] + spec_size[0] / 2, title_anchor[1])
        title_align = TextEntityAlignment.CENTER
    return BlockLayout(inserts, titles, width, block_top - bottom + BLOCK_BOTTOM * plot_scale,
                       spec_origin, title_anchor, title_align)


def loosen_room(
    items: list[BlockItem], plot_scale: float, spec_size: tuple[float, float] | None,
    arrangement: Arrangement,
) -> float:
    """Return available block-width growth in paper inches, without changing rows."""
    if (arrangement.pair is not None or arrangement.spec != "above"
            or any(group.place == "tucked" for group in arrangement.details or ())):
        return 0
    tight = loose = spec_size[0] if spec_size is not None else 0
    for row in arrangement.rows:
        width = sum(items[index].high[0] - items[index].low[0] for index in row)
        gaps = max(0, len(row) - 1)
        tight = max(tight, width + gaps * VIEW_GAP * plot_scale)
        loose = max(loose, width + gaps * MAX_VIEW_GAP * plot_scale)
    return (loose - tight) / plot_scale


def _layout_room_views(
    items: list[BlockItem], top_left: tuple[float, float], max_width: float, plot_scale: float,
    spec_size: tuple[float, float] | None = None, arrangement: Arrangement | None = None,
    spread_width: float | None = None,
) -> BlockLayout:
    """Lay out model-inch rows, optionally loosening gaps to a model-inch width."""
    block_left, block_top = top_left
    if arrangement is None:
        arrangement = Arrangement(_greedy_room_rows(items, max_width, plot_scale, block_left))
    if arrangement.pair is not None:
        return _layout_projection_pair(items, top_left, plot_scale, spec_size, arrangement)
    item_rows = [[items[index] for index in row] for row in arrangement.rows]
    tucked = spec_size is not None and arrangement.spec == "tucked"
    row_widths = [sum(item.high[0] - item.low[0] for item in row)
                  + max(0, len(row) - 1) * VIEW_GAP * plot_scale for row in item_rows]
    drawn_width = None
    if spread_width is not None and arrangement.spec == "above":
        tight = max([spec_size[0] if spec_size is not None else 0, *row_widths])
        capacity = loosen_room(items, plot_scale, spec_size, arrangement) * plot_scale
        drawn_width = max(tight, min(spread_width, tight + capacity))

    inserts, titles = {}, []
    show_elevation_titles = sum(item.kind == "elevation" for item in items) > 1
    rightmost = block_left
    row_top = block_top - (SPEC_TOP if spec_size is not None else ROOM_TITLE_BAND) * plot_scale
    if spec_size is not None and not tucked:
        row_top -= spec_size[1] + SPEC_GAP * plot_scale
    baseline = row_top
    for row, row_width in zip(item_rows, row_widths):
        below = max((max(0, -item.low[1]) for item in row if item.kind == "elevation"),
                    default=0)
        row_bottom = row_top - _row_height(row)
        floor = row_bottom + below
        has_titles = show_elevation_titles and any(item.kind == "elevation" for item in row)
        baseline = row_bottom - VIEW_TITLE_DROP * plot_scale if has_titles else row_bottom
        left = block_left
        gap = VIEW_GAP * plot_scale
        if drawn_width is not None:
            if len(row) > 1:
                gap += min((drawn_width - row_width) / (len(row) - 1),
                           (MAX_VIEW_GAP - VIEW_GAP) * plot_scale)
            row_width += max(0, len(row) - 1) * (gap - VIEW_GAP * plot_scale)
            left += (drawn_width - row_width) / 2
        for item in row:
            width = item.high[0] - item.low[0]
            inserts[item.name] = (
                left - item.low[0], row_top - item.high[1] if item.kind == "plan" else floor,
            )
            if show_elevation_titles and item.kind == "elevation":
                titles.append((item.title, (left + width / 2, baseline)))
            rightmost = max(rightmost, left + width)
            left += width + gap
        row_top = baseline - ROW_GAP * plot_scale
    width = drawn_width if drawn_width is not None else rightmost - block_left
    spec_origin = None
    title_anchor = (block_left, block_top - ROOM_TITLE_HEIGHT * plot_scale)
    title_align = TextEntityAlignment.LEFT
    if spec_size is not None:
        if tucked:
            x = _tucked_spec_x(items, inserts, titles, width, spec_size,
                               (block_left, block_top - SPEC_TOP * plot_scale), plot_scale)
            if x is None:
                raise ValueError("No free spot for tucked spec box")
        else:
            block_width = max(width, spec_size[0])
            shift = (block_width - width) / 2
            inserts = {name: (x + shift, y) for name, (x, y) in inserts.items()}
            titles = [(title, (x + shift, y)) for title, (x, y) in titles]
            width = block_width
            x = (width - spec_size[0]) / 2
        spec_origin = (block_left + x, block_top - SPEC_TOP * plot_scale)
        title_anchor = (spec_origin[0] + spec_size[0] / 2, title_anchor[1])
        title_align = TextEntityAlignment.CENTER
        baseline = min(baseline, spec_origin[1] - spec_size[1])
    return BlockLayout(inserts, titles, width,
                       block_top - baseline + BLOCK_BOTTOM * plot_scale,
                       spec_origin, title_anchor, title_align)


def detail_group_shapes(n: int) -> list[tuple[int, ...]]:
    """Candidate centred-row shapes, in their scoring order (DT1.2)."""
    shapes = [(n,), (2,) * (n // 2) + ((1,) if n % 2 else ())]
    if n >= 5:
        shapes.append((3,) * (n // 3) + ((n % 3,) if n % 3 else ()))
    shapes.append((1,) * n)
    return list(dict.fromkeys(shapes))


def detail_group_size(
    sizes: list[tuple[float, float]], rows: tuple[int, ...], plot_scale: float = 1,
) -> tuple[float, float]:
    """Measure centred, top-aligned detail rows in the sizes' units."""
    widths, heights = [], []
    index = 0
    for count in rows:
        row = sizes[index:index + count]
        widths.append(sum(width for width, _ in row) + (count - 1) * .5 * plot_scale)
        heights.append(max(height for _, height in row))
        index += count
    return max(widths), sum(heights) + (len(rows) - 1) * .375 * plot_scale


def _detail_offsets(
    sizes: list[tuple[float, float]], rows: tuple[int, ...], plot_scale: float,
) -> tuple[tuple[float, float], ...]:
    width, _ = detail_group_size(sizes, rows, plot_scale)
    offsets = []
    index, top = 0, 0
    for count in rows:
        row = sizes[index:index + count]
        row_width = sum(w for w, _ in row) + (count - 1) * .5 * plot_scale
        left = (width - row_width) / 2
        for w, _ in row:
            offsets.append((left, top))
            left += w + .5 * plot_scale
        top += max(h for _, h in row) + .375 * plot_scale
        index += count
    return tuple(offsets)


def _place_detail_groups(
    base: BlockLayout, spec_size: tuple[float, float],
    details: list[tuple[float, float]], groups: tuple[DetailGroup, ...],
    top_left: tuple[float, float], plot_scale: float, *, title_width: float = 0, slide: bool = True,
) -> tuple[BlockLayout, list[tuple[float, float, float, float]]]:
    """Grow the top band/sides, sliding the box and side groups into the views when they fit."""
    block_left, block_top = top_left
    box_x, box_y = base.spec_origin
    gap = .5 * plot_scale
    rectangles = []
    index, growth = 0, 0
    for group in groups:
        sizes = details[index:index + group.count]
        width, height = detail_group_size(sizes, group.rows, plot_scale)
        if group.place == "tucked":
            x, y = block_left + group.x, block_top - group.y
        else:
            x = box_x - gap - width if group.place.endswith("left") else box_x + spec_size[0] + gap
            rise = (min(SPEC_TOP * plot_scale, max(0, height - spec_size[1]))
                    if title_width <= spec_size[0] else 0)
            y = box_y + rise
            growth = max(growth, height - spec_size[1] - rise)
        rectangles.append((x, y, width, height))
        index += group.count
    side_rects = [rect for group, rect in zip(groups, rectangles) if group.place != "tucked"]
    if slide and side_rects:
        unit_left = min(box_x, *(x for x, _, _, _ in side_rects))
        unit_right = max(box_x + spec_size[0], *(x + w for x, _, w, _ in side_rects))
        unit_width = unit_right - unit_left
        if unit_width <= base.width + PACK_TOLERANCE:
            dx = min(max(unit_left, block_left), block_left + base.width - unit_width) - unit_left
            box_x += dx
            rectangles = [(x if group.place == "tucked" else x + dx, y, w, h)
                          for group, (x, y, w, h) in zip(groups, rectangles)]
            side_rects = [rect for group, rect in zip(groups, rectangles) if group.place != "tucked"]
    left = min([block_left, *(x for x, _, _, _ in side_rects)])
    right = max([block_left + base.width, *(x + w for x, _, w, _ in side_rects)])
    shift = block_left - left
    rectangles = [(x if group.place == "tucked" else x + shift, y, w, h)
                  for group, (x, y, w, h) in zip(groups, rectangles)]
    origins = []
    index = 0
    for group, (x, y, _, _) in zip(groups, rectangles):
        sizes = details[index:index + group.count]
        origins.extend((x + dx, y - dy) for dx, dy in _detail_offsets(sizes, group.rows, plot_scale))
        index += group.count
    layout = replace(
        base, width=right - left, height=base.height + growth,
        inserts={name: (x + shift, y - growth) for name, (x, y) in base.inserts.items()},
        titles=[(title, (x + shift, y - growth)) for title, (x, y) in base.titles],
        spec_origin=(box_x + shift, box_y),
        title_anchor=(box_x + shift + spec_size[0] / 2, base.title_anchor[1]),
        details=tuple(origins),
    )
    return layout, rectangles


def _detail_occupied_rows(items, layout, spec_size, top_left, plot_scale, *, title_width: float = 0):
    """Dilate shared occupied cells once, storing each grid row as a bit mask."""
    left, top = top_left
    cell = GRID * plot_scale
    occupied = _occupied_view_cells(items, layout.inserts, layout.titles, top_left, plot_scale)
    x, y = layout.spec_origin
    occupied.update(_grid_box(x - left, top - y, x - left + spec_size[0],
                              top - y + spec_size[1], cell))
    title_span = max(title_width, spec_size[0])
    title_left = x - left + (spec_size[0] - title_span) / 2
    occupied.update(_grid_box(title_left, 0, title_left + title_span,
                              SPEC_TOP * plot_scale, cell))
    rows = {}
    for col, row in occupied:
        for dy in range(-CLEAR_CELLS, CLEAR_CELLS + 1):
            mask = ((1 << (2 * CLEAR_CELLS + 1)) - 1) << max(0, col - CLEAR_CELLS)
            # Clip dilation at the block's left edge without shifting its right edge.
            if col < CLEAR_CELLS:
                mask = (1 << max(0, col + CLEAR_CELLS + 1)) - 1
            rows[row + dy] = rows.get(row + dy, 0) | mask
    return rows


def _tucked_detail_spot(size, layout, spec_size, occupied, rectangles, top_left, plot_scale):
    left, top = top_left
    cell = GRID * plot_scale
    width, height = size
    cols, rows = ceil(width / cell), ceil(height / cell)
    max_col = floor((layout.width - width) / cell + PACK_TOLERANCE)
    max_row = floor((layout.height - BLOCK_BOTTOM * plot_scale - height) / cell + PACK_TOLERANCE)
    if max_col < 0 or max_row < 0:
        return None
    blocked = dict(occupied)
    for x, y, w, h in rectangles:
        c0 = floor((x - left) / cell) - CLEAR_CELLS
        c1 = ceil((x - left + w) / cell) + CLEAR_CELLS
        mask = ((1 << max(0, c1)) - 1) ^ ((1 << max(0, c0)) - 1)
        for row in range(floor((top - y) / cell) - CLEAR_CELLS,
                         ceil((top - y + h) / cell) + CLEAR_CELLS):
            blocked[row] = blocked.get(row, 0) | mask
    box_left = layout.spec_origin[0] - left
    box_right = box_left + spec_size[0]
    for row in range(max_row + 1):
        union = 0
        for r in range(row, row + rows):
            union |= blocked.get(r, 0)
        forbidden = 0
        for dx in range(cols):
            forbidden |= union >> dx
        available = ((1 << (max_col + 1)) - 1) & ~forbidden
        if available:
            candidates = [col for col in range(max_col + 1) if available & (1 << col)]
            col = min(candidates, key=lambda c: (
                max(box_left - (c * cell + width), c * cell - box_right, 0),
                abs(c * cell + width / 2 - layout.width / 2), c,
            ))
            return col * cell, row * cell
    return None


def choose_detail_groups(
    items: list[BlockItem], max_width: float, plot_scale: float,
    spec_size: tuple[float, float], details: list[tuple[float, float]],
    arrangement: Arrangement, *, title_width: float = 0,
) -> tuple[DetailGroup, ...]:
    """Prefer groups near the spec box within 5% of the smallest block (DT1.3)."""
    n = len(details)
    header = (DetailGroup("header", n, (n,)),)
    if arrangement.spec != "above" or arrangement.pair is not None:
        return header
    base = _layout_room_views(items, (0, 0), max_width, plot_scale, spec_size, arrangement)
    header_layout = _layout_room_views(items, (0, 0), max_width, plot_scale,
                                       spec_header_size(spec_size, plot_scale, details), arrangement)
    header_area = header_layout.width * header_layout.height
    valid = [(header_area, (1, 0, 1, (0,), n), header)]
    occupied_cache, spot_cache = {}, {}

    def variants(count):
        for rank, rows in enumerate(detail_group_shapes(count)):
            for place in ("tucked", "right", "left", "wide_right", "wide_left"):
                # Side groups may stack rows too, so a tall block can keep its details
                # beside the box within the views' width (DT1.6).
                yield DetailGroup(place, count, rows), rank

    candidates = [((group,), (rank,), n) for group, rank in variants(n)]
    for k in range(1, n):
        candidates.extend(((first, second), (a, b), k)
                          for first, a in variants(k) for second, b in variants(n - k)
                          if not (second.place.endswith("left") and first.place != "left"
                                  and first.place != "wide_left"))
    for groups, ranks, split in candidates:
        layout, rectangles = _place_detail_groups(base, spec_size, details, groups, (0, 0), plot_scale,
                                                  title_width=title_width)
        # A box slide leaves the views fixed; only overhang growth shifts them.
        shift = (layout.spec_origin[0] - base.spec_origin[0]
                 if layout.width > base.width + PACK_TOLERANCE else 0)
        if any(group.place in ("left", "right")
               and (x - shift < -PACK_TOLERANCE or x - shift + w > base.width + PACK_TOLERANCE)
               for group, (x, _, w, _) in zip(groups, rectangles)):
            continue
        wide = any(group.place.startswith("wide_") for group in groups)
        area = layout.width * layout.height
        if wide and (layout.width > max_width or area > 1.1 * header_area):
            continue
        placed = [rect for group, rect in zip(groups, rectangles) if group.place != "tucked"]
        if len(placed) == 2:
            a, b = placed
            if a[0] < b[0] + b[2] and b[0] < a[0] + a[2]:
                continue
        resolved = list(groups)
        for index, group in enumerate(groups):
            if group.place != "tucked":
                continue
            key = (layout.width, layout.height, layout.spec_origin)
            if key not in occupied_cache:
                occupied_cache[key] = _detail_occupied_rows(items, layout, spec_size, (0, 0), plot_scale,
                                                            title_width=title_width)
            size = rectangles[index][2:]
            spot_key = (key, size, tuple(placed))
            if spot_key not in spot_cache:
                spot_cache[spot_key] = _tucked_detail_spot(
                    size, layout, spec_size, occupied_cache[key], placed, (0, 0), plot_scale)
            spot = spot_cache[spot_key]
            if spot is None:
                break
            resolved[index] = replace(group, x=spot[0], y=spot[1])
            placed.append((spot[0], -spot[1], *size))
        else:
            box_x, box_y = layout.spec_origin
            distance = max(hypot(
                max(0, x - box_x - spec_size[0], box_x - x - w),
                max(0, y - h - box_y, box_y - spec_size[1] - y),
            ) for x, y, w, h in placed)
            score = (0, distance, len(groups), ranks, split)
            valid.append((area, score, tuple(resolved)))
    min_area = min(area for area, _, _ in valid)
    pool = [candidate for candidate in valid if candidate[0] <= min_area * 1.05]
    return min(pool, key=lambda candidate: candidate[1])[2]


def layout_room_block(
    items: list[BlockItem], top_left: tuple[float, float], max_width: float, plot_scale: float,
    spec_size: tuple[float, float] | None = None, arrangement: Arrangement | None = None,
    spread_width: float | None = None, details: list[tuple[float, float]] | None = None,
    *, title_width: float = 0,
) -> BlockLayout:
    """Lay out views and independently placed detail groups in model inches."""
    if arrangement is None:
        arrangement = Arrangement(_greedy_room_rows(items, max_width, plot_scale, top_left[0]))
    if not details or spec_size is None:
        return _layout_room_views(items, top_left, max_width, plot_scale, spec_size,
                                   arrangement, spread_width)
    groups = arrangement.details
    if groups is None:
        groups = choose_detail_groups(items, max_width, plot_scale, spec_size, details, arrangement,
                                       title_width=title_width)
        arrangement = replace(arrangement, details=groups)
    if groups[0].place == "header":
        layout = _layout_room_views(items, top_left, max_width, plot_scale,
                                    spec_header_size(spec_size, plot_scale, details), arrangement, spread_width)
        x, y = layout.spec_origin
        origins = tuple((x + spec_size[0] + .5 * plot_scale + dx, y - dy)
                        for dx, dy in _detail_offsets(details, (len(details),), plot_scale))
        return replace(layout, details=origins,
                       title_anchor=(x + spec_size[0] / 2, layout.title_anchor[1]))
    slide = True
    if any(group.place == "tucked" for group in groups):
        spread_width = None
    elif spread_width is not None:
        tight = _layout_room_views(items, top_left, max_width, plot_scale, spec_size, arrangement)
        reaches = {"left": 0, "right": 0}
        index = 0
        for group in groups:
            width, _ = detail_group_size(details[index:index + group.count], group.rows, plot_scale)
            side = "left" if group.place.endswith("left") else "right"
            reaches[side] = max(reaches[side], .5 * plot_scale + width)
            index += group.count
        if spec_size[0] + sum(reaches.values()) > tight.width + PACK_TOLERANCE:
            # Overhanging units keep the centred-box inversion even if spreading
            # makes enough room for a slide in this call.
            slide = False
            spread_width = min(spread_width, *(2 * (spread_width - spec_size[0] / 2 - reach)
                                               for reach in reaches.values() if reach))
    base = _layout_room_views(items, top_left, max_width, plot_scale, spec_size,
                              arrangement, spread_width)
    return _place_detail_groups(base, spec_size, details, groups, top_left, plot_scale,
                                title_width=title_width, slide=slide)[0]


def room_block_options(
    items: list[BlockItem], plot_scale: float, spec_size: tuple[float, float] | None = None,
    *, details: list[tuple[float, float]] | None = None, template: SheetTemplate = ARCH_D,
    title_width: float = 0,
) -> list[tuple[Arrangement, tuple[float, float]]]:
    """Prefer fitting projection pairs (spec above, then beside), then greedy and plain/tucked arrangements."""
    max_width = template.drawable_width * plot_scale

    def measure(arrangement):
        if details and spec_size is not None:
            arrangement = replace(arrangement, details=choose_detail_groups(
                items, max_width, plot_scale, spec_size, details, arrangement, title_width=title_width))
        layout = layout_room_block(items, (0, 0), max_width, plot_scale,
                                   spec_size=spec_size, arrangement=arrangement, details=details,
                                   title_width=title_width)
        return arrangement, (layout.width / plot_scale, layout.height / plot_scale)

    pairs = []
    elevations = [index for index, item in enumerate(items) if item.kind == "elevation"]
    aligned = next((index for index in elevations if items[index].plan_x is not None), None)
    if any(item.kind == "plan" for item in items) and 1 <= len(elevations) <= 2 and aligned is not None:
        for spec in (("above", "side") if spec_size is not None else ("above",)):
            option = measure(Arrangement(spec=spec, pair=aligned))
            width, height = option[1]
            if width <= template.drawable_width + PACK_TOLERANCE and height <= template.drawable_height + PACK_TOLERANCE:
                pairs.append(option)

    greedy = _greedy_room_rows(items, max_width, plot_scale)
    arrangements = [Arrangement(greedy)]
    if 0 < len(items) <= 12:
        for breaks in product((False, True), repeat=len(items) - 1):
            rows = [[0]]
            for index, split in enumerate(breaks, start=1):
                if split:
                    rows.append([])
                rows[-1].append(index)
            arrangement = Arrangement(tuple(tuple(row) for row in rows))
            if arrangement != arrangements[0]:
                arrangements.append(arrangement)
    plain = list(dict.fromkeys(
        candidate for arrangement in arrangements
        for candidate in (arrangement, Arrangement(fill_tail(
            items, arrangement.rows, max_width, plot_scale,
        )))
    ))
    candidates = plain[:]
    if spec_size is not None and len(items) <= 12:
        candidates.extend(Arrangement(arrangement.rows, "tucked") for arrangement in plain)
    options = [measure(candidates[0])]
    for arrangement in candidates[1:]:
        try:
            option = measure(arrangement)
        except ValueError:
            continue  # This tucked arrangement has no clear spot.
        width, height = option[1]
        if width > template.drawable_width + PACK_TOLERANCE or height > template.drawable_height + PACK_TOLERANCE:
            continue
        if any(abs(width - w) <= PACK_TOLERANCE and abs(height - h) <= PACK_TOLERANCE
               for _, (w, h) in options):
            continue
        options.append(option)
    remaining = [
        option for option in options[1:]
        if not any(w <= option[1][0] and h <= option[1][1]
                   and (w < option[1][0] or h < option[1][1])
                   for _, (w, h) in options)
    ]
    remaining.sort(key=lambda option: (option[0].spec == "tucked", -option[1][0],
                                       option[1][1], option[0].rows))
    return pairs + options[:1] + remaining[:OPTION_LIMIT - 1]


def _spec_value(value: str) -> str:
    return value.strip().upper() or "TBD"


def _wrap_spec_value(value: str, height: float) -> list[str]:
    font = fonts.make_font(TEXT_FONT, height)
    lines = []
    for word in _spec_value(value).split():
        if lines and font.text_width(f"{lines[-1]} {word}") <= 1.125:
            lines[-1] += f" {word}"
        else:
            lines.append(word)
    return lines


def _sketch_bodies(sketch: PayloadDoorSketch) -> list:
    """Clip each flattened wood loop at the open edge, before cutting profiles."""
    bodies = []
    for loop in sketch.body:
        polygon = Polygon(flatten_outline(loop.points)[0])
        min_x, min_y, _, max_y = polygon.bounds
        clip = box(min(min_x, sketch.openX) - 1, min_y - 1, sketch.openX, max_y + 1)
        bodies.append(polygon.intersection(clip))
    return bodies


@dataclass
class _SketchLayout:
    """Paper placements relative to the sketch's left/top, with y increasing up."""

    bounds: tuple[float, float, float, float]
    outside_text: dict[int, tuple[float, float]]
    shared_ticks: set[int]
    labels: list[list[tuple[str, float, float, TextEntityAlignment]]]
    top: float
    bottom: float


def _sketch_layout(sketch: PayloadDoorSketch) -> _SketchLayout:
    """Measure nominal content heights using the same placements as the drawing."""
    geometry = unary_union([
        *_sketch_bodies(sketch),
        *(Polygon(flatten_outline(loop.points)[0]) for loop in sketch.applied),
    ])
    bounds = geometry.bounds if not geometry.is_empty else (sketch.openX, 0, sketch.openX, 0)
    layout = _SketchLayout(bounds, {}, set(), [], 0, (bounds[1] - bounds[3]) * 0.5)
    dim_font = fonts.make_font(TEXT_FONT, 3 / 32)
    top_text = 0
    for side in ("top", "bottom"):
        placed = []
        previous_end = None
        for index, dim in ((i, d) for i, d in enumerate(sketch.dims) if d.side == side):
            start, end = ((x - bounds[0]) * 0.5 for x in (dim.start, dim.end))
            y = 3 / 32 if side == "top" else (bounds[1] - bounds[3]) * 0.5 - 3 / 32
            width = dim_font.text_width(dim.text)
            x = (start + end) / 2
            outside = width + 1 / 16 > end - start
            if outside:
                x = start - 1 / 16 - width / 2 if previous_end is None else end + 1 / 16 + width / 2
                while any(x - width / 2 - 1 / 32 < x1 and x + width / 2 + 1 / 32 > x0
                          and y - 3 / 64 < y1 and y + 3 / 64 > y0
                          for x0, y0, x1, y1 in placed):
                    y += 5 / 32 if side == "top" else -5 / 32
                layout.outside_text[index] = (x, y)
            placed.append((x - width / 2 - 1 / 32, y - 3 / 64,
                           x + width / 2 + 1 / 32, y + 3 / 64))
            if previous_end is not None and abs(dim.start - previous_end) <= 1e-6:
                layout.shared_ticks.add(index)
            previous_end = dim.end
            layout.top = max(layout.top, y + 3 / 64)
            layout.bottom = min(layout.bottom, y - 3 / 64)
            if side == "top":
                top_text = max(top_text, y + 3 / 64)

    top_dims = [dim for dim in sketch.dims if dim.side == "top"]
    font = fonts.make_font(TEXT_FONT, SKETCH_LABEL_HEIGHT)
    natural_labels = []
    for label in sketch.labels:
        x = ((label.x0 + label.x1) / 2 - bounds[0]) * 0.5
        width = font.text_width(label.text)
        centered = x - width / 2 >= 0
        text_left = max(x - width / 2, -1 / 4)
        y = (label.top - bounds[3]) * 0.5 + 1 / 32
        if top_dims and (text_left < (top_dims[-1].end - bounds[0]) * 0.5
                         and text_left + width > (top_dims[0].start - bounds[0]) * 0.5):
            y = max(y, 3 / 16, top_text + 1 / 32)
        natural_labels.append((label.text, text_left, y, width, centered))

    pad = SKETCH_LABEL_GAP
    line_pitch = 1.5 * SKETCH_LABEL_HEIGHT
    wrapped_labels = []
    for index, (text, text_left, y, width, centered) in enumerate(natural_labels):
        lines = [text]
        words = text.split()
        if len(words) > 1 and index + 1 < len(natural_labels):
            _, next_left, next_y, next_width, _ = natural_labels[index + 1]
            if (text_left < next_left + next_width + pad
                    and text_left + width + pad > next_left + SKETCH_LABEL_SCOOT
                    and y < next_y + SKETCH_LABEL_HEIGHT and y + SKETCH_LABEL_HEIGHT > next_y):
                available = next_left + SKETCH_LABEL_SCOOT - pad - text_left
                lines = []
                for word in words:
                    if lines and font.text_width(f"{lines[-1]} {word}") <= available:
                        lines[-1] += f" {word}"
                    else:
                        lines.append(word)
                wrapped_width = max(font.text_width(line) for line in lines)
                if centered:
                    text_left += (width - wrapped_width) / 2
                width = wrapped_width
        wrapped_labels.append((lines, text_left, y, width, centered))

    label_boxes = []
    open_edge = (sketch.openX - bounds[0]) * 0.5
    for lines, text_left, y, width, centered in wrapped_labels:
        height = len(lines) * line_pitch if len(lines) > 1 else SKETCH_LABEL_HEIGHT
        while True:
            # Try the smallest rightward slide on this row before raising the label.
            shifted_left = text_left
            while overlaps := [
                x1 for x0, y0, x1, y1 in label_boxes
                if shifted_left < x1 + pad and shifted_left + width + pad > x0
                and y < y1 and y + height > y0
            ]:
                shifted_left = max(overlaps) + pad
                if shifted_left - text_left > 1 / 2 or shifted_left + width > open_edge:
                    y += 5 / 32
                    break
            else:
                text_left = shifted_left
                break
        label_boxes.append((text_left, y, text_left + width, y + height))
        layout.labels.append([
            (text, text_left + width / 2 if centered else text_left,
             y + (len(lines) - index - 1) * line_pitch,
             TextEntityAlignment.CENTER if centered else TextEntityAlignment.LEFT)
            for index, text in enumerate(lines)
        ])
        layout.top = max(layout.top, y + height)
    return layout


def _door_detail_rows(spec: PayloadSheetSpec):
    """Return content placements, optional heading baselines and height in paper inches."""
    if not spec.doorSketches and not spec.doorHeadings:
        return ([(label, 1.3185 + index * 0.208, None, None, None)
                 for index, label in enumerate(spec.doorDetail)],
                max(2.0, 1.3185 + (len(spec.doorDetail) - 1) * 0.208 + 0.375))
    rows = []
    cursor = 1.113 + 3 / 16
    row_gap = 3 / 8 + 3 / 16 if spec.doorHeadings else 1 / 4
    for index, label in enumerate(spec.doorDetail):
        sketch = spec.doorSketches[index] if spec.doorSketches else None
        layout = _sketch_layout(sketch) if sketch is not None else None
        heading = cursor - 3 / 16 if spec.doorHeadings else None
        baseline = cursor + (layout.top if layout else 3 / 32)
        rows.append((label, baseline, sketch, layout, heading))
        cursor = baseline - (layout.bottom if layout else 0) + row_gap
    needed = cursor - row_gap + 3 / 16
    shift = max(0, 2 - needed) / 2
    return ([(label, baseline + shift, sketch, layout,
              heading + shift if heading is not None else None)
             for label, baseline, sketch, layout, heading in rows], max(2.0, needed))


def _sketch_paper_width(sketch: PayloadDoorSketch, bounds) -> float:
    """Rightmost sketch/dimension x measured from the specification box's left."""
    font = fonts.make_font(TEXT_FONT, 3 / 32)
    return 11 / 16 + (sketch.openX - bounds[0]) * 0.5 + max(
        (3 / 16 + font.text_width(dim.text) / 2 for dim in sketch.dims if dim.side == "right"),
        default=0,
    )


def _draw_door_sketch(doc: Drawing, sketch: PayloadDoorSketch, layout: _SketchLayout,
                      left: float, sketch_top: float, plot_scale: float) -> None:
    """Draw section wood with an open edge, applied arcs and true-inch dimensions."""
    k = 0.5 * plot_scale
    bounds = layout.bounds
    origin_x = left - bounds[0] * k
    origin_y = sketch_top - bounds[3] * k

    def point(x, y):
        return origin_x + x * k, origin_y + y * k

    msp = doc.modelspace()
    cuts = unary_union([Polygon(flatten_outline(loop.points)[0]) for loop in sketch.cuts])
    for body in _sketch_bodies(sketch):
        wood = body.difference(cuts)
        if wood.is_empty:
            continue
        boundary = wood.boundary
        segments = []
        for ring in getattr(boundary, "geoms", (boundary,)):
            coords = list(ring.coords)
            segments.extend(
                (start, end) for start, end in zip(coords, coords[1:])
                if not (abs(start[0] - sketch.openX) <= 1e-6
                        and abs(end[0] - sketch.openX) <= 1e-6)
            )
        if segments:
            merged = linemerge(segments)
            for line in getattr(merged, "geoms", (merged,)):
                coords = list(line.coords)
                msp.add_lwpolyline([point(x, y) for x, y in (coords[:-1] if line.is_ring else coords)],
                                   close=line.is_ring, dxfattribs={"layer": "SPEC"})
    for loop in sketch.applied:
        msp.add_lwpolyline([
            (*point(*p[:2]), p[2] if len(p) == 3 else 0) for p in loop.points
        ], format="xyb", close=True, dxfattribs={"layer": "SPEC"})
    label_height = SKETCH_LABEL_HEIGHT * plot_scale
    for lines in layout.labels:
        for text, x, y, alignment in lines:
            msp.add_text(text, dxfattribs={
                "layer": "SPEC", "style": TEXT_STYLE, "height": label_height,
            }).set_placement((left + x * plot_scale, sketch_top + y * plot_scale), align=alignment)

    for index, dim in enumerate(sketch.dims):
        if dim.side in ("bottom", "top"):
            top_side = dim.side == "top"
            bound_y = bounds[3] if top_side else bounds[1]
            p1, p2 = point(dim.start, bound_y), point(dim.end, bound_y)
            base = (p1[0], p1[1] + (3 / 32 if top_side else -3 / 32) * plot_scale)
            angle = 0
        else:
            left_side = dim.side == "left"
            extension_x = bounds[0] if left_side else sketch.openX
            p1, p2 = point(extension_x, dim.start), point(extension_x, dim.end)
            offset = -1 / 4 if left_side else 3 / 16
            base = (p1[0] + offset * plot_scale, p1[1])
            angle = 90
        overrides = {"dimlfac": 1 / k, "dimtih": 1, "dimtoh": 1, "dimtix": 1,
                     "dimtsz": doc.dimstyles.get(DIMSTYLE).dxf.dimtsz / 2}
        if index in layout.shared_ticks:
            overrides.update(suppress_arrow1=True, dimse1=1)
        override = msp.add_linear_dim(
            base=base, p1=p1, p2=p2, angle=angle,
            dimstyle=DIMSTYLE, text=dim.text,
            override=overrides,
            dxfattribs={"layer": "SPEC"},
        )
        if index in layout.outside_text:
            x, y = layout.outside_text[index]
            override.set_location((left + x * plot_scale, sketch_top + y * plot_scale), leader=False)
        override.render()
        override.dimension.dxf.text = "<>"


def spec_box_size(spec: PayloadSheetSpec, plot_scale: float) -> tuple[float, float]:
    """Measure the specification box and warning space in model inches."""
    right_column = spec.interiors is not None or spec.drawers is not None
    left_width = SPEC_WIDTH - (SPEC_COLUMN_WIDTH if right_column else 0)
    slot = left_width - 0.125 - 0.855
    font = fonts.make_font(TEXT_FONT, SPEC_VALUE_HEIGHT)
    width = SPEC_WIDE_WIDTH if any(
        font.text_width(_spec_value(value)) > slot for value in (spec.wood, spec.finish)
    ) else SPEC_WIDTH
    rows, detail_height = _door_detail_rows(spec)
    height = 1.0 if not spec.doorDetail and not right_column else detail_height
    for _, _, sketch, layout, _ in rows:
        if sketch is not None and _sketch_paper_width(sketch, layout.bounds) > left_width - 0.125:
            width = SPEC_WIDE_WIDTH
    if spec.doorVerify:
        height += SPEC_VERIFY_ALLOWANCE
    return width * plot_scale, height * plot_scale


def _detail_span(detail: PayloadDetail) -> tuple[float, float]:
    """Measure drawing bounds in paper inches relative to the window's left."""
    left, right = 0, (detail.window.maxX - detail.window.minX) * 0.25
    font = fonts.make_font(TEXT_FONT, 3 / 32)
    for label in detail.labels:
        x = (label.at[0] - detail.window.minX) * 0.25
        width = font.text_width(label.text)
        text_left = x - width if label.align == "right" else x
        left, right = min(left, text_left), max(right, text_left + width)
    return left, right


def detail_size(detail: PayloadDetail) -> tuple[float, float]:
    """Measure a detail including its labels and captions in paper inches (DT1)."""
    left, right = _detail_span(detail)
    width = max(right - left,
                fonts.make_font(TITLE_FONT, VIEW_TITLE_HEIGHT).text_width(detail.title),
                fonts.make_font(TEXT_FONT, 1 / 8).text_width(detail.subtitle))
    height = (detail.window.maxY - detail.window.minY) * 0.25 + 3 / 8 + 1 / 16
    if detail.subtitle:
        height += 1 / 4
    if detail.verify:
        width = max(width, fonts.make_font(TEXT_FONT, VERIFY_TEXT_HEIGHT).text_width("VERIFY"))
        height += DETAIL_VERIFY_ALLOWANCE
    return width, height


def spec_header_size(
    spec: PayloadSheetSpec | tuple[float, float], plot_scale: float,
    details: list[tuple[float, float]] | None = None,
) -> tuple[float, float]:
    """Measure the box plus a detail row, used by the header fallback only."""
    if isinstance(spec, PayloadSheetSpec):
        details = [tuple(value * plot_scale for value in detail_size(detail)) for detail in spec.details]
        spec = spec_box_size(spec, plot_scale)
    if not details:
        return spec
    width, height = detail_group_size(details, (len(details),), plot_scale)
    return spec[0] + .5 * plot_scale + width, max(spec[1], height)


def _detail_components(geometry, kind):
    """Yield only the requested geometry type, including split clipping results."""
    if geometry.is_empty:
        return
    if geometry.geom_type == kind:
        yield geometry
    else:
        for component in getattr(geometry, "geoms", ()):
            yield from _detail_components(component, kind)


def _draw_detail(doc: Drawing, detail: PayloadDetail, left: float, top: float,
                 plot_scale: float) -> None:
    """Draw section geometry clipped at open window edges, then annotations."""
    width, _ = detail_size(detail)
    span_left, span_right = _detail_span(detail)
    window = detail.window
    k = 0.25 * plot_scale
    origin_x = left + ((width - (span_right - span_left)) / 2 - span_left) * plot_scale

    def point(x, y):
        return origin_x + (x - window.minX) * k, top + (y - window.maxY) * k

    clip = box(window.minX, window.minY, window.maxX, window.maxY)
    msp = doc.modelspace()
    parts = [(part, list(_detail_components(
        Polygon(flatten_outline(part.loop.points)[0]).intersection(clip), "Polygon",
    ))) for part in detail.parts]
    for part, polygons in parts:
        if part.fill == "grey":
            for polygon in polygons:
                hatch = msp.add_hatch(color=9, dxfattribs={"layer": "SPEC"})
                hatch.paths.add_polyline_path(
                    [point(x, y) for x, y in polygon.exterior.coords], is_closed=True, flags=1,
                )
                for ring in polygon.interiors:
                    hatch.paths.add_polyline_path(
                        [point(x, y) for x, y in ring.coords], is_closed=True, flags=16,
                    )
    for _, polygons in parts:
        segments = []
        for polygon in polygons:
            for ring in (polygon.exterior, *polygon.interiors):
                coords = list(ring.coords)
                segments.extend(
                    (start, end) for start, end in zip(coords, coords[1:])
                    if not any(abs(start[axis] - edge) <= 1e-6 and abs(end[axis] - edge) <= 1e-6
                               for axis, edge in ((0, window.minX), (0, window.maxX),
                                                  (1, window.minY), (1, window.maxY)))
                )
        if segments:
            for line in _detail_components(linemerge(segments), "LineString"):
                coords = list(line.coords)
                msp.add_lwpolyline(
                    [point(x, y) for x, y in (coords[:-1] if line.is_ring else coords)],
                    close=line.is_ring, dxfattribs={"layer": "SPEC"},
                )
    for line in detail.lines:
        for segment in _detail_components(LineString([line.start, line.end]).intersection(clip), "LineString"):
            msp.add_line(point(*segment.coords[0]), point(*segment.coords[-1]), dxfattribs={"layer": "SPEC"})
    font = fonts.make_font(TEXT_FONT, 3 / 32)
    for label in detail.labels:
        x, y = point(*label.at)
        text_width = font.text_width(label.text) * plot_scale
        text_left = x - text_width if label.align == "right" else x
        msp.add_text(label.text, dxfattribs={
            "layer": "SPEC", "style": TEXT_STYLE, "height": 3 / 32 * plot_scale,
        }).set_placement((x, y), align=(TextEntityAlignment.MIDDLE_RIGHT if label.align == "right"
                                       else TextEntityAlignment.MIDDLE_LEFT))
        if label.leader == "below":
            leader_x = text_left + text_width / 2
            leader_y = y - (3 / 64 + 1 / 32) * plot_scale
        elif label.leader == "above":
            leader_x = point(*label.target)[0]
            leader_y = y + (3 / 64 + 1 / 32) * plot_scale
        else:
            leader_x = (text_left - 1 / 32 * plot_scale if label.target[0] < label.at[0]
                        else text_left + text_width + 1 / 32 * plot_scale)
            leader_y = y
        msp.add_lwpolyline([(leader_x, leader_y, LEADER_BULGE), (*point(*label.target), 0)],
                           format="xyb", dxfattribs={"layer": "SPEC"})
    if detail.unknownAt is not None:
        msp.add_text("?", dxfattribs={
            "layer": "SPEC", "style": TEXT_STYLE, "height": 3 / 16 * plot_scale, "color": 1,
        }).set_placement(point(*detail.unknownAt), align=TextEntityAlignment.MIDDLE_CENTER)
    for dim in detail.dims:
        p1, p2 = point(*dim.p1), point(*dim.p2)
        base = point(dim.p1[0], dim.at) if dim.angle == 0 else point(dim.at, dim.p1[1])
        override = msp.add_linear_dim(
            base=base, p1=p1, p2=p2, angle=dim.angle, dimstyle=DIMSTYLE, text=dim.text,
            override={"dimlfac": 1 / k, "dimtih": 1, "dimtoh": 1}, dxfattribs={"layer": "SPEC"},
        )
        override.render()
        override.dimension.dxf.text = "<>"
    title_y = top - ((window.maxY - window.minY) * 0.25 + 3 / 8) * plot_scale
    center = left + width / 2 * plot_scale
    _room_block_title(doc, detail.title, (center, title_y), VIEW_TITLE_HEIGHT, plot_scale,
                      align=TextEntityAlignment.CENTER)
    if detail.subtitle:
        msp.add_text(detail.subtitle, dxfattribs={
            "layer": "SPEC", "style": TEXT_STYLE, "height": 1 / 8 * plot_scale,
            "color": 1 if detail.subtitle == "TBD" else 256,
        }).set_placement((center, title_y - 1 / 4 * plot_scale), align=TextEntityAlignment.CENTER)
    if detail.verify:
        verify_y = title_y - ((1 / 4 if detail.subtitle else 0) + DETAIL_VERIFY_ALLOWANCE) * plot_scale
        msp.add_text("VERIFY", dxfattribs={
            "layer": "SPEC", "style": TEXT_STYLE, "height": VERIFY_TEXT_HEIGHT * plot_scale, "color": 1,
        }).set_placement((center, verify_y), align=TextEntityAlignment.CENTER)


def _draw_spec_box(doc: Drawing, spec: PayloadSheetSpec,
                   top_left: tuple[float, float], plot_scale: float) -> None:
    width, height = spec_box_size(spec, plot_scale)
    if spec.doorVerify:
        height -= SPEC_VERIFY_ALLOWANCE * plot_scale
    left, top = top_left
    right, bottom = left + width, top - height
    right_column = spec.interiors is not None or spec.drawers is not None
    divider = right - SPEC_COLUMN_WIDTH * plot_scale if right_column else right
    left_width = (divider - left) / plot_scale
    msp = doc.modelspace()
    radius, bulge = SPEC_RADIUS * plot_scale, tan(pi / 8)
    msp.add_lwpolyline([
        (left + radius, top, bulge), (left, top - radius, 0),
        (left, bottom + radius, bulge), (left + radius, bottom, 0),
        (right - radius, bottom, bulge), (right, bottom + radius, 0),
        (right, top - radius, bulge), (right - radius, top, 0),
    ], format="xyb", close=True, dxfattribs={"layer": "SPEC"})
    if spec.doorVerify:
        msp.add_text(spec.doorVerify, dxfattribs={
            "layer": "SPEC", "style": TEXT_STYLE, "height": VERIFY_TEXT_HEIGHT * plot_scale, "color": 1,
        }).set_placement((left + width / 2, bottom - 1 / 4 * plot_scale),
                         align=TextEntityAlignment.MIDDLE_CENTER)
    if right_column:
        msp.add_line((divider, top - radius), (divider, bottom + radius),
                     dxfattribs={"layer": "SPEC", "lineweight": 9})

    def text(value, x, down, text_height, *, label=False, center=False, slot=None):
        value = value if label else _spec_value(value)
        font = TITLE_FONT if label else TEXT_FONT
        measured = fonts.make_font(font, text_height).text_width(value) if slot is not None else 0
        width_factor = max(0.5, slot / measured) if slot is not None and measured > slot else 1.0
        msp.add_text(value, dxfattribs={
            "layer": "SPEC", "style": TITLE_STYLE if label else TEXT_STYLE,
            "height": text_height * plot_scale, "width": width_factor,
            "color": 1 if value == "TBD" else 256,
        }).set_placement((left + x * plot_scale, top - down * plot_scale),
                         align=TextEntityAlignment.CENTER if center else TextEntityAlignment.LEFT)

    for label, value, label_down, value_down, line_down in (
        ("Wood:", spec.wood, 0.388, 0.370, 0.376),
        ("Finish:", spec.finish, 0.746, 0.745, 0.751),
    ):
        text(label, 0.125, label_down, SPEC_TEXT, label=True)
        text(value, 0.875, value_down, SPEC_VALUE_HEIGHT, slot=left_width - 0.125 - 0.855)
        msp.add_line((left + 0.855 * plot_scale, top - line_down * plot_scale),
                     (divider - 0.125 * plot_scale, top - line_down * plot_scale),
                     dxfattribs={"layer": "SPEC"})
    if spec.doorDetail:
        if not spec.doorHeadings:
            text("Door/Drawer Detail:", 0.125, 1.113, SPEC_TEXT, label=True)
        center = 2.25 + (width / plot_scale - SPEC_WIDTH) / 2
        rows, _ = _door_detail_rows(spec)
        for index, (value, cursor, sketch, layout, heading) in enumerate(rows):
            if heading is not None:
                text(spec.doorHeadings[index], 0.125, heading, SPEC_TEXT,
                     label=True, slot=left_width - 1 / 4)
            if sketch is not None:
                _draw_door_sketch(doc, sketch, layout, left + 11 / 16 * plot_scale,
                                  top - cursor * plot_scale, plot_scale)
                if spec.doorLabels:
                    label = spec.doorLabels[index]
                    measured = fonts.make_font(TEXT_FONT, 3 / 32).text_width(label)
                    width_factor = max(0.5, (1 / 4) / measured) if measured > 1 / 4 else 1.0
                    middle_down = cursor + (layout.bounds[3] - layout.bounds[1]) * 0.25
                    msp.add_text(label, dxfattribs={
                        "layer": "SPEC", "style": TEXT_STYLE, "height": 3 / 32 * plot_scale,
                        "width": width_factor, "color": 256,
                    }).set_placement((left + 1 / 8 * plot_scale, top - middle_down * plot_scale),
                                     align=TextEntityAlignment.MIDDLE_LEFT)
            else:
                text(value, center, cursor, 3 / 32,
                     center=True, slot=left_width - 0.125 - 0.25)
    cx = left_width + SPEC_COLUMN_WIDTH / 2
    if spec.interiors is not None:
        text("Interiors:", cx, 0.388, SPEC_TEXT, label=True, center=True)
        lines = _wrap_spec_value(spec.interiors, 7 / 64)
        spacing = min(0.208, 0.5 / (len(lines) - 1)) if len(lines) > 1 else 0.208
        for index, value in enumerate(lines):
            text(value, cx, 0.5875 + index * spacing, 7 / 64, center=True)
    if spec.drawers is not None:
        text("Drawers:", cx, 1.388, SPEC_TEXT, label=True, center=True)
        for index, value in enumerate(_wrap_spec_value(spec.drawers, SPEC_VALUE_HEIGHT)):
            text(value, cx, 1.61 + index * 0.21, SPEC_VALUE_HEIGHT, center=True)


def sheet_scale_label(plot_scale: float) -> str:
    """The shop's scale value, without the separate SCALE label."""
    architectural = {12: '1', 16: '3/4', 24: '1/2', 32: '3/8', 48: '1/4'}
    if plot_scale in architectural:
        return f'{architectural[plot_scale]}" = 1\''
    return f"1:{plot_scale:g}"


def _title_text(doc, text, anchor, height, plot_scale, *, slot, rotation=0,
                align=TextEntityAlignment.CENTER, title_font=False):
    if not text:
        return
    width = 1.0
    measured = fonts.make_font(TITLE_FONT if title_font else TEXT_FONT, height).text_width(text)
    if measured > slot:
        width = max(0.5, slot / measured)
    entity = doc.modelspace().add_text(text, dxfattribs={
        "layer": "TITLE", "style": TITLE_STYLE if title_font else TEXT_STYLE, "height": height * plot_scale,
        "rotation": rotation, "width": width,
    })
    entity.set_placement(tuple(value * plot_scale for value in anchor), align=align)


def _draw_template(doc: Drawing, sheet: PayloadSheet, plot_scale: float,
                   *, template: SheetTemplate = ARCH_D) -> None:
    msp = doc.modelspace()
    for start, end in template.border_lines:
        msp.add_line(tuple(v * plot_scale for v in start), tuple(v * plot_scale for v in end),
                     dxfattribs={"layer": "BORDER"})
    for center, radius, start, end in template.border_arcs:
        msp.add_arc(tuple(v * plot_scale for v in center), radius * plot_scale, start, end,
                    dxfattribs={"layer": "BORDER"})

    values = {"jobTitle": sheet.jobTitle.upper(), "jobAddress": sheet.jobAddress,
              "date": sheet.date, "scale": sheet_scale_label(plot_scale), "page": sheet.page}
    revision = template.revision_line
    revisions = tuple(
        replace(revision, text=text,
                anchor=(revision.anchor[0], revision.anchor[1] - template.revision_pitch * n))
        for n, text in enumerate(sheet.revisions[-template.revision_max:])
    )
    for field in (*template.title_fields, *revisions):
        _title_text(doc, values[field.value] if field.value else field.text,
                    field.anchor, field.height, plot_scale, rotation=field.rotation,
                    slot=field.slot, align=field.align, title_font=field.title_font)


def room_title_width(room_name: str, plot_scale: float) -> float:
    """Measure the drawn uppercase room title in model inches."""
    return fonts.make_font(TITLE_FONT, ROOM_TITLE_HEIGHT).text_width(room_name.upper()) * plot_scale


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


def new_sheet_doc(sheet: PayloadSheet, plot_scale: float,
                  *, template: SheetTemplate = ARCH_D) -> Drawing:
    """Create the shared sheet template, title block and optional logo."""
    doc = create_dxf_document(include_sheet=True)
    add_dimstyle(doc, plot_scale)
    _draw_template(doc, sheet, plot_scale, template=template)
    if sheet.logoSvg is not None:
        add_logo(doc, sheet.logoSvg, plot_scale, template=template)
    return doc


def draw_room_block(
    doc: Drawing, views: list[tuple[BlockItem, Drawing]], spec: PayloadSheetSpec | None,
    plot_scale: float, *, room_name: str, top_left: tuple[float, float],
    arrangement: Arrangement | None = None, template: SheetTemplate = ARCH_D,
    spread_width: float | None = None,
) -> None:
    """Draw one full-size room block at its top left in model inches."""
    max_width = template.drawable_width * plot_scale
    spec_size = spec_box_size(spec, plot_scale) if spec is not None else None
    details = [tuple(value * plot_scale for value in detail_size(detail))
               for detail in spec.details] if spec is not None else None
    layout = layout_room_block([item for item, _ in views], top_left, max_width, plot_scale,
                               spec_size=spec_size, arrangement=arrangement,
                               spread_width=spread_width, details=details,
                               title_width=room_title_width(room_name, plot_scale))
    if layout.width > max_width or layout.height > template.drawable_height * plot_scale:
        logger.warning("Sheet room block %s exceeds the drawable area; keeping it full size", room_name)
    for item, view in views:
        block = doc.blocks.new(item.name)
        loader = xref.Loader(view, doc, conflict_policy=xref.ConflictPolicy.KEEP)
        loader.load_modelspace(target_layout=block, filter_fn=lambda e: e.dxf.layer != "FRAME")
        loader.execute()
        doc.modelspace().add_blockref(item.name, layout.inserts[item.name])
    _room_block_title(
        doc, room_name.upper(), layout.title_anchor,
        ROOM_TITLE_HEIGHT, plot_scale, align=layout.title_align,
    )
    if spec is not None:
        _draw_spec_box(doc, spec, layout.spec_origin, plot_scale)
        for detail, (left, top) in zip(spec.details, layout.details):
            _draw_detail(doc, detail, left, top, plot_scale)
    for title, anchor in layout.titles:
        _room_block_title(doc, title, anchor, VIEW_TITLE_HEIGHT, plot_scale,
                          align=TextEntityAlignment.CENTER)


def make_sheet_doc(
    views: list[tuple[BlockItem, Drawing]], sheet: PayloadSheet, plot_scale: float,
    *, room_name: str = "", arrangement: Arrangement | None = None,
    template: SheetTemplate = ARCH_D,
    top_left: tuple[float, float] | None = None, spread_width: float | None = None,
) -> Drawing:
    """Draw a single room using an optional paper-inch position and drawn width."""
    doc = new_sheet_doc(sheet, plot_scale, template=template)
    if top_left is None:
        top_left = (template.drawable_left, template.drawable_top)
    draw_room_block(doc, views, sheet.spec, plot_scale, room_name=room_name,
                    top_left=tuple(value * plot_scale for value in top_left),
                    arrangement=arrangement, template=template,
                    spread_width=spread_width * plot_scale if spread_width is not None else None)
    frame_drawing(doc, plot_scale, padding=0)
    doc.update_extents()
    return doc


def make_sheet_page(
    blocks: list[tuple[RoomBlock, tuple[float, float]]], sheet: PayloadSheet, plot_scale: float,
    *, dividers: list[tuple[tuple[float, float], tuple[float, float]]],
    template: SheetTemplate = ARCH_D,
    spread_widths: list[float] | None = None,
) -> Drawing:
    """Build a numbered sheet-set page from blocks and dividers in paper inches."""
    doc = new_sheet_doc(sheet, plot_scale, template=template)
    for index, (block, top_left) in enumerate(blocks):
        draw_room_block(doc, block.views, block.spec, plot_scale, room_name=block.room_name,
                        top_left=tuple(value * plot_scale for value in top_left),
                        arrangement=block.arrangement, template=template,
                        spread_width=spread_widths[index] * plot_scale if spread_widths is not None else None)
    for start, end in dividers:
        doc.modelspace().add_line(
            tuple(value * plot_scale for value in start),
            tuple(value * plot_scale for value in end), dxfattribs={"layer": "DIVIDER"},
        )
    frame_drawing(doc, plot_scale, padding=0)
    doc.update_extents()
    return doc
