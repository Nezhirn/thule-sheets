"""Files downloaded from the app: names for them and writers for database exports.

An export is written to a spooled temporary file (memory, then disk) before the
response starts, so a failure is an HTTP error rather than a file cut short, and the
database connection is free again while the client downloads.

Table exports get values in PostgreSQL's text form (the form the grid shows); console
query exports get the Python values asyncpg decodes.

- CSV: every value as text, NULL as an empty field, UTF-8 with BOM so Excel detects
  the encoding;
- JSON: an array of row objects, one per line; numbers, booleans and json values keep
  their types, numbers their full precision;
- XLSX: numbers, booleans, dates and times as typed cells where Excel can hold them
  exactly; everything else, and any value Excel would change, as text.
"""

import codecs
import csv
import io
import json
import math
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal, InvalidOperation
from tempfile import SpooledTemporaryFile
from typing import IO, Any, Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import asyncpg
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from app.pg.catalog import Column, ExportFormat, QueryColumn

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MEDIA_TYPES: dict[ExportFormat, str] = {
    "xlsx": XLSX_MIME,
    "csv": "text/csv; charset=utf-8",
    "json": "application/json",
}
# Exports up to this size stay in memory; larger ones go to a temporary file.
SPOOL_BYTES = 16 * 1024 * 1024

# Excel keeps 15 significant digits; longer integers and decimals would come out changed.
# Doubles stay numbers: openpyxl writes 16 significant digits, more than Excel shows.
EXCEL_DIGITS = 15
EXCEL_TEXT_MAX = 32_767
EXCEL_SHEET_TITLE = re.compile(r"[\[\]:*?/\\]")
NUMERIC_SCALE = re.compile(r"^numeric\(\d+,\s*(\d+)\)$")
# Excel's calendar: 1900-01-01 to 9999-12-31. The last day is left out too: asyncpg
# decodes 'infinity' as date.max / datetime.max, and Excel cannot show 23:59:59.999999 of it.
EXCEL_FIRST_DAY = (1900, 1, 1)
EXCEL_LAST_DAY = (9999, 12, 31)
EXCEL_ROWS_MAX = 1_048_576

ExcelKind = Literal["int", "decimal", "float", "bool", "date", "datetime", "time", "text"]
EXCEL_KINDS: dict[str, ExcelKind] = {
    "smallint": "int",
    "integer": "int",
    "bigint": "int",
    "numeric": "decimal",
    "real": "float",
    "double precision": "float",
    "boolean": "bool",
    "date": "date",
    "timestamp without time zone": "datetime",
    "timestamp with time zone": "datetime",
    "time without time zone": "time",
}
# asyncpg returns json values as their text; exports embed it instead of quoting it.
JSON_TYPES = {"json", "jsonb", "json[]", "jsonb[]"}

Row = Sequence[Any]


def content_disposition(filename: str) -> str:
    ascii_name = filename.encode("ascii", "ignore").decode() or "export"
    ascii_name = ascii_name.replace('"', "").replace("\\", "")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


# ------------------------------------------------------------------ writers


class TableWriter:
    """Writes rows to a temporary file in one format.

    `prepare` turns each row into what the format writes (text values for CSV,
    one JSON object for JSON), when the rows come in another form.
    """

    def __init__(self, prepare: Callable[[Row], Any] | None = None) -> None:
        self.file: IO[bytes] = SpooledTemporaryFile(max_size=SPOOL_BYTES)  # noqa: SIM115
        self._prepare = prepare

    def write(self, rows: list[Any]) -> None:
        if self._prepare:
            rows = [self._prepare(row) for row in rows]
        self._write(rows)

    def _write(self, rows: list[Any]) -> None:
        raise NotImplementedError

    def finish(self) -> IO[bytes]:
        """Complete the file and return it rewound; the caller closes it."""
        self.file.seek(0)
        return self.file

    def close(self) -> None:
        self.file.close()


class CsvWriter(TableWriter):
    def __init__(self, names: list[str], prepare: Callable[[Row], Any] | None = None) -> None:
        super().__init__(prepare)
        self.file.write(codecs.BOM_UTF8)
        self._buffer = io.StringIO()
        self._csv = csv.writer(self._buffer)
        self._csv.writerow(names)
        self._flush()

    def _write(self, rows: list[Sequence[str | None]]) -> None:
        self._csv.writerows(rows)  # None is written as an empty field
        self._flush()

    def _flush(self) -> None:
        self.file.write(self._buffer.getvalue().encode("utf-8"))
        self._buffer.seek(0)
        self._buffer.truncate()


class JsonWriter(TableWriter):
    """An array of objects; rows come as the JSON text of one object each."""

    def __init__(self, prepare: Callable[[Row], Any] | None = None) -> None:
        super().__init__(prepare)
        self.file.write(b"[")
        self._empty = True

    def _write(self, rows: list[str]) -> None:
        if not rows:
            return
        self.file.write((("\n" if self._empty else ",\n") + ",\n".join(rows)).encode("utf-8"))
        self._empty = False

    def finish(self) -> IO[bytes]:
        self.file.write(b"]\n" if self._empty else b"\n]\n")
        return super().finish()


@dataclass(frozen=True)
class SheetColumn:
    name: str
    # How a value in PostgreSQL's text form becomes a cell; other values go by their type.
    kind: ExcelKind = "text"
    number_format: str | None = None


class XlsxWriter(TableWriter):
    """One sheet: a bold, frozen header with filter buttons, then the rows.

    Values are text in PostgreSQL's form (parsed by the column's kind) or Python values
    from asyncpg; aware datetimes are shown in `zone`, as Excel has no time zones.
    """

    # Columns are sized from the first rows: a write-only sheet needs widths up front.
    SAMPLE_ROWS = 200

    def __init__(self, columns: list[SheetColumn], title: str, zone: tzinfo = UTC) -> None:
        super().__init__()
        self._columns = columns
        self._zone = zone
        self._book = Workbook(write_only=True)
        self._sheet = self._book.create_sheet(_sheet_title(title))
        self._started = False
        self._rows = 0

    def _write(self, rows: list[Row]) -> None:
        if not self._started:
            self._start(rows[: self.SAMPLE_ROWS])
        columns, zone = self._columns, self._zone
        append = self._sheet.append
        for row in rows:
            append(
                [
                    self._cell(_excel_value(column.kind, value, zone), column.number_format)
                    for column, value in zip(columns, row, strict=True)
                ]
            )
        self._rows += len(rows)

    def finish(self) -> IO[bytes]:
        if not self._started:
            self._start([])
        if self._columns:
            last = get_column_letter(len(self._columns))
            self._sheet.auto_filter.ref = f"A1:{last}{self._rows + 1}"
        self._book.save(self.file)
        return super().finish()

    def _start(self, sample: list[Row]) -> None:
        self._started = True
        for index, column in enumerate(self._columns):
            lengths = [len(plain_text(v) or "") for row in sample if (v := row[index]) is not None]
            # The header leaves room for the filter button.
            longest = max([len(column.name) + 2, *lengths])
            width = min(max(longest, 6), 60) + 2
            self._sheet.column_dimensions[get_column_letter(index + 1)].width = width
        self._sheet.freeze_panes = "A2"
        header = []
        for column in self._columns:
            cell = WriteOnlyCell(self._sheet, _clean_text(column.name))
            cell.data_type = "s"
            cell.font = Font(bold=True)
            header.append(cell)
        self._sheet.append(header)

    def _cell(self, value: Any, number_format: str | None) -> Any:
        # openpyxl takes text that starts with "=" for a formula.
        if isinstance(value, str) and value.startswith("="):
            cell = WriteOnlyCell(self._sheet, value)
            cell.data_type = "s"
            return cell
        if number_format and isinstance(value, Decimal):
            cell = WriteOnlyCell(self._sheet, value)
            cell.number_format = number_format
            return cell
        return value


def table_writer(fmt: ExportFormat, columns: list[Column], title: str) -> TableWriter:
    """Writer for table rows: CSV and XLSX get text values, JSON one object per row."""
    if fmt == "csv":
        return CsvWriter([c.name for c in columns])
    if fmt == "json":
        return JsonWriter()
    sheet = [
        # numeric(p, s) keeps its decimal places, as in the grid.
        SheetColumn(c.name, EXCEL_KINDS.get(c.cast_type, "text"), _number_format(c.type))
        for c in columns
    ]
    return XlsxWriter(sheet, title)


def query_writer(
    fmt: ExportFormat, columns: list[QueryColumn], timezone: str, title: str
) -> TableWriter:
    """Writer for console query rows (asyncpg values)."""
    names = [c.name for c in columns]
    if fmt == "csv":
        return CsvWriter(names, prepare=lambda row: [plain_text(v) for v in row])
    if fmt == "json":
        # Result columns may repeat a name (two `id`s, two `?column?`); keys must not.
        keys = [json.dumps(key, ensure_ascii=False) + ":" for key in _unique(names)]
        raw = [c.type in JSON_TYPES for c in columns]

        def to_object(row: Row) -> str:
            pairs = zip(keys, row, raw, strict=True)
            return "{" + ",".join(key + json_text(v, r) for key, v, r in pairs) + "}"

        return JsonWriter(prepare=to_object)
    return XlsxWriter([SheetColumn(name) for name in names], title, _zone(timezone))


# ------------------------------------------------------------------ values


def plain_text(value: Any) -> str | None:
    """A Python database value as text: numbers in full, dates in ISO 8601."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return repr(value)
    if isinstance(value, Decimal):
        return format(value, "f") if value.is_finite() else str(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, timedelta | uuid.UUID):
        return str(value)
    if isinstance(value, bytes | bytearray | memoryview):
        return "\\x" + bytes(value).hex()
    if isinstance(value, list | tuple | dict | asyncpg.Record):
        return json_text(value)
    return str(value)


def json_text(value: Any, raw_json: bool = False) -> str:
    """A Python database value as JSON; `raw_json` embeds strings that hold json values."""
    if value is None:
        return "null"
    if isinstance(value, str):
        return value if raw_json else json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool | int):
        return json.dumps(value)
    if isinstance(value, float) and math.isfinite(value):
        return repr(value)
    if isinstance(value, Decimal) and value.is_finite():
        return format(value, "f")
    if isinstance(value, list | tuple):
        return "[" + ",".join(json_text(item, raw_json) for item in value) + "]"
    if isinstance(value, Mapping | asyncpg.Record):
        items = value.items()
        return (
            "{"
            + ",".join(f"{json.dumps(str(k), ensure_ascii=False)}:{json_text(v)}" for k, v in items)
            + "}"
        )
    return json.dumps(plain_text(value), ensure_ascii=False)  # NaN, dates, UUIDs: strings


def _excel_value(kind: ExcelKind, value: Any, zone: tzinfo) -> Any:
    """A cell value: typed where Excel keeps the value exactly, text otherwise."""
    if value is None:
        return None
    try:
        typed = _typed(kind, value) if isinstance(value, str) else _typed_value(value, zone)
    except (ValueError, OverflowError):
        typed = None
    if typed is not None:
        return typed
    return _clean_text(plain_text(value) or "")


def _typed(kind: ExcelKind, text: str) -> Any:
    """Parse a value in PostgreSQL's text form (ISO dates); None leaves it as text."""
    if kind == "text":
        return None
    if kind == "int":
        return _excel_int(int(text))
    if kind == "decimal":
        try:
            return _excel_decimal(Decimal(text))
        except InvalidOperation:
            return None
    if kind == "float":
        number = float(text)
        return number if math.isfinite(number) else None
    if kind == "bool":
        return {"true": True, "false": False}.get(text)
    if kind == "time":
        return time.fromisoformat(text)
    # Dates: 'infinity' and BC dates do not parse and stay text.
    if kind == "date":
        return _excel_date(date.fromisoformat(text))
    # The wall-clock time the grid shows (in the session's time zone).
    return _excel_date(datetime.fromisoformat(text).replace(tzinfo=None))


def _typed_value(value: Any, zone: tzinfo) -> Any:
    """A cell value for a Python database value; None leaves it as text."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return _excel_int(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Decimal):
        return _excel_decimal(value)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(zone).replace(tzinfo=None)
        return _excel_date(value)
    if isinstance(value, date):
        return _excel_date(value)
    if isinstance(value, time) and value.tzinfo is None:
        return value
    return None


def _excel_int(value: int) -> int | None:
    return value if abs(value) < 10**EXCEL_DIGITS else None


def _excel_decimal(value: Decimal) -> Decimal | None:
    if not value.is_finite() or len(value.as_tuple().digits) > EXCEL_DIGITS:
        return None  # NaN, Infinity, or more digits than Excel keeps
    return value


def _excel_date[D: date](value: D) -> D | None:
    day = (value.year, value.month, value.day)  # datetimes do not compare with dates
    return value if EXCEL_FIRST_DAY <= day < EXCEL_LAST_DAY else None


def _number_format(column_type: str) -> str | None:
    match = NUMERIC_SCALE.match(column_type)
    scale = int(match[1]) if match else 0
    return f"0.{'0' * scale}" if scale else None


def _sheet_title(title: str) -> str:
    return EXCEL_SHEET_TITLE.sub("_", title)[:31] or "Sheet"


def _clean_text(value: str) -> str:
    """Text Excel can store: no control characters, at most 32,767 characters."""
    return ILLEGAL_CHARACTERS_RE.sub("", value)[:EXCEL_TEXT_MAX]


def _unique(names: list[str]) -> list[str]:
    seen: set[str] = set()
    result = []
    for name in names:
        key, n = name, 1
        while key in seen:
            n += 1
            key = f"{name}_{n}"
        seen.add(key)
        result.append(key)
    return result


def _zone(name: str) -> tzinfo:
    """The session's time zone; UTC for names zoneinfo does not know (POSIX specs)."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return UTC
