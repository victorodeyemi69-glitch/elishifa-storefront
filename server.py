#!/usr/bin/env python3
"""ELISHIFA storefront and order service, using only the Python standard library."""
from __future__ import annotations

import base64
import html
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
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent

def load_local_environment():
    """Load documented local settings without overriding the host environment."""
    path = ROOT / ".env"
    if not path.is_file():
        return
    allowed = {"RESEND_API_KEY", "RESEND_FROM_EMAIL", "ELISHIFA_PUBLIC_URL", "ELISHIFA_HOST",
               "ELISHIFA_PORT", "ELISHIFA_DB", "ELISHIFA_UPLOADS", "PORT"}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        item = line.strip()
        if not item or item.startswith("#") or "=" not in item:
            continue
        key, value = item.split("=", 1)
        key, value = key.strip(), value.strip()
        if key not in allowed or key in os.environ:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ[key] = value

load_local_environment()

def configured_path(variable, fallback):
    value=os.environ.get(variable, "").strip()
    return Path(value).expanduser() if value else fallback

DB_PATH = configured_path("ELISHIFA_DB", ROOT / "elishifa.sqlite3")
UPLOAD_DIR = configured_path("ELISHIFA_UPLOADS", ROOT / "uploads")
MAX_BODY = 8 * 1024 * 1024
MAX_IMAGE = 5 * 1024 * 1024
MAX_AVATAR = 2 * 1024 * 1024
SESSION_SECONDS = 60 * 60 * 24 * 14
VERIFY_SECONDS = 60 * 10
OTP_HASH_ROUNDS = 300_000
RESET_SECONDS = 60 * 30
VERIFY_MAX_ATTEMPTS = 5
VERIFY_RESEND_SECONDS = 60
VERIFY_MAX_EMAILS = 5
EMAIL_API_TIMEOUT_SECONDS = 20
RESEND_ERROR_BODY_LIMIT = 16 * 1024
RESEND_API_URL = "https://api.resend.com/emails"
ALLOWED_IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/avif": ".avif"}
REMOVED_CATEGORY_SLUGS = ("malt-drinks", "greases", "automotive-lubricants", "dried-tropical-fruits")
REGISTRATION_COUNTRY_CODES = frozenset("""AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS XK YE YT ZA ZM ZW""".split())
REGISTRATION_PHONE_CODES = frozenset("""1 7 20 27 30 31 32 33 34 36 39 40 41 43 44 45 46 47 48 49 51 52 53 54 55 56 57 58 60 61 62 63 64 65 66 81 82 84 86 90 91 92 93 94 95 98 211 212 213 216 218 220 221 222 223 224 225 226 227 228 229 230 231 232 233 234 235 236 237 238 239 240 241 242 243 244 245 246 248 249 250 251 252 253 254 255 256 257 258 260 261 262 263 264 265 266 267 268 269 290 291 297 298 299 350 351 352 353 354 355 356 357 358 359 370 371 372 373 374 375 376 377 378 379 380 381 382 383 385 386 387 389 420 421 423 500 501 502 503 504 505 506 507 508 509 590 591 592 593 594 595 596 597 598 599 670 672 673 674 675 676 677 678 679 680 681 682 683 685 686 687 688 689 690 691 692 850 852 853 855 856 880 886 960 961 962 963 964 965 966 967 968 970 971 972 973 974 975 976 977 992 993 994 995 996 998""".split())

class EmailConfigurationError(Exception):
    pass

class EmailDeliveryError(Exception):
    pass

class RateLimitError(Exception):
    pass

def email_settings():
    api_key = os.environ.get("RESEND_API_KEY", "").strip()
    sender = os.environ.get("RESEND_FROM_EMAIL", "").strip()
    required = {"RESEND_API_KEY": api_key, "RESEND_FROM_EMAIL": sender}
    missing = [name for name, value in required.items() if not value]
    if missing:
        sys.stderr.write("Resend configuration is missing: " + ", ".join(missing) + ".\n")
        raise EmailConfigurationError("Email delivery is not configured. Set RESEND_API_KEY and RESEND_FROM_EMAIL in the hosting environment.")
    if any(ord(char) < 32 or ord(char) == 127 for char in api_key):
        sys.stderr.write("Resend configuration has an invalid RESEND_API_KEY value.\n")
        raise EmailConfigurationError("RESEND_API_KEY is not configured correctly.")
    if not valid_email(sender):
        sys.stderr.write("Resend configuration has an invalid RESEND_FROM_EMAIL address.\n")
        raise EmailConfigurationError("RESEND_FROM_EMAIL must be a valid sender email address.")
    return {"api_key": api_key, "sender": sender}

class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Keep the bearer token bound to the configured Resend API endpoint."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def log_email_api_failure(error, status=None):
    status_text = f", HTTP status {status}" if isinstance(status, int) else ""
    sys.stderr.write(f"Resend email request failed ({type(error).__name__}{status_text}).\n")

def sanitize_resend_error_field(value, api_key):
    if value is None or isinstance(value, (dict, list)) or not isinstance(value, (str, int, float, bool)):
        return ""
    value = str(value)
    value = "".join(char if unicodedata.category(char) not in {"Cc", "Cf"} else " " for char in value)
    value = " ".join(value.split())
    if api_key:
        value = value.replace(api_key, "[redacted]")
    value = re.sub(r"(?i)\bbearer\s+[^\s,;]+", "Bearer [redacted]", value)
    value = re.sub(r"(?i)[^\s@]+@[^\s@]+\.[^\s@]+", "[redacted email]", value)
    return value[:300]

def resend_http_error_details(error, api_key):
    try:
        body = error.read(RESEND_ERROR_BODY_LIMIT)
    except Exception:
        return {}, "unable to read error body"
    if not body:
        return {}, "empty body"
    if len(body) >= RESEND_ERROR_BODY_LIMIT:
        return {}, "response body too large or truncated"
    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception:
        return {}, "invalid JSON"
    if not isinstance(payload, dict):
        return {}, "unexpected response structure"

    nested_error = payload.get("error")
    sources = ([nested_error] if isinstance(nested_error, dict) else []) + [payload]
    field_names = {
        "name": ("name",),
        "message": ("message",),
        "type": ("type",),
        "code": ("code",),
        "statusCode": ("statusCode", "status_code"),
    }
    details = {}
    for field, aliases in field_names.items():
        for source in sources:
            for alias in aliases:
                value = sanitize_resend_error_field(source.get(alias), api_key)
                if value:
                    details[field] = value
                    break
            if field in details:
                break

    if not details:
        return {}, "unexpected response structure"
    missing = [field for field in ("name", "message") if field not in details]
    diagnostic = "missing fields: " + ", ".join(missing) if missing else "parsed"
    return details, diagnostic

def log_resend_http_error(error, api_key):
    try:
        details, diagnostic = resend_http_error_details(error, api_key)
    finally:
        try:
            error.close()
        except Exception:
            pass
    safe_name = details.get("name", "not provided")
    safe_message = details.get("message", "not provided")
    safe_type = details.get("type", "not provided")
    safe_code = details.get("code", "not provided")
    safe_status_code = details.get("statusCode", "not provided")
    sys.stderr.write(
        f"Resend email request failed (HTTP status {error.code}; "
        f"error name: {safe_name}; error message: {safe_message}; "
        f"error type: {safe_type}; error code: {safe_code}; "
        f"response statusCode: {safe_status_code}; diagnostic: {diagnostic}).\n"
    )

def send_email(recipient, subject, body, html_body=None):
    settings = email_settings()
    recipient = str(recipient or "").strip()
    if not valid_email(recipient):
        raise ValueError("A valid email recipient is required.")
    payload = {
        "from": f"ELISHIFA FOREIGN TRADE LTD <{settings['sender']}>",
        "to": [recipient],
        "subject": subject,
        "text": body,
    }
    if html_body:
        payload["html"] = html_body
    request = urllib.request.Request(
        RESEND_API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings['api_key']}",
            "Content-Type": "application/json",
            "User-Agent": "Elishifa-Storefront/1.0",
        },
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(NoRedirectHandler)
        with opener.open(request, timeout=EMAIL_API_TIMEOUT_SECONDS) as response:
            status = response.status
            if not 200 <= status < 300:
                log_email_api_failure(RuntimeError("unexpected API response"), status=status)
                raise EmailDeliveryError("The email service could not accept the message. Please try again.")
    except urllib.error.HTTPError as exc:
        log_resend_http_error(exc, settings["api_key"])
        raise EmailDeliveryError("The email service could not accept the message. Please try again.") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log_email_api_failure(exc)
        raise EmailDeliveryError("The email service could not be reached. Please try again.") from None

def send_verification_email(recipient, code, resend=False):
    subject = "Your ELISHIFA email verification code" if resend else "Verify your ELISHIFA account"
    intro = "Here is your new verification code." if resend else "Use this code to verify your email address and finish creating your account."
    safe_code = html.escape(code)
    plain = (f"ELISHIFA FOREIGN TRADE LTD\n\n{intro}\n\n"
             f"Your verification code: {code}\n\n"
             "This code expires in 10 minutes and can only be used once. "
             "If you did not request an account, you can ignore this email.")
    markup = f'''<!doctype html>
<html lang="en"><body style="margin:0;background:#f3f5f1;font-family:Arial,Helvetica,sans-serif;color:#193729">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f3f5f1;padding:32px 12px">
    <tr><td align="center"><table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:520px;background:#fff;border:1px solid #e2e7df">
      <tr><td style="padding:25px 30px;background:#09271c;color:#fff;font-size:16px;font-weight:700;letter-spacing:.04em">ELISHIFA <span style="font-size:10px;color:#d5b66d">FOREIGN TRADE LTD</span></td></tr>
      <tr><td style="padding:30px"><h1 style="margin:0 0 14px;font-size:22px;line-height:1.3;color:#193729">Verify your email address</h1>
        <p style="margin:0 0 20px;font-size:14px;line-height:1.65;color:#59685f">{html.escape(intro)}</p>
        <div style="padding:18px;text-align:center;background:#f7f8f4;border:1px solid #e2e7df;border-radius:5px">
          <span style="display:block;margin-bottom:8px;font-size:11px;color:#68766d">YOUR VERIFICATION CODE</span>
          <strong style="font-size:30px;letter-spacing:8px;color:#174b35">{safe_code}</strong>
        </div>
        <p style="margin:18px 0 0;font-size:12px;line-height:1.65;color:#68766d">This code expires in <strong>10 minutes</strong> and can only be used once.</p>
        <p style="margin:14px 0 0;font-size:12px;line-height:1.65;color:#68766d">If you did not request an account, you can ignore this email.</p>
      </td></tr>
      <tr><td style="padding:16px 30px;border-top:1px solid #e9ede8;font-size:10px;color:#89948d">ELISHIFA FOREIGN TRADE LTD · Account security</td></tr>
    </table></td></tr>
  </table>
</body></html>'''
    send_email(recipient, subject, plain, markup)

def generate_verification_code(previous_salt=None, previous_hash=None):
    while True:
        code = f"{secrets.randbelow(1_000_000):06d}"
        if previous_salt is not None and previous_hash is not None:
            previous_candidate = hashlib.pbkdf2_hmac("sha256", code.encode("ascii"), previous_salt, OTP_HASH_ROUNDS)
            if hmac.compare_digest(previous_candidate, previous_hash):
                continue
        salt = secrets.token_bytes(16)
        code_hash = hashlib.pbkdf2_hmac("sha256", code.encode("ascii"), salt, OTP_HASH_ROUNDS)
        return code, salt, code_hash

def public_base_url():
    value = os.environ.get("ELISHIFA_PUBLIC_URL", "").strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise EmailConfigurationError("Password reset requires ELISHIFA_PUBLIC_URL to be set to the public HTTPS website URL.")
    return value

def rate_limit_retry(db, bucket, maximum, window_seconds):
    now = int(time.time())
    bucket_hash = hashlib.sha256(bucket.encode("utf-8")).hexdigest()
    row = db.execute("SELECT window_started, request_count FROM rate_limits WHERE bucket_hash=?", (bucket_hash,)).fetchone()
    if row and now - row["window_started"] < window_seconds:
        if row["request_count"] >= maximum:
            return max(1, row["window_started"] + window_seconds - now)
        db.execute("UPDATE rate_limits SET request_count=request_count+1 WHERE bucket_hash=?", (bucket_hash,))
    else:
        db.execute("INSERT INTO rate_limits(bucket_hash,window_started,request_count) VALUES(?,?,1) ON CONFLICT(bucket_hash) DO UPDATE SET window_started=excluded.window_started,request_count=1", (bucket_hash, now))
    return 0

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
    ("tea-beverages", "Tea Beverages", "beverages", "Tea beverages and styles; confirm specific formats and availability on enquiry.", "photo-1556679343-c7306c1976bc"),
    ("agricultural-products", "Agricultural Products", "agriculture", "Agricultural products with grade, origin and packaging confirmed per quotation.", "photo-1500382017468-9049fed747ef"),
    ("grains-cereals-pulses", "Grains, Cereals & Pulses", "agriculture", "Grains, cereals and pulses. Confirm grade, crop year, source and pack options on enquiry.", "photo-1574323347407-f5e1ad6d020b"),
    ("nuts-seeds", "Nuts & Seeds", "agriculture", "Nuts and seeds. Confirm grade, processing, origin and packaging on enquiry.", "photo-1608797178974-15b35a64ede9"),
    ("spices-herbs", "Spices & Herbs", "agriculture", "Spices and herbs. Confirm grade, form, source and packaging on enquiry.", "photo-1596040033229-a9821ebd058d"),
    ("chocolate-bars", "Chocolate Bars", "agriculture", "Chocolate confectionery including Kinder Chocolate and Tim Tam for retail and wholesale supply. Elishifa serves wholesalers, retailers, distributors, restaurants and bulk buyers. Variants, pack formats, availability and pricing are confirmed on enquiry.", "/uploads/category-hero-chocolate-bars-kinder-20261222.jpeg"),
    ("frozen-seafood", "Frozen Seafood", "agriculture", "Elishifa supplies frozen seafood products to wholesalers, retailers, distributors, restaurants and bulk buyers. Product types, processing, carton weights, storage requirements, pricing and availability are confirmed on enquiry.", "/uploads/category-hero-frozen-seafood-lobster-portions-20261222.jpeg"),
    ("vital-proteins-collagen-peptides", "Vital Proteins Collagen Peptides", "agriculture", "Premium Vital Proteins collagen peptide products for retail customers, retailers, distributors and bulk buyers. Variants, pack sizes, pricing and availability are confirmed on enquiry.", "/uploads/category-hero-vital-proteins-collagen-peptides-20261222.jpeg"),
    ("vegetable-oils-fats", "Vegetable Oils & Agricultural Fats", "agriculture", "Vegetable oils and agricultural fats. Confirm grade, pack and source on enquiry.", "photo-1474979266404-7eaacbcd87c5"),
    ("vegetable-oils", "Vegetable Oils", "agriculture", "Quality vegetable cooking oils for wholesalers, retailers, distributors and bulk buyers. Brands, pack sizes, pricing and availability are confirmed on enquiry.", "/uploads/category-hero-vegetable-oils-maurel-10l-20261222.jpeg"),
    ("agricultural-raw-materials", "Agricultural Raw Materials & Industrial Products", "agriculture", "Industrial agricultural materials. Confirm grade, specification, packaging and minimum order on enquiry.", "photo-1516937941344-00b4e0337589"),
    ("lubricating-oils", "Lubricating Oils", "oils", "Lubricating oil categories with brand, specification, pack and supply confirmed on enquiry.", "photo-1486262715619-67b85e0b08d3"),
    ("engine-oils", "Engine Oils", "oils", "Engine oils. Brand, viscosity grade, approvals and pack sizes must be confirmed on enquiry.", "photo-1635776062127-d379bfcba9f8"),
    ("industrial-lubricants", "Industrial Lubricants", "oils", "Industrial lubricants. Confirm operating specification, grade and packaging on enquiry.", "photo-1581092160562-40aa08e78837"),
    ("hydraulic-oils", "Hydraulic Oils", "oils", "Hydraulic oils. Confirm required viscosity, equipment specification and pack on enquiry.", "photo-1567789884554-0b844b597180"),
    ("transmission-oils", "Transmission Oils", "oils", "Transmission oils. Confirm vehicle or equipment requirements and pack on enquiry.", "photo-1487754180451-c456f719a1fc"),
    ("marine-lubricants", "Marine Lubricants", "oils", "Marine lubricants. Confirm engine or equipment specification and pack on enquiry.", "photo-1530053969600-caed2596d242"),
]

BEVERAGE_PRODUCTS = {
    "soft-drinks": ["Coca-Cola", "Pepsi", "Sprite", "Fanta", "7Up", "Mountain Dew", "Dr Pepper", "Root Beer", "A&W", "Schweppes", "Canada Dry", "Mirinda", "Jarritos", "San Pellegrino", "Red Bull Cola"],
    "energy-drinks": ["Red Bull", "Monster Energy", "Rockstar", "Celsius", "Bang Energy", "Prime Energy", "Reign", "NOS Energy", "Lucozade Energy", "Hell Energy"],
    "fruit-juices": ["Tropicana", "Minute Maid", "Ocean Spray", "Del Monte", "Capri-Sun", "Ceres", "Rauch", "Innocent Smoothies", "Welch's", "Sunquick"],
    "tea-beverages": ["Lipton Ice Tea", "Arizona Iced Tea", "Nestea", "Fuze Tea", "Pure Leaf Tea", "Twinings Tea", "Matcha Tea", "Oolong Tea", "Jasmine Tea", "Thai Milk Tea"],
}
AGRICULTURAL_PRODUCTS = {
    "grains-cereals-pulses": ["Rice", "Maize / Corn", "Soybeans", "Lentils", "Chickpeas", "Mung Beans", "Wheat", "Barley", "Sorghum", "Millet", "Oats", "Kidney Beans", "Black Beans", "Cowpeas", "Split Peas", "Dry Peas"],
    "nuts-seeds": ["Cashew Nuts", "Almonds", "Pistachios", "Sesame Seeds", "Chia Seeds", "Sunflower Seeds", "Pumpkin Seeds", "Flaxseeds", "Macadamia Nuts", "Brazil Nuts", "Walnuts", "Hemp Seeds (where legally permitted)", "Pisti Pistachio Cream Jar"],
    "spices-herbs": ["Turmeric", "Ginger", "Black Pepper", "Saffron", "Cloves", "Cinnamon", "Cardamom", "Nutmeg", "Star Anise", "Dried Oregano", "Thyme", "Rosemary", "Bay Leaves", "Paprika", "Vanilla Beans", "Garlic Powder", "Onion Powder", "Dried Chilli Peppers"],
    "chocolate-bars": ["Kinder Chocolate", "Tim Tam Chocolate"],
    "frozen-seafood": ["Frozen Lobster Portions", "Frozen Crab Legs", "Frozen Lobster Tails"],
    "vital-proteins-collagen-peptides": ["Vital Proteins Collagen Peptides – Unflavored 24 oz", "Vital Proteins Collagen Peptides – Chocolate 2 lb"],
    "vegetable-oils-fats": ["Coconut Oil", "Olive Oil", "Sunflower Oil", "Avocado Oil", "Shea Butter", "Palm Kernel Oil", "Soybean Oil", "Sesame Oil", "Peanut Oil", "Flaxseed Oil", "Cocoa Butter", "Cottonseed Oil", "Canola Oil", "Corn Oil"],
    "vegetable-oils": ["Maurel Sunflower Oil 10 L", "Amazon Sunflower Seed Oil"],
    "agricultural-raw-materials": ["Natural Rubber", "Raw Cotton", "Gum Arabic", "Jute Fibre", "Coconut Coir", "Sisal Fibre", "Flax Fibre", "Hemp Fibre (where legally permitted)", "Bamboo Fibre", "Corn Starch", "Tapioca Starch", "Cassava Starch", "Potato Starch", "Rice Starch", "Natural Plant Gums", "Cottonseed Cake", "Soybean Meal", "Animal Feed Ingredients"],
}
VEGETABLE_OIL_PRODUCT_DETAILS = {
    "Maurel Sunflower Oil 10 L": {
        "brand": "Maurel",
        "packaging": "10 L bottle",
        "size": "10 L",
        "description": "Maurel sunflower cooking oil in the 10 L bottle shown. Confirm current availability and pricing on enquiry.",
        "image_url": "/uploads/category-hero-vegetable-oils-maurel-10l-20261222.jpeg",
    },
    "Amazon Sunflower Seed Oil": {
        "brand": "Amazon",
        "packaging": "Bottle; confirm pack options on enquiry",
        "size": "",
        "description": "Amazon sunflower seed oil. Confirm pack size, availability and pricing on enquiry.",
        "image_url": "/uploads/vegetable-oil-amazon-sunflower-seed-oil-20261222.jpeg",
    },
}
COLLAGEN_PRODUCT_DETAILS = {
    "Vital Proteins Collagen Peptides – Unflavored 24 oz": {
        "brand": "Vital Proteins",
        "packaging": "Tub",
        "size": "24 oz (1.5 lb / 680 g)",
        "flavors": "Unflavored",
        "description": "Vital Proteins Collagen Peptides in the unflavored 24 oz tub shown. Confirm current availability and pricing on enquiry.",
        "image_url": "/uploads/category-hero-vital-proteins-collagen-peptides-20261222.jpeg",
    },
    "Vital Proteins Collagen Peptides – Chocolate 2 lb": {
        "brand": "Vital Proteins",
        "packaging": "Tub",
        "size": "2 lb (32.56 oz / 923 g)",
        "flavors": "Chocolate",
        "description": "Vital Proteins Chocolate Collagen Peptides in the 2 lb tub shown. Confirm current availability and pricing on enquiry.",
        "image_url": "/uploads/vital-proteins-collagen-peptides-assortment-20261222.jpeg",
    },
}
FROZEN_SEAFOOD_PRODUCT_DETAILS = {
    "Frozen Lobster Portions": {
        "packaging": "Bulk carton; weight confirmed on enquiry",
        "size": "Confirm on enquiry",
        "flavors": "Lobster portions",
        "description": "Frozen lobster portions shown. Confirm species, processing, carton weight, storage requirements, availability and pricing on enquiry.",
        "image_url": "/uploads/category-hero-frozen-seafood-lobster-portions-20261222.jpeg",
    },
    "Frozen Crab Legs": {
        "packaging": "Bulk carton; weight confirmed on enquiry",
        "size": "Confirm on enquiry",
        "flavors": "Crab legs",
        "description": "Frozen crab legs shown. Confirm species, processing, carton weight, storage requirements, availability and pricing on enquiry.",
        "image_url": "/uploads/frozen-seafood-crab-legs-01-20261222.jpeg",
    },
    "Frozen Lobster Tails": {
        "packaging": "Bulk carton; weight confirmed on enquiry",
        "size": "Confirm on enquiry",
        "flavors": "Lobster tails",
        "description": "Frozen lobster tails shown. Confirm species, processing, carton weight, storage requirements, availability and pricing on enquiry.",
        "image_url": "/uploads/frozen-seafood-lobster-tails-01-20261222.jpeg",
    },
}
CHOCOLATE_BAR_PRODUCT_DETAILS = {
    "Kinder Chocolate": {
        "brand": "Kinder",
        "packaging": "Retail packs and cases; pack format confirmed on enquiry",
        "size": "Confirm on enquiry",
        "flavors": "Kinder Bueno and Kinder Bueno White variants shown",
        "description": "Kinder Chocolate selection featuring the Bueno and Bueno White packs shown. Confirm exact variant, case configuration, pack weight, availability and pricing on enquiry.",
        "image_url": "/uploads/category-hero-chocolate-bars-kinder-20261222.jpeg",
    },
    "Tim Tam Chocolate": {
        "brand": "Arnott's Tim Tam",
        "packaging": "Retail packs and cases; pack format confirmed on enquiry",
        "size": "Confirm on enquiry",
        "flavors": "Original, Cappuccino, Strawberry, White, Double Coat and Slams varieties shown",
        "description": "Arnott's Tim Tam chocolate biscuit products shown in several variants. Confirm exact variant, case configuration, pack weight, availability and pricing on enquiry.",
        "image_url": "/uploads/chocolate-bars-tim-tam-flavour-assortment-20261222.jpeg",
    },
}
PISTI_PRODUCT_DETAILS = {
    "Pisti Pistachio Cream Jar": {
        "brand": "Pisti",
        "packaging": "Jar",
        "size": "Confirm on enquiry",
        "flavors": "Pistachio cream",
        "description": "Pisti Pistachio Cream in the jar shown. Confirm jar weight, product specifications, pack options, availability and pricing on enquiry.",
        "image_url": "/uploads/pisti-pistachio-cream-jar-20261222.jpeg",
    },
}
OIL_PRODUCTS = {
    "engine-oils": ["Engine Oils"], "industrial-lubricants": ["Industrial Lubricants"], "hydraulic-oils": ["Hydraulic Oils"],
    "transmission-oils": ["Transmission Oils"], "marine-lubricants": ["Marine Lubricants"],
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
          role TEXT NOT NULL DEFAULT 'customer' CHECK(role IN ('customer','admin')), created_at TEXT NOT NULL,
          first_name TEXT NOT NULL DEFAULT '', last_name TEXT NOT NULL DEFAULT '', country_iso TEXT NOT NULL DEFAULT '',
          phone_country_code TEXT NOT NULL DEFAULT '', phone_number TEXT NOT NULL DEFAULT '',
          email_verified INTEGER NOT NULL DEFAULT 1, profile_image BLOB, profile_image_mime TEXT NOT NULL DEFAULT ''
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
        CREATE TABLE IF NOT EXISTS pending_registrations (
          email TEXT PRIMARY KEY COLLATE NOCASE, first_name TEXT NOT NULL, last_name TEXT NOT NULL,
          company TEXT NOT NULL DEFAULT '', country TEXT NOT NULL, country_iso TEXT NOT NULL,
          phone_country_code TEXT NOT NULL, phone_number TEXT NOT NULL, password_hash TEXT NOT NULL,
          challenge_hash TEXT NOT NULL UNIQUE, otp_salt BLOB NOT NULL, otp_hash BLOB NOT NULL,
          expires_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, resend_count INTEGER NOT NULL DEFAULT 1,
          last_sent_at INTEGER NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS password_resets (
          token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          expires_at INTEGER NOT NULL, used_at INTEGER, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS transactions (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          order_id INTEGER REFERENCES orders(id) ON DELETE SET NULL, reference TEXT NOT NULL UNIQUE,
          amount_cents INTEGER NOT NULL, currency TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'completed', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS documents (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          title TEXT NOT NULL, document_type TEXT NOT NULL DEFAULT 'document', file_url TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS notifications (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          title TEXT NOT NULL, message TEXT NOT NULL, related_reference TEXT NOT NULL DEFAULT '',
          is_read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS account_activity (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          event_type TEXT NOT NULL, summary TEXT NOT NULL, related_reference TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS rate_limits (
          bucket_hash TEXT PRIMARY KEY, window_started INTEGER NOT NULL, request_count INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS order_user_created ON orders(user_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS product_category ON products(category, active);
        CREATE INDEX IF NOT EXISTS transaction_user_created ON transactions(user_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS document_user_created ON documents(user_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS notification_user_created ON notifications(user_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS activity_user_created ON account_activity(user_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS password_reset_user ON password_resets(user_id, expires_at);
        """)
        user_columns={row[1] for row in db.execute("PRAGMA table_info(users)")}
        for column,definition in {
            "first_name":"TEXT NOT NULL DEFAULT ''", "last_name":"TEXT NOT NULL DEFAULT ''",
            "country_iso":"TEXT NOT NULL DEFAULT ''", "phone_country_code":"TEXT NOT NULL DEFAULT ''",
            "phone_number":"TEXT NOT NULL DEFAULT ''", "email_verified":"INTEGER NOT NULL DEFAULT 1",
            "profile_image":"BLOB", "profile_image_mime":"TEXT NOT NULL DEFAULT ''",
        }.items():
            if column not in user_columns:
                db.execute(f"ALTER TABLE users ADD COLUMN {column} {definition}")
        columns={row[1] for row in db.execute("PRAGMA table_info(products)")}
        if "minimum_order" not in columns:
            db.execute("ALTER TABLE products ADD COLUMN minimum_order TEXT NOT NULL DEFAULT ''")
        for slug, title, parent, description, photo in CATEGORY_DATA:
            category_photo = photo if photo.startswith("/uploads/") else image_url(photo)
            db.execute("INSERT OR IGNORE INTO categories(slug,title,parent,description,image_url) VALUES(?,?,?,?,?)",
                       (slug, title, parent, description, category_photo))
        removed_placeholders = ",".join("?" for _ in REMOVED_CATEGORY_SLUGS)
        db.execute(f"UPDATE categories SET active=0 WHERE slug IN ({removed_placeholders})", REMOVED_CATEGORY_SLUGS)
        db.execute(f"UPDATE products SET active=0 WHERE category IN ({removed_placeholders})", REMOVED_CATEGORY_SLUGS)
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
    cat_photos = {slug: photo if photo.startswith("/uploads/") else image_url(photo) for slug, _, _, _, photo in CATEGORY_DATA}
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
                custom = VEGETABLE_OIL_PRODUCT_DETAILS.get(name) if cat_slug == "vegetable-oils" else None
                if cat_slug == "vital-proteins-collagen-peptides":
                    custom = COLLAGEN_PRODUCT_DETAILS.get(name)
                if cat_slug == "frozen-seafood":
                    custom = FROZEN_SEAFOOD_PRODUCT_DETAILS.get(name)
                if cat_slug == "chocolate-bars":
                    custom = CHOCOLATE_BAR_PRODUCT_DETAILS.get(name)
                if name == "Pisti Pistachio Cream Jar":
                    custom = PISTI_PRODUCT_DETAILS.get(name)
                cat_image = cat_photos[cat_slug]
                # Repeat the category illustration only where no verified item photo exists;
                # its caption explicitly says the pictured package is representative.
                photo = custom["image_url"] if custom else cat_image
                desc = custom["description"] if custom else (f"{name} in the {cat_titles[cat_slug]} range. Confirm current grade, specifications, origin, packaging and supply options on enquiry.")
                if "hemp" in name.casefold(): desc += " Availability depends on destination and applicable regulations."
                generic_beverages = {"Root Beer", "Espresso", "Cappuccino", "Café Latte", "Macchiato", "Matcha Tea", "Oolong Tea", "Jasmine Tea", "Thai Milk Tea"}
                brand = custom.get("brand", "") if custom else (name if kind == "beverage" and name not in generic_beverages else "")
                packaging = custom["packaging"] if custom else ""
                size = custom["size"] if custom else ""
                origin = ORIGIN_MARKETS.get(name, "")
                flavors = custom.get("flavors", "") if custom else ""
                db.execute("""INSERT OR IGNORE INTO products
                  (slug,name,brand,category,description,packaging,size,flavors,minimum_order,price_cents,currency,availability,stock,origin,image_url,image_note,active,created_at)
                  VALUES(?,?,?,?,?,?,?,?,'',NULL,'USD','Confirm availability',NULL,?,?,?,1,?)""",
                  (slug, name, brand, cat_slug, desc, packaging, size, flavors, origin, photo,
                   "Company-provided product photograph." if custom else ("Representative category photograph; exact brand packaging is not depicted." if brand else "Representative category photograph."), now))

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
    first_name = row["first_name"] or row["name"].split(" ", 1)[0]
    last_name = row["last_name"] or row["name"][len(first_name):].strip()
    return {
        "id": row["id"], "name": row["name"], "first_name": first_name, "last_name": last_name,
        "company": row["company"], "country": row["country"], "country_iso": row["country_iso"],
        "email": row["email"], "phone": row["phone"], "phone_country_code": row["phone_country_code"],
        "phone_number": row["phone_number"], "profile_image_url": "/api/account/avatar" if row["profile_image"] else "",
        "email_verified": bool(row["email_verified"]), "role": row["role"], "created_at": row["created_at"],
    }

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

def decode_image_payload(data, max_bytes):
    mime = clean_text(data.get("mime"), 80)
    if mime not in ALLOWED_IMAGE_TYPES: raise ValueError("Use a JPG, PNG, WEBP or AVIF image.")
    try: content = base64.b64decode(data.get("data", ""), validate=True)
    except (ValueError, TypeError): raise ValueError("The image file could not be read.")
    if not content or len(content) > max_bytes: raise ValueError("The image file is too large.")
    signatures = {"image/jpeg": content.startswith(b"\xff\xd8\xff"), "image/png": content.startswith(b"\x89PNG\r\n\x1a\n"),
                  "image/webp": len(content) > 12 and content.startswith(b"RIFF") and content[8:12] == b"WEBP",
                  "image/avif": len(content) > 12 and content[4:8] == b"ftyp" and b"avif" in content[8:20]}
    if not signatures.get(mime, False): raise ValueError("The file content does not match its image type.")
    return mime, content

def clean_person_name(value, field):
    value = unicodedata.normalize("NFC", clean_text(value, 60, True))
    separators = {" ", "-", "\u2010", "\u2011", "'", "\u2019"}
    previous_separator = True
    segment_has_letter = False
    for char in value:
        category = unicodedata.category(char)
        if category.startswith("L"):
            previous_separator = False
            segment_has_letter = True
        elif category.startswith("M") and not previous_separator and segment_has_letter:
            continue
        elif char in separators and not previous_separator and segment_has_letter:
            previous_separator = True
            segment_has_letter = False
        else:
            raise ValueError(f"Enter a valid {field} using letters, spaces, or hyphens.")
    if previous_separator or not segment_has_letter:
        raise ValueError(f"Enter a valid {field} using letters, spaces, or hyphens.")
    return value

PAGE_PATHS = {
    "/", "/home", "/about-us", "/beverages", "/agricultural-products", "/lubricating-oils",
    "/wholesale", "/services", "/international-trade", "/contact", "/my-account", "/dashboard", "/reset-password", "/cart", "/admin", "/search",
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
            row = db.execute("SELECT users.* FROM sessions JOIN users ON users.id=sessions.user_id WHERE token_hash=? AND expires_at>? AND users.email_verified=1", (digest, int(time.time()))).fetchone()
        return row

    def require_user(self, admin=False):
        user = self.session()
        if not user: self.send_json({"error": "Please sign in to continue."}, 401); return None
        if admin and user["role"] != "admin": self.send_json({"error": "Administrator access is required."}, 403); return None
        return user

    def require_customer(self):
        user = self.require_user()
        if user and user["role"] != "customer":
            self.send_json({"error": "Customer account access is required."}, 403)
            return None
        return user

    def make_session(self, user_id, remember=True):
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        duration = SESSION_SECONDS if remember else 60 * 60 * 12
        expires = int(time.time()) + duration
        with db_connect() as db:
            db.execute("INSERT INTO sessions(token_hash,user_id,expires_at) VALUES(?,?,?)", (digest, user_id, expires))
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
        cookie = f"elishifa_session={token}; Path=/; HttpOnly; SameSite=Lax{secure}"
        if remember: cookie += f"; Max-Age={duration}"
        return {"Set-Cookie": cookie}

    def clear_session(self):
        cookie = SimpleCookie()
        try: cookie.load(self.headers.get("Cookie", ""))
        except Exception: pass
        if "elishifa_session" in cookie:
            digest = hashlib.sha256(cookie["elishifa_session"].value.encode()).hexdigest()
            with db_connect() as db: db.execute("DELETE FROM sessions WHERE token_hash=?", (digest,))
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
        return {"Set-Cookie": f"elishifa_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{secure}"}

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path != "/": path = path.rstrip("/")
        if path == "/api/account/avatar":
            self.account_avatar(); return
        if path.startswith("/api/"):
            self.api_get(path, parse_qs(parsed.query)); return
        if path.startswith("/uploads/"):
            self.static_upload(path); return
        if path in ("/styles.css", "/app.js", "/favicon.svg", "/placeholder.svg", "/robots.txt"):
            self.static_file(path); return
        dynamic_category = False
        if path.count("/")==2 and path.startswith(("/beverages/","/agriculture/","/lubricating-oils/")):
            slug=path.rsplit("/",1)[-1]
            with db_connect() as db: dynamic_category=bool(db.execute("SELECT 1 FROM categories WHERE slug=? AND active=1",(slug,)).fetchone())
        if path in {"/dashboard", "/my-account"}:
            signed_in = self.session()
            if path == "/dashboard" and (not signed_in or signed_in["role"] != "customer"):
                self.send_response(303); self.send_header("Location", "/admin" if signed_in and signed_in["role"] == "admin" else "/my-account"); self.send_header("Cache-Control", "no-store"); self.end_headers(); return
            if path == "/my-account" and signed_in and signed_in["role"] == "customer":
                self.send_response(303); self.send_header("Location", "/dashboard"); self.send_header("Cache-Control", "no-store"); self.end_headers(); return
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
        if not file_path.is_file(): self.send_json({"error": "Media not found."}, 404); return
        content = file_path.read_bytes()
        mime = mimetypes.guess_type(leaf)[0] or "application/octet-stream"
        response_status = 200
        content_range = None
        if mime.startswith("video/"):
            range_header = self.headers.get("Range", "")
            if range_header:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
                total = len(content)
                if not match or (not match.group(1) and not match.group(2)) or total == 0:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if match.group(1):
                    start = int(match.group(1))
                    end = int(match.group(2)) if match.group(2) else total - 1
                else:
                    suffix_length = int(match.group(2))
                    start = max(0, total - suffix_length)
                    end = total - 1
                if start >= total or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, total - 1)
                content_range = f"bytes {start}-{end}/{total}"
                content = content[start:end + 1]
                response_status = 206
        self.send_response(response_status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        if mime.startswith("video/"):
            self.send_header("Accept-Ranges", "bytes")
        if content_range:
            self.send_header("Content-Range", content_range)
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers(); self.wfile.write(content)

    def account_avatar(self):
        user = self.require_customer()
        if not user: return
        content = user["profile_image"]
        mime = user["profile_image_mime"]
        if not content or mime not in ALLOWED_IMAGE_TYPES:
            self.send_json({"error": "Profile image not found."}, 404); return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "private, no-store")
        self.end_headers()
        self.wfile.write(content)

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
                user = self.require_customer()
                if not user: return
                rows = db.execute("SELECT reference,status,total_cents,currency,items_json,created_at FROM orders WHERE user_id=? ORDER BY created_at DESC", (user["id"],)).fetchall()
                self.send_json([dict(r) for r in rows]); return
            if path == "/api/account/dashboard":
                user = self.require_customer()
                if not user: return
                customer_id = user["id"]
                totals = db.execute("""SELECT COUNT(*) AS total_orders,
                  SUM(CASE WHEN status IN ('received','awaiting_quote','confirmed','processing','shipped') THEN 1 ELSE 0 END) AS pending_orders,
                  SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed_orders
                  FROM orders WHERE user_id=?""", (customer_id,)).fetchone()
                transactions = db.execute("SELECT id,reference,amount_cents,currency,status,created_at FROM transactions WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (customer_id,)).fetchall()
                orders = db.execute("SELECT reference,status,total_cents,currency,created_at FROM orders WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (customer_id,)).fetchall()
                documents = db.execute("SELECT id,title,document_type,file_url,created_at FROM documents WHERE user_id=? ORDER BY created_at DESC LIMIT 100", (customer_id,)).fetchall()
                notifications = db.execute("SELECT id,title,message,related_reference,is_read,created_at FROM notifications WHERE user_id=? ORDER BY created_at DESC LIMIT 30", (customer_id,)).fetchall()
                activity = db.execute("SELECT event_type,summary,related_reference,created_at FROM account_activity WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (customer_id,)).fetchall()
                tx_count = db.execute("SELECT COUNT(*) FROM transactions WHERE user_id=?", (customer_id,)).fetchone()[0]
                stats = {"total_orders": totals["total_orders"] or 0, "pending_orders": totals["pending_orders"] or 0,
                         "completed_orders": totals["completed_orders"] or 0, "total_transactions": tx_count}
                self.send_json({"user": public_user(user), "stats": stats, "orders": [dict(r) for r in orders],
                                "transactions": [dict(r) for r in transactions], "documents": [dict(r) for r in documents],
                                "notifications": [dict(r) for r in notifications], "unread_notifications": sum(not r["is_read"] for r in notifications),
                                "activity": [dict(r) for r in activity]}); return
            if path == "/api/account/transactions":
                user = self.require_customer()
                if not user: return
                rows = db.execute("SELECT reference,amount_cents,currency,status,created_at FROM transactions WHERE user_id=? ORDER BY created_at DESC LIMIT 200", (user["id"],)).fetchall()
                self.send_json([dict(r) for r in rows]); return
            if path == "/api/account/documents":
                user = self.require_customer()
                if not user: return
                rows = db.execute("SELECT id,title,document_type,file_url,created_at FROM documents WHERE user_id=? ORDER BY created_at DESC LIMIT 200", (user["id"],)).fetchall()
                self.send_json([dict(r) for r in rows]); return
            if path == "/api/account/notifications":
                user = self.require_customer()
                if not user: return
                rows = db.execute("SELECT id,title,message,related_reference,is_read,created_at FROM notifications WHERE user_id=? ORDER BY created_at DESC LIMIT 100", (user["id"],)).fetchall()
                self.send_json([dict(r) for r in rows]); return
            if path.startswith("/api/track/"):
                reference = path.rsplit("/", 1)[-1].upper()
                email = query.get("email", [""])[0].strip()
                row = db.execute("SELECT reference,status,created_at FROM orders WHERE reference=? AND email=? COLLATE NOCASE", (reference, email)).fetchone()
                if not row: self.send_json({"error": "We could not find an order with those details."}, 404); return
                self.send_json(dict(row)); return
            if path == "/api/admin/products":
                if not self.require_user(admin=True): return
                rows = db.execute("SELECT p.*,c.title AS category_title FROM products p JOIN categories c ON c.slug=p.category WHERE c.active=1 ORDER BY p.created_at DESC").fetchall()
                self.send_json([product_json(r) for r in rows]); return
            if path == "/api/admin/categories":
                if not self.require_user(admin=True): return
                self.send_json([dict(r) for r in db.execute("SELECT * FROM categories WHERE active=1 ORDER BY parent,title")]); return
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
            if path in {"/api/register", "/api/register/start"}: self.register_start(data); return
            if path == "/api/register/verify": self.verify_registration(data); return
            if path == "/api/register/resend": self.resend_registration_code(data); return
            if path == "/api/register/cancel": self.cancel_registration(data); return
            if path == "/api/login": self.login(data); return
            if path == "/api/logout": self.send_json({"ok": True}, headers=self.clear_session()); return
            if path == "/api/password/forgot": self.request_password_reset(data); return
            if path == "/api/password/reset": self.complete_password_reset(data); return
            if path == "/api/account/password": self.change_account_password(data); return
            if path == "/api/account/avatar": self.update_account_avatar(data); return
            if path == "/api/account/notifications/read": self.mark_notifications_read(data); return
            if path == "/api/orders": self.create_order(data); return
            if path == "/api/wholesale": self.create_wholesale(data); return
            if path == "/api/contact": self.create_contact(data); return
            if path == "/api/admin/products": self.create_product(data); return
            if path == "/api/admin/categories": self.create_category(data); return
            if path == "/api/admin/upload": self.upload_image(data); return
        except RateLimitError as exc:
            self.send_json({"error": str(exc)}, 429); return
        except (EmailConfigurationError, EmailDeliveryError) as exc:
            self.send_json({"error": str(exc)}, 503); return
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400); return
        except sqlite3.IntegrityError:
            self.send_json({"error": "That email address or product reference already exists."}, 409); return
        self.send_json({"error": "Endpoint not found."}, 404)

    def do_PUT(self):
        path = urlparse(self.path).path
        try: data = self.read_json()
        except ValueError as exc: self.send_json({"error": str(exc)}, 400); return
        if path == "/api/account/profile":
            try: self.update_account_profile(data)
            except ValueError as exc: self.send_json({"error": str(exc)}, 400)
            except sqlite3.IntegrityError: self.send_json({"error": "That account could not be updated."}, 409)
            return
        parts = path.strip("/").split("/")
        if len(parts) == 5 and parts[:3] == ["api", "admin", "products"] and parts[4] == "image":
            self.update_product_image(parts[3], data); return
        if path.startswith("/api/admin/products/"):
            self.update_product(path.rsplit("/", 1)[-1], data); return
        if path.startswith("/api/admin/orders/"):
            self.update_order(path.rsplit("/", 1)[-1], data); return
        if path.startswith("/api/admin/categories/"):
            self.update_category(path.rsplit("/", 1)[-1], data); return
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

    def registration_fields(self, data):
        first_name = clean_person_name(data.get("first_name"), "first name")
        last_name = clean_person_name(data.get("last_name"), "last name")
        email = clean_text(data.get("email"), 254, True).lower()
        password = str(data.get("password") or "")
        confirmation = str(data.get("confirm_password") or "")
        country = clean_text(data.get("country"), 100, True)
        country_iso = clean_text(data.get("country_iso"), 2, True).upper()
        phone_country_code = clean_text(data.get("phone_country_code"), 5, True)
        phone_number = clean_text(data.get("phone_number"), 15, True)
        if not valid_email(email): raise ValueError("Enter a valid email address.")
        if len(password) < 10 or len(password) > 256: raise ValueError("Choose a password between 10 and 256 characters.")
        if password != confirmation: raise ValueError("The passwords do not match.")
        if country_iso not in REGISTRATION_COUNTRY_CODES: raise ValueError("Choose a valid country.")
        if not re.fullmatch(r"\+[1-9][0-9]{0,3}", phone_country_code) or phone_country_code[1:] not in REGISTRATION_PHONE_CODES:
            raise ValueError("Choose a valid international telephone country code.")
        if not re.fullmatch(r"[0-9]{4,15}", phone_number) or len(phone_country_code[1:]) + len(phone_number) > 15:
            raise ValueError("Enter a valid international phone number using digits only.")
        return {"first_name": first_name, "last_name": last_name, "email": email, "password": password,
                "country": country, "country_iso": country_iso, "phone_country_code": phone_country_code,
                "phone_number": phone_number, "company": clean_text(data.get("company"), 160)}

    def enforce_email_rate_limits(self, db, action, email, ip_limit=10, email_limit=5):
        retry = rate_limit_retry(db, f"{action}:ip:{self.client_address[0] if self.client_address else 'unknown'}", ip_limit, 3600)
        if not retry: retry = rate_limit_retry(db, f"{action}:email:{email.casefold()}", email_limit, 3600)
        if retry: raise RateLimitError(f"Too many requests. Try again in about {max(1, (retry + 59) // 60)} minute(s).")

    def register_start(self, data):
        fields = self.registration_fields(data)
        email_settings()
        now = int(time.time())
        challenge = secrets.token_urlsafe(32)
        challenge_hash = hashlib.sha256(challenge.encode("utf-8")).hexdigest()
        code, salt, code_hash = generate_verification_code()
        with db_connect() as db:
            if db.execute("SELECT 1 FROM users WHERE email=? COLLATE NOCASE", (fields["email"],)).fetchone():
                self.send_json({"error": "An account with that email address already exists."}, 409); return
            self.enforce_email_rate_limits(db, "register", fields["email"])
            existing = db.execute("SELECT resend_count,last_sent_at FROM pending_registrations WHERE email=? COLLATE NOCASE", (fields["email"],)).fetchone()
            if existing and now - existing["last_sent_at"] < VERIFY_RESEND_SECONDS:
                raise RateLimitError("Please wait before requesting another verification code.")
            if existing and existing["resend_count"] >= VERIFY_MAX_EMAILS:
                raise RateLimitError("The verification email limit has been reached. Try again later.")
            resend_count = existing["resend_count"] + 1 if existing else 1
            fields["password_hash"] = password_hash(fields.pop("password"))
            db.execute("""INSERT OR REPLACE INTO pending_registrations
              (email,first_name,last_name,company,country,country_iso,phone_country_code,phone_number,password_hash,
               challenge_hash,otp_salt,otp_hash,expires_at,attempts,resend_count,last_sent_at,created_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)""",
              (fields["email"], fields["first_name"], fields["last_name"], fields["company"], fields["country"], fields["country_iso"],
               fields["phone_country_code"], fields["phone_number"], fields["password_hash"], challenge_hash, salt, code_hash,
               now + VERIFY_SECONDS, resend_count, now, utc_now()))
        try:
            send_verification_email(fields["email"], code)
        except EmailDeliveryError:
            with db_connect() as db: db.execute("DELETE FROM pending_registrations WHERE challenge_hash=?", (challenge_hash,))
            raise
        self.send_json({"ok": True, "challenge": challenge, "email": fields["email"], "expires_at": now + VERIFY_SECONDS,
                        "resend_after": now + VERIFY_RESEND_SECONDS}, 202)

    def resend_registration_code(self, data):
        challenge = clean_text(data.get("challenge"), 200, True)
        email_settings()
        challenge_hash = hashlib.sha256(challenge.encode("utf-8")).hexdigest()
        now = int(time.time())
        with db_connect() as db:
            pending = db.execute("SELECT * FROM pending_registrations WHERE challenge_hash=?", (challenge_hash,)).fetchone()
            if not pending: raise ValueError("This registration has expired. Please start again.")
            self.enforce_email_rate_limits(db, "register", pending["email"])
            if now - pending["last_sent_at"] < VERIFY_RESEND_SECONDS:
                raise RateLimitError("Please wait before requesting another verification code.")
            if pending["resend_count"] >= VERIFY_MAX_EMAILS:
                raise RateLimitError("The verification email limit has been reached. Start registration again later.")
            code, salt, code_hash = generate_verification_code(pending["otp_salt"], pending["otp_hash"])
            previous_state = (pending["otp_salt"], pending["otp_hash"], pending["expires_at"], pending["attempts"], pending["resend_count"], pending["last_sent_at"])
            db.execute("UPDATE pending_registrations SET otp_salt=?,otp_hash=?,expires_at=?,attempts=0,resend_count=resend_count+1,last_sent_at=? WHERE challenge_hash=?",
                       (salt, code_hash, now + VERIFY_SECONDS, now, challenge_hash))
            email = pending["email"]
        try:
            send_verification_email(email, code, resend=True)
        except EmailDeliveryError:
            with db_connect() as db:
                db.execute("""UPDATE pending_registrations
                  SET otp_salt=?,otp_hash=?,expires_at=?,attempts=?,resend_count=?,last_sent_at=?
                  WHERE challenge_hash=? AND otp_salt=?""", (*previous_state, challenge_hash, salt))
            raise
        self.send_json({"ok": True, "expires_at": now + VERIFY_SECONDS, "resend_after": now + VERIFY_RESEND_SECONDS})

    def cancel_registration(self, data):
        challenge = clean_text(data.get("challenge"), 200, True)
        challenge_hash = hashlib.sha256(challenge.encode("utf-8")).hexdigest()
        with db_connect() as db: db.execute("DELETE FROM pending_registrations WHERE challenge_hash=?", (challenge_hash,))
        self.send_json({"ok": True})

    def verify_registration(self, data):
        challenge = clean_text(data.get("challenge"), 200, True)
        code = str(data.get("code") or "")
        challenge_hash = hashlib.sha256(challenge.encode("utf-8")).hexdigest()
        now = int(time.time())
        with db_connect() as db:
            pending = db.execute("SELECT * FROM pending_registrations WHERE challenge_hash=?", (challenge_hash,)).fetchone()
            if not pending:
                self.send_json({"error": "This registration has expired. Please start again."}, 410); return
            if pending["expires_at"] <= now:
                self.send_json({"error": "This verification code has expired. Request a new code."}, 410); return
            if pending["attempts"] >= VERIFY_MAX_ATTEMPTS:
                db.execute("DELETE FROM pending_registrations WHERE challenge_hash=?", (challenge_hash,))
                self.send_json({"error": "Too many incorrect codes. Please start registration again."}, 429); return
            valid_code = len(code) == 6 and code.isascii() and code.isdigit()
            candidate_code = code if valid_code else "000000"
            candidate = hashlib.pbkdf2_hmac("sha256", candidate_code.encode("ascii"), pending["otp_salt"], OTP_HASH_ROUNDS)
            if not valid_code or not hmac.compare_digest(candidate, pending["otp_hash"]):
                attempts = pending["attempts"] + 1
                if attempts >= VERIFY_MAX_ATTEMPTS:
                    db.execute("DELETE FROM pending_registrations WHERE challenge_hash=?", (challenge_hash,))
                    self.send_json({"error": "Too many incorrect codes. Please start registration again."}, 429); return
                db.execute("UPDATE pending_registrations SET attempts=? WHERE challenge_hash=?", (attempts, challenge_hash))
                remaining = VERIFY_MAX_ATTEMPTS - attempts
                self.send_json({"error": f"That code is incorrect. {remaining} attempt(s) remain."}, 400); return
            try:
                cur = db.execute("""INSERT INTO users
                  (name,first_name,last_name,company,country,country_iso,email,phone,phone_country_code,phone_number,password_hash,email_verified,role,created_at)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,1,'customer',?)""",
                  (f"{pending['first_name']} {pending['last_name']}", pending["first_name"], pending["last_name"], pending["company"],
                   pending["country"], pending["country_iso"], pending["email"], pending["phone_country_code"] + pending["phone_number"],
                   pending["phone_country_code"], pending["phone_number"], pending["password_hash"], utc_now()))
            except sqlite3.IntegrityError:
                db.execute("DELETE FROM pending_registrations WHERE challenge_hash=?", (challenge_hash,))
                self.send_json({"error": "An account with that email address already exists."}, 409); return
            user_id = cur.lastrowid
            created = utc_now()
            db.execute("INSERT INTO account_activity(user_id,event_type,summary,created_at) VALUES(?,?,?,?)", (user_id, "registration", "Account created and email verified", created))
            db.execute("INSERT INTO notifications(user_id,title,message,created_at) VALUES(?,?,?,?)", (user_id, "Welcome to ELISHIFA", "Your email is verified and your customer account is ready.", created))
            db.execute("DELETE FROM pending_registrations WHERE challenge_hash=?", (challenge_hash,))
            user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        self.send_json({"ok": True, "user": public_user(user)}, 201, self.make_session(user_id, remember=True))

    def login(self, data):
        email = clean_text(data.get("email"), 254, True).lower()
        password = str(data.get("password") or "")
        if len(password) > 256 or not valid_email(email):
            self.send_json({"error": "Email or password is incorrect."}, 401); return
        with db_connect() as db:
            self.enforce_email_rate_limits(db, "login", email, ip_limit=20, email_limit=8)
            user = db.execute("SELECT * FROM users WHERE email=? COLLATE NOCASE", (email,)).fetchone()
            if not user or not user["email_verified"] or not password_matches(password, user["password_hash"]):
                self.send_json({"error": "Email or password is incorrect. Verify your email before signing in."}, 401); return
            db.execute("INSERT INTO account_activity(user_id,event_type,summary,created_at) VALUES(?,?,?,?)", (user["id"], "login", "Signed in", utc_now()))
        remember_value = data.get("remember_me", True)
        remember = remember_value is True or str(remember_value).lower() in {"true", "1", "on"}
        self.send_json({"ok": True, "user": public_user(user)}, headers=self.make_session(user["id"], remember=remember))

    def request_password_reset(self, data):
        email = clean_text(data.get("email"), 254, True).lower()
        if not valid_email(email): raise ValueError("Enter a valid email address.")
        email_settings()
        base_url = public_base_url()
        with db_connect() as db:
            self.enforce_email_rate_limits(db, "password-reset", email, ip_limit=10, email_limit=4)
            user = db.execute("SELECT id FROM users WHERE email=? COLLATE NOCASE AND role='customer' AND email_verified=1", (email,)).fetchone()
            if not user:
                self.send_json({"ok": True, "message": "If an account exists for that address, a password reset link will be sent."}); return
            token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            expires = int(time.time()) + RESET_SECONDS
            db.execute("DELETE FROM password_resets WHERE user_id=?", (user["id"],))
            db.execute("INSERT INTO password_resets(token_hash,user_id,expires_at,created_at) VALUES(?,?,?,?)", (token_hash, user["id"], expires, utc_now()))
        reset_url = f"{base_url}/reset-password?token={quote(token, safe='')}"
        try:
            send_email(email, "Reset your ELISHIFA password", f"A password reset was requested for your ELISHIFA account.\n\nOpen this secure link within 30 minutes to choose a new password:\n{reset_url}\n\nIf you did not request this change, ignore this email.")
        except EmailDeliveryError:
            with db_connect() as db: db.execute("DELETE FROM password_resets WHERE token_hash=?", (token_hash,))
            raise
        self.send_json({"ok": True, "message": "If an account exists for that address, a password reset link will be sent."})

    def complete_password_reset(self, data):
        token = clean_text(data.get("token"), 200, True)
        password = str(data.get("password") or "")
        confirmation = str(data.get("confirm_password") or "")
        if len(password) < 10 or len(password) > 256: raise ValueError("Choose a password between 10 and 256 characters.")
        if password != confirmation: raise ValueError("The passwords do not match.")
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = int(time.time())
        with db_connect() as db:
            reset = db.execute("SELECT * FROM password_resets WHERE token_hash=? AND used_at IS NULL AND expires_at>?", (token_hash, now)).fetchone()
            if not reset: raise ValueError("This reset link is invalid or expired. Request another link.")
            db.execute("UPDATE users SET password_hash=? WHERE id=?", (password_hash(password), reset["user_id"]))
            db.execute("UPDATE password_resets SET used_at=? WHERE token_hash=?", (now, token_hash))
            db.execute("DELETE FROM sessions WHERE user_id=?", (reset["user_id"],))
            db.execute("INSERT INTO account_activity(user_id,event_type,summary,created_at) VALUES(?,?,?,?)", (reset["user_id"], "security", "Password reset", utc_now()))
        self.send_json({"ok": True})

    def update_account_profile(self, data):
        user = self.require_customer()
        if not user: return
        first_name = clean_person_name(data.get("first_name"), "first name")
        last_name = clean_person_name(data.get("last_name"), "last name")
        country = clean_text(data.get("country"), 100, True)
        country_iso = clean_text(data.get("country_iso"), 2, True).upper()
        phone_country_code = clean_text(data.get("phone_country_code"), 5, True)
        phone_number = clean_text(data.get("phone_number"), 15, True)
        if country_iso not in REGISTRATION_COUNTRY_CODES: raise ValueError("Choose a valid country.")
        if not re.fullmatch(r"\+[1-9][0-9]{0,3}", phone_country_code) or phone_country_code[1:] not in REGISTRATION_PHONE_CODES:
            raise ValueError("Choose a valid international telephone country code.")
        if not re.fullmatch(r"[0-9]{4,15}", phone_number) or len(phone_country_code[1:]) + len(phone_number) > 15:
            raise ValueError("Enter a valid international phone number using digits only.")
        name = f"{first_name} {last_name}"
        phone = phone_country_code + phone_number
        with db_connect() as db:
            db.execute("UPDATE users SET name=?,first_name=?,last_name=?,country=?,country_iso=?,phone=?,phone_country_code=?,phone_number=? WHERE id=?",
                       (name, first_name, last_name, country, country_iso, phone, phone_country_code, phone_number, user["id"]))
            db.execute("INSERT INTO account_activity(user_id,event_type,summary,created_at) VALUES(?,?,?,?)", (user["id"], "profile", "Profile information updated", utc_now()))
            updated = db.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        self.send_json({"ok": True, "user": public_user(updated)})

    def change_account_password(self, data):
        user = self.require_customer()
        if not user: return
        current = str(data.get("current_password") or "")
        password = str(data.get("password") or "")
        confirmation = str(data.get("confirm_password") or "")
        if len(current) > 256 or not password_matches(current, user["password_hash"]):
            raise ValueError("Your current password is incorrect.")
        if len(password) < 10 or len(password) > 256: raise ValueError("Choose a password between 10 and 256 characters.")
        if password != confirmation: raise ValueError("The passwords do not match.")
        with db_connect() as db:
            db.execute("UPDATE users SET password_hash=? WHERE id=?", (password_hash(password), user["id"]))
            db.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
            db.execute("INSERT INTO account_activity(user_id,event_type,summary,created_at) VALUES(?,?,?,?)", (user["id"], "security", "Password changed", utc_now()))
        self.send_json({"ok": True}, headers=self.make_session(user["id"], remember=True))

    def update_account_avatar(self, data):
        user = self.require_customer()
        if not user: return
        mime, content = decode_image_payload(data, MAX_AVATAR)
        with db_connect() as db:
            db.execute("UPDATE users SET profile_image=?,profile_image_mime=? WHERE id=?", (content, mime, user["id"]))
            db.execute("INSERT INTO account_activity(user_id,event_type,summary,created_at) VALUES(?,?,?,?)", (user["id"], "profile", "Profile picture updated", utc_now()))
            updated = db.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        self.send_json({"ok": True, "user": public_user(updated)})

    def mark_notifications_read(self, data):
        user = self.require_customer()
        if not user: return
        with db_connect() as db:
            ids = data.get("ids")
            if data.get("all") is True:
                db.execute("UPDATE notifications SET is_read=1 WHERE user_id=?", (user["id"],))
            elif isinstance(ids, list) and ids and len(ids) <= 100:
                valid_ids = [int(value) for value in ids if str(value).isdigit()]
                if valid_ids:
                    marks = ",".join("?" for _ in valid_ids)
                    db.execute(f"UPDATE notifications SET is_read=1 WHERE user_id=? AND id IN ({marks})", [user["id"], *valid_ids])
            else:
                raise ValueError("Choose notifications to mark as read.")
        self.send_json({"ok": True})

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
            account_id = user["id"] if user and user["role"] == "customer" else None
            created = utc_now()
            db.execute("INSERT INTO orders(reference,user_id,customer_name,company,email,phone,address,country,notes,status,currency,total_cents,items_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,'awaiting_quote',?,?,?,?)",
                       (reference,account_id,customer,company,email,phone,address,country,notes,order_currency,total_value,json.dumps(items,ensure_ascii=False),created))
            if account_id:
                db.execute("INSERT INTO account_activity(user_id,event_type,summary,related_reference,created_at) VALUES(?,?,?,?,?)", (account_id, "order", "Order request submitted", reference, created))
                db.execute("INSERT INTO notifications(user_id,title,message,related_reference,created_at) VALUES(?,?,?,?,?)", (account_id, "Order request received", f"Your order request {reference} is awaiting review.", reference, created))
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
            if not db.execute("SELECT 1 FROM categories WHERE slug=? AND active=1", (values["category"],)).fetchone():
                raise ValueError("Choose an active product category.")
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
            if not db.execute("SELECT 1 FROM categories WHERE slug=? AND active=1", (values["category"],)).fetchone():
                raise ValueError("Choose an active product category.")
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
        with db_connect() as db:
            order = db.execute("SELECT id,user_id,status FROM orders WHERE reference=?", (reference,)).fetchone()
            if not order:self.send_json({"error":"Order not found."},404);return
            db.execute("UPDATE orders SET status=? WHERE reference=?",(status,reference))
            if order["user_id"] and order["status"] != status:
                created = utc_now()
                summary = f"Order status updated to {status.replace('_', ' ')}"
                db.execute("INSERT INTO account_activity(user_id,event_type,summary,related_reference,created_at) VALUES(?,?,?,?,?)", (order["user_id"], "order_update", summary, reference, created))
                db.execute("INSERT INTO notifications(user_id,title,message,related_reference,created_at) VALUES(?,?,?,?,?)", (order["user_id"], "Order update", f"Order {reference}: {status.replace('_', ' ')}.", reference, created))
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
