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
                   "select * where ((InchiKey = 'OWUIIEDAMOJWDP-UHFFFAOYSA-N'))",
                   # a state named in the query: all its photoabsorption spectra,
                   # with the complex polarizability tensors (neutral naphthalene)
                   "select * where MoleculeStateID = 4695",
                  ]

# Version of the node data/output (VOSI capabilities). The Query Store needs
# it changed at every change of the data or of their XSAMS form.
NODEVERSION = 7

# Only behind a proxy that always sets X-Forwarded-Proto itself: https
# addresses in the capabilities and in the availability.
#SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

from vamdcsecrets import *
