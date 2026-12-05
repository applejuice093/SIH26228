"""Audit chain: key handling, tamper detection."""
import json
import stat

import pytest

from app.repositories.store import Store
from app.services.audit import KIND, Audit, _key


def test_key_created_private(tmp_path):
    p = tmp_path / "var" / "audit.key"
    k = _key(p)
    assert len(k) == 32
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert _key(p) == k   # reused, not regenerated


@pytest.mark.parametrize("content", ["not-hex", "abcd", ""])
def test_corrupt_key_is_rejected(tmp_path, content):
    p = tmp_path / "audit.key"
    p.write_text(content)
    with pytest.raises(RuntimeError, match="audit key"):
        _key(p)


def test_verify_detects_payload_edit(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    audit = Audit(store, tmp_path / "audit.key")
    for i in range(3):
        audit.append("TEST", [f"X-{i}"], {"i": i})
    assert audit.verify()["chain_valid"]
    ev = store.get(KIND, "AUD-2")
    ev["payload"]["i"] = 99
    store.put(KIND, "AUD-2", ev)
    r = audit.verify()
    assert r["chain_valid"] is False and r["first_failure"] == 2
    store.close()


def test_verify_detects_wrong_key(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    Audit(store, tmp_path / "a.key").append("TEST", ["X"])
    r = Audit(store, tmp_path / "b.key").verify()
    assert r["chain_valid"] is True and r["signatures_valid"] is False
    store.close()
