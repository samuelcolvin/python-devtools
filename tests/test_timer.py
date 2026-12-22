import io

import pytest

from devtools import debug, timer
from devtools.timer import Timer


def test_simple(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(timer, 'perf_counter', iter([1.0, 1.01]).__next__)
    f = io.StringIO()
    t = debug.timer(name='foobar', file=f)
    with t:
        pass
    assert f.getvalue() == 'foobar: 0.010s elapsed\n'


def test_multiple(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(timer, 'perf_counter', iter([1.0, 1.001, 2.0, 2.002, 3.0, 3.003]).__next__)
    f = io.StringIO()
    t = Timer(file=f)
    for i in [0.001, 0.002, 0.003]:
        with t(str(i)):
            pass
    t.summary()
    assert f.getvalue() == (
        '0.001: 0.001s elapsed\n'
        '0.002: 0.002s elapsed\n'
        '0.003: 0.003s elapsed\n'
        '3 times: mean=0.002s stdev=0.001s min=0.001s max=0.003s\n'
    )


def test_unfinished():
    t = Timer().start()
    assert str(t.results[0]) == '-1.000s elapsed'


def test_multiple_not_verbose(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(timer, 'perf_counter', iter([1.0, 1.01, 2.0, 2.02, 3.0, 3.03]).__next__)
    f = io.StringIO()
    t = Timer(file=f)
    for _ in range(3):
        with t(verbose=False):
            pass
    t.summary(True)
    assert f.getvalue() == (
        '    0.010s elapsed\n'
        '    0.020s elapsed\n'
        '    0.030s elapsed\n'
        '3 times: mean=0.020s stdev=0.010s min=0.010s max=0.030s\n'
    )


def test_unfinished_summary(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(timer, 'perf_counter', iter([1.0, 1.0]).__next__)
    f = io.StringIO()
    t = Timer(file=f).start()
    t.summary()
    v = f.getvalue()
    assert v == '1 times: mean=0.000s stdev=0.000s min=0.000s max=0.000s\n'


def test_summary_not_started():
    with pytest.raises(RuntimeError):
        Timer().summary()
