# Copyright (c) 2026, Zeetech Soft Solution and Contributors
# See license.txt
"""Tests for a change to many records (noviz_ai.changes), on this site's own ToDo records.

Run with `bench --site <site> run-tests --module noviz_ai.tests.test_changes`.
Every record made here is deleted at the end.
"""
import unittest

import frappe

from noviz_ai import changes, forms
from noviz_ai.dispatcher import execute_call_spec


def _call(kind, **spec):
	return execute_call_spec({"kind": kind, **spec})


class TestChanges(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.set = f"test-{frappe.generate_hash(length=10)}"
		self.names = [frappe.get_doc({"doctype": "ToDo", "description": f"was {i}"}).insert().name for i in range(3)]
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete("ToDo", {"name": ["in", self.names]})
		frappe.db.delete(changes.LOG, {"change_set": ["like", f"{self.set}%"]})
		frappe.db.commit()

	def rows(self):
		return [{"key": f"{self.set}-{i}", "name": n, "values": {"description": f"now {i}"}} for i, n in enumerate(self.names)]

	def was(self, i):
		return frappe.db.get_value("ToDo", self.names[i], "description")

	def test_check_saves_nothing_and_names_each_problem(self):
		rows = self.rows()
		rows[0]["values"] = {"no_such_field": 1}
		rows[1]["version"] = "2001-01-01 00:00:00"
		answer = _call("check_changes", doctype="ToDo", action="update", rows=rows)["rows"]
		self.assertIn("no_such_field", answer[0]["error"])
		self.assertIn("since it was shown", answer[1]["error"])
		self.assertEqual((answer[2]["before"], answer[2]["after"]), ({"description": "was 2"}, {"description": "now 2"}))
		self.assertEqual(self.was(2), "was 2")

	def test_a_refused_row_leaves_the_others_and_a_repeat_saves_nothing_twice(self):
		rows = self.rows()
		rows[1]["values"] = {"status": "No Such Status"}
		answer = _call("run_changes", set=self.set, doctype="ToDo", action="update", rows=rows)
		self.assertEqual([r["status"] for r in answer["rows"]], ["Done", "Refused", "Done"])
		saved = frappe.db.get_value("ToDo", self.names[0], "modified")
		_call("run_changes", set=self.set, doctype="ToDo", action="update", rows=rows[:1])
		self.assertEqual(frappe.db.get_value("ToDo", self.names[0], "modified"), saved)
		self.assertEqual(len(_call("changes_status", set=self.set)["rows"]), 3)

	def test_undo_leaves_what_a_person_changed_since(self):
		_call("run_changes", set=self.set, doctype="ToDo", action="update", rows=self.rows())
		doc = frappe.get_doc("ToDo", self.names[0])
		doc.description = "a person's own"
		doc.save()
		undo = _call("undo_changes", set=self.set)
		self.assertEqual([x["name"] for x in undo["left"]], [self.names[0]])
		_call("run_changes", set=f"{self.set}-undo", doctype="ToDo", rows=undo["rows"])
		self.assertEqual([self.was(i) for i in range(3)], ["a person's own", "was 1", "was 2"])
		frappe.db.delete(changes.LOG, {"name": ["like", f"undo-{self.set}%"]})

	def test_a_new_record_is_undone_by_deleting_it(self):
		done = _call("run_changes", set=self.set, doctype="ToDo", action="create", rows=[{"key": f"{self.set}-n", "values": {"description": "new"}}])["rows"][0]
		undo = _call("undo_changes", set=self.set)["rows"]
		self.assertEqual(undo[0]["action"], "delete")
		_call("run_changes", set=f"{self.set}-undo", doctype="ToDo", rows=undo)
		self.assertFalse(frappe.db.exists("ToDo", done["name"]))

	def test_another_users_set_is_not_readable(self):
		_call("run_changes", set=self.set, doctype="ToDo", action="update", rows=self.rows()[:1])
		frappe.set_user("Guest")
		self.assertEqual(_call("changes_status", set=self.set)["rows"], [])

	def test_dates_given_as_text_become_dates(self):
		doc = frappe.new_doc("ToDo")
		doc.date = "2026-12-31"
		forms.one_date_type(doc)
		self.assertEqual(doc.date, frappe.utils.getdate("2026-12-31"))

	def test_a_form_saved_twice_with_its_key_is_one_record(self):
		spec = {"kind": "save_form", "doctype": "ToDo", "values": {"description": "once"}, "key": f"{self.set}-form"}
		first, second = execute_call_spec(dict(spec)), execute_call_spec(dict(spec))
		self.names.append(first["name"])
		self.assertEqual((second["name"], second["_already"], "_already" in first), (first["name"], True, False))
		self.assertEqual(frappe.db.count("ToDo", {"description": "once"}), 1)

	def test_a_refused_save_leaves_no_log_and_can_be_sent_again(self):
		spec = {"kind": "save_form", "doctype": "ToDo", "values": {"description": "x", "status": "No Such Status"}, "key": f"{self.set}-form"}
		self.assertRaises(frappe.ValidationError, execute_call_spec, dict(spec))
		frappe.db.rollback()
		again = execute_call_spec({**spec, "values": {"description": "x"}})
		self.names.append(again["name"])
		self.assertNotIn("_already", again)

	def test_a_name_is_matched_to_its_record_or_told_never_guessed(self):
		user = frappe.db.get_value("User", {"name": "Administrator"}, ["name", "full_name"], as_dict=True)
		row = {"key": f"{self.set}-0", "name": self.names[0], "values": {"allocated_to": user.full_name}}
		if frappe.db.count("User", {"full_name": user.full_name}) == 1:
			self.assertEqual(_call("check_changes", doctype="ToDo", action="update", rows=[row])["rows"][0]["after"], {"allocated_to": "Administrator"})
		row["values"] = {"allocated_to": "nobody of this name"}
		self.assertIn("There is no User", _call("check_changes", doctype="ToDo", action="update", rows=[row])["rows"][0]["error"])

	def test_a_row_that_changes_nothing_says_so(self):
		row = {"key": f"{self.set}-0", "name": self.names[0], "values": {"description": "was 0"}}
		self.assertTrue(_call("check_changes", doctype="ToDo", action="update", rows=[row])["rows"][0]["same"])
