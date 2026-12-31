#!/usr/bin/env python3
"""Synthetische v7-Solo-Saves mit ScriptedGM und echtem Current-Lesepfad."""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import traceback
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parents[1]), str(_HERE)]

import test_zr3330_save_haertung_r4_2026_12_28 as r4  # noqa: E402
from mmo_sim.core import save_correction as core  # noqa: E402
from mmo_sim.domain.zeitriss import save_validation as sv  # noqa: E402


def _pair(position="end"):
    a = r4.full_v7_save(r4._LEADER_CID, name="Probe")
    a["arena"].update(contract_id="CONTRACT-TEST", resume_token="CHECKPOINT-TEST")
    a["arena"]["pending_rewards"]["cu"] = 375
    claim = "ARENA-PENDING " + json.dumps(dict(
        char_id=r4._LEADER_CID, contract="CONTRACT-TEST", checkpoint="CHECKPOINT-TEST",
        status="open", amount_cu=375,
    ), separators=(",", ":"))
    texts = [f"Erinnerung an Ort {i}" for i in range(23)]
    before, after = texts + [claim, claim], texts + [claim]
    if position == "front":
        before, after = [claim, claim] + texts, [claim] + texts
    elif position == "apart":
        before = [claim] + texts + [claim]
    elif position == "three":
        before, after = [claim] + texts[:-1] + [claim, claim], texts[:-1] + [claim]
    a["logs"]["notes"] = before
    b = copy.deepcopy(a)
    b["logs"]["notes"] = after
    assert {(e.path, e.check) for e in sv.validate_structure(a).errors} == {("/logs/notes", "maxItems")}
    assert sv.validate_structure(b).valid and after.count(claim) == 1
    return a, b


def _play(position="end", rejected=None):
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps, previous, *_ = r4._retry_setup(Path(td))
        a, good = _pair(position)
        a["parent_save_id"] = good["parent_save_id"] = previous["save_id"]
        if rejected in ("bond", "container"):
            for block in (a, good):
                block["continuity"]["npc_roster"] = [{"id": "N1", "bond": 1, "hooks": []}]
        candidate = copy.deepcopy(good)
        if rejected == "drop_claim":
            candidate["logs"]["notes"].pop()
        elif rejected == "drop_unique":
            candidate["logs"]["notes"] = a["logs"]["notes"][1:]
        elif rejected == "bond":
            candidate["continuity"]["npc_roster"][0]["bond"] = True
        elif rejected == "container":
            candidate["continuity"]["npc_roster"][0]["hooks"] = {}
        elif rejected == "wallet":
            candidate["characters"][0]["wallet"] += 1
        elif rejected == "invent":
            candidate["logs"]["notes"][2] = "Fremder Text"
        elif rejected == "order":
            candidate["logs"]["notes"].insert(0, candidate["logs"]["notes"].pop())
        assert sv.validate_structure(candidate).valid
        key = r4.domain.group_repair_key(table.table_id, r4._SID, r4._LEADER_CID)

        def current():
            return r4.store.load_current_save(env.run_dir, r4.H, ps, states_dir=env.states_dir)

        out = r4._play(env, lobby, table, ps, ["Im HQ.", "!save", "Notiz"],
                       ["Im HQ.", r4._fenced(a) + r4._M, r4._fenced(candidate) + r4._M])
        if rejected:
            assert not out.completion.success and current() == previous
            record = core.load_record(env.run_dir, key)
            assert record["state"] == "hold" and record["bound_block"] == a
            # Auch ein wiederholter fehlerhafter Vorschlag darf weder
            # den ersten Entwurf noch den falschen Ersatz aktivieren.
            lobby, table, ps = r4._reload(env, table.table_id)
            candidate["save_id"] = "fixture-falsch"
            out = r4._play(env, lobby, table, ps, ["!save", "Notiz"], [r4._fenced(candidate) + r4._M], idx=1)
            assert not out.completion.success and current() == previous
            lobby, table, ps = r4._reload(env, table.table_id)
            good["save_id"] = "fixture-richtig"
            out = r4._play(env, lobby, table, ps, ["!save", "Notiz"], [r4._fenced(good) + r4._M], idx=2)
        assert out.completion.success and current() == good
        assert not (core.load_record(env.run_dir, key) or {}).get("best_effort")


def test_claim_at_end():
    _play()


def test_claim_at_front():
    _play(position="front")


def test_latest_occurrence():
    _play(position="apart")


def test_three_copies_below_cap():
    _play(position="three")


def test_lost_claim_then_correct_retry():
    _play(rejected="drop_claim")


def test_lost_unique_note_then_correct_retry():
    _play(rejected="drop_unique")


def test_no_bool_for_number_in_notes_repair():
    _play(position="front", rejected="bond")


def test_no_object_for_list_in_notes_repair():
    _play(position="front", rejected="container")


def test_wallet_drift_then_correct_retry():
    _play(rejected="wallet")


def test_invention_then_correct_retry():
    _play(rejected="invent")


def test_old_order_then_correct_retry():
    _play(position="apart", rejected="order")


def test_mixed_notes_stay_outside_exception():
    a, b = _pair()
    for block in (a, b):
        block["logs"]["notes"][3] = {"text": "Dossier"}
    assert not r4._solo_outcome(a, b)[0]


def test_simultaneous_roster_overflow_stays_strict():
    a, b = _pair()
    a["continuity"] = r4._roster_block(r4._LEADER_CID)["continuity"]
    b["continuity"] = r4._trim(a)["continuity"]
    assert not r4._solo_outcome(a, b)[0]


if __name__ == "__main__":
    tests = [fn for name, fn in sorted(globals().items()) if name.startswith("test_")]
    passed = 0
    for fn in tests:
        try:
            fn()
        except Exception:
            print("FAIL", fn.__name__)
            traceback.print_exc()
        else:
            print("OK", fn.__name__)
            passed += 1
    print(f"{passed}/{len(tests)} passed")
    raise SystemExit(0 if passed == len(tests) else 1)
