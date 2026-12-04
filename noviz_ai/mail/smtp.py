"""Our own SMTP sender (the Noviz CRM's, zeetech_crm/api/smtp.py).

Frappe has an SMTP sender and this is deliberately not it. Using Frappe's means
the mailbox is an `Email Account`, which is also what its incoming pull reads --
and that pull can flag, move and expunge mail. Keeping send and receive on our
own records means Frappe is never given the mailbox at all, so there is nothing
of ours for it to rearrange.

Used for Gmail, which still accepts an app password over SMTP, and for any other
IMAP provider. Microsoft 365 does not come through here: the tenants that have
switched SMTP off would fail on the first send, so Outlook goes by Graph.
"""

import base64
import mimetypes
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import frappe
from frappe import _

from noviz_ai.mail.oauth import access_token


def _login(server, account):
	if account.auth_method == "OAuth2":
		# SASL XOAUTH2, the same mechanism IMAP uses. `docmd` rather than
		# `login` because smtplib has no OAuth path of its own.
		sasl = f"user={account.email_id}\x01auth=Bearer {access_token(account)}\x01\x01"
		code, response = server.docmd("AUTH", "XOAUTH2 " + base64.b64encode(sasl.encode()).decode())
		if code != 235:
			raise RuntimeError(_("The mail server refused the access token: {0}").format(response))
	else:
		server.login(account.email_id, account.get_password("password"))


def _attach(message, file_urls):
	"""Files ERPNext already holds, attached to the message."""
	for url in file_urls or []:
		# A file made for this email (a document's print, {fname, fcontent}) or one ERPNext holds.
		if isinstance(url, dict):
			name, content = url["fname"], url["fcontent"]
		else:
			file_doc = frappe.get_doc("File", {"file_url": url})
			name, content = file_doc.file_name or url.rsplit("/", 1)[-1], file_doc.get_content()
		if isinstance(content, str):
			content = content.encode()

		guessed, _ = mimetypes.guess_type(name)
		maintype, _, subtype = (guessed or "application/octet-stream").partition("/")
		message.add_attachment(content, maintype=maintype, subtype=subtype, filename=name)


def send_message(account, to, cc, subject, html, reply_to=None, attachments=None):
	"""Send one message through the mailbox.

	Returns the Message-ID it was given, which is the thing that makes the reply
	findable later -- without it there is nothing to match a reply against.
	"""
	message = EmailMessage()
	message["Subject"] = subject
	message["From"] = formataddr((account.mailbox_name or "", account.email_id))
	message["To"] = ", ".join(to)
	if cc:
		message["Cc"] = ", ".join(cc)
	if reply_to:
		message["Reply-To"] = reply_to

	# A Message-ID of our own, kept on the record: the reply that comes back
	# carries it in In-Reply-To, and that is how the reply is threaded.
	message_id = make_msgid()
	message["Message-ID"] = message_id

	message.set_content("This message is best viewed in an email client that shows HTML.")
	message.add_alternative(html, subtype="html")
	_attach(message, attachments)

	host = account.smtp_host or account.imap_host
	port = int(account.smtp_port or 587)
	context = ssl.create_default_context()

	try:
		if account.use_starttls:
			server = smtplib.SMTP(host, port, timeout=60)
			server.ehlo()
			server.starttls(context=context)
			server.ehlo()
		else:
			server = smtplib.SMTP_SSL(host, port, timeout=60, context=context)

		with server:
			_login(server, account)
			server.send_message(message)
	except smtplib.SMTPException as e:
		# The server's own words, not "sending failed": an app password that was
		# revoked and a mailbox that is over quota look identical otherwise.
		raise RuntimeError(str(e)) from e

	return message_id
