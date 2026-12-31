# What one record type needs, before the AI prepares one (call kind
# record_fields; the relay's record.fields). Read from this site's own
# definition, as the user, so custom fields, changed labels and the company's
# own workflow are in it, and nothing about a DocType is written here:
#   - fields: what the user may fill, with label, type, choices, link target,
#     required (also "required when"), default; each line table with its columns.
#   - saves_as: what a save gives. A submittable DocType is saved as a draft;
#     any other record is active at once.
#   - may: create, write, submit, as ERPNext's permissions say for this user.
#   - approval: the DocType's active workflow, its steps from the first state on,
#     each with the role that may take it. ERPNext runs it; this only tells.
import frappe
from frappe.model import table_fields
from frappe.model.workflow import get_workflow_name

from noviz_ai.forms import BREAKS, SKIP_TYPES, _required

DRAFT, ACTIVE = "draft", "active"
NO_VALUE = SKIP_TYPES | BREAKS | {"Column Break", "Read Only"}


def saves_as(doctype):
	return DRAFT if frappe.get_meta(doctype).is_submittable else ACTIVE


def _permitted(df, levels):
	return not (df.permlevel or 0) or df.permlevel in levels


def _described(df):
	field = {"fieldname": df.fieldname, "label": df.label or df.fieldname, "fieldtype": df.fieldtype}
	if df.fieldtype == "Select":
		field["options"] = [o for o in (df.options or "").split("\n") if o]
	elif df.fieldtype in ("Link", "Dynamic Link") and df.options:
		field["options"] = df.options
	if df.reqd:
		field["reqd"] = True
	elif df.mandatory_depends_on:
		field["required_when"] = df.mandatory_depends_on
	if df.default not in (None, ""):
		field["default"] = df.default
	if df.get("is_custom_field"):
		field["custom"] = True
	return field


def _fillable(meta, levels):
	# A hidden field that is required and has no default is told too: without it ERPNext refuses the record.
	return [
		df for df in meta.fields
		if df.fieldtype not in NO_VALUE and df.fieldtype not in table_fields and not df.read_only and not df.is_virtual
		and _permitted(df, levels) and (not df.hidden or (df.reqd and df.default in (None, "")))
	]


def _approval(doctype):
	name = get_workflow_name(doctype)
	if not name:
		return None
	workflow = frappe.get_cached_doc("Workflow", name)
	return {
		"workflow": name,
		"first_state": workflow.states[0].state if workflow.states else None,
		"steps": [{"state": t.state, "action": t.action, "role": t.allowed, "next_state": t.next_state} for t in workflow.transitions],
	}


def first_steps(doctype):
	"""The steps of the company's workflow on a new record, each with the role that may take it."""
	approval = _approval(doctype) or {}
	return [{"action": s["action"], "role": s["role"]} for s in approval.get("steps", []) if s["state"] == approval["first_state"]]


def record_fields(spec):
	doctype = _required(spec, "doctype", "record_fields")
	may = {ptype: bool(frappe.has_permission(doctype, ptype)) for ptype in ("create", "write")}
	if not any(may.values()):
		raise frappe.PermissionError
	meta = frappe.get_meta(doctype)
	if meta.is_submittable:
		may["submit"] = bool(frappe.has_permission(doctype, "submit"))
	levels = set(meta.get_permlevel_access("write"))
	answer = {
		"doctype": doctype,
		"saves_as": saves_as(doctype),
		"may": may,
		"fields": [_described(df) for df in _fillable(meta, levels)],
		"tables": [],
	}
	for df in meta.fields:
		if df.fieldtype not in table_fields or df.hidden or df.read_only or not _permitted(df, levels):
			continue
		table = {"fieldname": df.fieldname, "label": df.label or df.fieldname, "fields": [_described(c) for c in _fillable(frappe.get_meta(df.options), levels)]}
		if df.reqd:
			table["reqd"] = True
		answer["tables"].append(table)
	approval = _approval(doctype)
	if approval:
		answer["approval"] = approval
	return answer
