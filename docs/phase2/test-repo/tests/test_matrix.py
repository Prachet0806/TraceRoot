import os

from phase2pkg import calc, scenario


def test_matrix_shard():
    shard = os.environ.get("PHASE2_SHARD", "b")
    expected = 3 if scenario.current() == "matrix" and shard == "a" else 2
    assert calc.add(1, 1) == expected
