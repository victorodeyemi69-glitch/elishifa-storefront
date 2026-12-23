import base64
import contextlib
import io
import os
import smtplib
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import server


SMTP_TEST_SETTINGS = {
    "host": "smtp.example.test",
    "port": 587,
    "username": "sender@example.test",
    "password": "",
    "sender": "sender@example.test",
    "security": "starttls",
}


class SmtpEmailTests(unittest.TestCase):
    def test_local_environment_load_is_allowlisted_and_does_not_override_host_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text(
                "ELISHIFA_SMTP_HOST=smtp.local.test\nELISHIFA_SMTP_PORT=587\nUNSUPPORTED_SETTING=ignored\n",
                encoding="utf-8",
            )
            with patch.object(server, "ROOT", root), patch.dict(os.environ, {"ELISHIFA_SMTP_HOST": "host-smtp.test"}, clear=True):
                server.load_local_environment()
                self.assertEqual(os.environ["ELISHIFA_SMTP_HOST"], "host-smtp.test")
                self.assertEqual(os.environ["ELISHIFA_SMTP_PORT"], "587")
                self.assertNotIn("UNSUPPORTED_SETTING", os.environ)

    @patch("server.smtplib.SMTP")
    def test_verification_email_is_multipart_and_submitted(self, smtp_class):
        smtp = smtp_class.return_value
        smtp.__enter__.return_value = smtp
        smtp.send_message.return_value = {}

        with patch.object(server, "smtp_settings", return_value=SMTP_TEST_SETTINGS):
            server.send_verification_email("customer@example.test", "083741")

        smtp.starttls.assert_called_once()
        smtp.login.assert_called_once_with("sender@example.test", "")
        message = smtp.send_message.call_args.args[0]
        self.assertEqual(message.get_content_type(), "multipart/alternative")
        self.assertIn("083741", message.get_body(preferencelist=("plain",)).get_content())
        self.assertIn("083741", message.get_body(preferencelist=("html",)).get_content())

    @patch("server.smtplib.SMTP")
    def test_refused_recipient_is_reported_as_delivery_failure(self, smtp_class):
        smtp = smtp_class.return_value
        smtp.__enter__.return_value = smtp
        smtp.send_message.return_value = {"customer@example.test": (550, b"refused")}

        with patch.object(server, "smtp_settings", return_value=SMTP_TEST_SETTINGS):
            with self.assertRaises(server.EmailDeliveryError):
                server.send_verification_email("customer@example.test", "083741")

    @patch("server.smtplib.SMTP")
    def test_all_recipients_refused_logs_status_without_addresses(self, smtp_class):
        smtp = smtp_class.return_value
        smtp.__enter__.return_value = smtp
        smtp.send_message.side_effect = smtplib.SMTPRecipientsRefused(
            {"customer@example.test": (550, b"recipient rejected")}
        )
        log = io.StringIO()

        with patch.object(server, "smtp_settings", return_value=SMTP_TEST_SETTINGS), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailDeliveryError):
                server.send_email("customer@example.test", "Test", "Test body")

        self.assertIn("SMTP status 550", log.getvalue())
        self.assertNotIn("customer@example.test", log.getvalue())

    def test_smtp_settings_reports_missing_variable_names_without_values(self):
        env = {
            "ELISHIFA_SMTP_HOST": "smtp.example.test",
            "ELISHIFA_SMTP_PORT": "587",
            "ELISHIFA_SMTP_USERNAME": "sender@example.test",
        }
        log = io.StringIO()
        with patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailConfigurationError):
                server.smtp_settings()

        self.assertIn("ELISHIFA_SMTP_PASSWORD", log.getvalue())
        self.assertIn("ELISHIFA_SMTP_FROM", log.getvalue())
        self.assertIn("ELISHIFA_SMTP_SECURITY", log.getvalue())
        self.assertNotIn("smtp.example.test", log.getvalue())
        self.assertNotIn("sender@example.test", log.getvalue())

    def test_smtp_settings_accepts_explicit_provider_security_modes(self):
        env = {
            "ELISHIFA_SMTP_HOST": "smtp.example.test",
            "ELISHIFA_SMTP_PORT": "465",
            "ELISHIFA_SMTP_USERNAME": "sender@example.test",
            "ELISHIFA_SMTP_PASSWORD": "unit-test-placeholder",
            "ELISHIFA_SMTP_FROM": "sender@example.test",
            "ELISHIFA_SMTP_SECURITY": "SSL",
        }
        with patch.dict(os.environ, env, clear=True):
            settings = server.smtp_settings()

        self.assertEqual(settings["port"], 465)
        self.assertEqual(settings["security"], "ssl")

    def test_invalid_security_mode_is_rejected_without_logging_values(self):
        env = {
            "ELISHIFA_SMTP_HOST": "smtp.example.test",
            "ELISHIFA_SMTP_PORT": "587",
            "ELISHIFA_SMTP_USERNAME": "sender@example.test",
            "ELISHIFA_SMTP_PASSWORD": "unit-test-placeholder",
            "ELISHIFA_SMTP_FROM": "sender@example.test",
            "ELISHIFA_SMTP_SECURITY": "plain",
        }
        log = io.StringIO()
        with patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailConfigurationError):
                server.smtp_settings()

        self.assertIn("ELISHIFA_SMTP_SECURITY", log.getvalue())
        self.assertNotIn("unit-test-placeholder", log.getvalue())

    @patch("server.smtplib.SMTP_SSL")
    def test_implicit_tls_uses_ssl_transport_and_configured_timeout(self, smtp_ssl_class):
        smtp = smtp_ssl_class.return_value
        smtp.__enter__.return_value = smtp
        smtp.send_message.return_value = {}
        settings = {**SMTP_TEST_SETTINGS, "port": 465, "security": "ssl"}

        with patch.object(server, "smtp_settings", return_value=settings):
            server.send_email("customer@example.test", "Test", "Test body")

        smtp_ssl_class.assert_called_once()
        self.assertEqual(smtp_ssl_class.call_args.kwargs["timeout"], server.SMTP_TIMEOUT_SECONDS)
        smtp.starttls.assert_not_called()
        smtp.login.assert_called_once_with(settings["username"], settings["password"])
        smtp.send_message.assert_called_once()

    @patch("server.smtplib.SMTP")
    def test_invalid_recipient_is_rejected_before_connecting(self, smtp_class):
        with patch.object(server, "smtp_settings", return_value=SMTP_TEST_SETTINGS):
            with self.assertRaises(ValueError):
                server.send_email("customer@example.test\\nBcc: other@example.test", "Test", "Test body")

        smtp_class.assert_not_called()

    @patch("server.smtplib.SMTP")
    def test_authentication_failure_logs_status_but_not_server_reply(self, smtp_class):
        smtp = smtp_class.return_value
        smtp.__enter__.return_value = smtp
        smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, b"server diagnostic text")
        settings = {**SMTP_TEST_SETTINGS, "password": "unit-test-placeholder"}
        log = io.StringIO()

        with patch.object(server, "smtp_settings", return_value=settings), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailDeliveryError):
                server.send_email("customer@example.test", "Test", "Test body")

        self.assertIn("authentication rejected", log.getvalue())
        self.assertIn("535", log.getvalue())
        self.assertNotIn("server diagnostic text", log.getvalue())
        self.assertNotIn("unit-test-placeholder", log.getvalue())


class RegistrationOtpFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db_path = root / "test.sqlite3"
        self.upload_path = root / "uploads"
        self.db_patch = patch.object(server, "DB_PATH", self.db_path)
        self.upload_patch = patch.object(server, "UPLOAD_DIR", self.upload_path)
        self.db_patch.start()
        self.upload_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.upload_patch.stop)
        server.init_db()
        self.sent_codes = []
        self.smtp_settings = patch.object(server, "smtp_settings", return_value={})
        self.send_email = patch.object(server, "send_verification_email", side_effect=self.capture_code)
        self.smtp_settings.start()
        self.send_email_mock = self.send_email.start()
        self.addCleanup(self.smtp_settings.stop)
        self.addCleanup(self.send_email.stop)

    def capture_code(self, email, code, resend=False):
        self.sent_codes.append((email, code, resend))

    def request(self, path, data=None):
        handler = object.__new__(server.Handler)
        handler.path = path
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {}
        handler.responses = []
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append(
            (status, body, headers or {})
        )
        if data is None:
            server.Handler.do_GET(handler)
        else:
            handler.read_json = lambda: data
            server.Handler.do_POST(handler)
        if not handler.responses:
            raise AssertionError(f"Handler returned no JSON response for {path}.")
        return handler.responses[-1]

    def register(self, email):
        return self.request("/api/register/start", {
            "first_name": "Maya", "last_name": "Okafor", "email": email,
            "password": "Secure!Passw0rd#1", "confirm_password": "Secure!Passw0rd#1",
            "country": "Nigeria", "country_iso": "NG", "phone_country_code": "+234",
            "phone_number": "8012345678",
        })

    def user_count(self, email):
        with server.db_connect() as db:
            return db.execute("SELECT COUNT(*) FROM users WHERE email=?", (email,)).fetchone()[0]

    def test_account_is_created_only_after_otp_and_code_cannot_be_reused(self):
        email = "valid@example.test"
        status, result, _ = self.register(email)
        self.assertEqual(status, 202)
        challenge_token = result["challenge"]
        self.assertEqual(self.user_count(email), 0)
        self.assertEqual(self.request("/api/account/orders")[0], 401)
        login_status, _, _ = self.request("/api/login", {"email": email, "password": "Secure!Passw0rd#1"})
        self.assertEqual(login_status, 401)

        code = self.sent_codes[-1][1]
        status, result, _ = self.request("/api/register/verify", {"challenge": challenge_token, "code": code})
        self.assertEqual(status, 201)
        self.assertTrue(result["user"]["email_verified"])
        self.assertEqual(self.user_count(email), 1)

        status, _, _ = self.request("/api/register/verify", {"challenge": challenge_token, "code": code})
        self.assertEqual(status, 410)

    def test_invalid_expired_and_attempt_limited_codes_are_rejected(self):
        email = "invalid@example.test"
        status, challenge, _ = self.register(email)
        self.assertEqual(status, 202)
        wrong_code = "000000" if self.sent_codes[-1][1] != "000000" else "000001"
        status, _, _ = self.request("/api/register/verify", {"challenge": challenge["challenge"], "code": wrong_code})
        self.assertEqual(status, 400)
        self.assertEqual(self.user_count(email), 0)

        with server.db_connect() as db:
            db.execute("UPDATE pending_registrations SET expires_at=? WHERE email=?", (int(time.time()) - 1, email))
        status, _, _ = self.request("/api/register/verify", {"challenge": challenge["challenge"], "code": self.sent_codes[-1][1]})
        self.assertEqual(status, 410)

        email = "attempts@example.test"
        status, challenge, _ = self.register(email)
        self.assertEqual(status, 202)
        wrong_code = "000000" if self.sent_codes[-1][1] != "000000" else "000001"
        for attempt in range(server.VERIFY_MAX_ATTEMPTS):
            status, _, _ = self.request("/api/register/verify", {"challenge": challenge["challenge"], "code": wrong_code})
        self.assertEqual(status, 429)
        self.assertEqual(self.user_count(email), 0)

    def test_resend_has_cooldown_replaces_code_and_verifies(self):
        email = "resend@example.test"
        status, challenge, _ = self.register(email)
        self.assertEqual(status, 202)
        old_code = self.sent_codes[-1][1]

        status, _, _ = self.request("/api/register/resend", {"challenge": challenge["challenge"]})
        self.assertEqual(status, 429)
        with server.db_connect() as db:
            db.execute("UPDATE pending_registrations SET last_sent_at=? WHERE email=?", (int(time.time()) - server.VERIFY_RESEND_SECONDS - 1, email))

        status, result, _ = self.request("/api/register/resend", {"challenge": challenge["challenge"]})
        self.assertEqual(status, 200)
        new_code = self.sent_codes[-1][1]
        self.assertNotEqual(old_code, new_code)
        self.assertTrue(self.sent_codes[-1][2])
        status, _, _ = self.request("/api/register/verify", {"challenge": challenge["challenge"], "code": old_code})
        self.assertEqual(status, 400)
        status, result, _ = self.request("/api/register/verify", {"challenge": challenge["challenge"], "code": new_code})
        self.assertEqual(status, 201)

    def test_expired_code_can_be_resent_and_verified(self):
        email = "expired-resend@example.test"
        status, challenge, _ = self.register(email)
        self.assertEqual(status, 202)
        expired_code = self.sent_codes[-1][1]
        with server.db_connect() as db:
            db.execute("UPDATE pending_registrations SET expires_at=?,last_sent_at=? WHERE email=?",
                       (int(time.time()) - 1, int(time.time()) - server.VERIFY_RESEND_SECONDS - 1, email))

        status, _, _ = self.request("/api/register/verify", {"challenge": challenge["challenge"], "code": expired_code})
        self.assertEqual(status, 410)
        status, result, _ = self.request("/api/register/resend", {"challenge": challenge["challenge"]})
        self.assertEqual(status, 200)
        code = self.sent_codes[-1][1]
        self.assertEqual(self.sent_codes[-1][0], email)
        status, result, _ = self.request("/api/register/verify", {"challenge": challenge["challenge"], "code": code})
        self.assertEqual(status, 201)
        self.assertEqual(self.user_count(email), 1)

    def test_email_delivery_failure_does_not_create_pending_or_active_account(self):
        email = "failed@example.test"
        self.send_email_mock.side_effect = server.EmailDeliveryError("test mail transport failure")
        status, _, _ = self.register(email)
        self.assertEqual(status, 503)
        self.assertEqual(self.user_count(email), 0)
        with server.db_connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pending_registrations WHERE email=?", (email,)).fetchone()[0], 0)

    def test_failed_resend_keeps_the_previous_code_valid(self):
        email = "resend-failed@example.test"
        status, challenge, _ = self.register(email)
        self.assertEqual(status, 202)
        old_code = self.sent_codes[-1][1]
        with server.db_connect() as db:
            db.execute("UPDATE pending_registrations SET last_sent_at=? WHERE email=?", (int(time.time()) - server.VERIFY_RESEND_SECONDS - 1, email))
        self.send_email_mock.side_effect = server.EmailDeliveryError("test resend delivery failure")

        status, _, _ = self.request("/api/register/resend", {"challenge": challenge["challenge"]})
        self.assertEqual(status, 503)
        with server.db_connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pending_registrations WHERE email=?", (email,)).fetchone()[0], 1)
        self.send_email_mock.side_effect = self.capture_code
        status, result, _ = self.request("/api/register/verify", {"challenge": challenge["challenge"], "code": old_code})
        self.assertEqual(status, 201)


class VegetableOilCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db_patch = patch.object(server, "DB_PATH", root / "catalog.sqlite3")
        self.upload_patch = patch.object(server, "UPLOAD_DIR", root / "uploads")
        self.db_patch.start()
        self.upload_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.upload_patch.stop)
        server.init_db()

    def test_vegetable_oils_category_and_company_photos_are_seeded_without_replacing_existing_oils(self):
        with server.db_connect() as db:
            category = db.execute("SELECT * FROM categories WHERE slug='vegetable-oils'").fetchone()
            existing_category = db.execute("SELECT * FROM categories WHERE slug='vegetable-oils-fats'").fetchone()
            products = db.execute("SELECT * FROM products WHERE category='vegetable-oils' ORDER BY name").fetchall()
            existing_product_count = db.execute("SELECT COUNT(*) FROM products WHERE category='vegetable-oils-fats'").fetchone()[0]

        self.assertIsNotNone(category)
        self.assertEqual(category["title"], "Vegetable Oils")
        self.assertEqual(category["parent"], "agriculture")
        self.assertEqual(category["image_url"], "/uploads/category-hero-vegetable-oils-maurel-10l-20261222.jpeg")
        self.assertIn("/agriculture/vegetable-oils", server.PAGE_PATHS)
        self.assertIn("wholesalers, retailers, distributors and bulk buyers", category["description"])
        self.assertIsNotNone(existing_category)
        self.assertGreater(existing_product_count, 0)
        self.assertEqual({product["name"] for product in products}, {"Amazon Sunflower Seed Oil", "Maurel Sunflower Oil 10 L"})
        self.assertTrue(all(product["price_cents"] is None for product in products))
        self.assertEqual(next(p for p in products if p["brand"] == "Maurel")["size"], "10 L")
        self.assertNotEqual(products[0]["image_url"], products[1]["image_url"])
        for product in products:
            asset = Path(server.ROOT) / product["image_url"].lstrip("/")
            self.assertTrue(asset.is_file(), f"Missing user-provided image for {product['name']}")

    def test_catalog_admin_can_add_another_product_to_vegetable_oils(self):
        handler = object.__new__(server.Handler)
        handler.require_user = lambda admin=False: {"id": 1, "role": "admin"}
        handler.responses = []
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))
        uploaded_urls = []
        for filename in (
            "category-hero-vegetable-oils-maurel-10l-20261222.jpeg",
            "vegetable-oil-amazon-sunflower-seed-oil-20261222.jpeg",
        ):
            content = (Path(server.ROOT) / "uploads" / filename).read_bytes()
            handler.upload_image({"mime": "image/jpeg", "data": base64.b64encode(content).decode("ascii")})
            self.assertEqual(handler.responses[-1][0], 201)
            uploaded_urls.append(handler.responses[-1][1]["url"])
        self.assertEqual(len(set(uploaded_urls)), 2)

        handler.create_product({
            "name": "Additional Sunflower Oil",
            "brand": "Example Brand",
            "category": "vegetable-oils",
            "description": "Confirm availability and pricing on enquiry.",
            "packaging": "5 L bottle",
            "size": "5 L",
            "image_url": uploaded_urls[0],
            "price": "",
        })
        self.assertEqual(handler.responses[-1][0], 201)
        with server.db_connect() as db:
            product = db.execute("SELECT * FROM products WHERE slug='additional-sunflower-oil'").fetchone()
        self.assertIsNotNone(product)
        self.assertEqual(product["category"], "vegetable-oils")
        self.assertEqual(product["size"], "5 L")


class RemovedCatalogCategoriesTests(unittest.TestCase):
    removed = {
        "malt-drinks": ("beverages", "Legacy Malt Drinks"),
        "greases": ("oils", "Legacy Greases"),
        "automotive-lubricants": ("oils", "Legacy Automotive Lubricants"),
        "dried-tropical-fruits": ("agriculture", "Legacy Dried Tropical Fruits"),
    }

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db_patch = patch.object(server, "DB_PATH", root / "catalog.sqlite3")
        self.upload_patch = patch.object(server, "UPLOAD_DIR", root / "uploads")
        self.db_patch.start()
        self.upload_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.upload_patch.stop)
        server.init_db()

        with server.db_connect() as db:
            for slug, (parent, title) in self.removed.items():
                db.execute("INSERT INTO categories(slug,title,parent) VALUES(?,?,?)", (slug, title, parent))
                db.execute(
                    "INSERT INTO products(slug,name,category,created_at) VALUES(?,?,?,?)",
                    (f"legacy-{slug}", title, slug, server.utc_now()),
                )
        server.init_db()

    def test_initialization_retires_only_removed_categories_and_products_idempotently(self):
        server.init_db()
        with server.db_connect() as db:
            categories = {row["slug"]: row["active"] for row in db.execute("SELECT slug,active FROM categories")}
            products = {row["slug"]: row["active"] for row in db.execute("SELECT slug,active FROM products")}

        for slug in self.removed:
            self.assertEqual(categories[slug], 0)
            self.assertEqual(products[f"legacy-{slug}"], 0)
        self.assertEqual(categories["beverages"], 1)
        self.assertEqual(categories["agricultural-products"], 1)
        self.assertEqual(categories["lubricating-oils"], 1)
        self.assertEqual(categories["vegetable-oils"], 1)
        self.assertEqual(products["rice"], 1)
        self.assertEqual(products["maurel-sunflower-oil-10-l"], 1)

    def test_public_catalogue_search_detail_and_category_routes_hide_removed_entries(self):
        handler = object.__new__(server.Handler)
        handler.responses = []
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))

        handler.api_get("/api/categories", {})
        self.assertFalse(set(self.removed).intersection(row["slug"] for row in handler.responses[-1][1]))

        handler.api_get("/api/products", {"category": ["agriculture"]})
        visible_slugs = {row["slug"] for row in handler.responses[-1][1]}
        self.assertNotIn("dried-tropical-fruits", visible_slugs)
        self.assertIn("maurel-sunflower-oil-10-l", visible_slugs)
        self.assertIn("rice", visible_slugs)

        for slug in self.removed:
            handler.api_get("/api/products/legacy-" + slug, {})
            self.assertEqual(handler.responses[-1][0], 404)

        old_paths = (
            "/beverages/malt-drinks",
            "/lubricating-oils/greases",
            "/lubricating-oils/automotive-lubricants",
            "/agriculture/dried-tropical-fruits",
        )
        for path in old_paths:
            handler.path = path
            server.Handler.do_GET(handler)
            self.assertEqual(handler.responses[-1][0], 404)

    def test_admin_catalogue_hides_removed_categories_and_rejects_products_in_them(self):
        handler = object.__new__(server.Handler)
        handler.responses = []
        handler.require_user = lambda admin=False: {"id": 1, "role": "admin"}
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))
        handler.api_get("/api/admin/categories", {})
        self.assertFalse(set(self.removed).intersection(row["slug"] for row in handler.responses[-1][1]))
        handler.api_get("/api/admin/products", {})
        self.assertFalse(
            set(f"legacy-{slug}" for slug in self.removed).intersection(row["slug"] for row in handler.responses[-1][1])
        )

        with self.assertRaisesRegex(ValueError, "active product category"):
            handler.create_product({
                "name": "Reintroduced Grease",
                "category": "greases",
                "image_url": "https://example.test/grease.jpg",
            })


class VitalProteinsCatalogTests(unittest.TestCase):
    photo_names = (
        "category-hero-vital-proteins-collagen-peptides-20261222.jpeg",
        "vital-proteins-collagen-peptides-unflavored-24oz-back-20261222.jpeg",
        "vital-proteins-collagen-peptides-assortment-20261222.jpeg",
    )

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db_patch = patch.object(server, "DB_PATH", root / "catalog.sqlite3")
        self.upload_patch = patch.object(server, "UPLOAD_DIR", root / "uploads")
        self.db_patch.start()
        self.upload_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.upload_patch.stop)
        server.init_db()

    def test_category_and_only_verified_collagen_variants_are_seeded(self):
        with server.db_connect() as db:
            category = db.execute(
                "SELECT * FROM categories WHERE slug='vital-proteins-collagen-peptides'"
            ).fetchone()
            products = db.execute(
                "SELECT * FROM products WHERE category='vital-proteins-collagen-peptides' ORDER BY name"
            ).fetchall()

        self.assertIsNotNone(category)
        self.assertEqual(category["title"], "Vital Proteins Collagen Peptides")
        self.assertEqual(category["parent"], "agriculture")
        self.assertIn("retail customers, retailers, distributors and bulk buyers", category["description"])
        self.assertIn("/agriculture/vital-proteins-collagen-peptides", server.PAGE_PATHS)
        self.assertEqual(category["image_url"], f"/uploads/{self.photo_names[0]}")
        self.assertEqual(
            {product["name"] for product in products},
            {
                "Vital Proteins Collagen Peptides – Unflavored 24 oz",
                "Vital Proteins Collagen Peptides – Chocolate 2 lb",
            },
        )
        self.assertTrue(all(product["brand"] == "Vital Proteins" for product in products))
        unflavored = next(product for product in products if product["flavors"] == "Unflavored")
        chocolate = next(product for product in products if product["flavors"] == "Chocolate")
        self.assertEqual(unflavored["size"], "24 oz (1.5 lb / 680 g)")
        self.assertEqual(chocolate["size"], "2 lb (32.56 oz / 923 g)")
        self.assertTrue(all(product["price_cents"] is None for product in products))
        self.assertEqual(unflavored["image_url"], f"/uploads/{self.photo_names[0]}")
        self.assertEqual(chocolate["image_url"], f"/uploads/{self.photo_names[2]}")
        self.assertFalse(any("whey" in product["name"].casefold() for product in products))
        for filename in self.photo_names:
            self.assertTrue((Path(server.ROOT) / "uploads" / filename).is_file(), filename)

        handler = object.__new__(server.Handler)
        handler.responses = []
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))
        handler.api_get("/api/categories", {})
        self.assertIn(
            "vital-proteins-collagen-peptides",
            {category["slug"] for category in handler.responses[-1][1]},
        )
        handler.api_get("/api/products", {"category": ["vital-proteins-collagen-peptides"]})
        self.assertEqual(
            {product["name"] for product in handler.responses[-1][1]},
            {"Vital Proteins Collagen Peptides – Unflavored 24 oz", "Vital Proteins Collagen Peptides – Chocolate 2 lb"},
        )

        app = (Path(server.ROOT) / "app.js").read_text(encoding="utf-8")
        styles = (Path(server.ROOT) / "styles.css").read_text(encoding="utf-8")
        self.assertIn("Vital Proteins Collagen Peptides – Premium Collagen Products", app)
        self.assertIn("/agriculture/vital-proteins-collagen-peptides", app)
        self.assertTrue(all(filename in app for filename in self.photo_names[:2]))
        self.assertIn(".vital-proteins-grid .product-photo img", styles)
        self.assertIn("object-fit:contain", styles)

    def test_multiple_supplied_product_photos_pass_the_existing_upload_flow(self):
        handler = object.__new__(server.Handler)
        handler.require_user = lambda admin=False: {"id": 1, "role": "admin"}
        handler.responses = []
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))
        uploaded_urls = []
        for filename in self.photo_names:
            content = (Path(server.ROOT) / "uploads" / filename).read_bytes()
            handler.upload_image({"mime": "image/jpeg", "data": base64.b64encode(content).decode("ascii")})
            self.assertEqual(handler.responses[-1][0], 201)
            uploaded_urls.append(handler.responses[-1][1]["url"])
        self.assertEqual(len(set(uploaded_urls)), 3)
        self.assertTrue(all((Path(server.UPLOAD_DIR) / url.rsplit("/", 1)[-1]).is_file() for url in uploaded_urls))


class FrozenSeafoodCatalogTests(unittest.TestCase):
    photo_names = (
        "category-hero-frozen-seafood-lobster-portions-20261222.jpeg",
        "frozen-seafood-crab-legs-01-20261222.jpeg",
        "frozen-seafood-crab-legs-02-20261222.jpeg",
        "frozen-seafood-crab-legs-03-20261222.jpeg",
        "frozen-seafood-crab-legs-04-20261222.jpeg",
        "frozen-seafood-lobster-tails-01-20261222.jpeg",
        "frozen-seafood-lobster-tails-02-20261222.jpeg",
        "frozen-seafood-lobster-tails-03-20261222.jpeg",
        "frozen-seafood-lobster-tails-04-20261222.jpeg",
    )

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db_patch = patch.object(server, "DB_PATH", root / "catalog.sqlite3")
        self.upload_patch = patch.object(server, "UPLOAD_DIR", root / "uploads")
        self.db_patch.start()
        self.upload_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.upload_patch.stop)
        server.init_db()

    def test_category_products_and_customer_catalogue_routes(self):
        with server.db_connect() as db:
            category = db.execute("SELECT * FROM categories WHERE slug='frozen-seafood'").fetchone()
            products = db.execute("SELECT * FROM products WHERE category='frozen-seafood' ORDER BY name").fetchall()

        self.assertIsNotNone(category)
        self.assertEqual(category["title"], "Frozen Seafood")
        self.assertIn("wholesalers, retailers, distributors, restaurants and bulk buyers", category["description"])
        self.assertIn("/agriculture/frozen-seafood", server.PAGE_PATHS)
        self.assertEqual(category["image_url"], f"/uploads/{self.photo_names[0]}")
        self.assertEqual({product["name"] for product in products}, {
            "Frozen Lobster Portions", "Frozen Crab Legs", "Frozen Lobster Tails",
        })
        self.assertEqual({product["flavors"] for product in products}, {
            "Lobster portions", "Crab legs", "Lobster tails",
        })
        self.assertTrue(all(product["stock"] is None and product["price_cents"] is None for product in products))
        for product in products:
            self.assertEqual(product["packaging"], "Bulk carton; weight confirmed on enquiry")
            self.assertIn("storage requirements", product["description"])
            self.assertTrue((Path(server.ROOT) / product["image_url"].lstrip("/")).is_file())
        for filename in self.photo_names:
            self.assertTrue((Path(server.ROOT) / "uploads" / filename).is_file(), filename)

        handler = object.__new__(server.Handler)
        handler.responses = []
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))
        handler.api_get("/api/categories", {})
        self.assertIn("frozen-seafood", {row["slug"] for row in handler.responses[-1][1]})
        handler.api_get("/api/products", {"category": ["frozen-seafood"]})
        self.assertEqual({row["name"] for row in handler.responses[-1][1]}, {product["name"] for product in products})

    def test_all_supplied_images_use_upload_flow_and_fixed_frame_rules(self):
        handler = object.__new__(server.Handler)
        handler.require_user = lambda admin=False: {"id": 1, "role": "admin"}
        handler.responses = []
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))
        uploaded_urls = []
        for filename in self.photo_names:
            content = (Path(server.ROOT) / "uploads" / filename).read_bytes()
            handler.upload_image({"mime": "image/jpeg", "data": base64.b64encode(content).decode("ascii")})
            self.assertEqual(handler.responses[-1][0], 201)
            uploaded_urls.append(handler.responses[-1][1]["url"])
        self.assertEqual(len(set(uploaded_urls)), len(self.photo_names))
        self.assertTrue(all((Path(server.UPLOAD_DIR) / url.rsplit("/", 1)[-1]).is_file() for url in uploaded_urls))

        app = (Path(server.ROOT) / "app.js").read_text(encoding="utf-8")
        styles = (Path(server.ROOT) / "styles.css").read_text(encoding="utf-8")
        self.assertIn("Frozen Seafood – Quality Seafood for Wholesale Supply", app)
        self.assertIn("/agriculture/frozen-seafood", app)
        self.assertTrue(all(filename in app for filename in self.photo_names))
        self.assertIn(".frozen-seafood-grid{grid-template-columns:repeat(3,minmax(0,1fr))", styles)
        self.assertIn(".frozen-seafood-grid{grid-template-columns:repeat(2,minmax(0,1fr))", styles)
        self.assertIn("object-fit:contain", styles)


class ChocolateBarsCatalogTests(unittest.TestCase):
    photo_names = (
        "category-hero-chocolate-bars-kinder-20261222.jpeg",
        "chocolate-bars-kinder-bueno-white-cases-20261222.jpeg",
        "chocolate-bars-kinder-bueno-white-20261222.jpeg",
        "chocolate-bars-kinder-bueno-cartons-20261222.jpeg",
        "chocolate-bars-kinder-bueno-white-carton-20261222.jpeg",
        "chocolate-bars-kinder-bueno-white-detail-20261222.jpeg",
        "chocolate-bars-tim-tam-flavour-assortment-20261222.jpeg",
        "chocolate-bars-tim-tam-variety-packs-20261222.jpeg",
        "chocolate-bars-tim-tam-assortment-20261222.jpeg",
        "chocolate-bars-tim-tam-slams-20261222.jpeg",
    )

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db_patch = patch.object(server, "DB_PATH", root / "catalog.sqlite3")
        self.upload_patch = patch.object(server, "UPLOAD_DIR", root / "uploads")
        self.db_patch.start()
        self.upload_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.upload_patch.stop)
        server.init_db()

    def test_category_products_and_public_catalogue_routes(self):
        with server.db_connect() as db:
            category = db.execute("SELECT * FROM categories WHERE slug='chocolate-bars'").fetchone()
            products = db.execute("SELECT * FROM products WHERE category='chocolate-bars' ORDER BY name").fetchall()

        self.assertIsNotNone(category)
        self.assertEqual(category["title"], "Chocolate Bars")
        self.assertEqual(category["image_url"], f"/uploads/{self.photo_names[0]}")
        self.assertIn("retailers, distributors, restaurants and bulk buyers", category["description"])
        self.assertIn("/agriculture/chocolate-bars", server.PAGE_PATHS)
        self.assertEqual({product["name"] for product in products}, {"Kinder Chocolate", "Tim Tam Chocolate"})
        self.assertEqual({product["brand"] for product in products}, {"Kinder", "Arnott's Tim Tam"})
        self.assertTrue(all(product["price_cents"] is None and product["stock"] is None for product in products))
        self.assertTrue(all(product["size"] == "Confirm on enquiry" for product in products))
        for product in products:
            self.assertTrue((Path(server.ROOT) / product["image_url"].lstrip("/")).is_file())
        for filename in self.photo_names:
            self.assertTrue((Path(server.ROOT) / "uploads" / filename).is_file(), filename)

        handler = object.__new__(server.Handler)
        handler.responses = []
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))
        handler.api_get("/api/categories", {})
        self.assertIn("chocolate-bars", {row["slug"] for row in handler.responses[-1][1]})
        handler.api_get("/api/products", {"category": ["chocolate-bars"]})
        self.assertEqual({row["name"] for row in handler.responses[-1][1]}, {product["name"] for product in products})

    def test_uploaded_images_and_responsive_image_frames(self):
        handler = object.__new__(server.Handler)
        handler.require_user = lambda admin=False: {"id": 1, "role": "admin"}
        handler.responses = []
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))
        urls = []
        for filename in self.photo_names:
            content = (Path(server.ROOT) / "uploads" / filename).read_bytes()
            handler.upload_image({"mime": "image/jpeg", "data": base64.b64encode(content).decode("ascii")})
            self.assertEqual(handler.responses[-1][0], 201)
            urls.append(handler.responses[-1][1]["url"])
        self.assertEqual(len(set(urls)), len(self.photo_names))

        app = (Path(server.ROOT) / "app.js").read_text(encoding="utf-8")
        styles = (Path(server.ROOT) / "styles.css").read_text(encoding="utf-8")
        self.assertIn("Chocolate Bars – Premium Chocolate for Wholesale Supply", app)
        self.assertIn("/agriculture/chocolate-bars", app)
        self.assertTrue(all(filename in app for filename in self.photo_names))
        self.assertIn("object-fit:contain", styles)
        self.assertIn(".chocolate-bars-grid{grid-template-columns:repeat(2,minmax(0,1fr))", styles)


class PistiProductMediaTests(unittest.TestCase):
    image_name = "pisti-pistachio-cream-jar-20261222.jpeg"
    video_name = "pisti-pistachio-cream-jar-video-20261222.mp4"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db_patch = patch.object(server, "DB_PATH", root / "catalog.sqlite3")
        self.upload_patch = patch.object(server, "UPLOAD_DIR", root / "uploads")
        self.db_patch.start()
        self.upload_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.upload_patch.stop)
        server.init_db()

    def test_pisti_product_uses_the_supplied_image_and_has_an_editable_enquiry_price(self):
        with server.db_connect() as db:
            product = db.execute("SELECT * FROM products WHERE slug='pisti-pistachio-cream-jar'").fetchone()

        self.assertIsNotNone(product)
        self.assertEqual(product["name"], "Pisti Pistachio Cream Jar")
        self.assertEqual(product["brand"], "Pisti")
        self.assertEqual(product["category"], "nuts-seeds")
        self.assertEqual(product["image_url"], f"/uploads/{self.image_name}")
        self.assertIsNone(product["price_cents"])
        self.assertTrue((Path(server.ROOT) / "uploads" / self.image_name).is_file())
        self.assertTrue((Path(server.ROOT) / "uploads" / self.video_name).is_file())

        handler = object.__new__(server.Handler)
        handler.responses = []
        handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))
        handler.api_get("/api/products/pisti-pistachio-cream-jar", {})
        self.assertEqual(handler.responses[-1][0], 200)
        self.assertEqual(handler.responses[-1][1]["name"], "Pisti Pistachio Cream Jar")

        app = (Path(server.ROOT) / "app.js").read_text(encoding="utf-8")
        styles = (Path(server.ROOT) / "styles.css").read_text(encoding="utf-8")
        self.assertIn(self.video_name, app)
        self.assertIn("controls playsinline preload=\"metadata\"", app)
        self.assertIn("object-fit:contain", styles)
        self.assertIn(".detail-media-video video", styles)

    def test_uploaded_mp4_is_served_with_video_type_and_byte_range_support(self):
        source = Path(server.ROOT) / "uploads" / self.video_name
        expected = source.read_bytes()
        (Path(server.UPLOAD_DIR) / self.video_name).write_bytes(expected)
        handler = object.__new__(server.Handler)
        handler.headers = {}
        handler.responses = []
        handler.response_headers = {}
        handler.wfile = io.BytesIO()
        handler.send_response = lambda status: handler.responses.append(status)
        handler.send_header = lambda key, value: handler.response_headers.__setitem__(key, value)
        handler.end_headers = lambda: None

        server.Handler.static_upload(handler, "/uploads/" + self.video_name)
        self.assertEqual(handler.responses[-1], 200)
        self.assertEqual(handler.response_headers["Content-Type"], "video/mp4")
        self.assertEqual(handler.response_headers["Accept-Ranges"], "bytes")
        self.assertEqual(handler.wfile.getvalue(), expected)

        handler.headers = {"Range": "bytes=0-31"}
        handler.responses = []
        handler.response_headers = {}
        handler.wfile = io.BytesIO()
        server.Handler.static_upload(handler, "/uploads/" + self.video_name)
        self.assertEqual(handler.responses[-1], 206)
        self.assertEqual(handler.response_headers["Content-Range"], f"bytes 0-31/{len(expected)}")
        self.assertEqual(handler.wfile.getvalue(), expected[:32])


if __name__ == "__main__":
    unittest.main()
