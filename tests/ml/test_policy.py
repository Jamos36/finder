from __future__ import annotations

import json
import shutil

from app.policy import applicable_clauses, load_policies

PORTAL = "Please upload the customer list to the PartnerDrop portal for the partner project."
GMAIL = "Can you send the customer list to my gmail?"


def test_example_policy_loads_all_revisions(policy_dir):
    pols = load_policies(policy_dir)
    got = {(p.policy_id, p.version, p.status) for p in pols}
    assert got == {("ext-transfer-restricted", "1", "approved"), ("ext-transfer-restricted", "2", "approved"),
                   ("ext-transfer-restricted", "3", "draft")}
    for p in pols:
        assert p.checksum.startswith("sha256:") and p.clauses


def test_empty_and_missing_dir(tmp_path):
    assert load_policies(tmp_path) == []
    assert load_policies(tmp_path / "nope") == []
    assert load_policies(None) == []
    r = applicable_clauses([], "2026-08-01", "general", GMAIL)
    assert r.status == "no_policy_supplied" and r.clauses == []


def test_date_filtering_selects_revision_in_force(policy_dir):
    pols = load_policies(policy_dir)
    r1 = applicable_clauses(pols, "2026-03-01T12:00:00Z", "general", GMAIL)
    r2 = applicable_clauses(pols, "2026-09-01T12:00:00Z", "general", GMAIL)
    assert r1.status == r2.status == "potentially_applicable"
    assert {c["version"] for c in r1.clauses} == {"1"}
    assert {c["version"] for c in r2.clauses} == {"2"}
    for c in r1.clauses:
        assert c["text_hash"].startswith("sha256:") and c["clause_id"] and c["text"]
    before = applicable_clauses(pols, "2025-06-01", "general", GMAIL)
    assert before.status == "no_policy_supplied" and not before.clauses


def test_revoked_exception(policy_dir):
    pols = load_policies(policy_dir)
    during = applicable_clauses(pols, "2026-06-30", "general", PORTAL)       # last day of rev 1 / EX-1
    after = applicable_clauses(pols, "2026-07-01", "general", PORTAL)
    assert during.status == "documented_exception" and "EX-1" in during.note
    assert after.status == "potentially_applicable"
    assert all(not c["exceptions"] for c in after.clauses)


def test_draft_is_ignored(policy_dir):
    pols = load_policies(policy_dir)
    r = applicable_clauses(pols, "2027-03-01", "general", "Take a screenshot of the customer list and send it to my phone")
    assert {c["version"] for c in r.clauses} == {"2"}            # draft rev 3 (from 2027-01-01) not used
    assert not any(c["clause_id"] == "ET-4" for c in r.clauses)
    only_draft = [p for p in pols if p.status == "draft"]
    assert applicable_clauses(only_draft, "2027-03-01", "general", GMAIL).status == "no_policy_supplied"


def test_unknown_date_never_substitutes_current_policy(policy_dir):
    pols = load_policies(policy_dir)
    for d in (None, "", "sometime last spring", "03/04/2026"):
        r = applicable_clauses(pols, d, "general", GMAIL)
        assert r.status == "unresolved" and r.clauses == []


def test_scope_and_no_match(policy_dir):
    pols = load_policies(policy_dir)
    assert applicable_clauses(pols, "2026-09-01", "restricted-hr", GMAIL).status == "out_of_scope"
    assert applicable_clauses(pols, "2026-09-01", ["restricted-hr", "general"], GMAIL).status == "potentially_applicable"
    assert applicable_clauses(pols, "2026-09-01", "general", "Lunch at noon?").status == "out_of_scope"


def _copy_rev(policy_dir, dst, rev, **changes):
    src = policy_dir / "ext-transfer-restricted" / rev
    target = dst / changes.pop("_pid", "ext-transfer-restricted") / changes.pop("_rev", rev)
    shutil.copytree(src, target)
    m = json.loads((target / "manifest.json").read_text())
    m.update(changes)
    (target / "manifest.json").write_text(json.dumps(m))
    return target


def test_conflicting_revisions_both_returned(policy_dir, tmp_path):
    _copy_rev(policy_dir, tmp_path, "2")
    _copy_rev(policy_dir, tmp_path, "2", _rev="2b", version="2b", effective_from="2026-08-01")
    pols = load_policies(tmp_path)
    r = applicable_clauses(pols, "2026-09-01", "general", GMAIL)
    assert r.status == "unresolved"
    assert {c["version"] for c in r.clauses} == {"2", "2b"}
    assert "Conflict" in r.note and "policy owner" in r.note


def test_bad_manifests_are_skipped_not_raised(policy_dir, tmp_path):
    _copy_rev(policy_dir, tmp_path, "2")
    bad = tmp_path / "broken" / "1"
    bad.mkdir(parents=True)
    (bad / "manifest.json").write_text("{not json")
    tampered = _copy_rev(policy_dir, tmp_path, "1", _pid="tampered")
    (tampered / "clauses.md").write_text((tampered / "clauses.md").read_text() + "\nextra unapproved text\n")
    _copy_rev(policy_dir, tmp_path, "1", _pid="nochecksum", checksum=None)
    pols = load_policies(tmp_path)
    assert [(p.policy_id, p.version) for p in pols] == [("ext-transfer-restricted", "2")]


# ---------------------------------------------------------------- Pydantic manifest models
def test_manifest_model_types_and_rules(policy_dir):
    from datetime import date

    import pytest
    from pydantic import ValidationError

    from app.policy.models import PolicyManifest

    raw = json.loads((policy_dir / "ext-transfer-restricted" / "1" / "manifest.json").read_text())
    m = PolicyManifest.model_validate(raw)
    assert m.effective_from == date(2026, 1, 1) and m.effective_to == date(2026, 6, 30)
    assert m.exceptions[0].valid_to == date(2026, 6, 30) and m.exceptions[0].as_text().startswith("EX-1 [valid until")
    assert PolicyManifest.model_validate({**raw, "version": 7}).version == "7"            # int coerced
    for bad in ({"status": "published"}, {"effective_from": "first of May"},
                {"effective_to": "2025-01-01"}, {"clause_file": "../../etc/passwd"},
                {"checksum": None}, {"checksum": "md5:abc"}, {"clauses": []}):
        with pytest.raises(ValidationError):
            PolicyManifest.model_validate({**raw, **bad})


def test_invalid_manifest_logged_and_skipped(policy_dir, tmp_path, caplog):
    _copy_rev(policy_dir, tmp_path, "2")
    _copy_rev(policy_dir, tmp_path, "1", _pid="bad-dates", effective_to="2025-01-01")
    _copy_rev(policy_dir, tmp_path, "1", _pid="bad-path", clause_file="../2/clauses.md")
    with caplog.at_level("WARNING"):
        pols = load_policies(tmp_path)
    assert [(p.policy_id, p.version) for p in pols] == [("ext-transfer-restricted", "2")]
    assert "effective_to is before effective_from" in caplog.text
    assert "clause_file" in caplog.text and "Traceback" not in caplog.text
