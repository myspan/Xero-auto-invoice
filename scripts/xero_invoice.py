#!/usr/bin/env python3
"""
xero_invoice.py — CLI entry point for the Xero Invoice skill.

Usage:
  python xero_invoice.py "给 ABC 公司开一张 $500 的咨询服务发票，付款期限30天"
  python xero_invoice.py "Invoice Acme Corp $1200 for web development, due in 14 days"

Exit codes:
  0 = success (invoice created, details in stdout)
  1 = failure (error message in stderr)
"""

import sys
import os
import json

# Ensure the scripts directory is in the path
sys.path.insert(0, os.path.dirname(__file__))

from dotenv import load_dotenv
load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), "..", ".env"))

from parse_invoice import parse_invoice_request, ParseError
from auth import load_token, get_tenant_id, AuthError
from create_invoice import create_invoice, XeroAPIError


def main():
    if len(sys.argv) < 2 or not sys.argv[1].strip():
        print(
            "Usage: python xero_invoice.py \"<invoice description>\"\n"
            "Example: python xero_invoice.py \"给 ABC 公司开一张 $500 的咨询服务发票，付款期限30天\"",
            file=sys.stderr
        )
        sys.exit(1)

    natural_language = " ".join(sys.argv[1:]).strip()

    # Step 1: Parse natural language into structured invoice params
    try:
        params = parse_invoice_request(natural_language)
    except ParseError as e:
        print(f"ParseError: {e}", file=sys.stderr)
        sys.exit(1)

    # Step 1b: If there are clarifications needed, output them and exit with code 2
    if params.clarifications:
        output = {
            "status": "needs_clarification",
            "parsed_so_far": {
                "contact_name": params.contact_name,
                "currency_code": params.currency_code,
                "amount": sum(i.quantity * i.unit_amount for i in params.line_items),
                "due_days": params.due_days,
            },
            "clarifications": [
                {
                    "field": c.field,
                    "question": c.question,
                    "options": c.options,
                }
                for c in params.clarifications
            ],
        }
        print(json.dumps(output, ensure_ascii=False, indent=2))
        sys.exit(2)

    # Step 2: Load Xero authentication
    try:
        token = load_token()
        access_token = token["access_token"]
        tenant_id = get_tenant_id(access_token)
    except AuthError as e:
        print(f"AuthError: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"AuthError: Unexpected auth failure: {e}", file=sys.stderr)
        sys.exit(1)

    # Step 3: Create the invoice in Xero
    try:
        result = create_invoice(params, access_token, tenant_id)
    except XeroAPIError as e:
        print(f"XeroAPIError: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"XeroAPIError: Unexpected error creating invoice: {e}", file=sys.stderr)
        sys.exit(1)

    # Step 4: Print success output
    total_str = f"{result['currency']} {result['total']:,.2f}"
    lines = [
        f"Invoice created successfully!",
        f"  Invoice #:   {result['invoice_number']}",
        f"  Customer:    {result['contact_name']}",
        f"  Total:       {total_str}",
        f"  Status:      {result['status']}",
        f"  Due Date:    {result['due_date']}",
    ]
    if result.get("url"):
        lines.append(f"  View in Xero: {result['url']}")

    print("\n".join(lines))
    sys.exit(0)


if __name__ == "__main__":
    main()
