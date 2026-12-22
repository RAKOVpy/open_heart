"""Публикация отдельной таблицы для просмотра. Источник данных — SQLite."""
import hashlib
import io
import json
import logging
import secrets
import time
from contextlib import closing
from datetime import datetime
from urllib.parse import urlparse
from zipfile import ZipFile

import openpyxl
import requests
import xlsxwriter
from defusedxml.ElementTree import iterparse

PLANS = {"basic": "Только конференция", "lunch": "Конференция и обед",
         "full": "Конференция, обед и ужин"}
DAYS = {"friday": "26 февраля", "saturday": "27 февраля", "both": "26 и 27 февраля"}
ANSWERS = {"yes": "Да", "no": "Нет", None: "—"}
API = "https://cloud-api.yandex.net/v1/disk/resources"
SHEET = "app:/Открытое сердце 2027.xlsx"
TITLES = ["№", "Дата и время (Екб)", "ФИО", "Город", "Церковь", "Вариант участия",
          "Дней", "Даты", "Проживание", "Детей", "Возраст детей, лет",
          "Питание детей", "Согласие"]


def entry_values(item):
    values = json.loads(item["answers"])
    ages = values["ages"]
    return [
        item["seq"], datetime.fromisoformat(item["created"]).replace(tzinfo=None),
        values["fullName"], values["city"], values["church"], PLANS[values["plan"]],
        2 if values["days"] == "both" else 1, DAYS[values["days"]],
        ANSWERS[values["stay"]], len(ages), ", ".join(map(str, ages)),
        ANSWERS[values["childMeals"]], "Да"
    ]


def workbook(entries, password):
    output = io.BytesIO()
    with xlsxwriter.Workbook(output, {"in_memory": True, "strings_to_formulas": False,
                                      "strings_to_urls": False}) as book:
        sheet = book.add_worksheet("Участники")
        widths = [8, 24, 42, 24, 28, 33, 10, 23, 19, 11, 25, 20, 15]
        heading = book.add_format({"bg_color": "#A73611", "font_color": "#FFFFFF",
                                   "bold": True, "valign": "vcenter"})
        date_format = book.add_format({"num_format": "dd.mm.yyyy hh:mm:ss"})
        sheet.freeze_panes(1, 3)
        sheet.set_row(0, 29)
        sheet.set_default_row(20)
        for column, width in enumerate(widths):
            sheet.set_column(column, column, width)
        sheet.write_row(0, 0, TITLES, heading)
        for row, item in enumerate(entries, 1):
            values = entry_values(item)
            sheet.write_number(row, 0, values[0])
            sheet.write_datetime(row, 1, values[1], date_format)
            # Свободный ввод пишем строго как текст, даже если он похож на формулу.
            for col in range(2, 5):
                sheet.write_string(row, col, values[col])
            sheet.write_row(row, 5, values[5:])
        sheet.autofilter(0, 0, max(1, len(entries)), len(TITLES) - 1)
        # На Диске защищаем оригинал, локальную копию можно редактировать.
        if password is not None:
            sheet.protect(password, {"autofilter": True})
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
    """Содержимое файла нельзя безопасно заменить данными этой базы."""


def checked_url(url):
    address = urlparse(url)
    if (address.scheme != "https" or not address.hostname
            or address.username is not None
            or not address.hostname.endswith((".yandex.net", ".yandex.ru", ".yandex.com"))):
        raise ValueError("Некорректный адрес передачи файла")
    return url


def transfer_url(token, suffix, method, **params):
    link = api_get(token, suffix, **params)
    if link.get("method") != method:
        raise ValueError("Некорректный метод передачи файла")
    return checked_url(link["href"])


def download_sheet(token, remote):
    # Временная ссылка не требует заголовка OAuth. Файл остаётся в памяти.
    url = transfer_url(token, "/download", "GET")
    data = io.BytesIO()
    for attempt in range(2):
        with requests.get(url, stream=True, timeout=(5, 45), allow_redirects=False) as response:
            response.raise_for_status()
            if response.status_code == 302 and attempt == 0:
                # Диск может перенаправить запрос в хранилище Яндекса.
                url = checked_url(response.headers["Location"])
                continue
            if response.status_code != 200:
                raise ValueError("Скачивание не подтверждено")
            for chunk in response.iter_content(65536):
                if data.tell() + len(chunk) > 10 * 1024 * 1024:
                    raise TableChanged()
                data.write(chunk)
            break
    if hashlib.md5(data.getbuffer(), usedforsecurity=False).hexdigest() != remote:
        raise RuntimeError("Версия изменилась во время скачивания")
    return data


def matching_rows(data, entries):
    # Редактор может перепаковать XLSX или сохранить старую версию из открытой
    # вкладки. Допустим только точный начальный отрезок строк из этой базы.
    with ZipFile(data) as archive:
        if (sum(part.file_size for part in archive.infolist()) > 64 * 1024 * 1024
                or any(name.lower().startswith(("xl/comments", "xl/threadedcomments",
                                                "xl/drawings/", "xl/vbaproject"))
                       for name in archive.namelist())):
            raise TableChanged()
    with closing(openpyxl.load_workbook(data, read_only=True, keep_links=False)) as book:
        if book.sheetnames != ["Участники"]:
            raise TableChanged()
        sheet = book.worksheets[0]
        sheet.reset_dimensions()  # Не полагаться на диапазон из метаданных редактора.
        count = 0
        for index, row in enumerate(sheet.iter_rows()):
            if any(cell.data_type in ("f", "e", "b") for cell in row):
                raise TableChanged()
            values = ["" if cell.value is None else cell.value for cell in row]
            if not any(value != "" for value in values):
                continue
            if index != count or index > len(entries):
                raise TableChanged()
            expected = TITLES if index == 0 else entry_values(entries[index - 1])
            if index and len(values) > 1 and isinstance(values[1], (float, int)):
                # При смене формата даты редактор может оставить серийный номер Excel.
                values[1] = openpyxl.utils.datetime.from_excel(values[1], book.epoch)
            if values[:len(TITLES)] != expected or any(v != "" for v in values[len(TITLES):]):
                logging.warning("Содержимое строки %d отличается от базы.", index + 1)
                raise TableChanged()
            count += 1
        if not count:
            raise TableChanged()
        return count - 1  # Не учитывать заголовок.


def has_protection(data):
    # В режиме read_only openpyxl не читает настройки защиты листа.
    with ZipFile(data) as archive:
        sheets = [name for name in archive.namelist()
                  if name.startswith("xl/worksheets/") and name.endswith(".xml")]
        if len(sheets) != 1:
            return False
        with archive.open(sheets[0]) as xml:
            for _, element in iterparse(xml):
                if element.tag.endswith("}sheetProtection"):
                    return (element.get("sheet") in ("1", "true")
                            and bool(element.get("password") or element.get("hashValue")))
                element.clear()
    return False


def confirm_on(db, last, digest):
    db.execute("UPDATE sync SET exported=?, checksum=?, pending=NULL", (last, digest))


def confirm(database, last, digest):
    with database() as db:
        confirm_on(db, last, digest)


def verify_revision(token, state, remote, entries):
    """Запрещает перезапись чужих данных. Возвращает True для полной пересохранённой выгрузки."""
    if not remote or remote in (state["checksum"], state["pending"]):
        return False
    if not state["checksum"]:
        # При первом подключении даже похожий файл может быть чужим.
        raise TableChanged()
    data = download_sheet(token, remote)
    count = matching_rows(data, entries)
    logging.info("Сверены строки таблицы с базой: %d из %d.", count, len(entries))
    return count == len(entries) and has_protection(data)


def sync_sheet(database, token):
    # Один писатель. База не блокируется на время сетевых запросов.
    with database() as db:
        state = db.execute("SELECT * FROM sync").fetchone()
        last = db.execute("SELECT coalesce(max(seq), 0) FROM entries").fetchone()[0]
    remote = checksum(token)
    # Старую выгрузку без защиты обновляем один раз даже без новых анкет.
    password = state["sheet_password"]
    if password and remote and remote == state["checksum"] and last == state["exported"]:
        return
    with database() as db:
        entries = db.execute("SELECT * FROM entries WHERE seq <= ? ORDER BY seq", (last,)).fetchall()
    if verify_revision(token, state, remote, entries) and password:
        confirm(database, last, remote)
        return
    digest = upload_sheet(database, token, remote, password, entries)
    confirm(database, last, digest)
    logging.info("Таблица обновлена. Заявок: %d", len(entries))


def upload_sheet(database, token, remote, password, entries):
    # Вызывающий код подтверждает выгрузку вместе с нужными изменениями базы.
    password = password or secrets.token_urlsafe(10)
    content = workbook(entries, password)
    # Диск возвращает md5 как метаданные файла. Помним и незавершённую отправку.
    digest = hashlib.md5(content, usedforsecurity=False).hexdigest()
    url = transfer_url(token, "/upload", "PUT", overwrite="true" if remote else "false")
    if remote and checksum(token) != remote:
        raise RuntimeError("Версия изменилась перед загрузкой")
    with database() as db:
        db.execute("UPDATE sync SET checksum=?, pending=?, exported=-1, sheet_password=?",
                   (remote, digest, password))
    response = requests.put(url, data=content, timeout=(5, 45),
                            allow_redirects=False, headers={"Content-Type": "application/octet-stream"})
    response.raise_for_status()
    if response.status_code not in (201, 202):
        raise ValueError("Загрузка не подтверждена")
    for wait in (0, 1, 2, 4, 8):
        time.sleep(wait)
        if checksum(token) == digest:
            return digest
    raise TimeoutError("Файл ещё не появился на Диске")
