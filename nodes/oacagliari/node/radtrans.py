# -*- coding: utf-8 -*-
"""IR fundamentals as XSAMS RadiativeTransitions (December 2026).

Each IR-active normal mode of an exported state gives one transition from
that state (the vibrational ground level of the electronic state) to the
level with one quantum in the mode, in the double harmonic approximation:
harmonic wavenumber in 1/cm, unscaled (as in the NormalMode elements), and
the Einstein A coefficient (1/s) from the harmonic IR intensity (km/mol). The
upper level is not exported as a state: XSAMS allows a transition with its
lower state and species only, and the comment names the normal mode.

This module only builds the list given to the generator as ``RadTrans``: the
other elements of the document (states, normal modes, cross sections) are
not touched.
"""

# Einstein A of a fundamental from its integrated IR intensity:
# A = 8 pi c nu^2 I / N_A, with nu in 1/cm and I in km/mol, gives
# A [1/s] = 1.2512e-7 nu^2 I
A_PER_NU2_INTENSITY = 1.2512e-7

# measured on the documents of the node, like the constants of queryfunc
MB_PER_TRANSITION = 0.0009


def is_fundamental(frequency, intensity):
    """Whether a normal mode gives an exported IR fundamental.

    Only the real modes with an IR intensity: no imaginary frequencies
    (stored as negative numbers), no IR-inactive modes.

    Args:
        frequency: harmonic wavenumber, cm-1.
        intensity: IR intensity, km/mol.

    Returns:
        bool: True if both are positive numbers.
    """
    try:
        return float(frequency) > 0 and float(intensity) > 0
    except (TypeError, ValueError):
        return False


class IRFundamental(object):
    """One IR fundamental: the ``RadTran`` object read by the XsamsRadTrans generator.

    Plain in-memory container; the attributes are those named in
    ``dictionaries.RETURNABLES`` (``RadTrans*``).

    Args:
        mode: a :class:`~.node.models.TabulatedVibrations` row (frequency in
            cm-1, IR intensity in km/mol).
        state_id: id of the exported lower state.
        species_id: id of the molecular species.
        method: id of the Method (the task of the frequency analysis).
        refs: list of bibliography ids of the vibrational analysis.
        node_id: the NodeID, for the name of the normal mode in the comment.

    Attributes:
        id: the id of the normal mode (same number as its NormalMode id).
        wavenumber (str): harmonic wavenumber, 1/cm, unscaled.
        einstein_a (str): Einstein A coefficient, 1/s, from
            :data:`A_PER_NU2_INTENSITY`.
        intensity (str): idealised (harmonic) intensity, km/mol.
        comment (str): names the normal mode and the approximation.
    """

    def __init__(self, mode, state_id, species_id, method, refs, node_id):
        frequency = float(mode.frequency)
        intensity = float(mode.ir_intensity)
        self.id = mode.pk  # the same number as the NormalMode id
        self.wavenumber = repr(frequency)
        self.einstein_a = '%.5e' % (A_PER_NU2_INTENSITY * frequency ** 2 * intensity)
        self.intensity = repr(intensity)
        self.lower_state = state_id
        self.species = species_id
        self.method = method
        self.refs = refs
        symmetry = (' (%s)' % mode.sym_type) if mode.sym_type else ''
        self.comment = (
            'IR fundamental of normal mode V%s-%s%s (upper level, one quantum in the mode, not '
            'exported as a state); double harmonic approximation, unscaled wavenumber nu, '
            'A = 1.2512e-7 nu^2 I with I the idealised intensity.' % (node_id, mode.pk, symmetry))


def fundamentals(modes, state_id, species_id, method, refs, node_id):
    """The IR fundamentals of a list of tabulated vibrations.

    Args:
        modes: iterable of :class:`~.node.models.TabulatedVibrations`.
        state_id, species_id, method, refs, node_id: as for
            :class:`IRFundamental`.

    Returns:
        list: an :class:`IRFundamental` for each mode accepted by
        :func:`is_fundamental`.
    """
    return [IRFundamental(m, state_id, species_id, method, refs, node_id)
            for m in modes if is_fundamental(m.frequency, m.ir_intensity)]


def count_fundamentals(modes):
    """Number of IR fundamentals of a queryset of tabulated vibrations.

    Used for HEAD requests: the same rule as :func:`is_fundamental`, counted
    in the database without reading the rows.
    """
    return modes.filter(frequency__gt=0, ir_intensity__gt=0).count()
