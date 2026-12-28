"""AsOfDate, expiry of data and Last-Modified.

Run from the NodeSoftware tree, with a populated copy of the database:
``python nodes/oacagliari/node/functional_tests/test_asofdate.py``.
The expiry checks change rows in a transaction that is always rolled back.
The dates refer to the data of the OA Cagliari database (insertions of June
2025); with other data, change BASE and the dates.
"""
import datetime
import sys

from common import Checks, M, results
from django.db import transaction

# the write lock of qchitool (tools/db_lock.py), when qchitool is importable:
# web imports and this test never write at the same time
try:
    from qchitool.tools.db_lock import write_lock as _write_lock
except ImportError:
    from contextlib import nullcontext as _write_lock

UTC = datetime.timezone.utc
check = Checks("AsOfDate")


def exported(r):
    """ids of the (non auxiliary) states in the result."""
    return {s.state_id for m in r.get("Molecules", []) for s in getattr(m, "States", [])
            if not getattr(s, "stateauxillary", 0)}


def summary(r):
    if "HeaderInfo" not in r:      # nothing matches: setupResults returns {}
        return 0, 0, None
    h = r["HeaderInfo"]
    return h["COUNT-MOLECULES"], h["COUNT-STATES"], h.get("LAST-MODIFIED")


def expect_error(label, query):
    try:
        results(query)
        check(label + " -> rejected", False, "no error raised")
    except ValueError as e:
        check(label + " -> rejected", True, e)


BASE = "select * where ((IonCharge = 2))"

# 1. no AsOfDate vs AsOfDate today (the end of today is cut to now): same
# answer; a date or a period that begins in the future is refused, so that
# scheduled publications are not exported before their date
now = summary(results(BASE)[0])
today = datetime.datetime.now(UTC).strftime("%Y-%m-%d")
tod = summary(results(BASE + " and AsOfDate = '%s'" % today)[0])
check("no AsOfDate == AsOfDate today", now[:2] == tod[:2], (now, tod))
tod = summary(results(BASE + " and AsOfDate >= '2025-01-01' and AsOfDate <= '2100-01-01'")[0])
check("no AsOfDate == period from the past to the future", now[:2] == tod[:2], (now, tod))
expect_error("AsOfDate in the future", BASE + " and AsOfDate = '2100-01-01'")
expect_error("period beginning in the future",
             BASE + " and AsOfDate >= '2100-01-01' and AsOfDate <= '2100-02-01'")

# 2. before the first insertion: nothing
first = M.MolecularSpecies.objects.order_by("time_stamp").first().time_stamp
# (not a fixed date: the NWChem calculations keep their dates of 2012)
r, _ = results(BASE + " and AsOfDate = '%s'" % (first - datetime.timedelta(days=1)).strftime("%Y-%m-%d"))
check("AsOfDate before any data -> no molecule", summary(r)[0] == 0, summary(r))

# 3. intermediate date: only data inserted by then (end of that day, UTC)
day = datetime.date(2025, 6, 25)
end = datetime.datetime.combine(day, datetime.time.max, tzinfo=UTC)
expected = M.MolecularSpecies.objects.filter(charge=2, time_stamp__lte=end,
    tasks__electronicstates__time_stamp__lte=end).distinct().count()
r, comment = results(BASE + " and AsOfDate = '2025-06-25'")
# an intermediate date: some dications by then, not all of the ones ever
# inserted (not "fewer than now": states expired since then can make the
# number of today smaller than the one of that day)
ever = M.MolecularSpecies.objects.filter(charge=2).count()
check("AsOfDate = 2025-06-25 -> molecules inserted by then",
      summary(r)[0] == expected and 0 < expected < ever, (summary(r), "expected", expected, "ever", ever))
check("snapshot comment", "Data as of 2025-06-25 23:59:59 UTC" in comment, comment.splitlines()[0])
check("Last-Modified <= end of the day", summary(r)[2] <= end, summary(r)[2])

# 4. period: data active at some instant in it; changes listed
r, comment = results(BASE + " and AsOfDate >= '2025-06-20' and AsOfDate <= '2025-06-25'")
check("period 06-20..06-25 -> same molecules as snapshot at its end (no expiry yet)",
      summary(r)[0] == expected, summary(r))
check("period comment lists changes", "changed in that period at:" in comment and "added" in comment,
      comment.splitlines()[0])
r2, c2 = results(BASE + " and AsOfDate > '2025-06-20' and AsOfDate < '2025-06-25'")
check("> and < behave like >= and <=", summary(r2) == summary(r) and c2 == comment)

# 5. unsupported uses are rejected
expect_error("OR", BASE + " or AsOfDate = '2025-06-25'")
expect_error("single bound", BASE + " and AsOfDate >= '2025-06-20'")
expect_error("invalid date", BASE + " and AsOfDate = '25/06/2025'")
expect_error("operator !=", BASE + " and AsOfDate != '2025-06-25'")
expect_error("period reversed", BASE + " and AsOfDate >= '2025-06-25' and AsOfDate <= '2025-06-20'")

# 6. simulated expiry (rolled back)
# an optimization + frequency pair exported as ONE state, the frequency one
# (since 2026-11-17): the first such pair whose species has no repetition
# of that state chosen instead of it
def exported_pair():
    for state in (M.ElectronicStates.objects.filter(task__tasksclass__name="FREQUENCIES", time_exp__isnull=True,
                                                    task__time_exp__isnull=True)
                  .select_related("task__species").order_by("pk")):
        opt = M.ElectronicStates.objects.filter(task__calc=state.task.calc, task__number=state.task.number - 1,
                                                time_exp__isnull=True).first()
        if opt is None:
            continue
        ids = exported(results("select * where ((InchiKey = '%s'))" % state.task.species.inchikey)[0])
        if state.pk in ids and opt.pk not in ids:
            return state, opt
    return None, None


state, opt = exported_pair()
check("an optimization + frequency pair exported as one state", state is not None)
mol = state.task.species
QM = "select * where ((InchiKey = '%s'))" % mol.inchikey
before = summary(results(QM)[0])
expiry = datetime.datetime(2025, 7, 15, 12, 0, tzinfo=UTC)
with _write_lock(), transaction.atomic():
    # expire the frequency state: the optimization (no longer paired) must
    # take its place; before the expiry the pair is back
    before_ids = exported(results(QM)[0])
    # what the snapshot of the day before the simulated expiry returns now
    # (data inserted later, e.g. the legacy import of Dec 2026, is not in it)
    old_ids = exported(results(QM + " and AsOfDate = '2025-07-14'")[0])
    check("pair exported as one state (the frequency one)",
          state.pk in before_ids and opt.pk not in before_ids, sorted(before_ids))
    M.ElectronicStates.objects.filter(pk=state.pk).update(time_exp=expiry)
    r_after = results(QM)[0]
    after, after_ids = summary(r_after), exported(r_after)
    check("expired state no longer returned, its optimization takes its place",
          state.pk not in after_ids and opt.pk in after_ids and after[1] == before[1], (sorted(after_ids), before, after))
    # Last-Modified is the latest change: the expiry, unless the molecule
    # has data inserted after it (real dates are later than this simulated one)
    check("Last-Modified = the expiry or a later change", after[2] == max(before[2], expiry),
          (after[2], before[2]))
    r_old = results(QM + " and AsOfDate = '2025-07-14'")[0]
    check("AsOfDate before the expiry -> the pair as before",
          exported(r_old) == old_ids and state.pk in old_ids, sorted(exported(r_old)))
    r, comment = results(QM + " and AsOfDate >= '2025-07-14' and AsOfDate <= '2025-07-16'")
    check("period around the expiry -> state returned, expiry listed",
          state.pk in exported(r) and "2025-07-15 12:00:00 UTC expired" in comment, comment)
    # expire all the states of the molecule: the molecule disappears
    M.ElectronicStates.objects.filter(task__species=mol).update(time_exp=expiry)
    gone = summary(results(QM)[0])
    check("molecule with no active data not returned", gone[0] == 0, gone)
    transaction.set_rollback(True)
check("rollback: database unchanged", summary(results(QM)[0]) == before)

sys.exit(check.done())
