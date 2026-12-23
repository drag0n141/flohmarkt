# Flohmarkt

Let visitors book and pay for their own table at a flea market: they pick a free table on the floor plan, pay by PayPal
or bank transfer, and the organizer manages everything in the browser.

![Booking page with a floor plan showing free, reserved and taken tables](docs/screenshots/booking.png)

- **Self-hosted:** one container, SQLite storage, no external database
- **PayPal and bank transfer**, with a GiroCode that fills in the transfer in the banking app
- **Automatic emails** for confirmations, reminders, cancellations and freed tables, all editable
- **Reusable:** archive an event and start the next one with the same plan, prices and texts
- **Works on desktop and phone**

The interface is in German.

## Contents

- [Screenshots](#screenshots)
- [Quick start](#quick-start)
- [Installation](#installation)
- [First setup](#first-setup)
- [Configuration](#configuration)
- [Features](#features)
- [Administration](#administration)
- [Operation](#operation)
- [Development](#development)
- [Technical details](#technical-details)
- [License](#license)

## Screenshots

| Bookings | Booking details |
|---|---|
| ![Booking overview with table counts, filters and open cancellation requests](docs/screenshots/bookings.png) | ![Side panel with a booking and its cancellation request](docs/screenshots/booking-details.png) |
| **Floor plan** | **Prices and deadlines** |
| ![Admin floor plan with the status of every table](docs/screenshots/plan.png) | ![Payment methods and payment deadline](docs/screenshots/pricing.png) |
| **Email texts** | **Events** |
| ![Editor for the bank transfer email with placeholders](docs/screenshots/emails.png) | ![Current event with totals and the archive form](docs/screenshots/events.png) |

On the phone, from choosing a table to the GiroCode and the personal booking link:

<p>
  <img src="docs/screenshots/phone-tables.png" alt="Table list on a phone" width="250">
  <img src="docs/screenshots/phone-transfer.png" alt="Reservation with payment reference and GiroCode on a phone" width="250">
  <img src="docs/screenshots/phone-booking-link.png" alt="Personal booking page on a phone" width="250">
</p>

## Quick start

To try it locally:

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

export SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")
export ADMIN_PASSWORD=demo-password-only SESSION_COOKIE_SECURE=false
python app.py
```

Then open <http://localhost:5000/admin> and follow [First setup](#first-setup). The booking page is at
<http://localhost:5000/>.

## Installation

1. **Create the configuration** and fill in the [required variables](#required):

   ```bash
   cp .env.example .env
   python3 -c "import secrets; print(secrets.token_hex(32))"   # value for SECRET_KEY
   ```

   Set `DB_PATH=/data/flohmarkt.db` so that the database ends up in the volume.

2. **Start the container:**

   ```bash
   docker run -d --name flohmarkt --env-file .env -p 8000:8000 \
     -v flohmarkt_data:/data \
     -v flohmarkt_uploads:/app/static/uploads \
     ghcr.io/drag0n141/flohmarkt:latest
   ```

3. **Put a reverse proxy with HTTPS in front of it.** Admin login and bookings need HTTPS because session cookies are
   marked `Secure`. The proxy must set `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Host`.

### Kubernetes

- Persist `/data` and `/app/static/uploads`, writable for UID 1000.
- With `readOnlyRootFilesystem: true`, also mount an `emptyDir` at `/tmp`.
- Run a single replica. The container runs one process with eight threads.

## First setup

Booking stays closed until tables, prices and a payment deadline exist. In the admin area:

1. **Preise & Fristen:** choose the payment methods (only bank transfer is active at first), set the payment deadline and create a public tariff.
2. **Tische & Lageplan:** add tables, assign the tariff, and optionally upload a plan and place the tables on it.
3. **Bankverbindung:** enter the account for bank transfers.
4. **Seiteninhalt** and **FAQ:** describe the event.
5. **E-Mail-Texte:** check the texts, especially the reply instructions.
6. **Rechtliches:** add privacy notice and imprint. A German template for the privacy notice can be inserted there. Fill in
   the gaps and check it before publishing, it is not legal advice.

## Configuration

Infrastructure settings are environment variables, see [`.env.example`](.env.example). Everything about the event
itself is managed in the admin area and takes effect without a restart.

### Required

| Variable | Description |
|---|---|
| `SECRET_KEY` | Signs sessions and email links, at least 32 characters. Changing it signs everyone out and invalidates all links already sent |
| `ADMIN_PASSWORD` | Password for `/admin`, at least 12 characters. The app does not start with a shorter one. Without it nobody can sign in. Changing it signs every admin out |

### Email and links

| Variable | Default | Description |
|---|---|---|
| `PUBLIC_URL` | – | Public address, e.g. `https://flohmarkt.example.org`, without a path. Enables booking links and the waitlist |
| `SMTP_HOST` | – | Mail server. Empty = no emails are sent, they stay queued |
| `SMTP_PORT` | `587` | Port |
| `SMTP_USER`, `SMTP_PASSWORD` | – | Login, if required |
| `SMTP_FROM` | `SMTP_USER` | Sender address. It should accept replies |
| `SMTP_USE_TLS` | `true` | STARTTLS with certificate verification |

### PayPal

| Variable | Default | Description |
|---|---|---|
| `PAYPAL_CLIENT_ID`, `PAYPAL_CLIENT_SECRET` | – | Credentials of the PayPal REST app |
| `PAYPAL_MODE` | `sandbox` | `sandbox` or `live` |
| `PAYPAL_WEBHOOK_ID` | – | Enables the [webhook](#paypal-webhook) |

### Other

| Variable | Default | Description |
|---|---|---|
| `CURRENCY` | `EUR` | ISO currency code. The GiroCode needs `EUR` |
| `DB_PATH` | `/data/flohmarkt.db` (image) | SQLite file |
| `SESSION_COOKIE_SECURE` | `true` | Set to `false` for local use without HTTPS |
| `FLASK_DEBUG` | `false` | Debug mode for `python app.py` |
| `DISABLE_BACKGROUND_TASKS` | `false` | Stops expiry, reminders and email delivery. For tests and maintenance only |

### PayPal webhook

The browser normally confirms a payment itself. The webhook covers the case where the tab is closed too early.

1. In the PayPal Developer Dashboard, open your app and add a webhook for `<PUBLIC_URL>/webhooks/paypal`.
2. Subscribe to **Payment capture completed**.
3. Copy the webhook ID into `PAYPAL_WEBHOOK_ID`.

## Features

### Booking

- Tables are chosen on the floor plan or in a list with larger buttons.
- **PayPal** holds the table for 10 minutes and books it as soon as the payment succeeds.
- **Bank transfer** holds the table for the configured deadline. Visitors see the account, a payment reference
  (`FLOHMARKT-<table number>`) and a GiroCode. An admin confirms the incoming payment.
- Unpaid reservations expire on their own and free the table.
- Reloading the page brings back the latest booking in the same browser.

### Personal booking link

Confirmations, transfer notices and reminders contain a link that shows the booking on any device. Visitors can
request a cancellation there, but an admin decides. Until then the table stays reserved and payment deadlines continue.

Treat the link like a password. It becomes invalid when the email address of the booking changes
or the event is archived.

### Waitlist

When all tables are held or taken, visitors can leave their email address. Once a table becomes free, everyone on the
list gets an email, and whoever books first gets the table.

- Everyone is notified once per sold-out phase and at most every six hours.
- Every email contains an opt-out link. Entries are also deleted after a paid booking with the same address and when
  the event is archived.
- An entry only becomes active after the visitor confirms it through a link sent by email. Unconfirmed entries are
  deleted after seven days.

### Emails

| Email | Sent |
|---|---|
| **Zahlungsbestätigung** | When a payment is confirmed |
| **Überweisungs-Hinweis** | Right after a booking by bank transfer |
| **Zahlungserinnerung** | Once before the deadline, lead time configurable |
| **Stornierung** | When an admin cancels and chooses to inform the participant |
| **Ablauf der Reservierung** | When a bank-transfer deadline passes without payment |
| **Warteliste** | When a table becomes free again |
| **Warteliste: Bestätigung** | After joining the waitlist, to confirm the address |

The editor lists the placeholders of each email, for example `{{name}}`, `{{tisch}}` or `{{iban}}`. The booking and
opt-out links are added at the end if their placeholder is missing.

## Administration

### Bookings (`/admin`)

- Filter by open payments, payments to check and cancellation requests.
- Click a name or table number to open the details. There you can correct contact data, extend a deadline, move the
  booking to another table, or cancel it.
- Cancelled bookings can be restored from **Verlauf** as long as a table is free.
- Moving a booking keeps price, voucher, deadline and payment reference. A different regular price has to be confirmed.
- Changes update emails that are still waiting. Emails already sent are not repeated.
- **Zahlung prüfen** marks money that arrived for an expired or cancelled booking. The app never refunds
  automatically.

### Participant list

**Teilnehmerliste / PDF** opens a print view, **CSV für Excel** downloads a file. Both contain all active bookings by
table number, the open amount, and empty columns for attendance and notes.

### Prices, vouchers and tables

- Any number of tariffs, public or only with a voucher code, for all or selected tables.
- Every table has one public tariff. A voucher unlocks the tariff assigned to it, for example for members.
- An optional fixed date closes booking and caps all new payment deadlines.
- Price changes only affect new bookings.
- Tables with a booking history can be deactivated but not deleted.

### Archiving an event (`/admin/event`)

Archiving closes the current event and starts the next one with all tables free. Checkboxes decide what is carried
over: floor plan, table positions, page content, FAQ, email texts, vouchers, tariffs, payment deadline and tables.

- Open reservations are cancelled without an email. Paid bookings stay readable in the archive.
- The archive keeps its own copy of plan, prices, texts and totals, and is read-only.
- Deleting an archive permanently removes its bookings and payment records.

## Operation

### Backup

Back up the database and the uploaded floor plans in `static/uploads`. Do not simply copy the live SQLite file. Use
one of these instead:

- `sqlite3 /data/flohmarkt.db ".backup /backup/flohmarkt.db"`
- [Litestream](https://litestream.io/)
- volume snapshots

### Updates

1. Create a backup.
2. Stop the old version before starting the new one, so that both never use the database at the same time.
3. Keep the same `SECRET_KEY`.

Schema changes are applied automatically on start. When updating from a version that still read prices and tables from
the environment, keep `PRICE_STANDARD`, `PRICE_INTERNAL`, `NUM_TABLES` and `SEPA_HOLD_HOURS` set for the first start. They
are imported once and can be removed afterwards. Payment methods are not imported: only bank transfer is active until you
enable PayPal under **Preise & Fristen**.

### Before going live

Test a PayPal sandbox payment, a bank transfer with the GiroCode, and email delivery with the real configuration.

## Development

| Path | Content |
|---|---|
| `app.py` | Entry point: database setup, routes, background thread |
| `flohmarkt/` | Application code |
| `flohmarkt/routes/` | Public, payment and admin endpoints |
| `templates/`, `static/` | Interface |
| `tests/` | Python and Node.js tests |
| `docs/screenshots/` | Images for this README |

Run the tests with:

```bash
pip install -r requirements.txt pytest
npm install --prefix /tmp/ui-test jsdom
NODE_PATH=/tmp/ui-test/node_modules python -m pytest -q
node --test tests/test_frontend.cjs
```

They use temporary databases and mocked PayPal and SMTP calls. Without jsdom, the interface tests are skipped.
`tests/app_modules.py` applies a monkeypatch to every module that uses the patched name.

GitHub Actions runs the tests for every pull request. The image is only published after they pass.

## Technical details

### Bookings and payments

- State changes run in short SQLite write transactions, so two visitors can never get the same table or the last use
  of a voucher.
- PayPal and SMTP calls run outside these transactions.
- PayPal requests use stored idempotency keys. After a timeout, the app asks PayPal for the order state before trying
  again.
- Amount, currency and booking are checked before a payment counts. Browser and webhook can both confirm it, but the
  table is booked only once.

### Email queue

- Emails are stored together with the event that causes them and sent in the background, checked every 30 seconds.
- Failed deliveries are retried after 30 seconds, then with growing delays of up to one hour. The admin area shows
  pending and failed emails.
- A crash at the wrong moment can send an email twice, but never loses it.

### Security

- Signed session cookies with `HttpOnly` and `SameSite=Lax`
- Admin sessions are stored in the database, end after eight hours and are revoked on logout
- Failed admin logins are written to the log with the client address
- CSRF protection and rate limiting. Limits are kept in memory and start over after a restart
- At most five open reservations per browser and email address, and ten reservations per email address and day
- Uploaded floor plans are re-encoded, which removes metadata such as GPS positions
- Tokens of booking and waitlist links are removed from the access log
- The content of sent and cancelled emails is deleted after 90 days
- PayPal webhooks are verified with PayPal before they are processed
- Bookings are only accessible from the browser that created them or through their signed link

## License

[Apache License 2.0](LICENSE)
