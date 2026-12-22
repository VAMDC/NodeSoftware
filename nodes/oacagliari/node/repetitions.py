"""Repetitions of the same result, and which one is the best.

This file exists in two identical copies, one for qchitool
(qchitool/tools/repetitions.py) and one for the VAMDC node
(nodes/oacagliari/node/repetitions.py): the two applications have separate
Django projects but read the same database, and must choose the same states.
It uses only attributes that the models of both have, and imports no model.
Keep the two copies identical: change both in the same commit.

Two stored states are repetitions of the same result (e.g. the same
calculation redone with a newer release of the code) when they have:

- the same molecular species (same InChI, charge included) and spin
  multiplicity;
- the same level of theory: method, functional class, dispersion,
  exchange-correlation, basis set of every element, density fitting basis
  when known for both (see level_key() and same_level()), and the same code
  (by name: different versions of the same code are repetitions);
- the same kind of geometry: either both optimized (task class OPTIMIZE or
  FREQUENCIES, i.e. a minimum or a saddle point of their own), or both at
  the same fixed geometry (e.g. single points at the optimized geometry of
  another state).

Among repetitions, the best is chosen by the quality index of the
calculation (Calculations.qual_index, higher is better, default 0), then by
the lowest energy, then by the lowest state id (stable choice). The quality
index of tasks and states is not used: an optimization and its frequency
analysis are two tasks of one result and must not be split.

The quality index is not versioned in the database: change it only when a
calculation is imported (a new, better calculation). Changing it later on an
old calculation changes past answers (AsOfDate) and needs an update of the
ionisation energies (tools/update_ionisation_energies.py).
"""
import xml.etree.ElementTree as ET

OPTIMIZED_CLASSES = ("OPTIMIZE", "FREQUENCIES")
COORD_TOLERANCE = 1e-6      # Angstrom, same geometry
COORD_DIGITS = 5            # rounding of the coordinates in repetition_key()
# Calculations fields holding whole files (megabytes): to defer in queries
# that reach the calculation only for its quality index or code
BIG_CALC_FIELDS = ("input", "input_file", "output", "output_file", "other_output_file")


def level_options(task):
    """The "Key= value" lines of the theory level option string, e.g.
    {"Disp": "Grimme-D3(BJ)", "Ex+Corr": "B3LYP", "BasisSets": "D95V** (6D, 7F)"}."""
    result = {}
    for line in (task.theorylevelstasks.thlevel_option or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            result[k.strip()] = " ".join(v.split())
    return result


def code_name(task):
    """Name of the code of the calculation of a task (version ignored), or ""."""
    code = task.calc.code
    return (code.name or "").strip() if code is not None else ""


def level_key(task):
    """What must always coincide for two tasks to be at the same level of
    theory: method, functional class, dispersion, exchange-correlation, the
    basis set of every element, and the code (by name). The option string of
    a task does not always list the basis (an anharmonic frequency task of
    calculation 246 has no "BasisSets=" line, while its optimization has), so
    the basis is taken from the element basis sets; DensityBasis, when known
    for both, is checked by same_level()."""
    tlt = task.theorylevelstasks
    opts = level_options(task)
    basis = tuple(sorted({(b.elementspecies.element.symbol, b.basisset.name)
                          for b in task.elementspeciesbasisset_set.all()}))
    return (tlt.thlevel_id, tlt.xcclass_id, opts.get("Disp", ""), opts.get("Ex+Corr", ""), basis,
            code_name(task))


def same_level(task1, task2):
    """Whether two tasks have no conflicting DensityBasis (unknown for one of them counts as equal)."""
    d1, d2 = level_options(task1).get("DensityBasis"), level_options(task2).get("DensityBasis")
    return d1 is None or d2 is None or d1 == d2


def cml_coordinates(geometry):
    """List of (element, x, y, z) of a CML geometry text, or None."""
    if not geometry:
        return None
    atoms = []
    for a in ET.fromstring(geometry.strip().encode("utf-8")).iter():
        if a.tag.rsplit("}", 1)[-1] == "atom":
            atoms.append((a.get("elementType"), float(a.get("x3")), float(a.get("y3")), float(a.get("z3"))))
    return atoms


def same_geometry(c1, c2):
    """Whether two coordinate lists (cml_coordinates) coincide within COORD_TOLERANCE (angstrom)."""
    return (c1 is not None and c2 is not None and len(c1) == len(c2) and all(
        a[0] == b[0] and all(abs(x - y) <= COORD_TOLERANCE for x, y in zip(a[1:], b[1:]))
        for a, b in zip(c1, c2)))


def is_optimized(task):
    """Whether the task is at a geometry of its own (task class OPTIMIZE or FREQUENCIES)."""
    return task.tasksclass.name in OPTIMIZED_CLASSES


def quality(state):
    """Quality index of the calculation of a state (higher is better; None counts as 0)."""
    q = state.task.calc.qual_index
    return q if q is not None else 0


def repetition_key(state, coords, level=None):
    """States with the same key are repetitions of the same result.
    coords: the coordinates of the state geometry (cml_coordinates);
    level: level_key(state.task), when the caller has it already."""
    task = state.task
    if is_optimized(task):
        where = ("optimized",)
    else:
        where = ("fixed",) + tuple((a[0],) + tuple(round(x, COORD_DIGITS) for x in a[1:])
                                   for a in (coords or ()))
    return (task.species_id, state.multiplicity, level if level is not None else level_key(task)) + where


def energy(state):
    """The energy of a state for the choice: export_energy when set (the VAMDC
    node sets it on a frequency state merged with its optimization), else
    total_energy."""
    e = getattr(state, "export_energy", None)
    if e is None:
        e = state.total_energy
    return float(e) if e is not None else float("inf")


def rank(state):
    """Sort key: the best repetition first."""
    return (-quality(state), energy(state), state.pk)


def group_repetitions(states, key):
    """{repetition key: [states, best first]}; key(state) gives the key."""
    groups = {}
    for s in states:
        groups.setdefault(key(s), []).append(s)
    for v in groups.values():
        v.sort(key=rank)
    return groups


def best_quality_tier(states, key):
    """The states of the highest quality in each group of repetitions (all
    of them: the caller chooses among them, e.g. by energy)."""
    result = []
    for v in group_repetitions(states, key).values():
        top = quality(v[0])
        result.extend(s for s in v if quality(s) == top)
    return result
