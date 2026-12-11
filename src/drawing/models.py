"""Drawing payload v1 models (SPEC-40)."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from shapely.geometry import Polygon

from .arcs import flatten_outline


Bulge = Annotated[float, Field(ge=-1, le=1, allow_inf_nan=False)]


class PayloadRoom(BaseModel):
    """Room identity with an optional revision label printed only on PDF pages."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str
    revision: str | None = Field(default=None, max_length=80)


class PayloadHole(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: float
    z: float
    width: float = Field(gt=0)
    height: float = Field(gt=0)


class PayloadLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x1: float
    z1: float
    x2: float
    z2: float


class PayloadWeightedLine(PayloadLine):
    """A glass-mark segment with an optional DXF lineweight in 1/100 mm."""

    weight: int | None = Field(default=None, ge=0, le=211)


class PayloadPartNumber(BaseModel):
    """A pre-positioned part badge (SPEC-50.13), centred at x/z in wall inches.

    Width and height are already scaled to drawing inches by the designer;
    an optional leader connects the badge to its part or anchor.
    """

    model_config = ConfigDict(extra="forbid")

    key: str
    text: str = Field(min_length=1)
    x: float
    z: float
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    leader: PayloadLine | None = None


class PayloadNote(BaseModel):
    """A part's elevation note, centred at x/z and fitted to maxWidth in wall inches (SL4)."""

    model_config = ConfigDict(extra="forbid")

    partId: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=80)
    x: float
    z: float
    maxWidth: float = Field(gt=0)


class PayloadCallout(BaseModel):
    """A run's pre-positioned text and arc-leader endpoints in wall inches (DT5.1)."""

    model_config = ConfigDict(extra="forbid")

    runId: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=24)
    x: float
    z: float
    leader: PayloadLine


class PayloadStrip(BaseModel):
    """A horizontal slice of a band that hides and is hidden at its own depth (SPEC-D7)."""

    model_config = ConfigDict(extra="forbid")

    z1: float
    z2: float
    front: float


class PayloadPart(BaseModel):
    """An elevation part, optionally outlined by absolute (x, z[, bulge]) points.

    `outline` closes implicitly, keeps holes as interior rings, and uses the required
    x/z/width/height rectangle as its bounds. Bulge belongs to the next segment
    (including closure), is tan(sweep / 4), positive counter-clockwise, and rounded
    to six places. Omitted bulges are straight; arcs are at most 180 degrees.
    Fixture parts use shape loops for their elevation outline and occlusion.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    kind: Literal[
        "cabinet", "face", "filler", "end_panel", "panel", "frame", "shelf",
        "toe_kick", "furniture_base", "countertop", "top_mold", "crown",
        "light_rail", "light_trough", "bottom_cap", "corbels",
        "wall_end_panel", "opening", "casing", "soffit", "recess", "projection", "wing_wall",
        "section", "profile", "leg", "fixture",
    ]
    runId: str | None = None
    x: float
    z: float
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    back: float
    front: float
    coversBoxEdges: bool
    holes: list[PayloadHole] = []
    outline: list[tuple[float, float] | tuple[float, float, Bulge]] | None = None
    lines: list[PayloadLine] = []
    profileId: str | None = None
    opaque: bool = True
    openEdges: list[Literal["left", "right", "top", "bottom"]] = []
    strips: list[PayloadStrip] = []

    @model_validator(mode="after")
    def check_strips(self):
        if not self.strips:
            return self
        tolerance = 1e-6
        for strip in self.strips:
            if not strip.z1 < strip.z2:
                raise ValueError("Part strip must have z1 < z2")
            if strip.front > self.front + tolerance:
                raise ValueError("Part strip front must not exceed the part's front")
        for before, after in zip(self.strips, self.strips[1:]):
            if abs(before.z2 - after.z1) > tolerance:
                raise ValueError("Part strips must be contiguous")
        if abs(self.strips[0].z1 - self.z) > tolerance or abs(self.strips[-1].z2 - (self.z + self.height)) > tolerance:
            raise ValueError("Part strips must cover the part's z range")
        return self

    @model_validator(mode="after")
    def check_outline(self):
        if self.outline is None:
            return self
        if len(self.outline) < 3:
            raise ValueError("Part outline must have at least 3 points")
        self.outline = [
            (point[0], point[1], round(point[2], 6)) if len(point) == 3 else point
            for point in self.outline
        ]
        flattened, _ = flatten_outline(self.outline)
        tolerance = 1e-6
        for x, z in flattened:
            if not (
                self.x - tolerance <= x <= self.x + self.width + tolerance
                and self.z - tolerance <= z <= self.z + self.height + tolerance
            ):
                raise ValueError("Part outline points must be inside the part's bounds")
        if Polygon(flattened).area <= 0:
            raise ValueError("Part outline must have non-zero area")
        return self


class PayloadDimension(BaseModel):
    """One linear dimension (SPEC-43): from start to end along the elevation, extension lines from
    `base`, the dimension line at `at`, its text as the designer formats it."""

    model_config = ConfigDict(extra="forbid")

    row: str = Field(min_length=1)
    # Vertical dimensions run up the wall (SPEC-43.2): start/end are heights, base/at are x.
    orientation: Literal["horizontal", "vertical"] = "horizontal"
    kind: str = Field(min_length=1)
    start: float
    end: float
    base: float
    at: float
    text: str = Field(min_length=1)
    # Where the text's middle goes when it doesn't fit between the ticks (SPEC-43.1); None = on the line.
    textX: float | None = None
    textZ: float | None = None
    # Where the extension line at start / end begins (SPEC-43.3); None = base.
    startBase: float | None = None
    endBase: float | None = None


class PayloadMark(BaseModel):
    """A centreline mark (SPEC-43.3): a centre line at `x` from `bottom` to `top`,
    its label's middle at `textX`/`textZ`."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["centerline"]
    x: float
    bottom: float
    top: float
    text: str = Field(min_length=1)
    textX: float
    textZ: float


class PayloadDoorDetail(BaseModel):
    """A part's frame openings (5-piece) or molding rectangles (Slab AM) (SPEC-46.4)
    and its profile lines (SPEC-50) and miter segments (SPEC-50.4), drawn at its
    part's depth on DOOR_DETAILS with hidden segments dropped;
    its style tag on DOOR_TAGS (none = no tag)."""

    model_config = ConfigDict(extra="forbid")

    partId: str = Field(min_length=1)
    openings: list[PayloadHole] = []
    profileLines: list[PayloadHole] = []
    miters: list[PayloadLine] = []
    tag: str | None = Field(default=None, min_length=1)


class PayloadSwingMark(BaseModel):
    """A part's swing-mark segments in wall inches, drawn at its depth with hidden segments dropped."""

    model_config = ConfigDict(extra="forbid")

    partId: str = Field(min_length=1)
    lines: list[PayloadLine] = Field(min_length=1)


class PayloadInteriorLabel(BaseModel):
    """An accessory label centred in its positive-size box in wall inches (SPEC-IN14)."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    x: float
    z: float
    width: float = Field(gt=0)
    height: float = Field(gt=0)


class PayloadInterior(BaseModel):
    """Interior segments at the cabinet's depth, with optional accessory labels (SPEC-IN14).

    Hidden segments are dropped; visible segments and fitting labels use INTERIORS.
    """

    model_config = ConfigDict(extra="forbid")

    partId: str = Field(min_length=1)
    lines: list[PayloadLine] = Field(min_length=1)
    labels: list[PayloadInteriorLabel] = []


class PayloadGlassMark(BaseModel):
    """Glass-mark segments at their part's depth, with hidden segments dropped (SPEC-IN14)."""

    model_config = ConfigDict(extra="forbid")

    partId: str = Field(min_length=1)
    lines: list[PayloadWeightedLine] = Field(min_length=1)


class PayloadPull(BaseModel):
    """A part's closed pull outlines in wall (x, z[, bulge]) inches.

    Bulges leave each point and round to six places, as in PayloadPart;
    two bulged points can describe a knob. Drawn at the part's depth on
    PULLS with hidden segments dropped, without hiding other geometry.
    """

    model_config = ConfigDict(extra="forbid")

    partId: str = Field(min_length=1)
    outlines: list[list[tuple[float, float] | tuple[float, float, Bulge]]] = Field(min_length=1)

    @model_validator(mode="after")
    def check_outlines(self):
        for index, outline in enumerate(self.outlines):
            if len(outline) < 2:
                raise ValueError("Pull outline must have at least 2 points")
            outline = [
                (point[0], point[1], round(point[2], 6)) if len(point) == 3 else point
                for point in outline
            ]
            flattened, _ = flatten_outline(outline)
            if len(flattened) < 3 or Polygon(flattened).area <= 0:
                raise ValueError("Pull outline must have non-zero area")
            self.outlines[index] = outline
        return self


class PayloadShapeLoop(BaseModel):
    """A closed area or open path in elevation or plan inches, with optional bulges.

    Bulges leave each point and round to six places. Closed loops close
    implicitly and need non-zero area; open loops never add a closing segment.
    """

    model_config = ConfigDict(extra="forbid")

    closed: bool
    points: list[tuple[float, float] | tuple[float, float, Bulge]] = Field(min_length=2)

    @model_validator(mode="after")
    def check_points(self):
        self.points = [
            (point[0], point[1], round(point[2], 6)) if len(point) == 3 else point
            for point in self.points
        ]
        flattened, _ = flatten_outline(self.points, closed=self.closed)
        if self.closed and (len(flattened) < 3 or Polygon(flattened).area <= 0):
            raise ValueError("Closed shape loop must have non-zero area")
        return self


class PayloadShapeBlock(BaseModel):
    """Validated block identity and mirrored insertion point, reserved for inserts."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[A-Z0-9_]{1,64}$")
    x: float
    z: float
    mirror: bool


class PayloadShape(BaseModel):
    """Accessory, leg or fixture loops with optional block insertion metadata.

    Accessory outer loops hide deeper shapes of their own part using depth.
    Leg and fixture outer loops hide all geometry behind their part's front.
    """

    model_config = ConfigDict(extra="forbid")

    partId: str = Field(min_length=1)
    kind: Literal["accessory", "leg", "fixture"]
    depth: float = Field(allow_inf_nan=False)
    loops: list[PayloadShapeLoop] = Field(min_length=1)
    block: PayloadShapeBlock | None = None


class PayloadEdgeSpan(BaseModel):
    """A height span of a face's side edge, from bottom to top."""

    model_config = ConfigDict(extra="forbid")

    bottom: float
    top: float

    @model_validator(mode="after")
    def check_span(self):
        if self.top <= self.bottom:
            raise ValueError("Edge span top must be above its bottom")
        return self


class PayloadHiddenEdges(BaseModel):
    """Side-edge spans of a face left undrawn where something in front covers the seam (CS3)."""

    model_config = ConfigDict(extra="forbid")

    left: list[PayloadEdgeSpan] = []
    right: list[PayloadEdgeSpan] = []


class PayloadTrim(BaseModel):
    """Where the wall's top and floor lines stop at a cut-off end, in the face's own x
    (SL5.3.1); no side line on a trimmed side.
    """

    model_config = ConfigDict(extra="forbid")

    left: float | None = None
    right: float | None = None

    @model_validator(mode="after")
    def check_order(self):
        if self.left is not None and self.right is not None and self.left > self.right:
            raise ValueError("Trim left must not exceed its right")
        return self


class PayloadFace(BaseModel):
    """One combined elevation face, offset along x with optional depth-note text.

    Depth is toward the viewer; the designer supplies the note relative to the lead.
    """

    model_config = ConfigDict(extra="forbid")

    key: str
    wallId: str
    side: Literal["front", "back"]
    wallLabel: str
    dx: float = Field(ge=0)
    depth: float
    length: float = Field(gt=0)
    height: float = Field(gt=0)
    note: str | None = Field(default=None, min_length=1)
    hiddenEdges: PayloadHiddenEdges | None = None
    trim: PayloadTrim | None = None
    """Top/floor outline limits in this face's own x, omitting trimmed side lines (SL5.3.1)."""

    @model_validator(mode="after")
    def check_trim_bounds(self):
        if self.trim is not None:
            for value in (self.trim.left, self.trim.right):
                if value is not None and not 0 <= value <= self.length:
                    raise ValueError("Trim must fit inside the face's length")
        return self


class PayloadPlanSpan(BaseModel):
    """Plan-inch, y-up points at a single elevation's x = 0 and x = length."""

    model_config = ConfigDict(extra="forbid")

    left: tuple[float, float]
    right: tuple[float, float]


class PayloadElevation(BaseModel):
    """An elevation whose optional faces replace its single wall outline."""

    model_config = ConfigDict(extra="forbid")

    key: str
    letter: str = Field(min_length=1)
    wallId: str
    side: Literal["front", "back"]
    title: str
    wallLabel: str
    length: float = Field(gt=0)
    height: float = Field(gt=0)
    planSpan: PayloadPlanSpan | None = None
    """Single-face endpoints in plan coordinates for projection-pair alignment (SL5.7)."""
    faces: list[PayloadFace] | None = None
    hiddenEdges: PayloadHiddenEdges | None = None
    """Side-edge spans of the wall outline left undrawn when faces is absent (SL5.3 cut-off ends)."""
    trim: PayloadTrim | None = None
    """Top/floor outline limits when faces is absent, omitting trimmed side lines (SL5.3.1)."""

    parts: list[PayloadPart] = []
    dimensions: list[PayloadDimension] = []
    marks: list[PayloadMark] = []
    # Door details per part (SPEC-46.4); each names a part in this elevation.
    doorDetails: list[PayloadDoorDetail] = []
    # Swing marks per part (SPEC-HP2); each names a part in this elevation.
    swingMarks: list[PayloadSwingMark] = []
    # Cabinet interiors and glass marks in wall inches (SPEC-IN14), each naming a part here.
    interiors: list[PayloadInterior] = []
    glassMarks: list[PayloadGlassMark] = []
    # Pull outlines per part (SPEC-HP5); each names a part in this elevation.
    pulls: list[PayloadPull] = []
    # Accessory, leg and fixture loops per part (SPEC-SH4, SH7, PL3), optional in payload v1.
    shapes: list[PayloadShape] = []
    # Pre-positioned badges in drawing inches (SPEC-50.13), always exported.
    partNumbers: list[PayloadPartNumber] = []
    # Pre-positioned notes (SL4), each naming a part in this elevation.
    notes: list[PayloadNote] = []
    callouts: list[PayloadCallout] = []
    """Pre-positioned run callouts drawn on NOTES after the part notes (DT5.1)."""

    @model_validator(mode="after")
    def check_trim_bounds(self):
        if self.trim is not None:
            for value in (self.trim.left, self.trim.right):
                if value is not None and not 0 <= value <= self.length:
                    raise ValueError("Trim must fit inside the elevation's length")
        return self

    @model_validator(mode="after")
    def check_face_bounds(self):
        for face in self.faces or []:
            if face.dx + face.length > self.length + 1e-6 or face.height > self.height + 1e-6:
                raise ValueError("Faces must fit inside the elevation's bounds")
        return self

    @model_validator(mode="after")
    def check_door_detail_parts(self):
        part_ids = {part.id for part in self.parts}
        unknown_ids = sorted({detail.partId for detail in self.doorDetails} - part_ids)
        if unknown_ids:
            raise ValueError(f"Door details name unknown part ids: {', '.join(unknown_ids)}")
        unknown_ids = sorted({mark.partId for mark in self.swingMarks} - part_ids)
        if unknown_ids:
            raise ValueError(f"Swing marks name unknown part ids: {', '.join(unknown_ids)}")
        unknown_ids = sorted({interior.partId for interior in self.interiors} - part_ids)
        if unknown_ids:
            raise ValueError(f"Interiors name unknown part ids: {', '.join(unknown_ids)}")
        unknown_ids = sorted({mark.partId for mark in self.glassMarks} - part_ids)
        if unknown_ids:
            raise ValueError(f"Glass marks name unknown part ids: {', '.join(unknown_ids)}")
        unknown_ids = sorted({pull.partId for pull in self.pulls} - part_ids)
        if unknown_ids:
            raise ValueError(f"Pulls name unknown part ids: {', '.join(unknown_ids)}")
        unknown_ids = sorted({shape.partId for shape in self.shapes} - part_ids)
        if unknown_ids:
            raise ValueError(f"Shapes name unknown part ids: {', '.join(unknown_ids)}")
        unknown_ids = sorted({note.partId for note in self.notes} - part_ids)
        if unknown_ids:
            raise ValueError(f"Notes name unknown part ids: {', '.join(unknown_ids)}")
        return self


class PayloadPlanPart(BaseModel):
    """One outline in plan (SPEC-44), in plan inches with y up. Walls are joined and voids cut out of them."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    kind: Literal[
        "wall", "void", "opening", "casing", "recess", "soffit", "cabinet", "face",
        "filler", "end_panel", "panel", "frame", "shelf", "wall_end_panel", "countertop",
    ]
    runId: str | None = None
    points: list[tuple[float, float]] = Field(min_length=2)
    closed: bool = True
    dashed: bool = False
    # How high its top is (SPEC-44.1). A part with a top hides the lines of lower parts under it; None is drawn over all.
    top: float | None = None


class PayloadPlanShape(BaseModel):
    """Leg or fixture loops in plan (x, y[, bulge]) inches, y up, occluding at top height."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    kind: Literal["leg", "fixture"]
    top: float = Field(allow_inf_nan=False)
    loops: list[PayloadShapeLoop] = Field(min_length=1)


class PayloadPlanDimension(BaseModel):
    """One aligned dimension in plan (SPEC-45), plan inches with y up: measured from start to end,
    extension lines from those points, the dimension line `offset` to the left of start→end (negative: right)."""

    model_config = ConfigDict(extra="forbid")

    row: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    start: tuple[float, float]
    end: tuple[float, float]
    offset: float
    text: str = Field(min_length=1)
    # Where the text's middle goes when it doesn't fit between the ticks; None = on the line.
    textAt: tuple[float, float] | None = None


class PayloadPlanMark(BaseModel):
    """An elevation marker or a label in plan (SPEC-45.1), plan inches with y up. Geometry draws the symbol
    at its paper size; the designer places it."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["elevation", "label"]
    at: tuple[float, float]
    text: str = Field(min_length=1)
    # An elevation marker's flag points this way, at the wall face it looks at (a unit vector).
    direction: tuple[float, float] | None = None
    # A label's angle, degrees counter-clockwise.
    rotation: float = 0


class PayloadPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parts: list[PayloadPlanPart] = []
    # Leg and fixture outlines participate in the parts' hidden-line pass at their top height.
    shapes: list[PayloadPlanShape] = []
    # Wall lengths and the rows along each face (SPEC-45); depths and clearances in 45.2.
    dimensions: list[PayloadPlanDimension] = []
    # Elevation markers and door, window and recess labels (SPEC-45.1).
    marks: list[PayloadPlanMark] = []


class PayloadDoorSketchDim(BaseModel):
    """A labelled y span at left/right, or x span at top/bottom, in section inches (SL4.5)."""

    model_config = ConfigDict(extra="forbid")

    side: Literal["left", "right", "bottom", "top"]
    start: float
    end: float
    text: str = Field(max_length=16)

    @model_validator(mode="after")
    def check_span(self):
        if self.end <= self.start:
            raise ValueError("Door sketch dimension end must be greater than start")
        return self


class PayloadDoorSketchLabel(BaseModel):
    """A profile name and its placed x bounds and top in section inches (SL4.3)."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=40)
    x0: float
    x1: float
    top: float

    @model_validator(mode="after")
    def check_span(self):
        if self.x1 < self.x0:
            raise ValueError("Door sketch label x1 must be at or after x0")
        return self


class PayloadDoorSketch(BaseModel):
    """Closed wood, cut and applied profiles in door-section inches (SL4.2)."""

    model_config = ConfigDict(extra="forbid")

    body: list[PayloadShapeLoop] = Field(min_length=1, max_length=8)
    cuts: list[PayloadShapeLoop] = Field(max_length=16)
    applied: list[PayloadShapeLoop] = Field(max_length=16)
    openX: float
    dims: list[PayloadDoorSketchDim] = Field(max_length=16)
    labels: list[PayloadDoorSketchLabel] = Field(max_length=8)

    @model_validator(mode="after")
    def check_closed_loops(self):
        if any(not loop.closed for loop in (*self.body, *self.cuts, *self.applied)):
            raise ValueError("Door sketch loops must be closed")
        return self


class PayloadDetailWindow(BaseModel):
    """Clipping bounds in section inches, with x toward the room and y upward (DT1)."""

    model_config = ConfigDict(extra="forbid")

    minX: float
    minY: float
    maxX: float
    maxY: float

    @model_validator(mode="after")
    def check_bounds(self):
        if not (self.maxX > self.minX and self.maxY > self.minY):
            raise ValueError("Detail window must have positive width and height")
        return self


class PayloadDetailPart(BaseModel):
    """A closed section loop with an optional solid grey fill (DT1)."""

    model_config = ConfigDict(extra="forbid")

    loop: PayloadShapeLoop
    fill: Literal["grey", "none"]

    @model_validator(mode="after")
    def check_closed_loop(self):
        if not self.loop.closed:
            raise ValueError("Detail part loop must be closed")
        return self


class PayloadDetailLine(BaseModel):
    """A floor, ceiling or wall segment in section inches (DT1)."""

    model_config = ConfigDict(extra="forbid")

    start: tuple[float, float]
    end: tuple[float, float]


class PayloadDetailLabel(BaseModel):
    """Aligned section text with a curved leader from its end, below its centre or above it (DT1.3.1)."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=24)
    at: tuple[float, float]
    target: tuple[float, float]
    align: Literal["left", "right"]
    leader: Literal["end", "below", "above"] = "end"


class PayloadDetailDim(BaseModel):
    """A horizontal or vertical section dimension with supplied display text (DT1)."""

    model_config = ConfigDict(extra="forbid")

    p1: tuple[float, float]
    p2: tuple[float, float]
    angle: Literal[0, 90]
    at: float
    text: str = Field(min_length=1, max_length=16)


class PayloadDetail(BaseModel):
    """A clipped section drawing and its title, placed beside the spec box (DT1).

    Optional unknownAt marks an unknown shape at section inches inside the window (DT2).
    Optional verify adds a red VERIFY caption below the detail captions (DT4.1).
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["toe_kick", "furniture_base", "crown", "light_rail", "light_trough", "nosing"]
    title: str = Field(min_length=1, max_length=40)
    subtitle: str = Field(default="", max_length=60)
    verify: bool = False
    window: PayloadDetailWindow
    parts: list[PayloadDetailPart] = Field(max_length=24)
    lines: list[PayloadDetailLine] = Field(max_length=8)
    labels: list[PayloadDetailLabel] = Field(max_length=8)
    dims: list[PayloadDetailDim] = Field(max_length=6)
    unknownAt: tuple[float, float] | None = None

    @model_validator(mode="after")
    def check_unknown_at(self):
        if self.unknownAt is not None:
            x, y = self.unknownAt
            if not (self.window.minX <= x <= self.window.maxX
                    and self.window.minY <= y <= self.window.maxY):
                raise ValueError("Detail unknownAt must be inside the window")
        return self


class PayloadSheetSpec(BaseModel):
    """Room specs; null interiors/drawers and empty doorDetail omit those sections.

    Blank strings print as TBD on the sheet (SL4.1). Optional doorSketches align
    with doorDetail; null entries retain the text-only row (SL4.2). Details are
    optional section drawings placed beside the specification box (DT1).
    Nonempty doorVerify prints a warning below the box, up to 60 characters (DT4.2).
    Optional doorLabels align with doorDetail: up to ten labels of 1–12 characters
    identify styles beside their sketches (DT4.2.1).
    Optional doorHeadings align with doorDetail: up to ten headings of 1–24
    characters replace the shared heading with one title per row (DT8).
    """

    model_config = ConfigDict(extra="forbid")

    wood: str = Field(max_length=80)
    finish: str = Field(max_length=80)
    interiors: str | None = Field(max_length=80)
    drawers: str | None = Field(max_length=80)
    doorDetail: list[Annotated[str, Field(max_length=120)]] = Field(max_length=10)
    doorVerify: str = Field(default="", max_length=60)
    doorSketches: list[PayloadDoorSketch | None] = Field(default_factory=list, max_length=10)
    doorLabels: list[Annotated[str, Field(min_length=1, max_length=12)]] = Field(
        default_factory=list, max_length=10,
    )
    doorHeadings: list[Annotated[str, Field(min_length=1, max_length=24)]] = Field(
        default_factory=list, max_length=10,
    )
    details: list[PayloadDetail] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def check_door_row_counts(self):
        if self.doorSketches and len(self.doorSketches) != len(self.doorDetail):
            raise ValueError("doorSketches must be empty or match doorDetail length")
        if self.doorLabels and len(self.doorLabels) != len(self.doorDetail):
            raise ValueError("doorLabels must be empty or match doorDetail length")
        if self.doorHeadings and len(self.doorHeadings) != len(self.doorDetail):
            raise ValueError("doorHeadings must be empty or match doorDetail length")
        return self


class PayloadSheet(BaseModel):
    """Sheet title-block values; logoSvg is optional SVG file text (SL2).

    Other values print as sent; revisions are oldest first (SL1).
    """

    model_config = ConfigDict(extra="forbid")

    jobTitle: str = Field(max_length=80)
    jobAddress: str = Field(max_length=120)
    date: str = Field(max_length=20)
    page: str = Field(max_length=10)
    revisions: list[Annotated[str, Field(max_length=80)]] = Field(max_length=50)
    logoSvg: str | None = Field(default=None, max_length=500_000)
    spec: PayloadSheetSpec | None = Field(
        default=None, description="Optional room specification box above the views (SL4).",
    )


class PayloadSheetSetTitle(BaseModel):
    """Shared sheet title-block values and the sheet set's filename job name (SL5)."""

    model_config = ConfigDict(extra="forbid")

    jobName: str = Field(max_length=80)
    jobTitle: str = Field(max_length=80)
    jobAddress: str = Field(max_length=120)
    date: str = Field(max_length=20)
    revisions: list[Annotated[str, Field(max_length=80)]] = Field(max_length=50)
    logoSvg: str | None = Field(default=None, max_length=500_000)


class PayloadSheetRoom(BaseModel):
    """One room's views, spec and whether it changed since last sent (SL6.2)."""

    model_config = ConfigDict(extra="forbid")

    room: PayloadRoom
    plan: PayloadPlan | None = None
    elevations: list[PayloadElevation]
    spec: PayloadSheetSpec | None = None
    changed: bool = False
    movedIn: bool = False  # put on its saved page by "Move to page"; leaves first if it doesn't fit (SL6.2.1)


class PayloadSheetAssignmentPage(BaseModel):
    """A saved positive page number and its ordered room IDs, possibly empty (SL6.2)."""

    model_config = ConfigDict(extra="forbid")

    page: int = Field(gt=0)
    roomIds: list[str]


class PayloadSheetAssignment(BaseModel):
    """Saved pages and optional paperSize metadata; geometry ignores that metadata (SL7.2).

    Page numbers ascend with gaps allowed; rooms are unique (SL6.2).
    """

    model_config = ConfigDict(extra="forbid")

    format: Literal[1]
    paperSize: Literal["letter", "ledger", "archD"] | None = None
    pages: list[PayloadSheetAssignmentPage]

    @model_validator(mode="after")
    def check_pages(self):
        numbers = [page.page for page in self.pages]
        if any(left >= right for left, right in zip(numbers, numbers[1:])):
            raise ValueError("assignment page numbers must be positive and ascending")
        room_ids = [room_id for page in self.pages for room_id in page.roomIds]
        if len(set(room_ids)) != len(room_ids):
            raise ValueError("a room must not be listed twice in assignment")
        return self


class SheetSetPayload(BaseModel):
    """Sent rooms packed fresh or placed on a saved assignment (SL6.2).

    Null printPages selects all occupied pages; pageRevisions overrides the
    shared revision lines per page. Unsent saved pages stay in the assignment.
    paperSize selects the sheet template; omitted or null uses Arch D (SL7.2).
    """

    model_config = ConfigDict(extra="forbid")

    payloadVersion: Literal[1]
    units: Literal["in"]
    plotScale: float | None = Field(default=None, gt=0)
    paperSize: Literal["letter", "ledger", "archD"] | None = None
    sheet: PayloadSheetSetTitle
    rooms: list[PayloadSheetRoom] = Field(min_length=1, max_length=40)
    assignment: PayloadSheetAssignment | None = None
    printPages: list[int] | None = None
    pageRevisions: dict[str, Annotated[
        list[Annotated[str, Field(max_length=80)]], Field(max_length=50),
    ]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_assignment(self):
        sent = {room.room.id for room in self.rooms}
        if len(sent) != len(self.rooms):
            raise ValueError("room ids in rooms must not repeat")
        if self.assignment is None:
            if self.printPages is not None:
                raise ValueError("printPages requires assignment")
            return self

        pages = {page.page: set(page.roomIds) for page in self.assignment.pages}
        for room_ids in pages.values():
            if room_ids & sent and not room_ids <= sent:
                raise ValueError("a saved page must have all its rooms sent or none")
        requested = (set(self.printPages) if self.printPages is not None
                     else {page for page, room_ids in pages.items() if room_ids})
        if not requested <= pages.keys():
            raise ValueError("printPages must name pages in assignment")
        if any(not pages[page] <= sent for page in requested):
            raise ValueError("a page to be printed must have its rooms sent")
        assigned = {room_id for room_ids in pages.values() for room_id in room_ids}
        if sent - assigned and pages and not pages[max(pages)] <= sent:
            raise ValueError("new rooms require the highest page's rooms to be sent")
        return self


class PayloadShopDrawings(BaseModel):
    """Letter shop drawing footer values and ordered copy labels (SR2).

    Optional spec adds the sheet's specification box and ordered details (SR3).
    Views may be disabled to print the spec and its details alone (SR6).
    """

    model_config = ConfigDict(extra="forbid")

    job: str = Field(max_length=80)
    room: str = Field(max_length=80)
    revision: str | None = Field(default=None, max_length=120)
    copies: list[Annotated[str, Field(max_length=20)] | None] = Field(min_length=1, max_length=6)
    spec: PayloadSheetSpec | None = None
    views: bool = True

    @model_validator(mode="after")
    def check_views_spec(self):
        if not self.views and self.spec is None:
            raise ValueError("views false needs spec")
        return self


class DrawingPayload(BaseModel):
    """Drawing request; paperSize defaults to Arch D for sheets, otherwise letter."""

    model_config = ConfigDict(extra="forbid")

    payloadVersion: Literal[1]
    units: Literal["in"]
    room: PayloadRoom
    elevations: list[PayloadElevation]
    # Drawing scale (SPEC-43): 24 is 1/2" = 1'-0". None draws at 24, so a payload without it round-trips.
    plotScale: float | None = Field(default=None, gt=0)
    paperSize: Literal["letter", "ledger", "archD"] | None = None
    # The room in plan (SPEC-44). None draws no plan.dxf, so a payload without it round-trips.
    plan: PayloadPlan | None = None
    sheet: PayloadSheet | None = Field(
        default=None, description="Optional sheet and title block; absent keeps separate view pages (SL1).",
    )
    shopDrawings: PayloadShopDrawings | None = Field(
        default=None, description="Optional letter shop drawing copies and footer values (SR2).",
    )

    @model_validator(mode="after")
    def separate_shop_drawings_and_sheet(self):
        if self.shopDrawings is not None and self.sheet is not None:
            raise ValueError("shopDrawings and sheet cannot be used together")
        return self
