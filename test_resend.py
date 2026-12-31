import errno
import io
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_transfer


SEND_ID = "0f8c2d6e-5b1a-4c3e-9d7f-2a6b8e4c1d90"


class ResendTests(unittest.TestCase):
    """A sender whose upload response was lost sends the same selection again."""

    setUp = test_transfer.TransferTests.setUp
    share_metadata = test_transfer.TransferTests.share_metadata

    def send(self, files, upload_id=SEND_ID, client=None, fields=None):
        data = {"files": [(io.BytesIO(content), name) for name, content in files]}
        data.update(fields or {})
        headers = {"Origin": test_transfer.ORIGIN}
        if upload_id is not None:
            headers["X-Upload-Id"] = upload_id
        with patch.object(self.service, "is_owner", return_value=True):
            return (client or self.sender).post(
                "/f/api/upload", base_url=test_transfer.ORIGIN, data=data, headers=headers
            )

    def stored(self):
        with self.service.database() as db:
            shares = db.execute("SELECT COUNT(*) FROM shares").fetchone()[0]
        return shares, len(list(self.service.BUNDLES.iterdir()))

    def test_resend_after_lost_response_returns_the_first_receipt(self):
        first = self.send([("발표.pdf", b"slides")], fields={"retention_days": "7"})
        self.assertEqual(first.status_code, 201)
        again = self.send([("발표.pdf", b"slides")], fields={"retention_days": "7"})
        self.assertIn(again.status_code, {200, 201})
        self.assertEqual(again.get_json(), first.get_json())
        self.assertEqual(self.stored(), (1, 1))
        files = self.share_metadata(first.get_json()["url"]).get_json()["files"]
        self.assertEqual([entry["name"] for entry in files], ["발표.pdf"])

    def test_new_selection_and_old_clients_still_publish_separately(self):
        first = self.send([("하나.pdf", b"1")])
        other = self.send([("둘.pdf", b"2")], upload_id="a" * 22)
        legacy = self.send([("셋.pdf", b"3")], upload_id=None)
        legacy_again = self.send([("셋.pdf", b"3")], upload_id=None)
        codes = {response.get_json()["code"] for response in (first, other, legacy, legacy_again)}
        self.assertEqual(len(codes), 4)
        self.assertEqual(self.stored(), (4, 4))

    def test_resend_after_delete_or_expiry_publishes_again(self):
        first = self.send([("발표.pdf", b"slides")], fields={"retention_days": "1"}).get_json()
        token = first["url"].rsplit("/", 1)[1]
        with patch.object(self.service, "is_owner", return_value=True):
            deleted = self.sender.delete(f"/f/api/owner/shares/{token}", base_url=test_transfer.ORIGIN,
                                         headers={"Origin": test_transfer.ORIGIN})
        self.assertEqual(deleted.status_code, 200)
        second = self.send([("발표.pdf", b"slides")], fields={"retention_days": "1"})
        self.assertEqual(second.status_code, 201)
        self.assertNotEqual(second.get_json()["url"], first["url"])
        with patch.object(self.service.time, "time", return_value=second.get_json()["expires_at"]):
            third = self.send([("발표.pdf", b"slides")], fields={"retention_days": "1"})
        self.assertEqual(third.status_code, 201)
        self.assertNotEqual(third.get_json()["url"], second.get_json()["url"])
        self.assertEqual(self.stored(), (1, 1))

    def test_resend_expires_between_cleanup_and_receipt_lookup(self):
        files = [("자료.pdf", b"slides")]
        first = self.send(files).get_json()
        cleanup = self.service.cleanup_locked

        def cross_expiry():
            cleanup()
            clock.return_value = first["expires_at"]

        with patch("time.time", return_value=first["expires_at"] - 1) as clock, \
                patch.object(self.service, "cleanup_locked", side_effect=cross_expiry):
            again = self.send(files)
        self.assertEqual(again.status_code, 201)
        self.assertNotEqual(again.get_json()["url"], first["url"])
        self.assertEqual(self.stored(), (1, 1))

    def test_resend_while_first_attempt_is_still_storing_publishes_once(self):
        started, release = threading.Event(), threading.Event()
        original = self.service.filename_for

        def slow_first_file(part):
            if not started.is_set():
                started.set()
                release.wait(5)
            return original(part)

        clients = [self.service.app.test_client() for _ in range(2)]
        with patch.object(self.service, "filename_for", side_effect=slow_first_file), \
                ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.send, [("발표.pdf", b"slides")], client=clients[0])
            self.assertTrue(started.wait(5))
            second = pool.submit(self.send, [("발표.pdf", b"slides")], client=clients[1])
            release.set()
            responses = [first.result(timeout=10), second.result(timeout=10)]
        self.assertEqual(responses[0].get_json(), responses[1].get_json())
        self.assertEqual(self.stored(), (1, 1))

    def test_resend_is_not_refused_by_the_space_its_first_attempt_used(self):
        first = self.send([("발표.pdf", b"slides")])
        self.assertEqual(first.status_code, 201)
        # The first attempt took the last free space, so any new upload is refused.
        with patch.object(self.service, "QUOTA", -self.service.MIB):
            self.assertEqual(self.send([("새.pdf", b"new")], upload_id="b" * 22).status_code, 507)
            again = self.send([("발표.pdf", b"slides")])
        self.assertEqual(again.get_json(), first.get_json())
        self.assertEqual(self.stored(), (1, 1))

    def test_failed_first_attempt_can_be_resent_with_the_same_id(self):
        self.service.app.config["PROPAGATE_EXCEPTIONS"] = False
        full = OSError(errno.ENOSPC, "fixture: volume full")
        with patch.object(self.service.tempfile, "NamedTemporaryFile", side_effect=full):
            failed = self.send([("발표.pdf", b"slides")])
        self.assertEqual(failed.status_code, 507)
        self.assertEqual(self.stored(), (0, 0))
        again = self.send([("발표.pdf", b"slides")])
        self.assertEqual(again.status_code, 201)
        self.assertEqual(self.stored(), (1, 1))

    def test_malformed_upload_id_stores_nothing(self):
        for value in ("short", "a" * 65, "../" + "a" * 20, "a" * 20 + " "):
            with self.subTest(value=value):
                response = self.send([("발표.pdf", b"slides")], upload_id=value)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.stored(), (0, 0))


if __name__ == "__main__":
    unittest.main()
