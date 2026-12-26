import pytest
from conftest import someone_trained
from consenttrace.scenario import NotPossible
from consenttrace import compliance

DAY = 86400


def test_sealed_copy_is_kept_a_year_then_deleted(make_run):
    run = make_run()
    provider, unit, consent_id = someone_trained(run)
    record = provider.record_of(unit)
    run.withdraw([consent_id])
    assert provider.record_of(unit) is None and unit not in provider._load()["index"]
    held = provider.custody(unit)
    assert held["state"] == "sealed" and 364 * DAY < held["until"] - run.clock() <= 365 * DAY
    assert run.custodian.open(provider, unit, "Order 12 of 2027", "section 36") == record
    assert run.custodian.openings()[0]["consentId"] == consent_id
    run.test_clock.now += 366 * DAY
    assert provider.purge() == 1 and provider.custody(unit) == {"state": "erased"}


def test_only_the_retention_officer_can_open_it(make_run):
    import pytest
    from consenttrace.crypto import MaskKey, unseal
    from cryptography.exceptions import InvalidTag
    run = make_run()
    provider, unit, consent_id = someone_trained(run)
    run.withdraw([consent_id])
    sealed = provider.sealed_copy(unit)["sealed"]
    for key in (MaskKey(), provider.mask):
        with pytest.raises(InvalidTag):
            unseal(key.private_bytes, run.custodian.public, sealed, [provider.name, unit])


def test_zero_days_erases_at_once(make_run):
    run = make_run(overrides={"retention": {"days": 0}})
    provider, unit, consent_id = someone_trained(run)
    run.withdraw([consent_id])
    assert provider.custody(unit) == {"state": "erased"}


def test_report_covers_both_projects(make_run):
    for scenario, word in (("health", "ICMR"), ("finance", "RBI Digital Lending")):
        text = compliance.markdown(make_run(name=scenario, scenario=scenario))
        assert word in text and "not legal advice" in text and "None " not in text.replace("None in this program", "")


def test_erased_data_leaves_the_files_too(tmp_path):
    from consenttrace.store import Store
    store = Store(tmp_path / "a.db")
    store.put("vault", "x", "find-me-here")
    assert any(b"find-me-here" in f.read_bytes() for f in tmp_path.iterdir())
    store.delete("vault", "x")
    assert not any(b"find-me-here" in f.read_bytes() for f in tmp_path.iterdir())
    store.close()


def test_timed_duties_happen_without_anyone_asking(make_run):
    """Consents end, sealed copies are deleted and rebuilds start, even if nobody withdraws."""
    run = make_run()
    assert run.housekeep() == []
    _, _, consent_id = someone_trained(run)
    ending = run.ending()
    run.test_clock.now += 29 * 86400
    assert run.housekeep() == ["records"] and run.housekeep() == []
    states = [run.access(c)["custody"]["state"] for c in ending]
    assert set(states) == {"sealed"} and run.coordinator.model()
    run.withdraw([consent_id])
    assert run.housekeep() == []
    run.test_clock.now += 31 * 86400
    assert run.housekeep() == ["rebuild"] and not run.coordinator.blockers()
    run.test_clock.now += 400 * 86400
    assert "records" in run.housekeep()
    assert run.access(consent_id)["custody"]["state"] == "erased"


def test_a_lawful_opening_needs_an_order_and_is_logged(make_run):
    run = make_run()
    _, _, consent_id = someone_trained(run)
    with pytest.raises(NotPossible, match="no sealed copy"):
        run.lawful_open(consent_id, "Order 1", "section 36")
    run.withdraw([consent_id])
    with pytest.raises(NotPossible, match="order"):
        run.lawful_open(consent_id, " ", "section 36")
    assert run.lawful_open(consent_id, "Order 1", "section 36")["age"]
    assert [o["authority"] for o in run.custodian.openings()] == ["Order 1"]
