# Forms (the relay's noviz-forms service): a create or update the AI prepares
# is shown to the user as a form built from the DocType itself, with the
# values ERPNext would show, and saved as the user.
#
# form_definition: the DocType's sections, columns and fields in its own order
# (labels, types, Select choices, Link targets, required, read-only), its line
# tables with their list-view columns, and the values: a record's own, or a new
# document's defaults (frappe.new_doc). The values the AI prepared go on top,
# then ERPNext fills what follows from them the way its own form does
# (set_missing_values: party details, prices, taxes; then the totals). Nothing
# is saved here.
#
# save_form: saves the values the user saved, as the user. A new record is
# inserted as a draft. A record that exists gets its changed fields; a line
# row with its id gets only its changed columns (the row's other fields stay),
# a row with no id is added.
import re

import frappe
from frappe.model import table_fields

from noviz_ai.conversions import CONVERSIONS

# Field types that hold no value of their own or cannot be typed in a chat.
SKIP_TYPES = {"HTML", "Button", "Image", "Fold", "Heading", "Attach", "Attach Image", "Signature", "Geolocation", "Barcode", "HTML Editor", "Icon", "Color", "Rating", "Password", "Autocomplete", "Duration", "JSON", "Table MultiSelect"}
BREAKS = {"Section Break", "Tab Break"}
# Never written from a form: the record's identity and state belong to ERPNext.
NEVER_WRITTEN = {"name", "doctype", "docstatus", "owner", "creation", "modified", "modified_by", "idx", "parent", "parenttype", "parentfield"}
# ERPNext's own fill-in, run on an unsaved document when its controller has it.
FILL_METHODS = ("set_missing_values", "calculate_taxes_and_totals")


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
	if df.fieldtype == "Link":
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
	field["value"] = value
	return field


def _table(df, doc, levels):
	child = frappe.get_meta(df.options)
	shown = [c for c in child.fields if not c.hidden and c.fieldtype not in SKIP_TYPES and c.fieldtype not in BREAKS and c.fieldtype != "Column Break" and c.fieldtype not in table_fields]
	columns = [c for c in shown if c.in_list_view] or [c for c in shown if c.reqd]
	parent_read_only = _read_only(df, doc, levels)
	table = {
		"fieldname": df.fieldname,
		"label": df.label or df.fieldname,
		"fieldtype": "Table",
		"columns": [{**_field(c, doc, levels, None), **({"read_only": True} if parent_read_only or c.read_only else {})} for c in columns],
		"rows": [{"name": row.name, **{c.fieldname: row.get(c.fieldname) for c in columns}} if row.name else {c.fieldname: row.get(c.fieldname) for c in columns} for row in (doc.get(df.fieldname) or [])],
	}
	if df.depends_on:
		table["depends_on"] = df.depends_on
	for c in table["columns"]:
		c.pop("value", None)
	if df.reqd:
		table["reqd"] = True
	if parent_read_only:
		table["read_only"] = True
	return table


def _apply(doc, meta, values):
	"""Values on the document: other fields set; a line row with its id updates that row's given columns, a row with no id is added."""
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
				fields = {k: v for k, v in row.items() if k not in NEVER_WRITTEN}
				if rows.get(row.get("name")):
					rows[row["name"]].update(fields)
				elif not row.get("name"):
					_unset_missing(doc.append(key, fields), fields)
		else:
			doc.set(key, value)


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


def _scrub(text):
	return re.sub(r"^_|_$", "", re.sub(r"[^a-z0-9]+", "_", str(text).lower()))


def _doctypes():
	"""The site's DocTypes by their underscore name (the conversions name them that way)."""
	return {_scrub(name): name for name in frappe.get_all("DocType", pluck="name")}


def _sources_of(target):
	"""The earlier documents a record of this type can be made from, by the ERP's own conversions."""
	names = _doctypes()
	return [names[source] for source, to, _ in CONVERSIONS if to == _scrub(target) and source in names]


def _converted(source, target):
	"""A new record made from an earlier document of its flow: the ERP's own conversion for the pair, as its
	Create menu calls it. It returns the unsaved record. A pair the ERP has no conversion for is refused with the ones it has."""
	doctype = _required(source, "doctype", "from")
	name = _required(source, "name", "from")
	path = next((p for s, to, p in CONVERSIONS if s == _scrub(doctype) and to == _scrub(target)), None)
	if not path:
		allowed = _sources_of(target)
		frappe.throw(f"A {target} is not made from a {doctype} in this ERP; it is made from: {', '.join(allowed)}." if allowed else f"A {target} is not made from an earlier document in this ERP; it is created new.")
	doc = frappe.get_attr(path)(source_name=name)
	# A new record: neither it nor its lines have an id yet.
	doc.name = None
	for row in doc.get_all_children():
		row.name = None
	return doc


def _merge_converted(doc, meta, values):
	"""A record made from an earlier document: its lines are the ERP's converted lines, each given line (the user's
	or the AI's) on top of the one at its place, so what the form never shows (the link back to the source) stays."""
	rest = dict(values or {})
	for df in meta.fields:
		rows = rest.get(df.fieldname)
		if df.fieldtype not in table_fields or not isinstance(rows, list):
			continue
		converted = list(doc.get(df.fieldname) or [])
		merged = []
		for i, row in enumerate(r for r in rows if isinstance(r, dict)):
			fields = {k: v for k, v in row.items() if k not in NEVER_WRITTEN}
			if i < len(converted):
				converted[i].update(fields)
				merged.append(converted[i])
			else:
				merged.append(doc.append(df.fieldname, fields))
		doc.set(df.fieldname, merged)
		del rest[df.fieldname]
	return rest


def form_sources(spec):
	"""What a record can be made from, and the party's records of those types with their own status."""
	doctype = _required(spec, "doctype", "form_sources")
	sources = _sources_of(doctype)
	party = spec.get("party")
	earlier = []
	if party:
		for source in sources:
			try:
				meta = frappe.get_meta(source)
				party_field = next((f for f in ("customer", "supplier", "party_name") if meta.has_field(f)), None)
				if not party_field:
					continue
				wanted = ["name", "docstatus"] + [f for f in ("status", "transaction_date", "posting_date", "grand_total", "currency") if meta.has_field(f)]
				for row in frappe.get_list(source, filters={party_field: party, "docstatus": ["<", 2]}, fields=wanted, order_by="creation desc", limit_page_length=10):
					earlier.append({"type": source, **row})
			except Exception:
				frappe.clear_messages()
	result = {"doctype": doctype, "created_from": sources}
	if party:
		result.update({"party": party, "earlier_documents": earlier, "pass": {"customer_or_supplier": party}})
	result["note"] = (
		"To continue one of these, pass created_from {entity, id} in the create call; each record's status is the ERP's own."
		if sources
		else "This record is not made from an earlier document in this ERP: create it new."
	)
	return result


def form_definition(spec):
	doctype = _required(spec, "doctype", "form_definition")
	name = spec.get("name")
	meta = frappe.get_meta(doctype)
	if name:
		doc = frappe.get_doc(doctype, name)
		doc.check_permission("write")
		saved = {df.fieldname: doc.get(df.fieldname) for df in meta.fields if df.fieldtype not in table_fields}
	else:
		if not frappe.has_permission(doctype, "create"):
			raise frappe.PermissionError
		doc = _converted(spec["from"], doctype) if spec.get("from") else frappe.new_doc(doctype)
		saved = {}
		# The company selected in the chat: a new record's company, unless the values name one.
		if spec.get("company") and not spec.get("from"):
			for df in meta.fields:
				if df.fieldtype == "Link" and df.options == "Company":
					doc.set(df.fieldname, spec["company"])
	given = _merge_converted(doc, meta, spec.get("values")) if (spec.get("from") and not name) else spec.get("values")
	_apply(doc, meta, given)
	if doc.docstatus == 0:
		_fill(doc)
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
			current["columns"][-1].append(_table(df, doc, levels))
			continue
		field = _field(df, doc, levels, doc.get(df.fieldname))
		if name and df.fieldname in saved and str(saved[df.fieldname] or "") != str(field["value"] or ""):
			field["saved"] = saved[df.fieldname]
		current["columns"][-1].append(field)
	sections.append(current)
	sections = [{"label": s["label"], "columns": [c for c in s["columns"] if c]} for s in sections]
	sections = [s for s in sections if s["columns"]]

	definition = {"doctype": doctype, "docstatus": doc.docstatus, "sections": sections, "doc": _condition_values(doc, meta)}
	if name:
		title = doc.get_title()
		definition["name"] = name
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
	doctype = _required(spec, "doctype", "save_form")
	name = spec.get("name")
	meta = frappe.get_meta(doctype)
	values = {k: v for k, v in (spec.get("values") or {}).items() if k not in NEVER_WRITTEN}
	if not name:
		if spec.get("from"):
			doc = _converted(spec["from"], doctype)
			values = _merge_converted(doc, meta, values)
		else:
			doc = frappe.new_doc(doctype)
		_apply(doc, meta, values)
		doc.insert()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		return doc.as_dict()
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("write")
	_apply(doc, meta, values)
	doc.save()
	frappe.db.commit()  # nosemgrep: frappe-manual-commit
	return doc.as_dict()
