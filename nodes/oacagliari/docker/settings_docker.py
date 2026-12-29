#
# VAMDC-node config file
#
# You may customize your setup by copy&pasting the variables you want to 
# change from the default config file in nodes/settings_default.py to 
# this file. Try to only copy over things you really need to customize 
# and do *not* make any changes to settings_defaults.py directly. That 
# way you'll always have a sane default to fall back on (also, the 
# master file may change with updates).

import os
from settings_default import *
from vamdcsecrets import *
# SECRET_KEY must come from vamdcsecrets.py (the file mounted by compose at
# run time, secrets/wsgi/), not from settings_default.py, whose key is the
# public default of NodeSoftware (and is inside the published image).
import settings_default as _defaults
if SECRET_KEY == _defaults.SECRET_KEY:
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured('SECRET_KEY missing from vamdcsecrets.py')
del _defaults

# Comment out the following line once your node goes live.
# As long as this is set to True there will be additional
# logging output and performance will be slower.
# Off unless the container has VAMDC_DEBUG=1 (see the stack yaml): to turn
# it on temporarily in production, without rebuilding,
#   VAMDC_DEBUG=1 docker compose -f qchitool-pah-dev-stack.yaml up -d vamdc-pah
DEBUG = os.environ.get('VAMDC_DEBUG', '0') == '1'
# Request errors (with traceback) also to stderr (Apache error log) and to the
# node log, not only by mail to ADMINS, so they are visible with DEBUG off.
LOGGING['loggers']['django.request']['handlers'] = ['console', 'logfile', 'mail_admins']

###################################################
# Database connection
# Setting up the database type and information.
# Simplest for testing is sqlite3.
###################################################
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.mysql', # Add 'postgresql_psycopg2', 'postgresql', 'mysql', 'sqlite3' or 'oracle'.
        'NAME' : default_name,      #'NAME': 'pahdata_released_01', pahdata_develop_01                     # Or path to database file if using sqlite3.
        'USER': default_user,                      # Not used with sqlite3.
        'PASSWORD': default_password,                  # Not used with sqlite3.
        'HOST': 'mariadb-qchitool-pah-dev',                      # Set to empty string for localhost. Not used with sqlite3.
        'PORT': '',                      # Set to empty string for default. Not used with sqlite3.
    }
}

###############################################
# Admin information
# Who receives the error reports, and through which mail host: these belong
# to one installation, so the values here are placeholders. They are
# overridden by vamdcsecrets.py (imported at the end: ADMINS, and the mail
# server if wanted) and, with the highest priority, by the environment
# variables VAMDC_EMAIL_HOST, VAMDC_EMAIL_PORT, VAMDC_EMAIL_USE_TLS (1 or 0)
# and VAMDC_EMAIL_FROM (sender of the reports, SERVER_EMAIL and
# DEFAULT_FROM_EMAIL), when set and not empty (compose passes them from the
# .env file; see the end of this file). Without ADMINS no report is mailed;
# errors are still written to the node log.
###############################################
EMAIL_HOST = 'localhost'
EMAIL_PORT = 25
EMAIL_USE_TLS = False
SERVER_EMAIL = DEFAULT_FROM_EMAIL = 'root@localhost'
ADMINS = ()

###############################################
# Logging
# You can uncomment the following line and set
# the filename. Unless you do so, the log-file
# is called 'node.log' and resides in your
# systems TMP-directory
###############################################
# LOGGING['handlers']['logfile']['filename'] = '/some/path/mylog.log'

###############################################
# Example query
# Please comment out the following and adapt it
# to at least one meaingful query for your node.
###############################################
EXAMPLE_QUERIES = ["select * where ((MoleculeStoichiometricFormula = 'C10H8'))",
                    # naphthalene (the old example, OWUIIEDAMOJWDP-UHFFFAOYSA-N, is not in the database)
                    "select * where ((InchiKey = 'UFWIBTONFRDIAS-UHFFFAOYSA-N'))",
                    # a state named in the query: all its photoabsorption spectra, with the
                    # complex polarizability tensors (neutral naphthalene)
                    "select * where MoleculeStateID = 4695",
                   ]

TEMPLATE_LOADERS = (
#   'django.template.loaders.filesystem.load_template_source',
#    'django.template.loaders.app_directories.load_template_source',
#     'django.template.loaders.eggs.load_template_source',
        'django.template.loaders.filesystem.Loader', 
        'django.template.loaders.app_directories.Loader',
)

# Mirrors of the node: more accessURLs in the VOSI capabilities, from which
# the VAMDC registry learns them. Set only on the primary server, in its .env
# file (VAMDC_MIRRORS, comma-separated https://<mirror>/tap/ URLs) or as
# MIRRORS in vamdcsecrets.py; a mirror itself declares none.
MIRRORS = [u.strip() for u in os.environ.get('VAMDC_MIRRORS', '').split(',') if u.strip()]

# Notify the VAMDC Query Store of every answered query, so that it can
# give each one a citable identifier: on the public servers, the production
# node and its mirror (VAMDC_QUERY_STORE=1 in their .env file), never on the
# laptop. Requests without User-Agent are never notified.
QUERY_STORE_ACTIVE = os.environ.get('VAMDC_QUERY_STORE', '0') == '1'
# Time limit of the database work of one query (vamdctap/deadline.py), so that
# a very heavy query is answered with an error instead of keeping a worker
# busy without end: as the VALD node. 0 means no limit.
QUERY_TIMEOUT = int(os.environ.get('VAMDC_QUERY_TIMEOUT', '280') or 0)
# Public address of the TAP service of this copy (capabilities, self-Source,
# Query Store), e.g. https://vamdc-pah.oa-cagliari.inaf.it/tap/: when set,
# it is used instead of the Host header of the request, which a client
# chooses (vamdctap.views.getBaseURL).
DEPLOY_URL = os.environ.get('VAMDC_DEPLOY_URL', '') or None

# Version of the node data/output (VOSI capabilities). The Query Store needs
# it changed at every change of the data or of their XSAMS form.
# 2: 2026-11-16, formula without charge, time_stamp corrected, MoleculeStructure
#    (CML), StateEnergy in 1/cm, InChI= prefix, escaped attributes.
# 3: 2026-11-17, one MolecularState for each optimization + frequency
#    analysis pair (same geometry), with the energy of the optimization.
# 4: 2026-11-17, valid against the XSAMS 1.0 schema: Source Category from
#    the BibTeX type (a @misc, e.g. the Gaussian program, is a "report"),
#    SourceName from the BibTeX fields (no more the string "None").
# 5: 2026-11-18, repetitions of the same result (same species, multiplicity,
#    level of theory, code, kind of geometry): only the best is exported
#    (quality index of the calculation, then lowest energy), with an
#    Evaluation on StateEnergy and a comment listing the others, which
#    MoleculeStateID can still request.
# 6: 2026-12-16, photoabsorption spectra: cross section (Radiative,
#    AbsorptionCrossSection) and polarizability (Parameters of the state);
#    the recommended spectrum of each state, all of them (with the tensors)
#    for a state named with MoleculeStateID.
# 7: 2026-12-16, the long lists (energies, cross section, polarizability) are
#    written on several lines, a line for each row of a matrix; the comment of
#    the dynamic polarizability gives the sign of its imaginary part.
# 8: 2026-12-19, ChemicalName is the main name of the species (no more the
#    stored "Main; other; ...; "); MoleculeChemicalName is compared with each
#    name; radiativetransitions gives the cross sections; answers larger than
#    NODE_MAX_SIZE_MB are truncated (VAMDC-TRUNCATED).
# 9: 2026-12-20, the IR fundamentals of each state with normal modes are
#    radiative transitions (harmonic wavenumber, Einstein A, idealised
#    intensity in km/mol), with select * and radiativetransitions.
# 10: 2026-12-21, geometries, normal modes and polarizability tensors in the
#    principal-axis frame of the molecule, displacement vectors normalised
#    to 1 whatever the code; normal modes with methodRef and SourceRefs; the
#    best harmonic analysis of a state, all with MoleculeStateID, the ones
#    named with MethodID = 'harmonic<id>'.
# 11: 2026-12-28, static first hyperpolarizability of the states as
#    Parameters (norm of the vector part, beta_par, vector and tensor in the
#    principal-axis frame; from another repetition of a state only when its
#    geometry is the same, else norm and beta_par alone).
NODEVERSION = 11

# Author of the self-reference Source of every XSAMS document
SELF_SOURCE_AUTHOR = 'OA Cagliari PAH database, INAF - Osservatorio Astronomico di Cagliari'
# versionOfSoftware in the capabilities: the image and the deployed tree
# have no .git, so docker/stamp-version.sh writes the NodeSoftware branch and
# commit in NODESOFTWARE_VERSION, next to this file, before the build or the
# deploy bundle. Without that file the NodeSoftware default stays (the commit
# read with git, or 'unknown').
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           'NODESOFTWARE_VERSION'), encoding='utf-8') as _f:
        NODESOFTWARE_VERSION = _f.readline().strip()[:200] or NODESOFTWARE_VERSION
except OSError:
    pass

# The page for people at the root of the service (/tap/)
NODE_TITLE = 'OA Cagliari PAH node (VAMDC)'
NODE_DESCRIPTION = ('Computed molecular properties of polycyclic aromatic hydrocarbons '
                    'and related species (structures, energies, vibrational modes, IR '
                    'and electronic spectra, polarizabilities), from quantum chemistry '
                    'calculations: INAF - Osservatorio Astronomico di Cagliari, '
                    'in collaboration with IRAP (Toulouse).')
NODE_LINKS = [('Web interface of the database (QChITool)', 'https://qchitool-pah.oa-cagliari.inaf.it/'),
              ('Legacy PAH spectral database (static pages)', 'https://cosmicpah-qcals.oa-cagliari.inaf.it/')]

# Largest answer (estimated, MB): the molecules beyond it are left out and
# VAMDC-TRUNCATED gives the percentage of the matching molecules returned.
NODE_MAX_SIZE_MB = 30

# Behind the Apache proxy of the host: its https virtual host sets
# X-Forwarded-Proto (virtualhosts/set-forwarded-proto.sh), so that
# request.scheme, and the accessURL of the capabilities, are https there.
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Per-installation settings: the file mounted by compose at run time
# (secrets/wsgi/vamdcsecrets_new.py) can override any setting above, e.g.
# ADMINS and the e-mail settings for an independent copy.
from vamdcsecrets import *

# Environment variables have the last word, over vamdcsecrets.py: the mail
# server (placeholders under "Admin information"). A variable unset or empty
# changes nothing.
def _environ(name):
    return os.environ.get(name, '').strip() or None
if _environ('VAMDC_EMAIL_HOST'):
    EMAIL_HOST = _environ('VAMDC_EMAIL_HOST')
if _environ('VAMDC_EMAIL_PORT'):
    EMAIL_PORT = int(_environ('VAMDC_EMAIL_PORT'))
if _environ('VAMDC_EMAIL_USE_TLS'):
    EMAIL_USE_TLS = _environ('VAMDC_EMAIL_USE_TLS') == '1'
if _environ('VAMDC_EMAIL_FROM'):
    SERVER_EMAIL = DEFAULT_FROM_EMAIL = _environ('VAMDC_EMAIL_FROM')
