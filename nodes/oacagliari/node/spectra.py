# -*- coding: utf-8 -*-
"""Photoabsorption spectra in the XSAMS output (December 2026).

A spectrum gives an AbsorptionCrossSection (Processes/Radiative) and, in the
Parameters of its state, the polarizability averaged over the orientations:
the static value and the complex dynamic one (MatrixData, a row per energy).

Which spectra. A state can have several: "joined" ones (without absorbing
boundaries at low energy, with a CAP above the ionisation energy) and the
"raw" ones of each set of propagations. Same rule as for the repetitions of a
state (queryfunc.select_repetitions): a query gets only the recommended
spectrum, with a comment listing the others; a query naming a state with
MoleculeStateID gets all the spectra of that state, with the full tensors.

The recommended spectrum is looked for among all the repetitions of the state,
because the two sets of propagations of a joined spectrum are two
calculations, so two states, and the repetition exported is not always the one
the joined spectrum is attached to. Order: joined before raw; among the
joined ones, quality index, then the most recent (as on the pages of
qchitool); among the raw ones, without CAP first, then the same.

Only public data: a joined spectrum is returned only if both its calculations
are public, and spectra that are not public are not mentioned in the comments
either.

Units. The database stores photon energies in eV, the orientation-averaged
cross section in square angstrom and the polarizability in cubic angstrom;
the output gives the cross section in Mb (1 A^2 = 100 Mb, :data:`MB_PER_A2`)
and the polarizability in atomic units (bohr^3, :data:`AU_PER_A3`). Energies
stay in eV.
"""
import json

from . import models
from . import principal_frame

MB_PER_A2 = 100.0
BOHR_A = 0.529177210903            # CODATA 2018, as qchitool/tools/constants.py
AU_PER_A3 = 1.0 / BOHR_A ** 3
TD_RUNS_TAG = "TD runs: "          # qchitool/parser/octopus/tdruns.py
# checked on the stored data: sigma = (4 pi omega / c) Im(alpha)
SIGN = " The imaginary part is positive for absorption: cross section = (4 pi omega / c) Im(alpha)."
# size in the output (MB) of a cross section with its mean (and static)
# polarizability: 0.09-0.17 MB measured in December 2026
MB_PER_SPECTRUM = 0.15
MB_PER_TENSOR = 0.6                # the complex tensors of a spectrum (measured 0.6 MB)


def number(value, factor=1.0):
    """Text of a number for an XSAMS list.

    Args:
        value: the stored value.
        factor: unit conversion factor applied first.

    Returns:
        str: ``value * factor`` with 8 significant digits.
    """
    return "%.8g" % (value * factor)


class Spectrum(object):
    """One spectrum: the ``RadCros`` object of the generator.

    The tables are read from the database only when they are written (not
    for a HEAD request).

    Args:
        analysis: a :class:`~.node.models.CrossSectionAnalyses` ("raw"
            spectrum of one set of propagations) or a
            :class:`~.node.models.JoinedCrossSectionAnalyses`.
        window: the :class:`~.node.models.TimeWindow` of the query.

    Attributes:
        key (str): ``raw<pk>`` or ``joined<pk>``; also the ``id`` and, with
            the prefix ``spectrum-``, the id of its Method.
        own_state_id: the stored state the spectrum was computed for.
        state_id: the exported state it is given for (set by :func:`attach`;
            another repetition of the same result if the own state is not
            exported).
        cap (bool): the propagations used a complex absorbing potential.
        kind (str): "joined spectrum" or a description of the run set.
        comment (str), recommended (bool), tensor (bool): set by
            :func:`attach`.
    """

    def __init__(self, analysis, window):
        self.analysis = analysis
        self.window = window
        self.joined = isinstance(analysis, models.JoinedCrossSectionAnalyses)
        self.key = "%s%d" % ("joined" if self.joined else "raw", analysis.pk)
        self.id = self.key
        self.method = "spectrum-" + self.key
        self.own_state_id = analysis.state_id
        self.state_id = analysis.state_id      # the exported state it is given for
        self.species_id = None
        self.refs = []
        self.comment = ""
        self._rows = None
        self._frame = False
        td = {}
        for line in ("" if self.joined else analysis.spectrum_settings or "").splitlines():
            if line.startswith(TD_RUNS_TAG):
                try:
                    td = json.loads(line[len(TD_RUNS_TAG):])
                except ValueError:
                    pass
        self.cap = bool(td.get("cap"))
        if self.joined:
            self.kind = "joined spectrum"
        elif td:
            self.kind = "single run set %s absorbing boundaries" % ("with" if self.cap else "without")
        else:
            self.kind = "single run set"
        self.description = ("Photoabsorption cross section averaged over the orientations, "
                            "from real-time TDDFT (%s)" % self.kind)

    def rank(self):
        """Sort key: the recommended spectrum first."""
        a = self.analysis
        return (not self.joined, self.cap, -(a.qual_index or 0),
                -(a.time_stamp.timestamp() if a.time_stamp else 0), -a.pk)

    def label(self):
        """Short name of the spectrum for the comments."""
        return "%s %s (MoleculeStateID %d)" % (self.kind, self.key, self.own_state_id)

    def raw_analysis(self):
        """The raw analysis whose references are those of the spectrum."""
        return self.analysis.source if self.joined else self.analysis

    def settings(self):
        """Text for the Method: how the spectrum was made."""
        a = self.analysis
        if not self.joined:
            return "photoabsorption spectrum: %s\n%s\n" % (self.kind, a.spectrum_settings)
        text = "photoabsorption spectrum: joined from two run sets. %s\n" % a.method
        for name, value, unit in (("ionisation energy used", a.ip, "eV"), ("join from", a.join_from, "eV"),
                                  ("join to", a.join_to, "eV"), ("smoothing of the CAP part, FWHM", a.cap_fwhm, "eV")):
            if value is not None:
                text += "%s: %.6g %s\n" % (name, value, unit)
        text += "run set without CAP: %s\n" % a.source.spectrum_settings
        if a.source_cap is not None:
            text += "run set with CAP: %s\n" % a.source_cap.spectrum_settings
        return text

    def _query(self):
        if self.joined:
            return models.JoinedCrossSections.objects.filter(joined=self.analysis)
        return models.TabulatedCrossSections.objects.filter(crosssectionanalyses=self.analysis)

    def _in_window(self, queryset, key):
        """Rows active in the window, one for each `key`. The tables have no
        insertion time: of a value and its correction, the one that expired
        first is the one that was active at the beginning of the window."""
        rows = {}
        for r in models.active(queryset, self.window).order_by("pk"):
            old = rows.get(getattr(r, key))
            if old is None or (r.time_exp is not None and (old.time_exp is None or r.time_exp < old.time_exp)):
                rows[getattr(r, key)] = r
        return rows

    def rows(self):
        """Rows of the table active in the window, sorted by energy (read once)."""
        if self._rows is None:
            rows = self._in_window(self._query().only(
                "number", "energy", "avg_abs_coef", "re_alpha", "im_alpha", "time_exp"), "number")
            self._rows = sorted((r for r in rows.values() if r.energy is not None), key=lambda r: r.energy)
        return self._rows

    def frame(self):
        """Principal-axis frame of the geometry of the calculation (the
        geometry of the state the spectrum was computed for), or None."""
        if self._frame is False:
            geometry = models.geometry_of(self.analysis.state.task, self.window)
            self._frame = principal_frame.frame_of_cml(geometry.geometry) \
                if geometry is not None and geometry.geometry else None
        return self._frame

    def energies(self):
        """Photon energies of the cross section, eV, as text."""
        return [number(r.energy) for r in self._sigma_rows()]

    def sigma(self):
        """Orientation-averaged photoabsorption cross section, Mb, as text."""
        return [number(r.avg_abs_coef, MB_PER_A2) for r in self._sigma_rows()]

    def _sigma_rows(self):
        """Rows that have a cross section."""
        return [r for r in self.rows() if r.avg_abs_coef is not None]

    def alpha_rows(self):
        """Rows that have both parts of the mean polarizability (A^3)."""
        return [r for r in self.rows() if r.re_alpha is not None and r.im_alpha is not None]

    def tensors(self):
        """The complex polarizability tensors, one per photon energy.

        Returns:
            list: ``(energy, components)`` sorted by energy (eV), with the 18
            components in the order of ``models.TENSOR_COMPONENTS``
            (``re_xx`` ... ``im_zz``), in A^3 as stored; rows with a missing
            component are left out.
        """
        c = models.TENSOR_COMPONENTS
        if self.joined:
            rows = self._in_window(self._query().only("number", "energy", "time_exp", *c), "number")
            pairs = [(r.energy, r) for r in rows.values()]
        else:
            by_row = self._in_window(models.TabulatedPolarizabilities.objects.filter(
                tabulatedcrosssections__crosssectionanalyses=self.analysis), "tabulatedcrosssections_id")
            pairs = [(r.energy, by_row[r.pk]) for r in self.rows() if r.pk in by_row]
        result = [(e, [getattr(t, name) for name in c]) for e, t in pairs if e is not None]
        return sorted((p for p in result if None not in p[1]), key=lambda p: p[0])


class Parameter(object):
    """A Parameters element of a state, from a spectrum.

    Base class of the three kinds of polarizability exported as parameters
    of the state; the methods are those named in ``dictionaries.RETURNABLES``
    (``MoleculeStateParameter*``).
    """
    columns = []

    def __init__(self, spectrum):
        self.spectrum = spectrum
        self.method = spectrum.method
        self.refs = spectrum.refs

    @property
    def comment(self):
        """The description of the parameter and the spectrum it comes from."""
        return self.text + " From the %s %s%s." % (
            self.spectrum.kind, self.spectrum.key, " (recommended)" if self.spectrum.recommended else "")

    def value(self):
        """Scalar value (ValueData), or None for a matrix."""
        return None

    def table(self):
        """List of ``(row label, values)``; empty for a scalar."""
        return []

    def matrix(self):
        """All the values of the table, row by row."""
        return [v for _, values in self.table() for v in values]

    def rows(self):
        """Row labels of the matrix: the photon energies, eV."""
        return [e for e, _ in self.table()]

    def nrows(self):
        """Number of rows of the matrix."""
        return len(self.table())

    def ncols(self):
        """Number of columns of the matrix."""
        return len(self.columns)


class StaticPolarizability(Parameter):
    """Static mean polarizability Tr(alpha)/3, bohr^3, from the zero-energy row."""
    name = "static polarizability, average over the orientations"
    text = "Static (zero frequency) electronic polarizability Tr(alpha)/3, in atomic units (bohr^3)."

    def value(self):
        """The real part at zero photon energy, bohr^3, or None if there is no such row."""
        rows = self.spectrum.alpha_rows()
        return number(rows[0].re_alpha, AU_PER_A3) if rows and rows[0].energy == 0 else None


class MeanPolarizability(Parameter):
    """Complex dynamic mean polarizability Tr(alpha)/3, bohr^3: a row per photon energy."""
    name = "dynamic polarizability, average over the orientations"
    text = ("Complex dynamic electronic polarizability Tr(alpha)/3, in atomic units (bohr^3). A row for each "
            "photon energy; RowRefs are the energies in eV, ColRefs the real and the imaginary part." + SIGN)
    columns = ["re_alpha", "im_alpha"]
    _table = None

    def table(self):
        """Rows ``(energy, (re, im))``, as text, computed once."""
        if self._table is None:
            self._table = [(number(r.energy), (number(r.re_alpha, AU_PER_A3), number(r.im_alpha, AU_PER_A3)))
                           for r in self.spectrum.alpha_rows()]
        return self._table


class TensorPolarizability(Parameter):
    """Complex dynamic polarizability tensor, bohr^3: 18 columns per photon energy.

    Exported only for the states named in the query with MoleculeStateID.
    """
    name = "dynamic polarizability tensor"
    text = ("Complex dynamic electronic polarizability tensor alpha_ij, in atomic units (bohr^3), in the "
            "principal-axis frame of the geometry of the calculation, as the MoleculeStructure: origin at the "
            "centre of mass, x, y, z along the principal axes of inertia a, b, c (I_a <= I_b <= I_c). A row for each "
            "photon energy; RowRefs are the energies in eV, ColRefs the real (re_ij) and imaginary (im_ij) "
            "parts: i direction of the field, j direction of the induced dipole." + SIGN)
    columns = models.TENSOR_COMPONENTS
    _table = None

    def table(self):
        """Rows ``(energy, [18 components])``, as text, computed once."""
        if self._table is None:
            frame = self.spectrum.frame()
            self._table = [(number(e), [number(v, AU_PER_A3) for v in rotated(values, frame)])
                           for e, values in self.spectrum.tensors()]
        return self._table


def rotated(values, frame):
    """The 18 components (``models.TENSOR_COMPONENTS``) of a complex tensor
    stored in the frame of the code, in the principal-axis frame (as they
    are without the frame). Real and imaginary parts rotate separately."""
    if frame is None:
        return values
    out = []
    for part in (values[:9], values[9:]):
        t = frame.tensor([part[0:3], part[3:6], part[6:9]])
        out.extend(t[0] + t[1] + t[2])
    return out


def spectra_of(state_ids, window):
    """All the spectra of the given states, public and active in the window.

    Args:
        state_ids: ids of stored :class:`~.node.models.ElectronicStates`.
        window: the :class:`~.node.models.TimeWindow` of the query.

    Returns:
        list: :class:`Spectrum` objects, the recommended first
        (:meth:`Spectrum.rank`).
    """
    public = lambda prefix: models.public_filter(window, prefix=prefix + "state__task__")
    raw = models.active(models.CrossSectionAnalyses.objects.filter(state__in=state_ids), window).filter(public(""))
    joined = models.active(models.JoinedCrossSectionAnalyses.objects.filter(state__in=state_ids), window) \
        .filter(public(""), public("source__")) \
        .filter(models.Q(source_cap__isnull=True) | public("source_cap__")) \
        .select_related("source", "source_cap")
    return sorted((Spectrum(a, window) for a in list(joined) + list(raw)), key=Spectrum.rank)


def attach(states, window, requested):
    """Choose the spectra of the exported states of a species and set their Parameters.

    For each state, the spectra of all its repetitions are candidates. A
    state named in the query gets all the spectra of its own stored states,
    with the full tensors; any other state gets only the recommended
    spectrum. Each spectrum gets its comment (recommended or not, the
    others not exported) and is exported once.

    Args:
        states: the exported :class:`~.node.models.ElectronicStates` of one
            species, after ``queryfunc.select_repetitions`` (which sets
            ``repetition_ids``).
        window: the :class:`~.node.models.TimeWindow` of the query.
        requested: set of state ids named with MoleculeStateID.

    Returns:
        list: the :class:`Spectrum` objects to export. The states with
        polarizability data get a ``Parameters`` list.
    """
    groups = {s.state_id: set(getattr(s, "repetition_ids", ())) | {s.state_id} for s in states}
    everything = spectra_of(set().union(*groups.values()) if groups else set(), window)
    exported = {}
    # the states named in the query first: a spectrum goes to its own state
    for state in sorted(states, key=lambda s: not (groups_own(s) & requested)):
        own = groups_own(state)
        named = bool(own & requested)
        group = [s for s in everything if s.own_state_id in groups[state.state_id] | own]
        if not group:
            continue
        best = group[0]
        chosen = [s for s in group if s.own_state_id in own] if named else [best]
        state.Parameters = []
        for s in chosen:
            if s.key in exported:
                continue
            exported[s.key] = s
            s.state_id = state.state_id
            s.recommended = s is best
            notes = ["Recommended spectrum of this state." if s is best else
                     "Not the recommended spectrum of this state, which is: %s." % best.label()]
            if s.own_state_id not in own:
                notes.append("Computed for another repetition of this state, MoleculeStateID %d." % s.own_state_id)
            others = [o.label() for o in group if o not in chosen and o is not best]
            if others:
                notes.append("Other spectra, not exported here: %s." % "; ".join(others))
            if not named:
                notes.append("A query with MoleculeStateID = %d returns all the spectra of that state, with the "
                             "full polarizability tensors." % s.own_state_id)
            s.comment = " ".join(notes)
            s.tensor = named
            alpha = models.active(s._query().filter(re_alpha__isnull=False), window)
            if not alpha.exists():
                continue               # only the cross section is known
            if alpha.filter(energy=0).exists():
                state.Parameters.append(StaticPolarizability(s))
            state.Parameters.append(MeanPolarizability(s))
            if named:
                state.Parameters.append(TensorPolarizability(s))
    return list(exported.values())


def groups_own(state):
    """Ids of the stored states merged in an exported state."""
    opt = getattr(state, "merged_optimization", None)
    return {state.state_id} | ({opt.state_id} if opt is not None else set())
