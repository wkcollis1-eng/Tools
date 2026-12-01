"""Copper thickness of a board's outer layers, read from the (stackup) in its .kicad_pcb text.

Standard library only, so the kicad/ and solve/ tools both import it: one copy of how the thickness is read
(R10). KiCad 10's Python does not wrap the stackup (GetStackupDescriptor() returns a bare SwigPyObject), so
the board text is the only reader. Written 2026-10-08: until then every tool assumed 1 oz (35 um)."""

import math
import re

RHO = 1.724e-8  # ohm.m, annealed copper at 20 C
ASSUMED = 35e-6  # m: what every tool assumed before 2026-10-08; used only when a board declares no stackup
COPPER = re.compile(r'\(layer "([^"]+)"\s*\(type "copper"\)\s*\(thickness ([0-9.]+)')


def layers(text):
    """{layer: thickness in um} for every copper layer of a .kicad_pcb text's stackup; None when it has none.

    dump.py records this, so a tool that reads a dump gets the same answer as one that reads the board."""
    i = text.find("(stackup")
    if i < 0:
        return None
    # in um, rounded: 0.035 mm * 1e-3 is 1 ulp off 35e-6, and 35.0 * 1e-6 is the value the tools used before
    return {n: round(float(v) * 1e3, 6) for n, v in COPPER.findall(text, i)}


def outer(cu):
    """(thickness in m, a note saying where it came from) for F.Cu and B.Cu, from layers().

    ValueError when the stackup lacks either layer or gives them different thicknesses: the solvers give
    both layers one sheet resistance."""
    if cu is None:
        return ASSUMED, "no stackup in the board, 35 um assumed"
    um = {n: v for n, v in cu.items() if n in ("F.Cu", "B.Cu")}
    if sorted(um) != ["B.Cu", "F.Cu"]:
        raise ValueError(
            f"the stackup gives copper for {sorted(um)}, not F.Cu and B.Cu"
        )
    if um["F.Cu"] != um["B.Cu"]:
        raise ValueError(
            f"F.Cu {um['F.Cu']:g} um and B.Cu {um['B.Cu']:g} um differ; "
            "these tools give both layers one thickness"
        )
    return um["F.Cu"] * 1e-6, f"stackup, F.Cu and B.Cu {um['F.Cu']:g} um"


def thickness(cu, t_um=None, option="--t-um"):
    """(thickness in m, the line a tool prints first): t_um (given by the tool's option) if not None, else
    outer(cu), where cu is layers(board text) or a dump's "copper_um".

    ValueError as outer(). One copy of that line, so every tool states its copper the same way."""
    t, why = (t_um * 1e-6, option) if t_um is not None else outer(cu)
    return t, f"copper {t * 1e6:g} um: {why}"


# -- via barrels (2026-12-01) -------------------------------------------------------------------------------
# Until 2026-12-01 netdrop.py and pdn.py made every via one ideal node over both layers, and gnd_drop.py did
# unless given --barrel-mohm. A via is a plated tube: its barrel is in series with every amp that changes layer
# through it. The plating is the fab's, so it comes from the board's profile (boardprofile "fab"), never a
# default here: OSH Park 2-layer is 1 mil, 25.4 um [S, docs.oshpark.com/services/two-layer, Copper
# Specifications], and another fab's is not that.
THICKNESS = re.compile(r"\(general\s*\(thickness ([0-9.]+)\)")


def board_mm(text):
    """The board's thickness in mm, from (general (thickness X)) in a .kicad_pcb text; None when absent."""
    m = THICKNESS.search(text)
    return float(m.group(1)) if m else None


def barrel_ohm(drill_mm, length_mm, plating_um):
    """Ohms of a plated tube [D]: R = RHO * L / (pi * (d + t) * t), its wall area pi/4 ((d + 2t)^2 - d^2) with
    d the hole inside the plating (the finished hole), t the plating and L the board's thickness."""
    d, L, t = drill_mm * 1e-3, length_mm * 1e-3, plating_um * 1e-6
    return RHO * L / (math.pi * (d + t) * t)


def barrels(fab, length_mm, drills, ideal=False, option="--ideal-vias"):
    """(barrel, the line a tool prints about its vias): barrel(drill_mm) -> ohms, or None for ideal vias.

    fab is the profile's "fab" ({"plating_um", "source"}) or None; length_mm is board_mm(text); drills are the
    via drills (mm) the tool will solve, for the line only. A via's drill is read as its finished hole [I]:
    KiCad's drill is what the fab is asked for, and the OSH Park page does not say whether it is finished.
    Read as the drilled hole (plating inside it) the barrel is larger, and the line prints that too, so the
    assumption's size is in front of the reader. No fab, or `ideal`: None and a line that says IDEAL loudly
    and names the fix (R8). ValueError when the board gives no thickness."""
    if ideal:
        return None, f"vias: ideal, every via one node over both layers ({option})"
    if fab is None:
        return None, (
            'vias: IDEAL - the profile has no "fab": {"plating_um": N, "source": "..."}, so every via barrel '
            f"is 0 ohm and a layer change through a via costs nothing; add it, or give {option} to say so"
        )
    if length_mm is None:
        raise ValueError(
            f"the board file gives no (general (thickness)), which the via barrels need; give {option}"
        )
    t = fab["plating_um"]
    each = (
        ", ".join(
            f"{d:g} mm drill {barrel_ohm(d, length_mm, t) * 1e3:.3f} mohm "
            f"({barrel_ohm(d - 2 * t * 1e-3, length_mm, t) * 1e3:.3f} if drilled)"
            for d in sorted(set(drills))
        )
        or "none on these nets"
    )
    return (
        lambda d: barrel_ohm(d, length_mm, t),
        f"vias: barrels from geometry, plating {t:g} um [{fab['source']}], board {length_mm:g} mm, "
        f"drill read as the finished hole [I]: {each}",
    )
