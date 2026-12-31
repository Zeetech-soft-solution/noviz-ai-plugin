# Copyright (c) 2026, Zeetech Soft Solution and contributors
# For license information, please see license.txt
import frappe
from frappe.model.document import Document


class NovizAIChange(Document):
	@staticmethod
	def clear_old_logs(days=365):
		"""Called by Frappe's own daily log cleaning (Log Settings)."""
		table = frappe.qb.DocType("Noviz AI Change")
		frappe.db.delete(table, filters=(table.creation < frappe.utils.add_days(frappe.utils.now_datetime(), -int(days))))


def on_doctype_update():
	frappe.db.add_index("Noviz AI Change", ["change_set", "owner"])
