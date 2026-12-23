"""
Tests of the ExampleNode, run with "manage.py test".

They send queries through the same code as a live node and look at the
XSAMS that comes back. Adapt them to your own data: a handful of queries
with known answers is the cheapest way to notice that a change in
models.py, dictionaries.py or queryfunc.py broke something.
"""

import builtins
import threading
import time
from unittest import mock
from xml.etree import ElementTree

from django.db import connection
from django.test import TestCase
from vamdctap import views
from vamdctap.deadline import queryDeadline, QueryTimeout

import load_data

NS = '{http://vamdc.org/xml/xsams/1.0}'

class QueryTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        load_data.load_all()

    def query(self, query):
        response = self.client.get('/tap/sync', {'LANG': 'VSS2', 'FORMAT': 'XSAMS', 'QUERY': query})
        if response.streaming:
            response.body = b''.join(response.streaming_content)
        else:
            response.body = response.content
        return response

    def count(self, response, tag):
        return len(list(ElementTree.fromstring(response.body).iter(NS + tag)))

    def test_select_all(self):
        r = self.query("select all where AtomSymbol = 'Nb'")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['VAMDC-COUNT-RADIATIVE'], '19')
        self.assertEqual(r['VAMDC-COUNT-STATES'], '21')
        self.assertEqual(self.count(r, 'RadiativeTransition'), 19)
        self.assertEqual(self.count(r, 'AtomicState'), 21)
        # the self-reference to the query plus REF1 and REF2
        self.assertEqual(self.count(r, 'Source'), 3)

    def test_wavelength_range(self):
        r = self.query("select all where RadTransWavelength > 2700 and RadTransWavelength < 3000")
        self.assertEqual(self.count(r, 'RadiativeTransition'), 3)
        self.assertEqual(self.count(r, 'AtomicState'), 5)

    def test_logic(self):
        r = self.query("select all where AtomStateEnergy < 41000 "
                       "and (AtomIonCharge = 1 or AtomIonCharge = 5) "
                       "and not RadTransProbabilityLog10WeightedOscillatorStrength < -1")
        self.assertEqual(self.count(r, 'RadiativeTransition'), 5)

    def test_in_and_like(self):
        r = self.query("select all where AtomSymbol in ('Nb','Fe') and AtomSymbol like 'N%'")
        self.assertEqual(self.count(r, 'RadiativeTransition'), 19)

    def test_select_species(self):
        r = self.query("select species")
        self.assertEqual(self.count(r, 'Atom'), 1)
        self.assertEqual(self.count(r, 'RadiativeTransition'), 0)

    def test_no_match(self):
        r = self.query("select all where AtomSymbol = 'Fe'")
        self.assertEqual(r.status_code, 204)

    def test_unknown_restrictable(self):
        r = self.query("select all where NoSuchKeyword = 1")
        self.assertEqual(r.status_code, 400)

    def test_values_are_data(self):
        # A value must never be executed, whatever quotes it contains.
        r = self.query('''select all where AtomSymbol = 'x") or setattr(__import__("builtins"), "PWNED", 1) or Q(pk="1' ''')
        self.assertEqual(r.status_code, 204)
        self.assertFalse(hasattr(builtins, 'PWNED'))


ENDLESS = 'WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n) SELECT count(*) FROM n'

def run(sql):
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchone()

class LimitTest(TestCase):
    """What one request may cost."""

    def get(self, query="select all where AtomSymbol = 'Fe'", **kwargs):
        return self.client.get('/tap/sync', {'QUERY': query}, **kwargs)

    def test_one_long_statement(self):
        start = time.monotonic()
        with self.assertRaises(QueryTimeout):
            with queryDeadline(0.2):
                run(ENDLESS)
        self.assertLess(time.monotonic() - start, 5)

    def test_many_short_statements(self):
        with self.assertRaises(QueryTimeout):
            with queryDeadline(0.2):
                while True:
                    run('SELECT 1')

    def test_limit_ends_with_the_block(self):
        with queryDeadline(0.05):
            run('SELECT 1')
        time.sleep(0.1)
        self.assertEqual(run('WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n '
                             'WHERE i < 300000) SELECT count(*) FROM n'), (300000,))

    def test_other_errors_pass(self):
        with self.assertRaises(KeyError):
            with queryDeadline(10):
                raise KeyError()

    def test_timeout_response(self):
        with mock.patch.object(views, 'QUERY_TIMEOUT', 0.2), \
             mock.patch.object(views.QUERYFUNC, 'setupResults', lambda tap: run(ENDLESS)):
            r = self.get()
        self.assertEqual(r.status_code, 400)
        self.assertIn(b'took longer than', r.content)

    def test_query_length(self):
        with mock.patch.object(views.SQL, 'parseString') as parse:
            r = self.client.post('/tap/sync', {'QUERY': 'x' * (views.MAX_QUERY_LENGTH + 1)})
        self.assertEqual(r.status_code, 400)
        self.assertIn(b'QUERY is longer', r.content)
        parse.assert_not_called()

    def test_query_store(self):
        load_data.load_all()
        sent = []
        done = threading.Event()
        def post(url, params, timeout):
            sent.append(params)
            done.set()
            return mock.Mock(status_code=200)
        slots = threading.BoundedSemaphore(1)
        query = "select all where AtomSymbol = 'Nb'"
        with self.settings(QUERY_STORE_ACTIVE=True), \
             mock.patch.object(views, 'librequests', mock.Mock(post=post), create=True), \
             mock.patch.object(views, 'QUERY_STORE_SLOTS', slots), \
             mock.patch.object(views, 'TAPQUERY', wraps=views.TAPQUERY) as tapquery:
            self.assertEqual(self.get(query, HTTP_USER_AGENT='test').status_code, 200)
            self.assertTrue(done.wait(5))
            self.assertEqual(sent[0]['query'], query)
            self.assertEqual(tapquery.call_count, 1)
            self.assertTrue(slots.acquire(timeout=5))
            # no slot free: the client is answered, the notification dropped
            self.assertEqual(self.get(query, HTTP_USER_AGENT='test').status_code, 200)
        self.assertEqual(len(sent), 1)
