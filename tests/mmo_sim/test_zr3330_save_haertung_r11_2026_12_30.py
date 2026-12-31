#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_save_haertung_r11_2026_12_30.py --
Regressionen für die Save-Korrektur, die Vorbereitung des Abschlussplans
und das private Rückschreiben registrierter Gäste. Synthetische Daten in
eigenen temporären Verzeichnissen. Standalone mit python3 -IB ausführbar.
"""
from __future__ import annotations

import copy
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
from _section_completion_resume_fixtures import make_env  # noqa: E402

from mmo_sim.core import store  # noqa: E402
from mmo_sim.core.persona_state import PersonaStateStore  # noqa: E402
from mmo_sim.domain.zeitriss import onboarding  # noqa: E402
from mmo_sim.domain.zeitriss import save_correction as domain_sc  # noqa: E402
from mmo_sim.domain.zeitriss.policy import ZeitrissTableSizePolicy  # noqa: E402

import test_zr3330_save_haertung_r7_2026_12_29 as flow  # noqa: E402
import test_j3_entry_recovery_20261120 as j3  # noqa: E402
import test_zr3330_save_haertung_r10_2026_12_30 as r10t  # noqa: E402
from test_r5_fix2_shared_screen_card_owner_binding_2026_11_07 import (  # noqa: E402
    TuiSession, _register_private_figure, _scripted_input,
)

H, G = r10t.H, r10t.G
_LEADER_CID, _GUEST_CID = r10t._LEADER_CID, r10t._GUEST_CID
_HV = r10t._HV
_REAL_PS_SCHEMA = r10t._REAL_PS_SCHEMA


def _files_snapshot(d: Path) -> dict[str, bytes]:
    if not d.exists():
        return {}
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}


# ---------------------------------------------------------------------------
# A -- beim Kuerzen NUR der aktiven Liste bleibt eine erhaltene Rosterzeile
# inhaltlich UNVERAENDERT (typgerecht, core/_json_values.py)
# ---------------------------------------------------------------------------

def _active_only_overflow_block(roster_rows: list[dict], active: list[str]) -> dict:
    return {"continuity": {"npc_roster": roster_rows, "active_npc_ids": list(active)}}


def test_a_pos_duplicate_removal_with_reordered_keys_is_not_drift():
    """Positivkontrolle: ueberlief `active_npc_ids` nur wegen einer Dublette,
    bleibt die reine Dublettenentfernung weiterhin erlaubt -- auch wenn eine
    erhaltene Rosterzeile ihre Objektschluessel in anderer Reihenfolge
    traegt (gleicher Inhalt, nur umsortiert bleibt zulaessig, kein
    Fehlalarm)."""
    original = _active_only_overflow_block(
        [{"id": "N0", "bond": 1, "status": "attached"}, {"id": "N1", "bond": 2, "status": "attached"}],
        ["N0", "N1", "N0"],
    )
    corrected = _active_only_overflow_block(
        [{"status": "attached", "bond": 1, "id": "N0"}, {"id": "N1", "bond": 2, "status": "attached"}],
        ["N0", "N1"],
    )
    drift = domain_sc.detect_unjustified_drift(original, corrected, set(), structural_cap_paths=r10t._ACTIVE_CAP)
    assert drift == [], drift


def test_a_neg_bool_vs_number_on_retained_row_is_drift_even_without_roster_cap():
    """Negativkontrolle (Reproduktion 'bond 1 -> true'): dieselbe reine
    Dublettenentfernung, aber eine erhaltene Rosterzeile tauscht `bond` von
    der Zahl `1` zum Wahrheitswert `true`. r10 uebersieht das, solange NUR
    `active_npc_ids` (nicht `npc_roster` selbst) den strukturellen Cap
    ueberlief -- der Inhaltsvergleich lief fuer diesen Fall nie an.
    """
    original = _active_only_overflow_block(
        [{"id": "N0", "bond": 1, "status": "attached"}, {"id": "N1", "bond": 2, "status": "attached"}],
        ["N0", "N1", "N0"],
    )
    corrected = _active_only_overflow_block(
        [{"id": "N0", "bond": True, "status": "attached"}, {"id": "N1", "bond": 2, "status": "attached"}],
        ["N0", "N1"],
    )
    drift = domain_sc.detect_unjustified_drift(original, corrected, set(), structural_cap_paths=r10t._ACTIVE_CAP)
    assert drift, (
        "r11-Fix: ein Wahrheitswert-Tausch (bond 1 -> true) an einer erhaltenen Rosterzeile muss "
        "auch bei reinem Active-Listen-Ueberlauf Drift auswerfen"
    )
    assert any(d[0] == "<retained_npc_mutated:N0>" for d in drift), drift


def test_a_variant_empty_list_to_empty_object_on_retained_row_is_drift():
    """Eigenstaendig hergeleitete Variante (Reproduktion 'Form leerer
    Container'): dieselbe reine Dublettenentfernung, aber eine erhaltene
    Rosterzeile wechselt ein leeres Array (`hooks: []`) in ein leeres
    Objekt (`hooks: {}`) -- andere Fehlerklasse als der Wahrheitswerttausch
    oben (hier waere sogar ein roher `!=`-Vergleich bereits ausreichend,
    WENN er ueberhaupt liefe -- genau DAS tat er bei reinem
    Active-Listen-Ueberlauf auf r10 nicht)."""
    original = _active_only_overflow_block(
        [{"id": "N0", "bond": 1, "hooks": []}, {"id": "N1", "bond": 2, "hooks": []}],
        ["N0", "N1", "N0"],
    )
    corrected = _active_only_overflow_block(
        [{"id": "N0", "bond": 1, "hooks": {}}, {"id": "N1", "bond": 2, "hooks": []}],
        ["N0", "N1"],
    )
    drift = domain_sc.detect_unjustified_drift(original, corrected, set(), structural_cap_paths=r10t._ACTIVE_CAP)
    assert drift, (
        "r11-Fix: ein Formwechsel leerer Container ([] -> {}) an einer erhaltenen Rosterzeile muss "
        "auch bei reinem Active-Listen-Ueberlauf Drift auswerfen"
    )
    assert any(d[0] == "<retained_npc_mutated:N0>" for d in drift), drift


# ---------------------------------------------------------------------------
# B -- JEDER frische Mitgliedsblock muss VOR dem point-of-no-return
# (Plan-Pin/erster Write) als UTF-8 kodierbar nachgewiesen sein
# (core/store.py:complete_section)
# ---------------------------------------------------------------------------

def _run_b_scenario(td: Path, section_id: str, member_names: dict[str, str]) -> dict:
    root = td
    env = make_env(root)
    lobby, table, ps = r10t._build_b_table(env, section_id + "-t")
    ps.save_state(H, r10t._valid_persona_state(H, _LEADER_CID), states_dir=env.states_dir)
    ps.save_state(G, r10t._valid_persona_state(G, _GUEST_CID), states_dir=env.states_dir)
    blocks = {
        H: full_v7_save(_LEADER_CID, name=member_names[H]),
        G: full_v7_save(_GUEST_CID, name=member_names[G]),
    }
    if "_g_note" in member_names:
        # Direkt am bereits gebauten, schema-vollstaendigen Block mutieren --
        # `full_v7_save`s `**character_overrides` landen sonst (falsch) IM
        # Figureneintrag, nicht auf Root-Ebene bei `logs.notes`.
        blocks[G]["logs"]["notes"] = [member_names["_g_note"]]
    direct_h = env.run_dir / "current_saves" / f"{H}.json"
    plan_path = store._completion_plan_path_for_read(env.run_dir, section_id)
    error = None
    try:
        comp = store.complete_section(
            lobby, table, section_id, blocks, env.states_dir, "2026-12-30", _HV, ps,
        )
        result, reason = comp.success, comp.reason
    except Exception as exc:  # noqa: BLE001 -- Negativkontrolle misst genau dies
        result, reason, error = None, None, type(exc).__name__
    return dict(
        error=error, result=result, reason=reason,
        plan_exists=plan_path.exists(),
        plan_empty=plan_path.exists() and plan_path.read_bytes() == b"",
        decision=(store.read_table_decision(env.run_dir, table.table_id) or {}).get("decision"),
        h_written=direct_h.exists(),
    )


def test_b_pos_full_valid_emoji_in_member_name_completes_normally():
    """Positivkontrolle: ein VOLLSTAENDIGES, gueltig kodierbares Unicode-
    Emoji (kein einzelnes Surrogat-Fragment) im Figurennamen laeuft normal
    durch -- die neue Kodierbarkeitspruefung darf gueltiges Unicode nicht
    ablehnen."""
    with tempfile.TemporaryDirectory() as td:
        row = _run_b_scenario(Path(td), "t-r11-b-emoji", {H: "Host", G: "Figur \U0001F331"})
    assert row["error"] is None, row
    assert row["result"] is True, row
    assert row["h_written"], row


def test_b_neg_lone_surrogate_in_member_name_holds_whole_section_before_any_write():
    """Negativkontrolle (Reproduktion 'Surrogat-Escape im Namen'): ein
    EINZELNES Surrogat-Fragment (`\\ud83c`) im Namen von G (NICHT dem
    zuerst verarbeiteten H) ist schema-typgueltig (`str`), aber nicht als
    UTF-8 kodierbar. r10 erkennt das NICHT vor dem Plan-Pin -- der
    anschliessende `write_text` bricht NACH dem bereits durabel gesetzten
    `plan_committed`-Entscheid mit einem ungefangenen `UnicodeEncodeError`
    ab und hinterlaesst eine LEERE Plandatei; H's eigener Direktstand ist
    zu diesem Zeitpunkt noch nicht geschrieben (das kommt erst in
    `_resume_and_harvest`, danach), ABER der Tisch bleibt durabel auf einen
    Plan gebunden, den es nie geben wird."""
    with tempfile.TemporaryDirectory() as td:
        row = _run_b_scenario(Path(td), "t-r11-b-surrogate", {H: "Host", G: "Figur \ud83c"})
    assert row["error"] is None, (
        f"r11-Fix: ein einzelnes Surrogat-Fragment in einem Mitgliedsblock darf nicht als "
        f"ungefangene Ausnahme entkommen: {row}"
    )
    assert row["result"] is False, "Abschnitt muss haltend bleiben"
    assert row["decision"] != "plan_committed", f"kein durabler Plan-Pin auf einen nie geschriebenen Plan: {row}"
    assert not row["plan_exists"], f"keine (erst recht keine leere) Plandatei vor jeder Pruefung: {row}"


def test_b_variant_lone_surrogate_in_nested_notes_field_holds_too():
    """Eigenstaendig hergeleitete Variante: dasselbe Surrogat-Fragment,
    diesmal NICHT im offensichtlichen `name`-Feld, sondern tief
    verschachtelt in `logs.notes[0]` von G -- belegt, dass die Pruefung den
    GESAMTEN Block rekursiv erfasst (ein ganzer `json.dumps(...).encode(
    'utf-8')` je Mitglied), nicht nur ein einzelnes bekanntes Feld."""
    with tempfile.TemporaryDirectory() as td:
        row = _run_b_scenario(
            Path(td), "t-r11-b-surrogate-nested", {H: "Host", G: "Figur", "_g_note": "Spur \ud83c"},
        )
    assert row["error"] is None, (
        f"r11-Fix: ein Surrogat-Fragment in EINEM BELIEBIGEN verschachtelten Feld darf nicht als "
        f"ungefangene Ausnahme entkommen: {row}"
    )
    assert row["result"] is False, "Abschnitt muss haltend bleiben"
    assert row["decision"] != "plan_committed", f"kein durabler Plan-Pin auf einen nie geschriebenen Plan: {row}"
    assert not row["plan_exists"], f"keine (erst recht keine leere) Plandatei vor jeder Pruefung: {row}"


# ---------------------------------------------------------------------------
# C -- nur der tatsaechlich betroffene Gast haelt (sein privater Bestand
# bleibt bytegleich), ein unbeteiligter weiterer Gast bleibt unberuehrt
# (ui/tui.py:_private_guest_write_conflict + core/store.py)
# ---------------------------------------------------------------------------

_G1, _G2 = "guest1_pk", "guest2_pk"
_G1_CID, _G2_CID = "chrono-guest1", "chrono-guest2"
_C_HOST, _C_HOST_CID = "chronohost_pk", "chrono-host"


def _build_c_table(env, table_id: str):
    ps_store = PersonaStateStore(schema_path=_REAL_PS_SCHEMA)
    lobby = store.Lobby(env.run_dir, table_size_policy=ZeitrissTableSizePolicy())
    lobby.join(_C_HOST)
    lobby.join(_G1)
    lobby.join(_G2)
    table, derivation = store.create_table_from_offer_log(
        lobby, table_id,
        offer_log_events=[
            {"type": "offer", "id": "o1", "from": _C_HOST, "wants": [_G1, _G2]},
            {"type": "consent", "offer_id": "o1", "from": _G1, "accept": True},
            {"type": "consent", "offer_id": "o1", "from": _G2, "accept": True},
        ],
        chrononaut_ids={_C_HOST: _C_HOST_CID, _G1: _G1_CID, _G2: _G2_CID},
    )
    assert table is not None, derivation
    return lobby, table, ps_store


def _two_guest_scenario(td: Path, section_id: str, *, block_g1_next_version: bool, run_id: str | None = None) -> dict:
    root = td
    env = make_env(root)
    lobby, table, ps = _build_c_table(env, table_id=section_id + "-t")
    for pk, cid in ((_C_HOST, _C_HOST_CID), (_G1, _G1_CID), (_G2, _G2_CID)):
        ps.save_state(pk, r10t._valid_persona_state(pk, cid), states_dir=env.states_dir)
    j3.write_test_profile(env.run_dir)
    host = TuiSession(
        root / "host", root / "catalog", _C_HOST, run_dir=env.run_dir, states_dir=env.states_dir,
        schema_path=root / "schema.json", input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
    )
    guest_run = {_G1: root / _G1 / "run", _G2: root / _G2 / "run"}
    guest_states = {_G1: root / _G1 / "states", _G2: root / _G2 / "states"}
    for gid, cid in ((_G1, _G1_CID), (_G2, _G2_CID)):
        gpath = root / gid
        _register_private_figure(gpath / "onboard", gpath / "cat", gid, cid)
        term = TuiSession(
            gpath / "onboard", gpath / "cat", gid, host_capable=False,
            run_dir=guest_run[gid], states_dir=guest_states[gid], schema_path=_REAL_PS_SCHEMA,
            input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
        )
        host.register_guest_terminal(gid, term)

    # G1 hat bereits eine private Version 0001 mit eigenem Persona-Speicher.
    g1_ps = PersonaStateStore(schema_path=_REAL_PS_SCHEMA)
    g1_ps.save_state(_G1, r10t._valid_persona_state(_G1, _G1_CID), states_dir=guest_states[_G1])
    seed_block_g1 = full_v7_save(_G1_CID, name="Guest1Seed", level=1)
    store.publish_current_save(guest_run[_G1], _G1, seed_block_g1, g1_ps, guest_states[_G1])

    if run_id is not None:
        (guest_run[_G1] / "run_id.json").write_text(json.dumps({"run_id": run_id}), encoding="utf-8")
    if block_g1_next_version:
        # Das wirklich benoetigte naechste Versionsziel (.0002.json.tmp)
        # ist unmittelbar vor dem privaten Rueckschreiben als Verzeichnis
        # belegt.
        versions_dir = guest_run[_G1] / "current_saves" / f"{_G1}__versions"
        (versions_dir / ".0002.json.tmp").mkdir(parents=True)

    blocks = {
        _C_HOST: full_v7_save(_C_HOST_CID, name="Host"),
        _G1: full_v7_save(_G1_CID, name="Guest1New", level=2),
        _G2: full_v7_save(_G2_CID, name="Guest2New"),
    }
    comp = store.complete_section(lobby, table, section_id, blocks, env.states_dir, "2026-12-30", _HV, ps)
    assert comp.success, comp
    final_out = store.finalize_section_after_reflection(
        lobby, table, section_id, persona_state_store=ps, states_dir=env.states_dir,
    )
    assert final_out.success, final_out
    context = (table.table_id, section_id, tuple(table.members), dict(table.chrononaut_ids))

    g1_onboard_before = _files_snapshot(root / _G1 / "onboard")
    g1_cat_before = _files_snapshot(root / _G1 / "cat")
    g1_run_before = _files_snapshot(guest_run[_G1])
    g1_states_before = _files_snapshot(guest_states[_G1])

    error = None
    try:
        host._writeback_registered_guest_saves(final_out.members_completed, context=context)
    except Exception as exc:  # noqa: BLE001 -- misst genau, ob dies (nicht) geschieht
        error = type(exc).__name__

    g1_onboard_after = _files_snapshot(root / _G1 / "onboard")
    g1_cat_after = _files_snapshot(root / _G1 / "cat")
    g1_run_after = _files_snapshot(guest_run[_G1])

    g2_final = onboarding.peek(root / _G2 / "onboard", _G2).final_save
    g1_direct_path = guest_run[_G1] / "current_saves" / f"{_G1}.json"
    g1_direct_matches_new = (
        g1_direct_path.exists() and json.loads(g1_direct_path.read_text(encoding="utf-8")) == blocks[_G1]
    )

    return dict(
        error=error,
        g1_private_unchanged=(
            g1_onboard_before == g1_onboard_after
            and g1_cat_before == g1_cat_after
            and g1_run_before == g1_run_after
            and g1_states_before == _files_snapshot(guest_states[_G1])
        ),
        g1_direct_matches_new=g1_direct_matches_new,
        g2_final_matches_new=(
            g2_final == blocks[_G2] and store.load_current_save(
                guest_run[_G2], _G2, PersonaStateStore(_REAL_PS_SCHEMA), states_dir=guest_states[_G2],
            ) == blocks[_G2]
        ),
    )


def test_c_pos_two_healthy_guests_both_get_their_new_version():
    """Positivkontrolle: ohne jeden vorab erkennbaren Zielkonflikt uebernehmen
    BEIDE registrierten Gaeste ihre frische Version in den privaten
    Bestand -- die neue Zielpruefung darf den gesunden Zweiergast-Fall
    nicht beeintraechtigen."""
    with tempfile.TemporaryDirectory() as td:
        row = _two_guest_scenario(Path(td), "t-r11-c-clean", block_g1_next_version=False)
    assert row["error"] is None, row
    assert row["g1_direct_matches_new"], row
    assert row["g2_final_matches_new"], row


def test_c_neg_blocked_version_target_holds_only_affected_guest_not_the_healthy_one():
    """Negativkontrolle: G1s naechstes Versionsziel .0002.json.tmp ist
    als Verzeichnis belegt. r10 prueft dieses Ziel in
    `_private_guest_write_conflict` NICHT, schreibt Onboarding/Katalog/
    Direktdatei fuer G1 trotzdem NEU (Teilveroeffentlichung, Versions-
    zeiger bleibt alt) UND die aus der Versionsanlage entkommende Ausnahme
    ueberspringt den vollkommen gesunden G2 komplett (kein Rueckschreiben
    fuer G2 in DIESEM Aufruf)."""
    with tempfile.TemporaryDirectory() as td:
        row = _two_guest_scenario(Path(td), "t-r11-c-blocked", block_g1_next_version=True)
    assert row["error"] is None, (
        f"r11-Fix: ein vorab erkennbarer privater Zielkonflikt fuer G1 darf nicht als ungefangene "
        f"Ausnahme entkommen und G2 mitreissen: {row}"
    )
    assert row["g1_private_unchanged"], (
        f"r11-Fix: G1's privater Bestand muss bei einem vorab erkennbaren Konflikt bytegleich bleiben "
        f"(kein Teilschreibvorgang): {row}"
    )
    assert row["g2_final_matches_new"], (
        f"r11-Fix: der unbeteiligte, gesunde G2 muss unabhaengig von G1's Konflikt seine neue "
        f"Version uebernehmen: {row}"
    )


def test_c_variant_stale_bool_level_does_not_legitimize_reusing_old_version():
    """Eigenstaendig hergeleitete Variante (Reproduktion 'lvl=true vs
    lvl=1'): die hoechste vorhandene private Version traegt `lvl: true`
    (Altlast), die neue, gueltige Fassung traegt `lvl: 1` -- Python-
    Gleichheit haelt beides fuer gleich (`True == 1`), r10s `publish_
    current_save` legt deshalb KEINE neue Version an und bindet den
    State-Zeiger weiterhin auf die ALTE, falsch typisierte Fassung. Die
    Gegenprobe zeigt gleichzeitig, dass eine WIRKLICH identische Version
    weiterhin KEINE zusaetzliche Versionsdatei erzeugt (keine Ueber-
    haertung)."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        run_dir, states_dir = root / "run", root / "states"
        ps = PersonaStateStore(schema_path=_REAL_PS_SCHEMA)
        ps.save_state(_G1, r10t._valid_persona_state(_G1, _G1_CID), states_dir=states_dir)
        versions_dir = run_dir / "current_saves" / f"{_G1}__versions"

        old_block = full_v7_save(_G1_CID, name="Alt")
        old_block["characters"][0]["lvl"] = True
        store.publish_current_save(run_dir, _G1, old_block, ps, states_dir)
        after_first = sorted(p.stem for p in versions_dir.glob("*.json") if p.stem.isdigit())
        assert after_first == ["0001"], after_first

        # Gegenprobe: WIRKLICH identische erneute Publikation legt keine
        # zweite Version an (unveraendertes, erwuenschtes Dedup-Verhalten).
        store.publish_current_save(run_dir, _G1, old_block, ps, states_dir)
        after_dup = sorted(p.stem for p in versions_dir.glob("*.json") if p.stem.isdigit())
        assert after_dup == ["0001"], after_dup

        new_block = full_v7_save(_G1_CID, name="Alt")
        new_block["characters"][0]["lvl"] = 1
        store.publish_current_save(run_dir, _G1, new_block, ps, states_dir)
        after_second = sorted(p.stem for p in versions_dir.glob("*.json") if p.stem.isdigit())
        state_after = ps.load_state(_G1, states_dir=states_dir)
        new_version_lvl = json.loads((versions_dir / "0002.json").read_text())["characters"][0]["lvl"] \
            if (versions_dir / "0002.json").exists() else None
    assert after_second == ["0001", "0002"], (
        f"r11-Fix: lvl=true (alt) vs lvl=1 (neu) ist keine Legitimation, die alte Fassung erneut zu "
        f"binden -- eine echte neue Version muss entstehen: {after_second}"
    )
    assert state_after[store._CURRENT_SAVE_REF_FIELD]["seq"] == 2, state_after
    assert type(new_version_lvl) is int and new_version_lvl == 1, new_version_lvl



def test_active_list_correction_preserves_anonymous_rows():
    original = flow._roster_block(flow._LEADER_CID, n=6)
    original["continuity"]["active_npc_ids"] = ["N0", "N1", "N2", "N3", "N1"]
    rows = original["continuity"]["npc_roster"]
    for row in rows[:4]:
        row["status"] = "attached"
    del rows[5]["id"]
    for old, new, allowed in ((1, 1.0, True), (1, True, False), ([], {}, False)):
        rows[5]["bond"] = old
        candidate = copy.deepcopy(original)
        candidate["continuity"]["active_npc_ids"].pop()
        candidate["continuity"]["npc_roster"][5]["bond"] = new
        assert flow._HV.validate_block(candidate, flow._LEADER_CID)
        result = flow._solo(original, candidate)
        assert result["ok"] is allowed and result["guard"] is allowed and result["final"] is allowed
        assert (result["current"] is not None) is allowed


def test_roster_trim_respects_json_numbers_on_anonymous_rows():
    original = flow._roster_block(flow._LEADER_CID, n=7)
    row = original["continuity"]["npc_roster"][5]
    del row["id"]
    row["bond"] = 1
    candidate = flow._trim(original, "N6 Spur-6")
    candidate["continuity"]["npc_roster"][5]["bond"] = 1.0
    assert flow._solo(original, candidate)["ok"]


def test_save_command_checks_decoded_reply_before_recording_correction():
    for text, valid in (("Name \U0001F331", True), ("Name \ud83c", False), ("Name \udc10", False)):
        with tempfile.TemporaryDirectory() as td:
            env, lobby, table, ps = j3._build_solo_table(Path(td), "t-reply")
            original = flow._roster_block(flow._LEADER_CID, n=2)
            original["characters"][0]["name"] = 1
            reply = copy.deepcopy(original)
            reply["characters"][0]["name"] = text
            assert not flow._HV.validate_block(original, flow._LEADER_CID)
            assert flow._fenced(reply).encode("utf-8")
            outcome, calls = flow._play(
                env, lobby, table, ps, ["Im HQ.", "!save", "Notiz"],
                ["Im HQ.", flow._fenced(original) + flow._M, flow._fenced(reply)],
            )
            assert len(calls) == 3 and outcome.success is valid
            assert store._completion_plan_path_for_read(env.run_dir, flow._SID).exists() is valid
            assert store._completion_final_path_for_read(env.run_dir, flow._SID).exists() is valid
            current = store.load_current_save(env.run_dir, flow.H, ps, states_dir=env.states_dir)
            assert current == (reply if valid else None)
            assert not list((env.run_dir / "save_corrections").glob("*.tmp-*"))


def test_private_reference_is_checked_before_first_write():
    for run_id, valid in (("Lauf-\U0001F331", True), ("Lauf-\ud83c", False)):
        with tempfile.TemporaryDirectory() as td:
            row = _two_guest_scenario(Path(td), "t-ref", block_g1_next_version=False, run_id=run_id)
            assert row["error"] is None and row["g2_final_matches_new"], row
            assert row["g1_private_unchanged"] is not valid, row
            assert row["g1_direct_matches_new"] is valid, row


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
