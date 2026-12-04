# Copyright (c) 2026, Zeetech Soft Solution and contributors
# For license information, please see license.txt
#
# A mailbox the agent reads and sends from, set up the same way as the Noviz
# CRM's mailboxes (zeetech_crm CRM Email Inbox): the provider decides the
# servers and the transport, Microsoft 365 goes by Graph (Microsoft switches
# SMTP AUTH off and retired password sign-in for its mail), Gmail and other
# providers by IMAP to read and SMTP to send; OAuth2 with a Connect button, or
# an app password where the provider still accepts one.
import frappe
from frappe import _
from frappe.model.document import Document

from noviz_ai.mail.oauth import central_app

PROVIDERS = {
	"Gmail": {"host": "imap.gmail.com", "port": 993, "smtp_host": "smtp.gmail.com", "smtp_port": 587, "transport": "IMAP"},
	"Microsoft 365": {"host": "outlook.office365.com", "port": 993, "smtp_host": "smtp.office365.com", "smtp_port": 587, "transport": "Graph"},
}

MAILBOX = "Noviz AI Mailbox"


def is_mail_admin(user=None):
	"""The company admin sees and manages every mailbox; everyone else only their own."""
	return "System Manager" in frappe.get_roles(user or frappe.session.user)


def get_permission_query_conditions(user=None):
	user = user or frappe.session.user
	if is_mail_admin(user):
		return ""
	return f"`tabNoviz AI Mailbox`.`user` = {frappe.db.escape(user)}"


def has_permission(doc, ptype=None, user=None):
	user = user or frappe.session.user
	if is_mail_admin(user):
		return True
	return doc.is_new() or doc.user == user


class NovizAIMailbox(Document):
	def validate(self):
		# A person's mailbox is always their own; only the admin sets a company one or someone else's.
		if not is_mail_admin():
			self.user = frappe.session.user

		preset = PROVIDERS.get(self.provider)
		if preset:
			if not self.transport:
				self.transport = preset["transport"]
			self.imap_host, self.imap_port = preset["host"], preset["port"]
			self.smtp_host, self.smtp_port = preset["smtp_host"], preset["smtp_port"]
		self.transport = self.transport or "IMAP"

		if self.transport == "Graph" and self.provider != "Microsoft 365":
			frappe.throw(_("Graph is Microsoft's mail API. For another provider, use IMAP."), title=_("Transport"))
		if self.provider == "Microsoft 365" and self.auth_method == "App Password":
			frappe.throw(_("Microsoft 365 only accepts OAuth2 for mail. Switch the method, or use an app password with Gmail."), title=_("Sign-in"))
		if self.transport == "IMAP" and not self.imap_host:
			frappe.throw(_("The IMAP host is needed."), title=_("Server"))
		if self.auth_method == "App Password" and not self.get_password("password", raise_exception=False):
			frappe.throw(_("An app password is needed, or switch the method to OAuth2."), title=_("App Password"))
		if self.auth_method == "OAuth2" and not self.client_id and not central_app(self.provider):
			frappe.throw(_("A Client ID is needed for OAuth2: register an app with the provider first."), title=_("Client ID"))
		self.connected = 1 if self.auth_method == "OAuth2" and self.get_password("refresh_token", raise_exception=False) else 0
		self._only_one_sender()

	def _only_one_sender(self):
		"""At most one sending mailbox per person, and one for the company."""
		if not self.use_for_sending or not self.enabled:
			return
		others = frappe.get_all(
			MAILBOX,
			filters={"use_for_sending": 1, "enabled": 1, "user": self.user or ["is", "not set"], "name": ["!=", self.name]},
			pluck="name",
			limit=5,
			ignore_permissions=True,
		)
		if others:
			frappe.throw(_("{0} already sends mail. Untick it there first.").format(", ".join(others)), title=_("Send from this mailbox"))
