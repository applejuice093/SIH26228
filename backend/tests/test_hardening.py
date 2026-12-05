"""Input validation, concurrency and loader robustness (2026-12-05 upgrade)."""
import threading

import pytest
from fastapi.testclient import TestClient

from app.core.config import BACKEND_ROOT, Settings
from app.engines.data_integrity.dataset import _read_names, load_yolo
from app.main import create_app


@pytest.fixture
def app(tmp_path):
    return create_app(Settings(cors_origins=[], db_path=tmp_path / "db.sqlite3",
                               data_roots=[(BACKEND_ROOT / "testdata").resolve()], audit_key_path=tmp_path / "audit.key"))


@pytest.fixture
def client(app):
    return TestClient(app)


def _fake_finding(app, fid="FND-900", status="OPEN"):
    f = {"finding_id": fid, "status": status, "affected_asset_ids": ["AST-900"], "evidence_ids": ["EV-missing"],
         "incident_id": None, "detector": "corner_patch_trigger"}
    app.state.store.put("finding", fid, f)
    return f


# ------------------------------------------------------------------ request validation
@pytest.mark.parametrize("body", [
    {"reason": "   ", "actor_id": "A"},
    {"reason": "ok", "actor_id": ""},
    {"reason": "x" * 2001, "actor_id": "A"},
    {"reason": "ok", "actor_id": "A" * 201},
])
def test_disposition_rejects_blank_or_oversized_text(app, client, body):
    _fake_finding(app)
    r = client.post("/api/v1/dispositions", json={"finding_id": "FND-900", "action": "REVIEW", **body})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_disposition_text_is_trimmed(app, client):
    _fake_finding(app)
    r = client.post("/api/v1/dispositions", json={"finding_id": "FND-900", "action": "REVIEW",
                                                  "reason": "  looked at it  ", "actor_id": " ANALYST-01 "})
    assert r.status_code == 201
    assert r.json()["reason"] == "looked at it" and r.json()["actor_id"] == "ANALYST-01"


def test_second_disposition_on_closed_finding_is_409(app, client):
    _fake_finding(app)
    body = {"finding_id": "FND-900", "action": "ACCEPT", "reason": "benign", "actor_id": "A"}
    assert client.post("/api/v1/dispositions", json=body).status_code == 201
    r = client.post("/api/v1/dispositions", json={**body, "action": "ROLLBACK"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "FINDING_CLOSED"


def test_under_review_finding_can_still_be_closed(app, client):
    _fake_finding(app)
    body = {"finding_id": "FND-900", "reason": "r", "actor_id": "A"}
    assert client.post("/api/v1/dispositions", json={**body, "action": "REVIEW"}).status_code == 201
    assert client.post("/api/v1/dispositions", json={**body, "action": "QUARANTINE"}).status_code == 201


@pytest.mark.parametrize("body", [
    {"path": "test/data\x00set"},
    {"path": ""},
    {"path": "/" + "a" * 2000},
    {"path": "test/dataset", "name": "n" * 201},
    {"path": "test/dataset", "contributor_id": "  "},
])
def test_asset_create_rejects_bad_input_with_422(client, body):
    r = client.post("/api/v1/assets", json=body)
    assert r.status_code == 422, r.text


# ------------------------------------------------------------------ concurrency
def test_concurrent_registrations_get_unique_ids(app):
    svc = app.state.service
    out, errors = [], []

    def reg():
        try:
            out.append(svc.register_dataset("test/dataset", None, None)["asset_id"])
        except Exception as e:  # pragma: no cover - surfaced by the assert below
            errors.append(e)

    threads = [threading.Thread(target=reg) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(set(out)) == 6
    assert len(app.state.store.list("asset")) == 6
    assert svc.audit.verify()["chain_valid"]


# ------------------------------------------------------------------ graph
def test_graph_skips_findings_with_missing_evidence(app, client):
    _fake_finding(app)
    app.state.store.put("asset", "AST-900", {"asset_id": "AST-900", "name": "x", "source": {"contributor_id": "C1"}})
    app.state.store.put("incident", "INC-900", {"incident_id": "INC-900", "asset_id": "AST-900",
                                                "finding_ids": ["FND-900", "FND-gone"]})
    r = client.get("/api/v1/incidents/INC-900/graph")
    assert r.status_code == 200
    assert [n["type"] for n in r.json()["nodes"]] == ["CONTRIBUTOR", "DATASET"]


# ------------------------------------------------------------------ loader
def _mini_dataset(root):
    (root / "images").mkdir(parents=True)
    (root / "labels").mkdir()
    (root / "images" / "a.jpg").write_bytes(b"\xff\xd8fake")
    (root / "labels" / "a.txt").write_text("0 0.5 0.5 0.2 0.2\n")
    return root


def test_loader_skips_symlink_outside_root(tmp_path):
    root = _mini_dataset(tmp_path / "ds")
    secret = tmp_path / "secret.jpg"
    secret.write_bytes(b"outside")
    (root / "images" / "leak.jpg").symlink_to(secret)
    ds = load_yolo(root)
    assert [s.sample_id for s in ds.samples] == ["images/a.jpg"]


def test_loader_reports_non_utf8_label(tmp_path):
    root = _mini_dataset(tmp_path / "ds")
    (root / "labels" / "a.txt").write_bytes(b"\xff\xfe\x00garbage")
    ds = load_yolo(root)
    assert ds.samples[0].label_errors == ["label file is not valid UTF-8 text"]


def test_read_names_dash_index_form(tmp_path):
    (tmp_path / "data.yaml").write_text("names:\n  - 0: car\n  - 1: van\n")
    assert _read_names(tmp_path) == ["car", "van"]
