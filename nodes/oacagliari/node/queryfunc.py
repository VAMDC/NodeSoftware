# -*- coding: utf-8 -*-
"""Answer a VAMDC query: from the VSS2 restrictions to the objects of the XSAMS document.

NodeSoftware (``vamdctap.views.sync``) parses the TAP request and calls
:func:`setupResults` with it. This module turns the restrictions (see
``dictionaries.RESTRICTABLES``) into a Django query on
:class:`~.node.models.MolecularSpecies`, keeps only the data that are public
and active in the requested time window (AsOfDate), chooses what to export
(one state for each optimization + frequency pair, the best of each group of
repetitions, the recommended spectrum), builds the in-memory objects that
``dictionaries.RETURNABLES`` refers to, and computes the VAMDC headers
(counts, estimated size, truncation, Last-Modified).

Units: the database stores state energies in hartree and harmonic
frequencies in cm-1; the XSAMS output and the ``MoleculeStateEnergy``
restrictable use 1/cm, the ``MoleculeNormalModeHarmonicFrequency``
restrictable and output use MHz (as the VAMDC dictionary requires).

The module name is fixed by NodeSoftware, which imports
``<node>.node.queryfunc`` and calls its ``setupResults``.
"""

# library imports

import re
import sys
import datetime
from itertools import chain
from django.conf import settings
from django.utils import timezone
from vamdctap.sqlparse import splitWhere, restriction2Q


from . import dictionaries

from . import models # this imports models.py from the same directory as this file
from . import repetitions  # same file as qchitool/tools/repetitions.py
from . import spectra
from . import hyperpolarizability  # static first hyperpolarizability (qchitool/tools/static_response.py)
from . import principal_frame  # frame of the output, as qchitool/tools/eckart.py
from . import radtrans
#from SOAPpy.wstools.WSDLTools import Element
from django.db.models import F, Q, Exists, OuterRef, Prefetch


def LOG(s):
    """Print ``s`` to stderr when settings.DEBUG is on."""
    if settings.DEBUG: print(s, file=sys.stderr)

#------------------------------------------------------------
# Helper functions (called from setupResults)
#------------------------------------------------------------
def MoleculeNormalModeHarmonicFrequency_MHz2cm(op, foo):
    """Convert a MoleculeNormalModeHarmonicFrequency restriction from MHz to cm-1.

    The VAMDC dictionary gives harmonic frequencies in MHz; the database
    stores them in cm-1 (1 cm-1 = 29979.2458 MHz).

    Args:
        op: the comparison operator of the restriction (e.g. ``'>'``).
        foo: the list of values of the restriction, as parsed by
            ``vamdctap.sqlparse.splitWhere`` (quoted strings allowed); only
            the first one is used.

    Returns:
        The restriction ``['MoleculeNormalModeHarmonicFrequency', op, value]``
        with the value in cm-1, as a string, or None if the value is missing
        or not a number (a message is printed to stdout, and
        :func:`setupResults` then fails on the None: HTTP 400).
    """

    opp = op

    try:
        foop = float(foo[0].replace("'", "").replace('"', ''))
    except (ValueError, TypeError):
        print('failed to convert %s to float' % foo)
        return None
    except (IndexError):
        print('no argument to MoleculeNormalModeHarmonicFrequency restrictable')
        return None
    if foop != 0.:
        # MHz -> cm-1
        foop =  foop / 29979.2458
    q = ['MoleculeNormalModeHarmonicFrequency', opp, str(foop)]
    return q

# CODATA 2018: 1 hartree = 219474.6313632 cm-1. The database stores the
# state energies in hartree; the VAMDC dictionary wants 1/cm, for the output
# and for the MoleculeStateEnergy restrictable.
HARTREE_TO_CM = 219474.6313632


def MoleculeStateEnergy_cm2hartree(op, foo):
    """Convert the value of a MoleculeStateEnergy restriction from 1/cm to
    hartree (the database unit)."""
    try:
        value = float(foo[0].replace("'", "").replace('"', ''))
    except (ValueError, TypeError, IndexError):
        raise ValueError("MoleculeStateEnergy needs a number (1/cm)")
    return ['MoleculeStateEnergy', op, repr(value / HARTREE_TO_CM)]


def Inchi_without_prefix(op, foo):
    """Strip the ``InChI=`` prefix from the values of an Inchi restriction.

    The database stores the InChI without its "InChI=" prefix: accept it
    with or without.

    Args:
        op: the comparison operator.
        foo: the quoted values of the restriction.

    Returns:
        The restriction ``['Inchi', op, value, ...]`` without the prefixes.
    """
    values = [v.replace('"InChI=', '"').replace("'InChI=", "'") for v in foo]
    return ['Inchi', op] + values


def energy_in_cm(total_energy):
    """State energy for the XSAMS output, in 1/cm.

    Args:
        total_energy: energy in hartree, as stored in the database.

    Returns:
        str: the energy in 1/cm with 13 significant digits (the hartree
        values have at most 13).
    """
    return '%.13g' % (float(total_energy) * HARTREE_TO_CM)

#------------------------------------------------------------
# AsOfDate: which data a query returns, in time
#
# The VAMDC dictionary defines AsOfDate (YYYY-MM-DD) as "return data
# excluding any additions or improvements that were made after the given
# date", to reproduce an earlier query. This node accepts:
#   AsOfDate = D                          the data active at D
#   AsOfDate >= D1 AND AsOfDate <= D2     the data active at some instant
#                                         between D1 and D2 (> and < are
#                                         treated as >= and <=)
# A date without time means the end of that day (for = and for the upper
# bound) or its beginning (lower bound); a time can be given as well
# (YYYY-MM-DD HH:MM:SS). Times are UTC unless an offset is given (ISO 8601).
# Any other use (OR, NOT, a single bound, other operators) is rejected, as
# VSS2 requires for restrictions a node does not support.
# See models.TimeWindow for the definition of "active".
#------------------------------------------------------------

ASOFDATE = 'AsOfDate'


def parse_asofdate(value, end_of_day):
    """Convert an AsOfDate value into an aware datetime (UTC by default).

    Args:
        value: the value of the restriction, quoted or not:
            ``YYYY-MM-DD``, or an ISO 8601 date and time, optionally with
            a UTC offset.
        end_of_day: for a date without time, True gives the last instant of
            that day, False the first one.

    Returns:
        datetime.datetime: a timezone-aware datetime; a value without offset
        is taken as UTC.

    Raises:
        ValueError: if the value is not a valid date.
    """
    s = value.strip().strip('\'"').strip()
    try:
        if len(s) == 10:  # a date only: YYYY-MM-DD
            day = datetime.date.fromisoformat(s)
            moment = datetime.datetime.combine(
                day, datetime.time.max if end_of_day else datetime.time.min)
        else:
            moment = datetime.datetime.fromisoformat(s)
    except ValueError:
        raise ValueError("AsOfDate: invalid date '%s' (expected YYYY-MM-DD "
                         "or YYYY-MM-DD HH:MM:SS)" % s)
    if timezone.is_naive(moment):
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment


def canonical_restrictables(rs):
    """Write the name of each restriction as it is in ``RESTRICTABLES``.

    VSS2 names are case-insensitive, and ``vamdctap.sqlparse`` looks them up
    so; this node compares them with the exact names (access scope of the
    data of the tasks, unit conversions, AsOfDate, SearchScope): written in
    another case, a restriction on the states would escape the filters of
    public and active data. Unknown names are refused.

    Args:
        rs: dict of the parsed restrictions, ``{key: [name, op, value...]}``,
            changed in place.

    Raises:
        ValueError: a name that is not a restrictable of this node.
    """
    names = {name.lower(): name for name in dictionaries.RESTRICTABLES}
    for k, r in list(rs.items()):
        if not r:
            continue
        name = names.get(str(r[0]).lower())
        if name is None:
            raise ValueError("unknown restrictable: %s" % str(r[0])[:80])
        rs[k] = [name] + list(r[1:])


def extract_time_window(logic, rs):
    """Find the AsOfDate restrictions among the parsed restrictions.

    Args:
        logic: the list of logical tokens of the WHERE clause, from
            ``splitWhere`` (keys of ``rs``, ``and``, ``or``, ``not``,
            parentheses).
        rs: dict of the parsed restrictions, ``{key: [name, op, value...]}``.

    Returns:
        tuple: ``(window, keys)``: the requested
        :class:`~.node.models.TimeWindow`, or None if the query has no
        AsOfDate, and the keys of ``rs`` that hold AsOfDate (they must not be
        turned into filters on the molecules).

    Raises:
        ValueError: for the uses of AsOfDate that this node does not support
            (OR or NOT in the query, a period with one end only, ``=``
            combined with another AsOfDate, an unknown operator, a period
            that ends before it starts, an invalid date, a date or period
            that begins in the future). A date or period that has begun but
            ends in the future (``AsOfDate = '<today>'``, a period up to a
            future date) ends now instead.
    """
    keys = [k for k, r in rs.items() if r and r[0] == ASOFDATE]
    if not keys:
        return None, []
    if any(str(token).lower() in ('or', 'not') for token in logic):
        raise ValueError("AsOfDate can only be combined with the other "
                         "restrictions using AND")
    start = end = None
    snapshot = False
    begins = None  # first instant the request refers to
    for k in keys:
        op, values = rs[k][1], rs[k][2:]
        if len(values) != 1:
            raise ValueError("AsOfDate needs exactly one date")
        if op == '=':
            snapshot = True
            start = end = parse_asofdate(values[0], end_of_day=True)
            begins = parse_asofdate(values[0], end_of_day=False)
        elif op in ('>', '>='):
            start = parse_asofdate(values[0], end_of_day=False)
        elif op in ('<', '<='):
            end = parse_asofdate(values[0], end_of_day=True)
        else:
            raise ValueError("AsOfDate: operator '%s' not supported" % op)
    if snapshot and len(keys) > 1:
        raise ValueError("AsOfDate = cannot be combined with another AsOfDate")
    if start is None or end is None:
        raise ValueError("an AsOfDate period needs both ends: "
                         "AsOfDate >= 'D1' AND AsOfDate <= 'D2'")
    if start > end:
        raise ValueError("AsOfDate: the period starts after its end")
    # never later than now: a publication scheduled for a future date
    # (TaskPublications.public_from) must not be exported before that date,
    # and its date must not be revealed. A date without time means the end
    # of that day, so for = the test is on the beginning of the day: today
    # is accepted, and cut to now.
    now = timezone.now()
    if (begins if snapshot else start) > now:
        raise ValueError("AsOfDate: the date is in the future")
    return models.TimeWindow(min(start, now), min(end, now)), keys


# Data of a molecule whose insertion/expiry times are reported as changes.
# Each entry: (model, lookup from that model to MolecularSpecies).
# Third item: lookup to the task, whose publication decides whether
# the row may be reported at all (private data never show, not even as dates).
CHANGE_TRACKED = (
    ('MolecularSpecies', 'pk__in', None),
    ('Tasks', 'species__in', 'pk__in'),
    ('Calculations', 'tasks__species__in', 'tasks__task_id__in'),
    ('TheoryLevelsTasks', 'task__species__in', 'task_id__in'),
    ('ElectronicStates', 'task__species__in', 'task_id__in'),
    ('Geometries', 'task__species__in', 'task_id__in'),
    ('VibrationalAnalysesHarmonic', 'state__task__species__in', 'state__task_id__in'),
    ('TabulatedVibrations', 'vibrationalanalysesharmonic__state__task__species__in',
     'vibrationalanalysesharmonic__state__task_id__in'),
    ('ElectronicStatesBibliographies', 'electronicstates__task__species__in',
     'electronicstates__task_id__in'),
    ('VibrationalanalysesharmonicBibliographies',
     'vibrationalanalysesarmonic__state__task__species__in',
     'vibrationalanalysesarmonic__state__task_id__in'),
    ('CrossSectionAnalyses', 'state__task__species__in', 'state__task_id__in'),
    ('TabulatedCrossSections', 'crosssectionanalyses__state__task__species__in',
     'crosssectionanalyses__state__task_id__in'),
    ('JoinedCrossSectionAnalyses', 'state__task__species__in', 'state__task_id__in'),
    ('Hyperpolarisabilities', 'state__task__species__in', 'state__task_id__in'),
    ('HyperpolarisabilitiesBibliographies', 'hyperpolarisabilities__state__task__species__in',
     'hyperpolarisabilities__state__task_id__in'),
)


def change_events(molecules, until):
    """List the changes in time of the data of some molecules.

    Every insertion (``time_stamp``) or expiry (``time_exp``) of a row of
    the tables in :data:`CHANGE_TRACKED`, and every start or end of a
    publication period of their tasks, counts as a change. Rows of tasks
    never public up to ``until`` are ignored, so that private data do not
    show even as dates.

    Args:
        molecules: queryset of :class:`~.node.models.MolecularSpecies`.
        until: aware datetime; later changes are ignored.

    Returns:
        list: sorted ``(instant, what)`` tuples, ``what`` being ``'added'``,
        ``'expired'`` or ``'withdrawn'``. The last instant gives the
        Last-Modified header.
    """
    ids = molecules.values('pk')
    # tasks public at some time up to `until`
    public = models.public_task_ids(models.TimeWindow(datetime.datetime(1900, 1, 1, tzinfo=datetime.timezone.utc), until))
    events = set()
    for name, lookup, calc_lookup in CHANGE_TRACKED:
        model = getattr(models, name)
        fields = {f.name for f in model._meta.concrete_fields}
        rows = model.objects.filter(**{lookup: ids})
        if calc_lookup:
            rows = rows.filter(**{calc_lookup: public})
        if name == 'JoinedCrossSectionAnalyses':
            # public only if both calculations are (spectra.py)
            rows = rows.filter(source__state__task_id__in=public).filter(
                Q(source_cap__isnull=True) | Q(source_cap__state__task_id__in=public))
        for field, what in (('time_stamp', 'added'), ('time_exp', 'expired')):
            if field in fields:
                instants = rows.filter(**{field + '__lte': until}) \
                    .values_list(field, flat=True).distinct()
                events.update((t, what) for t in instants)
    # publication periods (access model): a task published or withdrawn changes the public data
    pubs = models.TaskPublications.objects.filter(task__species__in=ids)
    for field, what in (('public_from', 'added'), ('public_to', 'withdrawn')):
        events.update((t, what) for t in pubs.filter(**{field + '__lte': until})
                      .values_list(field, flat=True).distinct())
    return sorted(events)


def describe_changes(window, events, maxlist=200):
    """Text for the self-reference Source of the XSAMS output, with AsOfDate.

    Args:
        window: the :class:`~.node.models.TimeWindow` of the query.
        events: the output of :func:`change_events`.
        maxlist: maximum number of changes listed for a period.

    Returns:
        str: for a snapshot, the date and the last change up to it; for a
        period, the list of the changes inside it.
    """
    fmt = lambda t: t.astimezone(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    if window.is_snapshot():
        lines = ["Data as of %s (AsOfDate)." % fmt(window.end)]
        if events:
            lines.append("Last change of these data up to then: %s." % fmt(events[-1][0]))
        return "\n    ".join(lines)
    inside = [e for e in events if window.start <= e[0] <= window.end]
    lines = ["Data active at some instant between %s and %s (AsOfDate)."
             % (fmt(window.start), fmt(window.end))]
    if not inside:
        lines.append("No data matching this query changed in that period.")
    else:
        lines.append("Data matching this query changed in that period at:")
        lines += ["  %s %s" % (fmt(t), what) for t, what in inside[:maxlist]]
        if len(inside) > maxlist:
            lines.append("  ... and %d more" % (len(inside) - maxlist))
    return "\n    ".join(lines)

#------------------------------------------------------------
# Main function 
#------------------------------------------------------------


        
#------------------------------------------------------------
# One state for an optimization followed by its frequency analysis
#
# Every code (Gaussian "opt freq" too) runs the geometry optimization and the
# frequency analysis as two tasks, so the database has two electronic states
# for what is physically one state: same geometry and energy. The XSAMS output
# has a single MolecularState for such a pair (decided 2026-11-17): the state
# of the frequency task (its normal modes refer to it), with the energy of the
# optimization (the equilibrium energy: for anharmonic frequency jobs the
# energy stored for the frequency task can come from a displaced geometry),
# one MoleculeStructure, and a Method describing both steps.
#------------------------------------------------------------

COORD_TOLERANCE = 1e-6   # Angstrom


def cml_coordinates(geometry):
    """List the atoms of a stored geometry.

    Args:
        geometry: the CML text of a :class:`~.node.models.Geometries` row.

    Returns:
        list: ``(element, x, y, z)`` tuples, coordinates in angstrom.
    """
    import xml.etree.ElementTree as ET
    atoms = []
    for a in ET.fromstring(geometry.strip().encode('utf-8')).iter():
        if a.tag.rsplit('}', 1)[-1] == 'atom':
            atoms.append((a.get('elementType'), float(a.get('x3')), float(a.get('y3')), float(a.get('z3'))))
    return atoms


def same_geometry(task1, task2, window):
    """Whether two tasks have the same geometry, atom by atom.

    Same elements in the same order and every coordinate within
    :data:`COORD_TOLERANCE` (angstrom). A task without an active geometry
    never matches.
    """
    g1, g2 = models.geometry_of(task1, window), models.geometry_of(task2, window)
    if g1 is None or g2 is None or not g1.geometry or not g2.geometry:
        return False
    c1, c2 = cml_coordinates(g1.geometry), cml_coordinates(g2.geometry)
    return len(c1) == len(c2) and all(
        a[0] == b[0] and all(abs(x - y) <= COORD_TOLERANCE for x, y in zip(a[1:], b[1:]))
        for a, b in zip(c1, c2))


ENERGY_TOLERANCE = 1e-6   # hartree, for pairs in different calculations


def basis_of_tasks():
    """Prefetch the basis set of every atom of the tasks of the states.

    For ``prefetch_related()`` on a queryset of
    :class:`~.node.models.ElectronicStates`, in one query. Read when needed,
    it took three queries per atom of each state, most of the time of an
    answer.

    Returns:
        django.db.models.Prefetch: on ``task__elementspeciesbasisset_set``.
    """
    return Prefetch('task__elementspeciesbasisset_set', models.ElementSpeciesBasisSet.objects
                    .select_related('basisset', 'elementspecies__element').order_by('pk'))


def level_of_theory(task):
    """What must coincide for two tasks to describe the same state.

    Returns:
        tuple: theory level id, exchange-correlation class id and the sorted
        names of the basis sets used.
    """
    tlt = task.theorylevelstasks
    return (tlt.thlevel_id, tlt.xcclass_id, tuple(sorted(b.name for b in task.usedbasissets())))


def merge_optimization_into_frequencies(states, window):
    """Merge each optimization state into the frequency analysis of the same state.

    Codes run a geometry optimization and its frequency analysis as two
    tasks, so the database has two states for one physical state. The
    partner of an optimization is, first, the FREQUENCIES task that follows
    it in the same calculation, with the same geometry; otherwise
    (2026-11-17) an unpaired FREQUENCIES task of another calculation with
    the same level of theory, multiplicity, geometry and energy (within
    :data:`ENERGY_TOLERANCE`), when exactly one optimization matches.

    Args:
        states: list of :class:`~.node.models.ElectronicStates` of one species.
        window: the :class:`~.node.models.TimeWindow` of the query.

    Returns:
        list: ``states`` without the merged optimization states. Each
        frequency state that got a partner has two new attributes:
        ``merged_optimization`` (the optimization state) and
        ``export_energy`` (its energy, in hartree, the equilibrium energy
        exported for the pair).
    """
    by_task = {(s.task.calc_id, s.task.number): s for s in states}
    kind = lambda s: s.task.tasksclass.name
    merged = []

    def pair(opt, freq):
        freq.merged_optimization = opt
        freq.export_energy = opt.total_energy
        merged.append(opt)

    # 1. same calculation: optimization (task n) -> frequencies (task n+1)
    for s in states:
        if kind(s) != 'OPTIMIZE':
            continue
        f = by_task.get((s.task.calc_id, s.task.number + 1))
        if (f is not None and kind(f) == 'FREQUENCIES' and not hasattr(f, 'merged_optimization')
                and same_geometry(s.task, f.task, window)):
            pair(s, f)

    # 2. different calculations (e.g. an anharmonic job restarted from the
    #    checkpoint of a separate optimization)
    opts = [s for s in states if kind(s) == 'OPTIMIZE' and s not in merged]
    for f in states:
        if kind(f) != 'FREQUENCIES' or hasattr(f, 'merged_optimization'):
            continue
        candidates = [o for o in opts
                      if o.task.calc_id != f.task.calc_id
                      and o.multiplicity == f.multiplicity
                      and abs(float(o.total_energy) - float(f.total_energy)) <= ENERGY_TOLERANCE
                      and level_of_theory(o.task) == level_of_theory(f.task)
                      and same_geometry(o.task, f.task, window)]
        if len(candidates) == 1:
            pair(candidates[0], f)
            opts.remove(candidates[0])
    return [s for s in states if s not in merged]


def method_description(state, window):
    """Description and references of the Method of a state.

    Args:
        state: an :class:`~.node.models.ElectronicStates`, possibly with
            ``merged_optimization``.
        window: the :class:`~.node.models.TimeWindow` of the query.

    Returns:
        tuple: ``(description, bibliographies)`` as
        :meth:`~.node.models.Tasks.returnmethoddescriptionandbib`, with a
        first line describing both steps for a merged pair.
    """
    description, bibliographies = state.task.returnmethoddescriptionandbib(window)
    opt = getattr(state, 'merged_optimization', None)
    if opt is not None and opt.task.calc_id == state.task.calc_id:
        description = ("steps: geometry optimization (task %d) followed by frequency analysis "
                       "(task %d) of the same calculation, at the same level of theory; the state "
                       "energy is the one of the optimized geometry\n" % (opt.task.number, state.task.number)
                       + description)
    elif opt is not None:
        description = ("steps: geometry optimization (calculation %d) and frequency analysis "
                       "(calculation %d) at the same geometry and level of theory; the state "
                       "energy is the one of the optimized geometry\n" % (opt.task.calc_id, state.task.calc_id)
                       + description)
    return description, bibliographies

#------------------------------------------------------------
# Repetitions of the same result (decided 2026-11-18)
#
# When the same result was computed more than once (e.g. a calculation redone
# with a newer release of the code), only the best repetition is exported:
# highest quality index of the calculation, then lowest energy (the rule of
# repetitions.py, shared with qchitool and its ionisation energies). Its
# StateEnergy has an Evaluation recommended="true" and a comment listing the
# other repetitions, which a user can still get by naming them with
# MoleculeStateID (standard restrictable): a state named in the query is
# exported even when it is not the best. Different levels of theory or codes
# are not repetitions: all of them are exported.
#------------------------------------------------------------

def requested_state_ids(rs):
    """State ids named in the query with ``MoleculeStateID = n`` or ``IN (...)``.

    Args:
        rs: dict of the parsed restrictions, from ``splitWhere``.

    Returns:
        set: the integer state ids; other operators are ignored.
    """
    ids = set()
    for r in rs.values():
        if not isinstance(r, (list, tuple)) or not r or r[0] != 'MoleculeStateID':
            continue
        op, values = r[1], list(r[2:])
        if op == 'in' and values and values[0] == '(' and values[-1] == ')':
            values = values[1:-1]
        if op in ('=', 'in'):
            for v in values:
                try:
                    ids.add(int(str(v).strip('\'"')))
                except ValueError:
                    pass
    return ids


# A state can have more than one harmonic analysis (computed again, another
# set-up of the same task...). By default only the best one is exported:
# highest quality index, then the most recent. Its normal modes refer to the
# Method of the task, as the energy of the state. The others are exported on
# request, each with a Method of its own, "harmonic<id>":
# - all the analyses of a state named with MoleculeStateID (as the spectra);
# - only the analyses named with MethodID = 'harmonic<id>' (or IN (...)).
HARMONIC_METHOD = re.compile(r'(?:^|-)harmonic(\d+)$', re.I)


def harmonic_ids(op, values):
    """Ids of the harmonic analyses in the values of a MethodID restriction.

    Args:
        op: the operator; only ``=`` and ``in`` name analyses.
        values: the values as parsed, quoted; for IN with the parentheses.

    Returns:
        list: the integer ids, in the order given; values that are not
        ``harmonic<id>`` (with or without the ``M<NodeID>-`` prefix) are
        left out.
    """
    if op not in ('=', 'in'):
        return []
    ids = []
    for v in values:
        m = HARMONIC_METHOD.search(str(v).strip('\'"'))
        if m:
            ids.append(int(m.group(1)))
    return ids


def harmonic_method_q(op, values):
    """Rewrite a MethodID restriction on the harmonic analyses.

    ``harmonic<id>`` becomes the id of the analysis (the field in
    ``dictionaries.RESTRICTABLES``); with no such value the restriction
    matches nothing (id -1). ``!=`` and ``<>`` keep their meaning.

    Returns:
        list: the restriction ``['MethodID', op, values...]`` for ``restriction2Q``.
    """
    if op in ('!=', '<>'):
        ids = harmonic_ids('=', values) or [-1]
        return ['MethodID', op, str(ids[0])]
    ids = harmonic_ids(op, values) or [-1]
    if op == 'in':
        return ['MethodID', 'in', '('] + [str(i) for i in ids] + [')']
    if op == '=':
        return ['MethodID', '=', str(ids[0])]
    return ['MethodID', '=', '-1']


def requested_harmonic_ids(rs):
    """Harmonic analyses named in the query with MethodID = 'harmonic<id>' or IN (...)."""
    ids = set()
    for r in rs.values():
        if isinstance(r, (list, tuple)) and r and r[0] == 'MethodID':
            values = list(r[2:])
            if r[1] == 'in' and values and values[0] == '(' and values[-1] == ')':
                values = values[1:-1]
            ids.update(harmonic_ids(r[1], values))
    return ids


def choose_harmonic(analyses, own_ids, requested_states, requested_analyses):
    """The harmonic analyses of a state to export.

    Args:
        analyses: the active analyses of the state, best first.
        own_ids: ids of the stored states behind the exported state.
        requested_states: state ids named with MoleculeStateID.
        requested_analyses: analysis ids named with MethodID.

    Returns:
        list: the analyses to export, best first: those named with MethodID
        if any of this state is; else all of them if the state is named with
        MoleculeStateID; else the best one.
    """
    named = [a for a in analyses if a.pk in requested_analyses]
    if named:
        return named
    if own_ids & requested_states:
        return list(analyses)
    return list(analyses[:1])


def harmonic_note(analysis, best, others):
    """Text for the Method of a harmonic analysis: which one it is, and the others."""
    # the quality index is advice of the curators, as in the comments of the
    # repetitions: a change in place that changes no choice only changes this text
    text = "harmonic vibrational analysis %d, quality index %s" % (analysis.pk, analysis.qual_index)
    if analysis.comments:
        text += " (%s)" % analysis.comments.strip()
    text += ": the recommended one of this state" if analysis is best else \
        ": not the recommended one of this state, which is harmonic%d" % best.pk
    if others:
        text += "; other analyses of this state: %s (available with MethodID = 'harmonicN', or all of " \
                "them with MoleculeStateID)" % ", ".join("harmonic%d" % a.pk for a in others)
    return text + "\n"


# Which data a restriction on the results of the calculations (state
# energies, normal-mode frequencies and intensities) is matched against:
# - by default ('exported') only the data that the answer exports: the best
#   repetition of each group of states and the best harmonic analysis of each
#   state, plus the states and analyses named with MoleculeStateID or
#   MethodID. A species is never returned for a value that is not in its
#   answer;
# - with SearchScope = 'all', every active public row, and then the answer
#   exports every state and every harmonic analysis of the matching species,
#   so that the data that made a species match are in the answer.
SCOPE_EXPORTED = 'exported'
SCOPE_ALL = 'all'
SEARCH_SCOPE = 'SearchScope'


def extract_search_scope(logic, rs):
    """Find the SearchScope restriction among the parsed restrictions.

    Args:
        logic: the logical tokens of the WHERE clause, from ``splitWhere``.
        rs: dict of the parsed restrictions.

    Returns:
        tuple: ``(scope, keys)``: ``'exported'`` (the default) or ``'all'``,
        and the keys of ``rs`` that hold SearchScope (not filters on the
        molecules).

    Raises:
        ValueError: SearchScope used with OR or NOT, with another operator
            than ``=``, with another value, or twice with different values.
    """
    keys = [k for k, r in rs.items() if isinstance(r, (list, tuple)) and r and r[0] == SEARCH_SCOPE]
    if not keys:
        return SCOPE_EXPORTED, []
    if any(str(token).lower() in ('or', 'not') for token in logic):
        raise ValueError("SearchScope can only be combined with the other restrictions using AND")
    scopes = set()
    for k in keys:
        op, values = rs[k][1], [str(v).strip('\'"').lower() for v in rs[k][2:]]
        if op != '=' or len(values) != 1 or values[0] not in (SCOPE_EXPORTED, SCOPE_ALL):
            raise ValueError("SearchScope: use SearchScope = 'exported' (the default) or SearchScope = 'all'")
        scopes.add(values[0])
    if len(scopes) > 1:
        raise ValueError("SearchScope given twice with different values")
    return scopes.pop(), keys


def on_task_results(restrictable):
    """True for a restrictable on the results of a calculation (states, modes)."""
    return dictionaries.RESTRICTABLES.get(restrictable, "").startswith("tasks__electronicstates__")


def exported_scope(restrictable, state_ids, analysis_ids):
    """Limit a restriction on the results of a calculation to the exported rows.

    Combined in the same Q as the restriction, so that Django applies it to
    the same joined row (as :func:`data_scope`).

    Args:
        restrictable: the name of the restrictable.
        state_ids: ids of the stored states exported for the species.
        analysis_ids: ids of the harmonic analyses exported for the species.

    Returns:
        django.db.models.Q
    """
    if not on_task_results(restrictable):
        return Q()
    q = Q(tasks__electronicstates__state_id__in=state_ids)
    if "__vibrationalanalysesharmonic__" in dictionaries.RESTRICTABLES[restrictable]:
        q &= Q(tasks__electronicstates__vibrationalanalysesharmonic__vibrationalanalysesharmonic_id__in=analysis_ids)
    return q


def on_species(q):
    """A condition on the rows of a species, as one EXISTS on the species.

    Django applies the conditions of one ``filter()`` on a multi-valued
    relation (tasks, states, normal modes) to the same joined row, but the
    negation of such a Q is not "no row satisfies all of them": NOT would
    exclude a species with a row satisfying one condition and another row
    satisfying the other (a private or non-exported row, for example). As an
    EXISTS subquery the negation means "no row satisfies it"; used by
    :func:`merge_logic` for the negated operands.

    Args:
        q: a Q on :class:`MolecularSpecies` through its tasks.

    Returns:
        django.db.models.Q
    """
    return Q(Exists(models.MolecularSpecies.objects.filter(pk=OuterRef('pk')).filter(q)))


def merge_logic(qdict, logic):
    """Combine the restrictions with the logic of the WHERE clause.

    As ``vamdctap.sqlparse.mergeQwithLogic`` (precedence NOT, AND, OR;
    parentheses), except that a negated operand becomes one EXISTS on the
    species (:func:`on_species`): "no row satisfies it". The restrictions
    combined with AND and OR stay joins, applied by Django to the same row:
    ``E > a AND E < b`` is one state with an energy between a and b.

    Args:
        qdict: ``{key: Q}`` of the restrictions (keys of ``splitWhere``).
        logic: the tokens of the WHERE clause (``r<key>``, and, or, not,
            parentheses).

    Returns:
        django.db.models.Q

    Raises:
        ValueError: for a token that is not a restriction, an operator or a
            parenthesis, or a clause that does not parse.
    """
    env = {"r%s" % k: q for k, q in qdict.items()}
    tokens = [t if t in env else str(t).lower() for t in logic]
    pos = [0]

    def peek():
        return tokens[pos[0]] if pos[0] < len(tokens) else None

    def take():
        pos[0] += 1
        return tokens[pos[0] - 1]

    def operand():
        t = take() if peek() is not None else None
        if t == 'not':
            return ~on_species(operand())
        if t == '(':
            q = disjunction()
            if take() != ')':
                raise ValueError("unbalanced parentheses in the query")
            return q
        if t in env:
            return env[t]
        raise ValueError("Invalid token in query logic: %r" % (t,))

    def conjunction():
        q = operand()
        while peek() == 'and':
            take()
            q = q & operand()
        return q

    def disjunction():
        q = conjunction()
        while peek() == 'or':
            take()
            q = q | conjunction()
        return q

    q = disjunction()
    if peek() is not None:
        raise ValueError("Invalid token in query logic: %r" % (peek(),))
    return q


def harmonic_to_export(state, w, requested, requested_analyses):
    """The active harmonic analyses of a state, best first, and those exported.

    The analyses are stored on the state (``state.harmonic_analyses``,
    ``state.harmonic_chosen``) for the rest of the answer. A state without a
    geometry exports none: the normal modes refer to its atoms.

    Returns:
        list: the exported analyses (:func:`choose_harmonic`).
    """
    if not hasattr(state, 'harmonic_chosen'):
        analyses = list(models.active(state.vibrationalanalysesharmonic_set.all(), w)
                        .order_by(F('qual_index').desc(nulls_last=True), '-time_stamp', '-pk'))
        geom = models.geometry_of(state.task, w)
        if geom is None or not geom.geometry:
            analyses = []
        state.harmonic_analyses = analyses
        state.harmonic_chosen = choose_harmonic(analyses, _state_ids(state), requested, requested_analyses)
    return state.harmonic_chosen


def _state_ids(state):
    """Ids of the stored states behind an exported state (with its merged optimization)."""
    ids = {state.state_id}
    opt = getattr(state, 'merged_optimization', None)
    if opt is not None:
        ids.add(opt.state_id)
    return ids


def _describe(state):
    """Short text naming a state, its calculation, quality index and code."""
    calc = state.task.calc
    code = calc.code
    return "MoleculeStateID %d (calculation %d, quality index %d, %s %s)" % (
        state.state_id, calc.pk, repetitions.quality(state),
        (code.name or '') if code else '', (code.version or '') if code else '')


def select_repetitions(states, window, requested):
    """Choose the states to export among the repetitions of the same result.

    The best of each group of repetitions (see ``repetitions.py``) is
    exported, plus the states named in the query with MoleculeStateID.

    Args:
        states: list of :class:`~.node.models.ElectronicStates` of one
            species, after :func:`merge_optimization_into_frequencies`.
        window: the :class:`~.node.models.TimeWindow` of the query.
        requested: set of state ids from :func:`requested_state_ids`.

    Returns:
        list: the states to export. Every state of ``states`` gets
        ``repetition_ids`` (ids of all the stored states of its group, read
        by ``spectra.attach``); the exported ones get ``energy_eval``,
        ``energy_eval_recommended`` and, when the group has more than one
        member, ``energy_comment`` (the returnables of the StateEnergy
        Evaluation and Comments).
    """
    coords, levels = {}, {}
    for s in states:
        g = models.geometry_of(s.task, window)
        coords[s.pk] = repetitions.cml_coordinates(g.geometry) if g is not None else None
        levels[s.pk] = repetitions.level_key(s.task)
    groups = repetitions.group_repetitions(
        states, lambda s: repetitions.repetition_key(s, coords[s.pk], levels[s.pk]))
    chosen = set()
    for group in groups.values():
        best = group[0]
        chosen.add(best.pk)
        # spectra.attach() looks for the recommended spectrum in all of them
        ids = set().union(*(_state_ids(s) for s in group))
        for s in group:
            s.repetition_ids = ids
        best.energy_eval = 'quality index %d; best of %d repetition(s) of this result' % (
            repetitions.quality(best), len(group))
        best.energy_eval_recommended = True
        others = group[1:]
        if others:
            e0 = repetitions.energy(best)
            best.energy_comment = (
                "Best of %d repetitions of this result (same species, multiplicity, level of theory, "
                "code and kind of geometry), chosen by quality index, then lowest energy: %s. "
                "Not exported, available with MoleculeStateID: %s." % (
                    len(group), _describe(best), "; ".join(
                        "%s, energy %+.3f 1/cm relative to the best" % (
                            _describe(o), (repetitions.energy(o) - e0) * HARTREE_TO_CM)
                        for o in others)))
        for o in others:
            if _state_ids(o) & requested:
                chosen.add(o.pk)
                o.energy_eval = 'quality index %d; not the best repetition' % repetitions.quality(o)
                o.energy_eval_recommended = None
                o.energy_comment = ("Repetition requested with MoleculeStateID; the best repetition "
                                    "of this result is %s." % _describe(best))
    return [s for s in states if s.pk in chosen]


def name_q(name):
    """Q selecting the species with ``name`` among their names.

    qchitool stores the names of a species in one field,
    ``"Main; other; ...; "``. The comparison is case-insensitive and matches
    the whole field, the first, a middle or the last name.

    Returns:
        django.db.models.Q: on :class:`~.node.models.MolecularSpecies`.
    """
    name = name.strip()
    return (Q(name__iexact=name) | Q(name__iexact=name + ';') | Q(name__istartswith=name + '; ')
            | Q(name__icontains='; ' + name + ';') | Q(name__iendswith='; ' + name))


def chemical_name_q(op, values):
    """Q for a MoleculeChemicalName restriction with ``=``, ``!=`` / ``<>`` or ``IN``.

    The value is compared with each of the names of a species (see
    :func:`name_q`), not with the stored field; LIKE is not handled here and
    stays a filter on the field.

    Args:
        op: the operator (``'='``, ``'!='``, ``'<>'`` or ``'in'``).
        values: the values of the restriction, quoted; for IN, with the
            parentheses and commas as parsed.

    Returns:
        django.db.models.Q: on :class:`~.node.models.MolecularSpecies`.
    """
    if op == 'in':
        values = [v for v in values if v not in ('(', ')', ',')]
        q = Q(pk__in=[])
        for v in values:
            q |= name_q(v.strip('\'"'))
        return q
    value = values[0].strip('\'"') if values else ''
    return ~name_q(value) if op in ('!=', '<>') else name_q(value)


def data_scope(restrictable, window):
    """Restrict a filter on task data to public, active rows.

    For a restrictable on the data of the tasks (state energy,
    frequencies...), the condition that the matching row belongs to a public
    task active in the window. It is combined with the restriction in the
    same Q, so that Django applies it to the same joined row: a private or
    expired value must not make a species match (access model).

    Args:
        restrictable: the name of the restrictable (key of
            ``dictionaries.RESTRICTABLES``).
        window: the :class:`~.node.models.TimeWindow` of the query.

    Returns:
        django.db.models.Q: empty for restrictables on the species itself.
    """
    path = dictionaries.RESTRICTABLES.get(restrictable, "")
    if not path.startswith("tasks__"):
        return Q()
    q = models.public_filter(window, prefix="tasks__") & models.active_filter(models.Tasks, window, prefix="tasks__")
    if path.startswith("tasks__electronicstates__"):
        q &= models.active_filter(models.ElectronicStates, window, prefix="tasks__electronicstates__")
    if "__vibrationalanalysesharmonic__" in path:
        q &= models.active_filter(models.VibrationalAnalysesHarmonic, window,
                                  prefix="tasks__electronicstates__vibrationalanalysesharmonic__")
    if "__tabulatedvibrations__" in path:
        q &= models.active_filter(models.TabulatedVibrations, window,
                                  prefix="tasks__electronicstates__vibrationalanalysesharmonic__tabulatedvibrations__")
    return q


# Size of the XSAMS output, in MB, measured on the documents of the node
# (December 2026): the normal modes are most of it, about 73 bytes for each
# atom of each mode (Vector line with 5 decimals, share of the NormalMode
# element)
MB_PER_MOLECULE = 0.002
MB_PER_STATE = 0.0025
MB_PER_STRUCTURE = 0.006
MB_PER_METHOD = 0.0007
MB_PER_MODE_ATOM = 0.000073


def max_size_mb():
    """Largest answer, in MB (estimated).

    Beyond it the molecules that do not fit are left out and the
    VAMDC-TRUNCATED header gives the percentage returned.

    Returns:
        float: setting ``NODE_MAX_SIZE_MB``, default 30.
    """
    return float(getattr(settings, 'NODE_MAX_SIZE_MB', 30.0))


def setupResults(sql, limit=1000):
    """Answer a query: the entry point called by NodeSoftware.

    Steps: parse the restrictions (unit conversions, AsOfDate, chemical
    names), select the matching species that have at least one public
    electronic state active in the window, then for each species (until the
    estimated size reaches :func:`max_size_mb`) choose the states, spectra,
    structures, normal modes and IR fundamentals to export and collect their
    Methods and Sources.

    For a HEAD request (``sql.HTTPmethod``) only the headers are needed: the
    normal modes are counted, not read.

    Args:
        sql: the ``vamdctap.views.TAPQUERY`` of the request; ``sql.where``
            is the WHERE clause, ``sql.requestables`` the SELECT list (empty
            for ``select *``). With AsOfDate, ``sql.selfsource_comments`` is
            set here and written by the generator in the self-reference
            Source.
        limit: largest number of species considered; more matches are
            truncated before the size limit is applied.

    Returns:
        dict: empty if nothing matches (NodeSoftware answers 204); otherwise
        the keys ``Molecules``, ``Methods``, ``RadCross``, ``RadTrans``,
        ``Sources`` (lists of objects read by the XSAMS generator through
        ``dictionaries.RETURNABLES``) and ``HeaderInfo`` (the ``VAMDC-COUNT-*``,
        VAMDC-TRUNCATED, VAMDC-APPROX-SIZE values and LAST-MODIFIED).

    Raises:
        ValueError: for unsupported uses of AsOfDate or a non-numeric
            MoleculeStateEnergy; NodeSoftware turns it into an HTTP 400.
    """
    counts_only = getattr(sql, 'HTTPmethod', None) == 'HEAD'
    # log the incoming query
    LOG(sql)
    result_sources = [] #Sources related to results
    methods = [] #Methods related to results
    nmMethod = None
    # convert the incoming sql to a correct django query syntax object 
    # based on the RESTRICTABLES dictionary in dictionaries.py
    # (where2q is a helper function to do this for us).
    # (The query used to be rebuilt as a Python string with where2q() and
    # passed to eval() "to test its syntax": a value containing quotes ran
    # arbitrary code on the server. The query is built below with
    # restriction2Q(), which makes Q objects directly, without eval.)
    # ... we parse the query into its restrictables and logic:
    window = None  # no AsOfDate: the data active now
    requested = set()  # states named with MoleculeStateID
    requested_analyses = set()  # harmonic analyses named with MethodID
    scope = SCOPE_EXPORTED  # see extract_search_scope()
    strict = None  # restrictions limited to the exported rows of a species
    if not sql.where:
        molecularspecies = models.MolecularSpecies.objects.all()
    else:
        logic, rs, count = splitWhere(sql.where)
        canonical_restrictables(rs)
        requested = requested_state_ids(rs)
        requested_analyses = requested_harmonic_ids(rs)
        # AsOfDate selects the data in time, it is not a filter on the
        # molecules (raises ValueError if used in an unsupported way)
        window, asofdate_keys = extract_time_window(logic, rs)
        scope, scope_keys = extract_search_scope(logic, rs)
        #Convert MoleculeNormalModeHarmonicFrequency
        # from MHz to cm-1:
        for i in rs:
            r, op, foo = rs[i][0], rs[i][1], rs[i][2:]
            if r == 'MoleculeNormalModeHarmonicFrequency':
                rs[i] = MoleculeNormalModeHarmonicFrequency_MHz2cm(op, foo)
            elif r == 'MoleculeStateEnergy':
                rs[i] = MoleculeStateEnergy_cm2hartree(op, foo)
            elif r == 'Inchi':
                rs[i] = Inchi_without_prefix(op, foo)
            elif r == 'MethodID':
                rs[i] = harmonic_method_q(op, foo)
        # now rebuild the query as a dictionary of QTypes ...
        qdict = {}
        on_results = []  # keys of the restrictions on states and normal modes
        for i, r in list(rs.items()):
            if i in asofdate_keys or i in scope_keys:
                q = Q()  # always true: AsOfDate and SearchScope are only combined with AND
            elif r[0] == 'MoleculeChemicalName' and r[1] in ('=', '!=', '<>', 'in'):
                q = chemical_name_q(r[1], r[2:])
            else:
                q = restriction2Q(r) & data_scope(r[0], window or models.TimeWindow())
                if on_task_results(r[0]):
                    on_results.append(i)
            qdict[i] = q
        if scope == SCOPE_EXPORTED and on_results:
            # the rows exported are only known species by species (after the
            # choice of repetitions and analyses): strict(states, analyses)
            # is checked on each species below
            window_ = window or models.TimeWindow()

            def strict(state_ids, analysis_ids, qdict=qdict, rs=rs, logic=logic, on_results=on_results):
                d = dict(qdict)
                for i in on_results:
                    d[i] = d[i] & exported_scope(rs[i][0], state_ids, analysis_ids)
                return merge_logic(d, logic)
        # ... and merge them to a single query object (NOT as EXISTS)
        q = merge_logic(qdict, logic)
        if strict is not None and any(str(token).lower() == 'not' for token in logic):
            # with NOT a species can match on its exported rows and not on all
            # of them: every species is a candidate, the whole clause is
            # checked species by species
            q = Q()
        # We build a queryset of database matches on the Transision model
        # since through this model (in our example) we are be able to
        # reach all other models. Note that a queryset is actually not yet
        # hitting the database, making it very efficient.
        molecularspecies = models.MolecularSpecies.objects.filter(q).distinct()

    # data active in the requested period (default: now); the changes of
    # the matching molecules' data give the Last-Modified header and, with
    # AsOfDate, the history reported in the self-reference Source
    w = window or models.TimeWindow()
    # only the molecules with at least one electronic state active in the
    # window (checked in the database, so that counts and truncation are right)
    active_states = (models.ElectronicStates.objects.filter(task__species=OuterRef('pk'))
                     .filter(models.active_filter(models.ElectronicStates, w))
                     .filter(models.active_filter(models.Tasks, w, prefix='task__'))
                     .filter(models.public_filter(w, prefix='task__')))
    molecularspecies = models.active(molecularspecies, w).filter(Exists(active_states))
    # the changes of the molecules exported only: a species with private data
    # only must not show its insertion time in Last-Modified or in the history
    events = change_events(molecularspecies, w.end)
    if window:
        sql.selfsource_comments = describe_changes(window, events)

    # count the number of matches, make a simple truncation if there are
    # too many (record the coverage in the returned header) 
    nmolecularspecies = molecularspecies.count()

    if limit < nmolecularspecies:
        percentage = '%.1f' % (float(limit) / nmolecularspecies * 100)
        molecularspecies = molecularspecies[:limit]
    else: 
        percentage=None
    
    # SELECT: no list means everything. A cross section or a transition refers
    # to its state, which must be in the document too. Asking for radiative
    # transitions gives the IR fundamentals (radtrans.py) and, as before
    # them (node version 8), the cross sections.
    requestables = getattr(sql, 'requestables', None)
    if requestables and 'radiativetransitions' in requestables:
        requestables.add('radiativecrosssections')
    if requestables and 'radiativecrosssections' in requestables:
        requestables.update(('molecules', 'moleculestates'))
    with_spectra = not requestables or 'moleculestates' in requestables
    with_transitions = not requestables or 'radiativetransitions' in requestables
    cross_sections = []
    transitions = []
    ntransitions = 0

    nstates = 0
    selected = []  # molecules with at least one active electronic state
    size_mb = 0.01  # header, self-reference Source, closing elements
    max_mb = max_size_mb()

    for molecular_specie in molecularspecies:
        if selected and size_mb >= max_mb:
            # the answer is already as large as allowed: the remaining
            # molecules are left out (VAMDC-TRUNCATED below)
            truncated_at = len(selected)
            break
        nmethods = len(methods)
        nspectra = len(cross_sections)
        mode_atoms = 0
        nfundamentals = 0
        molecular_specie.States = list(models.ElectronicStates.objects.filter(task__species=molecular_specie)
                                       .filter(models.active_filter(models.ElectronicStates, w))
                                       .filter(models.active_filter(models.Tasks, w, prefix='task__'))
                                       .filter(models.public_filter(w, prefix='task__'))
                                       .select_related('task__calc__code', 'task__tasksclass',
                                                       'task__theorylevelstasks')
                                       # the calculation is needed for its code and quality
                                       # index, never for its files (megabytes each)
                                       .defer(*['task__calc__' + f for f in repetitions.BIG_CALC_FIELDS])
                                       .prefetch_related(basis_of_tasks())
                                       .distinct())
        if not molecular_specie.States:
            continue  # no active data in the requested period: not returned
        selected.append(molecular_specie)
        # one state for each optimization + frequency analysis pair
        molecular_specie.States = merge_optimization_into_frequencies(molecular_specie.States, w)
        # only the best of each group of repetitions (and the states named);
        # with SearchScope = 'all' every state, and every harmonic analysis
        own_requested = requested
        if scope == SCOPE_ALL:
            own_requested = requested | set(chain.from_iterable(_state_ids(s) for s in molecular_specie.States))
        molecular_specie.States = select_repetitions(molecular_specie.States, w, own_requested)
        if strict is not None:
            # a species is returned only for values that are in its answer
            state_ids = set(chain.from_iterable(_state_ids(s) for s in molecular_specie.States))
            analysis_ids = {a.pk for s in molecular_specie.States
                            for a in harmonic_to_export(s, w, own_requested, requested_analyses)}
            if not models.MolecularSpecies.objects.filter(pk=molecular_specie.pk).filter(
                    strict(state_ids, analysis_ids)).exists():
                selected.pop()
                continue
        for spectrum in (spectra.attach(molecular_specie.States, w, own_requested) if with_spectra else ()):
            spectrum.species_id = molecular_specie.pk
            cross_sections.append(spectrum)
            for bib in models.active_bibliographies(models.CrossSectionAnalysesBibliographies, 'crosssectionanalyses',
                                                    spectrum.raw_analysis(), w):
                if bib.bibtex:
                    if bib.bib_id not in [s.SourceID for s in result_sources]:
                        result_sources.append(bib.bibtextoref())
                    spectrum.refs.append(bib.bib_id)
            source_state = (models.ElectronicStates.objects.select_related('task__calc__code')
                            .defer(*['task__calc__' + f for f in repetitions.BIG_CALC_FIELDS])
                            .prefetch_related(basis_of_tasks()).get(pk=spectrum.own_state_id))
            description, bibliographies = source_state.task.returnmethoddescriptionandbib(w)
            new_method = models.Method(spectrum.method, (spectrum.settings() + description, bibliographies), result_sources)
            for source in new_method.Sources:
                if source.SourceID not in [s.SourceID for s in result_sources]:
                    result_sources.append(source)
            methods.append(new_method)
        # static first hyperpolarizability, after the spectra (hyperpolarizability.py)
        for beta in (hyperpolarizability.attach(molecular_specie.States, w, own_requested) if with_spectra else ()):
            for bib in models.active_bibliographies(models.HyperpolarisabilitiesBibliographies, 'hyperpolarisabilities',
                                                    beta.row, w):
                if bib.bibtex:
                    if bib.bib_id not in [s.SourceID for s in result_sources]:
                        result_sources.append(bib.bibtextoref())
                    beta.refs.append(bib.bib_id)
            source_state = (models.ElectronicStates.objects.select_related('task__calc__code')
                            .defer(*['task__calc__' + f for f in repetitions.BIG_CALC_FIELDS])
                            .prefetch_related(basis_of_tasks()).get(pk=beta.row.state_id))
            description, bibliographies = source_state.task.returnmethoddescriptionandbib(w)
            new_method = models.Method(beta.method, (beta.settings() + description, bibliographies), result_sources)
            for source in new_method.Sources:
                if source.SourceID not in [s.SourceID for s in result_sources]:
                    result_sources.append(source)
            methods.append(new_method)
        #molecular_specie.States = list(states_queryset)
        #molecular_specie.States = list(molecular_specie.electronicstates_set.all())
        normalmodelist = []
        NormalModeSourceRef = []
        structures = []  # one MoleculeStructure (CML geometry) per state
        if len(molecular_specie.States) > 0:
            #create a MolecularState for dissociation limit
            ZeroPointMolecularState = models.ZeroPointMolecularStateClass(molecular_specie.pk)
            ZeroPointMolecularState.StateEnergySourceRef = []
            ZeroPointMolecularState.energymethod = ""
            molecular_specie.States.append(ZeroPointMolecularState)
        
        for state in molecular_specie.States:
            # set by select_repetitions() (not on the zero-point state)
            for attribute in ('energy_comment', 'energy_eval', 'energy_eval_recommended'):
                if not hasattr(state, attribute):
                    setattr(state, attribute, None)
            #search minimum total energy
            #each ElectronicState's energy refers to dissociation limit
            state.StateEnergyOrigin = ZeroPointMolecularState.state_id
            state.energy_cm = energy_in_cm(getattr(state, 'export_energy', state.total_energy))
            state.StateEnergySourceRef = []
            if hasattr(state, "stateauxillary"):
                vibration_analyses_armonic = []
            else:
                state.stateauxillary = 0
                state.energymethod = state.task.pk
                if not (state.energymethod in [m.id for m in methods]):
                    new_method = models.Method(state.energymethod, method_description(state, w), result_sources)
                    for source in new_method.Sources:
                        if not source.SourceID in [s.SourceID for s in result_sources]:
                            result_sources.append(source)
                    methods.append(new_method)
                for ref in models.active_bibliographies(models.ElectronicStatesBibliographies, 'electronicstates', state, w):
                    if ref.bibtex:
                        current_source = ref.bibtextoref()

                        if not current_source.SourceID in [s.SourceID for s in result_sources]:
                            result_sources.append(current_source)
                        state.StateEnergySourceRef.append(ref.bib_id)
                # the geometry of the state (one per task); the old code
                # only took it inside a never-updated "minimum energy" test
                # and failed with .get() when a task had none active
                state.geom = models.geometry_of(state.task, w)
                if state.geom is not None and state.geom.geometry:
                    structures.append(models.MoleculeStructure(
                        state.state_id, state.energymethod, state.StateEnergySourceRef, state.geom.geometry))
                    elementlist = state.geom.returnelementslist()
                    frame = principal_frame.frame_of_cml(state.geom.geometry)
                else:
                    elementlist = []
                    frame = None
                # the harmonic analyses of the state, best first (quality
                # index, then the most recent); which ones are exported:
                # choose_harmonic()
                chosen = harmonic_to_export(state, w, own_requested, requested_analyses)
                analyses = state.harmonic_analyses
                if not elementlist:
                    # normal modes refer to the atoms of the geometry
                    analyses, chosen = [], []
                for analysis in chosen:
                    NormalModeSourceRef = []
                    for vref in models.active_bibliographies(models.VibrationalanalysesharmonicBibliographies, 'vibrationalanalysesarmonic', analysis, w):
                        if vref.bibtex:
                            current_source = vref.bibtextoref()
                            if not current_source.SourceID in [s.SourceID for s in result_sources]:
                                result_sources.append(current_source)
                            NormalModeSourceRef.append(vref.bib_id)
                    best = analyses[0]
                    others = [a for a in analyses if a is not analysis]
                    # the best one refers to the Method of the task (as the
                    # state energy), the others to a Method of their own
                    nmMethod = state.task.pk if analysis is best else "harmonic%d" % analysis.pk
                    method = next((m for m in methods if m.id == nmMethod), None)
                    if method is None:
                        description = method_description(state, w)
                        if analysis is not best:
                            description = (description[0] + harmonic_note(analysis, best, others), description[1])
                        method = models.Method(nmMethod, description, result_sources)
                        for source in method.Sources:
                            if not source.SourceID in [s.SourceID for s in result_sources]:
                                result_sources.append(source)
                        methods.append(method)
                    if analysis is best and others and not counts_only \
                            and "harmonic vibrational analysis %d" % best.pk not in method.description:
                        method.description += harmonic_note(best, best, others)

                    modes = models.active(analysis.tabulatedvibrations_set.all(), w)
                    if counts_only:
                        mode_atoms += modes.count() * len(elementlist)
                        if with_transitions:
                            nfundamentals += radtrans.count_fundamentals(modes)
                        continue
                    if with_transitions:
                        new = radtrans.fundamentals(modes, state.state_id, molecular_specie.pk, nmMethod,
                                                    NormalModeSourceRef, dictionaries.RETURNABLES['NodeID'])
                        transitions.extend(new)
                        nfundamentals += len(new)
                    for tab in modes:
                        normalmode = models.NormalMode(tab.pk, tab.frequency, tab.ir_intensity, tab.sym_type, tab.eigenvectors, state.state_id, elementlist, nmMethod, NormalModeSourceRef, frame)
                        normalmodelist.append(normalmode)
                        if normalmode.displacementvectors:
                            mode_atoms += len(elementlist)
                

        molecular_specie.MoleculeStructures = structures
        if normalmodelist:
            molecular_specie.NormalModes = normalmodelist
        nstates += len(molecular_specie.States)
        molecular_specie.comments = str(molecular_specie.comments) 
        ntransitions += nfundamentals
        size_mb += (MB_PER_MOLECULE + MB_PER_STATE * len(molecular_specie.States)
                    + MB_PER_STRUCTURE * len(structures) + MB_PER_METHOD * (len(methods) - nmethods)
                    + MB_PER_MODE_ATOM * mode_atoms
                    + radtrans.MB_PER_TRANSITION * nfundamentals
                    + sum(spectra.MB_PER_SPECTRUM + (spectra.MB_PER_TENSOR if s.tensor else 0)
                          for s in cross_sections[nspectra:]))
    else:
        truncated_at = None

    # Through the transition-matches, use our helper functions to extract 
    # all the relevant database data for our query. 

    # Create the header with some useful info. The key names here are
    # standardized and shouldn't be changed.
    nsources = len(result_sources)
    molecularspecies = selected
    nmolecules = len(molecularspecies)
    nspecies = nmolecules

    if not molecularspecies:
        # nothing to return: 204, without counts or a Last-Modified date
        return {}
    if molecularspecies:
        size_estimate = '%.2f' % size_mb
    else: size_estimate='0.00'
    if truncated_at is not None:
        # percentage of the matching molecules that are returned
        percentage = '%.1f' % (100.0 * truncated_at / nmolecularspecies)

    headerinfo={\
            'TRUNCATED':percentage,
            # the self-reference Source describing the query is always there
            'COUNT-SOURCES':nsources + 1,
            'COUNT-STATES':nstates,
            'COUNT-MOLECULES': nmolecules,
            'COUNT-SPECIES':nspecies,
            'COUNT-RADIATIVE':(len(cross_sections) if (
                not requestables or 'radiativecrosssections' in requestables) else 0)
                + (ntransitions if with_transitions else 0),
            'APPROX-SIZE':size_estimate,
            }
    if events:
        # standard HTTP header: last change of the data matching the query
        headerinfo['LAST-MODIFIED'] = events[-1][0]
            
    # Return the data. The keynames are standardized. 
    return {"Molecules" : molecularspecies,
            "Methods" : methods,
            "RadCross" : cross_sections,
            "RadTrans" : transitions,
            'Sources':result_sources,
            'HeaderInfo':headerinfo,
           }

