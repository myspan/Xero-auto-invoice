"""
create_invoice.py — Create a Xero invoice from structured InvoiceParams.
Handles contact resolution (find existing or create new) and invoice submission.
"""

import os
from datetime import date, timedelta

import requests
from dotenv import load_dotenv

from parse_invoice import InvoiceParams, LineItemParam

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), "..", ".env"))

XERO_API_BASE = "https://api.xero.com/api.xro/2.0"


class XeroAPIError(Exception):
    pass


def _xero_headers(access_token: str, tenant_id: str) -> dict:
    return {
        "Authorization": f"Bearer {access_token}",
        "Xero-Tenant-Id": tenant_id,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def _resolve_contact(access_token: str, tenant_id: str, contact_name: str) -> dict:
    """
    Find an existing Xero contact by name, or create a new one.
    Returns the contact dict with at least {'ContactID': ..., 'Name': ...}.
    """
    headers = _xero_headers(access_token, tenant_id)

    # Search for existing contact
    resp = requests.get(
        f"{XERO_API_BASE}/Contacts",
        headers=headers,
        params={"SearchTerm": contact_name, "summaryOnly": "true"}
    )

    if resp.status_code == 200:
        contacts = resp.json().get("Contacts", [])
        # Find an exact or close match
        for contact in contacts:
            if contact.get("Name", "").lower() == contact_name.lower():
                return contact
        if contacts:
            # Return closest match (first result from Xero's search)
            return contacts[0]

    # No match found — create a new contact
    create_resp = requests.post(
        f"{XERO_API_BASE}/Contacts",
        headers=headers,
        json={"Contacts": [{"Name": contact_name}]}
    )

    if create_resp.status_code not in (200, 201):
        raise XeroAPIError(
            f"Failed to create contact '{contact_name}': "
            f"{create_resp.status_code} {create_resp.text}"
        )

    created_contacts = create_resp.json().get("Contacts", [])
    if not created_contacts:
        raise XeroAPIError(f"Contact creation returned empty response for '{contact_name}'")

    return created_contacts[0]


def create_invoice(params: InvoiceParams, access_token: str, tenant_id: str) -> dict:
    """
    Submit a new invoice to Xero.
    Returns a dict with invoice_id, invoice_number, total, status, and url.
    """
    headers = _xero_headers(access_token, tenant_id)

    # Resolve contact
    contact = _resolve_contact(access_token, tenant_id, params.contact_name)
    contact_id = contact.get("ContactID")
    if not contact_id:
        raise XeroAPIError(f"Could not get ContactID for '{params.contact_name}'")

    # Build dates
    today = date.today()
    due_date = today + timedelta(days=params.due_days)

    # Build line items
    line_items = [
        {
            "Description": item.description,
            "Quantity": item.quantity,
            "UnitAmount": item.unit_amount,
            "AccountCode": item.account_code,
        }
        for item in params.line_items
    ]

    # Build invoice payload
    invoice_payload = {
        "Type": "ACCREC",  # Accounts Receivable (money owed to you)
        "Contact": {"ContactID": contact_id},
        "Date": today.strftime("%Y-%m-%d"),
        "DueDate": due_date.strftime("%Y-%m-%d"),
        "LineItems": line_items,
        "CurrencyCode": params.currency_code,
        "Status": params.status,
    }
    if params.reference:
        invoice_payload["Reference"] = params.reference

    def _post_invoice(payload):
        return requests.post(
            f"{XERO_API_BASE}/Invoices",
            headers=headers,
            json={"Invoices": [payload]}
        )

    def _extract_errors(resp):
        try:
            return (
                resp.json().get("Elements", [{}])[0]
                .get("ValidationErrors", [])
            )
        except (ValueError, IndexError, KeyError):
            return []

    resp = _post_invoice(invoice_payload)

    # If currency not subscribed, retry with org's default currency
    if resp.status_code not in (200, 201):
        errors = _extract_errors(resp)
        currency_error = any(
            "not subscribed to currency" in e.get("Message", "")
            for e in errors
        )
        if currency_error:
            invoice_payload.pop("CurrencyCode", None)
            resp = _post_invoice(invoice_payload)

    if resp.status_code not in (200, 201):
        errors = _extract_errors(resp)
        if errors:
            messages = "; ".join(e.get("Message", "") for e in errors)
            raise XeroAPIError(f"Xero validation error: {messages}")
        raise XeroAPIError(f"Xero API error {resp.status_code}: {resp.text}")

    invoices = resp.json().get("Invoices", [])
    if not invoices:
        raise XeroAPIError("Invoice creation returned empty response")

    created = invoices[0]
    invoice_id = created.get("InvoiceID", "")

    return {
        "invoice_id": invoice_id,
        "invoice_number": created.get("InvoiceNumber", "N/A"),
        "contact_name": contact.get("Name", params.contact_name),
        "total": created.get("Total", 0),
        "currency": created.get("CurrencyCode", params.currency_code),
        "status": created.get("Status", params.status),
        "due_date": due_date.strftime("%Y-%m-%d"),
        "url": f"https://go.xero.com/AccountsReceivable/Edit.aspx?InvoiceID={invoice_id}" if invoice_id else None,
    }
