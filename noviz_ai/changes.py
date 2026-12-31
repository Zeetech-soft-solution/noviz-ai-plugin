# A change set: one record or many, changed in one go after the user's yes.
# The relay's change engine sends four call kinds; each runs as the user, by
# ERPNext's own functions, so rights, workflows, custom fields and refusals are
# exactly the desk's:
#
#   check_changes   what each row would change (before and after), its version,
#                   and what ERPNext would refuse, as far as it can be told
#                   without saving. Nothing is saved and no save hook runs: a
#                   customer's own app may send or post while it validates, so
#                   those checks speak when the row is run.
#   run_changes     runs the rows one by one, each saved or rolled back alone,
#                   for up to SLICE_SECONDS; what is left comes back as "left"
#                   and is sent again. No job queue: the chat's own loop drives it.
#   changes_status  what became of each row, from the log. Also answers "was it
#                   saved?" when the connection broke.
#   undo_changes    the rows that put a set back, to be checked, shown and
#                   confirmed like any other set. A record changed by somebody
#                   since is left alone and said so.
#
# Each row has a key made by the relay. Its log entry (DocType "Noviz AI Change")
# is written in the SAME database transaction as the record, so a row sent twice
# is found in the log and never saved twice. The log stays in this site: what was
# changed, from what to what, by whom.
#
# A row: {key, name?, version?, values?, from?, action?}. Its action, else the
# set's: create, update, delete, submit, cancel, or workflow with its "step".
import json
import time

import frappe
from frappe.model import table_fields
from frappe.model.workflow import apply_workflow

from noviz_ai import forms
from noviz_ai.document_actions import get_actions, in_background, via_noviz_ai

LOG = "Noviz AI Change"
MAX_ROWS = 500
SLICE_SECONDS = 15
DONE, REFUSED = "Done", "Refused"
WRITES = {"create", "update"}
STEPS = {"submit", "cancel", "workflow"}
ACTIONS = WRITES | STEPS | {"delete"}


class Refused(frappe.ValidationError):
	pass


def _rows(spec, kind):
	rows = forms._required(spec, "rows", kind)
	if not isinstance(rows, list) or not all(isinstance(r, dict) and r.get("key") for r in rows):
		frappe.throw(f'Noviz AI: "{kind}" needs rows, each with its key.')
	if len(rows) > MAX_ROWS:
		frappe.throw(f"At most {MAX_ROWS} records can be changed at once; this has {len(rows)}.")
	return rows


def _action(spec, row):
	action = row.get("action") or spec.get("action")
	if action not in ACTIONS:
		raise Refused(f"Unknown action {action}.")
	return action


def _message(error):
	"""ERPNext's own words for a refusal."""
	said = [str(m.get("message") if isinstance(m, dict) else m) for m in (frappe.get_message_log() or [])]
	frappe.clear_messages()
	text = str(error) or (said[-1] if said else "") or type(error).__name__
	if isinstance(error, frappe.PermissionError):
		text = text if str(error) else "You do not have permission to do this."
	return frappe.utils.strip_html(text)[:500]


def _json_safe(value):
	return json.loads(frappe.as_json(value))


# --- what a row changes -------------------------------------------------------


def _unknown(meta, values):
	"""Names ERPNext has no field for. Set silently they would be lost, so the row is refused with them."""
	names = [k for k in values if k not in forms.NEVER_WRITTEN and not meta.get_field(k)]
	for key, rows in values.items():
		df = meta.get_field(key)
		if df and df.fieldtype in table_fields and isinstance(rows, list):
			child = frappe.get_meta(df.options)
			names += [f"{key}.{c}" for r in rows if isinstance(r, dict) for c in forms._fields_of(r) if not child.get_field(c)]
	return list(dict.fromkeys(names))


def _record_named(doctype, value):
	"""The record a value names: by its number, else by its exact title when only one has it. Otherwise ERPNext's
	own search says which come near, for the user or the AI to choose; none is ever chosen for them."""
	value = str(value).strip()
	if frappe.get_meta(doctype).issingle or frappe.db.exists(doctype, value):
		return value
	title = frappe.get_meta(doctype).get_title_field()
	if title and title != "name":
		found = frappe.get_list(doctype, filters={title: value}, pluck="name", limit=2)
		if len(found) == 1:
			return found[0]
	from frappe.desk.search import search_link

	def search(text):
		return [r["value"] if isinstance(r, dict) else r[0] for r in search_link(doctype, text, page_length=5) or []]

	near = search(value) or (search(value.split()[0]) if value.split()[1:] else [])
	raise Refused(f"There is no {doctype} {value}." + (f" Near it: {', '.join(near)}." if near else ""))


def _records_named(meta, values, parent=None):
	"""The values with each link as its record's number, and a number given for a text field (a code read from a file) as text."""
	named = dict(values)
	for key, value in values.items():
		df = meta.get_field(key)
		if not df or key in forms.NEVER_WRITTEN or value in (None, "", []):
			continue
		if df.fieldtype in table_fields:
			child = frappe.get_meta(df.options)
			named[key] = [{**r, **_records_named(child, forms._fields_of(r), values)} if isinstance(r, dict) else r for r in value] if isinstance(value, list) else value
			continue
		if isinstance(value, float) and value.is_integer() and df.fieldtype not in frappe.model.numeric_fieldtypes:
			value = int(value)
		if df.fieldtype in ("Link", "Dynamic Link"):
			target = df.options if df.fieldtype == "Link" else values.get(df.options) or (parent or {}).get(df.options)
			named[key] = _record_named(target, value) if target else str(value)
		elif isinstance(value, (int, float)) and not isinstance(value, bool) and df.fieldtype in frappe.model.data_fieldtypes and df.fieldtype not in frappe.model.numeric_fieldtypes and df.fieldtype not in frappe.model.datetime_fields:
			named[key] = str(value)
	return named


def _not_allowed(doc, values):
	"""The given fields this user or this document's state does not let be changed: ERPNext would put them back without a word."""
	levels = forms._writable_levels(doc)
	return [doc.meta.get_label(k) or k for k in values if doc.meta.get_field(k) and forms._read_only(doc.meta.get_field(k), doc, levels)]


def _taken(doc, values):
	"""The given fields as the record has them now; of a line table only the lines the change touches, whole when a line is taken out."""
	now = {}
	for key, value in values.items():
		df = doc.meta.get_field(key)
		if not df or key in forms.NEVER_WRITTEN:
			continue
		if df.fieldtype not in table_fields:
			now[key] = doc.get(key)
			continue
		lines = {r.name: r for r in doc.get(key) or []}
		now[key] = [
			{**(forms._fields_of(lines[r["name"]].as_dict(no_default_fields=True)) if forms._marked(r) else {c: lines[r["name"]].get(c) for c in forms._fields_of(r)}), "name": r["name"]}
			for r in value if isinstance(r, dict) and r.get("name") in lines
		]
	return now


def _missing(doc):
	missing = []
	for d in [doc, *doc.get_all_children()]:
		for fieldname, _msg in d._get_missing_mandatory_fields():
			if fieldname in forms.NEVER_WRITTEN:
				continue
			label = d.meta.get_label(fieldname) or fieldname
			missing.append(f"Row #{d.idx}: {label}" if d is not doc else label)
	return missing


def _started(spec, row):
	"""The record with the row's values on it, unsaved, and the fields as they were."""
	action, doctype, values = _action(spec, row), spec["doctype"], dict(row.get("values") or {})
	meta = frappe.get_meta(doctype)
	unknown = _unknown(meta, values)
	if unknown:
		raise Refused(f"{doctype} has no field {', '.join(unknown)}.")
	values = row["values"] = _records_named(meta, values)
	if action == "create":
		if not frappe.has_permission(doctype, "create"):
			raise frappe.PermissionError(f"You do not have permission to create {doctype}.")
		removed = []
		if row.get("from"):
			# With the version of the earlier document that was checked: the lines are its lines as the user saw them.
			doc = forms._made_from({**row["from"], "version": row.get("version")}, doctype)
			values = forms._on_made(doc, meta, values, removed)
		else:
			doc = frappe.new_doc(doctype)
			forms.dated_today(doc)
			for df in meta.fields if spec.get("company") else []:
				if df.fieldtype == "Link" and df.options == "Company" and not values.get(df.fieldname):
					doc.set(df.fieldname, spec["company"])
		forms._apply(doc, meta, values, removed)
		forms._lines_of_new(doc, row["values"])
		forms._take_out(doc, meta, removed)
		forms.one_date_type(doc)
		return doc, None
	doc = _existing(doctype, row, "write")
	refused = _not_allowed(doc, values)
	if refused:
		raise Refused(f"{', '.join(refused)} cannot be changed on {doc.name}.")
	values = row["values"] = forms.with_lines(doc, values)
	before = _taken(doc, values)
	forms.apply_changes(doc, values, row.get("version"))
	return doc, before


def _existing(doctype, row, right):
	if not row.get("name"):
		raise Refused("This row names no record.")
	row["name"] = _record_named(doctype, row["name"])
	doc = frappe.get_doc(doctype, row["name"])
	doc.check_permission(right)
	if row.get("version") and str(doc.modified) != str(row["version"]):
		raise Refused(f"{doc.name} was changed by {doc.modified_by} since it was shown.")
	return doc


# --- check --------------------------------------------------------------------


def _checked(spec, row):
	action = _action(spec, row)
	if action in WRITES:
		doc, before = _started(spec, row)
		forms._fill(doc)
		doc._action = "save"  # what ERPNext's own save sets before these checks
		doc._validate_links()
		for d in [doc, *doc.get_all_children()]:
			d._validate_selects()
		answer = {"after": _shown(doc, before), "before": before or {}}
		# Told, not refused: ERPNext's own save fills some required values by itself.
		empty = _missing(doc)
		if empty:
			answer["empty"] = empty
		asks = forms.still_asked(doc)
		if asks:
			answer["asks"] = asks
		if action == "create" and row.get("from"):
			answer["version"] = forms.source_version(row["from"])
			answer["made_from"] = ", ".join(forms.source_names(row["from"]))
		if action == "update":
			answer.update({"name": doc.name, "version": row.get("version") or str(doc.modified)})
			# An edited list that comes back holds every row: those that change nothing are not a change.
			if _json_safe(answer["before"]) == _json_safe(answer["after"]):
				answer["same"] = True
		return {**answer, "title": doc.get_title() or doc.name}
	doc = _existing(spec["doctype"], row, "delete" if action == "delete" else "read")
	_offered(doc, action, row.get("step") or spec.get("step"))
	return {"name": doc.name, "version": str(doc.modified), "title": doc.get_title() or doc.name, "before": {}, "after": {}}


def _filled(row):
	"""A row's values that say something: empty and zero ones, and Frappe's own marks, left out."""
	return {k: v for k, v in row.items() if v not in (None, "", [], 0, 0.0) and not k.startswith("_") and k not in forms.NEVER_WRITTEN}


def _shown(doc, before):
	"""After: the changed fields of a record that exists; what a new one would hold, as the form shows it."""
	if before is None:
		return {k: [_filled(r) for r in v] if isinstance(v, list) else v for k, v in _filled(doc.as_dict()).items()}
	after = {}
	for key, was in before.items():
		if not isinstance(was, list):
			after[key] = doc.get(key)
			continue
		touched = {r["name"]: r for r in was}
		after[key] = [
			{**{c: line.get(c) for c in touched[line.name]}, "name": line.name} if line.name in touched else _filled(line.as_dict())
			for line in doc.get(key) or [] if line.name in touched or not line.name
		]
	return after


def _offered(doc, action, step):
	"""A step runs only when ERPNext offers it to this user on this document now."""
	if action == "delete":
		if doc.docstatus == 1:
			raise Refused(f"{doc.name} is submitted: cancel it instead.")
		return
	for a in get_actions({"doctype": doc.doctype, "name": doc.name})["actions"]:
		if a["kind"] == action and (action != "workflow" or a.get("action") == step):
			return
	raise Refused(f"{step or action.capitalize()} is not possible on {doc.name} now.")


def check_changes(spec):
	forms._required(spec, "doctype", "check_changes")
	rows, answers = _rows(spec, "check_changes"), []
	for row in rows:
		frappe.db.savepoint("noviz_check")
		try:
			answers.append({"key": row["key"], **_checked(spec, row)})
		except Exception as e:
			answers.append({"key": row["key"], "name": row.get("name"), "error": _message(e)})
		frappe.db.rollback(save_point="noviz_check")
	frappe.clear_messages()
	return {"doctype": spec["doctype"], "saves_as": _saves_as(spec["doctype"]), **_columns(spec["doctype"], rows, answers), "rows": answers}


def _columns(doctype, rows, answers):
	"""The fields in the answers, named and typed as ERPNext does, and which to show: those the rows give, and for a new
	record also ERPNext's own list columns and totals."""
	meta = frappe.get_meta(doctype)
	named = {k for a in answers for k in {**(a.get("before") or {}), **(a.get("after") or {})}}
	given = {k for r in rows for k in (r.get("values") or {})}
	total = {"grand_total", "total_debit", "total_credit", "paid_amount"}
	fields, shown = {}, []
	for df in meta.fields:
		if df.fieldname not in named:
			continue
		fields[df.fieldname] = {"label": df.label or df.fieldname, "fieldtype": df.fieldtype}
		if df.fieldtype in table_fields:
			fields[df.fieldname]["columns"] = {c.fieldname: {"label": c.label or c.fieldname, "fieldtype": c.fieldtype, "listed": bool(c.in_list_view)} for c in frappe.get_meta(df.options).fields if c.fieldtype not in forms.SKIP_TYPES | forms.BREAKS | {"Column Break"}}
		if df.fieldname in given or df.in_list_view or df.fieldname in total:
			shown.append(df.fieldname)
	return {"fields": fields, "shown": shown}


def _saves_as(doctype):
	from noviz_ai.record_fields import saves_as

	return saves_as(doctype)


# --- run ----------------------------------------------------------------------


def _logged(key):
	entry = frappe.db.get_value(LOG, key, ["name", "owner", "status", "action", "document_type", "document_name", "message", "result"], as_dict=True)
	if entry and entry.owner != frappe.session.user:
		raise frappe.PermissionError("This change belongs to another user.")
	return entry


def _answer(entry):
	kept = json.loads(entry.result) if entry.get("result") else {}
	return {"key": entry.name, "status": entry.status, "name": entry.document_name, **({"error": entry.message} if entry.message else {}), **kept}


def _log(spec, row, action, **values):
	entry = frappe.new_doc(LOG)
	entry.update({"row_key": row["key"], "change_set": spec.get("set"), "document_type": spec["doctype"], "document_name": row.get("name"), "action": action, "step": row.get("step") or spec.get("step"), "reason": spec.get("reason"), **values})
	entry.flags.ignore_links = True
	# The log is this app's own record of what the user did, not theirs to write.
	entry.insert(ignore_permissions=True)
	return entry


def _do(spec, row):
	"""One row, saved: the document, what it was, and the values ERPNext kept differently from those given."""
	action = _action(spec, row)
	if action in WRITES:
		doc, before = _started(spec, row)
		via_noviz_ai(doc)
		doc.insert() if action == "create" else doc.save()
		given = row.get("values") or {}
		kept = {k: doc.get(k) for k, v in given.items() if doc.meta.get_field(k) and not isinstance(v, (list, dict)) and not _equal(doc, k, v)}
		return doc, before, kept
	doc = _existing(spec["doctype"], row, "delete" if action == "delete" else "read")
	step = row.get("step") or spec.get("step")
	_offered(doc, action, step)
	if action == "delete":
		before = doc.as_dict(no_nulls=True, no_default_fields=True)
		frappe.delete_doc(doc.doctype, doc.name)
		return doc, before, {}
	if action == "workflow":
		doc = apply_workflow(via_noviz_ai(doc), step)
	else:
		via_noviz_ai(doc)
		doc.submit() if action == "submit" else doc.cancel()
	return doc, None, {}


def _equal(doc, fieldname, value):
	df = doc.meta.get_field(fieldname)
	return frappe.utils.cstr(frappe.utils.cast(df.fieldtype, value) if value not in (None, "") else "") == frappe.utils.cstr(doc.get(fieldname) if doc.get(fieldname) is not None else "")


def _finish(log, doc, before, values, kept=None):
	result = _json_safe({"docstatus": doc.docstatus, "doc_status": doc.get("status"), "version": str(doc.modified), **({"kept": kept} if kept else {})})
	if in_background(doc, log.action):
		result["queued"] = True
	log.db_set({"document_name": doc.name, "before": frappe.as_json(before) if before is not None else None, "given": frappe.as_json(values or {}), "result": frappe.as_json(result)}, update_modified=False)
	return result


def saved_once(spec):
	"""A form's save with its key: logged like a row, and saved once however often it is sent. Sent again (the
	connection broke, the button was pressed twice) it answers with the record it saved. ERPNext's refusal is raised as always."""
	entry = _logged(spec["key"])
	if not entry:
		try:
			log = _log({"doctype": spec["doctype"], "set": spec["key"]}, spec, "update" if spec.get("name") else "create", status=DONE)
		except frappe.DuplicateEntryError:
			# The same save, sent a second time while the first was still running: it is done now.
			frappe.db.rollback()
			frappe.clear_messages()
			entry = _logged(spec["key"])
			if not entry:
				raise
		else:
			doc, before = forms._save_form(spec)
			_finish(log, doc, before, spec.get("values"))
			frappe.db.commit()  # nosemgrep: frappe-manual-commit
			return doc.as_dict()
	doc = frappe.get_doc(spec["doctype"], entry.document_name)
	doc.check_permission("read")
	return {**doc.as_dict(), "_already": True}


def step_once(spec, run):
	"""One step of a document's flow (make, submit, cancel, a workflow step) with its key: logged in the same transaction,
	and run once. Sent again it answers with the document as it is now. ERPNext's refusal is raised as always, and leaves no entry."""
	entry = _logged(spec["key"])
	if not entry:
		step = spec.get("action") or {}
		action = "create" if step.get("kind") == "make" else step.get("kind")
		try:
			log = _log({"doctype": spec["doctype"], "set": spec["key"]}, {"key": spec["key"], "name": spec["name"], "step": step.get("action")}, action, status=DONE)
		except frappe.DuplicateEntryError:
			# The same step, sent a second time while the first was still running: it is done now.
			frappe.db.rollback()
			frappe.clear_messages()
			entry = _logged(spec["key"])
			if not entry:
				raise
		else:
			result = run(spec)
			version = str(frappe.db.get_value(result["doctype"], result["name"], "modified"))
			log.db_set({"document_type": result["doctype"], "document_name": result["name"], "result": frappe.as_json({"docstatus": result.get("docstatus"), "version": version})}, update_modified=False)
			return result
	doc = frappe.get_doc(entry.document_type, entry.document_name)
	doc.check_permission("read")
	return {"ok": True, "doctype": doc.doctype, "name": doc.name, "docstatus": doc.docstatus, "status": doc.get("status"), "_already": True, **({"queued": True} if in_background(doc, entry.action) else {})}


def run_row(spec, row):
	"""One row in its own transaction, with its log entry: both are saved, or neither."""
	entry = _logged(row["key"])
	if entry and entry.status == DONE:
		return _answer(entry)
	try:
		if entry:
			# Refused before: this is the retry.
			frappe.db.delete(LOG, {"name": row["key"]})
		# Written first: the same row sent twice at the same moment waits here, then finds the key taken.
		log = _log(spec, row, _action(spec, row), status=DONE)
		doc, before, kept = _do(spec, row)
		result = _finish(log, doc, before, row.get("values"), kept)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		frappe.clear_messages()
		return {"key": row["key"], "status": DONE, "name": doc.name, **result}
	except Exception as e:
		expected = isinstance(e, frappe.ValidationError | frappe.PermissionError | frappe.DoesNotExistError)
		trace = None if expected else frappe.get_traceback()
		message = _message(e)
		frappe.db.rollback()
		entry = _logged(row["key"])
		if entry and entry.status == DONE:
			# The same row, sent a second time while the first was still being saved.
			return _answer(entry)
		if trace:
			frappe.log_error(title="Noviz AI: unexpected error in a change", message=trace)
		if entry:
			frappe.db.delete(LOG, {"name": row["key"]})
		action = row.get("action") or spec.get("action")
		_log(spec, row, action, status=REFUSED, message=message, given=frappe.as_json(row.get("values") or {}))
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		frappe.clear_messages()
		return {"key": row["key"], "status": REFUSED, "name": row.get("name"), "error": message}


def run_changes(spec):
	forms._required(spec, "doctype", "run_changes")
	forms._required(spec, "set", "run_changes")
	rows = _rows(spec, "run_changes")
	until, answers = time.monotonic() + SLICE_SECONDS, []
	for row in rows:
		if answers and time.monotonic() >= until:
			break
		answers.append(run_row(spec, row))
	return {"set": spec["set"], "rows": answers, "left": [r["key"] for r in rows[len(answers):]]}


def changes_status(spec):
	entries = frappe.get_all(
		LOG,
		filters={"change_set": forms._required(spec, "set", "changes_status"), "owner": frappe.session.user},
		fields=["name", "status", "document_type", "document_name", "action", "message", "result"],
		order_by="creation asc",
		limit_page_length=0,
	)
	answer = {"set": spec["set"], "rows": [_answer(e) for e in entries]}
	if spec.get("steps"):
		answer["steps"] = _steps_for_all(entries)
	return answer


def _steps_for_all(entries):
	"""What this user may do next with every record of the set, as ERPNext offers it on each: a step only some of them
	have is not told. Asked of the first ones only (each is a read of its record); a step is checked on every one before it runs."""
	common = None
	for e in [e for e in entries if e.status == DONE and e.action != "delete"][:20]:
		try:
			steps = [{"kind": a["kind"], "action": a.get("action")} for a in get_actions({"doctype": e.document_type, "name": e.document_name})["actions"]]
		except Exception:
			frappe.clear_messages()
			return []
		common = steps if common is None else [s for s in common if s in steps]
	return common or []


# --- undo ---------------------------------------------------------------------


def _undo_row(entry):
	"""The row that puts this one back, or why it cannot be."""
	doctype, name = entry.document_type, entry.document_name
	row = {"key": f"undo-{entry.name}", "name": name}
	if entry.action in ("delete", "cancel", "workflow"):
		raise Refused(f"{name}: {entry.step or entry.action} cannot be undone here.")
	doc = frappe.get_doc(doctype, name)
	result = json.loads(entry.result or "{}")
	if str(doc.modified) != result.get("version"):
		raise Refused(f"{name} was changed by {doc.modified_by} since.")
	row["version"] = str(doc.modified)
	if entry.action == "submit":
		return {**row, "action": "cancel"}
	if entry.action == "create":
		return {**row, "action": "delete"}
	before, given, values = json.loads(entry.before or "{}"), json.loads(entry.given or "{}"), {}
	for key, was in before.items():
		if not isinstance(was, list):
			values[key] = was
			continue
		there = {r.name for r in doc.get(key) or []}
		known = {r["name"] for r in was}
		values[key] = [r if r["name"] in there else {k: v for k, v in r.items() if k != "name"} for r in was]
		# The lines this change added: as many as it gave without an id, the last of the table.
		added = sum(1 for r in given.get(key) or [] if isinstance(r, dict) and not r.get("name"))
		values[key] += [{"name": r.name, forms.ROW_REMOVE: 1} for r in (doc.get(key) or [])[-added:] if added and r.name not in known]
	return {**row, "action": "update", "values": values}


def undo_changes(spec):
	entries = frappe.get_all(
		LOG,
		filters={"change_set": forms._required(spec, "set", "undo_changes"), "owner": frappe.session.user, "status": DONE},
		fields=["name", "document_type", "document_name", "action", "step", "before", "given", "result"],
		order_by="creation desc",
		limit_page_length=0,
	)
	rows, left = [], []
	for entry in entries:
		try:
			rows.append(_undo_row(entry))
		except Exception as e:
			left.append({"name": entry.document_name, "error": _message(e)})
	return {"set": spec["set"], "doctype": entries[0].document_type if entries else None, "rows": rows, "left": left}
