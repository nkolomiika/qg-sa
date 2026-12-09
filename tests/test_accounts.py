import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from PIL import Image

from app import accounts, main


class AccountTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(accounts.get_settings(), "account_db", str(Path(directory) / "db")))
        self.user = self.enterContext(patch.object(main, "get_current_user", return_value={"sub": "u1", "name": "Test"}))
        self.client = self.enterContext(TestClient(main.app))
        self.csrf = self.client.get("/profile").context["csrf"]

    def test_api_key_lifecycle_and_projection(self):
        url = "/api/search?version=kFK"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.post("/profile/key", data={"csrf": "wrong"}).status_code, 403)
        page = self.client.get("/profile?tab=api")
        form = {"csrf": self.csrf, "name": "First", "creation_id": page.context["creation_id"]}
        response = self.client.post("/profile/key", data=form)
        key = response.context["new_key"]
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn(key, self.client.get("/profile?tab=api").text)
        self.assertIsNone(self.client.post("/profile/key", data=form).context["new_key"])
        second = self.client.post("/profile/key", data={"csrf": self.csrf, "name": "Second",
                                  "creation_id": response.context["creation_id"]})
        second_key = second.context["new_key"]
        self.assertNotEqual(second_key, key)
        self.assertEqual([row["name"] for row in second.context["api_keys"]], ["Second", "First"])
        revoke = {"csrf": self.csrf, "key_id": form["creation_id"]}
        headers = {"X-API-Key": key}
        rows = [{"key": "A", "_affects_raw": {}, "qg": {"passed": True, "reason": "OK"},
                 "children": [{"key": "B", "summary": "test", "_affects_raw": {}}]}]
        with patch.object(main, "_get_results", new_callable=AsyncMock, return_value={"appsec": rows}) as get:
            result = self.client.get(url, headers=headers).json()
            get.assert_awaited_once_with("kFK", fresh=False)
            self.assertEqual(result["total"], 1)
            self.assertNotIn("_affects_raw", str(result))
            result = self.client.get(url + "&fields=qg.passed,children&exclude=children.summary", headers=headers)
            self.assertEqual(result.json()["issues"], [{"qg": {"passed": True}, "children": [{"key": "B"}]}])
            self.assertEqual(self.client.get(url + "&fields=missing", headers=headers).status_code, 422)
        self.user.return_value = {"sub": "u2", "name": "User Two"}
        self.client.post("/profile/key/revoke", data=revoke)
        self.assertTrue(accounts.valid_key(key))
        self.user.return_value = {"sub": "u1", "name": "Test"}
        self.client.post("/profile/key/revoke", data=revoke)
        self.assertEqual(self.client.get(url, headers=headers).status_code, 401)
        self.assertTrue(accounts.valid_key(second_key))
        paths = self.client.get("/api/openapi.json").json()["paths"]
        self.assertEqual(list(paths), ["/search"])
        self.assertEqual(list(paths["/search"]), ["get"])

    def test_named_key_and_preexisting_key_display(self):
        # An account created before display metadata was introduced still owns a usable key.
        old_key = "qg_" + "a" * 43
        db_path = Path(accounts.get_settings().account_db).with_name("previous.sqlite")
        self.enterContext(patch.object(accounts.get_settings(), "account_db", str(db_path)))
        db = sqlite3.connect(db_path)
        with db:
            db.execute("CREATE TABLE accounts(subject TEXT PRIMARY KEY,theme TEXT,language TEXT,avatar BLOB,key_hash TEXT UNIQUE)")
            db.execute("INSERT INTO accounts VALUES ('u1','light','ru',NULL,?)", (accounts.digest(old_key),))
            db.execute("CREATE TABLE key_details(subject TEXT PRIMARY KEY,name TEXT,prefix TEXT,created TEXT)")
            db.execute("INSERT INTO key_details VALUES ('u1','Old CI','qg_aaaaaa','2026-01-01')")
        db.close()
        page = self.client.get("/profile?tab=api")
        self.assertIn("key-revoke", page.text)
        self.assertTrue(accounts.valid_key(old_key))
        self.assertIn("Old CI", page.text)
        response = self.client.post("/profile/key", data={"csrf": self.csrf, "name": "CI build"})
        key = response.context["new_key"]
        page = self.client.get("/profile?tab=api")
        self.assertIn("CI build", page.text)
        self.assertIn(key[:9] + "…", page.text)
        self.assertNotIn(key, page.text)
        self.assertTrue(accounts.valid_key(old_key))
        self.client.post("/profile/key/revoke", data={"csrf": self.csrf})
        self.assertFalse(accounts.valid_key(old_key))
        self.assertTrue(accounts.valid_key(key))

    def test_avatar_upload_size_and_high_resolution(self):
        def upload(width):
            png = io.BytesIO()
            Image.new("L", (width, 3000)).save(png, "PNG", compress_level=0)
            response = self.client.post("/profile/avatar", data={"csrf": self.csrf},
                                        files={"avatar": ("avatar.png", png.getvalue(), "image/png")})
            return png.tell(), response.context["flash"]["kind"]

        file_size, status = upload(3400)
        self.assertTrue(9 * 1024**2 < file_size < 10 * 1024**2)
        self.assertEqual(status, "success")
        picture = self.client.get("/profile/avatar").content
        with Image.open(io.BytesIO(picture)) as image:
            self.assertEqual(image.size, (384, 339))

        file_size, status = upload(3600)
        self.assertGreater(file_size, 10 * 1024**2)
        self.assertEqual(status, "error")
        self.assertEqual(self.client.get("/profile/avatar").content, picture)

    def test_settings_and_avatar_are_private_to_account(self):
        for setting, choice in [("language", "en"), ("theme", "dark")]:
            self.client.post("/profile/preferences", data={"name": setting, "value": choice, "csrf": self.csrf}).raise_for_status()
        page = self.client.get("/")
        self.assertIn('lang="en" data-theme="dark"', page.text)
        self.assertIn("QG SA ticket search", page.text)
        self.assertIn("Latest QG SA tickets", page.text)
        data = io.BytesIO()
        Image.new("RGB", (500, 300), "blue").save(data, "JPEG")
        def post_image(content):
            return self.client.post("/profile/avatar", data={"csrf": self.csrf},
                                    files={"avatar": ("picture", content)})

        post_image(data.getvalue()).raise_for_status()
        with Image.open(io.BytesIO(self.client.get("/profile/avatar").content)) as uploaded:
            self.assertEqual((uploaded.format, uploaded.size), ("PNG", (384, 230)))
        response = post_image(b"invalid image")
        self.assertIn("Choose a PNG", response.context["flash"]["message"])
        self.user.return_value = {"sub": "u2", "name": "User Two"}
        self.assertEqual(self.client.get("/profile/avatar").status_code, 404)
        self.assertIn('lang="ru" data-theme="light"', self.client.get("/").text)
