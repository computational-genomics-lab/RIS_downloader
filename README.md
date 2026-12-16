# ris-downloader

Turn a reference list into RIS records you can trust, ready for import into Zotero, Mendeley or
EndNote.

Paste or save your references as plain text (or CSV). For each one, ris-downloader looks the work up in
Crossref, DataCite, OpenAlex, Europe PMC, GitHub or the cited web page. It checks that the
record it finds really is the work you cited, then writes RIS records along with a report of what
was verified and what still needs a human eye.

```bash
ris-downloader my_references.txt --email you@example.org
```

```
ris-downloader 1.1.0: 5 references from my_references.txt, sources: crossref, datacite, europepmc, github, openalex, website
Writing to my_references_ris/   (Ctrl-C stops safely; continue later with --resume)

[1/5] #1    VERIFIED     HIGH_CONFIDENCE  JOUR  Crossref                           Reference sequence (RefSeq) database at NCBI: curr
[2/5] #2    VERIFIED     GOOD_MATCH       JOUR  Crossref                           Near-optimal probabilistic RNA-seq quantification
[3/5] #3    VERIFIED     GOOD_MATCH       COMP  GitHub + citation                  gffutils: GFF and GTF file manipulation and interc
...
Import into your reference manager:  my_references_ris/all_references.ris
What to check by hand:               my_references_ris/reports/manual_review.txt
```

> Every reference gets a RIS record, but having a record does **not** mean it was verified. Only
> `VERIFIED` records were confirmed against a registry, a repository or the live page. Anything
> else carries an `N1` "NOT VERIFIED" note and is listed in `reports/manual_review.txt`.

---

## 1. Install

You need Python 3.10 or newer. Retrieval needs internet access.

```bash
git clone https://github.com/computational-genomics-lab/RIS_downloader.git
cd RIS_downloader
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\Activate.ps1
pip install .
```

This installs the `ris-downloader` command. To run it without installing, use
`pip install -r requirements.txt` and then `python main.py ...` from the checkout. The options are
the same.

## 2. Quick start

```bash
# 1. See how your list is read (no network needed)
ris-downloader my_references.txt --parse-only

# 2. Retrieve and verify
ris-downloader my_references.txt --email you@example.org

# 3. Import my_references_ris/all_references.ris into your reference manager,
#    then open my_references_ris/reports/manual_review.txt
```

You can try it on `examples/references.txt`. Recommended extras, all free:

| What | Why | How |
|---|---|---|
| your e-mail | puts you in Crossref's *polite pool*, which is faster and more reliable | `--email`, `contact_email` in the config, or `RIS_DOWNLOADER_EMAIL` |
| OpenAlex API key | OpenAlex requires a key (since Feb 2026); without one, OpenAlex is skipped | <https://openalex.org/settings/api>, then `OPENALEX_API_KEY` or `providers.openalex_api_key` |
| GitHub token | raises GitHub's limit from 60 to 5000 requests/hour; only matters for lists with many GitHub links | `GITHUB_TOKEN` or `providers.github_token` |

To avoid repeating options, run `ris-downloader --init-config` once. It writes a commented
`config.yaml` for you to edit (see section 6).

## 3. Input

* **Plain text (.txt).** Use one reference per number: `1. ...`, `1) ...` or `[1] ...`. Wrapped lines
  are joined, and a heading such as "References" is ignored. If the list has no numbers, each
  non-empty line counts as one reference, numbered from 1.
* **CSV / TSV.** Give a column named `number` (or `no`, `id`, `ref`) and one named `reference` (or
  `citation`, `text`). Without headers, the columns are read as `number,reference`, or the file is
  read as a single reference column.
* **Standard input.** Pass `-` as the file name, for example `pbpaste | ris-downloader - -o out`.
* The original numbering is kept everywhere: `012_reference.ris` is reference 12. Duplicate numbers
  stop the run, and gaps are reported. Your input file is never modified.
* BibTeX/RIS input is not supported. If you already have RIS, you do not need this tool.

**Citation styles.** The parser is tuned for Vancouver/NLM styles, both `Journal. 2016;44:D733–45.`
and `Journal 2016;44:D733–45.`. It also handles software, datasets, web pages, book chapters,
reports and preprints. Other styles (APA, Harvard, ...) still work through their DOIs and URLs,
and through title search for the rest. Run `--parse-only` first and check
`reports/parsed_references.csv`.

## 4. Output

By default, results go to `<input name>_ris/` in the current folder. Use `-o DIR` to choose another.

```
my_references_ris/
  all_references.ris            every record in one file  <- import this
  RIS/001_reference.ris ...     one record per reference, numbered as cited
  reports/
    manual_review.txt           START HERE: what to check, grouped by severity
    retrieval_report.csv        one row per reference (status, source, method, discrepancies, ...)
    metadata_conflicts.csv      every difference: citation vs record, and source vs source
    unmatched_references.csv    FALLBACK and UNMATCHED references
    summary.json                counts by status, confidence, type, source
  raw_metadata/NNN_metadata.json  full audit per reference (also the --resume state)
  logs/retrieval.log            every HTTP request (API keys and e-mail redacted)
  cache/                        cached API responses (delete it, or use --force, to start fresh)
```

### Verification status

| Status | Meaning | RIS built from |
|---|---|---|
| `VERIFIED` | Identity confirmed (confidence HIGH or GOOD) | the retrieved record |
| `NEEDS_REVIEW` | A candidate was found, but the match is doubtful | the candidate, with an `N1` "NOT VERIFIED" note |
| `FALLBACK` | Nothing could be checked (source down, page refused bots, no source for this type) | your citation text, with an `N1` note |
| `UNMATCHED` | Evidence of a problem: DOI not registered, dead link, DOI points to a different work, or only dissimilar records found | your citation text, with an `N1` note |

### Match confidence

* `HIGH_CONFIDENCE`: the DOI matches, the title strongly matches, the authors agree, and no major
  detail differs.
* `GOOD_MATCH`: identity is confirmed, but not through a DOI (instead through title, first author
  and year from a search, or the cited repository or web page). Also used when a detail differs
  from your citation.
* `REVIEW_REQUIRED`: plausible but not confirmed. Causes include a partial title match, doubts
  about authors or year, sources that disagree on the title or first author, or a matched record
  with a different DOI than the one you cited.
* `UNMATCHED`: no candidate is plausibly the cited work.

A record can be `VERIFIED` and still appear in `manual_review.txt`. That happens when your citation
differs from the registry in a major way (volume, first page, year, version). In that case the RIS
is right and your **manuscript's** citation text is what needs fixing. The tool reports these
differences. It never silently changes your list.

## 5. Command-line options

```
ris-downloader INPUT [options]

input and output
  INPUT               reference list: .txt, .csv or .tsv ('-' reads standard input)
  -o, --output DIR    output folder (default: <input name>_ris)
  -c, --config FILE   YAML configuration file
  --init-config [FILE]  write a commented configuration template and exit

lookup
  -e, --email ADDRESS your contact e-mail for Crossref / OpenAlex (recommended)
  --provider NAME     use only this source; repeatable:
                      crossref, datacite, openalex, europepmc, github, website
  --no-web            do not fetch ordinary web pages (APIs, including GitHub, are still used)
  --no-crosscheck     skip the second-opinion lookups in OpenAlex / Europe PMC
  --offline           use cached responses only (rebuild RIS and reports without network)

run control
  --parse-only        parse the list and show the extracted fields; no network
  --only LIST         process only some references, e.g. --only 12,15,40-45
  --resume            skip references finished earlier; retry those that hit outages
  --force             ignore cached responses and earlier results; query everything again
  -v, --verbose       log every request to the console
  -q, --quiet         print only warnings and the final summary
  -V, --version
```

A plain re-run re-evaluates every reference but answers from the cache. It is fast and produces
byte-identical RIS files and reports. Exit codes: 0 done, 2 input/config error, 3 a RIS file
failed validation, 130 interrupted (progress is saved, so use `--resume`).

## 6. Configuration

Every setting has a sensible default, so a config file is optional. To create one:

```bash
ris-downloader --init-config             # writes ./config.yaml
ris-downloader --init-config ~/.config/ris-downloader/config.yaml   # for all your projects
```

The tool looks for a config file in this order: `--config FILE`, then `$RIS_DOWNLOADER_CONFIG`,
then `./config.yaml`, then the user config folder (`~/.config/ris-downloader/config.yaml`, or
`%APPDATA%\ris-downloader\config.yaml` on Windows). Command-line options override the file.

The settings you are most likely to change are `contact_email`, `providers.openalex_api_key`,
`providers.enabled`, `crosscheck`, the `http.min_interval_seconds` pacing table, the `matching`
thresholds, and the `ris` block (`utf8_bom`, `line_ending`, `include_abstracts`,
`provenance_note`, `combined_file`).

`config.yaml` can hold API keys, and it is in `.gitignore`. Keep it out of public repositories.

## 7. How a reference is resolved

| Reference has... | Order |
|---|---|
| a DOI | DataCite first for DataCite prefixes (Zenodo 10.5281, Bioconductor 10.18129, figshare, Dryad, ...), otherwise Crossref first. If the first registry says "not found", the other one is tried. The same DOI is then cross-checked in Europe PMC (life-science articles) and OpenAlex (articles, chapters, books). If the DOI does not resolve to the cited work, a title search looks for the right record. |
| a GitHub URL | The GitHub REST API supplies the repository, owner, releases/tags and CITATION.cff. Releases confirm the cited version and date the software by its **release**, never by repository creation. Files on GitHub (e.g. a specification) are read directly, and their heading and version are checked. |
| neither, article-like | Title search in Crossref (`query.bibliographic`), Europe PMC and OpenAlex, plus DataCite for software/data. A search hit is accepted only if title, first author and year agree. |
| a web URL | The page is fetched (robots.txt is respected, and no CAPTCHA or login is bypassed). Its citation_*, Dublin Core, Open Graph, JSON-LD, `<title>` and `<h1>` metadata are compared with the cited title. A 404/410 is reported as a dead link. |

Titles are matched with RapidFuzz after normalisation (case, accents, punctuation, `&`), with
extra rules:

* Titles with different numbers ("Ensembl 2025" vs "Ensembl 2024") never count as a strong match.
* Journal abbreviations are matched word by word ("Mol Biol Evol" = "Molecular Biology and
  Evolution").
* Author names are compared without regard to accents or apostrophes.
* "et al." lists are compared only as far as they go.
* An online-first year that differs from the print year is not treated as a discrepancy.

**Zenodo concept DOIs.** A Zenodo "all versions" DOI resolves to the *latest* release. If you cite
such a DOI together with a version, the tool searches the concept's versions for the cited one and
uses that version's metadata. It keeps the DOI you cited and reports the version-specific DOI, so
you can decide which one to cite.

**Merging rules.** Registry records are authoritative. Fields a registry record lacks are filled
from your citation, and each such field is listed in `field_sources` in the audit JSON. For GitHub
and web pages, the citation's own title, authors and dates are kept, because repository and page
metadata are not bibliographic descriptions. The source confirms that the resource exists and
supplies only what the citation lacks. Missing values are left empty, never guessed.

**Google Scholar is not used.** It has no public API, and scraping it breaks its terms of service.

## 8. Reliability and etiquette

* Every request has a timeout. Network errors, 429 and 5xx responses get up to 3 retries with
  exponential backoff and jitter. `Retry-After` is honoured, but a wait longer than 60 s counts as
  unavailable.
* Requests run one at a time, with a minimum interval per service set below the published rate
  limits.
* A circuit breaker skips a source for the rest of the run after 3 consecutive failures. The
  affected references are marked, and `--resume` retries them later.
* Responses are cached on disk (successes for 30 days, "not found" for 24 hours).
* State is saved after every reference, so Ctrl-C is safe.
* Every RIS file is parsed back and checked before the run finishes.

## 9. Importing and RIS conventions

Import `all_references.ris`, or the folder of single files. Records are UTF-8 with CRLF line
endings, as the RIS specification asks. If EndNote shows garbled accented names, set
`ris.utf8_bom: true` and re-run with `--offline`.

| Choice | Why |
|---|---|
| journal name in `T2`, abbreviation in `JO` | `JO` is the abbreviated title in the RIS spec and in Zotero; `T2` is the journal in Zotero, EndNote and Crossref's own RIS |
| abstract in `AB` only | `AB` and `N2` both map to the abstract, so writing both duplicates it |
| no `PB` on journal articles, no `VL`/`IS`/`PB` on web pages | Zotero has no such fields there |
| software/data version in `ET` | Zotero maps `ET` to the version field for COMP and DATA |
| `PY` + `DA` from the same source, access date in `Y2` | `DA` keeps the full date |
| editors: `A2` (chapters), `A3` (books) | as Zotero and EndNote expect |
| `CONF` for conference papers, `GEN` only as a last resort | Zotero imports `GEN` as a journal article |
| filenames `NNN_reference.ris` | stable across runs even if the retrieved metadata changes |

## 10. Development

```bash
pip install -e ".[dev]"
python -m pytest
```

The tests need no network. Every HTTP request goes to a fake transport that serves canned
responses shaped like the real APIs (`tests/fixtures`).

## 11. Limitations

* Parsing works best for Vancouver/NLM-style references. Check `--parse-only` output for other
  styles.
* Web-page metadata depends on the site, and pages that block bots fall back to the citation
  text.
* OpenAlex and Europe PMC are cross-checks. Their disagreements with Crossref are reported, and
  only title or first-author disagreements lower the confidence.

## 12. License

MIT. See [LICENSE](LICENSE).
