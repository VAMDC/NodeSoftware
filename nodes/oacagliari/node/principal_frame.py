"""Principal-axis frame of a geometry, for the XSAMS output.

The codes write geometries, normal modes and tensors in their own frame
(Gaussian in its "standard orientation", NWChem after its own reorientation,
Octopus in the frame of its input), and the database keeps them as written.
The node exports them in one frame defined by the molecule alone, so that
what it returns does not depend on the code that computed it. The frame is
the one of qchitool/tools/eckart.py (pages and exports of qchitool): the
conventions here must stay the same as there.

- origin at the centre of mass (masses of the most abundant isotope of each
  element, :data:`MASSES`, from Open Babel as in qchitool);
- axes a, b, c along the principal axes of inertia, I_a <= I_b <= I_c (the
  axes of the rotational constants A >= B >= C); for the equilibrium
  geometry this is the Eckart frame of the normal modes. They are exported
  as the x, y, z of the XSAMS and CML output;
- signs: the largest component of each axis on the code axes is positive;
  then c is reversed if needed to make the frame right-handed;
- degenerate moments (symmetric and spherical tops, linear molecules), within
  :data:`DEGENERATE` times the largest one: the axes of the degenerate
  subspace are taken as close as possible to the code axes (the code axis
  with the largest projection on the subspace first, then Gram-Schmidt).

qchitool computes the frame with numpy; the node has no numpy, so the 3x3
eigenproblem is solved here by Jacobi rotations, in pure Python. The two give
the same axes to rounding (checked on the 539 geometries of the development
database, December 2026: largest difference 1e-14).

Displacement vectors of the normal modes are also brought to one convention
(:func:`unit_vector`): Gaussian prints Cartesian displacements normalised to
1, NWChem the Cartesian displacements of mass-weighted normal coordinates
(sum of m x^2 equal to 1, in amu^-1/2). The node exports dimensionless
Cartesian displacements normalised to 1 (sum of x^2 over the 3N components).
"""
import math
import re
import xml.etree.ElementTree as ET
from functools import lru_cache

# exact mass (u) of the most abundant isotope, by element symbol: the values of
# Open Babel (OBElementTable::GetExactMass), used by qchitool/tools/eckart.py
MASSES = {
    'H': 1.007825032, 'He': 4.002603254, 'Li': 7.01600455, 'Be': 9.0121822, 'B': 11.0093054,
    'C': 12.0, 'N': 14.003074005, 'O': 15.99491462, 'F': 18.99840322, 'Ne': 19.992440175,
    'Na': 22.989769281, 'Mg': 23.9850417, 'Al': 26.98153863, 'Si': 27.976926532, 'P': 30.97376163,
    'S': 31.972071, 'Cl': 34.96885268, 'Ar': 39.962383123, 'K': 38.96370668, 'Ca': 39.96259098,
    'Sc': 44.9559119, 'Ti': 47.9479463, 'V': 50.9439595, 'Cr': 51.9405075, 'Mn': 54.9380451,
    'Fe': 55.9349375, 'Co': 58.933195, 'Ni': 57.9353429, 'Cu': 62.9295975, 'Zn': 63.929142,
    'Ga': 68.925573, 'Ge': 73.921177, 'As': 74.921596, 'Se': 79.916521, 'Br': 78.918337,
    'Kr': 83.911507, 'Rb': 84.911789, 'Sr': 87.905612, 'Y': 88.905848, 'Zr': 89.904704,
    'Nb': 92.906378, 'Mo': 97.905408, 'Tc': 97.907216, 'Ru': 101.904349, 'Rh': 102.905504,
    'Pd': 105.903486, 'Ag': 106.905097, 'Cd': 113.903358, 'In': 114.903878, 'Sn': 119.902194,
    'Sb': 120.903815, 'Te': 129.906224, 'I': 126.904473, 'Xe': 131.904153, 'Cs': 132.905451,
    'Ba': 137.905247, 'La': 138.906353, 'Ce': 139.905438, 'Pr': 140.907652, 'Nd': 141.907723,
    'Pm': 144.912749, 'Sm': 151.919732, 'Eu': 152.92123, 'Gd': 157.924103, 'Tb': 158.925346,
    'Dy': 163.929174, 'Ho': 164.930322, 'Er': 165.930293, 'Tm': 168.934213, 'Yb': 173.938862,
    'Lu': 174.940771, 'Hf': 179.94655, 'Ta': 180.947995, 'W': 183.950931, 'Re': 186.955753,
    'Os': 191.96148, 'Ir': 192.962926, 'Pt': 194.964791, 'Au': 196.966568, 'Hg': 201.970643,
    'Tl': 204.974427, 'Pb': 207.976652, 'Bi': 208.980398, 'Po': 208.98243, 'At': 209.987148,
    'Rn': 222.017577, 'Fr': 223.019735, 'Ra': 226.025409, 'Ac': 227.027752, 'Th': 232.038055,
    'Pa': 231.035884, 'U': 238.050788, 'Np': 237.048173, 'Pu': 244.064204, 'Am': 243.061381,
    'Cm': 247.070354, 'Bk': 247.070307, 'Cf': 251.079587, 'Es': 252.08298, 'Fm': 257.095105,
    'Md': 258.098431, 'No': 259.10103, 'Lr': 262.10963, 'Rf': 261.10877, 'Db': 262.11408,
    'Sg': 263.11832, 'Bh': 264.1246, 'Hs': 265.13009, 'Mt': 268.13873, 'Ds': 281.162061,
    'Rg': 280.164473, 'Cn': 285.174105, 'Nh': 284.17808, 'Fl': 289.187279, 'Mc': 288.192492,
    'Lv': 292.199786, 'Ts': 292.20755, 'Og': 293.21467,
}
# Open Babel reads D and T as hydrogen, with the mass of 1H
MASSES["D"] = MASSES["T"] = MASSES["H"]
DEGENERATE = 1e-4

_COORDS = re.compile(r'(<atom\b[^>]*?\bx3=")([^"]*)("[^>]*?\by3=")([^"]*)("[^>]*?\bz3=")([^"]*)(")')


def atoms_from_cml(cml):
    """The atoms of a CML geometry, ``[(element, x, y, z), ...]`` (angstrom)."""
    atoms = []
    for a in ET.fromstring(cml.strip().encode("utf-8")).iter():
        if a.tag.rsplit("}", 1)[-1] == "atom" and "x3" in a.attrib:
            atoms.append((a.attrib["elementType"], float(a.attrib["x3"]), float(a.attrib["y3"]),
                          float(a.attrib["z3"])))
    return atoms


def _dot(u, v):
    return sum(a * b for a, b in zip(u, v))


def _norm(v):
    return math.sqrt(_dot(v, v))


def symmetric_eigen(matrix):
    """Eigenvalues (ascending) and eigenvectors of a symmetric 3x3 matrix.

    Cyclic Jacobi rotations, to machine precision.

    Returns:
        tuple: ``(values, vectors)``, ``vectors[k]`` the unit eigenvector of
        ``values[k]``.
    """
    a = [list(map(float, row)) for row in matrix]
    v = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    for _ in range(100):
        off = sum(a[i][j] ** 2 for i in range(3) for j in range(3) if i != j)
        if off <= 1e-30 * max(1e-300, sum(a[i][i] ** 2 for i in range(3))):
            break
        for p in range(2):
            for q in range(p + 1, 3):
                if a[p][q] == 0.0:
                    continue
                theta = (a[q][q] - a[p][p]) / (2.0 * a[p][q])
                t = (1.0 if theta >= 0 else -1.0) / (abs(theta) + math.sqrt(theta * theta + 1.0))
                c = 1.0 / math.sqrt(t * t + 1.0)
                s = t * c
                for k in range(3):
                    akp, akq = a[k][p], a[k][q]
                    a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
                for k in range(3):
                    apk, aqk = a[p][k], a[q][k]
                    a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
                for k in range(3):
                    vkp, vkq = v[k][p], v[k][q]
                    v[k][p], v[k][q] = c * vkp - s * vkq, s * vkp + c * vkq
    order = sorted(range(3), key=lambda k: a[k][k])
    return [a[k][k] for k in order], [[v[i][k] for i in range(3)] for k in order]


def principal_axes(masses, coords, degenerate=DEGENERATE):
    """Centre of mass, moments (I_a <= I_b <= I_c) and axes of a geometry.

    Args:
        masses: one mass per atom.
        coords: ``[(x, y, z), ...]`` in the code frame.

    Returns:
        tuple: ``(com, moments, axes)``; ``axes`` the rows a, b, c in the code
        frame, with the conventions of the module docstring.
    """
    total = sum(masses)
    com = [sum(m * c[k] for m, c in zip(masses, coords)) / total for k in range(3)]
    y = [[c[k] - com[k] for k in range(3)] for c in coords]
    r2 = sum(m * _dot(p, p) for m, p in zip(masses, y))
    inertia = [[(r2 if i == j else 0.0) - sum(m * p[i] * p[j] for m, p in zip(masses, y))
                for j in range(3)] for i in range(3)]
    moments, vectors = symmetric_eigen(inertia)
    scale = max(abs(moments[-1]), 1e-30)
    axes = [list(vec) for vec in vectors]
    i = 0
    while i < 3:
        j = i + 1
        while j < 3 and moments[j] - moments[i] <= degenerate * scale:
            j += 1
        if j - i > 1:
            # degenerate subspace: axes as close as possible to the code axes;
            # column k of the projector is the projection of the code axis k
            basis = vectors[i:j]
            projector = [[sum(b[r] * b[k] for b in basis) for k in range(3)] for r in range(3)]
            columns = [[projector[r][k] for r in range(3)] for k in range(3)]
            norms = [round(_norm(col), 6) for col in columns]
            order = sorted(range(3), key=lambda k: (-norms[k], k))
            chosen = []
            for k in order:
                w = list(columns[k])
                for u in chosen:
                    d = _dot(u, w)
                    w = [w[r] - d * u[r] for r in range(3)]
                n = _norm(w)
                if n > 1e-8:
                    chosen.append([x / n for x in w])
                if len(chosen) == j - i:
                    break
            axes[i:j] = chosen
        i = j
    for k in range(3):
        big = max(range(3), key=lambda r: (abs(axes[k][r]), -r))
        if axes[k][big] < 0:
            axes[k] = [-x for x in axes[k]]
    a, b, c = axes
    det = (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
           + a[2] * (b[0] * c[1] - b[1] * c[0]))
    if det < 0:
        axes[2] = [-x for x in axes[2]]
    return com, moments, axes


class Frame:
    """Principal-axis frame of one geometry (see the module docstring).

    Args:
        atoms: ``[(element, x, y, z), ...]``, angstrom, code frame.
    """

    def __init__(self, atoms):
        self.elements = [a[0] for a in atoms]
        self.coords = [tuple(float(x) for x in a[1:4]) for a in atoms]
        masses = [MASSES.get(e, 0.0) for e in self.elements]
        self.origin, self.moments, self.axes = principal_axes(masses, self.coords)

    def vector(self, v):
        """One vector (a quantity that does not depend on the origin) in the frame."""
        return [_dot(axis, v) for axis in self.axes]

    def points(self, coords):
        """Positions (angstrom, code frame) in the frame."""
        return [self.vector([c[k] - self.origin[k] for k in range(3)]) for c in coords]

    def displacements(self, v):
        """3N Cartesian displacements (atom by atom) in the frame."""
        out = []
        for n in range(0, len(v), 3):
            out.extend(self.vector(v[n:n + 3]))
        return out

    def tensor(self, t):
        """A 3x3 tensor (rows of the code frame) in the frame: R t R^T."""
        rt = [[sum(self.axes[i][k] * t[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        return [[sum(rt[i][k] * self.axes[j][k] for k in range(3)) for j in range(3)] for i in range(3)]

    def cml(self, cml):
        """The CML text with the coordinates in the frame; the rest of the text is unchanged."""
        new = iter(self.points(self.coords))

        def sub(m):
            x, y, z = next(new)
            return "%s%.6f%s%.6f%s%.6f%s" % (m.group(1), x, m.group(3), y, m.group(5), z, m.group(7))
        return _COORDS.sub(sub, cml)


@lru_cache(maxsize=256)
def frame_of_cml(cml):
    """Frame of a CML geometry text; None when it has no atoms or cannot be read.

    Cached: a state's geometry is used for its structure and for its modes.
    """
    try:
        atoms = atoms_from_cml(cml) if cml else []
    except (ET.ParseError, ValueError, KeyError):
        return None
    return Frame(atoms) if atoms else None


def fixed(x, digits=5):
    """A number as text with ``digits`` decimals, without "-0.000..."."""
    text = "%.*f" % (digits, x)
    return text[1:] if text.startswith("-") and not text.strip("-0.") else text


def unit_vector(values):
    """The 3N displacements normalised to 1 (sum of the squares), as floats.

    A null vector is returned as it is.
    """
    values = [float(x) for x in values]
    n = _norm(values)
    return [x / n for x in values] if n > 0 else values

