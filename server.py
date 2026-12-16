#!/usr/bin/env python3
"""ELISHIFA storefront and order service, using only the Python standard library."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import time
from datetime import datetime, timezone
from email.utils import formatdate
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent
def configured_path(variable, fallback):
    value=os.environ.get(variable, "").strip()
    return Path(value).expanduser() if value else fallback

DB_PATH = configured_path("ELISHIFA_DB", ROOT / "elishifa.sqlite3")
UPLOAD_DIR = configured_path("ELISHIFA_UPLOADS", ROOT / "uploads")
MAX_BODY = 8 * 1024 * 1024
MAX_IMAGE = 5 * 1024 * 1024
SESSION_SECONDS = 60 * 60 * 24 * 14
ALLOWED_IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/avif": ".avif"}

def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def slugify(value):
    value = value.casefold().replace("&", " and ").replace("'", "")
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return value or "product"

def image_url(photo_id):
    return f"https://images.unsplash.com/{photo_id}?auto=format&fit=crop&w=900&q=82"

# Image references are category illustrations. Brand names and packaging are not
# represented as exact branded photographs unless the owner uploads those assets.
CATEGORY_DATA = [
    ("beverages", "Beverages & Drinks", "beverages", "Beverage products with pack, flavour and supply options confirmed on enquiry.", "photo-1544145945-f90425340c7e"),
    ("soft-drinks", "Soft Drinks", "beverages", "Soft drink brands and formats; confirm specific packaging and flavours on enquiry.", "photo-1551024709-8f23befc6f87"),
    ("energy-drinks", "Energy Drinks", "beverages", "Energy drink brands and formats; confirm specific packaging and flavours on enquiry.", "photo-1513558161293-cdaf765edfd47"),
    ("fruit-juices", "Fruit Juices", "beverages", "Fruit juice products; confirm format, flavour and availability on enquiry.", "photo-1600271886742-f049cd451bba"),
    ("malt-drinks", "Malt & Non-Alcoholic Malt Drinks", "beverages", "Malt drink products; confirm packaging and availability on enquiry.", "photo-1544145945-f90425340c7e"),
    ("tea-beverages", "Tea Beverages", "beverages", "Tea beverages and styles; confirm specific formats and availability on enquiry.", "photo-1556679343-c7306c1976bc"),
    ("agricultural-products", "Agricultural Products", "agriculture", "Agricultural products with grade, origin and packaging confirmed per quotation.", "photo-1500382017468-9049fed747ef"),
    ("grains-cereals-pulses", "Grains, Cereals & Pulses", "agriculture", "Grains, cereals and pulses. Confirm grade, crop year, source and pack options on enquiry.", "photo-1574323347407-f5e1ad6d020b"),
    ("nuts-seeds", "Nuts & Seeds", "agriculture", "Nuts and seeds. Confirm grade, processing, origin and packaging on enquiry.", "photo-1608797178974-15b35a64ede9"),
    ("spices-herbs", "Spices & Herbs", "agriculture", "Spices and herbs. Confirm grade, form, source and packaging on enquiry.", "photo-1596040033229-a9821ebd058d"),
    ("dried-tropical-fruits", "Dried & Tropical Fruits", "agriculture", "Dried and tropical fruit products. Confirm processing, origin and packaging on enquiry.", "photo-1490474418585-ba9bad8fd0ea"),
    ("vegetable-oils-fats", "Vegetable Oils & Agricultural Fats", "agriculture", "Vegetable oils and agricultural fats. Confirm grade, pack and source on enquiry.", "photo-1474979266404-7eaacbcd87c5"),
    ("agricultural-raw-materials", "Agricultural Raw Materials & Industrial Products", "agriculture", "Industrial agricultural materials. Confirm grade, specification, packaging and minimum order on enquiry.", "photo-1516937941344-00b4e0337589"),
    ("lubricating-oils", "Lubricating Oils", "oils", "Lubricating oil categories with brand, specification, pack and supply confirmed on enquiry.", "photo-1486262715619-67b85e0b08d3"),
    ("engine-oils", "Engine Oils", "oils", "Engine oils. Brand, viscosity grade, approvals and pack sizes must be confirmed on enquiry.", "photo-1635776062127-d379bfcba9f8"),
    ("industrial-lubricants", "Industrial Lubricants", "oils", "Industrial lubricants. Confirm operating specification, grade and packaging on enquiry.", "photo-1581092160562-40aa08e78837"),
    ("hydraulic-oils", "Hydraulic Oils", "oils", "Hydraulic oils. Confirm required viscosity, equipment specification and pack on enquiry.", "photo-1567789884554-0b844b597180"),
    ("transmission-oils", "Transmission Oils", "oils", "Transmission oils. Confirm vehicle or equipment requirements and pack on enquiry.", "photo-1487754180451-c456f719a1fc"),
    ("automotive-lubricants", "Automotive Lubricants", "oils", "Automotive lubricants. Confirm vehicle requirements and product specification on enquiry.", "photo-1486262715619-67b85e0b08d3"),
    ("greases", "Greases", "oils", "Lubricating greases. Confirm thickener, grade and packaging on enquiry.", "photo-1519003722824-194d4455a60c"),
    ("marine-lubricants", "Marine Lubricants", "oils", "Marine lubricants. Confirm engine or equipment specification and pack on enquiry.", "photo-1530053969600-caed2596d242"),
]

BEVERAGE_PRODUCTS = {
    "soft-drinks": ["Coca-Cola", "Pepsi", "Sprite", "Fanta", "7Up", "Mountain Dew", "Dr Pepper", "Root Beer", "A&W", "Schweppes", "Canada Dry", "Mirinda", "Jarritos", "San Pellegrino", "Red Bull Cola"],
    "energy-drinks": ["Red Bull", "Monster Energy", "Rockstar", "Celsius", "Bang Energy", "Prime Energy", "Reign", "NOS Energy", "Lucozade Energy", "Hell Energy"],
    "fruit-juices": ["Tropicana", "Minute Maid", "Ocean Spray", "Del Monte", "Capri-Sun", "Ceres", "Rauch", "Innocent Smoothies", "Welch's", "Sunquick"],
    "malt-drinks": ["Malta Guinness", "Barbican", "Supermalt", "Vitamalz", "Malt Star", "Amstel Malta", "Holsten Malt"],
    "tea-beverages": ["Lipton Ice Tea", "Arizona Iced Tea", "Nestea", "Fuze Tea", "Pure Leaf Tea", "Twinings Tea", "Matcha Tea", "Oolong Tea", "Jasmine Tea", "Thai Milk Tea"],
}
AGRICULTURAL_PRODUCTS = {
    "grains-cereals-pulses": ["Rice", "Maize / Corn", "Soybeans", "Lentils", "Chickpeas", "Mung Beans", "Wheat", "Barley", "Sorghum", "Millet", "Oats", "Kidney Beans", "Black Beans", "Cowpeas", "Split Peas", "Dry Peas"],
    "nuts-seeds": ["Cashew Nuts", "Almonds", "Pistachios", "Sesame Seeds", "Chia Seeds", "Sunflower Seeds", "Pumpkin Seeds", "Flaxseeds", "Macadamia Nuts", "Brazil Nuts", "Walnuts", "Hemp Seeds (where legally permitted)"],
    "spices-herbs": ["Turmeric", "Ginger", "Black Pepper", "Saffron", "Cloves", "Cinnamon", "Cardamom", "Nutmeg", "Star Anise", "Dried Oregano", "Thyme", "Rosemary", "Bay Leaves", "Paprika", "Vanilla Beans", "Garlic Powder", "Onion Powder", "Dried Chilli Peppers"],
    "dried-tropical-fruits": ["Dried Mango", "Dried Pineapple", "Dates", "Dried Apricots", "Raisins", "Dried Cranberries", "Prunes", "Dried Figs", "Dried Bananas", "Dried Papaya", "Dried Coconut", "Freeze-Dried Strawberries", "Freeze-Dried Blueberries", "Mango Puree", "Pineapple Concentrate", "Frozen Berries", "Avocado Pulp"],
    "vegetable-oils-fats": ["Coconut Oil", "Olive Oil", "Sunflower Oil", "Avocado Oil", "Shea Butter", "Palm Kernel Oil", "Soybean Oil", "Sesame Oil", "Peanut Oil", "Flaxseed Oil", "Cocoa Butter", "Cottonseed Oil", "Canola Oil", "Corn Oil"],
    "agricultural-raw-materials": ["Natural Rubber", "Raw Cotton", "Gum Arabic", "Jute Fibre", "Coconut Coir", "Sisal Fibre", "Flax Fibre", "Hemp Fibre (where legally permitted)", "Bamboo Fibre", "Corn Starch", "Tapioca Starch", "Cassava Starch", "Potato Starch", "Rice Starch", "Natural Plant Gums", "Cottonseed Cake", "Soybean Meal", "Animal Feed Ingredients"],
}
OIL_PRODUCTS = {
    "engine-oils": ["Engine Oils"], "industrial-lubricants": ["Industrial Lubricants"], "hydraulic-oils": ["Hydraulic Oils"],
    "transmission-oils": ["Transmission Oils"], "automotive-lubricants": ["Automotive Lubricants"],
    "greases": ["Greases"], "marine-lubricants": ["Marine Lubricants"],
}
ORIGIN_MARKETS = {
    "Rice": "Thailand, Vietnam, India, Pakistan", "Maize / Corn": "USA, Brazil, Argentina, Ukraine", "Soybeans": "Brazil, USA, Argentina",
    "Lentils": "Canada, India, Australia", "Chickpeas": "India, Australia, Turkey", "Mung Beans": "Myanmar, India, China",
    "Arabica Coffee Beans": "Brazil, Colombia, Ethiopia", "Cocoa Beans": "Ghana, Ivory Coast, Ecuador", "Cocoa Powder": "Netherlands, Malaysia, Indonesia",
    "Green Tea": "China, Japan, India", "Black Tea": "Kenya, Sri Lanka, India",
}

def db_connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with db_connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, company TEXT NOT NULL DEFAULT '', country TEXT NOT NULL DEFAULT '',
          email TEXT NOT NULL UNIQUE COLLATE NOCASE, phone TEXT NOT NULL DEFAULT '', password_hash TEXT NOT NULL,
          role TEXT NOT NULL DEFAULT 'customer' CHECK(role IN ('customer','admin')), created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
          token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          expires_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS categories (
          slug TEXT PRIMARY KEY, title TEXT NOT NULL, parent TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
          origin_markets TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS products (
          slug TEXT PRIMARY KEY, name TEXT NOT NULL, brand TEXT NOT NULL DEFAULT '', category TEXT NOT NULL REFERENCES categories(slug),
          description TEXT NOT NULL DEFAULT '', packaging TEXT NOT NULL DEFAULT '', size TEXT NOT NULL DEFAULT '', flavors TEXT NOT NULL DEFAULT '',
          minimum_order TEXT NOT NULL DEFAULT '',
          price_cents INTEGER, currency TEXT NOT NULL DEFAULT 'USD', availability TEXT NOT NULL DEFAULT 'Confirm availability',
          stock INTEGER, origin TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '', image_note TEXT NOT NULL DEFAULT '',
          active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS orders (
          id INTEGER PRIMARY KEY, reference TEXT NOT NULL UNIQUE, user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
          customer_name TEXT NOT NULL, company TEXT NOT NULL DEFAULT '', email TEXT NOT NULL, phone TEXT NOT NULL,
          address TEXT NOT NULL, country TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'received',
          currency TEXT NOT NULL DEFAULT 'USD', total_cents INTEGER, items_json TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS wholesale_inquiries (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, company TEXT NOT NULL DEFAULT '', country TEXT NOT NULL, email TEXT NOT NULL,
          phone TEXT NOT NULL DEFAULT '', product TEXT NOT NULL, quantity TEXT NOT NULL, packaging TEXT NOT NULL DEFAULT '',
          destination TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS contacts (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
          subject TEXT NOT NULL, message TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new', created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS order_user_created ON orders(user_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS product_category ON products(category, active);
        """)
        columns={row[1] for row in db.execute("PRAGMA table_info(products)")}
        if "minimum_order" not in columns:
            db.execute("ALTER TABLE products ADD COLUMN minimum_order TEXT NOT NULL DEFAULT ''")
        for slug, title, parent, description, photo in CATEGORY_DATA:
            db.execute("INSERT OR IGNORE INTO categories(slug,title,parent,description,image_url) VALUES(?,?,?,?,?)",
                       (slug, title, parent, description, image_url(photo)))
        db.execute("DELETE FROM products WHERE category IN (?,?)", ("coffee-beverages", "gear-oils"))
        db.execute("DELETE FROM categories WHERE slug IN (?,?)", ("coffee-beverages", "gear-oils"))
        seed_catalog(db)
    try:
        os.chmod(DB_PATH, 0o600)
        os.chmod(UPLOAD_DIR, 0o700)
    except OSError:
        pass

def seed_catalog(db):
    now = utc_now()
    cat_photos = {slug: photo for slug, _, _, _, photo in CATEGORY_DATA}
    cat_titles = {slug: title for slug, title, *_ in CATEGORY_DATA}
    collections = [(BEVERAGE_PRODUCTS, "beverage"), (AGRICULTURAL_PRODUCTS, "agricultural"), (OIL_PRODUCTS, "oil")]
    for catalog, kind in collections:
        for cat_slug, names in catalog.items():
            for index, name in enumerate(names):
                if db.execute("SELECT 1 FROM products WHERE name=? AND category=?", (name, cat_slug)).fetchone():
                    continue
                slug = slugify(name)
                if db.execute("SELECT 1 FROM products WHERE slug=?", (slug,)).fetchone():
                    slug = f"{slug}-{cat_slug}"
                cat_image = cat_photos[cat_slug]
                # Repeat the category illustration only where no verified item photo exists;
                # its caption explicitly says the pictured package is representative.
                photo = cat_image
                desc = (f"{name} in the {cat_titles[cat_slug]} range. Confirm current grade, specifications, origin, packaging and supply options on enquiry.")
                if "hemp" in name.casefold(): desc += " Availability depends on destination and applicable regulations."
                generic_beverages = {"Root Beer", "Espresso", "Cappuccino", "Café Latte", "Macchiato", "Matcha Tea", "Oolong Tea", "Jasmine Tea", "Thai Milk Tea"}
                brand = name if kind == "beverage" and name not in generic_beverages else ""
                origin = ORIGIN_MARKETS.get(name, "")
                db.execute("""INSERT OR IGNORE INTO products
                  (slug,name,brand,category,description,packaging,size,flavors,minimum_order,price_cents,currency,availability,stock,origin,image_url,image_note,active,created_at)
                  VALUES(?,?,?,?,?,'','','','',NULL,'USD','Confirm availability',NULL,?,?,?,1,?)""",
                  (slug, name, brand, cat_slug, desc, origin, image_url(photo),
                   "Representative category photograph; exact brand packaging is not depicted." if brand else "Representative category photograph.", now))

def password_hash(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
    return "pbkdf2_sha256$310000$%s$%s" % (salt.hex(), digest.hex())

def password_matches(password, stored):
    try:
        kind, rounds, salt_hex, digest_hex = stored.split("$")
        if kind != "pbkdf2_sha256": return False
        test = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(rounds)).hex()
        return hmac.compare_digest(test, digest_hex)
    except (ValueError, TypeError):
        return False

def public_user(row):
    return {"id": row["id"], "name": row["name"], "company": row["company"], "country": row["country"], "email": row["email"], "phone": row["phone"], "role": row["role"]}

def product_json(row):
    item = dict(row)
    if item.get("price_cents") is not None:
        item["price"] = item["price_cents"] / 100
    else:
        item["price"] = None
    item["active"] = bool(item.get("active", 1))
    return item

def clean_text(value, limit=4000, required=False):
    if value is None: value = ""
    value = str(value).strip()
    if len(value) > limit: raise ValueError("One of the submitted fields is too long.")
    if required and not value: raise ValueError("Please complete all required fields.")
    return value

def valid_email(value):
    return bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value or ""))

PAGE_PATHS = {
    "/", "/home", "/about-us", "/beverages", "/agricultural-products", "/lubricating-oils",
    "/wholesale", "/services", "/international-trade", "/contact", "/my-account",
    "/my-account/profile", "/my-account/orders", "/my-account/transactions", "/my-account/documents",
    "/my-account/notifications", "/my-account/settings", "/my-account/support",
    "/cart", "/admin", "/search",
}
PAGE_PATHS.update(f"/beverages/{slug}" for slug in BEVERAGE_PRODUCTS)
PAGE_PATHS.update(f"/agriculture/{slug}" for slug in AGRICULTURAL_PRODUCTS)
PAGE_PATHS.update(f"/lubricating-oils/{slug}" for slug in OIL_PRODUCTS)

class Handler(BaseHTTPRequestHandler):
    server_version = "ElishifaStore/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' https://images.unsplash.com data:; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com data:; script-src 'self'; connect-src 'self'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'")
        super().end_headers()

    def send_json(self, data, status=200, headers=None):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        if headers:
            for key, value in headers.items(): self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def read_json(self):
        if self.headers.get("Content-Type", "").split(";",1)[0].strip().lower() != "application/json":
            raise ValueError("Send requests using JSON.")
        try: size = int(self.headers.get("Content-Length", "0"))
        except ValueError: raise ValueError("Invalid request size.")
        if size <= 0 or size > MAX_BODY: raise ValueError("Request body is missing or too large.")
        try: data = json.loads(self.rfile.read(size).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError): raise ValueError("Invalid JSON request.")
        if not isinstance(data, dict): raise ValueError("Invalid request data.")
        return data

    def session(self):
        cookie = SimpleCookie()
        try: cookie.load(self.headers.get("Cookie", ""))
        except Exception: return None
        if "elishifa_session" not in cookie: return None
        token = cookie["elishifa_session"].value
        digest = hashlib.sha256(token.encode()).hexdigest()
        with db_connect() as db:
            row = db.execute("SELECT users.* FROM sessions JOIN users ON users.id=sessions.user_id WHERE token_hash=? AND expires_at>?", (digest, int(time.time()))).fetchone()
        return row

    def require_user(self, admin=False):
        user = self.session()
        if not user: self.send_json({"error": "Please sign in to continue."}, 401); return None
        if admin and user["role"] != "admin": self.send_json({"error": "Administrator access is required."}, 403); return None
        return user

    def make_session(self, user_id):
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        expires = int(time.time()) + SESSION_SECONDS
        with db_connect() as db:
            db.execute("INSERT INTO sessions(token_hash,user_id,expires_at) VALUES(?,?,?)", (digest, user_id, expires))
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
        return {"Set-Cookie": f"elishifa_session={token}; Path=/; Max-Age={SESSION_SECONDS}; HttpOnly; SameSite=Lax{secure}"}

    def clear_session(self):
        cookie = SimpleCookie()
        try: cookie.load(self.headers.get("Cookie", ""))
        except Exception: pass
        if "elishifa_session" in cookie:
            digest = hashlib.sha256(cookie["elishifa_session"].value.encode()).hexdigest()
            with db_connect() as db: db.execute("DELETE FROM sessions WHERE token_hash=?", (digest,))
        return {"Set-Cookie": "elishifa_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"}

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path != "/": path = path.rstrip("/")
        if path.startswith("/api/"):
            self.api_get(path, parse_qs(parsed.query)); return
        if path.startswith("/uploads/"):
            self.static_upload(path); return
        if path in ("/styles.css", "/app.js", "/favicon.svg", "/placeholder.svg", "/robots.txt"):
            self.static_file(path); return
        if path.startswith("/my-account/"):
            user = self.session()
            if not user or user["role"] != "customer":
                self.send_response(302)
                self.send_header("Location", "/my-account")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
        dynamic_category = False
        if path.count("/")==2 and path.startswith(("/beverages/","/agriculture/","/lubricating-oils/")):
            slug=path.rsplit("/",1)[-1]
            with db_connect() as db: dynamic_category=bool(db.execute("SELECT 1 FROM categories WHERE slug=? AND active=1",(slug,)).fetchone())
        if path in PAGE_PATHS or path.startswith("/products/") or dynamic_category:
            self.static_file("/index.html", cache=False); return
        self.send_json({"error": "Page not found."}, 404)

    def static_file(self, url_path, cache=True):
        file_path = ROOT / url_path.lstrip("/")
        if not file_path.is_file(): self.send_json({"error": "File not found."}, 404); return
        content = file_path.read_bytes()
        mime = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime + ("; charset=utf-8" if mime.startswith(("text/", "application/javascript")) else ""))
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "public, max-age=300" if cache else "no-store")
        self.end_headers(); self.wfile.write(content)

    def static_upload(self, url_path):
        leaf = Path(url_path).name
        file_path = UPLOAD_DIR / leaf
        if not file_path.is_file(): self.send_json({"error": "Image not found."}, 404); return
        content = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(leaf)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers(); self.wfile.write(content)

    def api_get(self, path, query):
        with db_connect() as db:
            if path == "/api/categories":
                rows = db.execute("SELECT * FROM categories WHERE active=1 ORDER BY parent, title").fetchall()
                self.send_json([dict(r) for r in rows]); return
            if path == "/api/products":
                sql = "SELECT p.* FROM products p JOIN categories c ON c.slug=p.category WHERE p.active=1 AND c.active=1"
                args = []
                category = query.get("category", [""])[0]
                if category == "agricultural-products":
                    sql += " AND c.parent='agriculture'"
                elif category:
                    sql += " AND (p.category=? OR c.parent=?)"; args += [category, category]
                if query.get("brand", [""])[0]: sql += " AND p.brand LIKE ?"; args.append("%" + query["brand"][0][:80] + "%")
                if query.get("q", [""])[0]: sql += " AND (p.name LIKE ? OR p.description LIKE ? OR p.brand LIKE ?)"; args += ["%" + query["q"][0][:120] + "%"] * 3
                try:
                    low = int(query.get("min", [""])[0]) if query.get("min", [""])[0] else None
                    high = int(query.get("max", [""])[0]) if query.get("max", [""])[0] else None
                except ValueError: self.send_json({"error": "Invalid price filter."}, 400); return
                if low is not None: sql += " AND p.price_cents IS NOT NULL AND p.price_cents>=?"; args.append(max(0, low))
                if high is not None: sql += " AND p.price_cents IS NOT NULL AND p.price_cents<=?"; args.append(max(0, high))
                sql += " ORDER BY c.title, p.name COLLATE NOCASE LIMIT 500"
                rows = db.execute(sql, args).fetchall()
                self.send_json([product_json(row) for row in rows]); return
            if path.startswith("/api/products/"):
                slug = path.rsplit("/", 1)[-1]
                row = db.execute("SELECT p.* FROM products p JOIN categories c ON c.slug=p.category WHERE p.slug=? AND p.active=1 AND c.active=1", (slug,)).fetchone()
                if not row: self.send_json({"error": "Product not found."}, 404); return
                self.send_json(product_json(row)); return
            if path == "/api/me":
                user = self.session()
                if not user: self.send_json({"user": None}); return
                self.send_json({"user": public_user(user)}); return
            if path == "/api/account/orders":
                user = self.require_user()
                if not user: return
                if user["role"] != "customer":
                    self.send_json({"error": "Customer access is required."}, 403); return
                rows = db.execute("SELECT reference,status,total_cents,currency,items_json,created_at FROM orders WHERE user_id=? ORDER BY created_at DESC", (user["id"],)).fetchall()
                self.send_json([dict(r) for r in rows]); return
            if path.startswith("/api/track/"):
                reference = path.rsplit("/", 1)[-1].upper()
                email = query.get("email", [""])[0].strip()
                row = db.execute("SELECT reference,status,created_at FROM orders WHERE reference=? AND email=? COLLATE NOCASE", (reference, email)).fetchone()
                if not row: self.send_json({"error": "We could not find an order with those details."}, 404); return
                self.send_json(dict(row)); return
            if path == "/api/admin/products":
                if not self.require_user(admin=True): return
                rows = db.execute("SELECT p.*,c.title AS category_title FROM products p LEFT JOIN categories c ON c.slug=p.category ORDER BY p.created_at DESC").fetchall()
                self.send_json([product_json(r) for r in rows]); return
            if path == "/api/admin/categories":
                if not self.require_user(admin=True): return
                self.send_json([dict(r) for r in db.execute("SELECT * FROM categories ORDER BY parent,title")]); return
            if path == "/api/admin/orders":
                if not self.require_user(admin=True): return
                rows = db.execute("SELECT * FROM orders ORDER BY created_at DESC LIMIT 300").fetchall()
                self.send_json([dict(r) for r in rows]); return
            if path == "/api/admin/inquiries":
                if not self.require_user(admin=True): return
                wholesale = [dict(r) for r in db.execute("SELECT * FROM wholesale_inquiries ORDER BY created_at DESC LIMIT 300")]
                contacts = [dict(r) for r in db.execute("SELECT * FROM contacts ORDER BY created_at DESC LIMIT 300")]
                customers = [public_user(r) | {"created_at":r["created_at"]} for r in db.execute("SELECT * FROM users WHERE role='customer' ORDER BY created_at DESC LIMIT 300")]
                self.send_json({"wholesale": wholesale, "contacts": contacts, "customers": customers}); return
        self.send_json({"error": "Endpoint not found."}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        try: data = self.read_json()
        except ValueError as exc: self.send_json({"error": str(exc)}, 400); return
        try:
            if path == "/api/register": self.register(data); return
            if path == "/api/login": self.login(data); return
            if path == "/api/logout": self.send_json({"ok": True}, headers=self.clear_session()); return
            if path == "/api/orders": self.create_order(data); return
            if path == "/api/wholesale": self.create_wholesale(data); return
            if path == "/api/contact": self.create_contact(data); return
            if path == "/api/admin/products": self.create_product(data); return
            if path == "/api/admin/categories": self.create_category(data); return
            if path == "/api/admin/upload": self.upload_image(data); return
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400); return
        except sqlite3.IntegrityError:
            self.send_json({"error": "That email address or product reference already exists."}, 409); return
        self.send_json({"error": "Endpoint not found."}, 404)

    def do_PUT(self):
        path = urlparse(self.path).path
        try: data = self.read_json()
        except ValueError as exc: self.send_json({"error": str(exc)}, 400); return
        parts = path.strip("/").split("/")
        if len(parts) == 5 and parts[:3] == ["api", "admin", "products"] and parts[4] == "image":
            self.update_product_image(parts[3], data); return
        if path.startswith("/api/admin/products/"):
            self.update_product(path.rsplit("/", 1)[-1], data); return
        if path.startswith("/api/admin/orders/"):
            self.update_order(path.rsplit("/", 1)[-1], data); return
        if path.startswith("/api/admin/categories/"):
            self.update_category(path.rsplit("/", 1)[-1], data); return
        if path == "/api/account/profile":
            self.update_customer_profile(data); return
        self.send_json({"error": "Endpoint not found."}, 404)

    def do_DELETE(self):
        path = urlparse(self.path).path
        if path.startswith("/api/admin/products/"):
            user = self.require_user(admin=True)
            if not user: return
            slug = path.rsplit("/", 1)[-1]
            with db_connect() as db: cur = db.execute("UPDATE products SET active=0 WHERE slug=?", (slug,))
            if not cur.rowcount: self.send_json({"error":"Product not found."},404); return
            self.send_json({"ok":True}); return
        if path.startswith("/api/admin/categories/"):
            user = self.require_user(admin=True)
            if not user: return
            slug = path.rsplit("/",1)[-1]
            with db_connect() as db:
                count = db.execute("SELECT COUNT(*) FROM products WHERE category=? AND active=1",(slug,)).fetchone()[0]
                if count: self.send_json({"error":"Move or deactivate products in this category first."},409); return
                cur=db.execute("UPDATE categories SET active=0 WHERE slug=?",(slug,))
            if not cur.rowcount: self.send_json({"error":"Category not found."},404); return
            self.send_json({"ok":True}); return
        self.send_json({"error":"Endpoint not found."},404)

    def register(self, data):
        name = clean_text(data.get("name"), 120, True)
        email = clean_text(data.get("email"), 254, True).lower()
        password = str(data.get("password") or "")
        if not valid_email(email): raise ValueError("Enter a valid email address.")
        if len(password) < 10 or len(password)>256: raise ValueError("Choose a password between 10 and 256 characters.")
        with db_connect() as db:
            cur = db.execute("INSERT INTO users(name,company,country,email,phone,password_hash,created_at) VALUES(?,?,?,?,?,?,?)",
                             (name, clean_text(data.get("company"),160), clean_text(data.get("country"),100), email,
                              clean_text(data.get("phone"),60), password_hash(password), utc_now()))
            user_id = cur.lastrowid
        self.send_json({"ok":True,"user":{"name":name,"email":email,"role":"customer"}},201,self.make_session(user_id))

    def login(self, data):
        email = clean_text(data.get("email"),254,True).lower()
        password = str(data.get("password") or "")
        if len(password)>256:
            self.send_json({"error":"Email or password is incorrect."},401); return
        with db_connect() as db: user=db.execute("SELECT * FROM users WHERE email=? COLLATE NOCASE",(email,)).fetchone()
        if not user or not password_matches(password,user["password_hash"]):
            self.send_json({"error":"Email or password is incorrect."},401); return
        self.send_json({"ok":True,"user":public_user(user)},headers=self.make_session(user["id"]))

    def update_customer_profile(self, data):
        user = self.require_user()
        if not user: return
        if user["role"] != "customer":
            self.send_json({"error": "Customer access is required."}, 403); return
        first_name = clean_text(data.get("first_name"), 60, True)
        last_name = clean_text(data.get("last_name"), 60)
        name = clean_text(" ".join(part for part in (first_name, last_name) if part), 120, True)
        country = clean_text(data.get("country"), 100)
        phone = clean_text(data.get("phone"), 80)
        with db_connect() as db:
            db.execute("UPDATE users SET name=?,country=?,phone=? WHERE id=?", (name, country, phone, user["id"]))
            updated = db.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        self.send_json({"ok": True, "user": public_user(updated)})

    def create_order(self,data):
        customer=clean_text(data.get("customer"),120,True)
        company=clean_text(data.get("company"),160)
        email=clean_text(data.get("email"),254,True).lower()
        phone=clean_text(data.get("phone"),80,True)
        address=clean_text(data.get("address"),500,True)
        country=clean_text(data.get("country"),100,True)
        notes=clean_text(data.get("notes"),3000)
        if not valid_email(email): raise ValueError("Enter a valid email address.")
        lines=data.get("items")
        if not isinstance(lines,list) or not lines or len(lines)>100: raise ValueError("Your cart is empty or has too many line items.")
        user=self.session()
        items=[]; total=0; total_known=True; currencies=set()
        with db_connect() as db:
            for line in lines:
                if not isinstance(line,dict): raise ValueError("Invalid cart item.")
                slug=clean_text(line.get("slug"),160,True)
                try: quantity=int(line.get("quantity",1))
                except (ValueError,TypeError): raise ValueError("Enter a valid quantity.")
                if quantity < 1 or quantity > 10000: raise ValueError("Quantity must be between 1 and 10,000.")
                product=db.execute("SELECT p.* FROM products p JOIN categories c ON c.slug=p.category WHERE p.slug=? AND p.active=1 AND c.active=1",(slug,)).fetchone()
                if not product: raise ValueError("A product in your cart is no longer available.")
                availability_text = (product["availability"] or "").strip().lower()
                if product["stock"] is not None and product["stock"] <= 0:
                    raise ValueError(f"{product['name']} is currently out of stock and cannot be ordered.")
                if any(term in availability_text for term in ("out of stock", "unavailable", "discontinued")):
                    raise ValueError(f"{product['name']} is currently unavailable and cannot be ordered.")
                if product["stock"] is not None and quantity > product["stock"]:
                    raise ValueError(f"Requested quantity for {product['name']} exceeds available stock ({product['stock']}).")
                selected_size=clean_text(line.get("size"),100)
                size_options=[part.strip() for part in product["size"].split(",") if part.strip()]
                if selected_size and size_options and selected_size not in size_options:
                    raise ValueError("A selected product size is no longer available.")
                price=product["price_cents"]
                if price is None: total_known=False
                else: total += price*quantity; currencies.add(product["currency"])
                items.append({"slug":slug,"name":product["name"],"quantity":quantity,"size":selected_size,"packaging":product["packaging"],"unit_price_cents":price,"currency":product["currency"],"image_url":product["image_url"]})
            reference="EL" + secrets.token_hex(5).upper()
            if len(currencies)>1: total_known=False
            total_value=total if total_known else None
            order_currency=next(iter(currencies)) if len(currencies)==1 else "USD"
            db.execute("INSERT INTO orders(reference,user_id,customer_name,company,email,phone,address,country,notes,status,currency,total_cents,items_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,'awaiting_quote',?,?,?,?)",
                       (reference,user["id"] if user and user["role"]=="customer" else None,customer,company,email,phone,address,country,notes,order_currency,total_value,json.dumps(items,ensure_ascii=False),utc_now()))
        self.send_json({"ok":True,"reference":reference,"status":"awaiting_quote","total":None if total_value is None else total_value/100,"currency":order_currency},201)

    def create_wholesale(self,data):
        fields={
          "name":clean_text(data.get("name"),120,True),"company":clean_text(data.get("company"),160),
          "country":clean_text(data.get("country"),100,True),"email":clean_text(data.get("email"),254,True).lower(),
          "phone":clean_text(data.get("phone"),80),"product":clean_text(data.get("product"),1500,True),
          "quantity":clean_text(data.get("quantity"),500,True),"packaging":clean_text(data.get("packaging"),500),
          "destination":clean_text(data.get("destination"),300,True),"notes":clean_text(data.get("notes"),3000)}
        if not valid_email(fields["email"]): raise ValueError("Enter a valid email address.")
        with db_connect() as db:
            cur=db.execute("INSERT INTO wholesale_inquiries(name,company,country,email,phone,product,quantity,packaging,destination,notes,created_at) VALUES(:name,:company,:country,:email,:phone,:product,:quantity,:packaging,:destination,:notes,:created_at)",fields|{"created_at":utc_now()})
        self.send_json({"ok":True,"reference":f"WQ-{cur.lastrowid:06d}"},201)

    def create_contact(self,data):
        fields={"name":clean_text(data.get("name"),120,True),"email":clean_text(data.get("email"),254,True).lower(),
                "phone":clean_text(data.get("phone"),80),"subject":clean_text(data.get("subject"),200,True),"message":clean_text(data.get("message"),5000,True)}
        if not valid_email(fields["email"]): raise ValueError("Enter a valid email address.")
        with db_connect() as db: cur=db.execute("INSERT INTO contacts(name,email,phone,subject,message,created_at) VALUES(:name,:email,:phone,:subject,:message,:created_at)",fields|{"created_at":utc_now()})
        self.send_json({"ok":True,"reference":f"CI-{cur.lastrowid:06d}"},201)

    def create_product(self,data):
        user=self.require_user(admin=True)
        if not user:return
        slug=slugify(clean_text(data.get("slug") or data.get("name"),180,True))
        values=self.product_fields(data)
        with db_connect() as db:
            db.execute("INSERT INTO products(slug,name,brand,category,description,packaging,size,flavors,minimum_order,price_cents,currency,availability,stock,origin,image_url,image_note,active,created_at) VALUES(:slug,:name,:brand,:category,:description,:packaging,:size,:flavors,:minimum_order,:price_cents,:currency,:availability,:stock,:origin,:image_url,:image_note,:active,:created_at)",values|{"slug":slug,"created_at":utc_now()})
        self.send_json({"ok":True,"slug":slug},201)

    def create_category(self,data):
        user=self.require_user(admin=True)
        if not user:return
        title=clean_text(data.get("title"),140,True)
        parent=clean_text(data.get("parent"),50,True)
        if parent not in {"beverages","agriculture","oils"}:raise ValueError("Choose a valid category group.")
        slug=slugify(clean_text(data.get("slug") or title,140,True))
        category_image=clean_text(data.get("image_url"),1000,True)
        if not (category_image.startswith("https://") or category_image.startswith("/uploads/")):
            raise ValueError("Use an HTTPS image URL or upload an image to the store.")
        with db_connect() as db:
            db.execute("INSERT INTO categories(slug,title,parent,description,image_url) VALUES(?,?,?,?,?)",
                       (slug,title,parent,clean_text(data.get("description"),500),category_image))
        self.send_json({"ok":True,"slug":slug},201)

    def product_fields(self,data):
        name=clean_text(data.get("name"),180,True)
        category=clean_text(data.get("category"),120,True)
        try:
            price=None if data.get("price") in (None,"") else round(float(data.get("price"))*100)
            stock=None if data.get("stock") in (None,"") else int(data.get("stock"))
        except (ValueError,TypeError,OverflowError): raise ValueError("Price or stock value is invalid.")
        if price is not None and price < 0: raise ValueError("Price cannot be negative.")
        if stock is not None and stock < 0: raise ValueError("Stock cannot be negative.")
        if data.get("active") not in (None,True,False,"true","false",1,0): raise ValueError("Invalid product availability setting.")
        active=0 if data.get("active") in (False,"false",0) else 1
        image=clean_text(data.get("image_url"),1000,True)
        if not (image.startswith("https://") or image.startswith("/uploads/")):
            raise ValueError("Use an HTTPS image URL or upload an image to the store.")
        return {"name":name,"brand":clean_text(data.get("brand"),120),"category":category,
                "description":clean_text(data.get("description"),3000),"packaging":clean_text(data.get("packaging"),200),
                "size":clean_text(data.get("size"),100),"flavors":clean_text(data.get("flavors"),250),
                "minimum_order":clean_text(data.get("minimum_order"),120),"price_cents":price,
                "currency":clean_text(data.get("currency") or "USD",3).upper(),"availability":clean_text(data.get("availability") or "Confirm availability",100),
                "stock":stock,"origin":clean_text(data.get("origin"),300),"image_url":image,
                "image_note":clean_text(data.get("image_note"),250),"active":active}

    def update_product(self,slug,data):
        user=self.require_user(admin=True)
        if not user:return
        values=self.product_fields(data)
        with db_connect() as db:
            cur=db.execute("UPDATE products SET name=:name,brand=:brand,category=:category,description=:description,packaging=:packaging,size=:size,flavors=:flavors,minimum_order=:minimum_order,price_cents=:price_cents,currency=:currency,availability=:availability,stock=:stock,origin=:origin,image_url=:image_url,image_note=:image_note,active=:active WHERE slug=:slug",values|{"slug":slug})
        if not cur.rowcount:self.send_json({"error":"Product not found."},404);return
        self.send_json({"ok":True})

    def update_product_image(self,slug,data):
        user=self.require_user(admin=True)
        if not user:return
        image=clean_text(data.get("image_url"),1000,True)
        if not (image.startswith("https://") or image.startswith("/uploads/")):
            raise ValueError("Use an HTTPS image URL or upload an image to the store.")
        if "image_note" in data:
            note=clean_text(data.get("image_note"),250)
            with db_connect() as db:cur=db.execute("UPDATE products SET image_url=?,image_note=? WHERE slug=?",(image,note,slug))
        else:
            with db_connect() as db:cur=db.execute("UPDATE products SET image_url=? WHERE slug=?",(image,slug))
        if not cur.rowcount:self.send_json({"error":"Product not found."},404);return
        self.send_json({"ok":True})

    def update_order(self,reference,data):
        user=self.require_user(admin=True)
        if not user:return
        status=clean_text(data.get("status"),30,True)
        allowed={"received","awaiting_quote","confirmed","processing","shipped","completed","cancelled"}
        if status not in allowed:raise ValueError("Choose a valid order status.")
        with db_connect() as db:cur=db.execute("UPDATE orders SET status=? WHERE reference=?",(status,reference))
        if not cur.rowcount:self.send_json({"error":"Order not found."},404);return
        self.send_json({"ok":True})

    def update_category(self,slug,data):
        user=self.require_user(admin=True)
        if not user:return
        title=clean_text(data.get("title"),140,True)
        description=clean_text(data.get("description"),500)
        image=clean_text(data.get("image_url"),1000,True)
        if not (image.startswith("https://") or image.startswith("/uploads/")):
            raise ValueError("Use an HTTPS image URL or upload an image to the store.")
        parent=clean_text(data.get("parent"),50,True)
        if parent not in {"beverages","agriculture","oils"}:raise ValueError("Choose a valid category group.")
        if slug in {"beverages","agriculture","oils"}:parent=slug
        with db_connect() as db:cur=db.execute("UPDATE categories SET title=?,description=?,parent=?,image_url=? WHERE slug=?",(title,description,parent,image,slug))
        if not cur.rowcount:self.send_json({"error":"Category not found."},404);return
        self.send_json({"ok":True})

    def upload_image(self,data):
        user=self.require_user(admin=True)
        if not user:return
        mime=clean_text(data.get("mime"),80)
        if mime not in ALLOWED_IMAGE_TYPES:raise ValueError("Use a JPG, PNG, WEBP or AVIF image.")
        try: content=base64.b64decode(data.get("data", ""),validate=True)
        except (ValueError,TypeError):raise ValueError("The image file could not be read.")
        if not content or len(content)>MAX_IMAGE:raise ValueError("Image must be smaller than 5 MB.")
        signatures={"image/jpeg":content.startswith(b"\xff\xd8\xff"),"image/png":content.startswith(b"\x89PNG\r\n\x1a\n"),
                    "image/webp":len(content)>12 and content.startswith(b"RIFF") and content[8:12]==b"WEBP",
                    "image/avif":len(content)>12 and content[4:8]==b"ftyp" and b"avif" in content[8:20]}
        if not signatures.get(mime,False):raise ValueError("The file content does not match its image type.")
        name=secrets.token_hex(16)+ALLOWED_IMAGE_TYPES[mime]
        (UPLOAD_DIR/name).write_bytes(content)
        self.send_json({"ok":True,"url":"/uploads/"+name},201)

    def do_OPTIONS(self):
        self.send_response(204);self.send_header("Allow","GET, POST, PUT, DELETE, OPTIONS");self.end_headers()

def create_admin(email):
    import getpass
    email=email.strip().lower()
    if not valid_email(email):raise SystemExit("Enter a valid administrator email.")
    password=getpass.getpass("New administrator password (min. 14 characters): ")
    if len(password)<14:raise SystemExit("Password must have at least 14 characters.")
    name=input("Administrator display name: ").strip() or "Administrator"
    init_db()
    with db_connect() as db:
        if db.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():raise SystemExit("An administrator account already exists.")
        db.execute("INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,'admin',?)",(name,email,password_hash(password),utc_now()))
    print("Administrator account created. Sign in at /admin.")

if __name__ == "__main__":
    if len(sys.argv)>1 and sys.argv[1]=="--create-admin":
        if len(sys.argv)!=3:raise SystemExit("Usage: python3 server.py --create-admin admin@example.com")
        create_admin(sys.argv[2]);raise SystemExit(0)
    try:
        init_db()
        host_value=os.environ.get("ELISHIFA_HOST", "").strip()
        host=host_value or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
        port_value=os.environ.get("ELISHIFA_PORT", "").strip() or os.environ.get("PORT", "8000").strip()
        try:
            port=int(port_value)
        except ValueError:
            raise ValueError("PORT or ELISHIFA_PORT must be a number between 1 and 65535.")
        if port < 1 or port > 65535:
            raise ValueError("PORT or ELISHIFA_PORT must be a number between 1 and 65535.")
        server=ThreadingHTTPServer((host,port),Handler)
    except (OSError, sqlite3.Error, ValueError) as exc:
        message=str(exc) if isinstance(exc,ValueError) else "Check the database/upload paths, permissions, host, and port configuration."
        print(f"Setup error: {message}",file=sys.stderr)
        raise SystemExit(1)
    print(f"ELISHIFA storefront listening on {host}:{port}")
    if host == "127.0.0.1":
        print(f"Local address: http://127.0.0.1:{port}/home")
    print("For a public deployment, use the HTTPS URL assigned by the hosting provider.")
    try:server.serve_forever()
    except KeyboardInterrupt:print("\nShutting down.")
    finally:server.server_close()
