#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr3330_fremder_vorgaenger_vorgaengerpruefung_2026_12_24.py
— ZEITRISS #3330 Vorgaenger-Fix.

Deckt die NEUE `parent_save_id`-Vorgaengerpruefung ab (00_AUFTRAG.md,
01_PRUEFUNG.md), die in den schlanken A+B-Stand eingezogen wurde:
`domain.zeitriss.save_validation.validate_parent_lineage` +
`domain.zeitriss.policy.ZeitrissHarvestValidator.validate_lineage`,
verdrahtet als optionales (duck-typed) Ablehnungs-Gate an DREI Stellen:

  (a) `core.runtime.SectionRuntime.finalize` (direkter Pfad) UND der
      Auto-Recovery-Kurzschluss (`run_full_section`, parallel zum
      bestehenden `save_guard_rejection_detector`-Muster) -- ein
      technisch vollstaendiger Block mit ausdruecklich FREMDEM
      `parent_save_id` (zeigt auf die save_id EINES ANDEREN Mitglieds)
      haelt die GANZE Runde, BEVOR `store.complete_section` je erreicht
      wird, UND eine bereits abgelehnte Altantwort wird nach einem
      Reload NICHT erneut als wiederaufnehmbarer Abschluss verwendet.
  (b) `core.save_correction.pursue_group_save_correction`
      (Gastnachlieferung): ein nachgeforderter, sonst gueltiger, aber
      fremd-geparenteter Kandidat wird terminal `mark_hold` -- NIE
      bester Kandidat, NIE uebernommener Stand, kein Best Effort, keine
      automatische Folgeanforderung.
  (c) `core.store._validate_harvest`/`complete_section` (pending-valid/
      Publish-Gate): direkter Unit-Nachweis, dass der Store selbst einen
      fremd-geparenteten Block NIE pinnt/veroeffentlicht, unabhaengig von
      Runtime/Korrekturschleife (Verteidigung in der Tiefe).

Reiner Testcode -- echte Implementierungen von `app_service.run_play_
session`, `core.store`, `core.save_correction`,
`domain.zeitriss.save_validation`/`policy`; nur Testfiguren, geskriptete
Eingaben und eine simulierte SL (kein Modellaufruf, kein Netz).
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

LEADER, GUEST = "leader_pk", "guest_pk"
START, JOIN = "Wir melden uns nach der Mission zurück.", "Ich bin dabei."


def _wrap(*blocks: dict) -> str:
    return "\n".join("```json\n" + json.dumps(b, ensure_ascii=False) + "\n```" for b in blocks)


def _build_states(ids: dict[str, str]) -> tuple[dict, dict, dict]:
    """Baut je Chrononaut `before` (der eigene, bereits veroeffentlichte
    Vorzustand), `after` (ein eigener, KORREKT geparenteter Folgestand --
    `parent_save_id == before[pk]['save_id']`) und `foreign` (schema-/
    bindungsvalide wie `after`, aber mit `parent_save_id` auf die save_id
    des JEWEILS ANDEREN Mitglieds umgebogen -- der genaue Fall aus dem
    Auftrag: Jans technisch vollstaendiger Block verweist ausdruecklich
    auf Idas Vorgaenger)."""
    before, after = {}, {}
    for pk, cid in ids.items():
        first = full_v7_save(
            cid, name="Ida" if pk == LEADER else "Jan", save_id="alt-" + cid,
            wallet=100 if pk == LEADER else 200,
        )
        last = copy.deepcopy(first)
        last.update(save_id="neu-" + cid, parent_save_id=first["save_id"])
        last["characters"][0]["wallet"] += 10
        before[pk], after[pk] = first, last
    foreign = {pk: copy.deepcopy(after[pk]) for pk in ids}
    other = {LEADER: GUEST, GUEST: LEADER}
    for pk in ids:
        foreign[pk]["save_id"] = "fremd-" + ids[pk]
        foreign[pk]["parent_save_id"] = before[other[pk]]["save_id"]
    for pk, cid in ids.items():
        for block in (before[pk], after[pk], foreign[pk]):
            report = save_validation.validate_structure(block)
            assert report.valid, f"Testfigur ungueltig: {report}"
            assert not save_validation.validate_binding(block, cid), (
                "foreign traegt bewusst nur einen fremden parent_save_id, "
                "KEINEN fremden char_id -- char_id-Bindung bleibt gueltig, "
                "NUR die Vorgaengerpruefung darf das fangen"
            )
    return before, after, foreign


def _setup_table(name: str):
    work = tempfile.TemporaryDirectory(prefix="zr3330-vorgaenger-")
    env = make_env(Path(work.name))
    lobby, table, ps = build_two_member_table(env, table_id="test-" + name)
    write_test_profile(env.run_dir)
    ids = dict(table.chrononaut_ids)
    before, after, foreign = _build_states(ids)
    for pk in ids:
        store.publish_current_save(env.run_dir, pk, before[pk], ps, env.states_dir)
    return work, env, lobby, table, ps, ids, before, after, foreign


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
    Nachforderung)."""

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


def test_a_direct_submission_with_foreign_parent_holds_then_reload_accepts_fresh_save():
    """(a) Beide Bloecke treffen in EINER Antwort ein, Jans Block traegt
    ausdruecklich Idas `save_id` als `parent_save_id`. Erwartet: die GANZE
    Runde haelt (kein Teilerfolg fuer Ida), KEIN Korrekturdatensatz
    entsteht ueberhaupt (das Gate greift VOR `store.complete_section`).
    Danach: ein frisch von der Platte geladener zweiter Prozessaufruf darf
    die abgelehnte Altantwort NICHT erneut als wiederaufnehmbaren
    Abschluss verwenden (Auto-Recovery-Kurzschluss) -- ein frisches
    `!save` mit beiden eigenen, korrekt geparenteten Bloecken muss normal
    abschliessen."""
    work, env, lobby, table, ps, ids, before, after, foreign = _setup_table("direkt")
    try:
        sid = table.table_id + "-section"
        dialogue1 = [
            (START, "Willkommen."),
            (JOIN, "Im HQ bekommt ihr je zehn CU."),
            ("!save", _wrap(after[LEADER], foreign[GUEST]) + "\n" + policy.COMPLETION_MARKER),
        ]
        gm1 = _ScriptedGm(dialogue1)
        ctl1 = TableController(leader_key=LEADER, drivers={
            LEADER: _driver([START, "!save"]), GUEST: _driver([JOIN]),
        })
        out1 = _play(lobby, table, gm1, ctl1, sid, ids, ps, env.states_dir, len(dialogue1), "2026-12-24T00:00:00")
        assert gm1.calls == gm1.progress == len(dialogue1), (gm1.calls, gm1.progress)
        assert not out1.completion.success, "ein fremder Vorgaenger muss die GESAMTE Runde halten"
        assert not store.Table.load(env.run_dir, table.table_id).status == "closed"
        assert _current(env, ps, ids) == before, (
            "auch Idas eigener, sonst gueltiger Block darf NICHT veroeffentlicht werden "
            "(Auftrag: 'kein Teilerfolg bei einem Konflikt')"
        )
        assert _histories(env, ids) == {pk: [before[pk]] for pk in ids}
        assert all(lobby.is_locked(cid) == table.table_id for cid in ids.values())
        guest_key = group_repair_key(table.table_id, sid, ids[GUEST])
        leader_key = group_repair_key(table.table_id, sid, ids[LEADER])
        assert save_correction.load_record(env.run_dir, guest_key) is None, (
            "das Gate greift VOR core.save_correction -- fuer einen bereits "
            "VOLLSTAENDIG gebundenen, nur fremd-geparenteten Block darf kein "
            "Korrekturdatensatz je entstehen"
        )
        assert save_correction.load_record(env.run_dir, leader_key) is None

        table_reloaded = store.Table.load(env.run_dir, table.table_id)
        dialogue2 = [("!save", _wrap(after[LEADER], after[GUEST]))]
        gm2 = _ScriptedGm(dialogue2)
        ctl2 = TableController(leader_key=LEADER, drivers={
            LEADER: _driver(["!save", "Notiz Leitung"]), GUEST: _driver(["Notiz Gast"]),
        })
        out2 = _play(
            lobby, table_reloaded, gm2, ctl2, sid, ids, ps, env.states_dir,
            len(dialogue2) + 1, "2026-12-24T01:00:00",
        )
        assert gm2.calls == gm2.progress == len(dialogue2), (
            "Reload darf die abgelehnte Altantwort nicht als Abschluss wiederverwenden -- "
            f"die frische Eingabe muss die SL erreichen (calls={gm2.calls}, matched={gm2.progress})."
        )
        assert out2.completion.success, out2.completion.reason
        final = _current(env, ps, ids)
        assert final == after, "Endstand muss den eigenen, korrekt geparenteten Bloecken entsprechen"
        for pk, cid in ids.items():
            assert final[pk]["parent_save_id"] == before[pk]["save_id"]
        assert _histories(env, ids) == {pk: [before[pk], after[pk]] for pk in ids}
        assert store.Table.load(env.run_dir, table.table_id).status == "closed"
        assert all(lobby.is_locked(cid) is None for cid in ids.values())
    finally:
        work.cleanup()


def test_b_foreign_guest_resend_is_never_cached_or_adopted_then_fresh_values_complete():
    """(b) Ida liefert direkt einen fuer sich gueltigen Block; Jans Block
    fehlt zunaechst und wird technisch nachgefordert. Die Nachlieferung
    traegt einen formal gueltigen Block, der ausdruecklich Idas `save_id`
    als eigenen `parent_save_id` traegt -- dieser darf weder bester
    Kandidat noch uebernommener Stand werden, keine automatische
    Folgeanforderung, kein Wiederanlaufen; der verbrauchte Versuch bleibt
    gezaehlt. Die spaetere frische Antwort (beide eigenen Vorgaenger)
    schliesst normal ab."""
    work, env, lobby, table, ps, ids, before, after, foreign = _setup_table("nachlieferung")
    try:
        sid = table.table_id + "-section"
        dialogue = [
            (START, "Willkommen."),
            (JOIN, "Im HQ bekommt ihr je zehn CU."),
            ("!save", _wrap(after[LEADER])),
        ]
        gm1 = _ScriptedGm(dialogue, repair=_wrap(foreign[GUEST]))
        ctl1 = TableController(leader_key=LEADER, drivers={
            LEADER: _driver([START, "!save", "Notiz Leitung"]),
            GUEST: _driver([JOIN, "Notiz Gast"]),
        })
        out1 = _play(lobby, table, gm1, ctl1, sid, ids, ps, env.states_dir, 4, "2026-12-24T00:00:00")
        assert gm1.calls == 4 and gm1.progress == len(dialogue), (gm1.calls, gm1.progress)
        assert not out1.completion.success, "ein fremd-geparenteter Gastblock darf nicht abschliessen"
        assert not store.Table.load(env.run_dir, table.table_id).status == "closed"
        assert _current(env, ps, ids) == before, "kein Save vor vollstaendigem, gueltigem Gruppenabschluss"

        guest_key = group_repair_key(table.table_id, sid, ids[GUEST])
        rec = save_correction.load_record(env.run_dir, guest_key) or {}
        assert rec.get("attempts_used") == 1, "der verbrauchte Versuch bleibt belegt"
        assert rec.get("state") == save_correction.STATE_HOLD
        assert rec.get("best_candidate_block") is None, (
            "der fremd-geparentete Block darf NIE bester Kandidat werden"
        )
        assert rec.get("adopted_block") is None, (
            "der fremd-geparentete Block darf NIE uebernommener Stand werden"
        )
        assert save_correction.has_open_group_round(env.run_dir, table.table_id, sid) is False
        assert save_correction.has_unfinished_group_round(env.run_dir, table.table_id, sid) is False
        assert save_correction.has_resumable_group_hold(
            env.run_dir, table.table_id, sid,
            member_repair_keys=save_correction.group_member_repair_keys(table, sid),
        ) is False, "keine automatische Folgeanforderung/kein Best Effort aus dieser Sperre"
        assert all(lobby.is_locked(cid) == table.table_id for cid in ids.values()), "der Tisch bleibt spielbar"

        table_reloaded = store.Table.load(env.run_dir, table.table_id)
        dialogue2 = [("!save", _wrap(after[LEADER], after[GUEST]))]
        gm2 = _ScriptedGm(dialogue2)
        ctl2 = TableController(leader_key=LEADER, drivers={
            LEADER: _driver(["!save", "Notiz Leitung"]), GUEST: _driver(["Notiz Gast"]),
        })
        out2 = _play(
            lobby, table_reloaded, gm2, ctl2, sid, ids, ps, env.states_dir,
            len(dialogue2) + 1, "2026-12-24T01:00:00",
        )
        assert gm2.calls == gm2.progress == len(dialogue2), (gm2.calls, gm2.progress)
        assert out2.completion.success, out2.completion.reason
        final = _current(env, ps, ids)
        assert final == after, "Endstand muss den echten eigenen Werten entsprechen"
        assert final[GUEST] != foreign[GUEST]
        for pk, cid in ids.items():
            assert final[pk]["parent_save_id"] == before[pk]["save_id"]
        assert _histories(env, ids) == {pk: [before[pk], after[pk]] for pk in ids}, (
            "genau eine neue Version je Figur -- der fremd-geparentete Gastblock darf NIE "
            "in der Historie auftauchen"
        )
        rec2 = save_correction.load_record(env.run_dir, guest_key) or {}
        assert rec2.get("attempts_used") == 1, "kein zusaetzlicher Korrekturversuch wurde verbraucht"
        assert rec2.get("best_candidate_block") is None
        assert rec2.get("adopted_block") is None
        assert store.Table.load(env.run_dir, table.table_id).status == "closed"
        assert all(lobby.is_locked(cid) is None for cid in ids.values())
    finally:
        work.cleanup()


def test_c_domain_validate_parent_lineage_pure_function_matrix():
    """(c-Vorstufe) Reine Vergleichslogik ohne Seiteneffekt:
    `validate_parent_lineage` und `ZeitrissHarvestValidator.validate_
    lineage` -- die vier Faelle aus dem Auftrag (null, kein bekannter
    eigener Vorgaenger, passender Vorgaenger, fremder Vorgaenger)."""
    validator = policy.ZeitrissHarvestValidator()
    block_no_parent = {"parent_save_id": None}
    block_with_parent = {"parent_save_id": "save-A"}

    # parent_save_id fehlt/None -> kein Fehler, unabhaengig vom eigenen Stand.
    assert save_validation.validate_parent_lineage(block_no_parent, None) == []
    assert save_validation.validate_parent_lineage(block_no_parent, "save-A") == []
    assert validator.validate_lineage(block_no_parent, None) is True
    assert validator.validate_lineage(block_no_parent, {"save_id": "save-A"}) is True

    # kein bekannter eigener Vorgaenger (own ist None) -> kein Fehler, auch
    # wenn parent_save_id gesetzt ist (z.B. allererste Veroeffentlichung).
    assert save_validation.validate_parent_lineage(block_with_parent, None) == []
    assert validator.validate_lineage(block_with_parent, None) is True

    # parent_save_id == eigener aktueller Stand -> kein Fehler.
    assert save_validation.validate_parent_lineage(block_with_parent, "save-A") == []
    assert validator.validate_lineage(block_with_parent, {"save_id": "save-A"}) is True

    # parent_save_id weicht vom bekannten eigenen Vorgaenger ab -> Fehler.
    errors = save_validation.validate_parent_lineage(block_with_parent, "save-B")
    assert len(errors) == 1 and errors[0].code == "foreign_parent_save_id"
    assert validator.validate_lineage(block_with_parent, {"save_id": "save-B"}) is False

    # NullHarvestValidator (A27, neutraler Dummy-Bausatz) traegt die
    # optionale Methode bewusst NICHT -- muss unveraendert wirkungslos
    # bleiben (duck-typed, kein AttributeError bei getattr(..., default=None)).
    null_validator = policy.NullHarvestValidator()
    assert getattr(null_validator, "validate_lineage", None) is None


def test_d_store_publish_gate_never_pins_or_publishes_foreign_parent_block():
    """(c) Verteidigung in der Tiefe: direkter Unit-Nachweis auf
    `core.store.complete_section`/`_validate_harvest`, UNABHAENGIG von
    `core.runtime`/`core.save_correction` -- ein hand-konstruierter
    `harvested`-Eintrag mit fremdem `parent_save_id` wird vom Store selbst
    als `missing` behandelt (kein Plan, keine Veroeffentlichung), auch bei
    wiederholtem Aufruf (kein stiller Zweitversuch, der es doch durchlaesst).
    Ein anschliessender Aufruf mit dem eigenen, korrekt geparenteten Block
    schliesst normal ab."""
    work = tempfile.TemporaryDirectory(prefix="zr3330-vorgaenger-store-")
    try:
        env = make_env(Path(work.name))
        lobby, table, ps = build_two_member_table(env, table_id="test-store-gate")
        ids = dict(table.chrononaut_ids)
        before, after, foreign = _build_states(ids)
        for pk in ids:
            store.publish_current_save(env.run_dir, pk, before[pk], ps, env.states_dir)
        sid = table.table_id + "-direct-section"
        validator = policy.ZeitrissHarvestValidator()

        harvested_bad = {LEADER: after[LEADER], GUEST: foreign[GUEST]}
        result1 = store.complete_section(
            lobby, table, sid, dict(harvested_bad), env.states_dir, "2026-12-24", validator, ps,
        )
        assert result1.success is False
        assert GUEST in result1.missing, "ein fremd-geparenteter Block muss als missing gelten"
        assert store.open_completion_order_for_table(env.run_dir, table.table_id) is None, (
            "kein Plan darf aus einem fremd-geparenteten Block gepinnt werden"
        )
        assert _current(env, ps, ids) == before

        result2 = store.complete_section(
            lobby, table, sid, dict(harvested_bad), env.states_dir, "2026-12-24", validator, ps,
        )
        assert result2.success is False and GUEST in result2.missing, (
            "ein wiederholter Aufruf mit demselben fremd-geparenteten Block darf nicht doch gelingen"
        )
        assert store.open_completion_order_for_table(env.run_dir, table.table_id) is None
        assert _current(env, ps, ids) == before

        harvested_good = {LEADER: after[LEADER], GUEST: after[GUEST]}
        result3 = store.complete_section(
            lobby, table, sid, dict(harvested_good), env.states_dir, "2026-12-24", validator, ps,
        )
        assert result3.success is True, result3.reason
        assert _current(env, ps, ids) == after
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
