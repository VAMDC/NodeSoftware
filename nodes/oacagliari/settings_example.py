#
# VAMDC node OA-Cagliari/PAH: example of settings.py (copy it to settings.py).
#
# The database is that of qchitool, only read by the node. What belongs to one
# installation is in vamdcsecrets.py, next to this file and never committed:
# default_name, default_user, default_password, SECRET_KEY, and any setting
# below that has to be different there (it is imported again at the end).
#
from settings_default import *
from vamdcsecrets import *

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.mysql',
        'NAME': default_name,
        'USER': default_user,
        'PASSWORD': default_password,
        'HOST': 'localhost',
        'PORT': '',
    }
}

ADMINS = (('Admin Name', 'name@mail.net'),)

EXAMPLE_QUERIES = ["select * where ((MoleculeStoichiometricFormula = 'C10H8'))",
                   "select * where ((InchiKey = 'UFWIBTONFRDIAS-UHFFFAOYSA-N'))",
                   # a state named in the query: all its photoabsorption spectra,
                   # with the complex polarizability tensors (neutral naphthalene)
                   "select * where MoleculeStateID = 4695",
                  ]

# Version of the node data/output (VOSI capabilities). The Query Store needs
# it changed at every change of the data or of their XSAMS form.
# 10: 2026-12-21, geometries, normal modes and polarizability tensors in the
#    principal-axis frame of the molecule, displacement vectors normalised
#    to 1 whatever the code; normal modes with methodRef and SourceRefs; the
#    best harmonic analysis of a state, all with MoleculeStateID, the ones
#    named with MethodID = 'harmonic<id>'.
NODEVERSION = 10

# Author of the self-reference Source of every document.
SELF_SOURCE_AUTHOR = 'OA Cagliari PAH database, INAF - Osservatorio Astronomico di Cagliari'

# Answers larger than this (MB, estimated) are truncated: the headers say so.
NODE_MAX_SIZE_MB = 30

# Notify the VAMDC Query Store of every data request (public servers only).
#QUERY_STORE_ACTIVE = True

# Mirrors of this node, also announced in the VOSI capabilities.
#MIRRORS = ['https://mirror.example.org/tap/']

# Only behind a proxy that always sets X-Forwarded-Proto itself: https
# addresses in the capabilities and in the availability.
#SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

from vamdcsecrets import *
