"""Turn sheet formulas of computed columns into a PostgreSQL view.

A computed column is defined once for a database sheet with a spreadsheet formula that
references the base columns of the first data row, for example  =C1*D1  or
=ROUND(C1*1.2, 2). Each row gets the formula shifted to its own row by the sheet, and the
same expression is rendered to SQL here when the user saves the computed columns as a view.

The formula is parsed into a small AST and rendered with quoted identifiers and escaped
literals: no text from the request reaches SQL directly. Only a whitelist of functions is
supported; anything else is rejected with a readable message. References to rows other
than the first data row are refused because a view column has to be row-independent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.pg.catalog import Column, TableInfo, quote_ident

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
CELL_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d{1,7})$")


class FormulaError(ValueError):
    pass


@dataclass
class Token:
    kind: str
    value: str


def tokenize(source: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    text = source.strip()
    if text.startswith("="):
        text = text[1:]
    while i < len(text):
        char = text[i]
        if char.isspace():
            i += 1
            continue
        if char.isdigit() or (char == "." and i + 1 < len(text) and text[i + 1].isdigit()):
            match = re.match(r"\d+(?:\.\d*)?|\.\d+", text[i:])
            assert match is not None
            tokens.append(Token("number", match.group(0)))
            i += len(match.group(0))
            continue
        if char in "'\"":
            quote = char
            i += 1
            chunk: list[str] = []
            while i < len(text):
                if text[i] == quote:
                    if i + 1 < len(text) and text[i + 1] == quote:
                        chunk.append(quote)
                        i += 2
                        continue
                    i += 1
                    break
                chunk.append(text[i])
                i += 1
            else:
                raise FormulaError("Незакрытая строка в формуле")
            tokens.append(Token("string", "".join(chunk)))
            continue
        two = text[i : i + 2]
        if two in ("<=", ">=", "<>", "!="):
            tokens.append(Token("op", "<>" if two == "!=" else two))
            i += 2
            continue
        if char in "+-*/%^&<>=(),":
            tokens.append(Token("op", char))
            i += 1
            continue
        if char.isalpha() or char in "_$":
            match = re.match(r"[A-Za-z_$][A-Za-z0-9_$]*", text[i:])
            assert match is not None
            tokens.append(Token("word", match.group(0)))
            i += len(match.group(0))
            continue
        raise FormulaError(f"Неподдерживаемый символ в формуле: {char!r}")
    return tokens


class Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self, offset: int = 0) -> Token | None:
        index = self.pos + offset
        return self.tokens[index] if index < len(self.tokens) else None

    def peek_value(self) -> str | None:
        token = self.peek()
        return token.value if token is not None else None

    def take(self) -> Token:
        token = self.peek()
        if token is None:
            raise FormulaError("Формула обрывается")
        self.pos += 1
        return token

    def expect(self, value: str) -> None:
        token = self.take()
        if token.value != value:
            raise FormulaError(f"Ожидалось {value!r}, получено {token.value!r}")

    def parse(self) -> Any:
        if not self.tokens:
            raise FormulaError("Пустая формула")
        node = self.comparison()
        rest = self.peek()
        if rest is not None:
            raise FormulaError(f"Лишний фрагмент формулы: {rest.value!r}")
        return node

    def comparison(self) -> Any:
        left = self.concat()
        token = self.peek()
        if token is not None and token.kind == "op" and token.value in (
            "=", "<>", "<", "<=", ">", ">="
        ):
            self.pos += 1
            return ("cmp", token.value, left, self.concat())
        return left

    def concat(self) -> Any:
        node = self.additive()
        while self.peek_value() == "&":
            self.pos += 1
            node = ("concat", node, self.additive())
        return node

    def additive(self) -> Any:
        node = self.multiplicative()
        while self.peek_value() in ("+", "-"):
            operator = self.take().value
            node = ("op", operator, node, self.multiplicative())
        return node

    def multiplicative(self) -> Any:
        node = self.unary()
        while self.peek_value() in ("*", "/", "%"):
            operator = self.take().value
            node = ("op", operator, node, self.unary())
        return node

    def unary(self) -> Any:
        token = self.peek()
        if token is not None and token.kind == "op" and token.value in ("+", "-"):
            self.pos += 1
            return ("neg", self.unary())
        return self.power()

    def power(self) -> Any:
        node = self.primary()
        if self.peek_value() == "^":
            self.pos += 1
            return ("power", node, self.unary())
        return node

    def primary(self) -> Any:
        token = self.take()
        if token.kind == "number":
            return ("number", token.value)
        if token.kind == "string":
            return ("string", token.value)
        if token.kind == "word":
            if self.peek_value() == "(":
                self.pos += 1
                args: list[Any] = []
                if self.peek_value() != ")":
                    args.append(self.comparison())
                    while self.peek_value() == ",":
                        self.pos += 1
                        args.append(self.comparison())
                self.expect(")")
                return ("call", token.value.upper(), args)
            return ("ref", token.value)
        if token.value == "(":
            node = self.comparison()
            self.expect(")")
            return node
        raise FormulaError(f"Неожиданный фрагмент формулы: {token.value!r}")


# name -> (min args, max args)
FUNCTIONS = {
    "IF": (1, 3),
    "AND": (1, 50),
    "OR": (1, 50),
    "NOT": (1, 1),
    "ROUND": (1, 2),
    "ABS": (1, 1),
    "CEIL": (1, 1),
    "CEILING": (1, 1),
    "FLOOR": (1, 1),
    "SQRT": (1, 1),
    "POWER": (2, 2),
    "MOD": (2, 2),
    "LOWER": (1, 1),
    "UPPER": (1, 1),
    "TRIM": (1, 1),
    "LEN": (1, 1),
    "LENGTH": (1, 1),
    "CONCAT": (1, 50),
    "CONCATENATE": (1, 50),
    "LEFT": (2, 2),
    "RIGHT": (2, 2),
    "MID": (2, 3),
    "SUBSTRING": (2, 3),
    "COALESCE": (1, 50),
    "IFNULL": (2, 2),
    "TEXT": (1, 1),
}


def column_letter(index: int) -> str:
    value = index + 1
    out = ""
    while value > 0:
        value, rem = divmod(value - 1, 26)
        out = chr(65 + rem) + out
    return out


def _resolve(node: Any, columns: list[Column], first_row: int) -> Any:
    kind = node[0]
    if kind == "ref":
        word: str = node[1]
        cell = CELL_RE.match(word)
        if cell:
            letters, row_number = cell.group(1).upper(), int(cell.group(2))
            index = 0
            for char in letters:
                index = index * 26 + (ord(char) - 64)
            index -= 1
            if row_number != first_row:
                raise FormulaError(
                    "Ссылки на другие строки не поддерживаются: формула задаёт столбец, "
                    "а не значение одной ячейки"
                )
            if index >= len(columns):
                raise FormulaError(
                    f"Ссылка {word} выходит за пределы таблицы (столбцов: {len(columns)})"
                )
            return ("column", columns[index].name)
        lowered = word.lower()
        for column in columns:
            if column.name.lower() == lowered:
                return ("column", column.name)
        raise FormulaError(f"Неизвестный столбец: {word}")
    if kind == "call":
        return ("call", node[1], [_resolve(arg, columns, first_row) for arg in node[2]])
    if kind in ("number", "string"):
        return node
    if kind == "neg":
        return ("neg", _resolve(node[1], columns, first_row))
    if kind in ("power", "concat"):
        return (kind, _resolve(node[1], columns, first_row), _resolve(node[2], columns, first_row))
    if kind in ("cmp", "op"):
        return (
            kind,
            node[1],
            _resolve(node[2], columns, first_row),
            _resolve(node[3], columns, first_row),
        )
    raise FormulaError("Неподдерживаемое выражение")


def _sql(node: Any) -> str:
    kind = node[0]
    if kind == "column":
        return quote_ident(node[1])
    if kind == "number":
        return str(node[1])
    if kind == "string":
        return "'" + str(node[1]).replace("'", "''") + "'"
    if kind == "neg":
        return f"-({_sql(node[1])})"
    if kind == "cmp":
        return f"({_sql(node[2])} {node[1]} {_sql(node[3])})"
    if kind == "concat":
        return f"(({_sql(node[1])})::text || ({_sql(node[2])})::text)"
    if kind == "power":
        return f"power(({_sql(node[1])})::numeric, ({_sql(node[2])})::numeric)"
    if kind == "op":
        operator = node[1]
        left, right = _sql(node[2]), _sql(node[3])
        if operator == "/":
            return f"(({left})::numeric / nullif(({right})::numeric, 0))"
        if operator == "%":
            return f"mod(({left})::numeric, ({right})::numeric)"
        if operator == "*":
            return f"(({left})::numeric * ({right})::numeric)"
        return f"({left} {operator} {right})"
    if kind == "call":
        return _call(node[1], [_sql(arg) for arg in node[2]])
    raise FormulaError("Неподдерживаемое выражение")


def _call(name: str, args: list[str]) -> str:
    limits = FUNCTIONS.get(name)
    if limits is None:
        raise FormulaError(f"Функция {name} не поддерживается в представлении")
    if not limits[0] <= len(args) <= limits[1]:
        raise FormulaError(f"Функция {name} получила неверное число аргументов")
    if name == "IF":
        if len(args) == 2:
            return f"CASE WHEN ({args[0]}) THEN ({args[1]}) ELSE NULL END"
        return f"CASE WHEN ({args[0]}) THEN ({args[1]}) ELSE ({args[2]}) END"
    if name == "AND":
        return "(" + " AND ".join(f"({arg})" for arg in args) + ")"
    if name == "OR":
        return "(" + " OR ".join(f"({arg})" for arg in args) + ")"
    if name == "NOT":
        return f"(NOT ({args[0]}))"
    if name == "ROUND":
        return f"round(({args[0]})::numeric" + (f", {args[1]})" if len(args) > 1 else ")")
    if name == "ABS":
        return f"abs(({args[0]})::numeric)"
    if name in ("CEIL", "CEILING"):
        return f"ceil(({args[0]})::numeric)"
    if name == "FLOOR":
        return f"floor(({args[0]})::numeric)"
    if name == "SQRT":
        return f"sqrt(({args[0]})::numeric)"
    if name == "POWER":
        return f"power(({args[0]})::numeric, ({args[1]})::numeric)"
    if name == "MOD":
        return f"mod(({args[0]})::numeric, ({args[1]})::numeric)"
    if name in ("LOWER", "UPPER", "TRIM"):
        return f"{name}(({args[0]})::text)"
    if name in ("LEN", "LENGTH"):
        return f"length(({args[0]})::text)"
    if name in ("CONCAT", "CONCATENATE"):
        return "(" + " || ".join(f"({arg})::text" for arg in args) + ")"
    if name == "LEFT":
        return f"left(({args[0]})::text, ({args[1]})::int)"
    if name == "RIGHT":
        return f"right(({args[0]})::text, ({args[1]})::int)"
    if name in ("MID", "SUBSTRING"):
        if len(args) == 2:
            return f"substring(({args[0]})::text from ({args[1]})::int)"
        return (
            f"substring(({args[0]})::text from ({args[1]})::int "
            f"for ({args[2]})::int)"
        )
    if name in ("COALESCE", "IFNULL"):
        return "coalesce(" + ", ".join(args) + ")"
    if name == "TEXT":
        return f"({args[0]})::text"
    raise FormulaError(f"Функция {name} не поддерживается в представлении")


def translate(formula: str, columns: list[Column], first_row: int = 1) -> str:
    """Render a cell formula as an SQL expression over the table columns."""
    tree = Parser(tokenize(formula)).parse()
    return _sql(_resolve(tree, columns, first_row))


SECURITY_INVOKER_MIN_VERSION = 150_000


def view_security(server_version: int, row_level_security: bool) -> bool:
    """Whether the view must run with the caller's rights.

    Before PostgreSQL 15 a view reads its base tables with the owner's rights, so a view
    on a table with row-level security can expose rows the caller's policy hides. From 15
    on security_invoker makes the view respect the caller's policies; on older servers
    such a view is refused instead of silently widening access.
    """
    if server_version >= SECURITY_INVOKER_MIN_VERSION:
        return True
    if row_level_security:
        raise FormulaError(
            "Для представления на таблице с row-level security нужен PostgreSQL 15 "
            "или новее: в более старых версиях представление читает данные с правами "
            "владельца и может показать строки, скрытые политикой."
        )
    return False


def create_view_sql(
    info: TableInfo,
    name: str,
    expressions: list[tuple[str, str]],
    replace: bool = False,
    security_invoker: bool = False,
) -> str:
    """Build CREATE [OR REPLACE] VIEW for a table plus already translated expressions."""
    if not IDENT_RE.match(name):
        raise FormulaError("Недопустимое имя представления")
    if name in info.columns_by_name:
        raise FormulaError(f"В таблице уже есть столбец {name!r}")
    names = [column for column, _ in expressions]
    if len(set(names)) != len(names):
        raise FormulaError("Имена вычисляемых столбцов повторяются")
    for column in names:
        if not IDENT_RE.match(column):
            raise FormulaError(f"Недопустимое имя столбца: {column!r}")
        if column in info.columns_by_name:
            raise FormulaError(f"Столбец {column!r} уже есть в таблице")
    selected = [f"t.{quote_ident(c.name)}" for c in info.columns]
    selected += [f"({expression}) AS {quote_ident(column)}" for column, expression in expressions]
    verb = "CREATE OR REPLACE VIEW" if replace else "CREATE VIEW"
    options = " WITH (security_invoker = true)" if security_invoker else ""
    return (
        f"{verb} {quote_ident(info.schema)}.{quote_ident(name)}{options} AS "
        f"SELECT {', '.join(selected)} FROM {info.qualified} AS t"
    )
