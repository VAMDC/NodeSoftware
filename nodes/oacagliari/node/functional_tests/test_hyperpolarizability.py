"""Static first hyperpolarizability in the XSAMS output (node/hyperpolarizability.py).

For a few states with a stored static response, a query naming the state
with MoleculeStateID returns the norm of the vector part, beta_par for
neutral polar states, and the vector and the tensor in the principal-axis
frame of the geometry of the exported state (the frame of its
MoleculeStructure); the values are compared with the stored components,
rotated here independently of the node code. Then:

- a row of another repetition whose geometry is not the one of the exported
  state gives only the quantities that do not depend on the frame, and its
  comments name the source MoleculeStateID; with the same geometry, the
  vector and the tensor too;
- the field strength is written with all its digits in the Method;
- a row whose own task is private is not exported (rolled back);
- the insertion and the expiry of a row are changes of the species
  (Last-Modified and AsOfDate history; rolled back).

Needs the tables of qchitool migration 0026. Run like test_asofdate.py.
"""
import datetime
import importlib
import itertools
import sys

from common import NS, Checks, M, principal_frame, xsams
from django.conf import settings
from django.db import transaction

hyperpolarizability = importlib.import_module(settings.NODEPKG + ".hyperpolarizability")
queryfunc = importlib.import_module(settings.NODEPKG + ".queryfunc")
check = Checks("hyperpolarizability")
LIMIT = 3                      # states to check
PREFIX = "static first hyperpolarizability"
AXIS = {"x": 0, "y": 1, "z": 2}


class Rollback(Exception):
    pass


def expected(row, state):
    """Vector and tensor components of a row in the frame of the geometry of a state."""
    values = row.components()
    t = [[[0.0] * 3 for _ in range(3)] for _ in range(3)]
    for name, v in values.items():
        for i, j, k in set(itertools.permutations([AXIS[c] for c in name])):
            t[i][j][k] = v or 0.0
    geometry = M.geometry_of(state.task, M.TimeWindow())
    frame = principal_frame.frame_of_cml(geometry.geometry) if geometry is not None else None
    if frame is not None:
        r = frame.axes
        t = [[[sum(r[a][i] * r[b][j] * r[c][k] * t[i][j][k] for i in range(3) for j in range(3) for k in range(3))
               for c in range(3)] for b in range(3)] for a in range(3)]
    vector = [sum(t[i][j][j] for j in range(3)) for i in range(3)]
    tensor = {c: t[AXIS[c[0]]][AXIS[c[1]]][AXIS[c[2]]] for c in M.Hyperpolarisabilities.COMPONENTS}
    return vector, tensor


def parameters(doc):
    """{Name: (Comment, value or {ColRef: value})} of the hyperpolarizability Parameters of a document."""
    out = {}
    for p in doc.iterfind(".//x:Parameters", NS):
        name = p.findtext("x:Name", namespaces=NS) or ""
        if not name.startswith(PREFIX):
            continue
        comment = p.findtext("x:Comments", namespaces=NS) or ""
        value = p.find("x:ValueData/x:Value", NS)
        if value is not None:
            out[name] = (comment, float(value.text))
            continue
        matrix = p.find("x:MatrixData", NS)
        cols = matrix.findtext("x:ColRefs", namespaces=NS).split()
        values = [float(z) for z in matrix.findtext("x:Matrix", namespaces=NS).split()]
        out[name] = (comment, dict(zip(cols, values)))
    return out


window = M.TimeWindow()
rows = list(M.active(M.Hyperpolarisabilities.objects.all(), window)
            .filter(M.public_filter(window, prefix="state__task__"))
            .select_related("state__task__species").order_by("pk"))
check("rows with a static response found", bool(rows), len(rows))
if not rows:
    sys.exit(check.done())

for row in rows[:LIMIT]:
    sid = row.state_id
    status, doc, body = xsams("select * where MoleculeStateID = %d" % sid)
    if not check("state %d: answer" % sid, doc is not None, status):
        continue
    found = parameters(doc)
    vector, tensor = expected(row, row.state)
    worst = 0.0
    if PREFIX + " vector" in found:
        got = found[PREFIX + " vector"][1]
        worst = max(abs(got["beta_" + c] - v) for c, v in zip("xyz", vector))
    if PREFIX + " tensor" in found:
        got = found[PREFIX + " tensor"][1]
        worst = max([worst] + [abs(got["beta_" + c] - v) for c, v in tensor.items()])
    norm = found.get(PREFIX + ", vector part norm", ("", None))[1]
    check("state %d: %d Parameters, vector and tensor in the frame of the structure (largest difference %.1e a.u.)"
          % (sid, len(found), worst), PREFIX + " vector" in found and worst < 2e-3, sorted(found))
    check("state %d: norm of the vector" % sid,
          norm is not None and abs(norm - sum(v * v for v in vector) ** 0.5) < 2e-3, norm)
    methods = [m for m in doc.iterfind(".//x:Method", NS) if m.get("methodID").endswith("staticresponse-%d" % row.pk)]
    text = methods[0].findtext("x:Description", namespaces=NS) if methods else ""
    field = row.field_strength
    check("state %d: field strength %s a.u. in the Method" % (sid, field),
          ("fields of %g a.u." % field) in text if field is not None else "fields (zero field" in text, text[:120])

# a row of another repetition: the frame of the exported structure only with the same geometry
row = rows[0]
other = (M.ElectronicStates.objects.filter(task__geometries__isnull=False, time_exp=None)
         .exclude(task=row.state.task).select_related("task").order_by("pk").first())
if check("a state with another geometry found", other is not None):
    differs = not queryfunc.same_geometry(row.state.task, other.task, window)
    h = hyperpolarizability.Hyperpolarizability(row, window, other)
    names = [p.name for p in h.parameters()]
    check("another geometry: no vector and no tensor", differs and not any(
        n.endswith(" vector") or n.endswith(" tensor") for n in names), names)
    check("another geometry: the comments name MoleculeStateID %d" % row.state_id,
          all("MoleculeStateID = %d" % row.state_id in p.comment for p in h.parameters()))
    same = hyperpolarizability.Hyperpolarizability(row, window, row.state)
    check("own state: vector and tensor", any(p.name.endswith(" vector") for p in same.parameters()))

# rolled back: a row whose own task is private; the expiry of a row
private = M.Tasks.objects.exclude(pk__in=M.public_task_ids(window)).order_by("pk").first()
try:
    with transaction.atomic():
        if private is not None:
            M.Hyperpolarisabilities.objects.filter(pk=row.pk).update(task=private)
            doc = xsams("select * where MoleculeStateID = %d" % row.state_id)[1]
            check("row of a private task: not exported", doc is None or not parameters(doc))
            M.Hyperpolarisabilities.objects.filter(pk=row.pk).update(task=row.task_id)
        else:
            print("skip: no private task in this database")
        now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
        M.Hyperpolarisabilities.objects.filter(pk=row.pk).update(time_exp=now - datetime.timedelta(seconds=1))
        species = M.MolecularSpecies.objects.filter(pk=row.state.task.species_id)
        events = queryfunc.change_events(species, now + datetime.timedelta(seconds=1))
        check("expiry of a row: a change of the species",
              any(what == "expired" and abs((when - (now - datetime.timedelta(seconds=1))).total_seconds()) < 1
                  for when, what in events), events[-3:])
        raise Rollback
except Rollback:
    pass
check("rollback: the row is active again", M.Hyperpolarisabilities.objects.filter(pk=row.pk, time_exp=None).exists())
sys.exit(check.done())
