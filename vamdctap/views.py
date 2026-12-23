# -*- coding: utf-8 -*-
from django.shortcuts import render,get_object_or_404
from django.template import loader
from django.http import HttpResponseRedirect, HttpResponse, StreamingHttpResponse

import datetime
import uuid
from io import StringIO
import os, math, sys
from base64 import b64encode
randStr = lambda n: b64encode(os.urandom(int(math.ceil(0.75*n))))[:n]
import time
import threading

import logging
log=logging.getLogger('vamdc.tap')

from django.conf import settings
from importlib import import_module
from django.utils.http import http_date
from requests.utils import CaseInsensitiveDict as CaselessDict

if settings.QUERY_STORE_ACTIVE:
    try:
        import requests as librequests
    except:
        log.critical('settings.QUERY_STORE_ACTIVE is True but requests package is missing!')

QUERYFUNC = import_module(settings.NODEPKG+'.queryfunc')
DICTS = import_module(settings.NODEPKG+'.dictionaries')

# import helper modules that reside in the same directory
NODEID = CaselessDict(DICTS.RETURNABLES)['NodeID']
from .generators import *
from .sqlparse import SQL
from .deadline import queryDeadline, QueryTimeout

# Seconds that the database may take to select the data, before the output
# starts. No limit by default: what is too slow depends on the node.
QUERY_TIMEOUT = getattr(settings, 'QUERY_TIMEOUT', None)
# Characters; the time to parse a query grows with its length
MAX_QUERY_LENGTH = getattr(settings, 'MAX_QUERY_LENGTH', 20000)
# Notifications waiting for a slow Query Store, per process
QUERY_STORE_SLOTS = threading.BoundedSemaphore(50)

REQUESTABLES = [req.lower() for req in [\
 'AtomStates',
 'Atoms',
 'Collisions',
 'Environments',
 'Functions',
 'Methods',
 'MoleculeBasisStates',
 'MoleculeQuantumNumbers',
 'MoleculeStates',
 'Molecules',
 'NonRadiativeTransitions',
 'Particles',
 'Processes',
 'RadiativeCrossSections',
 'RadiativeTransitions',
 'Solids',
 'Sources',
 'Species',
 'States'] ]


# required by VAMDC-TAP since v12.07, which forbids text/xml for XSAMS
XSAMS_MIMETYPE = 'application/x-xsams+xml'
STREAM_CHUNK_SIZE = 64 * 1024

def allowCORS(response):
    """ Browser clients (portals, validators) can only read responses with this header """
    response['Access-Control-Allow-Origin'] = '*'
    return response

# This turns a 404 "not found" error into a TAP error-document
def tapNotFoundError(request, exception):
    text = 'Resource not found: %s'%request.path;
    document = loader.get_template('tap/TAP-error-document.xml').render({"error_message_text" : text})
    return allowCORS(HttpResponse(document, status=404, content_type='text/xml'))

# This turns a 500 "internal server error" into a TAP error-document
def tapServerError(request=None, status=500, errmsg=''):
    text = 'Error in TAP service: %s'%errmsg
    document = loader.get_template('tap/TAP-error-document.xml').render({"error_message_text" : text})
    return allowCORS(HttpResponse(document, status=status, content_type='text/xml'))

_warnedBaseURL = False

def getBaseURL(request):
    deploy = getattr(settings, 'DEPLOY_URL', None)
    if deploy:
        return deploy
    # request.scheme is only https behind a TLS-terminating proxy if
    # SECURE_PROXY_SSL_HEADER is set; DEPLOY_URL is the reliable way.
    url = '%s://%s%s/tap/' % (request.scheme, request.get_host(),
                              request.path.split('/tap',1)[0])
    global _warnedBaseURL
    if not _warnedBaseURL and request.scheme == 'http' and \
            request.get_host().split(':')[0] not in ('localhost', '127.0.0.1', '[::1]'):
        _warnedBaseURL = True
        log.warning('DEPLOY_URL is not set; advertising %s as this node\'s address. '
                    'If clients reach the node via https or another host name, '
                    'set DEPLOY_URL in settings.py.' % url)
    return url

def getFormatLastModified(lastmodified):
    # an aware datetime (e.g. from the database with USE_TZ) already knows
    # its time zone: mktime() would read its fields as local time
    if isinstance(lastmodified, datetime.datetime) and lastmodified.tzinfo is not None:
        return http_date(lastmodified.timestamp())
    return http_date(time.mktime(lastmodified.timetuple()))


class TAPQUERY(object):
    """
    This class holds the query, does some validation
    and triggers the SQL parser.
    """
    def __init__(self,request):
        if 'X_REQUEST_METHOD' in request.META: # workaround for mod_wsgi
            self.XRequestMethod = request.META['X_REQUEST_METHOD']
        self.HTTPmethod = request.method
        self.isvalid = True
        self.errormsg = ''
        self.token = request.token
        try:
            self.request=CaselessDict(dict(request.GET or request.POST))
        except Exception as e:
            self.isvalid = False
            self.errormsg = 'Could not read argument dict: %s'%e
            log.error(self.errormsg)

        if self.isvalid:
            self.validate()

        self.fullurl = getBaseURL(request) + 'sync?' + request.META.get('QUERY_STRING')

    def validate(self):
        try:
            self.lang = self.request['LANG'][0]
            self.lang = self.lang.lower()
            log.info(self.lang)
        except:
            log.debug('LANG is empty, assuming VSS2')
            self.lang='vss2'
        else:
            if self.lang not in ('vss1','vss2'):
                self.errormsg += 'Only LANG=VSS1 or LANG=VSS2 is supported.\n'

        try: 
            self.query = self.request['QUERY'][0]
        except: 
            self.errormsg += 'Cannot find QUERY in request.\n'
        else:
            if len(self.query) > MAX_QUERY_LENGTH:
                self.errormsg += 'QUERY is longer than %d characters.\n' % MAX_QUERY_LENGTH
                self.isvalid = False
                return

        try:
            self.format = self.request['FORMAT'][0]
            self.format = self.format.lower()
        except:
            log.debug('FORMAT is empty, assuming XSAMS')
            self.format='xsams'
        else:
            if self.format != 'xsams':
                log.debug('Requested FORMAT is not XSAMS, letting it pass anyway.')
        try: self.parsedSQL=SQL.parseString(self.query,parseAll=True)
        except: # if this fails, we're done
            self.errormsg += 'Could not parse the SQL query string: %s\n'%getattr(self,'query',None)
            self.isvalid=False
            return

        self.requestables = set()
        self.where = self.parsedSQL.where
        if self.parsedSQL.columns[0] not in ('*', 'ALL'):
            for r in self.parsedSQL.columns[0]:
                r = r.lower()
                if r not in REQUESTABLES:
                    self.errormsg += 'Unknown Requestable: %s\n' % r
                else:
                    self.requestables.add(r)

            if 'species' in self.requestables:
                self.requestables.add('atoms')
                self.requestables.add('molecules')
                self.requestables.add('particles')
                self.requestables.add('solids')
            if 'states' in self.requestables:
                self.requestables.add('atomstates')
                self.requestables.add('moleculestates')
            if 'atomstates' in self.requestables:
                self.requestables.add('atoms')
            if 'moleculestates' in self.requestables:
                self.requestables.add('molecules')
            if 'moleculequantumnumbers' in self.requestables:
                self.requestables.add('molecules')
                self.requestables.add('moleculestates')
            if 'moleculebasisstates' in self.requestables:
                self.requestables.add('molecules')
                self.requestables.add('moleculestates')
            if 'processes' in self.requestables:
                self.requestables.add('radiativecrosssections')
                self.requestables.add('radiativetransitions')
                self.requestables.add('nonradiativetransitions')
                self.requestables.add('collisions')
            # Always return sources, methods, functions for now.
            self.requestables.add('sources')
            self.requestables.add('functions')
            self.requestables.add('methods')

        if self.errormsg:
            self.isvalid=False

    def __str__(self):
        return '%s'%self.query

def addHeaders(headers,request,response):
    HEADS=['COUNT-SOURCES',
           'COUNT-ATOMS',
           'COUNT-MOLECULES',
           'COUNT-SPECIES',
           'COUNT-STATES',
           'COUNT-COLLISIONS',
           'COUNT-RADIATIVE',
           'COUNT-NONRADIATIVE',
           'TRUNCATED',
           'APPROX-SIZE',
           'REQUEST-TOKEN']

    headers = CaselessDict(headers)

    headlist_asString=''
    for h in HEADS:
        # a None value means "not applicable" (e.g. TRUNCATED when the result
        # is complete): no header, rather than the string "None"
        if h in headers and headers[h] is not None:
            response['VAMDC-'+h] = '%s'%headers[h]
            headlist_asString += 'VAMDC-'+h+', '

    response['Access-Control-Allow-Origin'] = '*'
    response['Access-Control-Expose-Headers'] = headlist_asString[:-2]

    lastmod = headers.get('LAST-MODIFIED')
    if not lastmod and hasattr(settings,'LAST_MODIFIED'):
        lastmod=settings.LAST_MODIFIED

    if isinstance(lastmod,datetime.date):
        response['Last-Modified'] = getFormatLastModified(lastmod)
    elif isinstance(lastmod,str):
        response['Last-Modified'] = lastmod
    else:
        pass

    return response

def CORS_request(request):
    """ Allow cross-server requests http://www.w3.org/TR/cors/ """
    log.info('CORS-Request from %s'%(request.META['REMOTE_ADDR']))
    response = HttpResponse('', status=200)
    response['Access-Control-Allow-Origin'] = '*'
    response['Access-Control-Allow-Methods'] = 'HEAD'
    response['Access-Control-Allow-Headers'] = 'VAMDC'

    return response

# Decorator for sync() for logging to the central service
def logCentral(sync):
    def wrapper(request, *args, **kwargs):
        response = sync(request, *args, **kwargs)
        #log the request in the query store
        #if the request comes from the query store it is ignored
        user_agent = request.META.get('HTTP_USER_AGENT')
        if request.method in ['GET', 'HEAD'] and \
           response.status_code == 200 and \
           user_agent not in (settings.QUERY_STORE_USER_AGENT, None) and \
           settings.QUERY_STORE_ACTIVE:
            logdata = {
                        # request unique ID
                       'secret': 'vamdcQS',
                       'queryToken': request.token,
                       'accededResource': getBaseURL(request),
                       'resourceVersion': settings.NODEVERSION,
                       'userEmail': '',   # not used in this context
                       'usedClient': user_agent,
                       'accessType': request.method,   # HEAD or GET
                       'outputFormatVersion': settings.VAMDC_STDS_VERSION,
                       'dataURL': "%ssync?%s"%(getBaseURL(request), request.META['QUERY_STRING']),
                       'query' :  str(request.tap)
                       }
            # don't let a slow Query Store hold up the response
            if QUERY_STORE_SLOTS.acquire(blocking=False):
                threading.Thread(target=sendToQueryStore, args=(logdata,),
                                 daemon=True).start()
            else:
                log.warning('Query Store too slow, not notified of: %s' % request.token)
        return response
    return wrapper

def sendToQueryStore(logdata):
    try:
        if settings.DEBUG:
            log.info('Sending to Query Store: URL=%s' % settings.QUERY_STORE_URL)
            log.info('Query Store payload: %s' % logdata)
        logreq = librequests.post(settings.QUERY_STORE_URL,
            params=logdata, timeout=(5, 300))
        if settings.DEBUG:
            log.info('Query Store response: status=%s' % logreq.status_code)
    except librequests.exceptions.ReadTimeout:
        # the Query Store often registers the entry but acknowledges slowly
        log.info('Query Store sent, but no reply: %s' % logdata['queryToken'])
    except Exception as e:
        log.warning('Query Store unreachable! %s'%e)
    else:
        if logreq.status_code != 200:
          log.warning('Query Store returned code: %s' % logreq.status_code)
          log.debug('QS reply text:\n%s' % logreq.text)
    finally:
        QUERY_STORE_SLOTS.release()


@logCentral
def sync(request):

    request.token = "%s:%s:%s" % (settings.NODENAME, uuid.uuid4(), request.method.lower())

    if request.method=='OPTIONS':
        return CORS_request(request)

    log.info('Request from %s: %s'%(request.META['REMOTE_ADDR'], request.GET or request.POST))
    tap = request.tap = TAPQUERY(request)
    if not tap.isvalid:
        emsg = 'TAP-Request invalid: %s'%tap.errormsg
        # the client's mistake, not ours: below ERROR, so that it is not mailed to ADMINS
        log.warning('%s [%s from %s, User-Agent: %s]', ' '.join(emsg.split()), request.method,
                    request.META.get('HTTP_X_FORWARDED_FOR') or request.META.get('REMOTE_ADDR'),
                    request.META.get('HTTP_USER_AGENT'))
        return tapServerError(status=400,errmsg=emsg)

    # if the requested format is not XSAMS, hand over to the node QUERYFUNC
    if tap.format != 'xsams' and hasattr(QUERYFUNC,'returnResults'):
        log.debug("using custom QUERYFUNC.returnResults(tap)")
        return QUERYFUNC.returnResults(tap)
    # a node without returnResults() only writes XSAMS: another FORMAT is an
    # error, rather than an XSAMS document under another name
    if tap.format != 'xsams':
        return tapServerError(status=400, errmsg='FORMAT=%s is not supported by this node, only XSAMS.' % tap.format)

    # otherwise, setup the results and build the XSAMS response here
    try:
        with queryDeadline(QUERY_TIMEOUT):
            querysets = QUERYFUNC.setupResults(tap)
    except QueryTimeout:
        emsg = 'The query took longer than %s seconds. Please restrict it further.' % QUERY_TIMEOUT
        log.warning('%s %s' % (emsg, ' '.join(tap.query.split())))
        return tapServerError(status=400, errmsg=emsg)
    except Exception as err:
        emsg = 'Query processing in setupResults() failed: %s'%err
        log.debug(emsg)
        return tapServerError(status=400,errmsg=emsg)

    if not querysets:
        log.info('setupResults() gave something empty. Returning 204.')
        return allowCORS(HttpResponse('', status=204))

    log.debug('Requestables: %s'%tap.requestables)

    # HEAD: the headers only (counts, size, truncation), without building the
    # document. Apache must pass HEAD as it is (WSGIMapHEADToGET Off), or the
    # view sees a GET and the whole document is generated and thrown away.
    if request.method == 'HEAD':
        response = HttpResponse('', content_type=XSAMS_MIMETYPE)
        headers = querysets.get('HeaderInfo') or {}
        headers["REQUEST-TOKEN"] = request.token
        response = addHeaders(headers, request, response)
        try:
            if float(response['VAMDC-APPROX-SIZE']) == 0.0:
                response.status_code = 204
        except (KeyError, ValueError):
            pass
        return response

    if hasattr(QUERYFUNC,'customXsams'):
        log.debug("using QUERYFUNC.customXsams as generator")
        generator = QUERYFUNC.customXsams(tap=tap,**querysets)
    else:
        generator = Xsams(tap=tap,**querysets)

    def safe_generator():
        # The generators yield thousands of tiny (often empty) strings. Passed on
        # one by one, each is a write through the WSGI server and the proxy, and
        # Caddy's encode never compresses a stream whose first write is short.
        buf, size = [], 0
        try:
            for chunk in generator:
                if isinstance(chunk, str):
                    chunk = chunk.encode(settings.DEFAULT_CHARSET)
                buf.append(chunk)
                size += len(chunk)
                if size >= STREAM_CHUNK_SIZE:
                    yield b''.join(buf)
                    buf, size = [], 0
            if buf:
                yield b''.join(buf)
        except GeneratorExit:
            log.info("Client disconnected during XML generation")
            return

    log.debug('Generator set up, handing it to HttpResponse.')
    response=StreamingHttpResponse(safe_generator(),content_type=XSAMS_MIMETYPE)
    response['Content-Disposition'] = 'attachment; filename=%s-%s.%s'%(NODEID,
        datetime.datetime.now().isoformat(), tap.format)

    headers = querysets.get('HeaderInfo') or {}
    headers["REQUEST-TOKEN"] = request.token

    response=addHeaders(headers,request,response)
    # Override with empty response if result is empty
    if 'VAMDC-APPROX-SIZE' in response:
        try:
            size = float(response['VAMDC-APPROX-SIZE'])
            if size == 0.0:
                log.info('Empty result')
                response.status_code=204
                return response
        except: pass

    return response



def cleandict(indict):
    """
    throw out some keys
    """
    return {k:v for k,v in indict.items() if (v and not '.' in k)}


def capabilities(request):
    c = {"accessURL" : getBaseURL(request),
                                 "RESTRICTABLES" : cleandict(DICTS.RESTRICTABLES),
                                 "RETURNABLES" : cleandict(DICTS.RETURNABLES),
                                 "STANDARDS_VERSION" : settings.VAMDC_STDS_VERSION,
                                 "SOFTWARE_VERSION" : settings.NODESOFTWARE_VERSION,
                                 "EXAMPLE_QUERIES" : settings.EXAMPLE_QUERIES,
                                 "MIRRORS" : settings.MIRRORS,
                                 "APPS" : settings.VAMDC_APPS,
                                 }
    return allowCORS(render(request, template_name='tap/capabilities.xml', context=c, content_type='text/xml'))


from django.db import connection
def dbConnected():
    try:
        cursor=connection.cursor()
        return ('true', 'service is available, database is connected.')
    except Exception as e:
        log.error('DB connection failed: ' + str(e))
        return ('false', 'database is not connected')

def availability(request):
    (status, message) = dbConnected()
    c={"accessURL" : getBaseURL(request), 'ok' : status, 'message' : message}
    return allowCORS(render(request, template_name='tap/availability.xml', context=c, content_type='text/xml'))

def nodeinfo(request):
    """ A page for people, at the root of the TAP service (e.g. /tap/).

    It shows in a browser what capabilities and availability say to
    machines: the access URLs (mirrors included), the versions, the sample
    queries (as links to sync), the restrictables and returnables and
    whether the database is reachable. Plain HTML from the server, with no
    XSLT or JavaScript; the links are relative, so they keep the scheme
    (http or https) and the host of the request. The standard endpoints
    stay pure XML.

    Optional settings: NODE_TITLE, NODE_DESCRIPTION (plain text) and
    NODE_LINKS, a list of (label, URL) pairs, e.g. the node's own web site.
    """
    from urllib.parse import urlencode
    (status, message) = dbConnected()
    queries = [{'query': q,
                'url': 'sync?' + urlencode({'LANG': 'VSS2', 'FORMAT': 'XSAMS', 'QUERY': q})}
               for q in getattr(settings, 'EXAMPLE_QUERIES', []) or []]
    c = {"accessURL": getBaseURL(request),
         "NODEID": NODEID,
         "TITLE": getattr(settings, 'NODE_TITLE', None) or 'VAMDC node %s' % NODEID,
         "DESCRIPTION": getattr(settings, 'NODE_DESCRIPTION', ''),
         "LINKS": getattr(settings, 'NODE_LINKS', []),
         "MIRRORS": settings.MIRRORS,
         "STANDARDS_VERSION": settings.VAMDC_STDS_VERSION,
         "SOFTWARE_VERSION": settings.NODESOFTWARE_VERSION,
         "QUERIES": queries,
         "RESTRICTABLES": sorted(cleandict(DICTS.RESTRICTABLES)),
         "RETURNABLES": sorted(cleandict(DICTS.RETURNABLES)),
         "APPS": settings.VAMDC_APPS,
         "ok": status == 'true',
         "message": message,
         }
    return render(request, template_name='tap/node-info.html', context=c)

def tables(request):
    c={"column_names_list" : DICTS.RETURNABLES.keys(), 'baseURL' : getBaseURL(request)}
    return allowCORS(render(request, template_name='tap/VOSI-tables.xml', context=c, content_type='text/xml'))

