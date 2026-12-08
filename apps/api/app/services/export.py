"""Files downloaded from the app: names for them and writers for database table exports.

A table export is written to a spooled temporary file (memory, then disk) before the
response starts, so a failure is an HTTP error rather than a file cut short, and the
database connection is free again while the client downloads.

- CSV: every value as the grid shows it (PostgreSQL text form), NULL as an empty field,
  UTF-8 with BOM so Excel detects the encoding;
- JSON: an array of row objects built by PostgreSQL (`row_to_json`), one per line;
- XLSX: numbers, booleans, dates and times as typed cells where Excel can hold them
  exactly; everything else, and any value Excel would change, as text.
"""

import codecs
import csv
import io
import re
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from tempfile import SpooledTemporaryFile
from typing import IO, Any, Literal
from urllib.parse import quote

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from app.pg.catalog import Column, ExportFormat

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MEDIA_TYPES: dict[ExportFormat, str] = {
    "xlsx": XLSX_MIME,
    "csv": "text/csv; charset=utf-8",
    "json": "application/json",
}
# Exports up to this size stay in memory; larger ones go to a temporary file.
SPOOL_BYTES = 16 * 1024 * 1024

# Excel keeps 15 significant digits; longer numbers would come out changed.
EXCEL_DIGITS = 15
EXCEL_TEXT_MAX = 32_767
EXCEL_SHEET_TITLE = re.compile(r"[\[\]:*?/\\]")
NUMERIC_SCALE = re.compile(r"^numeric\(\d+,\s*(\d+)\)$")
# Excel's date system starts in 1900; earlier dates cannot be date cells.
EXCEL_FIRST_DATE = date(1900, 1, 1)
EXCEL_ROWS_MAX = 1_048_576

ExcelKind = Literal["int", "number", "bool", "date", "datetime", "datetimetz", "time", "text"]
EXCEL_KINDS: dict[str, ExcelKind] = {
    "smallint": "int",
    "integer": "int",
    "bigint": "int",
    "numeric": "number",
    "real": "number",
    "double precision": "number",
    "boolean": "bool",
    "date": "date",
    "timestamp without time zone": "datetime",
    "timestamp with time zone": "datetimetz",
    "time without time zone": "time",
}


def content_disposition(filename: str) -> str:
    ascii_name = filename.encode("ascii", "ignore").decode() or "export"
    ascii_name = ascii_name.replace('"', "").replace("\\", "")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


class TableWriter:
    """Writes rows of one table to a temporary file in one format."""

    def __init__(self) -> None:
        self.file: IO[bytes] = SpooledTemporaryFile(max_size=SPOOL_BYTES)  # noqa: SIM115

    def write(self, rows: list[Any]) -> None:
        raise NotImplementedError

    def finish(self) -> IO[bytes]:
        """Complete the file and return it rewound; the caller closes it."""
        self.file.seek(0)
        return self.file

    def close(self) -> None:
        self.file.close()


class CsvWriter(TableWriter):
    def __init__(self, columns: list[Column]) -> None:
        super().__init__()
        self.file.write(codecs.BOM_UTF8)
        self._buffer = io.StringIO()
        self._csv = csv.writer(self._buffer)
        self._csv.writerow([c.name for c in columns])
        self._flush()

    def write(self, rows: list[list[str | None]]) -> None:
        self._csv.writerows(rows)  # None is written as an empty field
        self._flush()

    def _flush(self) -> None:
        self.file.write(self._buffer.getvalue().encode("utf-8"))
        self._buffer.seek(0)
        self._buffer.truncate()


class JsonWriter(TableWriter):
    def __init__(self, columns: list[Column]) -> None:
        super().__init__()
        self.file.write(b"[")
        self._empty = True

    def write(self, rows: list[str]) -> None:
        if not rows:
            return
        self.file.write((("\n" if self._empty else ",\n") + ",\n".join(rows)).encode("utf-8"))
        self._empty = False

    def finish(self) -> IO[bytes]:
        self.file.write(b"]\n" if self._empty else b"\n]\n")
        return super().finish()


class XlsxWriter(TableWriter):
    """One sheet: a bold, frozen header with filter buttons, then the rows."""

    # Columns are sized from the first rows: a write-only sheet needs widths up front.
    SAMPLE_ROWS = 200

    def __init__(self, columns: list[Column], title: str) -> None:
        super().__init__()
        self._columns = columns
        self._kinds = [EXCEL_KINDS.get(c.cast_type, "text") for c in columns]
        # numeric(p, s) keeps its decimal places, as in the grid.
        self._formats = [_number_format(c.type) for c in columns]
        self._book = Workbook(write_only=True)
        self._sheet = self._book.create_sheet(_sheet_title(title))
        self._started = False
        self._rows = 0

    def write(self, rows: list[list[str | None]]) -> None:
        if not self._started:
            self._start(rows[: self.SAMPLE_ROWS])
        kinds, formats = self._kinds, self._formats
        append = self._sheet.append
        for row in rows:
            append(
                [
                    self._cell(_excel_value(kind, value), number_format)
                    for kind, number_format, value in zip(kinds, formats, row, strict=True)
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

    def _start(self, sample: list[list[str | None]]) -> None:
        self._started = True
        for index, column in enumerate(self._columns):
            lengths = [len(value) for row in sample if (value := row[index]) is not None]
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


def _number_format(column_type: str) -> str | None:
    match = NUMERIC_SCALE.match(column_type)
    scale = int(match[1]) if match else 0
    return f"0.{'0' * scale}" if scale else None


def _sheet_title(title: str) -> str:
    return EXCEL_SHEET_TITLE.sub("_", title)[:31] or "Sheet"


def _clean_text(value: str) -> str:
    """Text Excel can store: no control characters, at most 32,767 characters."""
    return ILLEGAL_CHARACTERS_RE.sub("", value)[:EXCEL_TEXT_MAX]


def _excel_value(kind: ExcelKind, text: str | None) -> Any:
    """A typed cell value for a column value in PostgreSQL's text form (ISO dates)."""
    if text is None:
        return None
    if kind != "text":
        try:
            value = _typed(kind, text)
        except ValueError:
            value = None
        if value is not None:
            return value
    return _clean_text(text)


def _typed(kind: ExcelKind, text: str) -> Any:
    """Parse a value Excel can keep exactly; None leaves it as text."""
    if kind == "int":
        number = int(text)
        return number if abs(number) < 10**EXCEL_DIGITS else None
    if kind == "number":
        try:
            decimal = Decimal(text)
        except InvalidOperation:
            return None
        if not decimal.is_finite() or len(decimal.as_tuple().digits) > EXCEL_DIGITS:
            return None  # NaN, Infinity, or more digits than Excel keeps
        return decimal
    if kind == "bool":
        return {"true": True, "false": False}.get(text)
    if kind == "time":
        return time.fromisoformat(text)
    # Dates: 'infinity' and BC dates do not parse and stay text.
    if kind == "date":
        day = date.fromisoformat(text)
        return day if day >= EXCEL_FIRST_DATE else None
    moment = datetime.fromisoformat(text)
    if moment.date() < EXCEL_FIRST_DATE:
        return None
    # Excel has no time zones: keep the wall-clock time the grid shows.
    return moment.replace(tzinfo=None)


def table_writer(fmt: ExportFormat, columns: list[Column], title: str) -> TableWriter:
    if fmt == "xlsx":
        return XlsxWriter(columns, title)
    if fmt == "csv":
        return CsvWriter(columns)
    return JsonWriter(columns)
