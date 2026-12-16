import hashlib
import io
import json
import secrets
import tempfile
import time
import unittest
from email.message import Message
from pathlib import Path

import server


class HandlerHarness:
    def __init__(self, session_value=None):
        self.headers = Message()
        if session_value:
            self.headers["Cookie"] = f"elishifa_session={session_value}"
        self.sent = None
        self.path = "/"
        self.response_status = None
        self.response_headers = {}
        self.wfile = io.BytesIO()
        self.rfile = io.BytesIO()

    def set_json_request(self, path, payload):
        body = json.dumps(payload).encode("utf-8")
        self.path = path
        self.headers["Content-Type"] = "application/json"
        self.headers["Content-Length"] = str(len(body))
        self.rfile = io.BytesIO(body)

    def send_json(self, data, status=200, headers=None):
        self.sent = (status, data, headers)

    def read_json(self):
        return server.Handler.read_json(self)

    def static_file(self, url_path, cache=True):
        return server.Handler.static_file(self, url_path, cache=cache)

    def session(self):
        return server.Handler.session(self)

    def update_customer_profile(self, data):
        return server.Handler.update_customer_profile(self, data)

    def register(self, data):
        return server.Handler.register(self, data)

    def login(self, data):
        return server.Handler.login(self, data)

    def make_session(self, user_id):
        return server.Handler.make_session(self, user_id)

    def clear_session(self):
        return server.Handler.clear_session(self)

    def require_user(self, admin=False):
        return server.Handler.require_user(self, admin=admin)

    def send_response(self, status):
        self.response_status = status

    def send_header(self, key, value):
        self.response_headers[key] = value

    def end_headers(self):
        pass


class CustomerAccountApiTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.original_db_path = server.DB_PATH
        self.original_upload_dir = server.UPLOAD_DIR
        server.DB_PATH = Path(self.tempdir.name) / "customer-account-test.sqlite3"
        server.UPLOAD_DIR = Path(self.tempdir.name) / "uploads"
        server.init_db()

        # Dummy session tokens and invalid hash markers are confined to this temporary SQLite test database.
        self.customer_session_fixture = "customer-test-session"
        self.other_customer_session_fixture = "other-customer-test-session"
        self.admin_session_fixture = "admin-test-session"
        # These synthetic accounts and orders exist only in the disposable test database.
        with server.db_connect() as db:
            self.customer_id = db.execute(
                "INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)",
                ("Original Customer", "customer@example.test", "test-hash", "customer", server.utc_now()),
            ).lastrowid
            self.other_customer_id = db.execute(
                "INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)",
                ("Other Customer", "other@example.test", "test-hash", "customer", server.utc_now()),
            ).lastrowid
            self.admin_id = db.execute(
                "INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)",
                ("Store Admin", "admin@example.test", "test-hash", "admin", server.utc_now()),
            ).lastrowid
            for user_id, token in (
                (self.customer_id, self.customer_session_fixture),
                (self.other_customer_id, self.other_customer_session_fixture),
                (self.admin_id, self.admin_session_fixture),
            ):
                digest = hashlib.sha256(token.encode()).hexdigest()
                db.execute(
                    "INSERT INTO sessions(token_hash,user_id,expires_at) VALUES(?,?,?)",
                    (digest, user_id, int(time.time()) + 3600),
                )
            for reference, user_id, email in (
                ("ORDER-CUSTOMER", self.customer_id, "customer@example.test"),
                ("ORDER-OTHER", self.other_customer_id, "other@example.test"),
            ):
                db.execute(
                    "INSERT INTO orders(reference,user_id,customer_name,email,phone,address,country,status,currency,total_cents,items_json,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (reference, user_id, "Test Customer", email, "", "", "", "received", "USD", None, "[]", server.utc_now()),
                )

    def tearDown(self):
        server.DB_PATH = self.original_db_path
        server.UPLOAD_DIR = self.original_upload_dir
        self.tempdir.cleanup()

    def test_customer_profile_update_is_scoped_and_keeps_email_read_only(self):
        handler = HandlerHarness(self.customer_session_fixture)
        handler.set_json_request(
            "/api/account/profile",
            {"first_name": "Updated", "last_name": "Buyer", "country": "Nigeria", "phone": "+234 555", "email": "changed@example.test", "user_id": self.admin_id},
        )
        server.Handler.do_PUT(handler)
        self.assertEqual(handler.sent[0], 200)
        self.assertEqual(handler.sent[1]["user"]["email"], "customer@example.test")
        self.assertNotIn("password_hash", handler.sent[1]["user"])
        with server.db_connect() as db:
            customer = db.execute("SELECT name,email,country,phone FROM users WHERE id=?", (self.customer_id,)).fetchone()
            other = db.execute("SELECT name,email,country,phone FROM users WHERE id=?", (self.other_customer_id,)).fetchone()
            admin = db.execute("SELECT name,email FROM users WHERE id=?", (self.admin_id,)).fetchone()
        self.assertEqual(tuple(customer), ("Updated Buyer", "customer@example.test", "Nigeria", "+234 555"))
        self.assertEqual(tuple(other), ("Other Customer", "other@example.test", "", ""))
        self.assertEqual(tuple(admin), ("Store Admin", "admin@example.test"))

    def test_profile_update_requires_customer_session(self):
        unauthenticated = HandlerHarness()
        server.Handler.update_customer_profile(unauthenticated, {"first_name": "No", "last_name": "Session"})
        self.assertEqual(unauthenticated.sent[0], 401)
        administrator = HandlerHarness(self.admin_session_fixture)
        server.Handler.update_customer_profile(administrator, {"first_name": "No", "last_name": "Admin"})
        self.assertEqual(administrator.sent[0], 403)

    def test_account_orders_are_limited_to_customer_sessions_and_ownership(self):
        handler = HandlerHarness(self.customer_session_fixture)
        server.Handler.api_get(handler, "/api/account/orders", {})
        self.assertEqual(handler.sent[0], 200)
        self.assertEqual([order["reference"] for order in handler.sent[1]], ["ORDER-CUSTOMER"])

        administrator = HandlerHarness(self.admin_session_fixture)
        server.Handler.api_get(administrator, "/api/account/orders", {})
        self.assertEqual(administrator.sent[0], 403)

        unauthenticated = HandlerHarness()
        server.Handler.api_get(unauthenticated, "/api/account/orders", {})
        self.assertEqual(unauthenticated.sent[0], 401)

    def test_existing_order_tracking_still_matches_reference_and_email(self):
        handler = HandlerHarness()
        server.Handler.api_get(handler, "/api/track/ORDER-CUSTOMER", {"email": ["customer@example.test"]})
        self.assertEqual(handler.sent[0], 200)
        self.assertEqual(handler.sent[1]["reference"], "ORDER-CUSTOMER")

        mismatch = HandlerHarness()
        server.Handler.api_get(mismatch, "/api/track/ORDER-CUSTOMER", {"email": ["other@example.test"]})
        self.assertEqual(mismatch.sent[0], 404)

    def test_public_homepage_remains_available_without_a_session(self):
        handler = HandlerHarness()
        handler.path = "/home"
        server.Handler.do_GET(handler)
        self.assertEqual(handler.response_status, 200)
        self.assertIn(b"/styles.css", handler.wfile.getvalue())

    def test_profile_update_rejects_missing_first_name_without_writing(self):
        handler = HandlerHarness(self.customer_session_fixture)
        with self.assertRaises(ValueError):
            server.Handler.update_customer_profile(handler, {"first_name": "", "last_name": "Buyer"})
        with server.db_connect() as db:
            customer = db.execute("SELECT name FROM users WHERE id=?", (self.customer_id,)).fetchone()
        self.assertEqual(customer["name"], "Original Customer")

    def test_account_entry_serves_the_sign_in_shell_without_a_session(self):
        handler = HandlerHarness()
        handler.path = "/my-account"
        server.Handler.do_GET(handler)
        self.assertEqual(handler.response_status, 200)
        self.assertIn(b"app.js?v=customer-portal-20261216", handler.wfile.getvalue())

    def test_every_nested_customer_page_requires_customer_access(self):
        routes = sorted(path for path in server.PAGE_PATHS if path.startswith("/my-account/"))
        self.assertEqual(len(routes), 7)
        for route in routes:
            with self.subTest(route=route):
                unauthenticated = HandlerHarness()
                unauthenticated.path = route
                server.Handler.do_GET(unauthenticated)
                self.assertEqual(unauthenticated.response_status, 302)
                self.assertEqual(unauthenticated.response_headers.get("Location"), "/my-account")

                administrator = HandlerHarness(self.admin_session_fixture)
                administrator.path = route
                server.Handler.do_GET(administrator)
                self.assertEqual(administrator.response_status, 302)

                customer = HandlerHarness(self.customer_session_fixture)
                customer.path = route
                server.Handler.do_GET(customer)
                self.assertEqual(customer.response_status, 200)
                self.assertIn(b"customer-portal-20261216", customer.wfile.getvalue())

    def test_registration_login_and_logout_keep_existing_session_flow(self):
        # This throwaway passphrase only tests a temporary SQLite account and is never a production credential.
        password = secrets.token_urlsafe(24)
        registration = HandlerHarness()
        registration.set_json_request("/api/register", {
            "name": "Test-Only Customer", "email": "new-customer@example.test", "password": password,
            "country": "Nigeria", "phone": "+234 555",
        })
        server.Handler.do_POST(registration)
        self.assertEqual(registration.sent[0], 201)
        self.assertNotIn("password_hash", registration.sent[1]["user"])
        self.assertIn("HttpOnly", registration.sent[2]["Set-Cookie"])
        with server.db_connect() as db:
            created = db.execute("SELECT * FROM users WHERE email=?", ("new-customer@example.test",)).fetchone()
        self.assertTrue(server.password_matches(password, created["password_hash"]))

        login = HandlerHarness()
        login.set_json_request("/api/login", {"email": "new-customer@example.test", "password": password})
        server.Handler.do_POST(login)
        self.assertEqual(login.sent[0], 200)
        self.assertEqual(login.sent[1]["user"]["role"], "customer")
        self.assertIn("HttpOnly", login.sent[2]["Set-Cookie"])

        logout = HandlerHarness(self.customer_session_fixture)
        logout.set_json_request("/api/logout", {})
        server.Handler.do_POST(logout)
        self.assertEqual(logout.sent[0], 200)
        with server.db_connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sessions WHERE token_hash=?", (hashlib.sha256(self.customer_session_fixture.encode()).hexdigest(),)).fetchone())


if __name__ == "__main__":
    unittest.main()
