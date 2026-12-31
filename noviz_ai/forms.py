# Forms (the relay's noviz-forms service): a create or update the AI prepares
# is shown to the user as a form built from the DocType itself, with the
# values ERPNext would show, and saved as the user.
#
# form_definition: the DocType's sections, columns and fields in its own order
# (labels, types, Select choices, Link targets, required, read-only), its line
# tables with their list-view columns (and any column the prepared values fill
# or ERPNext still needs a value in: nothing prepared is left unseen), and the values: a record's own, or a new
# document's defaults (frappe.new_doc). The values the AI prepared go on top,
# then ERPNext fills what follows from them the way its own form does
# (set_missing_values: party details, prices, taxes; then the totals). Nothing
# is saved here.
#
# A new record made from an earlier document (spec "from": its doctype, name
# and the ERP method that makes it, the relay's declared Create-menu action)
# starts as that method's mapped document, read only by a user who may read
# the earlier one; its lines keep what the form does not show (the link back).
#
# save_form: saves the values the user saved, as the user. A new record is
# inserted as a draft. A record that exists gets its changed fields; a line
# row with its id gets only its changed columns (the row's other fields stay),
# a row with no id is added; a row the user marked (ROW_REMOVE) is taken out.
#
# A record that exists carries its version (its "modified"): sent back with the
# save, ERPNext's own check refuses it when somebody changed the record since.
import frappe
from frappe.model import table_fields
from frappe.utils import get_datetime, getdate

from noviz_ai.document_actions import _made_by, _whitelisted, via_noviz_ai

# Field types that hold no value of their own or cannot be typed in a chat.
SKIP_TYPES = {"HTML", "Button", "Image", "Fold", "Heading", "Attach", "Attach Image", "Signature", "Geolocation", "Barcode", "HTML Editor", "Icon", "Color", "Rating", "Password", "Autocomplete", "Duration", "JSON"}
BREAKS = {"Section Break", "Tab Break"}
# Never written from a form: the record's identity and state belong to ERPNext.
NEVER_WRITTEN = {"name", "doctype", "docstatus", "owner", "creation", "modified", "modified_by", "idx", "parent", "parenttype", "parentfield"}
# A row's own entries on the form, never a field: the values its line has now where the form shows others, and the user's mark to take it out.
ROW_SAVED, ROW_REMOVE = "_saved", "_remove"
# Between the versions of several earlier documents.
VERSIONS = " | "
# ERPNext's own fill-in, run on an unsaved document when its controller has it.
FILL_METHODS = ("set_missing_values", "calculate_taxes_and_totals")
# ERPNext's own checks of values its fields do not mark as required (a stock item's warehouse, an order's delivery
# date), by its controllers' method names. They read only, and are run on a copy, so the form can say before the save
# what ERPNext would refuse it for.
ASK_METHODS = ("validate_delivery_date", "validate_schedule_date", "validate_warehouse")


# A value on the document that ERPNext's own screen also puts in every line (its form scripts: sales_order.js and
# purchase_order.js dates, transaction.js autofill_warehouse, stock_entry.js): field -> [(line table, line field)].
# On save ERPNext reads the lines (an order's delivery date is its lines' latest), so without them the change is lost.
PASSED_TO_LINES = {
	"delivery_date": [("items", "delivery_date")],
	"schedule_date": [("items", "schedule_date")],
	"set_warehouse": [("items", "warehouse"), ("packed_items", "warehouse")],
	"set_target_warehouse": [("items", "target_warehouse"), ("packed_items", "target_warehouse")],
	"set_from_warehouse": [("items", "from_warehouse")],
	"set_reserve_warehouse": [("supplied_items", "reserve_warehouse")],
	"from_warehouse": [("items", "s_warehouse")],
	"to_warehouse": [("items", "t_warehouse")],
}


def _required(spec, key, kind):
	value = spec.get(key)
	if not value:
		frappe.throw(f'Noviz AI: a "{kind}" call spec requires "{key}".')
	return value


def _writable_levels(doc):
	levels = getattr(doc, "get_permlevel_access", None)
	try:
		return set(levels("write")) if levels else {0}
	except Exception:
		return {0}


def _read_only(df, doc, levels):
	if df.read_only or df.fieldtype == "Read Only":
		return True
	level = df.permlevel or 0
	if level and level not in levels:
		return True
	if doc.docstatus == 2:
		return True
	return doc.docstatus == 1 and not df.allow_on_submit


def _options(df):
	if df.fieldtype == "Select":
		return [o for o in (df.options or "").split("\n")]
	if df.fieldtype in ("Link", "Dynamic Link"):
		return df.options or None
	return None


def _field(df, doc, levels, value):
	field = {"fieldname": df.fieldname, "label": df.label or df.fieldname, "fieldtype": df.fieldtype}
	options = _options(df)
	if options is not None:
		field["options"] = options
	if df.reqd:
		field["reqd"] = True
	if _read_only(df, doc, levels):
		field["read_only"] = True
	if df.depends_on:
		field["depends_on"] = df.depends_on
	# ERPNext checks these two in its own screen only, never on save: the form shows them the same way.
	if df.mandatory_depends_on and not df.reqd:
		field["required_when"] = df.mandatory_depends_on
	if df.read_only_depends_on and not field.get("read_only"):
		field["read_only_when"] = df.read_only_depends_on
	field["value"] = value
	return field


def _no_value(value):
	# As ERPNext's own mandatory check: 0 is a value.
	return value is None or value == ""


def _same(a, b):
	return str(a or "") == str(b or "")


def still_asked(doc):
	"""What ERPNext's own checks (ASK_METHODS) would refuse this unsaved draft for, in its own words."""
	if doc.docstatus != 0 or not any(hasattr(doc, m) for m in ASK_METHODS):
		return []
	said = []
	for method in ASK_METHODS:
		if not hasattr(doc, method):
			continue
		copy = frappe.get_doc(doc.as_dict())
		one_date_type(copy)
		try:
			getattr(copy, method)()
		except frappe.ValidationError as e:
			said.append(frappe.utils.strip_html(str(e)))
		except Exception:
			# A document too incomplete for the check itself: ERPNext says what is missing on save.
			pass
		frappe.clear_messages()
	return list(dict.fromkeys(m for m in said if m))


def _named_in(messages, shown):
	"""The columns ERPNext's words name: by their label, else by the record type they link to ("Warehouse")."""
	text = " ".join(messages).lower()
	if not text:
		return set()
	by_label = {c.fieldname for c in shown if c.label and frappe._(c.label).lower() in text}
	return by_label or {c.fieldname for c in shown if c.fieldtype == "Link" and c.options and frappe._(c.options).lower() in text}


def _columns(shown, rows, given, writable, asked=()):
	"""ERPNext's list-view columns (its required ones when it has none), each column the prepared values fill,
	and each required one, or one its checks ask for, a started line still has no value in, in ERPNext's order."""
	listed = {c.fieldname for c in shown if c.in_list_view} or {c.fieldname for c in shown if c.reqd}
	started = [r for r in rows if any(r.get(f) for f in listed)]
	named = _named_in(asked, shown)
	needed = {c.fieldname for c in shown if writable and (c.reqd or c.fieldname in named) and not c.read_only and any(_no_value(r.get(c.fieldname)) for r in started)}
	return [c for c in shown if c.fieldname in listed or c.fieldname in given or c.fieldname in needed]


def _table(df, doc, levels, rows, given=(), before=None, removed=(), asked=()):
	"""rows: the table's lines, the marked ones included. given: the columns the prepared values fill. before: each line as the record has it now."""
	child = frappe.get_meta(df.options)
	shown = [c for c in child.fields if not c.hidden and c.fieldtype not in SKIP_TYPES and c.fieldtype not in BREAKS and c.fieldtype != "Column Break" and c.fieldtype not in table_fields]
	parent_read_only = _read_only(df, doc, levels)
	if df.fieldtype == "Table MultiSelect":
		# Several records picked in one field: Frappe keeps each in a line, in its first Link field.
		columns = [c for c in child.fields if c.fieldtype == "Link"][:1]
	else:
		columns = _columns(shown, rows, given, not parent_read_only, asked)

	def shown_row(row):
		values = {c.fieldname: row.get(c.fieldname) for c in columns}
		if row.name:
			values["name"] = row.name
			now = (before or {}).get(row.name) or {}
			changed = {f: now[f] for f in values if f in now and not _same(now[f], values[f])}
			if changed:
				values[ROW_SAVED] = changed
		if any(row is r for r in removed):
			values[ROW_REMOVE] = 1
		return values

	table = {
		"fieldname": df.fieldname,
		"label": df.label or df.fieldname,
		"fieldtype": "Table",
		"columns": [{**_field(c, doc, levels, None), **({"read_only": True} if parent_read_only or c.read_only else {})} for c in columns],
		"rows": [shown_row(row) for row in rows],
	}
	if not parent_read_only and doc.docstatus == 0:
		table["removable"] = True
	if df.depends_on:
		table["depends_on"] = df.depends_on
	for c in table["columns"]:
		c.pop("value", None)
	if df.reqd:
		table["reqd"] = True
	if parent_read_only:
		table["read_only"] = True
	return table


def _fields_of(row):
	return {k: v for k, v in row.items() if k not in NEVER_WRITTEN and k not in (ROW_SAVED, ROW_REMOVE)}


def _marked(row):
	return row.get(ROW_REMOVE) in (1, "1", True)


def _take_out(doc, meta, removed):
	"""The marked lines leave the document (ERPNext deletes a line its document no longer has on save), the others are numbered again. Returns each table's lines as they were."""
	lines = {df.fieldname: list(doc.get(df.fieldname) or []) for df in meta.fields if df.fieldtype in table_fields}
	for table, rows in lines.items():
		kept = [row for row in rows if not any(row is r for r in removed)]
		if len(kept) == len(rows):
			continue
		doc.set(table, kept)
		for i, row in enumerate(kept, 1):
			row.idx = i
	return lines


def line_fields(meta, fieldname):
	"""The line tables and fields of this document that a value of its own goes to as well."""
	found = []
	for table, column in PASSED_TO_LINES.get(fieldname, ()):
		df = meta.get_field(table)
		if df and df.fieldtype in table_fields and frappe.get_meta(df.options).has_field(column):
			found.append((table, column))
	return found


def with_lines(doc, values):
	"""The values of a change on a record that exists, with those its lines follow written on each line too: the
	change is then shown, saved, logged and undone with its lines. A line's own given value stays; a value that is
	the record's already is no change."""
	values = dict(values or {})
	for key in list(values):
		value = values[key]
		if value in (None, "") or isinstance(value, (list, dict)) or _same(doc.get(key), value):
			continue
		for table, column in line_fields(doc.meta, key):
			if doc.docstatus == 1 and not frappe.get_meta(doc.meta.get_field(table).options).get_field(column).allow_on_submit:
				continue
			given = [dict(r) for r in values.get(table) or [] if isinstance(r, dict)]
			by_name = {r["name"]: r for r in given if r.get("name")}
			for line in doc.get(table) or []:
				row = by_name.get(line.name)
				if row is None:
					if not _same(line.get(column), value):
						given.append({"name": line.name, column: value})
				elif column not in row and not _marked(row):
					row[column] = value
			for row in given:
				if not row.get("name"):
					row.setdefault(column, value)
			if given:
				values[table] = given
	return values


def _lines_of_new(doc, values):
	"""The same for a new record, on its lines as they are now: those given, or made from the earlier document."""
	for key, value in (values or {}).items():
		if value in (None, "") or isinstance(value, (list, dict)):
			continue
		for table, column in line_fields(doc.meta, key):
			given = [r for r in values.get(table) or [] if isinstance(r, dict)]
			for i, line in enumerate(doc.get(table) or []):
				if i >= len(given) or given[i].get(column) in (None, ""):
					line.set(column, value)


def _apply(doc, meta, values, removed):
	"""Values on the document: other fields set; a line row with its id updates that row's given columns, a row with no id is added. The marked rows are collected in removed."""
	for key, value in (values or {}).items():
		if key in NEVER_WRITTEN:
			continue
		df = meta.get_field(key)
		if not df:
			continue
		if df.fieldtype in table_fields:
			# A row with its id is that row of the record; a row with no id is a new row.
			rows = {row.name: row for row in (doc.get(key) or []) if row.name}
			for row in value if isinstance(value, list) else []:
				if not isinstance(row, dict):
					continue
				fields = _fields_of(row)
				line = rows.get(row.get("name"))
				if line:
					line.update(fields)
				elif not row.get("name"):
					line = doc.append(key, fields)
					_unset_missing(line, fields)
				if line and _marked(row):
					removed.append(line)
		else:
			doc.set(key, value)


def one_date_type(doc):
	"""The record's dates, its lines' too, as dates: values come as text, a record read or converted holds dates,
	and ERPNext compares the two (an order's lines by their dates), which fails on a mix."""
	for d in [doc, *doc.get_all_children()]:
		for df in d.meta.fields:
			value = d.get(df.fieldname)
			if value and isinstance(value, str) and df.fieldtype in ("Date", "Datetime"):
				d.set(df.fieldname, (getdate if df.fieldtype == "Date" else get_datetime)(value))


def apply_changes(doc, values, version=None):
	"""A change on a record that exists: the given fields and lines only. With the version the user saw,
	ERPNext's own check_if_latest refuses the save when it was changed since."""
	meta, removed = doc.meta, []
	_apply(doc, meta, values, removed)
	_take_out(doc, meta, removed)
	one_date_type(doc)
	if version:
		doc.modified = version


def _unset_missing(row, given):
	"""A new line as the desk form starts one: a field not given and still at its empty value is left unset,
	so ERPNext's own fill-in (set_missing_values: the item's details) fills it, as when an item is picked in the form."""
	for df in row.meta.fields:
		if df.fieldname in given or df.fieldtype in table_fields or df.default not in (None, ""):
			continue
		if row.get(df.fieldname) in (0, 0.0, ""):
			row.set(df.fieldname, None)


def _fill(doc):
	"""ERPNext's own fill-in for what follows from the values (its controller's methods), when it has them."""
	for method in FILL_METHODS:
		if not hasattr(doc, method):
			continue
		try:
			doc.run_method(method)
		except Exception:
			# A document still missing what the method needs: the form shows what there is, ERPNext validates on save.
			frappe.clear_messages()


def source_names(source):
	"""The earlier documents a new record is made from: one ("name"), or several put together ("names")."""
	names = source.get("names")
	return list(dict.fromkeys(str(n) for n in names)) if isinstance(names, list) and names else [source.get("name")]


def source_version(source):
	"""Their versions as one text: a change of any of them is a change."""
	return VERSIONS.join(str(frappe.db.get_value(source.get("doctype"), n, "modified")) for n in source_names(source))


def _made_from(source, target):
	"""The new record as ERPNext's own conversion makes it from the earlier document: the method the relay names
	(its declared Create-menu action), run only when whitelisted, as the user, who must be able to read the earlier one."""
	doctype = _required(source, "doctype", "from")
	_required(source, "name", "from")
	names = source_names(source)
	versions = str(source["version"]).split(VERSIONS) if source.get("version") else []
	for i, name in enumerate(names):
		earlier = frappe.get_doc(doctype, name)
		earlier.check_permission("read")
		if versions and str(earlier.modified) != (versions[i] if len(versions) == len(names) else ""):
			# What was entered belongs to the earlier document's lines as they were: never put on other lines.
			frappe.throw(f"{name} was changed by {earlier.modified_by} since it was shown. Refresh to take over its lines as they are now.")
	doc = None
	for name in names:
		# Several: each is added to the document made so far, as Frappe's own map_docs does for "Get Items From".
		doc = _made_by(_whitelisted(source.get("method"), doctype), doctype, name, doc)
	if isinstance(doc, dict):
		doc = frappe.get_doc(doc)
	if doc.doctype != target:
		frappe.throw(f"Noviz AI: {source.get('method')} makes a {doc.doctype}, not a {target}.")
	# A new record: neither it nor its lines have an id yet.
	doc.name = None
	for row in doc.get_all_children():
		row.name = None
	dated_today(doc)
	return doc


def dated_today(doc):
	"""A new entry with no posting date gets today's, as ERPNext's own screen gives it (journal_entry.js); the user can change it."""
	df = doc.meta.get_field("posting_date")
	if df and df.reqd and not doc.get("posting_date"):
		doc.posting_date = frappe.utils.today()


def filled_from_template(doc, given):
	"""A new entry with a Journal Entry Template and no lines yet gets the template's, as ERPNext's own screen fills them
	(journal_entry.js, from_template); it has no server method for it. Values given for the entry stay."""
	df = doc.meta.get_field("from_template")
	if not df or df.options != "Journal Entry Template" or not doc.get("from_template") or any(row.get("account") for row in doc.get("accounts") or []):
		return
	template = frappe.get_doc("Journal Entry Template", doc.from_template)
	template.check_permission("read")
	for field in ("company", "voucher_type", "naming_series", "is_opening", "multi_currency"):
		if field not in (given or {}) and not _no_value(template.get(field)):
			doc.set(field, template.get(field))
	doc.set("accounts", [])
	for line in template.accounts:
		doc.append("accounts", {"account": line.account})


def _on_made(doc, meta, values, removed):
	"""A record made from an earlier document: each given line (the user's or the AI's) goes on top of the converted
	line at its place, so what the form never shows (the line's link back to the earlier document) stays; a line
	the form no longer has is left out, a marked one is collected in removed (it still counts as a place). The other values are returned to be set as usual."""
	rest = dict(values or {})
	for df in meta.fields:
		rows = rest.get(df.fieldname)
		if df.fieldtype not in table_fields or not isinstance(rows, list):
			continue
		converted = list(doc.get(df.fieldname) or [])
		merged = []
		for i, row in enumerate(r for r in rows if isinstance(r, dict)):
			fields = _fields_of(row)
			if i < len(converted):
				converted[i].update(fields)
				merged.append(converted[i])
			else:
				merged.append(doc.append(df.fieldname, fields))
			if _marked(row):
				removed.append(merged[-1])
		doc.set(df.fieldname, merged)
		del rest[df.fieldname]
	return rest


def refuse_unread(meta, values):
	"""Values ERPNext has no field for, or a line table not given as lines: refused with their names, never left out without a word."""
	from noviz_ai.changes import _unknown

	unknown = _unknown(meta, values or {})
	if unknown:
		tables = [df.fieldname for df in meta.fields if df.fieldtype in table_fields and not df.hidden]
		frappe.throw(f"{meta.name} has no field {', '.join(unknown)}." + (f" Its line tables: {', '.join(tables)}." if tables else ""))
	for key, value in (values or {}).items():
		df = meta.get_field(key)
		if df and df.fieldtype in table_fields and not (isinstance(value, list) and all(isinstance(r, dict) for r in value)):
			frappe.throw(f"{meta.name}: {key} takes a list of lines.")


def form_definition(spec):
	doctype = _required(spec, "doctype", "form_definition")
	name = spec.get("name")
	meta = frappe.get_meta(doctype)
	lines_now, version, removed = {}, None, []
	entered, source, moved = spec.get("values"), spec.get("from"), False
	refuse_unread(meta, entered)
	if source and not name:
		now = source_version(source)
		moved = bool(source.get("version")) and str(source["version"]) != now
		source = {**source, "version": now}
		if moved:
			# The earlier document was changed meanwhile: its lines as they are now, not what was entered on the old ones.
			entered = {k: v for k, v in (entered or {}).items() if not isinstance(v, list)}
	if name:
		doc = frappe.get_doc(doctype, name)
		doc.check_permission("write")
		entered = with_lines(doc, entered)
		version = str(doc.modified)
		lines_now = {df.fieldname: {row.name: row.as_dict() for row in (doc.get(df.fieldname) or [])} for df in meta.fields if df.fieldtype in table_fields}
		saved = {df.fieldname: doc.get(df.fieldname) for df in meta.fields if df.fieldtype not in table_fields}
	else:
		if not frappe.has_permission(doctype, "create"):
			raise frappe.PermissionError
		saved = {}
		if spec.get("from"):
			# Made from the earlier document: its company is the earlier document's.
			doc = _made_from(source, doctype)
		else:
			doc = frappe.new_doc(doctype)
			dated_today(doc)
			# The company selected in the chat: a new record's company, unless the values name one.
			if spec.get("company"):
				for df in meta.fields:
					if df.fieldtype == "Link" and df.options == "Company":
						doc.set(df.fieldname, spec["company"])
	given = {key: {f for row in rows if isinstance(row, dict) for f in _fields_of(row)} for key, rows in (entered or {}).items() if isinstance(rows, list)}
	values = _on_made(doc, meta, entered, removed) if (source and not name) else entered
	_apply(doc, meta, values, removed)
	if not name:
		_lines_of_new(doc, entered)
		filled_from_template(doc, values)
	# The marked lines are shown (still marked), but ERPNext fills and totals the others.
	lines = _take_out(doc, meta, removed)
	if doc.docstatus == 0:
		_fill(doc)
	asked = still_asked(doc)
	levels = _writable_levels(doc)

	sections, current = [], {"label": "", "columns": [[]]}
	for df in meta.fields:
		if df.fieldtype in BREAKS:
			sections.append(current)
			current = {"label": df.label or "", "columns": [[]]}
			continue
		if df.fieldtype == "Column Break":
			current["columns"].append([])
			continue
		if df.hidden or df.fieldtype in SKIP_TYPES:
			continue
		if df.fieldtype in table_fields:
			rows = lines[df.fieldname] if any(r is x for r in removed for x in lines[df.fieldname]) else (doc.get(df.fieldname) or [])
			current["columns"][-1].append(_table(df, doc, levels, rows, given.get(df.fieldname) or (), lines_now.get(df.fieldname), removed, asked))
			continue
		field = _field(df, doc, levels, doc.get(df.fieldname))
		passed = line_fields(meta, df.fieldname)
		if passed:
			field["passed_to"] = [{"table": t, "column": c} for t, c in passed]
		if name and df.fieldname in saved and str(saved[df.fieldname] or "") != str(field["value"] or ""):
			field["saved"] = saved[df.fieldname]
		current["columns"][-1].append(field)
	sections.append(current)
	sections = [{"label": s["label"], "columns": [c for c in s["columns"] if c]} for s in sections]
	sections = [s for s in sections if s["columns"]]

	definition = {"doctype": doctype, "docstatus": doc.docstatus, "sections": sections, "doc": _condition_values(doc, meta)}
	if asked:
		definition["asks"] = asked
	if may_submit(doc):
		definition["may_submit"] = True
	if source and not name:
		definition["from_version"] = source["version"]
		if moved:
			definition["source_changed"] = ", ".join(source_names(source))
	if not name:
		from noviz_ai.record_fields import first_steps, saves_as

		# Said on the form before the save: what it gives, and who decides on it next in the company's own workflow.
		definition["saves"], definition["first_steps"] = saves_as(doctype), first_steps(doctype)
	if name:
		title = doc.get_title()
		definition["name"] = name
		definition["version"] = version
		definition["title"] = f"{name} · {title}" if title and title != name else name
	return definition


def _condition_values(doc, meta):
	"""The record's values the display conditions (depends_on) read: each field, a line table as its row count."""
	values = {}
	for df in meta.fields:
		if df.fieldtype in BREAKS or df.fieldtype == "Column Break":
			continue
		value = doc.get(df.fieldname)
		values[df.fieldname] = [{}] * len(value or []) if df.fieldtype in table_fields else value
	return values


def save_form(spec):
	from noviz_ai.document_actions import with_next

	from noviz_ai.record_fields import saves_as

	if spec.get("key"):
		from noviz_ai.changes import saved_once

		saved = saved_once(spec)
	else:
		saved = _save_form(spec)[0].as_dict()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
	# What the save gave: with "Save and submit", submitted, or accepted by ERPNext to submit in its own background.
	gave = saves_as(spec["doctype"]) if not spec.get("submit") else "submitted" if saved.get("docstatus") == 1 else "submitting"
	return with_next(spec, {**saved, "_saves": gave})


def _submitted(doc, spec):
	"""Submitted right after the save when the user pressed "Save and submit": in the same transaction, so what ERPNext
	refuses to submit is not saved either and the form stays as it is. A workflow's document is never submitted here."""
	if spec.get("submit"):
		if not may_submit(doc):
			frappe.throw(f"{doc.doctype} cannot be submitted here: save it, then follow its own steps.")
		doc.submit()
	return doc


def may_submit(doc):
	from frappe.model.workflow import get_workflow_name

	return bool(doc.meta.is_submittable and doc.docstatus == 0 and not get_workflow_name(doc.doctype) and frappe.has_permission(doc.doctype, "submit", doc=None if doc.is_new() else doc))


def _save_form(spec):
	"""The form's record, saved and not yet committed, and its changed fields as they were (None for a new one)."""
	doctype = _required(spec, "doctype", "save_form")
	name = spec.get("name")
	meta = frappe.get_meta(doctype)
	values = {k: v for k, v in (spec.get("values") or {}).items() if k not in NEVER_WRITTEN}
	removed, given = [], values
	if not name:
		if spec.get("from"):
			doc = _made_from(spec["from"], doctype)
			values = _on_made(doc, meta, values, removed)
		else:
			doc = frappe.new_doc(doctype)
		_apply(doc, meta, values, removed)
		_lines_of_new(doc, given)
		filled_from_template(doc, values)
		_take_out(doc, meta, removed)
		one_date_type(doc)
		via_noviz_ai(doc).insert()
		return _submitted(doc, spec), None
	from noviz_ai.changes import _taken

	doc = frappe.get_doc(doctype, name)
	doc.check_permission("write")
	values = spec["values"] = with_lines(doc, values)
	before = _taken(doc, values)
	apply_changes(doc, values, spec.get("version"))
	via_noviz_ai(doc).save()
	return _submitted(doc, spec), before
