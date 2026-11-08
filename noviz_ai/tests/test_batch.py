# Copyright (c) 2026, Zeetech Soft Solution and Contributors
# See license.txt
"""Tests for the batch call kind (noviz_ai.dispatcher, relay agents decision 005).

Run with `bench --site <site> run-tests --module noviz_ai.tests.test_batch`, or
without a bench: `python -m unittest noviz_ai.tests.test_batch` (frappe is
stubbed when it is not installed).

Several reads run in one round trip as the same user; every read gets its own
result or its own error, in order; a write is never run from a batch.
"""
import sys
import types
import unittest
from unittest import mock

try:
	import frappe  # noqa: F401
except ImportError:  # outside a bench
	stub = types.ModuleType("frappe")

	class PermissionError(Exception):
		pass

	def throw(msg, *a, **k):
		raise Exception(msg)

	stub.PermissionError = PermissionError
	stub.throw = throw
	stub.whitelist = lambda *a, **k: (lambda f: f)
	stub._ = lambda s: s
	sys.modules["frappe"] = stub
	utils = types.ModuleType("frappe.utils")
	utils.cint = int
	utils.flt = float
	sys.modules["frappe.utils"] = utils

from noviz_ai import dispatcher  # noqa: E402


class TestBatch(unittest.TestCase):
	def test_reads_run_in_order_each_with_its_own_result(self):
		calls = []
		real = dispatcher.execute_call_spec

		def fake(spec):
			if spec.get("kind") == "batch":
				return real(spec)
			calls.append(spec["doctype"])
			if spec["doctype"] == "Bin":
				raise dispatcher.frappe.PermissionError("no")
			if spec["doctype"] == "Boom":
				raise ValueError("broken filter")
			return [{"name": spec["doctype"] + "-1"}]

		with mock.patch.object(dispatcher, "execute_call_spec", side_effect=fake):
			out = dispatcher.execute_call_spec(
				{
					"kind": "batch",
					"requests": [
						{"kind": "get_list", "doctype": "Item"},
						{"kind": "get_list", "doctype": "Bin"},
						{"kind": "create_doc", "doctype": "Material Request"},
						{"kind": "aggregate", "doctype": "Boom"},
						{"kind": "get_doc", "doctype": "Sales Invoice"},
					],
				}
			)
		self.assertEqual(calls, ["Item", "Bin", "Boom", "Sales Invoice"])
		self.assertEqual(
			out["results"],
			[
				[{"name": "Item-1"}],
				{"error": "You do not have permission to read this."},
				{"error": "Only reads can run in a batch."},
				{"error": "broken filter"},
				[{"name": "Sales Invoice-1"}],
			],
		)

	def test_capped_and_capability_reported(self):
		with mock.patch.object(dispatcher, "_batch_item", side_effect=lambda i: i["n"]):
			out = dispatcher.execute_call_spec({"kind": "batch", "requests": [{"n": i} for i in range(15)]})
		self.assertEqual(out["results"], list(range(dispatcher.MAX_BATCH)))
		self.assertIn("batch", dispatcher.SUPPORTED_KINDS)


if __name__ == "__main__":
	unittest.main()
