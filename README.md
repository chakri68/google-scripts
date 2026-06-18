# google-scripts

A small collection of scripts for getting things out of Google services —
mostly Gmail — and into useful local files (zips, CSVs, merged PDFs).

Everything that talks to Gmail authenticates with an **app password over IMAP**
— no OAuth, no `credentials.json`, no browser flow. Pure Python standard
library (Python 3.10+), so there's no `pip install` step.

## Scripts

| Script | What it does |
| ------ | ------------ |
| [`gmail_attachments.py`](#gmail_attachmentspy--download-attachments) | Download all attachments from messages matching a Gmail search query into a zip. |
| [`zomato/get_all_order_invoices.py`](#zomatoget_all_order_invoicespy--zomato-invoice-collector) | Collect Zomato order-invoice PDFs over a date range into a zip + summary CSV. |
| [Merge PDFs with Ghostscript](#merge-pdfs-with-ghostscript) | A one-liner CLI recipe for merging downloaded PDFs (all pages or first-page-only). |

## Gmail auth setup

Needed for the two Gmail scripts.

1. **Enable 2-Step Verification** on your Google account (required for app
   passwords): https://myaccount.google.com/security

2. **Create an app password**: https://myaccount.google.com/apppasswords
   — pick "Mail" (or a custom name), and copy the 16-character password.

3. Provide credentials via environment variables (recommended):

   ```bash
   export GMAIL_USER="you@gmail.com"
   export GMAIL_APP_PASSWORD="abcd efgh ijkl mnop"   # the 16-char app password
   ```

   If unset, the scripts prompt for them (the password is read without echo).

---

## `gmail_attachments.py` — download attachments

Filter your Gmail by a search query, download all attachments from the matching
messages, and bundle them into a single zip file.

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

---

## `zomato/get_all_order_invoices.py` — Zomato invoice collector

Pulls the invoice PDF from every Zomato order email in a date range, bundles
them under `invoices/` in a zip, and writes a `summary.csv` (one row per order,
plus a trailing total-amount row). Order id, amount, and date are parsed from
each email by `zomato/order_mail_parser.py`.

```bash
python zomato/get_all_order_invoices.py \
  --start 2026-05-19 --end 2026-06-18 \
  -o zomato_invoices.zip
```

Options:

| Flag           | Description                                          |
| -------------- | --------------------------------------------------- |
| `--start`      | Start date `YYYY-MM-DD`, inclusive. Req.            |
| `--end`        | End date `YYYY-MM-DD` (inclusive by default). Req.  |
| `-o, --output` | Output zip path (default `zomato_invoices.zip`).    |
| `--user`       | Gmail address (or set `GMAIL_USER`).                |
| `--mailbox`    | IMAP mailbox to search (default `[Gmail]/All Mail`).|

The order email filter (sender `noreply@zomato.com`, search terms, attachment
matching) lives in constants at the top of the script — edit those if Zomato's
format changes.

---

## Merge PDFs with Ghostscript

Once you've unzipped a batch of invoice PDFs, you can merge them into one file
with [Ghostscript](https://www.ghostscript.com/) (`gs`). No extra script — just
a CLI recipe.

**Merge all pages of every PDF** into `all.pdf`:

```bash
gs -dBATCH -dNOPAUSE -q -sDEVICE=pdfwrite \
   -sOutputFile=all.pdf \
   $(ls Order_ID_*.pdf | sort)
```

**Merge only the first page of each PDF** (e.g. invoices where page 1 is the
summary). Ghostscript's `-dFirstPage`/`-dLastPage` apply to the whole input
stream, not per file, so extract page 1 of each first, then merge:

```bash
mkdir -p .firstpages
for f in $(ls Order_ID_*.pdf | sort); do
  gs -dBATCH -dNOPAUSE -q -sDEVICE=pdfwrite \
     -dFirstPage=1 -dLastPage=1 \
     -sOutputFile=".firstpages/$f" "$f"
done
gs -dBATCH -dNOPAUSE -q -sDEVICE=pdfwrite \
   -sOutputFile=all.pdf $(ls .firstpages/Order_ID_*.pdf | sort)
rm -rf .firstpages
```

> `gs` re-renders the pages, which can emit harmless missing-glyph warnings. If
> you have [pdftk](https://www.pdflabs.com/tools/pdftk-the-pdf-toolkit/)
> installed, `pdftk Order_ID_*.pdf cat output all.pdf` does an all-pages merge
> losslessly.

---

## Security note

Never hardcode or commit your app password. Prefer the `GMAIL_APP_PASSWORD`
env var (or the interactive prompt). Generated `*.zip` files are git-ignored.
