#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_npc_roster_cap_haertung_2026_12_25.py --
ZR3330-Save-Haertung -- Regressionswaechter fuer den npc_roster-Ueberlauf.

Reproduziert am ECHTEN Aufrufer (`core.save_correction.
pursue_group_save_correction` -> `domain.zeitriss.save_correction.
detect_unjustified_drift`/`detect_structural_cap_overflow_silent_trace_
loss`, `domain.zeitriss.save_validation.validate_binding`, `core.store.
complete_section`, `core._section_completion_recovery.find_pending_
leader_export`, `ui.tui.TuiSession._print_section_completion_card`) die
die Fallmatrix UND die Regressionen (unkontrollierter Crash bei nicht-
hashbaren ids, Substring- statt Exakt-Match fuer abgeleitete Notizen,
Cap-Nachfahren-Freifahrtschein fuer aktive Identitaetsaustausche, stiller
Spurverlust bei 0-von-N-Abdeckung, verwaiste aktive Privat-ids, Mischtisch-
Best-effort-Leck, Solo-Retry-Deadlock, falsche Erfolgszusage auf der
Abschlusskarte).

Deckt die Fallmatrix fuer den npc_roster-Ueberlauf ab:
  (a) reine Kuerzung OHNE jeden Hook (belegbar verlustfrei) bleibt akzeptiert.
  (a2) reine Kuerzung MIT Hook, nirgends dokumentiert -- NEGATIVFALL (vorher
       "zero"): stiller Verlust, HOLD, keine Uebernahme.
  (a3) (ehem. "same_hook"): EINE uneindeutige Notiz darf NICHT zwei
       verschiedene entfallene Figuren gleichzeitig decken -- HOLD.
  (b) Kuerzung + GENAU EINE exakt aus id+hook ableitbare Notiz ("N8
      Spur-8") wird akzeptiert (DER FIX -- vorher Drift/HOLD).
  (c) Kuerzung + eine NICHT ableitbare, fremde Notiz bleibt Drift.
  (d) inkonsistente Teilabdeckung (zwei von drei entfallenen Spuren bereits
      notiert, die dritte weder im Roster noch in den Notizen) wird als
      `structural_cap_overflow_silent_trace_loss` gehalten, NICHT adoptiert.
  (e) volle Abdeckung aller drei entfallenen Spuren, bereits im Ausgangs-
      entwurf vorhanden -- akzeptiert, kein Drift, kein stiller Verlust.
  (f) eine entfernte Rosterzeile, deren id gleichzeitig aktiv gebunden war,
      bleibt Drift -- auch OHNE jede Notizaenderung.
  (g) `active_npc_ids` selbst schrumpft waehrend derselben Korrektur ->
      bleibt Drift (vorbestehender, unveraenderter Schutz).
  (h) doppelte `id` INNERHALB von `continuity.npc_roster` wird von der
      Bindungspruefung abgelehnt, unabhaengig von jeder Korrekturschleife.
  (i) Mischtisch: A bekommt die abgeleitete Notiz akzeptiert, B bleibt im
      selben Korrekturlauf wegen inkonsistenter Teilabdeckung gehalten.
  (i2) Mischtisch: A bekommt die abgeleitete Notiz akzeptiert UND B ist von
      Anfang an regulaer korrekt -- korrektes gemeinsames Final (Luecke i).
  (j) sauberer Erstexport braucht KEINEN Korrekturaufruf UND nach einem
      simulierten Neustart ist ein FRISCHER freier Folgezug moeglich
      (Luecke j, nicht nur Re-Read des alten Stands).
  (k/l) swap/wrong_owner: eine aktiv gebundene Rosterzeile, die unter
      derselben id bleibt, aber Name/Callsign/Eigentuemer aendert, bleibt
      Drift -- auch wenn sie den Cap-Nachfahren-Freifahrtschein sonst
      bestehen wuerde.
  (m/n) invented/prefix: eine zusaetzliche unbestellte Behauptung bzw. ein
      Beinahetreffer bleibt Drift -- NUR die exakte kanonische Form wird
      akzeptiert.
  (o/o2/o3) orphan: ein verwaister aktiver Privat-Verweis wird am Export-/
      Harvest-Gate abgelehnt; eine ITI-Hauskanon-id bleibt ohne Rosterzeile
      zulaessig.
  (p) list_id/dict_id: nicht-hashbare/leere id-Werte werden kontrolliert
      als Bindungsfehler gemeldet, OHNE Crash.
  (q) mixed: As best-effort-Rettung darf B weder einen unzulaessigen Block
      noch einen Gesamterfolg trotz eigenem HOLD verschaffen.
  (s/t) solo_retry: ein Korrektur-Seitenkanal-Eintrag (ohne `origin_raw_
      input`) darf den PRE-SEND-Uebernahmepfad nicht als vermeintlich
      frischer Export sperren -- ein erneuter `!save` erreicht einen
      sauberen Folgeentwurf.
  (u) card: die Abschlusskarte trennt regulaeren Erfolg von einer best-
      effort-Rettung mit Einschraenkung -- keine falsche Erfolgszusage.
  (v) Altstand-Laden: ein bereits gespeicherter Stand mit verwaistem
      Verweis bleibt am Ladepfad abrufbar -- der neue Export-Gate-Check
      sperrt NUR den Export-/Adoptionsweg, nicht das Laden.

Die Proben nutzen ausschliesslich `_full_v7_fixture.full_v7_save` + eigene `continuity`-
Mutationen. Reiner Testcode, echte Implementierungen -- keine Modell-
aufrufe, kein Netz."""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import traceback
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
for _p in (str(_REPO_ROOT), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _full_v7_fixture import full_v7_save  # noqa: E402
from _section_completion_resume_fixtures import (  # noqa: E402
    ExplodingGmTransport, ReflectionOnlyDriver, ScriptedDriver,
    ScriptedGmTransport, build_two_member_table, make_env,
)

import mmo_sim.core.save_correction as sc  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
from mmo_sim.adapters.base import ParticipantDecision  # noqa: E402
from mmo_sim.core.admission import write_test_profile  # noqa: E402
from mmo_sim.core.controller import TableController  # noqa: E402
from mmo_sim.domain.zeitriss import policy  # noqa: E402
from mmo_sim.domain.zeitriss import save_compatibility  # noqa: E402
from mmo_sim.domain.zeitriss import save_correction as domain  # noqa: E402
from mmo_sim.domain.zeitriss import save_validation  # noqa: E402
from mmo_sim.domain.zeitriss import saves as zeitriss_saves  # noqa: E402
from mmo_sim.domain.zeitriss.policy import ZeitrissHarvestValidator  # noqa: E402

import test_j3_entry_recovery_20261120 as j3  # noqa: E402
import test_r5_fix2_shared_screen_card_owner_binding_2026_11_07 as card_module  # noqa: E402

_LEADER_CID = "chrono-leader"
_GUEST_CID = "chrono-guest"
_LEADER_PK = "leader_pk"
_GUEST_PK = "guest_pk"
_CID_TO_PK = {_LEADER_CID: _LEADER_PK, _GUEST_CID: _GUEST_PK}


def _fenced_json(block: dict) -> str:
    return f"```json\n{json.dumps(block)}\n```"


def _row(idx: int, owner_id: str, *, status: str = "hq", hook: str | None = None) -> dict:
    """Eine Rosterzeile mit eindeutiger id/hook -- analog der Spuren aus
    der Fallmatrix ('Spur-<n>'). `owner_id` MUSS vom Aufrufer kommen (ZR3330-
    Save-Haertung: vorher war owner_id hier fix auf `_GUEST_CID`
    kodiert, auch fuer Leader-Zeilen -- `_overcap_block` reicht jetzt den
    tatsaechlichen `cid`-Parameter durch). `hook=None` -> Standard-Spurtext
    `f"Spur-{idx}"`; eine explizit uebergebene leere Zeichenkette (`""`)
    erzeugt eine Zeile OHNE Spur (darf frei entfallen)."""
    return {
        "id": f"N{idx}", "name": f"Figur-{idx}", "callsign": f"CS{idx}", "role": "contact",
        "trait": "", "scope": "personal", "owner_id": owner_id, "bond": "neutral",
        "status": status, "last_seen": "hq", "offscreen": "",
        "hook": (f"Spur-{idx}" if hook is None else hook),
    }


def _overcap_block(
    cid: str, name: str, *, active: list[str], notes: list[str],
    hookless_indices: frozenset[int] = frozenset(),
) -> dict:
    """9 `npc_roster`-Zeilen (maxItems=6 -- schema-ungueltig), N0 als
    aktive Feldbegleitung, konfigurierbare `logs.notes`-Vorbelegung.
    `hookless_indices` laesst gezielte Zeilen OHNE Spur entstehen (fuer den
    belegbar verlustfreien Fall, s. Test a)."""
    block = full_v7_save(cid, name=name)
    block["continuity"]["npc_roster"] = [
        _row(i, cid, status="attached" if i == 0 else "hq", hook="" if i in hookless_indices else None)
        for i in range(9)
    ]
    block["continuity"]["active_npc_ids"] = list(active)
    block["logs"]["notes"] = list(notes)
    return block


def _trimmed(block: dict, *, keep: int = 6, extra_notes: list[str] | None = None) -> dict:
    """Kuerzt `npc_roster` auf die ersten `keep` Zeilen (Standard-Cap-Pfad:
    Schwanz entfaellt), haengt optional neue `logs.notes`-Zeilen an."""
    out = copy.deepcopy(block)
    out["continuity"]["npc_roster"] = out["continuity"]["npc_roster"][:keep]
    if extra_notes:
        out["logs"]["notes"].extend(extra_notes)
    return out


def _build(root: Path, table_id: str):
    env = make_env(root)
    lobby, table, ps_store = build_two_member_table(env, table_id=table_id)
    write_test_profile(env.run_dir)
    return env, lobby, table, ps_store


def _run_guest_only_correction(env, lobby, table, ps_store, section_id, leader_save, guest_old_invalid, scripted_contents):
    harvested = {_LEADER_PK: leader_save, _GUEST_PK: guest_old_invalid}
    harvest_completion = store.complete_section(
        lobby, table, section_id, harvested, env.states_dir, "2026-12-25",
        ZeitrissHarvestValidator(), ps_store,
    )
    assert not harvest_completion.success and harvest_completion.missing == [_GUEST_PK], harvest_completion
    gm = ScriptedGmTransport(scripted_contents=scripted_contents)
    harvested_out, completion_out = sc.pursue_group_save_correction(
        lobby=lobby, table=table, section_id=section_id, harvested=dict(harvested),
        harvest_completion=harvest_completion, states_dir=env.states_dir, today="2026-12-25",
        harvest_validator=ZeitrissHarvestValidator(), persona_state_store=ps_store,
        gm_transport=gm, cid_to_pk=_CID_TO_PK, harvest_extractor=zeitriss_saves.harvest_from_debrief,
    )
    return guest_old_invalid, gm, harvested_out, completion_out


def _guest_record(env, table, section_id):
    return sc.load_record(env.run_dir, domain.group_repair_key(table.table_id, section_id, _GUEST_CID))


# ---------------------------------------------------------------------------
# (a) Belegbar verlustfreie Kuerzung (entfallene Zeilen OHNE Hook) --
#     akzeptiert, kein Drift, kein stiller Verlust.
# ---------------------------------------------------------------------------

def test_a_pure_trim_of_hookless_rows_stays_accepted_no_drift():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-a")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        # Die entfallenden Zeilen (6,7,8) tragen explizit KEINE Spur -- ein
        # belegbar verlustfreies Kuerzen (Zeilen ohne Hook
        # duerfen frei entfallen).
        base_old = _overcap_block(
            _GUEST_CID, "Guest", active=["N0"], notes=[], hookless_indices=frozenset({6, 7, 8}),
        )
        corrected = _trimmed(base_old)
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-a", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert completion_out.success, completion_out
        record = _guest_record(env, table, "sec-a")
        assert record["state"] == "adopted" and not record.get("best_effort"), record


# ---------------------------------------------------------------------------
# (a2) NEGATIVFALL ("zero"): entfallene Zeile MIT Hook,
#      nirgends dokumentiert -- stiller Verlust, HOLD, keine Uebernahme.
# ---------------------------------------------------------------------------

def test_a2_pure_trim_of_hooked_rows_without_any_note_is_silent_loss_hold():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-a2")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        # ZR3330-Save-Haertung ("zero"): dies war GENAU der
        # bisherige Test a -- eine reine Kuerzung OHNE jede Notizaenderung,
        # obwohl ALLE drei entfallenden Zeilen eine Spur tragen. Das ist
        # KEIN belegbar verlustfreies Kuerzen mehr, sondern der falsche
        # Positiv, der zuvor nicht erkannt wurde.
        base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=[])
        corrected = _trimmed(base_old)
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-a2", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, (
            "entfallene Rosterzeilen MIT Hook, nirgends dokumentiert, duerfen NICHT als reine "
            f"Kuerzung durchgehen (vorher falscher Positiv -- 'zero'): {completion_out}"
        )
        record = _guest_record(env, table, "sec-a2")
        assert record["state"] == "hold", record
        assert record["last_reason"] == "structural_cap_overflow_silent_trace_loss", record
        assert record.get("adopted_block") is None, "kein stiller, komplett undokumentierter Save darf uebernommen werden"
        structural_cap_paths = frozenset({"/continuity/npc_roster"})
        loss = domain.detect_structural_cap_overflow_silent_trace_loss(base_old, corrected, structural_cap_paths)
        assert loss == ["Spur-6", "Spur-7", "Spur-8"], loss


# ---------------------------------------------------------------------------
# (a3) NEGATIVFALL ("same_hook"): eine einzige uneindeutige
#      Notiz deckt NICHT zwei verschiedene entfallene Figuren gleichzeitig.
# ---------------------------------------------------------------------------

def test_a3_single_ambiguous_note_does_not_cover_two_different_dropped_rows():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-a3")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=[], notes=["Spur-6", "Spur-7"])
        # Zeile 8 traegt bewusst DENSELBEN Hook-Text wie Zeile 7 -- die
        # vorhandene Notiz "Spur-7" kann nur EINE der beiden decken.
        base_old["continuity"]["npc_roster"][8]["hook"] = "Spur-7"
        corrected = _trimmed(base_old)
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-a3", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, (
            "eine einzige uneindeutige Notiz darf NICHT zwei verschiedene entfallene Figuren "
            f"gleichzeitig decken (ehem. 'same_hook'): {completion_out}"
        )
        record = _guest_record(env, table, "sec-a3")
        assert record["state"] == "hold" and record["last_reason"] == "structural_cap_overflow_silent_trace_loss", record
        structural_cap_paths = frozenset({"/continuity/npc_roster"})
        loss = domain.detect_structural_cap_overflow_silent_trace_loss(base_old, corrected, structural_cap_paths)
        # Inzwischen gilt: "Unaufloesbare Zuordnung
        # haelt"): VORHER kreditierte PASS 2 fuer eine ambige Gruppe (hier
        # ZWEI entfallene Zeilen mit identischem Hook "Spur-7", keine id-
        # Bindung) einen blossen Zahlenabgleich (`min(Gruppengroesse,
        # verfuegbare Notizen)` = 1) -- genau EIN Mitglied galt dadurch
        # "gedeckt", obwohl unklar bleibt WELCHES. Inzwischen zaehlt eine nach
        # PASS 1 noch mehrdeutige Gruppe (mehr als eine verbleibende Figur
        # mit demselben Hook) NIE mehr teilweise als gedeckt -- der Gesamt-
        # ausgang (HOLD, s. Asserts oben) ist unveraendert, nur die genaue
        # Anzahl der gemeldeten Fundstellen je ungedeckter Zeile aendert sich.
        assert loss == ["Spur-7", "Spur-7"], loss


# ---------------------------------------------------------------------------
# (b) DER FIX: Kuerzung + EINE exakt aus id+hook ableitbare Notiz -> akzeptiert.
# ---------------------------------------------------------------------------

def test_b_single_exact_derived_note_for_dropped_npc_is_accepted_no_drift():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-b")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=["Spur-6", "Spur-7"])
        # ZR3330-Save-Haertung: die Notiz muss jetzt EXAKT der aus id+hook
        # ableitbaren kanonischen Form entsprechen ("N8 Spur-8"), nicht mehr
        # einer beliebigen Freitext-Umschreibung mit "Spur-8" als Substring.
        corrected = _trimmed(base_old, extra_notes=["N8 Spur-8"])
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-b", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert completion_out.success, (
            f"eine exakt aus der entfallenen Zeile N8/Spur-8 abgeleitete Notiz darf nicht als "
            f"Drift verworfen werden: {completion_out}"
        )
        record = _guest_record(env, table, "sec-b")
        assert record["state"] == "adopted" and record["adopted_block"] == corrected, record
        error_paths = {"/continuity/npc_roster"}
        structural_cap_paths = frozenset({"/continuity/npc_roster"})
        drift = domain.detect_unjustified_drift(
            base_old, corrected, error_paths, structural_cap_paths=structural_cap_paths,
        )
        assert drift == [], drift


# ---------------------------------------------------------------------------
# (c) Nicht ableitbare, fremde Notiz bleibt Drift.
# ---------------------------------------------------------------------------

def test_c_unrelated_note_addition_stays_drift():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-c")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=["Spur-6", "Spur-7"])
        corrected = _trimmed(base_old, extra_notes=["Fremde, nicht ableitbare Notiz."])
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-c", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, (
            "eine Notiz ohne eindeutigen Bezug zu einer entfallenen Rosterzeile muss Drift bleiben"
        )
        record = _guest_record(env, table, "sec-c")
        assert record["state"] == "hold" and record["last_reason"] == "unjustified_semantic_drift", record


# ---------------------------------------------------------------------------
# (d) Inkonsistente Teilabdeckung -> stiller Verlust, HOLD, keine Adoption.
# ---------------------------------------------------------------------------

def test_d_partial_note_coverage_after_trim_is_caught_as_silent_trace_loss():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-d")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=[], notes=["Spur-6", "Spur-7"])
        corrected = _trimmed(base_old)
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-d", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, (
            "eine inkonsistente Teilabdeckung (2 von 3 entfallenen Spuren notiert, 1 nicht) darf "
            f"NICHT still adoptiert werden: {completion_out}"
        )
        record = _guest_record(env, table, "sec-d")
        assert record["state"] == "hold", record
        assert record["last_reason"] == "structural_cap_overflow_silent_trace_loss", record
        assert record.get("adopted_block") is None, "kein stiller, lueckenhafter Save darf uebernommen werden"
        structural_cap_paths = frozenset({"/continuity/npc_roster"})
        loss = domain.detect_structural_cap_overflow_silent_trace_loss(base_old, corrected, structural_cap_paths)
        assert loss == ["Spur-8"], loss


# ---------------------------------------------------------------------------
# (e) Volle Abdeckung, bereits im Ausgangsentwurf -- akzeptiert.
# ---------------------------------------------------------------------------

def test_e_full_pre_existing_note_coverage_is_accepted_clean():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-e")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=[], notes=["Spur-6", "Spur-7", "Spur-8"])
        corrected = _trimmed(base_old)
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-e", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert completion_out.success, completion_out
        record = _guest_record(env, table, "sec-e")
        assert record["state"] == "adopted" and not record.get("best_effort"), record


# ---------------------------------------------------------------------------
# (f) Aktiv gebundene Rosterzeile entfaellt -> Drift, auch ohne Notizaenderung.
# ---------------------------------------------------------------------------

def test_f_removing_actively_bound_roster_row_stays_drift():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-f")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=[], hookless_indices=frozenset(range(9)))
        corrected = copy.deepcopy(base_old)
        corrected["continuity"]["npc_roster"] = corrected["continuity"]["npc_roster"][3:]
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-f", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, (
            "eine entfernte, aktiv gebundene Rosterzeile darf NICHT ueber den Cap-Nachfahren-"
            f"Freifahrtschein durchrutschen: {completion_out}"
        )
        record = _guest_record(env, table, "sec-f")
        assert record["state"] == "hold" and record["last_reason"] == "unjustified_semantic_drift", record


# ---------------------------------------------------------------------------
# (g) active_npc_ids selbst schrumpft -- bleibt Drift (vorbestehender Schutz).
# ---------------------------------------------------------------------------

def test_g_active_npc_ids_itself_shrinking_stays_drift_pre_existing_protection():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-g")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=[], hookless_indices=frozenset(range(9)))
        corrected = _trimmed(base_old)
        corrected["continuity"]["active_npc_ids"] = []
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-g", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, completion_out
        record = _guest_record(env, table, "sec-g")
        assert record["state"] == "hold" and record["last_reason"] == "unjustified_semantic_drift", record


# ---------------------------------------------------------------------------
# (h) Doppelte id INNERHALB von npc_roster wird von der Bindungspruefung
#     abgewiesen -- unabhaengig von jeder Korrekturschleife.
# ---------------------------------------------------------------------------

def test_h_duplicate_npc_roster_id_rejected_by_binding_validation():
    block = full_v7_save(_GUEST_CID, name="Guest")
    block["continuity"]["npc_roster"] = [_row(0, _GUEST_CID), _row(1, _GUEST_CID)]
    block["continuity"]["npc_roster"][1]["id"] = "N0"  # Dopplung
    acceptance = save_validation.validate_save_block(block, _GUEST_CID)
    assert not acceptance.accepted, acceptance
    codes = {e.code for e in acceptance.binding_errors}
    assert "npc_roster_duplicate_id" in codes, acceptance.binding_errors
    clean = copy.deepcopy(block)
    clean["continuity"]["npc_roster"][1]["id"] = "N1"
    clean_acceptance = save_validation.validate_save_block(clean, _GUEST_CID)
    assert "npc_roster_duplicate_id" not in {e.code for e in clean_acceptance.binding_errors}


# ---------------------------------------------------------------------------
# (i) Mischtisch: A gerettet (abgeleitete Notiz), B gehalten (Teilabdeckung) --
#     As Rettung lockert Bs Schutz nicht, kein inkonsistenter Gruppenabschluss.
# ---------------------------------------------------------------------------

def test_i_mixed_table_a_accepted_derived_note_b_held_silent_loss_no_cross_leak():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-i")
        leader_old_invalid = _overcap_block(_LEADER_CID, "Leader", active=["N0"], notes=["Spur-6", "Spur-7"])
        guest_old_invalid = _overcap_block(_GUEST_CID, "Guest", active=[], notes=["Spur-6", "Spur-7"])
        harvested = {_LEADER_PK: leader_old_invalid, _GUEST_PK: guest_old_invalid}
        section_id = "sec-i"
        harvest_completion = store.complete_section(
            lobby, table, section_id, harvested, env.states_dir, "2026-12-25",
            ZeitrissHarvestValidator(), ps_store,
        )
        assert set(harvest_completion.missing) == {_LEADER_PK, _GUEST_PK}, harvest_completion

        leader_corrected = _trimmed(leader_old_invalid, extra_notes=["N8 Spur-8"])
        guest_corrected = _trimmed(guest_old_invalid)  # keine Notiz fuer Spur-8 -> Teilabdeckung
        gm = ScriptedGmTransport(scripted_contents=[
            _fenced_json(leader_corrected) + "\n" + _fenced_json(guest_corrected),
        ])
        harvested_out, completion_out = sc.pursue_group_save_correction(
            lobby=lobby, table=table, section_id=section_id, harvested=dict(harvested),
            harvest_completion=harvest_completion, states_dir=env.states_dir, today="2026-12-25",
            harvest_validator=ZeitrissHarvestValidator(), persona_state_store=ps_store,
            gm_transport=gm, cid_to_pk=_CID_TO_PK, harvest_extractor=zeitriss_saves.harvest_from_debrief,
        )
        assert not completion_out.success, (
            "B's stiller Verlust muss die GESAMTE Runde offen halten -- kein inkonsistenter "
            f"Gruppenabschluss: {completion_out}"
        )
        assert completion_out.missing == [_GUEST_PK], completion_out
        leader_record = sc.load_record(env.run_dir, domain.group_repair_key(table.table_id, section_id, _LEADER_CID))
        guest_record = sc.load_record(env.run_dir, domain.group_repair_key(table.table_id, section_id, _GUEST_CID))
        assert leader_record["state"] == "adopted" and leader_record["adopted_block"] == leader_corrected, (
            "A's eindeutig abgeleitete Notiz darf trotz Bs Problem akzeptiert werden", leader_record,
        )
        assert guest_record["state"] == "hold", guest_record
        assert guest_record["last_reason"] == "structural_cap_overflow_silent_trace_loss", guest_record
        assert guest_record.get("adopted_block") is None


# ---------------------------------------------------------------------------
# (i2) Luecke i: die EIGENTLICHE Ausnahme -- A gerettet UND B von Anfang an
#      regulaer korrekt. Korrektes gemeinsames Final, kein Cross-Leak.
# ---------------------------------------------------------------------------

def test_i2_mixed_table_a_accepted_derived_note_b_regular_correct_joint_final():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-i2")
        leader_old_invalid = _overcap_block(_LEADER_CID, "Leader", active=["N0"], notes=["Spur-6", "Spur-7"])
        guest_clean = full_v7_save(_GUEST_CID, name="Guest")
        guest_clean["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in range(6)]
        guest_clean["continuity"]["active_npc_ids"] = ["N0"]
        harvested = {_LEADER_PK: leader_old_invalid, _GUEST_PK: guest_clean}
        section_id = "sec-i2"
        harvest_completion = store.complete_section(
            lobby, table, section_id, harvested, env.states_dir, "2026-12-25",
            ZeitrissHarvestValidator(), ps_store,
        )
        assert harvest_completion.missing == [_LEADER_PK], (
            f"B ist von Anfang an regulaer gueltig -- nur A fehlt: {harvest_completion}"
        )
        leader_corrected = _trimmed(leader_old_invalid, extra_notes=["N8 Spur-8"])
        gm = ScriptedGmTransport(scripted_contents=[_fenced_json(leader_corrected)])
        harvested_out, completion_out = sc.pursue_group_save_correction(
            lobby=lobby, table=table, section_id=section_id, harvested=dict(harvested),
            harvest_completion=harvest_completion, states_dir=env.states_dir, today="2026-12-25",
            harvest_validator=ZeitrissHarvestValidator(), persona_state_store=ps_store,
            gm_transport=gm, cid_to_pk=_CID_TO_PK, harvest_extractor=zeitriss_saves.harvest_from_debrief,
        )
        assert completion_out.success, (
            f"die eigentliche Ausnahme -- A gerettet, B regulaer -- muss das GEMEINSAME Final "
            f"erreichen: {completion_out}"
        )
        assert set(completion_out.members_completed) == {_LEADER_PK, _GUEST_PK}, completion_out
        leader_record = sc.load_record(env.run_dir, domain.group_repair_key(table.table_id, section_id, _LEADER_CID))
        assert leader_record["state"] == "adopted" and leader_record["adopted_block"] == leader_corrected, leader_record
        assert not leader_record.get("best_effort"), "As Rettung ist ein regulaerer Drift-Fix, kein best_effort"
        guest_current = store.load_current_save(env.run_dir, _GUEST_PK, ps_store, states_dir=env.states_dir)
        assert guest_current == guest_clean, "B muss unveraendert regulaer uebernommen werden"


# ---------------------------------------------------------------------------
# (j) Sauberer Erstexport (<=6) braucht KEINEN Korrekturaufruf UND nach einem
#     simulierten Neustart ist ein FRISCHER freier Folgezug moeglich.
# ---------------------------------------------------------------------------

def test_j_clean_first_export_needs_no_correction_then_fresh_follow_up_after_restart():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-j")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        guest_clean = full_v7_save(_GUEST_CID, name="Guest")
        guest_clean["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in range(6)]
        guest_clean["continuity"]["active_npc_ids"] = ["N0"]
        acceptance = save_validation.validate_save_block(guest_clean, _GUEST_CID, check_export_gate=True)
        assert acceptance.accepted, (
            "Vorbedingung: ein <=6-Roster mit konsistenter aktiver Bindung muss beim ERSTEN "
            f"Entwurf bereits beide Schemas bestehen: {acceptance.structure.errors + acceptance.binding_errors}"
        )
        harvested = {_LEADER_PK: leader_save, _GUEST_PK: guest_clean}
        harvest_completion = store.complete_section(
            lobby, table, "sec-j", harvested, env.states_dir, "2026-12-25",
            ZeitrissHarvestValidator(), ps_store,
        )
        assert harvest_completion.success, (
            f"ein sauberer Erstexport darf KEINE Korrekturrunde/Nachforderung ausloesen: {harvest_completion}"
        )
        reread = store.load_current_save(env.run_dir, _GUEST_PK, ps_store, states_dir=env.states_dir)
        assert reread == guest_clean, reread
        guest_repair_key = domain.group_repair_key(table.table_id, "sec-j", _GUEST_CID)
        assert sc.load_record(env.run_dir, guest_repair_key) is None, (
            "kein Korrekturdatensatz darf fuer einen sauberen Erstexport entstehen"
        )

        # Phase 2 (Reflexion/Finalisierung) schliesst den Tisch -- ohne das
        # bleibt er an `sec-j` gebunden und kein zweiter Abschnitt startet
        # (reiner Lebenszyklus-Schritt, kein Teil dieses Fixes).
        finalize_result = store.finalize_section_after_reflection(
            lobby, table, "sec-j", persona_state_store=ps_store, states_dir=env.states_dir,
        )
        assert finalize_result.success, finalize_result

        # ZR3330-Save-Haertung (Luecke j): Neustart simulieren --
        # DERSELBE Store/`run_dir`/`persona_state_store` (kein neues `_build`,
        # kein neuer `env`), ein frischer Tisch (der vorige ist nach Phase 2
        # geschlossen, s.o. -- ein neuer Abschnitt ist in diesem Domaenen-
        # modell ein neuer Tisch) UND ein ECHTER freier Folgezug (neue
        # Figurenstaende derselben chrononaut_ids) -- nicht nur ein erneutes
        # Lesen des ALTEN Stands.
        # `build_two_member_table` konstruiert einen NEUEN `ps_store`-Wrapper
        # (wie nach einem echten Prozess-Neustart) -- derselbe `env.run_dir`/
        # `env.states_dir` bleibt die tatsaechliche Datenquelle, kein neuer
        # `_build`/`env`.
        lobby_after_restart, table_after_restart, ps_store_after_restart = build_two_member_table(
            env, table_id="t-j-round2",
        )
        leader_follow_up = full_v7_save(_LEADER_CID, name="Leader", save_id="leader-sec-j2")
        guest_follow_up = full_v7_save(_GUEST_CID, name="Guest", save_id="guest-sec-j2")
        guest_follow_up["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in range(6)]
        guest_follow_up["continuity"]["active_npc_ids"] = ["N0"]
        harvested2 = {_LEADER_PK: leader_follow_up, _GUEST_PK: guest_follow_up}
        harvest_completion2 = store.complete_section(
            lobby_after_restart, table_after_restart, "sec-j2", harvested2, env.states_dir, "2026-12-25",
            ZeitrissHarvestValidator(), ps_store_after_restart,
        )
        assert harvest_completion2.success, (
            f"ein frischer sauberer Folgeabschnitt nach Neustart darf KEINE Korrekturrunde "
            f"ausloesen: {harvest_completion2}"
        )
        reread2 = store.load_current_save(env.run_dir, _GUEST_PK, ps_store_after_restart, states_dir=env.states_dir)
        assert reread2 == guest_follow_up, "nach dem Folgezug muss der NEUE Stand gelesen werden, nicht der alte"
        assert reread2 != reread, "ein frischer freier Folgezug darf NICHT der alte Stand sein (Re-Read-Luecke)"


# ---------------------------------------------------------------------------
# (k) swap: Name/Callsign einer aktiv gebundenen Rosterzeile ausgetauscht --
#     bleibt Drift, auch unter derselben id und trotz Cap-Nachfahren.
# ---------------------------------------------------------------------------

def test_k_swap_active_bound_row_identity_mutation_stays_drift():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-k")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=["Spur-6", "Spur-7", "Spur-8"])
        corrected = _trimmed(base_old)
        corrected["continuity"]["npc_roster"][0].update(name="Fremde Figur", callsign="NEU", hook="Ersatz")
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-k", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, (
            "eine ausgetauschte aktiv gebundene Figur unter gleicher id darf NICHT ueber den "
            f"Cap-Nachfahren-Freifahrtschein durchrutschen: {completion_out}"
        )
        record = _guest_record(env, table, "sec-k")
        assert record["state"] == "hold" and record["last_reason"] == "unjustified_semantic_drift", record
        structural_cap_paths = frozenset({"/continuity/npc_roster"})
        drift = domain.detect_unjustified_drift(
            base_old, corrected, {"/continuity/npc_roster"}, structural_cap_paths=structural_cap_paths,
        )
        assert any(d[0] == "<active_npc_mutated:N0>" for d in drift), drift
        # Gegenprobe: reine Umsortierung (gleicher Inhalt, andere Position)
        # bleibt erlaubt -- KEIN Mutations-Fund dafuer.
        reordered = _trimmed(base_old)
        reordered["continuity"]["npc_roster"].reverse()
        drift_reorder = domain.detect_unjustified_drift(
            base_old, reordered, {"/continuity/npc_roster"}, structural_cap_paths=structural_cap_paths,
        )
        assert not any(d[0].startswith("<active_npc_mutated:") for d in drift_reorder), drift_reorder


# ---------------------------------------------------------------------------
# (l) wrong_owner: Eigentuemer einer aktiv gebundenen Rosterzeile geaendert
#     -- bleibt Drift.
# ---------------------------------------------------------------------------

def test_l_wrong_owner_active_bound_row_owner_mutation_stays_drift():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-l")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=["Spur-6", "Spur-7", "Spur-8"])
        corrected = _trimmed(base_old)
        corrected["continuity"]["npc_roster"][0]["owner_id"] = _LEADER_CID
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-l", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, (
            f"ein geaenderter Eigentuemer unter gleicher aktiver id bleibt Drift: {completion_out}"
        )
        record = _guest_record(env, table, "sec-l")
        assert record["state"] == "hold" and record["last_reason"] == "unjustified_semantic_drift", record


# ---------------------------------------------------------------------------
# (m) invented: eine zusaetzliche unbestellte Behauptung NACH der exakten
#     kanonischen Form bleibt Drift.
# ---------------------------------------------------------------------------

def test_m_invented_extra_sentence_after_exact_derived_note_stays_drift():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-m")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=["Spur-6", "Spur-7"])
        corrected = _trimmed(base_old, extra_notes=["N8 Spur-8. Die Mission ist gescheitert."])
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-m", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, (
            f"eine zusaetzliche unbestellte Behauptung nach der kanonischen Form bleibt Drift: {completion_out}"
        )
        record = _guest_record(env, table, "sec-m")
        assert record["state"] == "hold" and record["last_reason"] == "unjustified_semantic_drift", record


# ---------------------------------------------------------------------------
# (n) prefix: ein Beinahetreffer (Spur-80 fuer die entfallene Spur-8) bleibt
#     Drift -- NUR die exakte Form wird akzeptiert.
# ---------------------------------------------------------------------------

def test_n_prefix_near_match_note_stays_drift():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-n")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=["Spur-6", "Spur-7"])
        corrected = _trimmed(base_old, extra_notes=["N8 Spur-80"])
        guest_old_invalid, gm, harvested_out, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-n", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, (
            f"ein Beinahetreffer (Spur-80 fuer die entfallene Spur-8) darf nicht akzeptiert werden: {completion_out}"
        )
        record = _guest_record(env, table, "sec-n")
        assert record["state"] == "hold" and record["last_reason"] == "unjustified_semantic_drift", record


# ---------------------------------------------------------------------------
# (o/o2) orphan: verwaister aktiver Privat-Verweis am Export-Gate abgelehnt;
#        ITI-Hauskanon-id ohne Rosterzeile bleibt zulaessig.
# ---------------------------------------------------------------------------

def test_o_orphan_private_active_id_without_roster_row_rejected_at_export_gate():
    block = full_v7_save(_GUEST_CID, name="Guest")
    block["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in range(1, 6)]  # N0 fehlt bewusst.
    block["continuity"]["active_npc_ids"] = ["N0"]
    acceptance = save_validation.validate_save_block(block, _GUEST_CID, check_export_gate=True)
    assert not acceptance.accepted, acceptance
    codes = {e.code for e in acceptance.binding_errors}
    assert "npc_roster_orphan_active_id" in codes, acceptance.binding_errors


def test_o2_house_canon_active_id_without_roster_row_is_allowed_at_export_gate():
    block = full_v7_save(_GUEST_CID, name="Guest")
    block["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in range(1, 6)]
    block["continuity"]["active_npc_ids"] = ["ITI-RENIER"]
    acceptance = save_validation.validate_save_block(block, _GUEST_CID, check_export_gate=True)
    codes = {e.code for e in acceptance.binding_errors}
    assert "npc_roster_orphan_active_id" not in codes, acceptance.binding_errors


def test_o3_orphan_active_id_blocks_real_first_export_at_group_store_gate():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-o3")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        guest_orphan = full_v7_save(_GUEST_CID, name="Guest")
        guest_orphan["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in range(1, 6)]
        guest_orphan["continuity"]["active_npc_ids"] = ["N0"]
        harvest_completion = store.complete_section(
            lobby, table, "sec-o3", {_LEADER_PK: leader_save, _GUEST_PK: guest_orphan},
            env.states_dir, "2026-12-25", ZeitrissHarvestValidator(), ps_store,
        )
        assert not harvest_completion.success and _GUEST_PK in harvest_completion.missing, harvest_completion
        written = store.load_current_save(env.run_dir, _GUEST_PK, ps_store, states_dir=env.states_dir)
        assert written is None, "ein verwaister aktiver Verweis darf beim Erstexport NICHT geschrieben werden"


# ---------------------------------------------------------------------------
# (p) list_id/dict_id: nicht-hashbare/leere id-Werte -- kontrollierte
#     Ablehnung OHNE Crash.
# ---------------------------------------------------------------------------

def test_p_list_and_dict_npc_ids_are_rejected_without_crash():
    for bad_id in ([], {}, "", None):
        block = full_v7_save(_GUEST_CID, name="Guest")
        block["continuity"]["npc_roster"] = [_row(0, _GUEST_CID), _row(1, _GUEST_CID)]
        if bad_id is not None:
            block["continuity"]["npc_roster"][1]["id"] = bad_id
        else:
            del block["continuity"]["npc_roster"][1]["id"]
        # Darf NIE eine Ausnahme werfen (vorher: TypeError 'unhashable type').
        acceptance = save_validation.validate_save_block(block, _GUEST_CID)
        if bad_id is None:
            continue  # fehlendes id-Feld ist Sache der Schemapruefung, nicht dieses Fixes.
        assert not acceptance.accepted, (bad_id, acceptance)
        codes = {e.code for e in acceptance.binding_errors}
        assert "npc_roster_invalid_id" in codes, (bad_id, acceptance.binding_errors)


# ---------------------------------------------------------------------------
# (q) mixed: As best-effort-Rettung darf B weder einen unzulaessigen Block
#     noch einen Gesamterfolg trotz eigenem HOLD verschaffen.
# ---------------------------------------------------------------------------

def test_q_mixed_table_a_best_effort_rescue_does_not_leak_invalid_block_for_held_b():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-q")
        a = j3._overcap_only(_LEADER_CID)
        b = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=["Spur-6", "Spur-7"])
        harvested = {_LEADER_PK: a, _GUEST_PK: b}
        section_id = "sec-q"
        harvest_completion = store.complete_section(
            lobby, table, section_id, harvested, env.states_dir, "2026-12-25",
            ZeitrissHarvestValidator(), ps_store,
        )
        assert set(harvest_completion.missing) == {_LEADER_PK, _GUEST_PK}, harvest_completion

        a1 = copy.deepcopy(a)
        a1["continuity"]["shared_echoes"] = a1["continuity"]["shared_echoes"][:6]
        a1["arc"]["hooks"][0]["text"] = "Unbelegte Aenderung"
        b_trimmed = _trimmed(b)  # keine neue Notiz fuer Spur-8 -> Teilabdeckung.
        gm = ScriptedGmTransport(scripted_contents=[
            _fenced_json(a1) + "\n" + _fenced_json(b_trimmed),
        ])
        _harvested_out, completion_out = sc.pursue_group_save_correction(
            lobby=lobby, table=table, section_id=section_id, harvested=dict(harvested),
            harvest_completion=harvest_completion, states_dir=env.states_dir, today="2026-12-25",
            harvest_validator=ZeitrissHarvestValidator(), persona_state_store=ps_store,
            gm_transport=gm, cid_to_pk=_CID_TO_PK, harvest_extractor=zeitriss_saves.harvest_from_debrief,
        )
        assert not completion_out.success, completion_out
        leader_record = sc.load_record(env.run_dir, domain.group_repair_key(table.table_id, section_id, _LEADER_CID))
        guest_record = sc.load_record(env.run_dir, domain.group_repair_key(table.table_id, section_id, _GUEST_CID))
        assert leader_record["state"] == "hold" and leader_record["last_reason"] == "unjustified_semantic_drift", leader_record
        assert guest_record["state"] == "hold", guest_record
        assert guest_record["last_reason"] == "structural_cap_overflow_silent_trace_loss", guest_record

        # Zweite Vorlage am Store-/Korrektureinstieg: B bekommt einen NEUEN,
        # eigenstaendig ungueltigen Block (doppelte npc_roster-id); A bleibt
        # unveraendert `a`.
        invalid_guest = full_v7_save(_GUEST_CID, name="Guest")
        invalid_guest["continuity"]["npc_roster"] = [_row(0, _GUEST_CID), _row(1, _GUEST_CID)]
        invalid_guest["continuity"]["npc_roster"][1]["id"] = "N0"
        guest_block_valid = ZeitrissHarvestValidator().validate_block(invalid_guest, _GUEST_CID)
        assert not guest_block_valid
        harvest_completion2 = store.complete_section(
            lobby, table, section_id, {_LEADER_PK: a, _GUEST_PK: invalid_guest},
            env.states_dir, "2026-12-25", ZeitrissHarvestValidator(), ps_store,
        )
        assert not harvest_completion2.success, harvest_completion2
        gm2 = ScriptedGmTransport(scripted_contents=[_fenced_json(full_v7_save(_GUEST_CID, name="Guest"))])
        _harvested_out2, completion_out2 = sc.pursue_group_save_correction(
            lobby=lobby, table=table, section_id=section_id,
            harvested={_LEADER_PK: a, _GUEST_PK: invalid_guest},
            harvest_completion=harvest_completion2, states_dir=env.states_dir, today="2026-12-25",
            harvest_validator=ZeitrissHarvestValidator(), persona_state_store=ps_store,
            gm_transport=gm2, cid_to_pk=_CID_TO_PK, harvest_extractor=zeitriss_saves.harvest_from_debrief,
        )
        written = store.load_current_save(env.run_dir, _GUEST_PK, ps_store, states_dir=env.states_dir)
        assert written != invalid_guest, (
            "As best-effort-Rettung darf B's eigenstaendig ungueltigen Block NICHT schreiben "
            f"(invalid_guest_written muss False bleiben): completion={completion_out2}"
        )
        assert not completion_out2.success, (
            f"Gesamterfolg muss False bleiben, solange B keine gueltige Zuordnung hat: {completion_out2}"
        )


# ---------------------------------------------------------------------------
# (r) duo_orphan (vorbestehend in #3330): B's verwaister aktiver Verweis
#     erreicht das echte Final NICHT mehr -- derselbe orphan-Guard greift
#     auch am Resume-/Final-Pfad, weil er bereits am ALLERERSTEN Harvest-
#     Check sitzt. Der Test durchläuft den Abschluss direkt am Produktpfad.
# ---------------------------------------------------------------------------

def test_r_duo_orphan_guest_write_blocked_at_real_resume_and_final():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-r")
        section_id = "sec-r"
        a = j3._overcap_only(_LEADER_CID)
        bad = copy.deepcopy(a)
        bad["continuity"]["shared_echoes"] = bad["continuity"]["shared_echoes"][:6]
        bad["arc"]["hooks"][0]["text"] = "Unbelegte Aenderung"
        guest_orphan = full_v7_save(_GUEST_CID, name="Guest")
        guest_orphan["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in range(1, 6)]
        guest_orphan["continuity"]["active_npc_ids"] = ["N0"]  # N0 fehlt bewusst -> orphan.
        harvest_completion = store.complete_section(
            lobby, table, section_id, {_LEADER_PK: a, _GUEST_PK: guest_orphan},
            env.states_dir, "2026-12-25", ZeitrissHarvestValidator(), ps_store,
        )
        assert set(harvest_completion.missing) == {_LEADER_PK, _GUEST_PK}, (
            "ZR3330-Save-Haertung r2: der orphan-Guard greift jetzt bereits am ERSTEN Harvest-"
            f"Check -- B ist von Anfang an missing, nicht erst bei der Rettung von A: {harvest_completion}"
        )
        gm = ScriptedGmTransport(scripted_contents=[_fenced_json(bad)])
        _harvested, first_round = sc.pursue_group_save_correction(
            lobby=lobby, table=table, section_id=section_id, harvested={_LEADER_PK: a, _GUEST_PK: guest_orphan},
            harvest_completion=harvest_completion, states_dir=env.states_dir, today="2026-12-25",
            harvest_validator=ZeitrissHarvestValidator(), persona_state_store=ps_store,
            gm_transport=gm, cid_to_pk=_CID_TO_PK, harvest_extractor=zeitriss_saves.harvest_from_debrief,
        )
        assert not first_round.success, first_round

        ctl = TableController(leader_key=_LEADER_PK, drivers={
            x: ReflectionOnlyDriver(reflection_text="Rueckblick") for x in (_LEADER_PK, _GUEST_PK)
        })
        gm2 = ExplodingGmTransport()
        t_reloaded = store.Table.load(env.run_dir, table.table_id)
        out2 = j3._run_section(lobby, t_reloaded, ps_store, gm2, ctl, section_id, env.states_dir, "2026-12-25T18:00:00")
        assert gm2.calls == 0, "kein weiterer Modellaufruf -- reiner Resume-/Finalpfad"
        assert not out2.completion.success, (
            f"B's verwaister Verweis darf das echte Final NICHT erreichen: {out2.completion}"
        )
        final_path = store._completion_final_path(env.run_dir, section_id)
        assert not final_path.exists(), (
            "kein Final-Write, solange B keine gueltige Zuordnung hat (vorbestehender #3330-Fehler "
            "bleibt behoben)"
        )
        guest_published = store.load_current_save(env.run_dir, _GUEST_PK, ps_store, states_dir=env.states_dir)
        assert guest_published is None or guest_published != guest_orphan, (
            "der fehlerhafte Gaststand mit verwaistem Verweis darf NICHT veroeffentlicht werden"
        )


# ---------------------------------------------------------------------------
# (s) solo_retry (Einheitenpruefung): ein Korrektur-Seitenkanal-Eintrag ohne
#     `origin_raw_input` darf den PRE-SEND-Uebernahmepfad nicht erreichen.
# ---------------------------------------------------------------------------

def test_s_find_pending_leader_export_skips_correction_side_channel_entry_without_raw_input():
    from mmo_sim.core import _section_completion_recovery as recovery

    def _is_save_cmd(text):
        return (text or "").strip().casefold() in {"!save", "!speichern"}

    sl_log = [
        {
            "origin_persona_key": "leader", "section_id": "s1", "origin_raw_input": "!save",
            "content": "reject", "expected_prev_ref_by_member": {"leader": None},
        },
        {
            # Korrektur-Seitenkanal-Eintrag (`core.save_correction.send_
            # correction_turn` schreibt via `store.submit_to_sl` OHNE
            # `origin_raw_input`/`section_id`) -- genau das Muster, das den
            # solo_retry-Fall ausgeloest hat.
            "origin_persona_key": "leader", "content": "export-aus-korrekturschleife",
            "expected_prev_ref_by_member": {"leader": None},
        },
    ]
    candidate, hold_reason = recovery.find_pending_leader_export(
        sl_log, "s1", "leader",
        harvest_own_export=lambda e: e.get("content") == "export-aus-korrekturschleife",
        is_explicit_save_command=_is_save_cmd,
    )
    assert candidate is None and hold_reason is None, (
        "ein Eintrag OHNE origin_raw_input darf den PRE-SEND-Uebernahmepfad nicht als "
        f"vermeintlich frischer Export erreichen und dadurch ein erneutes HOLD erzwingen: "
        f"{(candidate, hold_reason)}"
    )
    # Gegenprobe: ein echter freier Leaderzug (origin_raw_input gesetzt,
    # kein Save-Kommando) bleibt weiterhin ein gueltiger Kandidat.
    sl_log_genuine = [dict(sl_log[1], origin_raw_input="Freie Erzaehlaktion", section_id="s1")]
    candidate2, hold_reason2 = recovery.find_pending_leader_export(
        sl_log_genuine, "s1", "leader",
        harvest_own_export=lambda e: e.get("content") == "export-aus-korrekturschleife",
        is_explicit_save_command=_is_save_cmd,
    )
    assert hold_reason2 is None and candidate2 is not None, (candidate2, hold_reason2)


# ---------------------------------------------------------------------------
# (t) solo_retry (Ende-zu-Ende): nach dem neuen Teilverlust-HOLD erreicht ein
#     erneutes `!save` einen sauberen Folgeentwurf -- kein Deadlock.
# ---------------------------------------------------------------------------

def test_t_solo_retry_after_silent_trace_loss_hold_reaches_fresh_clean_export():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = j3._build_solo_table(Path(td), "t-solo-retry")
        sid = table.table_id + "-section"
        overcap = _overcap_block(_LEADER_CID, "Leader", active=["N0"], notes=["Spur-6", "Spur-7"])
        trimmed_no_note = _trimmed(overcap)  # Spur-8 bleibt unerwaehnt -> silent-loss-HOLD erwartet.
        clean_follow_up = _trimmed(overcap, extra_notes=["N8 Spur-8"])  # deckt alle entfallenen Hooks.

        def _go(t, inputs, outputs, hour):
            ctl = TableController(leader_key=_LEADER_PK, drivers={
                _LEADER_PK: ScriptedDriver([
                    ParticipantDecision(text=s, origin_source="fake:scripted") for s in inputs
                ]),
            })
            gm = ScriptedGmTransport(scripted_contents=outputs)
            out = j3._run_section(
                lobby, t, ps_store, gm, ctl, sid, env.states_dir, f"2026-12-25T{hour}:30:00", max_turns=3,
            )
            return out.completion

        c1 = _go(
            table, ["Wir sind im HQ.", "!save", "Notiz"],
            ["Im HQ.", _fenced_json(overcap) + "\n" + policy.COMPLETION_MARKER, _fenced_json(trimmed_no_note)],
            "17",
        )
        assert not c1.success, c1

        completions = [c1.success]
        for hour in ("18", "19"):
            if completions[-1]:
                break
            t2 = store.Table.load(env.run_dir, table.table_id)
            c = _go(
                t2, ["!save", "Notiz", "Notiz"],
                [_fenced_json(clean_follow_up) + "\n" + policy.COMPLETION_MARKER],
                hour,
            )
            completions.append(c.success)
        assert any(completions[1:]), (
            f"mindestens EIN erneuter !save-Retry muss den sauberen Folgeentwurf abfragen und "
            f"abschliessen -- kein Deadlock: {completions}"
        )
        saved = store.load_current_save(env.run_dir, _LEADER_PK, ps_store, states_dir=env.states_dir)
        assert saved == clean_follow_up, saved
        assert saved != trimmed_no_note, "der verworfene (ungebundene) Eigenexport darf NICHT geschrieben werden"


# ---------------------------------------------------------------------------
# (u) card: die Abschlusskarte trennt regulaeren Erfolg von einer best-
#     effort-Rettung mit Einschraenkung -- keine falsche Erfolgszusage.
# ---------------------------------------------------------------------------

def test_u_card_best_effort_rescue_shows_restriction_not_false_success_claim():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env, lobby, table, ps_store = j3._build_solo_table(tmp, "t-card")
        card_module._register_private_figure(tmp / "onboard", tmp / "cat", _LEADER_PK, _LEADER_CID)
        original, _key = j3._drive_leader_into_entry_hold_drift(env, lobby, table, ps_store, "sec-card")
        t2 = store.Table.load(env.run_dir, table.table_id)
        ctl = TableController(leader_key=_LEADER_PK, drivers={
            _LEADER_PK: ReflectionOnlyDriver(reflection_text="Testnotiz"),
        })
        gm = ExplodingGmTransport()
        out = j3._run_section(lobby, t2, ps_store, gm, ctl, "sec-card", env.states_dir, "2026-12-25T18:00:00")
        assert out.completion.success and gm.calls == 0, out.completion
        saved = store.load_current_save(env.run_dir, _LEADER_PK, ps_store, states_dir=env.states_dir)
        assert saved == original
        assert not save_validation.validate_structure(saved).valid, (
            "Vorbedingung: der bestmoegliche uebernommene Stand ist NICHT vollstaendig gueltig"
        )
        final_path = env.run_dir / "completion" / "sec-card__final.json"
        final = json.loads(final_path.read_text())
        assert final.get("best_effort_members") == [_LEADER_PK] and final.get("best_effort") is True, final

        lines: list[str] = []
        io = card_module.TuiSession(
            onboarding_dir=tmp / "onboard", catalog_dir=tmp / "cat", participant_id=_LEADER_PK,
            run_dir=env.run_dir, states_dir=env.states_dir, schema_path=tmp / "schema.json",
            print_fn=lines.append, input_fn=card_module._scripted_input(["2"]),
        )
        io._print_section_completion_card(io, _LEADER_PK, _LEADER_PK in out.completion.members_completed)
        text = "\n".join(lines)
        assert "Gueltiger neuer Spielstand gespeichert" not in text, text
        assert "Einschraenkung" in text, text


# ---------------------------------------------------------------------------
# (v) Altstand-Laden: ein bereits gespeicherter Stand mit verwaistem Verweis
#     bleibt am Ladepfad abrufbar -- der neue Export-Gate-Check sperrt NUR
#     den Export-/Adoptionsweg, nicht das Laden eines bestehenden Standes.
# ---------------------------------------------------------------------------

def test_v_existing_state_with_orphan_reference_stays_loadable_no_new_lockout():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-v")
        old_state = full_v7_save(_GUEST_CID, name="Guest")
        old_state["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in range(1, 6)]
        old_state["continuity"]["active_npc_ids"] = ["N0"]
        store.publish_current_save(env.run_dir, _GUEST_PK, old_state, ps_store, env.states_dir)

        # (1) Reiner Ladepfad bleibt ein reiner Lesezugriff OHNE Bindungs-
        # pruefung -- kein neuer globaler Ladezwang.
        reread = store.load_current_save(env.run_dir, _GUEST_PK, ps_store, states_dir=env.states_dir)
        assert reread == old_state, "ein bestehender Altstand muss unveraendert ladbar bleiben"

        # (2) Kompatibilitaets-/Annahmepfad OHNE Export-Gate (Default
        # `check_export_gate=False`) sperrt den verwaisten Verweis NICHT aus.
        compat_outcome = save_compatibility.evaluate_with_wallet_projection(old_state, _GUEST_CID)
        assert compat_outcome.accepted, (
            "der Kompatibilitaets-/Ladeweg darf einen bestehenden Altstand mit verwaistem Verweis "
            f"NICHT neu aussperren: {compat_outcome.acceptance.binding_errors}"
        )

        # (3) Derselbe Block wird am EXPORT-/ADOPTIONSGATE (check_export_
        # gate=True) bewusst abgelehnt -- die Trennung greift nachweislich.
        export_gate_acceptance = save_validation.validate_save_block(old_state, _GUEST_CID, check_export_gate=True)
        assert not export_gate_acceptance.accepted
        codes = {e.code for e in export_gate_acceptance.binding_errors}
        assert "npc_roster_orphan_active_id" in codes, export_gate_acceptance.binding_errors


# ---------------------------------------------------------------------------
# (w) Nachgehaerteter Fall: unbehandelter TypeError in der Driftpruefung:
#     ein Korrektur-Kandidat mit nicht-hashbarer/leerer `npc_roster`-`id`
#     MITTEN in einem laufenden Cap-Overflow fliesst in die new_ids/new_by_
#     id-Bildung der Driftpruefung (`detect_unjustified_drift`/`detect_
#     structural_cap_overflow_silent_trace_loss`), die VOR dem accepted-
#     Check laeuft. Vorher: `TypeError: unhashable type: 'list'/'dict'`,
#     Absturz der Korrekturstrecke statt HOLD. test_p deckte NUR den ersten
#     Harvest-Check ab, NICHT diesen Driftpfad.
# ---------------------------------------------------------------------------

def test_w_drift_detectors_survive_unhashable_candidate_ids_no_crash():
    base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=["Spur-6", "Spur-7"])
    structural_cap_paths = frozenset({"/continuity/npc_roster"})
    for bad_id in ([], {}, "", "__MISSING__"):
        corrected = _trimmed(base_old, extra_notes=["N6 Spur-6", "N7 Spur-7", "N8 Spur-8"])
        if bad_id == "__MISSING__":
            del corrected["continuity"]["npc_roster"][2]["id"]
        else:
            corrected["continuity"]["npc_roster"][2]["id"] = bad_id
        # Keine der drei gehaerteten Mengen-/Dict-Bildungen darf abstuerzen.
        drift = domain.detect_unjustified_drift(
            base_old, corrected, {"/continuity/npc_roster"}, structural_cap_paths=structural_cap_paths,
        )
        loss = domain.detect_structural_cap_overflow_silent_trace_loss(
            base_old, corrected, structural_cap_paths,
        )
        assert isinstance(drift, list) and isinstance(loss, list), (bad_id, type(drift), type(loss))
        if bad_id != "__MISSING__":
            # Der eigenstaendig ungueltige Kandidat MUSS regulaer zum HOLD
            # fuehren (BindingError statt Absturz).
            acc = save_validation.validate_save_block(corrected, _GUEST_CID)
            codes = {e.code for e in acc.binding_errors}
            assert not acc.accepted and "npc_roster_invalid_id" in codes, (bad_id, acc.binding_errors)


# ---------------------------------------------------------------------------
# (x) Gruppenpfad am Produkteinstieg: `pursue_group_save_correction` mit
#     einem GM-Kandidaten, dessen Roster-`id` nicht-hashbar ist -- darf NIE
#     abstuerzen, MUSS HOLD, darf den ungueltigen Stand NICHT schreiben.
# ---------------------------------------------------------------------------

def test_x_group_correction_holds_on_unhashable_candidate_roster_id_without_crash():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = _build(Path(td), "t-x")
        leader_save = full_v7_save(_LEADER_CID, name="Leader")
        base_old = _overcap_block(_GUEST_CID, "Guest", active=["N0"], notes=["Spur-6", "Spur-7"])
        corrected = _trimmed(base_old, extra_notes=["N6 Spur-6", "N7 Spur-7", "N8 Spur-8"])
        corrected["continuity"]["npc_roster"][2]["id"] = []  # nicht-hashbar (list)
        _guest_old, _gm, _harv, completion_out = _run_guest_only_correction(
            env, lobby, table, ps_store, "sec-x", leader_save, base_old, [_fenced_json(corrected)],
        )
        assert not completion_out.success, completion_out
        record = _guest_record(env, table, "sec-x")
        assert record["state"] == "hold", record
        written = store.load_current_save(env.run_dir, _GUEST_PK, ps_store, states_dir=env.states_dir)
        assert written != corrected, "ungueltiger Gruppen-Kandidat darf NICHT geschrieben werden"


# ---------------------------------------------------------------------------
# (y) Solopfad am Produkteinstieg: dieselbe Haertung ueber `!save`/
#     `pursue_single_figure_correction` -- der Driftpfad laeuft auch solo
#     VOR dem accepted-Check, also muss der nicht-hashbare Kandidat auch
#     hier zum HOLD statt zum Absturz fuehren.
# ---------------------------------------------------------------------------

def test_y_solo_correction_holds_on_unhashable_candidate_roster_id_without_crash():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps_store = j3._build_solo_table(Path(td), "t-solo-badid")
        sid = table.table_id + "-section"
        overcap = _overcap_block(_LEADER_CID, "Leader", active=["N0"], notes=["Spur-6", "Spur-7"])
        corrected = _trimmed(overcap, extra_notes=["N6 Spur-6", "N7 Spur-7", "N8 Spur-8"])
        corrected["continuity"]["npc_roster"][2]["id"] = {}  # nicht-hashbar (dict)
        ctl = TableController(leader_key=_LEADER_PK, drivers={
            _LEADER_PK: ScriptedDriver([
                ParticipantDecision(text=s, origin_source="fake:scripted")
                for s in ["Wir sind im HQ.", "!save", "Notiz"]
            ]),
        })
        gm = ScriptedGmTransport(scripted_contents=[
            "Im HQ.",
            _fenced_json(overcap) + "\n" + policy.COMPLETION_MARKER,
            _fenced_json(corrected),
        ])
        out = j3._run_section(
            lobby, table, ps_store, gm, ctl, sid, env.states_dir, "2026-12-25T17:30:00", max_turns=3,
        )
        assert not out.completion.success, out.completion
        saved = store.load_current_save(env.run_dir, _LEADER_PK, ps_store, states_dir=env.states_dir)
        assert saved != corrected, "ungueltiger Solo-Kandidat darf NICHT geschrieben werden"


def _run_all() -> int:
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for fn in fns:
        try:
            fn()
            print(f"OK   {fn.__name__}")
            passed += 1
        except AssertionError:
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
        except Exception:
            print(f"ERROR {fn.__name__}")
            traceback.print_exc()
    print(f"\n{passed}/{len(fns)} passed")
    return 0 if passed == len(fns) else 1


if __name__ == "__main__":
    raise SystemExit(_run_all())
