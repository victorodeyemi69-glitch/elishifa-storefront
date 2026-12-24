import base64
import contextlib
import io
import json
import os
import tempfile
import time
import urllib.error
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import server


def synthetic_test_key():
    return f"synthetic-unit-fixture-{uuid.uuid4().hex}"


def synthetic_resend_settings():
    return {
        "api_key": synthetic_test_key(),
        "sender": "sender@example.test",
    }


class ResendEmailTests(unittest.TestCase):
    def test_local_environment_load_is_allowlisted_and_does_not_override_host_values(self):
        synthetic_key = synthetic_test_key()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text(
                f"RESEND_API_KEY={synthetic_key}\nRESEND_FROM_EMAIL=local@example.test\nUNSUPPORTED_SETTING=ignored\n",
                encoding="utf-8",
            )
            with patch.object(server, "ROOT", root), patch.dict(os.environ, {"RESEND_FROM_EMAIL": "host@example.test"}, clear=True):
                server.load_local_environment()
                self.assertEqual(os.environ["RESEND_FROM_EMAIL"], "host@example.test")
                self.assertEqual(os.environ["RESEND_API_KEY"], synthetic_key)
                self.assertNotIn("UNSUPPORTED_SETTING", os.environ)

    @patch("server.urllib.request.build_opener")
    def test_verification_email_posts_existing_content_to_resend(self, build_opener):
        settings = synthetic_resend_settings()
        opener = build_opener.return_value
        opener.open.return_value.__enter__.return_value.status = 200

        with patch.object(server, "email_settings", return_value=settings):
            server.send_verification_email("customer@example.test", "083741")

        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, server.RESEND_API_URL)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + settings["api_key"])
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.get_header("User-agent"), "Elishifa-Storefront/1.0")
        self.assertEqual(opener.open.call_args.kwargs["timeout"], server.EMAIL_API_TIMEOUT_SECONDS)
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["from"], "ELISHIFA FOREIGN TRADE LTD <sender@example.test>")
        self.assertEqual(payload["to"], ["customer@example.test"])
        self.assertEqual(payload["subject"], "Verify your ELISHIFA account")
        self.assertIn("083741", payload["text"])
        self.assertIn("083741", payload["html"])

    @patch("server.urllib.request.build_opener")
    def test_http_error_is_reported_with_status_without_response_body_or_key(self, build_opener):
        configured_key = synthetic_test_key()
        bearer_placeholder = synthetic_test_key()
        settings = {"api_key": configured_key, "sender": "sender@example.test"}
        opener = build_opener.return_value
        opener.open.side_effect = urllib.error.HTTPError(
            server.RESEND_API_URL,
            400,
            "Bad Request",
            {},
            io.BytesIO(json.dumps({
                "statusCode": 422,
                "error": {
                    "name": "validation_error\ncustomer@example.test",
                    "message": (
                        f"Recipient customer@example.test rejected. Bearer {bearer_placeholder} "
                        f"and configured key {configured_key}. " + "x" * 400
                    ),
                    "type": f"provider-type {configured_key}",
                    "code": f"Bearer {bearer_placeholder}",
                },
                "extra": "this field must never be logged",
            }).encode("utf-8")),
        )
        log = io.StringIO()

        with patch.object(server, "email_settings", return_value=settings), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailDeliveryError) as raised:
                server.send_email("customer@example.test", "Test", "Test body")

        logged = log.getvalue()
        self.assertEqual(str(raised.exception), "The email service could not accept the message. Please try again.")
        self.assertIn("HTTP status 400", logged)
        self.assertIn("response statusCode: 422", logged)
        self.assertIn("error name: validation_error [redacted email]", logged)
        self.assertIn("Bearer [redacted]", logged)
        self.assertIn("diagnostic: parsed", logged)
        self.assertNotIn("customer@example.test", logged)
        self.assertNotIn(configured_key, logged)
        self.assertNotIn(bearer_placeholder, logged)
        self.assertNotIn("this field must never be logged", logged)
        self.assertEqual(logged.count("\n"), 1)
        message_start = logged.index("error message: ") + len("error message: ")
        message_end = logged.index("; error type:", message_start)
        self.assertLessEqual(len(logged[message_start:message_end]), 300)

    @patch("server.urllib.request.build_opener")
    def test_top_level_http_403_fields_are_logged(self, build_opener):
        opener = build_opener.return_value
        opener.open.side_effect = urllib.error.HTTPError(
            server.RESEND_API_URL,
            403,
            "Forbidden",
            {},
            io.BytesIO(json.dumps({
                "name": "validation_error",
                "message": "The sender is not authorized.",
                "type": "validation",
                "code": "domain_not_verified",
                "statusCode": 403,
            }).encode("utf-8")),
        )
        log = io.StringIO()

        with patch.object(server, "email_settings", return_value=synthetic_resend_settings()), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailDeliveryError):
                server.send_email("customer@example.test", "Test", "Test body")

        self.assertIn("HTTP status 403", log.getvalue())
        self.assertIn("error name: validation_error", log.getvalue())
        self.assertIn("error message: The sender is not authorized.", log.getvalue())
        self.assertIn("error type: validation", log.getvalue())
        self.assertIn("error code: domain_not_verified", log.getvalue())
        self.assertIn("response statusCode: 403", log.getvalue())

    @patch("server.urllib.request.build_opener")
    def test_missing_error_fields_produce_a_safe_diagnostic(self, build_opener):
        opener = build_opener.return_value
        opener.open.side_effect = urllib.error.HTTPError(
            server.RESEND_API_URL, 403, "Forbidden", {}, io.BytesIO(b'{"error":{"name":"denied"}}')
        )
        log = io.StringIO()

        with patch.object(server, "email_settings", return_value=synthetic_resend_settings()), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailDeliveryError):
                server.send_email("customer@example.test", "Test", "Test body")

        self.assertIn("error name: denied", log.getvalue())
        self.assertIn("error message: not provided", log.getvalue())
        self.assertIn("diagnostic: missing fields: message", log.getvalue())

    @patch("server.urllib.request.build_opener")
    def test_malformed_http_error_json_logs_only_invalid_json_diagnostic(self, build_opener):
        opener = build_opener.return_value
        opener.open.side_effect = urllib.error.HTTPError(
            server.RESEND_API_URL, 403, "Forbidden", {}, io.BytesIO(b'{"error":')
        )
        log = io.StringIO()

        with patch.object(server, "email_settings", return_value=synthetic_resend_settings()), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailDeliveryError) as raised:
                server.send_email("customer@example.test", "Test", "Test body")

        self.assertEqual(str(raised.exception), "The email service could not accept the message. Please try again.")
        self.assertIn("HTTP status 403", log.getvalue())
        self.assertIn("diagnostic: invalid JSON", log.getvalue())
        self.assertNotIn('{"error":', log.getvalue())

    @patch("server.urllib.request.build_opener")
    def test_http_error_body_read_is_limited_to_16_kib(self, build_opener):
        class ReadLimitBody(io.BytesIO):
            requested_size = None

            def read(self, size=-1):
                self.requested_size = size
                return super().read(size)

        body = ReadLimitBody(b"x" * (server.RESEND_ERROR_BODY_LIMIT * 2))
        opener = build_opener.return_value
        opener.open.side_effect = urllib.error.HTTPError(
            server.RESEND_API_URL, 403, "Forbidden", {}, body
        )
        log = io.StringIO()

        with patch.object(server, "email_settings", return_value=synthetic_resend_settings()), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailDeliveryError):
                server.send_email("customer@example.test", "Test", "Test body")

        self.assertEqual(body.requested_size, 16 * 1024)
        self.assertIn("diagnostic: response body too large or truncated", log.getvalue())

    @patch("server.urllib.request.build_opener")
    def test_network_timeout_is_sanitized(self, build_opener):
        settings = synthetic_resend_settings()
        build_opener.return_value.open.side_effect = urllib.error.URLError(TimeoutError("private timeout text"))
        log = io.StringIO()
        with patch.object(server, "email_settings", return_value=settings), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailDeliveryError):
                server.send_email("customer@example.test", "Test", "Test body")

        self.assertIn("URLError", log.getvalue())
        self.assertNotIn("private timeout text", log.getvalue())
        self.assertNotIn(settings["api_key"], log.getvalue())

    def test_email_settings_reports_missing_variable_names_without_values(self):
        env = {
            "RESEND_FROM_EMAIL": "sender@example.test",
        }
        log = io.StringIO()
        with patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(log):
            with self.assertRaises(server.EmailConfigurationError):
                server.email_settings()

        self.assertIn("RESEND_API_KEY", log.getvalue())
        self.assertNotIn("sender@example.test", log.getvalue())

    def test_email_settings_uses_environment_values(self):
        synthetic_key = synthetic_test_key()
        env = {
            "RESEND_API_KEY": synthetic_key,
            "RESEND_FROM_EMAIL": "sender@example.test",
        }
        with patch.dict(os.environ, env, clear=True):
            settings = server.email_settings()

        self.assertEqual(settings["sender"], "sender@example.test")
        self.assertEqual(settings["api_key"], synthetic_key)

    @patch("server.urllib.request.build_opener")
    def test_invalid_recipient_is_rejected_before_http_request(self, build_opener):
        with patch.object(server, "email_settings", return_value=synthetic_resend_settings()):
            with self.assertRaises(ValueError):
                server.send_email("customer@example.test\\nBcc: other@example.test", "Test", "Test body")

        build_opener.assert_not_called()

    def test_redirect_handler_rejects_redirects(self):
        handler = server.NoRedirectHandler()
        self.assertIsNone(handler.redirect_request(None, None, 307, "Temporary redirect", {}, "https://other.test/emails"))

    def test_error_field_sanitizer_removes_controls_and_caps_length(self):
        settings = synthetic_resend_settings()
        sanitized_name = server.sanitize_resend_error_field("name\r\nvalue " + "n" * 400, settings["api_key"])
        sanitized_message = server.sanitize_resend_error_field("message\tvalue " + "m" * 400, settings["api_key"])

        self.assertNotIn("\r", sanitized_name)
        self.assertNotIn("\n", sanitized_name)
        self.assertNotIn("\t", sanitized_message)
        self.assertLessEqual(len(sanitized_name), 300)
        self.assertLessEqual(len(sanitized_message), 300)


class PasswordResetResendTests(unittest.TestCase):
    def test_password_reset_uses_resend_and_keeps_the_existing_secure_link(self):
        settings = synthetic_resend_settings()
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "password-reset-test.sqlite3"
            original_db_path = server.DB_PATH
            server.DB_PATH = database
            try:
                server.init_db()
                with server.db_connect() as db:
                    db.execute(
                        "INSERT INTO users(name,email,password_hash,role,email_verified,created_at) VALUES(?,?,?,?,1,?)",
                        ("Test Customer", "customer@example.test", "test-hash", "customer", server.utc_now()),
                    )

                handler = object.__new__(server.Handler)
                handler.client_address = ("127.0.0.1", 12345)
                handler.responses = []
                handler.send_json = lambda body, status=200, headers=None: handler.responses.append((status, body))

                with patch.dict(os.environ, {"ELISHIFA_PUBLIC_URL": "https://store.example.test"}, clear=True), \
                     patch.object(server, "email_settings", return_value=settings), \
                     patch("server.urllib.request.build_opener") as build_opener:
                    build_opener.return_value.open.return_value.__enter__.return_value.status = 200
                    handler.request_password_reset({"email": "customer@example.test"})

                request = build_opener.return_value.open.call_args.args[0]
                payload = json.loads(request.data.decode("utf-8"))
                self.assertEqual(payload["subject"], "Reset your ELISHIFA password")
                self.assertIn("https://store.example.test/reset-password?token=", payload["text"])
                self.assertEqual(payload["to"], ["customer@example.test"])
                self.assertEqual(handler.responses[-1][0], 200)
            finally:
                server.DB_PATH = original_db_path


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
        self.email_settings = patch.object(server, "email_settings", return_value={})
        self.send_email = patch.object(server, "send_verification_email", side_effect=self.capture_code)
        self.email_settings.start()
        self.send_email_mock = self.send_email.start()
        self.addCleanup(self.email_settings.stop)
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
