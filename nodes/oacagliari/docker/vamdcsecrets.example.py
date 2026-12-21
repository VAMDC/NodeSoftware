# VAMDC node: run-time settings of one installation. Copy to
# secrets/vamdcsecrets.py (mode 600), fill in, never commit it and never put it
# in an image: compose mounts it as nodes/oacagliari/vamdcsecrets.py.
# settings_docker.py imports it last, so any Django setting can be overridden
# here.
default_name = 'pahdata_develop_02'          # database name (in the image)
default_user = 'CHANGE-ME'                   # as in db-users.sql
default_password = 'CHANGE-ME'               # as in db-users.sql
SECRET_KEY = 'CHANGE-ME'                     # e.g. python3 -c "import secrets; print(secrets.token_urlsafe(50))"
CSRF_TRUSTED_ORIGINS = ['https://vamdc.example.org', 'http://vamdc.example.org']
# who receives the error reports of the node
ADMINS = (('VAMDC node administrator', 'admin@example.org'),)
EMAIL_HOST = 'localhost'
SERVER_EMAIL = DEFAULT_FROM_EMAIL = 'noreply@vamdc.example.org'
