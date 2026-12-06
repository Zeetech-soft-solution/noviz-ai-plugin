"""Email for the Noviz AI agent: what this ERPNext sends and reads with, whom a
document's email goes to, sending it, and reading a mailbox.

Every way mail can go, as ERPNext and the Noviz AI app are set up:
- a Noviz AI Mailbox (the Noviz CRM's setup): Microsoft 365 by Graph, Gmail and
  other providers by IMAP/SMTP, OAuth2 or an app password; a person's own
  mailbox, or the company's;
- ERPNext's own Email Account (SMTP, Gmail / Microsoft OAuth through a
  Connected App, Frappe Mail): sent with frappe.core.doctype.communication.
  email.make, exactly as the desk's Email button sends;
- the Noviz AI Settings mailbox (one IMAP/SMTP login), kept for sites set up
  that way.
Which way an email goes is decided here, from that setup, never by the relay:
the mailbox named in the call, else the person's own sending mailbox, else the
company's, else ERPNext's default outgoing Email Account, else the Settings
mailbox. An email about a document is filed on that document's timeline
(a Communication linked to it), as ERPNext files its own.

Call kinds (dispatcher.py): email_setup, email_rules, email_recipients,
email_send, email_list. Everything runs as frappe.session.user; nothing returns a secret.
"""

import frappe
from frappe import _
from frappe.utils import cint, strip_html

MAILBOX = "Noviz AI Mailbox"
ACCOUNT = "Email Account"
MAX_LIST = 50
# The records whose own email a document's link points at (Customer, Supplier, Contact, ...) are
# found from the document's metadata: every Link field, followed one step, read for its Email fields.
MAX_LINKS = 12

ACCOUNT_FIELDS = [
	"name", "email_id", "email_account_name", "service", "auth_method", "enable_incoming", "enable_outgoing",
	"default_incoming", "default_outgoing", "awaiting_password", "smtp_server", "email_server", "connected_app",
]


# ── the setup ────────────────────────────────────────────────────────────────


def _describe_account(a):
	get = a.get if isinstance(a, dict) else lambda k, d=None: getattr(a, k, d)
	return {
		"kind": "erpnext_email_account",
		"name": get("name"),
		"email_id": get("email_id"),
		"service": get("service") or "",
		"sign_in": get("auth_method") or "Basic",
		"connected_app": get("connected_app") or "",
		"reads": bool(get("enable_incoming")),
		"sends": bool(get("enable_outgoing")),
		"default_outgoing": bool(get("default_outgoing")),
		"awaiting_password": bool(get("awaiting_password")),
	}


def _describe_mailbox(m):
	return {
		"kind": "noviz_ai_mailbox",
		"name": m.name,
		"email_id": m.email_id,
		"provider": m.provider,
		"transport": m.transport or "IMAP",
		"sign_in": m.auth_method,
		"connected": bool(m.connected) if m.auth_method == "OAuth2" else True,
		"owner": m.user or "company",
		"sends": bool(m.use_for_sending),
	}


def _erpnext_outgoing():
	from frappe.email.doctype.email_account.email_account import EmailAccount

	try:
		return EmailAccount.find_outgoing(_raise_error=False)
	except Exception:
		return None


def _erpnext_accounts():
	meta = frappe.get_meta(ACCOUNT)
	fields = ["name"] + [f for f in ACCOUNT_FIELDS[1:] if meta.has_field(f)]
	try:
		return [_describe_account(r) for r in frappe.get_list(ACCOUNT, fields=fields, order_by="name asc", limit_page_length=MAX_LIST)]
	except frappe.PermissionError:
		return None


def _mailboxes():
	if not frappe.db.exists("DocType", MAILBOX):
		return []
	names = frappe.get_list(MAILBOX, filters={"enabled": 1}, pluck="name", order_by="name asc", limit_page_length=MAX_LIST)
	return [frappe.get_doc(MAILBOX, n) for n in names]


def _settings_mailbox():
	s = frappe.get_single("Noviz AI Settings")
	if not s.get("email_username"):
		return None
	return {"kind": "noviz_ai_settings", "name": "Noviz AI Settings", "email_id": s.email_username, "reads": bool(s.get("email_host")), "sends": bool(s.get("smtp_host"))}


def _sending_mailbox(user):
	"""The person's own sending mailbox, else the company's (read as the system: anyone may send by it)."""
	if not frappe.db.exists("DocType", MAILBOX):
		return None
	for owner in ([user] if user and user != "Guest" else []) + [["is", "not set"]]:
		name = frappe.db.get_value(MAILBOX, {"use_for_sending": 1, "enabled": 1, "user": owner}, "name")
		if name:
			return frappe.get_doc(MAILBOX, name)
	return None


def _route(mailbox=None):
	"""How an email goes: ("mailbox", doc) | ("erpnext", Email Account) | ("settings", None) | (None, reason)."""
	if mailbox:
		if frappe.db.exists(MAILBOX, mailbox):
			doc = frappe.get_doc(MAILBOX, mailbox)
			if not doc.has_permission("read") and doc != _sending_mailbox(frappe.session.user):
				frappe.throw(_("You may not send from {0}.").format(mailbox), frappe.PermissionError)
			return "mailbox", doc
		if frappe.db.exists(ACCOUNT, mailbox):
			return "erpnext", frappe.get_doc(ACCOUNT, mailbox)
		frappe.throw(_("There is no mailbox or Email Account named {0}.").format(mailbox))
	box = _sending_mailbox(frappe.session.user)
	if box:
		return "mailbox", box
	account = _erpnext_outgoing()
	if account:
		return "erpnext", account
	if (_settings_mailbox() or {}).get("sends"):
		return "settings", None
	return None, _("No email is set up to send from: add a Noviz AI Mailbox or an ERPNext Email Account.")


def email_setup(spec=None):
	"""What this ERPNext sends and reads with, and the way an email would go now."""
	way, target = _route()
	sends_by = (
		_describe_mailbox(target) if way == "mailbox"
		else _describe_account(target) if way == "erpnext"
		else _settings_mailbox() if way == "settings"
		else None
	)
	accounts = _erpnext_accounts()
	return {
		"sends_by": sends_by,
		"cannot_send": None if sends_by else target,
		"mailboxes": [_describe_mailbox(m) for m in _mailboxes()],
		"erpnext_email_accounts": accounts,
		"erpnext_email_accounts_note": None if accounts is not None else _("You may not read ERPNext's Email Accounts (ERPNext permission)."),
		"settings_mailbox": _settings_mailbox(),
	}


# ── whom a document's email goes to ──────────────────────────────────────────


def _email_values(doc):
	"""The document's own email fields (Data fields ERPNext marks Email) with a value."""
	out = []
	for df in doc.meta.fields:
		if df.fieldtype == "Data" and df.options == "Email" and doc.get(df.fieldname):
			out.append({"email": doc.get(df.fieldname), "field": df.label or df.fieldname, "from": f"{doc.doctype} {doc.name}"})
	return out


def email_recipients(spec):
	"""Whom an email about a document goes to, from ERPNext: the document's own email fields, then
	those of the records it links to (its customer, supplier, contact, ...), each read with the user's permission."""
	doctype, name = spec.get("doctype"), spec.get("name")
	if not (doctype and name):
		frappe.throw(_("The document (doctype and name) is needed."))
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	found = _email_values(doc)
	followed = 0
	for df in doc.meta.fields:
		if df.fieldtype != "Link" or not doc.get(df.fieldname) or followed >= MAX_LINKS:
			continue
		target = df.options
		if not frappe.get_meta(target).get("fields", {"fieldtype": "Data", "options": "Email"}):
			continue
		followed += 1
		try:
			linked = frappe.get_doc(target, doc.get(df.fieldname))
			if linked.has_permission("read"):
				found += _email_values(linked)
		except frappe.DoesNotExistError:
			continue
	seen, recipients = set(), []
	for r in found:
		key = r["email"].strip().lower()
		if key and key not in seen:
			seen.add(key)
			recipients.append(r)
	# The document's email thread, newest first: who wrote, to whom, and what (a reply may name
	# someone else to send to; the agent reads it and decides).
	return {"doctype": doctype, "name": name, "title": doc.get_title(), "recipients": recipients, "thread": _thread(doctype, name)}


THREAD_LIMIT = 10
THREAD_TEXT = 600


def _thread(doctype, name):
	rows = frappe.get_list(
		"Communication",
		filters={"reference_doctype": doctype, "reference_name": name, "communication_medium": "Email"},
		fields=["name", "sent_or_received", "sender", "recipients", "cc", "subject", "content", "communication_date"],
		order_by="communication_date desc",
		limit_page_length=THREAD_LIMIT,
	)
	return [
		{
			"direction": r.sent_or_received,
			"from": r.sender,
			"to": r.recipients,
			"cc": r.cc,
			"subject": r.subject,
			"date": r.communication_date,
			"text": " ".join(strip_html(r.content or "").split())[:THREAD_TEXT],
			"communication": r.name,
		}
		for r in rows
	]


# ── sending ──────────────────────────────────────────────────────────────────


def _addresses(value):
	items = value if isinstance(value, list) else str(value or "").replace(";", ",").split(",")
	out = []
	for raw in items:
		address = str(raw).strip().strip("<>")
		if address and "@" in address and address.lower() not in {a.lower() for a in out}:
			out.append(address)
	return out


def _print(doctype, name, print_format):
	"""The document's print as a PDF attachment ({fname, fcontent}), as ERPNext attaches it."""
	return frappe.attach_print(doctype, name, print_format=print_format or None)


def _file_on_timeline(doctype, name, sender, to, cc, subject, html, message_id=None):
	"""The sent email on the document's timeline (a Communication linked to it), as ERPNext files its own."""
	comm = frappe.get_doc({
		"doctype": "Communication",
		"communication_type": "Communication",
		"communication_medium": "Email",
		"sent_or_received": "Sent",
		"subject": subject,
		"content": html,
		"sender": sender,
		"recipients": ", ".join(to),
		"cc": ", ".join(cc) or None,
		"reference_doctype": doctype or None,
		"reference_name": name or None,
		"message_id": (message_id or "").strip("<>") or None,
		"email_status": "Open",
	})
	comm.insert(ignore_permissions=True)
	return comm.name


def email_send(spec):
	"""Send one email, the way the setup says (see _route). Returns how it went and the timeline record."""
	to, cc = _addresses(spec.get("to")), _addresses(spec.get("cc"))
	subject, body = (spec.get("subject") or "").strip(), spec.get("body") or ""
	doctype, name = spec.get("doctype"), spec.get("name")
	if not to or not subject or not strip_html(body).strip():
		frappe.throw(_("An email needs a recipient, a subject and a message."))
	if doctype and name:
		frappe.get_doc(doctype, name).check_permission("read")
	html = body if "<" in body else "<div>" + frappe.utils.escape_html(body).replace("\n", "<br>") + "</div>"
	attachments = [_print(doctype, name, spec.get("print_format"))] if doctype and name and spec.get("attach_print") else []

	way, target = _route(spec.get("mailbox"))
	if way is None:
		frappe.throw(target)

	if way == "erpnext":
		# ERPNext's own send: queued through the Email Account, filed on the document's timeline.
		from frappe.core.doctype.communication.email import make

		result = make(
			doctype=doctype, name=name, content=html, subject=subject, recipients=", ".join(to), cc=", ".join(cc) or None,
			sender=target.email_id, send_email=True, print_format=spec.get("print_format") if spec.get("attach_print") else None,
			attachments=[], communication_medium="Email",
		)
		return {"sent": True, "by": _describe_account(target), "to": to, "cc": cc, "communication": result.get("name")}

	if way == "mailbox":
		from noviz_ai.mail import graph, smtp

		try:
			send = graph.send_message if target.transport == "Graph" else smtp.send_message
			message_id = send(target, to=to, cc=cc, subject=subject, html=html, attachments=attachments)
		except Exception as e:
			frappe.db.set_value(MAILBOX, target.name, "last_error", str(e)[:500], update_modified=False)
			frappe.throw(_("{0} could not send: {1}").format(target.email_id, str(e)))
		comm = _file_on_timeline(doctype, name, target.email_id, to, cc, subject, html, message_id)
		return {"sent": True, "by": _describe_mailbox(target), "to": to, "cc": cc, "communication": comm}

	# The Noviz AI Settings mailbox (one SMTP login).
	from noviz_ai.email_sender import send_reply

	settings = frappe.get_single("Noviz AI Settings")
	send_reply(", ".join(to), subject, html)
	comm = _file_on_timeline(doctype, name, settings.email_username, to, cc, subject, html)
	return {"sent": True, "by": _settings_mailbox(), "to": to, "cc": cc, "communication": comm}


# ── reading ──────────────────────────────────────────────────────────────────


def email_list(spec):
	"""The latest emails of a mailbox (named, else the person's own, else the company's), read-only."""
	limit = max(1, min(cint(spec.get("limit")) or 10, MAX_LIST))
	name = spec.get("mailbox")
	box = frappe.get_doc(MAILBOX, name) if name and frappe.db.exists(MAILBOX, name) else None
	if box:
		box.check_permission("read")
	else:
		boxes = [m for m in _mailboxes() if m.user == frappe.session.user] or [m for m in _mailboxes() if not m.user]
		box = boxes[0] if boxes else None
	if box:
		from noviz_ai.mail import graph, imap

		messages = graph.latest_messages(box, limit) if box.transport == "Graph" else imap.fetch_messages(box, limit)
		return {"mailbox": _describe_mailbox(box), "emails": [_with_document(m) for m in messages]}
	if (_settings_mailbox() or {}).get("reads"):
		from noviz_ai.email_reader import fetch_recent_emails

		return {"mailbox": _settings_mailbox(), "emails": fetch_recent_emails(limit=limit)}
	return {"mailbox": None, "emails": [], "note": _("No mailbox is set up to read.")}


# ── which documents are emailed, and when ───────────────────────────────────


RULE = "Noviz AI Email Rule"


def email_rules(spec=None):
	"""The company's email rules (Noviz AI Email Rule) and ERPNext's own Notifications that email,
	optionally for one DocType: what the agent may email about, when, and whom it usually goes to."""
	doctype = (spec or {}).get("doctype")
	filters = {"enabled": 1, **({"document_type": doctype} if doctype else {})}
	rules = []
	if frappe.db.exists("DocType", RULE):
		rules = frappe.get_list(
			RULE, filters=filters,
			fields=["name", "document_type", "event", "workflow_state", "date_field", "days", "condition", "purpose", "recipient_hint", "attach_print", "print_format", "mailbox"],
			order_by="document_type asc", limit_page_length=MAX_LIST,
		)
	notifications = []
	try:
		n_filters = {"enabled": 1, "channel": "Email", **({"document_type": doctype} if doctype else {})}
		notifications = frappe.get_list("Notification", filters=n_filters, fields=["name", "document_type", "event", "subject"], limit_page_length=MAX_LIST)
	except frappe.PermissionError:
		notifications = None
	return {"rules": rules, "erpnext_notifications": notifications}


def _with_document(message):
	"""A received email with the document it answers: the sent email it replies to (In-Reply-To,
	the Message-ID kept on the Communication when it was sent) names the document."""
	reply_to = (message.get("in_reply_to") or "").strip().split()[0:1]
	if reply_to:
		ref = frappe.db.get_value("Communication", {"message_id": reply_to[0].strip("<>")}, ["reference_doctype", "reference_name"], as_dict=True)
		if ref and ref.reference_doctype:
			message["document"] = {"doctype": ref.reference_doctype, "name": ref.reference_name}
	return message
