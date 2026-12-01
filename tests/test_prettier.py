import ast
import os
import re
import string
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from importlib.util import find_spec
from typing import Any, ClassVar, NamedTuple, cast
from unittest.mock import MagicMock

import pytest

from devtools.ansi import strip_ansi
from devtools.prettier import PrettyFormat, pformat, pprint


class Foobar(NamedTuple):
    foo: str
    bar: str
    spam: Any


def test_dict():
    v = pformat({1: 2, 3: 4})
    print(v)
    assert v == ('{\n    1: 2,\n    3: 4,\n}')


def test_print(capsys: pytest.CaptureFixture[str]):
    pprint({1: 2, 3: 4})
    stdout, stderr = capsys.readouterr()
    assert strip_ansi(stdout) == ('{\n    1: 2,\n    3: 4,\n}\n')
    assert stderr == ''


@pytest.mark.parametrize('depth', [1, 3])
@pytest.mark.parametrize('container', [False, True])
def test_reentrant_repr(depth: int, container: bool):
    formatter = PrettyFormat(simple_cutoff=0)

    class Reentrant:
        def __init__(self, depth: int) -> None:
            self.depth = depth

        def __repr__(self) -> str:
            value = Reentrant(self.depth - 1) if self.depth > 1 else 1
            return formatter(value)

    value = [Reentrant(depth), 2] if container else Reentrant(depth)
    expected = '[\n    1,\n    2,\n]' if container else '1'
    assert formatter(value) == expected
    assert formatter(3) == '3'


def test_reentrant_pprint(capsys: pytest.CaptureFixture[str]):
    class Reentrant:
        def __repr__(self) -> str:
            return pformat(1)

    pprint(Reentrant())
    assert strip_ansi(capsys.readouterr().out) == '1\n'


def test_reentrant_exception():
    formatter = PrettyFormat(simple_cutoff=0)

    class Broken:
        def __repr__(self) -> str:
            raise ValueError('broken repr')

    class Reentrant:
        def __repr__(self) -> str:
            with pytest.raises(ValueError, match='broken repr'):
                formatter(Broken())
            return '1'

    assert formatter([Reentrant(), 2]) == '[\n    1,\n    2,\n]'
    with pytest.raises(ValueError, match='broken repr'):
        formatter(Broken())
    assert formatter([1, 2]) == '[\n    1,\n    2,\n]'


def test_colours():
    v = pformat({1: 2, 3: 4}, highlight=True)
    assert v.startswith('\x1b'), repr(v)
    v2 = strip_ansi(v)
    assert v2 == pformat({1: 2, 3: 4}), repr(v2)


def _colours_for(rendered: str, fragment: str) -> list[str]:
    text: list[str] = []
    colours: list[str] = []
    colour = ''
    for part in re.split(r'(\x1b\[[\d;]*m)', rendered):
        if part.startswith('\x1b['):
            colour = part
        else:
            text.append(part)
            colours.extend([colour] * len(part))
    start = ''.join(text).index(fragment)
    return colours[start : start + len(fragment)]


@pytest.mark.parametrize(
    'source,width,plain,fragments',
    [
        (
            "['alpha word beta', 'end']",
            19,
            "(\n    ['alpha word\n    beta', 'end']\n)",
            ('alpha word', 'beta', 'end', ','),
        ),
        (r"'ab\'XYZ'", 8, "(\n    'ab\\\n    'XYZ\n    '\n)", ('ab', 'XYZ')),
        ('NotImplemented', 12, '(\n    NotImple\n    mented\n)', ('NotImple', 'mented')),
        (
            "['one\t two      three', 42]",
            16,
            "(\n    ['one    two\n    three', 42]\n)",
            ('one', 'two', 'three', '42'),
        ),
        (
            "['''alpha word beta\nnext line tail''', 42]",
            19,
            "(\n    ['''alpha word\n    beta\n    next line\n    tail''', 42]\n)",
            ('alpha word', 'beta', 'next line', 'tail', '42'),
        ),
        (
            "'alpha word beta\r\npass\r'last item here'\r\n",
            15,
            "(\n    'alpha word\n    beta\n    pass\n    'last item\n    here'\n)",
            ('alpha word', 'beta', 'pass', 'last item', 'here'),
        ),
    ],
)
def test_wrapped_repr_colours(source: str, width: int, plain: str, fragments: tuple[str, ...]):
    class RawRepr:
        def __repr__(self) -> str:
            return source

    from pygments import highlight
    from pygments.formatters import Terminal256Formatter
    from pygments.lexer import Lexer
    from pygments.lexers import PythonLexer  # pyright: ignore[reportUnknownVariableType]

    terminal: Terminal256Formatter[str] = Terminal256Formatter(style='vim')
    expected = highlight(source, cast('Lexer', PythonLexer()), terminal)
    formatter = PrettyFormat(width=width, simple_cutoff=0)
    actual = formatter(RawRepr(), highlight=True)
    assert strip_ansi(actual) == formatter(RawRepr()) == plain
    for fragment in fragments:
        assert _colours_for(actual, fragment) == _colours_for(expected, fragment), fragment
    if '\t' in source:
        assert set(_colours_for(actual, 'one    two')) == set(_colours_for(expected, 'one'))


def test_wrapped_repr_colours_reentrant():
    formatter = PrettyFormat(width=19)
    inner_renderings: list[str] = []

    class RawRepr:
        def __repr__(self) -> str:
            return "['alpha word beta', 'end']"

    class Reentrant:
        def __repr__(self) -> str:
            inner_renderings.append(formatter(RawRepr(), highlight=True))
            return "'outer word tail'"

    value = [Reentrant(), RawRepr(), 42]
    actual = formatter(value, highlight=True)
    assert strip_ansi(actual) == formatter(value)
    for rendered in (*inner_renderings, actual):
        assert _colours_for(rendered, 'beta')[0] == _colours_for(rendered, 'end')[0]
        assert _colours_for(rendered, 'beta')[0] == _colours_for(rendered, 'word')[0]
    assert _colours_for(actual, 'tail')[0] == _colours_for(actual, 'outer')[0]
    assert _colours_for(actual, '42') == _colours_for(formatter(42, highlight=True), '42')


def test_wrapped_repr_colours_without_pygments(monkeypatch: pytest.MonkeyPatch):
    class RawRepr:
        def __repr__(self) -> str:
            return "['alpha word beta', 'end']"

    monkeypatch.setattr('devtools.prettier.get_pygments', lambda: None)
    formatter = PrettyFormat(width=19)
    assert formatter(RawRepr(), highlight=True) == formatter(RawRepr())


@pytest.mark.parametrize('newline', ['\r', '\r\n'])
def test_wrapped_repr_colours_neighbouring_line_endings(newline: str):
    class RawRepr:
        def __repr__(self) -> str:
            return "['alpha beta gamma', 'end']"

    class Neighbours:
        def __pretty__(self, fmt: Callable[[Any], Any], **kwargs: Any) -> Iterator[Any]:
            yield f'# comment{newline}True\n'
            yield fmt(RawRepr())
            yield f"\n'quoted\\{newline}tail'\nnext"

    value = Neighbours()
    narrow = PrettyFormat(width=19)
    actual = narrow(value, highlight=True)
    expected = PrettyFormat(width=120)(value, highlight=True)
    assert strip_ansi(actual) == narrow(value)
    for fragment in ('True', 'tail', 'next'):
        assert _colours_for(actual, fragment) == _colours_for(expected, fragment), fragment


def test_list():
    v = pformat(list(range(6)))
    assert v == ('[\n    0,\n    1,\n    2,\n    3,\n    4,\n    5,\n]')


def test_set():
    v = pformat(set(range(5)))
    assert v == ('{\n    0,\n    1,\n    2,\n    3,\n    4,\n}')


def test_tuple():
    v = pformat(tuple(range(5)))
    assert v == ('(\n    0,\n    1,\n    2,\n    3,\n    4,\n)')


def test_generator():
    v = pformat(i for i in range(3))
    assert v == ('(\n    0,\n    1,\n    2,\n)')


def test_named_tuple():
    v = pformat(Foobar('x', 'y', 1))
    assert v == ("Foobar(\n    foo='x',\n    bar='y',\n    spam=1,\n)")


def test_generator_no_yield():
    pformat_ = PrettyFormat(yield_from_generators=False)
    v = pformat_(i for i in range(3))
    assert v.startswith('<generator object test_generator_no_yield.<locals>.<genexpr> at ')


def test_str():
    pformat_ = PrettyFormat(width=12)
    v = pformat_(string.ascii_lowercase + '\n' + string.digits)
    print(repr(v))
    assert v == (
        "(\n    'abcde'\n    'fghij'\n    'klmno'\n    'pqrst'\n    'uvwxy'\n    'z\\n'\n    '01234'\n    '56789'\n)"
    )


def test_str_repr():
    pformat_ = PrettyFormat(repr_strings=True)
    v = pformat_(string.ascii_lowercase + '\n' + string.digits)
    assert v == "'abcdefghijklmnopqrstuvwxyz\\n0123456789'"


def test_bytes():
    pformat_ = PrettyFormat(width=12)
    v = pformat_(string.ascii_lowercase.encode())
    assert (
        v
        == """(
    b'abcde'
    b'fghij'
    b'klmno'
    b'pqrst'
    b'uvwxy'
    b'z'
)"""
    )


def test_short_bytes():
    assert "b'abcdefghijklmnopqrstuvwxyz'" == pformat(string.ascii_lowercase.encode())


def test_bytearray():
    pformat_ = PrettyFormat(width=18)
    v = pformat_(bytearray(string.ascii_lowercase.encode()))
    assert (
        v
        == """\
bytearray(
    b'abcdefghijk'
    b'lmnopqrstuv'
    b'wxyz'
)"""
    )


def test_bytearray_short():
    v = pformat(bytearray(b'boo'))
    assert (
        v
        == """\
bytearray(
    b'boo'
)"""
    )


def test_map():
    v = pformat(map(str.strip, ['x', 'y ', ' z']))
    assert (
        v
        == """\
map(
    'x',
    'y',
    'z',
)"""
    )


def test_filter():
    v = pformat(filter(None, [1, 2, False, 3]))
    assert (
        v
        == """\
filter(
    1,
    2,
    3,
)"""
    )


def test_counter():
    c: Counter[str] = Counter()
    c['x'] += 1
    c['x'] += 1
    c['y'] += 1
    v = pformat(c)
    assert (
        v
        == """\
<Counter({
    'x': 2,
    'y': 1,
})>"""
    )


def test_dataclass():
    @dataclass
    class FooDataclass:
        x: int
        y: list[int]

    f = FooDataclass(123, [1, 2, 3, 4])
    v = pformat(f)
    print(v)
    assert (
        v
        == """\
FooDataclass(
    x=123,
    y=[
        1,
        2,
        3,
        4,
    ],
)"""
    )


def test_nested_dataclasses():
    @dataclass
    class FooDataclass:
        x: int

    @dataclass
    class BarDataclass:
        a: float
        b: FooDataclass

    f = FooDataclass(123)
    b = BarDataclass(10.0, f)
    v = pformat(b)
    print(v)
    assert (
        v
        == """\
BarDataclass(
    a=10.0,
    b=FooDataclass(
        x=123,
    ),
)"""
    )


def test_dataclass_slots():
    @dataclass(slots=True)
    class FooDataclass:
        x: int
        y: str

    f = FooDataclass(123, 'bar')
    v = pformat(f)
    print(v)
    assert (
        v
        == """\
FooDataclass(
    x=123,
    y='bar',
)"""
    )


@pytest.mark.skipif(find_spec('numpy') is None, reason='numpy not installed')
def test_indent_numpy():
    import numpy

    v = pformat({'numpy test': numpy.array(range(20))})
    assert (
        v
        == """{
    'numpy test': (
        array([ 0,  1,  2,  3,  4,  5,  6,  7,  8,  9, 10, 11, 12, 13, 14, 15, 16,
               17, 18, 19])
    ),
}"""
    )


@pytest.mark.skipif(find_spec('numpy') is None, reason='numpy not installed')
def test_indent_numpy_short():
    import numpy

    v = pformat({'numpy test': numpy.array(range(10))})
    assert (
        v
        == """{
    'numpy test': array([0, 1, 2, 3, 4, 5, 6, 7, 8, 9]),
}"""
    )


def test_ordered_dict():
    v = pformat(OrderedDict([(1, 2), (3, 4), (5, 6)]))
    print(v)
    assert (
        v
        == """\
OrderedDict([
    (1, 2),
    (3, 4),
    (5, 6),
])"""
    )


def test_frozenset():
    v = pformat(frozenset(range(3)))
    print(v)
    assert (
        v
        == """\
frozenset({
    0,
    1,
    2,
})"""
    )


def test_deep_objects():
    v = pformat(
        ((Foobar('x', 'y', OrderedDict([(1, 2), (3, 4), (5, 6)])), frozenset(range(3)), [1, 2, {1: 2}]), {1, 2, 3})
    )
    print(v)
    assert (
        v
        == """\
(
    (
        Foobar(
            foo='x',
            bar='y',
            spam=OrderedDict([
                (1, 2),
                (3, 4),
                (5, 6),
            ]),
        ),
        frozenset({
            0,
            1,
            2,
        }),
        [
            1,
            2,
            {1: 2},
        ],
    ),
    {1, 2, 3},
)"""
    )


def test_call_args():
    m = MagicMock()
    m(1, 2, 3, a=4)
    v = pformat(m.call_args)

    assert (
        v
        == """\
_Call(
    _fields=(1, 2, 3),
    {'a': 4},
)"""
    )


@pytest.mark.skipif(find_spec('multidict') is None, reason='multidict not installed')
def test_multidict():
    from multidict import MultiDict

    d: MultiDict[int] = MultiDict({'a': 1, 'b': 2})
    d.add('b', 3)
    v = pformat(d)
    assert set(v.split('\n')) == {
        '<MultiDict({',
        "    'a': 1,",
        "    'b': 2,",
        "    'b': 3,",
        '})>',
    }


@pytest.mark.skipif(find_spec('multidict') is None, reason='multidict not installed')
def test_cimultidict():
    from multidict import CIMultiDict

    v = pformat(CIMultiDict({'a': 1, 'b': 2}))
    assert set(v.split('\n')) == {
        '<CIMultiDict({',
        "    'a': 1,",
        "    'b': 2,",
        '})>',
    }


def test_os_environ():
    v = pformat(os.environ)
    assert v.startswith('<_Environ({')
    for key in os.environ:
        assert f"    '{key}': " in v


class Foo:
    a = 1

    def __init__(self):
        self.b = 2
        self.c = 3


def test_dir():
    assert pformat(vars(Foo())) == ("{\n    'b': 2,\n    'c': 3,\n}")


def test_instance_dict():
    assert pformat(Foo().__dict__) == ("{\n    'b': 2,\n    'c': 3,\n}")


def test_class_dict():
    s = pformat(Foo.__dict__)
    assert s.startswith('<mappingproxy({\n')
    assert "    '__module__': 'tests.test_prettier',\n" in s
    assert "    'a': 1,\n" in s
    assert s.endswith('})>')


def test_dictlike():
    class Dictlike:
        _d: ClassVar[dict[Any, Any]] = {'x': 4, 'y': 42, 3: None}

        def items(self) -> Iterator[tuple[Any, Any]]:
            yield from self._d.items()

        def __getitem__(self, item: Any) -> Any:
            return self._d[item]

    assert pformat(Dictlike()) == ("<Dictlike({\n    'x': 4,\n    'y': 42,\n    3: None,\n})>")


@pytest.mark.skipif(find_spec('asyncpg') is None, reason='asyncpg not installed')
def test_asyncpg_record():
    from asyncpg.protocol.protocol import _create_record  # pyright: ignore[reportAttributeAccessIssue, reportUnknownVariableType]

    r = cast(Any, _create_record({'a': 0, 'b': 1}, (41, 42)))
    assert dict(r) == {'a': 41, 'b': 42}
    assert pformat(r) == ("<Record({\n    'a': 41,\n    'b': 42,\n})>")


def test_dict_type():
    assert pformat(type({1: 2})) == "<class 'dict'>"


@pytest.mark.skipif(find_spec('sqlalchemy') is None, reason='sqlalchemy not installed')
def test_sqlalchemy_object():
    from sqlalchemy import Column, Integer, String
    from sqlalchemy.orm import declarative_base

    SQLAlchemyBase = declarative_base()

    class User(SQLAlchemyBase):
        __tablename__ = 'users'
        id = Column(Integer, primary_key=True)
        name = Column(String)
        fullname = Column(String)
        nickname = Column(String)

    user = User(id=1, name='Test', fullname='Test For SQLAlchemy', nickname='test')
    assert pformat(user) == (
        "User(\n    fullname='Test For SQLAlchemy',\n    id=1,\n    name='Test',\n    nickname='test',\n)"
    )


def test_ast_expr():
    node = ast.parse('print(1, 2, round(3))', mode='eval')
    v = pformat(node)
    # exactly which fields ast.dump omits changes between python versions, so compare to its own output
    assert v == ast.dump(node, indent=4)
    assert v.startswith('Expression(\n    body=Call(\n        func=Name(')
    assert '\n                    Constant(value=3)' in v


def test_ast_module():
    assert pformat(ast.parse('print(1, 2, round(3))')).startswith('Module(\n    body=[')
