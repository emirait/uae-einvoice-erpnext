// Copyright (c) EmiraIT. MIT License, see LICENSE.
// Adds "Send UAE e-invoices" to the list's Actions menu, and keeps ERPNext's own list settings.
(() => {
	const settings = (frappe.listview_settings["Sales Invoice"] = frappe.listview_settings["Sales Invoice"] || {});
	const onload = settings.onload;
	settings.onload = function (listview) {
		if (onload) onload.call(this, listview);
		if (!frappe.model.can_submit("Sales Invoice")) return;
		listview.page.add_action_item(__("Send UAE e-invoices"), () => {
			const names = listview.get_checked_items(true);
			if (!names.length) return;
			frappe.confirm(__("Send {0} invoice(s) as UAE e-invoices?", [names.length]), () =>
				frappe
					.call({ method: "emirait_uae_einvoice.sales_invoice.send_invoices", args: { names }, freeze: true })
					.then((r) => {
						const answer = r.message || {};
						frappe.msgprint({
							title: __("UAE E-Invoicing"),
							message: frappe.utils.escape_html(answer.message || "").replace(/\n/g, "<br>"),
							indicator: answer.ok ? "green" : "red",
						});
						listview.refresh();
					})
			);
		});
	};
})();
