"""T-057: ``/api/glossaries`` route contract (DESIGN §7.9, SPEC §5).

The glossary is an optional read-only resource: these tests only exercise the
HTTP surface against an isolated ``glossary/`` root and an isolated
``courses.yaml``; no runner stage and no pipeline model code is involved.
"""

from __future__ import annotations

import json
from collections import namedtuple

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

COURSES_YAML = """\
# 课程映射：视频文件名（不含扩展名，即 Path.stem） -> course_id
courses:
  cs168:
    videos: [lecture18_full,lecture19_full]   # 用户填写视频文件名
    domain: "计算机网络 / Internet architecture and protocols"
  cs61a:
    videos: [lec01]
    domain: "程序设计"
"""


@pytest.fixture
def glossary_env(tmp_path, monkeypatch):
    """Isolated glossary root + courses.yaml for one test."""
    root = tmp_path / "glossary"
    root.mkdir()
    courses = tmp_path / "courses.yaml"
    courses.write_text(COURSES_YAML, encoding="utf-8")
    monkeypatch.setenv("STUDYHACK_GLOSSARY_ROOT", str(root))
    monkeypatch.setenv("STUDYHACK_COURSES_PATH", str(courses))
    return root, courses


def seed_table(root, course="cs168", terms=None, kind=None):
    directory = root / course
    directory.mkdir(parents=True, exist_ok=True)
    table = {
        "course": course,
        "source_repo": "berkeley-cs168/textbook",
        "source_commit": "abc123",
        "terms": terms
        if terms is not None
        else [
            {"term": "ACK", "aliases": [], "type": "term", "source": "glossary.md",
             "tier": "A", "definition": "TCP ack", "zh": "ACK", "policy": "keep"},
            {"term": "ARP", "aliases": ["Address Resolution Protocol"], "type": "acronym",
             "source": "glossary.md", "tier": "A", "definition": "Address Resolution",
             "zh": "地址解析协议", "policy": "translate"},
        ],
    }
    (directory / "glossary.json").write_text(
        json.dumps(table, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if kind is not None:
        (directory / "_meta.json").write_text(
            json.dumps({"kind": kind}), encoding="utf-8"
        )
    return directory


def upload(client, course="cs168", payload=None, filename="glossary.json", videos=None):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b"{}"
    data = {}
    if videos is not None:
        data["videos"] = videos
    return client.post(
        "/api/glossaries/{0}".format(course),
        files={"file": (filename, body, "application/json")},
        data=data or None,
    )


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"code", "message"}
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"]
    return body


# ------------------------------------------------------------------- listing ---


def test_get_empty_state_returns_empty_list(api_client, glossary_env):
    client, *_ = api_client
    response = client.get("/api/glossaries")
    assert response.status_code == 200, response.text
    assert response.json() == {"glossaries": []}
    # A course directory without a table is not a glossary.
    (glossary_env[0] / "cs61a").mkdir()
    assert client.get("/api/glossaries").json() == {"glossaries": []}


def test_get_lists_table_fields_term_count_and_mapping(api_client, glossary_env):
    client, *_ = api_client
    root, _ = glossary_env
    seed_table(root)
    seed_table(root, course="cs61a", terms=[{"term": "SICP"}])

    payload = client.get("/api/glossaries").json()
    assert set(payload) == {"glossaries"}
    entries = {item["course"]: item for item in payload["glossaries"]}
    assert set(entries) == {"cs168", "cs61a"}

    cs168 = entries["cs168"]
    assert set(cs168) == {"course", "term_count", "videos", "updated_at", "kind"}
    assert cs168["term_count"] == 2
    assert cs168["videos"] == ["lecture18_full", "lecture19_full"]
    assert cs168["kind"] == "builtin"
    assert cs168["updated_at"].endswith("Z")
    # A course absent from the mapping still lists with an empty videos list.
    assert entries["cs61a"]["videos"] == ["lec01"]
    assert entries["cs61a"]["term_count"] == 1


def test_get_reports_imported_kind_after_upload(api_client, glossary_env):
    client, *_ = api_client
    root, _ = glossary_env
    seed_table(root, kind="imported")
    entry = client.get("/api/glossaries").json()["glossaries"][0]
    assert entry["kind"] == "imported"


# -------------------------------------------------------------------- import ---


def test_post_minimal_table_201_and_tolerant_defaults_on_disk(api_client, glossary_env):
    client, *_ = api_client
    root, _ = glossary_env
    payload = {"course": "ignored", "terms": [{"term": "ACK"}, {"term": "ARP", "zh": "地址解析协议"}]}

    response = upload(client, payload=payload)
    assert response.status_code == 201, response.text
    assert response.json() == {
        "course": "cs168", "term_count": 2, "skipped": 0, "kind": "imported",
    }

    table = json.loads((root / "cs168" / "glossary.json").read_text(encoding="utf-8"))
    assert table["course"] == "cs168"
    first = table["terms"][0]
    assert set(first) == {
        "term", "aliases", "type", "source", "tier", "definition", "zh", "policy",
    }
    assert first == {
        "term": "ACK", "aliases": [], "type": "term", "source": "user",
        "tier": "C", "definition": "", "zh": "", "policy": "keep",
    }
    assert table["terms"][1]["policy"] == "translate"
    assert table["terms"][1]["zh"] == "地址解析协议"


def test_post_bad_entries_are_skipped_not_fatal(api_client, glossary_env):
    client, *_ = api_client
    root, _ = glossary_env
    payload = {
        "terms": [
            {"term": "ACK"},
            {"aliases": ["no term"]},
            "not-an-object",
            {"term": "ARP", "zh": "地址解析协议"},
        ]
    }
    response = upload(client, payload=payload)
    assert response.status_code == 201, response.text
    assert response.json()["term_count"] == 2
    assert response.json()["skipped"] == 2
    table = json.loads((root / "cs168" / "glossary.json").read_text(encoding="utf-8"))
    assert [item["term"] for item in table["terms"]] == ["ACK", "ARP"]


def test_post_rejects_every_frozen_invalid_case(api_client, glossary_env):
    client, *_ = api_client
    root, _ = glossary_env
    table = {"terms": [{"term": "A"}]}

    cases = {
        "bad extension": upload(client, payload=table, filename="g.txt"),
        "not json": client.post(
            "/api/glossaries/cs168", files={"file": ("g.json", b"{not json", "application/json")}
        ),
        "empty terms": upload(client, payload={"terms": []}),
        "terms not a list": upload(client, payload={"terms": "ACK"}),
        "all entries rejected": upload(client, payload={"terms": [{"aliases": []}]}),
        "bad course upper": upload(client, course="CS168", payload=table),
        "bad course dash": upload(client, course="cs-168", payload=table),
        "missing file": client.post("/api/glossaries/cs168", data={"videos": "a"}),
        "empty body": client.post(
            "/api/glossaries/cs168", files={"file": ("g.json", b"", "application/json")}
        ),
    }
    for label, response in cases.items():
        assert response.status_code == 400, "{0}: {1}".format(label, response.text)
        assert_error(response, 400, "glossary_invalid")

    assert not (root / "cs168").exists()


def test_post_rejects_oversized_file(api_client, glossary_env):
    client, *_ = api_client
    root, _ = glossary_env
    oversized = json.dumps({"terms": [{"term": "x" * (5 * 1024 * 1024)}]}).encode("utf-8")
    response = client.post(
        "/api/glossaries/cs168", files={"file": ("big.json", oversized, "application/json")}
    )
    assert_error(response, 400, "glossary_invalid")
    assert not (root / "cs168").exists()


def test_post_disk_shortage_507(api_client, glossary_env, monkeypatch):
    client, *_ = api_client
    root, _ = glossary_env
    from api import storage

    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda path: usage(100, 100, 1))
    response = upload(client, payload={"terms": [{"term": "ACK"}]})
    assert_error(response, 507, "insufficient_disk")
    assert not (root / "cs168").exists()


def test_post_videos_rewrites_only_the_matching_course(api_client, glossary_env):
    client, *_ = api_client
    root, courses = glossary_env
    payload = {"terms": [{"term": "ACK"}]}

    response = upload(client, payload=payload, videos="lec01, lec02\nlec03")
    assert response.status_code == 201, response.text

    text = courses.read_text(encoding="utf-8")
    import yaml

    parsed = yaml.safe_load(text)
    assert parsed["courses"]["cs168"]["videos"] == ["lec01", "lec02", "lec03"]
    assert parsed["courses"]["cs168"]["domain"] == "计算机网络 / Internet architecture and protocols"
    assert parsed["courses"]["cs61a"] == {"videos": ["lec01"], "domain": "程序设计"}
    # Comments and the untouched course lines survive the line-level edit.
    assert "# 课程映射" in text
    assert "# 用户填写视频文件名" in text
    assert 'domain: "程序设计"' in text


def test_post_videos_without_glossary_side_effect_is_atomic(api_client, glossary_env, monkeypatch):
    client, *_ = api_client
    root, courses = glossary_env
    before = courses.read_text(encoding="utf-8")
    from api import glossary_store

    def _mapping_disk_full(course, videos, path=None):
        raise OSError("disk full while rewriting courses.yaml")

    monkeypatch.setattr(glossary_store, "update_course_videos", _mapping_disk_full)
    response = upload(client, payload={"terms": [{"term": "ACK"}]}, videos="lec09")
    # New semantics (table first, mapping later): when the mapping write fails with
    # a 507, the glossary table is already on disk but courses.yaml is untouched.
    assert_error(response, 507, "insufficient_disk")
    assert (root / "cs168" / "glossary.json").is_file()
    assert courses.read_text(encoding="utf-8") == before


# -------------------------------------------------------------------- delete ---


def test_delete_removes_directory_and_reports_missing(api_client, glossary_env):
    client, *_ = api_client
    root, _ = glossary_env
    directory = seed_table(root)

    response = client.delete("/api/glossaries/cs168")
    assert response.status_code == 200, response.text
    assert response.json() == {"course": "cs168", "deleted": True}
    assert not directory.exists()

    assert_error(client.delete("/api/glossaries/cs168"), 404, "glossary_not_found")
    assert_error(client.delete("/api/glossaries/CS168"), 404, "glossary_not_found")


def test_delete_ignores_job_occupancy(api_client, glossary_env):
    client, runner, *_ = api_client
    root, _ = glossary_env
    from api_helpers import seed_job

    seed_job(runner.store, "running-glossary", status="running")
    seed_table(root)
    response = client.delete("/api/glossaries/cs168")
    assert response.status_code == 200, response.text
    assert runner.store.exists("running-glossary")
