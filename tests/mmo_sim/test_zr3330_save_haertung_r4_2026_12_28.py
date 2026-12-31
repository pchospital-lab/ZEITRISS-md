#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_save_haertung_r4_2026_12_28.py --
ZR3330-Save-Haertung -- Regressionswaechter fuer die vier nachfolgend beschriebenen Blocker:

  §1 save_correction.py (domain): eine bloss REINE Laengenkorrektur darf
     keine erfundene Figur einschmuggeln, keine erhaltene Zeile unbemerkt
     mutieren und keine Altnotiz-Inhalte verlieren/verdoppeln; ein blosser
     Hook-Text deckt eine entfallene Zeile nur, wenn er wirklich eindeutig
     ist (nicht von einer zweiten entfallenen ODER einer erhaltenen Zeile
     geteilt).
  §2 policy.py: nach einem terminalen HOLD muss ein echter neuer Versuch
     (frische save_id, unabhaengig im Spiel entstandene neue Notiz) wieder
     durchkommen -- das alte Korrekturfenster darf keinen neuen Spielzug
     einfrieren.
  §3 store.py: die nachsichtige Resume-Validierung gilt nur bei lueckenlos
     belegter VOLLER fruehere Veroeffentlichung (konsistente Guard-Datei
     fuer JEDES Mitglied) -- sonst greift wieder die strenge Pruefung.
  §4 tui.py: ein privater Lesefehler beim Rueckschreiben eines registrierten
     Gast-Terminals muss auf der Abschlusskarte als "kein neuer eigener
     Save" erscheinen, nicht als falscher Erfolg.

Reiner Testcode gegen echte Implementierungen (`mmo_sim.domain.zeitriss.
save_correction`, `mmo_sim.core.save_correction`, `mmo_sim.core.store`,
`mmo_sim.domain.zeitriss.policy`, `mmo_sim.ui.tui`) -- keine Modellaufrufe,
kein Netz, keine Produktivdaten. Standalone Assert-Skript (Repo-Konvention:
`python3 -IB test_*.py`)."""
from __future__ import annotations

import copy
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
    ScriptedDriver, ScriptedGmTransport, make_env, make_ps_store,
)

from mmo_sim.adapters.base import ParticipantDecision  # noqa: E402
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
_SID = "t-r4-section"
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


def _solo_outcome(a: dict, b: dict) -> tuple[bool, str | None]:
    """Fuehrt den ECHTEN Produktpfad (`app_service.run_play_session` via
    `test_j3`s `_run_section`) fuer einen Solo-Tisch: `!save` liefert `a`,
    eine Korrekturanfrage liefert `b`. Liefert `(erfolg, last_reason)`."""
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps = j3._build_solo_table(Path(td), "t-r4-roster")
        driver = ScriptedDriver([
            ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None)
            for t in ("Im HQ.", "!save", "Notiz")
        ])
        gm = ScriptedGmTransport(["Im HQ.", _fenced(a) + _M, _fenced(b) + _M])
        controller = j3.TableController(leader_key=H, drivers={H: driver})
        out = j3._run_section(
            lobby, table, ps, gm, controller, _SID, env.states_dir, "2026-12-28T10:00:00", max_turns=3,
        )
        from mmo_sim.core import save_correction as core_sc
        record = core_sc.load_record(
            env.run_dir, domain.group_repair_key(table.table_id, _SID, _LEADER_CID),
        )
        return out.completion.success, (record or {}).get("last_reason")


# ---------------------------------------------------------------------------
# §1 (a) insert_N99: eine erfundene Ersatzfigur unter einer im Original NIE
#     vorhandenen id rutscht nicht mehr ueber den Cap-Nachfahren-Vertrag.
# ---------------------------------------------------------------------------

def test_fabricated_replacement_npc_row_stays_drift_not_accepted():
    a = _roster_block(_LEADER_CID)
    b = _trim(a, "N5 Spur-5", "N6 Spur-6")
    row = b["continuity"]["npc_roster"].pop()
    row.update(id="N99", name="Neue Figur", hook="Neuer Auftrag")
    b["continuity"]["npc_roster"].append(row)
    ok, reason = _solo_outcome(a, b)
    assert not ok, "eine erfundene Ersatzfigur (N99) darf keine reine Laengenkorrektur sein"
    assert reason is not None, "ein HOLD muss eine last_reason tragen"
    drift = domain.detect_unjustified_drift(a, b, {"/continuity/npc_roster"}, structural_cap_paths=_CAP)
    assert any("invented_npc_roster_id:N99" in d[0] for d in drift), drift
    # Positivkontrolle: dieselbe Kuerzung OHNE erfundene Ersatzfigur bleibt akzeptiert.
    b_clean = _trim(a, "N5 Spur-5", "N6 Spur-6")
    b_clean["continuity"]["npc_roster"].pop()
    drift_clean = domain.detect_unjustified_drift(
        a, b_clean, {"/continuity/npc_roster"}, structural_cap_paths=_CAP,
    )
    assert drift_clean == [], drift_clean


# ---------------------------------------------------------------------------
# §1 (b) idless_mutation_old_note: eine erhaltene Zeile OHNE id, die ihren
#     Status wechselt, bleibt Drift -- auch wenn zufaellig eine PASSENDE
#     Altnotiz bereits existiert (die faelschlich als "Entfall-Deckung"
#     missdeutet werden koennte).
# ---------------------------------------------------------------------------

def test_idless_row_status_mutation_stays_drift_despite_coincidental_old_note():
    a = _roster_block(_LEADER_CID)
    del a["continuity"]["npc_roster"][4]["id"]
    a["logs"]["notes"] = ["Spur-4"]
    b = _trim(a, "N6 Spur-6")
    b["continuity"]["npc_roster"][4]["status"] = "missing"
    drift = domain.detect_unjustified_drift(a, b, {"/continuity/npc_roster"}, structural_cap_paths=_CAP)
    assert drift, "eine mutierte idless Zeile darf nicht durch eine zufaellig passende Altnotiz gedeckt werden"
    assert any("invented_npc_roster_idless" in d[0] for d in drift), drift


# ---------------------------------------------------------------------------
# §1 (c) Ambiguitaet -- Zwei-Pass-
#     Eindeutigkeitsbindung): zwei entfallene Zeilen mit IDENTISCHEM, selbst
#     UNGEBUNDENEM Hook-Text ("Tor" + "Tor", keine id-Bindung auf keiner
#     Seite) teilen sich eine Figur-Zuordnung unaufloesbar auf -- WELCHE
#     Notiz WELCHER Figur gehoert bleibt beweisbar unentscheidbar, auch wenn
#     genau so viele generische Altnotizen wie entfallene Zeilen vorhanden
#     sind. Der fruehere Stand akzeptierte hier einen blossen Zahlen-
#     abgleich ("Tor + Tor gelingt") -- die tatsaechliche
#     Abnahme ("Unaufloesbare Zuordnung
#     haelt") verlangt fuer GENAU diesen Fall HOLD, NICHT Erfolg; das war
#     eine bestaetigte Regression, keine gueltige Vorgabe. Traegt dagegen
#     MINDESTENS eine Notiz eine explizite id-Bindung ("N6 Tor"), bindet
#     PASS 1 diese Zeile GLOBAL eindeutig zuerst -- fuer die verbleibende
#     EINE offene Figur zaehlt danach der letzte verbleibende generische
#     Beleg eindeutig (genau eine Restnotiz fuer genau eine Restfigur,
#     reihenfolgeunabhaengig, Counter-basiert). NUR ein echter Notizmangel
#     (weniger Belege als Zeilen), eine WEITERHIN ERHALTENE Konkurrenzzeile
#     mit demselben Hook, ODER mehr als EINE nach PASS 1 noch
#     unaufgeloeste Figur mit demselben Hook haelt tatsaechlich.
# ---------------------------------------------------------------------------

def _roster_with_tail_hook(hook_from_index: int = 6, n: int = 8) -> dict:
    a = full_v7_save(_LEADER_CID, name="Probe")
    a["continuity"]["active_npc_ids"] = ["N0"]
    a["continuity"]["npc_roster"] = [
        dict(id=f"N{i}", name=f"Figur-{i}", callsign=f"C{i}", role="contact", trait="",
             scope="personal", owner_id=_LEADER_CID, bond="neutral",
             status="attached" if i == 0 else "hq", last_seen="hq", offscreen="",
             hook=("Tor" if i >= hook_from_index else f"Spur-{i}"))
        for i in range(n)
    ]
    return a


def test_two_rows_sharing_identical_hook_text_resolved_by_exact_count_not_identity():
    # Positivkontrolle: MINDESTENS eine Notiz traegt eine explizite
    # id-Bindung ('N6 Tor') -- PASS 1 bindet N6 damit GLOBAL eindeutig,
    # fuer die eine verbleibende Figur (N7) zaehlt danach der letzte
    # verbleibende generische Beleg eindeutig. Gelingt unabhaengig von der
    # Reihenfolge (Counter-basiert).
    for notes in (["N6 Tor", "Tor"], ["Tor", "N6 Tor"], ["N6 Tor", "N7 Tor"], ["N7 Tor", "N6 Tor"]):
        a = _roster_with_tail_hook()
        a["logs"]["notes"] = list(notes)
        b = _trim(a)
        loss = domain.detect_structural_cap_overflow_silent_trace_loss(a, b, _CAP)
        assert loss == [], (notes, loss)
    # "Unaufloesbare Zuordnung haelt":
    # zwei entfallene Zeilen teilen sich den Hook "Tor" -- BEIDE Notizen
    # sind dabei selbst UNGEBUNDEN (kein "N6 Tor"/"N7 Tor", nur der blosse
    # Text "Tor" zweimal). Ein reiner Zahlenabgleich (zwei Notizen fuer
    # zwei Zeilen) beweist NICHT, welche Notiz welche Figur meint -- das
    # haelt vollstaendig, auch OHNE jede erhaltene Konkurrenzzeile
    # (vormals faelschlich als Erfolg erwartet).
    a = _roster_with_tail_hook()
    a["logs"]["notes"] = ["Tor", "Tor"]
    b = _trim(a)
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(a, b, _CAP)
    assert loss == ["Tor", "Tor"], loss
    # Negativkontrolle 1 (echter Notizmangel): beide Notizen sind dieselbe
    # kanonische Form fuer N6 -- fuer N7 bleibt dann GAR kein Beleg (weder
    # kanonisch noch blosser Hook-Text "Tor" ist ueberhaupt vorhanden).
    a = _roster_with_tail_hook()
    a["logs"]["notes"] = ["N6 Tor", "N6 Tor"]
    b = _trim(a)
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(a, b, _CAP)
    assert loss == ["Tor"], loss
    # Negativkontrolle 2 (retained-Konkurrenz): zwei entfallene Zeilen teilen
    # den Hook "Tor" -- UND eine WEITERHIN ERHALTENE Zeile traegt denselben
    # Hook. Selbst mit zahlenmaessig ausreichenden generischen Belegen (zwei
    # "Tor"-Notizen fuer zwei entfallene Zeilen) bleibt die Zuordnung mit der
    # erhaltenen Zeile konkurrierend unaufloesbar -- haelt vollstaendig.
    a = _roster_with_tail_hook()
    a["continuity"]["npc_roster"][5]["hook"] = "Tor"  # bleibt erhalten (Index < 6)
    a["logs"]["notes"] = ["Tor", "Tor"]
    b = _trim(a)
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(a, b, _CAP)
    assert loss == ["Tor", "Tor"], loss


# ---------------------------------------------------------------------------
# §1 (d) retained_and_removed_share_hook: eine ungebundene Altspur zaehlt
#     NICHT, wenn eine WEITERHIN ERHALTENE Zeile denselben Hook-Text traegt.
# ---------------------------------------------------------------------------

def test_retained_row_sharing_hook_text_does_not_cover_removed_row():
    a = full_v7_save(_LEADER_CID, name="Probe")
    a["continuity"]["active_npc_ids"] = ["N0"]
    a["continuity"]["npc_roster"] = [
        dict(id=f"N{i}", name=f"Figur-{i}", callsign=f"C{i}", role="contact", trait="",
             scope="personal", owner_id=_LEADER_CID, bond="neutral",
             status="attached" if i == 0 else "hq", last_seen="hq", offscreen="", hook=f"Spur-{i}")
        for i in range(8)
    ]
    a["continuity"]["npc_roster"][5]["hook"] = "Tor"  # bleibt erhalten (Index < 6)
    a["continuity"]["npc_roster"][6]["hook"] = "Tor"  # entfaellt (Index >= 6)
    a["logs"]["notes"] = ["Tor", "N7 Spur-7"]
    b = _trim(a)
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(a, b, _CAP)
    assert loss, "die bare 'Tor'-Notiz koennte ebenso die erhaltene N5-Zeile meinen -- keine Deckung fuer N6"
    assert "Tor" in loss, loss


# ---------------------------------------------------------------------------
# §1 (e) Altinhalt-Erhalt: eine bestehende Notiz darf durch eine neue
#     kanonische Spurnotiz nicht ERSETZT (verloren) werden -- nur ANHAENGEN
#     ist zulaessig. Eine bereits ausreichende Deckung darf nicht ZUSAETZLICH
#     dupliziert werden.
# ---------------------------------------------------------------------------

def test_overwriting_old_note_loses_content_stays_uncovered():
    a = _roster_block(_LEADER_CID)
    a["logs"]["notes"] = ["Andere Spur"]
    b = _trim(a)
    b["logs"]["notes"][0] = "N6 Spur-6"  # ERSETZT statt anzuhaengen
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(a, b, _CAP)
    assert loss and any("verloren" in entry for entry in loss), loss
    # Positivkontrolle: dieselbe Notiz ANGEHAENGT (nicht ersetzt) ist sauber.
    b_ok = _trim(a, "N6 Spur-6")
    loss_ok = domain.detect_structural_cap_overflow_silent_trace_loss(a, b_ok, _CAP)
    assert loss_ok == [], loss_ok


def test_duplicate_note_addition_for_already_covered_row_stays_uncovered():
    a = _roster_block(_LEADER_CID)
    a["logs"]["notes"] = ["N6 Spur-6"]
    b = _trim(a, "N6 Spur-6")  # dieselbe Notiz EIN ZWEITES Mal
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(a, b, _CAP)
    assert loss and any("unerklaert" in entry for entry in loss), loss


# ---------------------------------------------------------------------------
# §1 (f) double_overflow_move: eine reine Indexverschiebung (notes[] selbst
#     schrumpft am Anfang) bleibt Halt, aber als EINHEITLICHE Budget-
#     Kategorie (`structural_cap_overflow_silent_trace_loss`), NICHT als
#     `unjustified_semantic_drift` (keine Index-Fehlalarme).
# ---------------------------------------------------------------------------

def test_double_overflow_note_shift_holds_as_budget_category_not_drift():
    a = _roster_block(_LEADER_CID)
    a["logs"]["notes"] = [f"Alt-{i}" for i in range(25)]
    b = _trim(a)
    b["logs"]["notes"] = a["logs"]["notes"][2:] + ["N6 Spur-6"]
    drift = domain.detect_unjustified_drift(a, b, {"/continuity/npc_roster"}, structural_cap_paths=_CAP)
    assert drift == [], ("double_overflow_move darf keine Drift sein (reine Verschiebung)", drift)
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(a, b, _CAP)
    assert loss, "zwei beliebige Altnotizen (Alt-0/Alt-1) duerfen trotz Budget-Ueberlauf nicht spurlos verschwinden"


# ---------------------------------------------------------------------------
# §2 Nach einem HOLD muss ein echter neuer Versuch durchkommen -- weder eine
#     schlicht FRISCHE save_id noch eine unabhaengig im Spiel entstandene
#     neue Notiz duerfen als Ruecksturz in den abgelehnten Entwurf gelten.
# ---------------------------------------------------------------------------

def _retry_setup(root: Path):
    env, lobby, table, ps = j3._build_solo_table(root, "t-r4-retry")
    prev = _register_private_figure(root / "private", root / "cat", H, _LEADER_CID)
    store.publish_current_save(env.run_dir, H, prev, ps, env.states_dir)
    a = _roster_block(_LEADER_CID)
    a["parent_save_id"] = prev["save_id"]
    cut = _trim(a)
    good = _trim(a, "N6 Spur-6")
    return env, lobby, table, ps, prev, a, cut, good


def _reload(env, table_id):
    return (
        store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy()),
        store.Table.load(env.run_dir, table_id),
        make_ps_store(env.run_dir.parent / "schema.json"),
    )


def _play(env, lobby, table, ps, turns, replies, idx=0):
    driver = ScriptedDriver([
        ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None) for t in turns
    ])
    gm = ScriptedGmTransport(replies)
    controller = j3.TableController(leader_key=H, drivers={H: driver})
    return j3._run_section(
        lobby, table, ps, gm, controller, _SID, env.states_dir, f"2026-12-28T{10 + idx}:00:00",
        max_turns=len(turns),
    )


def test_fresh_save_id_after_hold_is_not_treated_as_rejected_repeat():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps, prev, a, cut, good = _retry_setup(Path(td))
        out1 = _play(env, lobby, table, ps, ["Im HQ.", "!save", "Notiz"], ["Im HQ.", _fenced(a) + _M, _fenced(cut) + _M])
        assert not out1.completion.success
        good = copy.deepcopy(good)
        good["save_id"] = "fixture-fresh-002"
        lobby, table, ps = _reload(env, table.table_id)
        out2 = _play(env, lobby, table, ps, ["!save", "Notiz"], [_fenced(good) + _M], idx=1)
        saved = store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir)
        assert out2.completion.success and saved == good, (
            "eine frische save_id allein darf einen ansonsten gesund gedeckten Neuversuch nicht erneut halten"
        )


def test_independent_narrative_note_after_hold_is_not_treated_as_drift():
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps, prev, a, cut, good = _retry_setup(Path(td))
        out1 = _play(env, lobby, table, ps, ["Im HQ.", "!save", "Notiz"], ["Im HQ.", _fenced(a) + _M, _fenced(cut) + _M])
        assert not out1.completion.success
        lobby, table, ps = _reload(env, table.table_id)
        _play(env, lobby, table, ps, ["Ich befrage Figur-1 im HQ."], ["Figur-1 nennt den Treffpunkt am Hafen."], idx=1)
        good = copy.deepcopy(good)
        good["logs"]["notes"].append("Figur-1 nennt den Treffpunkt am Hafen.")
        lobby, table, ps = _reload(env, table.table_id)
        out3 = _play(env, lobby, table, ps, ["!save", "Notiz"], [_fenced(good) + _M], idx=2)
        saved = store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir)
        assert out3.completion.success and saved == good, (
            "eine unabhaengig im Spiel entstandene neue Notiz darf einen Neuversuch nicht als Drift halten"
        )


# ---------------------------------------------------------------------------
# §3 Die nachsichtige Resume-Validierung gilt nur bei lueckenlos belegter
#     VOLLER fruehere Veroeffentlichung -- ein verwaister Rosterverweis ohne
#     jede vorherige Guard-Datei darf nicht mehr regulaer veroeffentlichen.
# ---------------------------------------------------------------------------

def test_orphan_reference_without_prior_guard_no_longer_publishes_on_resume():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        from _section_completion_resume_fixtures import build_two_member_table
        lobby, t, ps = build_two_member_table(env, table_id="t-r4-switch")
        j3.write_test_profile(env.run_dir)
        j3.open_window(env.run_dir)
        a = full_v7_save(_LEADER_CID, name="Leader")
        b = _roster_block(_GUEST_CID, n=3)
        b["continuity"]["npc_roster"].pop(0)  # orphan: active_npc_ids verweist ins Leere

        class Cut(BaseException):
            pass

        from mmo_sim.domain.zeitriss import save_validation as save_validation_lib

        # Dieser Fall tritt als ZWEI getrennte Prozesse auf:
        # der ERSTE (unveraenderter #3330-BASISstand, VOR dem Orphan-Check)
        # pinnt den Plan noch OHNE diese Pruefung; der ZWEITE (hier: der
        # patchte Tree) nimmt den bereits gepinnten Plan wieder auf. Dieselbe
        # Zwei-Prozess-Reihenfolge wird hier durch einen temporaeren Bypass
        # GENAU dieser EINEN (zusaetzlich eingefuehrten) Pruefung nachgebildet
        # -- NICHT durch eine generelle Lockerung.
        with patch.object(save_validation_lib, "_npc_roster_orphan_active_id_errors", return_value=[]):
            with patch.object(store, "_resume_and_harvest", side_effect=Cut):
                try:
                    store.complete_section(lobby, t, _SID, {H: a, G: b}, env.states_dir, "2026-12-28", _HV, ps)
                except Cut:
                    pass
                else:
                    raise AssertionError("Kein simulierter Plan-Pin-Abbruch")
        assert store.load_current_save(env.run_dir, G, ps, states_dir=env.states_dir) is None
        assert store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir) is None

        lobby2 = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
        t2 = store.Table.load(env.run_dir, t.table_id)
        ps2 = make_ps_store(root / "schema.json")
        ctrl = j3.TableController(leader_key=H, drivers={
            pk: j3.ReflectionOnlyDriver(reflection_text="abc") for pk in (H, G)
        })
        gm = j3.ExplodingGmTransport()
        result = j3._run_section(lobby2, t2, ps2, gm, ctrl, _SID, env.states_dir, "2026-12-28T14:00:00").completion
        assert not result.success, (
            "ein verwaister Rosterverweis ohne jede vorherige Guard-Datei darf beim Resume nicht regulaer "
            f"veroeffentlichen: {result}"
        )
        assert store.load_current_save(env.run_dir, G, ps2, states_dir=env.states_dir) is None, (
            "ohne Veroeffentlichungsnachweis darf kein neuer Save fuer den Gast geschrieben werden"
        )


def _files_snapshot(d: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in d.rglob("*") if p.is_file()}


def _switch_scenario(root: Path, case: str) -> dict:
    """Pinnt einen Plan mit den früheren Prüfregeln und öffnet anschließend
    Lobby, Tisch und Persona-Speicher neu. Die Wiederaufnahme prüft den
    gespeicherten Zustand mit den aktuellen Regeln im selben Prozess.
    """
    from mmo_sim.domain.zeitriss import save_validation as save_validation_lib

    env = make_env(root)
    from _section_completion_resume_fixtures import build_two_member_table
    lobby, t, ps = build_two_member_table(env, table_id=f"t-r4b-{case}")
    j3.write_test_profile(env.run_dir)
    j3.open_window(env.run_dir)
    a = full_v7_save(_LEADER_CID, name="Leader")
    b = _roster_block(_GUEST_CID, n=3)
    if case.startswith("orphan") or case == "bad_guard":
        b["continuity"]["npc_roster"].pop(0)  # aktiver Verweis ins Leere
    if case.startswith("duplicate"):
        b["continuity"]["npc_roster"][2]["id"] = "N1"  # Dopplung innerhalb des Rosters

    def commit():
        return store.complete_section(lobby, t, _SID, {H: a, G: b}, env.states_dir, "2026-12-28", _HV, ps)

    with patch.object(save_validation_lib, "_npc_roster_orphan_active_id_errors", return_value=[]), \
         patch.object(save_validation_lib, "_npc_roster_duplicate_id_errors", return_value=[]):
        if case.endswith("pin"):
            class Cut(BaseException):
                pass

            with patch.object(store, "_resume_and_harvest", side_effect=Cut):
                try:
                    commit()
                except Cut:
                    pass
                else:
                    raise AssertionError("Kein simulierter Plan-Pin-Abbruch")
            assert store.load_current_save(env.run_dir, G, ps, states_dir=env.states_dir) is None
            assert store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir) is None
        else:
            commit_result = commit()
            assert commit_result.success and store.load_current_save(env.run_dir, G, ps, states_dir=env.states_dir) == b
            store.return_to_lobby(lobby, t)
        if case == "bad_guard":
            guard_path = store._completion_guard_path_for_read(env.run_dir, _GUEST_CID, _SID)
            import json as _json
            data = _json.loads(guard_path.read_bytes())
            data["save_sha256"] = "0" * 64
            guard_path.write_text(_json.dumps(data))

    lobby2 = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
    t2 = store.Table.load(env.run_dir, t.table_id)
    ps2 = make_ps_store(root / "schema.json")
    if case.endswith("pin"):
        assert store.load_current_save(env.run_dir, H, ps2, states_dir=env.states_dir) is None
        assert store.load_current_save(env.run_dir, G, ps2, states_dir=env.states_dir) is None
    before_current_saves = _files_snapshot(env.run_dir / "current_saves")
    before_states = _files_snapshot(env.states_dir)
    ctrl = j3.TableController(leader_key=H, drivers={
        pk: j3.ReflectionOnlyDriver(reflection_text="abc") for pk in (H, G)
    })
    gm = j3.ExplodingGmTransport()
    result = j3._run_section(lobby2, t2, ps2, gm, ctrl, _SID, env.states_dir, "2026-12-28T14:00:00").completion
    after_current_saves = _files_snapshot(env.run_dir / "current_saves")
    after_states = _files_snapshot(env.states_dir)
    return dict(
        ok=result.success,
        current_is_plan=store.load_current_save(env.run_dir, G, ps2, states_dir=env.states_dir) == b,
        same_saves=before_current_saves == after_current_saves,
        same_states=before_states == after_states,
    )


# ---------------------------------------------------------------------------
# §3: `duplicate_pin` als Spiegel zu
#     `orphan_pin` -- UND die Nachsichts-Kontrollen (`orphan_written`/
#     `duplicate_written` muessen weiter nachsichtig schliessen,
#     `bad_guard` muss weiter halten).
# ---------------------------------------------------------------------------

def test_duplicate_reference_without_prior_guard_no_longer_publishes_on_resume():
    with tempfile.TemporaryDirectory() as td:
        after = _switch_scenario(Path(td), "duplicate_pin")
    assert not after["ok"], (
        f"eine doppelte Roster-ID ohne jede vorherige Guard-Datei darf beim Resume nicht regulaer "
        f"veroeffentlichen: {after}"
    )
    assert not after["current_is_plan"], after


def test_already_fully_published_orphan_or_duplicate_resume_stays_lenient():
    for case in ("orphan_written", "duplicate_written"):
        with tempfile.TemporaryDirectory() as td:
            after = _switch_scenario(Path(td), case)
        assert after["ok"] and after["current_is_plan"], (case, after)
        # `same_saves` ist der relevante "kein neuer Publish"-Beleg (
        # identische Save-Dateien, kein neuer Push).
        # `same_states` darf sich AENDERN (Reflexionszustand-Zeitstempel o.ae.,
        # "Aenderungen am Reflexionszustand sind dabei
        # zulaessig") -- bestaetigt durch die eigene Probe (`same_states=false` fuer BEIDE Faelle).
        assert after["same_saves"], (
            case, f"eine bereits VOLLSTAENDIG veroeffentlichte Altveroeffentlichung darf beim Resume keine neuen "
            f"Save-Bytes schreiben: {after}",
        )


def test_corrupted_guard_still_holds_on_resume():
    with tempfile.TemporaryDirectory() as td:
        after = _switch_scenario(Path(td), "bad_guard")
    assert not after["ok"], (
        f"eine widerspruechliche (korrupte) Guard-Datei ist kein Beleg fuer eine echte Veroeffentlichung: {after}"
    )


# ---------------------------------------------------------------------------
# §1 (b): `idless_mutation_old_note` zusaetzlich ueber
#     den echten Produktpfad (nicht nur Funktionsebene) -- analog zu
#     `insert_N99`.
# ---------------------------------------------------------------------------

def test_idless_row_status_mutation_stays_drift_via_real_product_path():
    a = _roster_block(_LEADER_CID)
    del a["continuity"]["npc_roster"][4]["id"]
    a["logs"]["notes"] = ["Spur-4"]
    b = _trim(a, "N6 Spur-6")
    b["continuity"]["npc_roster"][4]["status"] = "missing"
    ok, reason = _solo_outcome(a, b)
    assert not ok, "eine mutierte idless Zeile darf nicht durch eine zufaellig passende Altnotiz gedeckt werden"
    assert reason is not None, "ein HOLD muss eine last_reason tragen"


# ---------------------------------------------------------------------------
# §4 Ein privater Lesefehler beim Rueckschreiben eines registrierten Gast-
#     Terminals muss auf dessen Abschlusskarte als "kein neuer eigener
#     Save" erscheinen -- nicht als falscher Erfolg.
# ---------------------------------------------------------------------------

def _guest_read_error_scenario(error_pk: str, other_pk: str, error_cid: str, other_cid: str) -> None:
    """§4-Kernszenario, parameterisiert auf DIE Partei, die den privaten
    Lesefehler erhaelt: der Fix
    (`private_writeback_rejected`-Menge) muss positions-/namensunabhaengig
    sein, nicht zufaellig nur fuer `guest_pk` zutreffend."""
    from mmo_sim.domain.zeitriss import onboarding, saves as zeitriss_saves

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = j4._build_three_member_table(env, f"t-r4-guest-{error_pk}")
        j3.write_test_profile(env.run_dir)
        j3.open_window(env.run_dir)
        host = TuiSession(
            root / "host", root / "catalog", H, run_dir=env.run_dir, states_dir=env.states_dir,
            schema_path=root / "schema.json", input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
        )
        error_lines: list[str] = []
        other_lines: list[str] = []
        error_path = root / error_pk
        other_path = root / other_pk
        _register_private_figure(error_path / "onboard", error_path / "cat", error_pk, error_cid)
        _register_private_figure(other_path / "onboard", other_path / "cat", other_pk, other_cid)
        error_term = TuiSession(
            error_path / "onboard", error_path / "cat", error_pk, host_capable=False,
            input_fn=_scripted_input(["2"]), print_fn=error_lines.append,
        )
        other_term = TuiSession(
            other_path / "onboard", other_path / "cat", other_pk, host_capable=False,
            input_fn=_scripted_input(["2"]), print_fn=other_lines.append,
        )
        host.register_guest_terminal(error_pk, error_term)
        host.register_guest_terminal(other_pk, other_term)
        before_bytes = {p: p.read_bytes() for p in error_path.rglob("*") if p.is_file()}

        error_block = _roster_block(error_cid, n=7)
        error_block["logs"]["notes"] = ["N6 Spur-6"]
        blocks = {
            H: full_v7_save(_LEADER_CID, name="Host"),
            error_pk: error_block,
            other_pk: full_v7_save(other_cid, name="Andere"),
        }
        completion = store.complete_section(lobby, table, _SID, blocks, env.states_dir, "2026-12-28", _HV, ps)
        assert completion.missing == [error_pk]
        corrected = _trim(error_block)
        gm = __import__("mmo_sim.core.save_correction", fromlist=["pursue_group_save_correction"])
        _, out = gm.pursue_group_save_correction(
            lobby=lobby, table=table, section_id=_SID, harvested=dict(blocks),
            harvest_completion=completion, states_dir=env.states_dir, today="2026-12-28",
            harvest_validator=_HV, persona_state_store=ps, gm_transport=ScriptedGmTransport([_fenced(corrected)]),
            cid_to_pk={_LEADER_CID: H, error_cid: error_pk, other_cid: other_pk},
            harvest_extractor=zeitriss_saves.harvest_from_debrief,
        )
        assert out.success
        final_out = store.finalize_section_after_reflection(
            lobby, table, _SID, persona_state_store=ps, states_dir=env.states_dir,
        )
        assert final_out.success
        assert store.load_current_save(env.run_dir, error_pk, ps, states_dir=env.states_dir) == corrected

        real_load = store.load_current_save_or_raise

        def load_with_error(run_dir, pk, *args, **kwargs):
            if pk == error_pk:
                raise store.CurrentSaveUnavailableError("Synthetischer Lesefehler")
            return real_load(run_dir, pk, *args, **kwargs)

        with patch.object(store, "load_current_save_or_raise", side_effect=load_with_error):
            # ZR3330-Save-Haertung: reine
            # Aufrufanpassung an die neue Signatur.
            host._writeback_registered_guest_saves(
                final_out.members_completed,
                context=(table.table_id, _SID, tuple(table.members), dict(table.chrononaut_ids)),
            )
        host._print_section_completion_card(error_term, error_pk, error_pk in final_out.members_completed)
        host._print_section_completion_card(other_term, other_pk, other_pk in final_out.members_completed)

        after_bytes = {p: p.read_bytes() for p in error_path.rglob("*") if p.is_file()}
        assert before_bytes == after_bytes, "der private Bestand darf bei einem Lesefehler nicht veraendert werden"
        error_joined = "\n".join(error_lines)
        assert "kein neuer eigener Save" in error_joined, error_joined
        assert "Gueltiger neuer Spielstand gespeichert" not in error_joined, error_joined
        # Fremddetail-Schutz: weder die fremde Chrononauten-ID noch der rohe
        # Exception-Text duerfen auf der Karte des FEHLERHAFTEN Terminals auftauchen.
        assert other_cid not in error_joined and "Synthetischer Lesefehler" not in error_joined, error_joined
        other_joined = "\n".join(other_lines)
        assert "Gueltiger neuer Spielstand gespeichert" in other_joined, (
            f"die ANDERE Partei bleibt unabhaengig gruen: {other_joined}"
        )


def test_guest_private_read_error_shows_no_new_save_not_false_success():
    _guest_read_error_scenario(G, T, _GUEST_CID, _THIRD_CID)


def test_third_party_private_read_error_shows_no_new_save_position_independent():
    # Weiterer Fall: derselbe Fehler trifft jetzt NICHT guest_pk,
    # sondern third_pk -- derselbe Schutz muss unabhaengig von Position/
    # Name greifen (Set-basierter Fix, kein Einzel-/Index-Flag).
    _guest_read_error_scenario(T, G, _THIRD_CID, _GUEST_CID)


def _run_all() -> int:
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for fn in fns:
        try:
            fn()
        except Exception:
            import traceback
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
            continue
        print(f"OK   {fn.__name__}")
        passed += 1
    print(f"\n{passed}/{len(fns)} passed")
    return 0 if passed == len(fns) else 1


if __name__ == "__main__":
    raise SystemExit(_run_all())
