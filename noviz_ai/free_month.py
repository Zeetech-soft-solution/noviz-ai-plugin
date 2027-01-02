# The free month, started by an administrator inside the chat: registers this
# site with the relay, keeps the key it returns and the chat is ready. Once per
# site (the relay decides).
#
# The relay gives a key only to the site that asks for it. For a moment this
# site shows the SHA-256 of a one-time code (proof, open to everyone because the
# relay has no login here); the relay reads it back from the public address and
# compares it with the code it was sent. The page never shows the code itself.
import hashlib
import secrets

import frappe
import requests
from frappe import _

DEFAULT_RELAY_URL = "https://noviz.in/platform-api"
PROOF_CACHE_KEY = "noviz_ai_free_month_proof"
PROOF_SECONDS = 120
REQUEST_TIMEOUT_SECONDS = 60


@frappe.whitelist(allow_guest=True, methods=["GET"])
def proof():
	"""The hash of the code of a registration that is running now; None at any other time."""
	return frappe.cache().get_value(PROOF_CACHE_KEY, expires=True)


def details():
	"""The company and e-mail address the form starts with."""
	company = frappe.defaults.get_user_default("Company") or frappe.db.get_default("company") or ""
	email = frappe.db.get_value("User", frappe.session.user, "email") or ""
	return {"company": company, "email": "" if email.endswith("@example.com") else email}


@frappe.whitelist(methods=["POST"])
def start(company, email, site_url):
	"""Registers this site. site_url: the address the administrator has open; the relay checks that it is this site."""
	frappe.has_permission("Noviz AI Settings", "write", throw=True)
	settings = frappe.get_single("Noviz AI Settings")
	if settings.get_password("api_key", raise_exception=False):
		frappe.throw(_("Noviz AI already has a key on this site."))

	relay_url = (settings.relay_base_url or DEFAULT_RELAY_URL).rstrip("/")
	code = secrets.token_urlsafe(32)
	frappe.cache().set_value(PROOF_CACHE_KEY, hashlib.sha256(code.encode()).hexdigest(), expires_in_sec=PROOF_SECONDS)
	try:
		response = requests.post(
			f"{relay_url}/free-month/register",
			json={"site_url": site_url, "code": code, "company_name": (company or "").strip(), "admin_email": (email or "").strip()},
			timeout=REQUEST_TIMEOUT_SECONDS,
		)
		reply = response.json()
	except (requests.exceptions.RequestException, ValueError):
		frappe.throw(_("Noviz AI could not be reached. Please try again shortly."))
	finally:
		frappe.cache().delete_value(PROOF_CACHE_KEY)
	if not response.ok or not reply.get("api_key"):
		frappe.throw(reply.get("error") or _("The free month could not be started. Please try again shortly."))

	settings.relay_base_url = relay_url
	settings.api_key = reply["api_key"]
	settings.flags.ignore_mandatory = True
	settings.save()
	return {"free_until": reply.get("free_until")}
