#!/usr/bin/env python3
"""Filter Gmail messages by a search query, download all their attachments,
and bundle everything into a single zip file.

Authenticates with an **app password over IMAP** (no OAuth, no credentials.json).
Gmail's IMAP exposes the `X-GM-RAW` extension, so --query uses Gmail's normal
search syntax, the same as the search box in the Gmail web UI:
    https://support.google.com/mail/answer/7190

Usage examples
--------------
    # All unread mail from a sender that has attachments, into out.zip
    python gmail_attachments.py --query "from:reports@acme.com has:attachment is:unread"

    # Invoices from the last month, custom output path
    python gmail_attachments.py -q "subject:invoice after:2026/05/01 has:attachment" -o invoices.zip

Credentials
-----------
Set these env vars (or pass --user / be prompted for the password):
    GMAIL_USER          your full Gmail address
    GMAIL_APP_PASSWORD  a 16-char app password

Create an app password at https://myaccount.google.com/apppasswords
(requires 2-Step Verification to be enabled on the account).
"""

from __future__ import annotations

import argparse
import email
import getpass
import imaplib
import os
import re
import sys
import zipfile
from email.message import Message
from pathlib import Path

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
# All Mail covers archived messages too (excludes Spam/Trash). Override with --mailbox.
DEFAULT_MAILBOX = "[Gmail]/All Mail"


def connect(user: str, password: str, mailbox: str) -> imaplib.IMAP4_SSL:
    """Open an authenticated IMAP connection and select a mailbox (read-only)."""
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    try:
        imap.login(user, password)
    except imaplib.IMAP4.error as e:
        detail = e.args[0].decode() if e.args and isinstance(e.args[0], bytes) else str(e)
        hint = (
            "Check GMAIL_USER and that GMAIL_APP_PASSWORD is a valid app password "
            "(https://myaccount.google.com/apppasswords)."
        )
        if "IMAP" in detail.upper():
            # e.g. "Your account is not enabled for IMAP use."
            hint = (
                "IMAP is not enabled for this account. In Gmail: Settings -> "
                "'Forwarding and POP/IMAP' -> Enable IMAP. On a Workspace domain "
                "(e.g. *.in/company accounts) an admin may have to enable it."
            )
        elif "WebLogin" in detail or "support.google.com/mail/?p" in detail:
            hint = (
                "Google is blocking this sign-in. App passwords require 2-Step "
                "Verification to be ON, and the account/org must allow app passwords. "
                "Workspace admins often disable app passwords entirely."
            )
        sys.exit(f"Login failed.\n  Gmail said: {detail}\n  {hint}")
    # readonly=True so nothing is marked as read just by fetching.
    typ, _ = imap.select(f'"{mailbox}"', readonly=True)
    if typ != "OK":
        imap.logout()
        sys.exit(f"Could not open mailbox {mailbox!r}.")
    return imap


def search_uids(imap: imaplib.IMAP4_SSL, query: str, max_messages: int | None) -> list[bytes]:
    """Return message UIDs matching a Gmail search query via X-GM-RAW."""
    # X-GM-RAW takes the raw Gmail query as a quoted IMAP string.
    raw = query.replace("\\", "\\\\").replace('"', '\\"')
    typ, data = imap.uid("SEARCH", "X-GM-RAW", f'"{raw}"')
    if typ != "OK":
        sys.exit(f"IMAP search failed: {data!r}")
    uids = data[0].split() if data and data[0] else []
    if max_messages:
        uids = uids[:max_messages]
    return uids


def _safe_name(name: str) -> str:
    """Make a filename safe for a zip entry / filesystem."""
    name = os.path.basename(name or "attachment")
    name = re.sub(r"[^\w.\- ]", "_", name).strip()
    return name or "attachment"


def iter_attachments(msg: Message):
    """Yield (filename, bytes) for each attachment in a parsed email message."""
    for part in msg.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        disposition = (part.get("Content-Disposition") or "").lower()
        # Treat anything with a filename or an explicit attachment disposition
        # as an attachment.
        if not filename and "attachment" not in disposition:
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, (bytes, bytearray)):
            continue
        yield _safe_name(filename or "attachment"), bytes(payload)


def build_zip(imap: imaplib.IMAP4_SSL, uids: list[bytes], output_path: str) -> int:
    """Fetch each message, extract attachments, and write them into one zip.

    Returns the number of attachments written. Filenames are prefixed with the
    message UID to avoid collisions across different emails.
    """
    written = 0
    seen: set[str] = set()
    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for uid in uids:
            uid_str = uid.decode()
            typ, data = imap.uid("FETCH", uid_str, "(RFC822)")
            if typ != "OK" or not data or data[0] is None:
                print(f"  ! skipping UID {uid_str}: fetch failed", file=sys.stderr)
                continue
            msg = email.message_from_bytes(data[0][1])
            for filename, payload in iter_attachments(msg):
                arcname = f"{uid_str}/{filename}"
                n = 1
                while arcname in seen:
                    stem, dot, ext = filename.partition(".")
                    arcname = f"{uid_str}/{stem}_{n}{dot}{ext}"
                    n += 1
                seen.add(arcname)
                zf.writestr(arcname, payload)
                written += 1
                print(f"  + {arcname} ({len(payload):,} bytes)")
    return written


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Filter Gmail (via IMAP + app password), collect attachments, and zip them.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "-q",
        "--query",
        required=True,
        help='Gmail search query, e.g. "from:foo@bar.com has:attachment after:2026/01/01"',
    )
    parser.add_argument(
        "-o", "--output", default="attachments.zip", help="Output zip file path"
    )
    parser.add_argument(
        "--max-messages",
        type=int,
        default=None,
        help="Cap on number of matching messages to process",
    )
    parser.add_argument(
        "--user",
        default=os.environ.get("GMAIL_USER"),
        help="Gmail address (or set GMAIL_USER)",
    )
    parser.add_argument(
        "--mailbox", default=DEFAULT_MAILBOX, help="IMAP mailbox to search"
    )
    args = parser.parse_args()

    user = (args.user or input("Gmail address: ")).strip()
    password = os.environ.get("GMAIL_APP_PASSWORD") or getpass.getpass("App password: ")
    # App passwords are shown with spaces ("abcd efgh ..."); Gmail wants them
    # removed. Also strip any stray whitespace/newline from env vars.
    password = password.replace(" ", "").strip()

    if not user or not password:
        sys.exit("A Gmail address and app password are required.")

    # Masked diagnostic: confirms what credentials were actually read in.
    print(
        f"Auth as {user!r} | app-password length after stripping spaces: "
        f"{len(password)} (Gmail app passwords are 16 chars)",
        file=sys.stderr,
    )

    imap = connect(user, password, args.mailbox)
    try:
        print(f"Searching {args.mailbox!r}: {args.query!r}")
        uids = search_uids(imap, args.query, args.max_messages)
        if not uids:
            print("No messages matched the query. Nothing to do.")
            return
        print(f"Found {len(uids)} matching message(s). Collecting attachments...")
        count = build_zip(imap, uids, args.output)
    finally:
        try:
            imap.close()
        except Exception:
            pass
        imap.logout()

    if count == 0:
        Path(args.output).unlink(missing_ok=True)
        print("No attachments found in the matching messages. No zip written.")
        return

    print(f"\nDone. Wrote {count} attachment(s) to {os.path.abspath(args.output)}")


if __name__ == "__main__":
    main()
