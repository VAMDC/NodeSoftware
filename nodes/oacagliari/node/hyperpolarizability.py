# -*- coding: utf-8 -*-
"""Static first hyperpolarizability in the XSAMS output (December 2026).

XSAMS has no element for (hyper)polarizabilities. As the polarizability of the
spectra (``spectra.py``), the static first hyperpolarizability beta of a state
is exported as Parameters of its MolecularState, each with a Name, a Comment
that says exactly what it is, a Method and the references of the result:

- "static first hyperpolarizability, vector part norm": ``|beta_vec|``, with
  beta_i = sum_j beta_ijj (ValueData);
- "static first hyperpolarizability along the dipole": beta_par =
  ``(3/5) mu . beta_vec / |mu|``, only for neutral polar states (ValueData);
- "static first hyperpolarizability vector": beta_a, beta_b, beta_c in the
  principal-axis frame (MatrixData, one row);
- "static first hyperpolarizability tensor": the ten components in the
  principal-axis frame (MatrixData, one row), only when all ten are known.

Units: atomic (e^3 a0^3 / E_h^2; 1 a.u. = 8.6392e-33 esu), Taylor convention
mu_i(F) = mu_i + alpha_ij F_j + 1/2 beta_ijk F_j F_k. The vector and the
tensor are in the frame of the MoleculeStructure: origin at the centre of
mass, axes along the principal axes of inertia (beta does not depend on the
origin).

Which row. qchitool stores one per complete set of finite-field runs
(``qchitool/tools/octopus_fieldsets.py``). Among the repetitions of an
exported state, the rows active in the window whose task is public (both the
task of the row and that of its state) are candidates; the one exported has
the highest quality index, then is the most recent. A state named with
MoleculeStateID gets the row of its own stored state when it has one.

Frame of a row of another repetition. The components are rotated to the
principal-axis frame of the geometry of the row's own state, and the signs
of those axes follow the orientation of the code frame
(``principal_frame.py``). A row computed for another repetition of the
exported state is therefore in the frame of the exported MoleculeStructure
only when its geometry is the same, atom by atom
(``queryfunc.same_geometry``): then the vector and the tensor are exported;
otherwise only the quantities that do not depend on the frame (the norm and
beta_par), and the comments name the MoleculeStateID whose query returns the
vector and the tensor. Every Parameter from another repetition names it, as
the spectra do (``spectra.py``).
"""
from . import models
from . import principal_frame

COMPONENTS = models.Hyperpolarisabilities.COMPONENTS
AXIS = {"x": 0, "y": 1, "z": 2}
MU_THRESHOLD = 1e-3       # e bohr: below this the state is taken as non-polar (no beta_par)
UNIT = ("Atomic units (e^3 a0^3 / E_h^2; 1 a.u. = 8.6392e-33 esu), Taylor convention "
        "mu_i(F) = mu_i + alpha_ij F_j + 1/2 beta_ijk F_j F_k.")
FRAME = ("Principal-axis frame of the geometry, as the MoleculeStructure: x, y, z along the principal axes of "
         "inertia a, b, c (I_a <= I_b <= I_c).")


def number(x):
    """A value as text, rounded to 0.001 a.u. (the stored values are good to about 0.3 a.u.;
    this also removes the 1e-9 left by the rotation of the components that are zero)."""
    x = round(x, 3)
    return "%.6g" % (x if x else 0.0)


def strength(x):
    """A field strength (a.u.) as text: all its significant digits (``number`` would round 0.0004 to 0)."""
    return "%g" % x


def tensor(values):
    """3 x 3 x 3 nested lists of a fully symmetric tensor from ``{component: value}`` (None as 0)."""
    from itertools import permutations
    t = [[[0.0] * 3 for _ in range(3)] for _ in range(3)]
    for name, v in values.items():
        for i, j, k in set(permutations([AXIS[c] for c in name])):
            t[i][j][k] = v or 0.0
    return t


def rotate(t, axes):
    """beta'_abc = A_ai A_bj A_ck beta_ijk (``axes`` the rows of the new frame)."""
    return [[[sum(axes[a][i] * axes[b][j] * axes[c][k] * t[i][j][k]
                  for i in range(3) for j in range(3) for k in range(3))
              for c in range(3)] for b in range(3)] for a in range(3)]


class Hyperpolarizability(object):
    """The exported values of one ``Hyperpolarisabilities`` row.

    Attributes:
        row: the row.
        method: id of its Method (``staticresponse-<pk>``).
        refs: ids of its references (filled by the caller).
        frame: principal-axis frame of the geometry of the row's state, or None (then the frame of the
            code is used).
        state_id: the exported state the values are given for.
        own: the row belongs to a stored state merged in the exported one.
        same_frame: the vector and the tensor are in the frame of the exported MoleculeStructure (the row
            belongs to the exported state, or its geometry is the same atom by atom).

    Args:
        row: the ``Hyperpolarisabilities`` row.
        window: the :class:`~.node.models.TimeWindow` of the query.
        state: the exported state (default: the state of the row).
    """

    def __init__(self, row, window, state=None):
        from .spectra import groups_own
        self.row, self.window = row, window
        self.state_id = state.state_id if state is not None else row.state_id
        self.own = state is None or row.state_id in groups_own(state)
        if state is None or row.state.task_id == state.task_id:
            self.same_frame = True
        else:
            from .queryfunc import same_geometry
            self.same_frame = same_geometry(row.state.task, state.task, window)
        self.method = "staticresponse-%d" % row.pk
        self.refs = []
        geometry = models.geometry_of(row.state.task, window)
        self.frame = principal_frame.frame_of_cml(geometry.geometry) if geometry is not None and geometry.geometry \
            else None
        values = row.components()
        self.complete = all(v is not None for v in values.values())
        t = tensor(values)
        if self.frame is not None:
            t = rotate(t, self.frame.axes)
        self.t = t
        # beta_i = sum_j beta_ijj does not involve beta_xyz
        self.has_vector = all(values[c] is not None for c in COMPONENTS if c != "xyz")
        self.vector = [sum(t[i][j][j] for j in range(3)) for i in range(3)] if self.has_vector else None
        mu = [row.dipole_x, row.dipole_y, row.dipole_z]
        self.parallel = None
        if self.has_vector and None not in mu and (row.state.task.species.charge or 0) == 0:
            if self.frame is not None:
                mu = self.frame.vector(mu)
            size = sum(x * x for x in mu) ** 0.5
            if size > MU_THRESHOLD:
                self.parallel = 0.6 * sum(m * b for m, b in zip(mu, self.vector)) / size

    def frame_text(self):
        """What frame the components are in."""
        return FRAME if self.frame is not None else "Cartesian frame of the code (the geometry is not available)."

    def settings(self):
        """Text of the Method: how the static response was computed."""
        field = self.row.field_strength
        return ("Static response from Octopus ground states in static uniform electric fields%s "
                "(zero field and +-F along x, y, z); dipoles fitted to second order in the field by least squares. "
                % ("" if field is None else " of %s a.u." % strength(field)))

    def notes(self, frame_dependent):
        """Text added to the comment of a Parameter: where the values come from.

        Args:
            frame_dependent: the Parameter is the vector or the tensor.
        """
        if self.own:
            return ""
        text = " Computed for another repetition of this state, MoleculeStateID %d." % self.row.state_id
        if frame_dependent:
            text += " Its geometry is the same as the one of this state."
        elif not self.same_frame:
            text += (" The vector and the tensor are not given here: they are in the frame of the geometry of "
                     "that state, which is not the geometry of this one; a query with MoleculeStateID = %d returns "
                     "them." % self.row.state_id)
        return text

    def parameters(self):
        """The Parameter objects of the state."""
        out = []
        scalar, vector = self.notes(False), self.notes(True)
        if self.has_vector:
            out.append(Value(self, "static first hyperpolarizability, vector part norm",
                             "Norm of the vector part beta_i = sum_j beta_ijj of the static first hyperpolarizability. "
                             + UNIT + scalar, sum(x * x for x in self.vector) ** 0.5))
            if self.parallel is not None:
                out.append(Value(self, "static first hyperpolarizability along the dipole",
                                 "beta_par = (3/5) mu . beta_vec / |mu|, static limit (the quantity of EFISH "
                                 "measurements). " + UNIT + scalar, self.parallel))
            if self.same_frame:
                out.append(Row(self, "static first hyperpolarizability vector",
                               "Vector part beta_i = sum_j beta_ijj of the static first hyperpolarizability. " + UNIT
                               + " " + self.frame_text() + " One row; ColRefs are the components." + vector,
                               ["beta_x", "beta_y", "beta_z"], self.vector))
        if self.complete and self.same_frame:
            out.append(Row(self, "static first hyperpolarizability tensor",
                           "Static first hyperpolarizability tensor beta_ijk, fully symmetric (ten independent "
                           "components). " + UNIT + " " + self.frame_text() + " One row; ColRefs are the components."
                           + vector, ["beta_" + c for c in COMPONENTS],
                           [self.t[AXIS[c[0]]][AXIS[c[1]]][AXIS[c[2]]] for c in COMPONENTS]))
        return out


class Value(object):
    """A scalar Parameter (``MoleculeStateParameter*`` of ``dictionaries.RETURNABLES``)."""
    columns = []

    def __init__(self, source, name, text, value):
        self.source, self.name, self.comment, self._value = source, name, text, value
        self.method, self.refs = source.method, source.refs

    def value(self):
        """The value, as text."""
        return number(self._value)

    def table(self):
        """No rows: a scalar."""
        return []

    def matrix(self):
        """No matrix."""
        return []

    def rows(self):
        """No rows."""
        return []

    def nrows(self):
        """Number of rows of the matrix."""
        return 0

    def ncols(self):
        """Number of columns of the matrix."""
        return 0


class Row(Value):
    """A one-row MatrixData Parameter; its RowRef is "static"."""

    def __init__(self, source, name, text, columns, values):
        Value.__init__(self, source, name, text, None)
        self.columns = columns
        self._values = values

    def value(self):
        """None: a matrix."""
        return None

    def matrix(self):
        """The values of the row, as text."""
        return [number(v) for v in self._values]

    def rows(self):
        """The label of the row."""
        return ["static"]

    def nrows(self):
        """One row."""
        return 1

    def ncols(self):
        """Number of columns."""
        return len(self.columns)


def attach(states, window, requested):
    """Add the static hyperpolarizability to the Parameters of the exported states of a species.

    Call after ``spectra.attach`` (which sets ``Parameters`` of the states with spectra).

    Args:
        states: the exported states, after ``queryfunc.select_repetitions``.
        window: the :class:`~.node.models.TimeWindow` of the query.
        requested: set of state ids named with MoleculeStateID.

    Returns:
        list: the :class:`Hyperpolarizability` objects exported (for their Methods and references).
    """
    from .spectra import groups_own
    out, exported = [], set()
    # the states named in the query first: a row goes to its own state; each row is exported once
    for state in sorted(states, key=lambda s: not (groups_own(s) & requested)):
        ids = set(getattr(state, "repetition_ids", ())) | groups_own(state)
        rows = models.active(models.Hyperpolarisabilities.objects.filter(state__in=ids), window) \
            .filter(models.public_filter(window, prefix="state__task__")) \
            .filter(task_id__in=models.public_task_ids(window)) \
            .select_related("state__task__species").order_by("-qual_index", "-time_stamp", "-pk")
        own = groups_own(state)
        if own & requested:
            mine = [r for r in rows if r.state_id in own]
            row = mine[0] if mine else None
        else:
            row = rows.first()
        if row is None or row.pk in exported:
            continue
        exported.add(row.pk)
        h = Hyperpolarizability(row, window, state)
        params = h.parameters()
        if not params:
            continue
        if not getattr(state, "Parameters", None):
            state.Parameters = []
        state.Parameters.extend(params)
        out.append(h)
    return out
