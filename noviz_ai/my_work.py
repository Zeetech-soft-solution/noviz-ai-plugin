# My work (call kind "my_work"): what is waiting for this user in ERPNext,
# read in one call as frappe.session.user with ERPNext's own rules:
# - approvals: open Workflow Actions this user's roles may take (Frappe's own
#   permission query), on documents whose workflow state is still undecided
#   (the state's Doc Status is Draft in the workflow); for each document, its
#   list-view details and the steps this user may take now (get_transitions,
#   each step once, as ERPNext's own approval email lists them);
# - to do: the user's own open ToDos (assigned to them);
# - notifications: the user's unread Notification Log entries.
# Nothing here writes; approving runs through run_action as before.
import frappe
from frappe.model.workflow import get_transitions, get_workflow_name
from frappe.utils import cstr, get_fullname, strip_html

MAX_ROWS = 20
# Open approvals read to find the ones still waiting (newest first).
MAX_SCAN = 2000
MAX_DETAILS = 4
SKIP_FIELDTYPES = {"Table", "Table MultiSelect", "Section Break", "Column Break", "Tab Break", "HTML", "Button", "Attach Image", "Image", "Text Editor", "HTML Editor", "Code", "JSON"}


def _text(value, limit=140):
	text = " ".join(strip_html(cstr(value)).split())
	return text if len(text) <= limit else text[: limit - 1] + "…"


def _limit(spec, key):
	try:
		return max(0, min(int(spec.get(key) or 0), MAX_ROWS))
	except (TypeError, ValueError):
		return 0


def _undecided_states(doctype: str) -> set:
	"""The states of the doctype's workflow in which the document is still a draft (not yet decided)."""
	name = get_workflow_name(doctype)
	if not name:
		return set()
	workflow = frappe.get_cached_doc("Workflow", name)
	return {s.state for s in workflow.states if cstr(s.doc_status) == "0"}


def _state_field(doctype: str) -> str:
	"""The field holding the document's workflow state (the workflow's own setting)."""
	return frappe.get_cached_value("Workflow", get_workflow_name(doctype), "workflow_state_field") or "workflow_state"


def _details(doctype: str, names: list) -> dict:
	"""Each document's title and the fields ERPNext shows in its list view, formatted, read as this user."""
	meta = frappe.get_meta(doctype)
	# The title goes with the document's name, not again among the details.
	fields = [df for df in meta.fields if df.in_list_view and df.fieldtype not in SKIP_FIELDTYPES and df.fieldname != meta.title_field][:MAX_DETAILS]
	wanted = ["name"] + ([meta.title_field] if meta.title_field and meta.title_field != "name" else []) + [df.fieldname for df in fields]
	if any(df.fieldtype == "Currency" for df in fields) and meta.has_field("currency"):
		wanted.append("currency")
	out = {}
	for row in frappe.get_list(doctype, filters={"name": ["in", names]}, fields=list(dict.fromkeys(wanted))):
		details = []
		for df in fields:
			if row.get(df.fieldname) in (None, ""):
				continue
			details.append({"label": _(df.label), "value": _text(frappe.format(row.get(df.fieldname), df, doc=row), 80)})
		title = row.get(meta.title_field) if meta.title_field else None
		out[row.name] = {"title": _text(title, 80) if title and title != row.name else None, "details": details}
	return out


def _(text):
	return frappe._(text) if text else text


def _waiting_actions() -> list:
	"""Open Workflow Actions this user's roles may take (Frappe's own permission
	query) on documents still in the action's state, a state in which the
	document is undecided; newest first. ERPNext completes an action when its
	document moves on, but older data keeps some open: the document's current
	state decides, read as the user (one read per document type, which also
	leaves out documents this user may not read)."""
	groups = frappe.get_list(
		"Workflow Action",
		filters={"status": "Open"},
		fields=["reference_doctype", "workflow_state", {"COUNT": "*", "as": "count"}],
		group_by="reference_doctype, workflow_state",
		order_by="reference_doctype asc",
	)
	undecided = {}
	pairs = set()
	for g in groups:
		if g.workflow_state in undecided.setdefault(g.reference_doctype, _undecided_states(g.reference_doctype)):
			pairs.add((g.reference_doctype, g.workflow_state))
	if not pairs:
		return []
	actions = frappe.get_list(
		"Workflow Action",
		filters={
			"status": "Open",
			"reference_doctype": ["in", sorted({p[0] for p in pairs})],
			"workflow_state": ["in", sorted({p[1] for p in pairs})],
		},
		fields=["name", "reference_doctype", "reference_name", "workflow_state", "owner", "creation"],
		order_by="creation desc",
		page_length=MAX_SCAN,
	)
	actions = [a for a in actions if (a.reference_doctype, a.workflow_state) in pairs]
	names = {}
	for a in actions:
		names.setdefault(a.reference_doctype, set()).add(a.reference_name)
	current = set()
	for doctype, docnames in names.items():
		field = _state_field(doctype)
		try:
			for d in frappe.get_list(doctype, filters={"name": ["in", sorted(docnames)]}, fields=["name", field], page_length=len(docnames)):
				current.add((doctype, d.name, d.get(field)))
		except frappe.PermissionError:
			continue
	return [a for a in actions if (a.reference_doctype, a.reference_name, a.workflow_state) in current]


def _approvals(limit: int, offset: int):
	waiting = _waiting_actions()
	total = len(waiting)
	rows = waiting[offset : offset + limit]
	by_doctype = {}
	for r in rows:
		by_doctype.setdefault(r.reference_doctype, []).append(r.reference_name)
	details = {}
	for doctype, names in by_doctype.items():
		try:
			details[doctype] = _details(doctype, names)
		except frappe.PermissionError:
			details[doctype] = {}
	out = []
	for r in rows:
		info = details.get(r.reference_doctype, {}).get(r.reference_name)
		if info is None:
			continue  # this user may not read the document itself
		actions, more = [], {}
		try:
			doc = frappe.get_doc(r.reference_doctype, r.reference_name)
			more = {"version": cstr(doc.modified), "changed": _changed(doc), "comment": _last_comment(doc)}
			# Each step once (a workflow may offer the same step to several roles).
			seen = set()
			for t in get_transitions(doc):
				if t.get("action") not in seen:
					seen.add(t.get("action"))
					actions.append({"action": t.get("action"), "next_state": t.get("next_state")})
		except (frappe.PermissionError, frappe.DoesNotExistError):
			continue
		except frappe.ValidationError:
			frappe.clear_messages()
		out.append(
			{
				"doctype": r.reference_doctype,
				"name": r.reference_name,
				"state": r.workflow_state,
				"title": info["title"],
				"details": info["details"],
				"from": get_fullname(r.owner),
				"date": cstr(r.creation),
				"actions": actions,
				**more,
			}
		)
	return total, out


def _changed(doc) -> list:
	"""What the last change of a document that waits altered, before and after, from ERPNext's own version history (kept
	where the document type tracks changes). Only fields this user may see."""
	kept = frappe.get_all("Version", filters={"ref_doctype": doc.doctype, "docname": doc.name}, fields=["data"], order_by="creation desc", limit=5)
	levels = set(doc.meta.get_permlevel_access("read"))
	for version in kept:
		data = frappe.parse_json(version.data) or {}
		# The changed lines first: they are what somebody edited; the totals follow from them.
		changes = [(doc.meta.get_field(table), idx, values) for table, idx, _name, values in data.get("row_changed") or []]
		out = []
		for table, idx, values in [*changes, (None, None, data.get("changed") or [])]:
			meta = frappe.get_meta(table.options) if table else doc.meta
			for field, was, now in values:
				df = meta.get_field(field)
				if not df or df.hidden or field == _state_field(doc.doctype) or df.fieldtype in SKIP_FIELDTYPES or (df.permlevel or 0) not in levels:
					continue
				# Frappe's own pair: base_total is total again, in the company's currency.
				if field.startswith("base_") and meta.has_field(field[5:]):
					continue
				out.append({"label": f"{_(table.label)} {idx + 1}: {_(df.label)}" if table else _(df.label), "was": _text(was, 60), "now": _text(now, 60)})
		if out:
			return out[:MAX_DETAILS]
	return []


def _last_comment(doc) -> dict | None:
	said = frappe.get_all("Comment", filters={"reference_doctype": doc.doctype, "reference_name": doc.name, "comment_type": "Comment"}, fields=["content", "owner"], order_by="creation desc", limit=1)
	return {"text": _text(said[0].content, 200), "by": get_fullname(said[0].owner)} if said else None


def _requests(limit: int, offset: int):
	"""The user's own documents that wait for somebody else: in an undecided state of their workflow whose next steps
	belong to roles this user does not have. With the state and those roles."""
	user, mine = frappe.session.user, set(frappe.get_roles())
	found = []
	for name in frappe.get_all("Workflow", filters={"is_active": 1}, pluck="name"):
		workflow = frappe.get_cached_doc("Workflow", name)
		doctype, waits = workflow.document_type, {}
		for state in _undecided_states(doctype):
			steps = [t for t in workflow.transitions if t.state == state]
			if steps and not any(t.allowed in mine for t in steps):
				waits[state] = list(dict.fromkeys(t.allowed for t in steps))
		if not waits or not frappe.has_permission(doctype, "read"):
			continue
		field = _state_field(doctype)
		for d in frappe.get_list(doctype, filters={"owner": user, "docstatus": 0, field: ["in", list(waits)]}, fields=["name", field, "modified"], order_by="modified desc", page_length=MAX_SCAN):
			found.append({"doctype": doctype, "name": d.name, "state": d.get(field), "waiting_for": waits[d.get(field)], "since": cstr(d.modified)})
	found.sort(key=lambda r: r["since"], reverse=True)
	rows = found[offset : offset + limit]
	for r in rows:
		r["title"] = (_details(r["doctype"], [r["name"]]).get(r["name"]) or {}).get("title")
	return len(found), rows


def _todos(limit: int, offset: int):
	user = frappe.session.user
	filters = {"status": "Open", "allocated_to": user}
	total = frappe.db.count("ToDo", filters)
	if not limit:
		return total, []
	rows = frappe.get_list(
		"ToDo",
		filters=filters,
		fields=["name", "reference_type", "reference_name", "description", "date", "priority", "assigned_by", "creation"],
		order_by="date asc, creation desc",
		start=offset,
		page_length=limit,
	)
	return total, [
		{
			"id": r.name,
			"doctype": r.reference_type,
			"name": r.reference_name,
			"note": _text(r.description),
			"due": cstr(r.date) or None,
			"priority": r.priority,
			"from": get_fullname(r.assigned_by) if r.assigned_by else None,
			"date": cstr(r.creation),
		}
		for r in rows
	]


def _notifications(limit: int, offset: int):
	filters = {"for_user": frappe.session.user, "read": 0}
	total = frappe.db.count("Notification Log", filters)
	if not limit:
		return total, []
	rows = frappe.get_list(
		"Notification Log",
		filters=filters,
		fields=["name", "type", "subject", "document_type", "document_name", "from_user", "creation"],
		order_by="creation desc",
		start=offset,
		page_length=limit,
	)
	return total, [
		{
			"id": r.name,
			"type": r.type,
			"subject": _text(r.subject),
			"doctype": r.document_type,
			"name": r.document_name,
			"from": get_fullname(r.from_user) if r.from_user else None,
			"date": cstr(r.creation),
		}
		for r in rows
	]


def get_my_work(spec: dict) -> dict:
	"""Counts and the requested rows of each part; spec: {approvals: n, todos: n, notifications: n, offset: {part: n}}."""
	offset = spec.get("offset") or {}
	approvals_total, approvals = _approvals(_limit(spec, "approvals"), int(offset.get("approvals") or 0))
	todos_total, todos = _todos(_limit(spec, "todos"), int(offset.get("todos") or 0))
	notes_total, notes = _notifications(_limit(spec, "notifications"), int(offset.get("notifications") or 0))
	# An older relay does not ask for them.
	asked = {}
	if "requests" in spec:
		requests_total, asked["requests"] = _requests(_limit(spec, "requests"), int(offset.get("requests") or 0))
	return {
		**asked,
		"counts": {
			"approvals": approvals_total,
			"todos": todos_total,
			"notifications": notes_total,
			**({"requests": requests_total} if asked else {}),
		},
		"approvals": approvals,
		"todos": todos,
		"notifications": notes,
	}
