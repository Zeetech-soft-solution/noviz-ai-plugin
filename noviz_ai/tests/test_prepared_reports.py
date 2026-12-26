# Copyright (c) 2026, Zeetech Soft Solution and Contributors
# See license.txt
"""Tests for reports ERPNext prepares in the background (noviz_ai.prepared_reports, noviz_ai.api).

Run with `bench --site <site> run-tests --module noviz_ai.tests.test_prepared_reports`.
"""
import datetime
import sys
import unittest
from unittest import mock

from noviz_ai import api, dispatcher, prepared_reports
from noviz_ai.tests.test_turn_loop import _Cache

NOW = datetime.datetime(2026, 12, 26, 10, 0, 0)


class _Row(dict):
	__getattr__ = dict.get


class TestPreparedReports(unittest.TestCase):
	def setUp(self):
		self.copies = {}
		self.marked = True
		self.pr = mock.MagicMock()
		self.pr.get_completed_prepared_report.return_value = None
		self.pr.get_reports_in_queued_state.return_value = []
		self.ends = "Started"
		self.pr.make_prepared_report.side_effect = self._make
		self.qr = mock.MagicMock()
		self.qr.get_prepared_report_result.return_value = {"result": [{"account": "Sales"}], "columns": []}
		frappe = mock.MagicMock()
		frappe.session.user = "testuser"
		frappe.PermissionError, frappe.DoesNotExistError = PermissionError, KeyError
		frappe.throw.side_effect = self._throw
		frappe.as_json.side_effect = __import__("json").dumps
		frappe.utils.now_datetime.return_value = NOW
		frappe.utils.add_to_date.side_effect = lambda d, minutes=0, seconds=0: d + datetime.timedelta(minutes=minutes, seconds=seconds)
		frappe.utils.strip_html.side_effect = lambda s: s
		frappe.db.get_value.side_effect = self._get_value
		self.frappe = frappe
		modules = {
			"frappe.core.doctype.prepared_report.prepared_report": self.pr,
			"frappe.desk.query_report": self.qr,
		}
		for patcher in (mock.patch.dict(sys.modules, modules), mock.patch.object(prepared_reports, "frappe", frappe), mock.patch.object(dispatcher, "frappe", frappe), mock.patch.object(prepared_reports.time, "sleep")):
			patcher.start()
			self.addCleanup(patcher.stop)

	def _make(self, *_args):
		self._copy("new1", self.ends, minutes=0, error="frappe.exceptions.ValidationError: From Date and To Date are mandatory")
		return {"name": "new1"}

	def _throw(self, message, exc=ValueError):
		raise exc(message)

	def _get_value(self, doctype, name, field=None, as_dict=False):
		if doctype == "Report":
			return self.marked if field == "prepared_report" else 0
		own = self.copies.get(name["name"])
		return own if own and own.owner == name["owner"] else None

	def _copy(self, name, status, minutes=1, owner="testuser", error=None):
		self.copies[name] = _Row(name=name, owner=owner, status=status, report_name="Profit and Loss Statement", filters='{"company":"C"}', error_message=error, creation=NOW - datetime.timedelta(minutes=minutes), report_end_time=NOW)

	def _run(self, **spec):
		return dispatcher.execute_call_spec({"kind": "run_report", "reportName": "Profit and Loss Statement", "reportFilters": {"company": "C"}, **spec})

	def test_a_long_report_is_started_in_erpnexts_background(self):
		self.assertEqual(self._run(prepare=True), {"preparing": {"name": "new1"}})
		self.frappe.db.commit.assert_called()
		self.qr.run.assert_not_called()

	def test_one_that_ends_at_once_answers_the_call_itself(self):
		self.ends = "Completed"
		self.assertEqual(self._run(prepare=True)["rows"], [{"account": "Sales"}])
		self.ends = "Error"
		with self.assertRaisesRegex(ValueError, "^From Date and To Date are mandatory$"):
			self._run(prepare=True)

	def test_one_already_on_its_way_is_not_started_again(self):
		self._copy("q1", "Started")
		self.pr.get_reports_in_queued_state.return_value = [_Row(name="q1")]
		self.assertEqual(self._run(prepare=True), {"preparing": {"name": "q1"}})
		self.pr.make_prepared_report.assert_not_called()

	def test_a_recent_copy_answers_and_an_old_one_is_made_again(self):
		self._copy("d1", "Completed", minutes=3)
		self.pr.get_completed_prepared_report.return_value = "d1"
		self.assertEqual(self._run(prepare=True)["rows"], [{"account": "Sales"}])
		self._copy("d1", "Completed", minutes=60)
		self.assertEqual(self._run(prepare=True), {"preparing": {"name": "new1"}})

	def test_a_report_not_marked_long_runs_as_before(self):
		self.marked = False
		self.qr.run.return_value = {"result": [{"a": 1}]}
		self.assertEqual(self._run(prepare=True), [{"a": 1}])
		self.assertEqual(self._run(prepare=True, background=True), {"preparing": {"name": "new1"}})

	def test_reading_the_copy(self):
		self._copy("p1", "Started")
		self.assertEqual(self._run(prepared="p1"), {"preparing": {"name": "p1"}})
		self._copy("p1", "Completed")
		self.assertEqual(self._run(prepared="p1")["prepared"]["name"], "p1")

	def test_erpnexts_own_error_and_a_job_nobody_works_on(self):
		self._copy("e1", "Error", error="Traceback (most recent call last):\n  File x\nfrappe.exceptions.ValidationError: Fiscal Year 2031 not found\n")
		with self.assertRaisesRegex(ValueError, "^Fiscal Year 2031 not found$"):
			self._run(prepared="e1")
		self._copy("s1", "Queued", minutes=40)
		with self.assertRaisesRegex(ValueError, "has not finished"):
			self._run(prepared="s1")

	def test_only_the_users_own_copy_and_only_with_permission(self):
		self._copy("o1", "Completed", owner="someone")
		with self.assertRaises(KeyError):
			self._run(prepared="o1")
		self._copy("p1", "Completed")
		self.frappe.has_permission.return_value = False
		with self.assertRaises(PermissionError):
			self._run(prepared="p1")

	def test_which_are_done(self):
		self._copy("a", "Started")
		self._copy("b", "Completed")
		self._copy("c", "Error")
		self.assertEqual(prepared_reports.statuses(["a", "b", "c", "gone"]), {"a": "preparing", "b": "done", "c": "done", "gone": "done"})


class TestReportTurn(unittest.TestCase):
	"""A report not marked long runs in a request of its own and can be moved to the background."""

	def setUp(self):
		self.cache = _Cache()
		self.ran = []
		self.posted = []
		for p in (
			mock.patch.object(api.frappe, "cache", return_value=self.cache),
			mock.patch.object(api.frappe, "session", mock.Mock(user="testuser")),
			mock.patch.object(api, "_execute_call_spec_safely", side_effect=self._execute),
			mock.patch.object(api, "_post", side_effect=self._post),
			mock.patch.object(api, "_settings", return_value=mock.Mock(relay_base_url="https://relay")),
			mock.patch.object(api, "_relay_headers", return_value={}),
			mock.patch.object(prepared_reports, "in_background", return_value=False),
		):
			p.start()
			self.addCleanup(p.stop)
		self.during = None

	def _execute(self, spec):
		self.ran.append(dict(spec))
		if self.during:
			during, self.during = self.during, None
			during()
		return [{"a": 1}]

	def _post(self, url, body, *a, **k):
		self.posted.append(body)
		return {"status": "final", "reply": "ok", "turnId": "t1"}

	def _start(self):
		fetch = {"status": "fetch", "turnId": "t1", "request": {"kind": "run_report", "reportName": "R", "prepare": True}}
		return api._drive_fetch_continue_loop(fetch, "https://relay", {}, None, can_pause=True)

	def test_a_quick_report(self):
		self.assertEqual(self._start(), {"status": "working", "turnId": "t1", "report": True})
		self.assertEqual(self.ran, [])
		self.assertEqual(api.continue_turn("t1")["status"], "final")
		self.assertEqual(self.cache.store, {})
		self.assertEqual(api.continue_turn("t1", background=1), {"status": "running"})

	def test_a_report_with_other_reads_in_a_batch(self):
		batch = {"kind": "batch", "requests": [{"kind": "get_list"}, {"kind": "run_report", "reportName": "R", "prepare": True}]}
		first = api._drive_fetch_continue_loop({"status": "fetch", "turnId": "t1", "request": batch}, "https://relay", {}, None, can_pause=True)
		self.assertTrue(first["report"])
		self.assertEqual(api.continue_turn("t1", background=1)["status"], "final")
		self.assertEqual([r.get("background") for r in self.ran[0]["requests"]], [None, True])

	def test_a_report_moved_while_it_runs_is_answered_once(self):
		self._start()
		answers = []
		self.during = lambda: answers.append(api.continue_turn("t1", background=1))
		self.assertEqual(api.continue_turn("t1"), {"status": "superseded"})
		self.assertEqual(answers[0]["status"], "final")
		self.assertTrue(self.ran[1]["background"])
		self.assertEqual(len(self.posted), 1)


if __name__ == "__main__":
	unittest.main()
