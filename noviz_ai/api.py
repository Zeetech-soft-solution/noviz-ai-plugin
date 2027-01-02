# Noviz AI — thin client plugin. This file, together with dispatcher.py,
# is the ENTIRE extent of what this app knows how to do: forward a chat
# message to the central Noviz AI relay, execute whatever generic data
# call it asks for using this site's own already-authenticated session,
# and hand the result back. It has zero knowledge of what any of it
# MEANS — no entity names, no business rules, no prompts. All of that
# stays on the central server (see erp-agent-platform, private) and is
# never shipped here. See README.md for the full architecture and why
# this repo is open source while the central brain is not.
import threading
import time
from contextlib import contextmanager

import frappe
import requests

from noviz_ai.dispatcher import execute_call_spec

# A single request/response round trip to the relay can, in principle,
# take a while (the model reasoning, then us executing a real ERPNext
# call, repeated a few times) — generous but bounded, matching the
# central server's own documented turn-time budget.
#
# Real gap found live 2026-08-21: the relay's own OpenAI client
# (openaiProvider.ts) retries up to 5 times on a timeout/429, each
# attempt allowed up to 25s — a legitimate worst case of ~130s before
# the relay itself gives up. At the old 30s value, THIS timeout fired
# first on a slow-but-eventually-successful turn: the person saw a
# "could not reach the relay server" error while the relay kept working
# and marked the turn "completed" server-side, an answer nobody ever
# saw. 150s gives real headroom above that worst case (also comfortably
# under nginx's own proxy_read_timeout on the ERPNext side, bumped to
# match — see sites-available/sunrise.noviz.in).
REQUEST_TIMEOUT_SECONDS = 150
# Real, hard ceiling on how many fetch/continue round trips one chat
# message can trigger — never infinite. A relay bug or a misbehaving
# model asking for tool after tool after tool should fail loudly with a
# clear message, not hang this request (or the user's browser) forever.
# Raised 10 -> 30 (explicit product ask, 2026-08-26): a real multi-part
# question (several groupBy/metrics breakdowns plus a monthly trend in
# one turn) can legitimately need more than 10 real fetches even after
# relayReasoningEngine.ts's own groupByPeriod fix cut per-trend cost down
# to one fetch per metric — this is a genuine ceiling raise, not a
# workaround for that bug. Still bounded, not infinite; REQUEST_TIMEOUT_SECONDS
# above is the other real backstop if round trips are individually slow.
MAX_ROUND_TRIPS = 30
# Work one web request does before handing back to the chat page. The host
# cuts a request off at its own limit (120s on a standard Frappe site), so a
# long turn runs in several short requests: after this many seconds the loop
# saves its place and returns {"status": "working"}; the page then calls
# continue_turn for the next stretch. A short turn finishes in one request
# exactly as before.
WORK_SECONDS_PER_REQUEST = 40
# How long a paused turn waits for the page to continue it.
PAUSED_TURN_TTL_SECONDS = 600


# Call-spec kinds this plugin runs beyond the original set, sent with each
# new turn so the relay only uses what this version supports.
# "native_aggregate": grouped figures computed by ERPNext itself (aggregate.py,
# call kind "aggregate"). Not "aggregate": the first release sent that name
# while its dispatcher still rejected the call, so the relay ignores it.
# "primary_rows": that call also takes "rows", the primary's records as the
# rows with each figure on the record it links to (aggregate.py _on_rows).
# "record_fields": what a record type needs, what its save gives and who
# approves (record_fields.py, call kind "record_fields").
# "changes": one record or many checked, run after the user's yes, and put back
# (changes.py, call kinds check_changes, run_changes, changes_status, undo_changes).
# "document_actions": what can happen next to a document and running it
# (document_actions.py, call kinds "get_actions" and "run_action").
# "my_work": the user's approvals, to-dos and unread notifications with
# ERPNext's own counts, in one read (my_work.py, call kind "my_work").
# "grouped_rows": rows grouped and summed by ERPNext for the standard
# analyses (aggregate.py run_grouped_rows, call kind "grouped_rows").
# "document_activity": a document's comments, activity and files read as
# its form shows them; "document_comment" and "document_attach": adding a
# comment, and attaching a file sent with the chat's + button
# (document_activity.py, call kinds get_activity, get_attachment,
# add_comment, attach_file).
# "email": the email agent's calls (mail/: setup, a document's recipients, send, read).
# "batch": several reads in one round trip (dispatcher.py, call kind "batch"):
# the deep agent's plan pulls and agents working side by side.
# "from_many": one new record made from several earlier documents (forms.py, "names").
CAPABILITIES = ["native_aggregate", "aggregate_all_groups", "primary_rows", "document_actions", "my_work", "grouped_rows", "document_activity", "document_comment", "document_attach", "batch", "email", "form", "record_fields", "changes", "my_requests", "step_comment", "from_many"]
# "tasks_admin": the user is a Noviz AI admin (may edit Noviz AI Settings), so
# the chat offers them the background task tools. Sent only for an admin.
TASKS_ADMIN_CAPABILITY = "tasks_admin"
# "prepared_report": a report ERPNext prepares in the background is opened by the chat by
# itself when it is ready (prepared_reports.py). Sent only by a chat page that does so (can_wait).
PREPARED_REPORT_CAPABILITY = "prepared_report"


def capabilities_for(user=None, can_wait=False):
	"""The call kinds this app runs, whether this user is a Noviz AI admin, and whether the chat page waits for a long report."""
	admin = frappe.has_permission("Noviz AI Settings", "write", user=user or frappe.session.user)
	return CAPABILITIES + ([TASKS_ADMIN_CAPABILITY] if admin else []) + ([PREPARED_REPORT_CAPABILITY] if can_wait else [])

def _settings():
	# 2026-08-21: the standalone "Enabled" checkbox was removed - a real
	# AI Relay Token being present IS "enabled" now, no separate manual
	# toggle to forget to flip. This is the one real gate chat has to
	# clear before it can run at all.
	settings = frappe.get_single("Noviz AI Settings")
	if not settings.relay_base_url or not settings.get_password("api_key", raise_exception=False):
		frappe.throw(
			"Noviz AI is not set up yet on this site. Ask your administrator to open Noviz AI and start the free month, "
			"or to enter a key in Noviz AI Settings."
		)
	return settings


# One connection to the relay per worker thread, kept between messages: a
# new one costs DNS, TCP and TLS before the first byte (0.1-0.2 s from the
# relay's own server, more from far away; a kept one 0.005 s, measured
# 2 Nov 2026). Per thread because a requests.Session is not thread-safe. A
# call is retried only when the connection fails before anything was sent,
# so a /turn/continue is never sent twice.
_relay_sessions = threading.local()
# A connection left unused longer than this is not used again. A router or a
# cloud network drops an idle connection without telling either side; the next
# question then went into a dead line and waited the full timeout (seen on
# Azure, 2 Jan 2027).
RELAY_CONNECTION_IDLE_SECONDS = 30


@contextmanager
def _relay_session():
	session = getattr(_relay_sessions, "session", None)
	if session is None:
		from requests.adapters import HTTPAdapter
		from urllib3.util.retry import Retry

		class RelayAdapter(HTTPAdapter):
			"""Opens a new connection when the kept one was idle too long."""

			last_used = 0.0

			def send(self, *args, **kwargs):
				if time.monotonic() - self.last_used > RELAY_CONNECTION_IDLE_SECONDS:
					self.poolmanager.clear()
				try:
					return super().send(*args, **kwargs)
				finally:
					self.last_used = time.monotonic()

		session = requests.Session()
		adapter = RelayAdapter(max_retries=Retry(total=1, connect=1, read=0, redirect=0, status=0, other=0))
		session.mount("https://", adapter)
		session.mount("http://", adapter)
		_relay_sessions.session = session
	yield session


def _relay_headers(settings):
	return {"Authorization": f"Bearer {settings.get_password('api_key')}", "Content-Type": "application/json"}


def _post(url, json_body, headers, session=None):
	"""One real request/response round trip, with clean, honest error
	messages for the two real failure shapes a site admin can hit —
	never a raw requests.exceptions traceback or an opaque HTTPError
	surfaced through frappe's own generic error dialog.

	A 401 here means the RELAY rejected this site's own configured API
	key — invalid, revoked, or (a real, common case) a trial that has
	expired. This is NOT the same situation as an external party probing
	the relay's public API to fingerprint tenant state (that's
	tenantMiddleware.ts's own deliberately-generic "Invalid API key" on
	the SERVER side, a real, separate decision) — this message is shown
	only to THIS site's own logged-in user, about THEIR OWN site's own
	configuration, so being specific and actionable here is genuinely
	helpful, not a leak.

	`session` (optional): a requests.Session to route this call through,
	so repeated round trips within the SAME turn (see send_message's own
	fetch/continue loop) reuse one already-negotiated TCP+TLS connection
	to the relay instead of paying a fresh handshake on every single
	round trip — a real, measured latency cost on top of the relay's own
	extra network hop (see relayReasoningEngine.ts's own doc comment on
	why the relay architecture is inherently slower than a direct-
	connection engine; this at least stops making it slower than it has
	to be). Falls back to a one-off `requests.post` when no session is
	given (get_status's own pre-flight check, a single call with nothing
	to reuse a connection FOR).
	"""
	poster = session.post if session else requests.post
	try:
		response = poster(url, json=json_body, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
	except requests.exceptions.RequestException as e:
		frappe.throw(f"Noviz AI could not reach the relay server ({e}). Check the Relay Base URL in Noviz AI Settings, or try again shortly.")
	if response.status_code == 401:
		# A clear, actionable message instead of a bare 401. Deliberately
		# does not distinguish "unknown key" from "real key, subscription
		# lapsed" — that distinction stays hidden at the relay's own auth
		# layer on purpose (see tenantMiddleware.ts: never let a raw 401
		# response confirm whether a given key string is real). This is
		# just a clearer message for the same underlying case ("chat
		# isn't working right now"), with a link to activate/renew
		# instead of a dead end.
		frappe.throw(
			"Noviz AI's key needs to be activated. Your API key may be invalid, revoked, or your subscription may "
			"have lapsed. Ask your administrator to check Noviz AI Settings, or "
			'<a href="https://noviz.in/pricing.html" target="_blank" rel="noopener">get your API key</a>.'
		)
	if response.status_code == 402:
		# Real, explicit fix (2026-08-27) — the relay's own single access
		# checkpoint (tenantMiddleware.ts's requireTenantAuth) now returns
		# 402 for a genuinely different case than 401: a real, active,
		# validly-keyed tenant that has used up either the monthly OR the
		# weekly token budget (admin-configured incoming/outgoing limits,
		# or the paid plan's own monthly allowance). Without this branch
		# it fell through to raise_for_status() below and surfaced as a
		# raw, unhandled HTTPError — Frappe's own generic error dialog
		# instead of an honest, specific message. The relay's own error
		# text already says exactly which budget (month or week) and the
		# real resume date; shown as-is rather than re-worded here so the
		# two stay in sync automatically instead of drifting apart. The
		# fallback below is a rare backstop (a genuinely missing error
		# field), deliberately generic rather than naming a specific
		# period/date it can't actually know.
		frappe.throw(
			response.json().get(
				"error",
				"Noviz AI's usage budget has been used up. Contact Noviz AI to add capacity, or it resumes automatically at the next reset.",
			)
		)
	if response.status_code == 403:
		# The company keeps a Noviz AI Users list and this user is not on it
		# (Noviz AI Settings > Noviz AI Users). The relay's message says so
		# and names the user.
		frappe.throw(response.json().get("error", "Noviz AI is not switched on for your user. Ask your administrator to add you to the Noviz AI users."))
	response.raise_for_status()
	return response.json()


@frappe.whitelist()
def get_status():
	"""Real pre-flight check the chat page calls BEFORE ever rendering
	the input box — lets it show a clear "not set up yet" screen instead
	of silently offering a chat box that will fail the moment someone
	actually tries to use it (the ONLY way this worked before this
	existed: type a question, get a raw error dialog). Deliberately never
	touches the relay and never throws — purely local Settings state, so
	this is always safe to call even when nothing is configured at all,
	unlike send_message's own _settings() (which throws on purpose, once
	an actual chat attempt is made).
	"""
	settings = frappe.get_single("Noviz AI Settings")
	configured = bool(settings.relay_base_url and settings.get_password("api_key", raise_exception=False))
	can_configure = frappe.has_permission("Noviz AI Settings", "write")
	from noviz_ai.free_month import details

	return {
		"configured": configured,
		# No key yet and an administrator: what the free month form starts with.
		"free_month": details() if can_configure and not configured else None,
		# Only a user who could actually fix the config (write access on
		# the Settings doctype - System Manager by default, see that
		# doctype's own permissions) gets a direct "configure it" link;
		# everyone else gets a plain "ask your administrator" message,
		# never a dead-end link they can't do anything with.
		"can_configure": can_configure,
	}


def sync_module_policies(settings=None):
	"""Pushes this site's own Company Policy table (Noviz AI Settings'
	`module_policies` child table) up to the relay — called from that
	doctype's own on_update hook (noviz_ai_settings.py), never called
	directly from the chat page. Frappe's own child table IS the source
	of truth for what's shown/edited here (real, durable, versioned, no
	separate fetch-to-populate-the-form step needed); this is purely the
	one-way sync so the relay has its own copy to read at every chat
	turn without a live round-trip back into this site (see
	tenantPolicyService.ts's own doc comment for the full "why").

	Deliberately swallows its own failure rather than blocking the
	settings save — a relay hiccup here shouldn't stop an admin from
	saving their own local ERPNext record; the next successful save
	naturally re-syncs the full current state anyway (see relay.routes.ts's
	own POST /policies — always the full set, not a diff).
	"""
	settings = settings or frappe.get_single("Noviz AI Settings")
	if not (settings.relay_base_url and settings.get_password("api_key", raise_exception=False)):
		return
	try:
		base_url = settings.relay_base_url.rstrip("/")
		headers = _relay_headers(settings)
		policies = [
			{"module": row.module, "strict_policy": row.strict_policy or "", "warning_policy": row.warning_policy or ""}
			for row in (settings.module_policies or [])
		]
		requests.post(f"{base_url}/v1/agent/policies", json={"policies": policies}, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
	except requests.exceptions.RequestException as e:
		frappe.log_error(title="Noviz AI: policy sync failed", message=str(e))


def _execute_call_spec_safely(call_spec):
	"""Real ERPNext document calls fail for real, EXPECTED reasons — a
	record deleted since the model last saw it, a permission this
	specific logged-in person genuinely doesn't have, a validation a
	create/update genuinely violates (a duplicate, a missing mandatory
	field). Real bug found live: these used to propagate straight up as
	an unhandled exception out of execute_call_spec, which crashed the
	WHOLE chat request with a raw Frappe error dialog — the person got no
	answer at all, not even an explanation. Catching the real, NAMED
	ERPNext exception types here and handing back the same {"error": ...}
	shape the relay's own rejection paths already use (a bad tool name, a
	failed translation) lets the model see the real failure and explain
	it naturally in the conversation instead — "that record doesn't seem
	to exist anymore" rather than a crashed request. ValidationError's own
	real subclasses (MandatoryError, DuplicateEntryError,
	UniqueValidationError, ...) are all caught by the one ValidationError
	branch, not enumerated separately — that's the actual Frappe exception
	hierarchy, not guessed. A genuinely unexpected failure (not one of
	these three real, named types) still gets logged for real
	investigation (frappe.log_error) — this only ever changes what the
	CHAT sees, never silently hides a bug from the site's own error log.
	"""
	# A refused call is undone before its error goes back (live 2026-11-22,
	# dev: ERPNext refused a workflow Approve in the PO's on_submit, after the
	# PO was already saved as Approved and submitted; the error was returned,
	# the request ended normally and Frappe would have committed the half-done
	# change). Only this call's changes: earlier calls and explicit commits
	# (a sent email's record) stay.
	frappe.db.savepoint(CALL_SAVEPOINT)
	try:
		return execute_call_spec(call_spec)
	except frappe.PermissionError as e:
		_undo_call()
		return {"error": f"You don't have permission to do that in ERPNext: {frappe.utils.strip_html(str(e))}"}
	except frappe.DoesNotExistError as e:
		_undo_call()
		return {"error": f"That record doesn't exist in ERPNext (it may have been deleted or renamed): {frappe.utils.strip_html(str(e))}"}
	except frappe.ValidationError as e:
		_undo_call()
		return {"error": f"ERPNext rejected that: {frappe.utils.strip_html(str(e))}"}
	except Exception as e:
		_undo_call()
		frappe.log_error(title="Noviz AI: unexpected error executing a call spec", message=frappe.get_traceback())
		# ERPNext's own message goes with it, so the answer can say what happened and offer another way.
		message = frappe.utils.strip_html(str(e))[:300]
		return {"error": f"ERPNext could not do that ({type(e).__name__}){': ' + message if message else ''}. It is logged for the administrator."}


CALL_SAVEPOINT = "noviz_ai_call"


def _undo_call():
	"""Back to the savepoint set before the call; gone when the call itself committed (nothing left to undo)."""
	try:
		frappe.db.rollback(save_point=CALL_SAVEPOINT)
	except Exception:
		pass


def _paused_turn_key(turn_id):
	# Per user: a turn paused for one person can only be continued by them.
	return f"noviz_ai:paused_turn:{frappe.session.user}:{turn_id}"


def _drive_fetch_continue_loop(result, base_url, headers, session, round_trips=0, can_pause=False, report_turn=None):
	"""Shared by send_message, next_page, scan_image and continue_turn: keep
	executing whatever generic call the relay asks for, using this site's
	own already-authenticated session (dispatcher.py), until it finalizes.

	At most WORK_SECONDS_PER_REQUEST of fetching per web request: past that
	the pending relay request is kept in the site cache and the page gets
	{"status": "working", "turnId"} to call continue_turn with. `round_trips`
	carries the count across those requests, so MAX_ROUND_TRIPS still bounds
	the whole turn. Only a chat page that sent can_continue pauses: a page
	still cached from an earlier version gets the whole turn in one request.

	A report ERPNext has not marked as long is run in a request of its own
	("report": True, then continue_turn with report_turn set): when it takes
	long after all, the page moves it to ERPNext's background (continue_turn's
	`background`) and this run's result is left aside.
	"""
	deadline = time.monotonic() + WORK_SECONDS_PER_REQUEST
	fetched_here = 0
	while result.get("status") == "fetch":
		if round_trips >= MAX_ROUND_TRIPS:
			frappe.throw(f"Noviz AI: this turn needed more than {MAX_ROUND_TRIPS} data fetches — stopping rather than looping forever.")
		# Every request runs at least one fetch, so a turn always moves on.
		if can_pause and fetched_here and time.monotonic() >= deadline:
			_pause(result, round_trips)
			return {"status": "working", "turnId": result["turnId"]}
		call_spec = result["request"]
		if can_pause and not report_turn and _reports_now(call_spec):
			_pause(result, round_trips)
			return {"status": "working", "turnId": result["turnId"], "report": True}
		round_trips += 1
		fetched_here += 1

		# The ONLY place this app ever touches real ERPNext data — see
		# dispatcher.py's own doc comment. See _execute_call_spec_safely's
		# own doc comment for why real ERPNext errors are caught here
		# rather than left to crash the whole request.
		data = _execute_call_spec_safely(call_spec)
		if report_turn:
			# Moved to the background meanwhile: that request answers the question.
			if not _take_paused(report_turn):
				return {"status": "superseded"}
			report_turn = None

		result = _post(f"{base_url}/v1/agent/turn/continue", {"turnId": result["turnId"], "result": data}, headers, session)
		if can_pause and call_spec.get("kind") == "run_changes" and (result.get("request") or {}).get("kind") == "run_changes":
			# Between two parts of a change to many records the page has its say: its Stop button ends the run here.
			_pause(result, round_trips)
			return {"status": "working", "turnId": result["turnId"]}

	return result


def _pause(result, round_trips):
	frappe.cache().set_value(
		_paused_turn_key(result["turnId"]), {"result": result, "round_trips": round_trips}, expires_in_sec=PAUSED_TURN_TTL_SECONDS
	)


def _take_paused(turn_id):
	"""The paused turn, removed as it is taken: a turn continues once."""
	key = _paused_turn_key(turn_id)
	# expires: read from the cache itself; another request may have taken the turn meanwhile.
	state = frappe.cache().get_value(key, expires=True)
	if state:
		frappe.cache().delete_value(key)
	return state


def _reports_now(call_spec):
	"""The reports in this call (alone, or with other reads in a batch) that the chat
	can wait for and ERPNext would run here and now: it has not marked them as long."""
	from noviz_ai import prepared_reports

	calls = (call_spec.get("requests") or []) if call_spec.get("kind") == "batch" else [call_spec]
	return [
		call for call in calls
		if isinstance(call, dict) and call.get("kind") == "run_report" and call.get("prepare") and not call.get("background")
		and not prepared_reports.in_background(call.get("reportName"))
	]


@frappe.whitelist()
def prepared_reports_status(names: str):
	"""Which of the reports the chat waits for are done: {name: "preparing" | "done"}, the user's own only."""
	import json

	from noviz_ai import prepared_reports

	asked = json.loads(names)
	return prepared_reports.statuses([n for n in asked if isinstance(n, str)][:20] if isinstance(asked, list) else [])


@frappe.whitelist()
def continue_turn(turn_id: str, background=None):
	"""The next stretch of a turn that returned {"status": "working"}.
	`background`: the turn's report is taking long; ERPNext prepares it in the
	background instead. {"status": "running"} when that report has just finished."""
	state = frappe.cache().get_value(_paused_turn_key(turn_id), expires=True) if not background else _take_paused(turn_id)
	if not state:
		if background:
			return {"status": "running"}
		frappe.throw("This answer took too long to continue. Please ask again.")
	report_turn = None
	if background:
		for call in _reports_now(state["result"]["request"]):
			call["background"] = True
	elif _reports_now(state["result"]["request"]):
		report_turn = turn_id
	else:
		_take_paused(turn_id)

	settings = _settings()
	base_url = settings.relay_base_url.rstrip("/")
	headers = _relay_headers(settings)
	with _relay_session() as session:
		return _drive_fetch_continue_loop(state["result"], base_url, headers, session, state["round_trips"], can_pause=True, report_turn=report_turn)


def _user_companies():
	"""The companies the logged-in user may work in, by name: ERPNext's own
	answer. frappe.get_list applies the user's permissions (role permissions
	and User Permissions on Company), so a user limited to one company gets
	that one. Empty when the user may not read Company at all."""
	try:
		return frappe.get_list("Company", pluck="name", order_by="name asc", limit_page_length=0)
	except frappe.PermissionError:
		return []


def _working_company(company=None):
	"""The one company a request is made for: the company selected in the
	chat when the user may work in it; otherwise the user's default company,
	then the site's. Never a company the user may not see, and never "all":
	the relay reads, totals and creates in this company only."""
	allowed = _user_companies()
	if company and company in allowed:
		return company
	default = frappe.defaults.get_user_default("company") or frappe.defaults.get_global_default("company") or ""
	if default in allowed or not allowed:
		return default
	return allowed[0]


@frappe.whitelist()
def companies():
	"""The chat's company selection: the companies this user may work in and
	the one the chat starts in (the user's default company)."""
	return {"companies": _user_companies(), "selected": _working_company()}


@frappe.whitelist()
def chat_menu():
	"""The chat's + menu items beyond Attach and Scan (Approvals, Mail, ...),
	from the relay: each with its prompt where this site's ERP answers it, else
	its empty answer ("No emails."). Empty when the relay cannot say, and on a
	site without a key: a refusal here would open as an error over the free
	month form."""
	settings = frappe.get_single("Noviz AI Settings")
	if not (settings.relay_base_url and settings.get_password("api_key", raise_exception=False)):
		return []
	try:
		response = requests.get(
			settings.relay_base_url.rstrip("/") + "/v1/agent/chat-menu", headers=_relay_headers(settings), timeout=15
		)
		if response.ok:
			items = response.json().get("items")
			return items if isinstance(items, list) else []
	except Exception:
		pass
	return []


@frappe.whitelist()
def send_message(prompt: str, previous_turn_id: str = None, can_continue=None, company: str = None, can_wait=None):
	"""The one real entry point real users hit from the chat page for a
	typed message. See _drive_fetch_continue_loop's own doc comment for
	what happens after the first request.

	`previous_turn_id` (optional): real conversation memory — pass back
	the LAST final result's own "turnId" so the relay can load that
	conversation's history and continue it, instead of starting a
	completely fresh one every single message. The chat page's own JS
	tracks this across messages within one page load; a reload starts a
	genuinely new conversation, same session boundary Pro's own chat
	memory already uses. A missing/stale/wrong-tenant one fails
	gracefully server-side (relayReasoningEngine.ts's own doc comment) —
	never a hard error here either.
	"""
	if not prompt or not prompt.strip():
		frappe.throw("prompt is required")

	settings = _settings()
	base_url = settings.relay_base_url.rstrip("/")
	headers = _relay_headers(settings)

	# The thread's kept connection to the relay (_relay_session), reused
	# for every round trip this turn needs and by the next message.
	with _relay_session() as session:
		result = _post(
			f"{base_url}/v1/agent/turn",
			{
				"prompt": prompt,
				"previous_turn_id": previous_turn_id,
				# The real logged-in person's own identity/roles — never a
				# credential. Real ERPNext DATA access is governed entirely
				# by dispatcher.py using frappe's own already-authenticated
				# session for whoever is actually logged in — this field
				# never widens or narrows that.
				"frappe_user": frappe.session.user,
				"frappe_roles": frappe.get_roles(frappe.session.user),
				"capabilities": capabilities_for(can_wait=bool(can_wait)),
				# The company selected in the chat (see _working_company): the
				# relay makes every call of this question for it.
				"company_name": _working_company(company),
			},
			headers,
			session,
		)
		return _drive_fetch_continue_loop(result, base_url, headers, session, can_pause=bool(can_continue))


@frappe.whitelist()
def next_page(tool: str, args: str, can_continue=None, company: str = None, can_wait=None):
	"""Real, explicit product ask (2026-08-22): "u generate next page
	urself too... now it needs to send llm, remove that" — a "Show me
	more"/"Download complete PDF" button click already carries the EXACT
	next query (relayReasoningEngine.ts's own NextStep.query) with zero
	reasoning required. This calls the relay's own /turn/next-page
	instead of /turn — same real fetch/continue machine below for a
	groupBy/metrics query (a genuine ERPNext round trip for the real rows
	is still unavoidable, the full computation has to actually re-run),
	but the relay never calls the LLM for this turn at all. `args`
	arrives as a JSON string (frappe.whitelist() only accepts primitive
	param types) — parsed here, same shape the button's own data-query
	attribute already carries client-side.
	"""
	import json

	if not tool or not tool.strip():
		frappe.throw("tool is required")

	settings = _settings()
	base_url = settings.relay_base_url.rstrip("/")
	headers = _relay_headers(settings)

	with _relay_session() as session:
		result = _post(
			f"{base_url}/v1/agent/turn/next-page",
			{
				"tool": tool,
				"args": json.loads(args) if args else {},
				"frappe_user": frappe.session.user,
				"frappe_roles": frappe.get_roles(frappe.session.user),
				"capabilities": capabilities_for(can_wait=bool(can_wait)),
				# The next page is of the company the chat is in, as its first page was.
				"company_name": _working_company(company),
			},
			headers,
			session,
		)
		return _drive_fetch_continue_loop(result, base_url, headers, session, can_pause=bool(can_continue))


@frappe.whitelist()
def scan_image(note: str = None, previous_turn_id: str = None, can_continue=None, company: str = None):
	"""Real port of Pro's own attach/camera scan feature (Composer.tsx's
	📎/📷 buttons -> agent.routes.ts's /scan route -> documentScanner.ts),
	adapted for this thin-plugin architecture: the image itself travels
	to the CENTRAL relay (which does the real OpenAI vision OCR call —
	this plugin has no OpenAI key of its own, by design, same as every
	other LLM call), and everything AFTER that (verifying the named
	party, checking for a real matching record, actually creating
	something) drives through the exact same fetch/continue machine as
	a typed prompt — no shortcut around role-gating, business rules, or
	the "always confirm before creating" behavior a typed "create a
	purchase order for..." prompt already goes through.

	The uploaded file arrives the same way any Frappe file-upload
	whitelisted method receives one — `frappe.request.files`, not a
	regular `frappe.call` arg (browsers can't put binary file content
	into a JSON body) — see noviz_ai_chat.js's own upload code for the
	matching client side.
	"""
	upload = frappe.request.files.get("image") if frappe.request else None
	if not upload:
		frappe.throw("A file is required (jpeg/png/webp, max 2MB; pdf, xlsx or csv, max 5MB)")

	settings = _settings()
	base_url = settings.relay_base_url.rstrip("/")
	# multipart/form-data, not JSON — the relay's own scan route uses
	# multer (real file upload middleware), matching agent.routes.ts's
	# own /scan route on the single-tenant product. Auth still travels
	# the same way (the Bearer header), just no "Content-Type: application/json"
	# this one time (requests sets the correct multipart header itself
	# once `files=` is used).
	headers = {"Authorization": f"Bearer {settings.get_password('api_key')}"}

	image_bytes = upload.read()
	mimetype = upload.content_type or "image/jpeg"
	# Kept here for attaching to a document if the note asks (document.attach_file):
	# the relay gets its token and name only.
	from noviz_ai.document_activity import hold_file

	file_name = (upload.filename or "attachment").replace("/", "").replace("\\", "")[:120]
	held_token = hold_file(image_bytes, file_name)

	with _relay_session() as session:
		try:
			response = session.post(
				f"{base_url}/v1/agent/scan",
				files={"image": (upload.filename, image_bytes, mimetype)},
				data={
					"frappe_user": frappe.session.user,
					"frappe_roles": frappe.as_json(frappe.get_roles(frappe.session.user)),
					"previous_turn_id": previous_turn_id or "",
					"note": note or "",
					"held_file": held_token,
					"held_file_name": file_name,
					"capabilities": frappe.as_json(capabilities_for()),
					# The company selected in the chat (see _working_company).
					# The relay also uses it to tell "we're the recipient, not
					# the customer/supplier" apart — see relay.routes.ts's own
					# /scan route doc comment.
					"company_name": _working_company(company),
				},
				headers=headers,
				timeout=REQUEST_TIMEOUT_SECONDS,
			)
		except requests.exceptions.RequestException as e:
			frappe.throw(f"Noviz AI could not reach the relay server ({e}). Check the Relay Base URL in Noviz AI Settings, or try again shortly.")
		if response.status_code == 401:
			frappe.throw(
				"Noviz AI could not authenticate with the relay. Your API key may be invalid, revoked, or your trial may have expired. "
				"Ask your administrator to check Noviz AI Settings, or contact Noviz AI for a new key."
			)
		if response.status_code == 403:
			frappe.throw(response.json().get("error", "Noviz AI is not switched on for your user. Ask your administrator to add you to the Noviz AI users."))
		if response.status_code == 422:
			frappe.throw(response.json().get("error", "Could not read anything from this image — try a clearer, well-lit photo"))
		response.raise_for_status()
		result = response.json()

		json_headers = _relay_headers(settings)
		return _drive_fetch_continue_loop(result, base_url, json_headers, session, can_pause=bool(can_continue))


@frappe.whitelist()
def generate_report_pdf(spec: str):
	"""report.generate's real, local half — see relayReasoningEngine.ts's
	own buildReportSpec doc comment for the full architecture ("why zero
	round trip", the real user ask that drove it: "not moving big data
	through traffic and llm"). `spec` is a small, real JSON description
	the relay already built (a doctype/report name, native field names,
	filters, column labels, a title — never a raw row, never SQL) — this
	fetches the REAL rows directly against ERPNext (zero network hop,
	same box) and renders the PDF locally (pdf_report.py), then streams
	it straight back.

	Real, deliberate security note: `spec` is plain, unsigned JSON a
	client could in principle edit before it reaches here — that's fine.
	The actual boundary is ERPNext's own real permission system
	(fetch_entity_rows'/run_named_report's own frappe.has_permission /
	query_report.run checks below), applied to whatever the ALREADY-
	AUTHENTICATED Frappe session calling this endpoint is actually
	allowed to see — exactly the same trust model get_list/get_doc
	already have in dispatcher.py. An edited spec can only ever ask for
	data this real person could already see some other way.
	"""
	parsed, title, columns, rows = _report_table(spec)

	from noviz_ai.pdf_report import render_table_pdf

	_send_file(title, "pdf", render_table_pdf(title, columns, rows, parsed.get("orientation")))


@frappe.whitelist()
def generate_report_excel(spec: str):
	"""The same rows as an Excel file: numbers and dates as such, and for a list of records their ID first, so the
	file can be edited and sent back to the chat as an update."""
	parsed, title, columns, rows = _report_table(spec, with_id=True)

	from noviz_ai.excel_report import render_table_xlsx

	_send_file(title, "xlsx", render_table_xlsx(title, columns, rows))


def _send_file(title: str, extension: str, content: bytes):
	# Same real, standard Frappe "binary file download" response shape
	# frappe.utils.print_format.download_pdf itself uses.
	safe_title = "".join(c if c.isalnum() or c in "-_ " else "_" for c in title)[:60].strip() or "report"
	frappe.local.response.filename = f"{safe_title}.{extension}"
	frappe.local.response.filecontent = content
	frappe.local.response.type = "download"


def _report_table(spec: str, with_id: bool = False):
	"""The spec's real rows, read as this user, with their columns: (spec, title, columns, rows)."""
	import json

	try:
		parsed = json.loads(spec)
	except (TypeError, ValueError):
		frappe.throw("A valid report spec is required.")

	source = parsed.get("source")
	title = parsed.get("title") or "Report"
	columns = parsed.get("columns")

	from noviz_ai.pdf_report import columns_from_rows, fetch_entity_rows, run_aggregate_query, run_named_report

	if source == "named_report":
		report_name = parsed.get("reportName")
		if not report_name:
			frappe.throw("A report name is required.")
		rows, report_columns = run_named_report(report_name, parsed.get("reportFilters"), parsed.get("prepared"))
		if report_columns:
			# ERPNext's own column defs (real labels, Currency fieldtype,
			# real widths) — render the PDF the way the report looks in
			# the desk. A relay-supplied `columns` subset still narrows.
			if columns:
				wanted = {c["key"] for c in columns}
				narrowed = [c for c in report_columns if c["key"] in wanted]
				columns = narrowed or report_columns
			else:
				columns = report_columns
		elif not columns:
			columns = columns_from_rows(rows)
		else:
			columns = columns_from_rows(rows, [c["key"] for c in columns])
	elif source == "entity_query":
		doctype = parsed.get("doctype")
		if not doctype:
			frappe.throw("A doctype is required.")
		fields = parsed.get("fields")
		if with_id and fields and "name" not in fields:
			fields = ["name", *fields]
		if with_id and columns and not any(c.get("key") == "name" for c in columns):
			columns = [{"key": "name", "label": "ID"}, *columns]
		rows = fetch_entity_rows(
			doctype,
			fields,
			parsed.get("filters"),
			limit=parsed.get("limit"),
			order_by=parsed.get("order_by"),
		)
		if not columns:
			columns = columns_from_rows(rows)
	elif source == "aggregate_query":
		# The complete version of analytics.aggregate/database_engine.
		# execute_query's own groupBy result — see run_aggregate_query's
		# own doc comment for why this uses a real SQL GROUP BY rather
		# than a fetch-then-sum loop.
		doctype = parsed.get("doctype")
		group_by = parsed.get("groupBy")
		metrics = parsed.get("metrics")
		if not doctype or not group_by or not metrics:
			frappe.throw("A doctype, groupBy field, and at least one metric are required.")
		limit = parsed.get("limit") or 0
		link_fields = parsed.get("linkFields")
		page_index = parsed.get("pageIndex")
		if page_index:
			# "Download this page" — the same grouped query, sliced to the
			# one page shown on screen. Separate function so the "every
			# group" path above stays exactly as it was.
			from noviz_ai.pdf_report import run_aggregate_page

			rows = run_aggregate_page(
				doctype, link_fields, group_by, metrics, parsed.get("filters"),
				page_index, parsed.get("pageCount") or 20,
			)
		elif link_fields:
			# groupBy result with a linked column (a customer's phone next
			# to their overdue total) — get_list's dotted Link-field syntax
			# does the join, no hand SQL.
			from noviz_ai.pdf_report import run_joined_aggregate

			rows = run_joined_aggregate(doctype, link_fields, group_by, metrics, parsed.get("filters"), limit)
		else:
			rows = run_aggregate_query(doctype, group_by, metrics, parsed.get("filters"), limit)
		# columns is already the relay's own real, complete spec (group
		# field + each metric's own label) — never re-derived from rows
		# here, unlike named_report/entity_query above, since a group-by
		# result's own shape is already fully known ahead of the fetch.
	else:
		frappe.throw('spec.source must be "named_report", "entity_query", or "aggregate_query"')

	return parsed, title, columns, rows


# ---------------------------------------------------------------------------
# Report discovery — the tenant's OWN report catalogue, read live from the
# Report doctype. The relay ships ~10 hand-curated named reports with
# verified filter names; this exposes every OTHER report this specific
# site has — the ~140 ERPNext standard ones plus any the tenant built
# themselves — without the relay hand-mapping a single one. Two-step, same
# shape as data_table.list -> data_table.search_schema: discover_reports()
# finds the report by keyword, get_report_filters() describes the one the
# model picked, then it runs through the existing named_report path.
# ---------------------------------------------------------------------------

_DISCOVERABLE_REPORT_TYPES = ("Query Report", "Script Report", "Report Builder")
_REPORT_LIST_CAP = 400


def _normalize_report_filter(row) -> dict:
	"""One Report Filter child row (or a legacy plain dict) -> a clean,
	relay-friendly filter descriptor. Only the fields the model actually
	needs to fill a filter correctly; never the raw doc."""
	get = row.get if isinstance(row, dict) else (lambda k, d=None: getattr(row, k, d))
	fieldname = get("fieldname")
	if not fieldname:
		return {}
	out = {
		"fieldname": fieldname,
		"label": get("label") or fieldname.replace("_", " ").title(),
		"fieldtype": get("fieldtype") or "Data",
	}
	options = get("options")
	if options:
		out["options"] = options
	if get("mandatory") or get("reqd"):
		out["mandatory"] = True
	default = get("default")
	if default not in (None, ""):
		out["default"] = default
	return out


def _report_readable(ref_doctype: str) -> bool:
	# A report with no ref_doctype (many financial statements) is governed
	# by the Report doc's own perms, already applied by frappe.get_list
	# below; one WITH a ref_doctype must also be readable as that doctype.
	if not ref_doctype:
		return True
	try:
		return bool(frappe.has_permission(ref_doctype, "read"))
	except Exception:
		return False


@frappe.whitelist()
def discover_reports(module: str = None, q: str = None):
	"""Every runnable report on THIS site the current user may access.
	Optional `module` ("Accounts", "Selling", ...) and `q` (keyword,
	matched against the report name) narrow it. Returns just names +
	types — the model calls get_report_filters() next for the one it
	wants."""
	filters = {"disabled": 0, "report_type": ["in", list(_DISCOVERABLE_REPORT_TYPES)]}
	if module:
		filters["module"] = module
	if q:
		filters["name"] = ["like", f"%{q}%"]
	rows = frappe.get_list(
		"Report",
		filters=filters,
		fields=["name", "module", "ref_doctype", "report_type"],
		order_by="module asc, name asc",
		limit_page_length=_REPORT_LIST_CAP + 1,
	)
	visible = [r for r in rows[:_REPORT_LIST_CAP] if _report_readable(r.get("ref_doctype"))]
	return {
		"reports": [
			{"name": r["name"], "module": r.get("module"), "ref_doctype": r.get("ref_doctype"), "report_type": r["report_type"]}
			for r in visible
		],
		"truncated": len(rows) > _REPORT_LIST_CAP,
	}


@frappe.whitelist()
def get_report_filters(report_name: str):
	"""The filter schema for ONE report — what the model must supply to
	run it. Query Reports and Report Builder reports store their filters
	on the Report doc; most Script Reports define theirs in JS instead
	(not readable here) — those come back with an empty `filters` list
	and a `note`, and still run fine on their own defaults."""
	if not report_name:
		frappe.throw("A report name is required.")
	if not frappe.db.exists("Report", report_name):
		frappe.throw(f'No report named "{report_name}" on this site.')
	doc = frappe.get_doc("Report", report_name)
	if not frappe.has_permission("Report", "read", doc=doc):
		frappe.throw(f'You do not have access to the "{report_name}" report.', frappe.PermissionError)
	if not _report_readable(doc.ref_doctype):
		frappe.throw(f'You do not have access to the data behind "{report_name}".', frappe.PermissionError)

	raw = list(getattr(doc, "filters", None) or [])
	filters = [f for f in (_normalize_report_filter(r) for r in raw) if f]
	result = {
		"report": doc.name,
		"ref_doctype": doc.ref_doctype,
		"report_type": doc.report_type,
		"filters": filters,
	}
	if not filters and doc.report_type == "Script Report":
		result["note"] = "This report defines its filters in code — run it with no filters (it applies its own defaults), or set common ones like from_date/to_date/company and see if the result looks right."
	return result
