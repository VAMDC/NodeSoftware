"""Run all the functional tests of the node; the exit status is the number of failing tests.

From the NodeSoftware tree, with a populated copy of the database:
``python nodes/oacagliari/node/functional_tests/run_all.py``.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = ["test_asofdate.py", "test_private_match.py", "test_spectra.py", "test_frame.py",
         "test_search_scope.py", "test_hyperpolarizability.py"]

failed = []
for name in TESTS:
    print("== %s" % name, flush=True)
    if subprocess.call([sys.executable, "-W", "ignore", os.path.join(HERE, name)], cwd=HERE) != 0:
        failed.append(name)
print("failed:", ", ".join(failed) if failed else "none")
sys.exit(len(failed))
