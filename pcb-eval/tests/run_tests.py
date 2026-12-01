"""Regression and fault tests for pcb-eval: every tool, run through run.py on public boards.

usage: python tests/run_tests.py [--record] [NAME ...]
  no flag    compare each case with tests/expected/<case>.txt; exit 1 on any difference
  --record   rewrite those files (review the git diff before committing it)
  NAME       run only the cases whose name contains NAME

Each case runs its steps in an empty temporary directory and records every step's exit code, stdout and
stderr, and the sha256 of its named output files. Paths, CRLF, trailing blanks and wx's "duplicate image
handler" lines are normalised first. A case may also name patterns its last step's stdout and stderr must
or must not contain: the fault cases use them to show a check fires on a known fault and stays silent on
the clean board, and --record refuses to write a case whose patterns fail. Fixtures: fixtures/SOURCES.md.
Written 2026-10-08."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from run import KPY  # noqa: E402  (one copy of the KiCad Python path)

RUNPY = os.path.join(os.path.dirname(HERE), "run.py")
CLI = os.environ.get("KICAD_CLI", os.path.join(os.path.dirname(KPY), "kicad-cli.exe"))
F = os.path.join(HERE, "fixtures")
EXP = os.path.join(HERE, "expected")
T1100, T1709, UT = (
    "{F}/toc_1100.kicad_pcb",
    "{F}/toc_1709.kicad_pcb",
    "{F}/ups_tht.kicad_pcb",
)
DRC = ["CLI", "pcb", "drc", "--severity-all", "--format", "json", "-o"]
NOISE = re.compile(r"^Adding duplicate image handler")
# gnd_drop prints its wall-clock solve time. R13, 2026-10-08: 909025b recorded "solve 0.6s", so the case
# failed whenever the solve rounded to another tenth: reproduced as "solve 0.7s" under CPU load [M, n=2].
TIMING = re.compile(r"\bsolve \d+\.\ds\b")
WIDE = "w=VIN+:B.Cu:3.40:33.57,55.75,24.24,55.75"
# R7: each fault case must show its fault, and the clean case beside it must not.
OSH_OK = [(r"^ALL WITHIN OSH 2-LAYER LIMITS$", True), (r"^\s+FAIL ", False)]
OSH_DRILL = [
    (r"^\s+FAIL min plated drill\s+0\.2000 mm", True),
    (r"^OUTSIDE OSH LIMITS: min plated drill$", True),
]
ISL_CUT = r"GND vias 0  GND pads \[\]  <- no GND via or pad$"  # islands.py's tag for a cut-off island
U1_PAST = r"^U1 .*\n(?:    .*\n)*?    F\.Fab .* PAST EDGE "  # U1's own block, which make_fault.py moves
VM_RULES = r"^# rules: clearance %.3f hole-to-hole %.3f copper-to-edge %.3f mm "  # read from the board
# viamove at= spots for the via at 14.50,21.00, each legal under toc_1100's 0.2/0.25/0.5 and not under the
# 0.25/0.30/0.60 of "make_fault.py rules": copper 0.55 mm inside the left edge; hole 0.275 mm from via
# 14.50,29.50's (0.575 - 0.15 - 0.15); copper 0.225 mm from the 3.40 mm VIN+ (57.975 - 55.75 - 1.70 - 0.30).
# common/copper.py's answer, as each tool that reads it prints it
CU_STACK = r"^copper %(t)d um: stackup, F\.Cu and B\.Cu %(t)d um$"
CU_MIXED = r"copper: F\.Cu 35 um and B\.Cu 70 um differ; these tools give both layers one thickness"
CU_NONE = r"^copper 35 um: no stackup in the board, 35 um assumed$"
# inplace.py's rules line: clearance, its source, copper-to-edge, its source ("board" = board design settings)
IP_RULES = r"^# rules: clearance %.3f mm \(%s.*\) copper-to-edge %.3f mm \(%s.*\)$"
VM_AT = [
    "at=14.50,21.00:14.35,21.00",
    "at=14.50,21.00:14.50,28.925",
    "at=14.50,21.00:30.00,57.975",
]
DUMP_CU = r"copper_um \{'F\.Cu': 35\.0, 'B\.Cu': 35\.0\}$"  # dump.py's ok line on a 35 um stackup
OLD_DUMP = '{"edge": [0, 0, 0, 0, 0, 0], "fps": [], "tracks": [], "vias": [], "zones": [], "texts": []}\n'
DUMP_SAME = [
    (r"^edge True ", True),
    (r"^copper_um True ", True),
    (r"^fps added \[\] removed \[\]$", True),
    (r"^vias (\d+) -> \1 \+ \[\] - \[\]$", True),
    (r"texts same: True$", True),
    (r"CHANGED|NEW|ADDED|REMOVED|^  [+-] track|^ zone (?!same)", False),
]

# The one Top Off Charger profile: beside toc_1100, and passed to toc_1709 (same pads) and the fault copies
TOCP = "{F}/toc_1100.pcb-eval.json"
PROF_BESIDE = r"^profile \{F\}/toc_1100\.pcb-eval\.json \(beside the board\)$"
NO_PROF = r"no profile: no \S+\.pcb-eval\.json; write one there or give "
# common/groundnet.py: GND unless given, and refused when the board has none (make_fault.py gndname)
GND_DEFAULT = r"^ground net GND \(default\)$"
GND_GIVEN = r"^ground net GNDX \(given\)$"
NO_GND = r"this board has no net GND; give "
with open(os.path.join(F, "toc_1100.pcb-eval.json"), encoding="utf-8") as _f:
    TOC_PROF = json.load(_f)
# R7: a profile naming a pad the board lacks, one with a misspelt key, and one with a net fewer
PROF_PAD = json.dumps(
    {**TOC_PROF, "paths": {**TOC_PROF["paths"], "VIN+": [[["U5", "3"]], [["U9", "7"]]]}}
)
PROF_GND = json.dumps({**TOC_PROF, "gnd": {**TOC_PROF["gnd"], "source": ["TB9", None]}})
PROF_KEY = '{"path": {}}\n'
# pdn.py (2026-11-25). Its rails are written by each case, not added to TOCP, whose dump.py copy is in the dump
# cases' expected files. The currents are test values, not the Top Off Charger's. VIN+ at 1 A must read what
# netdrop reads for VIN+ (6.813 mohm, netdrop_toc_1100.txt); each fault changes one field of it.
PDN_VIN = {"source": ["U5", "3"], "loads": [[["U2", "7"], 1.0]], "budget_mv": 10}
PDN_GND = {
    "source": ["TB2", None],
    "loads": [[["TB1", None], 2.0], [["U3", "2"], 0.1]],
    "budget_mv": 5,
}


def pdn_prof(**vin):
    return json.dumps({"pdn": {"VIN+": {**PDN_VIN, **vin}}})


PDN_RUN = ["RUN", "pdn", T1100, "--h", "0.1", "--profile", "p.json"]
PDN_BAD = r"OVER|REFUSED|UNDECIDED|UNSETTLED"
PDN_NONE = r"^PDN "  # the verdict line: absent when the profile is refused before any rail is solved
# Via barrels (2026-12-01, common/copper.barrels). No "fab" in a profile must be said (R8): every profile above
# has none, so every netdrop, pdn and gnd_drop case prints VIAS_IDEAL. FAB_PROF is TOC_PROF with a plating.
VIAS_IDEAL = r'^vias: IDEAL - the profile has no "fab"'
VIAS_GEO = r"^vias: barrels from geometry, plating 25\.4 um \[.*\]: 0\.3 mm drill 1\.062 mohm \(1\.259 if drilled\)"
FAB_PROF = json.dumps(
    {
        **TOC_PROF,
        "fab": {"plating_um": 25.4, "source": "test value, OSH Park 2-layer 1 mil"},
    }
)
with open(os.path.join(F, "toc_1100.kicad_pcb"), encoding="utf-8") as _f:
    # the board without its thickness, which the barrels need: refused, not given a default
    NO_THICK, _n = re.subn(
        r"(\(general\s*)\(thickness [0-9.]+\)", r"\1", _f.read(), count=1
    )
    assert _n == 1
HOP = ["KPY", "make_fault.py", "viahop", T1100, "f.kicad_pcb", "V_Fused"]
HOP_RUN = [
    "RUN",
    "netdrop",
    "f.kicad_pcb",
    "--h",
    "0.1",
    "--net",
    "V_Fused",
    "--profile",
    "p.json",
]
# copper Gerbers into a directory: <dir>/<board>-F_Cu.gbr and -B_Cu.gbr
GERB = ["CLI", "pcb", "export", "gerbers", "--no-protel-ext", "-l", "F.Cu,B.Cu", "-o"]
GG_SAME = [(r"^SAME  only-A 0  only-B 0$", True), (r"^  only [AB]", False)]
WHOLE = r"^whole pour V\(TB2\.2@\(16\.79,24\.50\)\) - V\(TB1\.1@\(17\.50,68\.50\)\) = %s mohm$"
PROF_NETS = json.dumps(
    {
        **TOC_PROF,
        "paths": {k: v for k, v in TOC_PROF["paths"].items() if k != "V_Fused"},
    }
)

# name, steps, output files, [(regex, must match)] on the last step's stdout and stderr.
# A step is ["RUN", tool, args...], ["KPY", script in tests/, args...], ["CLI", args...] or ["WRITE", file, text].
CASES = [
    (
        "dump toc_1100",
        [["RUN", "dump", T1100, "o.json"]],
        ["o.json"],
        [(DUMP_CU, True), (PROF_BESIDE, True)],
    ),
    (
        "dump ups_tht",
        [["RUN", "dump", UT, "o.json"]],
        ["o.json"],
        [
            (DUMP_CU, True),
            (r"^profile none; tracknet\.py will refuse this dump \(" + NO_PROF, True),
        ],
    ),
    (
        "dump fault copper none",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "none"],
            ["RUN", "dump", "f.kicad_pcb", "o.json"],
        ],
        ["o.json"],
        [(r" copper_um None$", True)],
    ),
    (
        "dump fault profile key",
        [
            ["WRITE", "p.json", PROF_KEY],
            ["RUN", "dump", T1100, "o.json", "profile=p.json"],
        ],
        [],
        [(r"^profile p\.json: unknown keys \['path'\]", True), (r"^ok ", False)],
    ),
    ("connsilk toc_1100", [["RUN", "connsilk", T1100, "TB1,TB2,U4"]], [], []),
    ("connsilk ups_tht", [["RUN", "connsilk", UT, "TB1,TB2"]], [], []),
    ("fabcheck toc_1100", [["RUN", "fabcheck", T1100]], [], OSH_OK),
    ("fabcheck ups_tht", [["RUN", "fabcheck", UT]], [], OSH_OK),
    (
        "fabcheck fault drill",
        [
            ["KPY", "make_fault.py", "drill", T1100, "f.kicad_pcb"],
            ["RUN", "fabcheck", "f.kicad_pcb"],
        ],
        [],
        OSH_DRILL,
    ),
    (
        "inplace toc_1100",
        [["RUN", "inplace", T1100, "VIN+", "B.Cu"]],
        [],
        [(CU_STACK % {"t": 35}, True), (IP_RULES % (0.2, "board", 0.5, "board"), True)],
    ),
    (
        "inplace fault rules",
        [
            ["KPY", "make_fault.py", "rules", T1100, "f.kicad_pcb"],
            ["RUN", "inplace", "f.kicad_pcb", "VIN+", "B.Cu"],
        ],
        [],
        [(IP_RULES % (0.25, "board", 0.6, "board"), True)],
    ),
    (
        "inplace fault netclass",
        [
            ["KPY", "make_fault.py", "netclass", T1100, "f.kicad_pcb", "VIN+"],
            ["RUN", "inplace", "f.kicad_pcb", "VIN+", "B.Cu"],
        ],
        [],
        [
            (
                r"this board has netclass Power clearance 0\.3 mm; give clearance_mm$",
                True,
            ),
            (r"^# rules", False),
        ],
    ),
    (
        "inplace fault netclass clearance given",
        [
            ["KPY", "make_fault.py", "netclass", T1100, "f.kicad_pcb", "VIN+"],
            ["RUN", "inplace", "f.kicad_pcb", "VIN+", "B.Cu", "0.3"],
        ],
        [],
        [(IP_RULES % (0.3, "given", 0.5, "board"), True)],
    ),
    (
        "inplace fault dru",
        [
            ["KPY", "make_fault.py", "rules", T1100, "f.kicad_pcb"],
            ["WRITE", "f.kicad_dru", "(version 1)\n"],
            ["RUN", "inplace", "f.kicad_pcb", "VIN+", "B.Cu"],
        ],
        [],
        [
            (r"this board has custom rules f\.kicad_dru; give clearance_mm$", True),
            (r"^# rules", False),
        ],
    ),
    (
        "inplace toc_1100 t_um 70",
        [["RUN", "inplace", T1100, "VIN+", "B.Cu", "t_um=70"]],
        [],
        [(r"^copper 70 um: t_um=$", True)],
    ),
    (
        "inplace fault copper 70",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "70"],
            ["RUN", "inplace", "f.kicad_pcb", "VIN+", "B.Cu"],
        ],
        [],
        [(CU_STACK % {"t": 70}, True)],
    ),
    (
        "inplace fault copper mixed",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "35,70"],
            ["RUN", "inplace", "f.kicad_pcb", "VIN+", "B.Cu"],
        ],
        [],
        [(CU_MIXED, True), (r" mohm$", False)],
    ),
    (
        "inplace fault copper none",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "none"],
            ["RUN", "inplace", "f.kicad_pcb", "VIN+", "B.Cu"],
        ],
        [],
        [(CU_NONE, True)],
    ),
    (
        "islands toc_1100",
        [["RUN", "islands", T1100]],
        [],
        [(ISL_CUT, False), (GND_DEFAULT, True)],
    ),
    (
        "islands ups_tht",
        [["RUN", "islands", UT]],
        [],
        [(ISL_CUT, False), (GND_DEFAULT, True)],
    ),
    (
        "islands fault toc_1100",
        [
            ["KPY", "make_fault.py", "island", T1100, "f.kicad_pcb"],
            ["RUN", "islands", "f.kicad_pcb"],
        ],
        [],
        [(ISL_CUT, True), (GND_DEFAULT, True)],
    ),
    # R13 2026-10-08: an "islands fault ups_tht" case, added in 909025b, was removed. Every F.Cu island on
    # ups_tht touches a GND pad, so deleting its vias cuts none off. The old centre test hid that, and the
    # case passed on an island still tied through U2.2 and C2.1.
    (
        "islands fault gnd name",
        [
            ["KPY", "make_fault.py", "gndname", T1100, "f.kicad_pcb", "GNDX"],
            ["RUN", "islands", "f.kicad_pcb"],
        ],
        [],
        [(r"^" + NO_GND + "gnd=NAME", True), (r"^F\.Cu islands", False)],
    ),
    (
        "islands fault gnd name given",
        [
            ["KPY", "make_fault.py", "gndname", T1100, "f.kicad_pcb", "GNDX"],
            ["RUN", "islands", "f.kicad_pcb", "gnd=GNDX"],
        ],
        [],
        # the clean board's 10 F.Cu islands, none cut off
        [
            (GND_GIVEN, True),
            (r"^F\.Cu islands 10$", True),
            (r"<- no GNDX via or pad", False),
        ],
    ),
    (
        "narrow toc_1100",
        [["RUN", "narrow", T1100, "o.kicad_pcb", "1.5", "NONE"]],
        ["o.kicad_pcb"],
        [],
    ),
    ("offcentre toc_1100", [["RUN", "offcentre", T1100]], [], []),
    ("outlines toc_1100", [["RUN", "outlines", T1100]], [], [(U1_PAST, False)]),
    ("outlines ups_tht", [["RUN", "outlines", UT]], [], []),
    (
        "outlines fault pastedge",
        [
            ["KPY", "make_fault.py", "pastedge", T1100, "f.kicad_pcb", "U1"],
            ["RUN", "outlines", "f.kicad_pcb"],
        ],
        [],
        [(U1_PAST, True)],
    ),
    ("padconn toc_1100", [["RUN", "padconn", T1100]], [], [(GND_DEFAULT, True)]),
    ("padconn ups_tht", [["RUN", "padconn", UT]], [], [(GND_DEFAULT, True)]),
    (
        "padconn fault gnd name",
        [
            ["KPY", "make_fault.py", "gndname", T1100, "f.kicad_pcb", "GNDX"],
            ["RUN", "padconn", "f.kicad_pcb"],
        ],
        [],
        [(r"^" + NO_GND + "gnd=NAME", True), (r"^zone ", False)],
    ),
    (
        "padconn fault gnd name given",
        [
            ["KPY", "make_fault.py", "gndname", T1100, "f.kicad_pcb", "GNDX"],
            ["RUN", "padconn", "f.kicad_pcb", "gnd=GNDX"],
        ],
        [],
        [(GND_GIVEN, True), (r"^U4\.2 pad: inherit fp: inherit$", True)],
    ),
    (
        "variant relief+pad",
        [["RUN", "variant", T1100, "o.kicad_pcb", "relief=TB1.1", "pad=TB1.1:2.6"]],
        ["o.kicad_pcb"],
        [],
    ),
    (
        "variant solid",
        [["RUN", "variant", T1100, "o.kicad_pcb", "solid=TB1.1"]],
        ["o.kicad_pcb"],
        [],
    ),
    (
        "variant width",
        [["RUN", "variant", T1100, "o.kicad_pcb", WIDE]],
        ["o.kicad_pcb"],
        [],
    ),
    ("viafill toc_1100", [["RUN", "viafill", T1100]], [], []),
    (
        "viamove toc_1100",
        [["WRITE", "ops.txt", WIDE + "\n"], ["RUN", "viamove", T1100, "ops.txt"]],
        [],
        [(VM_RULES % (0.200, 0.250, 0.500), True)],
    ),
    (
        "viamove at toc_1100",
        [
            ["WRITE", "ops.txt", WIDE + "\n"],
            ["RUN", "viamove", T1100, "ops.txt", *VM_AT],
        ],
        [],
        [
            (r"-> 14\.35,21\.00: legal$", True),
            (r"-> 14\.50,28\.93: legal$", True),
            (r"trk VIN\+ ", False),
        ],
    ),
    (
        "viamove fault rules",
        [
            ["KPY", "make_fault.py", "rules", T1100, "f.kicad_pcb"],
            ["WRITE", "ops.txt", WIDE + "\n"],
            ["RUN", "viamove", "f.kicad_pcb", "ops.txt"],
            ["RUN", "viamove", "f.kicad_pcb", "ops.txt", *VM_AT],
        ],
        [],
        [
            (VM_RULES % (0.250, 0.300, 0.600), True),
            (r"-> 14\.35,21\.00: edge$", True),
            (r"-> 14\.50,28\.93: hole via@14\.50,29\.50$", True),
            (r"-> 30\.00,57\.98: .*trk VIN\+ 0\.225", True),
        ],
    ),
    (
        "viamove fault netclass",
        [
            ["KPY", "make_fault.py", "netclass", T1100, "f.kicad_pcb", "VIN+"],
            ["WRITE", "ops.txt", WIDE + "\n"],
            ["RUN", "viamove", "f.kicad_pcb", "ops.txt"],
        ],
        [],
        [
            (r"this board has netclass Power clearance 0\.3 mm$", True),
            (r"^# rules", False),
        ],
    ),
    (
        "viamove fault dru",
        [
            ["KPY", "make_fault.py", "rules", T1100, "f.kicad_pcb"],
            ["WRITE", "f.kicad_dru", "(version 1)\n"],
            ["WRITE", "ops.txt", WIDE + "\n"],
            ["RUN", "viamove", "f.kicad_pcb", "ops.txt"],
        ],
        [],
        [(r"this board has custom rules f\.kicad_dru$", True), (r"^# rules", False)],
    ),
    (
        "drcset 1709 vs 1100",
        [
            DRC + ["a.json", T1709],
            DRC + ["b.json", T1100],
            ["RUN", "drcset", "a.json", "b.json"],
        ],
        [],
        [(r"^\s+[+-]\s+warning ", True), (r"set-identical", False)],
    ),
    (
        "drcset same",
        [DRC + ["a.json", T1100], ["RUN", "drcset", "a.json", "a.json"]],
        [],
        [(r"set-identical to baseline", True), (r"^\s+[+-]\s", False)],
    ),
    (
        "dumpdiff 1709 vs 1100",
        [
            ["RUN", "dump", T1709, "a.json"],
            ["RUN", "dump", T1100, "b.json"],
            ["RUN", "dumpdiff", "a.json", "b.json"],
        ],
        [],
        [(r" CHANGED ", True), (r"^  [+-] track", True)],
    ),
    (
        "dumpdiff same",
        [["RUN", "dump", T1100, "a.json"], ["RUN", "dumpdiff", "a.json", "a.json"]],
        [],
        DUMP_SAME,
    ),
    (
        "dumpdiff fault copper 70",
        [
            ["RUN", "dump", T1100, "a.json"],
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "70"],
            ["RUN", "dump", "f.kicad_pcb", "b.json"],
            ["RUN", "dumpdiff", "a.json", "b.json"],
        ],
        [],
        [(r"^copper_um False \{'F\.Cu': 70\.0, 'B\.Cu': 70\.0\}$", True)],
    ),
    (
        "dumpdiff old dump",
        [["WRITE", "a.json", OLD_DUMP], ["RUN", "dumpdiff", "a.json", "a.json"]],
        [],
        [(r"^copper_um True not recorded \(dump\.py before 2026-10-08\)$", True)],
    ),
    (
        "gerbgeom self-test",
        [["RUN", "gerbgeom", "--self-test"]],
        [],
        [(r"^SELF-TEST PASSED$", True), (r"^BAD ", False)],
    ),
    (
        "gerbgeom same",
        [
            GERB + ["a/", T1100],
            GERB + ["b/", T1100],
            ["RUN", "gerbgeom", "a/toc_1100-F_Cu.gbr", "b/toc_1100-F_Cu.gbr"],
        ],
        [],
        GG_SAME,
    ),
    (
        "gerbgeom fault viahop",
        [
            HOP,
            GERB + ["a/", T1100],
            GERB + ["b/", "f.kicad_pcb"],
            ["RUN", "gerbgeom", "a/toc_1100-F_Cu.gbr", "b/f-F_Cu.gbr"],
        ],
        [],
        # the two hop vias, flashed on F.Cu with the 0.6 mm pad make_fault gives them
        [
            (r"^  only B x1: \('flash', 'D', \('C', '', '0\.600000'\)", True),
            (r"^DIFF ", True),
            (r"^SAME", False),
        ],
    ),
    (
        "gerbgeom refuses drill",
        [
            ["CLI", "pcb", "export", "drill", "-o", "d/", T1100],
            ["RUN", "gerbgeom", "d/toc_1100.drl", "d/toc_1100.drl"],
        ],
        [],
        [(r"^refused: .*not RS-274X at 'M48'", True), (r"^(SAME|DIFF)", False)],
    ),
    (
        "tracknet 1709 vs 1100",
        [
            ["RUN", "dump", T1709, "a.json", "profile=" + TOCP],
            ["RUN", "dump", T1100, "b.json"],
            ["RUN", "tracknet", "a.json", "b.json"],
        ],
        [],
        [
            ("^old: " + CU_STACK[1:] % {"t": 35}, True),
            ("^new: " + CU_STACK[1:] % {"t": 35}, True),
            (r"^old: profile toc_1100\.pcb-eval\.json \(recorded in the dump\)$", True),
            (r"^new: profile toc_1100\.pcb-eval\.json \(recorded in the dump\)$", True),
            (r"^charge path \(excl V_Fused\)\s+old 38\.10  new nan ", True),
        ],
    ),
    (
        "tracknet fault copper 70",
        [
            ["RUN", "dump", T1100, "a.json"],
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "70"],
            ["RUN", "dump", "f.kicad_pcb", "b.json", "profile=" + TOCP],
            ["RUN", "tracknet", "a.json", "b.json"],
        ],
        [],
        [("^new: " + CU_STACK[1:] % {"t": 70}, True)],
    ),
    (
        "tracknet fault copper mixed",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "35,70"],
            ["RUN", "dump", "f.kicad_pcb", "a.json", "profile=" + TOCP],
            ["RUN", "tracknet", "a.json", "a.json"],
        ],
        [],
        [(r"^a\.json: " + CU_MIXED + "$", True), (r"^net ", False)],
    ),
    (
        "tracknet fault copper none",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "none"],
            ["RUN", "dump", "f.kicad_pcb", "a.json", "profile=" + TOCP],
            ["RUN", "tracknet", "a.json", "a.json"],
        ],
        [],
        [("^old: " + CU_NONE[1:], True)],
    ),
    (
        "tracknet fault old dump",
        [["WRITE", "a.json", OLD_DUMP], ["RUN", "tracknet", "a.json", "a.json"]],
        [],
        [
            (
                r"^a\.json: no copper_um \(written by dump\.py before 2026-10-08\); re-run dump\.py$",
                True,
            ),
            (r"^net ", False),
        ],
    ),
    (
        "tracknet fault no profile",
        [["RUN", "dump", UT, "a.json"], ["RUN", "tracknet", "a.json", "a.json"]],
        [],
        [(r"^a\.json: no profile \(dump\.py found none", True), (r"^net ", False)],
    ),
    (
        "tracknet fault profile pad",
        [
            ["WRITE", "p.json", PROF_PAD],
            ["RUN", "dump", T1100, "a.json", "profile=p.json"],
            ["RUN", "tracknet", "a.json", "a.json"],
        ],
        [],
        [(r"names pads this board does not have: U9\.7$", True), (r"^net ", False)],
    ),
    (
        "tracknet fault profile nets",
        [
            ["WRITE", "p.json", PROF_NETS],
            ["RUN", "dump", T1100, "a.json"],
            ["RUN", "dump", T1100, "b.json", "profile=p.json"],
            ["RUN", "tracknet", "a.json", "b.json"],
        ],
        [],
        [(r"profiles name different nets or sums", True), (r"^net ", False)],
    ),
    (
        "netdrop toc_1100",
        [["RUN", "netdrop", T1100, "--h", "0.1"]],
        [],
        [
            (CU_STACK % {"t": 35}, True),
            (PROF_BESIDE, True),
            (NO_PROF, False),
            (VIAS_IDEAL, True),
        ],
    ),
    (
        "netdrop toc_1100 t-um 70",
        [["RUN", "netdrop", T1100, "--h", "0.1", "--t-um", "70"]],
        [],
        [(r"^copper 70 um: --t-um$", True)],
    ),
    (
        "netdrop fault copper 70",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "70"],
            ["RUN", "netdrop", "f.kicad_pcb", "--h", "0.1", "--profile", TOCP],
        ],
        [],
        [(CU_STACK % {"t": 70}, True)],
    ),
    (
        "netdrop fault copper mixed",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "35,70"],
            ["RUN", "netdrop", "f.kicad_pcb", "--h", "0.1", "--profile", TOCP],
        ],
        [],
        [(CU_MIXED, True), (r" mohm   h=", False)],
    ),
    (
        "netdrop fault copper none",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "none"],
            ["RUN", "netdrop", "f.kicad_pcb", "--h", "0.1", "--profile", TOCP],
        ],
        [],
        [(CU_NONE, True)],
    ),
    (
        "netdrop fault no profile",
        [["RUN", "netdrop", UT, "--h", "0.1"]],
        [],
        [(NO_PROF, True), (r" mohm   h=", False)],
    ),
    (
        "netdrop fault profile pad",
        [
            ["WRITE", "p.json", PROF_PAD],
            ["RUN", "netdrop", T1100, "--h", "0.1", "--profile", "p.json"],
        ],
        [],
        [
            (r"names pads this board does not have: U9\.7$", True),
            (r" mohm   h=", False),
        ],
    ),
    (
        "netdrop fault profile key",
        [
            ["WRITE", "p.json", PROF_KEY],
            ["RUN", "netdrop", T1100, "--h", "0.1", "--profile", "p.json"],
        ],
        [],
        [(r"profile p\.json: unknown keys \['path'\]", True), (r" mohm   h=", False)],
    ),
    (
        "netdrop self-test",
        [["RUN", "netdrop", "--self-test"]],
        [],
        [(r"SELF-TEST PASSED", True)],
    ),
    (
        "pdn toc_1100 VIN+",
        [["WRITE", "p.json", pdn_prof()], PDN_RUN],
        [],
        [
            (r"^  load U2\.7 +1\.000 A   drop 6\.813 mV ", True),
            (r"^PDN WITHIN BUDGET: VIN\+ WITHIN \(one mesh, h=0\.1: ", True),
            (PDN_BAD, False),
            (VIAS_IDEAL, True),
        ],
    ),
    (
        "pdn toc_1100 VIN+ converge",
        [["WRITE", "p.json", pdn_prof()], PDN_RUN + ["--converge"]],
        [],
        [
            (r"^VIN\+  source U5\.3   budget 10\.000 mV   h=0\.1/0\.07/0\.05 ", True),
            (r"^PDN WITHIN BUDGET: VIN\+ WITHIN$", True),
            (PDN_BAD, False),
        ],
    ),
    (
        "pdn toc_1100 GND two loads",
        [["WRITE", "p.json", json.dumps({"pdn": {"GND": PDN_GND}})], PDN_RUN],
        [],
        [
            (r"^  load TB1 .*\n  load U3\.2 ", True),
            (r"^  interlayer [1-9]\d* of \d+ vias/pads carry current; largest ", True),
            (r"^PDN WITHIN BUDGET: GND WITHIN ", True),
        ],
    ),
    (
        "pdn fault over budget",
        [["WRITE", "p.json", pdn_prof(budget_mv=5)], PDN_RUN],
        [],
        [
            (r"^VIN\+ OVER BUDGET: worst load U2\.7, 6\.813 of 5\.000 mV$", True),
            (r"^PDN OVER BUDGET", True),
        ],
    ),
    (
        "pdn fault undecided",
        [["WRITE", "p.json", pdn_prof(budget_mv=6.78)], PDN_RUN + ["--converge"]],
        [],
        [
            (r"   margin \+0\.018 mV   UNDECIDED$", True),
            (r"^PDN UNDECIDED: VIN\+ UNDECIDED$", True),
        ],
    ),
    (
        "pdn fault load off the net",
        [["WRITE", "p.json", pdn_prof(loads=[[["U4", "11"], 1.0]])], PDN_RUN],
        [],
        [
            (r"^VIN\+ REFUSED: VIN\+: no pad for load U4\.11 on this net$", True),
            (r"^PDN REFUSED", True),
        ],
    ),
    (
        "pdn fault no profile",
        [["RUN", "pdn", UT, "--h", "0.1"]],
        [],
        [(NO_PROF, True), (PDN_NONE, False)],
    ),
    (
        "pdn fault no pdn key",
        [["RUN", "pdn", T1100, "--h", "0.1"]],
        [],
        [(r'has no "pdn", which pdn\.py needs$', True), (PDN_NONE, False)],
    ),
    (
        "pdn fault profile pad",
        [["WRITE", "p.json", pdn_prof(loads=[[["U9", "7"], 1.0]])], PDN_RUN],
        [],
        [(r"names pads this board does not have: U9\.7$", True), (PDN_NONE, False)],
    ),
    (
        "pdn fault profile amps",
        [["WRITE", "p.json", pdn_prof(loads=[[["U2", "7"], 0]])], PDN_RUN],
        [],
        [
            (
                r'loads: \[\["U2", "7"\], 0\] is not \[\["REF", "PAD" or null\], amps > 0\]$',
                True,
            ),
            (PDN_NONE, False),
        ],
    ),
    (
        "pdn self-test",
        [["RUN", "pdn", "--self-test"]],
        [],
        [(r"SELF-TEST PASSED", True)],
    ),
    (
        "gnd_drop toc_1100",
        [["RUN", "gnd_drop", T1100, "--h", "0.1"]],
        [],
        [
            (CU_STACK % {"t": 35}, True),
            (r"  t=35 um  ", True),
            (PROF_BESIDE, True),
            (NO_PROF, False),
            (GND_DEFAULT, True),
            (VIAS_IDEAL, True),
            (WHOLE % r"1\.9645", True),
            # the Kelvin layout has no GND pad U2.2: said, no longer skipped in silence (O16)
            (
                r"^R_shared   not solved: the profile's gnd\.shared U2\.2 matches 0 GND pads \[\], not 1$",
                True,
            ),
        ],
    ),
    (
        "gnd_drop fault copper 70",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "70"],
            ["RUN", "gnd_drop", "f.kicad_pcb", "--h", "0.1", "--profile", TOCP],
        ],
        [],
        [(CU_STACK % {"t": 70}, True), (r"  t=70 um  ", True)],
    ),
    (
        "gnd_drop fault copper mixed",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "35,70"],
            ["RUN", "gnd_drop", "f.kicad_pcb", "--h", "0.1", "--profile", TOCP],
        ],
        [],
        [(CU_MIXED, True), (r"^whole pour ", False)],
    ),
    (
        "gnd_drop fault copper none",
        [
            ["KPY", "make_fault.py", "copper", T1100, "f.kicad_pcb", "none"],
            ["RUN", "gnd_drop", "f.kicad_pcb", "--h", "0.1", "--profile", TOCP],
        ],
        [],
        [(CU_NONE, True), (r"  t=35 um  ", True)],
    ),
    (
        "gnd_drop fault no profile",
        [["RUN", "gnd_drop", UT, "--h", "0.1"]],
        [],
        [(NO_PROF, True), (r"^whole pour ", False)],
    ),
    (
        "gnd_drop fault profile pad",
        [
            ["WRITE", "p.json", PROF_GND],
            ["RUN", "gnd_drop", T1100, "--h", "0.1", "--profile", "p.json"],
        ],
        [],
        [
            (r"names pads this board does not have: TB9$", True),
            (r"^whole pour ", False),
        ],
    ),
    (
        "gnd_drop fault gnd name",
        [
            ["KPY", "make_fault.py", "gndname", T1100, "f.kicad_pcb", "GNDX"],
            ["RUN", "gnd_drop", "f.kicad_pcb", "--h", "0.1", "--profile", TOCP],
        ],
        [],
        [(NO_GND + "--gnd NAME", True), (r"^whole pour ", False)],
    ),
    (
        "gnd_drop fault gnd name given",
        [
            ["KPY", "make_fault.py", "gndname", T1100, "f.kicad_pcb", "GNDX"],
            [
                "RUN",
                "gnd_drop",
                "f.kicad_pcb",
                "--h",
                "0.1",
                "--profile",
                TOCP,
                "--gnd",
                "GNDX",
            ],
        ],
        [],
        # the clean board's figure: the same copper under another name
        [(GND_GIVEN, True), (r"^whole pour .* = 1\.9645 mohm$", True)],
    ),
    (
        "gnd_drop self-test",
        [["RUN", "gnd_drop", "--self-test"]],
        [],
        [(r"SELF-TEST PASSED", True)],
    ),
    # viapath.py (2026-12-01): no via on a power net PASSes, a V_Fused hop through two vias FAILs, a profile
    # naming no power net is refused
    (
        "viapath toc_1100",
        [["RUN", "viapath", T1100]],
        [],
        [
            (r"^GND: 85 vias, not judged \(76 x 0\.6/0\.3, 9 x 0\.7/0\.3\)$", True),
            (r"^VIAPATH PASS: no via on 5 power nets ", True),
        ],
    ),
    (
        "viapath fault via hop",
        [
            HOP,
            ["WRITE", "p.json", FAB_PROF],
            ["RUN", "viapath", "f.kicad_pcb", "--profile", "p.json"],
        ],
        [],
        [
            (r"^V_Fused: 2 vias$", True),
            (
                r"^  via at \(18\.2333, 85\.3833\)  pad 0\.6  drill 0\.3  barrel 1\.062 mohm$",
                True,
            ),
            (r"^VIAPATH FAIL: vias on power nets: V_Fused 2\. ", True),
            (r"PASS", False),
        ],
    ),
    (
        "viapath fault no power net",
        [
            ["WRITE", "p.json", json.dumps({"gnd": TOC_PROF["gnd"]})],
            ["RUN", "viapath", T1100, "--profile", "p.json"],
        ],
        [],
        [
            (r"^VIAPATH REFUSED: profile .* names no power net ", True),
            (r"PASS|FAIL", False),
        ],
    ),
    # barrels (2026-12-01): every amp of the V_Fused hop crosses both vias, so with barrels it reads exactly
    # 2 R_b (2 x 1.0623 mohm: 0.3 mm drill, 1.6 mm board, 25.4 um) above ideal vias, 6.938 vs 4.814 mohm.
    # Ideal vias read the hop BELOW the clean board's 4.956 (netdrop_toc_1100.txt): each ideal via disk
    # shorts 0.6 mm of track, the error the barrels remove.
    (
        "barrel via hop netdrop",
        [HOP, ["WRITE", "p.json", FAB_PROF], HOP_RUN],
        [],
        [(VIAS_GEO, True), (r"^V_Fused +6\.938 mohm ", True)],
    ),
    (
        "barrel via hop netdrop ideal",
        [HOP, ["WRITE", "p.json", FAB_PROF], HOP_RUN + ["--ideal-vias"]],
        [],
        [
            (
                r"^vias: ideal, every via one node over both layers \(--ideal-vias\)$",
                True,
            ),
            (r"^V_Fused +4\.814 mohm ", True),
        ],
    ),
    # gnd_drop: the profile's plating and --barrel-mohm at the same 1.0623 mohm must solve the same pour
    (
        "barrel gnd_drop fab",
        [
            ["WRITE", "p.json", FAB_PROF],
            ["RUN", "gnd_drop", T1100, "--h", "0.1", "--profile", "p.json"],
        ],
        [],
        [
            (VIAS_GEO, True),
            (r"  barrel=1\.06 mohm  ", True),
            (WHOLE % r"2\.0364", True),
        ],
    ),
    (
        "barrel gnd_drop barrel-mohm",
        [
            [
                "RUN",
                "gnd_drop",
                T1100,
                "--h",
                "0.1",
                "--barrel-mohm",
                "1.0623218304901156",
            ]
        ],
        [],
        [
            (r"^vias: every barrel 1\.06232 mohm \(--barrel-mohm\)$", True),
            (WHOLE % r"2\.0364", True),
        ],
    ),
    (
        "barrel fault fab no source",
        [
            ["WRITE", "p.json", json.dumps({**TOC_PROF, "fab": {"plating_um": 25.4}})],
            ["RUN", "netdrop", T1100, "--h", "0.1", "--profile", "p.json"],
        ],
        [],
        [
            (
                r'fab is not \{"plating_um": um > 0 and < 1000, "source": "non-empty text"\}',
                True,
            ),
            (r"mohm   h=", False),
        ],
    ),
    (
        "barrel fault no thickness",
        [
            ["WRITE", "f.kicad_pcb", NO_THICK],
            ["WRITE", "p.json", FAB_PROF],
            ["RUN", "netdrop", "f.kicad_pcb", "--h", "0.1", "--profile", "p.json"],
        ],
        [],
        [
            (
                r"the board file gives no \(general \(thickness\)\), which the via barrels need; "
                r"give --ideal-vias",
                True,
            ),
            (r"mohm   h=", False),
        ],
    ),
    ("run.py unknown tool", [["RUN", "nosuchtool"]], [], []),
]


def norm(data, tmp):
    t = data.decode("utf-8", "replace")
    for p, tag in ((F, "{F}"), (tmp, "{T}")):
        for form in (p, p.replace("\\", "/"), p.replace("/", "\\")):
            t = t.replace(form, tag)
    t = TIMING.sub("solve {t}s", t)
    lines = [
        ln.rstrip() for ln in t.replace("\r\n", "\n").split("\n") if not NOISE.match(ln)
    ]
    return "\n".join(lines).strip("\n")


def command(step):
    kind, rest = step[0], [a.replace("{F}", F) for a in step[1:]]
    if kind == "RUN":
        return [sys.executable, RUNPY, *rest]
    if kind == "KPY":
        return [KPY, os.path.join(HERE, rest[0]), *rest[1:]]
    if kind == "CLI":
        return [CLI, *rest]
    raise ValueError(kind)


def run_case(steps, outs):
    tmp = tempfile.mkdtemp(prefix="pcbeval_")
    try:
        parts, last = [], ""
        for i, step in enumerate(steps, 1):
            if step[0] == "WRITE":
                # utf-8 (2026-12-01): the default is cp1252 here, which wrote a board's "±" as one byte
                # the tools then refused to read; every WRITE before was ascii json, unchanged by this
                with open(
                    os.path.join(tmp, step[1]), "w", encoding="utf-8", newline="\n"
                ) as fh:
                    fh.write(step[2])
                parts.append(f"== step {i}: WRITE {step[1]}")
                continue
            p = subprocess.run(
                command(step), cwd=tmp, capture_output=True, timeout=1800
            )
            out, err = norm(p.stdout, tmp), norm(p.stderr, tmp)
            last = out + "\n" + err  # what the patterns read: a refusal goes to stderr
            label = (
                " ".join(step[:2]) if step[0] != "CLI" else "CLI " + " ".join(step[1:3])
            )
            parts += [
                f"== step {i}: {label} exit {p.returncode}",
                "-- stdout",
                out,
                "-- stderr",
                err,
            ]
        parts.append("== files")
        for o in outs:
            fp = os.path.join(tmp, o)
            if os.path.exists(fp):
                body = norm(open(fp, "rb").read(), tmp)
                parts.append(
                    f"{o} sha256 {hashlib.sha256(body.encode()).hexdigest()} lines {body.count(chr(10)) + 1}"
                )
            else:
                parts.append(f"{o} MISSING")
        return "\n".join(parts) + "\n", last
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv):
    record = "--record" in argv
    only = [a for a in argv if a != "--record"]
    os.makedirs(EXP, exist_ok=True)
    bad = 0
    for name, steps, outs, pats in CASES:
        if only and not any(o in name for o in only):
            continue
        t0 = time.time()
        got, last = run_case(steps, outs)
        missed = [
            f"{'no' if want else 'unwanted'} {rx!r}"
            for rx, want in pats
            if bool(re.search(rx, last, re.M)) != want
        ]
        path = os.path.join(
            EXP, re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") + ".txt"
        )
        old = open(path, encoding="utf-8").read() if os.path.exists(path) else None
        if missed:
            verdict = "FAIL patterns: " + "; ".join(missed)
        elif record:
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(got)
            verdict = "RECORDED" if old != got else "RECORDED (unchanged)"
        elif old is None:
            verdict = "FAIL no expected file (run --record)"
        else:
            verdict = "PASS" if old == got else "FAIL differs from expected"
        bad += verdict.startswith("FAIL")
        print(f"{verdict:28} {name}  ({time.time() - t0:.1f} s)", flush=True)
    print("SUITE PASSED" if not bad else f"SUITE FAILED: {bad} case(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
