"""Публикация отдельной таблицы для просмотра. Источник данных — SQLite."""
import hashlib
import io
import json
import logging
import time
from datetime import datetime
from urllib.parse import urlparse

import requests
import xlsxwriter

PLANS = {"basic": "Только конференция", "lunch": "Конференция и обед",
         "full": "Конференция, обед и ужин"}
DAYS = {"friday": "26 февраля", "saturday": "27 февраля", "both": "26 и 27 февраля"}
ANSWERS = {"yes": "Да", "no": "Нет", None: "—"}
API = "https://cloud-api.yandex.net/v1/disk/resources"
SHEET = "app:/Открытое сердце 2027.xlsx"


def workbook(entries):
    output = io.BytesIO()
    with xlsxwriter.Workbook(output, {"in_memory": True, "strings_to_formulas": False,
                                      "strings_to_urls": False}) as book:
        sheet = book.add_worksheet("Участники")
        titles = ["№", "Дата и время (Екб)", "ФИО", "Город", "Церковь", "Вариант участия",
                  "Дней", "Даты", "Проживание", "Детей", "Возраст детей, лет",
                  "Питание детей", "Согласие"]
        widths = [8, 24, 42, 24, 28, 33, 10, 23, 19, 11, 25, 20, 15]
        heading = book.add_format({"bg_color": "#A73611", "font_color": "#FFFFFF",
                                   "bold": True, "valign": "vcenter"})
        date_format = book.add_format({"num_format": "dd.mm.yyyy hh:mm:ss"})
        sheet.freeze_panes(1, 3)
        sheet.set_row(0, 29)
        sheet.set_default_row(20)
        for column, width in enumerate(widths):
            sheet.set_column(column, column, width)
        sheet.write_row(0, 0, titles, heading)
        for row, item in enumerate(entries, 1):
            values = json.loads(item["answers"])
            ages = values["ages"]
            sheet.write_number(row, 0, item["seq"])
            sheet.write_datetime(row, 1, datetime.fromisoformat(item["created"]).replace(tzinfo=None),
                                 date_format)
            # Свободный ввод пишем строго как текст, даже если он похож на формулу.
            for col, field in enumerate(("fullName", "city", "church"), 2):
                sheet.write_string(row, col, values[field])
            sheet.write_row(row, 5, [
                PLANS[values["plan"]],
                2 if values["days"] == "both" else 1, DAYS[values["days"]],
                ANSWERS[values["stay"]], len(ages), ", ".join(map(str, ages)),
                ANSWERS[values["childMeals"]], "Да"
            ])
        sheet.autofilter(0, 0, max(1, len(entries)), len(titles) - 1)
    return output.getvalue()


def api_get(token, suffix="", **params):
    response = requests.get(API + suffix, params={"path": SHEET, **params},
                            headers={"Authorization": "OAuth " + token, "Accept": "application/json"},
                            timeout=(5, 15), allow_redirects=False)
    if not suffix and response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


def checksum(token):
    metadata = api_get(token, fields="md5")
    if metadata is None:
        return None
    if not metadata.get("md5"):
        raise ValueError("Нет контрольной суммы")
    return metadata["md5"]


class TableChanged(Exception):
    """Файл на Диске не принадлежит этой базе или был изменён вручную."""


def sync_sheet(database, token):
    # Один писатель. База не блокируется на время сетевых запросов.
    with database() as db:
        state = db.execute("SELECT * FROM sync").fetchone()
        last = db.execute("SELECT coalesce(max(seq), 0) FROM entries").fetchone()[0]
    remote = checksum(token)
    if remote and remote not in (state["checksum"], state["pending"]):
        raise TableChanged()
    if remote and remote == state["checksum"] and last == state["exported"]:
        return
    with database() as db:
        entries = db.execute("SELECT * FROM entries WHERE seq <= ? ORDER BY seq", (last,)).fetchall()
    content = workbook(entries)
    # Диск возвращает md5 как метаданные файла. Помним и незавершённую отправку.
    digest = hashlib.md5(content, usedforsecurity=False).hexdigest()
    with database() as db:
        db.execute("UPDATE sync SET checksum=?, pending=?, exported=-1", (remote, digest))
    upload = api_get(token, "/upload", overwrite="true" if remote else "false")
    address = urlparse(upload["href"])
    if (address.scheme != "https" or not address.hostname
            or not address.hostname.endswith((".yandex.net", ".yandex.ru", ".yandex.com"))
            or upload.get("method") != "PUT"):
        raise ValueError("Некорректный адрес загрузки")
    response = requests.put(upload["href"], data=content, timeout=(5, 45),
                            allow_redirects=False, headers={"Content-Type": "application/octet-stream"})
    response.raise_for_status()
    if response.status_code not in (201, 202):
        raise ValueError("Загрузка не подтверждена")
    for wait in (0, 1, 2, 4, 8):
        time.sleep(wait)
        if checksum(token) == digest:
            with database() as db:
                db.execute("UPDATE sync SET exported=?, checksum=?, pending=NULL", (last, digest))
            logging.info("Таблица обновлена. Заявок: %d", len(entries))
            return
    raise TimeoutError("Файл ещё не появился на Диске")
