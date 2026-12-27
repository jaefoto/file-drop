import unittest
from unittest.mock import patch

import test_transfer


class RecentTests(unittest.TestCase):
    setUp = test_transfer.TransferTests.setUp
    upload = test_transfer.TransferTests.upload
    lookup = test_transfer.TransferTests.lookup
    share_metadata = test_transfer.TransferTests.share_metadata

    def recent(self, mode="1"):
        with patch.object(self.service, "is_owner", return_value=True):
            response = self.sender.get("/f/api/owner", query_string={"recent": mode}, base_url=test_transfer.ORIGIN)
        return response.get_json()["recent"]

    def delete(self, target, *, owner=True, origin=test_transfer.ORIGIN):
        with patch.object(self.service, "is_owner", return_value=owner):
            return self.sender.delete(target, base_url=test_transfer.ORIGIN, headers={"Origin": origin})

    def test_recent_only_for_signed_in_sender_on_request(self):
        receipt = self.upload([("발표.pptx", b"test")]).get_json()
        base_url = test_transfer.ORIGIN
        for mode in ["1", "all"]:
            response = self.recipient.get("/f/api/owner", query_string={"recent": mode}, base_url=base_url)
            self.assertNotIn("recent", response.get_json())
            self.assertNotIn(receipt["code"].encode(), response.data)
        with patch.object(self.service, "is_owner", return_value=True):
            self.assertNotIn("recent", self.sender.get("/f/api/owner", base_url=base_url).get_json())

    def test_latest_ten_live_shares_and_file_order(self):
        receipts = []
        for i in range(12):
            files = [(f"슬라이드 {i}.pptx", b"slides"), ("안내.pdf", b"pdf")]
            receipts.append(self.upload(files).get_json())
        with self.service.database() as db:
            db.execute("UPDATE shares SET expires_at=0 WHERE code=?", (receipts[-2]["code"],))
        active = [11, 9, 8, 7, 6, 5, 4, 3, 2, 1, 0]
        all_shares = self.recent("all")
        self.assertEqual([row["code"] for row in all_shares], [receipts[i]["code"] for i in active])
        self.assertEqual(self.recent(), all_shares[:10])
        for i, share in zip(active, all_shares):
            self.assertEqual(share["url"], receipts[i]["url"])
            self.assertEqual(share["expires_at"], receipts[i]["expires_at"])
            self.assertEqual(share["url"], "/f/s/" + share["token"])
            self.assertEqual(share["names"], [f"슬라이드 {i}.pptx", "안내.pdf"])
            self.assertEqual([(file["position"], file["name"]) for file in share["files"]],
                             list(enumerate(share["names"])))

    def test_deleting_one_file_preserves_remaining_code_names_and_urls(self):
        # Identical display names must still let the owner remove a specific file.
        receipt = self.upload([("수업.txt", b"first"), ("수업.txt", b"second")]).get_json()
        share, = self.recent()
        directory = self.storage / "bundles" / share["token"]
        delete_url = "/f/api/owner/shares/" + share["token"]
        first_url, second_url = [f["url"] for f in self.share_metadata(receipt["url"]).get_json()["files"]]

        for _ in range(2):
            response = self.delete(delete_url + "/files/0")
            self.assertEqual(response.status_code, 200)
            self.assertIs(response.get_json()["ok"], True)
        self.assertEqual(self.recipient.get(first_url).status_code, 404)
        self.assertEqual(self.lookup(receipt["code"]).get_json()["url"], receipt["url"])
        file, = self.share_metadata(receipt["url"]).get_json()["files"]
        self.assertEqual(file["url"], second_url)
        with self.recipient.get(second_url) as download:
            self.assertEqual(download.status_code, 200)
            self.assertEqual(download.get_data(), b"second")
        remaining, = self.recent()
        self.assertEqual(remaining["names"], ["수업.txt"])
        self.assertEqual([f["position"] for f in remaining["files"]], [1])
        self.assertEqual([path.read_bytes() for path in directory.iterdir()], [b"second"])

        for target in [delete_url + "/files/1", delete_url + "/files/1", delete_url]:
            self.assertEqual(self.delete(target).get_json(), {"ok": True})
        self.assertFalse(directory.exists())
        self.assertEqual(self.lookup(receipt["code"]).status_code, 404)
        self.assertEqual(self.recipient.get(second_url).status_code, 404)
        self.assertEqual(self.share_metadata(receipt["url"]).status_code, 404)
        self.assertEqual(self.recent(), [])

    def test_whole_share_deletion_only_affects_selected_share(self):
        other = self.upload([("보관.txt", b"keep")]).get_json()
        receipt = self.upload([("발표.txt", b"file one"), ("자료.pdf", b"file two")]).get_json()
        share, keep = self.recent()
        delete_url = "/f/api/owner/shares/" + share["token"]
        removed_files = self.share_metadata(receipt["url"]).get_json()["files"]
        for _ in range(2):
            self.assertEqual(self.delete(delete_url).get_json(), {"ok": True})
        self.assertFalse((self.storage / "bundles" / share["token"]).exists())
        self.assertEqual(self.share_metadata(receipt["url"]).status_code, 404)
        self.assertEqual(self.lookup(receipt["code"]).status_code, 404)
        for file in removed_files:
            self.assertEqual(self.recipient.get(file["url"]).status_code, 404)
        self.assertEqual(self.recent(), [keep])
        self.assertEqual(self.lookup(other["code"]).get_json()["url"], other["url"])
        entry, = self.share_metadata(other["url"]).get_json()["files"]
        with self.recipient.get(entry["url"]) as download:
            self.assertEqual(download.get_data(), b"keep")

    def test_stale_delete_cannot_remove_new_share_with_reused_code(self):
        with patch.object(self.service.secrets, "randbelow", return_value=42):
            old = self.upload([("강의.pdf", b"old")]).get_json()
            stale, = self.recent()
            with self.service.database() as db:
                db.execute("UPDATE shares SET expires_at=0 WHERE token=?", (stale["token"],))
            new = self.upload([("강의.pdf", b"new")]).get_json()
        self.assertEqual(old["code"], new["code"])
        url = "/f/api/owner/shares/" + stale["token"]
        for target in [url + "/files/0", url]:
            self.assertEqual(self.delete(target).get_json(), {"ok": True})
        self.assertEqual(self.lookup(old["code"]).get_json()["url"], new["url"])
        entry, = self.share_metadata(new["url"]).get_json()["files"]
        with self.recipient.get(entry["url"]) as download:
            self.assertEqual(download.get_data(), b"new")

    def test_cleanup_finishes_interrupted_delete_in_a_live_share(self):
        self.upload([("삭제.txt", b"removed"), ("유지.txt", b"retained")])
        share, = self.recent()
        directory = self.storage / "bundles" / share["token"]
        # Model a process stopping after the database commit and before unlink.
        with self.service.database() as db:
            db.execute("DELETE FROM files WHERE token=? AND position=0", (share["token"],))
        self.assertEqual(len(list(directory.iterdir())), 2)
        self.service.cleanup()
        self.assertEqual([path.read_bytes() for path in directory.iterdir()], [b"retained"])

    def test_deletion_requires_owner_and_same_origin(self):
        receipt = self.upload([("비공개.txt", b"test")]).get_json()
        share, = self.recent()
        url = "/f/api/owner/shares/" + share["token"]
        for target in [url + "/files/0", url]:
            with self.subTest(target=target):
                self.assertEqual(self.delete(target, owner=False).status_code, 403)
                self.assertEqual(self.delete(target, origin="https://other.example.test").status_code, 403)
        self.assertEqual(self.recent(), [share])
        entry, = self.share_metadata(receipt["url"]).get_json()["files"]
        with self.recipient.get(entry["url"]) as download:
            self.assertEqual(download.get_data(), b"test")
