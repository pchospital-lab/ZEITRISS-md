#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_missionsabschluss_levelup_vorrang_2026_12_24.py —
ZEITRISS #3330 Missionsabschluss.

Regressionsschutz fuer zwei zusammenhaengende Aenderungen:

1. `domain.zeitriss.policy.is_saveguard_rejection` erkennt zusaetzlich die
   kanonische Level-Up-Zeile (`meta/masterprompt_v6.md` §"Reihenfolge-
   Pflicht (Save-nach-Level-Up)": ein `!save` VOR der Stufenwahl ist
   unvollstaendig und muss angehalten werden).
2. `core.runtime.SectionRuntime.finalize` haelt bei einer erkannten
   Protokoll-Verweigerung IN DIESER Antwort VOR jedem Abschlussmarker/
   Save-Block derselben Antwort (Vorrang-Gate direkt nach dem Erstharvest).

Deckt ab:
  (a) ein frueher `!save` mit der Level-Up-Kodex-Zeile haelt den Abschnitt
      offen -- kein Abschluss, kein Korrekturverbrauch, keine neue Version.
  (b) Widerspruchsfall: dieselbe Antwort traegt die Verweigerung UND einen
      angehaengten Save-Export + Abschlussmarker -- die Verweigerung
      gewinnt, der alte Stand bleibt unveraendert, der Abschnitt schliesst
      nicht.
  (c) nach der echten Stufenwahl schliesst ein regulaeres `!save` normal
      ab -- genau eine neue Version je Figur, korrekter Vorgaenger.

Reiner Testcode, echte Implementierungen von `app_service.run_play_session`,
`core.store`, `core.save_correction` -- nur Testfiguren, geskriptete
Eingaben und eine simulierte SL (kein Modellaufruf, kein Netz)."""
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
from mmo_sim.domain.zeitriss import policy, saves, save_validation  # noqa: E402
from mmo_sim.domain.zeitriss.save_correction import group_repair_key  # noqa: E402

LEVEL_UP_PENDING = policy.LEVEL_UP_PENDING_MESSAGE
LEADER, GUEST = "leader_pk", "guest_pk"


def _build_before_after(ids: dict[str, str]) -> tuple[dict[str, dict], dict[str, dict]]:
    """Baut je Chrononaut einen Vorzustand (`before`, lvl 1) und den nach
    der Stufenwahl faelligen Endzustand (`after`, lvl 2, eigenes Delta je
    Figur, korrekter `parent_save_id`)."""
    before, after = {}, {}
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
        for block in (first, last):
            report = save_validation.validate_structure(block)
            assert report.valid, f"Testfigur ungueltig: {report}"
            assert not save_validation.validate_binding(block, cid)
        before[pk], after[pk] = first, last
    return before, after


def _setup_table(name: str):
    """Baut Lobby+Tisch mit zwei Personas, verteilt die Vorstaende und
    gibt `(env, lobby, table, ps, ids, before, after)` zurueck."""
    work = tempfile.TemporaryDirectory(prefix="zr3330-test-")
    env = make_env(Path(work.name))
    lobby, table, ps = build_two_member_table(env, table_id="test-" + name)
    write_test_profile(env.run_dir)
    ids = dict(table.chrononaut_ids)
    before, after = _build_before_after(ids)
    for pk in ids:
        store.publish_current_save(env.run_dir, pk, before[pk], ps, env.states_dir)
    return work, env, lobby, table, ps, ids, before, after


def _current(env, ps, ids):
    return {pk: store.load_current_save(env.run_dir, pk, ps, states_dir=env.states_dir) for pk in ids}


def _histories(env, ids):
    out = {}
    for pk in ids:
        paths = sorted((env.run_dir / "current_saves" / (pk + "__versions")).glob("*.json"))
        out[pk] = [json.loads(p.read_bytes()) for p in paths]
    return out


def _rounds(ps, env, ids):
    return [ps.load_state(pk, states_dir=env.states_dir)["rounds_played"] for pk in ids]


def _repairs(env, table, sid, ids):
    out = []
    for cid in ids.values():
        rec = save_correction.load_record(env.run_dir, group_repair_key(table.table_id, sid, cid))
        out.append(rec.get("attempts_used", 0) if rec else 0)
    return out


class _ScriptedGm:
    """Liefert fuer jede erwartete Leader-Eingabe eine vorgegebene Antwort,
    der Reihe nach, GENAU wie `probe_abschluss.run_case`."""

    def __init__(self, dialogue: list[tuple[str, str]]):
        self._dialogue = list(dialogue)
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
        return dict(content=answer, usage={}, sources=[], latency_s=0.0, chat_id="synthetic")


def _driver(values: list[str]) -> ScriptedDriver:
    return ScriptedDriver([ParticipantDecision(text=t, origin_source="fake:scripted") for t in values])


def test_a_early_save_with_level_up_pending_holds_section_open():
    """(a) Ein fruehes `!save`, auf das die SL mit der Level-Up-Kodex-
    Zeile antwortet, haelt den Abschnitt offen: kein Abschluss, kein
    Korrekturverbrauch, keine neue Version, der Tisch bleibt gelockt."""
    work, env, lobby, table, ps, ids, before, after = _setup_table("offen")
    try:
        sid = table.table_id + "-section"
        start, join = "Wir melden uns nach der Mission zurueck.", "Ich bin dabei."
        dialogue = [
            (start, "Willkommen."),
            (join, "Der Debrief laeuft. Was waehlt ihr?"),
            ("!save", LEVEL_UP_PENDING),
        ]
        gm = _ScriptedGm(dialogue)
        ctl_drivers = {LEADER: _driver([start, "!save"]), GUEST: _driver([join])}
        from mmo_sim.core.controller import TableController
        ctl = TableController(leader_key=LEADER, drivers=ctl_drivers)
        ctx = {pk: {"user": "synthetic"} for pk in ids}
        # `max_turns=len(dialogue)` (nicht +1, anders als probe_abschluss.
        # run_case): stoppt GENAU nach der Verweigerung, keine weitere Runde
        # noetig, um die Haltewirkung allein zu beobachten.
        out = app_service.run_play_session(
            lobby, table, gm, ctl, sid, ctx, env.states_dir, "2026-12-24", "2026-12-24T00:00:00",
            policy.COMPLETION_MARKER, policy.ZeitrissHarvestValidator(), ps, saves.harvest_from_debrief,
            max_turns=len(dialogue),
            completion_fallback=policy.build_save_command_completion_fallback(table, saves.harvest_from_debrief),
            harvest_conflict_detector=policy.build_harvest_conflict_detector(),
            explicit_completion_attempt=policy.is_save_command,
            save_guard_rejection_detector=policy.is_saveguard_rejection,
        )
        assert gm.calls == gm.progress == len(dialogue), (gm.calls, gm.progress)
        assert not out.completion.success, "ein fruehes !save vor der Stufenwahl darf nicht abschliessen"
        assert out.completion.written is False
        assert not store.Table.load(env.run_dir, table.table_id).status == "closed"
        assert _current(env, ps, ids) == before, "kein Save darf vor der Stufenwahl veroeffentlicht werden"
        assert _histories(env, ids) == {pk: [before[pk]] for pk in ids}, "keine neue Version erwartet"
        assert _rounds(ps, env, ids) == [0, 0]
        assert _repairs(env, table, sid, ids) == [0, 0], "keine Korrekturversuche verbraucht"
        assert all(lobby.is_locked(cid) == table.table_id for cid in ids.values())
    finally:
        work.cleanup()


def test_b_contradiction_rejection_wins_over_appended_marker_and_export():
    """(b) Traegt DIESELBE Antwort die Level-Up-Verweigerung UND einen
    angehaengten Save-Export + Abschlussmarker, gewinnt die Verweigerung --
    kein Abschluss, der alte Stand bleibt unveraendert intakt."""
    work, env, lobby, table, ps, ids, before, after = _setup_table("widerspruch")
    try:
        sid = table.table_id + "-section"
        start, join = "Wir melden uns nach der Mission zurueck.", "Ich bin dabei."
        export = "\n".join(
            "```json\n" + json.dumps(block, ensure_ascii=False) + "\n```" for block in after.values()
        )
        contradictory_answer = LEVEL_UP_PENDING + "\n" + export + "\n" + policy.COMPLETION_MARKER
        dialogue = [
            (start, "Willkommen."),
            (join, "Der Debrief laeuft. Was waehlt ihr?"),
            ("!save", contradictory_answer),
        ]
        gm = _ScriptedGm(dialogue)
        ctl_drivers = {LEADER: _driver([start, "!save"]), GUEST: _driver([join])}
        from mmo_sim.core.controller import TableController
        ctl = TableController(leader_key=LEADER, drivers=ctl_drivers)
        ctx = {pk: {"user": "synthetic"} for pk in ids}
        out = app_service.run_play_session(
            lobby, table, gm, ctl, sid, ctx, env.states_dir, "2026-12-24", "2026-12-24T00:00:00",
            policy.COMPLETION_MARKER, policy.ZeitrissHarvestValidator(), ps, saves.harvest_from_debrief,
            max_turns=3,
            completion_fallback=policy.build_save_command_completion_fallback(table, saves.harvest_from_debrief),
            harvest_conflict_detector=policy.build_harvest_conflict_detector(),
            explicit_completion_attempt=policy.is_save_command,
            save_guard_rejection_detector=policy.is_saveguard_rejection,
        )
        assert gm.calls == gm.progress == 3, (gm.calls, gm.progress)
        assert not out.completion.success, "ein angehaengter Marker/Export darf die Verweigerung nicht uebergehen"
        assert not store.Table.load(env.run_dir, table.table_id).status == "closed"
        assert _current(env, ps, ids) == before, "der alte Stand muss unveraendert bleiben"
        assert _histories(env, ids) == {pk: [before[pk]] for pk in ids}
        assert _rounds(ps, env, ids) == [0, 0]
        assert _repairs(env, table, sid, ids) == [0, 0]
        assert all(lobby.is_locked(cid) == table.table_id for cid in ids.values())
        assert store.open_completion_order_for_table(env.run_dir, table.table_id) is None, (
            "kein Plan darf aus dem widerspruechlichen Export gepinnt werden"
        )
    finally:
        work.cleanup()


def test_c_after_real_choice_normal_save_completes_with_correct_predecessor():
    """(c) Nach der echten Stufenwahl schliesst ein reguläres `!save`
    normal ab: genau eine neue Version je Figur, exakter Inhalt, korrekter
    `parent_save_id`, Abschnitt geschlossen, Tisch entsperrt."""
    work, env, lobby, table, ps, ids, before, after = _setup_table("entscheidung")
    try:
        sid = table.table_id + "-section"
        start, join = "Wir melden uns nach der Mission zurueck.", "Ich bin dabei."
        decision = "Ida nimmt Geschick, fuer Jan bitte das Talent Arzt der Zeiten."
        summary = "Ida +1 GES, Jan erhaelt Arzt der Zeiten. Passt das fuer euch?"
        export = "\n".join(
            "```json\n" + json.dumps(block, ensure_ascii=False) + "\n```" for block in after.values()
        )
        dialogue = [
            (start, "Willkommen."),
            (join, "Der Debrief laeuft. Was waehlt ihr?"),
            (decision, summary),
            ("!save", export),
        ]
        gm = _ScriptedGm(dialogue)
        # Zusaetzliche Fuellantworten (wie `probe_abschluss.run_case`): die
        # Pflicht-Reflexion nach Abschluss pollt noch eine Notiz je Person ab.
        ctl_drivers = {
            LEADER: _driver([start, decision, "!save", "Notiz Leitung"]),
            GUEST: _driver([join, "Jan moechte Arzt der Zeiten.", "Passt fuer mich.", "Notiz Gast"]),
        }
        from mmo_sim.core.controller import TableController
        ctl = TableController(leader_key=LEADER, drivers=ctl_drivers)
        ctx = {pk: {"user": "synthetic"} for pk in ids}
        out = app_service.run_play_session(
            lobby, table, gm, ctl, sid, ctx, env.states_dir, "2026-12-24", "2026-12-24T00:00:00",
            policy.COMPLETION_MARKER, policy.ZeitrissHarvestValidator(), ps, saves.harvest_from_debrief,
            max_turns=len(dialogue) + 1,
            completion_fallback=policy.build_save_command_completion_fallback(table, saves.harvest_from_debrief),
            harvest_conflict_detector=policy.build_harvest_conflict_detector(),
            explicit_completion_attempt=policy.is_save_command,
            save_guard_rejection_detector=policy.is_saveguard_rejection,
        )
        assert gm.calls == gm.progress == len(dialogue), (gm.calls, gm.progress)
        assert out.completion.success, out.completion.reason
        final = _current(env, ps, ids)
        assert final == after, "Endstand muss exakt dem erwarteten Delta entsprechen"
        for pk, cid in ids.items():
            assert final[pk]["parent_save_id"] == before[pk]["save_id"], (
                f"{pk}: Vorgaenger muss der jeweils eigene Vorzustand sein"
            )
        assert _histories(env, ids) == {pk: [before[pk], after[pk]] for pk in ids}, "genau eine neue Version je Figur"
        assert _rounds(ps, env, ids) == [1, 1]
        assert _repairs(env, table, sid, ids) == [0, 0]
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
