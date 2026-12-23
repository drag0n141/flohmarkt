# Flohmarkt – Table Registration

### Teilnehmerliste für vor Ort

Unter **Buchungen → Aktive Buchungen** sowie im **Lageplan** stehen zwei Exporte bereit:

- **Teilnehmerliste / PDF** öffnet eine Druckansicht im A4-Querformat. Über
  **Drucken / als PDF speichern** lässt sie sich ausdrucken oder im Browser als PDF speichern.
- **CSV für Excel** lädt eine UTF-8-Datei mit Semikolon als Trennzeichen und deutschen Dezimalzahlen herunter.

Beide enthalten alle aktiven Buchungen der aktuellen Veranstaltung, unabhängig von Suche
und Filtern, numerisch nach Tischnummer sortiert: Tisch, Name, Zahlungsstatus, offener Betrag
sowie freie Spalten für Anwesenheit und Notizen. Stornierte, abgelaufene und archivierte
Buchungen sind ausgeschlossen. Unklare Zahlungen werden als **Zahlung prüfen** ohne offenen
Betrag ausgegeben. Anwesenheit und Notizen werden auf dem Ausdruck bzw. in der CSV ergänzt;
sie werden nicht in der Anwendung gespeichert. Die Exporte sind nur für angemeldete Admins zugänglich.

A small Flask web app for allocating tables at a flea market: visitors
register, pick a free table (either from a simple grid or an optional
uploaded floor plan with clickable markers), and pay the table fee — either
directly via PayPal (server-side Orders API v2, table booked immediately on
payment) or via bank transfer (SEPA), where the table is held for the configured payment period
until an admin manually confirms the incoming payment. Which of the two
payment methods are actually offered is configurable in the admin area. Unpaid PayPal holds expire automatically after 10 minutes.

Discounted prices for members are handled via voucher codes rather than
automatic detection. An admin area (`/admin`) shows all registrations, lets
you manage the floor plan and voucher codes, confirm SEPA payments, and
edit the wording of the automated emails.

The public-facing UI text is in German (the app targets a German-speaking
flea market); code, comments, and this README are in English since the
repository is public.

## Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt gunicorn

cp .env.example .env
# fill in the values below

python app.py        # dev server → http://localhost:5000
```

For production, run behind a WSGI server (e.g. `gunicorn -w 2 --timeout 120 -b 0.0.0.0:8000 app:app`)
and a reverse proxy with HTTPS — HTTPS is required for live PayPal payments.

## Code layout

`app.py` is the entry point (`app:app`). It initializes the database, registers
the routes and starts the background thread. The application code lives in the
`flohmarkt` package:

| Module | Responsibility |
|---|---|
| `config` | Environment variables and constants |
| `web` | Flask app, CSRF, rate limiting, security headers, session helpers |
| `utils` | Input validation and small helpers |
| `database` | Connections, transactions, schema and migrations |
| `events` | Active event, tariffs, deadlines |
| `bookings` | Table, voucher and payment state changes |
| `paypal` | PayPal API calls |
| `payment_methods` | Offered payment methods |
| `emails` | Templates and outbox |
| `mailer` | SMTP delivery |
| `bank` | Bank account and GiroCode |
| `links` | Signed links for emails |
| `waitlist` | Waitlist entries and notifications |
| `tasks` | Background loop and payment reminders |
| `archive` | Event snapshots and archiving |
| `routes/*` | Public, payment and admin endpoints |

Tests access these modules through `tests/app_modules.py`, which applies a
monkeypatch to every module that uses the patched name.

## Environment variables

| Variable | Description | Default |
|---|---|---|
| `CURRENCY` | ISO currency code for PayPal | `EUR` |
| `PAYMENT_METHODS` | Initial payment methods (`paypal,sepa`, `sepa`, or `paypal`), imported once on first start; afterwards managed in `/admin/pricing` | `paypal,sepa` |
| `PAYPAL_CLIENT_ID` | PayPal REST app Client ID | — |
| `PAYPAL_CLIENT_SECRET` | PayPal REST app Secret | — |
| `PAYPAL_MODE` | `sandbox` or `live` | `sandbox` |
| `PAYPAL_WEBHOOK_ID` | Enables the `/webhooks/paypal` fallback (see below); leave empty to disable | — |
| `DB_PATH` | Path to the SQLite database file | `flohmarkt.db` |
| `ADMIN_PASSWORD` | Password for `/admin` | — |
| `SECRET_KEY` | Required random session secret, at least 32 characters; unsafe values fail startup (generate with `python3 -c "import secrets; print(secrets.token_hex(32))"`) | — |
| `SESSION_COOKIE_SECURE` | Set to `false` to test locally over plain HTTP | `true` |
| `FLASK_DEBUG` | Enable Flask debug mode (only relevant when run via `python app.py`) | `false` |
| `SMTP_HOST` | SMTP server for outgoing emails; leave empty to disable all email sending | — |
| `SMTP_PORT` | SMTP port | `587` |
| `SMTP_USER` / `SMTP_PASSWORD` | SMTP login, if required | — |
| `SMTP_FROM` | Sender address | same as `SMTP_USER` |
| `SMTP_USE_TLS` | Use STARTTLS with certificate verification | `true` |
| `PUBLIC_URL` | Public base URL, e.g. `https://flohmarkt.example.org`; enables personal booking links in emails. Leave empty to disable them | — |
| `DISABLE_BACKGROUND_TASKS` | Disable expiry, reminder scheduling, and outbox processing (tests/maintenance only) | `false` |

`SECRET_KEY` is required at startup; configure `ADMIN_PASSWORD` to enable admin login.
PayPal credentials are needed when PayPal is offered. Configure SMTP before
offering bank transfers so visitors can receive the bank details.

## Which payment methods are offered

Choose PayPal, bank transfer or both under **Preise & Fristen** (`/admin/pricing`).
Changes apply immediately without a restart; at least one method stays enabled.
PayPal can only be enabled when `PAYPAL_CLIENT_ID` and `PAYPAL_CLIENT_SECRET` are set.
Existing reservations keep their payment method and can still be paid after it has
been disabled. The selection is kept when an event is archived.

`PAYMENT_METHODS` is imported once, on the first start with this version, and ignored
afterwards. It can be removed from the deployment after that start.

## Bank transfer (SEPA) as a payment option

At registration, visitors choose between PayPal and bank transfer (if both
are enabled — see above). Bank transfer:
1. Holds the table for the payment deadline configured under **Preise & Fristen** instead of the
   10-minute PayPal hold.
2. Queues an email for background delivery with the bank details, amount, and a payment
   reference (`FLOHMARKT-<table number>`) so incoming transfers can be
   matched — see **Editable emails** below for where those bank details
   (IBAN/BIC/account holder) are configured.
3. Requires an admin to manually confirm the incoming payment in `/admin`
   (button "Zahlungseingang erfassen"). Confirming an active reservation
   books the table and queues a confirmation email. A payment for an expired
   or cancelled reservation is recorded for manual review without taking
   another visitor's table.

If the transfer never arrives, the reservation and table are released
automatically once the stored reservation deadline has passed, same as an expired PayPal
hold.

## Editable emails

Payment confirmations, SEPA notices, payment reminders, cancellations, and expiry notices can be edited in `/admin/emails`, including subject and body, with
placeholders that get substituted at send time:

- **Confirmation** (`{{name}}`, `{{tisch}}`, `{{preis}}`, `{{gutschein}}`)
- **SEPA notice/reminder** (`{{name}}`, `{{tisch}}`, `{{preis}}`, `{{referenz}}`, `{{frist}}`)
- **Cancellation** (`{{name}}`, `{{tisch}}`, `{{preis}}`, `{{grund}}`): sent when an admin
  cancels a booking with "Teilnehmer per E-Mail informieren" checked. The line
  containing `{{grund}}` is dropped when no reason is given.
- **Waitlist** (`{{anzahl}}`, `{{link}}`, `{{abmelden}}`)
- **Expiry** (`{{name}}`, `{{tisch}}`, `{{preis}}`, `{{referenz}}`, `{{frist}}`): sent
  automatically when a bank-transfer reservation expires unpaid. Expired PayPal holds
  and reservations closed by archiving an event do not trigger an email.

Deadlines are stored in UTC and displayed in `Europe/Berlin`, including
daylight-saving time. Email subjects must be a single line.

The bank account is configured once under **Bankverbindung** (`/admin/bank`). After a
transfer booking, visitors see it on the page together with a GiroCode (EPC QR code)
containing recipient, amount and payment reference. Templates access it through
`{{kontoinhaber}}`, `{{iban}}` and `{{bic}}`. Customized templates from earlier versions
may still contain hard-coded bank details; replace them so that both sources match. The
GiroCode requires `CURRENCY=EUR`. Without a configured account no bank details are
shown on the page, so enter it before offering bank transfers. Sensible
defaults are used until something is saved via the admin page.

## Waitlist

When every active table is held or booked, visitors can leave their email address.
This requires `SMTP_HOST` and `PUBLIC_URL`. Once a table becomes free, the background
task emails everyone on the list; whoever books first gets the table. Everyone is
notified once per sold-out phase and at most every six hours, so short PayPal holds
do not cause repeated emails. A message still waiting for delivery is dropped when all
tables are taken again.

Every message contains a signed opt-out link. Entries are deleted on opt-out, after a
paid booking with the same address, by an admin (`/admin/waitlist`), and when the event
is archived. Addresses are not verified by a confirmation email.

## Privacy notice and imprint

Enter both texts under **Rechtliches** (`/admin/legal`). Once a text is saved, the
public pages link to `/datenschutz` or `/impressum`; the booking form also points to
the privacy notice. Texts are plain text with line breaks and are kept when an event
is archived. The application ships no legal texts.

## PayPal webhook (optional but recommended)

Normally the browser confirms payment itself by calling `/api/capture-order`
right after PayPal approval. If the tab closes after the server captured the payment but before the
local booking was committed, the table
would otherwise just expire after 10 minutes despite the money having been
taken. The webhook is a server-to-server safety net for that case.

Setup:
1. In the PayPal Developer Dashboard, open your app → **Webhooks** → **Add Webhook**.
2. URL: `https://<your-domain>/webhooks/paypal`.
3. Subscribe to at least **Payment capture completed**.
4. Copy the generated **Webhook ID** into `PAYPAL_WEBHOOK_ID`.

Every incoming webhook call is verified against PayPal's own
verify-webhook-signature endpoint before anything in it is trusted, and
processing is idempotent — whether a payment gets confirmed via the
browser call, the webhook, or (in rare cases) both, the table is only
booked and the confirmation email queued only once. SMTP delivery is
at-least-once; see the outbox notes below.


## Booking and payment consistency

Reservation, voucher consumption, cancellation, expiry, and payment finalization
use short SQLite `BEGIN IMMEDIATE` transactions with conditional updates.
The table must still belong to the registration before it can be booked or freed.
PayPal and SMTP requests run outside write transactions.

Browser payment requests require both a CSRF token and the signed browser
session that created the registration. Registration IDs alone do not grant access.
The public page supplies the CSRF token through a meta tag; JSON POST requests
send it in `X-CSRFToken` and use `Content-Type: application/json`.
The signature-verified PayPal webhook does not require a browser session or CSRF.

Each registration stores separate PayPal create/capture idempotency keys before
network requests. Existing orders are reused rather than overwritten. Capture
retries first retrieve PayPal's order state to reconcile ambiguous timeouts.
Completed capture IDs, amount, currency, and the order's registration reference
are checked before booking. A late payment is persisted separately from the table
allocation and shown as requiring review in the admin dashboard, including when
the registration is cancelled. `Klärung erledigt` only marks the review complete;
it never issues a refund. Refunds or alternative allocations must be arranged
outside this application.

SEPA reservations still start immediately and last for the configured payment period. This update does not add email verification, CAPTCHA, or additional
reservation limits.

## Email outbox

Messages are rendered and queued transactionally with their booking event.
A unique `(registration_id, kind)` constraint prevents duplicate confirmation
and reminder jobs. Each WSGI worker checks the queue every 30 seconds. A shared
SQLite lease prevents ordinary concurrent delivery by multiple workers; failed
attempts retry with backoff from 30 seconds up to one hour. A crashed worker's
lease becomes available again after five minutes. Reminder flags are set only
after successful SMTP delivery. Pending notices/reminders are cancelled when
no longer relevant. A message already being handed to SMTP cannot be recalled.

SMTP acceptance and the SQLite acknowledgement cannot be one atomic operation.
A crash between those operations can therefore cause a duplicate email; retries
reuse the Message-ID, but recipient servers need not deduplicate it. The admin
page shows pending and failed delivery counts. If `SMTP_HOST` is empty, jobs stay
queued until SMTP is configured; the website does not claim they were delivered.
Editing a template affects newly queued messages, not already rendered jobs.

## Upgrading an existing installation

1. Back up the SQLite database and uploaded floor plan before deployment.
2. Keep the existing strong `SECRET_KEY`; no rotation is needed for this update.
   It must now contain at least 32 characters and must not be an example value.
3. Let active PayPal checkouts finish before switching versions (the normal hold
   lasts 10 minutes). Old registrations have no browser owner binding and cannot
   be claimed using their numeric ID. Existing order mappings still work for
   verified webhooks; pending SEPA registrations can still be handled by admins.
4. Stop the old workers before starting the new version against the database.
   Startup adds the new columns and outbox/payment-receipt tables automatically.
   Concurrent new workers serialize the migration; existing records are retained.
5. Both existing and new SEPA registrations use `FLOHMARKT-<table number>`.
   The reference intentionally remains the same when a table is rebooked.
   Past messages are not reconstructed or resent; previously sent reminder flags
   remain intact. Previously unrecorded payments require manual reconciliation.
6. Keep background tasks enabled and test PayPal sandbox checkout and SMTP
   delivery with the actual deployment configuration before accepting payments.

The Docker command uses `/tmp` for Gunicorn worker temporary files. In Kubernetes,
mount an `emptyDir` volume at `/tmp` and ensure it is writable by appuser (UID 1000).
The mounted volume remains writable with `readOnlyRootFilesystem: true`.
Also mount the database directory and `static/uploads` as writable volumes. Do not use Gunicorn `--preload`:
maintenance threads are started when each worker imports the application.

## Tests

```bash
pip install -r requirements.txt pytest
python -m pytest -q
node --check static/app.js
node --check static/admin_floorplan.js
node --test tests/test_frontend.cjs
```

Tests use temporary SQLite databases and mocked PayPal/SMTP calls; they never
charge money or send email. They cover competing reservations and vouchers,
rollback, late/repeated payments, ownership/CSRF checks, timeout reconciliation,
email retries and concurrent leases, archiving and carry-over options, and
upgrades from the legacy schema.
The Node tests exercise frontend request construction and payment-state changes
with a lightweight DOM stub; they do not test browser rendering or the real
PayPal SDK. Run these commands before merging or publishing an image.
The GitHub workflow runs this suite for every pull request. The image is only
built and published after the tests have passed.


Optional DOM interaction checks use the actual Flask-rendered page with jsdom:

```bash
npm install --prefix /tmp/flohmarkt-ui-test jsdom
NODE_PATH=/tmp/flohmarkt-ui-test/node_modules python -m pytest -q
```

These additional checks cover mobile list selection, plan/list switching,
preserved contact fields after table conflicts, session recovery, payment
errors, and confirmation using current booking details. They do not replace a
visual desktop/mobile check or PayPal sandbox testing.

## Public booking flow

The public page provides a mobile-friendly table list and an optional floor
plan, a price summary, and separate pending, paid, expired, and payment-review
screens. PayPal holds display their actual server deadline and remaining time.
Transfer references can be copied from the reservation summary.

Reloading recovers the latest booking for the current event and the same browser
session. It does not recover a session after cookies have been cleared or in a
different browser. Contact details are not stored in localStorage. A repeated
submission for an already-held table owned by that browser returns the existing
booking without consuming another voucher or queuing another email.

`GET /api/booking` returns the session-owned summary. The CSRF-protected
`POST /api/booking/check` can reconcile an existing PayPal order using its server
status; it never creates an order or captures a payment. Both summary responses
use `Cache-Control: no-store`. Actual capture remains tied to PayPal approval.

### Personal booking link

With `PUBLIC_URL` set, confirmations, transfer notices and reminders contain a signed
link to `/buchung/<token>`. It works on any device and shows the booking status.
Use `{{link}}` in a template to place it; otherwise it is appended to the text.
Treat it like a password: anyone who has the link can see the booking summary. Links
become invalid when the booking's email address or `SECRET_KEY` changes.

Visitors can request a cancellation there but never cancel themselves. The table
stays reserved and payment deadlines keep running until an admin cancels the booking
or declines the request in the booking details.

## Admin booking management

Open `/admin` and click a participant name, table number or **Details** to open the side panel. On mobile it fills the screen; the overview keeps its filters and scroll position. The full edit page remains available without JavaScript. The edit page
provides three separate forms:

- **Buchungsdaten:** correct the name, email address and phone number, including
  historical registrations. Price, payment method and voucher are not editable.
- **Reservierungsfrist verlängern:** add 1–720 whole hours to the current deadline
  of an active, unpaid reservation. Repeated extensions build on the last deadline;
  the creation date is preserved. Paid, cancelled and expired reservations cannot
  be extended or resurrected. The default hold lengths remain unchanged.
- **Tisch wechseln:** move an active pending or paid booking to a currently free
  table. The move and release of the old table are atomic. Payment records, price,
  voucher and deadline stay attached to the same registration. Concurrent requests
  for the same target table cannot both succeed.

The existing `FLOHMARKT-<table number>` bank-transfer reference is preserved during
a move because it may already have been communicated or used for a transfer.
The edit page shows the current table and the original payment reference separately.
New registrations continue to receive their original table-only reference.

Saving an edit re-renders active, unsent emails with the current templates and
updated booking details, including the recipient. Already sent or cancelled emails
are not modified or resent, and no extra change-notification email is created.
Admins must inform participants separately when needed. While an email job is
leased to a worker, edits are refused until that job finishes or is recovered.
Stale editor forms cannot overwrite a newer admin edit.

Expiry, payment finalization and reminder scheduling all use the individual
extended deadline. Extending a deadline beyond the reminder window removes an
unsent reminder so it can be queued at the new deadline; an already sent reminder
is not sent a second time. Existing PayPal orders are reused. For an unresolved
order creation, automatic retries stop after five hours and require manual review,
since an extended hold can outlive PayPal's idempotency retention window.

Startup adds nullable `expires_at` and `create_attempted_at` fields plus an
`edit_version` counter. Existing reservations keep their derived deadlines until
an admin explicitly extends one. Back up the database before upgrading and stop
old workers before starting the new version, so every worker uses the same
individual-deadline logic.

## Archiving an event and starting the next one

Open `/admin/event` (**Archiv** in the admin navigation) to close the current
flea market and start the next one. Registrations always belong to exactly one
event; only the active event is shown on `/admin` and can be edited.

Archiving does the following in a single transaction:

1. Pending, unpaid reservations are cancelled and their vouchers released, so no
   reminder is sent for an event that is over. Unsent emails of that event are
   cancelled. Paid bookings keep their status and stay readable in the archive.
2. The event is stored with a snapshot of the content it ran with: public title
   and info text, FAQ entries, floor plan file name, table positions, and totals
   (registrations, paid bookings, revenue). The archive therefore stays readable
   after the next event replaces all of it.
3. All tables become free again, and a new active event is created.

A checkbox per item decides what is carried over into the new event; everything
without a checkmark is reset:

- **Lageplan** – the uploaded plan image
- **Anordnung der Tische** – the `pos_x`/`pos_y` markers on the plan
- **Seiteninhalt** – public page title and info text
- **FAQ** – all question/answer pairs
- **E-Mail-Texte** – the customized email templates
- **Gutscheincodes** – the codes stay, their redemption counters start at zero
  (unchecked by default, since codes are usually event-specific)

Plan and positions are independent on purpose: a new plan image can reuse the
existing table arrangement, and the existing plan can be reused with the tables
placed differently. Registrations and table assignments are never carried over.

The archive keeps its own copy of the plan image as
`static/uploads/floorplan-event<id>.<ext>`, so uploading a new plan for the next
event cannot overwrite the archived one. Include `static/uploads` in backups.

`/admin/event/<id>` shows an archived event with its plan, table arrangement,
registrations and FAQ. Archived registrations are read-only: editing, releasing
a table and confirming a bank transfer are refused, and releasing an archived
booking can never free a table that now belongs to the new event. Deleting an
archive is possible from `/admin/event` and permanently removes that event's
registrations, email records, payment receipts and archived plan image.

Startup adds an `events` table and a nullable `registrations.event_id` column.
Existing databases receive one active event retroactively, dated to the oldest
registration, and all existing registrations are assigned to it, so nothing
disappears behind the archive filter after an upgrade.


## Event prices, deadlines and table inventory

Configure business settings in the admin portal without restarting the container:

- **Preise & Fristen** (`/admin/pricing`): any number of named tariffs, prices in
  the configured currency, public or code-only access, active/inactive, and scope
  covering all tables (including future additions) or selected tables. Each table
  has one public tariff; a voucher unlocks its assigned code tariff. Prices must
  be between 0.01 and 99,999.99, with at most two decimal places.
- **Gutscheine**: assign a code tariff when creating individual or bulk codes.
  Restricted tariffs are validated for the selected table on both preview and
  reservation. Fixed/percentage discount rules are not part of this version.
- **Preise & Fristen**: bank-transfer duration in hours or days, optionally capped
  by a fixed deadline in Europe/Berlin time. The cap also closes new bookings and
  caps PayPal's ten-minute hold. Existing bookings keep their stored deadlines;
  individual extensions remain available.
- **Tische & Lageplan**: add individual tables or ranges of up to 1,000, assign
  public tariffs, change unused numbers, deactivate free tables, and remove
  tables that have no booking history. Plan placement remains in the same page.
  Counts are derived from the database; restarts never recreate deleted tables.

A fresh installation starts without `PRICE`, `PRICE_STANDARD`, `PRICE_INTERNAL`,
`SEPA_HOLD_HOURS` or `NUM_TABLES`. Public booking stays unavailable until a payment
period and at least one active table are configured, and all active tables have
valid public tariffs. Infrastructure settings such as `SECRET_KEY`, SMTP and
PayPal credentials remain environment variables.

### Upgrading an existing installation

On the first start after upgrading, an atomic, idempotent migration imports the
existing environment values and table inventory into event configuration. Leave
legacy environment values in place for this first start to preserve customized
prices and deadlines; remove them after successful migration. If an existing
installation has no legacy environment values, the former application defaults
are used (standard 15.00, internal equal to standard, 48 hours), while existing
tables are preserved. A new installation with legacy environment values is also
supported. Once migrated, all subsequent starts ignore these environment values,
even when they remain in the deployment or contain invalid values.

The migration freezes existing prices and derived deadlines. New bookings store
tariff name and exact amounts in cents as well as the existing payment amount.
Price changes between selection and submission require the visitor to review the
new price. Moving an existing booking to a differently priced table requires an
explicit confirmation to retain its agreed price; it does not charge or refund
a difference automatically.

When archiving and starting a new event, independently choose whether to copy
**tariffs**, **payment duration**, and **table inventory**, alongside the existing
content and plan options. A fixed cutoff is never copied. Table identities and
pricing records are separate per event, so later renumbering cannot change old
bookings. Copied vouchers are disabled if their tariff was not copied. Archives
retain a snapshot of prices, deadlines and the complete table inventory.
