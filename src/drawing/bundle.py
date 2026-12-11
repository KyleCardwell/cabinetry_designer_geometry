"""Validate a drawing payload and bundle its DXFs and PDF."""

import base64
import io
import json
import re
from dataclasses import replace
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from ezdxf.document import Drawing

from src.dxf.writer import DRAWING_PADDING, doc_to_bytes

from .dimensions import DEFAULT_PLOT_SCALE
from .elevation_dxf import make_elevation_doc
from .models import (
    DrawingPayload, PayloadElevation, PayloadPlan, PayloadRoom, PayloadSheet, SheetSetPayload,
)
from .pdf import render_pdf
from .plan_dxf import make_plan_doc
from .sheet import (
    BlockItem, RoomBlock, block_dividers, detail_size, make_sheet_doc, make_sheet_page,
    keep_pages, loosen_room, pack_pages, room_block_options, room_title_width, spec_box_size,
    spread_page, view_cells,
)
from .sheet_templates import SHEET_TEMPLATES


def room_sheet_views(
    room: PayloadRoom, plan: PayloadPlan | None, elevations: list[PayloadElevation],
    plot_scale: float, *, prefix: str = "",
) -> list[tuple[BlockItem, Drawing]]:
    """Build title-free room views and measure their extents without frame padding."""
    sheet_views = []
    if plan is not None:
        if len(elevations) == 1:  # one elevation: its plan marker says nothing (SL5.7.1)
            plan = plan.model_copy(update={"marks": [
                mark for mark in plan.marks if mark.kind != "elevation"]})
        sheet_views.append((f"{prefix}VIEW_PLAN", "plan", "Plan",
                            make_plan_doc(plan, room, plot_scale, titles=False), None))
    for elevation in elevations:
        span = elevation.planSpan
        plan_x = (span.left[0] if span is not None
                  and abs(span.left[1] - span.right[1]) <= 1e-6
                  and span.right[0] > span.left[0] else None)
        sheet_views.append((
            f"{prefix}VIEW_{elevation.letter}", "elevation", elevation.title,
            make_elevation_doc(elevation, room, plot_scale, titles=False), plan_x,
        ))
    padding = DRAWING_PADDING * plot_scale
    views = []
    for name, kind, title, view, plan_x in sheet_views:
        low, high = view.header["$EXTMIN"], view.header["$EXTMAX"]
        low = (low[0] + padding, low[1] + padding)
        high = (high[0] - padding, high[1] - padding)
        item = BlockItem(name, kind, title, low, high,
                         view_cells(view, low, high, plot_scale), plan_x=plan_x)
        views.append((item, view))
    return views


def draw(payload: dict) -> dict:
    model = DrawingPayload.model_validate(payload)
    plot_scale = model.plotScale or DEFAULT_PLOT_SCALE
    files = []
    docs = []
    if model.plan is not None:
        doc = make_plan_doc(model.plan, model.room, plot_scale)
        files.append(("plan.dxf", doc_to_bytes(doc)))
        docs.append(doc)
    for elevation in model.elevations:
        doc = make_elevation_doc(elevation, model.room, plot_scale)
        files.append((f"elevation-{elevation.letter}.dxf", doc_to_bytes(doc)))
        docs.append(doc)
    if model.sheet is not None:
        template = SHEET_TEMPLATES[model.paperSize or "archD"]
        views = room_sheet_views(model.room, model.plan, model.elevations, plot_scale)
        spec_size = spec_box_size(model.sheet.spec, plot_scale) if model.sheet.spec is not None else None
        details = [tuple(value * plot_scale for value in detail_size(detail))
                   for detail in model.sheet.spec.details] if model.sheet.spec is not None else None
        options = room_block_options([item for item, _ in views], plot_scale, spec_size,
                                     details=details, template=template,
                                     title_width=room_title_width(model.room.name, plot_scale))
        choices, placements, packed_flags = pack_pages([[size for _, size in options]], template=template)
        arrangement, size = options[choices[0]]
        top_lefts, widths = spread_page(
            [size], placements,
            [loosen_room([item for item, _ in views], plot_scale, spec_size, arrangement)],
            template=template,
        )
        sheet_doc = make_sheet_doc(views, model.sheet, plot_scale, room_name=model.room.name,
                                  arrangement=arrangement, template=template,
                                  top_left=top_lefts[0],
                                  spread_width=None if packed_flags else widths[0])
        files.append(("sheet-1.dxf", doc_to_bytes(sheet_doc)))
        files.append(("drawings.pdf", render_pdf(
            [sheet_doc], template.name, plot_scale, sheet=True, template=template,
        )))
    elif docs:
        files.append(("drawings.pdf", render_pdf(
            docs, model.paperSize or "letter", plot_scale, revision=model.room.revision,
        )))
    return _drawing_bundle(model, files)


def draw_shop(payload: dict) -> dict:
    """Return a room's letter PDF, its pages per copy and any undersized views (SR2)."""
    from .shop_drawings import draw_shop_pdf

    model = DrawingPayload.model_validate(payload)
    if model.shopDrawings is None:
        raise ValueError("shopDrawings is required")
    pdf, pages, notes = draw_shop_pdf(model)
    return {"pdf_base64": base64.b64encode(pdf).decode("ascii"), "pages": pages, "notes": notes}


def sheet_file_stem(job_name: str, page: int, room_names: list[str]) -> str:
    """Make a page filename from the job and full ordered room names (SL5)."""
    def part(text: str, fallback: str) -> str:
        clean = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f-\x9f]', '', text)
        return re.sub(r'\s+', ' ', clean).strip() or fallback

    names = '-'.join(part(name, 'Room') for name in room_names)
    return f"{part(job_name, 'Sheets')}_{page}_{names}"


def draw_sheets(payload: dict) -> dict:
    """Place room blocks and bundle the requested and changed occupied pages."""
    model = SheetSetPayload.model_validate(payload)
    template = SHEET_TEMPLATES[model.paperSize or "archD"]
    plot_scale = model.plotScale or DEFAULT_PLOT_SCALE
    blocks, options = [], []
    for index, room in enumerate(model.rooms, start=1):
        views = room_sheet_views(room.room, room.plan, room.elevations, plot_scale,
                                 prefix=f"R{index}_")
        block = RoomBlock(views, room.room.name, room.spec)
        spec_size = spec_box_size(room.spec, plot_scale) if room.spec is not None else None
        details = [tuple(value * plot_scale for value in detail_size(detail))
                   for detail in room.spec.details] if room.spec is not None else None
        blocks.append(block)
        options.append(room_block_options(
            [item for item, _ in views], plot_scale, spec_size, details=details, template=template,
            title_width=room_title_width(room.room.name, plot_scale),
        ))
    room_sizes = [[size for _, size in room_options] for room_options in options]
    if model.assignment is not None:
        assigned_pages, placed, flags, changed_pages = keep_pages(
            [(page.page, page.roomIds) for page in model.assignment.pages],
            [(room.room.id, sizes, room.changed, room.movedIn)
             for room, sizes in zip(model.rooms, room_sizes)],
            template=template,
        )
    else:
        choices, placements, packed_flags = pack_pages(room_sizes, template=template)
        page_rooms = {}
        placed = {}
        for room, choice, (page, left, top) in zip(model.rooms, choices, placements):
            page_rooms.setdefault(page, []).append(room.room.id)
            placed[room.room.id] = (choice, page, left, top)
        assigned_pages = list(page_rooms.items())
        flags = [{"roomId": model.rooms[index].room.id, "page": page, "kind": kind}
                 for index, page, kind in packed_flags]
        changed_pages = set()
    print_pages = (set(model.printPages) if model.printPages is not None
                   else {page for page, room_ids in assigned_pages if room_ids})
    print_pages.update(changed_pages)
    indexes = {room.room.id: index for index, room in enumerate(model.rooms)}

    files, pages = [], []
    for page, room_ids in assigned_pages:
        if page not in print_pages or not room_ids:
            continue
        entries, sizes, placements, loosen = [], [], [], []
        for room_id in room_ids:
            index = indexes[room_id]
            choice, _, left, top = placed[room_id]
            arrangement, size = options[index][choice]
            blocks[index] = replace(blocks[index], arrangement=arrangement)
            entries.append(index)
            sizes.append(size)
            placements.append((page, left, top))
            block = blocks[index]
            spec_size = spec_box_size(block.spec, plot_scale) if block.spec is not None else None
            loosen.append(loosen_room([item for item, _ in block.views], plot_scale,
                                      spec_size, arrangement))
        top_lefts, widths = spread_page(sizes, placements, loosen, template=template)
        too_big = any(flag["page"] == page and flag["kind"] == "tooBig" for flag in flags)
        drawn_sizes = [(width, height) for width, (_, height) in zip(widths, sizes)]
        dividers = block_dividers(drawn_sizes, [(page, *point) for point in top_lefts],
                                  template=template)
        rooms = [model.rooms[index].room for index in entries]
        stem = sheet_file_stem(model.sheet.jobName, page, [room.name for room in rooms])
        title_values = model.sheet.model_dump(exclude={"jobName"})
        title_values["revisions"] = model.pageRevisions.get(str(page), model.sheet.revisions)
        title = PayloadSheet(**title_values, page=str(page))
        doc = make_sheet_page([(blocks[index], point) for index, point in zip(entries, top_lefts)],
                              title, plot_scale, dividers=dividers[page], template=template,
                              spread_widths=None if too_big else widths)
        files.append((f"{stem}.dxf", doc_to_bytes(doc)))
        files.append((f"{stem}.pdf", render_pdf(
            [doc], template.name, plot_scale, sheet=True, template=template,
        )))
        pages.append({"page": page, "roomIds": [room.id for room in rooms], "file": stem})
    files.append(("sheets.json", json.dumps({"pages": pages, "flags": flags}, indent=2)))
    result = _drawing_bundle(model, files)
    result.update(pages=pages, flags=flags, assignment={
        "format": 1, "paperSize": template.name,
        "pages": [{"page": page, "roomIds": room_ids} for page, room_ids in assigned_pages],
    })
    return result


def _drawing_bundle(model: DrawingPayload | SheetSetPayload, files: list[tuple[str, bytes | str]]) -> dict:
    """Write the validated payload first and retain deterministic zip entry order."""
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for name, content in [("payload.json", model.model_dump_json(indent=2, exclude_defaults=True)), *files]:
            entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            archive.writestr(entry, content)

    return {
        "payloadVersion": 1,
        "files": [name for name, _ in files],
        "zip_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
    }
