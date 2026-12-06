"""Granting a mailbox access, once, by hand (the Noviz CRM's own flow,
zeetech_crm/api/oauth.py, for the Noviz AI app's mailboxes).

Microsoft 365 no longer accepts a password for IMAP -- it was retired in 2022 --
so a mailbox there has to authenticate with an OAuth2 token. Gmail accepts
either, and an app password is the simpler path for it, which is why both
methods exist on the mailbox rather than only this one.

This is the authorization-code flow, done here rather than handed to Frappe
because Frappe's OAuth is wired to its own `Email Account` for sending and
receiving together. Here it grants exactly one scope -- read the mailbox -- to
exactly one mailbox, and the token it stores can do nothing else. The user
consents in the provider's own window; Noviz AI never sees the password.

The token that comes back is a refresh token, which is the durable part. Access
tokens are minted from it on demand and cached only until they expire.
"""

import os
import urllib.parse

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now

INBOX = "Noviz AI Mailbox"

# One scope set per provider AND transport, because they are genuinely
# different permissions: Graph wants `Mail.Read`, IMAP wants
# `IMAP.AccessAsUser.All`, and asking for the wrong one produces a token that
# authenticates fine and then fails on the first call.
#
# Only mail: the agent reads and sends; nothing here needs a calendar or a
# directory. `Mail.Send` because a Microsoft tenant with SMTP switched off --
# the default for new ones -- has no other way to send.
PROVIDERS = {
	("Gmail", "IMAP"): {
		"authorize": "https://accounts.google.com/o/oauth2/v2/auth",
		"token": "https://oauth2.googleapis.com/token",
		"scope": "https://mail.google.com/",
		# Google only returns a refresh token when these are asked for, and only
		# on a consent that has not been granted before.
		"extra": {"access_type": "offline", "prompt": "consent"},
	},
	("Microsoft 365", "Graph"): {
		"authorize": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
		"token": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
		# Mail read and send. User.Read because Graph refuses a token that
		# cannot identify who it is acting as.
		"scope": "offline_access User.Read Mail.Read Mail.Send",
		"extra": {},
	},
	("Microsoft 365", "IMAP"): {
		"authorize": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
		"token": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
		"scope": "offline_access https://outlook.office.com/IMAP.AccessAsUser.All",
		"extra": {},
	},
}

_STATE_PREFIX = "noviz_ai_mailbox_oauth:"
_STATE_TTL = 600  # ten minutes to finish consenting in another window


_CALLBACK = "/api/method/noviz_ai.mail.oauth.callback"

# One Noviz app per provider, registered once and used by every Noviz
# application and site, so a customer only presses Connect. The values come
# from the stack's .env (docker compose passes them to every app container;
# never in the database or git):
#   NOVIZ_MS_TENANT_ID, NOVIZ_MS_CLIENT_ID, NOVIZ_MS_CLIENT_SECRET
#   NOVIZ_GOOGLE_CLIENT_ID, NOVIZ_GOOGLE_CLIENT_SECRET
#   NOVIZ_OAUTH_CALLBACK_HOST   the shared callback host
# A mailbox with its own Client ID and Secret uses those instead.
_CENTRAL = {"Microsoft 365": "NOVIZ_MS", "Gmail": "NOVIZ_GOOGLE"}


def _env(name):
	return (os.environ.get(name) or "").strip() or None


def central_app(provider) -> bool:
	"""The Noviz app for this provider is configured on this server."""
	prefix = _CENTRAL.get(provider)
	return bool(prefix and _env(f"{prefix}_CLIENT_ID") and _env(f"{prefix}_CLIENT_SECRET"))


def _credentials(account):
	"""(client_id, client_secret, tenant) for this mailbox."""
	own_secret = account.get_password("client_secret", raise_exception=False)
	if account.client_id and own_secret:
		return account.client_id, own_secret, account.tenant or "common"
	prefix = _CENTRAL.get(account.provider)
	if not central_app(account.provider):
		frappe.throw(_("Connecting {0} mailboxes is not set up on this server yet.").format(account.provider))
	return _env(f"{prefix}_CLIENT_ID"), _env(f"{prefix}_CLIENT_SECRET"), _env(f"{prefix}_TENANT_ID") or "common"


def _redirect_uri():
	"""The one address registered with the provider. With a shared callback
	host every site sends people back there and it forwards to the site the
	grant started on, so a new site needs no new registration."""
	host = _env("NOVIZ_OAUTH_CALLBACK_HOST")
	return f"https://{host}{_CALLBACK}" if host else f"{frappe.utils.get_url()}{_CALLBACK}"


def _origin_site(state):
	"""The site a state was issued by (states are "<random>~<site>")."""
	return state.rsplit("~", 1)[1] if state and "~" in state else None


def _config(account):
	config = PROVIDERS.get((account.provider, account.transport or "IMAP"))
	if not config:
		frappe.throw(_("OAuth is only set up for Gmail over IMAP and Microsoft 365 over Graph or IMAP."))
	return config


@frappe.whitelist()
def authorize_url(mailbox: str):
	"""Where to send the person to grant access.

	The state is random and kept server-side, and the mailbox it belongs to is
	stored with it rather than passed in the URL -- otherwise a state someone
	else guessed would let them attach their own mailbox to another person's
	setup step.
	"""
	account = frappe.get_doc(INBOX, mailbox)
	account.check_permission("write")
	config = _config(account)

	client_id, _secret, tenant = _credentials(account)

	state = f"{frappe.generate_hash(length=32)}~{frappe.local.site}"
	frappe.cache().set_value(f"{_STATE_PREFIX}{state}", account.name, expires_in_sec=_STATE_TTL)

	params = {
		"client_id": client_id,
		"response_type": "code",
		"redirect_uri": _redirect_uri(),
		"scope": config["scope"],
		"state": state,
		# Without this a returning user is silently granted the previous
		# consent, which for Google can come back with no refresh token at all.
		"prompt": "consent",
	}
	if account.provider == "Microsoft 365":
		# Admin first, staff later: the admin connecting the company mailbox
		# grants consent for the whole organisation, so each salesperson only
		# signs in -- many tenants do not let staff consent to apps themselves.
		# (Microsoft returns a refresh token for offline_access either way.)
		company = not account.user and "System Manager" in frappe.get_roles()
		params["prompt"] = "admin_consent" if company else "select_account"
	params.update(config["extra"])

	authorize = config["authorize"]
	if "{tenant}" in authorize:
		authorize = authorize.format(tenant=tenant)

	return f"{authorize}?{urllib.parse.urlencode(params)}"


def _post_token(url, payload):
	"""The token endpoint, by hand.

	`frappe.integrations.utils.make_post_request` would do, but it wraps errors
	in a way that loses the provider's own message -- and "invalid_client" with
	the provider's description is exactly what someone needs to fix a wrong
	secret.
	"""
	import requests

	response = requests.post(
		url,
		data=payload,
		headers={"Accept": "application/json"},
		timeout=30,
	)
	try:
		body = response.json()
	except ValueError:
		body = {"error": response.text[:400]}

	if response.status_code >= 400:
		description = body.get("error_description") or body.get("error") or response.text[:300]
		frappe.throw(_("The provider refused the token request: {0}").format(description))
	return body


def store_tokens(account, body, *, replace_refresh=True):
	"""Keep what came back, and work out when it stops being usable."""
	values = {}
	if body.get("refresh_token") and replace_refresh:
		values["refresh_token"] = body["refresh_token"]
	if body.get("access_token"):
		values["access_token"] = body["access_token"]
	# Expire a minute early: a token that dies in the middle of a fetch is a
	# sync that fails for a reason nobody can act on.
	values["token_expiry"] = add_to_date(now(), seconds=max(cint(body.get("expires_in")) - 60, 60))

	values["connected"] = 1
	for field, value in values.items():
		account.set(field, value)
	account.flags.ignore_permissions = True
	account.save(ignore_permissions=True)
	# The provider issues a new refresh token and invalidates the old one, and the
	# OAuth callback is a GET request (Frappe does not commit those): without this
	# commit the new tokens are lost and the mailbox can no longer connect.
	frappe.db.commit()  # nosemgrep
	return account


@frappe.whitelist(allow_guest=True)
def callback(
	code: str | None = None,
	state: str | None = None,
	error: str | None = None,
	error_description: str | None = None,
):
	"""Where the provider sends the person back.

	Guest-reachable because it is a redirect from another site -- but it is not
	a way in: the state has to match one this server issued minutes ago, and the
	worst it can do is store a token against a mailbox that a logged-in System
	Manager had already started connecting.
	"""
	# The shared callback host forwards to the site the grant started on. Only
	# to a site on this bench, so it can't be used to bounce someone elsewhere.
	origin = _origin_site(state)
	if origin and origin != frappe.local.site:
		if not os.path.isfile(os.path.join(frappe.utils.get_bench_path(), "sites", origin, "site_config.json")):
			return _back(_("That connection attempt did not start on this server."))
		params = (("code", code), ("state", state), ("error", error), ("error_description", error_description))
		query = urllib.parse.urlencode({k: v for k, v in params if v})
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = f"https://{origin}{_CALLBACK}?{query}"
		return

	if error:
		return _back(_("The provider refused: {0}").format(error_description or error))

	name = frappe.cache().get_value(f"{_STATE_PREFIX}{state}") if state else None
	if not name:
		return _back(_("That connection attempt had expired or did not start here. Try again."))
	frappe.cache().delete_value(f"{_STATE_PREFIX}{state}")

	try:
		account = frappe.get_doc(INBOX, name)
		config = _config(account)
		client_id, secret, tenant = _credentials(account)
		token_url = config["token"]
		if "{tenant}" in token_url:
			token_url = token_url.format(tenant=tenant)

		body = _post_token(
			token_url,
			{
				"client_id": client_id,
				"client_secret": secret,
				"code": code,
				"grant_type": "authorization_code",
				"redirect_uri": _redirect_uri(),
			},
		)
		store_tokens(account, body)
	except Exception as e:
		frappe.log_error(title="Noviz AI mailbox OAuth failed", message=frappe.get_traceback())
		return _back(_("Could not finish connecting: {0}").format(str(e)[:300]))

	return _back(None, connected=name)


def _back(message=None, connected=None):
	"""Send the person back to the screen they started from.

	An error is put in the query string rather than rendered here: a bare
	provider callback page has no navigation, so a person who lands on one is
	stuck unless it hands them back to the app.
	"""
	params = {}
	if message:
		params["mailbox_error"] = message[:300]
	if connected:
		params["connected"] = connected
	query = f"?{urllib.parse.urlencode(params)}" if params else ""
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = f"/app/noviz-ai-mailbox/{urllib.parse.quote(connected)}{query}" if connected else f"/app/noviz-ai-mailbox{query}"


def access_token(account):
	"""A usable access token, refreshed only when the current one is spent."""
	token = account.get_password("access_token", raise_exception=False)
	expiry = get_datetime(account.token_expiry) if account.token_expiry else None

	if token and expiry and expiry > get_datetime(now()):
		return token

	refresh = account.get_password("refresh_token", raise_exception=False)
	if not refresh:
		frappe.throw(
			_("{0} has not been connected yet. Press Connect on the Email setup screen.").format(
				account.email_id
			)
		)

	config = _config(account)
	client_id, secret, tenant = _credentials(account)
	token_url = config["token"]
	if "{tenant}" in token_url:
		token_url = token_url.format(tenant=tenant)

	body = _post_token(
		token_url,
		{
			"client_id": client_id,
			"client_secret": secret,
			"refresh_token": refresh,
			"grant_type": "refresh_token",
			"scope": config["scope"],
		},
	)

	# A refresh response usually carries no new refresh token; when it does, it
	# replaces the old one, which is how a rotating provider stays connected.
	store_tokens(account, body, replace_refresh=bool(body.get("refresh_token")))
	return account.get_password("access_token")
