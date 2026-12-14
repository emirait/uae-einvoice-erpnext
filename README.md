# UAE E-Invoicing for ERPNext (PINT AE)

A free ERPNext app by [EmiraIT](https://www.emirait.com/e-invoicing/erp/erpnext?utm_source=github&utm_medium=readme&utm_campaign=erpnext-module).
It sends Sales Invoices and credit notes as **UAE e-invoices** in the Peppol **PINT AE** format, exchanged through an
accredited service provider. It shows each e-invoice's status on the invoice and brings the e-invoices you receive
into ERPNext as draft Purchase Invoices.

| | |
|---|---|
| ERPNext | Version 15 and 16, self-hosted or on a bench you manage |
| App | `emirait_uae_einvoice` |
| License | MIT |
| Needs | An EmiraIT API key: **[get one here](https://www.emirait.com/e-invoicing/integration-request?utm_source=github&utm_medium=readme&utm_campaign=api-key)** (a sandbox to test, then a plan to go live) |

## Features

- **Send** submitted Sales Invoices and credit notes: one at a time, from the list (*Actions > Send UAE e-invoices*),
  or automatically on submit.
- **Check** an invoice for free before sending. Missing fields are listed by name.
- **Status** on every invoice: submitted, accepted, or rejected with the reasons. Open the e-invoice PDF or its
  compliance record from the invoice. The status is updated every 15 minutes.
- **Receive** e-invoices addressed to your TRN as draft Purchase Invoices, with the original document attached. They
  are checked every hour, and never submitted for you.
- **Tax mapping:** set the UAE VAT category (zero rated, exempt or out of scope) on an item or a tax template. ERPNext's
  own *Is Exempt* and *Is Zero Rated* ticks are used too.
- **Credit notes** state their UAE reason (cancelled, returned, price changed, tax error, volume discount).

An invoice that was sent cannot be cancelled in ERPNext: issue a credit note instead.

The UAE rules (the Peppol address, emirate codes, tax subtotals, rounding) are applied by the EmiraIT API, so they
stay current without updating this app.

## Install

```bash
bench get-app https://github.com/emirait/uae-einvoice-erpnext
bench --site your-site install-app emirait_uae_einvoice
```

Then, in ERPNext:

1. Open **UAE E-Invoicing Settings**, paste your API key, save, and click **Test connection**.
2. On the **Company**, set the country to United Arab Emirates and the **Tax ID** to its 15-digit TRN. Give it an address
   with a street, a city and an **Emirate** (or State).
3. Back in the settings, click **Register company TRN**.
4. Check your customers: a business customer needs its TRN as **Tax ID** and an address with its emirate.
5. If you sell zero-rated, exempt or out-of-scope supplies, set the **UAE VAT category** on the Item, the Item Tax
   Template or the Sales Taxes and Charges Template. Exempt needs the article of the VAT law that exempts the supply.
6. Open a submitted Sales Invoice and choose **UAE E-Invoice > Send**. On a credit note, first choose its **Credit
   reason (UAE)**: the default is a price change.

Sandbox keys (`eim_test_...`) send nothing real: use them to test. Live keys (`eim_live_...`) send real e-invoices.
The scheduler must be running (`bench --site your-site enable-scheduler`) for automatic sending and status updates.

### Not supported yet

Reverse charge invoices, excise tax, charges entered as an amount in the tax table (add freight as an item instead),
and POS Invoices before they are consolidated into a Sales Invoice.

## Need help?

EmiraIT can install, configure and support the app for you, including adapting it to your customisations:
[talk to us](https://www.emirait.com/e-invoicing/integration-request?utm_source=github&utm_medium=readme&utm_campaign=support)
or write to sales@emirait.com.

## Development

```bash
# ERPNext tests (API mocked)
bench --site test_site set-config allow_tests true
bench --site test_site run-tests --app emirait_uae_einvoice
# The API client alone, without a bench (needs requests)
python -m unittest emirait_uae_einvoice.tests.test_emirait_api
```

API reference: <https://www.emirait.com/e-invoicing/api-integration/docs>. To point the app at another server, set
**API address** under *Advanced* in the settings.

---

ERPNext and Frappe are trademarks of Frappe Technologies Pvt. Ltd. EmiraIT is an independent integrator, not affiliated
with or endorsed by Frappe Technologies.
