from contextlib import contextmanager
import os
import unittest
from unittest.mock import patch

import test_transfer
from flask import request


class ReceiptTimingTests(unittest.TestCase):
    setUp = test_transfer.TransferTests.setUp

    def test_waiting_recipient_can_lookup_as_soon_as_limit_expires(self):
        receipt = test_transfer.TransferTests.upload(self, [("example.txt", b"example")])
        self.assertEqual(receipt.status_code, 201)

        start = 2_000
        database = self.service.database
        with database() as db:
            db.executemany("INSERT INTO misses VALUES(?,?)", [("127.0.0.1", start - 299)] * 10)

        # Model a normal lookup waiting two seconds for another SQLite writer.
        # The clock advances at the point SQLite grants the write transaction.
        with patch("time.time", return_value=start) as clock:
            def advance_clock(sql):
                if sql == "BEGIN IMMEDIATE":
                    clock.return_value = start + 2

            @contextmanager
            def waiting_database():
                with database() as connection:
                    connection.set_trace_callback(advance_clock)
                    yield connection

            with patch.object(self.service, "database", waiting_database):
                result = test_transfer.TransferTests.lookup(self, receipt.json["code"])

        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json["url"] == receipt.json["url"])


class ProxyAddressTests(unittest.TestCase):
    setUp = test_transfer.TransferTests.setUp

    def test_proxy_and_direct_connection_contracts(self):
        client = "192.0.2.10"
        headers = {"X-Forwarded-For": client, "X-Classdrop-Client-IP": client}
        for flag, peer, expected in [
            ("1", "127.0.0.1", client),
            ("1", "::1", client),
            ("0", "127.0.0.1", "127.0.0.1"),
            ("1", "192.0.2.11", "192.0.2.11"),
        ]:
            with self.subTest(flag=flag, peer=peer), patch.dict(os.environ, {
                "DROP_TRUST_PROXY": flag, "DROP_SEND_URL": test_transfer.ORIGIN + "/f/send",
            }), self.service.app.test_request_context(
                base_url=test_transfer.ORIGIN, headers=headers, environ_base={"REMOTE_ADDR": peer},
            ):
                self.assertEqual(self.service.peer_address(), expected)
                self.assertEqual(self.service.admin.login_peer(request), expected)

    def test_proxy_uses_separate_receipt_and_login_headers(self):
        env = {"DROP_TRUST_PROXY": "1", "DROP_SEND_URL": test_transfer.ORIGIN + "/f/send"}
        with patch.dict(os.environ, env), self.service.app.test_request_context(
            base_url=test_transfer.ORIGIN,
            headers={"X-Forwarded-For": "192.0.2.3, 192.0.2.4", "X-Classdrop-Client-IP": "192.0.2.3"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        ):
            self.assertEqual(self.service.peer_address(), "192.0.2.4")
            self.assertEqual(self.service.admin.login_peer(request), "192.0.2.3")

    def test_unset_headers_fall_back_to_socket_peer(self):
        env = {"DROP_TRUST_PROXY": "1", "DROP_SEND_URL": test_transfer.ORIGIN + "/f/send"}
        with patch.dict(os.environ, env), self.service.app.test_request_context(
            base_url=test_transfer.ORIGIN, environ_base={"REMOTE_ADDR": "::1"},
        ):
            self.assertEqual(self.service.peer_address(), "::1")
            self.assertEqual(self.service.admin.login_peer(request), "::1")
