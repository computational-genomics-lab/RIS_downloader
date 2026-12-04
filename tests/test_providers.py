from ris_downloader.parsing import parse_citation
from ris_downloader.providers import (CrossrefProvider, DataCiteProvider, EuropePMCProvider, GitHubProvider,
                                     OpenAlexProvider, WebsiteProvider)
from ris_downloader.providers.base import version_key
from ris_downloader.providers.website import extract_html_metadata
from conftest import fixture_json, fixture_text, not_found, ok


def test_crossref_record_normalisation(make_client, transport):
    transport.add(r"api\.crossref\.org/works/10\.1093/nar/gkv1189", ok(fixture_json("crossref_gkv1189.json")))
    log = []
    rec = CrossrefProvider(make_client(), email="me@example.org").lookup_doi("10.1093/nar/gkv1189", log)
    assert rec.ris_type == "JOUR" and rec.container == "Nucleic Acids Research"
    assert rec.container_abbrev == "Nucleic Acids Res"
    assert (rec.year, rec.date) == (2016, "2016/01/04")          # print date preferred over online date
    assert rec.other_years == [2015, 2016]
    assert (rec.first_page, rec.last_page, rec.issue) == ("D733", "D745", "D1")
    assert rec.authors[0].ris() == "O'Leary, Nuala A."
    assert rec.abstract.startswith("The RefSeq project")       # JATS heading removed
    assert "mailto=me%40example.org" in transport.calls[0]
    assert log[-1].status == "found"


def test_crossref_not_found_and_chapter_containers(make_client, transport):
    transport.add(r"works/10\.9999/none", not_found())
    transport.add(r"works/10\.1007/978-3-030-16946-6_30", ok(fixture_json("crossref_chapter.json")))
    provider = CrossrefProvider(make_client())
    log = []
    assert provider.lookup_doi("10.9999/none", log) is None and log[-1].status == "not_found"
    ch = provider.lookup_doi("10.1007/978-3-030-16946-6_30", log)
    assert ch.ris_type == "CHAP" and len(ch.editors) == 3
    assert ch.extra["container_titles"][1] == "Security with Intelligent Computing and Big-data Services"


def test_datacite_concept_record(make_client, transport):
    transport.add(r"api\.datacite\.org/dois/10\.5281/zenodo\.3552717", ok(fixture_json("datacite_agat.json")))
    rec = DataCiteProvider(make_client()).lookup_doi("10.5281/zenodo.3552717", [])
    assert rec.ris_type == "COMP" and rec.version == "v1.4.1" and rec.publisher == "Zenodo"
    assert rec.extra["is_concept"] and rec.extra["github_url"].startswith("https://github.com/NBISweden")
    assert rec.authors[0].family == "Dainat" and rec.abstract.startswith("Suite of tools")


def test_datacite_version_walk(make_client, transport):
    for doi, name in (("1134477", "concept"), ("9999901", "v1810"), ("4054262", "v181")):
        transport.add(rf"dois/10\.5281/zenodo\.{doi}$", ok(fixture_json(f"datacite_funannotate_{name}.json")))
    provider = DataCiteProvider(make_client())
    concept = provider.lookup_doi("10.5281/zenodo.1134477", [])
    found = provider.find_version(concept, "1.8.1", [])
    assert found is not None and found.doi == "10.5281/zenodo.4054262" and found.year == 2020


def test_europepmc_record(make_client, transport):
    transport.add(r"europepmc.*gkv1189", ok(fixture_json("europepmc_gkv1189.json")))
    rec = EuropePMCProvider(make_client()).lookup_doi("10.1093/nar/gkv1189", [])
    assert rec.title.endswith("functional annotation")          # trailing period removed
    assert (rec.first_page, rec.last_page) == ("D733", "D745")  # 'D733-45' expanded
    assert rec.container_abbrev == "Nucleic Acids Res" and rec.identifiers["pmid"] == "26553804"


def test_openalex_record_and_key(make_client, transport):
    transport.add(r"api\.openalex\.org/works/doi:10\.1093/nar/gkv1189", ok(fixture_json("openalex_gkv1189.json")))
    rec = OpenAlexProvider(make_client(), api_key="SECRET").lookup_doi("10.1093/nar/gkv1189", [])
    assert "api_key=SECRET" in transport.calls[0]
    assert rec.authors[0].family == "O’Leary" and rec.year == 2015 and rec.identifiers["pmid"] == "26553804"
    assert rec.abstract.startswith("The RefSeq project")


def test_openalex_refusal_disables_provider_with_hint(make_client, transport):
    transport.add(r"api\.openalex\.org", (401, {"error": "invalid API key"}, {}))
    client = make_client()
    log = []
    assert OpenAlexProvider(client, api_key="BAD").lookup_doi("10.1/x", log) is None
    assert client.is_disabled("openalex") and "API key" in client.stat("openalex").disabled_reason
    assert log[-1].status == "unavailable"


def test_openalex_without_key_is_skipped_without_requests(make_client, transport, monkeypatch):
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    client = make_client()
    provider = OpenAlexProvider(client)
    assert not provider.available and transport.calls == []


def test_datacite_version_binary_search_with_many_releases(make_client, transport):
    n = 80
    relations = [{"relationType": "HasVersion", "relatedIdentifier": f"10.5281/zenodo.{1000 + i}",
                  "relatedIdentifierType": "DOI"} for i in range(n)]
    concept = fixture_json("datacite_funannotate_concept.json")
    concept["data"]["attributes"]["relatedIdentifiers"] = relations
    transport.add(r"dois/10\.5281/zenodo\.1134477$", ok(concept))
    for i in range(n):
        rec = fixture_json("datacite_funannotate_v1810.json")
        rec["data"]["attributes"].update(doi=f"10.5281/zenodo.{1000 + i}", version=f"v1.{i // 10}.{i % 10}")
        transport.add(rf"dois/10\.5281/zenodo\.{1000 + i}$", ok(rec))
    provider = DataCiteProvider(make_client())
    found = provider.find_version(provider.lookup_doi("10.5281/zenodo.1134477", []), "1.2.3", [])
    assert found.doi == "10.5281/zenodo.1023"
    assert len(transport.calls) <= 9                       # 1 concept + ~log2(80) version lookups


def test_github_uses_release_date_not_creation_date(make_client, transport):
    transport.add(r"api\.github\.com/repos/daler/gffutils$", ok(fixture_json("github_repo_gffutils.json")))
    transport.add(r"api\.github\.com/users/daler", ok(fixture_json("github_user_daler.json")))
    transport.add(r"api\.github\.com/repos/daler/gffutils/releases", ok(fixture_json("github_releases_gffutils.json")))
    transport.add(r"raw\.githubusercontent\.com/daler/gffutils/master/CITATION\.cff", not_found())
    c = parse_citation(3, "Dale R. gffutils: GFF and GTF file manipulation and interconversion. Version 0.14. "
                          "https://github.com/daler/gffutils. Accessed 10 Nov 2026.")
    rec = GitHubProvider(make_client()).lookup(c, [])
    assert rec.version == "v0.14" and rec.year == 2025 and rec.date == "2025/06/10"
    assert rec.extra["created_at"].startswith("2011") and rec.extra["owner_name"] == "Ryan Dale"


def test_github_rate_limit_message(make_client, transport):
    transport.add(r"api\.github\.com", (403, {"message": "API rate limit exceeded"}, {"X-RateLimit-Remaining": "0"}))
    client = make_client()
    c = parse_citation(3, "Dale R. gffutils. Version 0.14. https://github.com/daler/gffutils.")
    assert GitHubProvider(client).lookup(c, []) is None
    assert "GITHUB_TOKEN" in client.stat("github").disabled_reason


def test_github_file_reference(make_client, transport):
    transport.add(r"raw\.githubusercontent\.com/The-Sequence-Ontology/Specifications/master/gff3\.md",
                  ok("# Generic Feature Format Version 3 (GFF3)\n\nVersion: 1.26\n\nDate: 18 August 2020\n"))
    c = parse_citation(1, "Stein LD. Generic Feature Format Version 3 (GFF3), version 1.26. The Sequence Ontology "
                          "Project. 2020. https://github.com/The-Sequence-Ontology/Specifications/blob/master/gff3.md. "
                          "Accessed 10 Nov 2026.")
    rec = GitHubProvider(make_client()).lookup(c, [])
    assert rec.title == "Generic Feature Format Version 3 (GFF3)" and rec.extra["version_in_text"]


def test_html_metadata_extraction():
    meta = extract_html_metadata(fixture_text("intermine_acceptance.html"), "https://example.org/a")
    assert meta["og_title"] == "Acceptance tests" and meta["page_title"].startswith("Acceptance tests — InterMine")
    assert meta["modified"] == "2024-02-12" and meta["site_name"] == "InterMine"


def test_website_fetch_statuses(make_client, transport):
    transport.add(r"/robots\.txt", not_found())
    transport.add(r"flask\.palletsprojects\.com/$", ok(fixture_text("flask.html")))
    transport.add(r"gone\.example\.org", (404, "<html>gone</html>", {}))
    transport.add(r"walled\.example\.org/page", (403, "<html>no bots</html>", {}))
    provider = WebsiteProvider(make_client())
    log = []
    rec = provider.fetch("https://flask.palletsprojects.com/", log, expected_title="Flask")
    assert rec.title.startswith("Welcome to Flask") and rec.extra["title_token_coverage"] == 1.0
    assert provider.fetch("https://gone.example.org/x", log).extra["dead"]
    assert provider.fetch("https://walled.example.org/page", log) is None and log[-1].status == "blocked"


def test_version_key():
    assert version_key("v1.8.1") == version_key("1.8.1") == version_key("funannotate v1.8.1")
    assert version_key("AGAT-v1.4.1") == "1.4.1"
    assert version_key("0.3.0") == version_key("v0.3") and version_key("3.0") != version_key("3.1")
