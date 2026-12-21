"""Models of the node: the qchitool database, read only, and the objects of the XSAMS output.

The node and qchitool are two Django projects on the same MariaDB database.
The tables are created and written by qchitool (its migrations); the models
here describe the subset the node needs, with the same ``db_table`` names,
and must follow the schema when qchitool changes it. The node never writes.

The module has three parts:

* validity in time and publication: :class:`TimeWindow`,
  :func:`active_filter`, :func:`active`, :func:`public_filter`,
  :class:`TaskPublications`. Rows are never deleted: a wrong or replaced row
  gets an expiry time ``time_exp``, and a query sees the rows active in its
  window (now, or the AsOfDate of the query). Only tasks public in the window
  are exported (access model).
* plain in-memory objects read by the XSAMS generator through
  ``dictionaries.RETURNABLES``: :class:`Method`, :class:`BibRef` and
  :class:`Author` (Sources), :class:`NormalMode`,
  :class:`MoleculeStructure`, :class:`ZeroPointMolecularStateClass`.
* the Django models of the tables. The main chain is
  :class:`MolecularSpecies` <- :class:`Tasks` (-> :class:`Calculations`,
  :class:`TasksClasses`, :class:`TheoryLevelsTasks`) <-
  :class:`ElectronicStates` <- :class:`VibrationalAnalysesHarmonic` <-
  :class:`TabulatedVibrations`; a task has one :class:`Geometries` row; the
  photoabsorption spectra hang from the states
  (:class:`CrossSectionAnalyses`, :class:`JoinedCrossSectionAnalyses`).

Units as stored: total energies in hartree, geometries in CML with
coordinates in angstrom, harmonic frequencies in cm-1, IR intensities in
km/mol, photon energies in eV, cross sections in A^2, polarizabilities in
A^3.

Models not listed above (dipole moments, ionisation energies, rotational
constants, anharmonic analyses, resonances...) are mapped but not exported
by the node.
"""

import ast  # literal_eval: stored values are data, never code
from django.db import models
from django.db.models import Q
from django.utils import timezone
from decimal import *
from . import commonfunctions as cf
from hashlib import md5
import re

from . import dictionaries

from vamdctap.bibtextools import *
from vamdctap.generators import makeSourceRefs
import os
if os.getenv('ENV_USER_TZ', None):
    TIME_ZONE = os.getenv('ENV_USER_TZ') # changed to UTC

class ZeroPointMolecularStateClass():
    """The dissociation limit of a species, exported as an extra MolecularState.

    Its energy is zero: the energies of the other states of the species
    refer to it (StateEnergy energyOrigin), i.e. they are total energies
    with zero at infinite separation of nuclei and electrons.

    Args:
        molecularspeciesID: the id of the species; the state id is
            ``"Z<id>"``, which cannot collide with the numeric ids of the
            stored states.
    """
    #object used for dissociation limit of ElectronicStates
    def __init__(self, molecularspeciesID):
        #There are only one dissociation limit ElectronicStates for each MolecularSpecies
        #used the prefix Z to avoid collision with other ID  
        self.state_id = "Z" + str(molecularspeciesID)
        self.total_energy = 0
        self.description = "Dissociation limit"
        self.stateauxillary = 1

#------------------------------------------------------------
# Validity of the data in time
#
# Data are never deleted from the database. Wrong data are marked as
# expired (time_exp), whether they are replaced by new data or not. A query
# must return only the data that are active at the time of the query, unless
# it asks with AsOfDate for the data that were active at a past instant (or
# in a past period): this is what makes old queries reproducible, as required
# by VAMDC. All times are stored in UTC.
#------------------------------------------------------------

class TimeWindow(object):
    """Period [start, end] for which data are requested.

    A row is active in the window if it had been inserted by the end of the
    window (time_stamp <= end) and had not expired before its start
    (time_exp is null or time_exp >= start). start == end is a snapshot at
    that instant; the default is a snapshot at the current instant.
    """
    def __init__(self, start=None, end=None):
        self.end = end or timezone.now()
        self.start = start or self.end
        self.memo = {}  # see once()

    def is_snapshot(self):
        """Whether the window is a single instant (start == end)."""
        return self.start == self.end

    def once(self, key, compute):
        """Memoize a value for the lifetime of the window.

        ``compute()`` at the first call with this key, then the same result:
        for what a query needs again and again (the references of a
        functional, the geometry of a task...). A window lives as long as the
        query it belongs to.

        Args:
            key: any hashable key.
            compute: callable without arguments.
        """
        if key not in self.memo:
            self.memo[key] = compute()
        return self.memo[key]


def active_filter(model, window, prefix=""):
    """Q object selecting the rows of a model active in a window.

    A row is active if ``time_stamp <= window.end`` and
    (``time_exp`` is null or ``time_exp >= window.start``). Only the
    time_stamp/time_exp columns that the model actually has are used. A null
    time_stamp (legacy rows) counts as "always present".

    Args:
        model: the Django model whose columns are tested.
        window: a :class:`TimeWindow`.
        prefix: lookup prefix to filter on a related model (``"task__"``,
            ...), the model being the related one.

    Returns:
        django.db.models.Q
    """
    names = {f.name for f in model._meta.concrete_fields}
    q = Q()
    if "time_stamp" in names:
        q &= Q(**{prefix + "time_stamp__isnull": True}) | Q(**{prefix + "time_stamp__lte": window.end})
    if "time_exp" in names:
        q &= Q(**{prefix + "time_exp__isnull": True}) | Q(**{prefix + "time_exp__gte": window.start})
    return q


# Publication (access model, qchitool ACCESS-MODEL-SPEC.md, Dec 2026): only
# public tasks (and what derives from them) are returned. A task is public in
# the periods of its task_publications rows; with AsOfDate the answer uses the
# periods of that date, so a past answer is reproduced whatever was published
# or withdrawn later.
class TaskPublications(models.Model):
    """A period in which a task is public (table ``task_publications``).

    ``public_to`` null means public until further notice. Withdrawing a task
    closes its period; publishing it again adds a new row. A task with no
    period covering the window is private and is not exported.
    """
    publication_id = models.AutoField(primary_key=True)
    task = models.ForeignKey('Tasks', on_delete=models.DO_NOTHING, related_name='publications')
    public_from = models.DateTimeField()
    public_to = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'task_publications'
        managed = False


def public_task_ids(window):
    """Subquery: ids of the tasks public at some instant of a window.

    Args:
        window: a :class:`TimeWindow`.

    Returns:
        QuerySet: of ``task_id`` values, usable in ``__in`` lookups.
    """
    return (TaskPublications.objects.filter(public_from__lte=window.end)
            .filter(Q(public_to__isnull=True) | Q(public_to__gte=window.start)).values('task_id'))


def public_filter(window, prefix=""):
    """Q selecting the rows whose task is public in a window.

    Args:
        window: a :class:`TimeWindow`.
        prefix: lookup path to the task, e.g. ``"task__"`` or
            ``"state__task__"``; ``""`` for :class:`Tasks` itself.

    Returns:
        django.db.models.Q
    """
    return Q(**{(prefix + 'task_id__in') if prefix else 'pk__in': public_task_ids(window)})


def active(queryset, window=None):
    """Restrict a queryset to the rows active in a window (default: now).

    See :func:`active_filter`.
    """
    return queryset.filter(active_filter(queryset.model, window or TimeWindow()))


def geometry_of(task, window):
    """The geometry of a task active in a window, or None (memoized in the window).

    Returns:
        Geometries or None
    """
    return window.once(('geometry', task.pk), lambda: active(Geometries.objects.filter(task=task), window).first())


def active_bibliographies(through_model, owner_field, owner, window=None):
    """Bibliography entries linked to an object, active in a window.

    Args:
        through_model: the link model, e.g.
            :class:`ElectronicStatesBibliographies`.
        owner_field: the name of its foreign key to the owner, e.g.
            ``"electronicstates"``.
        owner: the owner object (or its pk).
        window: a :class:`TimeWindow` (default: now).

    Returns:
        QuerySet: of :class:`Bibliography`; both the links and the entries
        must be active.
    """
    links = active(through_model.objects.filter(**{owner_field: owner}), window)
    return active(Bibliography.objects.filter(pk__in=links.values("bibliography")), window)


class GenericModelNotExpiredManager(models.Manager):
    """Manager returning only the rows active at the current instant.

    It used to define get_query_set(), the name used by Django <= 1.5, which
    newer Django versions never call: it silently returned expired rows too.
    """
    def get_queryset(self):
        return active(super().get_queryset())

class Author(object):
    """An author of an XSAMS Source (in-memory)."""
    def __init__(self, Name, Address):
        self.Name = Name
        self.Address = Address

    def __str__(self):
        """Human-readable summary of the row."""
        return self.Name

# BibTeX entry type -> XSAMS 1.0 Source Category
BIBTEX_TO_XSAMS_CATEGORY = {
    "article": "journal",
    "book": "book", "inbook": "book", "incollection": "book", "booklet": "book",
    "inproceedings": "proceedings", "proceedings": "proceedings", "conference": "proceedings",
    "phdthesis": "thesis", "mastersthesis": "thesis", "thesis": "thesis",
    "techreport": "report", "manual": "report", "misc": "report", "software": "report",
    "online": "report", "electronic": "report",
    "unpublished": "preprint",
}

def _bare_doi(doi):
    """A DOI without the resolver prefix (XSAMS wants the bare DOI), or None.

    ``https://doi.org/``, ``http://dx.doi.org/`` and ``doi:`` are removed.
    """
    doi = (doi or "").strip()
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi, flags=re.I)
    return doi or None


class BibRef(object):
    """An XSAMS Source, built from a bibliography entry (in-memory).

    The attributes are those named in ``dictionaries.RETURNABLES``
    (``Source*``); optional ones set to None are omitted from the output.
    ``SourceID`` is the id of the :class:`Bibliography` row, written as
    ``B<NodeID>-<id>`` by the generator.
    """
    # simple dummy object to define a Method
    def __init__(self, SourceID, Category, SourceName, Year, Authors, Title,
                 Volume=None, PageBegin=None, PageEnd=None, DOI=None, URI=None, ArticleNumber=None):
        self.SourceID = SourceID
        self.Category = Category
        self.SourceName = SourceName
        self.Year = Year
        self.Authors = Authors
        self.Title = Title
        # optional XSAMS Source elements (None omits them)
        self.Volume = Volume
        self.PageBegin = PageBegin
        self.PageEnd = PageEnd
        self.DOI = DOI
        self.URI = URI
        self.ArticleNumber = ArticleNumber
    def author_list(self):
        """The names of the authors."""
        return [author.Name for author in self.Authors]

class Method(object):
    """An XSAMS Method (in-memory): how a result was computed.

    Args:
        mid: the id of the method; for states and normal modes, the id of
            the task (written ``M<NodeID>-<id>``); for spectra,
            ``spectrum-<key>``.
        description: tuple ``(text, sources)`` as returned by
            :meth:`Tasks.returnmethoddescriptionandbib`, ``sources`` a list
            of :class:`BibRef`.
        Sources: unused (kept for the callers).

    The category is always ``theory``.
    """
    # simple dummy object to define a Method
    def __init__(self, mid, description, Sources):
        self.id = mid
        self.category = 'theory'
        self.description, tmpbib = description
        # all of them, also those already among the Sources of the document: the method
        # must refer to each (whoever collects the Sources skips the repeated ones)
        self.Sources = list(tmpbib)
        self.SourcesRef = [b.SourceID for b in self.Sources]
                    
        
# the stored displacement vectors are the repr of a list of strings,
# "['-0.00', '0.02', ...]": read with a regular expression, ten times faster
# than literal_eval (26000 modes in a "select *")
_QUOTED_STRINGS = re.compile(r"'([^'\\]*)'")


def displacement_list(text):
    """Parse the stored displacement vectors of a normal mode.

    Args:
        text: the ``eigenvectors`` column of :class:`TabulatedVibrations`,
            the repr of a list of strings, ``"['-0.00', '0.02', ...]"``:
            x, y, z of each atom in the order of the atoms of the geometry.

    Returns:
        list: the values as strings, 3 per atom.
    """
    text = text.strip()
    if text.startswith("['") and text.endswith("']") and '"' not in text and "\\" not in text:
        return _QUOTED_STRINGS.findall(text)
    return ast.literal_eval(text)


class NormalMode(object):
    """One XSAMS NormalMode of a state (in-memory).

    Args:
        normalmode_id: the id of the :class:`TabulatedVibrations` row
            (written ``V<NodeID>-<id>``).
        frequency: harmonic wavenumber, cm-1, unscaled; exported as
            ``HarmonicFrequency`` in MHz (x 29979.2458).
        intensity: IR intensity, km/mol.
        sym_type: symmetry label of the mode (pointGroupSymmetry), or "".
        displacementvectors: the stored ``eigenvectors`` text
            (:func:`displacement_list`), or empty.
        electronicstate: id of the exported state.
        elements: atom ids of the geometry (``a1``, ``a2``...), in order:
            the refs of the displacement vectors.
        Methods: id of the Method.
        SourceRefs: list of bibliography ids.

    The displacement vectors are exported as stored, with unit
    "unitless" (``dictionaries.RETURNABLES``): as the code printed them
    (no normalisation by qchitool), in the Cartesian frame of the stored
    geometry of the state, which is the frame of the code (qchitool rotates
    to the principal-axis frame only on its pages and exports).
    """
    # plain in-memory container used to build the XSAMS output (like Method,
    # BibRef, ...): it is not a database table, so it is not a models.Model
    def __init__(self, normalmode_id, frequency, intensity, sym_type, displacementvectors, electronicstate, elements, Methods, SourceRefs): 
        #electronicStateRef 
        self.pointgroupsymmetry = sym_type
        self.normalmodeidtype = normalmode_id #NormalModeIDType, defining unique identifier for this mode, to be referenced
        self.HarmonicFrequency = str(frequency * float('29979.2458'))
        self.frequency = frequency
        self.intensity = intensity
        self.electronicstate = electronicstate
        self.NormalModesMethod = Methods
        self.NormalModesSourceRef = SourceRefs
        if displacementvectors: 
            self.displacementvectors = displacement_list(displacementvectors)
            self.displacementvectorsx = []
            self.displacementvectorsy = []
            self.displacementvectorsz = []
            self.displacementvectorselementref = []
            for index in range(len(elements)): #XXX
                self.displacementvectorselementref.append(elements[index])
                self.displacementvectorsx.append(self.displacementvectors[0 + index * 3 ])
                self.displacementvectorsy.append(self.displacementvectors[1 + index * 3 ])
                self.displacementvectorsz.append(self.displacementvectors[2 + index * 3 ])
        else:
            self.displacementvectors = None
    def returnXML(self, elements, method, RefSource, NodeName):
        """Legacy hand-written XML of the mode; not used (the generator of NodeSoftware writes it)."""

        result = '<NormalMode id="V' + NodeName + "-" + str(self.normalmodeidtype) + '"'
        if self.pointgroupsymmetry:
            result += ' pointGroupSymmetry="' + self.pointgroupsymmetry + '"'
        if method:
            result += ' methodRef="M' + NodeName + "-" + str(method) + '"'
        result += '>\n'
        #result += returnXMLSource(RefSource, NodeName)
        result += '<HarmonicFrequency>\n'
        result += '<Value units="MHz">' + str(self.frequency * float('29979.2458')) + '</Value>\n'
        #result += '<Accuracy>1</Accuracy>\n'
        result += '</HarmonicFrequency>\n'
        result += '<Intensity>\n'
        result += '<Value units="km/mol">' + str(self.intensity) + '</Value>\n'
        result += '</Intensity>\n'
        if self.displacementvectors:
            result += '<DisplacementVectors units="1/cm">\n'
            for index in range(len(elements)): #XXX
                result += '<Vector ref="' + elements[index] + '"'
                result += ' x3="' + self.displacementvectors[0 + index * 3 ] + '"'
                result += ' y3="' + self.displacementvectors[1 + index * 3 ] + '"'
                result += ' z3="' + self.displacementvectors[2 + index * 3 ] + '"/>\n'
            result += '</DisplacementVectors>\n'
            
        result +="</NormalMode>\n"
        return result
        
class MolecularChemicalSpecies():
    """Legacy container of a structure and its normal modes; not used by the node."""
    def __init__(self, moleculestructure, MoleculeStructureMethod, MoleculeStructureSourceRef, normalmodes, NormalModesMethod, NormalModesSourceRef):
        #self.moleculestructure = moleculestructure.replace("<molecule>", '<cml xmlns="http://www.xml-cml.org/schema" xsi:schemaLocation="http://www.xml-cml.org/schema ../../schema.xsd" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">').replace("</molecule>", "</cml>")
        self.moleculestructure = moleculestructure
        self.MoleculeStructureMethod = MoleculeStructureMethod
        #self.normalmodes = returnXMLSource(NormalModesSourceRef, NodeName) + normalmodes
        #self.normalmodes = normalmodes
        #self.NormalModesMethod = NormalModesMethod
        #self.NormalModesSourceRef = NormalModesSourceRef
        self.MoleculeStructureSourceRef = MoleculeStructureSourceRef
        
    def CML(self):
        """The stored CML with the ``cml:`` prefix added (legacy)."""
        return self.moleculestructure.replace("<molecule>", "").replace("</molecule>", "").replace("atom ", "cml:atom ").replace("atomA", "cml:atomA").replace("bond", "cml:bond")

CML_NS = 'http://www.xml-cml.org/schema'


def cml_arrays(geometry):
    """The atomArray and bondArray of a stored CML geometry, as XSAMS wants
    them inside MoleculeStructure: elements in the "cml" namespace (prefix
    declared on the XSAMSData root), without the <molecule> wrapper and the
    XML declaration. Atom ids (a1, a2, ...) are kept: the DisplacementVectors
    of the normal modes refer to them."""
    import xml.etree.ElementTree as ET
    from xml.sax.saxutils import quoteattr
    root = ET.fromstring(geometry.strip().encode('utf-8'))
    local = lambda tag: tag.rsplit('}', 1)[-1]
    out = []
    for array in root.iter():
        if local(array.tag) not in ('atomArray', 'bondArray'):
            continue
        name = local(array.tag)
        out.append('<cml:%s>' % name)
        for item in array:
            attrs = ''.join(' %s=%s' % (k, quoteattr(v)) for k, v in item.attrib.items()
                            if not k.startswith('{'))
            out.append('<cml:%s%s/>' % (local(item.tag), attrs))
        out.append('</cml:%s>' % name)
    return ''.join(out)


class MoleculeStructure(object):
    """In-memory container for one XSAMS MoleculeStructure.

    The geometry of one electronic state (XSAMS allows one
    MoleculeStructure per state, linked by electronicStateRef).

    Args:
        state_id: id of the exported state.
        method: id of the Method (the task).
        source_refs: list of bibliography ids.
        geometry: the stored CML text (coordinates in angstrom).
    """
    def __init__(self, state_id, method, source_refs, geometry):
        self.electronicStateRef = state_id
        self.methodRef = method
        self.SourceRefs = source_refs
        self.geometry = geometry

    def CML(self):
        """The atomArray and bondArray of the geometry (:func:`cml_arrays`)."""
        return cml_arrays(self.geometry)


class Reftype(models.Model):
    """A kind of reference (table ``reftype``)."""
    type_id = models.AutoField(primary_key=True)
    description = models.CharField(max_length = 200,blank=True)
    time_stamp = models.DateTimeField(null=True, blank=True)
    comments = models.TextField(blank=True)
    class Meta:
        db_table = 'reftype'
    def __str__(self):
        """Human-readable summary of the row."""
        if self.description:
            return self.description
        else:
            return "NO DESCRIPTION"
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()

class PublicationSeries(models.Model):
    """A publication series (table ``publicationseries``)."""
    series_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length = 200, blank=True)
    shortname = models.TextField(max_length = 200, blank=True)
    comments = models.TextField(blank=True)
    class Meta:
        db_table = 'publicationseries'

class Authors(models.Model):
    """An author of bibliography entries (table ``authors``)."""
    author_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length = 200, blank=True)
    address = models.TextField(blank=True)
    email = models.EmailField(blank=True, verbose_name = "e-mail")
    time_stamp = models.DateTimeField(null=True, blank=True)
    comments = models.TextField(blank=True)
    class Meta:
        db_table = 'authors'
    def __str__(self):
        """Human-readable summary of the row."""
        return self.name
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()

class Editors(models.Model):
    """An editor of bibliography entries (table ``editors``)."""
    editor_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length = 45, blank=True)
    address = models.TextField(blank=True)
    time_stamp = models.DateTimeField(null=True, blank=True)
    comments = models.TextField(blank=True)
    class Meta:
        db_table = 'editors'
    def __str__(self):
        """Human-readable summary of the row."""
        return self.name
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()

class Publishers(models.Model):
    """A publisher (table ``publishers``)."""
    publisher_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length = 200, blank=True)
    address = models.TextField(blank=True)
    time_stamp = models.DateTimeField(null=True, blank=True)
    comments = models.TextField(blank=True)
    class Meta:
        db_table = 'publishers'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()

class Bibliography(models.Model):
    """A bibliographic reference (table ``bibliography``).

    The ``bibtex`` field is the source of the XSAMS Source
    (:meth:`bibtextoref`); the other columns fill in what the BibTeX lacks.
    Entries are linked to the objects they describe through the
    ``*Bibliographies`` link tables.
    """
    bib_id = models.AutoField(primary_key=True)
    type = models.ForeignKey(Reftype, on_delete = models.CASCADE)
    series = models.ForeignKey(PublicationSeries, on_delete = models.CASCADE)
    authors = models.ManyToManyField(Authors,
        through='BibliographyAuthors',
        through_fields=('bibliography', 'authors'),
    )
    editors = models.ManyToManyField(Editors,
        through='BibliographyEditors',
        through_fields=('bibliography', 'editors'),
    )
    publisher = models.ForeignKey(Publishers, on_delete = models.CASCADE)
    title = models.TextField(blank=True)
    volume = models.IntegerField(null=True, blank=True)
    doi = models.CharField(max_length=200, blank=True)
    page_begin = models.CharField(max_length=45, blank=True)
    page_end = models.CharField(max_length=45, blank=True)
    uri = models.TextField(blank=True)
    year = models.TextField(max_length = 4, null=True, blank=True)
    month = models.TextField(max_length = 2, null=True, blank=True)
    reference = models.TextField(blank=True)
    bibtex = models.TextField(blank=True)
    time_stamp = models.DateTimeField(null=True, blank=True)
    comments = models.TextField(blank=True)

    class Meta:
        db_table = 'bibliography'
    def authorlist(self):
        """The authors, as ``"name; name; "``."""
        result = ""
        for a in self.authors.all():
            result += a.name + "; "
        return result
    def __str__(self):
        """Human-readable summary of the row."""
        return self.title + self.authorlist()
    def XML(self):
        """XSAMS Source of the entry as XML text, from ``BibTeX2XML`` (legacy, not used by the node).

        The sourceID is replaced with ``B<NodeID>-<bib_id>``.
        """
        try: NODEID = dictionaries.RETURNABLES['NodeID']
        except: NODEID = 'PleaseFillTheNodeID'
        if self.bibtex:
            r = r"sourceID=\"B"+ NODEID + r"-.*\""
            newidvalue = 'sourceID="B'+ NODEID + "-" + str(self.bib_id) + '"'
            result = re.sub(r, newidvalue,  BibTeX2XML( self.bibtex ))
            return str(result)
    def bibtextoref(self):
        """Build the XSAMS Source of this entry from its BibTeX.

        The BibTeX entry type is mapped onto the closed list of XSAMS 1.0
        Source categories (:data:`BIBTEX_TO_XSAMS_CATEGORY`, default
        ``report``); the source name is the first of journal, booktitle,
        publisher, school, institution, organization, howpublished, note;
        the editors replace missing authors; volume, pages, DOI and URI come
        from the BibTeX, else from the columns of the row. A missing year
        becomes ``"2222"``.

        Returns:
            BibRef or None: None if the entry has no BibTeX.
        """
        if self.bibtex:
            from pybtex.database.input import bibtex
            parser = bibtex.Parser()
            bib_data = parser.parse_stream(StringIO(self.bibtex))
            first_key = list(bib_data.entries.keys())[0]
            bib_fields = bib_data.entries[first_key].fields
            bib_persons = bib_data.entries[first_key].persons
            # XSAMS 1.0 SourceCategoryType is a closed list (book, database,
            # journal, preprint, private communication, proceedings, report,
            # thesis, vamdc node): map the BibTeX entry types onto it. A
            # program (Gaussian is a @misc) is cited as a report.
            bibtype = BIBTEX_TO_XSAMS_CATEGORY.get(bib_data.entries[first_key].type.lower(), "report")
            if "title" in bib_fields:
                tmp_title = bib_fields['title']
            else:
                tmp_title = None
            tmp_page_begin = tmp_page_end = tmp_volume = tmp_doi = tmp_uri = None
            if "pages" in bib_fields:
                pages = [p.strip() for p in re.split("[,\u2013-]+", bib_fields['pages']) if p.strip()]
                tmp_page_begin = pages[0] if pages else None
                tmp_page_end = pages[-1] if len(pages) > 1 else None
            if "volume" in bib_fields:
                tmp_volume = bib_fields['volume']
            if "doi" in bib_fields:
                tmp_doi = bib_fields['doi']
            if "url" in bib_fields:
                tmp_uri = bib_fields['url']
            # the columns of the row when the BibTeX lacks a field
            tmp_volume = tmp_volume or (str(self.volume) if self.volume else None)
            tmp_page_begin = tmp_page_begin or (self.page_begin or None)
            tmp_page_end = tmp_page_end or (self.page_end or None)
            tmp_doi = _bare_doi(tmp_doi or self.doi)
            tmp_uri = tmp_uri or (self.uri or None)
            if "year" in bib_fields:
                year = bib_fields['year']
            else:
                year = "2222"
            # where the work appeared; None omits the optional SourceName
            # (it used to be the string "None")
            sourcename = None
            for field in ("journal", "booktitle", "publisher", "school", "institution",
                          "organization", "howpublished", "note"):
                if bib_fields.get(field):
                    sourcename = bib_fields[field]
                    break

            # XSAMS wants at least one author: the editors when there are no authors (a book
            # of collected papers, proceedings)
            authors = []
            for a in (bib_persons.get("author") or bib_persons.get("editor") or []):
                # braces of BibTeX ("{Gaussian Inc.}", an organization) are not part of the name
                authors.append(Author(str(a).replace("{", "").replace("}", ""), None))
            return BibRef(self.bib_id, bibtype, sourcename, year, authors, tmp_title or "",
                          Volume=tmp_volume, PageBegin=tmp_page_begin, PageEnd=tmp_page_end,
                          DOI=tmp_doi, URI=tmp_uri, ArticleNumber=bib_fields.get("eid") or None)

    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()

class BasisSets(models.Model):
    """A basis set, by name (table ``basissets``)."""
    basisset_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length = 45, blank=True, null=True,)
    description = models.TextField(blank=True, null=True,)
    bibliographies = models.ManyToManyField('Bibliography',
        through='BasisSetsBibliographies',
        through_fields=('basissets', 'bibliography'),
    )
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True)
    comments = models.TextField(blank=True)
    class Meta:
        db_table = 'basissets'
    def __str__(self):
        """Human-readable summary of the row."""
        returnstring = ""
        if self.name:
            returnstring += self.name
        else:
            returnstring += "NO NAME"
        if self.description:
            returnstring += " - " + self.description
        return returnstring


class BasisSetsBibliographies(models.Model):
    """Link between a basis set and its references."""
    id = models.AutoField(primary_key=True)
    basissets = models.ForeignKey('BasisSets', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    class Meta:
        db_table = 'basissets_bibliographies'

class BibliographyAuthors(models.Model):
    """Link between a bibliography entry and its authors."""
    id = models.AutoField(primary_key=True)
    authors = models.ForeignKey('Authors', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    class Meta:
        db_table = 'bibliography_authors'

class BibliographyEditors(models.Model):
    """Link between a bibliography entry and its editors."""
    id = models.AutoField(primary_key=True)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    editors = models.ForeignKey('Editors', on_delete=models.DO_NOTHING)
    class Meta:
        db_table = 'bibliography_editors'

class ChemistryCodes(models.Model):
    """A quantum-chemistry code and its version (table ``chemistrycodes``)."""
    code_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=200, null=True, blank=True)
    version = models.CharField(max_length=45, null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    bibliographies = models.ManyToManyField(Bibliography,
        through='ChemistryCodesBibliographies',
        through_fields=('chemistrycodes', 'bibliography'),
    )
    time_stamp = models.DateTimeField(null=True, blank=True)
    comments = models.TextField(blank=True)

    class Meta:
        db_table = 'chemistrycodes'
    def __str__(self):
        """Human-readable summary of the row."""
        returnstring = ""
        if self.name:
            returnstring += self.name
        return self.name + " - " + self.version

class Calculations(models.Model):
    """One imported calculation: one output file of a code (table ``calculations``).

    The ``input*``, ``output*`` and ``other_output_file`` fields refer to
    the files of the calculation (see the data model page of the
    documentation) and can be large: defer them (``repetitions.BIG_CALC_FIELDS``) when only
    the code or the quality index is needed. ``qual_index`` (higher is
    better) chooses among repetitions of the same result.
    """
    calc_id = models.AutoField(primary_key=True)
    code = models.ForeignKey(ChemistryCodes, on_delete = models.CASCADE)
    input = models.TextField(blank=True, verbose_name="Input")
    input_file = models.TextField(blank=True, verbose_name="Input File")
    input_md5 = models.CharField(max_length=45, blank=True)
    output = models.TextField(blank=True, verbose_name="Output")
    output_file = models.TextField(blank=True, verbose_name="Output File")
    output_md5 = models.CharField(max_length=45, blank=True)
    other_output_file = models.TextField(null=True, blank=True, verbose_name="Additional File")
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.SmallIntegerField(null=True, blank=True, verbose_name="Quality Index", default=0)
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'calculations'
                
    def __str__(self):
        """Human-readable summary of the row."""
        stringreturn = ""
        if self.time_stamp:
            stringreturn += "Entry date: " + str(self.time_stamp) + "\n"
        if self.qual_index:
            stringreturn += "Quality index: " + str(self.qual_index) + "\n"
        if self.code:
            stringreturn += "code: " + str(self.code) + "\n"
        if self.input_md5:
            stringreturn += "Input File md5: " + self.input_md5 + "\n"
        if self.output_md5:
            stringreturn += "Output File md5: " + self.output_md5 + "\n"
        if len(stringreturn) > 0:
            return stringreturn
        else:
            return "No Data"

class ChemistryCodesBibliographies(models.Model):
    """Link between a code and its references."""
    id = models.AutoField(primary_key=True)
    chemistrycodes = models.ForeignKey('ChemistryCodes', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    class Meta:
        db_table = 'chemistrycodes_bibliographies'

class DdResonances(models.Model):
    """Darling-Dennison resonance of an anharmonic analysis (not exported by the node)."""
    dd_id = models.AutoField(primary_key=True)
    vibanalisysanarmonic = models.ForeignKey('VibrationalAnalysesAnarmonic', on_delete=models.DO_NOTHING)
    vib_id1 = models.ForeignKey('TabulatedVibrations', db_column='vib_id1', related_name='vib_id1', on_delete=models.DO_NOTHING)
    vib_id2 = models.ForeignKey('TabulatedVibrations', db_column='vib_id2', related_name='vib_id2', on_delete=models.DO_NOTHING)
    k = models.FloatField(null=True, blank=True)
    class Meta:
        db_table = 'ddresonances'

class DipoleMoments(models.Model):
    """Dipole moment of a state (not exported by the node)."""
    dip_id = models.AutoField(primary_key=True)
    state = models.ForeignKey('ElectronicStates', on_delete=models.DO_NOTHING)
    mu_x = models.FloatField()
    mu_y = models.FloatField()
    mu_z = models.FloatField()
    bibliographies = models.ManyToManyField('Bibliography',
        through='DipoleMomentsBibliographies',
        through_fields=('dipolemoments', 'bibliography'),
    )
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'dipolemoments'
    def __str__(self):
        """Human-readable summary of the row."""
        return "mu_x: " + str(self.mu_x) + " mu_y: " + str(self.mu_y) + " mu_z: " + str(self.mu_z)
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager() 

class DipoleMomentsBibliographies(models.Model):
    """Link between a dipole moment and its references."""
    id = models.AutoField(primary_key= True)
    dipolemoments = models.ForeignKey('DipoleMoments', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'dipolemoments_bibliographies'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()

#class DjangoAdminLog(models.Model):
#    id = models.IntegerField(primary_key=True)
#    action_time = models.DateTimeField()
#    user_id = models.IntegerField()
#    content_type_id = models.IntegerField(null=True, blank=True)
#    object_id = models.TextField(blank=True)
#    object_repr = models.CharField(max_length=600)
#    action_flag = models.IntegerField()
#    change_message = models.TextField()
#    class Meta:
#        db_table = u'django_admin_log'

#class DjangoContentType(models.Model):
#    id = models.IntegerField(primary_key=True)
#    name = models.CharField(max_length=300)
#    app_label = models.CharField(unique=True, max_length=255)
#    model = models.CharField(unique=True, max_length=255)
#    class Meta:
#        db_table = u'django_content_type'

#class DjangoSession(models.Model):
#    session_key = models.CharField(max_length=120, primary_key=True)
#    session_data = models.TextField()
#    expire_date = models.DateTimeField()
#    class Meta:
#        db_table = u'django_session'

#class DjangoSite(models.Model):
#    id = models.IntegerField(primary_key=True)
#    domain = models.CharField(max_length=300)
#    name = models.CharField(max_length=150)
#    class Meta:
#        db_table = u'django_site'






class ElectronicStatesBibliographies(models.Model):
    """Link between an electronic state and its references (versioned: time_stamp, time_exp)."""
    id = models.AutoField(primary_key= True)
    electronicstates = models.ForeignKey('ElectronicStates', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'electronicstates_bibliographies'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager() 

class ElectronicTransitions(models.Model):
    """Electronic transition between two states (not exported by the node)."""
    transition_id = models.AutoField(primary_key=True)
    low_state = models.ForeignKey('ElectronicStates', related_name = 'low_state', on_delete=models.DO_NOTHING)
    up_state = models.ForeignKey('ElectronicStates', related_name = 'up_state', on_delete=models.DO_NOTHING)
    task = models.ForeignKey('Tasks', on_delete=models.DO_NOTHING)
    energy = models.FloatField(null=True, blank=True)
    osc_strenght = models.FloatField(null=True, blank=True)
    mu_x = models.FloatField(null=True, blank=True)
    mu_y = models.FloatField(null=True, blank=True)
    mu_z = models.FloatField(null=True, blank=True)
    bibliographies = models.ManyToManyField('Bibliography',
        through='ElectronicTransitionsBibliographies',
        through_fields=('electronictransitions', 'bibliography'),
    )
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'electronictransitions'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager() 

class ElectronicTransitionsBibliographies(models.Model):
    """Link between an electronic transition and its references."""
    id = models.AutoField(primary_key= True)
    electronictransitions = models.ForeignKey('ElectronicTransitions', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'electronictransitions_bibliographies'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()


class Elements(models.Model):
    """A chemical element (table ``elements``); standard atomic weight in amu."""
    element_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length = 200, blank=True)
    symbol = models.CharField(max_length = 45, blank=True)
    atomic_number = models.IntegerField(null=True, blank=True)
    atomic_mass = models.IntegerField(null=True, blank=True)
    element_group = models.CharField(max_length = 45, blank=True)
    standard_atomic_weight = models.FloatField(null=True, blank=True)
    isotope_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.DO_NOTHING)
    class Meta:
        db_table = 'elements'
    def __str__(self):
        """Human-readable summary of the row."""
        return self.name + "(" + self.symbol + ", " + str(self.atomic_number) +  ", " + str(self.atomic_mass) + ")"
    def electron_number(self):
        """The atomic number."""
        return self.atomic_number

class Xcclasses(models.Model):
    """A class of exchange-correlation functionals (table ``xcclasses``)."""
    xcclasses_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length = 200, blank=True)
    description = models.TextField(blank=True)
    bibliographies = models.ManyToManyField(Bibliography, 
        through='XcclassesBibliographies', 
        through_fields=('xcclasses', 'bibliography'),
    )
    time_stamp = models.DateTimeField(null=True, blank=True)
    comments = models.TextField(blank=True)
    class Meta:
        db_table = 'xcclasses'
    def __str__(self):
        """Human-readable summary of the row."""
        if self.xcclasses_id:
            if self.name:
                return "XC Class " + str(self.name)
            else:
                return "XC Class " + str(self.xcclasses_id)
        else:
            return "XC Class 0"

class XcclassesBibliographies(models.Model):
    """Link between a class of functionals and its references."""
    id = models.AutoField(primary_key=True)
    xcclasses = models.ForeignKey(Xcclasses, on_delete = models.CASCADE)
    bibliography = models.ForeignKey(Bibliography, on_delete = models.CASCADE)

    class Meta:
        db_table = u'xcclasses_bibliographies'

class Geometryclasses(models.Model):
    """Geometry class (table ``geometryclasses``; not used by the node)."""
    geometryclass_id = models.AutoField(primary_key=True)
    geometry = models.TextField(blank=True, verbose_name = "Geometry (CML Format)")
    geometry_md5 = models.CharField(max_length = 45, blank=True)
    comments = models.TextField(blank=True)
    class Meta:
        db_table = 'geometryclasses'
    def __str__(self):
        """Human-readable summary of the row."""
        if self.geometryclass_id:
            return "Geometry Class " + str(self.geometryclass_id)
        else:
            return "Geometry Class 0"
    def calculate_md5(self):
        """Set geometry_md5 from the geometry without its first two lines (legacy, not used by the node)."""
        if self.geometry:
            m = md5()
            m.update(re.split("[\r\n]+", str(self.geometry), 2)[2])
            self.geometry_md5 = m.hexdigest()
    def returncmlstructure(self):
        #this function return the geometry stored in self.geometry (cml format)
        return self.geometry 

class FermiResonances(models.Model):
    """Fermi resonance of an anharmonic analysis (not exported by the node)."""
    fermi_id = models.AutoField(primary_key=True)
    vibanalisysanarmonic = models.ForeignKey('VibrationalAnalysesAnarmonic', on_delete=models.DO_NOTHING)
    vib_id1 = models.ForeignKey('TabulatedVibrations', db_column='vib_id1', related_name='vib_id3', on_delete=models.DO_NOTHING)
    vib_id2 = models.ForeignKey('TabulatedVibrations', db_column='vib_id2', related_name='vib_id4', on_delete=models.DO_NOTHING)
    vib_id3 = models.ForeignKey('TabulatedVibrations', db_column='vib_id3', related_name='vib_id5', on_delete=models.DO_NOTHING)
    fi = models.FloatField(null=True, blank=True)
    class Meta:
        db_table = 'fermiresonances'


class IonisationEnergies(models.Model):
    """Ionisation energy between two states (not exported by the node)."""
    ion_id = models.AutoField(primary_key=True)
    start_state = models.ForeignKey('ElectronicStates', related_name = 'start_state', on_delete=models.DO_NOTHING)
    ion_state = models.ForeignKey('ElectronicStates', related_name = 'ion_state', on_delete=models.DO_NOTHING)
    iontype = models.ForeignKey('IonisationTypes', on_delete=models.DO_NOTHING)
    energy = models.FloatField(null=True, blank=True)
    bibliographies = models.ManyToManyField('Bibliography',
        through='IonisationEnergiesBibliographies',
        through_fields=('ionisationenergies', 'bibliography'),
    )
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'ionisationenergies'
    def __str__(self):
        """Human-readable summary of the row."""
        result = ""
        if self.start_state.task.species.inchi:
            result += "from " + self.start_state.task.species.inchi
        if self.ion_state.task.species.inchi:
            result += " to " + self.ion_state.task.species.inchi
        if self.iontype:
            result += ", Type " + self.iontype.description
        if self.energy:
            result += ", Energy " + str(self.energy)
        return result
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()

class IonisationEnergiesBibliographies(models.Model):
    """Link between an ionisation energy and its references."""
    id = models.AutoField(primary_key= True)
    ionisationenergies = models.ForeignKey('IonisationEnergies', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'ionisationenergies_bibliographies'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager() 
    
class IonisationTypes(models.Model):
    """Kind of ionisation energy (not exported by the node)."""
    iontype_id = models.AutoField(primary_key=True)
    description = models.TextField(blank=True)
    comments = models.TextField(blank=True)
    class Meta:
        db_table = 'ionisationtypes'
    def __str__(self):
        """Human-readable summary of the row."""
        result = ""
        if self.description:
            result = "IonType: " + self.description
        else:
            if self.iontype_id:
                result =  "IonType ID: " + str(self.iontype_id)
            else:
                result =  "IonType ID: 0"
        return result
        
class MolecularSpecies(models.Model):
    """A molecular species: one per InChI, charge included (table ``molecularspecies``).

    The root of every query of the node (``dictionaries.RESTRICTABLES`` are
    lookups from here). ``name`` holds all the names, ``"Main; other; ...; "``;
    ``inchi`` is stored without the ``InChI=`` prefix; ``formula`` is the
    stoichiometric formula without the charge.
    """
    species_id = models.AutoField(primary_key=True)
    name = models.TextField(blank=True, null=True)
    formula = models.CharField(max_length=100, blank=True, null=True, verbose_name = "Stoichiometryc Formula")
    inchi = models.TextField(blank=True, null=True)
    inchikey = models.CharField(max_length=100, blank=True)
    aromatic_cycles = models.PositiveSmallIntegerField(blank=True, null=True)
    charge = models.SmallIntegerField(blank=True, null=True)
    time_stamp = models.DateTimeField(blank=True, null=True)
    comments = models.TextField(blank=True)
    isotopologue_of = models.ForeignKey('self', models.DO_NOTHING, blank=True, null=True)
#    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
#    time_exp = models.DateTimeField(null=True, blank=True)
    
    def _get_molweight(self): return self.molweight()
    def _set_molweight(self, value): pass
    totalmolweight = property(_get_molweight,_set_molweight)
    
    class Meta:
        db_table = 'molecularspecies'
        managed = False
    def standard_inchi(self):
        """InChI with its "InChI=" prefix, as XSAMS wants (the database
        stores it without)."""
        if not self.inchi:
            return ''
        return self.inchi if self.inchi.startswith('InChI=') else 'InChI=' + self.inchi
    def names(self):
        """The names of the species: qchitool stores them in one field,
        "Main; other; ...; " (with or without the last separator)."""
        return [n.strip() for n in (self.name or '').split(';') if n.strip()]
    def main_name(self):
        """The first of the names, for ChemicalName."""
        names = self.names()
        return names[0] if names else ''
    def __str__(self):
        """Human-readable summary of the row."""
        return_string = ""
        if self.name:
            return_string += "name: " + self.name + "; "
        if self.formula:
            return_string += "formula: " + self.formula + "; "
        if self.charge:
            return_string += "charge: " + str(self.charge) + "; "
        if len(return_string)>0:
            return_string = return_string[:-2]
        else:
            return_string = "Inchi: " + self.inchi
        return return_string
    def atoms(self):
        """The :class:`ElementSpecies` rows (one per atom) of the species."""
        result = list(self.elementspecies_set.all())
        return result
    def electrons_number(self):
        """Atomic numbers of the atoms plus ``charge`` (not used by the node)."""
        electrons = 0
        for tmp_atom in self.atoms():
            electrons += tmp_atom.electron_number()
        electrons += self.charge
        return electrons
    def inchi_without_charge(self):
        """The InChI without its charge layer (``/q``)."""
        if self.inchi:
            return self.inchi.split("/q")[0].strip()
        else:
            #Error
            return "Inchi undefined"
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    def molweight(self):
        """Molecular weight, amu: sum of the standard atomic weights of the atoms."""
        weight = 0
        if self.species_id:
            elements_species = ElementSpecies.objects.filter(species = self).select_related("element").order_by("pk")
            for e in elements_species:
                weight += float(e.element.standard_atomic_weight)
        return weight
    def OrdinaryStructuralFormula(self):
        """The formula in LaTeX math, with the digits as subscripts.

        The underscore is written as the escape ``\\u005F``: C10H8 gives
        ``$C\\u005F{10}H\\u005F{8}$``; ``$NOFORMULA$`` without a formula.
        """
        result = ""
        if self.formula:
            s = False
            for c in self.formula:
                if re.match(r"[0-9]", c):
                    if not s:
                        result += "\\u005F{" + c
                        s = True
                    else:
                        result += c
                else:
                    if s:
                        result += "}" + c
                        s = False
                    else:
                        result += c
            if s:
                result += "}"
            result = "$" + result  + "$" 
        else:
            result += "$NOFORMULA$"
        return result
    
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()
        
class ElementSpecies(models.Model):
    """One atom of a species: its element (table ``elementspecies``)."""
    elemspecies_id = models.AutoField(primary_key=True)
    element = models.ForeignKey('Elements', on_delete=models.DO_NOTHING)
    species = models.ForeignKey('MolecularSpecies', on_delete=models.DO_NOTHING)
    #number = models.IntegerField(null=True, blank=True)
    #comments = models.TextField(blank=True)
    class Meta:
        db_table = 'elementspecies'

class Polarisabilities(models.Model):
    """Polarizability of a state (not exported by the node, which reads the cross-section tables, see spectra.py)."""
    pol_id = models.AutoField(primary_key=True)
    state = models.ForeignKey('ElectronicStates', on_delete=models.DO_NOTHING)
    task = models.ForeignKey('Tasks', on_delete=models.DO_NOTHING)
    bibliographies = models.ManyToManyField('Bibliography',
        through='PolarisabilitiesBibliographies',
        through_fields=('polarisabilities', 'bibliography'),
    )
    low_freq_lim = models.FloatField(null=True, blank=True)
    up_freq_lim = models.FloatField(null=True, blank=True)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'polarisabilities'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()

class PolarisabilitiesBibliographies(models.Model):
    """Link between a polarizability and its references."""
    id = models.AutoField(primary_key= True)
    polarisabilities = models.ForeignKey('Polarisabilities', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'polarisabilities_bibliographies'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()








class RotationalConstantsBibliographies(models.Model):
    """Link between rotational constants and their references."""
    id = models.AutoField(primary_key= True)
    rotationalconstants = models.ForeignKey('RotationalConstants', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'rotationalconstants_bibliographies'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager() 

class TabulatedChis(models.Model):
    """Anharmonicity constant chi_ij of an anharmonic analysis (not exported by the node)."""
    chiid = models.AutoField(primary_key=True)
    vibanalisysanarmonic = models.ForeignKey('VibrationalAnalysesAnarmonic', on_delete=models.DO_NOTHING)
    vib_id1 = models.ForeignKey('TabulatedVibrations', db_column='vib_id1', related_name='vib_id6', on_delete=models.DO_NOTHING)
    vib_id2 = models.ForeignKey('TabulatedVibrations', db_column='vib_id2', related_name='vib_id7', on_delete=models.DO_NOTHING)
    chi = models.FloatField(null=True, blank=True)
    class Meta:
        db_table = 'tabulatedchis'

class TabulatedPolarisabilities(models.Model):
    """Rows of a Polarisabilities entry, one per frequency (not exported by the node)."""
    poltable_id = models.AutoField(primary_key=True)
    pol = models.ForeignKey('Polarisabilities', on_delete=models.DO_NOTHING)
    frequency = models.FloatField()
    re_alpha_xx = models.FloatField(null=True, blank=True)
    im_alpha_xx = models.FloatField(null=True, blank=True)
    re_alpha_yy = models.FloatField(null=True, blank=True)
    im_alpha_yy = models.FloatField(null=True, blank=True)
    re_alpha_zz = models.FloatField(null=True, blank=True)
    im_alpha_zz = models.FloatField(null=True, blank=True)
    re_alpha_xy = models.FloatField(null=True, blank=True)
    im_alpha_xy = models.FloatField(null=True, blank=True)
    re_alpha_xz = models.FloatField(null=True, blank=True)
    im_alpha_xz = models.FloatField(null=True, blank=True)
    re_alpha_yz = models.FloatField(null=True, blank=True)
    im_alpha_yz = models.FloatField(null=True, blank=True)
    class Meta:
        db_table = 'tabulated_polarisabilities'


        
class TheoryLevels(models.Model):
    """A level of theory (table ``theorylevels``)."""
    thlevel_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=45, blank=True)
    description = models.TextField(blank=True)
    bibliographies = models.ManyToManyField(Bibliography, 
        through='TheoryLevelsBibliographies', 
        through_fields=('theorylevels', 'bibliography'),
    )
    time_stamp = models.DateTimeField(null=True, blank=True)
    comments = models.TextField(blank=True, null=True)

    class Meta:
        db_table = 'theorylevels'

    def __str__(self):
        """Human-readable summary of the row."""
        returnstring = ""
        if self.name:
            returnstring += self.name
        else:
            returnstring += "NO NAME"
        if self.description:
            returnstring += " - " + self.description
        return returnstring

    #def fullprint(self):
    #    print "th_level_id:" + str(self.th_level_id) + "name:" + str(self.name) + "description:" + str(self.description) + "time_stamp:" + str(self.time_stamp) + "qual_index:"  + str(self.qual_index) + "comments:" + str(self.comments)

class TasksClasses(models.Model):
    """The kind of a task (table ``tasksclasses``).

    The node relies on the names ``OPTIMIZE`` and ``FREQUENCIES`` to merge an optimization with its
    frequency analysis and to tell optimized geometries from fixed ones.
    """
    tasksclass_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=45)
    description = models.TextField(blank=True)
    time_stamp = models.DateTimeField(null=True, blank=True)
    comments = models.TextField(blank=True)
    
    class Meta:
        db_table = u'tasksclasses'
        indexes = [ models.Index(fields=['name'], name='tasksclass_idx'), ]
        #constraints = [ models.UniqueConstraint(fields=['name'], name='tasksclass_unique'), ]
    
    unique = ['name']
    
    def __str__(self):
        """Human-readable summary of the row."""
        stringreturn = ""
        if self.name:
            stringreturn += u"Task: " + str(self.name) + u""
        if len(stringreturn) <= 0:
            stringreturn = u"No Data"
        return stringreturn

class Tasks(models.Model):
    """One task of a calculation: a geometry optimization, a frequency analysis... (table ``tasks``).

    A calculation (one output file) has one or more tasks, numbered in the
    order of the output (``number``). Each task belongs to one species and
    has its level of theory (:class:`TheoryLevelsTasks`), its geometry
    (:class:`Geometries`), its electronic states and its publication
    periods (:class:`TaskPublications`, the unit of the access model).
    """
    task_id = models.AutoField(primary_key=True)
    #thleveltask = models.ForeignKey(TheoryLevelsTasks, on_delete = models.CASCADE)
    calc = models.ForeignKey(Calculations, on_delete = models.CASCADE)
    other_output_file = models.TextField(null=True, blank=True, verbose_name="Additional File")
    species = models.ForeignKey(MolecularSpecies, on_delete = models.CASCADE)
    number = models.IntegerField(verbose_name="Task number")
    tasksclass = models.ForeignKey(TasksClasses, on_delete = models.CASCADE)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, null=True, )
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.SmallIntegerField(null=True, blank=True, verbose_name="Quality Index", default=0)
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'tasks'
    def __str__(self):
        """Human-readable summary of the row."""
        returnstring = ""
        if self.name:
            returnstring += self.name
        else:
            returnstring += "NO NAME"
        if self.description:
            returnstring += " - " + self.description
        return returnstring
    def usedbasissets(self):
        """The distinct basis sets used by the atoms of the task."""
        bs_list_id = []
        for bs in self.elementspeciesbasisset_set.all():
            if bs.basisset in bs_list_id:
                pass
            else:
                bs_list_id.append(bs.basisset)
        return bs_list_id
    def returnmethoddescriptionandbib(self, window=None):
        """Text and references of the Method of this task.

        Args:
            window: the :class:`TimeWindow` of the query; only bibliography
                entries active in it are returned (default: now).

        Returns:
            tuple: ``(description, sources)``: lines naming the code and its
            version, the level of theory, the exchange-correlation class and
            the basis sets; a list of :class:`BibRef` of the code, theory
            level, functional class and basis sets, without repetitions.
        """
        # window: TimeWindow of the query; only bibliography entries
        # inserted by then are returned (default: now)
        methoddescription = ""
        bibliographies = []
        window = window or TimeWindow()
        def references(owner):
            return window.once(('references', type(owner), owner.pk), lambda: [
                (bib.bib_id, bib.bibtextoref()) for bib in active(owner.bibliographies.all(), window)])
        #Chemistry code
        methoddescription += "implementation: " + self.calc.code.name + " " + self.calc.code.version + "\n"
        for bib_id, bibrefobject in references(self.calc.code):
            if not (bib_id in [b.SourceID for b in bibliographies]):
                if not bibrefobject is None:
                    bibliographies.append(bibrefobject)
        #Theory level
        methoddescription += "theory: " + self.theorylevelstasks.thlevel.name + "\n"
        if self.theorylevelstasks.xcclass.name:
            methoddescription += "xc: " + self.theorylevelstasks.xcclass.name + "\n"
        for bib_id, bibrefobject in references(self.theorylevelstasks.thlevel):
            if not (bib_id in [b.SourceID for b in bibliographies]):
                if not bibrefobject is None:
                    bibliographies.append(bibrefobject)
        for bib_id, bibrefobject in references(self.theorylevelstasks.xcclass):
            if not (bib_id in [b.SourceID for b in bibliographies]):
                if not bibrefobject is None:
                    bibliographies.append(bibrefobject)
        #Basis sets
        bslist = self.usedbasissets()
        if len(bslist) > 0:
            methoddescription += "basis sets: "
            for bs in bslist:
                methoddescription += bs.name + ", "
                for bib_id, bibrefobject in references(bs):
                    if not (bib_id in [b.SourceID for b in bibliographies]):
                        if not bibrefobject is None:
                            bibliographies.append(bibrefobject)
            methoddescription = methoddescription[:-2] + "\n"
        return methoddescription, bibliographies

class Geometries(models.Model):
    """The geometry of a task, in CML (table ``geometries``; primary key: the task).

    Coordinates in angstrom (attributes x3, y3, z3 of the atoms, ids ``a1``,
    ``a2``...: the normal modes refer to them), in the frame in which the
    code wrote them (not rotated at import).
    """
    #geom_id = models.AutoField(primary_key=True)
    task = models.OneToOneField(Tasks, on_delete = models.CASCADE, primary_key=True)
    geometry = models.TextField(blank=True, verbose_name="Geometry (CML Format)")
    geometry_md5 = models.CharField(max_length=45, blank=True)
    sym_group = models.CharField(max_length=45, blank=True, verbose_name="Symmetry Group")
    sym_elements = models.TextField(blank=True, verbose_name="Symmetry Elements")
    geometryclass = models.ForeignKey(Geometryclasses, on_delete = models.CASCADE)
    geometryclass_results = models.TextField(blank=True, verbose_name="Geometryclass Results")
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.SmallIntegerField(null=True, blank=True, verbose_name="Quality Index", default=0)
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        db_table = 'geometries'
    def __str__(self):
        """Human-readable summary of the row."""
        result = ""
        # the primary key of a geometry is its task
        electronicstates = ElectronicStates.alive_objects.filter(task = self.pk, is_minimum = True )
        if len(electronicstates) > 0:
            if self.geometry_md5:
                result += "MD5: " + self.geometry_md5 + ", "
            if self.sym_group:
                result += "Symmetry Group:" + self.sym_group + ", "
            result += str(electronicstates[0].task.species)
            
        else:
            if self.geometry_md5:
                result =  "MD5: " + self.geometry_md5
            else:
                result =  self.geometry[0:20] + "..."
        return result
            
    def calculate_md5(self):
        """Set geometry_md5 from the geometry without its first two lines (legacy, not used by the node)."""
        if self.geometry:
            m=md5()
            m.update(re.split("[\r\n]+", str(self.geometry), 2)[2])
            self.geometry_md5 = m.hexdigest()
    def returncmlstructure(self, SourceRefIDs = None):
        """The stored CML, optionally preceded by SourceRef elements (legacy)."""
        #this function return the geometry stored in self.geometry (cml format)
        if SourceRefIDs:
            return makeSourceRefs(SourceRefIDs) + self.geometry 
        else:
            return self.geometry 
    def returnelementslist(self):
        """The ids of the atoms of the CML (``a1``, ``a2``...), in order."""
        #this function return the list of elements
        result = []
        atoms = re.findall('id=".*" element', self.geometry)
        for row in atoms:
            s = row.split('"')
            result.append(s[1])
            #result.append(s[3] + s[1].replace("a", None))
        return result
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()

class TheoryLevelsTasks(models.Model):
    """The level of theory of a task (table ``theorylevels_tasks``; primary key: the task).

    ``thlevel_option`` holds ``Key= value`` lines (``Ex+Corr``, ``Disp``,
    ``BasisSets``, ``DensityBasis``...), read by
    ``repetitions.level_options``.
    """
    #thleveltask_id = models.AutoField(primary_key=True)
    task = models.OneToOneField(Tasks, on_delete = models.CASCADE, primary_key=True)
    name = models.CharField(max_length=100)
    thlevel = models.ForeignKey(TheoryLevels, on_delete = models.CASCADE)
    thlevel_option = models.TextField(blank=True, null=True, verbose_name="Theory level options")
    xcclass = models.ForeignKey(Xcclasses, on_delete = models.CASCADE, null=True)
    xc_description = models.TextField(blank=True, null=True, verbose_name="XC description")
    basissets_description = models.TextField(blank=True, null=True, verbose_name="Basis Sets description")
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.SmallIntegerField(null=True, blank=True, verbose_name="Quality Index", default=0)
    comments = models.TextField(blank=True, null=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        db_table = u'theorylevels_tasks'
    
    unique = ['task']
    change_to_expire = ['name', 'thlevel', 'thlevel_option', 'xcclass', 
                        'xc_description', 'basissets_description', ]
    objects = models.Manager()  # The default manager.
    alive_objects = GenericModelNotExpiredManager()
    
    def chainexpire(self):
        """Expire this row and its tasks (qchitool legacy; the node never writes)."""
        self.expire()
        for t in Tasks.alive_objects.filter(theorylevelstasks = self):
            t.chainexpire()
    
    def str_xc(self):
        """``xc_description`` as ``key= value`` lines, if it is a dict literal; else as stored."""
        try:
            xceval = ast.literal_eval(self.xc_description)
        except:
            return self.xc_description
        str_xc = ""
        if type(xceval) is dict:
            for key,val in xceval.items():
                str_xc += key + "= " + str(val) + "\n"
        return str_xc


class ElectronicStates(models.Model):
    """An electronic state computed by a task (table ``electronicstates``).

    ``total_energy`` is in hartree (exported in 1/cm, relative to the
    dissociation limit, see :class:`ZeroPointMolecularStateClass`);
    ``multiplicity`` is the spin multiplicity. The state id is the
    MoleculeStateID of the output.
    """
    state_id = models.AutoField(primary_key=True)
    task = models.ForeignKey(Tasks, on_delete = models.CASCADE)
    number = models.IntegerField()
    name = models.CharField(max_length=50, blank=True)
    bibliographies = models.ManyToManyField(Bibliography, 
        through='ElectronicStatesBibliographies', 
        through_fields=('electronicstates', 'bibliography'),
    )
    total_energy = models.FloatField(null=True, blank=True)
    is_minimum = models.BooleanField(null=False)
    rel_energy = models.FloatField(null=True, blank=True, verbose_name="Relative Energy")
    electronicstateenergy = models.ForeignKey("self", null=True, blank=True, on_delete = models.SET_NULL)
    symmetry = models.CharField(blank=True, max_length=50, verbose_name="State Symmetry")
    multiplicity = models.IntegerField(null=True, blank=True, verbose_name="Electronic Spin Multiplicity")
    description = models.TextField(blank=True)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.SmallIntegerField(null=True, blank=True, verbose_name="Quality Index", default=0)
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'electronicstates'
    def __str__(self):
        """Human-readable summary of the row."""
        returnstring = ""
        if self.total_energy:
            returnstring += "Total Energy: " + str(self.total_energy) + "; "
        if self.multiplicity:
            returnstring += "Multiplicity: " + str(self.multiplicity)
        return returnstring
    def countatoms(self):
        """Legacy; not used by the node."""
        return self.species.atoms.count()
    def return_basissets_for_atoms(self):
        """The :class:`ElementSpeciesBasisSet` rows of the task of the state."""
        #return a list of tuple (atom, basisset)
        result = []
        esset = self.task.elementspeciesbasisset_set.all()
        for es_bs in esset.order_by('elementspecies__element').order_by('basisset'):
            result.append(es_bs)
        return result
    def equal_basis_set(self, basissets_for_atoms):
        """Whether ``basissets_for_atoms`` has the same element/basis pairs, in order."""
        mybasissets_for_atoms = self.return_basissets_for_atoms()
        result = True
        if len(mybasissets_for_atoms) == len(basissets_for_atoms):
            for i in range(len(mybasissets_for_atoms)):
                if mybasissets_for_atoms[i].elementspecies.element != basissets_for_atoms[i].elementspecies.element or mybasissets_for_atoms[i].basisset != basissets_for_atoms[i].basisset:
                    result = False
                    break
        else:
            return False
        return result
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()
    
class RotationalConstants(models.Model):
    """Rotational constants of a state (not exported by the node)."""
    rot_id = models.AutoField(primary_key=True)
    state = models.ForeignKey('ElectronicStates', on_delete=models.DO_NOTHING)
    a = models.FloatField(null=True, blank=True)
    b = models.FloatField(null=True, blank=True)
    c = models.FloatField(null=True, blank=True)
    wilson_dj = models.FloatField(null=True, blank=True)
    wilson_djk = models.FloatField(null=True, blank=True)
    wilson_dk = models.FloatField(null=True, blank=True)
    nielsen_dj = models.FloatField(null=True, blank=True)
    nielsen_djk = models.FloatField(null=True, blank=True)
    nielsen_dk = models.FloatField(null=True, blank=True)
    nielsen_d_j = models.FloatField(null=True, blank=True)
    nielsen_r5 = models.FloatField(null=True, blank=True)
    nielsen_r6 = models.FloatField(null=True, blank=True)
    bibliographies = models.ManyToManyField('Bibliography',
        through='RotationalConstantsBibliographies',
        through_fields=('rotationalconstants', 'bibliography'),
    )
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'rotationalconstants'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()

class TheoryLevelsBibliographies(models.Model):
    """Link between a level of theory and its references."""
    id = models.AutoField(primary_key=True)
    theorylevels = models.ForeignKey('TheoryLevels', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    class Meta:
        db_table = 'theorylevels_bibliographies'

class VanDerWaals(models.Model):
    """Van der Waals parameters (not exported by the node)."""
    vanderwaals_id = models.AutoField(primary_key=True)
    state_id_1 = models.ForeignKey('ElectronicStates', db_column='state_id_1', related_name='state_id_1', on_delete=models.DO_NOTHING)
    state_id_2 = models.ForeignKey('ElectronicStates', db_column='state_id_2', related_name='state_id_2', on_delete=models.DO_NOTHING)
    task = models.ForeignKey('Tasks', on_delete=models.DO_NOTHING)
    bibliographies = models.ManyToManyField('Bibliography')
    effective_freq = models.FloatField(null=True, blank=True)
    c6 = models.FloatField(null=True, blank=True)
    k = models.FloatField(null=True, blank=True)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'vanderwaals'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()

class VanDerWallsBibliographies(models.Model):
    """Link between van der Waals parameters and their references."""
    id = models.AutoField(primary_key= True)
    vanderwalls = models.ForeignKey('VanDerWaals', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'vanderwalls_bibliographies'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager() 

class VibrationalAnalysesAnarmonic(models.Model):
    """Anharmonic vibrational analysis of a state (not exported by the node)."""
    vibanalysesanarmonic_id = models.AutoField(primary_key=True)
    polymode = models.TextField(blank=True)
    state = models.ForeignKey('ElectronicStates', on_delete=models.DO_NOTHING)
    task = models.ForeignKey('Tasks', on_delete=models.DO_NOTHING)
    bibliographies = models.ManyToManyField('Bibliography',
        through='VibrationalAnalysesAnarmonicBibliographies',
        through_fields=('vibrationalanalysisanarmonic', 'bibliography'),
    )
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'vibrationalanalysesanarmonic'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()
           
class VibrationalAnalysesHarmonic(models.Model):
    """The harmonic vibrational analysis of a state (table ``vibrationalanalysesharmonic``).

    Its modes are the :class:`TabulatedVibrations` rows; the node exports
    those of the first active analysis of each state (in the order the
    database returns them).
    """
    vibrationalanalysesharmonic_id = models.AutoField(primary_key=True)
    state = models.ForeignKey(ElectronicStates, on_delete = models.CASCADE)
    bibliographies = models.ManyToManyField(Bibliography, 
        through='VibrationalAnalysesHarmonicBibliographies', 
        through_fields=('vibrationalanalysesarmonic', 'bibliography'),
    )
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.SmallIntegerField(null=True, blank=True, verbose_name="Quality Index", default=0)
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'vibrationalanalysesharmonic'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()


            


class TabulatedVibrations(models.Model):
    """One harmonic normal mode (table ``tabulatedvibrations``).

    ``frequency`` is the harmonic wavenumber in cm-1, unscaled (imaginary
    frequencies are negative); ``ir_intensity`` in km/mol; ``eigenvectors``
    the Cartesian displacement vectors as printed by the code, in the frame
    of the stored geometry, as text (see :func:`displacement_list`);
    ``sym_type`` the symmetry label.
    """
    vib_id = models.AutoField(primary_key=True) #Probably problem whit bigint
    vibrationalanalysesharmonic = models.ForeignKey('Vibrationalanalysesharmonic', on_delete=models.DO_NOTHING)
    sym_type = models.TextField(blank=True)
    frequency = models.FloatField(null=True, blank=True)
    ir_intensity = models.FloatField(null=True, blank=True)
    alpha_a = models.FloatField(null=True, blank=True)
    alpha_b = models.FloatField(null=True, blank=True)
    alpha_c = models.FloatField(null=True, blank=True)
    diff_mu_x = models.FloatField(null=True, blank=True)
    diff_mu_y = models.FloatField(null=True, blank=True)
    diff_mu_z = models.FloatField(null=True, blank=True)
    eigenvectors = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'tabulatedvibrations'
    def __str__(self):
        """Human-readable summary of the row."""
        return_string = ""
        if self.sym_type:
            return_string += "sym_type: " + str(self.sym_type) + "; "
        if self.frequency:
            return_string += "frequency: " + str(self.frequency) + "; "
        if self.alpha_a:
            return_string += "alpha_a: " + str(self.alpha_a) + "; "
            return_string += "alpha_b: " + str(self.alpha_b) + "; "
            return_string += "alpha_c: " + str(self.alpha_c) + "; "
        if self.diff_mu_x:
            return_string += "diff_mu_x: " + str(self.diff_mu_x) + "; "
            return_string += "diff_mu_y: " + str(self.diff_mu_y) + "; "
            return_string += "diff_mu_z: " + str(self.diff_mu_z) + "; "
        if return_string:
            return return_string[:-2]
        else:
            return "Empty"


class VibrationalanalysesharmonicBibliographies(models.Model):
    """Link between a harmonic vibrational analysis and its references (versioned)."""
    id = models.AutoField(primary_key=True)
    vibrationalanalysesarmonic = models.ForeignKey(VibrationalAnalysesHarmonic, on_delete = models.CASCADE)
    bibliography = models.ForeignKey(Bibliography, on_delete = models.CASCADE)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.SmallIntegerField(null=True, blank=True, verbose_name="Quality Index", default=0)
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        db_table = 'vibrationalanalysesharmonic_bibliographies' 
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()

        
class VibrationalAnalysesAnarmonicBibliographies(models.Model):
    """Link between an anharmonic analysis and its references."""
    id = models.AutoField(primary_key= True)
    vibrationalanalysisanarmonic = models.ForeignKey('VibrationalAnalysesAnarmonic', on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey('Bibliography', on_delete=models.DO_NOTHING)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.IntegerField(null=True, blank=True, verbose_name = "Quality Index")
    comments = models.TextField(blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'vibrationalanalysesanarmonic_bibliographies'
    def now(self, force=False):
        """Set time_stamp to now, if unset or if ``force`` (qchitool legacy; the node never writes)."""
        if force or not self.time_stamp:
            self.time_stamp = cf.datatimenow()
    def expire(self):
        """Expire this row, saving an active copy (``commonfunctions.dataexpire``; qchitool legacy)."""
        return cf.dataexpire(self)
    def expired(self, timecheck = None):
        """Whether the row had expired at ``timecheck`` (default: now)."""
        return cf.checkexpired(self, timecheck)
    expired.boolean = True
    objects = models.Manager() # The default manager.
    alive_objects = GenericModelNotExpiredManager()

class ElementSpeciesBasisSet(models.Model):
    """The basis set used for one atom in one task (table ``elementspecies_basisset``)."""
    elementspecies_basisset_id = models.AutoField(primary_key= True)
    basisset = models.ForeignKey('BasisSets', on_delete=models.DO_NOTHING)
    task = models.ForeignKey('Tasks', on_delete=models.DO_NOTHING)
    elementspecies = models.ForeignKey('ElementSpecies', on_delete=models.DO_NOTHING)
    
    class Meta:
        db_table = 'elementspecies_basisset'


#------------------------------------------------------------
# Photoabsorption spectra (tables written by qchitool, only read here; only
# the fields the node needs). Units in the database: eV, A^2, A^3.
#------------------------------------------------------------

TENSOR_COMPONENTS = ['%s_%s%s' % (part, i, j) for part in ('re', 'im') for i in 'xyz' for j in 'xyz']


class CrossSectionAnalyses(models.Model):
    """Spectrum computed from one set of time propagations ("raw" spectrum)."""
    crosssectionanalyses_id = models.AutoField(primary_key=True)
    state = models.ForeignKey(ElectronicStates, on_delete=models.DO_NOTHING)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.SmallIntegerField(null=True, blank=True, default=0)
    comments = models.TextField(blank=True)
    spectrum_settings = models.TextField(blank=True, default='')
    time_exp = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'crosssectionanalyses'
        managed = False


class CrossSectionAnalysesBibliographies(models.Model):
    """Link between a raw spectrum and its references."""
    id = models.AutoField(primary_key=True)
    crosssectionanalyses = models.ForeignKey(CrossSectionAnalyses, on_delete=models.DO_NOTHING)
    bibliography = models.ForeignKey(Bibliography, on_delete=models.DO_NOTHING)
    time_stamp = models.DateTimeField(null=True, blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'crosssectionanalyses_bibliographies'
        managed = False


class TabulatedCrossSections(models.Model):
    """One row of a raw spectrum: photon energy (eV), cross section (A^2), mean polarizability (A^3)."""
    cs_id = models.AutoField(primary_key=True)
    crosssectionanalyses = models.ForeignKey(CrossSectionAnalyses, on_delete=models.DO_NOTHING)
    number = models.IntegerField(null=True, blank=True)
    energy = models.FloatField(null=True, blank=True)
    avg_abs_coef = models.FloatField(null=True, blank=True)
    re_alpha = models.FloatField(null=True, blank=True)
    im_alpha = models.FloatField(null=True, blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'tabulatedcrosssections'
        managed = False


class TabulatedPolarizabilities(models.Model):
    """The polarizability tensor (A^3, 18 components) of a row of a raw spectrum."""
    tp_id = models.AutoField(primary_key=True)
    tabulatedcrosssections = models.ForeignKey(TabulatedCrossSections, on_delete=models.DO_NOTHING)
    time_exp = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'tabulatedpolarizabilities'
        managed = False


class JoinedCrossSectionAnalyses(models.Model):
    """Spectrum joined from two sets of propagations: without absorbing
    boundaries at low energy, with a CAP above the ionisation energy."""
    joined_id = models.AutoField(primary_key=True)
    state = models.ForeignKey(ElectronicStates, on_delete=models.DO_NOTHING)
    source = models.ForeignKey(CrossSectionAnalyses, on_delete=models.DO_NOTHING, related_name='joined_analyses')
    source_cap = models.ForeignKey(CrossSectionAnalyses, on_delete=models.DO_NOTHING, null=True, blank=True,
                                   related_name='joined_cap_analyses')
    method = models.CharField(max_length=200, blank=True, default='')
    ip = models.FloatField(null=True, blank=True)
    join_from = models.FloatField(null=True, blank=True)
    join_to = models.FloatField(null=True, blank=True)
    cap_fwhm = models.FloatField(null=True, blank=True)
    time_stamp = models.DateTimeField(null=True, blank=True)
    qual_index = models.SmallIntegerField(null=True, blank=True, default=0)
    time_exp = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'joinedcrosssectionanalyses'
        managed = False


class JoinedCrossSections(models.Model):
    """One row of a joined spectrum: energy (eV), cross section (A^2), polarizability (A^3), tensor."""
    jcs_id = models.AutoField(primary_key=True)
    joined = models.ForeignKey(JoinedCrossSectionAnalyses, on_delete=models.DO_NOTHING)
    number = models.IntegerField(null=True, blank=True)
    energy = models.FloatField(null=True, blank=True)
    avg_abs_coef = models.FloatField(null=True, blank=True)
    re_alpha = models.FloatField(null=True, blank=True)
    im_alpha = models.FloatField(null=True, blank=True)
    time_exp = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'joinedcrosssections'
        managed = False


for _component in TENSOR_COMPONENTS:
    for _model in (TabulatedPolarizabilities, JoinedCrossSections):
        models.FloatField(null=True, blank=True).contribute_to_class(_model, _component)
