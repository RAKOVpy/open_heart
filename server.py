"""Приём заявок, выгрузка Excel для организатора и синхронизация с Яндекс Диском."""
import hashlib
import io
import json
import logging
import os
import re
import secrets
import socket
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import click
from flask import Flask, abort, redirect, render_template, request, send_file, send_from_directory
from itsdangerous import BadSignature, TimestampSigner
from waitress import serve

from export import DAYS, PLANS, TableChanged, sync_sheet, workbook

ROOT = Path(__file__).parent.resolve()
DATABASE = Path(os.getenv("DATA_DIR", ROOT / "data")) / "registrations.sqlite3"
EKB = timezone(timedelta(hours=5))
EXCEL_SESSION_SECONDS = 30 * 60
EXCEL_COOKIE = {"path": "/excel", "secure": True, "httponly": True, "samesite": "Strict"}
TOKEN = os.getenv("YANDEX_DISK_TOKEN", "").strip()
ENABLED = os.getenv("REGISTRATION_OPEN", "true").lower() == "true"
READY = threading.Event()
CHANGED = threading.Event()
app = Flask(__name__, static_folder=None)
app.config.update(MAX_CONTENT_LENGTH=8192)


@contextmanager
def database():
    connection = sqlite3.connect(DATABASE, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


@contextmanager
def export_lock():
    # Общая блокировка для фоновой выгрузки и reset.py в разных процессах.
    # Отдельный файл не мешает приёму заявок во время запросов к Диску.
    with closing(sqlite3.connect(DATABASE.with_name("export-lock.sqlite3"), timeout=90)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


def initialize():
    DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with database() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS entries (
                seq INTEGER PRIMARY KEY,
                request_id TEXT UNIQUE NOT NULL,
                created TEXT NOT NULL,
                answers TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sync (
                singleton INTEGER PRIMARY KEY CHECK (singleton=1),
                exported INTEGER NOT NULL DEFAULT -1,
                checksum TEXT, pending TEXT, sheet_password TEXT
            );
            INSERT OR IGNORE INTO sync(singleton) VALUES(1);
        """)
        # У уже работающей базы сохранить все заявки и историю синхронизации.
        if "sheet_password" not in {row["name"] for row in db.execute("PRAGMA table_info(sync)")}:
            db.execute("ALTER TABLE sync ADD COLUMN sheet_password TEXT")


def excel_key():
    try:
        key = DATABASE.with_name("excel.key").read_bytes()
    except FileNotFoundError:
        return None
    return key if re.fullmatch(rb"[A-Za-z0-9_-]{32}", key) else None


@app.cli.command("excel")
@click.option("--rotate", is_flag=True, help="Сменить пароль для скачивания.")
def excel_access(rotate):
    """Включить скачивание Excel и показать пароль в терминале владельца."""
    path = DATABASE.with_name("excel.key")
    if not DATABASE.is_file():
        raise click.ClickException("База сайта не найдена.")
    if rotate or not path.exists():
        # Файл с правами 0600 остаётся в томе, отдельно от резервных копий SQLite.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(secrets.token_urlsafe(24).encode("ascii"))
        os.replace(tmp.name, path)
    key = excel_key()
    if key is None:
        raise click.ClickException("Файл пароля повреждён. Выполните sh excel.sh --rotate.")
    click.echo("https://openheartekb.ru/excel")
    click.echo("Пароль организатора: " + key.decode("ascii"))


def validate(data):
    keys = {"id", "plan", "fullName", "city", "church", "days", "stay",
            "children", "ages", "childMeals", "consent"}
    if not isinstance(data, dict) or set(data) != keys or data["consent"] is not True:
        abort(400)
    if not isinstance(data["id"], str) or not re.fullmatch("[a-f0-9]{32}", data["id"]):
        abort(400)
    for name, options in (("plan", PLANS), ("days", DAYS),
                          ("stay", ("yes", "no")), ("children", ("yes", "no"))):
        if not isinstance(data[name], str) or data[name] not in options:
            abort(400)
    for name, limit in (("fullName", 160), ("city", 100), ("church", 160)):
        text = data[name]
        if not isinstance(text, str) or len(text) > limit or re.search(
                r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]", text):
            abort(400)
        data[name] = text.strip()
        if not data[name] and name != "church":
            abort(400)
    ages = data["ages"]
    if (not isinstance(ages, list) or len(ages) > 50
            or bool(ages) != (data["children"] == "yes")
            or any(type(age) is not int or not 0 <= age < 18 for age in ages)):
        abort(400)
    if ages and data["plan"] != "basic":
        if data["childMeals"] not in ("yes", "no"):
            abort(400)
    elif data["childMeals"] is not None:
        abort(400)
    return data


@app.after_request
def headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; "
        "object-src 'none'; form-action 'self'"
    )
    if request.path == "/excel":
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    else:
        response.headers["Cache-Control"] = "no-store" if request.path.startswith("/api/") else "no-cache"
    return response


@app.get("/")
@app.get("/<filename>")
def site(filename="index.html"):
    if filename not in ("index.html", "main.js", "style.css", "open-heart-2027.ics"):
        abort(404)
    return send_from_directory(ROOT, filename)


@app.get("/assets/<path:filename>")
def assets(filename):
    return send_from_directory(ROOT / "assets", filename)


def excel_version(count, last_entry):
    # Записи только добавляются либо очищаются целиком. Идентификатор отличает
    # новые заявки от старых при совпадении номера и времени после очистки.
    last_id = last_entry["request_id"] if last_entry else ""
    return hashlib.sha256(f"{count}/{last_id}".encode()).hexdigest()


def excel_summary():
    # Оба показателя из одного снимка базы, без чтения ответов и сборки XLSX.
    with database() as db:
        row = db.execute("""
            SELECT (SELECT count(*) FROM entries) AS total, created, request_id
            FROM entries ORDER BY seq DESC LIMIT 1
        """).fetchone()
    count = row["total"] if row else 0
    latest = None
    if row:
        latest = datetime.fromisoformat(row["created"]).astimezone(EKB).strftime("%d.%m.%Y, %H:%M:%S")
    previous = request.cookies.get("excel_version")
    comparison = None
    if previous:
        comparison = ("Список совпадает с последней выгрузкой в этом браузере."
                      if previous == excel_version(count, row) else
                      "Список изменился после последней выгрузки в этом браузере.")
    return {"count": count, "latest": latest, "comparison": comparison}


def excel_session_valid(signer):
    cookie = request.cookies.get("excel_session")
    if not signer or not cookie:
        return False
    try:
        return signer.unsign(cookie, max_age=EXCEL_SESSION_SECONDS) == b"organizer"
    except BadSignature:
        return False


@app.route("/excel", methods=["GET", "POST"])
def excel_page():
    # Схему определяет Waitress после проверки адреса прокси.
    if not request.is_secure:
        abort(403)
    key = excel_key()
    signer = TimestampSigner(key, salt="excel-session") if key else None
    authenticated = excel_session_valid(signer)
    if request.method != "POST":
        if request.args.get("summary") == "1":
            if not authenticated:
                abort(403)
            return excel_summary()
        return render_template("excel.html", summary=excel_summary() if authenticated else None)
    if (request.mimetype != "application/x-www-form-urlencoded"
            or request.headers.get("Sec-Fetch-Site") == "cross-site"):
        abort(403)
    action = request.form.get("action")
    if action == "logout":
        response = redirect("/excel", code=303)
        response.delete_cookie("excel_session", **EXCEL_COOKIE)
        response.delete_cookie("excel_version", **EXCEL_COOKIE)
        return response
    if action == "download":
        if not authenticated:
            return render_template("excel.html", error="Введите пароль ещё раз, чтобы скачать список."), 403
        return download_excel()

    supplied = request.form.get("password", "").strip().encode("utf-8")
    if key is None or not secrets.compare_digest(key, supplied):
        return render_template("excel.html", error="Проверьте пароль организатора и попробуйте ещё раз."), 403
    if action == "login":
        response = redirect("/excel", code=303)
        response.set_cookie("excel_session", signer.sign(b"organizer").decode("ascii"),
                            max_age=EXCEL_SESSION_SECONDS, **EXCEL_COOKIE)
        return response
    # Для уже открытых страниц с прежней формой скачивания по паролю.
    return download_excel()


def download_excel():
    with database() as db:
        entries = db.execute("SELECT seq, request_id, created, answers FROM entries ORDER BY seq").fetchall()
    stamp = datetime.now(EKB).strftime("%Y-%m-%d_%H-%M-%S")
    response = send_file(
        io.BytesIO(workbook(entries, password=None)), as_attachment=True,
        download_name=f"open-heart-2027_{stamp}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        conditional=False, etag=False,
    )
    # Версия именно тех строк, которые попали в файл. Она не даёт прав доступа.
    version = excel_version(len(entries), entries[-1] if entries else None)
    response.set_cookie("excel_version", version, max_age=30 * 86400, **EXCEL_COOKIE)
    return response


@app.get("/api/status")
def status():
    return {"open": ENABLED and READY.is_set()}


@app.post("/api/register")
def register():
    if not ENABLED or not READY.is_set():
        abort(503)
    if request.mimetype != "application/json" or request.headers.get("Sec-Fetch-Site") == "cross-site":
        abort(403)
    data = validate(request.get_json(silent=True))
    key = data.pop("id")
    answers = json.dumps(data, sort_keys=True, ensure_ascii=False)
    created = datetime.now(EKB).isoformat(timespec="seconds")
    with database() as db:
        inserted = db.execute(
            "INSERT INTO entries(request_id,created,answers) VALUES(?,?,?) "
            "ON CONFLICT(request_id) DO NOTHING", (key, created, answers)
        ).rowcount
        if not inserted and db.execute(
            "SELECT answers FROM entries WHERE request_id=?", (key,)
        ).fetchone()[0] != answers:
            abort(409)
    CHANGED.set()
    return {"accepted": True}, 201 if inserted else 200


def worker():
    # После первого подтверждённого экспорта перезапуск не должен закрывать
    # анкету на время сбоя Диска. Без токена worker не запускается.
    with database() as db:
        if db.execute("SELECT checksum FROM sync").fetchone()[0]:
            READY.set()
    retries = 0
    first_sync = True
    while True:
        CHANGED.clear()
        try:
            with export_lock():
                sync_sheet(database, TOKEN)
            if first_sync or retries:
                logging.info("Таблица на Диске доступна.")
                READY.set()
                first_sync = False
            retries = 0
            CHANGED.wait(300)
            time.sleep(1)  # Объединить заявки, поступившие одновременно.
        except Exception as exc:
            # Ответы API, адрес загрузки, токен и анкеты в журнал не выводятся.
            code = getattr(getattr(exc, "response", None), "status_code", None)
            delay = min(300, 10 * 2 ** min(retries, 5))
            if isinstance(exc, TableChanged) and retries == 0:
                logging.warning("Файл отличается от базы. Перезапись остановлена. "
                                "Заявки сохранены в SQLite. Проверьте таблицу на Диске.")
            logging.warning("Экспорт отложен (%s, HTTP %s). Повтор через %s с.",
                            type(exc).__name__, code or "-", delay)
            retries += 1
            time.sleep(delay)


def proxy_options():
    proxy = os.getenv("TRUSTED_PROXY", "").strip()
    if not proxy:
        return {}
    try:
        address = socket.gethostbyname(proxy)
    except OSError:
        logging.warning("Не удалось определить адрес TRUSTED_PROXY. Выгрузка Excel закрыта.")
        return {}
    return {"trusted_proxy": address, "trusted_proxy_headers": {"x-forwarded-proto"}}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    os.umask(0o077)
    initialize()
    if TOKEN:
        threading.Thread(target=worker, daemon=True).start()
    else:
        logging.warning("Нет токена Диска. Включён просмотр без приёма заявок.")
    serve(app, host=os.getenv("BIND_HOST", "127.0.0.1"), port=8080,
          threads=4, max_request_body_size=8192, max_request_header_size=16384,
          **proxy_options())
