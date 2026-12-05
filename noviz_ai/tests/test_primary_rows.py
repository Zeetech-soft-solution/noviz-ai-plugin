# Copyright (c) 2026, Zeetech Soft Solution and Contributors
# See license.txt
"""Tests for the primary's rows (noviz_ai.aggregate.run_aggregate with "rows").

Run with `bench --site <site> run-tests --module noviz_ai.tests.test_primary_rows`.

The primary's records are the rows: every record matching its filters,
grouped by its field; each figure lands on the record it links to, 0 where
none; a figure whose record is not one of the rows does not count. One call.
"""
import unittest
from unittest import mock

from noviz_ai import aggregate


class _Throw(Exception):
	pass


def _throw(message, exc=None):
	raise _Throw(message)


CUSTOMERS = [
	{"name": "C-1", "_key": "C-1", "customer_name": "Alpha"},
	{"name": "C-2", "_key": "C-2", "customer_name": "Beta"},
	{"name": "C-3", "_key": "C-3", "customer_name": "Gamma"},
]
BY_GROUP = [{"name": "C-1", "_key": "Retail"}, {"name": "C-2", "_key": "Retail"}, {"name": "C-3", "_key": "Export"}]
# Sales Invoice grouped by customer: C-9 is not one of the rows.
INVOICES = [{"_key": "C-2", "_v": 500.0, "_n": 2}, {"_key": "C-1", "_v": 50.0, "_n": 1}, {"_key": "C-9", "_v": 999.0, "_n": 1}]


def _spec(**rows):
	return {
		"doctype": "Sales Invoice",
		"group_by": "customer",
		"metrics": [{"name": "due", "op": "sum", "field": "outstanding_amount", "filters": [["due_date", "<", "2026-12-05"]]}],
		"rows": {"doctype": "Customer", "group_by": "name", **rows},
	}


class TestPrimaryRows(unittest.TestCase):
	def setUp(self):
		self.calls = []
		self.customers = CUSTOMERS

		def get_list(doctype, fields=None, filters=None, group_by=None, **kwargs):
			self.calls.append({"doctype": doctype, "fields": fields, "filters": filters, "group_by": group_by})
			return self.customers if doctype == "Customer" else INVOICES

		self.patches = [
			mock.patch.object(aggregate.frappe, "throw", side_effect=_throw),
			mock.patch.object(aggregate.frappe, "has_permission", return_value=True),
			mock.patch.object(aggregate.frappe, "get_list", side_effect=get_list),
			mock.patch.object(aggregate, "child_parent_doctype", return_value=None),
		]
		for p in self.patches:
			p.start()

	def tearDown(self):
		for p in self.patches:
			p.stop()

	def test_every_record_is_a_row_with_0_where_none(self):
		out = aggregate.run_aggregate(_spec(fields=["customer_name"]))
		self.assertEqual(
			out["groups"],
			[
				{"key": "C-2", "customer_name": "Beta", "due": 500.0},
				{"key": "C-1", "customer_name": "Alpha", "due": 50.0},
				{"key": "C-3", "customer_name": "Gamma", "due": 0},
			],
		)
		self.assertEqual(out["totalGroups"], 3)
		# The overall figure is over the rows only (C-9 left out).
		self.assertEqual(out["overall"], {"due": 550.0})

	def test_figures_roll_up_into_the_primary_groups(self):
		self.customers = BY_GROUP
		out = aggregate.run_aggregate({**_spec(), "rows": {"doctype": "Customer", "group_by": "customer_group"}})
		self.assertEqual(out["groups"], [{"key": "Retail", "due": 550.0}, {"key": "Export", "due": 0}])

	def test_one_read_of_the_rows_and_one_grouped_read_per_figure(self):
		aggregate.run_aggregate(_spec(filters=[["territory", "=", "North"]]))
		by_doctype = {c["doctype"]: c for c in self.calls}
		self.assertEqual(len(self.calls), 2)
		self.assertEqual(by_doctype["Customer"]["filters"], [["territory", "=", "North"]])
		# Frappe 15 groups by the alias of the link column.
		self.assertEqual(by_doctype["Sales Invoice"]["fields"][0], "customer as _key")
		self.assertEqual(by_doctype["Sales Invoice"]["filters"], [["due_date", "<", "2026-12-05"]])

	def test_avg_weighs_by_count_min_max_compare(self):
		self.customers = BY_GROUP
		spec = {
			**_spec(),
			"metrics": [{"name": "a", "op": "avg", "field": "outstanding_amount"}, {"name": "hi", "op": "max", "field": "outstanding_amount"}],
			"rows": {"doctype": "Customer", "group_by": "customer_group"},
		}
		out = aggregate.run_aggregate(spec)
		retail = out["groups"][0]
		self.assertEqual(retail["key"], "Retail")
		self.assertAlmostEqual(retail["a"], (500.0 * 2 + 50.0) / 3)
		self.assertEqual(retail["hi"], 500.0)

	def test_rows_need_the_link(self):
		with self.assertRaises(_Throw):
			aggregate.run_aggregate({**_spec(), "group_by": None})


if __name__ == "__main__":
	unittest.main()
