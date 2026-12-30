# Functional tests of the OA Cagliari node

These tests send VSS2 queries through the code of the node (`vamdctap` and
`node`, as a live node does) and compare the XSAMS answers with the
database. Unlike `../tests.py` (run by `manage.py test` on an empty test
database), they need a copy of the OA Cagliari database with data in it: a
development stack, never the production database. They only read it; the
checks that change rows (expiry, publication, a second harmonic analysis)
do it in a transaction that is always rolled back.

| File | What it checks |
|------|----------------|
| `test_asofdate.py` | AsOfDate snapshots and periods, rejected uses, expiry of a state, Last-Modified |
| `test_private_match.py` | a value of a private task does not make a species match a restriction |
| `test_spectra.py` | photoabsorption spectra, static and mean polarizabilities and tensors against the stored values, in the principal-axis frame |
| `test_frame.py` | geometries and normal modes in the principal-axis frame, displacement vectors normalised to 1 whatever the code; the best harmonic analysis of a state by default, all with MoleculeStateID, the ones named with MethodID |
| `test_search_scope.py` | a restriction on a state energy or a normal mode matches only the exported data by default; with `SearchScope = 'all'` every active public row, and the answer exports what matched; wrong uses of SearchScope are rejected |
| `test_hyperpolarizability.py` | static first hyperpolarizability: vector and tensor in the frame of the exported structure, against the stored components; a row of another repetition gives them only with the same geometry, and names its state; field strength in the Method; a row of a private task is not exported; expiry of a row is a change (needs qchitool migration 0026) |

Run them from the root of the NodeSoftware tree, as the user of the node,
with the settings of the node (default `nodes.oacagliari.settings`):

```bash
python nodes/oacagliari/node/functional_tests/run_all.py
```

or one of them, `python nodes/oacagliari/node/functional_tests/test_frame.py`.
Each prints one line per check (`ok` or `FAIL`) and exits with the number of
failures. Some checks refer to the data of the OA Cagliari database (dates of
insertion, charged species); with other data, change them.
