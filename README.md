# ELISHIFA FOREIGN TRADE LTD

Multi-page storefront and order inquiry application. It uses Python 3.9+, the Python standard library, SQLite, and plain JavaScript. No packages need to be installed.

## Run locally

From this folder:

```sh
python3 server.py
```

Open <http://127.0.0.1:8000/home> on the same computer. This loopback address is for local use and is not a public website link. SQLite data is created in `elishifa.sqlite3`; uploaded product images are stored in `uploads/`.

The backend reads optional `ELISHIFA_HOST`, `ELISHIFA_PORT`, `PORT`, `ELISHIFA_DB`, and `ELISHIFA_UPLOADS` values from the process environment. For local SMTP testing, copy `.env.example` to `.env` and replace the example values with a verified SMTP mailbox and sender. The server reads supported values from `.env` only when they are not already set in the process environment; host-provided values take precedence. Never commit `.env` or put credentials in frontend files. Configure production values in Render's environment settings. A hosting platform's `PORT` is used when `ELISHIFA_PORT` is not set; when `PORT` is present, the server listens on all interfaces unless `ELISHIFA_HOST` overrides it. For local use, the defaults work without additional configuration. Invalid host/port or storage setup prints a short setup error and exits without printing environment values.

## Create the first administrator

In a second terminal, from this folder:

```sh
python3 server.py --create-admin owner@example.com
```

Choose a unique password with at least 14 characters. Then sign in at <http://127.0.0.1:8000/admin>. Customer account passwords require at least 10 characters and are stored as PBKDF2 hashes.

## Catalog setup

The catalog is prefilled with the names and categories listed in the supplied brief. Prices, stock counts, pack sizes, flavours, and product origins are left unset unless verified by the company. Catalog photos are representative category images and are labelled as such; upload each verified brand or product photo from the admin catalog editor. Product fields can be updated in the dashboard, and changes appear on the public pages.

## Orders and enquiries

Cart checkout records an order request in SQLite and assigns a reference. Where an administrator has entered prices in one currency for every line, the app calculates a total; otherwise it records the order without a total for quotation. It does not collect payment. Customers can track a request using its reference and email, and signed-in customers can view their account order history. Wholesale and contact forms are stored in the database and listed in the admin dashboard.

## Public deployment

The included `render.yaml` defines a Render Free web service. Render assigns the public HTTPS URL after deployment. The site uses same-origin links, and the server returns the storefront shell for its internal page routes. Configure the SMTP settings and `ELISHIFA_PUBLIC_URL` in the Render environment; the Blueprint leaves these values out of source control and prompts for them.

The current Free configuration has no persistent disk. The application stores SQLite data in `elishifa.sqlite3` and uploaded images and videos in `uploads/`, both on the service filesystem by default. Render Free filesystems are temporary, so a restart or redeploy can remove customer records and uploaded media. Do not deploy this configuration to a live service that contains data you need to preserve. Keep a verified backup and arrange approved persistent storage before deploying data-bearing changes; this documentation does not add a paid service or disk. Set all six `ELISHIFA_SMTP_*` values in Render. Registration returns an email configuration or delivery error and creates no account if SMTP rejects the message; check Render service logs for a sanitized SMTP failure class.

## Deployment notes

Render terminates HTTPS and forwards `X-Forwarded-Proto`; session cookies are `HttpOnly`, `SameSite=Lax`, and `Secure` when requests arrive through HTTPS. The backend reads SMTP settings from the process environment; local runs can use the allowlisted `.env` fallback. Configure `ELISHIFA_SMTP_HOST`, `ELISHIFA_SMTP_PORT`, `ELISHIFA_SMTP_USERNAME`, `ELISHIFA_SMTP_PASSWORD`, `ELISHIFA_SMTP_FROM`, and `ELISHIFA_SMTP_SECURITY` (`starttls` or `ssl`) directly in Render. Choose the security mode and port from your email provider's SMTP documentation; the Blueprint does not assume a mode. `ELISHIFA_PUBLIC_URL` must be the public HTTPS site URL for password reset links. Set production secrets in Render's environment settings, not in source files.

Before launch, run a real registration test using a mailbox you control: receive the SMTP code, verify it, confirm expired and reused codes fail, and confirm dashboard data requires a customer session. Test registration once with SMTP unavailable and confirm no account is created. Create the first production administrator from the Render Shell with `python3 server.py --create-admin owner@example.com`; the command prompts for the password. Configure off-platform database backups and test a restore.
