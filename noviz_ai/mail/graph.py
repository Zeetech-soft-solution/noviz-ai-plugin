"""Microsoft Graph: Outlook mail, read and sent (the Noviz CRM's own client,
zeetech_crm/api/graph.py, for the Noviz AI app's mailboxes).

Graph rather than IMAP and SMTP for Microsoft, for two reasons that are both
about what actually works on a real tenant. Microsoft has been switching SMTP
AUTH off by default, so sending through an SMTP account is a configuration
somebody has to go and change and a support call when it silently is not; and
Graph is where Outlook's own features live, so this is the path Microsoft
maintains rather than the one it tolerates.

Reading is read-only in the strongest sense the API offers: the token is asked
for `Mail.Read`, the calls are GETs, and nothing here can move, flag or delete a
message -- Graph has no verb for it in this client at all. Marking mail as read
is deliberately not done either: somebody's unread count is theirs.
"""

import base64

import frappe
from frappe import _
from frappe.utils import cint, get_datetime

from noviz_ai.mail.oauth import access_token

GRAPH = "https://graph.microsoft.com/v1.0"

# What is asked for on every message. `$select` is not a nicety: without it
# Graph returns the full body of every row, so a first sync of a month's mail
# pulls megabytes to throw most of it away. The headers are the exception --
# they are wanted, because In-Reply-To is how a reply is threaded back onto the
# record it answers.
SELECT = (
	"id,internetMessageId,conversationId,subject,from,toRecipients,ccRecipients,"
	"receivedDateTime,sentDateTime,bodyPreview,body,hasAttachments,isDraft,internetMessageHeaders"
)

# Inline attachments have to be sent whole inside the JSON body, and Graph caps
# that request at about 4 MB. An upload session is the way past it; rather than
# half-support that, the limit is stated and the send fails loudly.
INLINE_LIMIT = 3 * 1024 * 1024


def _headers(account):
	return {"Authorization": f"Bearer {access_token(account)}", "Accept": "application/json"}


def _get(url, account, params=None):
	import requests

	response = requests.get(url, headers=_headers(account), params=params, timeout=60)
	if response.status_code >= 400:
		raise RuntimeError(_graph_error(response))
	body = response.json()
	return body


def _graph_error(response):
	try:
		error = response.json().get("error", {})
		message = error.get("message") or response.text[:300]
	except Exception:
		message = response.text[:300]
	return _("Microsoft returned {0}: {1}").format(response.status_code, message)


# ── reading ──────────────────────────────────────────────────────────────────


def fetch_messages(account, since, limit=200, folder="inbox"):
	"""Inbox messages received since a moment, newest first.

	Paged by following `@odata.nextLink`, because Graph returns at most 50 rows
	however small the `$top` is and silently stops -- a sync that read only the
	first page would look like it worked and quietly lose the rest.
	"""
	since_iso = get_datetime(since).strftime("%Y-%m-%dT%H:%M:%SZ")
	# "inbox" or "sentitems" (Graph's well-known folder names); sent mail is
	# ordered by when it was sent
	stamp = "sentDateTime" if folder == "sentitems" else "receivedDateTime"
	url = f"{GRAPH}/me/mailFolders/{folder}/messages"
	params = {
		"$select": SELECT,
		"$filter": f"{stamp} ge {since_iso} and isDraft eq false",
		"$orderby": f"{stamp} asc",
		"$top": "50",
	}

	max_rows = cint(limit) or 200
	messages = []
	while url and len(messages) < max_rows:
		body = _get(url, account, params)
		# The next link already carries the whole query, so the original params
		# must not be sent with it.
		params = None
		messages.extend(body.get("value") or [])
		url = body.get("@odata.nextLink")

	return messages[:max_rows]


def _header_value(message, name):
	for header in message.get("internetMessageHeaders") or []:
		if (header.get("name") or "").lower() == name.lower():
			return header.get("value")
	return None


def _address_of(entry):
	email = ((entry or {}).get("emailAddress") or {}).get("address") or ""
	return email.strip().lower()


def message_to_fields(message):
	"""A Graph message, as the fields the agent is shown.

	Kept separate from the insert so the shape can be read and tested without a
	database: the mapping is the part worth getting right, and it is the part
	that is hard to see once it is buried in an insert.
	"""
	sender = _address_of(message.get("from"))
	recipients = [a for a in (_address_of(r) for r in message.get("toRecipients") or []) if a]
	cc = [a for a in (_address_of(r) for r in message.get("ccRecipients") or []) if a]

	body = message.get("body") or {}
	content = body.get("content") or message.get("bodyPreview") or ""
	if (body.get("contentType") or "").lower() != "html":
		content = (
			"<div>" + content.replace("&", "&amp;").replace("<", "&lt;").replace("\n", "<br>") + "</div>"
		)

	return {
		"subject": (message.get("subject") or _("(no subject)"))[:140],
		"sender": sender,
		"recipients": ", ".join(recipients),
		"cc": ", ".join(cc),
		"content": content,
		"text_content": message.get("bodyPreview") or "",
		"message_id": message.get("internetMessageId") or None,
		"in_reply_to": _header_value(message, "In-Reply-To") or _header_value(message, "References"),
		"communication_date": message.get("receivedDateTime") or message.get("sentDateTime"),
		"has_attachment": 1 if message.get("hasAttachments") else 0,
	}


# ── sending ──────────────────────────────────────────────────────────────────


def _attachments_for(file_urls):
	"""Local files, as Graph attachments.

	A file ERPNext already holds is read back and inlined. Graph wants base64 in
	the JSON body, which is why there is a size limit and why it is checked here
	with a message that says what to do, rather than failing at the API with a
	413.
	"""
	out = []
	total = 0
	for url in file_urls or []:
		# A file made for this email (a document's print, {fname, fcontent}) or one ERPNext holds.
		if isinstance(url, dict):
			name, content = url["fname"], url["fcontent"]
		else:
			file_doc = frappe.get_doc("File", {"file_url": url})
			name, content = file_doc.file_name or url.rsplit("/", 1)[-1], file_doc.get_content()
		if isinstance(content, str):
			content = content.encode()
		total += len(content)
		if total > INLINE_LIMIT:
			frappe.throw(
				_("Attachments must total under 3 MB to send through Microsoft Graph. Send a link instead.")
			)
		out.append(
			{
				"@odata.type": "#microsoft.graph.fileAttachment",
				"name": name,
				"contentBytes": base64.b64encode(content).decode(),
			}
		)
	return out


def send_message(account, to, cc, subject, html, reply_to=None, attachments=None):
	"""Send through the mailbox, and say what Message-ID it went out with.

	Built as a draft and then sent, rather than posted to `sendMail` in one go.
	`sendMail` answers 202 with an empty body and never says what Message-ID the
	message was given -- and that id is the only thing a reply's `In-Reply-To`
	can be matched against, so without it a reply to an Outlook message could
	only be guessed at from the sender's address. Creating the message first
	returns the id; sending it afterwards is one more call for an exact thread.
	"""
	import requests

	message = {
		"subject": subject,
		"body": {"contentType": "HTML", "content": html},
		"toRecipients": [{"emailAddress": {"address": a}} for a in to],
	}
	if cc:
		message["ccRecipients"] = [{"emailAddress": {"address": a}} for a in cc]
	if reply_to:
		message["replyTo"] = [{"emailAddress": {"address": reply_to}}]

	attachment_payload = _attachments_for(attachments)
	if attachment_payload:
		message["attachments"] = attachment_payload

	created = requests.post(
		f"{GRAPH}/me/messages",
		headers={**_headers(account), "Content-Type": "application/json"},
		json=message,
		timeout=60,
	)
	if created.status_code >= 400:
		raise RuntimeError(_graph_error(created))

	draft = created.json()
	message_id = draft.get("internetMessageId")

	sent = requests.post(
		f"{GRAPH}/me/messages/{draft['id']}/send",
		headers=_headers(account),
		timeout=60,
	)
	if sent.status_code >= 400:
		raise RuntimeError(_graph_error(sent))

	return message_id


def latest_messages(account, limit=10, folder="inbox"):
	"""The latest messages of a folder, newest first, as the agent is shown them."""
	body = _get(
		f"{GRAPH}/me/mailFolders/{folder}/messages",
		account,
		{"$select": SELECT, "$orderby": "receivedDateTime desc", "$top": str(max(1, min(cint(limit) or 10, 50)))},
	)
	out = []
	for message in body.get("value") or []:
		fields = message_to_fields(message)
		out.append({
			"subject": fields["subject"],
			"sender": fields["sender"],
			"date": fields["communication_date"],
			"message_id": fields["message_id"],
			"in_reply_to": fields["in_reply_to"],
			"body": fields["text_content"],
		})
	return out
