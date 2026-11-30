import sqlite3

import pytest

from app.services.database_safety import (
    create_database_backup,
    restore_database_from_backup,
    validate_project_database,
)


def make_database(path, project_names):
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE project (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE activity (id INTEGER PRIMARY KEY, title TEXT);
            CREATE TABLE kpi (id INTEGER PRIMARY KEY, project_id INTEGER);
            """
        )
        connection.executemany(
            "INSERT INTO project(id, name) VALUES(?, ?)",
            list(enumerate(project_names, start=1)),
        )
        connection.execute("INSERT INTO activity(id, title) VALUES(1, 'ریل‌گذاری')")
        connection.execute("INSERT INTO kpi(id, project_id) VALUES(1, 1)")
        connection.commit()
    finally:
        connection.close()


def read_project_names(path):
    connection = sqlite3.connect(path)
    try:
        return [
            row[0]
            for row in connection.execute("SELECT name FROM project ORDER BY id")
        ]
    finally:
        connection.close()


def test_create_database_backup_produces_valid_sqlite_snapshot(tmp_path):
    source = tmp_path / "project.db"
    backup = tmp_path / "backup.db"
    make_database(source, ["پروژه مترو بهارستان"])

    result = create_database_backup(source, backup)

    assert result == backup.resolve()
    validate_project_database(backup)
    assert read_project_names(backup) == ["پروژه مترو بهارستان"]


def test_restore_creates_pre_restore_snapshot_and_replaces_database(tmp_path):
    source = tmp_path / "source.db"
    backup = tmp_path / "backup.db"
    active_database = tmp_path / "project.db"
    make_database(source, ["پروژه مترو بهارستان"])
    make_database(active_database, ["اطلاعات قبلی"])

    create_database_backup(source, backup)
    safety_backup = restore_database_from_backup(backup, active_database)

    assert safety_backup is not None
    assert safety_backup.exists()
    assert "pre-restore-" in safety_backup.name
    assert read_project_names(safety_backup) == ["اطلاعات قبلی"]
    assert read_project_names(active_database) == ["پروژه مترو بهارستان"]
    validate_project_database(active_database)


def test_invalid_backup_is_rejected_without_changing_active_database(tmp_path):
    invalid_backup = tmp_path / "broken.db"
    active_database = tmp_path / "project.db"
    invalid_backup.write_bytes(b"not a sqlite database")
    make_database(active_database, ["اطلاعات اصلی"])

    with pytest.raises(ValueError):
        restore_database_from_backup(invalid_backup, active_database)

    assert read_project_names(active_database) == ["اطلاعات اصلی"]
    assert list(tmp_path.glob("*.pre-restore-*.db")) == []


def test_database_with_multiple_projects_is_rejected(tmp_path):
    database = tmp_path / "multiple-projects.db"
    make_database(database, ["پروژه مترو بهارستان", "پروژه دیگر"])

    with pytest.raises(ValueError, match="تک‌پروژه‌ای"):
        validate_project_database(database)


def test_backup_rejects_source_and_destination_identity(tmp_path):
    database = tmp_path / "project.db"
    make_database(database, ["پروژه مترو بهارستان"])

    with pytest.raises(ValueError, match="یکسان"):
        create_database_backup(database, database)
