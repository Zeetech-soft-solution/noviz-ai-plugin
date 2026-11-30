# A document's activity and attachments, and adding to it (call kinds
# get_activity, get_attachment, add_comment, attach_file; the relay's
# modules/documentActivity). Only ERPNext's own functions, as
# frappe.session.user, so ERPNext's permissions and refusals apply exactly as
# on the form:
#   - get_activity: frappe.desk.form.load.get_docinfo, what the form reads for
#     its Activity panel (it checks the user may read the document), with the
#     labels this site's DocType gives the changed fields.
#   - get_attachment: a file ERPNext lists on that document, its content read
#     through Frappe's own File (permission: the user may read the document).
#   - add_comment: frappe.desk.form.utils.add_comment, the comment box (the user
#     may read the document), saved under the user's own name.
#   - attach_file: a file the user sent with the chat's + button (kept here 15
#     minutes for that user only), attached the way the form's Attach button
#     does (the user may write the document).
# Nothing here reads or shapes the answer: the relay does.
import base64
import json
import secrets

import frappe

# Largest attached file returned (base64 in the relay's 5 MB answer limit).
MAX_ATTACHMENT_BYTES = 3_500_000
# How long a file sent with + is kept for attaching: until the user agrees, or this.
HELD_FILE_SECONDS = 15 * 60
_HELD_PREFIX = "noviz_ai:held_file:"


def _required(spec: dict, field: str, kind: str):
	if not spec.get(field):
		frappe.throw(f'Noviz AI: a "{kind}" call spec requires a "{field}" — cannot execute it.')


def _docinfo(doctype: str, name: str) -> dict:
	# get_docinfo reads the document with check_permission=True and puts its
	# answer on frappe.response; it is taken off again so it never reaches the
	# browser's own response.
	from frappe.desk.form.load import get_docinfo

	had = "docinfo" in frappe.response
	before = frappe.response.get("docinfo")
	get_docinfo(doctype=doctype, name=name)
	info = frappe.response.get("docinfo") or {}
	if had:
		frappe.response["docinfo"] = before
	else:
		frappe.response.pop("docinfo", None)
	return info


def _labels(doctype: str, versions: list) -> dict:
	# This site's labels for the fields the versions name: the document's own,
	# and "<table>.<field>" for the line tables a version changed rows of.
	meta = frappe.get_meta(doctype)
	labels = {f.fieldname: f.label for f in meta.fields if f.fieldname and f.label}
	tables = set()
	for v in versions or []:
		try:
			data = json.loads(v.get("data") or "{}") if isinstance(v.get("data"), str) else (v.get("data") or {})
		except ValueError:
			continue
		for row in (data.get("row_changed") or []) + (data.get("added") or []) + (data.get("removed") or []):
			if row and isinstance(row[0], str):
				tables.add(row[0])
	for table in tables:
		field = meta.get_field(table)
		if field and field.options:
			for f in frappe.get_meta(field.options).fields:
				if f.fieldname and f.label:
					labels[f"{table}.{f.fieldname}"] = f.label
	return labels


def get_activity(spec: dict) -> dict:
	_required(spec, "doctype", "get_activity")
	_required(spec, "name", "get_activity")
	info = _docinfo(spec["doctype"], spec["name"])
	return {"docinfo": info, "labels": _labels(spec["doctype"], info.get("versions") or [])}


def get_attachment(spec: dict) -> dict:
	_required(spec, "doctype", "get_attachment")
	_required(spec, "name", "get_attachment")
	_required(spec, "file", "get_attachment")
	# Only a file ERPNext lists as attached to this document, for this user.
	attachments = _docinfo(spec["doctype"], spec["name"]).get("attachments") or []
	wanted = str(spec["file"])
	found = next((f for f in attachments if f.get("name") == wanted), None) or next((f for f in attachments if f.get("file_name") == wanted), None)
	if not found:
		frappe.throw(f'Noviz AI: no file "{wanted}" is attached to {spec["doctype"]} {spec["name"]}.', frappe.DoesNotExistError)
	url = str(found.get("file_url") or "")
	# A file kept on this site (a path on it); a link to another site is not fetched.
	if not url.startswith("/") or url.startswith("//"):
		return {"file": found.get("name"), "file_name": found.get("file_name"), "note": "This attachment is a link to another site, not a file kept in the ERP; it is not read here."}
	file_doc = frappe.get_doc("File", found["name"])
	if not file_doc.has_permission("read"):
		frappe.throw("You do not have permission to open this file.", frappe.PermissionError)
	try:
		content = file_doc.get_content()
	except (FileNotFoundError, OSError, IOError):
		return {"file": found.get("name"), "file_name": found.get("file_name"), "error": "The ERP lists this file on the document, but its site could not find the file's content, so it cannot be read. The user can try opening it in ERPNext."}
	if isinstance(content, str):
		content = content.encode("utf-8")
	if len(content) > MAX_ATTACHMENT_BYTES:
		frappe.throw(f"Noviz AI: this file is larger than {MAX_ATTACHMENT_BYTES / 1_000_000:.1f} MB, too large to read here; open it in ERPNext.")
	import mimetypes

	content_type = mimetypes.guess_type(found.get("file_name") or url)[0] or "application/octet-stream"
	return {"file": found.get("name"), "file_name": found.get("file_name"), "content_type": content_type, "size": len(content), "content_base64": base64.b64encode(content).decode("ascii")}


def _full_name(user: str) -> str:
	return frappe.db.get_value("User", user, "full_name") or user


def add_comment(spec: dict) -> dict:
	_required(spec, "doctype", "add_comment")
	_required(spec, "name", "add_comment")
	text = str((spec.get("values") or {}).get("text") or "").strip()
	if not text:
		frappe.throw('Noviz AI: an "add_comment" call spec requires the comment text.')
	from frappe.desk.form.utils import add_comment as erpnext_add_comment
	from frappe.utils import escape_html

	user = frappe.session.user
	full_name = _full_name(user)
	content = "".join(f"<p>{escape_html(line)}</p>" for line in text.split("\n"))
	comment = erpnext_add_comment(spec["doctype"], spec["name"], content, user, full_name)
	return {"ok": True, "comment": comment.name if comment else None, "doctype": spec["doctype"], "name": spec["name"], "by": full_name, "text": text}


def hold_file(content: bytes, file_name: str) -> str:
	# Kept for attaching to a document (document.attach_file); the relay and the
	# AI only ever see its token and name.
	token = secrets.token_urlsafe(12)
	frappe.cache().set_value(
		_HELD_PREFIX + token,
		{"user": frappe.session.user, "file_name": file_name, "content": base64.b64encode(content).decode("ascii")},
		expires_in_sec=HELD_FILE_SECONDS,
	)
	return token


def attach_file(spec: dict) -> dict:
	_required(spec, "doctype", "attach_file")
	_required(spec, "name", "attach_file")
	_required(spec, "file", "attach_file")
	key = _HELD_PREFIX + str(spec["file"])
	held = frappe.cache().get_value(key)
	if not held or held.get("user") != frappe.session.user:
		frappe.throw("Noviz AI: that file is no longer kept (files are kept 15 minutes, for the user who sent them). Send it again with the + button.", frappe.DoesNotExistError)
	# The form's Attach button: the user may write the document (frappe.handler.upload_file).
	from frappe.handler import check_write_permission

	check_write_permission(spec["doctype"], spec["name"])
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": held["file_name"],
			"attached_to_doctype": spec["doctype"],
			"attached_to_name": spec["name"],
			"folder": "Home/Attachments",
			"is_private": 1,
			"content": base64.b64decode(held["content"]),
		}
	)
	file_doc.save()
	frappe.cache().delete_value(key)
	return {"ok": True, "file": file_doc.name, "file_name": file_doc.file_name, "private": True, "doctype": spec["doctype"], "name": spec["name"]}
