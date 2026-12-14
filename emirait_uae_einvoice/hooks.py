app_name = "emirait_uae_einvoice"
app_title = "UAE E-Invoicing by EmiraIT"
app_publisher = "EmiraIT"
app_description = (
	"Send Sales Invoices and credit notes as UAE e-invoices (Peppol PINT AE) and receive supplier e-invoices as "
	"draft Purchase Invoices, through the EmiraIT e-invoicing API."
)
app_email = "sales@emirait.com"
app_license = "MIT"
required_apps = ["erpnext"]

after_install = "emirait_uae_einvoice.install.after_install"
after_migrate = "emirait_uae_einvoice.install.after_migrate"
before_uninstall = "emirait_uae_einvoice.install.before_uninstall"

doctype_js = {"Sales Invoice": "public/js/sales_invoice.js"}
doctype_list_js = {"Sales Invoice": "public/js/sales_invoice_list.js"}

# An imported draft can be deleted: its entry in the log stays, so it is not imported again.
ignore_links_on_delete = ["UAE Received E-Invoice"]

doc_events = {
	"Sales Invoice": {
		"on_submit": "emirait_uae_einvoice.sales_invoice.on_submit",
		"before_cancel": "emirait_uae_einvoice.sales_invoice.before_cancel",
	},
}

scheduler_events = {
	"cron": {
		# Sends the invoices waiting to be sent, then asks for the status of the ones on their way.
		"*/15 * * * *": ["emirait_uae_einvoice.sales_invoice.process"],
	},
	# E-invoices received by the company's TRN become draft Purchase Invoices.
	"hourly": ["emirait_uae_einvoice.received.import_received"],
}

before_tests = "emirait_uae_einvoice.tests.utils.before_tests"
