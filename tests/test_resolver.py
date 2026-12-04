"""End-to-end resolution of single references against canned provider responses."""
import pytest

from ris_downloader.matching import Thresholds
from ris_downloader.models import FALLBACK, GOOD, HIGH, NEEDS_REVIEW, REVIEW, STATUS_UNMATCHED, VERIFIED
from ris_downloader.parsing import parse_citation
from ris_downloader.providers import (CrossrefProvider, DataCiteProvider, EuropePMCProvider, GitHubProvider,
                                     OpenAlexProvider, WebsiteProvider)
from ris_downloader.resolver import Resolver
from ris_downloader.ris_writer import format_ris, record_fields
from ris_downloader.validation import validate_ris
from conftest import fixture_json, fixture_text, not_found, ok

REFSEQ = ("O'Leary NA, Wright MW, Brister JR, et al. Reference sequence (RefSeq) database at NCBI: current status, "
          "taxonomic expansion, and functional annotation. Nucleic Acids Res. 2016;44:D733–45. "
          "https://doi.org/10.1093/nar/gkv1189.")


@pytest.fixture
def resolver(make_client):
    def factory(**kw):
        client = make_client()
        providers = {"crossref": CrossrefProvider(client, email="me@example.org"), "datacite": DataCiteProvider(client),
                     "openalex": OpenAlexProvider(client, api_key="KEY"), "europepmc": EuropePMCProvider(client),
                     "github": GitHubProvider(client), "website": WebsiteProvider(client)}
        r = Resolver(providers, Thresholds(), **kw)
        r.client = client
        return r
    return factory


def refseq_routes(transport, epmc=None):
    transport.add(r"api\.crossref\.org/works/10\.1093/nar/gkv1189", ok(fixture_json("crossref_gkv1189.json")))
    transport.add(r"europepmc.*gkv1189", ok(epmc or fixture_json("europepmc_gkv1189.json")))
    transport.add(r"api\.openalex\.org/works/doi:10\.1093/nar/gkv1189", ok(fixture_json("openalex_gkv1189.json")))


def ris_of(outcome):
    return format_ris(record_fields(outcome.final))


def test_journal_article_by_doi_is_verified_high(resolver, transport):
    refseq_routes(transport)
    o = resolver().resolve(parse_citation(2, REFSEQ))
    assert (o.status, o.confidence, o.final.provider, o.origin) == (VERIFIED, HIGH, "crossref", "retrieved")
    assert not [x for x in o.conflicts if x.severity == "major"]
    text = ris_of(o)
    for line in ("TY  - JOUR", "AU  - O'Leary, Nuala A.", "T2  - Nucleic Acids Research", "JO  - Nucleic Acids Res",
                 "PY  - 2016", "DA  - 2016/01/04", "VL  - 44", "IS  - D1", "SP  - D733", "EP  - D745",
                 "DO  - 10.1093/nar/gkv1189", "UR  - https://doi.org/10.1093/nar/gkv1189"):
        assert line in text
    assert "PB  -" not in text and "N2  -" not in text
    assert o.final.identifiers.get("pmid") == "26553804"
    assert validate_ris(text, o.final) == []


def test_provider_disagreement_on_volume_is_flagged(resolver, transport):
    epmc = fixture_json("europepmc_gkv1189.json")
    epmc["resultList"]["result"][0]["journalInfo"]["volume"] = "43"
    refseq_routes(transport, epmc)
    o = resolver().resolve(parse_citation(2, REFSEQ))
    assert o.confidence == GOOD and o.status == VERIFIED
    assert any(x.field == "volume" and x.provider_b == "Europe PMC" for x in o.conflicts)


def test_wrong_doi_is_never_silently_accepted(resolver, transport):
    cited = REFSEQ.replace("gkv1189", "gkv1190")
    transport.add(r"works/10\.1093/nar/gkv1190", ok(fixture_json("crossref_other_work.json")))
    transport.add(r"api\.crossref\.org/works\?", ok(fixture_json("crossref_search_refseq.json")))
    transport.add(r"europepmc", ok({"hitCount": 0, "resultList": {"result": []}}))
    transport.add(r"api\.openalex\.org", not_found({"error": "not found"}))
    transport.add(r"api\.datacite\.org", not_found(fixture_json("datacite_not_found.json")))
    o = resolver().resolve(parse_citation(2, cited))
    assert o.status == NEEDS_REVIEW and o.confidence == REVIEW
    assert o.final.doi == "10.1093/nar/gkv1189"                 # the record that matches title/authors/year
    assert any("different DOI" in r for r in o.review_reasons)
    assert any(d.field == "DOI" for d in o.discrepancies)


def test_unregistered_doi_is_unmatched(resolver, transport):
    cited = ("Upadhyay A, Tripathy S, Panda A. cgload 0.7.0. Zenodo. 2026. https://doi.org/10.5281/zenodo.24683469.")
    transport.add(r"api\.datacite\.org/dois/", not_found(fixture_json("datacite_not_found.json")))
    transport.add(r"api\.crossref\.org/works/", not_found())
    o = resolver().resolve(parse_citation(53, cited))
    assert o.status == STATUS_UNMATCHED and "not registered" in o.review_reasons[0]
    assert o.origin == "citation" and o.final.doi == "10.5281/zenodo.24683469" and o.final.ris_type == "COMP"
    assert o.final.version == "0.7.0" and not o.transient_failure


def test_all_providers_down_gives_fallback_and_transient_flag(resolver, transport):
    o = resolver().resolve(parse_citation(2, REFSEQ))                # no routes: every request fails
    assert o.status == FALLBACK and o.transient_failure and "unavailable" in o.review_reasons[0]
    assert o.final.title.startswith("Reference sequence") and o.final.volume == "44"


def test_concept_doi_with_release_title(resolver, transport):
    transport.add(r"api\.datacite\.org/dois/10\.5281/zenodo\.3552717", ok(fixture_json("datacite_agat.json")))
    c = parse_citation(15, "Dainat J. AGAT: Another Gff Analysis Toolkit to handle annotations in any GTF/GFF "
                           "format. Zenodo. https://doi.org/10.5281/zenodo.3552717.")
    o = resolver().resolve(c)
    assert o.status == VERIFIED and o.confidence == GOOD
    assert o.final.title == c.title and o.final.extra["registry_title"] == "NBISweden/AGAT: AGAT-v1.4.1"
    assert o.final.version == "v1.4.1" and o.final.ris_type == "COMP"
    assert "ET  - v1.4.1" in ris_of(o)


def test_concept_doi_with_cited_version_walks_versions(resolver, transport):
    for doi, name in (("1134477", "concept"), ("9999901", "v1810"), ("4054262", "v181")):
        transport.add(rf"dois/10\.5281/zenodo\.{doi}$", ok(fixture_json(f"datacite_funannotate_{name}.json")))
    transport.add(r"dois/10\.5281/zenodo\.9999903$", not_found(fixture_json("datacite_not_found.json")))
    c = parse_citation(28, "Palmer JM, Stajich J. Funannotate v1.8.1: eukaryotic genome annotation. Zenodo. 2020. "
                           "https://doi.org/10.5281/zenodo.1134477.")
    o = resolver().resolve(c)
    assert o.status == VERIFIED and o.confidence in (HIGH, GOOD)
    assert o.final.doi == "10.5281/zenodo.1134477"                   # cited concept DOI preserved
    assert o.final.extra["version_doi"] == "10.5281/zenodo.4054262"
    assert o.final.year == 2020 and o.final.version == "v1.8.1"
    assert any(d.field == "DOI" and "concept" in d.note for d in o.discrepancies)


def test_concept_doi_with_unfound_version_keeps_citation_version(resolver, transport):
    transport.add(r"dois/10\.5281/zenodo\.1134477$", ok(fixture_json("datacite_funannotate_concept.json")))
    transport.add(r"dois/10\.5281/zenodo\.99999", not_found(fixture_json("datacite_not_found.json")))
    transport.add(r"dois/10\.5281/zenodo\.4054262$", not_found(fixture_json("datacite_not_found.json")))
    c = parse_citation(28, "Palmer JM, Stajich J. Funannotate v1.8.1: eukaryotic genome annotation. Zenodo. 2020. "
                           "https://doi.org/10.5281/zenodo.1134477.")
    o = resolver().resolve(c)
    assert o.final.version == "1.8.1" and o.final.year == 2020 and o.final.title == c.title
    assert any(d.field == "version" and d.severity == "major" for d in o.discrepancies)


def test_github_repository(resolver, transport):
    transport.add(r"api\.github\.com/repos/daler/gffutils$", ok(fixture_json("github_repo_gffutils.json")))
    transport.add(r"api\.github\.com/users/daler", ok(fixture_json("github_user_daler.json")))
    transport.add(r"api\.github\.com/repos/daler/gffutils/releases", ok(fixture_json("github_releases_gffutils.json")))
    transport.add(r"CITATION\.cff", not_found())
    c = parse_citation(3, "Dale R. gffutils: GFF and GTF file manipulation and interconversion. Version 0.14. "
                          "https://github.com/daler/gffutils. Accessed 10 Nov 2026.")
    o = resolver().resolve(c)
    assert (o.status, o.confidence, o.origin) == (VERIFIED, GOOD, "merged")
    assert o.final.year == 2025 and o.final.version == "0.14" and o.final.authors[0].ris() == "Dale, R."
    text = ris_of(o)
    assert "TY  - COMP" in text and "PY  - 2025" in text and "Y2  - 2026/11/10" in text and "ET  - 0.14" in text


def test_github_missing_version_is_reported(resolver, transport):
    transport.add(r"api\.github\.com/repos/daler/gffutils$", ok(fixture_json("github_repo_gffutils.json")))
    transport.add(r"api\.github\.com/users/daler", ok(fixture_json("github_user_daler.json")))
    transport.add(r"releases", ok([]))
    transport.add(r"/tags", ok([]))
    transport.add(r"CITATION\.cff", not_found())
    c = parse_citation(3, "Dale R. gffutils: GFF and GTF file manipulation and interconversion. Version 9.99. "
                          "https://github.com/daler/gffutils.")
    o = resolver().resolve(c)
    assert o.status == VERIFIED and o.final.year is None              # no invented date
    assert any(d.field == "version" and d.severity == "major" for d in o.discrepancies)


def test_web_page_verified_dead_and_blocked(resolver, transport):
    transport.add(r"/robots\.txt", not_found())
    transport.add(r"flask\.palletsprojects\.com", ok(fixture_text("flask.html")))
    transport.add(r"dead\.example\.org", (404, "<html>Not here</html>", {}))
    transport.add(r"chatgpt\.com", (403, "<html>Just a moment...</html>", {}))
    r = resolver()
    flask = r.resolve(parse_citation(23, "Pallets. Flask. Version 3.1. https://flask.palletsprojects.com. "
                                         "Accessed 25 Nov 2026."))
    assert (flask.status, flask.confidence, flask.final.ris_type) == (VERIFIED, GOOD, "COMP")
    assert flask.final.title == "Flask" and flask.final.access_date == "2026/11/25"
    dead = r.resolve(parse_citation(10, "InterMine. Acceptance tests. InterMine documentation. "
                                        "https://dead.example.org/acceptance/. Accessed 10 Nov 2026."))
    assert dead.status == STATUS_UNMATCHED and "dead" in dead.review_reasons[0]
    blocked = r.resolve(parse_citation(40, "OpenAI. ChatGPT [large language model]. https://chatgpt.com. "
                                           "Accessed 19 Nov 2026."))
    assert blocked.status == FALLBACK and "refused" in blocked.review_reasons[0]
    assert "TI  - ChatGPT [large language model]" in ris_of(blocked)


def test_no_web_flag_skips_pages(resolver, transport):
    o = resolver(web=False).resolve(parse_citation(23, "Pallets. Flask. Version 3.1. https://flask.palletsprojects.com."))
    assert o.status == FALLBACK and "--no-web" in o.review_reasons[0] and transport.calls == []


def test_title_search_without_doi(resolver, transport):
    transport.add(r"api\.crossref\.org/works\?", ok(fixture_json("crossref_search_refseq.json")))
    c = parse_citation(2, REFSEQ.replace(" https://doi.org/10.1093/nar/gkv1189.", ""))
    o = resolver().resolve(c)
    assert (o.status, o.confidence, o.method) == (VERIFIED, GOOD, "title search")
    assert o.final.doi == "10.1093/nar/gkv1189"


def test_missing_registry_fields_are_filled_from_citation_with_provenance(resolver, transport):
    record = fixture_json("crossref_gkv1189.json")
    for key in ("page", "volume", "issue"):
        record["message"].pop(key)
    record["message"].pop("journal-issue")
    transport.add(r"api\.crossref\.org/works/10\.1093/nar/gkv1189", ok(record))
    o = resolver(crosscheck={"openalex": False, "europepmc": False}).resolve(parse_citation(2, REFSEQ))
    assert o.status == VERIFIED and o.origin == "merged"
    assert (o.final.volume, o.final.first_page, o.final.last_page) == ("44", "D733", "D745")
    assert o.final.field_sources["volume"] == "citation" and o.final.field_sources["pages"] == "citation"
    assert "(+ citation for missing fields)" in o.provider_label


def test_nothing_is_invented_for_undated_web_pages(resolver, transport):
    o = resolver(web=False).resolve(parse_citation(36, "National Center for Biotechnology Information. BLAST: Basic "
                                                       "Local Alignment Search Tool. https://blast.ncbi.nlm.nih.gov. "
                                                       "Accessed 26 Nov 2026."))
    text = ris_of(o)
    assert "PY  -" not in text and "DA  -" not in text and "Y2  - 2026/11/26" in text
