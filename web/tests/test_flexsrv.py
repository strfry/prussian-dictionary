"""Tests for the editor API (web/editor_api.py, served by web/flexsrv.py).

Under test is the edge the Lexonomy editor sees: the response shape
``{principal:[…], slots:[{slot, form, source}], tables:[…]}`` with
``source = override > rule``, and principal forms as plain overrides that feed
their group. Expected surfaces are generator output for real lexemes (as in
fst ``tests/test_generator.py``) — no twanksta, no NVH, no server needed: the
endpoint core ``generate_payload`` is the whole subject, the HTTP handler only
a transport skeleton around it. The generator needs only ``gen/paradigms.json``.
"""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WEB))

import editor_api
import engine
import flexsrv


def forms_by_slot(response) -> dict[str, str | None]:
    return {cell["slot"]: cell["form"] for cell in response["slots"]}


# ── Slot-Beschriftung: total, deutsch, Key-Fallback ──────────────────────────

@pytest.mark.parametrize("slot, label", [
    ("sg.nom", "Nom. Sg."), ("pl.dat", "Dat. Pl."),
    ("msc.sg.nom", "Masc. Nom. Sg."), ("neu.pl.acc", "Neut. Acc. Pl."),
    ("comp.msc.sg.nom", "Comparative Masc. Nom. Sg."),
    ("superl.neu.sg.dat", "Superlative Neut. Dat. Sg."),
    ("adv", "Adverb"), ("adv.comp", "Adverb (Comparative)"),
    ("adv.superl", "Adverb (Superlative)"),
    ("prs.sg1", "Present 1st Sg."), ("prt.sp3", "Past 3rd Sg./Pl."),
    ("subj.pl2", "Subjunctive 2nd Pl."), ("opt", "Optative 3rd Sg."),
    ("imprt.sg2", "Imperative 2nd Sg."),
    ("part.prs.act.msc.sg.nom", "Part. Pres. Active Masc. Nom. Sg."),
    ("part.prf.pss.fem.sg.acc", "Part. Perf. Passive Fem. Acc. Sg."),
])
def test_slot_label(slot, label):
    assert editor_api.slot_label(slot) == label


def test_slot_label_falls_back_to_the_key():
    assert editor_api.slot_label("sg.datx") == "sg.datx"
    assert editor_api.slot_label("quatsch") == "quatsch"


# ── /generate: die Response, die der Editor rendert ──────────────────────────

def test_noun_matches_the_generator():
    res = editor_api.generate_payload(
        {"headword": "Dēiws", "pos": "noun-masc", "paradigm": "36"})
    assert forms_by_slot(res) == {
        "sg.nom": "Dēiws", "sg.gen": "Dēiwas", "sg.dat": "Dēiwu", "sg.acc": "Dēiwan",
        "pl.nom": "Deiwāi", "pl.gen": "Dēiwan", "pl.dat": "Deiwammans",
        "pl.acc": "Dēiwans"}


def test_pos_carries_the_gender_and_is_split():
    res = editor_api.generate_payload(
        {"headword": "dumslē", "pos": "noun-neut", "paradigm": "53"})
    assert (res["pos"], res["gender"]) == ("noun", "neut")
    assert res["family"] == "noun"
    assert [(p["key"], p["form"]) for p in res["principal"]] == [
        ("obl", "dumslis"), ("pl", "dumslīmans")]


def test_explicit_gender_wins_over_the_pos():
    res = editor_api.generate_payload(
        {"headword": "Dēiws", "pos": "noun", "gender": "masc", "paradigm": "36"})
    assert res["gender"] == "masc"


def test_adjective_keeps_all_degrees():
    res = editor_api.generate_payload(
        {"headword": "wilnis", "pos": "adj", "paradigm": "27"})
    got = forms_by_slot(res)
    assert got["msc.sg.nom"] == "wilnis"
    assert got["fem.pl.dat"] == "wilnjamans"
    assert got["adv"] == "wilnjai"
    assert got["comp.msc.sg.nom"] == "wilnjaisis"
    assert got["superl.msc.sg.nom"] == "ukawilnjaisis"


def test_verb_table_and_participles():
    res = editor_api.generate_payload(
        {"headword": "treptun", "pos": "verb", "paradigm": "85"})
    got = forms_by_slot(res)
    assert got["prs.sp3"] == "treppa"                             # present
    assert got["prt.pl1"] == "treppimai"                          # past
    assert got["subj.sp3"] == "treplai"                           # subjunctive
    assert got["opt"] == "trepsei"                                # optative
    assert got["imprt.pl2"] == "treppaiti"                        # imperative
    assert got["part.prs.act.msc.sg.nom"] == "trepānts"
    assert got["part.prf.act.msc.sg.nom"] == "treppuns"
    assert got["part.prf.pss.msc.sg.nom"] == "trepts"


def test_reflexive_headword_generates_like_the_bare_verb():
    # "laikātun si": the particle is not part of the form — the same rule forms as
    # "laikātun"; "si" comes along only as a display field.
    refl = editor_api.generate_payload(
        {"headword": "laikātun si", "pos": "verb", "paradigm": "142"})
    plain = editor_api.generate_payload(
        {"headword": "laikātun", "pos": "verb", "paradigm": "142"})
    assert forms_by_slot(refl) == forms_by_slot(plain)
    assert forms_by_slot(refl)["prs.sp3"]
    assert (refl["particle"], plain["particle"]) == ("si", None)
    fixed = editor_api.generate_payload(
        {"headword": "laikātun si", "pos": "verb", "paradigm": "142",
         "overrides": {"prs.sp3": "lāika"}})
    assert forms_by_slot(fixed)["prs.pl1"] == "lāikimai"


def test_stems_are_retired():
    with pytest.raises(editor_api.ApiError, match="retired"):
        editor_api.generate_payload(
            {"headword": "Patals", "pos": "noun-masc", "paradigm": "32",
             "stems": {"obl": "Patall"}})


def test_listed_principal_form_feeds_its_group():
    res = editor_api.generate_payload(
        {"headword": "Patals", "pos": "noun-masc", "paradigm": "32",
         "overrides": {"sg.gen": "Patallas"}})
    cells = {c["slot"]: c for c in res["slots"]}
    assert (cells["sg.gen"]["form"], cells["sg.gen"]["source"]) == ("Patallas", "override")
    assert (cells["sg.dat"]["form"], cells["sg.dat"]["source"]) == ("Patallu", "rule")
    assert cells["sg.dat"]["from"] == "obl"


def test_principal_metadata_reports_rule_and_listed_form():
    plain = editor_api.generate_payload(
        {"headword": "Patals", "pos": "noun-masc", "paradigm": "32"})
    obl = next(p for p in plain["principal"] if p["key"] == "obl")
    assert (obl["slot"], obl["label"]) == ("sg.gen", "Genitive singular")
    assert (obl["form"], obl["rule"], obl["source"]) == ("Patalas", "Patalas", "rule")

    fixed = editor_api.generate_payload(
        {"headword": "Patals", "pos": "noun-masc", "paradigm": "32",
         "overrides": {"sg.gen": "Patallas"}})
    obl = next(p for p in fixed["principal"] if p["key"] == "obl")
    assert (obl["form"], obl["rule"], obl["source"]) == ("Patallas", "Patalas", "override")


def test_verb_principal_forms_come_from_the_generator_declaration():
    res = editor_api.generate_payload(
        {"headword": "treptun", "pos": "verb", "paradigm": "85"})
    declared = {p.key: p for p in editor_api.gen.principal("verb")}
    assert [p["key"] for p in res["principal"]] == list(declared)
    assert all(p["label"] == declared[p["key"]].label and p["form"]
               for p in res["principal"])


def test_dependent_override_equal_to_the_rule_is_redundant():
    """ruleForms already follow a listed principal form, so the editor can flag an
    override equal to them as removable."""
    res = editor_api.generate_payload(
        {"headword": "Patals", "pos": "noun-masc", "paradigm": "32",
         "overrides": {"sg.gen": "Patallas", "sg.dat": "Patallu"}})
    cell = next(c for c in res["slots"] if c["slot"] == "sg.dat")
    assert cell["ruleForms"] == ["Patallu"] and cell["form"] == "Patallu"


def test_slots_come_back_in_canonical_order_with_groups():
    res = editor_api.generate_payload(
        {"headword": "treptun", "pos": "verb", "paradigm": "85"})
    slots = [cell["slot"] for cell in res["slots"]]
    assert slots[0].startswith("prs.") and slots[-1].startswith("part.")
    assert len(set(slots)) == len(slots)
    assert {c["group"] for c in res["slots"]} >= {
        "Present", "Subjunctive", "Participle"}
    assert all(c["from"] for c in res["slots"])    # every cell knows its source


# ── Tabellenlayout (wie wirdeins.twanksta.org) ───────────────────────────────

def test_noun_table_is_one_case_by_number_matrix():
    res = editor_api.generate_payload(
        {"headword": "Dēiws", "pos": "noun-masc", "paradigm": "36"})
    tables = res["tables"]
    assert len(tables) == 1 and tables[0]["title"] is None
    block = tables[0]["blocks"][0]
    assert tables[0]["blocks"][0]["title"] is None   # Nomen: kein Genus-Block
    assert block["columns"] == ["Singular", "Plural"]
    assert block["rows"] == ["Nominative", "Genitive", "Dative", "Accusative"]
    assert block["cells"][0][0]["slot"] == "sg.nom"
    assert block["cells"][0][0]["form"] == "Dēiws"
    assert block["cells"][3][1]["slot"] == "pl.acc"


def test_adjective_has_three_gender_blocks_plus_degrees_and_adverb():
    res = editor_api.generate_payload(
        {"headword": "wilnis", "pos": "adj", "paradigm": "27"})
    tables = res["tables"]
    assert [t["title"] for t in tables] == [
        None, "Comparison", "Comparative", "Superlative", "Adverb"]
    assert [b["title"] for b in tables[0]["blocks"]] == [
        "Masculine", "Feminine", "Neuter"]
    assert tables[1]["blocks"][0]["columns"] == ["Positive", "Comparative", "Superlative"]
    pos, comp, sup = tables[1]["blocks"][0]["cells"][0]
    assert (pos["form"], comp["form"], sup["form"]) == (
        "wilnis", "wilnjaisis", "ukawilnjaisis")
    # Steigerung als vollständige Deklination (3 Genera), wie der Positiv.
    for table, slot_head, msc_form in (
            (tables[2], "comp", "wilnjaisis"),
            (tables[3], "superl", "ukawilnjaisis")):
        assert [b["title"] for b in table["blocks"]] == [
            "Masculine", "Feminine", "Neuter"]
        cell = table["blocks"][0]["cells"][0][0]
        assert cell["slot"] == f"{slot_head}.msc.sg.nom" and cell["form"] == msc_form
    assert tables[4]["blocks"][0]["columns"] == ["Positive", "Comparative", "Superlative"]
    assert [c["form"] for c in tables[4]["blocks"][0]["cells"][0]] == [
        "wilnjai", "wilnjais", "ukawilnjais"]


def test_verb_lays_out_moods_and_participles():
    res = editor_api.generate_payload(
        {"headword": "treptun", "pos": "verb", "paradigm": "85"})
    titles = [t["title"] for t in res["tables"]]
    assert titles[:4] == ["Indicative", "Subjunctive", "Optative", "Imperative"]
    assert titles[4:] == ["Present participle active", "Past participle active",
                          "Past participle passive"]
    indicative = res["tables"][0]["blocks"][0]
    assert indicative["columns"] == ["Present", "Past"]
    assert indicative["rows"][0] == "1st Sg."
    assert indicative["cells"][0][0]["slot"] == "prs.sg1"
    part = res["tables"][4]["blocks"]
    assert [b["title"] for b in part] == ["Masculine", "Feminine", "Neuter"]
    assert part[0]["cells"][0][0]["slot"] == "part.prs.act.msc.sg.nom"


def test_override_shows_up_in_the_table_cell():
    res = editor_api.generate_payload(
        {"headword": "Dēiws", "pos": "noun-masc", "paradigm": "36",
         "overrides": {"sg.dat": "deiwu"}})
    cell = res["tables"][0]["blocks"][0]["cells"][2][0]
    assert cell["slot"] == "sg.dat"
    assert (cell["form"], cell["source"], cell["ruleForms"]) == (
        "deiwu", "override", ["Dēiwu"])


def test_empty_cell_stays_in_the_table(monkeypatch):
    """A gap of the grammar is an editable cell, not a missing one.

    The gap is forced here (the service only has to pass it through).
    """
    real = editor_api.gen.generate

    def holed(*args, **kwargs):
        out = dict(real(*args, **kwargs))
        out["pl.acc"] = ()
        return out

    monkeypatch.setattr(editor_api.gen, "generate", holed)
    res = editor_api.generate_payload(
        {"headword": "Dēiws", "pos": "noun-masc", "paradigm": "36"})
    gaps = [c for c in res["slots"] if c["form"] is None]
    assert [c["slot"] for c in gaps] == ["pl.acc"]
    assert gaps[0]["source"] == "none" and gaps[0]["ruleForms"] == []


# ── Overrides: die Editor-Rückrichtung ───────────────────────────────────────

def test_override_wins_over_the_rule():
    res = editor_api.generate_payload(
        {"headword": "Dēiws", "pos": "noun-masc", "paradigm": "36",
         "overrides": {"sg.dat": "deiwu"}})
    cell = next(c for c in res["slots"] if c["slot"] == "sg.dat")
    assert cell["source"] == "override" and cell["form"] == "deiwu"
    assert cell["ruleForms"] == ["Dēiwu"]         # die Regel bleibt sichtbar


def test_override_fills_an_empty_cell():
    res = editor_api.generate_payload(
        {"headword": "treptun", "pos": "verb", "paradigm": "85",
         "overrides": {"part.prs.act.fem.sg.acc": "trepantījau"}})
    cell = next(c for c in res["slots"]
                if c["slot"] == "part.prs.act.fem.sg.acc")
    assert cell["source"] == "override"
    assert cell["form"] == "trepantījau"


def test_override_outside_the_vocabulary_is_kept():
    """Ein Override mit erfundenem Slot darf dem Editor nicht verlorengehen."""
    res = editor_api.generate_payload(
        {"headword": "Dēiws", "pos": "noun-masc", "paradigm": "36",
         "overrides": {"sg.datx": "X"}})
    cell = next(c for c in res["slots"] if c["slot"] == "sg.datx")
    assert cell["source"] == "override" and cell["form"] == "X"
    assert cell["from"] is None


def test_empty_override_values_are_dropped():
    res = editor_api.generate_payload(
        {"headword": "Dēiws", "pos": "noun-masc", "paradigm": "36",
         "overrides": {"sg.dat": "  ", "sg.gen": "dēiwas"}})
    cells = {c["slot"]: c["source"] for c in res["slots"]}
    assert cells["sg.dat"] == "rule" and cells["sg.gen"] == "override"


# ── Wortarten: invariable Klassen und pron/num über adj ──────────────────────

def test_invariable_pos_cover_the_analyzer_vocabulary():
    invariable = {pos for pos, family in editor_api.POS_FAMILY.items()
                  if family is None} | {"pron", "num"}
    assert invariable == set(engine.build_analyzer.INVARIABLE_TAG)


@pytest.mark.parametrize("pos, tag", [("adv", "+Adv"), ("sconj", "+CS"),
                                      ("noun", "indeclinable noun")])
def test_invariable_entry_is_a_note_not_an_error(pos, tag):
    res = editor_api.generate_payload(
        {"headword": "kōnkretai", "pos": pos, "overrides": {"adv": "x"}})
    assert res["tables"] == [] and res["pos"] == pos and tag in res["note"]
    assert [c["source"] for c in res["slots"]] == ["override"]


def test_pronoun_with_paradigm_inflects_like_an_adjective():
    res = editor_api.generate_payload(
        {"headword": "eraīns", "pos": "pron", "paradigm": "21"})
    assert res["pos"] == "pron" and res["tables"]
    assert forms_by_slot(res)["msc.sg.nom"] == "eraīns"


def test_paradigms_of_a_numeral_are_the_adjective_ones():
    keys = {p["paradigm"] for p in editor_api.paradigms_payload("num")}
    assert keys == set(editor_api.gen.paradigms("adj"))


def test_paradigms_reject_an_invariable_pos():
    with pytest.raises(editor_api.ApiError, match="invariable"):
        editor_api.paradigms_payload("adv")


# ── Fehler: die Meldung landet in der UI ─────────────────────────────────────

def test_unknown_paradigm_is_a_note_not_an_error():
    res = editor_api.generate_payload(
        {"headword": "quatsch", "pos": "noun", "paradigm": "99"})
    assert res["slots"] == [] and res["family"] is None
    assert "99" in res["note"]


def test_unknown_paradigm_still_echoes_the_overrides():
    res = editor_api.generate_payload(
        {"headword": "quatsch", "pos": "noun", "paradigm": "99",
         "overrides": {"sg.nom": "quatsch"}})
    assert [c["source"] for c in res["slots"]] == ["override"]
    assert res["unknownParadigm"] is True


def test_unknown_paradigm_lays_the_overrides_out_as_tables():
    res = editor_api.generate_payload(
        {"headword": "bilītun", "pos": "verb", "paradigm": "134a",
         "overrides": {"prs.sg1": "bilā", "zz.bogus": "x"}})
    laid_out = {cell["slot"]: cell for table in res["tables"]
                for block in table["blocks"] for row in block["cells"]
                for cell in row if cell}
    assert laid_out["prs.sg1"]["form"] == "bilā"
    assert laid_out["prs.sg1"]["source"] == "override"
    assert "zz.bogus" not in laid_out          # stray slot: flat list in the editor
    assert "zz.bogus" in {c["slot"] for c in res["slots"]}


@pytest.mark.parametrize("pos, slot", [("verb", "prs.sp3"), ("noun", "pl.gen"),
                                       ("adj", "fem.sg.dat")])
def test_unknown_paradigm_without_overrides_offers_the_full_grid(pos, slot):
    """Kein Override, kein Generator: trotzdem jede Zelle von Hand befüllbar."""
    res = editor_api.generate_payload(
        {"headword": "quatsch", "pos": pos, "paradigm": "999z"})
    laid_out = {cell["slot"]: cell for table in res["tables"]
                for block in table["blocks"] for row in block["cells"]
                for cell in row if cell}
    assert laid_out[slot]["source"] == "none" and laid_out[slot]["form"] is None
    assert set(laid_out) == editor_api.family_slots(pos)


@pytest.mark.parametrize("request_, needle", [
    ({"pos": "noun", "paradigm": "53"}, "headword"),
    ({"headword": "kails", "pos": "adj"}, "paradigm"),
    ({"headword": "dumslē", "pos": "quatsch-masc", "paradigm": "53"}, "POS"),
    ({"headword": "dumslē", "pos": "noun", "paradigm": "53",
      "gender": "quatsch"}, "unknown gender"),
    ({"headword": "dumslē", "pos": "noun", "paradigm": "53",
      "overrides": []}, "overrides"),
    ({"headword": "dumslē", "pos": "noun", "paradigm": "53",
      "stems": {"obl": "x"}}, "retired"),
])
def test_bad_request_raises_api_error(request_, needle):
    with pytest.raises(editor_api.ApiError, match=needle):
        editor_api.generate_payload(request_)


# ── Vokabular-Endpunkte ──────────────────────────────────────────────────────

def test_paradigms_list_matches_the_generator():
    listed = editor_api.paradigms_payload("noun")
    keys = {(p["pos"], p["paradigm"]) for p in listed}
    assert keys == {("noun", p) for p in editor_api.gen.paradigms("noun")}
    assert all(p["slots"] and p["family"] == "noun" for p in listed)
    assert all(s["from"] for p in listed for s in p["slots"])
    assert any(p["principal"] for p in listed)


def test_paradigms_reject_a_foreign_pos():
    with pytest.raises(editor_api.ApiError, match="unknown"):
        editor_api.paradigms_payload("conj")


def test_health_reports_an_unusable_table(monkeypatch):
    def broken(pos):
        raise FileNotFoundError("gen/paradigms.json is missing")
    monkeypatch.setattr(editor_api.gen, "paradigms", broken)
    health = editor_api.health_payload()
    assert health["ok"] is False and "paradigms.json" in health["error"]


# ── HTTP-Transportschicht (echter Socket, CORS inklusive) ────────────────────

@pytest.fixture(scope="module")
def server():
    httpd = flexsrv.serve("127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def _get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=10) as response:
        assert response.headers["Access-Control-Allow-Origin"] == "*"
        return json.loads(response.read())


def test_health_over_http(server):
    health = _get(f"{server}/health")
    assert set(health) >= {"ok", "paradigms", "error"}


def test_paradigms_over_http(server):
    payload = _get(f"{server}/paradigms?pos=adj")
    assert payload["pos"] == "adj" and payload["paradigms"]


def test_slots_over_http(server):
    payload = _get(f"{server}/slots?pos=noun&paradigm=36")
    assert payload["slots"][0]["label"] == "Nom. Sg."
    assert payload["slots"][0]["from"] == "lemma"


def test_generate_over_http(server):
    body = json.dumps({"headword": "Dēiws", "pos": "noun-masc",
                       "paradigm": "36", "overrides": {"sg.dat": "deiwu"}}
                      ).encode("utf-8")
    request = urllib.request.Request(
        f"{server}/generate", data=body, method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.headers["Access-Control-Allow-Origin"] == "*"
        payload = json.loads(response.read())
    cell = next(c for c in payload["slots"] if c["slot"] == "sg.dat")
    assert (cell["form"], cell["source"]) == ("deiwu", "override")


def test_preflight_is_answered(server):
    request = urllib.request.Request(f"{server}/generate", method="OPTIONS")
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 204
        assert "POST" in response.headers["Access-Control-Allow-Methods"]


def test_broken_json_is_400(server):
    request = urllib.request.Request(f"{server}/generate", data=b"{not json",
                                     method="POST")
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(request, timeout=10)
    assert caught.value.code == 400
    assert json.loads(caught.value.read())["error"]


def test_unknown_path_is_404(server):
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(f"{server}/nope", timeout=10)
    assert caught.value.code == 404