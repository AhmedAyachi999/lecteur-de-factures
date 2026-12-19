import json
from decimal import Decimal

import pytest

from invoice_reader import review
from invoice_reader.export import to_french
from tests.test_reader import agil, make


def form(inv):
    f = review.form(inv)
    return f, {x["id"]: x for x in f["fields"]}


def ok(v):
    return {"a": "ok", "v": v}


def answer_all(inv, **over):
    """Confirm everything the form asks with the value it shows."""
    f, _ = form(inv)
    a = {x["id"]: ok(x["value"]) if x["value"] else {"a": "absent"} for x in f["fields"] if x["ask"]}
    a.update(over)
    return a, [dict(r, ok=True) for r in f["lines"]]


def bad_total():
    return make(agil(total="2 000,0?"))


def test_unsure_field_is_asked_with_what_was_seen():
    _, fields = form(bad_total())
    assert fields["total"]["ask"] and fields["total"]["value"] == ""
    assert "2 000,0?" in fields["total"]["seen"]
    assert not fields["invoice_number"]["ask"]


def test_nothing_is_generated_until_everything_is_answered():
    _, errors, _ = review.apply(bad_total(), {}, None)
    assert "total" in errors


def test_correction_is_used_and_checked_again():
    inv = bad_total()
    good = make(agil())
    a, lines = answer_all(inv, total=ok(review.show("total", good["total"], "TND")))
    new, errors, warnings = review.apply(inv, a, lines)
    assert not errors and not warnings
    out = to_french(new)
    assert out["entete"]["total_a_payer"] == good["total"]
    assert out["a_verifier"] is False and out["champs_incertains"] == []
    assert out["manuscrit"]["verifie"] is True
    assert inv["total"] is None  # the original is untouched


def test_wrong_correction_gives_a_warning():
    inv = bad_total()
    a, lines = answer_all(inv, total=ok("1,000"))
    _, errors, warnings = review.apply(inv, a, lines)
    assert not errors and warnings


def test_illegible_stays_marked():
    inv = bad_total()
    a, lines = answer_all(inv, total={"a": "illegible"})
    new, errors, warnings = review.apply(inv, a, lines)
    out = to_french(new)
    assert not errors and not any("total_a_payer" in w for w in warnings)
    assert out["entete"]["total_a_payer"] is None and out["a_verifier"] is True
    assert out["qualite_image"]["zones_illisibles"] == ["total_a_payer"]
    assert any("illisible" in u for u in out["champs_incertains"])


@pytest.mark.parametrize("field,text", [
    ("total", "1618494"), ("total", "27,63"), ("total", "2 000,0?"), ("total", "abc"), ("total", ""),
    ("invoice_date", "31/02/2026"), ("supplier_tax_id", "0736439S/A/M/000")])
def test_doubtful_input_is_refused(field, text):
    _, errors, _ = review.apply(make(agil()), {field: ok(text)}, None)
    assert field in errors


def test_other_field_can_be_changed_or_emptied():
    inv = make(agil())
    a, lines = answer_all(inv, supplier=ok("Autre SA"), due_date={"a": "absent"})
    new, errors, _ = review.apply(inv, a, lines)
    assert not errors and new["supplier"] == "Autre SA" and new["due_date"] is None


def test_unchanged_lines_keep_their_exact_values():
    inv = make(agil())
    a, lines = answer_all(inv)
    new, errors, _ = review.apply(inv, a, lines)
    keep = ("code", "name", "unit", "qty", "price", "rate", "ht", "vat", "ttc")
    assert not errors
    assert [[i[k] for k in keep] for i in new["items"]] == [[i[k] for k in keep] for i in inv["items"]]


def test_line_can_be_added_removed_and_corrected():
    inv = make(agil())
    a, lines = answer_all(inv)
    n = len(lines)
    lines.append({"n": None, "name": "Ajout", "qty": "2", "price": "1,500", "ht": "3,000"})
    new, errors, warnings = review.apply(inv, a, lines)
    assert not errors and warnings and len(new["items"]) == n + 1
    assert new["items"][-1]["ht"] == Decimal("3.000")
    new, errors, _ = review.apply(inv, a, lines[:-2])
    assert not errors and len(new["items"]) == n - 1


def test_line_errors_name_the_cell():
    inv = make(agil())
    a, lines = answer_all(inv)
    lines[0]["ht"] = "12?"
    _, errors, _ = review.apply(inv, a, lines)
    assert "line:0:ht" in errors


def test_reopening_after_validation_asks_nothing():
    inv = bad_total()
    a, lines = answer_all(inv, total=ok(review.show("total", make(agil())["total"], "TND")))
    new, _, _ = review.apply(inv, a, lines)
    assert not review.needed(new)


def test_invoice_survives_a_restart():
    inv = bad_total()
    assert review.loads(review.dumps(inv)) == inv
    json.loads(review.dumps(inv))


def test_warnings_do_not_repeat_what_is_asked():
    f, _ = form(bad_total())
    assert not any(w.startswith("total_a_payer ") for w in f["warnings"])
