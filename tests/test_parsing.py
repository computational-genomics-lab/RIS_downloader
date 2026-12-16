from collections import Counter
from pathlib import Path

import pytest

from ris_downloader.parsing import InputError, citation_to_record, load_references, parse_citation

REFS = Path(__file__).resolve().parent / "fixtures" / "vancouver_references.txt"


@pytest.fixture(scope="module")
def refs():
    return {c.number: c for c in load_references(REFS)}


def test_all_53_references_parse_without_warnings(refs):
    assert sorted(refs) == list(range(1, 54))
    assert all(c.title for c in refs.values())
    assert not [c.number for c in refs.values() if c.warnings]


def test_kind_classification(refs):
    kinds = Counter(c.kind for c in refs.values())
    assert kinds == {"journal-article": 28, "software": 14, "webpage": 7, "book-chapter": 1, "report": 1,
                     "dataset": 1, "preprint": 1}
    assert {n for n, c in refs.items() if c.kind == "webpage"} == {1, 10, 16, 20, 34, 36, 51}
    assert {n for n, c in refs.items() if c.kind == "software"} == {3, 7, 11, 12, 15, 23, 24, 28, 38, 39, 40, 45,
                                                                     49, 53}
    assert refs[37].kind == "report" and refs[21].kind == "book-chapter" and refs[48].kind == "preprint"
    assert refs[43].kind == "dataset"


def test_software_and_web_references_are_not_journal_articles(refs):
    non_articles = {1, 3, 7, 10, 11, 12, 15, 16, 20, 23, 24, 28, 34, 36, 37, 38, 39, 40, 43, 45, 49, 51, 53}
    assert all(refs[n].kind not in ("journal-article", "unknown") for n in non_articles)


def test_journal_article_fields(refs):
    c = refs[2]
    assert c.doi == "10.1093/nar/gkv1189"
    assert [p.ris() for p in c.authors] == ["O'Leary, N. A.", "Wright, M. W.", "Brister, J. R."]
    assert c.authors_truncated
    assert c.title.startswith("Reference sequence (RefSeq) database at NCBI")
    assert (c.container, c.year, c.volume, c.first_page, c.last_page) == ("Nucleic Acids Res", 2016, "44", "D733", "D745")
    assert refs[9].issue == "D1" and refs[9].title == "Ensembl 2025" and refs[9].year == 2025
    assert refs[5].first_page == "bat075" and refs[5].volume == "2013"


def test_unicode_and_group_authors(refs):
    assert refs[6].authors[2].family == "Pagès"
    assert [a.family for a in refs[31].authors] == ["Grüning", "Dale", "Sjödin"]
    assert refs[26].authors[1].family == "Hernández-Plaza"
    assert refs[4].authors[2].literal == "The FlyBase Consortium"
    assert refs[32].authors[0].literal == "Gene Ontology Consortium" and refs[32].authors[1].family == "Aleksander"
    assert refs[12].authors[0].given == "K.-H."
    assert refs[49].authors[0].literal == "R Core Team"


def test_software_versions_and_access_dates(refs):
    assert (refs[3].version, refs[3].access_date) == ("0.14", "2026/11/10")
    assert refs[7].version == "1.6.2" and refs[7].medium == "R package" and refs[7].publisher == "Bioconductor"
    assert refs[28].version == "1.8.1" and refs[28].year == 2020
    assert refs[53].version == "0.7.0"
    assert refs[43].version == "2026-11-30" and refs[43].year == 2026
    assert refs[1].version == "1.26" and refs[1].github["kind"] == "file"
    assert refs[12].year == 2026            # from the citation, not the access date
    assert refs[3].year is None             # "Accessed 10 Nov 2026" is not a publication year


def test_access_date_range_and_updated_date(refs):
    assert refs[39].access_date == "2026/12/01" and refs[39].access_text == "Used 20 Aug to 1 Dec 2026"
    assert refs[39].title == "Claude [large language model]" and refs[39].title_core == "Claude"
    assert refs[34].updated_date == "2024/09/23" and refs[34].year is None
    assert refs[51].date == "2018/03/28" and refs[51].year == 2018


def test_book_chapter_fields(refs):
    c = refs[21]
    assert [e.family for e in c.editors] == ["Yang", "Peng", "Jain"]
    assert c.book_title == "Security with Intelligent Computing and Big-data Services"
    assert (c.series, c.series_volume, c.place, c.publisher, c.year) == (
        "Advances in Intelligent Systems and Computing", "895", "Cham", "Springer", 2020)
    assert c.conference == "SICBS 2018"


def test_editors_and_report(refs):
    assert refs[37].authors_are_editors and refs[37].report_type == "W3C Working Draft"


def test_fallback_record_from_citation(refs):
    rec = citation_to_record(refs[34])
    assert rec.ris_type == "ELEC" and rec.year == 2024 and rec.date == "2024/09/23"
    assert rec.access_date == "2026/11/25" and rec.container == "National Center for Biotechnology Information"
    rec21 = citation_to_record(refs[21])
    assert rec21.ris_type == "CHAP" and rec21.container.startswith("Security with")


def test_wrapped_lines_heading_and_bracket_numbers(tmp_path):
    p = tmp_path / "refs.txt"
    p.write_text("References\n\n[1] Li H. Tabix: fast retrieval of sequence features from generic\n"
                 "    TAB-delimited files. Bioinformatics. 2011;27:718–9.\n"
                 "[2] Dale R. gffutils. Version 0.14. https://github.com/daler/gffutils.\n", encoding="utf-8")
    refs = load_references(p)
    assert [c.number for c in refs] == [1, 2]
    assert refs[0].title == "Tabix: fast retrieval of sequence features from generic TAB-delimited files"


def test_unnumbered_list_is_numbered_sequentially(tmp_path):
    p = tmp_path / "refs.txt"
    p.write_text("Li H. Tabix. Bioinformatics. 2011;27:718–9.\nDale R. gffutils. Version 0.14.\n", encoding="utf-8")
    assert [c.number for c in load_references(p)] == [1, 2]


def test_duplicate_numbers_are_rejected(tmp_path):
    p = tmp_path / "refs.txt"
    p.write_text("1. A B. One. J. 2020;1:1.\n1. C D. Two. J. 2021;2:2.\n", encoding="utf-8")
    with pytest.raises(InputError, match="Duplicate reference numbers"):
        load_references(p)


def test_csv_input_with_header(tmp_path):
    p = tmp_path / "refs.csv"
    p.write_text('number,reference\n7,"Li H. Tabix: fast retrieval. Bioinformatics. 2011;27:718–9. '
                 'https://doi.org/10.1093/bioinformatics/btq671."\n', encoding="utf-8")
    (c,) = load_references(p)
    assert c.number == 7 and c.doi == "10.1093/bioinformatics/btq671"


def test_unsupported_and_missing_input(tmp_path):
    with pytest.raises(InputError):
        load_references(tmp_path / "missing.txt")
    (tmp_path / "x.bib").write_text("@article{x}", encoding="utf-8")
    with pytest.raises(InputError, match="not supported"):
        load_references(tmp_path / "x.bib")


def test_apa_style_authors_still_parse():
    c = parse_citation(1, "Smith, J. A., & Doe, B. (2020). A study of things. Journal of Stuff, 1(2), 3–4.")
    assert [p.ris() for p in c.authors] == ["Smith, J. A.", "Doe, B."]
    assert c.title == "A study of things"


def test_journal_and_year_in_one_segment():
    c = parse_citation(1, "Bray NL, Pimentel H, Melsted P et al. Near-optimal probabilistic RNA-seq quantification. "
                          "Nat Biotechnol 2016;34:525–7.")
    assert (c.kind, c.container, c.year, c.volume, c.first_page, c.last_page) == \
        ("journal-article", "Nat Biotechnol", 2016, "34", "525", "527")
    assert c.title == "Near-optimal probabilistic RNA-seq quantification" and c.authors_truncated
    online_first = parse_citation(2, "Kim K, Lee Y. A framework. mSystems 2026. https://doi.org/10.1128/msystems.00228-26.")
    assert (online_first.kind, online_first.container, online_first.year) == ("journal-article", "mSystems", 2026)


def test_unnumbered_list_skips_heading(tmp_path):
    p = tmp_path / "r.txt"
    p.write_text("References\nSmith J. A title here. Nature 2020;1:1-2.\nDoe A. Another. Cell 2021;2:3-4.\n",
                 encoding="utf-8")
    assert [c.container for c in load_references(p)] == ["Nature", "Cell"]
