#!/usr/bin/env python3
"""Parse a Zomato order email and extract order_id, date_time, and amount.

The order id and amount live in the email *body*; the date/time normally comes
from the email's `Date:` header (Zomato order receipts don't print a timestamp
in the body). To handle every case, `parse_order` accepts any of:

    * a parsed email.message.Message   (best — header date is available)
    * raw RFC822 bytes                  (parsed into a Message)
    * a plain string of the body text   (date_time falls back to None / body)

Example
-------
    from zomato_order_mail_parser import parse_order
    order = parse_order(open("example_mail.txt").read())
    print(order.order_id, order.amount, order.date_time)

Run directly to parse a file:
    python zomato_order_mail_parser.py example_mail.txt
"""

from __future__ import annotations

import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from email.message import Message
from email.utils import parsedate_to_datetime

# "ORDER ID: 8243490642"  (also tolerates "Order id - 8243490642")
ORDER_ID_RE = re.compile(r"order\s*id\s*[:#\-]?\s*([0-9]{6,})", re.IGNORECASE)

# "Total paid - ₹343.08"  -> currency symbol + number. Anchored on "Total paid"
# first, then looser fallbacks so a small format change still parses.
_CURRENCY = r"(₹|Rs\.?|INR)"
_NUMBER = r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)"
AMOUNT_PATTERNS = [
    re.compile(rf"total\s*paid\s*[-–:]?\s*{_CURRENCY}\s*{_NUMBER}", re.IGNORECASE),
    re.compile(rf"grand\s*total\s*[-–:]?\s*{_CURRENCY}\s*{_NUMBER}", re.IGNORECASE),
    re.compile(rf"total\s*[-–:]?\s*{_CURRENCY}\s*{_NUMBER}", re.IGNORECASE),
]

# Optional in-body date, e.g. "Delivered on 18 May 2026, 8:42 PM". Best-effort;
# header date is preferred when a Message is supplied.
BODY_DATE_RE = re.compile(
    r"(?:delivered|ordered|placed)\s*(?:on)?\s*[:\-]?\s*"
    r"(\d{1,2}\s+\w+\s+\d{4}(?:,?\s+\d{1,2}:\d{2}\s*(?:[AP]M)?)?)",
    re.IGNORECASE,
)


@dataclass
class ZomatoOrder:
    order_id: str | None = None
    date_time: datetime | None = None
    amount: Decimal | None = None
    currency: str | None = None
    restaurant: str | None = None  # bonus, when present in the body

    def as_dict(self) -> dict:
        d = asdict(self)
        d["amount"] = str(self.amount) if self.amount is not None else None
        d["date_time"] = self.date_time.isoformat() if self.date_time else None
        return d


def _message_text(msg: Message) -> str:
    """Extract a plain-text view of an email body (prefers text/plain)."""
    if not msg.is_multipart():
        payload = msg.get_payload(decode=True)
        text = _decode(payload, msg) if payload else (msg.get_payload() or "")
        return _strip_html(text) if msg.get_content_type() == "text/html" else text

    plain, html = [], []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        if "attachment" in (part.get("Content-Disposition") or "").lower():
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        text = _decode(payload, part)
        if ctype == "text/plain":
            plain.append(text)
        elif ctype == "text/html":
            html.append(_strip_html(text))
    return "\n".join(plain) if plain else "\n".join(html)


def _decode(payload: bytes, part: Message) -> str:
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    # Common entities relevant to receipts.
    for ent, ch in {"&nbsp;": " ", "&amp;": "&", "&#8377;": "₹", "&rupee;": "₹"}.items():
        text = text.replace(ent, ch)
    return re.sub(r"[ \t]+", " ", text)


def _parse_amount(text: str) -> tuple[Decimal | None, str | None]:
    for pat in AMOUNT_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        try:
            return Decimal(m.group(2).replace(",", "")), m.group(1)
        except InvalidOperation:
            return None, None
    return None, None


def _normalize_currency(raw: str) -> str:
    raw = raw.strip().upper()
    return "INR" if raw in ("₹", "RS", "RS.", "INR") else raw


def _body_datetime(text: str) -> datetime | None:
    m = BODY_DATE_RE.search(text)
    if not m:
        return None
    for fmt in ("%d %B %Y, %I:%M %p", "%d %b %Y, %I:%M %p", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(m.group(1).strip(), fmt)
        except ValueError:
            continue
    return None


def parse_order(source: "str | bytes | Message") -> ZomatoOrder:
    """Parse a Zomato order email into a ZomatoOrder.

    `source` may be a plain body string, raw RFC822 bytes, or an
    email.message.Message. When a Message/bytes is given, date_time is taken
    from the `Date:` header; for a plain string it falls back to an in-body date
    if one exists, otherwise None.
    """
    msg: Message | None = None
    if isinstance(source, Message):
        msg = source
    elif isinstance(source, (bytes, bytearray)):
        import email

        msg = email.message_from_bytes(bytes(source))

    text = _message_text(msg) if msg is not None else str(source)

    order = ZomatoOrder()

    m = ORDER_ID_RE.search(text)
    if m:
        order.order_id = m.group(1)

    amount, currency = _parse_amount(text)
    order.amount = amount
    order.currency = _normalize_currency(currency) if currency else None

    # date_time: header first (most reliable), then in-body fallback.
    if msg is not None and msg.get("Date"):
        try:
            order.date_time = parsedate_to_datetime(msg["Date"])
        except (TypeError, ValueError):
            order.date_time = None
    if order.date_time is None:
        order.date_time = _body_datetime(text)

    # Bonus: restaurant name from "Thank you for ordering from <name>".
    rm = re.search(r"ordering from\s+(.+)", text, re.IGNORECASE)
    if rm:
        order.restaurant = rm.group(1).strip().splitlines()[0].strip()

    return order


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else "example_mail.txt"
    with open(path, "rb") as f:
        raw = f.read()
    # If it looks like a full email (has headers), parse as bytes; else as text.
    looks_like_email = re.match(rb"^[\w-]+:\s", raw) or b"\nDate:" in raw[:4000]
    order = parse_order(raw if looks_like_email else raw.decode("utf-8", "replace"))

    import json

    print(json.dumps(order.as_dict(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
