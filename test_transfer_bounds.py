import time
import unittest
from pathlib import Path

import test_transfer


class TransferBoundTests(unittest.TestCase):
    setUp = test_transfer.TransferTests.setUp
    upload = test_transfer.TransferTests.upload

    def test_sixteen_files_leave_no_bundle(self):
        result = self.upload([(f"slide-{i}.txt", b"x") for i in range(16)])
        self.assertEqual(result.status_code, 400)
        self.assertEqual(list(self.service.BUNDLES.iterdir()), [])
        with self.service.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM shares").fetchone()[0], 0)

    def test_active_share_limit_reopens_after_expiry(self):
        expiry = int(time.time()) + 3600
        with self.service.database() as db:
            # Populate only the private test index; no bulk HTTP or file writes.
            db.executemany("INSERT INTO shares VALUES(?,?,?)",
                           [(f"{n:032x}", f"{n:08d}", expiry) for n in range(1000)])
        self.assertEqual(self.upload([("next.txt", b"x")]).status_code, 507)
        with self.service.database() as db:
            db.execute("UPDATE shares SET expires_at=0 WHERE rowid=1")
        self.assertEqual(self.upload([("next.txt", b"x")]).status_code, 201)

    def test_windows_display_name_is_independent_of_blob_name(self):
        # Werkzeug 3.1.9 treats backslashes in quoted multipart filenames as
        # escapes, so a raw "C:\\fakepath\\" prefix no longer
        # survives parsing. Current browsers send only the base name; this keeps
        # checking that a client-side path never reaches the stored name.
        result = self.upload([("C:/fakepath/강의.pdf", b"document")])
        self.assertEqual(result.status_code, 201)
        with self.service.database() as db:
            token, name, blob = db.execute("SELECT token,name,blob FROM files").fetchone()
        self.assertEqual(name, "강의.pdf")
        self.assertEqual(blob, Path(blob).name)
        self.assertTrue(blob.startswith("file-"))
        self.assertEqual((self.service.BUNDLES / token / blob).read_bytes(), b"document")
