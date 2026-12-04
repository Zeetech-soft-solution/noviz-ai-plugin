"""Reading a mailbox over IMAP, read-only (email_reader.py's guarantees, for a
Noviz AI Mailbox): the folder is opened read-only, so the server itself
refuses any flag, move or delete over the connection, and every message is
fetched with BODY.PEEK[], so reading never marks it seen. Signed in with the
mailbox's app password, or its OAuth2 token (SASL XOAUTH2: Gmail, and
Microsoft 365 over IMAP).
"""

import email as email_lib
import imaplib
from email.utils import parseaddr

from noviz_ai.email_reader import _decode_header_value, _plain_text_body
from noviz_ai.mail.oauth import access_token

MAX_BODY = 4000


def _login(conn, account):
	if account.auth_method == "OAuth2":
		token = access_token(account)
		conn.authenticate("XOAUTH2", lambda _: f"user={account.email_id}\x01auth=Bearer {token}\x01\x01".encode())
	else:
		conn.login(account.email_id, account.get_password("password"))


def fetch_messages(account, limit=10):
	"""The latest messages of the mailbox's folder, newest first."""
	port = int(account.imap_port or 993)
	conn = imaplib.IMAP4_SSL(account.imap_host, port) if account.use_ssl or port == 993 else imaplib.IMAP4(account.imap_host, port)
	try:
		_login(conn, account)
		conn.select(account.folder or "INBOX", readonly=True)
		status, data = conn.search(None, "ALL")
		if status != "OK" or not data or not data[0]:
			return []
		ids = data[0].split()[-limit:]
		out = []
		for msg_id in reversed(ids):
			status, msg_data = conn.fetch(msg_id, "(BODY.PEEK[])")
			if status != "OK" or not msg_data or not msg_data[0]:
				continue
			msg = email_lib.message_from_bytes(msg_data[0][1])
			sender_name, sender = parseaddr(_decode_header_value(msg.get("From")))
			out.append(
				{
					"subject": _decode_header_value(msg.get("Subject")),
					"sender": sender,
					"sender_name": sender_name or sender,
					"date": msg.get("Date"),
					"message_id": msg.get("Message-ID"),
					"in_reply_to": msg.get("In-Reply-To") or msg.get("References"),
					"body": _plain_text_body(msg).strip()[:MAX_BODY],
				}
			)
		return out
	finally:
		for step in (conn.close, conn.logout):
			try:
				step()
			except Exception:
				pass
