"""Whole-program runs through the command-line entry point, with the fake transport."""
import json

import pytest
import requests

from ris_downloader import cli
from ris_downloader.http import HttpClient
from conftest import FakeTransport, fixture_json, fixture_text, not_found, ok

REFS = """References
1. O'Leary NA, Wright MW, Brister JR, et al. Reference sequence (RefSeq) database at NCBI: current status, taxonomic expansion, and functional annotation. Nucleic Acids Res. 2016;44:D733–45. https://doi.org/10.1093/nar/gkv1189.
2. Pallets. Flask. Version 3.1. https://flask.palletsprojects.com. Accessed 25 Nov 2026.
3. Upadhyay A, Tripathy S, Panda A. cgload 0.7.0. Zenodo. 2026. https://doi.org/10.5281/zenodo.24683469.
4. O'Leary NA, Wright MW, Brister JR, et al. Reference sequence (RefSeq) database at NCBI: current status, taxonomic expansion, and functional annotation. Nucleic Acids Res. 2016;44:D733–45. https://doi.org/10.1093/nar/gkv1189.
"""


ORIG_INIT = HttpClient.__init__


def use_transport(monkeypatch, transport):
    """Make every HttpClient the CLI creates talk to ``transport`` and never sleep."""
    original_session = requests.Session

    def init(self, settings, cache, user_agent, **kw):
        session = original_session()
        session.mount("https://", transport)
        session.mount("http://", transport)
        kw["session"], kw["sleep"] = session, (lambda _s: None)
        ORIG_INIT(self, dict(settings, min_interval_seconds={"default": 0.0}), cache, user_agent, **kw)

    monkeypatch.setattr(HttpClient, "__init__", init)


def network_routes() -> FakeTransport:
    transport = FakeTransport()
    transport.add(r"api\.crossref\.org/works/10\.1093/nar/gkv1189", ok(fixture_json("crossref_gkv1189.json")))
    transport.add(r"europepmc.*gkv1189", ok(fixture_json("europepmc_gkv1189.json")))
    transport.add(r"api\.openalex\.org/works/doi:10\.1093/nar/gkv1189", ok(fixture_json("openalex_gkv1189.json")))
    transport.add(r"api\.datacite\.org/dois/10\.5281/zenodo\.24683469", not_found(fixture_json("datacite_not_found.json")))
    transport.add(r"api\.crossref\.org/works/10\.5281", not_found())
    transport.add(r"/robots\.txt", not_found())
    transport.add(r"flask\.palletsprojects\.com", ok(fixture_text("flask.html")))
    return transport


@pytest.fixture
def fake_network(monkeypatch):
    transport = network_routes()
    use_transport(monkeypatch, transport)
    return transport


def run(tmp_path, *extra):
    inp = tmp_path / "refs.txt"
    if not inp.exists():
        inp.write_text(REFS, encoding="utf-8")
    out = tmp_path / "out"
    code = cli.main(["--input", str(inp), "--output", str(out), "--config", str(tmp_path / "cfg.yaml"), *extra])
    return code, out


@pytest.fixture(autouse=True)
def config(tmp_path):
    (tmp_path / "cfg.yaml").write_text("contact_email: test@example.org\n", encoding="utf-8")


def snapshot(out):
    return {p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*"))
            if p.is_file() and "logs" not in p.parts and "cache" not in p.parts}


def test_full_run_outputs(tmp_path, fake_network):
    code, out = run(tmp_path)
    assert code == 0
    ris = sorted(p.name for p in (out / "RIS").iterdir())
    assert ris == ["001_reference.ris", "002_reference.ris", "003_reference.ris", "004_reference.ris"]
    for name in ("retrieval_report.csv", "metadata_conflicts.csv", "unmatched_references.csv", "manual_review.txt",
                 "summary.json"):
        assert (out / "reports" / name).is_file()
    assert (out / "raw_metadata" / "001_metadata.json").is_file() and (out / "logs" / "retrieval.log").is_file()
    summary = json.loads((out / "reports" / "summary.json").read_text(encoding="utf-8"))
    assert summary["verification_status"] == {"VERIFIED": 3, "NEEDS_REVIEW": 0, "FALLBACK": 0, "UNMATCHED": 1}
    combined = (out / "all_references.ris").read_text(encoding="utf-8")
    assert combined.count("TY  - ") == 4
    review = (out / "reports" / "manual_review.txt").read_text(encoding="utf-8")
    assert "[3] Upadhyay A" in review and "not registered" in review
    assert "duplicate of reference(s): 4" in review or "duplicate" in (out / "reports" / "retrieval_report.csv").read_text("utf-8-sig")
    unmatched = (out / "reports" / "unmatched_references.csv").read_text(encoding="utf-8-sig")
    assert "zenodo.24683469" in unmatched


def test_rerun_is_deterministic_and_uses_cache(tmp_path, fake_network):
    _, out = run(tmp_path)
    first = snapshot(out)
    calls = len(fake_network.calls)
    _, out = run(tmp_path)
    assert snapshot(out) == first
    assert len(fake_network.calls) == calls          # everything answered from the cache


def test_resume_skips_completed_and_force_refetches(tmp_path, fake_network):
    run(tmp_path)
    calls = len(fake_network.calls)
    code, out = run(tmp_path, "--resume")
    assert code == 0 and len(fake_network.calls) == calls
    run(tmp_path, "--force")
    assert len(fake_network.calls) > calls


def test_resume_retries_references_that_hit_outages(tmp_path, monkeypatch):
    use_transport(monkeypatch, FakeTransport())                 # first run: every provider unreachable
    _, out = run(tmp_path, "--only", "1")
    state = json.loads((out / "raw_metadata" / "001_metadata.json").read_text(encoding="utf-8"))
    assert state["complete"] is False and state["outcome"]["status"] == "FALLBACK"
    use_transport(monkeypatch, network_routes())               # network back: --resume retries it
    run(tmp_path, "--only", "1", "--resume")
    state = json.loads((out / "raw_metadata" / "001_metadata.json").read_text(encoding="utf-8"))
    assert state["complete"] is True and state["outcome"]["status"] == "VERIFIED"


def test_parse_only_needs_no_network(tmp_path, capsys):
    code, out = run(tmp_path, "--parse-only")
    assert code == 0 and (out / "reports" / "parsed_references.csv").is_file()
    assert "journal-article" in capsys.readouterr().out


def test_input_errors_exit_with_code_2(tmp_path, capsys):
    code = cli.main(["--input", str(tmp_path / "missing.txt"), "--output", str(tmp_path / "o"),
                     "--config", str(tmp_path / "cfg.yaml")])
    assert code == 2 and "not found" in capsys.readouterr().err


def test_only_option(tmp_path, fake_network):
    _, out = run(tmp_path, "--only", "2-3")
    assert sorted(p.name for p in (out / "RIS").iterdir()) == ["002_reference.ris", "003_reference.ris"]


def test_secrets_never_reach_outputs(tmp_path, monkeypatch):
    use_transport(monkeypatch, FakeTransport())                 # all requests fail -> exception texts logged
    (tmp_path / "cfg.yaml").write_text("contact_email: me@example.org\nproviders:\n  openalex_api_key: SECRETKEY123\n",
                                       encoding="utf-8")
    _, out = run(tmp_path)
    for path in out.rglob("*"):
        if path.is_file():
            assert b"SECRETKEY123" not in path.read_bytes(), path


def test_duplicates_are_flagged(tmp_path, fake_network):
    _, out = run(tmp_path)
    import csv
    rows = {r["reference_number"]: r for r in csv.DictReader((out / "reports" / "retrieval_report.csv")
                                                            .open(encoding="utf-8-sig"))}
    assert rows["1"]["duplicate_of"] == "4" and rows["4"]["duplicate_of"] == "1" and rows["2"]["duplicate_of"] == ""


def test_bom_and_lf_options(tmp_path, fake_network):
    (tmp_path / "cfg.yaml").write_text("ris:\n  utf8_bom: true\n  line_ending: lf\n", encoding="utf-8")
    _, out = run(tmp_path, "--only", "2")
    data = (out / "RIS" / "002_reference.ris").read_bytes()
    assert data.startswith(b"\xef\xbb\xbfTY  - COMP\n") and b"\r\n" not in data


def test_positional_input_and_default_output_folder(tmp_path, monkeypatch, fake_network):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "my_refs.txt").write_text(REFS, encoding="utf-8")
    code = cli.main(["my_refs.txt", "--config", "cfg.yaml", "--only", "2", "--quiet"])
    assert code == 0 and (tmp_path / "my_refs_ris" / "RIS" / "002_reference.ris").is_file()


def test_missing_input_prints_help(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == 2 and "no reference list given" in capsys.readouterr().err


def test_stdin_input(tmp_path, monkeypatch, capsys):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(REFS))
    code = cli.main(["-", "-o", str(tmp_path / "o"), "--config", str(tmp_path / "cfg.yaml"), "--parse-only"])
    assert code == 0 and "Parsed 4 references" in capsys.readouterr().out


def test_init_config_writes_template_once(tmp_path, capsys):
    target = tmp_path / "conf" / "config.yaml"
    assert cli.main(["--init-config", str(target)]) == 0
    from ris_downloader.config import load_config
    cfg, path = load_config(str(target))
    assert path == target and cfg["ris"]["line_ending"] == "crlf"
    assert cli.main(["--init-config", str(target)]) == 2          # never overwrites
    assert "already exists" in capsys.readouterr().err


def test_template_has_no_unknown_keys(tmp_path, caplog):
    from ris_downloader.config import TEMPLATE, load_config
    with caplog.at_level("WARNING"):
        load_config(str(TEMPLATE))
    assert "Unknown configuration key" not in caplog.text


def test_bad_only_spec_is_an_input_error(tmp_path, capsys):
    code, _ = run(tmp_path, "--only", "3-x", "--parse-only")
    assert code == 2 and "--only" in capsys.readouterr().err
