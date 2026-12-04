# cgload RIS downloader

Give it a numbered reference list; it looks every reference up in Crossref, DataCite, Europe PMC,
OpenAlex, GitHub or the cited web page, checks that what it found really is the cited work, and
writes one RIS file per reference plus an audit trail that tells you which records were verified
and which were not.

A RIS file is written for **every** reference, but a RIS file is **not** proof of verification.
Only records with status `VERIFIED` were confirmed against a registry, a repository or the live
page. Start every review with `output/reports/manual_review.txt`.

---

## 1. Install and run

Python 3.10 or newer (tested on 3.10 and 3.13). Internet access is needed for retrieval.

**Linux / macOS**

```bash
cd cgload_RIS_downloader
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py --input input/references.txt --output output --email you@university.edu
```

**Windows (PowerShell)**

```powershell
cd cgload_RIS_downloader
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
py main.py --input input\references.txt --output output --email you@university.edu
```

Optional, and worth doing once:

* `--email` (or `contact_email` in `config.yaml`) puts you in Crossref's *polite pool*
  (10 DOI lookups/s instead of 5, 3 searches/s instead of 1).
* An **OpenAlex API key** (free, <https://openalex.org/settings/api>). OpenAlex has required a key
  since February 2026; without one the tool skips OpenAlex and says so. Set
  `providers.openalex_api_key` in `config.yaml` or the `OPENALEX_API_KEY` environment variable.
* A **GitHub token** (`GITHUB_TOKEN` environment variable) raises GitHub's limit from 60 to 5000
  requests/hour. Not needed for a list of this size.

`pip install -e .` additionally installs a `ris-downloader` command (same options as `main.py`).

## 2. Input

* **.txt** - one reference per number: `1. ...`, `1) ...` or `[1] ...`. Wrapped lines are joined;
  a heading such as "References" is ignored. A list with no numbers is numbered 1..N.
* **.csv / .tsv** - a column named `number` (or `no`, `id`, `ref`) and one named `reference`
  (or `citation`, `text`). Without headers: `number,reference` or a single reference column.
* The original numbering is kept everywhere (`012_reference.ris` is reference 12). Duplicate numbers
  stop the run; gaps are reported. The input file is never modified.
* BibTeX/RIS input is deliberately not supported: if you already have RIS, you do not need this tool.

Check how a new list parses before going online:

```bash
python main.py --input my_refs.txt --parse-only     # writes output/reports/parsed_references.csv
```

## 3. Output

```
output/
  RIS/001_reference.ris ... 053_reference.ris   one record per reference, numbered as cited
  all_references.ris                              the same records in one file (easiest to import)
  reports/
    manual_review.txt          START HERE: what to check, grouped by severity
    retrieval_report.csv       one row per reference (status, provider, method, discrepancies, ...)
    metadata_conflicts.csv     every difference: citation vs record, and provider vs provider
    unmatched_references.csv   FALLBACK and UNMATCHED references
    summary.json               counts by status, confidence, type, provider
  raw_metadata/NNN_metadata.json  full audit per reference: parsed citation, every attempt, every
                                  candidate record with its scores, the decision (also the resume state)
  logs/retrieval.log           every HTTP request (API keys and e-mail redacted)
  logs/last_run_stats.json     requests, cache hits and failures per provider
  cache/                       cached API responses (delete to start fresh, or use --force)
```

### Verification status (what you can trust)

| Status | Meaning | RIS built from |
|---|---|---|
| `VERIFIED` | Identity confirmed (match confidence HIGH or GOOD) | the retrieved record |
| `NEEDS_REVIEW` | A candidate was found but the match is doubtful | the candidate, with an `N1` "NOT VERIFIED" note |
| `FALLBACK` | Nothing could be checked (provider down, page refused bots, no provider for this type) | your citation text, with an `N1` note |
| `UNMATCHED` | Evidence of a problem: DOI not registered, dead link, DOI points to a different work, or only dissimilar records found | your citation text, with an `N1` note |

### Match confidence (how sure the identification is)

* `HIGH_CONFIDENCE` - the DOI matches, the title strongly matches, authors agree, no major detail differs.
* `GOOD_MATCH` - identity confirmed, but without a DOI match (title + first author + year from a
  search; or the cited repository / web page), or with a detail that differs from your citation.
* `REVIEW_REQUIRED` - plausible but not confirmed: partial title, author or year doubts, providers
  disagree on title/first author, or the matched record carries a different DOI than you cited.
* `UNMATCHED` - no candidate is plausibly the cited work.

A record can be `VERIFIED` and still appear in `manual_review.txt` (section 4) when your citation
differs from the registry in a major way (volume, first page, year, version). In that case the RIS is
right and the **manuscript's** citation text is what needs fixing. The tool never silently corrects
the original list; it reports.

## 4. How a reference is resolved

| Reference has... | Order |
|---|---|
| a DOI | DataCite first for DataCite prefixes (Zenodo 10.5281, Bioconductor 10.18129, figshare, Dryad, ...), otherwise Crossref first; the other registry if the first says "not found". Then a cross-check of the same DOI in Europe PMC (life-science articles) and OpenAlex (articles, chapters, books). If the DOI does not resolve to the cited work, a title search looks for the right record. |
| a GitHub URL | GitHub REST API: repository, owner, releases/tags (to confirm the cited version and date it by its **release**, never by repository creation), CITATION.cff. Files on GitHub (e.g. the GFF3 spec) are read directly and their heading and version checked. |
| neither, article-like | Title search: Crossref (`query.bibliographic`), Europe PMC, OpenAlex; DataCite for software/data. A search hit is accepted only if title, first author and year agree. |
| a web URL | The page is fetched (robots.txt respected, no CAPTCHA/login bypass) and its citation_*, Dublin Core, Open Graph, JSON-LD, `<title>` and `<h1>` metadata compared with the cited title. A 404/410 is reported as a dead link. |

Matching uses RapidFuzz on normalised titles (case, accents, punctuation, `&`), with extra rules:
different numbers in two titles ("Ensembl 2025" vs "Ensembl 2024") never count as a strong match;
journal abbreviations are matched word by word ("Mol Biol Evol" = "Molecular Biology and
Evolution"); author names are compared accent- and apostrophe-insensitively; "et al." lists are
compared only as far as they go; online-first vs print years are not treated as discrepancies.

**Zenodo concept DOIs.** A Zenodo "all versions" DOI resolves to the *latest* release. When you cite
such a DOI with a version (e.g. "Funannotate v1.8.1 ... 10.5281/zenodo.1134477"), the tool searches
the concept's versions for the cited one, uses that version's metadata, keeps the DOI you cited, and
reports the version-specific DOI so you can decide which to cite. Auto-generated release titles
("nextgenusfs/funannotate: funannotate v1.8.17") are replaced by your cited title.

**Merging rules.** Registry records are authoritative; fields they lack are filled from your citation
and every such field is listed in `field_sources` in the audit JSON. For GitHub and web pages the
citation's own title, authors and dates are kept (repository and page metadata are not bibliographic
descriptions); the provider confirms the resource exists and supplies only what the citation lacks
(release date, version, page title, site name). Missing values are left empty, never guessed.

**Google Scholar is not used.** It has no public API, scraping it breaks its terms and is brittle,
and every reference in this list is covered by the open sources above.

## 5. Command-line options

```
python main.py [--input FILE] [--output DIR] [--config FILE] [options]

  --email ADDRESS     contact e-mail for Crossref's polite pool and OpenAlex
  --resume            skip references completed in an earlier run; retry those that hit outages
  --force             ignore cached responses and earlier results; query everything again
  --no-web            do not fetch ordinary web pages (APIs, including GitHub, are still used)
  --provider NAME     use only this provider; repeatable:
                      crossref, datacite, openalex, europepmc, github, website
  --only LIST         process only some references, e.g. --only 12,15,40-45
  --offline           use cached responses only (regenerate RIS/reports without network)
  --parse-only        parse the list and report the extracted fields; no network
  --verbose           log every request to the console
```

Re-running without options re-evaluates every reference but answers from the cache, so it is fast
and gives byte-identical RIS files and reports. Exit codes: 0 done, 2 input/config error,
3 a RIS file failed validation, 130 interrupted (progress is saved; use `--resume`).

## 6. Configuration (`config.yaml`)

Everything has a sensible default; the file is commented. The settings you are most likely to touch:
`contact_email`, `providers.openalex_api_key`, `providers.enabled`, `crosscheck`, the
`http.min_interval_seconds` pacing table, `matching` thresholds, and the `ris` block
(`utf8_bom`, `line_ending`, `include_abstracts`, `provenance_note`, `combined_file`).

## 7. Reliability

* timeouts on every request; up to 3 retries with exponential backoff and jitter for network errors,
  429 and 5xx; `Retry-After` honoured (a wait longer than 60 s counts as unavailable)
* one request at a time, with per-service minimum intervals set below the published limits
  (Crossref public pool: 5 lookups/s, 1 search/s)
* a circuit breaker skips a provider for the rest of the run after 3 consecutive failures, so a dead
  API costs seconds, not the whole run; affected references are marked and retried by `--resume`
* responses cached on disk (successes 30 days, "not found" 24 hours), so no DOI or title is queried twice
* state saved after every reference; Ctrl-C is safe
* every RIS file is parsed back and checked (tag set per type, dates, DOI, URL, title/author/DOI/year
  consistency with the record) before the run finishes

## 8. Importing

Import `output/all_references.ris` (or the folder of single files) into Zotero, Mendeley or
EndNote. Records are UTF-8 with CRLF line endings, as the RIS specification asks. If EndNote shows
garbled accented names (Pagès, Grüning), set `ris.utf8_bom: true` and re-run with `--offline`.

RIS conventions used (checked against Zotero's RIS import translator, which turns any tag it cannot
map into a "no corresponding Zotero field" note):

| Choice | Why |
|---|---|
| journal name in `T2`, abbreviation in `JO` | `JO` is the abbreviated title in the RIS spec and in Zotero; `T2` is the journal in Zotero, EndNote and Crossref's own RIS |
| abstract in `AB` only | `AB` and `N2` both map to the abstract; writing both duplicates it |
| no `PB` on journal articles, no `VL`/`IS`/`PB` on web pages | Zotero has no such fields there (it reads `VL` on a web page as an access year) |
| software/data version in `ET` | Zotero maps `ET` to the version field for COMP and DATA |
| `PY` + `DA` from the same source, access date in `Y2` | `DA` keeps the full date; Zotero prefers it over `PY` |
| editors: `A2` (chapters), `A3` (books) | as Zotero and EndNote expect; editors of a stand-alone document (e.g. a W3C draft) are written as `AU` because report/web-page types have no editor role |
| `CONF` for conference papers, `GEN` only as a last resort | Zotero imports `GEN` as a journal article |
| filenames `NNN_reference.ris` | stable across runs even if the retrieved metadata changes |

## 9. Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

121 tests, no network needed: every HTTP request goes to a fake transport serving canned responses
shaped like the real APIs (`tests/fixtures`). Covered: DOI/URL/date/page extraction, parsing of all
53 references, author extraction (group, Unicode, hyphenated initials, APA), title normalisation,
matching and confidence levels, provider conflicts, wrong/unregistered DOIs, concept-DOI version
search, GitHub releases, web pages (verified, dead, blocked, robots.txt), retries/Retry-After/circuit
breaker/cache/offline mode, RIS formatting, per-type tag rules, parse-back validation (also with the
independent `rispy` parser), resume after an outage, `--force`, duplicates, deterministic re-runs,
and that API keys never reach logs, caches or reports.

## 10. Notes on the cgload bibliography

* **Ref 28** cites `10.5281/zenodo.1134477`, the DOI Bioconda lists for the funannotate project
  (very likely the all-versions concept DOI), together with version-specific text "v1.8.1 ... 2020".
  The v1.8.1 release has its own Zenodo record (4054262). The tool will report this; decide which DOI
  you want to cite.
* **Refs 43 and 53** are your own Zenodo DOIs. If they are reserved but not yet published, DataCite
  does not know them and they will be reported as `UNMATCHED: DOI not registered`. Publish the
  records before submission.
* The workplan's special-attention lists are slightly off: ref 27 is a journal article
  (InterProScan 5); the Zenodo/software DOIs are refs 7 (Bioconductor), 15, 28, 43 and 53; and refs
  7, 34 and 51 are also non-article resources. The tool classifies every reference from its own text,
  not from those lists.
* Refs 39 and 40 (Claude, ChatGPT) are cited as software. "Used 20 Aug to 1 Dec 2026" becomes access
  date 2026/12/01 plus a note with the full phrase. chatgpt.com usually refuses automated requests,
  so expect `FALLBACK` there; the record is then exactly your citation.

## 11. What changed from the previous bot

The earlier `cgload_ris_bot.py` accepted the first DOI record without checking it against the
citation; wrote authors as "Family Given" without a comma (reference managers then swap first and
last names); took the year from the DOI *registration* date; typed every non-article as `GEN`; used
the GitHub repository creation date as the software date; put the whole citation into `TI` and the
access year into `PY` for fallbacks; had no retries, rate limiting, caching, resume, duplicate
detection, Europe PMC, CSV input, configuration or tests; and labelled every retrieved record
`API_MATCH` regardless of fit. All of these are addressed here.

## 12. Limitations

* Parsing is tuned for Vancouver/NLM-style references; other styles work for DOIs, URLs and most
  fields, but check `--parse-only` output first.
* Web-page metadata depends on the site; pages that block bots fall back to the citation text.
* OpenAlex and Europe PMC are cross-checks: their disagreements with Crossref are reported, and only
  title/first-author disagreements lower the confidence.
* A Streamlit interface was not built; the workplan makes it optional after the CLI.
