import importlib.util
import io
import os
import sys
import tempfile
import time
import unicodedata
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

from werkzeug.http import parse_options_header


ORIGIN = "https://class.example.test"
PROJECT = Path(__file__).resolve().parent


class TransferTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.storage = Path(temporary.name)
        environment = patch.dict(os.environ, {"DROP_DATA": temporary.name})
        environment.start()
        self.addCleanup(environment.stop)

        spec = importlib.util.spec_from_file_location("app", PROJECT / "app.py")
        self.service = importlib.util.module_from_spec(spec)
        modules = patch.dict(sys.modules, {"app": self.service})
        modules.start()
        self.addCleanup(modules.stop)
        # Run expiry deterministically rather than leaving a worker on the test directory.
        with patch("threading.Thread.start"):
            spec.loader.exec_module(self.service)
        self.service.app.config.update(TESTING=True)
        self.sender = self.service.app.test_client()
        self.recipient = self.service.app.test_client()

    def upload(self, files, owner=True, *, fields=None):
        data = {"files": [(io.BytesIO(content), name) for name, content in files]}
        if fields:
            data.update(fields)
        authorization = patch.object(self.service, "is_owner", return_value=True) if owner else nullcontext()
        with authorization:
            return self.sender.post(
                "/f/api/upload", base_url=ORIGIN, data=data, headers={"Origin": ORIGIN}
            )

    def lookup(self, code):
        return self.recipient.post(
            "/f/api/lookup", base_url=ORIGIN, json={"code": code}, headers={"Origin": ORIGIN}
        )

    def share_metadata(self, url):
        prefix = "/f/s/"
        self.assertTrue(url.startswith(prefix), url)
        token = url[len(prefix):]
        return self.recipient.get("/f/api/share/" + token, base_url=ORIGIN)

    def test_files_arrive_intact_for_recipient_without_login(self):
        files = [
            ("발표 1일차.pptx", b"first presentation fixture"),
            ("질문과 답.pdf", b"\x00\x01second document fixture\xff"),
        ]
        started = int(time.time())
        upload = self.upload(files)
        self.assertEqual(upload.status_code, 201, upload.get_data(as_text=True))
        receipt = upload.get_json()
        self.assertRegex(receipt["code"], r"^[0-9]{4}$")
        retention_seconds = 72 * 60 * 60
        self.assertLessEqual(started + retention_seconds, receipt["expires_at"])
        self.assertLessEqual(receipt["expires_at"], int(time.time()) + retention_seconds)
        with patch.object(self.service, "is_owner", return_value=False):
            lookup = self.lookup(receipt["code"])
            self.assertEqual(lookup.status_code, 200)
            self.assertEqual(lookup.get_json()["url"], receipt["url"])
            metadata = self.share_metadata(receipt["url"])
            self.assertEqual(metadata.status_code, 200)
            self.assertEqual(metadata.get_json()["expires_at"], receipt["expires_at"])
            entries = {entry["name"]: entry for entry in metadata.get_json()["files"]}
            self.assertCountEqual(entries, [name for name, _ in files])
            for name, expected in files:
                with self.subTest(name=name):
                    entry = entries[name]
                    self.assertEqual(entry["size"], len(expected))
                    with self.recipient.get(entry["url"], base_url=ORIGIN) as result:
                        self.assertEqual(result.status_code, 200)
                        self.assertEqual(result.get_data(), expected)
                        self.assertEqual(result.mimetype, "application/octet-stream")
                        disposition = result.headers["Content-Disposition"]
                        self.assertTrue(disposition.startswith("attachment"))
                        self.assertIn(name, unquote(disposition))
                        self.assertEqual(result.headers["X-Content-Type-Options"], "nosniff")

    def test_unicode_filenames_survive_upload_listing_and_download(self):
        names = {
            "long Hangul": "수업발표자료" * 17 + ".pptx",
            "decomposed Hangul": unicodedata.normalize("NFD", "학기말발표" * 8 + ".pdf"),
            "emoji with joiner": "발표 자료 👩‍💻.pdf",
        }
        for case, name in names.items():
            with self.subTest(case=case):
                content = f"presentation fixture: {case}".encode()
                response = self.upload([(name, content)])
                self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
                metadata = self.share_metadata(response.get_json()["url"])
                self.assertEqual(metadata.status_code, 200)
                entry, = metadata.get_json()["files"]
                expected = unicodedata.normalize("NFC", name)
                self.assertEqual(unicodedata.normalize("NFC", entry["name"]), expected)
                with self.recipient.get(entry["url"], base_url=ORIGIN) as download:
                    self.assertEqual(download.status_code, 200)
                    self.assertEqual(download.get_data(), content)
                    disposition, options = parse_options_header(download.headers["Content-Disposition"])
                    self.assertEqual(disposition, "attachment")
                    self.assertEqual(unicodedata.normalize("NFC", options["filename"]), expected)

    def test_upload_requires_owner(self):
        result = self.upload([("발표.pdf", b"test")], owner=False)
        self.assertEqual(result.status_code, 403)

    def test_two_gib_limit_counts_combined_file_bytes(self):
        self.assertEqual(self.service.MAX_BYTES, 2 * 1024**3)
        self.assertEqual(self.service.QUOTA, 20 * 1024**3)
        self.assertGreater(self.service.app.config["MAX_CONTENT_LENGTH"], self.service.MAX_BYTES)
        # Exercise the real parser and byte accounting with a smaller fixture.
        with patch.object(self.service, "MAX_BYTES", 32):
            too_large = self.upload([("A.txt", b"a" * 17), ("B.txt", b"b" * 16)])
            self.assertEqual(too_large.status_code, 413)
            self.assertEqual(list((self.storage / "bundles").iterdir()), [])
            exact = self.upload([("A.txt", b"a" * 17), ("B.txt", b"b" * 15)])
            self.assertEqual(exact.status_code, 201)
        files = self.share_metadata(exact.get_json()["url"]).get_json()["files"]
        self.assertEqual([file["size"] for file in files], [17, 15])

    def test_filling_remaining_quota_ignores_multipart_overhead(self):
        with patch.object(self.service, "QUOTA", 13), patch.object(self.service, "MAX_BYTES", 10):
            self.assertEqual(self.upload([("기존.txt", b"abc")]).status_code, 201)
            full = self.upload([("A.txt", b"1234"), ("B.txt", b"567890")], fields={"retention_days": "7"})
            self.assertEqual(full.status_code, 201)
            self.assertEqual(self.upload([("초과.txt", b"x")]).status_code, 507)
        with self.service.database() as db:
            self.assertEqual(db.execute("SELECT SUM(size) FROM files").fetchone()[0], 13)
        self.assertEqual(len(list((self.storage / "bundles").iterdir())), 2)

    def test_custom_retention_expiry_applies_to_code_listing_and_download(self):
        started = int(time.time())
        receipts = {}
        with patch.object(self.service.time, "time", return_value=started):
            for days in (1, 7, 30):
                response = self.upload([("기한.txt", b"test")], fields={"retention_days": str(days)})
                self.assertEqual(response.status_code, 201)
                receipt = response.get_json()
                self.assertEqual(receipt["expires_at"], started + days * 86400)
                metadata = self.share_metadata(receipt["url"]).get_json()
                self.assertEqual(metadata["expires_at"], receipt["expires_at"])
                receipts[days] = (receipt, metadata["files"][0]["url"])
        for days, (receipt, file_url) in receipts.items():
            with self.subTest(days=days):
                with patch.object(self.service.time, "time", return_value=receipt["expires_at"] - 1):
                    self.assertEqual(self.lookup(receipt["code"]).status_code, 200)
                    with self.recipient.get(file_url) as download:
                        self.assertEqual(download.get_data(), b"test")
                with patch.object(self.service.time, "time", return_value=receipt["expires_at"]):
                    self.assertEqual(self.lookup(receipt["code"]).status_code, 404)
                    self.assertEqual(self.share_metadata(receipt["url"]).status_code, 404)
                    self.assertEqual(self.recipient.get(file_url).status_code, 404)
                    self.service.cleanup()
                    self.assertFalse((self.storage / "bundles" / receipt["url"].rsplit("/", 1)[1]).exists())

    def test_invalid_or_repeated_retention_and_unknown_fields_do_not_publish(self):
        bad_fields = [{"retention_days": value} for value in ("", "0", "-1", "31", "1.5", "today", ["3", "3"])]
        bad_fields.append({"retention_days": "3", "other": "1"})
        for fields in bad_fields:
            with self.subTest(fields=fields):
                self.assertEqual(self.upload([("수업.txt", b"test")], fields=fields).status_code, 400)
        with self.service.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM shares").fetchone()[0], 0)
        self.assertEqual(list((self.storage / "bundles").iterdir()), [])

    def test_retention_field_allows_full_fifteen_file_transfer(self):
        files = [(f"수업{index}.txt", b"data") for index in range(15)]
        response = self.upload(files, fields={"retention_days": "30"})
        self.assertEqual(response.status_code, 201)
        entries = self.share_metadata(response.get_json()["url"]).get_json()["files"]
        self.assertEqual([entry["name"] for entry in entries], [name for name, _ in files])

    def test_new_code_keeps_leading_zeroes_and_retries_active_collision(self):
        with patch.object(self.service.secrets, "randbelow", side_effect=[7, 7, 8]):
            original = self.upload([("첫번째.pdf", b"first")])
            later = self.upload([("두번째.pdf", b"second")])
        for response, expected in ((original, "0007"), (later, "0008")):
            self.assertEqual(response.status_code, 201)
            receipt = response.get_json()
            self.assertEqual(receipt["code"], expected)
            result = self.lookup(expected)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.get_json()["url"], receipt["url"])
        self.assertNotEqual(original.get_json()["url"], later.get_json()["url"])

    def test_legacy_eight_digit_code_still_works_until_expiry(self):
        legacy = self.upload([("기존.txt", b"previous")]).get_json()
        legacy_code = "00000042"
        with self.service.database() as db:
            db.execute("UPDATE shares SET code=? WHERE code=?", (legacy_code, legacy["code"]))
        with patch.object(self.service.secrets, "randbelow", side_effect=[42, 43]):
            new = self.upload([("새자료.txt", b"current")]).get_json()
        for code, expected in ((legacy_code, legacy), ("0042", new)):
            result = self.lookup(code)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.get_json()["url"], expected["url"])
        with self.service.database() as db:
            db.execute("UPDATE shares SET expires_at=0 WHERE code=?", (legacy_code,))
        self.assertEqual(self.lookup(legacy_code).status_code, 404)
        self.assertEqual(self.lookup("0042").status_code, 200)

    def test_invalid_code_error_omits_legacy_code_instructions(self):
        for code in ["123", "5" * 1025]:
            response = self.lookup(code)
            self.assertEqual(response.status_code, 400)
            self.assertNotIn("8자리", response.get_json()["error"])

    def test_unsupported_files_are_rejected(self):
        result = self.upload([("notes.pdf", b"test"), ("unsupported.exe", b"test")])
        self.assertEqual(result.status_code, 400)
        with self.service.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM shares").fetchone()[0], 0)
        self.assertEqual(list((self.storage / "bundles").iterdir()), [])

    def test_expired_share_becomes_unavailable_and_is_cleaned(self):
        result = self.upload([("발표.txt", b"expiry fixture")])
        self.assertEqual(result.status_code, 201)
        share = result.get_json()
        metadata = self.share_metadata(share["url"])
        self.assertEqual(metadata.status_code, 200)
        file_url = metadata.get_json()["files"][0]["url"]
        with self.service.database() as db:
            db.execute("UPDATE shares SET expires_at = 0")

        self.assertEqual(self.lookup(share["code"]).status_code, 404)
        self.assertEqual(self.share_metadata(share["url"]).status_code, 404)
        self.assertEqual(self.recipient.get(file_url, base_url=ORIGIN).status_code, 404)
        self.service.cleanup()
        with self.service.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM shares").fetchone()[0], 0)
        self.assertEqual(list((self.storage / "bundles").iterdir()), [])

    def test_repeated_invalid_codes_are_limited(self):
        for _ in range(10):
            self.assertEqual(self.lookup("0000").status_code, 404)
        self.assertEqual(self.lookup("0000").status_code, 429)


if __name__ == "__main__":
    unittest.main()
