import io
import os
import secrets
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import openpyxl
import requests
from waitress import create_server
from werkzeug.test import Client

import export
import reset
import server


def form(**changes):
    return dict({"id": secrets.token_hex(16), "fullName": "Участник Тестовый",
                 "city": "Екатеринбург", "church": "", "days": "both", "stay": "no",
                 "children": "no", "ages": [], "childMeals": None, "plan": "basic",
                 "consent": True}, **changes)


class RegistrationCase(unittest.TestCase):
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


class RegistrationTests(RegistrationCase):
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
                    "/export.py", "/reset.py", "/reset.sh", "/README.md", "/Готово/Открытое сердце.html"):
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


class ExcelTests(RegistrationCase):
    def key(self, *args):
        result = server.app.test_cli_runner().invoke(args=["excel", *args])
        self.assertEqual(result.exit_code, 0)
        key = server.DATABASE.with_name("excel.key").read_text()
        self.assertIn(key, result.output)
        return key

    def download(self, password, **kwargs):
        return self.client.post("/excel", base_url="https://localhost",
                                data={"password": password}, **kwargs)

    def summary(self):
        return self.client.get("/excel?summary=1", base_url="https://localhost")

    def action(self, name):
        return self.client.post("/excel", base_url="https://localhost", data={"action": name})

    def login(self, key):
        return self.client.post("/excel", base_url="https://localhost",
                                data={"action": "login", "password": key})

    @patch("server.workbook")
    def test_summary_before_download(self, build):
        key = self.key()
        self.assertEqual(self.summary().status_code, 403)
        self.assertEqual(self.action("download").status_code, 403)
        response = self.login(key)
        self.assertEqual(response.status_code, 303)
        cookie = response.headers["Set-Cookie"]
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/excel"):
            self.assertIn(flag, cookie)
        self.assertNotIn(key, cookie)
        self.assertEqual(self.summary().json, {"count": 0, "latest": None, "comparison": None})
        page = self.client.get("/excel", base_url="https://localhost")
        self.assertIn("Заявок пока нет", page.text)
        submission = form()
        self.assertEqual(self.post(submission), 201)
        with server.database() as db:
            db.execute("UPDATE entries SET created='2026-12-22T22:30:45+00:00'")
        self.assertEqual(self.post(submission), 200)
        stats = self.summary()
        self.assertTrue(stats.cache_control.no_store)
        self.assertEqual(stats.json, {"count": 1, "latest": "23.12.2026, 03:30:45", "comparison": None})
        self.assertEqual(self.post(form()), 201)
        server.READY.clear()
        self.assertEqual(self.summary().json["count"], 2)
        self.assertEqual(self.action("logout").status_code, 303)
        self.assertEqual(self.summary().status_code, 403)
        self.assertEqual(self.action("download").status_code, 403)
        build.assert_not_called()

    def test_summary_compares_actual_download(self):
        self.login(self.key())
        self.assertEqual(self.post(form()), 201)
        self.assertIsNone(self.summary().json["comparison"])
        self.assertEqual(self.action("download").status_code, 200)
        self.assertIn("совпадает", self.summary().json["comparison"])
        self.assertEqual(self.post(form()), 201)
        self.assertIn("изменился", self.summary().json["comparison"])
        self.assertEqual(self.action("download").status_code, 200)
        self.assertIn("совпадает", self.summary().json["comparison"])
        self.assertEqual(self.client.get("/excel?summary=1").status_code, 403)
        self.key("--rotate")
        self.assertEqual(self.summary().status_code, 403)
        self.assertEqual(self.action("download").status_code, 403)

    def test_summary_session_expiration(self):
        self.login(self.key())
        self.assertEqual(self.summary().status_code, 200)
        with patch.object(server, "EXCEL_SESSION_SECONDS", -1):
            self.assertEqual(self.summary().status_code, 403)
            self.assertEqual(self.action("download").status_code, 403)

    @patch.dict(os.environ, TRUSTED_PROXY="proxy-container")
    @patch("server.socket.gethostbyname", return_value="172.19.0.3")
    def test_waitress_https_via_caddy(self, lookup):
        opts = server.proxy_options()
        lookup.assert_called_once_with("proxy-container")
        httpd = create_server(server.app, host="127.0.0.1", port=0, **opts)
        self.addCleanup(httpd.close)
        self.addCleanup(httpd.task_dispatcher.shutdown)
        # Включает реальную обработку заголовков Waitress перед Flask.
        client = Client(httpd.application)
        proxy = {"REMOTE_ADDR": "172.19.0.3"}
        headers = {"X-Forwarded-Proto": "https"}
        self.assertEqual(client.get("/excel", environ_overrides=proxy).status_code, 403)
        self.assertEqual(client.get("/excel", headers=headers,
                                    environ_overrides={"REMOTE_ADDR": "172.19.0.4"}).status_code, 403)
        page = client.get("/excel", headers=headers, environ_overrides=proxy)
        self.assertEqual(page.status_code, 200)
        self.assertIn('type="password"', page.text)
        self.assertEqual(client.post("/excel", data={"password": "wrong"}, headers=headers,
                                     environ_overrides=proxy).status_code, 403)
        result = client.post("/excel", data={"password": self.key()}, headers=headers,
                             environ_overrides=proxy)
        self.assertEqual(result.status_code, 200)
        self.assertIn("attachment", result.headers["Content-Disposition"])

    def test_unknown_proxy(self):
        with patch.dict(os.environ, TRUSTED_PROXY=""):
            self.assertEqual(server.proxy_options(), {})
        with patch.dict(os.environ, TRUSTED_PROXY="proxy-container"), \
                patch("server.socket.gethostbyname", side_effect=OSError), self.assertLogs(level="WARNING"):
            self.assertEqual(server.proxy_options(), {})

    def test_private_export(self):
        self.assertEqual(self.post(form()), 201)
        with patch("server.workbook") as build:
            for value in ("", "любой пароль", "A" * 32):
                self.assertEqual(self.download(value).status_code, 403)
            key = self.key()
            page = self.client.get("/excel", base_url="https://localhost")
            self.assertEqual(page.status_code, 200)
            self.assertIn('type="password"', page.text)
            self.assertNotIn(key, page.text)
            self.assertNotIn("Участник Тестовый", page.text)
            self.assertTrue(page.cache_control.no_store)
            self.assertEqual(self.client.post("/excel", data={"password": key}).status_code, 403)
            self.assertEqual(self.download(key, headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
            self.assertEqual(self.download("", query_string={"password": key}).status_code, 403)
            denied = self.download("ошибка")
            self.assertEqual(denied.status_code, 403)
            self.assertNotIn("Участник Тестовый", denied.text)
            self.assertTrue(denied.cache_control.no_store)
            for path in ("/excel.key", "/data/excel.key", "/excel.sh", "/templates/excel.html"):
                self.assertEqual(self.client.get(path).status_code, 404)
            server.DATABASE.with_name("excel.key").write_bytes(b"")
            self.assertEqual(self.download("").status_code, 403)
            build.assert_not_called()

    def test_rotation(self):
        original = self.key()
        server.initialize()
        self.assertEqual(self.key(), original)
        replacement = self.key("--rotate")
        self.assertNotEqual(original, replacement)
        self.assertEqual(self.download(original).status_code, 403)
        result = self.download(replacement)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(export.matching_rows(io.BytesIO(result.data), []), 0)

    @patch("export.requests.get", side_effect=AssertionError)
    @patch("export.requests.put", side_effect=AssertionError)
    def test_live_snapshot_without_disk(self, put, get):
        key = self.key()
        self.assertEqual(self.post(form(church="=1+2")), 201)
        first = self.download(key)
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.cache_control.no_store)
        self.assertTrue(first.cache_control.private)
        self.assertIn("attachment", first.headers["Content-Disposition"])
        self.assertIn(".xlsx", first.headers["Content-Disposition"])
        self.assertEqual(first.mimetype, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertEqual(export.matching_rows(io.BytesIO(first.data), self.rows()), 1)
        self.assertEqual(self.post(form(plan="lunch", children="yes", ages=[4], childMeals="yes")), 201)
        server.READY.clear()
        result = self.download(key)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(export.matching_rows(io.BytesIO(result.data), self.rows()), 2)
        with closing(openpyxl.load_workbook(io.BytesIO(result.data))) as book:
            self.assertFalse(book.active.protection.sheet)
            self.assertEqual(book.active["E2"].data_type, "s")
            self.assertEqual(book.active["K3"].value, "4")
        get.assert_not_called()
        put.assert_not_called()


class ResetTests(RegistrationCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(server, "TOKEN", "dummy"))
        self.enterContext(patch("export.time.sleep"))
        self.enterContext(patch("export.transfer_url", return_value="https://up.dst.yandex.net/path"))
        self.enterContext(patch("export.checksum", side_effect=self.checksum))
        self.enterContext(patch("export.download_sheet", side_effect=lambda *args: io.BytesIO(self.file)))
        self.put = self.enterContext(patch("export.requests.put", side_effect=self.upload))
        self.assertEqual(self.post(form()), 201)
        self.assertEqual(self.post(form(plan="lunch")), 201)
        self.file = None
        export.sync_sheet(server.database, server.TOKEN)
        self.put.reset_mock()

    def checksum(self, token):
        if self.file is not None:
            return export.hashlib.md5(self.file, usedforsecurity=False).hexdigest()

    def upload(self, url, data, **kwargs):
        self.file = data
        return Mock(status_code=201)

    def run_command(self, reply, status):
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO(reply)), redirect_stdout(out):
            self.assertEqual(reset.main(), status)
        self.assertNotIn(server.TOKEN, out.getvalue())
        self.assertNotIn("Участник Тестовый", out.getvalue())
        return out.getvalue()

    def backups(self):
        return list((server.DATABASE.parent / "backups").glob("*.sqlite3"))

    def test_reset_and_next_registration(self):
        before = self.rows()
        protection = self.check_protection(self.file)
        message = self.run_command("RESET 2\n", 0)
        self.assertIn("Заявок в базе: 2", message)
        self.assertEqual(len(self.backups()), 1)
        with closing(sqlite3.connect(self.backups()[0])) as backup:
            self.assertEqual(backup.execute("SELECT * FROM entries ORDER BY seq").fetchall(),
                             [tuple(row) for row in before])
            self.assertEqual(backup.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.rows(), [])
        self.assertEqual(export.matching_rows(io.BytesIO(self.file), []), 0)
        self.assertEqual(self.check_protection(self.file), protection)
        with server.database() as db:
            state = db.execute("SELECT * FROM sync").fetchone()
            self.assertEqual(state["exported"], 0)
            self.assertEqual(state["checksum"], self.checksum(server.TOKEN))
            self.assertIsNone(state["pending"])
        self.run_command("", 0)
        self.put.assert_called_once()
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.post(form()), 201)
        self.assertEqual(self.rows()[0]["seq"], 1)
        export.sync_sheet(server.database, server.TOKEN)
        self.assertEqual(export.matching_rows(io.BytesIO(self.file), self.rows()), 1)

    def test_cancel_or_missing_token(self):
        for reply in ("", "\n", "yes\n", "RESET 1\n"):
            self.run_command(reply, 1)
        with patch.object(server, "TOKEN", ""):
            with redirect_stdout(io.StringIO()), patch("builtins.input", return_value="RESET 2"):
                self.assertEqual(reset.main(), 1)
        self.assertEqual(len(self.rows()), 2)
        self.assertFalse(self.backups())
        self.put.assert_not_called()

    def test_failed_backup(self):
        with patch("reset.tempfile.mkstemp", side_effect=OSError("dummy")):
            self.run_command("RESET 2\n", 1)
        self.assertEqual(len(self.rows()), 2)
        self.put.assert_not_called()

    def test_edited_sheet(self):
        book = openpyxl.load_workbook(io.BytesIO(self.file))
        book.active["D2"] = "Изменено вручную"
        edited = io.BytesIO()
        book.save(edited)
        book.close()
        self.file = edited.getvalue()
        with self.assertLogs(level="WARNING"):
            self.run_command("RESET 2\n", 1)
        self.assertEqual(len(self.rows()), 2)
        self.put.assert_not_called()

    def test_resaved_sheet(self):
        book = openpyxl.load_workbook(io.BytesIO(self.file))
        book.active.column_dimensions["A"].width = 15
        edited = io.BytesIO()
        book.save(edited)
        book.close()
        self.file = edited.getvalue()
        self.run_command("RESET 2\n", 0)
        self.assertEqual(self.rows(), [])
        self.assertEqual(export.matching_rows(io.BytesIO(self.file), []), 0)

    def test_new_registration_before_confirmation(self):
        def new_entry(prompt):
            self.assertEqual(self.post(form()), 201)
            return "RESET 2"
        with patch("builtins.input", side_effect=new_entry):
            self.run_command("", 1)
        self.assertEqual(len(self.rows()), 3)
        self.put.assert_not_called()

    def test_new_registration_during_upload(self):
        def new_entry(*args, **kwargs):
            self.assertEqual(self.post(form()), 201)
            return self.upload(*args, **kwargs)
        self.put.side_effect = new_entry
        self.run_command("RESET 2\n", 1)
        self.assertEqual(len(self.rows()), 3)
        self.put.side_effect = self.upload
        export.sync_sheet(server.database, server.TOKEN)
        self.assertEqual(export.matching_rows(io.BytesIO(self.file), self.rows()), 3)

    def test_upload_not_confirmed(self):
        def timeout(*args, **kwargs):
            self.upload(*args, **kwargs)
            raise requests.Timeout("dummy")
        self.put.side_effect = timeout
        self.run_command("RESET 2\n", 1)
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(len(self.backups()), 1)
        self.put.side_effect = self.upload
        export.sync_sheet(server.database, server.TOKEN)
        self.assertEqual(export.matching_rows(io.BytesIO(self.file), self.rows()), 2)
