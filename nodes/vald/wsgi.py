
import os
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings")

# Read-only here and not in the settings, because the imports use those too
from django.conf import settings
db = settings.DATABASES['default']
db['NAME'] = 'file:%s?mode=ro' % db['NAME']

from django.core.wsgi import get_wsgi_application
application = get_wsgi_application()
