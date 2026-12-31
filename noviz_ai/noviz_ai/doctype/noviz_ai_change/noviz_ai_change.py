# Copyright (c) 2026, Zeetech Soft Solution and contributors
# For license information, please see license.txt
import frappe
from frappe.model.document import Document


class NovizAIChange(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Noviz AI Change", ["change_set", "owner"])
