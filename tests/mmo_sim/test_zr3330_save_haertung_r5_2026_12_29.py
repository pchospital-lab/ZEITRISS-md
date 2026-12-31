#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_save_haertung_r5_2026_12_29.py --
ZR3330-Save-Haertung -- Regressionswaechter fuer die vier nachfolgend beschriebenen Korrekturen:

  §1 domain/zeitriss/save_correction.py: `Tor + Tor` (zwei entfallene
     Zeilen teilen sich einen selbst UNGEBUNDENEN Hook-Text) und
     `collision_one` (eine einzige Altnotiz ist zugleich kanonische Form
     EINER Zeile UND zufaellig der blosse Hook-Text einer ANDEREN) HALTEN
     jetzt -- ein reiner Zahlenabgleich bzw. eine nicht verbrauchende
     Pruefung bewies vorher KEINE echte Bindung. Eine Roster-Kuerzung OHNE
     jeden entfallenen Hook schuetzt bestehende Notizen trotzdem
     (`no_hook_drop_old`).
  §2 core/runtime.py + domain/zeitriss/save_correction.py: ein voellig
     fremder, unabhaengig eingefuegter markertragender sl_log-Eintrag ohne
     eigene Korrekturbindung darf NICHT als Seitenkanal-Eintrag EINER
     laengst gehaltenen, aber UNVERWANDTEN Korrekturakte durchgehen
     (`unbound_after_hold`). Der erneute Versand eines bereits abgelehnten
     Entwurfs (bytegleich oder nur mit neuer `save_id`) bleibt gehalten
     (`resend.identical`/`resend.new_id`).
  §3 core/store.py: ein beim ZWEITEN/LETZTEN Mitglied erkannter Konflikt
     darf fuer KEIN Mitglied bereits Current/Version/Persona-State/Guard
     geschrieben haben (keine Teilveroeffentlichung).
  §4 ui/tui.py: ein strukturell leerer/ID-loser privater Rueckgabeblock
     zaehlt als fehlgeschlagene private Uebernahme, nicht als stiller
     Normalfall -- die Abschlusskarte darf dafuer keinen Erfolg melden.

Reiner Testcode gegen echte Implementierungen -- keine Modellaufrufe, kein
Netz, keine Produktivdaten. Nicht-tautologisch: jede Assertion prueft
tatsaechliches Produktverhalten (Funktionsrueckgabe, Dateizustand,
Kartentext), nicht nur eine wiederholte Konstante. Standalone Assert-
Skript (Repo-Konvention: `python3 -IB test_*.py`), zusaetzlich pytest-
kompatibel (Funktionen beginnen mit `test_`)."""
from __future__ import annotations

import copy
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
for _p in (str(_REPO_ROOT), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _full_v7_fixture import full_v7_save  # noqa: E402
from _section_completion_resume_fixtures import (  # noqa: E402
    ExplodingGmTransport, ScriptedDriver, ScriptedGmTransport, build_two_member_table,
    make_env, make_ps_store,
)

from mmo_sim.adapters.base import ParticipantDecision  # noqa: E402
from mmo_sim.core import request_ledger  # noqa: E402
from mmo_sim.core import save_correction as core_sc  # noqa: E402
from mmo_sim.core import store  # noqa: E402
from mmo_sim.domain.zeitriss import policy  # noqa: E402
from mmo_sim.domain.zeitriss import save_correction as domain  # noqa: E402

import test_j3_entry_recovery_20261120 as j3  # noqa: E402
import test_j4_mixedgroup_rootfix_siblings_20261120 as j4  # noqa: E402
from test_r5_fix2_shared_screen_card_owner_binding_2026_11_07 import (  # noqa: E402
    TuiSession, _register_private_figure, _scripted_input,
)

_LEADER_CID, _GUEST_CID, _THIRD_CID = "chrono-leader", "chrono-guest", "chrono-third"
H, G, T = "leader_pk", "guest_pk", "third_pk"
_SID = "t-r5-section"
_CAP = frozenset({"/continuity/npc_roster"})
_HV = policy.ZeitrissHarvestValidator()
_M = "\n" + policy.COMPLETION_MARKER


def _fenced(block: dict) -> str:
    return j3._fenced_json(block)


def _roster_block(cid: str, n: int = 7) -> dict:
    block = full_v7_save(cid, name="Probe")
    block["continuity"]["active_npc_ids"] = ["N0"]
    block["continuity"]["npc_roster"] = [
        dict(id=f"N{i}", name=f"Figur-{i}", callsign=f"C{i}", role="contact", trait="",
             scope="personal", owner_id=cid, bond="neutral",
             status="attached" if i == 0 else "hq", last_seen="hq", offscreen="", hook=f"Spur-{i}")
        for i in range(n)
    ]
    block["logs"]["notes"] = []
    return block


def _trim(block: dict, *extra_notes: str) -> dict:
    out = copy.deepcopy(block)
    del out["continuity"]["npc_roster"][6:]
    out["logs"]["notes"].extend(extra_notes)
    return out


def _files_snapshot(d: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}


# ---------------------------------------------------------------------------
# §1 (a) `Tor + Tor`: zwei entfallene Zeilen teilen sich einen selbst
#     UNGEBUNDENEN Hook-Text ("Tor" zweimal, keine id-Bindung auf keiner
#     Seite) -- welche Notiz welche Figur meint ist unaufloesbar, auch bei
#     zahlenmaessig ausreichenden generischen Belegen. Das wurde zuvor als
#     Erfolg akzeptiert (bestaetigte Regression) -- jetzt haelt es.
# ---------------------------------------------------------------------------

def _tor_roster_block() -> dict:
    a = full_v7_save(_LEADER_CID, name="Probe")
    a["continuity"]["active_npc_ids"] = ["N0"]
    a["continuity"]["npc_roster"] = [
        dict(id=f"N{i}", name=f"Figur-{i}", callsign=f"C{i}", role="contact", trait="",
             scope="personal", owner_id=_LEADER_CID, bond="neutral",
             status="attached" if i == 0 else "hq", last_seen="hq", offscreen="",
             hook=("Tor" if i >= 6 else f"Spur-{i}"))
        for i in range(8)
    ]
    a["logs"]["notes"] = []
    return a


def test_tor_plus_tor_ambiguous_generic_notes_hold_despite_matching_count():
    # Dieselben Notizen stehen bereits VOR der Korrektur im Original (nicht
    # erst als neue Zusatznotiz) -- derselbe Aufbau wie diese
    # Probe (`roster()`: `a['logs']['notes']=notes` auf dem UNGEKUERZTEN
    # Original, `trim(a)` entfernt nur die Zeilen, laesst die Notizen
    # unveraendert).
    a = _tor_roster_block()
    a["logs"]["notes"] = ["Tor", "Tor"]
    b = copy.deepcopy(a)
    del b["continuity"]["npc_roster"][6:]
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(a, b, _CAP)
    assert loss == ["Tor", "Tor"], (
        "zwei gleichlautende, selbst ungebundene 'Tor'-Notizen beweisen keine Zuordnung zu zwei "
        f"entfallenen 'Tor'-Figuren -- muss seit r5 HALTEN: {loss}"
    )
    # Positivkontrolle (unveraendert): sobald EINE Notiz explizit an eine id
    # gebunden ist ("N6 Tor"), bindet PASS 1 diese Zeile global eindeutig --
    # fuer die EINE verbleibende Figur zaehlt der letzte generische Beleg.
    a_bound = _tor_roster_block()
    a_bound["logs"]["notes"] = ["N6 Tor", "Tor"]
    b_bound = copy.deepcopy(a_bound)
    del b_bound["continuity"]["npc_roster"][6:]
    loss_bound = domain.detect_structural_cap_overflow_silent_trace_loss(a_bound, b_bound, _CAP)
    assert loss_bound == [], loss_bound


# ---------------------------------------------------------------------------
# §1 (b) `collision_one`: eine EINZIGE Altnotiz ("N6 Tor") ist zugleich die
#     kanonische Form fuer N6 (hook="Tor") UND zufaellig woertlich der
#     blosse Hook-Text von N7 (hook="N6 Tor"). Ohne Verbrauch pro Instanz
#     "bewies" dieselbe Notiz faelschlich BEIDE Zeilen zugleich.
# ---------------------------------------------------------------------------

def test_collision_one_single_note_cannot_cover_two_different_rows():
    a = full_v7_save(_LEADER_CID, name="Probe")
    a["continuity"]["active_npc_ids"] = ["N0"]
    a["continuity"]["npc_roster"] = [
        dict(id=f"N{i}", name=f"Figur-{i}", callsign=f"C{i}", role="contact", trait="",
             scope="personal", owner_id=_LEADER_CID, bond="neutral",
             status="attached" if i == 0 else "hq", last_seen="hq", offscreen="", hook=f"Spur-{i}")
        for i in range(8)
    ]
    a["continuity"]["npc_roster"][6]["hook"] = "Tor"       # N6: kanonische Form "N6 Tor"
    a["continuity"]["npc_roster"][7]["hook"] = "N6 Tor"    # N7: blosser Hook-Text ist "N6 Tor"
    a["logs"]["notes"] = ["N6 Tor"]
    b = _trim(a)
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(a, b, _CAP)
    assert loss, (
        "die einzige Notiz 'N6 Tor' deckt N6 bereits kanonisch -- fuer N7 bleibt KEIN eigener "
        f"Beleg mehr uebrig (collision_one muss halten): {loss}"
    )
    # Positivkontrolle `collision_two`: EIGENE zweite Notiz fuer N7
    # ("N7 N6 Tor", die kanonische Form fuer N7s Hook-Text "N6 Tor") -- jetzt
    # ist jede Zeile ueber ihre EIGENE kanonische Form gebunden, kein Streit.
    b_two_notes = copy.deepcopy(a)
    b_two_notes["logs"]["notes"] = ["N6 Tor", "N7 N6 Tor"]
    del b_two_notes["continuity"]["npc_roster"][6:]
    loss_two = domain.detect_structural_cap_overflow_silent_trace_loss(a, b_two_notes, _CAP)
    assert loss_two == [], loss_two


# ---------------------------------------------------------------------------
# §1 (c) `no_hook_drop_old`: die entfallene Zeile traegt selbst GAR KEINEN
#     Hook (leerer String) -- das Altnotiz-Verlustgitter darf trotzdem
#     NICHT uebersprungen werden, wenn GENAU IN DIESEM Korrekturzug eine
#     voellig unabhaengige alte Notiz spurlos verschwindet.
# ---------------------------------------------------------------------------

def test_roster_shrink_without_any_hook_still_protects_old_notes():
    a = _roster_block(_LEADER_CID)
    a["continuity"]["npc_roster"][6]["hook"] = ""
    a["logs"]["notes"] = ["Alte offene Spur"]
    b_keep = _trim(a)  # dieselbe Notiz bleibt vollstaendig erhalten
    loss_keep = domain.detect_structural_cap_overflow_silent_trace_loss(a, b_keep, _CAP)
    assert loss_keep == [], loss_keep
    b_drop = copy.deepcopy(b_keep)
    b_drop["logs"]["notes"] = []  # dieselbe Kuerzung, Altnotiz zusaetzlich geloescht
    loss_drop = domain.detect_structural_cap_overflow_silent_trace_loss(a, b_drop, _CAP)
    assert loss_drop and any("verloren" in entry for entry in loss_drop), (
        "eine Roster-Kuerzung OHNE jeden entfallenen Hook darf eine unabhaengig verschwundene "
        f"Altnotiz nicht unbemerkt durchlassen: {loss_drop}"
    )


# ---------------------------------------------------------------------------
# §2 (a) `resend.identical`/`resend.new_id`: der nach einem echten HOLD
#     erneut gesendete, BYTEGLEICHE (oder nur in der `save_id` geaenderte)
#     abgelehnte Entwurf traegt weiterhin eine unerklaerte Notiz-Dublette --
#     `strict_notes=False` durfte NUR genuin NEUEN Inhalt freischalten,
#     keine blosse Wiederholung einer bereits VOR der Korrektur vorhandenen
#     Notiz.
# ---------------------------------------------------------------------------

def test_resend_of_already_rejected_duplicate_note_draft_stays_uncovered():
    a = _roster_block(_LEADER_CID)
    a["logs"]["notes"] = ["N6 Spur-6"]
    bad = _trim(a, "N6 Spur-6")  # dieselbe kanonische Notiz EIN ZWEITES Mal
    for candidate in (bad, {**copy.deepcopy(bad), "save_id": "neu-002"}):
        loss = domain.detect_structural_cap_overflow_silent_trace_loss(
            a, candidate, _CAP, strict_notes=False,
        )
        assert loss and any("unerklaert" in entry for entry in loss), (
            "eine blosse Wiederholung einer bereits ausreichenden Altnotiz bleibt auch bei "
            f"strict_notes=False ein Fund (resend.identical/resend.new_id): {loss}"
        )
    # Positivkontrolle (`resend.correct`, unveraendert): GENAU EINE Kopie
    # der kanonischen Notiz -- keine Dublette, kein Fund.
    good = _trim(a)
    loss_good = domain.detect_structural_cap_overflow_silent_trace_loss(a, good, _CAP, strict_notes=False)
    assert loss_good == [], loss_good
    # Positivkontrolle (`beat`, unveraendert): eine GENUIN NEUE, im `a` noch
    # nicht vorhandene Notiz bleibt bei strict_notes=False unbeanstandet.
    beat = copy.deepcopy(good)
    beat["logs"]["notes"].append("Figur-1 nennt den Treffpunkt am Hafen.")
    loss_beat = domain.detect_structural_cap_overflow_silent_trace_loss(a, beat, _CAP, strict_notes=False)
    assert loss_beat == [], loss_beat


# ---------------------------------------------------------------------------
# §2 (b) `unbound_after_hold`: nach einem ECHTEN HOLD landet ein voellig
#     fremder, unabhaengig per `store.submit_to_sl` eingefuegter marker-
#     tragender Eintrag OHNE eigene Korrekturbindung im sl_log. Ein
#     nachfolgender, genuin guter `!save` darf NICHT stillschweigend in den
#     normalen Spielweg durchfallen (0 SL-Aufrufe, altes Current bleibt).
# ---------------------------------------------------------------------------

def test_unbound_foreign_marker_entry_after_real_hold_does_not_bypass_recovery():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env, lobby, table, ps = j3._build_solo_table(root, "t-r5-unbound")
        prev = _register_private_figure(root / "private", root / "cat", H, _LEADER_CID)
        store.publish_current_save(env.run_dir, H, prev, ps, env.states_dir)
        a = _roster_block(_LEADER_CID)
        a["parent_save_id"] = prev["save_id"]
        cut = _trim(a)
        good = _trim(a, "N6 Spur-6")

        def run(turns, replies, idx):
            driver = ScriptedDriver([
                ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None) for t in turns
            ])
            gm = ScriptedGmTransport(replies)
            controller = j3.TableController(leader_key=H, drivers={H: driver})
            out = j3._run_section(
                lobby, table, ps, gm, controller, _SID, env.states_dir, f"2026-12-29T{10 + idx}:00:00",
                max_turns=len(turns),
            )
            return out.completion, gm.calls

        first, _ = run(["Im HQ.", "!save", "Notiz"], ["Im HQ.", _fenced(a) + _M, _fenced(cut) + _M], 0)
        assert not first.success
        record = core_sc.load_record(env.run_dir, domain.group_repair_key(table.table_id, _SID, _LEADER_CID))
        assert record is not None and record.get("state") == "hold"
        assert store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir) == prev

        # Voellig fremder, unabhaengig eingefuegter Eintrag -- KEINE Korrek-
        # turanfrage dazu, nicht ueber `save_correction.send_correction_turn`.
        store.submit_to_sl(table, H, ScriptedGmTransport(["Anderer Abschluss." + _M]), 9, "Fremder Eintrag")

        lobby2 = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
        table2 = store.Table.load(env.run_dir, table.table_id)
        ps2 = make_ps_store(root / "schema.json")
        driver = ScriptedDriver([
            ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None) for t in ("!save", "Notiz")
        ])
        gm2 = ScriptedGmTransport([_fenced(good) + _M])
        controller2 = j3.TableController(leader_key=H, drivers={H: driver})
        out2 = j3._run_section(
            lobby2, table2, ps2, gm2, controller2, _SID, env.states_dir, "2026-12-29T11:00:00", max_turns=2,
        )
        assert not out2.completion.success, (
            "ein voellig fremder, unabhaengig eingefuegter markertragender Eintrag darf nicht als "
            "Seitenkanal-Eintrag einer laengst gehaltenen, aber UNVERWANDTEN Korrekturakte durchgehen"
        )
        assert gm2.calls == [], f"kein neuer SL-Aufruf fuer einen kontrolliert gehaltenen Abschnitt: {gm2.calls}"
        assert store.load_current_save(env.run_dir, H, ps2, states_dir=env.states_dir) == prev, (
            "der alte Current darf durch den fremden Eintrag nicht ersetzt werden"
        )


# ---------------------------------------------------------------------------
# §2-Nachbesserung: positiv an Person,
#     Abschnitt und Vorgaengergeneration binden"): ein voellig fremder,
#     unabhaengig per `store.submit_to_sl` eingefuegter Eintrag OHNE eigene
#     Korrekturbindung darf auch dann NICHT als Seitenkanal-Eintrag der
#     WIRKLICH gehaltenen Korrekturakte durchgehen, wenn sein `content`
#     ABSICHTLICH bytegleich zum bereits durabel verbuchten `result_text`
#     DIESER Akte gewaehlt wird (der Text ist dem Spieler schon gezeigt
#     worden, also kein Geheimnis) -- reine Textgleichheit gegen IRGENDEINEN
#     Ledger-Record ist kein Herkunftsnachweis. Der Fremdeintrag traegt eine
#     ANDERE `turn_idx` (die interne Vorgaengergeneration der echten Akte
#     wird nie angezeigt) -- ohne Uebereinstimmung BEIDER Dimensionen
#     (Antwort UND Generation, gebunden an GENAU das aktuelle Tischmitglied
#     ueber dessen `last_request_id`) bleibt der Abschnitt gehalten.
# ---------------------------------------------------------------------------

def test_replay_of_already_held_corrections_result_text_via_foreign_entry_does_not_bypass_recovery():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env, lobby, table, ps = j3._build_solo_table(root, "t-r5-replay")
        prev = _register_private_figure(root / "private", root / "cat", H, _LEADER_CID)
        store.publish_current_save(env.run_dir, H, prev, ps, env.states_dir)
        a = _roster_block(_LEADER_CID)
        a["parent_save_id"] = prev["save_id"]
        cut = _trim(a)
        good = _trim(a, "N6 Spur-6")

        def run(turns, replies, idx):
            driver = ScriptedDriver([
                ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None) for t in turns
            ])
            gm = ScriptedGmTransport(replies)
            controller = j3.TableController(leader_key=H, drivers={H: driver})
            out = j3._run_section(
                lobby, table, ps, gm, controller, _SID, env.states_dir, f"2026-12-29T{10 + idx}:00:00",
                max_turns=len(turns),
            )
            return out.completion, gm.calls

        first, _ = run(["Im HQ.", "!save", "Notiz"], ["Im HQ.", _fenced(a) + _M, _fenced(cut) + _M], 0)
        assert not first.success, "Vorbedingung verletzt: erster Versuch muss HOLD sein"
        repair_key = domain.group_repair_key(table.table_id, _SID, _LEADER_CID)
        record = core_sc.load_record(env.run_dir, repair_key)
        assert record is not None and record.get("state") == "hold", record
        assert store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir) == prev

        # ANGRIFF: fremder, unabhaengiger Eintrag ueber `store.submit_to_sl`
        # OHNE `save_correction.send_correction_turn` -- KEINE eigene
        # Korrekturbindung, aber sein `content` ist absichtlich BYTEGLEICH
        # zum bereits im Ledger verbuchten `result_text` der echten,
        # terminal gehaltenen Korrekturakte (derselbe Text, der den HOLD
        # ausloeste -- nicht geheim, dem Spieler schon gezeigt). `turn_idx=9`
        # ist absichtlich NICHT die interne Generation der echten Akte.
        replay_content = _fenced(cut) + _M
        store.submit_to_sl(table, H, ScriptedGmTransport([replay_content]), 9, "Angreifer-Eintrag (Replay)")

        lobby2 = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
        table2 = store.Table.load(env.run_dir, table.table_id)
        ps2 = make_ps_store(root / "schema.json")
        driver = ScriptedDriver([
            ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None) for t in ("!save", "Notiz")
        ])
        gm2 = ScriptedGmTransport([_fenced(good) + _M])
        controller2 = j3.TableController(leader_key=H, drivers={H: driver})
        out2 = j3._run_section(
            lobby2, table2, ps2, gm2, controller2, _SID, env.states_dir, "2026-12-29T11:00:00", max_turns=2,
        )
        assert not out2.completion.success, (
            "ein per Replay bytegleicher, aber unabhaengig eingefuegter Fremdeintrag darf nicht als "
            "Seitenkanal-Eintrag der WIRKLICH gehaltenen Korrekturakte durchgehen -- reine "
            "Textgleichheit gegen einen beliebigen Ledger-Record ist kein Herkunftsnachweis"
        )
        assert gm2.calls == [], f"kein neuer SL-Aufruf fuer einen kontrolliert gehaltenen Abschnitt: {gm2.calls}"
        assert store.load_current_save(env.run_dir, H, ps2, states_dir=env.states_dir) == prev, (
            "der alte Current darf durch den Replay-Fremdeintrag nicht ersetzt werden"
        )


# ---------------------------------------------------------------------------
# §2 (weitere Haertung): die vorherige Bindung (turn_idx==
#     entry.turn_idx UND result_text==entry.content gegen IRGENDEIN
#     aktuelles Mitglied) war weiterhin beobachtungsabhaengig (turn_idx ist
#     `len(sl_log)`, zusaetzlich im Klartext ueber `store.persona_view`
#     ausgegeben) UND band NICHT an die konkret betroffene Person (JEDES
#     Mitglied mit eigener HOLD-Akte entsperrte die GESAMTE Section). Die
#     folgenden Gegenproben muessen auf dem vorherigen Stand ROT
#     und auf dem korrigierten Stand GRUEN sein.
# ---------------------------------------------------------------------------


def _leader_hold_and_independent_guest_hold(root: Path, table_id: str, guest_turn_idx: int):
    """LEADER durchlaeuft den ECHTEN Mehrzug-Ablauf (Im HQ./!save/Notiz) und
    landet in einem ECHTEN, von der Produktion selbst erzeugten HOLD
    (silent_trace_loss). GUEST erhaelt UNABHAENGIG, direkt per Produktions-
    funktion (`send_correction_turn`+`record_correction_received`+
    `mark_hold`, EXAKT wie `pursue_group_save_correction` es intern tut),
    eine EIGENE terminale HOLD-Akte mit ANDEREM turn_idx/content -- eine
    voellig unabhaengige, zu einem anderen Zeitpunkt gehaltene Korrektur
    fuer DIESELBE Section (Vorbild: `attack_s2_person_borrow_e2e.
    py`)."""
    env = make_env(root)
    lobby, table, ps = build_two_member_table(env, table_id=table_id)
    j3.write_test_profile(env.run_dir)
    j3.open_window(env.run_dir)
    run_dir = env.run_dir
    prev = _register_private_figure(root / "private", root / "cat", H, _LEADER_CID)
    store.publish_current_save(env.run_dir, H, prev, ps, env.states_dir)
    a = _roster_block(_LEADER_CID)
    a["parent_save_id"] = prev["save_id"]
    cut = _trim(a)
    good = _trim(a, "N6 Spur-6")

    driver = ScriptedDriver([
        ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None)
        for t in ("Im HQ.", "!save", "Notiz")
    ])
    guest_driver = ScriptedDriver([
        ParticipantDecision(text="(schweigt)", origin_source="fake:scripted", save_payload=None)
        for _ in range(5)
    ])
    gm = ScriptedGmTransport(["Im HQ.", _fenced(a) + _M, _fenced(cut) + _M])
    controller = j3.TableController(leader_key=H, drivers={H: driver, G: guest_driver})
    first = j3._run_section(
        lobby, table, ps, gm, controller, _SID, env.states_dir, "2026-12-29T10:00:00", max_turns=3,
    ).completion
    assert not first.success, "Vorbedingung verletzt: Leader-Erstversuch muss HOLD sein"
    leader_repair_key = domain.group_repair_key(table.table_id, _SID, _LEADER_CID)
    leader_rec = core_sc.load_record(env.run_dir, leader_repair_key)
    assert leader_rec is not None and leader_rec.get("state") == "hold", leader_rec
    assert store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir) == prev

    guest_repair_key = domain.group_repair_key(table.table_id, _SID, _GUEST_CID)
    core_sc.load_or_init_record(
        run_dir, guest_repair_key, persona_key=G, char_id=_GUEST_CID,
        operation_key=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
    )
    guest_text = _fenced({"marker": "GUEST_OWN_HOLD_CONTENT_UNRELATED"}) + _M
    table_fresh = store.Table.load(run_dir, table.table_id)
    outcome_g = core_sc.send_correction_turn(
        run_dir, role=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
        participant=table.leader, turn_idx=guest_turn_idx, outgoing_text="Guest-Korrekturanfrage (separat)",
        gm_transport=ScriptedGmTransport([guest_text]), table=table_fresh,
    )
    assert not outcome_g.blocked, outcome_g.reason
    core_sc.record_correction_received(run_dir, guest_repair_key, request_id=outcome_g.request_id)
    core_sc.mark_hold(run_dir, guest_repair_key, reason="test_guest_independent_hold")
    guest_rec = core_sc.load_record(run_dir, guest_repair_key)
    assert guest_rec is not None and guest_rec.get("state") == "hold"
    return env, lobby, table, ps, prev, good, guest_text


def _attempt_resume_with_injected_entry(env, root: Path, table, good, entry_turn_idx, entry_content):
    """Injiziert einen Fremdeintrag (unabhaengig per `store.submit_to_sl`,
    OHNE `send_correction_turn`) und versucht danach einen frischen,
    genuin guten `!save` -- liefert `(completion, calls)` des Resume-
    Versuchs."""
    run_dir = env.run_dir
    table_for_injection = store.Table.load(run_dir, table.table_id)
    store.submit_to_sl(
        table_for_injection, H, ScriptedGmTransport([entry_content]), entry_turn_idx, "Angreifer-Eintrag",
    )

    lobby2 = store.Lobby(run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
    table2 = store.Table.load(run_dir, table.table_id)
    ps2 = make_ps_store(root / "schema.json")
    driver2 = ScriptedDriver([
        ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None)
        for t in ("!save", "Notiz")
    ])
    guest_driver2 = ScriptedDriver([
        ParticipantDecision(text="(schweigt)", origin_source="fake:scripted", save_payload=None)
        for _ in range(4)
    ])
    gm2 = ScriptedGmTransport([_fenced(good) + _M])
    controller2 = j3.TableController(leader_key=H, drivers={H: driver2, G: guest_driver2})
    out2 = j3._run_section(
        lobby2, table2, ps2, gm2, controller2, _SID, env.states_dir, "2026-12-29T11:00:00", max_turns=2,
    )
    return out2.completion, gm2.calls


def test_member_borrow_with_turn_idx_enumeration_never_unlocks_leaders_section():
    # NEGATIV (Mitglied-Leihe + turn_idx-Enumeration kombiniert,
    # Angriffe A+B): candidate=55 ist Guests TATSAECHLICH korrekter
    # turn_idx (beim fruehreren Bypass=True -- genau der Blocker-Fall
    # `attack_s2_person_borrow`/`attack_s2_person_borrow_e2e`); 54/56 sind
    # reines Raten in unmittelbarer Naehe. KEINER der drei darf LEADERs
    # eigenen, unabhaengig gehaltenen Abschnitt entsperren -- weder exaktes
    # Ablesen noch Raten duerfen helfen, solange Leader UND Guest aus
    # verschiedenen, widerspruechlichen Requests gehalten werden.
    for candidate_turn_idx in (54, 55, 56):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env, lobby, table, ps, prev, good, guest_text = _leader_hold_and_independent_guest_hold(
                root, f"t-r5-enum-{candidate_turn_idx}", guest_turn_idx=55,
            )
            completion, calls = _attempt_resume_with_injected_entry(
                env, root, table, good, entry_turn_idx=candidate_turn_idx, entry_content=guest_text,
            )
            assert not completion.success, (
                f"turn_idx-Kandidat {candidate_turn_idx} (inkl. des TATSAECHLICH korrekten Guest-"
                "turn_idx=55) darf LEADERs eigenen Abschnitt nicht entsperren -- weder Raten noch "
                "exaktes Ablesen duerfen helfen, solange die Zuordnung widerspruechlich bleibt"
            )
            assert calls == [], (
                f"turn_idx-Kandidat {candidate_turn_idx}: kein neuer SL-Aufruf erwartet, bekam {calls}"
            )
            assert store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir) == prev


def test_contradictory_unresolvable_member_hold_keeps_section_locked_despite_other_valid_match():
    # NEGATIV (widerspruechliche/unaufloesbare Bindung): Leader wurde VOR
    # jeder erfolgreichen Antwort admission-/transportseitig blockiert
    # (`outcome.blocked` haelt terminal OHNE je `record_correction_
    # received` aufzurufen, s. `pursue_group_save_correction`) -- sein
    # `last_request_id` bleibt `None`, unaufloesbar. Guest hat UNABHAENGIG
    # eine VOLLSTAENDIG gueltige, durabel erfolgreiche Korrekturrunde, deren
    # (turn_idx, content, leader_message) der Fremdeintrag exakt kopiert.
    # Eine blosse Mehrheitspruefung ('irgendein Mitglied passt') darf
    # Leaders unaufloesbare Akte NICHT einfach uebergehen.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = build_two_member_table(env, table_id="t-r5-contradict")
        j3.write_test_profile(env.run_dir)
        j3.open_window(env.run_dir)
        run_dir = env.run_dir

        leader_repair_key = domain.group_repair_key(table.table_id, _SID, _LEADER_CID)
        core_sc.load_or_init_record(
            run_dir, leader_repair_key, persona_key=H, char_id=_LEADER_CID,
            operation_key=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
        )
        core_sc.mark_hold(run_dir, leader_repair_key, reason="admission_blocked:test_no_request_ever_sent")
        leader_rec = core_sc.load_record(run_dir, leader_repair_key)
        assert leader_rec["state"] == "hold" and leader_rec.get("last_request_id") is None

        guest_repair_key = domain.group_repair_key(table.table_id, _SID, _GUEST_CID)
        core_sc.load_or_init_record(
            run_dir, guest_repair_key, persona_key=G, char_id=_GUEST_CID,
            operation_key=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
        )
        guest_text = _fenced({"marker": "GUEST_VALID_HOLD"}) + _M
        outgoing = "Guest-Korrekturanfrage (kontradiktion)"
        outcome_g = core_sc.send_correction_turn(
            run_dir, role=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            participant=table.leader, turn_idx=12, outgoing_text=outgoing,
            gm_transport=ScriptedGmTransport([guest_text]), table=table,
        )
        assert not outcome_g.blocked, outcome_g.reason
        core_sc.record_correction_received(run_dir, guest_repair_key, request_id=outcome_g.request_id)
        core_sc.mark_hold(run_dir, guest_repair_key, reason="test_guest_valid_hold")

        table2 = store.Table.load(run_dir, table.table_id)
        store.submit_to_sl(table2, H, ScriptedGmTransport([guest_text]), 12, outgoing)

        lobby3 = store.Lobby(run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
        table3 = store.Table.load(run_dir, table.table_id)
        ps3 = make_ps_store(root / "schema.json")
        driver = ScriptedDriver([
            ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None)
            for t in ("!save", "Notiz")
        ])
        guest_driver = ScriptedDriver([
            ParticipantDecision(text="(schweigt)", origin_source="fake:scripted", save_payload=None)
            for _ in range(4)
        ])
        gm3 = ScriptedGmTransport(["Fallback (darf nicht erreicht werden)" + _M])
        controller3 = j3.TableController(leader_key=H, drivers={H: driver, G: guest_driver})
        out3 = j3._run_section(
            lobby3, table3, ps3, gm3, controller3, _SID, env.states_dir, "2026-12-29T13:00:00", max_turns=2,
        )
        assert not out3.completion.success, (
            "eine unaufloesbare (Leader: kein last_request_id) Mitgliedsakte darf nicht einfach "
            "ignoriert werden, nur weil GUESTs eigener, isoliert betrachtet gueltiger Record passt -- "
            "die Gesamtzuordnung ist widerspruechlich/unaufloesbar und muss halten"
        )
        assert gm3.calls == [], f"kein neuer SL-Aufruf bei unaufloesbarer Mehrpersonen-Zuordnung: {gm3.calls}"


def test_stale_errored_request_record_does_not_count_as_durable_success():
    # NEGATIV (veralteter/widerspruechlicher Request): `finish_error`
    # bucht `state="accounted"` TROTZ gesetztem `error` (s. `request_
    # ledger.finish_error`-Docstring) -- die vorherige Pruefung las NUR
    # `state in (received, accounted)`, NIE `error`. Hier wird ein sonst
    # vollstaendig gueltiger, durabel erfolgreicher Record NACHTRAEGLICH
    # mit `error` korrumpiert (simuliert einen inkonsistenten Zustand) --
    # er darf trotz oberflaechlich passendem state/turn_idx/content NICHT
    # mehr als durabler Erfolg zaehlen.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env, lobby, table, ps = j3._build_solo_table(root, "t-r5-stale")
        run_dir = env.run_dir
        repair_key = domain.group_repair_key(table.table_id, _SID, _LEADER_CID)
        core_sc.load_or_init_record(
            run_dir, repair_key, persona_key=H, char_id=_LEADER_CID,
            operation_key=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
        )
        content = _fenced({"marker": "STALE_ERRORED_CONTENT"}) + _M
        outgoing = "Korrekturanfrage (stale)"
        outcome = core_sc.send_correction_turn(
            run_dir, role=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            participant=table.leader, turn_idx=4, outgoing_text=outgoing,
            gm_transport=ScriptedGmTransport([content]), table=table,
        )
        assert not outcome.blocked, outcome.reason
        core_sc.record_correction_received(run_dir, repair_key, request_id=outcome.request_id)
        core_sc.mark_hold(run_dir, repair_key, reason="test_stale")

        request_path = Path(run_dir) / "requests" / f"{outcome.request_id}.json"
        data = json.loads(request_path.read_text(encoding="utf-8"))
        assert data.get("error") is None and data.get("state") in ("received", "accounted")
        data["error"] = "simulierter_korrupter_zustand"
        request_path.write_text(json.dumps(data), encoding="utf-8")
        assert request_ledger.load_request(run_dir, outcome.request_id).get("error") is not None

        table2 = store.Table.load(run_dir, table.table_id)
        store.submit_to_sl(table2, H, ScriptedGmTransport([content]), 4, outgoing)

        lobby3 = store.Lobby(run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
        table3 = store.Table.load(run_dir, table.table_id)
        ps3 = make_ps_store(root / "schema.json")
        driver = ScriptedDriver([
            ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None)
            for t in ("!save", "Notiz")
        ])
        gm3 = ScriptedGmTransport(["Fallback (darf nicht erreicht werden)" + _M])
        controller3 = j3.TableController(leader_key=H, drivers={H: driver})
        out3 = j3._run_section(
            lobby3, table3, ps3, gm3, controller3, _SID, env.states_dir, "2026-12-29T14:00:00", max_turns=2,
        )
        assert not out3.completion.success, (
            "ein Ledger-Record mit gesetztem error gilt NICHT als durabler Erfolg, selbst wenn "
            "state/result_text/turn_idx oberflaechlich passen"
        )
        assert gm3.calls == [], f"kein neuer SL-Aufruf bei einem fehlerbehafteten Requestdatensatz: {gm3.calls}"


def test_shared_group_round_with_two_consistently_held_members_is_still_recognized_as_side_channel():
    # POSITIV (legitimer Gruppenfall, Deadlock-Praevention verallgemeinert
    # auf Mehrpersonen): BEIDE Mitglieder werden aus GENAU DERSELBEN Runde
    # (gemeinsame request_id, wie `pursue_group_save_correction` es fuer
    # alle Kandidaten EINER Runde tatsaechlich tut) gehalten -- die neue
    # Eindeutigkeits-/Konsistenzpruefung darf diesen voellig legitimen,
    # widerspruchsfreien Mehrpersonenfall NICHT faelschlich blockieren.
    #
    # ZR3330-Save-Haertung: ein Konflikt im
    # bisherigen Positivtest -- DIESER Test bildete bisher EINEN einzigen,
    # in sich widerspruechlichen Fall ab -- er haengte unten per `store.
    # submit_to_sl(table2, H, ..., 6, outgoing)` einen WEITEREN, ID-losen
    # Log-Eintrag mit IDENTISCHEM Text/Turn an den bereits GEBUNDENEN
    # Original-Eintrag an UND erwartete trotzdem, dass das Ergebnis positiv
    # bleibt. Das ist falsch: "Bei bereits vorhandenem
    # gebundenem Original keinen zusaetzlichen ID-losen Eintrag als Altbestand
    # einstufen" -- die positive Erwartung galt damit tatsaechlich einem
    # nachgetraegenen DUPLIKAT, nicht der echten gemeinsamen Runde selbst.
    # Jetzt in DREI getrennte, in sich widerspruchsfreie Belege aufgeteilt:
    #   1. (DIESER Test) echte gemeinsame Runde OHNE jeden Zusatzeintrag --
    #      bleibt positiv, GENAU wie vorher, nur OHNE den widerspruechlichen
    #      `submit_to_sl`-Zusatz unten.
    #   2. `test_genuine_single_member_altstand_without_any_bound_log_id_is_
    #      recognized_as_side_channel` -- ein echter EINZELNER Altbestand,
    #      dessen GESAMTER Log niemals irgendeine `gm_request_id` gebunden
    #      hat ("r5_to_target_solo") -- bleibt positiv.
    #   3. `test_unbound_duplicate_entry_next_to_already_bound_original_
    #      stays_held` -- GENAU der alte Zusatz-Schritt, jetzt mit der
    #      KORREKTEN (negativen) Erwartung: ein ID-loser Zusatzeintrag NEBEN
    #      einem bereits gebundenen Original bleibt HOLD.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = build_two_member_table(env, table_id="t-r5-sharedround")
        j3.write_test_profile(env.run_dir)
        j3.open_window(env.run_dir)
        run_dir = env.run_dir

        leader_repair_key = domain.group_repair_key(table.table_id, _SID, _LEADER_CID)
        guest_repair_key = domain.group_repair_key(table.table_id, _SID, _GUEST_CID)
        for rk, pk, cid in ((leader_repair_key, H, _LEADER_CID), (guest_repair_key, G, _GUEST_CID)):
            core_sc.load_or_init_record(
                run_dir, rk, persona_key=pk, char_id=cid,
                operation_key=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            )
        shared_content = _fenced({"marker": "SHARED_ROUND_BOTH_REJECTED"}) + _M
        outgoing = "Gruppenkorrekturanfrage (gemeinsame Runde)"
        outcome = core_sc.send_correction_turn(
            run_dir, role=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            participant=table.leader, turn_idx=6, outgoing_text=outgoing,
            gm_transport=ScriptedGmTransport([shared_content]), table=table,
        )
        assert not outcome.blocked, outcome.reason
        for rk in (leader_repair_key, guest_repair_key):
            core_sc.record_correction_received(run_dir, rk, request_id=outcome.request_id)
            core_sc.mark_hold(run_dir, rk, reason="test_shared_round_both_held")

        # Jetzt: KEIN zusaetzlicher `submit_to_sl`-Eintrag mehr hier -- der
        # juengste Log-Eintrag ist GENAU der bereits gebundene Original-
        # Eintrag von `send_correction_turn` selbst.
        lobby3 = store.Lobby(run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
        table3 = store.Table.load(run_dir, table.table_id)
        ps3 = make_ps_store(root / "schema.json")
        driver = ScriptedDriver([
            ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None)
            for t in ("!save", "Notiz")
        ])
        guest_driver = ScriptedDriver([
            ParticipantDecision(text="(schweigt)", origin_source="fake:scripted", save_payload=None)
            for _ in range(4)
        ])
        gm3 = ScriptedGmTransport(["ok"])
        controller3 = j3.TableController(leader_key=H, drivers={H: driver, G: guest_driver})
        j3._run_section(
            lobby3, table3, ps3, gm3, controller3, _SID, env.states_dir, "2026-12-29T15:00:00", max_turns=2,
        )
        assert len(gm3.calls) >= 1, (
            "eine ECHTE, widerspruchsfreie gemeinsame Korrekturrunde (beide Mitglieder teilen sich "
            "dieselbe request_id) MUSS weiterhin als Seitenkanal erkannt werden -- sonst eternal "
            "deadlock fuer den voellig legitimen Mehrpersonen-Fall"
        )


def test_genuine_single_member_altstand_without_any_bound_log_id_is_recognized_as_side_channel():
    # POSITIV ("r5_to_target_solo" -- "Die Zahl der
    # gehaltenen Akten allein unterscheidet diese Faelle nicht"): EIN
    # einzelnes Mitglied haelt eine terminale Korrekturakte, deren GESAMTER
    # sl_log NIEMALS irgendeine `gm_request_id` gebunden hat (ein echter,
    # vor der ID-Bindung liegender Altstand -- der einzige jemals
    # geschriebene Log-Eintrag TRAEGT selbst keine ID). Die Herkunfts-
    # bindung darf das NICHT allein wegen `held=1` als zu unsicher ablehnen
    # -- es existiert NIRGENDWO sonst im Log ein bereits gebundenes
    # Original, das dieser fehlenden ID widerspraeche.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env, lobby, table, ps = j3._build_solo_table(root, "t-r5-solo-altstand")
        run_dir = env.run_dir

        repair_key = domain.group_repair_key(table.table_id, _SID, _LEADER_CID)
        core_sc.load_or_init_record(
            run_dir, repair_key, persona_key=H, char_id=_LEADER_CID,
            operation_key=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
        )
        shared_content = _fenced({"marker": "SOLO_ALTSTAND"}) + _M
        outgoing = "Altstand-Korrekturanfrage"
        outcome = core_sc.send_correction_turn(
            run_dir, role=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            participant=table.leader, turn_idx=6, outgoing_text=outgoing,
            gm_transport=ScriptedGmTransport([shared_content]), table=table,
        )
        assert not outcome.blocked, outcome.reason
        core_sc.record_correction_received(run_dir, repair_key, request_id=outcome.request_id)
        core_sc.mark_hold(run_dir, repair_key, reason="test_solo_altstand_held")

        # ECHTER Vor-ID-Bindung-Altstand: der einzige Log-Eintrag traegt gar
        # KEINE `gm_request_id`. `send_correction_turn` bindet oben
        # zwangslaeufig eine ID (nur so entsteht ein gueltiger Ledger-/
        # Record-Zustand); genau diese EINE historische Tatsache (Eintrag
        # VOR der ID-Bindung) wird simuliert, indem der EINZIGE Log-Eintrag
        # auf `gm_request_id=None` zurueckgesetzt wird. Die Herkunftsbindung
        # (save_correction-Record `last_request_id` + Request-Ledger) bleibt
        # voll gueltig -- NUR das Log-Feld fehlt, exakt wie bei einem echten
        # Altstand. Erst dadurch ist dieser Positivfall NICHT-
        # TAUTOLOGISCH: er geht auf dem korrigierten Stand durch und bleibt auf einem
        # zuvor ungepatchten Stand dauerhaft HOLD (rote Gegenprobe gegen
        # den unveraenderten Code).
        table_legacy = store.Table.load(run_dir, table.table_id)
        assert len(table_legacy.sl_log) == 1, table_legacy.sl_log
        assert table_legacy.sl_log[-1].get("gm_request_id") == outcome.request_id, table_legacy.sl_log[-1]
        table_legacy.sl_log[-1]["gm_request_id"] = None
        table_legacy.persist()

        lobby3 = store.Lobby(run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
        table3 = store.Table.load(run_dir, table.table_id)
        assert len(table3.sl_log) == 1 and table3.sl_log[-1].get("gm_request_id") is None, (
            "Vorbedingung des Positivfalls: genau EIN persistierter Log-Eintrag OHNE jede "
            f"gebundene ID (echter Vor-ID-Bindung-Altstand): {table3.sl_log}"
        )
        ps3 = make_ps_store(root / "schema.json")
        driver = ScriptedDriver([
            ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None)
            for t in ("!save", "Notiz")
        ])
        gm3 = ScriptedGmTransport(["ok"])
        controller3 = j3.TableController(leader_key=H, drivers={H: driver})
        j3._run_section(
            lobby3, table3, ps3, gm3, controller3, _SID, env.states_dir, "2026-12-29T15:00:00", max_turns=2,
        )
        assert len(gm3.calls) >= 1, (
            "ein echter, einzelner Altbestand mit genau einer gehaltenen Akte, dessen Log NIE "
            "eine ID gebunden hat, MUSS als Seitenkanal erkannt werden -- `held=1` allein "
            "darf keine zusaetzliche Haerte gegen diesen voellig legitimen Fall erzeugen"
        )


def test_unbound_duplicate_entry_next_to_already_bound_original_stays_held():
    # NEGATIV ("target_to_target_two_dup", "Bei bereits
    # vorhandenem gebundenem Original keinen zusaetzlichen ID-losen Eintrag
    # als Altbestand einstufen"): GENAU der fruehere (zuvor faelschlich
    # positiv erwartete) Zusatzschritt -- ein WEITERER, ID-loser Log-Eintrag
    # mit identischem Text/Turn wird NEBEN dem bereits gebundenen Original
    # angehaengt. Die Herkunftsbindung darf diesen Zusatzeintrag NICHT als
    # denselben bekannten Seitenkanal-Eintrag akzeptieren, nur weil zwei
    # Mitglieder gehalten werden (`held=2` allein ist KEIN Freibrief) --
    # der Abschnitt muss HOLD bleiben, kein neuer stillschweigender Turn.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = build_two_member_table(env, table_id="t-r5-sharedround-dup")
        j3.write_test_profile(env.run_dir)
        j3.open_window(env.run_dir)
        run_dir = env.run_dir

        leader_repair_key = domain.group_repair_key(table.table_id, _SID, _LEADER_CID)
        guest_repair_key = domain.group_repair_key(table.table_id, _SID, _GUEST_CID)
        for rk, pk, cid in ((leader_repair_key, H, _LEADER_CID), (guest_repair_key, G, _GUEST_CID)):
            core_sc.load_or_init_record(
                run_dir, rk, persona_key=pk, char_id=cid,
                operation_key=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            )
        shared_content = _fenced({"marker": "SHARED_ROUND_BOTH_REJECTED"}) + _M
        outgoing = "Gruppenkorrekturanfrage (gemeinsame Runde)"
        outcome = core_sc.send_correction_turn(
            run_dir, role=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            participant=table.leader, turn_idx=6, outgoing_text=outgoing,
            gm_transport=ScriptedGmTransport([shared_content]), table=table,
        )
        assert not outcome.blocked, outcome.reason
        for rk in (leader_repair_key, guest_repair_key):
            core_sc.record_correction_received(run_dir, rk, request_id=outcome.request_id)
            core_sc.mark_hold(run_dir, rk, reason="test_shared_round_both_held")

        # Zusaetzlicher, ID-loser Eintrag NEBEN dem bereits gebundenen
        # Original -- GENAU das Muster, das hier als `target_to_
        # target_two_dup` beschreibt.
        table2 = store.Table.load(run_dir, table.table_id)
        store.submit_to_sl(table2, H, ScriptedGmTransport([shared_content]), 6, outgoing)

        lobby3 = store.Lobby(run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
        table3 = store.Table.load(run_dir, table.table_id)
        ps3 = make_ps_store(root / "schema.json")
        driver = ScriptedDriver([
            ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None)
            for t in ("!save", "Notiz")
        ])
        guest_driver = ScriptedDriver([
            ParticipantDecision(text="(schweigt)", origin_source="fake:scripted", save_payload=None)
            for _ in range(4)
        ])
        gm3 = ScriptedGmTransport(["Fallback (darf nicht erreicht werden)" + _M])
        controller3 = j3.TableController(leader_key=H, drivers={H: driver, G: guest_driver})
        out3 = j3._run_section(
            lobby3, table3, ps3, gm3, controller3, _SID, env.states_dir, "2026-12-29T15:00:00", max_turns=2,
        )
        assert gm3.calls == [], (
            f"ein ID-loser Zusatzeintrag NEBEN einem bereits gebundenen Original darf NIE als "
            f"bekannter Seitenkanal durchgehen -- kein neuer stillschweigender Turn: {gm3.calls}"
        )
        assert not out3.completion.success
        assert "keine Section-Bindung" in (out3.completion.reason or ""), out3.completion.reason


def _shared_group_round_scenario_with_mismatched_binding(extra_submit_kwargs):
    # Baut denselben Zwei-Mitglieder-Seitenkanal-Fall wie der Positivtest
    # oben auf, haengt aber den LETZTEN sl_log-Eintrag mit per
    # `extra_submit_kwargs` abweichenden Bindungsfeldern an (statt der vom
    # Positivtest verwendeten, korrekten Default-Werte), und liefert die
    # SL-Aufrufe des Wiederaufnahme-Laufs zurueck.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = build_two_member_table(env, table_id="t-r6-residual2")
        j3.write_test_profile(env.run_dir)
        j3.open_window(env.run_dir)
        run_dir = env.run_dir

        leader_repair_key = domain.group_repair_key(table.table_id, _SID, _LEADER_CID)
        guest_repair_key = domain.group_repair_key(table.table_id, _SID, _GUEST_CID)
        for rk, pk, cid in ((leader_repair_key, H, _LEADER_CID), (guest_repair_key, G, _GUEST_CID)):
            core_sc.load_or_init_record(
                run_dir, rk, persona_key=pk, char_id=cid,
                operation_key=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            )
        shared_content = _fenced({"marker": "SHARED_ROUND_MISMATCHED_BINDING_R6"}) + _M
        outgoing = "Gruppenkorrekturanfrage (gemeinsame Runde, r6 Residual-#2)"
        outcome = core_sc.send_correction_turn(
            run_dir, role=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            participant=table.leader, turn_idx=6, outgoing_text=outgoing,
            gm_transport=ScriptedGmTransport([shared_content]), table=table,
        )
        assert not outcome.blocked, outcome.reason
        for rk in (leader_repair_key, guest_repair_key):
            core_sc.record_correction_received(run_dir, rk, request_id=outcome.request_id)
            core_sc.mark_hold(run_dir, rk, reason="test_shared_round_both_held_r6_residual2")

        table2 = store.Table.load(run_dir, table.table_id)
        store.submit_to_sl(
            table2, H, ScriptedGmTransport([shared_content]), 6, outgoing, **extra_submit_kwargs,
        )

        lobby3 = store.Lobby(run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
        table3 = store.Table.load(run_dir, table.table_id)
        ps3 = make_ps_store(root / "schema.json")
        driver = ScriptedDriver([
            ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None)
            for t in ("!save", "Notiz")
        ])
        guest_driver = ScriptedDriver([
            ParticipantDecision(text="(schweigt)", origin_source="fake:scripted", save_payload=None)
            for _ in range(4)
        ])
        gm3 = ScriptedGmTransport(["ok"])
        controller3 = j3.TableController(leader_key=H, drivers={H: driver, G: guest_driver})
        j3._run_section(
            lobby3, table3, ps3, gm3, controller3, _SID, env.states_dir, "2026-12-29T15:00:00", max_turns=2,
        )
        return gm3.calls


def test_shared_group_round_with_two_consistently_held_members_rejects_mismatched_binding():
    # NEGATIV: bei
    # ZWEI gehaltenen Mitgliedern entfaellt NUR die `gm_request_id`-Pflicht
    # fuer einen ECHTEN ID-losen Altstand -- Absender- (`origin_persona_key`
    # == Leader) und Generationsbindung (`expected_prev_ref_by_member is
    # None`) bleiben UNABHAENGIG von der Mitgliederzahl verpflichtend, und
    # eine WIDERSPRECHENDE Fremd-ID bleibt selbst bei zwei gehaltenen
    # Mitgliedern ein Fund -- in allen drei Faellen bleibt HOLD bestehen,
    # 0 SL-Aufrufe.
    mismatches = {
        "fremde origin_persona_key": {"origin_persona_key": "not_a_member"},
        "gesetztes expected_prev_ref_by_member": {"expected_prev_ref_by_member": {H: None}},
        "abweichende gm_request_id": {"gm_request_id": "voellig-andere-id"},
    }
    for label, extra_kwargs in mismatches.items():
        calls = _shared_group_round_scenario_with_mismatched_binding(extra_kwargs)
        assert calls == [], (
            f"{label}: ein Zweiteintrag mit widersprechender Bindung darf NIE als bekannter "
            f"Seitenkanal-Eintrag durchgehen, selbst bei zwei gehaltenen Mitgliedern -- HOLD muss "
            f"bestehen bleiben (0 SL-Aufrufe), tatsaechlich: {calls}"
        )


# ---------------------------------------------------------------------------
# §3 Ein beim ZWEITEN/LETZTEN Mitglied erkannter Konflikt darf fuer KEIN
#     Mitglied bereits Current/Version/Persona-State/Guard geschrieben
#     haben -- keine Teilveroeffentlichung.
# ---------------------------------------------------------------------------

def test_conflict_on_second_member_leaves_no_partial_publish_for_first():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, t, ps = build_two_member_table(env, table_id="t-r5-conflict")
        j3.write_test_profile(env.run_dir)
        j3.open_window(env.run_dir)
        a = full_v7_save(_LEADER_CID, name="Leader")
        b = _roster_block(_GUEST_CID, n=3)
        assert set(t.members) == {H, G}, t.members
        # `Table.members`-Reihenfolge ist NICHT garantiert H-zuerst -- der
        # Konflikt muss das LETZTE Mitglied in der TATSAECHLICHEN
        # Iterationsreihenfolge treffen, um den fruehren Bug (Teilveroeffentlichung
        # fuer jedes ZUVOR verarbeitete Mitglied) ueberhaupt zu reproduzieren.
        first_pk, second_pk = t.members
        second_cid = t.chrononaut_ids[second_pk]

        class Cut(BaseException):
            pass

        with patch.object(store, "_resume_and_harvest", side_effect=Cut):
            try:
                store.complete_section(lobby, t, _SID, {H: a, G: b}, env.states_dir, "2026-12-29", _HV, ps)
            except Cut:
                pass
            else:
                raise AssertionError("Kein simulierter Plan-Pin-Abbruch")

        # Zwischenzeitlich eine NEUERE, unabhaengig veroeffentlichte
        # Generation fuer das LETZTE Mitglied in Iterationsreihenfolge -- ein
        # vorher erkennbarer Konflikt beim letzten Mitglied.
        newer = full_v7_save(second_cid, name="Neuer", save_id="new-generation")
        store.publish_current_save(env.run_dir, second_pk, newer, ps, env.states_dir)
        assert store.load_current_save(env.run_dir, second_pk, ps, states_dir=env.states_dir) == newer

        before_saves = _files_snapshot(env.run_dir / "current_saves")
        before_states = _files_snapshot(env.states_dir)

        lobby2 = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
        t2 = store.Table.load(env.run_dir, t.table_id)
        ps2 = make_ps_store(root / "schema.json")
        ctrl = j3.TableController(leader_key=H, drivers={
            pk: j3.ReflectionOnlyDriver(reflection_text="abc") for pk in (H, G)
        })
        gm = ExplodingGmTransport()
        result = j3._run_section(lobby2, t2, ps2, gm, ctrl, _SID, env.states_dir, "2026-12-29T14:00:00").completion

        after_saves = _files_snapshot(env.run_dir / "current_saves")
        after_states = _files_snapshot(env.states_dir)

        assert not result.success, result
        assert gm.calls == 0, "ein vorher erkennbarer Konflikt darf keinen SL-Aufruf ausloesen"
        assert before_saves == after_saves, (
            "KEIN Mitglied (auch nicht das ERSTE, konfliktfreie) darf bei einem vorher erkennbaren "
            f"Konflikt eines ANDEREN Mitglieds geschrieben worden sein: {before_saves} != {after_saves}"
        )
        assert before_states == after_states
        assert store.load_current_save(env.run_dir, second_pk, ps2, states_dir=env.states_dir) == newer, (
            "die zwischenzeitlich neuere Generation des zuletzt verarbeiteten Mitglieds muss unveraendert "
            "erhalten bleiben"
        )
        assert store.load_current_save(env.run_dir, first_pk, ps2, states_dir=env.states_dir) is None, (
            "das ERSTE Mitglied in Iterationsreihenfolge darf trotz eigener Konfliktfreiheit nicht "
            "teilveroeffentlicht worden sein"
        )


# ---------------------------------------------------------------------------
# §4 Ein strukturell leerer/ID-loser privater Rueckgabeblock zaehlt als
#     fehlgeschlagene private Uebernahme -- die Abschlusskarte darf dafuer
#     keinen Erfolg melden.
# ---------------------------------------------------------------------------

def _guest_corrupted_version_file_scenario(kind: str) -> None:
    from mmo_sim.domain.zeitriss import onboarding, saves as zeitriss_saves
    import json as _json

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = j4._build_three_member_table(env, f"t-r5-guest-{kind}")
        j3.write_test_profile(env.run_dir)
        j3.open_window(env.run_dir)
        host = TuiSession(
            root / "host", root / "catalog", H, run_dir=env.run_dir, states_dir=env.states_dir,
            schema_path=root / "schema.json", input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
        )
        guest_lines: list[str] = []
        third_lines: list[str] = []
        guest_path = root / G
        third_path = root / T
        _register_private_figure(guest_path / "onboard", guest_path / "cat", G, _GUEST_CID)
        _register_private_figure(third_path / "onboard", third_path / "cat", T, _THIRD_CID)
        guest_term = TuiSession(
            guest_path / "onboard", guest_path / "cat", G, host_capable=False,
            input_fn=_scripted_input(["2"]), print_fn=guest_lines.append,
        )
        third_term = TuiSession(
            third_path / "onboard", third_path / "cat", T, host_capable=False,
            input_fn=_scripted_input(["2"]), print_fn=third_lines.append,
        )
        host.register_guest_terminal(G, guest_term)
        host.register_guest_terminal(T, third_term)
        before_bytes = _files_snapshot(guest_path)

        guest_block = _roster_block(_GUEST_CID, n=7)
        guest_block["logs"]["notes"] = ["N6 Spur-6"]
        blocks = {
            H: full_v7_save(_LEADER_CID, name="Host"),
            G: guest_block,
            T: full_v7_save(_THIRD_CID, name="Dritter"),
        }
        completion = store.complete_section(lobby, table, _SID, blocks, env.states_dir, "2026-12-29", _HV, ps)
        assert completion.missing == [G]
        corrected = _trim(guest_block)
        _, out = core_sc.pursue_group_save_correction(
            lobby=lobby, table=table, section_id=_SID, harvested=dict(blocks),
            harvest_completion=completion, states_dir=env.states_dir, today="2026-12-29",
            harvest_validator=_HV, persona_state_store=ps, gm_transport=ScriptedGmTransport([_fenced(corrected)]),
            cid_to_pk={_LEADER_CID: H, _GUEST_CID: G, _THIRD_CID: T},
            harvest_extractor=zeitriss_saves.harvest_from_debrief,
        )
        assert out.success
        final_out = store.finalize_section_after_reflection(
            lobby, table, _SID, persona_state_store=ps, states_dir=env.states_dir,
        )
        assert final_out.success
        assert store.load_current_save(env.run_dir, G, ps, states_dir=env.states_dir) == corrected

        guard_path = store._completion_guard_path_for_read(env.run_dir, _GUEST_CID, _SID)
        version_path = env.run_dir / _json.loads(guard_path.read_bytes())["save_path"]
        original_bytes = version_path.read_bytes()
        if kind == "missing":
            version_path.write_text("null")
        else:
            data = _json.loads(original_bytes)
            del data["characters"][0]["id"]
            version_path.write_text(_json.dumps(data))
        try:
            # ZR3330-Save-Haertung: reine
            # Aufrufanpassung an die neue Signatur.
            host._writeback_registered_guest_saves(
                final_out.members_completed,
                context=(table.table_id, _SID, tuple(table.members), dict(table.chrononaut_ids)),
            )
        finally:
            version_path.write_bytes(original_bytes)
        host._print_section_completion_card(guest_term, G, G in final_out.members_completed)
        host._print_section_completion_card(third_term, T, T in final_out.members_completed)

        after_bytes = _files_snapshot(guest_path)
        assert before_bytes == after_bytes, (
            "der private Bestand darf bei einer strukturell ungueltigen Rueckgabe nicht veraendert werden"
        )
        guest_joined = "\n".join(guest_lines)
        assert "kein neuer eigener Save" in guest_joined, guest_joined
        assert "Gueltiger neuer Spielstand gespeichert" not in guest_joined, guest_joined
        third_joined = "\n".join(third_lines)
        assert "Gueltiger neuer Spielstand gespeichert" in third_joined, (
            f"der ANDERE Gast bleibt unabhaengig gruen: {third_joined}"
        )


def test_guest_private_writeback_null_block_shows_no_new_save():
    _guest_corrupted_version_file_scenario("missing")


def test_guest_private_writeback_idless_block_shows_no_new_save():
    _guest_corrupted_version_file_scenario("no_id")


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
