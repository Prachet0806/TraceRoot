from phase2pkg import calc, scenario


def test_add():
    assert calc.add(2, 3) == 5


def test_assertion():
    expected = 5 if scenario.current() == "assertion" else 4
    assert calc.add(2, 2) == expected


def test_multijob_describe():
    expected = "odd" if scenario.current() == "multijob" else "even"
    assert calc.describe(4)["parity"] == expected


def test_rerun_recovers():
    failing = scenario.current() == "rerun" and scenario.run_attempt() == 1
    assert not failing, "phase2 rerun scenario fails on attempt 1 only"
