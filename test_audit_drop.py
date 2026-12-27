"""Storage recovery checks with an isolated, synthetic file store."""

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import test_transfer


class RecoveryTests(unittest.TestCase):
    setUp = test_transfer.TransferTests.setUp
    upload = test_transfer.TransferTests.upload

    def test_restart_with_empty_index_preserves_published_files(self):
        response = self.upload([("강의.pdf", b"slides")])
        self.assertEqual(response.status_code, 201)
        service = self.service
        service.DATABASE.write_bytes(b"")
        for _ in range(2):
            # A supervisor may immediately try to start the worker again.
            failed = False
            try:
                service.initialize()
                service.cleanup()
            except sqlite3.DatabaseError:
                failed = True
            self.assertEqual([file.read_bytes() for file in service.BUNDLES.glob("*/file-*")],
                             [b"slides"])
            self.assertTrue(failed, "Missing index should stop startup before cleanup")

    def test_restart_reclaims_uncommitted_bundle_with_intact_index(self):
        service = self.service
        orphan = service.BUNDLES / ("b" * 32)
        orphan.mkdir()
        (orphan / "file-part").write_bytes(b"uncommitted")
        service.initialize()
        service.cleanup()
        self.assertFalse(orphan.exists())

    def test_restart_before_and_at_new_year_expiry(self):
        korean_time = timezone(timedelta(hours=9))
        midnight = int(datetime(2027, 1, 1, tzinfo=korean_time).timestamp())
        service = self.service
        with patch("time.time", return_value=midnight - 86400):
            response = self.upload([("발표.txt", b"notes")], fields={"retention_days": "1"})
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json["expires_at"], midnight)
        for now, expected in ((midnight - 1, 200), (midnight, 404), (midnight + 86400, 404)):
            with patch("time.time", return_value=now):
                service.initialize()
                service.cleanup()
                result = test_transfer.TransferTests.lookup(self, response.json["code"])
                self.assertEqual(result.status_code, expected)
        self.assertEqual(len(list(service.BUNDLES.iterdir())), 0)

    def test_truncated_download_is_not_reported_as_success(self):
        receipt = self.upload([("안내.txt", b"abcdef"), ("빈 파일.txt", b"")]).json
        metadata = test_transfer.TransferTests.share_metadata(self, receipt["url"])
        full, empty = metadata.json["files"]
        with self.recipient.get(empty["url"]) as response:
            self.assertEqual((response.status_code, response.data), (200, b""))
        with self.recipient.get(full["url"], headers={"Range": "bytes=0-1"}) as response:
            self.assertEqual((response.status_code, response.data), (206, b"ab"))
        blob, = [p for p in self.service.BUNDLES.glob("*/file-*") if p.stat().st_size]
        blob.write_bytes(b"abc")
        for headers in ({}, {"Range": "bytes=0-1"}):
            with self.subTest(headers=headers), self.recipient.get(full["url"], headers=headers) as response:
                self.assertEqual(response.status_code, 404)
