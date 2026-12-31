#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_save_haertung_r7_2026_12_29.py --
ZR3330-Save-Haertung -- Regressionswaechter fuer die unter §1/§2a/§2b/§3/§4 beschriebenen Korrekturen:

  §1/§2a domain/zeitriss/save_correction.py: zwei physisch IDENTISCHE
     Kopien derselben kanonischen Altnotiz (einer ERHALTENEN ODER einer
     ENTFALLENEN Figur) decken NICHT zusaetzlich eine ZWEITE, andere
     entfallene Zeile (`two_old`); zwei strukturell VERSCHIEDENE entfallene
     Zeilen, die zufaellig auf dieselbe kanonische Zeichenkette verketten,
     bleiben unaufloesbar (`canonical_collision`); ein geaenderter
     Kuerzungsvorschlag OHNE neuen Spielzug darf einen bereits verworfenen
     Doppelbeleg nicht als unbeteiligten neuen Inhalt durchlassen
     (`switch`).
  §2b core/runtime.py: die Herkunftsbindung eines ID-losen Log-Eintrags
     haengt NICHT an der blossen Anzahl gehaltener Akten -- ein echter
     Altbestand mit GENAU EINER gehaltenen Akte und OHNE jede jemals
     gebundene ID im Log bleibt fortsetzbar (`r5_to_target_solo`-Muster),
     waehrend ein ID-loser ZUSATZeintrag NEBEN einem bereits gebundenen
     Original bei ZWEI gehaltenen Akten HOLD bleibt (`target_to_target_
     two_dup`-Muster).
  §3 core/store.py: ein durch ein Verzeichnis belegter direkter Speicherpfad
     oder eine durch eine Datei belegte Versionsverzeichnis-Position halten
     VOR jedem Schreibzugriff (`direct_dir`/`versions_file`); eine direkte
     Datei mit vom bestaetigten Versionsstand ABWEICHENDEM Inhalt zaehlt
     beim Nachholen NICHT als konsistenter Beleg (`catchup_invalid`).
  §4 ui/tui.py + core/store.py: GENAU EIN Rohpuffer fuer Hash, Dekodierung,
     Validierung und Uebernahme -- aendern sich die Bytes der Versionsdatei
     ZWISCHEN zwei getrennten Lesungen, darf das NICHT zu einer falschen
     Uebernahme fuehren (`between_reads`).

Reiner Testcode gegen echte Implementierungen -- keine Modellaufrufe, kein
Netz, keine Produktivdaten, echte Persistenz ausschliesslich im
synthetischen `tempfile`-Testverzeichnis. NICHT-TAUTOLOGISCH: jede
Assertion prueft tatsaechliches Produktverhalten; jeder hier gepruefte
Negativfall schlaegt auf dem zuvor ungepatchten Stand nachweislich
FEHL (rote Gegenprobe gegen den unveraenderten Code fuer die
rote Gegenprobe). Standalone Assert-Skript (Repo-Konvention: `python3 -IB
test_*.py`), zusaetzlich pytest-kompatibel (Funktionen beginnen mit
`test_`)."""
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
    ExplodingGmTransport, ReflectionOnlyDriver, ScriptedDriver, ScriptedGmTransport,
    build_two_member_table, make_env, make_ps_store,
)

from mmo_sim.adapters.base import ParticipantDecision  # noqa: E402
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
_SID = "t-r7-section"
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


def _play(env, lobby, table, ps, turns, replies, idx=0, max_turns=None):
    driver = ScriptedDriver([
        ParticipantDecision(text=t, origin_source="fake:scripted", save_payload=None) for t in turns
    ])
    gm = ScriptedGmTransport(replies)
    controller = j3.TableController(leader_key=H, drivers={H: driver})
    out = j3._run_section(
        lobby, table, ps, gm, controller, _SID, env.states_dir,
        f"2026-12-29T{10 + idx}:00:00", max_turns=max_turns or len(turns),
    )
    return out.completion, gm.calls


def _solo(a: dict, b: dict):
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps = j3._build_solo_table(Path(td), "t-r7-solo")
        assert not _HV.validate_block(a, _LEADER_CID)
        out, calls = _play(env, lobby, table, ps, ["Im HQ.", "!save", "Notiz"], ["Im HQ.", _fenced(a) + _M, _fenced(b)])
        current = store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir)
        gp = store._completion_guard_path_for_read(env.run_dir, _LEADER_CID, _SID)
        return dict(
            ok=out.success, current=current, guard=gp.exists(),
            final=store._completion_final_path(env.run_dir, _SID).exists(), calls=len(calls),
        )


# ---------------------------------------------------------------------------
# §1 -- zwei identische Kopien decken nicht zwei verschiedene Zeilen
# ---------------------------------------------------------------------------

def test_s1_two_identical_retained_canonical_copies_do_not_cover_separate_removed_row():
    """Negativfall (`two_old`): N5 (erhalten,
    hook='Tor') hat als EIGENE kanonische Form 'N5 Tor'. Die Altnotizliste
    traegt diesen Text ZWEIMAL. Das entfallende N6 (hook='N5 Tor', blosser
    Hook-Text identisch mit N5s eigener kanonischer Form) darf dadurch
    NICHT zusaetzlich als gedeckt gelten -- beide Kopien gehoeren
    strukturell zu N5s eigener Identitaetsmarke, keine zweite, unabhaengige
    Kopie beweist N6. Auf dem zuvor ungepatchten Stand reicht der blosse
    Zahlenueberschuss (2 Kopien) faelschlich als Deckung fuer N6."""
    a = _roster_block(_LEADER_CID)
    rows = a["continuity"]["npc_roster"]
    rows[5]["hook"] = "Tor"
    rows[6]["hook"] = "N5 Tor"
    a["logs"]["notes"] = ["N5 Tor", "N5 Tor"]
    b = _trim(a)  # keine eigene Notiz fuer N6
    row = _solo(a, b)
    assert not row["ok"], "r7-Fix: zwei Kopien von N5s eigener kanonischer Form duerfen N6 nicht mitdecken"
    assert row["current"] is None, row
    assert not row["guard"] and not row["final"], row


def test_s1_canonical_collision_between_distinct_removed_rows_holds():
    """Negativfall (`canonical_collision`):
    id='K'+hook='Tor offen' UND id='K Tor'+hook='offen' verketten beide
    zur IDENTISCHEN kanonischen Zeichenkette 'K Tor offen' -- strukturell
    unaufloesbar, WELCHE der beiden neu eingereichten 'K Tor offen'-Kopien
    zu welcher Zeile gehoert. Zwei Kopien beseitigen diese Mehrdeutigkeit
    NICHT. Auf dem zuvor ungepatchten Stand verbraucht PASS 1 beide Kopien
    unabhaengig fuer beide Zeilen und meldet faelschlich Erfolg."""
    a = _roster_block(_LEADER_CID, n=8)
    rows = a["continuity"]["npc_roster"]
    rows[6].update(id="K", hook="Tor offen")
    rows[7].update(id="K Tor", hook="offen")
    a["logs"]["notes"] = []
    b = _trim(a, "K Tor offen", "K Tor offen")
    row = _solo(a, b)
    assert not row["ok"], "r7-Fix: eine kanonische Kollision bleibt trotz zweier Kopien unaufloesbar"
    assert row["current"] is None, row
    assert not row["guard"] and not row["final"], row


def _switch_retry_scenario(td: Path, drop_hook: bool):
    """Nachbildet (`switch`/`switch_no_hook`): ein erster
    Entwurf streicht N6 mit einem doppelten, unbelegten Hook-Text und wird
    gehalten. Der RETRY (OHNE neuen Spielzug) streicht stattdessen N5 und
    behaelt N6 -- der aus dem ersten Versuch uebrig gebliebene Doppeltext
    'N6 Spur-6' (N6s EIGENE kanonische Form) darf dabei NICHT als
    unbeteiligter neuer Inhalt durchgehen."""
    env, lobby, table, ps = j3._build_solo_table(td, "t-r7-switch")
    prev = _register_private_figure(td / "private", td / "cat", H, _LEADER_CID)
    store.publish_current_save(env.run_dir, H, prev, ps, env.states_dir)
    a = _roster_block(_LEADER_CID)
    a["parent_save_id"] = prev["save_id"]
    if drop_hook:
        a["continuity"]["npc_roster"][5]["hook"] = ""
    bad = _trim(a, "N6 Spur-6", "N6 Spur-6")
    first, _calls = _play(
        env, lobby, table, ps, ["Im HQ.", "!save", "Notiz"], ["Im HQ.", _fenced(a) + _M, _fenced(bad)],
    )
    record = core_sc.load_record(env.run_dir, domain.group_repair_key(table.table_id, _SID, _LEADER_CID))
    assert not first.success and record["state"] == "hold", record
    assert store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir) == prev

    goal = copy.deepcopy(bad)
    goal["continuity"]["npc_roster"][5] = a["continuity"]["npc_roster"][6]
    if not drop_hook:
        goal["logs"]["notes"].append("N5 Spur-5")

    lobby2 = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
    ps2 = make_ps_store(td / "schema.json")
    table2 = store.Table.load(env.run_dir, table.table_id)
    second, calls2 = _play(env, lobby2, table2, ps2, ["!save", "Notiz"], [_fenced(goal) + _M], idx=1)
    current = store.load_current_save(env.run_dir, H, ps2, states_dir=env.states_dir)
    return dict(
        retry_success=second.success, previous=current == prev, candidate=current == goal,
        sent=any("!save" in c["user_text"] for c in calls2),
    )


def test_s2a_switch_leftover_duplicate_without_new_turn_holds():
    with tempfile.TemporaryDirectory() as td:
        row = _switch_retry_scenario(Path(td), drop_hook=False)
    assert not row["retry_success"], (
        "r7-Fix: ein geaenderter Kuerzungsvorschlag ohne neuen Spielzug darf den uebrig "
        f"gebliebenen Doppeltext aus dem ersten Versuch nicht als unbeteiligt durchlassen: {row}"
    )
    assert row["previous"] and not row["candidate"], row


def test_s2a_switch_no_hook_leftover_duplicate_without_new_turn_holds():
    with tempfile.TemporaryDirectory() as td:
        row = _switch_retry_scenario(Path(td), drop_hook=True)
    assert not row["retry_success"], (
        f"r7-Fix: dasselbe gilt fuer eine hook-lose Streichung (keine Zeilenpflicht, aber "
        f"der Doppeltext bleibt geschuetzt): {row}"
    )
    assert row["previous"] and not row["candidate"], row


# ---------------------------------------------------------------------------
# §2b -- Herkunftsbindung haengt am konkreten Ereignis, nicht an held-Zahl
# ---------------------------------------------------------------------------

def test_s2b_single_member_altstand_without_any_bound_log_id_is_recognized():
    """Positivfall (`r5_to_target_solo`): EIN
    einzelnes Mitglied haelt eine terminale Korrekturakte, deren GESAMTER
    sl_log NIEMALS irgendeine `gm_request_id` gebunden hat. `held=1` allein
    darf das NICHT als zu unsicher ablehnen. Auf dem zuvor ungepatchten
    Stand verlangt die Bindung bei GENAU EINER gehaltenen Akte faelschlich
    eine exakte ID-Gleichheit und haelt diesen echten Altbestand dauerhaft."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env, lobby, table, ps = j3._build_solo_table(root, "t-r7-solo-altstand")
        run_dir = env.run_dir
        repair_key = domain.group_repair_key(table.table_id, _SID, _LEADER_CID)
        core_sc.load_or_init_record(
            run_dir, repair_key, persona_key=H, char_id=_LEADER_CID,
            operation_key=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
        )
        shared_content = _fenced({"marker": "SOLO_ALTSTAND_R7"}) + _M
        outgoing = "Altstand-Korrekturanfrage r7"
        outcome = core_sc.send_correction_turn(
            run_dir, role=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            participant=table.leader, turn_idx=6, outgoing_text=outgoing,
            gm_transport=ScriptedGmTransport([shared_content]), table=table,
        )
        assert not outcome.blocked, outcome.reason
        core_sc.record_correction_received(run_dir, repair_key, request_id=outcome.request_id)
        core_sc.mark_hold(run_dir, repair_key, reason="test_r7_solo_altstand_held")

        # ZR3330-Save-Haertung (gehaerteter Positivtest,
        # `r5_to_target_solo`): ein ECHTER Altbestand liegt VOR der
        # gm_request_id-Bindung -- sein einziger Log-Eintrag traegt gar
        # KEINE ID. send_correction_turn bindet oben zwangslaeufig eine ID
        # (sonst entstuende kein gueltiger Ledger-/Record-Zustand); genau
        # diese EINE historische Tatsache (Log-Eintrag vor der ID-Bindung)
        # simulieren wir, indem der EINZIGE Log-Eintrag auf
        # gm_request_id=None zurueckgesetzt wird. Die Herkunftsbindung
        # (save_correction-Record `last_request_id` + Request-Ledger) bleibt
        # voll gueltig -- NUR das Log-Feld fehlt, exakt wie bei einem echten
        # Vor-ID-Bindung-Altstand. Erst dadurch ist dieser Positivfall
        # NICHT-TAUTOLOGISCH: er geht auf dem korrigierten Stand durch und bleibt auf
        # einem zuvor ungepatchten Stand dauerhaft HOLD (rote Gegenprobe gegen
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
            "r7-Fix: ein echter Altbestand mit genau einer gehaltenen Akte und widerspruchsfrei "
            f"gebundenem Original muss als Seitenkanal erkannt werden, kein Dauer-HOLD: calls={gm3.calls}"
        )


def test_s2b_two_member_unbound_duplicate_next_to_bound_original_stays_held():
    """Negativfall (`target_to_target_two_dup`):
    ZWEI Mitglieder teilen sich dieselbe, bereits GEBUNDENE Korrekturantwort.
    Ein zusaetzlicher, ID-loser Zweiteintrag mit identischem Text/Turn wird
    NEBEN diesem bereits gebundenen Original angehaengt -- `held=2` allein
    darf das NICHT als Freibrief werten. Auf dem zuvor ungepatchten Stand
    laesst die Bindung bei ZWEI gehaltenen Akten jede fehlende ID durch und
    akzeptiert den Zusatzeintrag faelschlich als bekannten Seitenkanal."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, ps = build_two_member_table(env, table_id="t-r7-sharedround-dup")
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
        shared_content = _fenced({"marker": "SHARED_ROUND_R7"}) + _M
        outgoing = "Gruppenkorrekturanfrage r7 (gemeinsame Runde)"
        outcome = core_sc.send_correction_turn(
            run_dir, role=core_sc.ROLE_GROUP, table_id=table.table_id, section_id=_SID,
            participant=table.leader, turn_idx=6, outgoing_text=outgoing,
            gm_transport=ScriptedGmTransport([shared_content]), table=table,
        )
        assert not outcome.blocked, outcome.reason
        for rk in (leader_repair_key, guest_repair_key):
            core_sc.record_correction_received(run_dir, rk, request_id=outcome.request_id)
            core_sc.mark_hold(run_dir, rk, reason="test_r7_shared_round_both_held")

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
            f"r7-Fix: ein ID-loser Zusatzeintrag neben einem bereits gebundenen Original (held=2) "
            f"darf NIE als bekannter Seitenkanal durchgehen: {gm3.calls}"
        )
        assert not out3.completion.success


# ---------------------------------------------------------------------------
# §3 -- vollstaendige Pfad-/Typ-/Inhaltspruefung VOR jedem Schreibzugriff
# ---------------------------------------------------------------------------

def _files_snapshot(d: Path) -> dict[str, bytes]:
    if not d.exists():
        return {}
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def _plan_scenario(td: Path, corruption: str):
    env = make_env(td)
    lobby, table, ps = build_two_member_table(env, table_id="t-r7-plan")
    j3.write_test_profile(env.run_dir)
    j3.open_window(env.run_dir)
    a = full_v7_save(_LEADER_CID, name="Leader")
    b = _roster_block(_GUEST_CID, n=3)
    p, q = table.members

    class Cut(BaseException):
        pass

    with patch.object(store, "_resume_and_harvest", side_effect=Cut):
        try:
            store.complete_section(lobby, table, _SID, {H: a, G: b}, env.states_dir, "2026-12-29", _HV, ps)
        except Cut:
            pass
        else:
            raise AssertionError("Kein simulierter Plan-Pin-Abbruch")

    current_saves_dir = env.run_dir / "current_saves"
    direct_path = current_saves_dir / f"{q}.json"
    if corruption == "direct_dir":
        direct_path.mkdir(parents=True)
    if corruption == "versions_file":
        (current_saves_dir / f"{q}__versions").parent.mkdir(parents=True, exist_ok=True)
        (current_saves_dir / f"{q}__versions").write_bytes(b"")
    if corruption == "catchup_invalid":
        plan_path = store._completion_plan_path(env.run_dir, _SID)
        plan = json.loads(plan_path.read_bytes())
        qblk = plan["members"][q]["save"]
        store.publish_current_save(env.run_dir, q, qblk, ps, env.states_dir)
        assert store.load_current_save(env.run_dir, q, ps, states_dir=env.states_dir) == qblk
        direct_path.write_bytes(b"[]")

    before = (
        _files_snapshot(current_saves_dir), _files_snapshot(env.states_dir),
        _files_snapshot(env.run_dir / "completion"),
    )
    lobby2 = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
    table2 = store.Table.load(env.run_dir, table.table_id)
    ps2 = make_ps_store(td / "schema.json")
    ctrl = j3.TableController(leader_key=H, drivers={pk: ReflectionOnlyDriver(reflection_text="abc") for pk in table.members})
    gm = ExplodingGmTransport()
    try:
        outcome = j3._run_section(lobby2, table2, ps2, gm, ctrl, _SID, env.states_dir, "2026-12-29T14:00:00").completion
        result = outcome.success
    except (KeyError, TypeError, IsADirectoryError, FileExistsError) as exc:
        result = repr(exc)
    after = (
        _files_snapshot(current_saves_dir), _files_snapshot(env.states_dir),
        _files_snapshot(env.run_dir / "completion"),
    )
    return dict(
        result=result, gm_calls=gm.calls,
        changed=any(before[i] != after[i] for i in range(3)),
        final=store._completion_final_path(env.run_dir, _SID).exists(),
    )


def test_s3_direct_path_blocked_by_directory_holds_without_partial_write():
    """Negativfall (`direct_dir`): ein Verzeichnis
    belegt bereits GENAU den direkten Speicherpfad des letzten Mitglieds --
    muss VOR jedem Schreibzugriff kontrolliert halten (keine `IsADirectory
    Error` NACH einer bereits erfolgten Teilveroeffentlichung). Auf dem
    zuvor ungepatchten Stand schreibt PASS 2 fuer das erste Mitglied bereits,
    bevor der Fehler beim zweiten auftritt."""
    with tempfile.TemporaryDirectory() as td:
        row = _plan_scenario(Path(td), "direct_dir")
    assert row["result"] is False, f"r7-Fix: ein belegter direkter Pfad muss kontrolliert halten: {row}"
    assert row["gm_calls"] == 0 and not row["final"], row
    assert not row["changed"], "kein Mitglied darf bei einem vorab erkennbaren Pfadkonflikt geschrieben worden sein"


def test_s3_versions_dir_blocked_by_file_holds_without_partial_write():
    """Negativfall (`versions_file`): eine Datei
    belegt bereits GENAU den Versionsverzeichnis-Pfad des letzten Mitglieds.
    Auf dem zuvor ungepatchten Stand entsteht ein `FileExistsError` NACH
    bereits erfolgter Teilveroeffentlichung."""
    with tempfile.TemporaryDirectory() as td:
        row = _plan_scenario(Path(td), "versions_file")
    assert row["result"] is False, f"r7-Fix: eine belegte Versionsverzeichnis-Position muss kontrolliert halten: {row}"
    assert row["gm_calls"] == 0 and not row["final"], row
    assert not row["changed"], "kein Mitglied darf bei einem vorab erkennbaren Pfadkonflikt geschrieben worden sein"


def test_s3_catchup_direct_content_mismatch_holds():
    """Negativfall (`catchup_invalid`): die
    versionierte Vorgaengergeneration des letzten Mitglieds existiert und
    ist konsistent, die DIREKTE `current_saves/<pk>.json` existiert zwar
    auch, traegt aber abweichenden ('[]') Inhalt -- reine Existenzpruefung
    reicht nicht, der Inhalt muss stimmen. Auf dem zuvor ungepatchten Stand
    schreibt PASS 2 den Guard trotzdem und verweist ihn auf den inhaltlich
    abweichenden Direktpfad."""
    with tempfile.TemporaryDirectory() as td:
        row = _plan_scenario(Path(td), "catchup_invalid")
    assert row["result"] is False, f"r7-Fix: inhaltlich abweichende Direktdatei muss den Nachholpfad halten: {row}"
    assert row["gm_calls"] == 0 and not row["final"], row
    assert not row["changed"], "kein Mitglied darf bei einer inhaltlich abweichenden Direktdatei geschrieben worden sein"


# ---------------------------------------------------------------------------
# §4 -- GENAU EIN Rohpuffer fuer Hash, Dekodierung, Validierung, Uebernahme
# ---------------------------------------------------------------------------

def _between_reads_scenario(td: Path):
    from mmo_sim.domain.zeitriss import onboarding, saves as zeitriss_saves
    from mmo_sim.core import store as core_store

    root = td
    env = make_env(root)
    lobby, table, ps = j4._build_three_member_table(env, "t-r7-guest")
    j3.write_test_profile(env.run_dir)
    j3.open_window(env.run_dir)
    host = TuiSession(
        root / "host", root / "catalog", H, run_dir=env.run_dir, states_dir=env.states_dir,
        schema_path=root / "schema.json", input_fn=_scripted_input(["2"]), print_fn=lambda line: None,
    )
    guest_lines: list[str] = []
    third_lines: list[str] = []
    guest_path, third_path = root / G, root / T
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
    version_path = env.run_dir / json.loads(guard_path.read_bytes())["save_path"]
    original_bytes = version_path.read_bytes()
    drifted = copy.deepcopy(corrected)
    drifted["characters"][0]["name"] = "Abweichend-r7"
    assert _HV.validate_block(drifted, _GUEST_CID)
    # §4-Angriff `between_reads`: beim ERSTEN (und seitdem EINZIGEN)
    # Lesen der Versionsdatei liegt ein schemafaehiger, abweichender Block
    # vor. Unmittelbar NACH diesem einen Lesevorgang werden die korrekten
    # Bytes wiederhergestellt -- simuliert eine Aenderung GENAU zwischen
    # zwei (fruehreren) getrennten Lesungen.
    version_path.write_bytes(json.dumps(drifted).encode("utf-8"))
    real_load = core_store.load_current_save_or_raise

    def load_then_restore(run_dir, pk, *args, **kwargs):
        block = real_load(run_dir, pk, *args, **kwargs)
        if pk == G:
            version_path.write_bytes(original_bytes)
        return block

    try:
        with patch.object(core_store, "load_current_save_or_raise", side_effect=load_then_restore):
            # ZR3330-Save-Haertung: reine
            # Aufrufanpassung an die neue Signatur -- derselbe Tisch/
            # Abschnitt, den dieser Test bereits oben real abgeschlossen hat.
            host._writeback_registered_guest_saves(
                final_out.members_completed,
                context=(table.table_id, _SID, tuple(table.members), dict(table.chrononaut_ids)),
            )
    finally:
        version_path.write_bytes(original_bytes)
    host._print_section_completion_card(guest_term, G, G in final_out.members_completed)
    host._print_section_completion_card(third_term, T, T in final_out.members_completed)

    after_bytes = _files_snapshot(guest_path)
    guest_joined = "\n".join(guest_lines)
    third_joined = "\n".join(third_lines)
    guest_final = onboarding.peek(guest_path / "onboard", G).final_save
    return dict(
        private_unchanged=before_bytes == after_bytes,
        guest_green="Gueltiger neuer Spielstand gespeichert" in guest_joined,
        guest_says_no_save="kein neuer eigener Save" in guest_joined,
        third_green="Gueltiger neuer Spielstand gespeichert" in third_joined,
        guest_final_matches_drift=zeitriss_saves.block_char_id(guest_final) == _GUEST_CID
        and guest_final.get("characters", [{}])[0].get("name") == "Abweichend-r7",
    )


def test_s4_between_reads_drift_rejected_for_private_writeback():
    """Negativfall (`between_reads`): die
    fruehere Fassung bestaetigte die gelesenen Bytes ueber eine ZWEITE, getrennte
    Lesung derselben Versionsdatei -- aendern sich die Bytes zwischen den
    zwei Lesungen, kann das eine schemafaehig abweichende erste Lesung
    uebernehmen, obwohl die zweite (Hash-)Lesung bereits wieder korrekt war.
    Die aktuelle Fassung nutzt GENAU EINEN Rohpuffer; dieser eine Puffer traegt hier
    die DRIFT-Bytes und muss deshalb abgelehnt werden. Auf einem
    zuvor ungepatchten Stand uebernimmt der Gast den abweichenden Namen
    privat und die Karte meldet faelschlich Erfolg."""
    with tempfile.TemporaryDirectory() as td:
        row = _between_reads_scenario(Path(td))
    assert not row["guest_green"], f"r7-Fix: Drift-Bytes im einzigen gelesenen Puffer duerfen nicht gruen sein: {row}"
    assert row["guest_says_no_save"], row
    assert row["private_unchanged"], "der private Bestand muss bytegleich bleiben, wenn die Uebernahme abgelehnt wird"
    assert not row["guest_final_matches_drift"], "der private Stand darf NIE den abweichenden Namen uebernehmen"
    assert row["third_green"], "der gesunde Dritte bleibt unabhaengig gruen"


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
