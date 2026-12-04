# Background tasks (owner 2026-12-05): scheduled and notification-triggered
# tasks run on the Noviz AI server, by its admin service. This app gives it two
# things, nothing else:
#   - the Background settings, sent to the relay on save (POST /v1/agent/background):
#     on/off, how often it checks, this endpoint, and the ERPNext login the tasks
#     run as (an API key and secret; the relay keeps it encrypted);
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
_FIELDS = ("bg_enabled", "bg_check_minutes", "bg_api_key")


def _changed(settings):
	before = settings.get_doc_before_save()
	if not before:
		return bool(settings.bg_enabled)
	if any(settings.get(f) != before.get(f) for f in _FIELDS):
		return True
	# A Password field reads back masked: a new secret is a value other than the mask.
	return bool(settings.bg_api_secret) and not set(str(settings.bg_api_secret)) <= {"*"}


def send_background_settings(settings):
	"""Settings validate: sends the Background settings to the relay when they changed."""
	if not _changed(settings):
		return
	api_key = settings.get_password("api_key", raise_exception=False)
	if not settings.relay_base_url or not api_key:
		frappe.throw("Save the AI Relay Token API Key first, then set up Background Tasks.")
	body = {
		"enabled": bool(settings.bg_enabled),
		"check_minutes": int(settings.bg_check_minutes or 2),
		"call_url": frappe.utils.get_url(CALL_METHOD),
		"admin_user": frappe.session.user,
	}
	login_key = (settings.bg_api_key or "").strip()
	if login_key:
		user = frappe.db.get_value("User", {"api_key": login_key, "enabled": 1}, "name")
		if not user:
			frappe.throw("Background Login API Key: no enabled ERPNext user has this API key.")
		body["erp_user"] = user
		# A newly typed secret is sent; a masked one is already kept by the relay.
		secret = str(settings.bg_api_secret or "")
		if secret and not set(secret) <= {"*"}:
			body["auth"] = f"token {login_key}:{secret}"
	try:
		response = requests.post(
			f"{settings.relay_base_url.rstrip('/')}/v1/agent/background",
			json=body,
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
		since = frappe.utils.get_datetime(values.get("since")) if values.get("since") else frappe.utils.add_to_date(None, minutes=-5)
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
