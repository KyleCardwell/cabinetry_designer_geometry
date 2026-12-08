"""Centreline marks and callouts. The designer places them; geometry draws them."""

from ezdxf.enums import TextEntityAlignment

from src.dxf.writer import DIMSTYLE_PAPER, TEXT_STYLE


LEADER_BULGE = 0.3
CALLOUT_COLOR = 5  # ACI blue: callout text and leaders (Kyle 2026-12-08)


def add_marks(modelspace, marks, plot_scale) -> None:
    for mark in marks:
        modelspace.add_line(
            (mark.x, mark.bottom), (mark.x, mark.top),
            dxfattribs={"layer": "CENTERLINES"},
        )
        modelspace.add_text(
            mark.text,
            height=DIMSTYLE_PAPER["dimtxt"] * plot_scale,
            dxfattribs={"layer": "DIMENSIONS", "style": TEXT_STYLE},
        ).set_placement(
            (mark.textX, mark.textZ), align=TextEntityAlignment.MIDDLE_CENTER,
        )


def add_callouts(modelspace, callouts, plot_scale) -> None:
    """Draw centred callout text and counter-clockwise arc leaders on NOTES (DT5.1)."""
    for callout in callouts:
        modelspace.add_text(
            callout.text,
            height=DIMSTYLE_PAPER["dimtxt"] * plot_scale,
            dxfattribs={"layer": "NOTES", "style": TEXT_STYLE, "color": CALLOUT_COLOR},
        ).set_placement((callout.x, callout.z), align=TextEntityAlignment.MIDDLE_CENTER)
        leader = callout.leader
        modelspace.add_lwpolyline(
            [(leader.x1, leader.z1, LEADER_BULGE), (leader.x2, leader.z2, 0)],
            format="xyb", dxfattribs={"layer": "NOTES", "color": CALLOUT_COLOR},
        )
