"""One frame and one convention for the geometries and the normal modes.

Whatever the code that computed them (Gaussian, NWChem, Octopus), the node
exports the geometries (MoleculeStructure) in the principal-axis frame of
the molecule and the displacement vectors of the normal modes as Cartesian
displacements normalised to 1, in the same frame (node/principal_frame.py).
A state with more than one harmonic analysis exports the one with the
highest quality index; all of them when the state is named with
MoleculeStateID, the ones named with MethodID = 'harmonic<id>' alone.
Run like test_asofdate.py; the last checks add rows in a transaction that
is always rolled back.
"""
import datetime
import sys

from common import NS, Checks, M, xsams
from django.db import transaction
from node import principal_frame
from node.models import displacement_list

check = Checks("frame")


def local(tag):
    return tag.rsplit("}", 1)[-1]


def structures(doc):
    """{state id: [(element, x, y, z)]} of the MoleculeStructures of a document."""
    out = {}
    for ms in doc.iterfind(".//x:MoleculeStructure", NS):
        atoms = [(a.get("elementType"), float(a.get("x3")), float(a.get("y3")), float(a.get("z3")))
                 for a in ms.iter() if local(a.tag) == "atom"]
        out[ms.get("electronicStateRef").rsplit("-", 1)[1]] = atoms
    return out


def modes(doc):
    """{TabulatedVibrations id: (frequency in cm-1, [3N displacements])} of a document."""
    out = {}
    for nm in doc.iterfind(".//x:NormalMode", NS):
        freq = float(nm.findtext("x:HarmonicFrequency/x:Value", namespaces=NS)) / 29979.2458
        vec = [float(v.get(c)) for v in nm.iterfind("x:DisplacementVectors/x:Vector", NS) for c in ("x3", "y3", "z3")]
        out[int(nm.get("id").rsplit("-", 1)[1])] = (freq, vec)
    return out


# one species with harmonic analyses for each code
species = []
for code in M.ChemistryCodes.objects.values_list("name", flat=True).distinct():
    s = (M.MolecularSpecies.objects.filter(tasks__calc__code__name=code, tasks__time_exp__isnull=True,
                                            tasks__electronicstates__vibrationalanalysesharmonic__isnull=False)
         .order_by("pk").first())
    if s is not None and s not in species:
        species.append(s)
check("species with normal modes found", bool(species), [s.inchikey for s in species])

for s in species:
    status, doc, body = xsams("select * where InchiKey = '%s'" % s.inchikey)
    if not check("%s: answer" % s.inchikey, doc is not None, status):
        continue
    worst_com = worst_product = worst_norm = worst_vector = 0.0
    order_ok = True
    for state_id, atoms in structures(doc).items():
        masses = [principal_frame.MASSES[a[0]] for a in atoms]
        total = sum(masses)
        com = [sum(m * a[k + 1] for m, a in zip(masses, atoms)) / total for k in range(3)]
        worst_com = max([worst_com] + [abs(c) for c in com])
        scale = sum(m * sum(x * x for x in a[1:]) for m, a in zip(masses, atoms)) or 1.0
        for j, k in ((0, 1), (0, 2), (1, 2)):
            worst_product = max(worst_product, abs(sum(m * a[j + 1] * a[k + 1] for m, a in zip(masses, atoms))) / scale)
        moments = [sum(m * (sum(x * x for x in a[1:]) - a[k + 1] ** 2) for m, a in zip(masses, atoms)) for k in range(3)]
        order_ok &= moments[0] <= moments[1] + 1e-4 * scale and moments[1] <= moments[2] + 1e-4 * scale
    exported = modes(doc)
    for pk, (freq, vec) in exported.items():
        if not vec:
            continue
        worst_norm = max(worst_norm, abs(sum(x * x for x in vec) - 1))
        tab = M.TabulatedVibrations.objects.select_related("vibrationalanalysesharmonic__state__task").get(pk=pk)
        geometry = M.geometry_of(tab.vibrationalanalysesharmonic.state.task, M.TimeWindow())
        frame = principal_frame.frame_of_cml(geometry.geometry)
        expected = frame.displacements(principal_frame.unit_vector(displacement_list(tab.eigenvectors)))
        worst_vector = max([worst_vector] + [abs(a - b) for a, b in zip(vec, expected)])
    check("%s: structures with the centre of mass at the origin" % s.inchikey, worst_com < 2e-5, worst_com)
    check("%s: structures on their principal axes" % s.inchikey, worst_product < 1e-5, worst_product)
    check("%s: principal moments in increasing order" % s.inchikey, order_ok)
    check("%s: %d modes, displacements normalised to 1" % (s.inchikey, len(exported)),
          bool(exported) and worst_norm < 1e-3, worst_norm)
    check("%s: displacements = stored ones normalised, in the frame" % s.inchikey, worst_vector < 1e-5, worst_vector)

# a second harmonic analysis of a state (rolled back): the best one is exported
va = (M.VibrationalAnalysesHarmonic.objects.filter(time_exp__isnull=True, state__time_exp__isnull=True,
                                                   state__task__time_exp__isnull=True)
      .select_related("state__task__species").order_by("pk").first())
query = "select * where InchiKey = '%s'" % va.state.task.species.inchikey


class Rollback(Exception):
    pass


def frequencies_of(doc, analysis):
    ids = set(M.TabulatedVibrations.objects.filter(vibrationalanalysesharmonic=analysis).values_list("pk", flat=True))
    return {pk for pk in modes(doc) if pk in ids}


try:
    with transaction.atomic():
        old = va.qual_index or 0
        new = M.VibrationalAnalysesHarmonic.objects.create(
            state=va.state, qual_index=old + 1, comments="test",
            time_stamp=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=5))
        for t in M.TabulatedVibrations.objects.filter(vibrationalanalysesharmonic=va):
            t.pk = None
            t.vibrationalanalysesharmonic = new
            t.frequency += 1.0
            t.save()
        doc = xsams(query)[1]
        check("higher quality index: the new analysis is exported",
              frequencies_of(doc, new) and not frequencies_of(doc, va))
        M.VibrationalAnalysesHarmonic.objects.filter(pk=new.pk).update(qual_index=old - 1)
        doc = xsams(query)[1]
        check("lower quality index: the old analysis is exported",
              frequencies_of(doc, va) and not frequencies_of(doc, new))
        task_method = [m for m in doc.iterfind(".//x:Method", NS) if m.get("methodID").endswith("-%d" % va.state.task_id)]
        check("the Method of the best analysis names the other one",
              bool(task_method) and "harmonic%d" % new.pk in task_method[0].findtext("x:Description", namespaces=NS))
        # all of them with MoleculeStateID
        doc = xsams("select * where MoleculeStateID = %d" % va.state_id)[1]
        check("MoleculeStateID: both analyses exported", frequencies_of(doc, va) and frequencies_of(doc, new))
        refs = {nm.get("methodRef") for nm in doc.iterfind(".//x:NormalMode", NS)
                if int(nm.get("id").rsplit("-", 1)[1]) in frequencies_of(doc, new)}
        methods = {m.get("methodID"): m for m in doc.iterfind(".//x:Method", NS)}
        check("the other analysis has a Method of its own, harmonic<id>",
              len(refs) == 1 and refs.pop().endswith("-harmonic%d" % new.pk)
              and any(k.endswith("-harmonic%d" % new.pk) for k in methods))
        # one of them with MethodID
        doc = xsams(query + " and MethodID = 'harmonic%d'" % new.pk)[1]
        check("MethodID = 'harmonic<id>': only that analysis",
              doc is not None and frequencies_of(doc, new) and not frequencies_of(doc, va))
        doc = xsams("select * where MethodID IN ('harmonic%d', 'harmonic%d')" % (va.pk, new.pk))[1]
        check("MethodID IN (...): both", doc is not None and frequencies_of(doc, va) and frequencies_of(doc, new))
        status, doc, body = xsams("select * where MethodID = 'harmonic%d'" % (new.pk + 10 ** 7))
        check("MethodID of no analysis: nothing", doc is None, status)
        status, doc, body = xsams("select * where MethodID = '%d'" % va.state.task_id)
        check("MethodID not of the form harmonic<id>: nothing", doc is None, status)
        raise Rollback
except Rollback:
    pass
check("rollback: one analysis again", M.VibrationalAnalysesHarmonic.objects.filter(state=va.state).count() >= 1)

sys.exit(check.done())
