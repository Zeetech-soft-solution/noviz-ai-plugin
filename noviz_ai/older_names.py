"""Fields ERPNext moved between versions, read where this site keeps them.

ERPNext 16's field names are the standard the relay sends, on every site. A
field ERPNext moved between versions comes with where it was before (call
spec "older_names", current name -> older place), from ERPNext's own
migration patches:

- another field of the same DocType: {"utm_source": "source"},
  {"from_fiscal_year": "fiscal_year", "to_fiscal_year": "fiscal_year"};
- a field of one of its line tables, "<table field>.<field>" under the same
  name: {"budget_amount": "accounts.budget_amount"} (ERPNext 16 made each
  Budget line its own Budget), read one row per line, as ERPNext 16 stores it.

On a site whose DocType lacks the current field and has the older place
(Frappe 15), every call reads the older place under the current name, so the
answer has the same shape on every version. A site that has the current
field, and every call without older names, is left exactly as it is.

One place does it for every kind of read: site_spec() writes the call in
this site's names before it runs and site_result() names its answer back.
The code that runs each kind (aggregate.py) is not changed by it.
"""

import re

import frappe

_WORD = re.compile(r"\w+")


class SiteNames:
	def __init__(self, doctype: str, places: dict | None = None):
		self.doctype = doctype
		# current name -> {"field": older field} or {"table", "child", "field"} (a line table's field)
		self.places = places or {}

	@property
	def empty(self) -> bool:
		return not self.places

	def ref(self, name):
		"""The field as this site's query names it (a column, a group, a figure,
		a sort): a renamed field by its older name, a line table's field with its
		table, a linked record's field through a renamed link
		("from_fiscal_year.year_start_date" -> "fiscal_year.year_start_date").
		Anything else as it is."""
		if not isinstance(name, str):
			return name
		place = self.places.get(name)
		if place:
			return f"`tab{place['child']}`.`{place['field']}`" if "child" in place else place["field"]
		link, dot, rest = name.partition(".")
		link_place = self.places.get(link) if dot else None
		return f"{link_place['field']}.{rest}" if link_place and "child" not in link_place else name

	def filter_field(self, name):
		"""A filter's field. A line table's field keeps its name: Frappe finds a
		field of the document's line tables itself (frappe.utils.data.get_filter)."""
		place = self.places.get(name) if isinstance(name, str) else None
		return name if place and "child" in place else self.ref(name)

	def line_tables(self, names) -> list:
		"""The line tables these fields are read from."""
		out = []
		for n in names:
			place = self.places.get(n) if isinstance(n, str) else None
			if place and "child" in place and place["child"] not in out:
				out.append(place["child"])
		return out


def site_names(doctype: str, older) -> SiteNames:
	"""The older places that apply on this site: the DocType lacks the current field and has the older place."""
	places = {}
	if not doctype or not isinstance(older, dict) or not older:
		return SiteNames(doctype, places)
	try:
		meta = frappe.get_meta(doctype)
	except Exception:
		return SiteNames(doctype, places)
	defined = {df.fieldname for df in meta.fields if df.fieldname}
	for current, old in older.items():
		if not isinstance(old, str) or not _WORD.fullmatch(str(current)) or current in defined:
			continue
		if _WORD.fullmatch(old):
			if old in defined:
				places[current] = {"field": old}
			continue
		# A line table's field, under the same name.
		table, _dot, field = old.partition(".")
		if not _WORD.fullmatch(table) or field != current:
			continue
		df = meta.get_field(table)
		if not df or df.fieldtype != "Table" or not df.options:
			continue
		try:
			if frappe.get_meta(df.options).has_field(field):
				places[current] = {"table": table, "child": df.options, "field": field}
		except Exception:
			continue
	return SiteNames(doctype, places)


def rename_columns(columns, site: SiteNames):
	"""The columns asked (current names): each moved one read from its older place under the current name ("source as utm_source")."""
	if site.empty or not columns:
		return columns
	return [f"{site.ref(c)} as {c}" if c in site.places else c for c in columns]


def rename_filters(filters, site: SiteNames):
	"""Filters ({field: value}, [field, op, value] or [doctype, field, op, value]) on this site's fields."""
	if site.empty or not filters:
		return filters
	if isinstance(filters, dict):
		return {site.filter_field(k): v for k, v in filters.items()}
	out = []
	for f in filters:
		if isinstance(f, (list, tuple)) and len(f) == 4:
			f = [f[0], site.filter_field(f[1]) if f[0] == site.doctype else f[1], f[2], f[3]]
		elif isinstance(f, (list, tuple)) and f:
			f = [site.filter_field(f[0]), *f[1:]]
		out.append(f)
	return out


def rename_order_by(order_by, site: SiteNames):
	"""Sort: the field bare, or written `tabDocType`.`field` (the relay's quoted form)."""
	if not order_by or site.empty:
		return order_by
	for current in site.places:
		ref = site.ref(current)
		quoted = ref if ref.startswith("`") else f"`tab{site.doctype}`.`{ref}`"
		order_by = order_by.replace(f"`tab{site.doctype}`.`{current}`", quoted)
		order_by = re.sub(r"(^|[\s,])" + current + r"(?=[\s,]|$)", lambda m, ref=ref: m.group(1) + ref, order_by)
	return order_by


def _as_list(filters):
	if not filters:
		return []
	if isinstance(filters, dict):
		return [[k, *v] if isinstance(v, (list, tuple)) else [k, "=", v] for k, v in filters.items()]
	return [list(f) for f in filters]


def _with_line_tables(filters, tables, doctype):
	"""Frappe 15 refuses a read whose line table appears only inside a figure
	(sum of `tabPurchase Invoice Item`...) unless the line table is named in a
	filter by its own parenttype link; the rows are the same."""
	if not tables:
		return filters
	return [*_as_list(filters), *[[t, "parenttype", "=", doctype] for t in tables]]


def _name_of(m) -> str:
	return m.get("name") or f'{m.get("op")}_{m.get("field") or "name"}'


def _alias(field: str) -> str:
	return field.replace(".", "_")


def site_spec(spec: dict, site: SiteNames) -> dict:
	"""The call in this site's names (get_list, aggregate, grouped_rows); the same spec when nothing applies."""
	if site.empty:
		return spec
	kind = spec.get("kind")
	if kind == "get_list":
		return {
			**spec,
			"fields": rename_columns(spec.get("fields"), site),
			"filters": rename_filters(spec.get("filters"), site),
			"order_by": rename_order_by(spec.get("order_by"), site),
		}
	if kind == "aggregate":
		metrics = spec.get("metrics") or []
		used = [spec.get("group_by"), *[m.get("field") for m in metrics]]
		out = {
			**spec,
			"filters": _with_line_tables(rename_filters(spec.get("filters"), site), site.line_tables(used), site.doctype),
			# Each figure keeps the name it was asked under.
			"metrics": [
				{
					**m,
					"name": _name_of(m),
					**({"field": site.ref(m["field"])} if m.get("field") else {}),
					**({"filters": rename_filters(m["filters"], site)} if m.get("filters") else {}),
				}
				for m in metrics
			],
		}
		if spec.get("group_by"):
			out["group_by"] = site.ref(spec["group_by"])
		if spec.get("carry_fields"):
			# A carried field is a renamed field or one reached through a renamed link; a line table's field is not carried.
			out["carry_fields"] = [site.ref(c) if isinstance(c, str) and not site.line_tables([c]) else c for c in spec["carry_fields"]]
		return out
	if kind == "grouped_rows":
		# Plain field names only (run_grouped_rows): a field renamed within the DocType, not a line table's.
		def plain(f):
			return site.ref(f) if isinstance(f, str) and not site.line_tables([f]) else f

		out = {**spec, "filters": rename_filters(spec.get("filters"), site), "date_field": plain(spec.get("date_field"))}
		if spec.get("group_fields"):
			out["group_fields"] = [plain(g) for g in spec["group_fields"]]
		if spec.get("sums"):
			out["sums"] = [plain(s) for s in spec["sums"]]
		return out
	return spec


def site_result(asked: dict, ran: dict, result):
	"""The answer of a call run in this site's names, under the names it was asked in."""
	if asked is ran or not result:
		return result
	back = {}
	if asked.get("kind") == "aggregate" and isinstance(result, dict) and isinstance(result.get("groups"), list):
		for c, r in zip(asked.get("carry_fields") or [], ran.get("carry_fields") or []):
			if isinstance(c, str) and isinstance(r, str) and r != c:
				back[_alias(r)] = _alias(c)
		if not back:
			return result
		return {**result, "groups": [{back.get(k, k): v for k, v in g.items()} for g in result["groups"]]}
	if asked.get("kind") == "grouped_rows" and isinstance(result, list):
		pairs = [(asked.get("date_field"), ran.get("date_field"))]
		pairs += list(zip(asked.get("group_fields") or [], ran.get("group_fields") or []))
		pairs += list(zip(asked.get("sums") or [], ran.get("sums") or []))
		back = {r: a for a, r in pairs if isinstance(a, str) and isinstance(r, str) and a != r}
		if not back:
			return result
		return [{back.get(k, k): v for k, v in row.items()} for row in result]
	return result


def doc_on_site(doc: dict, site: SiteNames) -> dict:
	"""A document read: each moved field answered under its current name. A
	line table's field is its lines' values: the one value of a single line,
	else the list in line order (ERPNext 16 keeps one line per Budget)."""
	if site.empty or not doc:
		return doc
	for current, place in site.places.items():
		if current in doc:
			continue
		if "child" not in place:
			doc[current] = doc.get(place["field"])
			continue
		values = [(row or {}).get(place["field"]) for row in (doc.get(place["table"]) or [])]
		doc[current] = None if not values else values[0] if len(values) == 1 else values
	return doc
