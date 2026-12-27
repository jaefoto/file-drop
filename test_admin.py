import os
import secrets
import time
import unittest
from http.cookies import SimpleCookie
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from werkzeug.security import generate_password_hash

import test_transfer


ORIGIN = test_transfer.ORIGIN
DOMAIN = urlsplit(ORIGIN).hostname
COOKIE = "__Host-classdrop_admin"


class AdminTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pin = f"0{secrets.randbelow(1000):03d}"
        cls.hashed_pin = generate_password_hash(cls.pin)

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.credential = Path(temporary.name) / "admin-pin.hash"
        self.credential.write_text(self.hashed_pin + "\n")
        environment = patch.dict(os.environ, {
            "CREDENTIALS_DIRECTORY": temporary.name,
            "DROP_SEND_URL": ORIGIN + "/f/send",
        })
        environment.start()
        self.addCleanup(environment.stop)
        test_transfer.TransferTests.setUp(self)

    def login(self, pin, peer="192.0.2.1"):
        return self.sender.post("/f/api/login", base_url=ORIGIN, json={"pin": pin},
                                headers={"Origin": ORIGIN}, environ_overrides={"REMOTE_ADDR": peer})

    def state(self, client):
        return client.get("/f/api/owner?recent=all", base_url=ORIGIN).get_json()

    def test_public_receiver_and_private_sender(self):
        # Another app's cookie on the same host must not grant file administration.
        self.sender.set_cookie("other_session", "a" * 43, domain=DOMAIN)
        with self.sender.get("/f/send", base_url=ORIGIN) as page:
            self.assertEqual(page.status_code, 200)
            self.assertIn(b'type="password"', page.data)
            self.assertNotIn(b'id="upload-form"', page.data)
        self.assertFalse(self.state(self.sender)["authorized"])
        self.assertNotIn("recent", self.state(self.sender))
        self.assertEqual(self.login(self.pin).status_code, 200)
        with self.sender.get("/f/send", base_url=ORIGIN) as page:
            self.assertIn(b'id="upload-form"', page.data)
        receipt = test_transfer.TransferTests.upload(self, [("presentation.txt", b"handout")], owner=False)
        self.assertEqual(receipt.status_code, 201)
        share, = self.state(self.sender)["recent"]
        for path in ("/f/", receipt.json["url"]):
            with self.recipient.get(path, base_url=ORIGIN) as page:
                self.assertEqual(page.status_code, 200)
                self.assertNotIn(b'type="password"', page.data)
        lookup = self.recipient.post("/f/api/lookup", base_url=ORIGIN, json={"code": receipt.json["code"]})
        self.assertEqual(lookup.get_json()["url"], receipt.json["url"])
        listed = self.recipient.get("/f/api/share/" + share["token"], base_url=ORIGIN)
        entry, = listed.get_json()["files"]
        with self.recipient.get(entry["url"], base_url=ORIGIN) as download:
            self.assertEqual(download.data, b"handout")
        self.assertNotIn("recent", self.state(self.recipient))
        self.assertEqual(self.recipient.post("/f/api/upload", base_url=ORIGIN).status_code, 403)
        delete_url = "/f/api/owner/shares/" + share["token"]
        for path in (delete_url, delete_url + "/files/0"):
            self.assertEqual(self.recipient.delete(path, base_url=ORIGIN).status_code, 403)
        self.assertEqual(self.sender.delete(delete_url, base_url=ORIGIN).status_code, 200)

    def test_logout_rejects_former_session_and_cookie_has_browser_protections(self):
        response = self.login(self.pin)
        self.assertEqual(response.get_json(), {"ok": True})
        cookie = SimpleCookie(response.headers["Set-Cookie"])[COOKIE]
        self.assertTrue(cookie["secure"])
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"].lower(), "strict")
        self.assertEqual(cookie["path"], "/")
        self.assertEqual(cookie["domain"], "")
        self.assertEqual(int(cookie["max-age"]), 8 * 3600)
        self.assertTrue(self.state(self.sender)["authorized"])
        logout = self.sender.post("/f/api/logout", base_url=ORIGIN, headers={"Origin": ORIGIN})
        self.assertEqual(logout.get_json(), {"ok": True})
        self.assertFalse(self.state(self.sender)["authorized"])
        self.sender.set_cookie(COOKIE, cookie.value, domain=DOMAIN, secure=True)
        self.assertFalse(self.state(self.sender)["authorized"])

    def test_session_expiry_and_unavailable_credentials(self):
        now = int(time.time())
        with patch("time.time", return_value=now):
            self.assertEqual(self.login(self.pin).status_code, 200)
        with patch("time.time", return_value=now + 8 * 3600 - 1):
            self.assertTrue(self.state(self.sender)["authorized"])
        with patch("time.time", return_value=now + 8 * 3600):
            self.assertFalse(self.state(self.sender)["authorized"])
        self.assertEqual(self.login(self.pin).status_code, 200)
        self.credential.unlink()
        self.assertFalse(self.state(self.sender)["authorized"])
        self.assertNotEqual(self.login(self.pin).status_code, 200)

    def test_login_origin_and_canonical_host(self):
        for base, origin in [(ORIGIN, "https://other.example.test"),
                             ("https://alternate.example.test", "https://alternate.example.test")]:
            with self.subTest(origin=origin):
                response = self.sender.post("/f/api/login", base_url=base, json={"pin": self.pin},
                                            headers={"Origin": origin})
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("Set-Cookie", response.headers)

    def test_failed_logins_throttle_one_peer_and_expire(self):
        now = int(time.time())
        with patch("time.time", return_value=now):
            for _ in range(5):
                self.assertEqual(self.login("9999").status_code, 401)
            blocked = self.login(self.pin)
            self.assertEqual(blocked.status_code, 429)
            self.assertGreater(int(blocked.headers["Retry-After"]), 0)
            self.assertEqual(self.login(self.pin, "192.0.2.2").status_code, 200)
        with patch("time.time", return_value=now + 15 * 60 + 1):
            self.assertEqual(self.login(self.pin).status_code, 200)

    def test_failed_logins_have_a_global_limit(self):
        now = int(time.time())
        with patch("time.time", return_value=now):
            for peer in range(1, 26):
                self.assertEqual(self.login("9999", f"192.0.2.{peer}").status_code, 401)
        with patch("time.time", return_value=now + 15 * 60 + 1):
            blocked = self.login(self.pin, "192.0.2.26")
            self.assertEqual(blocked.status_code, 429)
            self.assertGreater(int(blocked.headers["Retry-After"]), 0)
            self.assertFalse(self.state(self.sender)["authorized"])
        with patch("time.time", return_value=now + 24 * 3600 + 1):
            self.assertEqual(self.login(self.pin, "192.0.2.26").status_code, 200)
