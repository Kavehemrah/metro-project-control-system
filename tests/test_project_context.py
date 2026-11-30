import pytest

import app.db as db


def test_active_project_id_returns_the_only_project_even_when_id_is_not_one(tmp_path):
    connection = db.connect(tmp_path / "project-context.db")
    try:
        connection.execute(
            "INSERT INTO project(id, name) VALUES(27, 'پروژه مترو بهارستان')"
        )
        connection.commit()

        assert db.get_active_project_id(connection) == 27
    finally:
        connection.close()


def test_active_project_id_rejects_an_empty_project_database(tmp_path):
    connection = db.connect(tmp_path / "empty-project-context.db")
    try:
        with pytest.raises(RuntimeError, match="پروژه‌ای"):
            db.get_active_project_id(connection)
    finally:
        connection.close()


def test_active_project_id_rejects_multiple_projects_in_single_project_version(tmp_path):
    connection = db.connect(tmp_path / "multiple-project-context.db")
    try:
        connection.executemany(
            "INSERT INTO project(id, name) VALUES(?, ?)",
            [
                (1, "پروژه مترو بهارستان"),
                (2, "پروژه دوم"),
            ],
        )
        connection.commit()

        with pytest.raises(RuntimeError, match="فقط از یک پروژه"):
            db.get_active_project_id(connection)
    finally:
        connection.close()


def test_active_project_id_manages_its_own_connection(tmp_path, monkeypatch):
    database_path = tmp_path / "managed-project-context.db"
    monkeypatch.setattr(db, "DB_PATH", database_path)

    connection = db.connect()
    try:
        connection.execute(
            "INSERT INTO project(id, name) VALUES(42, 'پروژه مترو بهارستان')"
        )
        connection.commit()
    finally:
        connection.close()

    assert db.get_active_project_id() == 42
