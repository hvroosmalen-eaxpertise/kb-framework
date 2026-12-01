"""Placement: domain-name mapping and own report page for long or untagged
standards (EurSuRA-kb ingest of the GHG Scope 3 documents, 2026-11-30)."""
import ingest

DOMAINS = {"ESRS": "standards/esrs/index.md", "GHG": "standards/ghg-protocol/index.md",
           "EU-TAXONOMY": "standards/eu-taxonomy/index.md", "SDG": "frameworks/un-sdgs/index.md"}
CFG = {"domains": DOMAINS}


def test_normalize_domains_maps_model_spellings():
    dm = {k.upper(): v for k, v in DOMAINS.items()}
    assert ingest.normalize_domains(["GHG Protocol", "ESRS", "CSRD"], dm) == ["GHG", "ESRS", "CSRD"]
    assert ingest.normalize_domains(["EU Taxonomy", "UN SDGs", "esrs"], dm) == ["EU-TAXONOMY", "SDG", "ESRS"]
    assert ingest.normalize_domains("GHG", dm) == ["GHG"]
    assert ingest.normalize_domains(None, dm) == []
    assert ingest.normalize_domains(["GHG", "GHG Protocol"], dm) == ["GHG"]


def test_long_standard_gets_own_report_page():
    fm = {"content_type": "standard", "domain": ["GHG"]}
    ingest.decide_placement(fm, "x" * 9000, CFG)
    assert fm["content_type"] == "report" and fm["source_type"] == "standard"
    assert fm["report_type"] == "standards-guidance"


def test_short_standard_with_known_domain_still_merges():
    fm = {"content_type": "standard", "domain": ["GHG"]}
    ingest.decide_placement(fm, "x" * 2000, CFG)
    assert fm["content_type"] == "standard" and "source_type" not in fm


def test_standard_without_domain_becomes_report():
    fm = {"content_type": "standard", "domain": []}
    ingest.decide_placement(fm, "short", CFG)
    assert fm["content_type"] == "report"


def test_merge_limit_is_configurable_and_reports_untouched():
    fm = {"content_type": "framework", "domain": ["SDG"]}
    ingest.decide_placement(fm, "x" * 9000, {**CFG, "merge": {"max_article_chars": 20000}})
    assert fm["content_type"] == "framework"
    rep = {"content_type": "report", "domain": [], "report_type": "academic"}
    ingest.decide_placement(rep, "x" * 50000, CFG)
    assert rep == {"content_type": "report", "domain": [], "report_type": "academic"}


def test_unknown_type_becomes_report_under_reports(tmp_path):
    fm = {"content_type": "guidance", "domain": ["GHG"], "source_year": 2013}
    ingest.decide_placement(fm, "short", CFG)
    assert fm["content_type"] == "report" and fm["source_type"] == "guidance"
    out = ingest.determine_output_path(tmp_path, fm, "scope3")
    assert out == tmp_path / "reports" / "2013" / "scope3.md"


def test_missing_type_becomes_report_and_known_types_untouched():
    fm = {"domain": []}
    ingest.decide_placement(fm, "short", CFG)
    assert fm["content_type"] == "report"
    for t in ("term", "model", "report"):
        fm = {"content_type": t, "domain": []}
        ingest.decide_placement(fm, "short", CFG)
        assert fm["content_type"] == t and "source_type" not in fm
