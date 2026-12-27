import unittest
from unittest.mock import patch

import test_recent


class DeletePositionTests(unittest.TestCase):
    setUp = test_recent.RecentTests.setUp
    upload = test_recent.RecentTests.upload
    delete = test_recent.RecentTests.delete
    recent = test_recent.RecentTests.recent

    def test_unused_position_is_idempotent_without_storage_access(self):
        self.assertEqual(self.upload([("slides.txt", b"slides")]).status_code, 201)
        original, = self.recent()
        path = "/f/api/owner/shares/{}/files/{}".format(original["token"], self.service.MAX_FILES)
        with patch.object(self.service, "storage_lock", wraps=self.service.storage_lock) as lock:
            result = self.delete(path)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json, {"ok": True})
        lock.assert_not_called()
        self.assertEqual(self.recent(), [original])
