# ELISHIFA FOREIGN TRADE LTD

Multi-page storefront and order inquiry application. It uses Python 3.9+, the Python standard library, SQLite, and plain JavaScript. No packages need to be installed.

## Run locally

From this folder:

```sh
python3 server.py
```

Open <http://127.0.0.1:8000/home> on the same computer. This loopback address is for local use and is not a public website link. SQLite data is created in `elishifa.sqlite3`; uploaded product images are stored in `uploads/`.

The backend reads optional `ELISHIFA_HOST`, `ELISHIFA_PORT`, `PORT`, `ELISHIFA_DB`, and `ELISHIFA_UPLOADS` values from the process environment. `.env.example` lists those names only; the application does not load files containing local environment values. Set deployment values in the hosting platform's environment configuration. A hosting platform's `PORT` is used when `ELISHIFA_PORT` is not set; when `PORT` is present, the server listens on all interfaces unless `ELISHIFA_HOST` overrides it. For local use, the defaults work without additional configuration. Invalid host/port or storage setup prints a short setup error and exits without printing environment values.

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

The included `render.yaml` describes a free Render web service. Render assigns the public HTTPS URL after deployment. Connect a Git repository containing this project to Render, then create the service from the Blueprint. The site uses standard same-origin links, and the server returns the storefront shell for its internal page routes.

The free service uses its local filesystem for SQLite and image uploads; those files are not durable across service replacements. Use a persistent disk and a paid service plan before collecting customer accounts, orders, or uploaded product images.

## Deployment notes

The included HTTP server is intended for local use or a trusted internal preview. For public hosting, place it behind an HTTPS reverse proxy, restrict server access, and arrange regular backups of `elishifa.sqlite3` and `uploads/`. Configure the proxy to set `X-Forwarded-Proto: https` so session cookies use the `Secure` flag. A production deployment should also add operational monitoring, rate limiting, and an email or payment provider if those workflows are required.
