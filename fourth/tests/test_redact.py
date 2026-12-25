import random
import re

import pytest
from consenttrace.demo_data import SCENARIOS, make_identity, make_note
from consenttrace.redact import redact, residue, verhoeff_digit, verhoeff_ok


def test_verhoeff_known_value():
    assert verhoeff_digit("236") == "3"
    assert verhoeff_ok("2363") and not verhoeff_ok("2336")


@pytest.mark.parametrize("text,gone", [
    ("Aadhaar 0123 4567 8901 given", "4567"),
    ("aadhaar: 0123-4567-8901", "4567"),
    ("आधार ०१२३ ४५६७ ८९०१", "4567"),
    ("masked XXXX XXXX 8901", "8901"),
    ("PAN abcpk1234z on file", "1234"),
    ("call +91 50123 45678 now", "50123"),
    ("call 0 501-234-5678 or 044-23456789", "5678"),
    ("mail ravi.k+x@mail.example.com", "ravi"),
    ("pay ravi@okaxis today", "okaxis"),
    ("IFSC HDFC0001234 acct 123456789012", "HDFC"),
    ("sita (at) example (dot) com", "sita"),
    ("vehicle TN 09 AB 1234", "1234"),
    ("aadhaar last four 2222", "2222"),
    ("voter ABC1234567", "1234567"),
    ("passport K1234567", "1234567"),
    ("DL MH12 20110012345", "0012345"),
    ("ABHA 91-1234-5678-9012", "5678"),
    ("born 14/08/1961", "1961"),
    ("born 3rd March, 1961", "1961"),
    ("Pune 411 045", "045"),
    ("Smt. Lakshmi Iyer came", "Lakshmi"),
    ("came with S/o Ramesh Verma", "Ramesh"),
    ("Address: 12 MG Road, Pune; stable", "MG Road"),
    ("zero\u200bwidth 0123\u200b45678901", "45678901"),
])
def test_masks(text, gone):
    clean, counts = redact(text)
    assert gone not in clean and counts


@pytest.mark.parametrize("text", [
    "Serum creatinine 1.25 mg/dL, kappa 5.7, BP 120/80, pulse 72.",
    "Monthly expenses 120. Loan amount 4500 for 60 months.",
    "Hb 13.2 g/dL, WBC 7800, platelets 210000 per mm3 on day 14",
])
def test_leaves_measurements_alone(text):
    clean, _ = redact(text)
    numbers = [w.strip(".,") for w in text.split() if w[0].isdigit() and w != "210000"]
    assert all(n in clean for n in numbers)


def test_known_identity_is_masked_even_without_a_cue():
    clean, _ = redact("discussed with ravi kumar, kumar agrees", {"name": "Ravi Kumar"})
    assert "ravi" not in clean.lower() and "kumar" not in clean.lower()


@pytest.mark.parametrize("text", [
    "Aadhaar 0 - 1 - 2 - 3 - 4 - 5 - 6 - 7 - 8 - 9",
    "number is nine eight seven six five four three",
    "write to ravi @ somewhere",
])
def test_unusual_shapes_are_held_back(text):
    assert residue(redact(text)[0])


def test_demo_notes_never_leak():
    rng = random.Random(1)
    for _ in range(3000):
        person = make_identity(rng)
        clean, _ = redact(make_note(SCENARIOS["health"], {"creatinine": 1.1}, person, rng), person)
        if residue(clean):
            continue
        low = clean.lower()
        digits = re.sub(r"\D", "", clean)
        assert person["aadhaar"] not in digits and person["phone"] not in digits
        assert person["email"] not in low
        assert not any(part.lower() in low.split() for part in person["name"].split())
        assert "1.1" in clean
