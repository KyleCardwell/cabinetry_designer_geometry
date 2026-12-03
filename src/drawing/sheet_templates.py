"""Shop sheet templates in paper inches, centred on (0, 0) (SL7.2)."""

from dataclasses import dataclass, replace

from ezdxf.enums import TextEntityAlignment


@dataclass(frozen=True)
class TitleText:
    """A fixed label or payload value, with its paper-inch text slot."""

    text: str
    anchor: tuple[float, float]
    height: float
    rotation: float
    slot: float
    value: str | None = None
    align: TextEntityAlignment = TextEntityAlignment.CENTER
    title_font: bool = False


@dataclass(frozen=True)
class SheetTemplate:
    """Paper, borders, packing limits, title fields and rotated logo fit box."""

    name: str
    paper_size: tuple[float, float]
    border_lines: tuple[tuple[tuple[float, float], tuple[float, float]], ...]
    border_arcs: tuple[tuple[tuple[float, float], float, float, float], ...]
    drawable_left: float
    drawable_top: float
    drawable_width: float
    drawable_height: float
    border_top: float
    border_bottom: float
    border_left: float
    strip_left: float
    title_fields: tuple[TitleText, ...]
    revision_line: TitleText
    revision_pitch: float
    revision_max: int
    logo_center: tuple[float, float]
    logo_fit: tuple[float, float]

    @property
    def drawable_right(self) -> float:
        return self.drawable_left + self.drawable_width

    @property
    def drawable_bottom(self) -> float:
        return self.drawable_top - self.drawable_height


COMPANY_ADDRESS = "4311 WEST 8480 SOUTH, WEST JORDAN, UT 84088"
COMPANY_PHONE = "PHONE (801) 280-5005     FAX (801) 280-5353"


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


_ARCH_D = SheetTemplate(
    name="archD", paper_size=(36, 24), border_lines=BORDER_LINES, border_arcs=BORDER_ARCS,
    drawable_left=-17.5, drawable_top=11.5, drawable_width=33.0625, drawable_height=23,
    border_top=11.75, border_bottom=-11.75, border_left=-17.75, strip_left=15.8125,
    title_fields=(
        TitleText("REVISIONS", (16.6875, 11.25), .3, 0, 1.5),
        TitleText("JOB NAME", (16.25, -6.4375), .25, 90, 5.5),
        TitleText("DATE", (16.6875, -9.5625), .2, 0, 1.5),
        TitleText("SCALE", (16.6875, -10.3125), .2, 0, 1.5),
        TitleText("PAGE NO.", (16.6875, -11.0625), .2, 0, 1.5),
        TitleText(COMPANY_ADDRESS, (17.227, 0), .2, 90, 6.5),
        TitleText(COMPANY_PHONE, (17.468, 0), .2, 90, 6.5),
        TitleText("", (16.5, -6.4375), .3125, 90, 5.25, value="jobTitle",
                  align=TextEntityAlignment.TOP_CENTER, title_font=True),
        TitleText("", (16.9375, -6.4375), .1875, 90, 5.5, value="jobAddress",
                  align=TextEntityAlignment.TOP_CENTER),
        TitleText("", (16.6875, -9.9375), .25, 0, 1.5, value="date"),
        TitleText("", (16.6875, -10.6875), .25, 0, 1.5, value="scale"),
        TitleText("", (16.6875, -11.4375), .25, 0, 1.5, value="page"),
    ),
    revision_line=TitleText("", (16.6875, 10.875), .3, 0, 1.5),
    revision_pitch=.375, revision_max=20,
    logo_center=(16.40625, 0), logo_fit=(.9375, 6.375),
)

_LEDGER = SheetTemplate(
    name="ledger", paper_size=(17, 11),
    border_lines=(
        ((-8.0625, 5.3125), (8.0625, 5.3125)),
        ((-8.0625, -5.3125), (8.0625, -5.3125)),
        ((-8.3125, 5.0625), (-8.3125, -5.0625)),
        ((8.3125, 5.0625), (8.3125, -5.0625)),
        *(((7.5625, y), (8.0625, y)) for y in
          (5.1875, 1.6875, 1.5625, -1.5625, -1.6875, -5.1875)),
        *(((x, bottom), (x, top)) for bottom, top in
          ((1.8125, 5.0625), (-1.4375, 1.4375), (-5.0625, -1.8125))
          for x in (7.4375, 8.1875)),
        *(((7.4375, y), (8.1875, y)) for y in (-4.0625, -4.4375, -4.8125)),
    ),
    border_arcs=(
        ((8.0625, 5.0625), .25, 0, 90),
        ((-8.0625, 5.0625), .25, 90, 180),
        ((-8.0625, -5.0625), .25, 180, 270),
        ((8.0625, -5.0625), .25, 270, 360),
        *(((x, y), .125, start, end) for top, bottom in
          ((5.0625, 1.8125), (1.4375, -1.4375), (-1.8125, -5.0625))
          for x, y, start, end in ((7.5625, top, 90, 180), (8.0625, top, 0, 90),
                                  (7.5625, bottom, 180, 270), (8.0625, bottom, 270, 360))),
    ),
    drawable_left=-8.0625, drawable_top=5.0625, drawable_width=15.25, drawable_height=10.125,
    border_top=5.3125, border_bottom=-5.3125, border_left=-8.3125, strip_left=7.4375,
    title_fields=(
        TitleText("REVISIONS", (7.8125, 5.047), .125, 0, .625),
        # Visual QA: nudge these labels .04 inward so glyphs clear the box lines.
        TitleText("JOB NAME", (7.5847, -2.875), .125, 90, 2.25),
        TitleText("DATE", (7.8125, -4.2079), .125, 0, .625),
        TitleText("SCALE", (7.8125, -4.5834), .125, 0, .625),
        TitleText("PAGE NO.", (7.8125, -4.9579), .125, 0, .625),
        TitleText(COMPANY_ADDRESS, (8.0335, 0), .1, 90, 2.75),
        TitleText(COMPANY_PHONE, (8.1529, 0), .1, 90, 2.75),
        TitleText("", (7.75, -2.875), .15, 90, 2.25, value="jobTitle",
                  align=TextEntityAlignment.TOP_CENTER, title_font=True),
        TitleText("", (7.9381, -2.875), .09375, 90, 2.25, value="jobAddress",
                  align=TextEntityAlignment.TOP_CENTER),
        TitleText("", (7.8125, -4.3573), .14, 0, .625, value="date"),
        TitleText("", (7.8125, -4.7381), .14, 0, .625, value="scale"),
        TitleText("", (7.8125, -5.1078), .14, 0, .625, value="page"),
    ),
    revision_line=TitleText("", (7.8125, 4.8594), .14, 0, .625),
    revision_pitch=.1875, revision_max=16,
    logo_center=(7.6875, 0), logo_fit=(.4375, 2.375),
)


def _letter_template() -> SheetTemplate:
    """Letter shares the ledger strip translated left by 4.25 paper inches."""
    def shift(point):
        return point[0] - 4.25, point[1]

    return replace(
        _LEDGER, name="letter", paper_size=(8.5, 11),
        border_lines=(
            ((-3.8125, 5.3125), (3.8125, 5.3125)),
            ((-3.8125, -5.3125), (3.8125, -5.3125)),
            ((-4.0625, 5.0625), (-4.0625, -5.0625)),
            ((4.0625, 5.0625), (4.0625, -5.0625)),
            *((shift(start), shift(end)) for start, end in _LEDGER.border_lines[4:]),
        ),
        border_arcs=(
            ((3.8125, 5.0625), .25, 0, 90),
            ((-3.8125, 5.0625), .25, 90, 180),
            ((-3.8125, -5.0625), .25, 180, 270),
            ((3.8125, -5.0625), .25, 270, 360),
            *((shift(center), radius, start, end)
              for center, radius, start, end in _LEDGER.border_arcs[4:]),
        ),
        drawable_left=-3.8125, drawable_width=6.75, border_left=-4.0625, strip_left=3.1875,
        title_fields=tuple(replace(field, anchor=shift(field.anchor)) for field in _LEDGER.title_fields),
        revision_line=replace(_LEDGER.revision_line, anchor=shift(_LEDGER.revision_line.anchor)),
        logo_center=shift(_LEDGER.logo_center),
    )


SHEET_TEMPLATES = {"archD": _ARCH_D, "ledger": _LEDGER, "letter": _letter_template()}
ARCH_D = SHEET_TEMPLATES["archD"]
