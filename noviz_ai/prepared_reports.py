# Reports ERPNext prepares in the background (its own Prepared Report). A long
# report needs more time than one web request has, so ERPNext runs it in a
# background job, as its report page does; the chat opens it by itself when
# ERPNext says it is ready (noviz_ai_chat.js). Which reports need this is
# ERPNext's own mark on the Report: it sets it on a report that ran over 15 s.
# Everything here is ERPNext's own: its permission checks, its job, its copy,
# its error. Only the user's own copies are read.
import json
import time

import frappe

# A copy this recent answers the same question again instead of a new run.
FRESH_MINUTES = 15
# ERPNext stops a background report after 25 minutes unless the Report has its own timeout.
REPORT_TIMEOUT_SECONDS = 25 * 60
WAITING_STATUSES = ("Queued", "Started")
# A report just started is watched this long before the chat is told to wait: a filter
# ERPNext refuses comes back within a second or two, and as the answer to this call the
# AI can correct it, as with a report run directly.
WATCH_SECONDS = 5


def in_background(report_name):
	"""ERPNext has marked this report as one it prepares in the background."""
	return bool(frappe.db.get_value("Report", report_name, "prepared_report"))


def prepare(report_name, filters):
	"""The user's recent copy, else {"preparing": {"name"}}: the one already on its way, or a new one."""
	from frappe.core.doctype.prepared_report.prepared_report import (
		get_completed_prepared_report,
		get_reports_in_queued_state,
		make_prepared_report,
	)
	from frappe.desk.query_report import validate_filters_permissions

	_check_permission(report_name)
	validate_filters_permissions(report_name, dict(filters), frappe.session.user)

	done = get_completed_prepared_report(dict(filters), frappe.session.user, report_name)
	if done and _is_fresh(done):
		return copy(done)
	queued = [row.name for row in get_reports_in_queued_state(report_name, dict(filters))]
	for name in queued:
		if not _overdue(name):
			return {"preparing": {"name": name}}
	name = make_prepared_report(report_name, dict(filters))["name"]
	# ERPNext starts the job when this request is committed; the question goes on after this
	# call (the model still writes its answer), so the job would wait for that.
	frappe.db.commit()  # nosemgrep: frappe-manual-commit
	for _ in range(WATCH_SECONDS):
		time.sleep(1)
		# A new transaction sees what the job has written since.
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		answer = copy(name)
		if "rows" in answer:
			return answer
	return {"preparing": {"name": name}}


def copy(name):
	"""The user's prepared copy: its rows, or that it is still on its way, or ERPNext's own error."""
	from noviz_ai.dispatcher import _normalize_report_result

	message, at = copy_message(name)
	if message is None:
		return {"preparing": {"name": name}}
	return {"rows": _normalize_report_result(message), "prepared": {"name": name, "at": str(at or "")}}


def copy_message(name):
	"""(ERPNext's report result as its report page gets it, when it was prepared); (None, None) while on its way."""
	from frappe.desk.query_report import get_prepared_report_result

	own = _own(name)
	if not own:
		frappe.throw("ERPNext no longer keeps this prepared report. Run it again.", frappe.DoesNotExistError)
	if own.status in WAITING_STATUSES:
		if _overdue(name):
			frappe.throw("ERPNext has not finished preparing this report. Its background jobs may not be running; ask your administrator to check them.")
		return None, None
	if own.status != "Completed":
		frappe.throw(last_error(own.error_message))
	report = _check_permission(own.report_name)
	message = get_prepared_report_result(report, json.loads(own.filters or "{}"), name, frappe.session.user)
	if not isinstance(message.get("result"), list):
		frappe.throw("ERPNext prepared this report but its result could not be read. Run it again.")
	return message, own.report_end_time


def statuses(names):
	"""{name: "preparing" | "done"} of the user's own copies; "done" also for one that failed or is gone (reading it says why)."""
	return {name: "preparing" if (own := _own(name)) and own.status in WAITING_STATUSES and not _overdue(name) else "done" for name in names}


def last_error(traceback):
	"""ERPNext's own words: the last line of the error it kept, without the exception's class."""
	lines = [line.strip() for line in str(traceback or "").splitlines() if line.strip()]
	named = [line for line in lines if line.split(":")[0].split(".")[-1].endswith(("Error", "Exception", "Timeout", "TimeoutException"))]
	line = (named or lines or [""])[-1]
	text = line.split(": ", 1)[1] if ": " in line and " " not in line.split(": ", 1)[0] else line
	return frappe.utils.strip_html(text)[:300] or "ERPNext could not finish this report and gave no reason."


def _own(name):
	return frappe.db.get_value(
		"Prepared Report",
		{"name": name, "owner": frappe.session.user},
		["name", "report_name", "filters", "status", "error_message", "creation", "report_end_time"],
		as_dict=True,
	)


def _check_permission(report_name):
	"""ERPNext's own checks before a report runs (query_report.run)."""
	from frappe.desk.query_report import get_report_doc

	report = get_report_doc(report_name)
	if not frappe.has_permission(report.ref_doctype, "report"):
		frappe.throw("You do not have permission to run this report.", frappe.PermissionError)
	return report


def _is_fresh(name):
	own = _own(name)
	return bool(own and own.creation > frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-FRESH_MINUTES))


def _overdue(name):
	"""On its way longer than ERPNext itself allows: no job is working on it."""
	own = _own(name)
	if not own:
		return True
	allowed = int(frappe.db.get_value("Report", own.report_name, "timeout") or REPORT_TIMEOUT_SECONDS) + 300
	return own.creation < frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=-allowed)
