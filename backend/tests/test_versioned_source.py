import pytest

from app.models.project import Project
from app.models.source_snapshot import SourceSnapshot
from app.models.upload import Upload
from test_r04_r06_contract import _upload
from test_final_index_contract import create, overwrite, run_task


def get_source(client, headers, project, revision, path, start, end):
    return client.get(
        f"/api/projects/{project}/source", headers=headers,
        params={
            "index_version": revision, "file_path": path,
            "start_line": start, "end_line": end,
        },
    )


def test_source_reads_the_requested_revision_and_original_lines(client, auth_header, test_database):
    project, upload = create(client, auth_header, {
        "pkg/rates.py": "def rate():\r\n    return 7\r\n\r\n",
    })
    first = run_task(client, auth_header, project)["result_json"]["code_version"]
    overwrite(test_database, upload, {"pkg/rates.py": "# v2\ndef rate():\n    return 9\n"})
    second = run_task(client, auth_header, project)["result_json"]["code_version"]
    assert first != second

    a = get_source(client, auth_header, project, first, "pkg/rates.py", 2, 3)
    b = get_source(client, auth_header, project, second, "pkg/rates.py", 2, 3)
    assert a.status_code == b.status_code == 200
    assert a.json()["data"]["lines"] == [
        {"line_number": 2, "text": "    return 7"},
        {"line_number": 3, "text": ""},
    ]
    assert b.json()["data"]["code"] == "def rate():\n    return 9"
    assert get_source(client, auth_header, project, first, "pkg/rates.py", 1, 4).status_code == 400
    assert get_source(client, auth_header, project, first, "pkg/rates.py", 3, 2).status_code == 400
    assert get_source(client, auth_header, project, first, "pkg/rates.py", 0, 1).status_code == 422
    assert get_source(client, auth_header, project, "missing", "pkg/rates.py", 1, 1).status_code == 404
    assert get_source(client, auth_header, project, first, "missing.py", 1, 1).status_code == 404
    assert get_source(client, auth_header, project, first, "../rates.py", 1, 1).status_code == 400

    other, _ = create(client, auth_header, {"pkg/rates.py": "def rate(): return 99\n"})
    assert run_task(client, auth_header, other)["status"] == "success"
    assert get_source(client, auth_header, other, first, "pkg/rates.py", 1, 1).status_code == 404
    no_access = client.get(
        f"/api/projects/{project}/source", params={
            "index_version": first, "file_path": "pkg/rates.py", "start_line": 1, "end_line": 1,
        },
    )
    assert no_access.status_code == 401


MIXED = b"# line one\r\ndef fee(value):\n    return value + 1\r\n"
ORDINARY = MIXED.replace(b"\r\n", b"\n")


def legacy_fixture(client, headers, database, *, keep_ordinary=False):
    project, upload = create(client, headers, {"mixed.py": MIXED, "ordinary.py": ORDINARY})
    current = run_task(client, headers, project)["result_json"]["code_version"]
    old = current.replace(":v5:", ":v3:")
    # The legacy index stores LF-normalized CodeChunk content and no full source snapshot.
    with database["session_factory"]() as db:
        db.get(Project, project).last_index_version = old
        db.query(SourceSnapshot).filter_by(project_id=project).delete()
        if keep_ordinary:
            db.add(SourceSnapshot(project_id=project, index_version=old,
                                  relative_path="ordinary.py", content=ORDINARY.decode()))
        db.commit()
    return project, upload, old


@pytest.mark.parametrize("transition", ["rebuild", "replace"])
def test_legacy_mixed_source_survives_index_replacement(client, auth_header, test_database, transition):
    project, _, old = legacy_fixture(client, auth_header, test_database, keep_ordinary=True)

    def assert_old():
        for file in ("ordinary.py", "mixed.py"):
            result = get_source(client, auth_header, project, old, file, 1, 3)
            assert result.status_code == 200, (file, result.text)
            data = result.json()["data"]
            lines = ORDINARY.decode().splitlines()
            assert data["code"] == "\n".join(lines)
            assert data["lines"] == [{"line_number": n, "text": line} for n, line in enumerate(lines, 1)]

    assert_old()
    if transition == "rebuild":
        revision = run_task(client, auth_header, project)["result_json"]["code_version"]
        assert revision != old
        assert_old()

    upload = _upload(client, auth_header, {"mixed.py": b"# new\n\n\ndef fee(value):\n    return value + 2\n"})
    changed = client.patch(f"/api/projects/{project}", headers=auth_header, json={"upload_id": upload})
    assert changed.status_code == 200, changed.text
    assert_old()
    revision = run_task(client, auth_header, project)["result_json"]["code_version"]
    result = get_source(client, auth_header, project, revision, "mixed.py", 3, 5)
    assert result.status_code == 200
    assert result.json()["data"]["lines"] == [
        {"line_number": 3, "text": ""},
        {"line_number": 4, "text": "def fee(value):"},
        {"line_number": 5, "text": "    return value + 2"},
    ]
    assert_old()
    with test_database["session_factory"]() as db:
        assert db.get(SourceSnapshot, (project, old, "mixed.py")).content == MIXED.decode()


@pytest.mark.parametrize("original", ["missing", "different"])
def test_legacy_mixed_source_rejects_unavailable_or_changed_archive(client, auth_header, test_database, original):
    project, upload, old = legacy_fixture(client, auth_header, test_database)
    if original == "missing":
        with test_database["session_factory"]() as db:
            path = test_database["storage_path"] / db.get(Upload, upload).object_key
        path.unlink()
    else:
        overwrite(test_database, upload, {"mixed.py": MIXED.replace(b"+ 1", b"+ 99"), "ordinary.py": ORDINARY})
    assert get_source(client, auth_header, project, old, "ordinary.py", 1, 3).status_code == 200
    assert get_source(client, auth_header, project, old, "mixed.py", 1, 3).status_code == 404
