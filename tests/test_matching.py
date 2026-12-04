import pytest

from ris_downloader.matching import (EXACT, PARTIAL, STRONG, WEAK, Thresholds, abbrev_match, compare_authors,
                                     compare_records, compare_titles, evaluate)
from ris_downloader.models import GOOD, HIGH, MAJOR, REVIEW, UNMATCHED, Person, Record
from ris_downloader.parsing import parse_citation

T = Thresholds()

REFSEQ = ("O'Leary NA, Wright MW, Brister JR, et al. Reference sequence (RefSeq) database at NCBI: current status, "
          "taxonomic expansion, and functional annotation. Nucleic Acids Res. 2016;44:D733–45. "
          "https://doi.org/10.1093/nar/gkv1189.")


def refseq_record(**kw) -> Record:
    rec = Record(provider="crossref", method="doi", ris_type="JOUR", source_type="journal-article",
                 title="Reference sequence (RefSeq) database at NCBI: current status, taxonomic expansion, and "
                       "functional annotation",
                 authors=[Person("O'Leary", "Nuala A."), Person("Wright", "Mathew W."), Person("Brister", "J. Rodney"),
                          Person("Pruitt", "Kim D.")],
                 year=2016, date="2016/01/04", other_years=[2015, 2016], container="Nucleic Acids Research",
                 container_abbrev="Nucleic Acids Res", volume="44", issue="D1", first_page="D733", last_page="D745",
                 doi="10.1093/nar/gkv1189")
    for k, v in kw.items():
        setattr(rec, k, v)
    return rec


@pytest.mark.parametrize("short, full, expected", [
    ("Nucleic Acids Res", "Nucleic Acids Research", True),
    ("IEEE/ACM Trans Comput Biol Bioinform", "IEEE/ACM Transactions on Computational Biology and Bioinformatics", True),
    ("PLoS Comput Biol", "PLOS Computational Biology", True),
    ("Mol Biol Evol", "Molecular Biology and Evolution", True),
    ("Nat Methods", "Nature Methods", True),
    ("Database", "Database: The Journal of Biological Databases and Curation", True),
    ("Genome Res", "Genome Biology", False),
])
def test_abbrev_match(short, full, expected):
    assert abbrev_match(short, full) is expected


def test_doi_match_with_consistent_metadata_is_high_confidence():
    ev = evaluate(parse_citation(2, REFSEQ), refseq_record(), "doi", T)
    assert ev.confidence == HIGH and ev.title_level == EXACT
    assert ev.author_check == "match" and ev.year_check == "match"     # print year 2016, online 2015
    assert not [d for d in ev.discrepancies if d.severity == MAJOR]


def test_doi_match_with_wrong_cited_volume_is_good_and_reported():
    c = parse_citation(2, REFSEQ.replace("2016;44:", "2016;45:"))
    ev = evaluate(c, refseq_record(), "doi", T)
    assert ev.confidence == GOOD
    assert any(d.field == "volume" and d.severity == MAJOR for d in ev.discrepancies)


def test_doi_resolving_to_a_different_work_is_rejected():
    other = refseq_record(title="Structural basis of RNA polymerase recycling by RapA",
                          authors=[Person("Shi", "Zhuo")])
    ev = evaluate(parse_citation(2, REFSEQ), other, "doi", T)
    assert ev.confidence == UNMATCHED and ev.title_level == WEAK


def test_title_search_needs_title_author_and_year():
    c = parse_citation(2, REFSEQ.replace(" https://doi.org/10.1093/nar/gkv1189.", ""))
    assert evaluate(c, refseq_record(), "", T).confidence == GOOD
    wrong_year = refseq_record(year=2009, other_years=[2009], date="")
    assert evaluate(c, wrong_year, "", T).confidence == UNMATCHED


def test_numbers_in_titles_block_strong_match():
    c = parse_citation(9, "Dyer SC, Austine-Orimoloye O, Azov AG, et al. Ensembl 2025. Nucleic Acids Res. "
                          "2025;53(D1):D948–57. https://doi.org/10.1093/nar/gkae1071.")
    rec = Record(provider="crossref", method="doi", ris_type="JOUR", title="Ensembl 2024",
                 authors=[Person("Harrison", "Peter W.")], year=2024, other_years=[2023, 2024], volume="52",
                 doi="10.1093/nar/gkae1071")
    level, _, notes = compare_titles(c, rec, T, "doi")
    assert level == PARTIAL and "numbers in titles differ" in notes
    assert evaluate(c, rec, "doi", T).confidence in (REVIEW, UNMATCHED)


def test_authors_with_group_author_and_accents():
    c = parse_citation(32, "Gene Ontology Consortium, Aleksander SA, Balhoff J, et al. The Gene Ontology "
                           "knowledgebase in 2023. Genetics. 2023;224:iyad031.")
    rec = Record(provider="crossref", method="doi", authors=[Person("Aleksander", "Suzi A"), Person("Balhoff", "James")])
    result, disc = compare_authors(c, rec)
    assert result == "match"
    assert any(d.field == "group author" for d in disc)
    c2 = parse_citation(19, "Robinson JT, Thorvaldsdottir H, Turner D, Mesirov JP. igv.js. Bioinformatics. 2023;39:btac830.")
    rec2 = Record(provider="crossref", method="doi", authors=[Person("Robinson", "James T"),
                  Person("Thorvaldsdóttir", "Helga"), Person("Turner", "Douglass"), Person("Mesirov", "Jill P")])
    assert compare_authors(c2, rec2) == ("match", [])


def test_software_release_title_matches_through_tool_name():
    c = parse_citation(15, "Dainat J. AGAT: Another Gff Analysis Toolkit to handle annotations in any GTF/GFF format. "
                           "Zenodo. https://doi.org/10.5281/zenodo.3552717.")
    rec = Record(provider="datacite", method="doi", ris_type="COMP", title="NBISweden/AGAT: AGAT-v1.4.1",
                 authors=[Person("Dainat", "Jacques")], year=2024, doi="10.5281/zenodo.3552717")
    ev = evaluate(c, rec, "doi", T)
    assert ev.confidence == GOOD and "tool name matches" in ev.reasons


def test_web_page_short_title_and_word_coverage():
    c = parse_citation(23, "Pallets. Flask. Version 3.1. https://flask.palletsprojects.com. Accessed 25 Nov 2026.")
    page = Record(provider="website", method="page-metadata", ris_type="ELEC",
                  title="Welcome to Flask — Flask Documentation (3.1.x)", extra={"http_status": 200})
    assert evaluate(c, page, "url", T).confidence == GOOD
    c49 = parse_citation(49, "R Core Team. R: a language and environment for statistical computing. Version 4.5.3. "
                             "Vienna: R Foundation for Statistical Computing; 2026. https://www.R-project.org/.")
    rpage = Record(provider="website", method="page-metadata", ris_type="ELEC",
                   title="R: The R Project for Statistical Computing", extra={"title_token_coverage": 0.8})
    assert evaluate(c49, rpage, "url", T).confidence == GOOD


def test_dead_link_is_unmatched():
    c = parse_citation(10, "InterMine. Acceptance tests. InterMine documentation. https://example.org/x. "
                           "Accessed 10 Nov 2026.")
    dead = Record(provider="website", method="page-metadata", url="https://example.org/x",
                  extra={"http_status": 404, "dead": True})
    ev = evaluate(c, dead, "url", T)
    assert ev.confidence == UNMATCHED and "404" in ev.reasons[0]


def test_provider_conflicts_ignore_online_print_year_but_catch_real_differences():
    a = refseq_record()
    b = refseq_record(provider="openalex", year=2015, other_years=[2015], authors=[Person("O’Leary", "Nuala A.")])
    assert [x.field for x in compare_records(a, b, T) if x.severity == MAJOR] == []
    c = refseq_record(provider="europepmc", volume="43", title="Something else entirely about yeast genetics")
    fields = {x.field for x in compare_records(a, c, T) if x.severity == MAJOR}
    assert {"volume", "title"} <= fields
