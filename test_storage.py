import errno
import io
import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import patch

from werkzeug.exceptions import ClientDisconnected
import test_transfer


class StorageTests(unittest.TestCase):
    upload = test_transfer.TransferTests.upload

    def setUp(self):
        test_transfer.TransferTests.setUp(self)
        self.service.app.config["PROPAGATE_EXCEPTIONS"] = False
        silence_expected_errors = patch.object(self.service.app.logger, "disabled", True)
        silence_expected_errors.start()
        self.addCleanup(silence_expected_errors.stop)

    def assert_empty_store(self):
        with self.service.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM shares").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM files").fetchone()[0], 0)
        self.assertEqual(list(self.service.BUNDLES.iterdir()), [])

    def test_disk_full_during_second_file(self):
        real_tempfile = self.service.tempfile.NamedTemporaryFile
        opened = []

        def create_file(*args, **kwargs):
            if opened:
                raise OSError(errno.ENOSPC, "fixture: volume full")
            opened.append(real_tempfile(*args, **kwargs))
            return opened[0]

        with patch.object(self.service.tempfile, "NamedTemporaryFile", side_effect=create_file):
            response = self.upload([("slides.txt", b"slides"), ("notes.txt", b"notes")])
        self.assertEqual(response.status_code, 507)
        self.assertTrue(response.get_json()["error"])
        self.assertTrue(opened[0].closed)
        self.assert_empty_store()
        self.assertEqual(self.upload([("notes.txt", b"retry")]).status_code, 201)

    def test_sqlite_full_returns_storage_status(self):
        coded = sqlite3.OperationalError("fixture")
        coded.sqlite_errorcode = getattr(sqlite3, "SQLITE_FULL", 13)
        legacy = sqlite3.OperationalError("database or disk is full")
        for failure in (coded, legacy):
            with patch.object(self.service, "cleanup_locked", side_effect=failure):
                response = self.upload([("notes.txt", b"notes")])
            self.assertEqual(response.status_code, 507)
        self.assert_empty_store()

    def reject_next_commit(self):
        # A deferred SQLite constraint fails at COMMIT after the blob rename.
        with self.service.database() as db:
            db.executescript("""
                CREATE TABLE fixture_constraint(
                    missing_token TEXT REFERENCES shares(token) DEFERRABLE INITIALLY DEFERRED
                );
                CREATE TRIGGER fixture_abort AFTER INSERT ON shares BEGIN
                    INSERT INTO fixture_constraint VALUES('no-such-test-share');
                END;
            """)

    def test_failed_commit_after_rename_releases_bundle(self):
        self.reject_next_commit()
        response = self.upload([("slides.txt", b"slides")])
        self.assertEqual(response.status_code, 500)
        self.assert_empty_store()
        with self.service.database() as db:
            db.execute("DROP TRIGGER fixture_abort")
        self.assertEqual(self.upload([("notes.txt", b"retry")]).status_code, 201)

    def test_lost_commit_acknowledgement_keeps_committed_file(self):
        database = self.service.database
        signalled = False

        @contextmanager
        def lose_ack():
            nonlocal signalled
            with database() as db:
                yield db
                has_share = db.execute("SELECT count(*) FROM shares").fetchone()[0] > 0
            if has_share and not signalled:
                signalled = True
                raise sqlite3.OperationalError("fixture: lost acknowledgement")

        with patch.object(self.service, "database", lose_ack):
            response = self.upload([("notes.txt", b"retained")])
        self.assertEqual(response.status_code, 500)
        self.assertTrue(signalled)
        self.service.cleanup()
        with database() as db:
            token, blob = db.execute("SELECT token,blob FROM files").fetchone()
        self.assertEqual((self.service.BUNDLES / token / blob).read_bytes(), b"retained")

    def test_inconclusive_commit_is_reconciled_later(self):
        self.reject_next_commit()
        database = self.service.database
        outage = False

        @contextmanager
        def lose_connection_on_rollback():
            nonlocal outage
            if outage:
                raise sqlite3.OperationalError("fixture: temporarily unavailable")
            try:
                with database() as db:
                    yield db
            except sqlite3.IntegrityError:
                outage = True
                raise

        with patch.object(self.service, "database", lose_connection_on_rollback):
            response = self.upload([("notes.txt", b"uncommitted")])
        self.assertEqual(response.status_code, 500)
        self.assertTrue(outage)
        self.assertEqual(len(list(self.service.BUNDLES.iterdir())), 1)
        self.service.cleanup()
        self.assert_empty_store()

    def test_disconnect_closes_partial_spools(self):
        factory = self.service.UploadRequest._get_file_stream
        opened = []

        def interrupted(request, *args, **kwargs):
            if opened:
                raise ClientDisconnected()
            opened.append(factory(request, *args, **kwargs))
            return opened[0]

        with patch.object(self.service.UploadRequest, "_get_file_stream", interrupted):
            response = self.upload([("slides.txt", b"slides"), ("notes.txt", b"notes")])
        self.assertEqual(response.status_code, 400)
        self.assertTrue(opened[0].closed)
        self.assert_empty_store()

    def test_two_senders_share_one_remaining_allocation(self):
        ready = threading.Barrier(2, timeout=5)

        def send_one():
            client = self.service.app.test_client()
            ready.wait()
            return client.post("/f/api/upload", base_url=test_transfer.ORIGIN,
                               data={"files": (io.BytesIO(b"slides"), "slides.txt")}).status_code

        with patch.object(self.service, "QUOTA", 6), patch.object(self.service, "is_owner", return_value=True):
            with ThreadPoolExecutor(max_workers=2) as workers:
                requests = [workers.submit(send_one) for _ in range(2)]
                self.assertCountEqual([future.result(timeout=10) for future in requests], [201, 507])
        with self.service.database() as db:
            self.assertEqual(db.execute("SELECT SUM(size) FROM files").fetchone()[0], 6)
        self.assertEqual(len(list(self.service.BUNDLES.iterdir())), 1)
