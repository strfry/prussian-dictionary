"""Editor API: generator output for the Lexonomy editor.

One seam: the editor (``editor/custom_editor.js``) calls ``POST /generate`` and
gets the inflection table the **real** generator produces — no mock rule in the
editor.

The core is ``gen/generator.py`` unchanged: ``generate(pos, paradigm, lemma,
cells)`` → ``{slot: (form,)}``, driven by the paradigm table
``gen/paradigms.json``. Every cell comes from one principal form (the lemma or one
of ``gen.PRINCIPAL``) by a suffix rule. The service adds only what the HTTP edge
needs:

* slot order (grammatical, not alphabetical) and display labels,
* the table grid of the original (wirdeins.twanksta.org): case × number per
  gender, comparison/adverb, verb by mood/tense — see ``tables``,
* ``source`` per cell: ``override`` (from the NVH) beats ``rule``,
* cells **without** a form stay in the response (gaps of the grammar are
  editable — that is where an override goes),
* CORS, because Lexonomy runs on another origin.

Endpoints (bottle routes, ``install(app)``)::

    GET  /health              → {ok, paradigms: n, error}
    GET  /paradigms?pos=noun  → [{paradigm, family, principal, slots:[…]}]
    GET  /slots?pos=&paradigm=→ {slots:[…]}   (vocabulary only)
    POST /generate            → see below
    OPTIONS *                 → CORS preflight

``POST /generate`` request::

    {"headword": "Patals", "pos": "noun-masc", "gender": "masc",
     "paradigm": "32", "overrides": {"sg.gen": "Patallas"}}

Response::

    {"lemma": …, "pos": "noun", "gender": "masc", "particle": null, "paradigm": "32",
     "family": "noun",
     "principal": [{"key": "obl", "slot": "sg.gen", "label": "Genitive singular",
                    "governs": "…", "form": "Patallas", "rule": "Patalas",
                    "source": "override"}, …],
     "slots": [{"slot": "sg.dat", "label": "Dat. Sg.", "group": "Declension",
                "from": "obl", "form": "Patallu", "ruleForms": ["Patallu"],
                "source": "rule"}, …],
     "tables": [{"title": …, "blocks": [{"title": …,
                 "columns": ["Singular", "Plural"],
                 "rows": ["Nominative", …],
                 "cells": [[{…cell…}, …], …]}]}],
     "note": null}

There are no stems: a principal form is an ordinary override on its slot (in the
NVH an ``inflectedForm`` with that ``tag``), and the generator makes it the source
of the cells it governs. ``principal`` is the editor's view of exactly those
slots: ``rule`` is the form derived from the lemma, ``form`` the one in effect.
A cell's ``ruleForms`` is what the rules give with the listed principal forms, so
an override equal to it is redundant.

``particle`` is ``"si"`` for a reflexive headword (``laikātun si``), else ``null``:
the editor appends it to every displayed form (like ``wirdeins.display_cells``);
``form``/``ruleForms``/overrides stay without the particle.

``slots`` is the flat list (stable for API consumers), ``tables`` the same cells
in the grid of the original. An unknown paradigm gives the family's full grid
with the overrides in it, and ``note`` says why.

Parts of speech (``POS_FAMILY``): noun/adj/verb, pron/num (with a paradigm, via
the adjective rules) and the invariable adv/prep/postp/intj/part/cconj/sconj. An
invariable entry (invariable part of speech or noun without paradigm) is not an
error: ``tables: []``, overrides in ``slots``, ``note: "invariable (+Adv) — …"``.

The service is started by ``flexsrv.py`` (together with the wirdeins adapter).
It needs ``gen/paradigms.json`` in the fst repo; ``/health`` says if it is
unusable.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Mapping
from typing import Any

import bottle

from engine import LOCK
from engine import build_analyzer
from engine import generator as gen
from paradigm_layout import (
    build_tables,
    slot_group,
    slot_label,
    slot_meta,
)

__all__ = ["ApiError", "generate_payload", "health_payload", "install",
           "paradigms_payload", "slot_label", "split_pos"]

# NVH part of speech → generator inflection family (``None`` = invariable).
# Vocabulary as in fst ``build_analyzer``: open classes + ``INVARIABLE_TAG``;
# pronouns/numerals with a form table (P21–24) inflect by the adjective rules. No
# ``encl`` — enclisis is a pronoun feature (+Pron+Encl), not a part of speech.
POS_FAMILY = {"noun": "noun", "adj": "adj", "verb": "verb",
              "pron": "adj", "num": "adj",
              "adv": None, "prep": None, "postp": None, "intj": None,
              "part": None, "cconj": None, "sconj": None}
POS_CHOICES = tuple(POS_FAMILY)

# ── Request → response ───────────────────────────────────────────────────────


class ApiError(Exception):
    """Client error (→ 400) with a message for the UI."""


def _norm_lemma(text: str) -> str:
    return unicodedata.normalize("NFC", (text or "").strip())


def split_pos(value: str) -> tuple[str, str]:
    """NVH ``noun-masc`` → ``("noun", "masc")`` (POS and gender fused)."""
    value = (value or "").strip()
    base, _, gender = value.partition("-")
    base = base.lower()
    if base not in POS_CHOICES:
        raise ApiError(f"unknown POS {value!r} (expected: {', '.join(POS_CHOICES)})")
    return base, gender.strip().lower()


def _str_map(raw: Any, field: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ApiError(f"{field} must be an object")
    out: dict[str, str] = {}
    for key, value in raw.items():
        if value is None or str(value).strip() == "":
            continue
        out[str(key)] = _norm_lemma(str(value))
    return out


def _particle(headword: str) -> str | None:
    """``"si"`` for reflexives (``laikātun si``): display only — forms and
    overrides stay bare, as in the NVH and the generator (``split_si``)."""
    return "si" if gen.split_si(headword)[1] else None


def is_invariable(pos: str, paradigm: str) -> bool:
    """Without a paradigm invariable — the same rule as ``build_analyzer.classify_entry``
    (invariable part of speech or indeclinable noun); POS without a family always."""
    if POS_FAMILY.get(pos) is None:
        return True
    return not paradigm and (pos in build_analyzer.INVARIABLE_TAG or pos == "noun")


def family_slots(family: str) -> set[str]:
    """Slot vocabulary of an inflection family: union over all its paradigms."""
    return {slot for paradigm in gen.paradigms(family)
            for slot in gen.paradigm_slots(family, paradigm)}


def _override_cells(overrides: Mapping[str, str]) -> list[dict[str, Any]]:
    return [{"slot": slot, "label": slot_label(slot), "group": slot_group(slot),
             "from": None, "form": form, "ruleForms": [], "source": "override"}
            for slot, form in overrides.items()]


def principal_payload(pos: str, slots: set[str], derived: Mapping[str, tuple[str, ...]],
                      overrides: Mapping[str, str]) -> list[dict[str, Any]]:
    """The principal forms of the paradigm: the editor's boxes above the table."""
    out = []
    for p in gen.principal(pos):
        if p.slot not in slots:
            continue
        rule = (derived.get(p.slot) or (None,))[0]
        given = overrides.get(p.slot)
        out.append({"key": p.key, "slot": p.slot, "label": p.label,
                    "governs": p.governs, "form": given or rule, "rule": rule,
                    "source": "override" if given else ("rule" if rule else "none")})
    return out


def generate_payload(request: Mapping[str, Any]) -> dict[str, Any]:
    """The endpoint core — without HTTP, so tests call it directly."""
    headword = _norm_lemma(str(request.get("headword") or ""))
    raw_pos = str(request.get("pos") or "")
    entry_pos, pos_gender = split_pos(raw_pos)
    gender = _norm_lemma(str(request.get("gender") or "")).lower() or pos_gender
    paradigm = str(request.get("paradigm") or "").strip()
    overrides = _str_map(request.get("overrides"), "overrides")

    if not headword:
        raise ApiError("headword is missing")
    if request.get("stems"):
        raise ApiError("stems are retired — enter a principal form as an override "
                       "of its slot (inflectedForm)")
    if is_invariable(entry_pos, paradigm):
        tag = ("indeclinable noun" if entry_pos == "noun"
               else build_analyzer.INVARIABLE_TAG.get(entry_pos, entry_pos))
        return {
            "lemma": headword, "pos": entry_pos, "gender": gender,
            "particle": _particle(headword),
            "paradigm": paradigm, "family": None, "principal": [], "tables": [],
            "slots": _override_cells(overrides),
            "note": f"invariable ({tag}) — no inflection",
        }
    # pron/num inflect by the adjective rules; the response keeps the NVH POS.
    pos = POS_FAMILY[entry_pos]
    if not paradigm:
        raise ApiError("paradigm is missing (Twanksta paradigm number)")
    if gender and gender not in ("masc", "fem", "neut"):
        raise ApiError(f"unknown gender {gender!r} (masc|fem|neut)")

    with LOCK:
        meta = {entry["slot"]: entry for entry in slot_meta(pos, paradigm)}
        if not meta:
            # Overrides stay visible: an override is never "gone", just unproducible.
            # Full grid of the family (union of all its known paradigms' slots),
            # so every cell can take a form by hand even without any override yet.
            slots = _override_cells(overrides)
            return {
                "lemma": headword, "pos": entry_pos, "gender": gender,
                "particle": _particle(headword),
                "paradigm": paradigm, "family": None, "principal": [],
                "note": f"unknown paradigm {paradigm!r} for pos={pos!r}",
                "unknownParadigm": True,
                "tables": build_tables(pos, {c["slot"]: c for c in slots},
                                       family_slots(pos) | set(overrides)),
                "slots": slots,
            }
        derived = gen.generate(pos, paradigm, headword)
        forms_by_slot = gen.generate(pos, paradigm, headword,
                                     {slot: (form,) for slot, form in overrides.items()})

    cells: dict[str, dict[str, Any]] = {}
    for slot, entry in meta.items():
        forms = list(forms_by_slot.get(slot, ()))
        if slot in overrides:
            cells[slot] = {**entry, "form": overrides[slot],
                           "ruleForms": forms, "source": "override"}
        else:
            cells[slot] = {**entry, "form": forms[0] if forms else None,
                           "ruleForms": forms, "source": "rule" if forms else "none"}
    cells_list = list(cells.values())
    # Overrides outside the paradigm vocabulary: the editor must not lose them
    # from the NVH silently.
    extra = _override_cells({slot: form for slot, form in overrides.items()
                             if slot not in meta})
    cells.update((cell["slot"], cell) for cell in extra)

    return {
        "lemma": headword, "pos": entry_pos, "gender": gender,
        "particle": _particle(headword),
        "paradigm": paradigm, "family": pos,
        "principal": principal_payload(pos, set(meta), derived, overrides),
        "slots": cells_list + extra,
        "tables": build_tables(pos, cells, set(meta)),
        "note": None,
    }


def paradigms_payload(pos: str) -> list[dict[str, Any]]:
    """Paradigm list for the editor's choice (vocabulary only)."""
    family = POS_FAMILY.get(pos)
    if not family:
        raise ApiError(f"unknown or invariable POS {pos!r} "
                       f"(expected: {', '.join(p for p, f in POS_FAMILY.items() if f)})")
    out = []
    for paradigm in gen.paradigms(family):
        slots = slot_meta(family, paradigm)
        listed = {s["slot"] for s in slots}
        out.append({"pos": pos, "paradigm": paradigm, "family": family,
                    "principal": [{"key": p.key, "slot": p.slot, "label": p.label}
                                  for p in gen.principal(family) if p.slot in listed],
                    "slots": slots})
    return out


def health_payload() -> dict[str, Any]:
    """Can the generator run? (The paradigm table loads.)"""
    try:
        count = sum(len(gen.paradigms(family)) for family in gen.SLOTS)
    except (OSError, ValueError) as exc:
        return {"ok": False, "paradigms": 0, "error": str(exc), "pos": list(POS_CHOICES)}
    return {"ok": count > 0, "paradigms": count, "error": None, "pos": list(POS_CHOICES)}


# ── HTTP (bottle) ────────────────────────────────────────────────────────────

# CORS: the editor runs on the Lexonomy origin.
_CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "600",
}


def _json(code: int, payload: Any) -> bottle.HTTPResponse:
    body = json.dumps(payload, ensure_ascii=False)
    return bottle.HTTPResponse(
        body=body, status=code,
        headers={"Content-Type": "application/json; charset=utf-8", **_CORS})


def _api(handler):
    """ApiError/KeyError/ValueError → 400, alles andere → 500 — immer als JSON."""
    def wrapped(*args, **kwargs):
        try:
            return _json(200, handler(*args, **kwargs))
        except (ApiError, KeyError, ValueError) as exc:
            return _json(400, {"error": str(exc)})
        except Exception as exc:       # noqa: BLE001  # pragma: no cover (500)
            print(f"[editor-api] internal: {exc!r}", flush=True)
            return _json(500, {"error": f"generator error: {exc}"})
    return wrapped


def _query(name: str, default: str = "") -> str:
    return bottle.request.query.getunicode(name, default=default) or default


def install(app: bottle.Bottle) -> None:
    """Die Editor-Endpunkte (``/health``, ``/paradigms``, ``/slots``, ``/generate``)."""

    @app.get("/health")
    @_api
    def health():
        return health_payload()

    @app.get("/paradigms")
    @_api
    def paradigms():
        pos = _query("pos", "noun").lower()
        return {"pos": pos, "paradigms": paradigms_payload(pos)}

    @app.get("/slots")
    @_api
    def slots():
        pos = _query("pos").lower()
        paradigm = _query("paradigm")
        family = POS_FAMILY.get(pos)
        if not family:
            raise ApiError("pos is missing or invariable (noun|adj|verb|pron|num)")
        return {"pos": pos, "paradigm": paradigm, "slots": slot_meta(family, paradigm)}

    @app.post("/generate")
    @_api
    def generate():
        raw = bottle.request.body.read()
        try:
            request = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(f"invalid JSON: {exc}") from None
        if not isinstance(request, dict):
            raise ApiError("request body must be a JSON object")
        return generate_payload(request)

    # Preflight only for the editor paths — an OPTIONS catch-all would turn every
    # unknown GET into 405 instead of 404.
    for path in ("/health", "/paradigms", "/slots", "/generate"):
        app.route(path, method="OPTIONS", callback=_preflight)


def _preflight() -> bottle.HTTPResponse:
    return bottle.HTTPResponse(status=204, headers={**_CORS, "Content-Length": "0"})
