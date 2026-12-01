"""Compare two RS-274X Gerber files by geometry, ignoring primitive order and aperture numbers: SAME or DIFF.

Why (2026-12-01): one board's copper exported by KiCad 10.0.6 and 10.0.8 differed as text, in object order and
aperture numbering only. A text diff called the fab set stale; this compares what would be plotted.

Each file becomes a multiset of primitives, each carrying the layer polarity (%LPD/%LPC) it was drawn in:
  flash   (aperture, x, y)
  line    (aperture, the two endpoints sorted)
  arc     (aperture, absolute centre, the two endpoints sorted, direction flipped if sorting swapped them)
  region  (each contour rotated to its least vertex and read in its lesser direction; contours sorted)
An aperture is its definition, a macro's body included, never its D number.

Ignored: G04 comments, the X2 attributes %TF %TA %TO %TD, and G01/G75 mode words. The format (%FS) and units
(%MO) must match between the files, or the coordinates are not comparable and the files are refused.
Anything else it does not know (step and repeat, mirroring, an arc inside a region, single-quadrant arcs, an
Excellon drill file, a file with no %FS/%MO header) is refused with exit 2, never skipped: a skipped command
could hide a difference. An empty layer (a header and no primitives, as KiCad writes for paste on a THT board)
is a valid image and compares like any other.
Coordinates print in the file's integer units (KiCad: %FSLAX46Y46 in mm, so 1 = 1 nm).

usage: gerbgeom.py A.gbr B.gbr      exit 0 SAME, 1 DIFF, 2 refused
       gerbgeom.py --self-test      proves each normalisation keeps SAME and each kind of change gives DIFF
"""

import re
import sys
from collections import Counter

ADD = re.compile(r"%ADD(\d+)([^,*]+)(?:,([^*]*))?\*%$")
AM = re.compile(r"%AM([^*]+)\*(.*)%$", re.S)
XY = re.compile(r"(?:X(-?\d+))?(?:Y(-?\d+))?(?:I(-?\d+))?(?:J(-?\d+))?D0?([123])\*$")
SKIP = ("G04", "%TF", "%TA", "%TO", "%TD")
LIMIT = 8  # primitives listed per side


class Refused(Exception):
    pass


def canon_contour(pts):
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    if not pts:
        return ()
    i = pts.index(min(pts))
    fwd = pts[i:] + pts[:i]
    rev = [fwd[0]] + fwd[1:][::-1]
    return tuple(min(fwd, rev))


def prims(text, name):
    """The multiset of primitives in one file, and its (%FS, %MO) header."""
    macros, apdef, fmt = {}, {}, {}
    ap = None
    x = y = 0
    interp, quadrant, pol, region, contours = "G01", None, "D", False, []
    out = Counter()
    # one token per %...% extended block (a macro spans lines) or per ordinary line
    for raw in re.findall(r"%[^%]*%|[^%\n]+", text.replace("\r\n", "\n")):
        ln = raw.strip().replace("\n", "")
        if not ln or ln.startswith(SKIP):
            continue
        if ln.startswith("%"):
            m = AM.match(ln)
            if m:  # primitive 0 is a comment
                body = [
                    p for p in m.group(2).split("*") if p and not p.startswith("0 ")
                ]
                macros[m.group(1)] = "*".join(body)
                continue
            m = ADD.match(ln)
            if m:
                tmpl = m.group(2)
                apdef[m.group(1)] = (tmpl, macros.get(tmpl, ""), m.group(3) or "")
                continue
            if ln in ("%LPD*%", "%LPC*%"):
                pol = ln[3]
                continue
            if ln.startswith(("%FS", "%MO")):
                fmt[ln[1:3]] = ln
                continue
            raise Refused(f"{name}: unsupported extended command {ln[:60]!r}")
        if ln == "G36*":
            region, contours = True, []
            continue
        if ln == "G37*":
            if contours:
                out[
                    ("region", pol, tuple(sorted(canon_contour(c) for c in contours)))
                ] += 1
            region = False
            continue
        if ln in ("G74*", "G75*"):
            quadrant = ln[:3]
            continue
        if ln[:3] in ("G01", "G02", "G03"):
            interp, ln = ln[:3], ln[3:]
        if ln in ("*", "M02*"):
            continue
        m = re.match(r"D(\d{2,})\*$", ln)
        if m:
            if m.group(1) not in apdef:
                raise Refused(
                    f"{name}: aperture D{m.group(1)} used before it is defined"
                )
            ap = apdef[m.group(1)]
            continue
        m = XY.match(ln)
        if not m:
            raise Refused(
                f"{name}: not RS-274X at {raw.strip()[:60]!r} (an Excellon drill file? compare those as text)"
            )
        nx = int(m.group(1)) if m.group(1) is not None else x
        ny = int(m.group(2)) if m.group(2) is not None else y
        op = m.group(5)
        if region:
            if op == "2":
                contours.append([(nx, ny)])  # a D02 starts a new contour
            elif op == "1":
                if interp != "G01":
                    raise Refused(f"{name}: arc inside a region is not supported")
                if not contours:
                    contours.append([(x, y)])
                contours[-1].append((nx, ny))
            else:
                raise Refused(f"{name}: flash inside a region")
        elif op == "3":
            out[("flash", pol, ap, nx, ny)] += 1
        elif op == "1":
            if interp == "G01":
                out[("line", pol, ap, tuple(sorted([(x, y), (nx, ny)])))] += 1
            else:
                if quadrant != "G75":
                    raise Refused(f"{name}: arc outside multi-quadrant mode (G75)")
                i = int(m.group(3) or 0)
                j = int(m.group(4) or 0)
                a, b = (x, y), (nx, ny)
                cw = interp == "G02"
                if b < a:
                    a, b, cw = b, a, not cw
                if a == b:
                    cw = True  # a full circle is the same either way round
                out[
                    ("arc", pol, ap, (x + i, y + j), (a, b), "cw" if cw else "ccw")
                ] += 1
        x, y = nx, ny
    if set(fmt) != {"FS", "MO"}:
        raise Refused(f"{name}: no %FS and %MO header, not a Gerber file")
    return out, fmt


def compare(ta, tb, na="A", nb="B"):
    (pa, fa), (pb, fb) = prims(ta, na), prims(tb, nb)
    if fa != fb:
        raise Refused(
            f"format or units differ, coordinates not comparable: {fa} vs {fb}"
        )
    return pa, pb, pa - pb, pb - pa


def kinds(c):
    k = Counter()
    for key, n in c.items():
        k[key[0]] += n
    return " ".join(f"{t} {k[t]}" for t in ("flash", "line", "arc", "region"))


def self_test():
    base = (
        "%FSLAX46Y46*%\n%MOMM*%\n%AMBox*\n0 a comment*\n21,1,$1,$2,0,0,0*%\n"
        "%ADD10C,0.300*%\n%ADD11R,1.0X1.0*%\n%ADD12Box,1.0X2.0*%\n%LPD*%\n"
        "D10*\nX100Y100D03*\nX200Y200D03*\nD11*\nX0Y0D02*\nX500Y0D01*\n"
        "D12*\nX0Y0D02*\nG75*\nG03*\nX100Y0I50J0D01*\nG01*\n"
        "G36*\nX0Y0D02*\nX10Y0D01*\nX10Y10D01*\nX0Y10D01*\nX0Y0D01*\nG37*\nM02*\n"
    )
    # same geometry: apertures renumbered, objects reordered, line and arc reversed, contour rotated and reversed,
    # the macro's comment changed, %TO attributes added
    same = (
        "%FSLAX46Y46*%\n%MOMM*%\n%AMBox*\n0 another comment*\n21,1,$1,$2,0,0,0*%\n"
        "%ADD12C,0.300*%\n%ADD10R,1.0X1.0*%\n%ADD11Box,1.0X2.0*%\n%LPD*%\n"
        "G36*\nX10Y10D02*\nX10Y0D01*\nX0Y0D01*\nX0Y10D01*\nX10Y10D01*\nG37*\n"
        "D11*\nX100Y0D02*\nG75*\nG02*\nX0Y0I-50J0D01*\nG01*\n"
        "%TO.N,GND*%\nD12*\nX200Y200D03*\nX100Y100D03*\n%TD*%\nD10*\nX500Y0D02*\nX0Y0D01*\nM02*\n"
    )
    diffs = {
        "moved flash": base.replace("X200Y200D03*", "X200Y210D03*"),
        "other aperture": base.replace("%ADD10C,0.300*%", "%ADD10C,0.350*%"),
        "macro body": base.replace("21,1,$1,$2,0,0,0*", "21,1,$1,$2,0,0,45*"),
        "clear polarity": base.replace("%LPD*%", "%LPC*%"),
        "arc direction": base.replace("G03*", "G02*"),
        "region vertex": base.replace("X10Y10D01*", "X10Y11D01*"),
        "extra flash": base.replace("M02*", "D10*\nX300Y300D03*\nM02*"),
        "empty layer": "%FSLAX46Y46*%\n%MOMM*%\nM02*\n",
    }
    refuse = {
        "units": base.replace("%MOMM*%", "%MOIN*%"),
        "step and repeat": base.replace("%LPD*%", "%LPD*%\n%SRX2Y1I1J0*%"),
        "drill file": "M48\n; DRILL file\nFMAT,2\nMETRIC\nT1C0.300\n%\nT1\nX1.0Y1.0\nM30\n",
        "no header": "X100Y100D03*\nM02*\n",
    }
    ok = True
    _, _, a, b = compare(base, same)
    r = not a and not b
    ok &= r
    print(
        f"{'ok ' if r else 'BAD'} renumbered, reordered, reversed, rotated, commented: {'SAME' if r else 'DIFF'} (want SAME)"
    )
    for what, t in diffs.items():
        _, _, a, b = compare(base, t)
        r = bool(a or b)
        ok &= r
        print(f"{'ok ' if r else 'BAD'} {what}: {'DIFF' if r else 'SAME'} (want DIFF)")
    for what, t in refuse.items():
        try:
            compare(base, t)
            r, why = False, "accepted"
        except Refused as e:
            r, why = True, str(e)
        ok &= r
        print(f"{'ok ' if r else 'BAD'} {what}: {why} (want refused)")
    print("SELF-TEST PASSED" if ok else "SELF-TEST FAILED")
    return 0 if ok else 1


def main(argv):
    if argv == ["--self-test"]:
        return self_test()
    if len(argv) != 2:
        print(__doc__)
        return 2
    try:
        texts = [open(p, encoding="utf-8").read() for p in argv]
        pa, pb, only_a, only_b = compare(*texts, *argv)
    except (Refused, UnicodeDecodeError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    print(f"A {sum(pa.values())} primitives: {kinds(pa)}")
    print(f"B {sum(pb.values())} primitives: {kinds(pb)}")
    for side, only in (("A", only_a), ("B", only_b)):
        rows = sorted(only.items(), key=lambda kv: repr(kv[0]))
        for k, n in rows[:LIMIT]:
            print(f"  only {side} x{n}: {str(k)[:160]}")
        if len(rows) > LIMIT:
            print(f"  only {side}: {len(rows) - LIMIT} more")
    same = not only_a and not only_b
    print(
        f"{'SAME' if same else 'DIFF'}  only-A {sum(only_a.values())}  only-B {sum(only_b.values())}"
    )
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
