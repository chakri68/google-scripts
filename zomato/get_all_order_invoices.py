#!/usr/bin/env python3
"""Collect Zomato order-invoice PDFs from Gmail and bundle them into one zip.

For every order email in the given date range it pulls the invoice PDF
attachment (the one whose filename starts with the order id), zips them under
`invoices/`, and writes a `summary.csv` at the zip root with one row per order
plus a final total-amount row.

Usage
-----
    export GMAIL_USER="you@gmail.com"
    export GMAIL_APP_PASSWORD="abcd efgh ijkl mnop"
    python get_all_order_invoices.py --start 2026-05-19 --end 2026-06-18 -o zomato_invoices.zip

Dates are YYYY-MM-DD. Auth is an app password over IMAP (see ../README.md).
"""

from __future__ import annotations

import argparse
import csv
import email
import getpass
import imaplib
import io
import os
import re
import sys
import zipfile
from datetime import datetime, timedelta
from decimal import Decimal
from email.message import Message
from pathlib import Path

# Import the sibling parser regardless of the current working directory.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from order_mail_parser import ZomatoOrder, parse_order  # noqa: E402

# ---------------------------------------------------------------------------
# Configuration constants — edit these if Zomato's format or your needs change.
# ---------------------------------------------------------------------------

# --- IMAP / Gmail connection ---
IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
DEFAULT_MAILBOX = "[Gmail]/All Mail"  # All Mail covers archived mail too.

# --- Search filter ---
SENDER = "noreply@zomato.com"
# Free-text terms that must appear in the mail (kept from the original filter).
EXTRA_QUERY_TERMS = "zomato order"
# {start}/{end} are filled with Gmail-format dates (YYYY/MM/DD).
GMAIL_QUERY_TEMPLATE = (
    "from:{sender} has:attachment filename:pdf {terms} after:{start} before:{end}"
)
# Gmail's `before:` is exclusive. With this True, the --end day is INCLUDED by
# searching one day past it. Set False to treat --end as exclusive.
END_DATE_INCLUSIVE = True

# --- Date formats ---
CLI_DATE_FORMAT = "%Y-%m-%d"        # what you type on the command line
GMAIL_DATE_FORMAT = "%Y/%m/%d"      # what Gmail's after:/before: expect
CSV_DATE_FORMAT = "%Y-%m-%d %H:%M"  # how the order date is rendered in the CSV

# --- Invoice attachment matching ---
ATTACHMENT_SUFFIX = ".pdf"
# The invoice PDF's filename starts with this prefix + the parsed order id,
# e.g. prefix "" -> "8243490642*.pdf", prefix "Order_" -> "Order_8243490642*.pdf".
INVOICE_FILENAME_PREFIX = "Order_ID_"
# If the order id can't be parsed (or no name matches) but the mail has exactly
# one PDF attachment, use it anyway.
FALLBACK_TO_SINGLE_PDF = True

# --- Output layout ---
PDF_DIR_IN_ZIP = "invoices"          # folder inside the zip holding the PDFs
CSV_FILENAME = "summary.csv"         # written at the zip root
CSV_COLUMNS = ["Order ID", "Date", "Amount", "Invoice PDF Relative Path"]
TOTAL_ROW_LABEL = "TOTAL"            # placed in the Order ID column of the last row

# ---------------------------------------------------------------------------


def connect(user: str, password: str, mailbox: str) -> imaplib.IMAP4_SSL:
    """Open an authenticated IMAP connection and select a mailbox (read-only)."""
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    try:
        imap.login(user, password)
    except imaplib.IMAP4.error as e:
        detail = e.args[0].decode() if e.args and isinstance(e.args[0], bytes) else str(e)
        sys.exit(
            f"Login failed.\n  Gmail said: {detail}\n"
            "  Check GMAIL_USER (full address, with @) and that GMAIL_APP_PASSWORD "
            "is a valid app password (https://myaccount.google.com/apppasswords)."
        )
    typ, _ = imap.select(f'"{mailbox}"', readonly=True)
    if typ != "OK":
        imap.logout()
        sys.exit(f"Could not open mailbox {mailbox!r}.")
    return imap


def build_query(start: str, end: str) -> str:
    """Turn CLI dates (YYYY-MM-DD) into the Gmail search query."""
    start_dt = datetime.strptime(start, CLI_DATE_FORMAT)
    end_dt = datetime.strptime(end, CLI_DATE_FORMAT)
    if END_DATE_INCLUSIVE:
        end_dt += timedelta(days=1)
    return GMAIL_QUERY_TEMPLATE.format(
        sender=SENDER,
        terms=EXTRA_QUERY_TERMS,
        start=start_dt.strftime(GMAIL_DATE_FORMAT),
        end=end_dt.strftime(GMAIL_DATE_FORMAT),
    )


def search_uids(imap: imaplib.IMAP4_SSL, query: str) -> list[str]:
    """Return message UIDs matching a Gmail search query via X-GM-RAW."""
    raw = query.replace("\\", "\\\\").replace('"', '\\"')
    typ, data = imap.uid("SEARCH", "X-GM-RAW", f'"{raw}"')
    if typ != "OK":
        sys.exit(f"IMAP search failed: {data!r}")
    return [u.decode() for u in (data[0].split() if data and data[0] else [])]


def _safe_name(name: str) -> str:
    name = os.path.basename(name or "invoice.pdf")
    name = re.sub(r"[^\w.\- ]", "_", name).strip()
    return name or "invoice.pdf"


def find_invoice_pdfs(msg: Message, order_id: str | None):
    """Yield (filename, bytes) for invoice PDFs in a message.

    Prefers attachments whose name starts with INVOICE_FILENAME_PREFIX + order_id;
    falls back to a lone PDF attachment when configured.
    """
    pdfs = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        if not filename or not filename.lower().endswith(ATTACHMENT_SUFFIX):
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, (bytes, bytearray)):
            continue
        pdfs.append((filename, bytes(payload)))

    if order_id:
        prefix = (INVOICE_FILENAME_PREFIX + order_id).lower()
        matched = [(f, d) for f, d in pdfs if os.path.basename(f).lower().startswith(prefix)]
        if matched:
            return matched

    if FALLBACK_TO_SINGLE_PDF and len(pdfs) == 1:
        return pdfs
    return []


def build_invoices_zip(imap: imaplib.IMAP4_SSL, uids: list[str], output_path: str) -> tuple[int, Decimal]:
    """Fetch each order mail, extract its invoice PDF, and write the zip.

    Returns (number_of_invoices, total_amount). Writes summary.csv at the root.
    """
    rows: list[list[str]] = []
    total = Decimal("0")
    seen: set[str] = set()

    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for uid in uids:
            typ, data = imap.uid("FETCH", uid, "(RFC822)")
            if typ != "OK" or not data or data[0] is None:
                print(f"  ! skipping UID {uid}: fetch failed", file=sys.stderr)
                continue
            msg = email.message_from_bytes(data[0][1])
            order: ZomatoOrder = parse_order(msg)

            invoices = find_invoice_pdfs(msg, order.order_id)
            if not invoices:
                print(
                    f"  ! UID {uid}: no invoice PDF found "
                    f"(order_id={order.order_id}); skipping",
                    file=sys.stderr,
                )
                continue

            date_str = order.date_time.strftime(CSV_DATE_FORMAT) if order.date_time else ""
            amount_str = f"{order.amount:.2f}" if order.amount is not None else ""
            if order.amount is not None:
                total += order.amount

            for filename, payload in invoices:
                safe = _safe_name(filename)
                arcname = f"{PDF_DIR_IN_ZIP}/{safe}"
                n = 1
                while arcname in seen:
                    stem, dot, ext = safe.partition(".")
                    arcname = f"{PDF_DIR_IN_ZIP}/{stem}_{n}{dot}{ext}"
                    n += 1
                seen.add(arcname)
                zf.writestr(arcname, payload)
                rows.append([order.order_id or "", date_str, amount_str, arcname])
                print(f"  + {arcname}  (order {order.order_id}, ₹{amount_str})")

        # Write the CSV (with trailing total row) at the zip root.
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(CSV_COLUMNS)
        writer.writerows(rows)
        writer.writerow([TOTAL_ROW_LABEL, "", f"{total:.2f}", ""])
        zf.writestr(CSV_FILENAME, buf.getvalue())

    return len(rows), total


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Bundle Zomato order invoice PDFs from Gmail into a zip + summary CSV.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--start", required=True, help="Start date (YYYY-MM-DD), inclusive")
    parser.add_argument("--end", required=True, help="End date (YYYY-MM-DD)")
    parser.add_argument("-o", "--output", default="zomato_invoices.zip", help="Output zip path")
    parser.add_argument("--user", default=os.environ.get("GMAIL_USER"), help="Gmail address (or set GMAIL_USER)")
    parser.add_argument("--mailbox", default=DEFAULT_MAILBOX, help="IMAP mailbox to search")
    args = parser.parse_args()

    user = (args.user or input("Gmail address: ")).strip()
    password = os.environ.get("GMAIL_APP_PASSWORD") or getpass.getpass("App password: ")
    password = password.replace(" ", "").strip()
    if not user or not password:
        sys.exit("A Gmail address and app password are required.")

    query = build_query(args.start, args.end)
    imap = connect(user, password, args.mailbox)
    try:
        print(f"Searching {args.mailbox!r}: {query!r}")
        uids = search_uids(imap, query)
        if not uids:
            print("No matching order emails found. Nothing to do.")
            return
        print(f"Found {len(uids)} matching email(s). Collecting invoices...")
        count, total = build_invoices_zip(imap, uids, args.output)
    finally:
        try:
            imap.close()
        except Exception:
            pass
        imap.logout()

    if count == 0:
        Path(args.output).unlink(missing_ok=True)
        print("No invoice PDFs collected. No zip written.")
        return

    print(
        f"\nDone. {count} invoice(s), total ₹{total:.2f}.\n"
        f"Zip: {os.path.abspath(args.output)} (PDFs in {PDF_DIR_IN_ZIP}/, summary in {CSV_FILENAME})"
    )


if __name__ == "__main__":
    main()
