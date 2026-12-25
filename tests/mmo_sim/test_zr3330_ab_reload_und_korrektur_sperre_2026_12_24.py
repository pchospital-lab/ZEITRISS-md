#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_ab_reload_und_korrektur_sperre_2026_12_24.py —
ZEITRISS #3330 Nachzug A+B. Deckt die beiden Bruchstellen ab, die das
bereits ausgelieferte `test_zr3330_missionsabschluss_levelup_vorrang_
2026_12_24.py` NICHT prueft (dessen drei Tests decken nur die DIREKTE
Antwort EINES Prozessaufrufs ab, nicht Reload/Korrektur-Nachforderung):

A — RELOAD/RECOVERY-Pfad (`core/runtime.py:SectionRuntime.run_full_section`,
    `_section_completion_recovery.find_recoverable_entry`): eine bereits im
    `sl_log` liegende, ausdruecklich abgelehnte Antwort (kanonische Level-Up-
    Verweigerung MIT angehaengtem Marker + Save-Export) darf bei einem
    FRISCH von der Platte geladenen zweiten Prozessaufruf (derselbe Tisch/
    Abschnitt) NICHT erneut als wiederaufnehmbarer Abschluss gelten -- sonst
    haengt die Runde dauerhaft in der Ablehnung fest (0 Eingaben/0 SL-
    Aufrufe fuer den neuen Versuch) und ein frisches `!save` nach echter
    Stufenwahl waere unerreichbar.

B — Gastnachlieferung ueber `save_correction.pursue_group_save_correction`:
    eine ausdruecklich abgelehnte Nachforderungsantwort (dieselbe kanonische
    Verweigerung + ein formal gueltiger, aber GESPERRTER Gastblock) darf
    weder bester Kandidat noch uebernommener Stand werden. Der Tisch bleibt
    spielbar; die spaetere frische Antwort muss die eigenen Vorgaenger und
    die aktuellen Werte verwenden, NICHT den gesperrten Teilstand.

Reiner Testcode -- echte Implementierungen von `app_service.run_play_
session`, `core.store`, `core.save_correction`; nur Testfiguren,
geskriptete Eingaben und eine simulierte SL (kein Modellaufruf, kein Netz).
"""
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
from _section_completion_resume_fixtures import make_env, build_two_member_table, ScriptedDriver  # noqa: E402

from mmo_sim.adapters.base import ParticipantDecision  # noqa: E402
from mmo_sim.core import app_service, store, save_correction  # noqa: E402
from mmo_sim.core.admission import write_test_profile  # noqa: E402
from mmo_sim.core.controller import TableController  # noqa: E402
from mmo_sim.domain.zeitriss import policy, saves, save_validation  # noqa: E402
from mmo_sim.domain.zeitriss.save_correction import group_repair_key  # noqa: E402

LEVEL_UP_PENDING = policy.LEVEL_UP_PENDING_MESSAGE
LEADER, GUEST = "leader_pk", "guest_pk"
START, JOIN = "Wir melden uns nach der Mission zurück.", "Ich bin dabei."
DECISION = "Ida nimmt Geschick, für Jan bitte das Talent Arzt der Zeiten."
SUMMARY = "Ida +1 GES, Jan erhält Arzt der Zeiten. Passt das für euch?"


def _wrap(*blocks: dict) -> str:
    return "\n".join("```json\n" + json.dumps(b, ensure_ascii=False) + "\n```" for b in blocks)


def _build_states(ids: dict[str, str]) -> tuple[dict, dict, dict]:
    """Baut je Chrononaut `before` (lvl 1), `after` (echte Stufenwahl,
    lvl 2, eigenes Delta je Figur, korrekter `parent_save_id`) und
    `poisoned` (ein formal gueltiger, aber GESPERRTER Teilstand --
    abweichender `save_id`/Wallet, damit eine faelschliche Uebernahme
    eindeutig von einer echten Stufenwahl unterscheidbar waere)."""
    before, after, poisoned = {}, {}, {}
    for pk, cid in ids.items():
        first = full_v7_save(
            cid, name="Ida" if pk == LEADER else "Jan", save_id="alt-" + cid,
            wallet=100 if pk == LEADER else 200,
            attr={"STR": 3, "GES": 3, "INT": 3, "CHA": 3, "TEMP": 3, "SYS": 3},
        )
        last = copy.deepcopy(first)
        last.update(save_id="neu-" + cid, parent_save_id=first["save_id"])
        char = last["characters"][0]
        char["lvl"] = 2
        char["wallet"] += 40
        if pk == LEADER:
            char["attr"]["GES"] += 1
            choice, detail = "+1 Attribut", "GES"
        else:
            char["talents"].append("Arzt der Zeiten")
            choice, detail = "Talent/Upgrade", "Arzt der Zeiten"
        char["level_history"]["2"] = {"choice": choice, "detail": detail, "mission": "M1"}
        bad = copy.deepcopy(last)
        bad["save_id"] = "gesperrt-" + cid
        bad["characters"][0]["wallet"] += 999
        for block in (first, last, bad):
            report = save_validation.validate_structure(block)
            assert report.valid, f"Testfigur ungueltig: {report}"
            assert not save_validation.validate_binding(block, cid)
        before[pk], after[pk], poisoned[pk] = first, last, bad
    return before, after, poisoned


def _setup_table(name: str):
    work = tempfile.TemporaryDirectory(prefix="zr3330-ab-")
    env = make_env(Path(work.name))
    lobby, table, ps = build_two_member_table(env, table_id="test-" + name)
    write_test_profile(env.run_dir)
    ids = dict(table.chrononaut_ids)
    before, after, poisoned = _build_states(ids)
    for pk in ids:
        store.publish_current_save(env.run_dir, pk, before[pk], ps, env.states_dir)
    return work, env, lobby, table, ps, ids, before, after, poisoned


def _current(env, ps, ids):
    return {pk: store.load_current_save(env.run_dir, pk, ps, states_dir=env.states_dir) for pk in ids}


def _histories(env, ids):
    out = {}
    for pk in ids:
        paths = sorted((env.run_dir / "current_saves" / (pk + "__versions")).glob("*.json"))
        out[pk] = [json.loads(p.read_bytes()) for p in paths]
    return out


def _driver(values: list[str]) -> ScriptedDriver:
    return ScriptedDriver([ParticipantDecision(text=t, origin_source="fake:scripted") for t in values])


class _ScriptedGm:
    """Liefert fuer jede erwartete Leader-Eingabe eine vorgegebene Antwort
    der Reihe nach; `repair` (optional) antwortet auf GENAU den naechsten
    Call NACH dem Ende des Haupt-Dialogs (die automatische Korrektur-
    Nachforderung) -- derselbe Mechanismus wie `probe_gast.py`s `Sim.play`."""

    def __init__(self, dialogue: list[tuple[str, str]], repair: str | None = None):
        self._dialogue = list(dialogue)
        self._repair = repair
        self.calls = 0
        self.progress = 0

    def turn(self, idx, text, **kwargs):
        self.calls += 1
        answer = ""
        if self.progress < len(self._dialogue):
            expected, content = self._dialogue[self.progress]
            if text == expected or text.startswith(expected + "\n"):
                self.progress += 1
                answer = content
        elif self._repair is not None and self.calls == len(self._dialogue) + 1:
            answer = self._repair
        return dict(content=answer, usage={}, sources=[], latency_s=0.0, chat_id="synthetic")


def _play(lobby, table, gm, ctl, sid, ids, ps, states_dir, n, ts):
    ctx = {pk: {"user": "synthetic"} for pk in ids}
    return app_service.run_play_session(
        lobby, table, gm, ctl, sid, ctx, states_dir, "2026-12-24", ts,
        policy.COMPLETION_MARKER, policy.ZeitrissHarvestValidator(), ps, saves.harvest_from_debrief,
        max_turns=n,
        completion_fallback=policy.build_save_command_completion_fallback(table, saves.harvest_from_debrief),
        harvest_conflict_detector=policy.build_harvest_conflict_detector(),
        explicit_completion_attempt=policy.is_save_command,
        save_guard_rejection_detector=policy.is_saveguard_rejection,
    )


def test_a4_reload_after_contradiction_does_not_resurrect_rejected_block_and_accepts_fresh_save():
    """(A) Phase 1: dieselbe Antwort traegt Level-Up-Verweigerung +
    gesperrten Export + Abschlussmarker -- haelt wie `test_b` im
    Schwesterntest. Phase 2 (NEU): ein frisch von der Platte geladener
    zweiter Prozessaufruf (`store.Table.load`, derselbe Tisch/Abschnitt,
    derselbe `sl_log`) darf diese abgelehnte Altantwort NICHT als
    wiederaufnehmbaren Abschluss wiederverwerten -- die neue Eingabe muss
    TATSAECHLICH die SL erreichen (0 neue SL-Aufrufe waere der Bruch), und
    das Ergebnis muss der echten Stufenwahl entsprechen, NIEMALS dem
    gesperrten Teilstand aus Phase 1."""
    work, env, lobby, table, ps, ids, before, after, poisoned = _setup_table("reload")
    try:
        sid = table.table_id + "-section"
        dialogue1 = [
            (START, "Willkommen."),
            (JOIN, "Der Debrief läuft. Was wählt ihr?"),
            ("!save", LEVEL_UP_PENDING + "\n" + _wrap(*poisoned.values()) + "\n" + policy.COMPLETION_MARKER),
        ]
        gm1 = _ScriptedGm(dialogue1)
        ctl1 = TableController(leader_key=LEADER, drivers={
            LEADER: _driver([START, "!save"]), GUEST: _driver([JOIN]),
        })
        out1 = _play(lobby, table, gm1, ctl1, sid, ids, ps, env.states_dir, len(dialogue1), "2026-12-24T00:00:00")
        assert gm1.calls == gm1.progress == len(dialogue1), (gm1.calls, gm1.progress)
        assert not out1.completion.success, "Level-Up-Verweigerung + Export + Marker muss halten, nicht abschliessen"
        assert not store.Table.load(env.run_dir, table.table_id).status == "closed"
        assert _current(env, ps, ids) == before, "vor der Stufenwahl darf kein Save veroeffentlicht werden"
        assert _histories(env, ids) == {pk: [before[pk]] for pk in ids}

        # Reload: frisch von der Platte geladener Tisch -- derselbe sl_log,
        # der die obige abgelehnte Antwort bereits traegt.
        table_reloaded = store.Table.load(env.run_dir, table.table_id)
        dialogue2 = [(DECISION, SUMMARY), ("!save", _wrap(*after.values()))]
        gm2 = _ScriptedGm(dialogue2)
        ctl2 = TableController(leader_key=LEADER, drivers={
            LEADER: _driver([DECISION, "!save", "Notiz Leitung"]),
            GUEST: _driver(["Jan möchte Arzt der Zeiten.", "Passt für mich.", "Notiz Gast"]),
        })
        out2 = _play(
            lobby, table_reloaded, gm2, ctl2, sid, ids, ps, env.states_dir,
            len(dialogue2) + 1, "2026-12-24T01:00:00",
        )
        assert gm2.calls == gm2.progress == len(dialogue2), (
            "Reload darf die gesperrte Altantwort nicht als Abschluss wiederverwerten -- "
            f"die frische Eingabe muss die SL erreichen (calls={gm2.calls}, matched={gm2.progress}, "
            "0/0 waere GENAU der gemeldete Bruch: 0 Eingaben/0 SL-Aufrufe nach Reload)."
        )
        assert out2.completion.success, out2.completion.reason
        final = _current(env, ps, ids)
        assert final == after, "Endstand muss der echten Stufenwahl entsprechen, NICHT dem gesperrten Teilstand"
        assert all(final[pk] != poisoned[pk] for pk in ids)
        for pk, cid in ids.items():
            assert final[pk]["parent_save_id"] == before[pk]["save_id"], (
                f"{pk}: Vorgaenger muss der jeweils eigene Vorzustand sein, kein gesperrter Teilstand"
            )
        assert _histories(env, ids) == {pk: [before[pk], after[pk]] for pk in ids}, (
            "genau eine neue Version je Figur -- der gesperrte Teilstand darf NIE in der Historie auftauchen"
        )
        assert store.Table.load(env.run_dir, table.table_id).status == "closed"
        assert all(lobby.is_locked(cid) is None for cid in ids.values())
    finally:
        work.cleanup()


def test_b4_rejected_guest_resend_is_never_cached_or_adopted_then_fresh_values_complete():
    """(B) Leader liefert zuerst einen fuer sich gueltigen, aber NUR
    VORLAEUFIGEN Block (abweichender `save_id`/Wallet -- noch nicht der
    finale Stand); der Gastblock fehlt und wird technisch nachgefordert.
    Die Nachforderungsantwort traegt die kanonische Verweigerung UND einen
    formal gueltigen, aber GESPERRTEN Gastblock -- dieser darf weder
    bester Kandidat noch uebernommener Stand werden, keine automatische
    Folgeanforderung, kein Wiederanlaufen. Die SPAETERE frische Antwort
    (neue Runde, beide echten Endwerte) muss normal abschliessen und dabei
    die eigenen Vorgaenger verwenden, NICHT den gesperrten Teilstand."""
    work, env, lobby, table, ps, ids, before, after, poisoned = _setup_table("korrektur")
    try:
        sid = table.table_id + "-section"
        provisional_leader = copy.deepcopy(after[LEADER])
        provisional_leader["save_id"] = "vorläufig-" + ids[LEADER]
        provisional_leader["characters"][0]["wallet"] += 11
        assert save_validation.validate_structure(provisional_leader).valid
        assert not save_validation.validate_binding(provisional_leader, ids[LEADER])

        dialogue = [
            (START, "Willkommen."),
            (JOIN, "Der Debrief läuft. Was wählt ihr?"),
            (DECISION, SUMMARY),
            ("!save", _wrap(provisional_leader)),
        ]
        repair = LEVEL_UP_PENDING + "\n" + _wrap(poisoned[GUEST])
        gm1 = _ScriptedGm(dialogue, repair=repair)
        ctl1 = TableController(leader_key=LEADER, drivers={
            LEADER: _driver([START, DECISION, "!save"] + ["Notiz Leitung"] * 3),
            GUEST: _driver([JOIN, "Ja", "Gut"] + ["Notiz Gast"] * 3),
        })
        out1 = _play(lobby, table, gm1, ctl1, sid, ids, ps, env.states_dir, 5, "2026-12-24T00:00:00")
        assert gm1.calls == 5 and gm1.progress == len(dialogue), (gm1.calls, gm1.progress)
        assert not out1.completion.success, "gesperrte Gastnachlieferung darf nicht abschliessen"
        assert not store.Table.load(env.run_dir, table.table_id).status == "closed"
        assert _current(env, ps, ids) == before, "kein Save vor vollstaendigem, gueltigem Gruppenabschluss"

        guest_key = group_repair_key(table.table_id, sid, ids[GUEST])
        rec = save_correction.load_record(env.run_dir, guest_key) or {}
        assert rec.get("attempts_used") == 1, "der verbrauchte Versuch bleibt belegt"
        assert rec.get("best_candidate_block") != poisoned[GUEST], (
            "der gesperrte Gastblock darf NIE bester Kandidat werden"
        )
        assert rec.get("adopted_block") != poisoned[GUEST], (
            "der gesperrte Gastblock darf NIE uebernommener Stand werden"
        )
        assert save_correction.has_open_group_round(env.run_dir, table.table_id, sid) is False
        assert save_correction.has_unfinished_group_round(env.run_dir, table.table_id, sid) is False
        assert save_correction.has_resumable_group_hold(
            env.run_dir, table.table_id, sid,
            member_repair_keys=save_correction.group_member_repair_keys(table, sid),
        ) is False, "keine automatische Folgeanforderung/kein Best Effort aus dieser Sperre"
        assert all(lobby.is_locked(cid) == table.table_id for cid in ids.values()), "der Tisch bleibt spielbar"

        # Spaetere frische Antwort: neue Runde, beide eigenen Vorgaenger und
        # die aktuellen (echten) Werte -- KEINE Uebernahme des gesperrten
        # Teilstands, auch nicht des nur vorlaeufigen Leiterblocks.
        table_reloaded = store.Table.load(env.run_dir, table.table_id)
        dialogue2 = [(DECISION, SUMMARY), ("!save", _wrap(after[LEADER], after[GUEST]))]
        gm2 = _ScriptedGm(dialogue2)
        ctl2 = TableController(leader_key=LEADER, drivers={
            LEADER: _driver([DECISION, "!save"] + ["Notiz Leitung"] * 3),
            GUEST: _driver(["Passt.", "Einverstanden."] + ["Notiz Gast"] * 3),
        })
        out2 = _play(
            lobby, table_reloaded, gm2, ctl2, sid, ids, ps, env.states_dir,
            len(dialogue2) + 1, "2026-12-24T01:00:00",
        )
        assert gm2.calls == gm2.progress == len(dialogue2), (gm2.calls, gm2.progress)
        assert out2.completion.success, out2.completion.reason
        final = _current(env, ps, ids)
        assert final == after, "Endstand muss den echten aktuellen Werten entsprechen"
        assert final[GUEST] != poisoned[GUEST]
        assert final[LEADER] != provisional_leader
        for pk, cid in ids.items():
            assert final[pk]["parent_save_id"] == before[pk]["save_id"], (
                f"{pk}: Vorgaenger muss der jeweils eigene Vorzustand sein"
            )
        assert _histories(env, ids) == {pk: [before[pk], after[pk]] for pk in ids}, (
            "genau eine neue Version je Figur -- weder der vorlaeufige Leiterblock noch der "
            "gesperrte Gastblock duerfen in der Historie auftauchen"
        )
        rec2 = save_correction.load_record(env.run_dir, guest_key) or {}
        assert rec2.get("attempts_used") == 1, "kein zusaetzlicher Korrekturversuch wurde verbraucht"
        assert rec2.get("best_candidate_block") != poisoned[GUEST]
        assert rec2.get("adopted_block") != poisoned[GUEST]
        assert store.Table.load(env.run_dir, table.table_id).status == "closed"
        assert all(lobby.is_locked(cid) is None for cid in ids.values())
    finally:
        work.cleanup()


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"OK   {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
        except Exception:
            failed += 1
            print(f"ERROR {t.__name__}:")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} Tests bestanden.")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
