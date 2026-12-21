import io
import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import openpyxl
import requests

import export
import server


def form(**changes):
    return dict({"id": secrets.token_hex(16), "fullName": "Участник Тестовый",
                 "city": "Екатеринбург", "church": "", "days": "both", "stay": "no",
                 "children": "no", "ages": [], "childMeals": None, "plan": "basic",
                 "consent": True}, **changes)


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(server, "DATABASE", Path(tmp.name) / "test.sqlite"))
        self.enterContext(patch.object(server, "ENABLED", True))
        server.initialize()
        server.READY.set()
        self.addCleanup(server.READY.clear)
        self.client = server.app.test_client()

    def post(self, value):
        return self.client.post("/api/register", json=value).status_code

    def rows(self):
        with server.database() as db:
            return db.execute("SELECT * FROM entries ORDER BY seq").fetchall()

    def test_validation(self):
        for changes in ({"plan": "bad"}, {"days": []}, {"city": " "}, {"fullName": None},
                        {"church": "bad\nvalue"}, {"stay": None}, {"consent": False},
                        {"ages": [4]}, {"children": "yes"}, {"childMeals": "no"},
                        {"children": "yes", "ages": [5], "childMeals": "yes"},
                        {"children": "yes", "ages": [0], "plan": "lunch"},
                        {"children": "yes", "ages": [True]}, {"children": "yes", "ages": [18]}):
            self.assertEqual(self.post(form(**changes)), 400, changes)
        self.assertEqual(self.rows(), [])

    def test_preview_and_private_files(self):
        server.READY.clear()
        self.assertFalse(self.client.get("/api/status").json["open"])
        self.assertEqual(self.post(form()), 503)
        with self.client.get("/") as page:
            self.assertEqual(page.status_code, 200)
        for url in ("/.env", "/data/registrations.sqlite3", "/server.py", "/assets/../.env",
                    "/export.py", "/README.md", "/Готово/Открытое сердце.html"):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.rows(), [])

    def test_parallel_retries(self):
        value = form()
        with ThreadPoolExecutor(max_workers=6) as pool:
            codes = list(pool.map(lambda i: server.app.test_client().post(
                "/api/register", json=value).status_code, range(10)))
        self.assertEqual(codes.count(201), 1)
        self.assertEqual(codes.count(200), 9)
        self.assertEqual(self.post(dict(value, city="Другой")), 409)
        self.assertEqual(len(self.rows()), 1)

    def test_variants(self):
        for value in (form(), form(children="yes", ages=[0, 5], days="friday"),
                      form(plan="lunch", days="saturday", children="yes", ages=[9], childMeals="no"),
                      form(plan="full", children="yes", ages=[3, 5], childMeals="yes",
                           stay="yes", church="=1+2")):
            self.assertEqual(self.post(value), 201)
        book = openpyxl.load_workbook(io.BytesIO(export.workbook(self.rows())))
        sheet = book.active
        self.assertEqual(sheet.max_row, 5)
        self.assertEqual(sheet["E5"].data_type, "s")
        self.assertEqual(sheet["E5"].value, "=1+2")
        self.assertEqual(sheet["I5"].value, "Да")
        self.assertEqual([sheet.cell(i, 7).value for i in range(2, 6)], [2, 1, 1, 2])
        self.assertEqual([sheet.cell(i, 10).value for i in range(2, 6)], [0, 2, 1, 2])
        self.assertEqual([sheet.cell(i, 12).value for i in range(2, 6)], ["—", "—", "Нет", "Да"])
        self.assertEqual(sheet["K3"].value, "0, 5")
        book.close()

    @patch("export.time.sleep")
    @patch("export.requests.put")
    @patch("export.requests.get")
    def test_disk(self, get, put, sleep):
        remote = {}
        def metadata(url, params, headers, **options):
            self.assertEqual(headers["Authorization"], "OAuth dummy")
            self.assertEqual(params["path"], export.SHEET)
            result = Mock(status_code=200)
            if url.endswith("/upload"):
                self.assertEqual(params["overwrite"], "true" if remote else "false")
                result.json.return_value = {"href": "https://up.dst.yandex.net/path", "method": "PUT"}
            elif remote:
                result.json.return_value = remote
            else:
                result.status_code = 404
            return result
        def upload(url, data, headers, **options):
            self.assertNotIn("Authorization", headers)
            remote["md5"] = export.hashlib.md5(data, usedforsecurity=False).hexdigest()
            return Mock(status_code=202)
        get.side_effect = metadata
        put.side_effect = upload
        export.sync_sheet(server.database, "dummy")
        self.assertEqual(self.post(form()), 201)
        put.side_effect = requests.Timeout()
        with self.assertRaises(requests.Timeout):
            export.sync_sheet(server.database, "dummy")
        self.assertEqual(self.post(form()), 201)
        server.initialize()
        put.side_effect = upload
        export.sync_sheet(server.database, "dummy")
        book = openpyxl.load_workbook(io.BytesIO(put.call_args.kwargs["data"]))
        self.assertEqual(book.active.max_row, 3)
        book.close()
        export.sync_sheet(server.database, "dummy")
        remote["md5"] = "changed"
        with self.assertRaises(export.TableChanged):
            export.sync_sheet(server.database, "dummy")
        self.assertEqual(put.call_count, 3)
