// Copyright (c) EmiraIT. MIT License, see LICENSE.
const EIM_METHOD = "emirait_uae_einvoice.uae_e_invoicing.doctype.uae_e_invoicing_settings.uae_e_invoicing_settings.";

function eim_show(r) {
	const answer = (r && r.message) || {};
	frappe.msgprint({
		title: __("UAE E-Invoicing"),
		message: frappe.utils.escape_html(answer.message || "").replace(/\n/g, "<br>"),
		indicator: answer.ok ? "green" : "red",
	});
}

frappe.ui.form.on("UAE E-Invoicing Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Test connection"), () => {
			if (frm.is_dirty()) {
				frappe.msgprint(__("Save the settings first."));
				return;
			}
			frappe.call({ method: EIM_METHOD + "test_connection", freeze: true, callback: eim_show });
		});
		frm.add_custom_button(__("Register company TRN"), () => {
			if (frm.is_dirty()) {
				frappe.msgprint(__("Save the settings first."));
				return;
			}
			frappe.prompt(
				{
					fieldname: "company",
					fieldtype: "Link",
					options: "Company",
					label: __("Company"),
					reqd: 1,
					default: frappe.defaults.get_user_default("Company"),
					description: __("Its Tax ID must be the 15-digit TRN, and its address must have the street, city and emirate (State)."),
				},
				(values) =>
					frappe.call({
						method: EIM_METHOD + "register_trn",
						args: { company: values.company },
						freeze: true,
						callback: eim_show,
					}),
				__("Register company TRN"),
				__("Register")
			);
		});
		frm.add_custom_button(__("Import received e-invoices"), () =>
			frappe.call({ method: EIM_METHOD + "import_now", freeze: true, callback: eim_show })
		);
	},
});
