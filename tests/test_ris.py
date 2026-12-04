import pytest

from ris_downloader.models import Person, Record
from ris_downloader.parsing import citation_to_record, parse_citation
from ris_downloader.ris_writer import ALLOWED_TAGS, format_ris, record_fields
from ris_downloader.validation import parse_ris, validate_ris


def journal() -> Record:
    return Record(provider="crossref", method="doi", ris_type="JOUR", title="Bioconda: sustainable software",
                  authors=[Person("Grüning", "Björn"), Person(literal="The Bioconda Team")], year=2018,
                  date="2018/07/02", container="Nature Methods", container_abbrev="Nat Methods", volume="15",
                  issue="7", first_page="475", last_page="476", publisher="Springer Nature", doi="10.1038/s41592-018-0046-7",
                  url="https://doi.org/10.1038/s41592-018-0046-7", issn=["1548-7091", "1548-7105"],
                  abstract="Line one\nline two")


def test_journal_record_fields_and_format():
    text = format_ris(record_fields(journal(), notes=["checked"]))
    lines = text.split("\r\n")
    assert lines[0] == "TY  - JOUR" and lines[-2] == "ER  - " and lines[-1] == ""
    assert "AU  - Grüning, Björn" in lines and "AU  - The Bioconda Team" in lines
    assert "T2  - Nature Methods" in lines and "JO  - Nat Methods" in lines
    assert "SN  - 1548-7091, 1548-7105" in lines and "AB  - Line one line two" in lines
    assert not any(l.startswith(("PB", "N2", "JF")) for l in lines)     # no Zotero-unmapped duplicates
    assert validate_ris(text, journal()) == []


def test_per_type_whitelist_is_enforced():
    rec = Record(provider="website", method="page", ris_type="ELEC", title="Page", volume="9", issue="2",
                 first_page="1", publisher="Somebody", url="https://example.org", access_date="2026/11/25", year=2024)
    tags = [t for t, _ in record_fields(rec)]
    assert set(tags) <= ALLOWED_TAGS["ELEC"]
    assert "VL" not in tags and "PB" not in tags and "Y2" in tags


def test_software_record_uses_et_for_version():
    c = parse_citation(38, "PyCQA. Bandit: a tool to find common security issues in Python code. Version 1.8.6. "
                           "https://github.com/PyCQA/bandit. Accessed 25 Nov 2026.")
    text = format_ris(record_fields(citation_to_record(c)))
    assert "TY  - COMP" in text and "ET  - 1.8.6" in text and "AU  - PyCQA" in text and "VL  -" not in text


def test_chapter_uses_a2_for_editors_and_t3_for_series():
    c = parse_citation(21, "Tao T, Chen Y, Liu B, Jin X, Yan M, Ji S. Security analysis of bioinformatics web "
                           "application. In: Yang CN, Peng SL, Jain LC, editors. Security with Intelligent Computing "
                           "and Big-data Services. SICBS 2018. Advances in Intelligent Systems and Computing, vol 895. "
                           "Cham: Springer; 2020. https://doi.org/10.1007/978-3-030-16946-6_30.")
    text = format_ris(record_fields(citation_to_record(c)))
    for line in ("TY  - CHAP", "A2  - Yang, C. N.", "T2  - Security with Intelligent Computing and Big-data Services",
                 "T3  - Advances in Intelligent Systems and Computing", "SV  - 895", "PB  - Springer", "CY  - Cham"):
        assert line in text


def test_validation_catches_problems():
    bad = "TY  - JOUR\r\nTI  - x\r\nPY  - 20\r\nDA  - 2016-01-04\r\nEP  - 5\r\nPB  - y\r\nER  - \r\n"
    errors = validate_ris(bad)
    assert any("4-digit" in e for e in errors) and any("DA is not" in e for e in errors)
    assert any("EP without SP" in e for e in errors) and any("PB not allowed" in e for e in errors)
    with pytest.raises(ValueError):
        parse_ris("TY  - JOUR\r\nTI  - no end\r\n")


def test_validation_against_expected_record():
    rec = journal()
    text = format_ris(record_fields(rec))
    other = journal()
    other.title = "Different"
    assert "TI differs from the record title" in validate_ris(text, other)


def test_round_trip_with_independent_parser():
    rispy = pytest.importorskip("rispy")
    text = format_ris(record_fields(journal()))
    entries = rispy.loads(text)
    assert len(entries) == 1
    e = entries[0]
    assert e["type_of_reference"] == "JOUR" and e["doi"] == "10.1038/s41592-018-0046-7"
    assert e["authors"] == ["Grüning, Björn", "The Bioconda Team"] and e["start_page"] == "475"
