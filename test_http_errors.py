import unittest

import test_transfer


class ErrorResponseTests(unittest.TestCase):
    setUp = test_transfer.TransferTests.setUp
    upload = test_transfer.TransferTests.upload
    share_metadata = test_transfer.TransferTests.share_metadata

    def test_method_error_keeps_allowed_methods(self):
        with self.recipient.get("/f/api/lookup") as response:
            self.assertEqual(response.status_code, 405)
            self.assertTrue(response.is_json)
            self.assertIn("POST", response.allow)

    def test_resume_at_end_reports_current_length(self):
        receipt = self.upload([("notes.txt", b"hello")]).get_json()
        file, = self.share_metadata(receipt["url"]).get_json()["files"]
        with self.recipient.get(file["url"], headers={"Range": "bytes=5-"}) as response:
            self.assertEqual(response.status_code, 416)
            self.assertTrue(response.is_json)
            self.assertEqual(response.headers.get("Content-Range"), "bytes */5")
