# A report's rows as an Excel file (api.generate_report_excel), with openpyxl, which Frappe itself uses.
# Numbers, dates and times stay what they are. A text is always written as text: one that
# starts with "=" must never become a formula in the reader's Excel.
import datetime
from io import BytesIO

from frappe.utils import cstr, strip_html
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter


def _cell(sheet, value):
	if isinstance(value, datetime.timedelta):
		value = cstr(value)
	if value is None or isinstance(value, bool | int | float | datetime.date | datetime.datetime):
		return WriteOnlyCell(sheet, value=value)
	text = cstr(value)
	cell = WriteOnlyCell(sheet, value=(strip_html(text) if "<" in text else text)[:32000])
	cell.data_type = "s"
	return cell


def render_table_xlsx(title: str, columns: list, rows: list) -> bytes:
	book = Workbook(write_only=True)
	sheet = book.create_sheet("".join(c for c in title if c not in "[]:*?/\\")[:31] or "Report")
	sheet.freeze_panes = "A2"
	for i, c in enumerate(columns, 1):
		longest = max([len(cstr(c.get("label") or c["key"])), *(len(cstr(r.get(c["key"]))) for r in rows[:200])])
		sheet.column_dimensions[get_column_letter(i)].width = min(48, max(10, longest + 2))
	head = []
	for c in columns:
		cell = _cell(sheet, c.get("label") or c["key"])
		cell.font = Font(bold=True)
		head.append(cell)
	sheet.append(head)
	for r in rows:
		sheet.append([_cell(sheet, r.get(c["key"])) for c in columns])
	out = BytesIO()
	book.save(out)
	return out.getvalue()
