#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_save_haertung_r6_2026_12_29.py --
ZR3330-Save-Haertung -- Regressionswaechter fuer die vier nachfolgend beschriebenen Korrekturen:

  §1 domain/zeitriss/save_correction.py: die einzige Altnotiz, die zugleich
     die KANONISCHE Form einer weiterhin ERHALTENEN id-tragenden Figur ist,
     darf NICHT zusaetzlich als blosser Hook-Beleg fuer eine ANDERE,
     tatsaechlich entfallene Zeile mit zufaellig gleichlautendem Hook
     herhalten (`retained_canonical_equals_removed_bare`).
  §2a domain/zeitriss/save_correction.py (strict_notes=False-Ausnahme):
     nach Reload ohne Spielzug darf derselbe, gerade erst abgelehnte
     Doppelbeleg-Entwurf (bytegleich oder nur mit neuer save_id) NICHT
     erneut gespeichert werden -- die Belegmenge gilt auch beim Retry.
  §2b core/save_correction.py + core/runtime.py (Residual #2): ein fremder,
     unabhaengig eingefuegter Zweiteintrag mit identischem Text/Hash, aber
     FEHLENDER/FALSCHER `gm_request_id`, darf nicht als derselbe bekannte
     Korrektur-Seitenkanal-Eintrag durchgehen -- der naechste frische
     Speicherversuch muss dafuer halten, OHNE neuen SL-Aufruf.
  §3 core/store.py: ein strukturell unvollstaendiger Plan (fehlendes
     `round_no` bei einem Mitglied) haelt VOR jedem Schreibzugriff -- kein
     `KeyError` NACH einer bereits erfolgten Teilveroeffentlichung.
  §4 ui/tui.py + core/store.py: die Soll-Identitaet fuer den privaten
     Gast-Rueckschreibpfad kommt aus dem bestaetigten Tisch-/Abschluss-
     kontext, nicht aus dem gelesenen Block selbst -- fremde Bytes an
     derselben Stelle (`wrong_owner`) werden NICHT privat uebernommen.

Reiner Testcode gegen echte Implementierungen -- keine Modellaufrufe, kein
Netz, keine Produktivdaten, echte Persistenz ausschliesslich im
synthetischen `tempfile`-Testverzeichnis. Nicht-tautologisch: jede
Assertion prueft tatsaechliches Produktverhalten. Standalone Assert-Skript
(Repo-Konvention: `python3 -IB test_*.py`), zusaetzlich pytest-kompatibel
(Funktionen beginnen mit `test_`)."""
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
from _section_completion_resume_fixtures import (  # noqa: E402
    ExplodingGmTransport, ReflectionOnlyDriver, ScriptedDriver, ScriptedGmTransport,
    make_env, make_ps_store,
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
_SID = "t-r6-section"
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
    """Einzel-Durchlauf (nur Leader): `a` schreibt die SL beim `!save`
    (loest bei Ueberlaenge die Korrekturschleife aus), `b` ist die Antwort
    auf die anschliessende `Notiz`-Korrekturrunde. Liefert Erfolg/Guard/
    Final/aktuellen Stand."""
    with tempfile.TemporaryDirectory() as td:
        env, lobby, table, ps = j3._build_solo_table(Path(td), "t-r6-solo")
        assert not _HV.validate_block(a, _LEADER_CID)
        out, calls = _play(env, lobby, table, ps, ["Im HQ.", "!save", "Notiz"], ["Im HQ.", _fenced(a) + _M, _fenced(b)])
        current = store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir)
        guard_ok = False
        gp = store._completion_guard_path_for_read(env.run_dir, _LEADER_CID, _SID)
        if gp.exists():
            guard_ok = True
        return dict(
            ok=out.success, current=current, guard=guard_ok,
            final=store._completion_final_path(env.run_dir, _SID).exists(), calls=len(calls),
        )


# ---------------------------------------------------------------------------
# §1 -- Belege der bleibenden Figuren
# ---------------------------------------------------------------------------

def test_s1_retained_and_removed_both_canonical_succeeds():
    """Positivfall: N5 (erhalten, hook='Tor') UND das entfallende N6
    (hook='N5 Tor') tragen je eine EIGENE kanonische Notiz ("N5 Tor" fuer
    N5, "N6 N5 Tor" NEU fuer N6) -- gelingt."""
    a = _roster_block(_LEADER_CID)
    rows = a["continuity"]["npc_roster"]
    rows[5]["hook"] = "Tor"
    rows[6]["hook"] = "N5 Tor"
    a["logs"]["notes"] = ["N5 Tor"]
    b = _trim(a, "N6 N5 Tor")
    row = _solo(a, b)
    assert row["ok"] and row["final"] and row["guard"], row
    assert row["current"] == b, row


def test_s1_retained_canonical_note_not_reused_for_removed_bare_hook():
    """Negativfall (`retained_canonical_equals_removed_
    bare`): dieselbe Ausgangslage, aber OHNE eigenen Beleg fuer N6 -- die
    einzige Altnotiz 'N5 Tor' ist bereits N5s EIGENE kanonische Form und
    darf NICHT zusaetzlich als blosser Hook-Beleg fuer das entfallene N6
    zaehlen. Auf dem zuvor ungepatchten Stand akzeptiert die Domaene diesen
    Entwurf faelschlich (Unterscheidungskraft dieses Tests)."""
    a = _roster_block(_LEADER_CID)
    rows = a["continuity"]["npc_roster"]
    rows[5]["hook"] = "Tor"
    rows[6]["hook"] = "N5 Tor"
    a["logs"]["notes"] = ["N5 Tor"]
    b = _trim(a)
    row = _solo(a, b)
    assert not row["ok"], "r6-Fix: ohne eigenen Beleg fuer N6 muss der Entwurf halten"
    assert row["current"] is None, row
    assert not row["guard"] and not row["final"], row


# ---------------------------------------------------------------------------
# §2a -- Bereits abgelehnter Doppelbeleg (Wiederholung nach Reload)
# ---------------------------------------------------------------------------

def _retry_scenario(td: Path, duplicate_after_reload: bool):
    env, lobby, table, ps = j3._build_solo_table(td, "t-r6-retry")
    prev = _register_private_figure(td / "private", td / "cat", H, _LEADER_CID)
    store.publish_current_save(env.run_dir, H, prev, ps, env.states_dir)
    a = _roster_block(_LEADER_CID)
    a["parent_save_id"] = prev["save_id"]
    assert a["logs"]["notes"] == []
    good = _trim(a, "N6 Spur-6")
    bad = _trim(a, "N6 Spur-6", "N6 Spur-6")  # Doppelbeleg: derselbe Text zweimal
    first, _calls = _play(
        env, lobby, table, ps, ["Im HQ.", "!save", "Notiz"], ["Im HQ.", _fenced(a) + _M, _fenced(bad)],
    )
    record = core_sc.load_record(env.run_dir, domain.group_repair_key(table.table_id, _SID, _LEADER_CID))
    assert not first.success and record["state"] == "hold", record
    assert store.load_current_save(env.run_dir, H, ps, states_dir=env.states_dir) == prev

    goal = bad if duplicate_after_reload else good
    lobby2 = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
    ps2 = make_ps_store(td / "schema.json")
    table2 = store.Table.load(env.run_dir, table.table_id)
    second, calls2 = _play(env, lobby2, table2, ps2, ["!save", "Notiz"], [_fenced(goal) + _M], idx=1)
    current = store.load_current_save(env.run_dir, H, ps2, states_dir=env.states_dir)
    return dict(
        retry_success=second.success, previous=current == prev, candidate=current == goal,
        note_count=(current or {}).get("logs", {}).get("notes", []).count("N6 Spur-6"),
        sent=any("!save" in c["user_text"] for c in calls2),
    )


def test_s2a_retry_with_valid_single_note_succeeds():
    with tempfile.TemporaryDirectory() as td:
        row = _retry_scenario(Path(td), duplicate_after_reload=False)
    assert row["retry_success"] and not row["previous"] and row["candidate"], row
    assert row["note_count"] == 1, row


def test_s2a_retry_of_rejected_duplicate_draft_after_reload_holds():
    """Negativfall (`retry_identical`): nach Reload ohne
    Spielzug wird derselbe, gerade erst abgelehnte Doppelbeleg-Entwurf
    (zweimal 'N6 Spur-6') beim naechsten `!save` erneut eingereicht -- muss
    halten, der alte Stand bleibt unveraendert. Auf dem zuvor ungepatchten
    Stand wird dieser Entwurf faelschlich gespeichert."""
    with tempfile.TemporaryDirectory() as td:
        row = _retry_scenario(Path(td), duplicate_after_reload=True)
    assert not row["retry_success"], "r6-Fix: Wiederholung eines gerade abgelehnten Doppelbelegs muss halten"
    assert row["previous"] and not row["candidate"], row
    assert row["note_count"] == 0, row


# ---------------------------------------------------------------------------
# §2b -- Residual #2: Bindung beim Schreiben und Lesen
# ---------------------------------------------------------------------------

def _bind_scenario(td: Path, inject_foreign_unbound_entry: bool):
    env, lobby, table, ps = j3._build_solo_table(td, "t-r6-bind")
    prev = _register_private_figure(td / "private", td / "cat", H, _LEADER_CID)
    store.publish_current_save(env.run_dir, H, prev, ps, env.states_dir)
    a = _roster_block(_LEADER_CID)
    a["parent_save_id"] = prev["save_id"]
    good = _trim(a, "N6 Spur-6")
    cut = _trim(a)
    marker = _M + f" table_id={table.table_id} section_id={_SID}"
    out, _calls = _play(
        env, lobby, table, ps, ["Im HQ.", "!save", "Notiz"], ["Im HQ.", _fenced(a) + _M, _fenced(cut) + marker],
    )
    record = core_sc.load_record(env.run_dir, domain.group_repair_key(table.table_id, _SID, _LEADER_CID))
    assert not out.success and record["state"] == "hold", record
    table = store.Table.load(env.run_dir, table.table_id)
    entry = table.sl_log[-1]
    request_id = record["last_request_id"]
    # §2b Schreiben: die Korrekturantwort traegt ihre eigene request_id
    # BEREITS im selben sl_log-Append (`genuine`).
    correction_id_bound = entry.get("gm_request_id") == request_id

    if inject_foreign_unbound_entry:
        # Fremder, unabhaengig eingefuegter Zweiteintrag: identischer Text/
        # Hash wie die bereits bekannte Korrekturantwort, aber OHNE eigene
        # gm_request_id (`second_unbound`).
        store.submit_to_sl(
            table, H, ScriptedGmTransport([entry["content"]]), entry["turn_idx"], entry["leader_message"],
        )

    lobby2 = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
    ps2 = make_ps_store(td / "schema.json")
    table2 = store.Table.load(env.run_dir, table.table_id)
    result, calls2 = _play(env, lobby2, table2, ps2, ["!save", "Notiz"], [_fenced(good) + _M], idx=1)
    current = store.load_current_save(env.run_dir, H, ps2, states_dir=env.states_dir)
    return dict(
        correction_id_bound=correction_id_bound, ok=result.success, calls=len(calls2),
        previous=current == prev, good=current == good,
    )


def test_s2b_genuine_correction_binds_request_id_at_write():
    with tempfile.TemporaryDirectory() as td:
        row = _bind_scenario(Path(td), inject_foreign_unbound_entry=False)
    assert row["correction_id_bound"], "r6-Fix: die Korrekturantwort muss ihre eigene request_id tragen"
    assert row["ok"] and row["good"] and not row["previous"], row


def test_s2b_foreign_unbound_duplicate_entry_blocks_fresh_resend():
    """Negativfall (`second_unbound`): ein fremder,
    unabhaengig eingefuegter Zweiteintrag mit identischem Text/Hash, aber
    OHNE eigene `gm_request_id`, darf nicht als derselbe bekannte
    Korrektur-Seitenkanal-Eintrag durchgehen -- der naechste frische
    Speicherversuch muss OHNE jeden SL-Aufruf halten. Auf dem zuvor ungepatchten
    Stand laeuft der frische Versuch unbemerkt durch."""
    with tempfile.TemporaryDirectory() as td:
        row = _bind_scenario(Path(td), inject_foreign_unbound_entry=True)
    assert not row["ok"], "r6-Fix: ein fremder/ungebundener Zweiteintrag muss den naechsten Versand halten"
    assert row["calls"] == 0, row
    assert row["previous"] and not row["good"], row


# ---------------------------------------------------------------------------
# §3 -- Vollstaendige Vorpruefung der Gruppe
# ---------------------------------------------------------------------------

def _files_snapshot(d: Path) -> dict[str, bytes]:
    if not d.exists():
        return {}
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def _plan_scenario(td: Path, drop_round_no: bool):
    env = make_env(td)
    lobby = store.Lobby(env.run_dir, table_size_policy=policy.ZeitrissTableSizePolicy())
    j3.write_test_profile(env.run_dir)
    j3.open_window(env.run_dir)
    from _section_completion_resume_fixtures import build_two_member_table
    lobby, table, ps = build_two_member_table(env, table_id="t-r6-plan")
    j3.write_test_profile(env.run_dir)
    j3.open_window(env.run_dir)
    a = full_v7_save(_LEADER_CID, name="Leader")
    b = _roster_block(_GUEST_CID, n=3)
    p, q = table.members
    from unittest.mock import patch

    class Cut(BaseException):
        pass

    with patch.object(store, "_resume_and_harvest", side_effect=Cut):
        try:
            store.complete_section(lobby, table, _SID, {H: a, G: b}, env.states_dir, "2026-12-29", _HV, ps)
        except Cut:
            pass
        else:
            raise AssertionError("Kein simulierter Plan-Pin-Abbruch")

    plan_path = store._completion_plan_path(env.run_dir, _SID)
    plan = json.loads(plan_path.read_bytes())
    if drop_round_no:
        del plan["members"][q]["round_no"]
        plan_path.write_text(json.dumps(plan))

    before = (
        _files_snapshot(env.run_dir / "current_saves"), _files_snapshot(env.states_dir),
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
    except KeyError as exc:
        result = repr(exc)
    after = (
        _files_snapshot(env.run_dir / "current_saves"), _files_snapshot(env.states_dir),
        _files_snapshot(env.run_dir / "completion"),
    )
    return dict(
        result=result, gm_calls=gm.calls,
        changed=any(before[i] != after[i] for i in range(3)),
        final=store._completion_final_path(env.run_dir, _SID).exists(),
    )


def test_s3_normal_plan_completes():
    with tempfile.TemporaryDirectory() as td:
        row = _plan_scenario(Path(td), drop_round_no=False)
    assert row["result"] is True and row["gm_calls"] == 0 and row["final"], row
    assert row["changed"], "ein regulaerer Abschluss MUSS tatsaechlich schreiben"


def test_s3_missing_round_holds_without_partial_write():
    """Negativfall (`missing_round`): das letzte Mitglied
    ohne `round_no` im gepinnten Plan darf keinen `KeyError` NACH bereits
    erfolgtem Teilschreibvorgang fuer das erste Mitglied ausloesen -- VOR
    jedem Schreibzugriff kontrolliert halten, fuer BEIDE Mitglieder. Auf
    dem zuvor ungepatchten Stand entsteht ein `KeyError` nach einem bereits
    erfolgten Teilschreibvorgang."""
    with tempfile.TemporaryDirectory() as td:
        row = _plan_scenario(Path(td), drop_round_no=True)
    assert row["result"] is False, f"r6-Fix: strukturell unvollstaendiger Plan muss kontrolliert halten, nicht crashen: {row}"
    assert row["gm_calls"] == 0 and not row["final"], row
    assert not row["changed"], "kein Mitglied darf bei einem vorab erkennbaren Plandefekt geschrieben worden sein"


# ---------------------------------------------------------------------------
# §4 -- Privater Gaststand
# ---------------------------------------------------------------------------

def _guest_writeback_scenario(td: Path, corrupt_with_foreign_bytes: bool):
    from mmo_sim.domain.zeitriss import onboarding, saves as zeitriss_saves

    root = td
    env = make_env(root)
    lobby, table, ps = j4._build_three_member_table(env, "t-r6-guest")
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
    if corrupt_with_foreign_bytes:
        # §4-Angriff `wrong_owner`: der private Gast-Slot traegt jetzt
        # byteweise genau den Inhalt des ANDEREN (gesunden) Gasts, an
        # exakt derselben, sonst korrekten Pfadposition.
        third_guard_path = store._completion_guard_path_for_read(env.run_dir, _THIRD_CID, _SID)
        third_version_path = env.run_dir / json.loads(third_guard_path.read_bytes())["save_path"]
        version_path.write_bytes(third_version_path.read_bytes())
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
    guest_joined = "\n".join(guest_lines)
    third_joined = "\n".join(third_lines)
    guest_final = onboarding.peek(guest_path / "onboard", G).final_save
    return dict(
        private_unchanged=before_bytes == after_bytes,
        guest_green="Gueltiger neuer Spielstand gespeichert" in guest_joined,
        guest_says_no_save="kein neuer eigener Save" in guest_joined,
        third_green="Gueltiger neuer Spielstand gespeichert" in third_joined,
        guest_final_has_foreign_text=zeitriss_saves.block_char_id(guest_final) == _THIRD_CID,
    )


def test_s4_normal_guest_writeback_succeeds():
    with tempfile.TemporaryDirectory() as td:
        row = _guest_writeback_scenario(Path(td), corrupt_with_foreign_bytes=False)
    assert row["guest_green"] and not row["guest_says_no_save"], row
    assert row["third_green"], "der andere Gast bleibt unabhaengig gruen"
    assert not row["guest_final_has_foreign_text"], row


def test_s4_wrong_owner_bytes_rejected_for_private_writeback():
    """Negativfall (`wrong_owner`): der private Gast-Slot
    traegt nach dem Abschluss byteweise den Inhalt des ANDEREN Gasts an
    derselben Pfadposition -- die Soll-Identitaet kommt aus dem
    bestaetigten Tisch-/Abschlusskontext, nicht aus dem gelesenen Block
    selbst, also wird NICHT privat uebernommen und KEIN Erfolg gemeldet.
    Auf dem zuvor ungepatchten Stand uebernimmt der Gast die fremden Bytes
    privat und die Karte meldet faelschlich Erfolg."""
    with tempfile.TemporaryDirectory() as td:
        row = _guest_writeback_scenario(Path(td), corrupt_with_foreign_bytes=True)
    assert not row["guest_green"], "r6-Fix: fremde Bytes an derselben Stelle duerfen nicht privat uebernommen werden"
    assert row["guest_says_no_save"], row
    assert row["private_unchanged"], "der private Bestand muss bytegleich bleiben, wenn die Uebernahme abgelehnt wird"
    assert not row["guest_final_has_foreign_text"], (
        "der private Stand des Gasts darf NIE den Text des fremden Gasts tragen"
    )
    assert row["third_green"], "der gesunde Gast bleibt unabhaengig gruen"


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
