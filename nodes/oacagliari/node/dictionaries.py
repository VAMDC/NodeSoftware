"""Mapping between the VAMDC dictionary and the node's objects.

NodeSoftware reads two dictionaries from this module:

``RETURNABLES``
    For each VAMDC dictionary keyword written in the XSAMS output, where the
    value comes from: ``'Object.attribute'`` or ``'Object.method()'``, where
    ``Object`` is the singular of a list returned by
    ``queryfunc.setupResults`` (``Molecule`` / ``MolecularSpecies``,
    ``MoleculeState``, ``NormalMode``, ``MoleculeStructure``, ``Method``,
    ``Source``, ``RadCros`` (``spectra.Spectrum``), ``RadTran``
    (``radtrans.IRFundamental``), ``Parameter``
    (``spectra.Parameter``)). A value without a dot is written as a
    constant (units, NodeID, fixed descriptions).

``RESTRICTABLES``
    For each VAMDC keyword accepted in the WHERE clause of a query, the
    Django lookup path from :class:`~.node.models.MolecularSpecies` that it
    filters. The keys are also declared in the VOSI capabilities.

Units in the output: state energies 1/cm (converted from hartree in
``queryfunc``), harmonic frequencies MHz (stored in cm-1), IR intensities
km/mol, photon energies eV, cross sections Mb, polarizabilities atomic units
(bohr^3), transition wavenumbers 1/cm, Einstein A 1/s.
"""

RETURNABLES = {
'NodeID':'OACagliari',
'MethodID':'Method.id',
'MethodCategory':'Method.category',
'MethodSourceRef':'Method.SourcesRef',
'MethodDescription':'Method.description',

#'AtomMass':'Atom.standard_atomic_weight',
#'AtomMassNumber':'Atom.atomic_mass',
#'AtomSymbol':'Atom.symbol',
#'MethodDescription': 'Method.category',
'MoleculeChemicalName':'MolecularSpecies.main_name()',
'MoleculeInchi':'MolecularSpecies.standard_inchi()',
'MoleculeInchiKey':'MolecularSpecies.inchikey',
'MoleculeIonCharge':'MolecularSpecies.charge',
'MoleculeComment': 'MolecularSpecies.comments',
'MoleculeMolecularWeight':'MolecularSpecies.molweight()',
'MoleculeMolecularWeightUnit': "amu",
#'MoleculeQnCase':'MoleQNs.',
'MoleculeSpeciesID':'MolecularSpecies.pk',
"MoleculeStateEnergyOrigin": 'MoleculeState.StateEnergyOrigin', #"assuming zero at infinity",
'MoleculeStateEnergy':'MoleculeState.energy_cm', # set in queryfunc, from hartree
'MoleculeStateEnergyMethod':'MoleculeState.energymethod', #kkk
'MoleculeStateEnergyRef' : 'MoleculeState.StateEnergySourceRef', #kkk electronic state
# repetitions of the same result (queryfunc.select_repetitions)
'MoleculeStateEnergyComment': 'MoleculeState.energy_comment',
'MoleculeStateEnergyEval': 'MoleculeState.energy_eval',
'MoleculeStateEnergyEvalRecommended': 'MoleculeState.energy_eval_recommended',
'MoleculeStateAuxillary' : 'MoleculeState.stateauxillary',

'MoleculeStateEnergyUnit':'1/cm', # VAMDC dictionary unit; the database stores hartree
'MoleculeStateDescription': 'MoleculeState.description',
'MoleculeStateID':'MoleculeState.state_id',
'MoleculeOrdinaryStructuralFormula':'MolecularSpecies.OrdinaryStructuralFormula()',
'MoleculeStoichiometricFormula':'MolecularSpecies.formula',
'MoleculeStructure': "MolecularSpecies.MoleculeStructures", # list, one per state
'MoleculeStructureMethod': "MoleculeStructure.MoleculeStructureMethod", #kkk
'MoleculeStructureSourceRef': "MoleculeStructure.MoleculeStructureSourceRef", #kkk electronic state

#Normal Modes
'MoleculeNormalModes': 'MolecularSpecies.NormalModes', #'Molecule.',
'MoleculeNormalModeMethod' : 'NormalMode.NormalModesMethod',  # read by makePrimaryType (was ...ModesMethod, never written)
'MoleculeNormalModeRef' : 'NormalMode.NormalModesSourceRef',  # SourceRefs of the analysis (was ...ModesRef, never written)
'MoleculeNormalModeElectronicState': 'NormalMode.electronicstate', #'Molecule.',
'MoleculeNormalModePointGroupSymmetry': 'NormalMode.pointgroupsymmetry', #'Molecule.',
'MoleculeNormalModeID' : 'NormalMode.normalmodeidtype',
'MoleculeNormalModeHarmonicFrequency' : 'NormalMode.HarmonicFrequency',#[0].HarmonicFrequency
'MoleculeNormalModeHarmonicFrequencyUnit' : "MHz",
'MoleculeNormalModeIntensity' : 'NormalMode.intensity',
'MoleculeNormalModeIntensityUnit' : "km/mol", 
'MoleculeNormalModeDisplacementVectorX3' : 'NormalMode.displacementvectorsx',
'MoleculeNormalModeDisplacementVectorY3' : 'NormalMode.displacementvectorsy',
'MoleculeNormalModeDisplacementVectorZ3' : 'NormalMode.displacementvectorsz',
'MoleculeNormalModeDisplacementVectorRef' : 'NormalMode.displacementvectorselementref',
'MoleculeNormalModeDisplacementVectorsUnit' : 'unitless', # Cartesian displacements normalised to 1, principal-axis frame (principal_frame.py)

# Photoabsorption spectra (spectra.py): cross section as a process, polarizability
# as parameters of the state
'CrossSectionID': 'RadCros.id',
'CrossSectionMethod': 'RadCros.method',
'CrossSectionRef': 'RadCros.refs',
'CrossSectionComment': 'RadCros.comment',
'CrossSectionDescription': 'RadCros.description',
'CrossSectionSpecies': 'RadCros.species_id',
'CrossSectionState': 'RadCros.state_id',
'CrossSectionX': 'RadCros.energies()',
'CrossSectionXName': 'photon energy',
'CrossSectionXUnit': 'eV',
'CrossSectionY': 'RadCros.sigma()',
'CrossSectionYName': 'photoabsorption cross section',
'CrossSectionYUnit': 'Mb',
# IR fundamentals (radtrans.py)
'RadTransID': 'RadTran.id',
'RadTransComment': 'RadTran.comment',
'RadTransRefs': 'RadTran.refs',
'RadTransWavenumber': 'RadTran.wavenumber',
'RadTransWavenumberUnit': '1/cm',
'RadTransWavenumberMethod': 'RadTran.method',
'RadTransLowerStateRef': 'RadTran.lower_state',
'RadTransSpeciesRef': 'RadTran.species',
'RadTransProbabilityA': 'RadTran.einstein_a',
'RadTransProbabilityAUnit': '1/s',
'RadTransProbabilityAMethod': 'RadTran.method',
'RadTransProbabilityIdealisedIntensity': 'RadTran.intensity',
'RadTransProbabilityIdealisedIntensityUnit': 'km/mol',
'RadTransProbabilityIdealisedIntensityMethod': 'RadTran.method',
'RadTransProbabilityMultipole': 'E1',
'RadTransUserDefinition': 'IR fundamental, double harmonic approximation',
'MoleculeStateParametersMethod': 'Parameter.method',
'MoleculeStateParametersRef': 'Parameter.refs',
'MoleculeStateParametersComment': 'Parameter.comment',
'MoleculeStateParametersName': 'Parameter.name',
'MoleculeStateParameterValueData': 'Parameter.value()',
'MoleculeStateParameterValueDataUnit': 'au',
'MoleculeStateParameterMatrix': 'Parameter.matrix()',
'MoleculeStateParameterMatrixUnits': 'au',
'MoleculeStateParameterMatrixRowRefs': 'Parameter.rows()',
'MoleculeStateParameterMatrixColRefs': 'Parameter.columns',
'MoleculeStateParameterMatrixNrows': 'Parameter.nrows()',
'MoleculeStateParameterMatrixNcols': 'Parameter.ncols()',
'MoleculeStateParameterMatrixForm': 'arbitrary',
'MoleculeStateParameterMatrixValues': 'real',

'Sources' : 'Source' ,
"Authors" : "Author",
'SourceAuthors':'Source.Authors',
#'SourceCategory':'Source.category',
'SourceID':'Source.SourceID',
'SourceAuthorName':'Source.author_list()',
'SourceCategory':'Source.Category',
'SourcePageBegin':'Source.PageBegin',
'SourcePageEnd':'Source.PageEnd',
'SourceName':'Source.SourceName',
'SourceTitle':'Source.Title',
'SourceURI':'Source.URI',
'SourceDOI':'Source.DOI',
'SourceArticleNumber':'Source.ArticleNumber',
'SourceVolume':'Source.Volume',
'SourceYear':'Source.Year',

}



RESTRICTABLES = { 
# AsOfDate is handled by queryfunc.extract_time_window(), not as a filter on
# this field: the entry declares the restrictable (VOSI capabilities) and
# lets the initial syntax check of the query pass
'AsOfDate':'time_stamp',
#'AtomMass':'elementspecies__element__standard_atomic_weight',
#'AtomMassNumber':'elementspecies__element__atomic_mass',
#'AtomSymbol':'elementspecies__element__symbol',
'MoleculeChemicalName':'name',
'Inchi':'inchi',
'InchiKey':'inchikey',
'IonCharge':'charge',
# a state belongs to a molecule through its task
'MoleculeStateEnergy':'tasks__electronicstates__total_energy',
'MoleculeStateID':'tasks__electronicstates__state_id',
'MoleculeStoichiometricFormula':'formula',
#'MoleculeMolecularWeight':'totalmolweight',
'MoleculeNormalModeHarmonicFrequency' : 'tasks__electronicstates__vibrationalanalysesharmonic__tabulatedvibrations__frequency',
'MoleculeNormalModeIntensity' : 'tasks__electronicstates__vibrationalanalysesharmonic__tabulatedvibrations__ir_intensity',
# MethodID = 'harmonicN' (or IN (...)): the harmonic analysis N, the one with
# Method id M<NodeID>-harmonicN in the output (queryfunc.harmonic_method_q);
# only this form is accepted, other Method ids match nothing
'MethodID' : 'tasks__electronicstates__vibrationalanalysesharmonic__vibrationalanalysesharmonic_id',
# SearchScope = 'all': the restrictions on states and normal modes match every
# active public row, and the answer exports all of them; default 'exported':
# only the rows the answer exports (queryfunc.extract_search_scope). Handled
# there, as AsOfDate; the entry declares the restrictable
'SearchScope': 'time_stamp',
}



# Do not edit or remove these three lines
#from vamdctap.caselessdict import CaselessDict
#RETURNABLES = CaselessDict(RETURNABLES)
#RESTRICTABLES = CaselessDict(RESTRICTABLES)

