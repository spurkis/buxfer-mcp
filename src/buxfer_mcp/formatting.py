"""Formatting helpers shared by the tools: amounts, transfers' accounts, website details and raw JSON."""
import json

# === UTILITY FUNCTIONS ===

def fmt_amount(value):
    """Format a monetary value, tolerating string amounts from the API.

    No currency symbol: the API does not say which currency an account is in.
    """
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)

def signed_amount(txn):
    """Amount as Buxfer's UI shows it: the API sends expenses unsigned, the UI shows them negative."""
    amount = txn.get("amount", 0)
    if txn.get("type") == "expense":
        try:
            return -float(amount)
        except (TypeError, ValueError):
            pass
    return amount

def format_txn_account(txn):
    """Account name, or 'From --> To' for transfers (which have no accountName)."""
    source, target = txn.get("fromAccount"), txn.get("toAccount")
    if source or target:
        return f"{(source or {}).get('name', 'Unknown')} --> {(target or {}).get('name', 'Unknown')}"
    return txn.get("accountName", "Unknown")

def format_detail(detail):
    """Extra lines from the website API: memo, currency, split and attachment flags."""
    lines = ""
    if detail.get("memo"):
        lines += f"\n  Memo: {detail['memo']}"
    if detail.get("currency"):
        lines += f"\n  Currency: {detail['currency']}"
    flags = []
    if detail.get("isSplit"):
        flags.append("split")
    if detail.get("hasAttachment"):
        flags.append("has attachment")
    if flags:
        lines += f"\n  Flags: {', '.join(flags)}"
    return lines

MAX_DISPLAY = 200    # cap on how many transactions to render in one response

RAW_DETAIL_SKIP = {"account", "fromAccount", "toAccount", "accessControl", "requireCaptcha", "__ts"}

def format_raw_transactions(transactions, num_total, truncated=False, details=None, details_note=""):
    """Render transactions exactly as Buxfer returned them, with every field.

    details maps transaction id to its website-API record; when given, it is added
    under a "details" key (minus account objects and page metadata)."""
    shown = transactions[:MAX_DISPLAY]
    if details:
        shown = [
            {**t, "details": {k: v for k, v in details[t.get("id")].items() if k not in RAW_DETAIL_SKIP}}
            if t.get("id") in details else t
            for t in shown
        ]
    out = {
        "numTransactions": num_total,
        "returned": len(shown),
        "matching": len(transactions),
        "scanTruncated": truncated,
    }
    if details_note:
        out["detailsNote"] = details_note.strip()
    out["transactions"] = shown
    return json.dumps(out, indent=2, ensure_ascii=False)
