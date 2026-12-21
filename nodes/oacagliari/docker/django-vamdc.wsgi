import os
import sys

# NodeSoftware (vamdctap, ...) and the node directory (settings, urls, node),
# as in the NodeSoftware conventions: the node directory is on sys.path and
# its modules are imported by their plain names
sys.path.insert(0, "/var/www/wsgi/VAMDC/")
sys.path.insert(0, "/var/www/wsgi/VAMDC/nodes/oacagliari/")
os.environ["DJANGO_SETTINGS_MODULE"] = "settings"

from django.core.wsgi import get_wsgi_application
application = get_wsgi_application()
