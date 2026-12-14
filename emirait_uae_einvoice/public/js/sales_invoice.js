// Copyright (c) EmiraIT. MIT License, see LICENSE.
(() => {
	const METHOD = "emirait_uae_einvoice.sales_invoice.";
	const GROUP = __("UAE E-Invoice");
	const SENT = ["Queued", "Submitted", "Accepted", "No Final Answer"];
	const COLORS = {
		"To Send": "orange",
		Queued: "orange",
		Submitted: "blue",
		Accepted: "green",
		"No Final Answer": "orange",
		Failed: "red",
		Rejected: "red",
		Error: "red",
	};

	function call(frm, method, freeze_message) {
		frappe
			.call({ method: METHOD + method, args: { name: frm.doc.name }, freeze: true, freeze_message })
			.then((r) => {
				const answer = r.message || {};
				frappe.msgprint({
					title: __("UAE E-Invoicing"),
					message: frappe.utils.escape_html(answer.message || "").replace(/\n/g, "<br>"),
					indicator: answer.ok ? "green" : "red",
				});
				if (method !== "validate_invoice") frm.reload_doc();
			});
	}

	function open_document(frm, kind) {
		// Opened before the request, or the browser blocks it as a pop-up.
		const tab = window.open("", "_blank");
		frappe
			.call({ method: METHOD + "document_link", args: { name: frm.doc.name, kind }, freeze: true })
			.then((r) => {
				const answer = r.message || {};
				if (answer.url && tab) {
					tab.opener = null;
					tab.location = answer.url;
					return;
				}
				if (tab) tab.close();
				frappe.msgprint(frappe.utils.escape_html(answer.message || __("Allow pop-ups to open the document.")));
			})
			.catch(() => tab && tab.close());
	}

	frappe.ui.form.on("Sales Invoice", {
		refresh(frm) {
			if (frm.doc.docstatus !== 1) return;
			const state = frm.doc.emirait_state;
			if (state) {
				const detail = ["Rejected", "Failed", "Error", "To Send"].includes(state) && frm.doc.emirait_message;
				const text = __("UAE e-invoice: {0}", [__(state)]) + (detail ? "\n" + detail : "");
				frm.set_intro(frappe.utils.escape_html(text).replace(/\n/g, "<br>"), COLORS[state] || "gray");
			}
			if (!SENT.includes(state)) {
				frm.add_custom_button(__("Check"), () => {
					call(frm, "validate_invoice", __("Checking..."));
				}, GROUP);
				if (frappe.model.can_submit("Sales Invoice")) {
					frm.add_custom_button(__("Send"), () => {
						call(frm, "send_invoice", __("Sending..."));
					}, GROUP);
				}
			}
			if (frm.doc.emirait_uuid) {
				frm.add_custom_button(__("Update status"), () => {
					call(frm, "refresh_status");
				}, GROUP);
				frm.add_custom_button(__("Open PDF"), () => {
					open_document(frm, "pdf");
				}, GROUP);
				frm.add_custom_button(__("Open compliance record"), () => {
					open_document(frm, "compliance");
				}, GROUP);
			}
		},
	});
})();
