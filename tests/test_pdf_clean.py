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


def test_list_bullet_glyph_not_doubled():
    from docling_core.types.doc import DoclingDocument
    doc = DoclingDocument(name="t")
    lst = doc.add_list_group()
    doc.add_list_item(text="\u00b7 Retail facilities", marker="\u00b7", parent=lst)
    doc.add_list_item(text="\ufffd Air transport", marker="\ufffd", parent=lst)
    doc.add_list_item(text="Step one", marker="1.", enumerated=True, parent=lst)
    assert pdf_clean.normalize_list_markers(doc) == 2
    md = doc.export_to_markdown()
    assert "- Retail facilities" in md and "- Air transport" in md
    assert "\u00b7" not in md and "\ufffd" not in md
    assert "Step one" in md
