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

    def check_protection(self, data):
        book = openpyxl.load_workbook(io.BytesIO(data))
        self.addCleanup(book.close)
        sheet = book.active
        self.assertTrue(sheet.protection.sheet)
        self.assertTrue(sheet.protection.password)
        self.assertTrue(sheet["C2"].protection.locked)
        self.assertTrue(sheet.protection.insertRows)
        self.assertTrue(sheet.protection.deleteRows)
        self.assertFalse(sheet.protection.autoFilter)
        self.assertTrue(sheet.auto_filter.ref)
        return sheet.protection.password

    @patch("export.time.sleep")
    @patch("export.transfer_url", return_value="https://up.dst.yandex.net/path")
    @patch("export.requests.put")
    @patch("export.checksum")
    def test_existing_database_upgrades_without_new_registration(self, checksum, put, url, sleep):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(server, "DATABASE", Path(folder.name) / "old.sqlite"))
        with server.database() as db:
            db.executescript("""
                CREATE TABLE sync (singleton INTEGER PRIMARY KEY, exported INTEGER,
                                   checksum TEXT, pending TEXT);
                INSERT INTO sync VALUES (1, 1, 'previous', NULL);
            """)
        server.initialize()
        self.assertEqual(self.post(form()), 201)
        before = self.rows()[0]["answers"]
        remote = "previous"

        def upload(url, data, **kwargs):
            nonlocal remote
            remote = export.hashlib.md5(data, usedforsecurity=False).hexdigest()
            return Mock(status_code=201)

        checksum.side_effect = lambda token: remote
        put.side_effect = upload
        export.sync_sheet(server.database, "dummy")
        put.assert_called_once()
        signature = self.check_protection(put.call_args.kwargs["data"])
        self.assertEqual(self.rows()[0]["answers"], before)
        with server.database() as db:
            password = db.execute("SELECT sheet_password FROM sync").fetchone()[0]
            self.assertTrue(password)
        server.initialize()
        export.sync_sheet(server.database, "dummy")
        put.assert_called_once()
        self.assertEqual(self.post(form()), 201)
        export.sync_sheet(server.database, "dummy")
        self.assertEqual(put.call_count, 2)
        self.assertEqual(self.check_protection(put.call_args.kwargs["data"]), signature)
        with server.database() as db:
            self.assertEqual(db.execute("SELECT sheet_password FROM sync").fetchone()[0], password)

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
        book = openpyxl.load_workbook(io.BytesIO(export.workbook(self.rows(), "test")))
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

    def test_external_changes_are_protected(self):
        self.assertEqual(self.post(form()), 201)
        rows = self.rows()
        original = export.workbook(rows, "test")
        for change in ("header", "cell", "formula", "extra", "sheet", "comment"):
            with self.subTest(change=change):
                book = openpyxl.load_workbook(io.BytesIO(original))
                sheet = book.active
                if change == "header":
                    sheet["A1"] = "Другой файл"
                elif change == "cell":
                    sheet["D2"] = "Другой город"
                elif change == "formula":
                    sheet["G2"] = "=1+1"
                elif change == "extra":
                    sheet["N2"] = "Комментарий"
                elif change == "sheet":
                    book.create_sheet("Заметки")
                else:
                    sheet["D2"].comment = openpyxl.comments.Comment("Текст", "Организатор")
                data = io.BytesIO()
                book.save(data)
                book.close()
                with self.assertRaises(export.TableChanged):
                    export.matching_rows(data, rows)

    @patch("export.requests.get")
    def test_external_redirect_is_rejected(self, get):
        link = Mock(status_code=200)
        link.json.return_value = {"href": "https://downloader.dst.yandex.ru/path", "method": "GET"}
        redirect = requests.Response()
        redirect.status_code = 302
        redirect.headers["Location"] = "https://example.org/file"
        redirect.raw = io.BytesIO()
        get.side_effect = [link, redirect]
        with self.assertRaises(ValueError):
            export.download_sheet("dummy", "remote")
        self.assertEqual(get.call_count, 2)

    @patch("export.checksum", return_value="unknown")
    @patch("export.requests.put")
    @patch("export.requests.get")
    def test_unknown_file_on_first_connection(self, get, put, checksum):
        with self.assertRaises(export.TableChanged):
            export.sync_sheet(server.database, "dummy")
        get.assert_not_called()
        put.assert_not_called()

    @patch("server.time.sleep", side_effect=StopIteration)
    @patch("server.sync_sheet", side_effect=requests.Timeout)
    def test_restart_during_outage(self, sync, sleep):
        for confirmed in (False, True):
            if confirmed:
                export.confirm(server.database, 0, "confirmed")
            server.READY.clear()
            with self.assertLogs(level="WARNING"), self.assertRaises(StopIteration):
                server.worker()
            self.assertEqual(self.client.get("/api/status").json["open"], confirmed)
            self.assertEqual(self.post(form()), 201 if confirmed else 503)
        self.assertEqual(len(self.rows()), 1)

    @patch("export.checksum", side_effect=["before", "after"])
    @patch("export.transfer_url", return_value="https://up.dst.yandex.net/path")
    @patch("export.requests.put")
    def test_new_revision_before_upload(self, put, url, checksum):
        export.confirm(server.database, 0, "before")
        self.assertEqual(self.post(form()), 201)
        with self.assertRaises(RuntimeError):
            export.sync_sheet(server.database, "dummy")
        put.assert_not_called()

    @patch("export.time.sleep")
    @patch("export.requests.put")
    @patch("export.requests.get")
    def test_disk(self, get, put, sleep):
        remote = {}
        download_url = "https://downloader.dst.yandex.ru/disk/path"
        storage_url = "https://disk.storage.yandex.net/file"

        def metadata(url, params=None, headers=None, **options):
            if url in (download_url, storage_url):
                self.assertIsNone(headers)
                self.assertFalse(options["allow_redirects"])
                response = requests.Response()
                response.status_code = 302 if url == download_url else 200
                response.headers["Location"] = storage_url
                response.raw = io.BytesIO(remote["data"])
                return response
            self.assertEqual(headers["Authorization"], "OAuth dummy")
            self.assertEqual(params["path"], export.SHEET)
            result = Mock(status_code=200)
            if url.endswith("/upload"):
                self.assertEqual(params["overwrite"], "true" if remote else "false")
                result.json.return_value = {"href": "https://up.dst.yandex.net/path", "method": "PUT"}
            elif url.endswith("/download"):
                result.json.return_value = {"href": download_url, "method": "GET"}
            elif remote:
                result.json.return_value = {"md5": remote["md5"]}
            else:
                result.status_code = 404
            return result
        def save(data):
            remote["data"] = data
            remote["md5"] = export.hashlib.md5(data, usedforsecurity=False).hexdigest()

        def upload(url, data, headers, **options):
            self.assertNotIn("Authorization", headers)
            save(data)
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
        # Редактор пересохранил файл. Без новых заявок повторная загрузка не нужна.
        original = remote["data"]
        book = openpyxl.load_workbook(io.BytesIO(original))
        book.active.column_dimensions["A"].width = 15
        book.active["B2"].number_format = "General"
        edited = io.BytesIO()
        book.save(edited)
        self.assertNotEqual(original, edited.getvalue())
        save(edited.getvalue())
        export.sync_sheet(server.database, "dummy")
        self.assertEqual(put.call_count, 3)
        # Заявка поступила после ещё одного пересохранения.
        save(original)
        self.assertEqual(self.post(form(plan="lunch")), 201)
        export.sync_sheet(server.database, "dummy")
        self.assertEqual(put.call_count, 4)
        self.assertEqual(export.matching_rows(io.BytesIO(remote["data"]), self.rows()), 3)
        # Открытая ранее вкладка вновь сохранила только первые две строки.
        save(edited.getvalue())
        export.sync_sheet(server.database, "dummy")
        self.assertEqual(put.call_count, 5)
        self.check_protection(remote["data"])
        self.assertEqual(export.matching_rows(io.BytesIO(remote["data"]), self.rows()), 3)
        # Редактор пересохранил актуальные данные, сняв защиту.
        unlocked = openpyxl.load_workbook(io.BytesIO(remote["data"]))
        unlocked.active.protection.disable()
        unprotected = io.BytesIO()
        unlocked.save(unprotected)
        unlocked.close()
        save(unprotected.getvalue())
        export.sync_sheet(server.database, "dummy")
        self.assertEqual(put.call_count, 6)
        self.check_protection(remote["data"])
        book.active["C2"] = "Изменено вручную"
        changed = io.BytesIO()
        book.save(changed)
        book.close()
        save(changed.getvalue())
        with self.assertLogs(level="WARNING"), self.assertRaises(export.TableChanged):
            export.sync_sheet(server.database, "dummy")
        self.assertEqual(put.call_count, 6)
