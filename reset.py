"""Интерактивная очистка тестовых регистраций. Запуск через sh reset.sh."""
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone

import export
import server


class Cancelled(Exception):
    pass


def registration_ids(db):
    return [row[0] for row in db.execute("SELECT request_id FROM entries ORDER BY seq")]


def check_snapshot(db, expected):
    if registration_ids(db) != expected:
        raise Cancelled("Состав заявок изменился. Проверьте список перед новой попыткой.")


def backup(expected):
    folder = server.DATABASE.parent / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    prefix = datetime.now(timezone.utc).strftime("before-reset-%Y%m%d-%H%M%SZ-")
    fd, path = tempfile.mkstemp(dir=folder, prefix=prefix, suffix=".sqlite3")
    os.close(fd)
    with server.database() as source, closing(sqlite3.connect(path)) as copy:
        source.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise Cancelled("Не удалось проверить целостность резервной копии.")
        check_snapshot(copy, expected)
    print("Резервная копия проверена:", path, flush=True)


def reset(expected):
    if not expected:
        raise Cancelled("Нет заявок для очистки.")
    with server.export_lock():
        with server.database() as db:
            check_snapshot(db, expected)
            state = db.execute("SELECT * FROM sync").fetchone()
            entries = db.execute("SELECT * FROM entries ORDER BY seq").fetchall()
        remote = export.checksum(server.TOKEN)
        export.verify_revision(server.TOKEN, state, remote, entries)
        backup(expected)
        print("Обновляю таблицу на Яндекс Диске…", flush=True)
        digest = export.upload_sheet(server.database, server.TOKEN, remote,
                                     state["sheet_password"], [])
        # До подтверждения Диска заявки остаются на месте. Если во время
        # выгрузки пришла новая, pending позволит фоновому процессу вернуть
        # все строки на Диск, даже если команда прервалась.
        with server.database() as db:
            db.execute("BEGIN IMMEDIATE")
            check_snapshot(db, expected)
            # seq — INTEGER PRIMARY KEY без AUTOINCREMENT, следующий номер будет 1.
            db.execute("DELETE FROM entries")
            export.confirm_on(db, 0, digest)


def main():
    if not server.DATABASE.is_file():
        print("База сайта не найдена. Очистка отменена.")
        return 1
    with server.database() as db:
        expected = registration_ids(db)
    count = len(expected)
    print("Заявок в базе:", count)
    if not count:
        print("База уже пуста. Изменений нет.")
        return 0
    if not server.TOKEN:
        print("Нет токена Яндекс Диска. Очистка отменена.")
        return 1
    print("Будут удалены ВСЕ заявки из базы и таблицы, включая реальные.")
    print("Закройте таблицу в браузере. Перед очисткой будет создана резервная копия.")
    phrase = f"RESET {count}"
    try:
        if input(f"Для подтверждения введите {phrase} или нажмите Enter для отмены: ") != phrase:
            raise Cancelled("Подтверждение не получено.")
        reset(expected)
    except EOFError:
        print("Подтверждение не получено.")
    except KeyboardInterrupt:
        print("Команда прервана. Проверьте число заявок перед повторным запуском.")
        return 1
    except Cancelled as exc:
        print(exc)
    except export.TableChanged:
        print("На Диске обнаружены другие данные. Проверьте таблицу.")
    except Exception as exc:
        # Не выводить адреса загрузки, токены и ответы API.
        print(f"Ошибка при очистке ({type(exc).__name__}).")
    else:
        print(f"Удалено заявок: {count}. На Диске остались заголовки. Нумерация начнётся с 1.")
        return 0
    print("Очистка отменена. Заявки сохранены в базе.")
    return 1


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(main())
