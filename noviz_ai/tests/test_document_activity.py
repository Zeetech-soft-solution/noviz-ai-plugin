# Copyright (c) 2026, Zeetech Soft Solution and Contributors
# See license.txt
"""Tests for a document's activity and attachments (noviz_ai.document_activity).

Run with `bench --site <site> run-tests --module noviz_ai.tests.test_document_activity`.

ERPNext decides: the activity is Frappe's own docinfo (the form's Activity
panel), a file is only one ERPNext lists on that document, a comment is saved
by ERPNext's own comment box call under the user's name, and a file sent with
the chat's + button is attached only by the user who sent it, with ERPNext's
own write check.
"""
import base64
import json
import sys
import types
import unittest
from unittest import mock

from noviz_ai import document_activity as act

DOCINFO = {
	"comments": [{"name": "c1", "owner": "testuser@example.com", "content": "<p>please check</p>"}],
	"attachments": [
		{"name": "f1", "file_name": "bill.pdf", "file_url": "/private/files/bill.pdf", "is_private": 1},
		{"name": "f2", "file_name": "link.pdf", "file_url": "https://elsewhere.example.com/link.pdf", "is_private": 0},
	],
	"versions": [{"name": "v1", "data": json.dumps({"changed": [["cost_center", "A", "B"]], "row_changed": [["items", 1, "r1", [["item_code", "X", "Y"]]]]})}],
}


class _Field:
	def __init__(self, fieldname, label, options=None):
		self.fieldname, self.label, self.options = fieldname, label, options


class _Meta:
	def __init__(self, fields):
		self.fields = fields

	def get_field(self, name):
		return next((f for f in self.fields if f.fieldname == name), None)


METAS = {
	"Purchase Invoice": _Meta([_Field("cost_center", "Cost Center"), _Field("items", "Items", "Purchase Invoice Item")]),
	"Purchase Invoice Item": _Meta([_Field("item_code", "Item")]),
}


class _Cache:
	def __init__(self):
		self.store = {}

	def set_value(self, key, value, expires_in_sec=None):
		self.store[key] = value

	def get_value(self, key):
		return self.store.get(key)

	def delete_value(self, key):
		self.store.pop(key, None)


class _Thrown(Exception):
	pass


def _fake_frappe(user="testuser@example.com"):
	fake = types.SimpleNamespace()
	fake.response = {}
	fake.session = types.SimpleNamespace(user=user)
	fake.PermissionError = type("PermissionError", (Exception,), {})
	fake.DoesNotExistError = type("DoesNotExistError", (Exception,), {})

	def throw(message, exc=None):
		raise _Thrown(message)

	fake.throw = throw
	fake.get_meta = lambda doctype: METAS[doctype]
	fake.db = types.SimpleNamespace(get_value=lambda *a, **k: "Test User")
	cache = _Cache()
	fake.cache = lambda: cache
	return fake


def _get_docinfo(doctype=None, name=None):
	act.frappe.response["docinfo"] = DOCINFO


class TestActivity(unittest.TestCase):
	def setUp(self):
		self.frappe = _fake_frappe()
		load = types.ModuleType("frappe.desk.form.load")
		load.get_docinfo = mock.Mock(side_effect=_get_docinfo)
		self.load = load
		self.patches = [mock.patch.object(act, "frappe", self.frappe), mock.patch.dict(sys.modules, {"frappe.desk.form.load": load})]
		for p in self.patches:
			p.start()

	def tearDown(self):
		for p in self.patches:
			p.stop()

	def test_activity_is_erpnexts_docinfo_with_the_sites_labels_and_never_reaches_the_browser(self):
		out = act.get_activity({"doctype": "Purchase Invoice", "name": "PI-0001"})
		self.load.get_docinfo.assert_called_once_with(doctype="Purchase Invoice", name="PI-0001")
		self.assertEqual(out["docinfo"], DOCINFO)
		self.assertEqual(out["labels"], {"cost_center": "Cost Center", "items": "Items", "items.item_code": "Item"})
		self.assertNotIn("docinfo", self.frappe.response)

	def test_attachment_only_a_file_erpnext_lists_on_the_document(self):
		file_doc = mock.Mock()
		file_doc.has_permission.return_value = True
		file_doc.get_content.return_value = b"%PDF-1.4"
		self.frappe.get_doc = mock.Mock(return_value=file_doc)
		out = act.get_attachment({"doctype": "Purchase Invoice", "name": "PI-0001", "file": "bill.pdf"})
		self.frappe.get_doc.assert_called_once_with("File", "f1")
		self.assertEqual(out["content_type"], "application/pdf")
		self.assertEqual(base64.b64decode(out["content_base64"]), b"%PDF-1.4")
		with self.assertRaises(_Thrown):
			act.get_attachment({"doctype": "Purchase Invoice", "name": "PI-0001", "file": "other.pdf"})
		self.assertIn("link to another site", act.get_attachment({"doctype": "Purchase Invoice", "name": "PI-0001", "file": "f2"})["note"])


class TestAdding(unittest.TestCase):
	def setUp(self):
		self.frappe = _fake_frappe()
		utils = types.ModuleType("frappe.desk.form.utils")
		utils.add_comment = mock.Mock(return_value=types.SimpleNamespace(name="cmt-1"))
		futils = types.ModuleType("frappe.utils")
		futils.escape_html = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
		handler = types.ModuleType("frappe.handler")
		handler.check_write_permission = mock.Mock()
		self.utils, self.handler = utils, handler
		self.patches = [
			mock.patch.object(act, "frappe", self.frappe),
			mock.patch.dict(sys.modules, {"frappe.desk.form.utils": utils, "frappe.utils": futils, "frappe.handler": handler}),
		]
		for p in self.patches:
			p.start()

	def tearDown(self):
		for p in self.patches:
			p.stop()

	def test_comment_is_erpnexts_comment_box_call_under_the_users_name(self):
		out = act.add_comment({"doctype": "Purchase Invoice", "name": "PI-0001", "values": {"text": "please check <b>this</b>\nthanks"}})
		self.utils.add_comment.assert_called_once_with("Purchase Invoice", "PI-0001", "<p>please check &lt;b&gt;this&lt;/b&gt;</p><p>thanks</p>", "testuser@example.com", "Test User")
		self.assertEqual(out["comment"], "cmt-1")
		with self.assertRaises(_Thrown):
			act.add_comment({"doctype": "Purchase Invoice", "name": "PI-0001", "values": {"text": " "}})

	def test_attach_only_the_senders_file_with_erpnexts_write_check_once(self):
		token = act.hold_file(b"%PDF-1.4", "bill.pdf")
		saved = mock.Mock(name="file", file_name="bill.pdf")
		saved.name = "file-1"
		self.frappe.get_doc = mock.Mock(return_value=saved)
		out = act.attach_file({"doctype": "Purchase Invoice", "name": "PI-0001", "file": token})
		self.handler.check_write_permission.assert_called_once_with("Purchase Invoice", "PI-0001")
		doc = self.frappe.get_doc.call_args[0][0]
		self.assertEqual((doc["attached_to_doctype"], doc["attached_to_name"], doc["is_private"], doc["content"]), ("Purchase Invoice", "PI-0001", 1, b"%PDF-1.4"))
		self.assertEqual(out["file"], "file-1")
		with self.assertRaises(_Thrown):
			act.attach_file({"doctype": "Purchase Invoice", "name": "PI-0001", "file": token})

	def test_another_users_file_is_refused(self):
		token = act.hold_file(b"x", "photo.png")
		self.frappe.session.user = "someone@example.com"
		with self.assertRaises(_Thrown):
			act.attach_file({"doctype": "Purchase Invoice", "name": "PI-0001", "file": token})
		self.handler.check_write_permission.assert_not_called()


if __name__ == "__main__":
	unittest.main()
