#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_save_haertung_r3_2026_12_26.py --
ZR3330-Save-Haertung -- Regressionswaechter fuer die sechs Messfaelle
(spuren/wiedereinstieg/gruppe/altfall/wechsel/gast). Jeder Test traegt eine
POSITIV- und eine NEGATIVKONTROLLE -- die Negativkontrolle beweist, dass der
Fix nicht einfach pauschal alles durchwinkt.

Reiner Testcode gegen echte Implementierungen (`mmo_sim.domain.zeitriss.
save_correction`, `mmo_sim.core.save_correction`, `mmo_sim.core.store`,
`mmo_sim.domain.zeitriss.policy`, `mmo_sim.ui.tui`) -- keine Modellaufrufe,
kein Netz, keine Produktivdaten. Standalone Assert-Skript (Repo-Konvention:
`python3 -IB test_*.py`, NICHT `python3 -m unittest`/pytest -- s. `tests/
mmo_sim/test_zr3330_npc_roster_cap_haertung_2026_12_25.py` fuer dasselbe
Muster)."""
from __future__ import annotations

import copy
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
    ScriptedGmTransport, build_two_member_table, make_env,
)

import mmo_sim.core.save_correction as sc  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
from mmo_sim.domain.zeitriss import policy  # noqa: E402
from mmo_sim.domain.zeitriss import save_correction as domain  # noqa: E402
from mmo_sim.domain.zeitriss import saves as zeitriss_saves  # noqa: E402

import test_j3_entry_recovery_20261120 as j3  # noqa: E402
from test_r5_fix2_shared_screen_card_owner_binding_2026_11_07 import (  # noqa: E402
    TuiSession, _register_private_figure, _scripted_input,
)
from mmo_sim.domain.zeitriss import onboarding  # noqa: E402

_LEADER_CID, _GUEST_CID = "chrono-leader", "chrono-guest"
_LEADER_PK, _GUEST_PK = "leader_pk", "guest_pk"
_CAP = frozenset({"/continuity/npc_roster"})


def _row(i: int, owner_id: str, *, hook: str | None = None, status: str = "hq") -> dict:
    return {
        "id": f"N{i}", "name": f"Figur-{i}", "callsign": f"CS{i}", "role": "contact",
        "trait": "", "scope": "personal", "owner_id": owner_id, "bond": "neutral",
        "status": status, "last_seen": "hq", "offscreen": "",
        "hook": (f"Spur-{i}" if hook is None else hook),
    }


def _overcap(cid: str, *, active: list[str], notes: list[str], n: int = 9) -> dict:
    block = full_v7_save(cid, name="Figure")
    block["continuity"]["npc_roster"] = [
        _row(i, cid, status="attached" if i == 0 else "hq") for i in range(n)
    ]
    block["continuity"]["active_npc_ids"] = list(active)
    block["logs"]["notes"] = list(notes)
    return block


# ---------------------------------------------------------------------------
# Fall 1: Belegabgleich reihenfolgeunabhaengig + exakt (kein
# Substring-Beinahetreffer, keine Doppelverwertung eines Notiztexts).
# ---------------------------------------------------------------------------

def test_spuren_1_order_independent_exact_coverage_accepted_no_silent_loss():
    old = _overcap(_GUEST_CID, active=["N0"], notes=[])
    old["continuity"]["npc_roster"][6]["hook"] = "Schloss"
    old["continuity"]["npc_roster"][7]["hook"] = "Schloss West"
    old["logs"]["notes"] = ["N7 Schloss West", "N6 Schloss", "N8 Spur-8"]  # bewusst vertauschte Reihenfolge
    corrected = copy.deepcopy(old)
    corrected["continuity"]["npc_roster"] = corrected["continuity"]["npc_roster"][:6]
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(old, corrected, _CAP)
    assert loss == [], loss
    drift = domain.detect_unjustified_drift(
        old, corrected, {"/continuity/npc_roster"}, structural_cap_paths=_CAP,
    )
    assert drift == [], drift


# ---------------------------------------------------------------------------
# Fall 2 (Negativkontrolle zu Fall 1): ein Beinahetreffer
# (Praefix) UND zwei Zeilen mit identischem Hook-Text bleiben jeweils
# unzureichend belegt -- EXAKTHEIT ist kein Freibrief.
# ---------------------------------------------------------------------------

def test_spuren_2_prefix_near_match_and_duplicate_hook_text_stay_uncovered():
    old_prefix = _overcap(_GUEST_CID, active=[], notes=["Spur-6", "Spur-7", "N80 Spur-80"])
    corrected_prefix = copy.deepcopy(old_prefix)
    corrected_prefix["continuity"]["npc_roster"] = corrected_prefix["continuity"]["npc_roster"][:6]
    loss_prefix = domain.detect_structural_cap_overflow_silent_trace_loss(old_prefix, corrected_prefix, _CAP)
    assert loss_prefix == ["Spur-8"], loss_prefix

    old_dup = _overcap(_GUEST_CID, active=[], notes=["Spur-6", "N8 Spur-8"])
    old_dup["continuity"]["npc_roster"][7]["hook"] = "Spur-8"
    corrected_dup = copy.deepcopy(old_dup)
    corrected_dup["continuity"]["npc_roster"] = corrected_dup["continuity"]["npc_roster"][:6]
    corrected_dup["logs"]["notes"].append("N8 Spur-8")
    loss_dup = domain.detect_structural_cap_overflow_silent_trace_loss(old_dup, corrected_dup, _CAP)
    assert loss_dup == ["Spur-8"], loss_dup


# ---------------------------------------------------------------------------
# Fall ohne id (idless_loss): eine entfallene Zeile ohne
# jede id darf ihren Hook nicht unbemerkt verlieren -- UND wird durch eine
# passende Notiz wieder deckbar (Positivkontrolle).
# ---------------------------------------------------------------------------

def test_spuren_3_idless_removed_row_hook_tracked_and_coverable():
    block = full_v7_save(_GUEST_CID, name="Guest")
    block["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in range(7)]
    del block["continuity"]["npc_roster"][6]["id"]
    block["continuity"]["active_npc_ids"] = []
    block["logs"]["notes"] = []
    corrected = copy.deepcopy(block)
    corrected["continuity"]["npc_roster"] = corrected["continuity"]["npc_roster"][:6]
    loss = domain.detect_structural_cap_overflow_silent_trace_loss(block, corrected, _CAP)
    assert loss == ["Spur-6"], loss
    corrected_covered = copy.deepcopy(corrected)
    corrected_covered["logs"]["notes"].append("Spur-6")
    loss_covered = domain.detect_structural_cap_overflow_silent_trace_loss(block, corrected_covered, _CAP)
    assert loss_covered == [], loss_covered


# ---------------------------------------------------------------------------
# Erhaltener Zeileninhalt (active_status/active_hook/kept_hook): der UEBRIGE Inhalt
# JEDER erhaltenen Zeile (Status, Hook) bleibt geschuetzt -- nicht nur die
# drei Identitaetsfelder einer aktiv gebundenen Zeile. Reine Umsortierung
# bleibt die Positivkontrolle.
# ---------------------------------------------------------------------------

def test_spuren_4_retained_row_status_and_hook_mutation_stays_drift():
    old = _overcap(_GUEST_CID, active=["N0"], notes=["Spur-6", "Spur-7", "Spur-8"])

    status_mut = copy.deepcopy(old)
    status_mut["continuity"]["npc_roster"] = status_mut["continuity"]["npc_roster"][:6]
    status_mut["continuity"]["npc_roster"][0]["status"] = "missing"
    drift_status = domain.detect_unjustified_drift(
        old, status_mut, {"/continuity/npc_roster"}, structural_cap_paths=_CAP,
    )
    assert any(d[0] == "<retained_npc_mutated:N0>" for d in drift_status), drift_status

    hook_mut = copy.deepcopy(old)
    hook_mut["continuity"]["npc_roster"] = hook_mut["continuity"]["npc_roster"][:6]
    hook_mut["continuity"]["npc_roster"][1]["hook"] = ""
    drift_hook = domain.detect_unjustified_drift(
        old, hook_mut, {"/continuity/npc_roster"}, structural_cap_paths=_CAP,
    )
    assert any(d[0] == "<retained_npc_mutated:N1>" for d in drift_hook), drift_hook

    reordered = copy.deepcopy(old)
    reordered["continuity"]["npc_roster"] = reordered["continuity"]["npc_roster"][:6]
    reordered["continuity"]["npc_roster"].reverse()
    drift_reorder = domain.detect_unjustified_drift(
        old, reordered, {"/continuity/npc_roster"}, structural_cap_paths=_CAP,
    )
    assert not any(d[0].startswith("<retained_npc_mutated:") for d in drift_reorder), drift_reorder


# ---------------------------------------------------------------------------
# Erfundene Notiz waehrend Cap-Overflow (double_overflow): eine erfundene Zusatzaussage waehrend
# eines GLEICHZEITIGEN Notizen-Cap-Ueberlaufs bleibt Drift -- der generische
# Cap-Nachfahren-Freifahrtschein der NOTES-Liste selbst darf das nicht
# decken. Eine konsequente Kuerzung OHNE Erfindung (nur die abgeleitete
# Notiz) bleibt die Positivkontrolle.
# ---------------------------------------------------------------------------

def test_spuren_5_double_overflow_fabricated_note_stays_drift():
    old = _overcap(_GUEST_CID, active=["N0"], notes=["Spur-6", "Spur-7"] + [f"Log-{i}" for i in range(23)])
    error_paths = {"/continuity/npc_roster", "/logs/notes"}
    cap_paths = frozenset({"/continuity/npc_roster", "/logs/notes"})

    fabricated = copy.deepcopy(old)
    fabricated["continuity"]["npc_roster"] = fabricated["continuity"]["npc_roster"][:6]
    fabricated["logs"]["notes"] = old["logs"]["notes"][:22] + ["N8 Spur-8", "Der Auftrag ist gescheitert."]
    drift_fabricated = domain.detect_unjustified_drift(old, fabricated, error_paths, structural_cap_paths=cap_paths)
    assert drift_fabricated, "eine erfundene Notiz waehrend eines Notizen-Cap-Ueberlaufs muss Drift bleiben"

    clean = copy.deepcopy(old)
    clean["continuity"]["npc_roster"] = clean["continuity"]["npc_roster"][:6]
    clean["logs"]["notes"] = old["logs"]["notes"][:22] + ["N8 Spur-8"]
    drift_clean = domain.detect_unjustified_drift(old, clean, error_paths, structural_cap_paths=cap_paths)
    assert drift_clean == [], drift_clean


# ---------------------------------------------------------------------------
# Wiederholter Versand (repeat): eine erneut gesendete Antwort mit GENAU
# demselben lueckenhaften, bereits gehaltenen Block darf auf dem normalen
# Abschlussweg (ausserhalb der Korrekturschleife) NICHT regulaer durchgehen.
# Ein tatsaechlich reparierter Folgeentwurf bleibt die Positivkontrolle.
# ---------------------------------------------------------------------------

def test_wiedereinstieg_repeat_resend_of_rejected_hold_stays_rejected_then_fix_passes():
    with tempfile.TemporaryDirectory() as td:
        run_dir = Path(td)
        table_id, section_id, char_id = "tbl-r3", "sec-r3", _GUEST_CID
        repair_key = domain.group_repair_key(table_id, section_id, char_id)
        old = _overcap(char_id, active=["N0"], notes=["Spur-6", "Spur-7"])
        cut = copy.deepcopy(old)
        cut["continuity"]["npc_roster"] = cut["continuity"]["npc_roster"][:6]
        sc.load_or_init_record(
            run_dir, repair_key, persona_key=_GUEST_PK, char_id=char_id,
            operation_key=sc.ROLE_GROUP, table_id=table_id, section_id=section_id,
        )
        sc.mark_hold(
            run_dir, repair_key, reason="structural_cap_overflow_silent_trace_loss", original_block=old,
        )
        hv = policy.ZeitrissHarvestValidator()
        resend_ok = hv.validate_not_recurring_rejected_hold(
            cut, run_dir=run_dir, table_id=table_id, section_id=section_id, char_id=char_id,
        )
        assert resend_ok is False, "identischer luekenhafter Resend muss weiterhin abgelehnt werden"
        fixed = copy.deepcopy(cut)
        fixed["logs"]["notes"].append("N8 Spur-8")
        fixed_ok = hv.validate_not_recurring_rejected_hold(
            fixed, run_dir=run_dir, table_id=table_id, section_id=section_id, char_id=char_id,
        )
        assert fixed_ok is True, "ein tatsaechlich reparierter Folgeentwurf muss wieder zugelassen werden"


# ---------------------------------------------------------------------------
# Altfall (orphan/duplicate): ein bereits ADOPTIERTER, aber unter
# den AKTUELL geltenden Regeln nicht mehr gueltiger Block (orphan-aktive-
# Referenz, nach dieser Adoption eingefuehrt) darf nicht endlos
# zurueckgespielt werden -- kontrollierter Halt statt Dauerschleife, kein
# Modellaufruf.
# ---------------------------------------------------------------------------

def test_altfall_restored_adopted_block_no_longer_valid_halts_controlled():
    with tempfile.TemporaryDirectory() as td:
        env = make_env(Path(td))
        lobby, table, ps = build_two_member_table(env, table_id="t-r3-altfall")
        j3.write_test_profile(env.run_dir)
        section_id = "sec-r3-altfall"

        leader_old = full_v7_save(_LEADER_CID, name="Leader")
        leader_repair_key = domain.group_repair_key(table.table_id, section_id, _LEADER_CID)
        sc.load_or_init_record(
            env.run_dir, leader_repair_key, persona_key=_LEADER_PK, char_id=_LEADER_CID,
            operation_key=sc.ROLE_GROUP, table_id=table.table_id, section_id=section_id,
        )
        sc.mark_hold(
            env.run_dir, leader_repair_key, reason="unjustified_semantic_drift", original_block=leader_old,
        )

        guest_invalid = full_v7_save(_GUEST_CID, name="Guest")
        guest_invalid["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in (1, 2)]
        guest_invalid["continuity"]["active_npc_ids"] = ["N0"]  # orphan: N0 hat keine Rosterzeile
        guest_repair_key = domain.group_repair_key(table.table_id, section_id, _GUEST_CID)
        sc.load_or_init_record(
            env.run_dir, guest_repair_key, persona_key=_GUEST_PK, char_id=_GUEST_CID,
            operation_key=sc.ROLE_GROUP, table_id=table.table_id, section_id=section_id,
        )
        sc.mark_adopted(env.run_dir, guest_repair_key, adopted_block=guest_invalid)

        harvest_completion = store.complete_section(
            lobby, table, section_id, {}, env.states_dir, "2026-12-26",
            policy.ZeitrissHarvestValidator(), ps,
        )
        assert set(harvest_completion.missing) == {_LEADER_PK, _GUEST_PK}, harvest_completion

        gm = ScriptedGmTransport(scripted_contents=[])
        _, completion_out = sc.pursue_group_save_correction(
            lobby=lobby, table=table, section_id=section_id, harvested={},
            harvest_completion=harvest_completion, states_dir=env.states_dir, today="2026-12-26",
            harvest_validator=policy.ZeitrissHarvestValidator(), persona_state_store=ps,
            gm_transport=gm, cid_to_pk={_LEADER_CID: _LEADER_PK, _GUEST_CID: _GUEST_PK},
            harvest_extractor=zeitriss_saves.harvest_from_debrief,
        )
        assert len(gm.calls) == 0, "kein Modellaufruf fuer zwei bereits terminale Mitglieder"
        assert not completion_out.success
        assert set(completion_out.missing) == {_LEADER_PK, _GUEST_PK}, completion_out
        assert store.load_current_save(env.run_dir, _GUEST_PK, ps, states_dir=env.states_dir) is None, (
            "der private Gaststand darf trotz der Haltung nicht veroeffentlicht werden"
        )


# ---------------------------------------------------------------------------
# Wechsel der Regeln (orphan/duplicate): die Wiederaufnahme eines bereits
# GEPINNTEN Abschluss-Auftrags darf durch eine spaeter hinzugefuegte,
# strengere Regel (Orphan-/Dopplungs-Check) nicht rueckwirkend unlesbar
# werden -- der normale Export-/Adoptionsgate-Weg bleibt davon unberuehrt
# scharf (Negativkontrolle).
# ---------------------------------------------------------------------------

def test_wechsel_resume_of_pinned_plan_accepts_old_orphan_or_duplicate_commit():
    hv = policy.ZeitrissHarvestValidator()

    orphan_block = full_v7_save(_GUEST_CID, name="Guest")
    orphan_block["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in (1, 2)]
    orphan_block["continuity"]["active_npc_ids"] = ["N0"]
    assert hv.validate_block(orphan_block, _GUEST_CID) is False, (
        "der normale Export-/Adoptionsgate-Weg bleibt scharf"
    )
    assert hv.validate_block_for_resume(orphan_block, _GUEST_CID) is True, (
        "ein bereits gepinnter Altabschluss darf nicht rueckwirkend unlesbar werden"
    )

    duplicate_block = full_v7_save(_GUEST_CID, name="Guest")
    duplicate_block["continuity"]["npc_roster"] = [_row(0, _GUEST_CID), _row(1, _GUEST_CID)]
    duplicate_block["continuity"]["npc_roster"][1]["id"] = "N0"
    assert hv.validate_block(duplicate_block, _GUEST_CID) is False
    assert hv.validate_block_for_resume(duplicate_block, _GUEST_CID) is True

    wrong_char_id_block = full_v7_save(_LEADER_CID, name="Leader")
    assert hv.validate_block_for_resume(wrong_char_id_block, _GUEST_CID) is False, (
        "eine grundsaetzlich fremde char_id bleibt auch am Resume-Weg abgelehnt -- "
        "keine allgemeine Lockerung"
    )


# ---------------------------------------------------------------------------
# Gast-Rettung (rescue): eine best-effort gerettete, privat nicht
# annehmbare Rueckgabe darf keinen ungefangenen Fehler werfen, keine falsche
# Erfolgszusage zeigen UND der private Stand bleibt geschuetzt/unveraendert.
# ---------------------------------------------------------------------------

def test_gast_private_writeback_rejection_is_caught_no_false_success_private_protected():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = make_env(root)
        lobby, table, personas = build_two_member_table(env, table_id="t-r3-gast")
        j3.write_test_profile(env.run_dir)
        section = table.table_id + "-section"
        private, catalog_dir = root / "guest", root / "catalog"
        previous = _register_private_figure(private, catalog_dir, _GUEST_PK, _GUEST_CID)
        lines: list[str] = []
        guest = TuiSession(
            private, catalog_dir, _GUEST_PK, input_fn=_scripted_input(["2"]),
            print_fn=lines.append, host_capable=False,
        )
        host = TuiSession(
            root / "host", root / "host-cat", _LEADER_PK, input_fn=_scripted_input(["2"]),
            print_fn=lines.append, run_dir=env.run_dir, states_dir=env.states_dir,
            schema_path=root / "schema.json",
        )
        host.register_guest_terminal(_GUEST_PK, guest)

        leader = full_v7_save(_LEADER_CID, name="Leader")
        invalid_guest = full_v7_save(_GUEST_CID, name="Guest")
        invalid_guest["continuity"]["npc_roster"] = [_row(i, _GUEST_CID) for i in range(9)]
        invalid_guest["continuity"]["active_npc_ids"] = ["N0"]

        hv = policy.ZeitrissHarvestValidator()
        comp = store.complete_section(
            lobby, table, section, {_LEADER_PK: leader, _GUEST_PK: invalid_guest},
            env.states_dir, j3._TODAY, hv, personas, best_effort=True,
        )
        assert comp.success, comp
        out = store.finalize_section_after_reflection(
            lobby, table, section, persona_state_store=personas, states_dir=env.states_dir,
        )
        assert out.success, out

        error = None
        try:
            # ZR3330-Save-Haertung: reine
            # Aufrufanpassung an die neue Signatur.
            rejected = host._writeback_registered_guest_saves(
                out.members_completed,
                context=(table.table_id, section, tuple(table.members), dict(table.chrononaut_ids)),
            )
        except ValueError as exc:  # pragma: no cover -- genau das, was NICHT mehr passieren darf
            error = type(exc).__name__
            rejected = frozenset()
        assert error is None, "die private Ablehnung muss intern gefangen werden, kein ungefangener Fehler"
        assert _GUEST_PK in rejected, rejected

        lines.clear()
        host._print_section_completion_card(guest, _GUEST_PK, _GUEST_PK in out.members_completed)
        joined = "\n".join(lines)
        assert "gespeichert" not in joined, (
            f"keine gruene Erfolgsmeldung fuer eine ausgebliebene private Ruecknahme: {joined!r}"
        )
        assert "gerettet" not in joined, (
            f"keine best-effort-Zusage, solange der private Stand unveraendert blieb: {joined!r}"
        )

        local = onboarding.peek(private, _GUEST_PK).final_save
        assert local == previous, "der private Stand bleibt bei nicht annehmbarer Rueckgabe unveraendert geschuetzt"
        assert store.load_current_save(env.run_dir, _GUEST_PK, personas, states_dir=env.states_dir) == invalid_guest, (
            "der hostseitige best-effort-Stand bleibt davon unberuehrt"
        )


# ---------------------------------------------------------------------------
# ZR3330-Save-Haertung: verdeutlicht das tatsaechlich akzeptierte Format
# bei der betroffenen SL-Korrekturanfrage. Die Korrekturnachricht fuer eine ueberlange
# npc_roster muss das vom Validator fuer eine NEU geschriebene Notiz
# tatsaechlich akzeptierte Spur-Erhalt-Format benennen -- die kanonische
# "<id> <hook>"-Notiz in logs.notes[] (der blosse Hook-Text allein genuegt
# fuer eine neue Notiz NICHT) -- und NUR bei genau diesem Cap-Overflow, nicht
# pauschal. Zusaetzlich bindet der Test die Aussage an den echten Validator:
# eine kanonische neue Notiz passiert detect_unjustified_drift, eine neue
# Notiz mit blossem Hook-Text wird als Drift (HOLD) zurueckgewiesen.
# ---------------------------------------------------------------------------
_CLARIFY_MARK = "Akzeptiertes Format fuer die betroffene ueberlange Personenliste"


def test_correction_message_clarifies_accepted_trace_format_only_on_npc_roster_overflow() -> None:
    from mmo_sim.domain.zeitriss import save_validation as sv

    # POSITIVKONTROLLE: echte Schemapruefung einer ueberlangen npc_roster.
    block = _overcap(_LEADER_CID, active=[], notes=[], n=9)
    structure = sv.validate_structure(block)
    assert any(
        getattr(e, "check", None) == "maxItems" and getattr(e, "path", "").endswith("/npc_roster")
        for e in structure.errors
    ), [(e.check, e.path) for e in structure.errors]
    acc = sv.AcceptanceResult(accepted=False, structure=structure, binding_errors=[])

    msg = domain.build_correction_message(
        persona_key=_LEADER_PK, char_id=_LEADER_CID, operation_label="!save",
        acceptance=acc, original_block=block, attempt_no=1,
    )
    assert _CLARIFY_MARK in msg, msg
    assert "continuity.npc_roster" in msg and "logs.notes" in msg, msg
    # die fuer eine NEUE Notiz tatsaechlich akzeptierte Form wird benannt
    # (kanonische "<id> <hook>"-Form) UND die Falle ausgeschlossen (blosser
    # Hook-Text allein genuegt fuer eine neue Notiz nicht).
    assert "kanonischen Form" in msg and '"<id> <hook>"' in msg, msg
    assert "genuegt fuer eine neue Notiz NICHT" in msg, msg
    # keine zusaetzliche Modellrunde: weiterhin EIN fenced json-Block gefordert.
    assert "EIN fenced ```json Block" in msg, msg

    # Propagation in den Gruppenabschluss (derselbe Request ueber den Leader).
    group = domain.build_group_correction_message(
        table_id="t1", section_id="s1",
        requests=[{
            "persona_key": _LEADER_PK, "char_id": _LEADER_CID,
            "acceptance": acc, "original_block": block, "attempt_no": 1,
        }],
    )
    assert _CLARIFY_MARK in group, group

    # BINDUNG AN DEN VALIDATOR (schliesst die Luecke, die die erste Fassung der
    # Verdeutlichung durchrutschen liess): die von der Nachricht genannte Form
    # muss der echte detect_unjustified_drift auch wirklich annehmen -- und die
    # ausgeschlossene Form wirklich ablehnen.
    original = _overcap(_LEADER_CID, active=[], notes=[], n=9)
    err_paths = {"/continuity/npc_roster"}
    cap_paths = frozenset({"/continuity/npc_roster"})
    corrected_canon = copy.deepcopy(original)
    corrected_canon["continuity"]["npc_roster"].pop()  # entfernt N8 (hook "Spur-8")
    corrected_canon["logs"]["notes"] = ["N8 Spur-8"]   # kanonische neue Notiz
    drift_canon = domain.detect_unjustified_drift(
        original, corrected_canon, err_paths, structural_cap_paths=cap_paths,
    )
    assert drift_canon == [], drift_canon  # kanonische Form passiert den Drift-Check

    corrected_bare = copy.deepcopy(original)
    corrected_bare["continuity"]["npc_roster"].pop()
    corrected_bare["logs"]["notes"] = ["Spur-8"]       # blosser Hook-Text als NEUE Notiz
    drift_bare = domain.detect_unjustified_drift(
        original, corrected_bare, err_paths, structural_cap_paths=cap_paths,
    )
    # genau die von der Nachricht ausgeschlossene Form -> Drift an /logs/notes/0 -> HOLD
    assert any(p == "/logs/notes/0" for (p, _o, _n) in drift_bare), drift_bare

    # NEGATIVKONTROLLE 1: ein STRUKTURfehler an einem anderen Pfad (Wallet-Typ)
    # darf den npc_roster-Spurhinweis NICHT ausloesen (kein Blanket).
    other = sv.StructureReport(
        valid=False,
        errors=[sv.SchemaError(
            schema="export", path="/economy/wallets/" + _LEADER_CID, check="type",
            message="expected number", expected="number", actual="string",
        )],
        total_error_count=1,
    )
    acc_other = sv.AcceptanceResult(accepted=False, structure=other, binding_errors=[])
    msg_other = domain.build_correction_message(
        persona_key=_LEADER_PK, char_id=_LEADER_CID, operation_label="!save",
        acceptance=acc_other, original_block=block, attempt_no=1,
    )
    assert _CLARIFY_MARK not in msg_other, msg_other

    # NEGATIVKONTROLLE 2: gar kein Strukturfehler -> kein Hinweis.
    acc_empty = sv.AcceptanceResult(
        accepted=False,
        structure=sv.StructureReport(valid=True, errors=[], total_error_count=0),
        binding_errors=[],
    )
    msg_empty = domain.build_correction_message(
        persona_key=_LEADER_PK, char_id=_LEADER_CID, operation_label="!save",
        acceptance=acc_empty, original_block=block, attempt_no=1,
    )
    assert _CLARIFY_MARK not in msg_empty, msg_empty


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
