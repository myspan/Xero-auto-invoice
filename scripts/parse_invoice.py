"""
parse_invoice.py — Natural language → structured InvoiceParams via OpenAI tool use.
Supports Chinese, English, and mixed-language input.
"""

import os
import json
from dataclasses import dataclass
from typing import Optional
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), "..", ".env"))


class ParseError(Exception):
    pass


@dataclass
class LineItemParam:
    description: str
    quantity: float
    unit_amount: float
    account_code: str = "200"


@dataclass
class ClarificationItem:
    field: str
    question: str
    options: list[str]  # empty list means free-text answer


@dataclass
class InvoiceParams:
    contact_name: str
    currency_code: str
    line_items: list[LineItemParam]
    due_days: int = 30
    status: str = "DRAFT"
    reference: Optional[str] = None
    clarifications: list[ClarificationItem] = None

    def __post_init__(self):
        if self.clarifications is None:
            self.clarifications = []


# OpenAI function/tool schema
INVOICE_TOOL = {
    "type": "function",
    "function": {
        "name": "create_invoice_params",
        "description": (
            "Extract invoice creation parameters from the user's natural language request. "
            "The input may be in any language including Chinese, English, Japanese, etc. "
            "Infer currency from context clues ($ → USD, AU$/A$ → AUD, ¥ → CNY, £ → GBP). "
            "If currency is ambiguous, default to AUD."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "contact_name": {
                    "type": "string",
                    "description": "The name of the customer/company to invoice (as written by the user)"
                },
                "currency_code": {
                    "type": "string",
                    "description": "ISO 4217 currency code, e.g. USD, AUD, CNY, GBP. Default: AUD"
                },
                "line_items": {
                    "type": "array",
                    "description": "One or more items on the invoice",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "description": {"type": "string"},
                            "quantity":    {"type": "number"},
                            "unit_amount": {"type": "number"},
                            "account_code": {
                                "type": "string",
                                "description": "Xero account code. Use '200' for sales/services (default)."
                            }
                        },
                        "required": ["description", "quantity", "unit_amount", "account_code"]
                    }
                },
                "due_days": {
                    "type": "integer",
                    "description": "Days from today until due. Default 30. Use 0 for immediate."
                },
                "status": {
                    "type": "string",
                    "enum": ["DRAFT", "AUTHORISED"],
                    "description": "DRAFT = saved for review (default). AUTHORISED = ready to send."
                },
                "reference": {
                    "type": ["string", "null"],
                    "description": "Optional PO number or note. null if not specified."
                },
                "clarifications": {
                    "type": "array",
                    "description": (
                        "List of fields that are missing or ambiguous and need user confirmation. "
                        "Include an item here when: (1) contact_name is not mentioned, "
                        "(2) no amount is given, "
                        "(3) currency symbol '$' is used without country context (ambiguous between USD/NZD/AUD/CAD etc.). "
                        "Do NOT include clarifications for fields that have reasonable defaults (due_days, status, account_code)."
                    ),
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "field": {
                                "type": "string",
                                "description": "The field name needing clarification, e.g. 'contact_name', 'currency_code', 'amount'"
                            },
                            "question": {
                                "type": "string",
                                "description": "A short question to ask the user, in the same language they used."
                            },
                            "options": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Selectable options if applicable (e.g. ['USD', 'NZD', 'AUD']). Empty array for free-text."
                            }
                        },
                        "required": ["field", "question", "options"]
                    }
                }
            },
            "required": ["contact_name", "currency_code", "line_items", "due_days", "status", "reference", "clarifications"]
        }
    }
}


def parse_invoice_request(natural_language: str) -> InvoiceParams:
    """
    Parse a natural language invoice request into a structured InvoiceParams object.
    Uses OpenAI tool use with strict schema for reliable extraction.
    """
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise ParseError("OPENAI_API_KEY not set in .env")

    model = os.environ.get("OPENAI_MODEL", "gpt-4o")
    client = OpenAI(api_key=api_key)

    try:
        response = client.chat.completions.create(
            model=model,
            tools=[INVOICE_TOOL],
            tool_choice={"type": "function", "function": {"name": "create_invoice_params"}},
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are an invoice data extraction assistant. "
                        "Extract all invoice details from the user's request and call create_invoice_params. "
                        "Use sensible defaults for minor fields. "
                        "Flag genuinely missing or ambiguous info in 'clarifications' (missing contact, missing amount, ambiguous currency symbol). "
                        "Still fill in best-guess values for all fields so the invoice can be created if the user confirms."
                    )
                },
                {"role": "user", "content": natural_language}
            ]
        )
    except Exception as e:
        raise ParseError(f"OpenAI API error: {e}") from e

    tool_call = response.choices[0].message.tool_calls
    if not tool_call:
        raise ParseError("OpenAI did not return structured invoice data. Please rephrase your request.")

    data = json.loads(tool_call[0].function.arguments)

    if not data.get("contact_name"):
        raise ParseError("Could not identify the customer/company name. Please specify who to invoice.")
    if not data.get("line_items"):
        raise ParseError("Could not identify any line items. Please specify what services or products to invoice.")

    line_items = [
        LineItemParam(
            description=item["description"],
            quantity=float(item.get("quantity", 1)),
            unit_amount=float(item["unit_amount"]),
            account_code=item.get("account_code", "200")
        )
        for item in data["line_items"]
    ]

    clarifications = [
        ClarificationItem(
            field=c["field"],
            question=c["question"],
            options=c.get("options", [])
        )
        for c in data.get("clarifications", [])
    ]

    return InvoiceParams(
        contact_name=data["contact_name"],
        currency_code=data.get("currency_code", "AUD"),
        line_items=line_items,
        due_days=int(data.get("due_days", 30)),
        status=data.get("status", "DRAFT"),
        reference=data.get("reference") or None,
        clarifications=clarifications
    )


if __name__ == "__main__":
    import sys
    test_input = sys.argv[1] if len(sys.argv) > 1 else "给 ABC 公司开一张 $500 的咨询服务发票，付款期限30天"
    result = parse_invoice_request(test_input)
    print(json.dumps({
        "contact_name": result.contact_name,
        "currency_code": result.currency_code,
        "line_items": [vars(li) for li in result.line_items],
        "due_days": result.due_days,
        "status": result.status,
        "reference": result.reference
    }, ensure_ascii=False, indent=2))
