// Copyright (c) 2026, Zeetech Soft Solution and contributors
// Connect: the person grants access in the provider's own window (OAuth2);
// Noviz AI never sees the password.
frappe.ui.form.on("Noviz AI Mailbox", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.auth_method !== "OAuth2") return;
		frm.add_custom_button(frm.doc.connected ? __("Connect again") : __("Connect"), () => {
			frappe.call("noviz_ai.mail.oauth.authorize_url", { mailbox: frm.doc.name }).then((r) => {
				if (r.message) window.location.href = r.message;
			});
		});
		const params = new URLSearchParams(window.location.search);
		if (params.get("mailbox_error")) frappe.msgprint(params.get("mailbox_error"));
		if (params.get("connected")) frappe.show_alert({ message: __("Mailbox connected"), indicator: "green" });
	},
});
