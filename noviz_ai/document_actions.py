# Document actions (call kinds "get_actions" and "run_action"): what can
# happen next to one document and running it. ERPNext owns the process:
# the workflow transitions this user may take, submit and cancel come from
# Frappe itself, and every action runs as frappe.session.user through
# Frappe's own functions, so permissions, workflow conditions and ERPNext's
# own refusal messages apply exactly as in the Desk. The relay only declares
# the "make" and "server" actions it may offer (method names), as data.
import inspect

import frappe
from frappe.model.workflow import apply_workflow, get_transitions, get_workflow_name
from frappe.modules.utils import get_module_app


def _read_doc(spec: dict):
	doctype = spec.get("doctype")
	name = spec.get("name")
	if not doctype or not name:
		frappe.throw('Noviz AI: document actions need "doctype" and "name".')
	doc = frappe.get_doc(doctype, name)
	if not doc.has_permission("read"):
		frappe.throw(f"Noviz AI: you do not have permission to read this {doctype} record.", frappe.PermissionError)
	return doc


def _on_this_site(method: str, doctype: str) -> str:
	# The relay declares ERPNext's standard method paths. When the site has
	# the doctype in another app (a fork of ERPNext), the same module path is
	# taken from the app that owns the doctype's module (Frappe's own module
	# map, as Frappe imports it); otherwise unchanged.
	app, _, rest = method.partition(".")
	if not rest or app in frappe.get_installed_apps():
		return method
	return f"{get_module_app(frappe.get_meta(doctype).module)}.{rest}"


def _whitelisted(method: str, doctype: str):
	# Only a method the user could call through the API with their own
	# session anyway: frappe.is_whitelisted raises for anything else.
	if not method or not isinstance(method, str):
		frappe.throw("Noviz AI: this action has no method.")
	fn = frappe.get_attr(_on_this_site(method, doctype))
	frappe.is_whitelisted(fn)
	return fn


def _made_by(fn, doctype: str, name: str, onto=None):
	"""ERPNext's conversion of an earlier document, called with the names its own signature takes:
	most take source_name; the payment from an invoice (get_payment_entry) takes the document type and
	name (dt, dn). onto: the document made so far from other earlier ones, which this one is added to."""
	params = inspect.signature(inspect.unwrap(fn)).parameters
	if onto is not None:
		if "source_name" not in params or "target_doc" not in params:
			frappe.throw(f"ERPNext makes this from one {doctype} at a time.")
		return fn(source_name=name, target_doc=onto)
	if "source_name" in params:
		return fn(source_name=name)
	if "dt" in params and "dn" in params:
		return fn(dt=doctype, dn=name)
	frappe.throw(f"Noviz AI: {fn.__name__} does not take the earlier document.")


def _workflow_state(doc, workflow: str):
	# The field is the workflow's own setting; it need not be "workflow_state".
	return doc.get(frappe.get_cached_value("Workflow", workflow, "workflow_state_field") or "workflow_state")


def _can_amend(doc) -> bool:
	"""As the Desk's own Amend button: a cancelled document, a user who may amend it, not amended before."""
	return bool(
		doc.docstatus == 2
		and frappe.get_meta(doc.doctype).has_field("amended_from")
		and doc.has_permission("amend")
		and frappe.has_permission(doc.doctype, "create")
		and not frappe.db.exists(doc.doctype, {"amended_from": doc.name})
	)


def get_actions(spec: dict) -> dict:
	doc = _read_doc(spec)
	actions = []
	workflow = get_workflow_name(doc.doctype)
	state = None
	if workflow:
		state = _workflow_state(doc, workflow)
		for t in get_transitions(doc):
			actions.append({"kind": "workflow", "action": t.get("action"), "next_state": t.get("next_state")})
	else:
		# With a workflow, submit and cancel happen through its transitions.
		if frappe.get_meta(doc.doctype).is_submittable:
			if doc.docstatus == 0 and doc.has_permission("submit"):
				actions.append({"kind": "submit"})
			if doc.docstatus == 1 and doc.has_permission("cancel"):
				actions.append({"kind": "cancel"})
	if _can_amend(doc):
		actions.append({"kind": "amend"})
	for offer in spec.get("offer") or []:
		kind = offer.get("kind")
		# ERPNext's own condition for offering it (the Desk's Create menu),
		# as filters on this document, matched by Frappe's query engine.
		when = offer.get("when")
		if when and not frappe.db.exists(doc.doctype, {**when, "name": doc.name}):
			continue
		if kind == "make":
			target = offer.get("targetDoctype")
			if target and not frappe.has_permission(target, "create"):
				continue
		elif kind != "server":
			continue
		actions.append({"kind": kind, "action": offer.get("name"), "label": offer.get("label")})
	return {
		"doctype": doc.doctype,
		"name": doc.name,
		"docstatus": doc.docstatus,
		"status": doc.get("status"),
		"workflow": workflow,
		"workflow_state": state,
		"version": str(doc.modified),
		"actions": actions,
	}


def with_next(spec: dict, result: dict) -> dict:
	"""A saved or moved document's answer with its next steps ("_next", as get_actions gives them), when the relay
	asked for them ("next"): one trip instead of two. The change is done and committed; next steps that cannot be read
	are left out, never an error."""
	asked = spec.get("next")
	if isinstance(asked, dict) and result.get("name"):
		try:
			result["_next"] = get_actions({"doctype": result.get("doctype"), "name": result["name"], "offer": asked.get("offer")})
		except Exception:
			frappe.clear_messages()
	return result


def run_action(spec: dict) -> dict:
	if spec.get("key") and (spec.get("action") or {}).get("kind") != "server":
		# Sent with its key: run once, however often it is sent (the connection broke, the button was pressed twice).
		from noviz_ai.changes import step_once

		result = step_once(spec, _run_action)
	else:
		result = _run_action(spec)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit
	return with_next(spec, result)


def via_noviz_ai(doc):
	"""ERPNext's own version history of the document says "via Noviz AI" beside this save (Frappe's updater_reference)."""
	doc.flags.updater_reference = {"doctype": "Noviz AI Settings", "docname": "Noviz AI Settings", "label": frappe._("via {0}").format("Noviz AI")}
	return doc


def in_background(doc, kind: str) -> bool:
	"""ERPNext submits and cancels some documents in the background (a journal of more than 100 lines, a large stock
	reconciliation, a DocType set to be queued): the step was accepted and is not done yet."""
	if kind in ("submit", "cancel"):
		return doc.docstatus != (1 if kind == "submit" else 2)
	return kind == "workflow" and bool(getattr(doc, "is_locked", False))


def _result(doc, kind: str, **more) -> dict:
	return {"ok": True, "doctype": doc.doctype, "name": doc.name, "docstatus": doc.docstatus, "status": doc.get("status"), **more, **({"queued": True} if in_background(doc, kind) else {})}


def _with_comment(doc, spec):
	"""What the user wrote with the step (why it is approved or rejected), kept on the document in the same save."""
	said = str(spec.get("comment") or "").strip()[:2000]
	if said:
		doc.add_comment("Comment", frappe.utils.escape_html(said))


def _run_action(spec: dict) -> dict:
	doc = _read_doc(spec)
	if spec.get("version") and str(doc.modified) != str(spec["version"]):
		frappe.throw(f"{doc.name} was changed by {frappe.utils.get_fullname(doc.modified_by)} since it was shown to you. Open it again before you decide.")
	action = spec.get("action") or {}
	kind = action.get("kind")
	values = action.get("values") or {}

	if kind == "workflow":
		doc = apply_workflow(via_noviz_ai(doc), action.get("action"))
		_with_comment(doc, spec)
		return _result(doc, kind, workflow_state=_workflow_state(doc, get_workflow_name(doc.doctype)))

	if kind in ("submit", "cancel"):
		if get_workflow_name(doc.doctype):
			frappe.throw(f"Noviz AI: {doc.doctype} follows a workflow; use its workflow actions instead of {kind}.")
		via_noviz_ai(doc)
		doc.submit() if kind == "submit" else doc.cancel()
		_with_comment(doc, spec)
		return _result(doc, kind)

	if kind == "amend":
		# Frappe's Amend: a new draft copy that names the cancelled one; it gets the next amendment number on insert.
		if not _can_amend(doc):
			frappe.throw(f"{doc.name} cannot be amended: only a cancelled document can, once, by a user who may amend it.")
		new_doc = frappe.copy_doc(doc)
		new_doc.amended_from = doc.name
		# As the Desk does: dated today, without the old reason, and at the first state of its approval workflow.
		new_doc.update({"amendment_date": frappe.utils.today(), "cancel_reason": None})
		workflow = get_workflow_name(doc.doctype)
		if workflow:
			new_doc.set(frappe.get_cached_value("Workflow", workflow, "workflow_state_field") or "workflow_state", None)
		via_noviz_ai(new_doc).insert()
		return _result(new_doc, kind)

	if kind == "make":
		# ERPNext's own mapper builds the next document; it is saved as a
		# draft, as the Desk does when the user saves the mapped form.
		new_doc = _made_by(_whitelisted(action.get("method"), doc.doctype), doc.doctype, doc.name)
		if isinstance(new_doc, dict):
			new_doc = frappe.get_doc(new_doc)
		if values:
			new_doc.update(values)
		via_noviz_ai(new_doc).insert()
		return _result(new_doc, kind)

	if kind == "server":
		result = _whitelisted(action.get("method"), doc.doctype)(doctype=doc.doctype, name=doc.name, **values)
		return {"ok": True, "doctype": doc.doctype, "name": doc.name, "result": result}

	frappe.throw(f'Noviz AI: unknown document action kind "{kind}".')
