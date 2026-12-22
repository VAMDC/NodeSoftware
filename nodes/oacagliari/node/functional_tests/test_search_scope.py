"""Functional test: which data the restrictions on states and normal modes match.

By default a restriction on a state energy or on a normal mode matches only
the data that the answer exports (the best repetition of each group of
states, the best harmonic analysis of each state, and those named with
MoleculeStateID or MethodID): a species is never returned for a value that
is not in its answer. With SearchScope = 'all' it matches every active
public row, and the answer then exports all the states and analyses of the
species. SearchScope can only be combined with AND.

Run like test_asofdate.py. The checks add or change rows in a transaction
that is always rolled back.
"""
import datetime
import sys

from common import Checks, M, results, xsams
from django.db import transaction

check = Checks("search scope")

# frequencies and energies far from any real value
FAR_CM = 12345.0                      # cm-1, above every real mode
FAR_MHZ = 12000.0 * 29979.2458        # the restriction is in MHz
FAR_HARTREE = 987654.321              # far above every real total energy (a lower
                                      # one could make the state the chosen repetition)
FAR_ENERGY_CM = 2.0e11                # the restriction is in cm-1


class Rollback(Exception):
    pass


def exported(query):
    """{species id: (state ids, harmonic analysis ids)} of the answer to a query."""
    r = results(query)[0]
    out = {}
    for sp in (r or {}).get("Molecules", []):
        # a state and the optimization merged into it (same geometry)
        states = {s.state_id for s in sp.States}
        states |= {s.merged_optimization.state_id for s in sp.States
                   if getattr(s, "merged_optimization", None) is not None}
        analyses = {a.pk for s in sp.States for a in getattr(s, "harmonic_chosen", [])}
        out[sp.pk] = (states, analyses)
    return out


# --- a second, worse harmonic analysis with a mode far from every real one
va = (M.VibrationalAnalysesHarmonic.objects.filter(time_exp__isnull=True, state__time_exp__isnull=True,
                                                   state__task__time_exp__isnull=True)
      .filter(M.public_filter(M.TimeWindow(), prefix="state__task__"))
      .select_related("state__task__species").order_by("pk").first())
species = va.state.task.species
by_freq = "select species where MoleculeNormalModeHarmonicFrequency > %r" % FAR_MHZ

try:
    with transaction.atomic():
        new = M.VibrationalAnalysesHarmonic.objects.create(
            state=va.state, qual_index=(va.qual_index or 0) - 1, comments="test",
            time_stamp=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=5))
        tab = M.TabulatedVibrations.objects.filter(vibrationalanalysesharmonic=va).first()
        tab.pk = None
        tab.vibrationalanalysesharmonic = new
        tab.frequency = FAR_CM
        tab.save()

        got = exported(by_freq)
        check("default: a mode of a non-exported analysis does not make the species match",
              species.pk not in got, sorted(got))
        got = exported(by_freq + " and SearchScope = 'all'")
        check("SearchScope = 'all': the species matches", species.pk in got, sorted(got))
        check("SearchScope = 'all': the analysis that matched is exported",
              species.pk in got and new.pk in got[species.pk][1])
        got = exported(by_freq + " and MethodID = 'harmonic%d'" % new.pk)
        check("MethodID naming that analysis: the species matches, the analysis is exported",
              species.pk in got and new.pk in got[species.pk][1])
        got = exported(by_freq + " and SearchScope = 'exported'")
        check("SearchScope = 'exported' is the default", species.pk not in got)

        # NOT: the exported analysis has no such mode, so the species matches
        query = ("select species where InchiKey = '%s' and not MoleculeNormalModeHarmonicFrequency > %r"
                 % (species.inchikey, FAR_MHZ))
        got = exported(query)
        check("default with NOT: judged on the exported analysis only", species.pk in got, sorted(got))
        raise Rollback
except Rollback:
    pass

# --- a state that is not exported (a worse repetition), with a far energy
candidates = (M.MolecularSpecies.objects.filter(tasks__time_exp__isnull=True,
                                                tasks__electronicstates__time_exp__isnull=True)
              .filter(M.public_filter(M.TimeWindow(), prefix="tasks__"))
              .distinct().order_by("pk"))
hidden = None
for sp in candidates[:200]:
    got = exported("select * where InchiKey = '%s'" % sp.inchikey).get(sp.pk)
    if not got:
        continue
    alive = set(M.ElectronicStates.objects.filter(task__species=sp, time_exp__isnull=True, task__time_exp__isnull=True)
                .filter(M.public_filter(M.TimeWindow(), prefix="task__")).values_list("pk", flat=True))
    rest = sorted(alive - got[0])
    if rest:
        hidden = M.ElectronicStates.objects.select_related("task__species").get(pk=rest[0])
        break

if check("a species with a state that is not exported", hidden is not None):
    by_energy = "select species where MoleculeStateEnergy > %r" % FAR_ENERGY_CM
    try:
        with transaction.atomic():
            M.ElectronicStates.objects.filter(pk=hidden.pk).update(total_energy=FAR_HARTREE)
            sp = hidden.task.species
            got = exported(by_energy)
            check("default: the energy of a non-exported state does not make the species match",
                  sp.pk not in got, sorted(got))
            got = exported(by_energy + " and SearchScope = 'all'")
            check("SearchScope = 'all': the species matches and that state is exported",
                  sp.pk in got and hidden.pk in got[sp.pk][0], sorted(got))
            got = exported("select species where MoleculeStateID = %d and MoleculeStateEnergy > %r"
                           % (hidden.pk, FAR_ENERGY_CM))
            check("MoleculeStateID naming the state: the species matches",
                  sp.pk in got and hidden.pk in got[sp.pk][0])
            raise Rollback
    except Rollback:
        pass

# --- wrong uses of SearchScope: HTTP 400
for query in ("select species where SearchScope = 'everything'",
              "select species where SearchScope != 'all'",
              "select species where InchiKey = 'X' or SearchScope = 'all'",
              "select species where SearchScope = 'all' and SearchScope = 'exported'"):
    status = xsams(query)[0]
    check("rejected: %s" % query, status == 400, status)

# --- an ordinary query does not change
status, doc, body = xsams("select * where InchiKey = '%s'" % species.inchikey)
check("ordinary query answered", status == 200 and doc is not None, status)

sys.exit(check.done())
