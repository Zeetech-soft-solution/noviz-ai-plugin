# Copyright (c) 2026, Zeetech Soft Solution and contributors
# For license information, please see license.txt
import ast

import frappe
from frappe import _
from frappe.model.document import Document


class NovizAIEmailRule(Document):
	def validate(self):
		if self.event == "Workflow State":
			from frappe.model.workflow import get_workflow_name

			if not get_workflow_name(self.document_type):
				frappe.throw(_("{0} has no active ERPNext Workflow.").format(self.document_type), title=_("Workflow State"))
		if self.event in ("Days Before", "Days After") and not frappe.get_meta(self.document_type).has_field(self.date_field):
			frappe.throw(_("{0} has no field {1}.").format(self.document_type, self.date_field), title=_("Date Field"))
		if self.condition:
			try:
				# Only its syntax is checked: parsed, never compiled or run.
				ast.parse(self.condition, mode="eval")
			except SyntaxError as e:
				frappe.throw(_("The condition is not a valid expression: {0}").format(e.msg), title=_("Condition"))
