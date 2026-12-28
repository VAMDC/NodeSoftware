"""Shared set-up of the functional tests of the node.

The tests send VSS2 queries through the code of the node (``vamdctap`` and
``node``) and compare the answers with the database. They need a copy of the
OA Cagliari database with data in it (a development stack, never the
production database): they read it, and the few that change rows do it in
a transaction that is always rolled back.

Importing this module sets up Django from the NodeSoftware tree that
contains it, with ``DJANGO_SETTINGS_MODULE`` (default
``nodes.oacagliari.settings``).
"""
import contextlib
import importlib
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NODEDIR = os.path.dirname(os.path.dirname(HERE))      # nodes/oacagliari
ROOT = os.path.dirname(os.path.dirname(NODEDIR))       # the NodeSoftware tree
# NODEDIR must come first: "settings_default" has to be the node's symlink
# (nodes/oacagliari/settings_default.py), whose BASE_PATH is the tree, not
# nodes/settings_default.py, whose BASE_PATH is the directory above the tree
# (there Django finds no template, e.g. for the TAP error document)
for path in (ROOT, os.path.dirname(NODEDIR), NODEDIR):
    if path in sys.path:
        sys.path.remove(path)
    sys.path.insert(0, path)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "nodes.oacagliari.settings")

import django  # noqa: E402
django.setup()

from django.conf import settings  # noqa: E402
from django.test import RequestFactory  # noqa: E402

settings.QUERY_STORE_ACTIVE = False
settings.ALLOWED_HOSTS = ["*"]

from vamdctap import views  # noqa: E402
from vamdctap.views import TAPQUERY, QUERYFUNC  # noqa: E402

M = QUERYFUNC.models
# the node package, imported under the name the settings give it (node or
# nodes.oacagliari.node): importing it under another name loads it twice
principal_frame = importlib.import_module(settings.NODEPKG + ".principal_frame")
NS = {"x": "http://vamdc.org/xml/xsams/1.0"}


class Checks:
    """Counts and prints the results of the checks of one test."""

    def __init__(self, name):
        self.name = name
        self.failures = []

    def __call__(self, label, condition, detail=""):
        print(("ok   " if condition else "FAIL ") + label + (("  [%s]" % (detail,)) if detail != "" else ""))
        if not condition:
            self.failures.append(label)
        return condition

    def done(self):
        print("%s: %d failures" % (self.name, len(self.failures)))
        return len(self.failures)


def results(query):
    """The dictionary of ``setupResults`` for a query, and the comments of the self-source."""
    request = RequestFactory().get("/tap/sync", {"REQUEST": "doQuery", "LANG": "VSS2",
                                                 "FORMAT": "XSAMS", "QUERY": query})
    request.token = "test"
    tap = TAPQUERY(request)
    with contextlib.redirect_stderr(io.StringIO()):   # the debug LOG() of the node
        r = QUERYFUNC.setupResults(tap)
    return r, getattr(tap, "selfsource_comments", "")


def xsams(query, method="get"):
    """Status, parsed XSAMS document (or None) and body of a query to /tap/sync."""
    import xml.etree.ElementTree as ET
    request = getattr(RequestFactory(), method)(
        "/tap/sync", {"LANG": "VSS2", "REQUEST": "doQuery", "FORMAT": "XSAMS", "QUERY": query})
    response = views.sync(request)
    body = b"".join(response.streaming_content) if response.streaming else response.content
    if response.status_code != 200 or not body:
        return response.status_code, None, body
    return response.status_code, ET.fromstring(body), body
