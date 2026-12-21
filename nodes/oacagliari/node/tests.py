"""Django test entry point of the node, as in the NodeSoftware example node.

It only adds the generic tests of ``vamdctap``; the node has no tests of its
own here: the checks of the node's answers (XSAMS validity, AsOfDate,
repetitions, spectra) are not part of this repository yet.
"""

import sys
try:
    from django.utils.unittest import TestCase
except ImportError:
    from django.test import TestCase
try:    
    from django.utils import unittest
except ImportError:
    import unittest
from vamdctap import tests as vamdctests

# add database-specific tests here. See example below. 

class SimpleTest(TestCase):
    """Placeholder test case from the example node."""
    def test_basic_addition(self):
        """Placeholder test from the example node."""
        self.assertEqual(1 + 1, 2)


# Don't edit the following. It allows this module and the vamdc
# software tests to be run through the Django test runner.

def suite():
    """The test suite: the tests of this module and those of ``vamdctap``."""
    tsuite = unittest.TestSuite()
    tsuite.addTest(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
    tsuite.addTest(unittest.defaultTestLoader.loadTestsFromModule(vamdctests))
    
    return tsuite
