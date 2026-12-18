#!/usr/bin/env python3
"""
tests/mmo_sim/test_group_section_process_switch_regression_20261218.py --
Repo-Regressionstest fuer die Prozesswechsel-Invariante, die der General
offline als Zeuge geliefert hat (`offline/restart.py` +
`offline/PROZESSWECHSEL.json`, PR-#3329-Nachzug 2026-12-18): "der
erfolgreiche Prozesswechsel mit vier gecachten Saves und bereits
verbuchter FORGE-Antwort ohne erneuten Versand" bleibt eine erhaltene
Invariante -- jetzt als echter Zwei-Prozess-Test ueber die Produkt-API
(`app_service.run_play_session`), nicht mehr nur als Offline-Probe.

Fixtures (identisch zum Fuenfertisch, keine neu gewuerfelten Identitaeten):
`tests/mmo_sim/test_group_section_path_enametoolong_fix_20261218.py`
(`_build_case_five_member_table`, `_case_saves`, `_GroupGm`,
`_ScriptedDriver`, `CASE_SECTION_ID`/`CASE_TABLE_ID`/`CASE_CHRONO_IDS`,
`COMPLETION_MARKER`, `ZeitrissTableSizePolicy`, `TableController`,
`ZeitrissHarvestValidator`, `PersonaStateStore`, `EventLog`,
`ParticipantDecision`, `zeitriss_saves`, `save_correction_domain`).

Subprozess-/Wiring-Muster (echter OS-Prozesswechsel, kein In-Prozess-Mock):
`tests/mmo_sim/test_section_completion_resume_two_process_crash.py`
(`subprocess.run([sys.executable, "-B", "-c", script], ...)`, geteilte
temporaere Testwurzel, `env.pop("PYTHONPATH")`, Fakten-only im Kindprozess
als JSON-Zeile auf stdout, ALLE Assertions im Elternprozess).

Phase 1 (erster Kindprozess): baut den Fuenfertisch, veroeffentlicht die
(absichtlich "veralteten") Current-Saves, spielt den Abschnitt bis zur
Gruppenkorrektur fuer das einzige fehlende Mitglied (FORGE) und unterbricht
KONTROLLIERT in `save_correction.record_correction_received` -- NACH der
bereits durabel verbuchten FORGE-Antwort (`state=accounted`), VOR dem
Record-Update. Phase 2 (zweiter, frischer Kindprozess): laedt denselben
Lauf neu und schliesst ab, mit einem GM-Double OHNE jede Skriptantwort --
jeder erneute GM-Aufruf waere ein Fehler.

WICHTIG (Kickoff-Vorgabe): dieser Test aendert KEINEN Produktcode. Der
Kandidat (HEAD `d62e03b0`) erfuellt die Invariante bereits (S2-GREEN) --
dieser Test ist der GRUENE Dauerwaechter dagegen, dass sie je wieder
bricht (z.B. erneuter GM-Versand, vertauschte Save-/HQ-Bindung, verlorener
Cache).

Pure Python, nur `assert`, echter Exitcode, kein pytest."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]

# Kindprozess-Skript -- Faktenextraktion NUR, keine Assertions (Muster des
# Zwei-Prozess-Nachbarn): baut (step=1) bzw. laedt (step=2) denselben
# Fuenfertisch-Lauf und meldet die fuer die Invariante relevanten Rohfakten
# als EINE JSON-Zeile auf stdout. `root` ist eine geteilte temporaere
# Testwurzel (beide Kindprozesse, gleicher Pfad); `tempfile.tempdir` wird
# genau WAEHREND des Fixture-Aufbaus (`_build_case_five_member_table`, der
# intern `tempfile.mkdtemp()` ohne `dir=` nutzt) dorthin umgelenkt, damit
# der Elternprozess die entstandene Unterwurzel ueber eine "work"-
# Markerdatei wiederfinden kann (identische Technik zu `offline/restart.py`
# `phase()`/`child()`).
_CHILD_SCRIPT = r"""
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, {repo_root!r})
sys.path.insert(0, {fixtures_dir!r})

from mmo_sim.core import app_service, store, save_correction as sc
import test_group_section_path_enametoolong_fix_20261218 as f

root = Path({root!r})
step = {step}

sid, tid = f.CASE_SECTION_ID, f.CASE_TABLE_ID
saves = f._case_saves()
forge_pk = next(k for k in saves if k.startswith("forge_"))
forge_cid = f.CASE_CHRONO_IDS[forge_pk]
repair_key = f.save_correction_domain.group_repair_key(tid, sid, forge_cid)


def save_block(pk):
    return "```json\n" + json.dumps(saves[pk]) + "\n```"


if step == 1:
    with patch.object(tempfile, "tempdir", str(root)):
        lobby, table, run, states, ps = f._build_case_five_member_table()
    (root / "work").write_text(run.parent.name, encoding="utf-8")
    # Current-Saves absichtlich als "vorherige" Version veroeffentlichen --
    # die Invariante betrifft den NAECHSTEN (per Prozesswechsel ueberlebten)
    # Spielzug, nicht den Ausgangszustand.
    for pk, block in saves.items():
        store.publish_current_save(
            run, pk, dict(block, save_id="previous-" + block["save_id"]), ps, states,
        )
    debrief = "\n".join(save_block(pk) for pk in table.members if pk != forge_pk)
    gm = f._GroupGm(
        ["Anker"] + ["Gast"] * 4 + [debrief + "\n" + f.COMPLETION_MARKER, save_block(forge_pk)]
    )
else:
    folder = root / (root / "work").read_text(encoding="utf-8")
    if folder.resolve().parent != root.resolve():
        raise ValueError("unerwarteter Testpfad ausserhalb der eigenen Testwurzel.")
    run, states = folder / "run", folder / "states"
    ps = f.PersonaStateStore(schema_path=folder / "schema.json", default_states_dir=None)
    lobby = store.Lobby(run, table_size_policy=f.ZeitrissTableSizePolicy())
    table = store.Table.load(run, tid)
    gm = f._GroupGm([])  # jeder erneute GM-Aufruf nach dem Prozesswechsel ist ein Fehler.

drivers = {{}}
for pk in table.members:
    turns = []
    if step == 1:
        turns.append(f.ParticipantDecision(text="Zug", save_payload=saves[pk], origin_source="fake"))
        if pk == table.leader:
            turns.append(f.ParticipantDecision(text="Debrief", origin_source="fake"))
    turns.append(f.ParticipantDecision(text="Reflexion", origin_source="fake"))
    drivers[pk] = f._ScriptedDriver(turns)


def call():
    return app_service.run_play_session(
        lobby, table, gm, f.TableController(leader_key=table.leader, drivers=drivers), sid,
        {{pk: {{"user": "ctx-" + pk}} for pk in table.members}}, states,
        "2026-12-18", "2026-12-18T12:00:00", f.COMPLETION_MARKER,
        f.ZeitrissHarvestValidator(), ps, f.zeitriss_saves.harvest_from_debrief,
        event_log=f.EventLog(run),
    )


def correction_row():
    rows = [json.loads(p.read_bytes()) for p in (run / "requests").glob("*.json")]
    matching = [r for r in rows if r.get("role") == sc.ROLE_GROUP]
    assert len(matching) == 1, ("genau EIN Gruppenkorrektur-Request erwartet", matching)
    return matching[0]


if step == 1:
    class _Interrupted(Exception):
        pass

    with patch.object(sc, "record_correction_received", side_effect=_Interrupted):
        try:
            call()
        except _Interrupted:
            pass
        else:
            raise RuntimeError(
                "Kontrollierter Unterbrechungspunkt (record_correction_received) nicht erreicht -- "
                "Testaufbau ungueltig, keine Aussage ueber die Invariante moeglich."
            )

    marker = sc._load_open_round(run, tid, sid)
    row = correction_row()
    record = sc.load_record(run, repair_key)
    snapshot = store.current_save_ref_snapshot(table, ps, states)
    pending_cached_ok = all(
        store._load_pending_valid_block(run, tid, sid, table.chrononaut_ids[pk]) == saves[pk]
        for pk in table.members if pk != forge_pk
    )
    (root / "request").write_text(row["id"], encoding="utf-8")
    print(json.dumps({{
        "gm_calls": len(gm.calls),
        "marker_round": marker["round"] if marker else None,
        "marker_member_char_ids": [m["char_id"] for m in marker["members"]] if marker else None,
        "marker_require_hq": marker["require_hq"] if marker else None,
        "marker_snapshot_matches": (marker["expected_prev_ref_by_member"] == snapshot) if marker else False,
        "correction_id": row["id"],
        "correction_state": row["state"],
        "correction_error": row["error"],
        "correction_has_result_text": bool(row.get("result_text")),
        "correction_turn_idx": row["turn_idx"],
        "record_attempts_used": record["attempts_used"] if record else None,
        "record_bound_require_hq": record["bound_require_hq"] if record else None,
        "forge_char_id": forge_cid,
        "pending_cached_ok": pending_cached_ok,
    }}))
else:
    result = call()
    record = sc.load_record(run, repair_key)
    row = correction_row()
    expected_id = (root / "request").read_text(encoding="utf-8")
    current_saves_match = all(
        store.load_current_save(run, pk, ps, states_dir=states) == saves[pk] for pk in table.members
    )
    seq_by_member = {{
        pk: ps.load_state(pk, states_dir=states).get("current_save_version") for pk in table.members
    }}
    version_file_counts = {{
        pk: len(list((run / "current_saves" / (pk + "__versions")).glob("*.json"))) for pk in table.members
    }}
    print(json.dumps({{
        "gm_calls": len(gm.calls),
        "completion_success": bool(result.completion.success),
        "open_round_after": sc.has_open_group_round(run, tid, sid),
        "correction_id": row["id"],
        "correction_id_matches_phase1": row["id"] == expected_id,
        "correction_turn_idx": row["turn_idx"],
        "record_attempts_used": record["attempts_used"] if record else None,
        "record_last_request_id": record["last_request_id"] if record else None,
        "current_saves_match": current_saves_match,
        "seq_by_member": seq_by_member,
        "version_file_counts": version_file_counts,
        "table_status": store.Table.load(run, tid).status,
        "has_final_record": store.has_final_record(run, tid),
        "lobby_run_id": lobby.run_id,
    }}))
"""


def _run_two_process_scenario() -> tuple[dict, dict]:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory(prefix="zr3329-process-switch-") as td:
        root = Path(td).resolve()

        script1 = _CHILD_SCRIPT.format(repo_root=str(_REPO_ROOT), fixtures_dir=str(_HERE), root=str(root), step=1)
        proc1 = subprocess.run([sys.executable, "-B", "-c", script1], env=env, capture_output=True, text=True, timeout=60)
        assert proc1.returncode == 0, (
            f"Phase 1 (erster Kindprozess) muss rc0 liefern -- "
            f"rc={proc1.returncode} stdout={proc1.stdout!r} stderr={proc1.stderr!r}"
        )
        payload1 = json.loads(proc1.stdout.strip().splitlines()[-1])

        script2 = _CHILD_SCRIPT.format(repo_root=str(_REPO_ROOT), fixtures_dir=str(_HERE), root=str(root), step=2)
        proc2 = subprocess.run([sys.executable, "-B", "-c", script2], env=env, capture_output=True, text=True, timeout=60)
        assert proc2.returncode == 0, (
            f"Phase 2 (zweiter, frischer Kindprozess) muss rc0 liefern -- "
            f"rc={proc2.returncode} stdout={proc2.stdout!r} stderr={proc2.stderr!r}"
        )
        payload2 = json.loads(proc2.stdout.strip().splitlines()[-1])
        return payload1, payload2


def test_group_section_process_switch_no_resend_after_restart():
    """Phase 1 + Phase 2 der General-Invariante (offline/restart.py +
    PROZESSWECHSEL.json), jetzt gegen die echte Produkt-API
    `app_service.run_play_session` ueber einen echten OS-Prozesswechsel.
    Scharf genug, dass ein erneuter GM-Versand, eine verlorene Cache-
    Bindung oder eine vertauschte Save-/HQ-Bindung im zweiten Prozess
    auffliegt (jede dieser Abweichungen laesst mindestens eine Assertion
    unten fehlschlagen)."""
    payload1, payload2 = _run_two_process_scenario()

    # Phase 1 (vgl. PROZESSWECHSEL.json[0]): vier gecachte Saves, nur FORGE
    # offen, Runde 1, Korrektur bereits verbucht (vor dem Record-Update
    # unterbrochen), require_hq aus, Snapshot-Bindung korrekt.
    assert payload1["marker_round"] == 1, payload1
    assert payload1["marker_member_char_ids"] == [payload1["forge_char_id"]], (
        "nur FORGE darf als offenes Gruppenkorrektur-Mitglied markiert sein -- " + repr(payload1)
    )
    assert payload1["marker_require_hq"] is False, payload1
    assert payload1["marker_snapshot_matches"] is True, (
        "der durabel gebundene Snapshot muss dem damaligen Current-Save-Stand entsprechen -- " + repr(payload1)
    )
    assert payload1["pending_cached_ok"] is True, (
        "alle vier Nicht-FORGE-Mitglieder muessen als gueltiger Block gecacht sein -- " + repr(payload1)
    )
    assert payload1["correction_state"] == "accounted", payload1
    assert payload1["correction_error"] is None, payload1
    assert payload1["correction_has_result_text"] is True, payload1
    assert payload1["correction_turn_idx"] == 1, payload1
    assert payload1["record_attempts_used"] == 1, payload1
    assert payload1["record_bound_require_hq"] is False, payload1

    # Phase 2 (vgl. PROZESSWECHSEL.json[1]): kein erneuter GM-Versand, Abschluss
    # erfolgreich, keine offene Runde mehr, DIESELBE Korrektur-ID wie Phase 1,
    # weiterhin genau EIN Versand (attempts_used==1), alle 5 Mitglieder auf
    # seq=2 mit genau 2 Versionsdateien, Tisch geschlossen, finaler Datensatz.
    assert payload2["gm_calls"] == 0, (
        "nach dem Prozesswechsel darf der GM NICHT erneut angesprochen werden -- " + repr(payload2)
    )
    assert payload2["completion_success"] is True, payload2
    assert payload2["open_round_after"] is False, payload2
    assert payload2["correction_id_matches_phase1"] is True, (
        "die Korrektur-ID darf sich durch den Prozesswechsel NICHT aendern -- " + repr(payload2)
    )
    assert payload2["correction_id"] == payload1["correction_id"], (payload1, payload2)
    assert payload2["correction_turn_idx"] == 1, payload2
    assert payload2["record_attempts_used"] == 1, (
        "KEIN zweiter Korrekturversuch nach dem Prozesswechsel -- " + repr(payload2)
    )
    assert payload2["record_last_request_id"] == payload1["correction_id"], (payload1, payload2)
    assert payload2["current_saves_match"] is True, payload2
    for pk, version in payload2["seq_by_member"].items():
        assert version == {"seq": 2, "run_id": payload2["lobby_run_id"]}, (pk, version, payload2)
    for pk, count in payload2["version_file_counts"].items():
        assert count == 2, (
            "jedes Mitglied darf nach Prozesswechsel+Abschluss genau 2 Versionsdateien haben -- "
            f"{pk}={count} -- " + repr(payload2)
        )
    assert payload2["table_status"] == "closed", payload2
    assert payload2["has_final_record"] is True, payload2


def main() -> int:
    tests = [test_group_section_process_switch_no_resend_after_restart]
    passed = 0
    failed = 0
    for t in tests:
        try:
            t()
        except AssertionError as e:
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
        except Exception:
            failed += 1
            print(f"ERROR {t.__name__}:")
            traceback.print_exc()
        else:
            passed += 1
            print(f"OK   {t.__name__}")
    print(f"\n{passed}/{len(tests)} Tests bestanden, {failed} fehlgeschlagen.")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
