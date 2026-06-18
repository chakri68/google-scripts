# mail-automater

Filter your Gmail by a search query, download all attachments from the matching
messages, and bundle them into a single zip file.

Authenticates with an **app password over IMAP** — no OAuth, no
`credentials.json`, no browser flow. Pure Python standard library.

## Setup

1. **Enable 2-Step Verification** on your Google account (required for app
   passwords): https://myaccount.google.com/security

2. **Create an app password**: https://myaccount.google.com/apppasswords
   — pick "Mail" (or a custom name), and copy the 16-character password.

3. Provide credentials via environment variables (recommended):

   ```bash
   export GMAIL_USER="you@gmail.com"
   export GMAIL_APP_PASSWORD="abcd efgh ijkl mnop"   # the 16-char app password
   ```

   If unset, the script prompts for them (the password is read without echo).

No `pip install` is needed — the script uses only the standard library
(Python 3.10+).

## Usage

```bash
python gmail_attachments.py -q "from:reports@acme.com has:attachment is:unread"
```

```bash
python gmail_attachments.py \
  -q "subject:invoice after:2026/05/01 has:attachment" \
  -o invoices.zip
```

Options:

| Flag              | Description                                            |
| ----------------- | ------------------------------------------------------ |
| `-q, --query`     | Gmail search query (same syntax as the Gmail box). Req.|
| `-o, --output`    | Output zip path (default `attachments.zip`).           |
| `--max-messages`  | Cap on how many matching messages to process.          |
| `--user`          | Gmail address (or set `GMAIL_USER`).                   |
| `--mailbox`       | IMAP mailbox to search (default `[Gmail]/All Mail`).   |

The `--query` uses [Gmail search operators](https://support.google.com/mail/answer/7190)
via Gmail's IMAP `X-GM-RAW` extension:
`from:`, `to:`, `subject:`, `has:attachment`, `filename:pdf`, `after:2026/01/01`,
`before:`, `is:unread`, `label:`, `newer_than:7d`, etc.

Inside the zip, each attachment is stored under a folder named after its message
UID (e.g. `12345/report.pdf`) to avoid name collisions across emails.

## Security note

Never hardcode or commit your app password. Prefer the `GMAIL_APP_PASSWORD`
env var (or the interactive prompt). Generated `*.zip` files are git-ignored.
