"""Photoabsorption spectra and polarizabilities in the XSAMS output.

For each state with spectra (a few of them), a query naming the state with
MoleculeStateID returns all its spectra with the full tensors; the values
are compared with the database: photon energies (eV), cross sections (Mb,
stored in A^2), static and mean polarizabilities and tensors (bohr^3, stored
in A^3; tensors in the principal-axis frame of the geometry of the
calculation, node/principal_frame.py). Run like test_asofdate.py.
"""
import re
import sys

from common import NS, Checks, M, xsams
from node import principal_frame

BOHR = 0.529177210544          # angstrom
check = Checks("spectra")
LIMIT = 4                      # states to check


def rows_of(key):
    """Stored rows of the spectrum with id key (rawNN or joinedNN), sorted by energy."""
    pk = int(re.sub(r"\D", "", key))
    joined = key.startswith("joined")
    q = (M.JoinedCrossSections.objects.filter(joined=pk) if joined
         else M.TabulatedCrossSections.objects.filter(crosssectionanalyses=pk))
    rows = sorted(q.filter(time_exp=None).exclude(energy=None), key=lambda r: r.energy)
    if joined:
        analysis = M.JoinedCrossSectionAnalyses.objects.get(pk=pk)
        tensors = {r.energy: r for r in rows}
    else:
        analysis = M.CrossSectionAnalyses.objects.get(pk=pk)
        tensors = {t.tabulatedcrosssections.energy: t for t in M.TabulatedPolarizabilities.objects.filter(
            time_exp=None, tabulatedcrosssections__crosssectionanalyses=pk).select_related("tabulatedcrosssections")}
    geometry = M.geometry_of(analysis.state.task, M.TimeWindow())
    frame = principal_frame.frame_of_cml(geometry.geometry) if geometry is not None else None
    return rows, tensors, frame


def compare(doc):
    """Largest relative difference between the document and the database."""
    worst = 0.0
    for cs in doc.iterfind(".//x:AbsorptionCrossSection", NS):
        key = cs.get("id").split("-CS")[1]
        rows, tensors, frame = rows_of(key)
        x = [float(v) for v in cs.findtext("x:X/x:DataList", namespaces=NS).split()]
        y = [float(v) for v in cs.findtext("x:Y/x:DataList", namespaces=NS).split()]
        sigma = [r for r in rows if r.avg_abs_coef is not None]
        if not check("%s: %d points" % (key, len(sigma)), len(x) == len(y) == len(sigma), (len(x), len(sigma))):
            continue
        worst = max([worst] + [abs(a - r.energy) for a, r in zip(x, sigma)]
                    + [abs(b / 100 - r.avg_abs_coef) / max(abs(r.avg_abs_coef), 1e-12) for b, r in zip(y, sigma)])
        for p in doc.iterfind(".//x:Parameters", NS):
            if p.get("methodRef") != cs.get("methodRef"):
                continue
            name = p.findtext("x:Name", namespaces=NS)
            value = p.find("x:ValueData/x:Value", NS)
            alpha = [r for r in rows if r.re_alpha is not None]
            if value is not None:          # static: the zero-energy row
                zero = [r for r in alpha if r.energy == 0][0]
                worst = max(worst, abs(float(value.text) * BOHR ** 3 - zero.re_alpha) / abs(zero.re_alpha))
                continue
            matrix = p.find("x:MatrixData", NS)
            a = [float(z) for z in matrix.findtext("x:Matrix", namespaces=NS).split()]
            cols = matrix.findtext("x:ColRefs", namespaces=NS).split()
            nc = len(cols)
            if name.endswith("tensor"):
                pairs = [(r, tensors[r.energy]) for r in rows if r.energy in tensors
                         and None not in [getattr(tensors[r.energy], c) for c in M.TENSOR_COMPONENTS]]
                check("%s: %d tensor rows" % (key, len(pairs)), len(pairs) * nc == len(a), len(a) // max(nc, 1))
                for i, (mean, t) in enumerate(pairs):
                    values = [getattr(t, c) for c in M.TENSOR_COMPONENTS]
                    if frame is not None:
                        values = principal_frame_rotated(values, frame)
                    for j, c in enumerate(cols):
                        z = values[M.TENSOR_COMPONENTS.index(c)]
                        worst = max(worst, abs(a[i * nc + j] * BOHR ** 3 - z) / max(abs(z), 1e-9))
                    trace = sum(a[i * nc + cols.index("re_" + k + k)] for k in "xyz") / 3 * BOHR ** 3
                    worst = max(worst, abs(trace - mean.re_alpha) / max(abs(mean.re_alpha), 1e-9))
            else:
                for i, r in enumerate(alpha):
                    for j, c in enumerate(cols):
                        z = getattr(r, c)
                        worst = max(worst, abs(a[i * nc + j] * BOHR ** 3 - z) / max(abs(z), 1e-9))
    return worst


def principal_frame_rotated(values, frame):
    out = []
    for part in (values[:9], values[9:]):
        t = frame.tensor([part[0:3], part[3:6], part[6:9]])
        out.extend(t[0] + t[1] + t[2])
    return out


def rotated_frame(state_id):
    """Whether the geometry of the state is not already in its principal-axis frame."""
    state = M.ElectronicStates.objects.get(pk=state_id)
    geometry = M.geometry_of(state.task, M.TimeWindow())
    frame = principal_frame.frame_of_cml(geometry.geometry) if geometry is not None else None
    return frame is not None and max(abs(frame.axes[i][j] - (i == j)) for i in range(3) for j in range(3)) > 1e-3


every = sorted(set(M.CrossSectionAnalyses.objects.filter(time_exp=None).values_list("state_id", flat=True)))
# the first ones, and one whose tensors are rotated in the output
states = every[:LIMIT - 1] + [s for s in every[LIMIT - 1:] if rotated_frame(s)][:1]
check("states with spectra found", bool(states), states)
for sid in states:
    status, doc, body = xsams("select * where MoleculeStateID = %d" % sid)
    if not check("state %d: answer" % sid, doc is not None, status):
        continue
    n = len(doc.findall(".//x:AbsorptionCrossSection", NS))
    tensors = sum(p.findtext("x:Name", namespaces=NS).endswith("tensor") for p in doc.iterfind(".//x:Parameters", NS))
    worst = compare(doc)
    check("state %d: %d spectra, %d tensors, values as stored (relative difference %.1e)" % (sid, n, tensors, worst),
          n > 0 and worst < 1e-4)
status, doc, body = xsams("select * where MoleculeStateID = 999999")
check("unknown state: empty answer", status in (200, 204) and (doc is None or not doc.findall(".//x:AbsorptionCrossSection", NS)), status)
status, doc, body = xsams("select * where MoleculeStateID = %d" % states[0], "head")
check("HEAD request answered", status in (200, 204), status)
sys.exit(check.done())
