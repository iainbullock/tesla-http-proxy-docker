"""Mock Tesla endpoints, exercise setup routes and real OpenSSL key parsing."""
import base64
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tesla_http_proxy" / "app"))
import run


def response(status, payload=None, content=b""):
    return SimpleNamespace(status_code=status, ok=200 <= status < 300,
                           json=lambda: payload, content=content)


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        self.args = SimpleNamespace(client_id="example", client_secret="secret-fixture",
                                    domain="fleet.example.net", proxy_host="proxy.local",
                                    region="Europe, Middle East, Africa", scopes=run.DEFAULT_SCOPES,
                                    mode="setup")
        self.private = subprocess.check_output(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout"])
        self.public = subprocess.check_output(["openssl", "pkey", "-pubout"], input=self.private)
        self.der = run.canonical_public_key(self.public)
        self.public_path = self.data / "public.pem"
        self.public_path.write_bytes(self.public)
        self.shutdown = Mock()
        self.app = run.create_app(self.args, self.data, self.public_path, self.shutdown)
        self.app.testing = True
        self.client = self.app.test_client()
        self.base = "https://fleet.example.net"

    def tearDown(self):
        self.temp.cleanup()

    def login(self):
        password = (self.data / "setup_password").read_text()
        result = self.client.post("/login", data={"password": password}, base_url=self.base)
        self.assertEqual(result.status_code, 302)
        with self.client.session_transaction(base_url=self.base) as cookie:
            return cookie["csrf"]

    def post(self, path, csrf):
        return self.client.post(path, data={"csrf": csrf}, base_url=self.base)

    def register(self, csrf):
        with patch.object(run, "register_partner") as register:
            self.assertEqual(self.post("/register-partner-account", csrf).status_code, 302)
            register.assert_called_once()

    def authorize(self, csrf):
        result = self.post("/authorize", csrf)
        self.assertEqual(result.status_code, 302)
        parsed = urlsplit(result.location)
        self.assertEqual(parsed.netloc, "auth.tesla.com")
        query = parse_qs(parsed.query)
        self.assertIn("vehicle_location", query["scope"][0])
        return query["state"][0]

    def test_public_key_encodings(self):
        self.assertEqual(run.canonical_public_key(base64.b64encode(self.der)), self.der)
        self.assertEqual(run.canonical_public_key(self.der[-65:].hex().encode()), self.der)
        self.assertEqual(run.openssl_public(self.private, private=True), self.der)
        with self.assertRaises(run.SetupError):
            run.canonical_public_key(b"invalid")
        with self.assertRaises(run.SetupError):
            run.canonical_public_key(self.public + self.private)

    def test_file_backed_signing_key(self):
        key_path = self.data / "signing key.pem"
        key_path.write_bytes(self.private)
        self.assertEqual(run.signing_public_key(str(key_path)), self.der)
        self.args.key_file = str(key_path)
        csrf = self.login()
        with patch.object(run.requests, "get", side_effect=[response(200, content=self.public),
                                                               response(404),
                                                               response(200, {"response": {"public_key": self.public.decode()}})]), \
             patch.object(run.requests, "post", side_effect=[response(200, {"access_token": "partner"}), response(200)]):
            self.assertEqual(self.post("/register-partner-account", csrf).status_code, 302)
        other = self.data / "other-key.pem"
        other.write_bytes(subprocess.check_output(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout"]))
        with self.assertRaises(run.SetupError):
            run.register_partner(self.args, self.public_path, str(other))

    def test_file_backed_key_rejects_other_curves(self):
        key_path = self.data / "signing.pem"
        for curve in ("secp256k1", "secp384r1"):
            with self.subTest(curve=curve):
                key_path.write_bytes(subprocess.check_output(["openssl", "ecparam", "-name", curve, "-genkey", "-noout"]))
                with self.assertRaises(run.SetupError):
                    run.signing_public_key(str(key_path))

    def test_partner_registration_and_lookup(self):
        with patch.object(run, "signing_public_key", return_value=self.der), \
             patch.object(run.requests, "get", side_effect=[response(200, content=self.public), response(404),
                 response(200, {"response": {"public_key": base64.b64encode(self.der).decode()}})]) as get, \
             patch.object(run.requests, "post", side_effect=[response(200, {"access_token": "partner"}), response(200)]) as post:
            run.register_partner(self.args, self.public_path)
            self.assertEqual(get.call_count, 3)
            self.assertEqual(post.call_count, 2)
            self.assertEqual(post.call_args_list[0].args[0], run.TOKEN_URL)
            self.assertEqual(post.call_args_list[1].kwargs["json"], {"domain": self.args.domain})

    def test_existing_registration_is_idempotent(self):
        with patch.object(run, "signing_public_key", return_value=self.der), \
             patch.object(run.requests, "get", side_effect=[response(200, content=self.public),
                 response(200, {"response": {"public_key": self.public.decode()}})]), \
             patch.object(run.requests, "post", return_value=response(200, {"access_token": "partner"})) as post:
            run.register_partner(self.args, self.public_path)
            post.assert_called_once()

    def test_mismatched_public_key_stops_before_registration(self):
        other = subprocess.check_output(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout"])
        other_der = run.openssl_public(other, private=True)
        with patch.object(run, "signing_public_key", return_value=other_der), patch.object(run.requests, "post") as post:
            with self.assertRaises(run.SetupError):
                run.register_partner(self.args, self.public_path)
            post.assert_not_called()
        with patch.object(run, "signing_public_key", return_value=self.der), \
             patch.object(run.requests, "get", return_value=response(200, content=base64.b64encode(other_der))), \
             patch.object(run.requests, "post") as post:
            with self.assertRaises(run.SetupError):
                run.register_partner(self.args, self.public_path)
            post.assert_not_called()

    def test_registered_key_mismatch_refuses_to_overwrite(self):
        other = subprocess.check_output(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout"])
        other_der = run.openssl_public(other, private=True)
        with patch.object(run, "signing_public_key", return_value=self.der), \
             patch.object(run.requests, "get", side_effect=[response(200, content=self.public),
                 response(200, {"response": {"public_key": base64.b64encode(other_der).decode()}})]), \
             patch.object(run.requests, "post", return_value=response(200, {"access_token": "partner"})) as post:
            with self.assertRaises(run.SetupError):
                run.register_partner(self.args, self.public_path)
            post.assert_called_once()

    def test_setup_guard_and_state_replay(self):
        self.assertEqual(self.post("/register-partner-account", "bad").status_code, 403)
        self.assertEqual(self.client.get("/shutdown", base_url=self.base).status_code, 405)
        csrf = self.login()
        self.assertEqual(self.post("/register-partner-account", "wrong").status_code, 403)
        self.assertEqual(self.post("/authorize", csrf).status_code, 400)
        self.register(csrf)
        state = self.authorize(csrf)
        with patch.object(run, "token_exchange", return_value={"access_token": "test-access", "refresh_token": "test-refresh"}) as exchange:
            self.assertEqual(self.client.get("/callback?state=wrong&code=fixture", base_url=self.base).status_code, 400)
            exchange.assert_not_called()
            result = self.client.get(f"/callback?state={state}&code=fixture", base_url=self.base)
            self.assertEqual(result.status_code, 200)
            self.assertNotIn(b"test-refresh", result.data)
            self.assertEqual((self.data / "refresh_token").read_text(), "test-refresh")
            self.assertEqual(os.stat(self.data / "refresh_token").st_mode & 0o777, 0o600)
            self.assertEqual(self.client.get(f"/callback?state={state}&code=fixture", base_url=self.base).status_code, 400)
            exchange.assert_called_once()
        with patch.object(run.threading, "Timer"):
            self.assertEqual(self.post("/shutdown", csrf).status_code, 200)
        self.assertTrue((self.data / "setup_complete").exists())
        self.assertFalse((self.data / "setup_password").exists())

    def test_invalid_token_response_preserves_previous_tokens(self):
        (self.data / "refresh_token").write_text("previous")
        csrf = self.login()
        self.register(csrf)
        state = self.authorize(csrf)
        with patch.object(run, "token_exchange", return_value={"access_token": "access-only"}):
            self.assertEqual(self.client.get(f"/callback?state={state}&code=fixture", base_url=self.base).status_code, 400)
        self.assertEqual((self.data / "refresh_token").read_text(), "previous")
        self.assertEqual(self.post("/shutdown", csrf).status_code, 400)

    def test_reauth_does_not_require_partner_registration(self):
        self.args.mode = "reauth"
        csrf = self.login()
        self.authorize(csrf)


if __name__ == "__main__":
    unittest.main()
