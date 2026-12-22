"""A value of a private task must not make a species match a restriction.

Inside a rolled-back transaction, the publications of one task are closed;
a query on the energy of one of its states must no longer return the
species, which stays public through its other tasks. Run like
test_asofdate.py.
"""
import datetime
import sys

from common import Checks, M, results
from django.db import transaction

check = Checks("private match")


def species_of(query):
    """Ids of the species in the answer to a query."""
    return {m.pk for m in results(query)[0].get("Molecules", [])}


class Rollback(Exception):
    pass

# a state of a species that has other public tasks: the species stays in the results through them,
# only the match on this value must go
from django.db.models import Count
multi = (M.Tasks.objects.filter(time_exp__isnull=True).values("species_id").annotate(n=Count("pk"))
         .filter(n__gte=2).values_list("species_id", flat=True))
es = None
for cand in (M.ElectronicStates.objects.filter(task__time_exp__isnull=True, time_exp__isnull=True,
                                               total_energy__isnull=False, task__species_id__in=list(multi))
             .select_related("task__species").order_by("pk")):
    # its energy must be its own (a repetition has the same energy)
    if M.ElectronicStates.objects.filter(task__species_id=cand.task.species_id,
                                         total_energy__gt=cand.total_energy - 3e-6,
                                         total_energy__lt=cand.total_energy + 3e-6).exclude(pk=cand.pk).exists():
        continue
    # and exported: by default a restriction matches only the exported states
    # (test_search_scope.py)
    answer = results("select * where InchiKey = '%s'" % cand.task.species.inchikey)[0]
    if any(getattr(s, "state_id", None) == cand.pk for m in answer.get("Molecules", []) for s in m.States):
        es = cand
        break
sid = es.task.species_id
# the energy restriction is in cm-1 (converted to hartree by the node)
e_cm = es.total_energy * 219474.6313632
q = "select species where MoleculeStateEnergy > %.6f and MoleculeStateEnergy < %.6f" % (e_cm - 0.5, e_cm + 0.5)
check("public: the species of state %d matches" % es.pk, sid in species_of(q))
try:
    with transaction.atomic():
        now = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=1)
        M.TaskPublications.objects.filter(task_id=es.task_id, public_to__isnull=True).update(public_to=now)
        other = "select species where InchiKey = '%s'" % M.MolecularSpecies.objects.get(pk=sid).inchikey
        check("the species is still public through its other tasks", sid in species_of(other))
        check("the private value no longer makes it match", sid not in species_of(q))
        raise Rollback
except Rollback:
    pass
check("public again after the rollback", sid in species_of(q))
sys.exit(check.done())
