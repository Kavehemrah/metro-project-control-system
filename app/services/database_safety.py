"""Safe backup and restore helpers for the single-project SQLite database."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path


_REQUIRED_TABLES = {"project", "activity", "kpi"}


def _resolved(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def _open_readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30)


def validate_project_database(path: str | Path) -> None:
    """Reject missing, corrupt, incomplete, or multi-project database files."""
    database = _resolved(path)
    if not database.is_file() or database.stat().st_size == 0:
        raise ValueError(f"فایل دیتابیس معتبر نیست یا خالی است: {database}")

    connection = None
    try:
        connection = _open_readonly(database)
        checks = [row[0] for row in connection.execute("PRAGMA quick_check").fetchall()]
        if not checks or any(result != "ok" for result in checks):
            raise ValueError("ساختار داخلی فایل دیتابیس سالم نیست.")

        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        missing = sorted(_REQUIRED_TABLES - tables)
        if missing:
            raise ValueError(
                "فایل انتخاب‌شده ساختار دیتابیس کنترل پروژه را ندارد؛ "
                f"جدول‌های ضروری موجود نیستند: {', '.join(missing)}"
            )

        project_count = connection.execute(
            "SELECT COUNT(*) FROM project"
        ).fetchone()[0]
        if project_count != 1:
            raise ValueError(
                "این نسخه فقط برای دیتابیس تک‌پروژه‌ای مترو بهارستان طراحی شده است؛ "
                f"تعداد پروژه‌های موجود در فایل: {project_count}"
            )
    except sqlite3.DatabaseError as error:
        raise ValueError(f"خواندن فایل دیتابیس ممکن نیست: {error}") from error
    finally:
        if connection is not None:
            connection.close()


def _temporary_database_path(parent: Path, prefix: str) -> Path:
    descriptor, filename = tempfile.mkstemp(
        prefix=prefix,
        suffix=".tmp",
        dir=str(parent),
    )
    os.close(descriptor)
    return Path(filename)


def _copy_with_sqlite_backup(source: Path, destination: Path) -> None:
    source_connection = None
    destination_connection = None
    try:
        source_connection = _open_readonly(source)
        destination_connection = sqlite3.connect(destination, timeout=30)
        source_connection.backup(destination_connection)
        destination_connection.commit()
    finally:
        if destination_connection is not None:
            destination_connection.close()
        if source_connection is not None:
            source_connection.close()


def create_database_backup(
    source_path: str | Path,
    destination_path: str | Path,
) -> Path:
    """Create a transactionally consistent SQLite backup and replace atomically."""
    source = _resolved(source_path)
    destination = _resolved(destination_path)
    if source == destination:
        raise ValueError("مسیر نسخه پشتیبان نمی‌تواند با دیتابیس اصلی یکسان باشد.")

    validate_project_database(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary_database_path(destination.parent, f".{destination.name}.")
    try:
        _copy_with_sqlite_backup(source, temporary)
        validate_project_database(temporary)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def _next_safety_backup_path(database: Path) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = database.with_name(
        f"{database.stem}.pre-restore-{timestamp}{database.suffix}"
    )
    counter = 1
    while candidate.exists():
        candidate = database.with_name(
            f"{database.stem}.pre-restore-{timestamp}-{counter}{database.suffix}"
        )
        counter += 1
    return candidate


def restore_database_from_backup(
    backup_path: str | Path,
    database_path: str | Path,
) -> Path | None:
    """
    Restore a validated backup atomically.

    A consistent snapshot of the current database is created first whenever
    the current database exists. The returned path points to that snapshot.
    """
    backup = _resolved(backup_path)
    database = _resolved(database_path)
    if backup == database:
        raise ValueError("فایل پشتیبان و دیتابیس اصلی نباید یکسان باشند.")

    validate_project_database(backup)
    database.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary_database_path(database.parent, f".{database.name}.restore.")
    safety_backup: Path | None = None

    try:
        _copy_with_sqlite_backup(backup, temporary)
        validate_project_database(temporary)

        if database.exists():
            safety_backup = _next_safety_backup_path(database)
            create_database_backup(database, safety_backup)

        # The application opens short-lived SQLite connections. Remove stale
        # sidecars before replacing the main file so they cannot be replayed
        # against the restored database.
        Path(f"{database}-wal").unlink(missing_ok=True)
        Path(f"{database}-shm").unlink(missing_ok=True)
        os.replace(temporary, database)
    finally:
        temporary.unlink(missing_ok=True)

    return safety_backup
