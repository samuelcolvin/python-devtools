import ast
import io
import os
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterable, Mapping
from functools import cache
from typing import TYPE_CHECKING, Any, TextIO, cast

from .utils import DataClassType, LaxMapping, SQLAlchemyClassType, auto_highlight, env_true

if TYPE_CHECKING:
    from pygments.formatters import Terminal256Formatter
    from pygments.lexer import Lexer

try:
    from sqlalchemy import inspect as sa_inspect
except ImportError:
    sa_inspect = None

__all__ = 'PrettyFormat', 'pformat', 'pprint'

PARENTHESES_LOOKUP = [
    (list, '[', ']'),
    (set, '{', '}'),
    (frozenset, 'frozenset({', '})'),
]
DEFAULT_WIDTH = int(os.getenv('PY_DEVTOOLS_WIDTH', '120'))
MISSING = object()
PRETTY_KEY = '__prettier_formatted_value__'


def fmt(v: Any) -> Any:
    return {PRETTY_KEY: v}


class SkipPretty(Exception):
    pass


@cache
def get_pygments() -> 'tuple[Any, Lexer, Terminal256Formatter[str]] | None':
    try:
        import pygments
        from pygments.formatters import Terminal256Formatter
        from pygments.lexers import PythonLexer  # pyright: ignore[reportUnknownVariableType]
    except ImportError:  # pragma: no cover
        return None
    else:
        # the lexers module is lazily populated, so the stubs don't know about individual lexers
        lexer = cast('Lexer', PythonLexer())
        formatter: Terminal256Formatter[str] = Terminal256Formatter(style='vim')
        return pygments, lexer, formatter


# common generator types (this is not exhaustive: things like chain are not include to avoid the import)
generator_types = Generator, map, filter, zip, enumerate


class PrettyFormat:
    def __init__(
        self,
        indent_step: int = 4,
        indent_char: str = ' ',
        repr_strings: bool = False,
        simple_cutoff: int = 10,
        width: int = 120,
        yield_from_generators: bool = True,
        max_list_length: int = 0,
    ):
        self._stream = io.StringIO()
        self._indent_step = indent_step
        self._c = indent_char
        self._repr_strings = repr_strings
        self._repr_generators = not yield_from_generators
        self._simple_cutoff = simple_cutoff
        self._width = width
        self._max_list_length = max_list_length
        self._type_lookup: list[tuple[Any, Callable[[Any, str, int, int], None]]] = [
            (dict, self._format_dict),
            ((str, bytes), self._format_str_bytes),
            (tuple, self._format_tuples),
            ((list, set, frozenset), self._format_list_like),
            (bytearray, self._format_bytearray),
            (generator_types, self._format_generator),
            # put these last as the check can be slow
            (ast.AST, self._format_ast_expression),
            (LaxMapping, self._format_dict),
            (DataClassType, self._format_dataclass),
            (SQLAlchemyClassType, self._format_sqlalchemy_class),
        ]

    def __call__(self, value: Any, *, indent: int = 0, indent_first: bool = False, highlight: bool = False) -> str:
        # save and restore the stream so `pformat` can be called from inside a `__repr__` without clobbering
        # the output of the outer call, see #162
        previous_stream = self._stream
        self._stream = io.StringIO()
        try:
            self._format(value, indent_current=indent, indent_first=indent_first)
            s = self._stream.getvalue()
        finally:
            self._stream = previous_stream
        pyg = get_pygments()
        if highlight and pyg:
            pygments, pyg_lexer, pyg_formatter = pyg
            # apparently highlight adds a trailing new line we don't want
            s = pygments.highlight(s, lexer=pyg_lexer, formatter=pyg_formatter).rstrip('\n')
        return s

    def _format(self, value: Any, indent_current: int, indent_first: bool) -> None:
        if indent_first:
            self._stream.write(indent_current * self._c)

        try:
            pretty_func = value.__pretty__
        except AttributeError:
            pass
        else:
            # `pretty_func.__class__.__name__ == 'method'` should only be true for bound methods,
            # `hasattr(pretty_func, '__self__')` is more canonical but weirdly is true for unbound cython functions
            from unittest.mock import _Call as MockCall  # pyright: ignore[reportPrivateUsage]

            if pretty_func.__class__.__name__ == 'method' and not isinstance(value, MockCall):
                try:
                    gen = pretty_func(fmt=fmt, skip_exc=SkipPretty)
                    self._render_pretty(gen, indent_current)
                except SkipPretty:
                    pass
                else:
                    return

        if self._max_list_length > 0 and isinstance(value, list):
            value = cast('list[Any]', value)
            if len(value) > self._max_list_length:
                head = (self._max_list_length + 1) // 2
                tail = len(value) - self._max_list_length // 2
                self._format_list_like(
                    value[:head] + value[tail:], '', indent_current, indent_current + self._indent_step, split=head
                )
                return

        value_repr = repr(value)
        if (
            len(value_repr) <= self._simple_cutoff
            and not isinstance(value, generator_types)
            and not (self._max_list_length > 0 and self._has_long_list(value))
        ):
            self._stream.write(value_repr)
        else:
            indent_new = indent_current + self._indent_step
            for t, func in self._type_lookup:
                if isinstance(value, t):
                    func(value, value_repr, indent_current, indent_new)
                    return

            self._format_raw(value, value_repr, indent_current, indent_new)

    def _has_long_list(self, value: Any) -> bool:
        """
        Whether a value contains a list that needs shortening, always False if it contains itself since only
        `repr()` is safe then.
        """
        found = False
        # holds the items, not just their ids, since an id can be reused once a temporary item is freed
        checked: dict[int, Any] = {}

        def is_acyclic(item: Any, parents: tuple[int, ...]) -> bool:
            nonlocal found
            children: Iterable[Any]
            item_id = id(item)
            if item_id in checked:
                return True
            if isinstance(item, (list, tuple)):
                children = cast('list[Any] | tuple[Any, ...]', item)
                found = found or (isinstance(item, list) and len(children) > self._max_list_length)
            elif isinstance(item, (dict, LaxMapping)):
                children = (v for _, v in cast('Mapping[Any, Any]', item).items())
            else:
                return True
            if item_id in parents:
                return False
            if not all(is_acyclic(child, (*parents, item_id)) for child in children):
                return False
            checked[item_id] = item
            return True

        return is_acyclic(value, ()) and found

    def _render_pretty(self, gen: Iterable[str | int | dict[str, Any]], indent: int) -> None:
        prefix = False
        for v in gen:
            if isinstance(v, int) and v in {-1, 0, 1}:
                indent += v * self._indent_step
                prefix = True
            else:
                if prefix:
                    self._stream.write('\n' + self._c * indent)
                    prefix = False

                pretty_value = v.get(PRETTY_KEY, MISSING) if (isinstance(v, dict) and len(v) == 1) else MISSING
                if pretty_value is not MISSING:
                    self._format(pretty_value, indent, False)
                elif isinstance(v, str):
                    self._stream.write(v)
                else:
                    # shouldn't happen but will
                    self._stream.write(repr(v))

    def _format_dict(self, value: Mapping[Any, Any], _: str, indent_current: int, indent_new: int) -> None:
        open_, before_, split_, after_, close_ = '{\n', indent_new * self._c, ': ', ',\n', '}'
        items: Iterable[tuple[Any, Any]] = value.items()
        if isinstance(value, OrderedDict):
            open_, split_, after_, close_ = 'OrderedDict([\n', ', ', '),\n', '])'
            before_ += '('
        elif type(value) != dict:
            open_, close_ = f'<{value.__class__.__name__}({{\n', '})>'

        self._stream.write(open_)
        for k, v in items:
            self._stream.write(before_)
            self._format(k, indent_new, False)
            self._stream.write(split_)
            self._format(v, indent_new, False)
            self._stream.write(after_)
        self._stream.write(indent_current * self._c + close_)

    def _format_list_like(
        self,
        value: list[Any] | tuple[Any, ...] | set[Any],
        _: str,
        indent_current: int,
        indent_new: int,
        split: int = 0,
    ) -> None:
        open_, close_ = '(', ')'
        for t, *oc in PARENTHESES_LOOKUP:
            if isinstance(value, t):
                open_, close_ = oc
                break

        self._stream.write(open_ + '\n')
        for i, v in enumerate(value, 1):
            self._format(v, indent_new, True)
            self._stream.write(',\n')
            if i == split:
                self._stream.write(indent_new * self._c + '...,\n')
        self._stream.write(indent_current * self._c + close_)

    def _format_tuples(self, value: tuple[Any, ...], value_repr: str, indent_current: int, indent_new: int) -> None:
        fields = getattr(value, '_fields', None)
        if fields:
            # named tuple
            self._format_fields(value, zip(fields, value), indent_current, indent_new)
        else:
            # normal tuples are just like other similar iterables
            self._format_list_like(value, value_repr, indent_current, indent_new)

    def _format_str_bytes(self, value: str | bytes, value_repr: str, indent_current: int, indent_new: int) -> None:
        if self._repr_strings:
            self._stream.write(value_repr)
        else:
            lines = list(self._wrap_lines(value, indent_new))
            if len(lines) > 1:
                self._str_lines(lines, indent_current, indent_new)
            else:
                self._stream.write(value_repr)

    def _str_lines(self, lines: Iterable[str | bytes], indent_current: int, indent_new: int) -> None:
        self._stream.write('(\n')
        prefix = indent_new * self._c
        for line in lines:
            self._stream.write(prefix + repr(line) + '\n')
        self._stream.write(indent_current * self._c + ')')

    def _wrap_lines(self, s: str | bytes, indent_new: int) -> Generator[str | bytes, None, None]:
        width = self._width - indent_new - 3
        for line in s.splitlines(True):
            start = 0
            for pos in range(width, len(line), width):
                yield line[start:pos]
                start = pos
            yield line[start:]

    def _format_generator(
        self, value: Generator[Any, None, None], value_repr: str, indent_current: int, indent_new: int
    ) -> None:
        if self._repr_generators:
            self._stream.write(value_repr)
        else:
            name = value.__class__.__name__
            if name == 'generator':
                # no name if the name is just "generator"
                self._stream.write('(\n')
            else:
                self._stream.write(f'{name}(\n')
            for v in value:
                self._format(v, indent_new, True)
                self._stream.write(',\n')
            self._stream.write(indent_current * self._c + ')')

    def _format_bytearray(self, value: Any, _: str, indent_current: int, indent_new: int) -> None:
        self._stream.write('bytearray')
        lines = self._wrap_lines(bytes(value), indent_new)
        self._str_lines(lines, indent_current, indent_new)

    def _format_ast_expression(self, value: ast.AST, _: str, indent_current: int, indent_new: int) -> None:
        try:
            s = ast.dump(value, indent=self._indent_step)
        except TypeError:
            # no indent before 3.9
            s = ast.dump(value)
        lines = s.splitlines(True)
        self._stream.write(lines[0])
        for line in lines[1:]:
            self._stream.write(indent_current * self._c + line)

    def _format_dataclass(self, value: Any, _: str, indent_current: int, indent_new: int) -> None:
        try:
            field_items = value.__dict__.items()
        except AttributeError:
            # slots
            field_items = ((f, getattr(value, f)) for f in value.__slots__)
        self._format_fields(value, field_items, indent_current, indent_new)

    def _format_sqlalchemy_class(self, value: Any, _: str, indent_current: int, indent_new: int) -> None:
        if sa_inspect is not None:
            state = sa_inspect(value)
            deferred = state.unloaded
        else:
            deferred: set[str] = set()

        fields = [
            (field, getattr(value, field) if field not in deferred else '<deferred>')
            for field in dir(value)
            if not (field.startswith('_') or field in ['metadata', 'registry'])
        ]
        self._format_fields(value, fields, indent_current, indent_new)

    def _format_raw(self, _: Any, value_repr: str, indent_current: int, indent_new: int) -> None:
        lines = value_repr.splitlines(True)
        if len(lines) > 1 or (len(value_repr) + indent_current) >= self._width:
            self._stream.write('(\n')
            wrap_at = self._width - indent_new
            prefix = indent_new * self._c

            from textwrap import wrap

            for line in lines:
                sub_lines = wrap(line, wrap_at)
                for sline in sub_lines:
                    self._stream.write(prefix + sline + '\n')
            self._stream.write(indent_current * self._c + ')')
        else:
            self._stream.write(value_repr)

    def _format_fields(
        self, value: Any, fields: Iterable[tuple[str, Any]], indent_current: int, indent_new: int
    ) -> None:
        self._stream.write(f'{value.__class__.__name__}(\n')
        for field, v in fields:
            self._stream.write(indent_new * self._c)
            if field:  # field is falsy sometimes for odd things like call_args
                self._stream.write(f'{field}=')
            self._format(v, indent_new, False)
            self._stream.write(',\n')
        self._stream.write(indent_current * self._c + ')')


pformat = PrettyFormat()
force_highlight = env_true('PY_DEVTOOLS_HIGHLIGHT', None)


def pprint(s: Any, file: TextIO | None = None) -> None:
    highlight = auto_highlight(file) if force_highlight is None else force_highlight
    print(pformat(s, highlight=highlight), file=file, flush=True)
