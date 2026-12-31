#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_save_haertung_r10_2026_12_30.py --
ZR3330-Save-Haertung -- Regressionswaechter fuer die unter A/B/C
beschriebenen Korrekturen. Je Ursache mindestens
eine positive Kontrolle, eine negative Kontrolle und eine zusaetzliche,
eigenstaendig hergeleitete Variante:

  A domain/zeitriss/save_validation.py + domain/zeitriss/save_correction.py:
     `resolvable_npc_ids` ist die EINE zentrale Domaenenregel fuer
     auflosbare `active_npc_ids`-Ziele (Roster-id ODER fester ITI-
     Hauskanon). Der scharfe Export-/Adoptionsgate-Pfad weist einen leeren
     String jetzt zurueck (Schematyp String allein schliesst ihn nicht
     aus). Beim Freistellen der GESAMTEN `active_npc_ids`-Liste fuer eine
     Laengenkuerzung muss die Menge der tatsaechlich auflosbar gebundenen
     ids VOR dem Korrekturversuch der Menge NACH dem Versuch entsprechen --
     eine zulaessige Dublettenbereinigung bleibt erlaubt, ein stiller
     inhaltlicher Austausch oder ein ersatzloses Entfernen wird Drift
     (HOLD).
  B core/store.py: der echte Folgezustand samt Veroeffentlichungsverweis
     wird fuer JEDES frische Mitglied bereits in PASS 1 gebildet, gegen
     das Schema validiert und auf Serialisierbarkeit geprueft -- ein
     fachlicher/struktureller Defekt an einem SPAETEREN Mitglied haelt den
     GESAMTEN Abschnitt, BEVOR fuer ein frueheres Mitglied geschrieben
     wurde.
  C core/store.py + ui/tui.py: der tatsaechliche Abschlusskontext (Tisch)
     bleibt Autoritaet -- Figur und zuletzt verbuchte Runde der Persona
     muessen den unabhaengigen Sollwerten entsprechen. Ein strukturell
     unerwarteter Persona-State (z.B. ein JSON-Array) haelt kontrolliert
     statt mit einem ungefangenen `AttributeError` abzubrechen. Vor einem
     privaten Gast-Write werden die nachweislich benoetigten Ziele
     (geteilt mit den tatsaechlichen Writern: Onboarding/Katalog/Figursave/
     optionaler eigener Persona-Speicher) auf bereits vorhandene Konflikte
     geprueft -- OHNE einen pauschalen Catch nach bereits begonnener
     Teilveroeffentlichung.

Reiner Testcode gegen echte Implementierungen -- keine Modellaufrufe, kein
Netz, keine Produktivdaten, echte Persistenz ausschliesslich im
synthetischen `tempfile`-Testverzeichnis. NICHT-TAUTOLOGISCH: jede
Assertion prueft tatsaechliches Produktverhalten; jeder hier gepruefte
Negativfall (und die zusaetzliche Variante) schlaegt auf dem ungepatchten
zuvor ungepatchten Stand nachweislich am Verhalten fehl (kein fehlender Import, keine
geaenderte Signatur). Standalone Assert-Skript (Repo-Konvention: `python3
-IB test_*.py`), zusaetzlich pytest-kompatibel (Funktionen beginnen mit
`test_`)."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
for _p in (str(_REPO_ROOT), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _full_v7_fixture import full_v7_save  # noqa: E402
from _section_completion_resume_fixtures import build_two_member_table, make_env  # noqa: E402

from mmo_sim.core import store  # noqa: E402
from mmo_sim.core.persona_state import PersonaStateStore  # noqa: E402
from mmo_sim.domain.zeitriss import catalog, onboarding, policy  # noqa: E402
from mmo_sim.domain.zeitriss import save_correction as domain_sc  # noqa: E402
from mmo_sim.domain.zeitriss import save_validation as sv  # noqa: E402
from mmo_sim.domain.zeitriss.policy import ZeitrissTableSizePolicy  # noqa: E402

import test_j3_entry_recovery_20261120 as j3  # noqa: E402
from test_r5_fix2_shared_screen_card_owner_binding_2026_11_07 import (  # noqa: E402
    TuiSession, _register_private_figure, _scripted_input,
)

_LEADER_CID, _GUEST_CID = "chrono-leader", "chrono-guest"
H, G = "leader_pk", "guest_pk"
_HV = policy.ZeitrissHarvestValidator()
_REAL_PS_SCHEMA = _REPO_ROOT / "internal" / "qa" / "fixtures" / "persona-state.schema.json"


def _files_snapshot(d: Path) -> dict[str, bytes]:
    if not d.exists():
        return {}
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}


# ---------------------------------------------------------------------------
# A -- resolvable_npc_ids als zentrale Domaenenregel (save_validation.py
# Export-/Adoptionsgate + save_correction.py Laengenkuerzung der gesamten
# aktiven Liste)
# ---------------------------------------------------------------------------

def _export_block(char_id: str, active_ids: list, roster: list | None = None) -> dict:
    block = full_v7_save(char_id, name="Probe")
    block["continuity"]["npc_roster"] = roster or []
    block["continuity"]["active_npc_ids"] = active_ids
    return block


def test_a1_house_canon_active_id_passes_export_gate():
    """Positivkontrolle: eine feste ITI-Hauskanon-id OHNE eigene
    Rosterzeile bleibt auf dem scharfen Export-/Adoptionsgate-Pfad
    weiterhin gueltig."""
    block = _export_block(_LEADER_CID, ["ITI-RENIER"])
    result = sv.validate_save_block(block, _LEADER_CID, check_export_gate=True)
    assert result.accepted, [e.message for e in result.binding_errors]


def test_a1_empty_active_id_string_rejected_on_export_gate():
    """Negativkontrolle (Reproduktion 'leerer ID-String'):
    ein leerer String in `active_npc_ids` ist schema-typgueltig (`type:
    string` schliesst die Laenge nicht aus), aber ohne Rosterzeile/Hauskanon
    kein gueltiger Verweis. Wird jetzt NICHT mehr stillschweigend
    uebergangen."""
    block = _export_block(_LEADER_CID, [""])
    result = sv.validate_save_block(block, _LEADER_CID, check_export_gate=True)
    assert not result.accepted, (
        "r10-Fix: ein leerer active_npc_ids-String darf den scharfen Export-/Adoptionsgate-Pfad "
        "nicht passieren"
    )
    codes = [e.code for e in result.binding_errors]
    assert "npc_roster_orphan_active_id" in codes, codes


def test_a1_empty_string_rejected_even_alongside_valid_house_canon_id():
    """Eigenstaendig hergeleitete Variante: ein gueltiger Hauskanon-Verweis
    NEBEN einem leeren String deckt den leeren String nicht mit ab -- genau
    EIN Bindungsfehler fuer genau den ungueltigen Eintrag."""
    block = _export_block(_LEADER_CID, ["ITI-RENIER", ""])
    result = sv.validate_save_block(block, _LEADER_CID, check_export_gate=True)
    assert not result.accepted
    codes = [e.code for e in result.binding_errors]
    assert codes.count("npc_roster_orphan_active_id") == 1, codes


def _drift_block(roster_ids: list[str], active: list[str]) -> dict:
    return {"continuity": {"npc_roster": [{"id": rid} for rid in roster_ids], "active_npc_ids": list(active)}}


_ACTIVE_CAP = frozenset({"/continuity/active_npc_ids"})


def test_a2_duplicate_removal_within_cap_overflow_is_not_drift():
    """Positivkontrolle: ueberlief `active_npc_ids` nur wegen einer
    Dublette (fuenf Eintraege, davon zwei gleich), bleibt die reine
    Entfernung der Dublette weiterhin erlaubt (keine neue
    Eindeutigkeitsregel, dieselbe gebundene Menge vor/nach)."""
    original = _drift_block(["N0", "N1", "N2", "N3"], ["N0", "N1", "N2", "N3", "N1"])
    corrected = _drift_block(["N0", "N1", "N2", "N3"], ["N0", "N1", "N2", "N3"])
    drift = domain_sc.detect_unjustified_drift(original, corrected, set(), structural_cap_paths=_ACTIVE_CAP)
    assert drift == [], drift


def test_a2_swap_real_active_member_for_known_inactive_one_is_drift():
    """Negativkontrolle (Reproduktion 'duplicate_switched'):
    der generische Cap-Nachfahren-Freifahrtschein deckte bisher auch einen
    stillen Austausch einer real gebundenen Person (N0) gegen eine andere,
    bekannte, aber bisher INAKTIVE id (N5) -- der vorherige Stand uebernahm diese Aenderung.
    Jetzt gilt: die Menge der auflosbar gebundenen ids weicht ab, Drift."""
    original = _drift_block(["N0", "N1", "N2", "N3", "N5"], ["N0", "N1", "N2", "N3", "N1"])
    corrected = _drift_block(["N0", "N1", "N2", "N3", "N5"], ["N5", "N1", "N2", "N3"])
    drift = domain_sc.detect_unjustified_drift(original, corrected, set(), structural_cap_paths=_ACTIVE_CAP)
    assert drift, "r10-Fix: ein stiller Austausch einer real gebundenen Person darf nicht unbemerkt durchgehen"
    assert any(d[0] == "/continuity/active_npc_ids" for d in drift), drift


def test_a2_five_distinct_real_bindings_removed_without_turn_holds():
    """Eigenstaendig hergeleitete Variante (Auslegung
    'five_removed'): fuenf tatsaechlich verschiedene aktive Bindungen ohne
    jede Dublette -- ein ersatzloses Entfernen einer davon ohne echten
    Spielzug bleibt bewusst HOLD (keine eigenmaechtige inhaltliche
    Auswahl in einem reinen Formatdialog)."""
    original = _drift_block(["N0", "N1", "N2", "N3", "N4"], ["N0", "N1", "N2", "N3", "N4"])
    corrected = _drift_block(["N0", "N1", "N2", "N3", "N4"], ["N0", "N1", "N2", "N3"])
    drift = domain_sc.detect_unjustified_drift(original, corrected, set(), structural_cap_paths=_ACTIVE_CAP)
    assert drift, (
        "r10-Fix (five_removed-Auslegung): das ersatzlose Entfernen einer von fuenf "
        "echten Bindungen muss HOLD bleiben"
    )


# ---------------------------------------------------------------------------
# B -- der echte Folgezustand wird VOR dem ersten Write fuer IRGENDEIN
# Mitglied gebildet/validiert (core/store.py)
# ---------------------------------------------------------------------------

def _build_b_table(env, table_id: str):
    ps_store = PersonaStateStore(schema_path=_REAL_PS_SCHEMA)
    lobby = store.Lobby(env.run_dir, table_size_policy=ZeitrissTableSizePolicy())
    lobby.join(H)
    lobby.join(G)
    table, derivation = store.create_table_from_offer_log(
        lobby, table_id,
        offer_log_events=[
            {"type": "offer", "id": "o1", "from": H, "wants": [G]},
            {"type": "consent", "offer_id": "o1", "from": G, "accept": True},
        ],
        chrononaut_ids={H: _LEADER_CID, G: _GUEST_CID},
    )
    assert table is not None, derivation
    return lobby, table, ps_store


def _valid_persona_state(pk: str, char_id: str) -> dict:
    return {
        "v": 2, "persona_key": pk, "real_name": pk, "archetype": "Testarchetyp",
        "play_style": "Teststil", "charwunsch": "Testwunsch",
        "plays_char": {"save_file": f"{pk}.json", "character_id": char_id, "name": "N", "callsign": "N"},
        "rounds_played": 0,
    }


def test_b_pos_clean_two_member_resume_completes_with_real_schema():
    """Positivkontrolle: ein regulaerer, unkorrumpierter Zweierabschluss mit
    dem ECHTEN Persona-State-Schema (nicht dem laxen Testdummy) muss trotz
    der neuen Vorab-Bildung/-Validierung weiterhin normal schreiben."""
    with tempfile.TemporaryDirectory() as td:
        env = make_env(Path(td))
        lobby, table, ps = _build_b_table(env, "t-r10-b-clean")
        ps.save_state(H, _valid_persona_state(H, _LEADER_CID), states_dir=env.states_dir)
        ps.save_state(G, _valid_persona_state(G, _GUEST_CID), states_dir=env.states_dir)
        comp = store.complete_section(
            lobby, table, "t-r10-b-clean-section", {H: full_v7_save(_LEADER_CID), G: full_v7_save(_GUEST_CID)},
            env.states_dir, "2026-12-30", _HV, ps,
        )
    assert comp.success and comp.written and comp.missing == [], comp


def test_b_neg_invalid_later_member_future_state_holds_before_any_write():
    """Negativkontrolle (Reproduktion 'goals=[1]'): G
    (zweites/nicht-fuehrendes Mitglied) traegt bereits VOR dieser Runde
    einen strukturellen Altdefekt (`goals` mit einem nicht-stringfoermigen
    Eintrag) -- der echte Folgezustand bleibt dadurch invalide. Der vorherige Stand schreibt
    H's Current/Version/State/Guard bereits, BEVOR G's `save_state`
    (eigene Schemapruefung) mit `ValidationError` ungefangen abbricht."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = _build_b_table(env, "t-r10-b-badgoals")
        ps.save_state(H, _valid_persona_state(H, _LEADER_CID), states_dir=env.states_dir)
        bad_state = _valid_persona_state(G, _GUEST_CID)
        bad_state["goals"] = [1]
        (env.states_dir / f"{G}.json").write_text(json.dumps(bad_state), encoding="utf-8")
        direct_h = env.run_dir / "current_saves" / f"{H}.json"
        try:
            comp = store.complete_section(
                lobby, table, "t-r10-b-badgoals-section",
                {H: full_v7_save(_LEADER_CID), G: full_v7_save(_GUEST_CID)},
                env.states_dir, "2026-12-30", _HV, ps,
            )
            result, error = comp.success, None
        except Exception as exc:  # noqa: BLE001 -- Negativkontrolle misst genau dies
            result, error = None, type(exc).__name__
        h_written = direct_h.exists()
    assert error is None, (
        f"r10-Fix: ein defekter Folgezustand eines SPAETEREN Mitglieds darf nicht als ungefangene "
        f"Exception entkommen: {error}"
    )
    assert result is False, "Abschnitt muss haltend bleiben"
    assert not h_written, "kein Teilschreibvorgang fuer H, bevor G's Folgezustand als defekt erkannt wird"


def test_b_variant_null_summary_in_later_member_holds_before_any_write():
    """Eigenstaendig hergeleitete Variante (Reproduktion
    'summary=null'): ANDERER Fehlermodus als oben -- `update_state`s
    eigener `summary.setdefault(...)` wirft `AttributeError` auf einem
    bereits vorhandenen `summary: null`, NICHT eine Schema-Validierung.
    Derselbe Vertrag (vor dem ersten Write fuer IRGENDEIN Mitglied
    gebildet/geprueft) muss auch diesen Fehlermodus abdecken."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = _build_b_table(env, "t-r10-b-badsummary")
        ps.save_state(H, _valid_persona_state(H, _LEADER_CID), states_dir=env.states_dir)
        bad_state = _valid_persona_state(G, _GUEST_CID)
        bad_state["summary"] = None
        (env.states_dir / f"{G}.json").write_text(json.dumps(bad_state), encoding="utf-8")
        direct_h = env.run_dir / "current_saves" / f"{H}.json"
        try:
            comp = store.complete_section(
                lobby, table, "t-r10-b-badsummary-section",
                {H: full_v7_save(_LEADER_CID), G: full_v7_save(_GUEST_CID)},
                env.states_dir, "2026-12-30", _HV, ps,
            )
            result, error = comp.success, None
        except Exception as exc:  # noqa: BLE001
            result, error = None, type(exc).__name__
        h_written = direct_h.exists()
    assert error is None, f"r10-Fix: 'summary=null' darf nicht als ungefangene Exception entkommen: {error}"
    assert result is False, "Abschnitt muss haltend bleiben"
    assert not h_written, "kein Teilschreibvorgang fuer H, bevor G's Folgezustand als defekt erkannt wird"


# ---------------------------------------------------------------------------
# C -- Tisch bleibt Autoritaet, strukturell unerwarteter Persona-State haelt
# kontrolliert, vorab erkennbare private Zielkonflikte werden VOR dem
# ersten Write erkannt (core/store.py + ui/tui.py)
# ---------------------------------------------------------------------------

def _guest_writeback_scenario(td: Path, section_id: str, corrupt: str | None) -> dict:
    root = td
    env = make_env(root)
    lobby, table, ps = build_two_member_table(env, table_id=section_id + "-t")
    j3.write_test_profile(env.run_dir)
    host = TuiSession(
        root / "host", root / "catalog", H, run_dir=env.run_dir, states_dir=env.states_dir,
        schema_path=root / "schema.json", input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
    )
    guest_lines: list[str] = []
    guest_path = root / G
    _register_private_figure(guest_path / "onboard", guest_path / "cat", G, _GUEST_CID)
    guest_term = TuiSession(
        guest_path / "onboard", guest_path / "cat", G, host_capable=False,
        input_fn=_scripted_input(["2"]), print_fn=guest_lines.append,
    )
    host.register_guest_terminal(G, guest_term)
    blocks = {H: full_v7_save(_LEADER_CID, name="Host"), G: full_v7_save(_GUEST_CID, name="Guest")}
    comp = store.complete_section(lobby, table, section_id, blocks, env.states_dir, "2026-12-30", _HV, ps)
    assert comp.success, comp
    final_out = store.finalize_section_after_reflection(
        lobby, table, section_id, persona_state_store=ps, states_dir=env.states_dir,
    )
    assert final_out.success, final_out
    state_path = env.states_dir / f"{G}.json"
    if corrupt == "host_other_cid":
        st = json.loads(state_path.read_text())
        st["plays_char"]["character_id"] = _LEADER_CID
        state_path.write_text(json.dumps(st))
    elif corrupt == "history_other":
        st = json.loads(state_path.read_text())
        st["round_history"][str(st["rounds_played"])]["mission"] = "andere-section"
        state_path.write_text(json.dumps(st))
    elif corrupt == "state_list":
        state_path.write_text(json.dumps([]))
    context = (table.table_id, section_id, tuple(table.members), dict(table.chrononaut_ids))
    error = None
    try:
        host._writeback_registered_guest_saves(final_out.members_completed, context=context)
    except Exception as exc:  # noqa: BLE001 -- misst genau, ob dies (nicht) geschieht
        error = type(exc).__name__
    host._print_section_completion_card(guest_term, G, G in final_out.members_completed)
    joined = "\n".join(guest_lines)
    guest_final = onboarding.peek(guest_path / "onboard", G).final_save
    return dict(
        error=error,
        guest_green="Gueltiger neuer Spielstand gespeichert" in joined,
        guest_says_no_save="kein neuer eigener Save" in joined,
        guest_unchanged=guest_final != blocks[G],
    )


def test_c_pos_clean_guest_identity_writeback_succeeds():
    """Positivkontrolle: ein unkorrumpierter Gastabschluss uebernimmt den
    frischen Stand weiterhin normal in den privaten Bestand."""
    with tempfile.TemporaryDirectory() as td:
        row = _guest_writeback_scenario(Path(td), "t-r10-c-clean-section", None)
    assert row["error"] is None and row["guest_green"] and not row["guest_says_no_save"], row


def test_c_neg_host_other_character_id_rejected_not_silently_accepted():
    """Negativkontrolle (Reproduktion 'host_other_cid'):
    die Persona-Historie des Gasts bindet auf eine ANDERE Figur als die am
    Tisch tatsaechlich gespielte -- der vorherige Stand schrieb trotzdem privat und meldete
    gruen (der Tisch wurde nicht gegengeprueft). Jetzt: abgelehnt."""
    with tempfile.TemporaryDirectory() as td:
        row = _guest_writeback_scenario(Path(td), "t-r10-c-othercid-section", "host_other_cid")
    assert not row["guest_green"], (
        f"r10-Fix: eine auf eine fremde Figur gebundene Persona-Historie darf nicht akzeptiert werden: {row}"
    )
    assert row["guest_says_no_save"] and row["guest_unchanged"], row


def test_c_variant_history_mission_mismatch_rejected():
    """Eigenstaendig hergeleitete Variante (Reproduktion
    'history_other'): dieselbe Figur, aber die zuletzt verbuchte Runde
    traegt eine ANDERE Abschnitts-ID als der tatsaechlich abgeschlossene
    Tisch -- muss ebenso abgelehnt werden wie ein Figurwechsel."""
    with tempfile.TemporaryDirectory() as td:
        row = _guest_writeback_scenario(Path(td), "t-r10-c-otherhist-section", "history_other")
    assert not row["guest_green"], (
        f"r10-Fix: eine abweichende zuletzt verbuchte Mission darf nicht akzeptiert werden: {row}"
    )
    assert row["guest_says_no_save"] and row["guest_unchanged"], row


def test_c_variant_list_shaped_persona_state_holds_without_crashing_writeback():
    """Weitere eigenstaendig hergeleitete Variante (Reproduktion
    'state_list'): die Host-Persona des Gasts ist gueltiges
    JSON, aber ein Array statt eines Objekts -- der vorherige Stand bricht mit
    `AttributeError` (`state.get(...)` auf einer Liste) ab, BEVOR
    `_last_private_writeback_rejected` gesetzt wird, wodurch die Karte
    trotz NIE geschriebenem privatem Stand faelschlich 'gespeichert'
    meldet. Jetzt: kontrolliert als nicht verfuegbar behandelt."""
    with tempfile.TemporaryDirectory() as td:
        row = _guest_writeback_scenario(Path(td), "t-r10-c-statelist-section", "state_list")
    assert row["error"] is None, f"r10-Fix: darf nicht als ungefangene Exception entkommen: {row}"
    assert not row["guest_green"] and row["guest_says_no_save"], row


def test_c_variant_preexisting_corrupt_catalog_index_rejected_before_any_private_write():
    """Weitere eigenstaendig hergeleitete Variante (Reproduktion
    'catalog_bad'): der private Katalogindex des Gasts ist
    bereits VOR diesem Lauf strukturell defekt. Der vorherige Stand schreibt bereits
    Onboarding+Figursave, BEVOR `catalog.register` am defekten Index mit
    `JSONDecodeError` ungefangen abbricht (Teilveroeffentlichung). Jetzt:
    der Konflikt wird VOR dem ersten Write fuer diesen Gast erkannt --
    weder Onboarding noch der Index werden angefasst."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = build_two_member_table(env, table_id="t-r10-c-catbad")
        j3.write_test_profile(env.run_dir)
        host = TuiSession(
            root / "host", root / "catalog", H, run_dir=env.run_dir, states_dir=env.states_dir,
            schema_path=root / "schema.json", input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
        )
        guest_path = root / G
        _register_private_figure(guest_path / "onboard", guest_path / "cat", G, _GUEST_CID)
        guest_term = TuiSession(
            guest_path / "onboard", guest_path / "cat", G, host_capable=False,
            input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
        )
        host.register_guest_terminal(G, guest_term)
        catalog_index = catalog._path(guest_path / "cat", G)
        catalog_index.write_bytes(b"[")  # bereits VOR dem Lauf strukturell defekt
        onboard_before = _files_snapshot(guest_path / "onboard")
        blocks = {H: full_v7_save(_LEADER_CID, name="Host"), G: full_v7_save(_GUEST_CID, name="Guest")}
        comp = store.complete_section(
            lobby, table, "t-r10-c-catbad-section", blocks, env.states_dir, "2026-12-30", _HV, ps,
        )
        assert comp.success, comp
        final_out = store.finalize_section_after_reflection(
            lobby, table, "t-r10-c-catbad-section", persona_state_store=ps, states_dir=env.states_dir,
        )
        assert final_out.success, final_out
        context = (table.table_id, "t-r10-c-catbad-section", tuple(table.members), dict(table.chrononaut_ids))
        error = None
        try:
            host._writeback_registered_guest_saves(final_out.members_completed, context=context)
        except Exception as exc:  # noqa: BLE001
            error = type(exc).__name__
        onboard_after = _files_snapshot(guest_path / "onboard")
        catalog_after = catalog_index.read_bytes()
    assert error is None, f"kein ungefangener Fehler nach einem Teilveroeffentlichungsversuch: {error}"
    assert onboard_before == onboard_after, "kein Teilschreibvorgang im Onboarding bei vorab defektem Katalogindex"
    assert catalog_after == b"[", "der bereits defekte Katalogindex bleibt bytegleich (keine stille Reparatur)"


def _run_all() -> int:
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for fn in fns:
        fn()
        passed += 1
        print(f"OK {fn.__name__}")
    print(f"{passed} Tests gruen.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_run_all())
