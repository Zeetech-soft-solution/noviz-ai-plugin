# Copyright (c) 2026, Zeetech Soft Solution and Contributors
# See license.txt
"""Tests for a value on the document that ERPNext's screen also puts in its lines (noviz_ai.forms PASSED_TO_LINES).

Run with `bench --site <site> run-tests --module noviz_ai.tests.test_values_passed_to_lines`.
Nothing is saved: the documents are made in memory. Needs ERPNext's Sales Order.
"""
import unittest

import frappe

from noviz_ai import forms


@unittest.skipUnless(frappe.db and frappe.db.exists("DocType", "Sales Order"), "needs ERPNext")
class TestValuesPassedToLines(unittest.TestCase):
	def order(self, docstatus=0):
		doc = frappe.new_doc("Sales Order")
		doc.docstatus, doc.delivery_date, doc.set_warehouse = docstatus, "2026-01-05", None
		for name in ("line-1", "line-2"):
			row = doc.append("items", {"item_code": "X", "delivery_date": "2026-01-05", "warehouse": "A"})
			row.name = name
		return doc

	def test_a_changed_date_goes_to_every_line(self):
		values = forms.with_lines(self.order(), {"delivery_date": "2026-01-20"})
		self.assertEqual(values["items"], [{"name": n, "delivery_date": "2026-01-20"} for n in ("line-1", "line-2")])

	def test_a_line_given_its_own_date_keeps_it_and_a_new_line_takes_the_new_one(self):
		values = forms.with_lines(self.order(), {"delivery_date": "2026-01-20", "items": [{"name": "line-1", "delivery_date": "2026-01-15"}, {"item_code": "Y"}, {"name": "line-2", "qty": 3}]})
		self.assertEqual([r["delivery_date"] for r in values["items"]], ["2026-01-15", "2026-01-20", "2026-01-20"])

	def test_the_same_date_again_is_no_change(self):
		self.assertEqual(forms.with_lines(self.order(), {"delivery_date": "2026-01-05"}), {"delivery_date": "2026-01-05"})

	def test_a_submitted_orders_lines_get_only_what_may_change_after_submit(self):
		values = forms.with_lines(self.order(1), {"delivery_date": "2026-01-20", "set_warehouse": "B"})
		self.assertEqual({k for r in values["items"] for k in r}, {"name", "delivery_date"})

	def test_a_new_record(self):
		doc = self.order()
		doc.items[0].delivery_date = "2026-01-15"  # given on the line itself
		forms._lines_of_new(doc, {"set_warehouse": "B", "delivery_date": "2026-01-20", "items": [{"item_code": "X", "delivery_date": "2026-01-15"}]})
		self.assertEqual([(r.warehouse, str(r.delivery_date)) for r in doc.items], [("B", "2026-01-15"), ("B", "2026-01-20")])
