import pytest

from ris_downloader.text import (clean_abstract, clean_doi, clean_text, expand_end_page, extract_urls, find_dates,
                                 initials_to_given, is_initials, name_key, norm_key, numbers_in, parse_date_phrase,
                                 split_display_name, split_pages, url_key)


@pytest.mark.parametrize("raw, expected", [
    ("https://doi.org/10.1093/nar/gkv1189.", "10.1093/nar/gkv1189"),
    ("doi:10.1186/1471-2105-10-421", "10.1186/1471-2105-10-421"),
    ("https://dx.doi.org/10.1093%2Fnar%2Fgkv1189", "10.1093/nar/gkv1189"),
    ("10.1002/(SICI)1097-4636(199812)43:4<366::AID-JBM3>3.0.CO;2-I).", "10.1002/(SICI)1097-4636(199812)43:4<366::AID-JBM3>3.0.CO;2-I"),
    ("(see 10.18129/B9.bioc.txdbmaker)", "10.18129/B9.bioc.txdbmaker"),
    ("no doi here", ""),
])
def test_clean_doi(raw, expected):
    assert clean_doi(raw) == expected


def test_extract_urls_trims_trailing_punctuation_and_keeps_order():
    text = ("See https://github.com/daler/gffutils. and (https://www.w3.org/TR/CSP3/), "
            "plus https://doi.org/10.1093/nar/gkv1189.")
    assert extract_urls(text) == ["https://github.com/daler/gffutils", "https://www.w3.org/TR/CSP3/",
                                  "https://doi.org/10.1093/nar/gkv1189"]


def test_url_key_ignores_scheme_www_and_trailing_slash():
    assert url_key("http://www.R-project.org/") == url_key("https://r-project.org")


@pytest.mark.parametrize("pages, expected", [
    ("D733–45", ("D733", "D745")), ("12523–33", ("12523", "12533")), ("i337–46", ("i337", "i346")),
    ("W465–7", ("W465", "W467")), ("1422–3", ("1422", "1423")), ("D733-D745", ("D733", "D745")),
    ("e1003118", ("e1003118", "")), ("p. 336-43", ("336", "343")), ("bat075", ("bat075", "")),
])
def test_split_pages_expands_abbreviated_ranges(pages, expected):
    assert split_pages(pages) == expected


def test_expand_end_page_refuses_nonsense():
    assert expand_end_page("98", "2") == "2"          # would go backwards: leave as cited


def test_date_phrase_range_borrows_year_and_returns_last_date():
    first, last = parse_date_phrase("20 Aug to 1 Dec 2026")
    assert first.ris() == "2026/08/20" and last.ris() == "2026/12/01"


@pytest.mark.parametrize("text, ris", [("10 Nov 2026", "2026/11/10"), ("Nov 10, 2026", "2026/11/10"),
                                      ("2026 Nov 10", "2026/11/10"), ("2026-11-10", "2026/11/10"),
                                      ("March 2018", "2018/03")])
def test_find_dates_formats(text, ris):
    assert find_dates(text)[0].ris() == ris


def test_initials():
    assert is_initials("LD") and is_initials("K-H") and is_initials("PJA") and is_initials("J.") and is_initials("Ö")
    assert not is_initials("Team") and not is_initials("PyCQA") and not is_initials("Lee") and not is_initials("ABCDE")
    assert initials_to_given("NA") == "N. A."
    assert initials_to_given("K-H") == "K.-H."


def test_normalisation_keys():
    assert norm_key("Reference sequence (RefSeq) database at NCBI: current status.") == \
        "reference sequence refseq database at ncbi current status"
    assert name_key("O’Leary") == name_key("O'Leary") == "oleary"
    assert name_key("Thorvaldsdóttir") == "thorvaldsdottir"
    assert name_key("Hernández-Plaza") == "hernandezplaza"
    assert numbers_in("Ensembl 2025") == {"2025"}


def test_clean_text_strips_markup_and_entities():
    assert clean_text("The <i>Drosophila</i> CO<sub>2</sub> &amp; more") == "The Drosophila CO2 & more"
    assert clean_abstract("<jats:title>Abstract</jats:title><jats:p>Text here.</jats:p>") == "Text here."


def test_split_display_name():
    assert split_display_name("Nuala A. O’Leary") == ("O’Leary", "Nuala A.")
    assert split_display_name("Ludwig van Beethoven") == ("van Beethoven", "Ludwig")
    assert split_display_name("Dainat, Jacques") == ("Dainat", "Jacques")
