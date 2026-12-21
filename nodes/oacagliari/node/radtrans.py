# -*- coding: utf-8 -*-
#
# IR fundamentals as XSAMS RadiativeTransitions (December 2026).
#
# Each IR-active normal mode of an exported state gives one transition from
# that state (the vibrational ground level of the electronic state) to the
# level with one quantum in the mode, in the double harmonic approximation:
# harmonic wavenumber, unscaled (as in the NormalMode elements), and the
# Einstein A coefficient from the harmonic IR intensity. The upper level is
# not exported as a state: XSAMS allows a transition with its lower state and
# species only, and the comment names the normal mode.
#
# This module only builds the list given to the generator as RadTrans: the
# other elements of the document (states, normal modes, cross sections) are
# not touched.

# Einstein A of a fundamental from its integrated IR intensity:
# A = 8 pi c nu^2 I / N_A, with nu in 1/cm and I in km/mol, gives
# A [1/s] = 1.2512e-7 nu^2 I
A_PER_NU2_INTENSITY = 1.2512e-7

# measured on the documents of the node, like the constants of queryfunc
MB_PER_TRANSITION = 0.0009


def is_fundamental(frequency, intensity):
    """A transition is exported for the real modes with an IR intensity:
    no imaginary (negative) frequencies, no IR-inactive modes."""
    try:
        return float(frequency) > 0 and float(intensity) > 0
    except (TypeError, ValueError):
        return False


class IRFundamental(object):
    """Plain in-memory container read by the XsamsRadTrans generator."""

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
    """The IR fundamentals of a list of tabulated vibrations."""
    return [IRFundamental(m, state_id, species_id, method, refs, node_id)
            for m in modes if is_fundamental(m.frequency, m.ir_intensity)]


def count_fundamentals(modes):
    """Number of IR fundamentals of a queryset of tabulated vibrations (HEAD)."""
    return modes.filter(frequency__gt=0, ir_intensity__gt=0).count()
