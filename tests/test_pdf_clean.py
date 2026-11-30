"""Hidden-text cleanup (EurSuRA-kb #36 follow-up). Offline helpers only; the
end-to-end check runs on a real PDF (see PR)."""
import pdf_clean


def test_overlap_full_partial_none():
    box = (0, 0, 10, 10)
    assert pdf_clean._overlap(box, [(0, 0, 10, 10)]) == 1.0
    assert abs(pdf_clean._overlap(box, [(0, 0, 5, 10)]) - 0.5) < 1e-9
    assert pdf_clean._overlap(box, [(20, 20, 30, 30)]) == 0.0


def test_missing_pdf_is_a_noop(tmp_path):
    assert pdf_clean.drop_hidden_text(object(), tmp_path / "missing.pdf") == 0
