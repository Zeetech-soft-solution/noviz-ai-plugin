# Background tasks (owner 2026-12-05): scheduled and notification-triggered
# tasks run on the Noviz AI server, by its admin service. This app gives it two
# things, nothing else:
#   - the Background settings, sent to the relay on save (POST /v1/agent/background):
#     on/off, how often it checks, this endpoint, and the ERPNext user the tasks
#     run as; Connect Background Login creates that user's API key and sends it
#     (the relay keeps it encrypted; nobody types or sees the secret);
#   - run_call: the "run this call" endpoint. The service sends it the same call
#     specs the chat sends, signed in with that login, so every read runs through
#     dispatcher.py with that user's own ERPNext permissions. Two kinds are its own:
#     "hello" (who the login is: user, roles, what this app runs) and
#     "notifications_since" (that user's new notifications, for the task triggers).
# Which tasks exist and when they run is kept on the server; only a Noviz AI
# admin creates them, in the chat.
import json

import frappe
import requests

REQUEST_TIMEOUT_SECONDS = 30
CALL_METHOD = "/api/method/noviz_ai.background.run_call"
_FIELDS = ("bg_enabled", "bg_check_minutes", "bg_login_user")


def _changed(settings):
	before = settings.get_doc_before_save()
	if not before:
		return bool(settings.bg_enabled)
	return any(settings.get(f) != before.get(f) for f in _FIELDS)


def _post(settings, body):
	"""Sends the Background settings to the relay; a refusal stops with its own message."""
	api_key = settings.get_password("api_key", raise_exception=False)
	if not settings.relay_base_url or not api_key:
		frappe.throw("Save the AI Relay Token API Key first, then set up Background Tasks.")
	try:
		response = requests.post(
			f"{settings.relay_base_url.rstrip('/')}/v1/agent/background",
			json={**body, "admin_user": frappe.session.user},
			headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
			timeout=REQUEST_TIMEOUT_SECONDS,
		)
	except requests.exceptions.RequestException as e:
		frappe.throw(f"Background Tasks could not be saved: Noviz AI could not be reached ({e}). Try again shortly.")
	if not response.ok:
		try:
			message = response.json().get("error")
		except ValueError:
			message = None
		frappe.throw(message or f"Background Tasks could not be saved (Noviz AI answered {response.status_code}).")


def _body(settings):
	return {
		"enabled": bool(settings.bg_enabled),
		"check_minutes": int(settings.bg_check_minutes or 2),
		"call_url": frappe.utils.get_url(CALL_METHOD),
		"erp_user": settings.bg_login_user or None,
	}


def send_background_settings(settings):
	"""Settings validate: sends the Background settings to the relay when they changed.
	A new login user is not connected until Connect Background Login."""
	if not _changed(settings):
		return
	before = settings.get_doc_before_save()
	if before and settings.bg_login_user != before.get("bg_login_user"):
		settings.bg_login_connected = 0
	if settings.bg_enabled and not settings.bg_login_connected:
		# Switched on before a login is connected: kept off on the relay until Connect.
		_post(settings, {**_body(settings), "enabled": False})
		return
	_post(settings, _body(settings))


@frappe.whitelist(methods=["POST"])
def connect_login():
	"""Creates the Background Login User's API key (ERPNext's own generate_keys)
	and sends the login to Noviz AI. The secret goes only to Noviz AI, never to
	the browser."""
	frappe.only_for("System Manager")
	settings = frappe.get_single("Noviz AI Settings")
	if not settings.bg_login_user:
		frappe.throw("Choose the Background Login User first.")
	from frappe.core.doctype.user.user import generate_keys

	keys = generate_keys(settings.bg_login_user) or {}
	api_key = keys.get("api_key") or frappe.db.get_value("User", settings.bg_login_user, "api_key")
	secret = keys.get("api_secret")
	if not api_key or not secret:
		frappe.throw("ERPNext did not create an API key for this user.")
	_post(settings, {**_body(settings), "auth": f"token {api_key}:{secret}"})
	settings.db_set("bg_login_connected", 1)
	return {"message": f"Background login connected: tasks run as {settings.bg_login_user}."}


@frappe.whitelist(methods=["POST"])
def run_call(spec):
	"""One call spec from the Noviz AI admin service, run as the signed-in login (its API key)."""
	if frappe.session.user == "Guest":
		frappe.throw("Sign in with the Background Tasks login.", frappe.PermissionError)
	call = json.loads(spec) if isinstance(spec, str) else (spec or {})
	kind = call.get("kind")
	if kind == "hello":
		from noviz_ai.api import capabilities_for

		return {"user": frappe.session.user, "roles": frappe.get_roles(frappe.session.user), "capabilities": capabilities_for()}
	if kind == "notifications_since":
		values = call.get("values") or {}
		since = _site_time(values.get("since")) if values.get("since") else frappe.utils.add_to_date(None, minutes=-5)
		limit = min(int(values.get("limit") or 50), 200)
		return frappe.get_list(
			"Notification Log",
			filters={"creation": [">", since]},
			fields=["name as id", "subject", "document_type", "document_name", "from_user", "creation"],
			order_by="creation asc",
			limit_page_length=limit,
		)
	from noviz_ai.api import _execute_call_spec_safely

	return _execute_call_spec_safely(call)


def _site_time(moment):
	"""The admin service's moment (UTC, ISO) as this site's own time: ERPNext keeps
	creation times in the site's time zone (Asia/Kolkata, Asia/Makassar, ...)."""
	from datetime import datetime, timezone

	from frappe.utils import convert_utc_to_system_timezone

	dt = datetime.fromisoformat(str(moment).replace("Z", "+00:00"))
	if dt.tzinfo:
		dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
	return convert_utc_to_system_timezone(dt).replace(tzinfo=None)

