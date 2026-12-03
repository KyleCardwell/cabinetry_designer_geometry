"""Room blocks and specification boxes on a centred Arch D sheet (SL1, SL3, SL4.1)."""

import logging
from dataclasses import dataclass
from itertools import product
from math import ceil, floor, pi, tan
from typing import Literal

from ezdxf import bbox, xref
from ezdxf.document import Drawing
from ezdxf.enums import TextEntityAlignment
from ezdxf.fonts import fonts
from shapely.geometry import Polygon, box
from shapely.ops import linemerge, unary_union

from src.dxf.writer import (
    DIMSTYLE, TEXT_FONT, TEXT_STYLE, TITLE_FONT, TITLE_STYLE, add_dimstyle,
    create_dxf_document, frame_drawing,
)

from .arcs import flatten_outline
from .logo import add_logo
from .models import PayloadDoorSketch, PayloadSheet, PayloadSheetSpec


logger = logging.getLogger(__name__)

# Drawable area and packing distances in paper inches.
DRAWABLE_LEFT = -17.5
DRAWABLE_TOP = 11.5
DRAWABLE_WIDTH = 33.0625
DRAWABLE_HEIGHT = 23
DRAWABLE_RIGHT = DRAWABLE_LEFT + DRAWABLE_WIDTH
DRAWABLE_BOTTOM = DRAWABLE_TOP - DRAWABLE_HEIGHT
BLOCK_GAP = 1
DIVIDER_CLEAR = 0.5
PACK_TOLERANCE = 1e-6
OPTION_LIMIT = 6
PAGE_ROOM_LIMIT = 6

# Room-block distances in paper inches.
ROOM_TITLE_HEIGHT = 0.25
ROOM_TITLE_BAND = 0.875
VIEW_TITLE_HEIGHT = 0.25
VIEW_TITLE_DROP = 0.5
VIEW_GAP = 0.5
COLUMN_GAP = 1
ROW_GAP = 0.75
BLOCK_BOTTOM = 0.25
SPEC_WIDTH = 5.5
SPEC_WIDE_WIDTH = 6.75
SPEC_TEXT = 0.1875
SPEC_VALUE_HEIGHT = 9 / 64
SPEC_RADIUS = 0.125
SPEC_COLUMN_WIDTH = 1.25
SPEC_TOP = 0.40625
SPEC_GAP = 0.5
GRID = 0.25
CLEAR_CELLS = 2


@dataclass(frozen=True)
class Arrangement:
    """Item rows or a projection-pair elevation index, and the spec box placement."""

    rows: tuple[tuple[int, ...], ...] = ()
    spec: Literal["above", "tucked", "side"] = "above"
    pair: int | None = None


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


def pack_blocks(
    sizes: list[tuple[float, float]],
) -> tuple[list[tuple[int, float, float]], list[tuple[int, int, str]]]:
    """Shelf-pack paper-inch sizes in payload order, isolating oversized blocks."""
    placements, flags = [], []
    page, top, x, shelf_h, page_used = 1, DRAWABLE_TOP, DRAWABLE_LEFT, 0, False
    for index, (width, height) in enumerate(sizes):
        if width > DRAWABLE_WIDTH + PACK_TOLERANCE or height > DRAWABLE_HEIGHT + PACK_TOLERANCE:
            if page_used:
                page += 1
            placements.append((page, DRAWABLE_LEFT, DRAWABLE_TOP))
            flags.append((index, page, "tooBig"))
            page += 1
            top, x, shelf_h, page_used = DRAWABLE_TOP, DRAWABLE_LEFT, 0, False
            continue
        if x > DRAWABLE_LEFT and x + width > DRAWABLE_RIGHT + PACK_TOLERANCE:
            top -= shelf_h + BLOCK_GAP
            x, shelf_h = DRAWABLE_LEFT, 0
        if top - height < DRAWABLE_BOTTOM - PACK_TOLERANCE:
            page += 1
            top, x, shelf_h = DRAWABLE_TOP, DRAWABLE_LEFT, 0
        placements.append((page, x, top))
        x += width + BLOCK_GAP
        shelf_h = max(shelf_h, height)
        page_used = True
    return placements, flags


def block_dividers(
    sizes: list[tuple[float, float]], placements: list[tuple[int, float, float]],
) -> dict[int, list[tuple[tuple[float, float], tuple[float, float]]]]:
    """Return paper-inch lines between neighbours and shelves on each packed page."""
    shelves = {}
    lines = {page: [] for page, _, _ in placements}
    for (width, height), (page, left, top) in zip(sizes, placements):
        shelves.setdefault((page, top), []).append((left, width, height))
    last_shelf = {page: top for page, top in shelves}
    border_top = BORDER_LINES[0][0][1] - DIVIDER_CLEAR
    border_bottom = BORDER_LINES[1][0][1] + DIVIDER_CLEAR
    border_left = BORDER_LINES[2][0][0] + DIVIDER_CLEAR
    title_left = BORDER_LINES[6][0][0] - DIVIDER_CLEAR
    previous_bottom = {}
    for (page, top), blocks in shelves.items():
        bottom = top - max(height for _, _, height in blocks)
        divider_top = border_top
        if page in previous_bottom:
            y = previous_bottom[page] - BLOCK_GAP / 2
            lines[page].append(((border_left, y), (title_left, y)))
            divider_top = y - DIVIDER_CLEAR
        divider_bottom = (
            border_bottom if top == last_shelf[page]
            else bottom - BLOCK_GAP / 2 + DIVIDER_CLEAR
        )
        for left, width, _ in blocks[:-1]:
            x = left + width + BLOCK_GAP / 2
            lines[page].append(((x, divider_top), (x, divider_bottom)))
        previous_bottom[page] = bottom
    return lines


def _fit_page(
    options: list[list[tuple[float, float]]],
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
        packed, packed_flags = pack_blocks(sizes)
        if packed_flags or any(number != 1 for number, _, _ in packed):
            continue
        used_height = DRAWABLE_TOP - min(
            top - height for (_, _, top), (_, height) in zip(packed, sizes)
        )
        key = (sum(indexes), used_height, indexes)
        if best_key is None or key < best_key:
            best_key, best_fit = key, (indexes, packed)
    return best_fit


def pack_pages(
    options: list[list[tuple[float, float]]],
) -> tuple[list[int], list[tuple[int, float, float]], list[tuple[int, int, str]]]:
    """Choose layouts for the longest ordered group that fits each sheet page."""
    choices, placements, flags = [], [], []
    index, page = 0, 1
    while index < len(options):
        best = None
        for count in range(1, min(PAGE_ROOM_LIMIT, len(options) - index) + 1):
            rooms = options[index:index + count]
            best_fit = _fit_page(rooms)
            if best_fit is None:
                break
            best = best_fit
        if best is None:
            choices.append(0)
            placements.append((page, DRAWABLE_LEFT, DRAWABLE_TOP))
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
        return _fit_page([rooms[room_id][0] for room_id in room_ids])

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
            placed[room_ids[0]] = (0, page, DRAWABLE_LEFT, DRAWABLE_TOP)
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
    choices, positions, packed_flags = pack_pages([rooms[room_id][0] for room_id in queue])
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


def _tucked_spec_x(
    items: list[BlockItem], inserts: dict[str, tuple[float, float]],
    titles: list[tuple[str, tuple[float, float]]], width: float,
    spec_size: tuple[float, float], top_left: tuple[float, float], plot_scale: float,
) -> float | None:
    """Find the nearest clear quarter-inch spec position to the block centre."""
    block_left, grid_top = top_left
    cell = GRID * plot_scale
    spec_cols, spec_rows = (ceil(length / cell) for length in spec_size)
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


def layout_room_block(
    items: list[BlockItem], top_left: tuple[float, float], max_width: float, plot_scale: float,
    spec_size: tuple[float, float] | None = None, arrangement: Arrangement | None = None,
) -> BlockLayout:
    """Wrap or explicitly group items, aligning each row's elevations on their floor."""
    block_left, block_top = top_left
    if arrangement is None:
        arrangement = Arrangement(_greedy_room_rows(items, max_width, plot_scale, block_left))
    if arrangement.pair is not None:
        return _layout_projection_pair(items, top_left, plot_scale, spec_size, arrangement)
    item_rows = [[items[index] for index in row] for row in arrangement.rows]
    tucked = spec_size is not None and arrangement.spec == "tucked"

    inserts, titles = {}, []
    show_elevation_titles = sum(item.kind == "elevation" for item in items) > 1
    rightmost = block_left
    row_top = block_top - (SPEC_TOP if spec_size is not None else ROOM_TITLE_BAND) * plot_scale
    if spec_size is not None and not tucked:
        row_top -= spec_size[1] + SPEC_GAP * plot_scale
    baseline = row_top
    for row in item_rows:
        below = max((max(0, -item.low[1]) for item in row if item.kind == "elevation"),
                    default=0)
        row_bottom = row_top - _row_height(row)
        floor = row_bottom + below
        has_titles = show_elevation_titles and any(item.kind == "elevation" for item in row)
        baseline = row_bottom - VIEW_TITLE_DROP * plot_scale if has_titles else row_bottom
        left = block_left
        for item in row:
            width = item.high[0] - item.low[0]
            inserts[item.name] = (
                left - item.low[0], row_top - item.high[1] if item.kind == "plan" else floor,
            )
            if show_elevation_titles and item.kind == "elevation":
                titles.append((item.title, (left + width / 2, baseline)))
            rightmost = max(rightmost, left + width)
            left += width + VIEW_GAP * plot_scale
        row_top = baseline - ROW_GAP * plot_scale
    width = rightmost - block_left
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


def room_block_options(
    items: list[BlockItem], plot_scale: float, spec_size: tuple[float, float] | None = None,
) -> list[tuple[Arrangement, tuple[float, float]]]:
    """Prefer fitting projection pairs (spec above, then beside), then greedy and plain/tucked arrangements."""
    max_width = DRAWABLE_WIDTH * plot_scale

    def measure(arrangement):
        layout = layout_room_block(items, (0, 0), max_width, plot_scale,
                                   spec_size=spec_size, arrangement=arrangement)
        return arrangement, (layout.width / plot_scale, layout.height / plot_scale)

    pairs = []
    elevations = [index for index, item in enumerate(items) if item.kind == "elevation"]
    aligned = next((index for index in elevations if items[index].plan_x is not None), None)
    if any(item.kind == "plan" for item in items) and 1 <= len(elevations) <= 2 and aligned is not None:
        for spec in (("above", "side") if spec_size is not None else ("above",)):
            option = measure(Arrangement(spec=spec, pair=aligned))
            width, height = option[1]
            if width <= DRAWABLE_WIDTH + PACK_TOLERANCE and height <= DRAWABLE_HEIGHT + PACK_TOLERANCE:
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
        if width > DRAWABLE_WIDTH + PACK_TOLERANCE or height > DRAWABLE_HEIGHT + PACK_TOLERANCE:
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
    labels: list[tuple[float, float, TextEntityAlignment]]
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
    font = fonts.make_font(TEXT_FONT, 1 / 8)
    label_boxes = []
    for label in sketch.labels:
        x = ((label.x0 + label.x1) / 2 - bounds[0]) * 0.5
        width = font.text_width(label.text)
        centered = x - width / 2 >= 0
        text_left = x - width / 2 if centered else 0
        y = (label.top - bounds[3]) * 0.5 + 1 / 32
        if top_dims and (text_left < (top_dims[-1].end - bounds[0]) * 0.5
                         and text_left + width > (top_dims[0].start - bounds[0]) * 0.5):
            y = max(y, 3 / 16, top_text + 1 / 32)
        pad = 1 / 16
        while any(text_left - pad < x1 and text_left + width + pad > x0
                  and y < y1 and y + 1 / 8 > y0 for x0, y0, x1, y1 in label_boxes):
            y += 5 / 32
        label_boxes.append((text_left - pad, y, text_left + width + pad, y + 1 / 8))
        layout.labels.append((x if centered else 0, y,
                              TextEntityAlignment.CENTER if centered else TextEntityAlignment.LEFT))
        layout.top = max(layout.top, y + 1 / 8)
    return layout


def _door_detail_rows(spec: PayloadSheetSpec):
    """Return row baselines/sketch tops and box height in paper inches."""
    if not spec.doorSketches:
        return ([(label, 1.3185 + index * 0.208, None, None)
                 for index, label in enumerate(spec.doorDetail)],
                max(2.0, 1.3185 + (len(spec.doorDetail) - 1) * 0.208 + 0.375))
    rows = []
    cursor = 1.113 + 3 / 16
    for index, label in enumerate(spec.doorDetail):
        sketch = spec.doorSketches[index]
        layout = _sketch_layout(sketch) if sketch is not None else None
        baseline = cursor + (layout.top if layout else 3 / 32)
        rows.append((label, baseline, sketch, layout))
        cursor = baseline - (layout.bottom if layout else 0) + 1 / 4
    needed = cursor - 1 / 4 + 3 / 16
    shift = max(0, 2 - needed) / 2
    return ([(label, baseline + shift, sketch, layout)
             for label, baseline, sketch, layout in rows], max(2.0, needed))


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
    label_height = 1 / 8 * plot_scale
    for label, (x, y, alignment) in zip(sketch.labels, layout.labels):
        msp.add_text(label.text, dxfattribs={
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
        overrides = {"dimlfac": 1 / k, "dimtih": 1, "dimtoh": 1, "dimtix": 1}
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
    """Measure the specification box in model inches without creating drawing entities."""
    right_column = spec.interiors is not None or spec.drawers is not None
    left_width = SPEC_WIDTH - (SPEC_COLUMN_WIDTH if right_column else 0)
    slot = left_width - 0.125 - 0.855
    font = fonts.make_font(TEXT_FONT, SPEC_VALUE_HEIGHT)
    width = SPEC_WIDE_WIDTH if any(
        font.text_width(_spec_value(value)) > slot for value in (spec.wood, spec.finish)
    ) else SPEC_WIDTH
    rows, detail_height = _door_detail_rows(spec)
    height = 1.0 if not spec.doorDetail and not right_column else detail_height
    for _, _, sketch, layout in rows:
        if sketch is not None and _sketch_paper_width(sketch, layout.bounds) > left_width - 0.125:
            width = SPEC_WIDE_WIDTH
    return width * plot_scale, height * plot_scale


def _draw_spec_box(doc: Drawing, spec: PayloadSheetSpec,
                   top_left: tuple[float, float], plot_scale: float) -> None:
    width, height = spec_box_size(spec, plot_scale)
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
    if right_column:
        msp.add_line((divider, top - radius), (divider, bottom + radius),
                     dxfattribs={"layer": "SPEC", "lineweight": 9})

    def text(value, x, down, text_height, *, label=False, center=False, slot=None):
        value = value if label else _spec_value(value)
        measured = fonts.make_font(TEXT_FONT, text_height).text_width(value) if slot is not None else 0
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
        text("Door/Drawer Detail:", 0.125, 1.113, SPEC_TEXT, label=True)
        center = 2.25 + (width / plot_scale - SPEC_WIDTH) / 2
        rows, _ = _door_detail_rows(spec)
        for value, cursor, sketch, layout in rows:
            if sketch is not None:
                _draw_door_sketch(doc, sketch, layout, left + 11 / 16 * plot_scale,
                                  top - cursor * plot_scale, plot_scale)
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
        ("JOB NAME", (16.25, -6.4375), .25, 90, 5.5),
        ("DATE", (16.6875, -9.5625), .2, 0, 1.5),
        ("SCALE", (16.6875, -10.3125), .2, 0, 1.5),
        ("PAGE NO.", (16.6875, -11.0625), .2, 0, 1.5),
        ("4311 WEST 8480 SOUTH, WEST JORDAN, UT 84088", (17.227, 0), .2, 90, 6.5),
        ("PHONE (801) 280-5005     FAX (801) 280-5353", (17.468, 0), .2, 90, 6.5),
    ):
        _title_text(doc, text, anchor, height, plot_scale, rotation=rotation, slot=slot)
    # SL7.1: job title in the title font, in caps; row text sized to stay inside its box.
    _title_text(doc, sheet.jobTitle.upper(), (16.5, -6.4375), .3125, plot_scale, rotation=90,
                align=TextEntityAlignment.TOP_CENTER, slot=5.25, title_font=True)
    _title_text(doc, sheet.jobAddress, (16.9375, -6.4375), .1875, plot_scale, rotation=90,
                align=TextEntityAlignment.TOP_CENTER, slot=5.5)
    for text, y in ((sheet.date, -9.9375), (sheet_scale_label(plot_scale), -10.6875),
                    (sheet.page, -11.4375)):
        _title_text(doc, text, (16.6875, y), .25, plot_scale, slot=1.5)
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


def new_sheet_doc(sheet: PayloadSheet, plot_scale: float) -> Drawing:
    """Create the shared sheet template, title block and optional logo."""
    doc = create_dxf_document(include_sheet=True)
    add_dimstyle(doc, plot_scale)
    _draw_template(doc, sheet, plot_scale)
    if sheet.logoSvg is not None:
        add_logo(doc, sheet.logoSvg, plot_scale)
    return doc


def draw_room_block(
    doc: Drawing, views: list[tuple[BlockItem, Drawing]], spec: PayloadSheetSpec | None,
    plot_scale: float, *, room_name: str, top_left: tuple[float, float],
    arrangement: Arrangement | None = None,
) -> None:
    """Draw one full-size room block at its top left in model inches."""
    max_width = DRAWABLE_WIDTH * plot_scale
    spec_size = spec_box_size(spec, plot_scale) if spec is not None else None
    layout = layout_room_block([item for item, _ in views], top_left, max_width, plot_scale,
                               spec_size=spec_size, arrangement=arrangement)
    if layout.width > max_width or layout.height > DRAWABLE_HEIGHT * plot_scale:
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
    for title, anchor in layout.titles:
        _room_block_title(doc, title, anchor, VIEW_TITLE_HEIGHT, plot_scale,
                          align=TextEntityAlignment.CENTER)


def make_sheet_doc(
    views: list[tuple[BlockItem, Drawing]], sheet: PayloadSheet, plot_scale: float,
    *, room_name: str = "", arrangement: Arrangement | None = None,
) -> Drawing:
    """Import title-free views and draw their room block at the drawable area's top left."""
    doc = new_sheet_doc(sheet, plot_scale)
    draw_room_block(doc, views, sheet.spec, plot_scale, room_name=room_name,
                    top_left=(DRAWABLE_LEFT * plot_scale, DRAWABLE_TOP * plot_scale),
                    arrangement=arrangement)
    frame_drawing(doc, plot_scale, padding=0)
    doc.update_extents()
    return doc


def make_sheet_page(
    blocks: list[tuple[RoomBlock, tuple[float, float]]], sheet: PayloadSheet, plot_scale: float,
    *, dividers: list[tuple[tuple[float, float], tuple[float, float]]],
) -> Drawing:
    """Build a numbered sheet-set page from blocks and dividers in paper inches."""
    doc = new_sheet_doc(sheet, plot_scale)
    for block, top_left in blocks:
        draw_room_block(doc, block.views, block.spec, plot_scale, room_name=block.room_name,
                        top_left=tuple(value * plot_scale for value in top_left),
                        arrangement=block.arrangement)
    for start, end in dividers:
        doc.modelspace().add_line(
            tuple(value * plot_scale for value in start),
            tuple(value * plot_scale for value in end), dxfattribs={"layer": "DIVIDER"},
        )
    frame_drawing(doc, plot_scale, padding=0)
    doc.update_extents()
    return doc
