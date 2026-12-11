"""Vector PDF pages from the same framed documents as the DXFs (SPEC-50.15)."""

import io
import logging
from contextlib import ExitStack
from dataclasses import dataclass
from math import isclose

from ezdxf.addons.drawing import Frontend, RenderContext
from ezdxf.addons.drawing.config import BackgroundPolicy, Configuration, LineweightPolicy
from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
from ezdxf.document import Drawing
from matplotlib import font_manager
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.figure import Figure

from src.dxf.writer import TEXT_FAMILY

from .sheet_templates import ARCH_D, SheetTemplate


PAPER_SIZES = {"letter": (8.5, 11), "ledger": (11, 17), "archD": (24, 36)}
PRINTER_MARGIN = 0.25
logger = logging.getLogger(__name__)


def fit_page(frame_w: float, frame_h: float, paper: str, plot_scale: float) -> tuple:
    """Prefer landscape, then portrait at plot scale; otherwise shrink the better fit."""
    short, long = PAPER_SIZES[paper]
    orientations = [(long, short), (short, long)]
    required = [
        max(frame_w / (w - 2 * PRINTER_MARGIN), frame_h / (h - 2 * PRINTER_MARGIN))
        for w, h in orientations
    ]
    for (w, h), scale in zip(orientations, required):
        if scale <= plot_scale or isclose(scale, plot_scale, rel_tol=1e-9):
            return w, h, plot_scale, True
    index = 0 if required[0] <= required[1] else 1
    w, h = orientations[index]
    return w, h, required[index], False


def scale_label(plot_scale: float, to_scale: bool) -> str:
    """Architectural scale note, or a ratio for scales outside the designer's table."""
    if not to_scale:
        return "NOT TO SCALE"
    architectural = {12: '1', 16: '3/4', 24: '1/2', 32: '3/8', 48: '1/4'}
    if plot_scale in architectural:
        return f'SCALE {architectural[plot_scale]}" = 1\'-0"'
    return f"SCALE 1:{plot_scale:g}"


def _add_part_number_layer(base_pdf: bytes, overlay_pdf: bytes, pages: list[int]) -> bytes:
    """Attach sparse overlay pages as Forms sharing one visible optional-content group."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (
        ArrayObject, DecodedStreamObject, DictionaryObject, NameObject,
        NumberObject, TextStringObject,
    )

    writer = PdfWriter()
    writer.clone_document_from_reader(PdfReader(io.BytesIO(base_pdf)))
    # Optional content groups were introduced in PDF 1.5.
    writer.pdf_header = "%PDF-1.5"
    overlays = PdfReader(io.BytesIO(overlay_pdf))
    ocg = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/OCG"),
        NameObject("/Name"): TextStringObject("Part numbers"),
    }))
    writer._root_object[NameObject("/OCProperties")] = DictionaryObject({
        NameObject("/OCGs"): ArrayObject([ocg]),
        NameObject("/D"): DictionaryObject({
            NameObject("/Name"): TextStringObject("Layers"),
            NameObject("/BaseState"): NameObject("/ON"),
            NameObject("/ON"): ArrayObject([ocg]),
            NameObject("/OFF"): ArrayObject(),
            NameObject("/Order"): ArrayObject([ocg]),
        }),
    })
    for page_index, overlay in zip(pages, overlays.pages):
        page = writer.pages[page_index]
        form = DecodedStreamObject()
        form.set_data(overlay.get_contents().get_data())
        form.update({
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Form"),
            NameObject("/FormType"): NumberObject(1),
            NameObject("/BBox"): overlay.mediabox.clone(writer),
            NameObject("/Resources"): overlay["/Resources"].clone(writer),
            NameObject("/OC"): ocg,
        })
        # Matplotlib shares resources across pages; isolate each page's Form map.
        resources = DictionaryObject(page["/Resources"])
        resources[NameObject("/XObject")] = DictionaryObject(
            resources["/XObject"] if "/XObject" in resources else {},
        )
        page[NameObject("/Resources")] = resources
        resources["/XObject"][NameObject("/FFPartNumbers")] = writer._add_object(form.flate_encode())
        # Append a tiny stream after the page's own (still compressed) content instead of rewriting it.
        call = DecodedStreamObject()
        call.set_data(b"\nq /FFPartNumbers Do Q\n")
        existing = page.raw_get("/Contents")
        streams = list(existing.get_object()) if isinstance(existing.get_object(), ArrayObject) else [existing]
        page[NameObject("/Contents")] = ArrayObject([*streams, writer._add_object(call)])
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@dataclass(frozen=True)
class PdfPage:
    """A document's model-to-paper placement and optional page annotations."""

    doc: Drawing
    width: float
    height: float
    scale: float
    model_center: tuple[float, float]
    page_center: tuple[float, float]
    footer_left: str | None = None
    footer_right: str | None = None
    scale_note: str | None = None
    revision: str | None = None


def render_pdf(docs: list[Drawing], paper: str, plot_scale: float, revision: str | None = None,
               *, sheet: bool = False, template: SheetTemplate = ARCH_D) -> bytes:
    """Render sheets on their exact centered paper at plot scale; fit other drawings."""
    pages = []
    for doc in docs:
        if sheet:
            w, h = template.paper_size
            scale, to_scale = plot_scale, True
            cx, cy = 0, 0
        else:
            low, high = doc.header["$EXTMIN"], doc.header["$EXTMAX"]
            w, h, scale, to_scale = fit_page(high[0] - low[0], high[1] - low[1], paper, plot_scale)
            cx, cy = (low[0] + high[0]) / 2, (low[1] + high[1]) / 2
        pages.append(PdfPage(
            doc, w, h, scale, (cx, cy), (w / 2, h / 2),
            scale_note=None if sheet else scale_label(plot_scale, to_scale),
            revision=None if sheet else revision,
        ))
    return render_pages(pages)


def render_pages(pages: list[PdfPage]) -> bytes:
    """Render independently placed pages with a shared visible part-number layer."""
    buffer = io.BytesIO()
    overlay_buffer = io.BytesIO()
    part_number_pages = [
        index for index, page in enumerate(pages)
        if any(entity.dxf.get("layer", "").upper() == "PART_NUMBERS"
               for block in page.doc.blocks for entity in block)
    ]
    available_fonts = {font.name for font in font_manager.fontManager.ttflist}
    note_family = next(
        (family for family in (TEXT_FAMILY, "Liberation Sans", "Arimo") if family in available_fonts),
        "sans-serif",
    )
    config = Configuration(
        background_policy=BackgroundPolicy.WHITE,
        lineweight_policy=LineweightPolicy.ABSOLUTE,
        # ezdxf resolves millimetres; matplotlib's stroke widths are in points.
        lineweight_scaling=72 / 25.4,
        min_lineweight=0,
    )
    metadata = {"CreationDate": None, "ModDate": None}
    with ExitStack() as stack:
        pdf = stack.enter_context(PdfPages(buffer, metadata=metadata))
        overlays = (stack.enter_context(PdfPages(overlay_buffer, metadata=metadata))
                    if part_number_pages else None)
        for page, spec in enumerate(pages, start=1):
            doc, w, h, scale = spec.doc, spec.width, spec.height, spec.scale
            cx, cy = spec.model_center
            px, py = spec.page_center
            fig = Figure(figsize=(w, h), facecolor="white")
            ax = fig.add_axes((0, 0, 1, 1))
            ax.set_axis_off()
            backend = MatplotlibBackend(ax, adjust_figure=False)
            ax.set_xlim(cx - px * scale, cx + (w - px) * scale)
            ax.set_ylim(cy - py * scale, cy + (h - py) * scale)

            def draw(backend, *, overlay=False):
                def visibility(entity, properties):
                    # INSERTs must be walked even when their own layer is filtered.
                    if entity.dxftype() == "INSERT":
                        if overlay:
                            properties.is_visible = True
                    elif (entity.dxf.layer.upper() == "PART_NUMBERS") != overlay:
                        properties.is_visible = False

                frontend = Frontend(
                    RenderContext(doc), backend,
                    config=config.with_changes(background_policy=BackgroundPolicy.OFF) if overlay else config,
                )
                frontend.push_property_override_function(visibility)
                frontend.draw_layout(doc.modelspace(), finalize=False)

            draw(backend)
            if spec.scale_note is not None:
                fig.text(
                    w - 3 / 16, 3 / 16, spec.scale_note,
                    transform=fig.dpi_scale_trans, ha="right", va="bottom",
                    family=note_family,
                    fontsize=72 / 8, color="black",
                )
                logger.info("PDF page %d scale note: %s", page, spec.scale_note)
            if spec.revision and spec.revision.strip():
                fig.text(
                    3 / 16, 3 / 16, spec.revision,
                    transform=fig.dpi_scale_trans, ha="left", va="bottom",
                    family=note_family, fontsize=9, color="black",
                )
                logger.info("PDF page %d revision: %s", page, spec.revision)
            for text, x, align in ((spec.footer_left, PRINTER_MARGIN, "left"),
                                   (spec.footer_right, w - PRINTER_MARGIN, "right")):
                if text:
                    fig.text(
                        x, PRINTER_MARGIN, text,
                        transform=fig.dpi_scale_trans, ha=align, va="bottom",
                        family=note_family, fontsize=7, color="black",
                    )
            pdf.savefig(fig, bbox_inches=None)
            fig.clear()
            if page - 1 in part_number_pages:
                fig = Figure(figsize=(w, h), facecolor="none")
                ax = fig.add_axes((0, 0, 1, 1))
                ax.set_axis_off()
                backend = MatplotlibBackend(ax, adjust_figure=False)
                ax.set_xlim(cx - px * scale, cx + (w - px) * scale)
                ax.set_ylim(cy - py * scale, cy + (h - py) * scale)
                draw(backend, overlay=True)
                overlays.savefig(fig, bbox_inches=None)
                fig.clear()
    if part_number_pages:
        return _add_part_number_layer(buffer.getvalue(), overlay_buffer.getvalue(), part_number_pages)
    return buffer.getvalue()
