#!/usr/bin/env python3
"""
tests/mmo_sim/test_group_section_path_rework_r7_20261219.py -- REWORK r7
(Nachzug-Pruefung PR #3329, Review 01_REVIEW.md 19.12.2026, Linus-r5-Runde):
verankert die sechs bestaetigten Restbefunde aus dieser Runde als echte
Repo-native `unittest`-Faelle -- vorher existierten die schaerfsten
Szenarien NUR extern (nicht Teil des Repos, keine CI-Regressionsabsicherung).

(1) `float_no_guard` (`store._resume_and_harvest`s Wiedereinstiegszweig,
expected_prev_ref-Vergleich): Pythons `==` sieht `{"seq": 2}` und
`{"seq": 2.0}` als gleich -- eine durch Float-Drift auf `2.0` gesetzte,
bereits veroeffentlichte Vorgaengerreferenz liess den Vergleich faelschlich
"keine Abweichung" melden und fiel in den FRISCHEN Schreibzweig (erneute
Veroeffentlichung/Reflexion einer bereits existierenden Generation).

(2)/(3) `late_member`/`late_member_and_ref` (`store.finalize_section_
after_reflection`s zweiter Vertragscheck): fehlt ein Planeintrag (`plan_
entry=None`) bzw. zusaetzlich die veroeffentlichte Referenz (`published_
ref=None`), uebersprang `_completion_guard_is_consistent` die optionale
Bindungspruefung faelschlich -- der eigene Guard-Hash genuegte fuer die
Freigabe, obwohl der Planbeleg fuer dieses Mitglied fehlte.

(4) `late_version` (`finalize_section_after_reflection`s `missing_guards`-
Pruefung): ein spaet veraenderter Versionsinhalt machte den Guard
inkonsistent -> im Produktpfad (`persona_state_store` mitgegeben) lief
bislang ein ungefangener `ValueError` durch, statt eines verstaendlichen
HOLD.

(5) `twins_save` (`core.runtime._candidate_hq_hold_reason`): ein
widerspruechlicher Doppelbestand im Pending-Valid-Cache liess `store.
_load_pending_valid_block`s `AmbiguousLegacyStateError` an dieser
vorgezogenen Lesestelle ungefangen durch.

(6) `write` (`store.complete_section`s `missing`-Schreibschleife): dieselbe
Doppelbestands-Ausnahme beim SCHREIBEN (`_store_pending_valid_block`) war
an dieser Stelle ebenfalls ungefangen.

Zusaetzlich verankert: die fuenf GRUENEN Kontrollfaelle (`after_publish_
before_guard`, `gap_missing_guard`, `late_control`, `digest`, `legacy`)
duerfen durch keinen der sechs Fixes beeintraechtigt werden.

Pure `unittest.TestCase`, reale Produktionsfunktionen (`core.app_service.
run_play_session`/`core.store`), Offline-Doubles (kein Modellaufruf).
Importiert die bestehenden Testhelfer aus `test_group_section_path_
enametoolong_fix_20261218.py` (`_build_case_five_member_table`/`_case_
saves`/`_GroupGm`/`_ScriptedDriver`) ueber `unittest.mock.patch.multiple`
auf deren Modulkonstanten (`CASE_TABLE_ID` usw.) -- JEDE Identitaet in
DIESER Datei ist eine frische, rein synthetische Platzhalterkette (Buch-
staben-Wiederholung wie `"K"*98`, kurze `ldr-zr7`/`gstA-zr7`-Aliasse),
KEINE echte ID/kein echter Name/Save/Pfad und KEINE Wiederverwendung der
realen `CASE_*`-Werte jener Datei. Laengengleiche Buchstabenketten sind
reine Grenzfall-Platzhalter (wie `"Q"*210` in r5) -- hier bewusst so
dimensioniert, dass der Pending-Valid-Cache-Dateiname (`table_id__
section_id__char_id.json`) die 200-Byte-Schreibschwelle (`core._pathnames.
bounded_filename`) ueberschreitet und dadurch der fuer `digest`/`legacy`/
`twins_save`/`write` noetige Doppelpfad (bounded- UND legacy-natuerlicher
Name) ueberhaupt erst entstehen kann."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import mmo_sim.core.app_service as app_service  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
import mmo_sim.domain.zeitriss.policy as pol  # noqa: E402
from mmo_sim.adapters.base import ParticipantDecision  # noqa: E402
from mmo_sim.core.controller import TableController  # noqa: E402

import test_group_section_path_enametoolong_fix_20261218 as fixtures  # noqa: E402

D = ParticipantDecision


# ─────────────────────── Bereich 1: Abschluss aller fuenf ───────────────────


def _patched_five_member_table(table_id: str, section_id: str, leader: str, members: list, chrono_ids: dict):
    """Baut einen frischen Fuenfertisch mit den uebergebenen rein
    synthetischen Identitaeten -- patcht NUR waehrend des Baus die
    Modulkonstanten der importierten Fixturedatei, kein dauerhafter
    Seiteneffekt auf jenes Modul."""
    with patch.multiple(
        fixtures, CASE_TABLE_ID=table_id, CASE_SECTION_ID=section_id, CASE_LEADER_PK=leader,
        CASE_MEMBERS=members, CASE_CHRONO_IDS=chrono_ids,
    ):
        lobby, table, run_dir, states_dir, ps_store = fixtures._build_case_five_member_table()
        saves = fixtures._case_saves()
    return lobby, table, run_dir, states_dir, ps_store, saves


def _run_scenario(case: str) -> dict:
    """Portiert dieselbe Pruefsemantik wie die (externe) Probe fuer die
    sieben Bereich-1-Faelle auf echte, repo-native Produktionsaufrufe --
    rein synthetische, kurze Platzhalter-Identitaeten (kein Laengen-
    Grenzfall noetig, die hier gepruefte Logik haengt nicht an der
    Pfadlaenge)."""
    members = ["ldr-zr7", "gstA-zr7", "gstB-zr7", "gstC-zr7", "gstD-zr7"]
    leader = members[0]
    chrono_ids = {m: f"CHR-ZR7-{i}" for i, m in enumerate(members)}
    table_id = f"t-zr7-{case}"
    sid = table_id + "-sec"

    lobby, table, run_dir, states_dir, ps_store, saves = _patched_five_member_table(
        table_id, sid, leader, members, chrono_ids,
    )
    # `table.members`-Reihenfolge ist NICHT garantiert identisch zur
    # Eingabeliste (`create_table_from_offer_log` haengt den Leader ans
    # Ende, Gaeste bleiben in Beitrittsreihenfolge) -- das Zielmitglied
    # (zweite Position in der TATSAECHLICHEN Tischordnung, wie in der
    # externen Probe) wird deshalb erst NACH dem Tischbau bestimmt, damit
    # bei Interruption bereits GENAU ein vorheriges Mitglied vollstaendig
    # geschrieben ist (deckt den Wiedereinstieg "nach Veroeffentlichung,
    # vor dem zweiten Guard" ab).
    pk = table.members[1]
    cid = table.chrononaut_ids[pk]
    for k, b in saves.items():
        store.publish_current_save(run_dir, k, dict(b, save_id="previous-" + b["save_id"]), ps_store, states_dir)
    initial_ref = ps_store.load_state(pk, states_dir=states_dir)["current_save_version"]
    assert initial_ref["seq"] == 1
    if case.startswith("gap"):
        d = run_dir / "current_saves" / (pk + "__versions")
        (d / "0003.json").write_bytes((d / "0001.json").read_bytes())

    blocks = "\n".join("```json\n" + json.dumps(saves[k]) + "\n```" for k in table.members)
    gm = fixtures._GroupGm(["OK."] * 5 + ["Abschnitt beendet.\n" + blocks + "\n" + fixtures.COMPLETION_MARKER])
    first_drivers = {
        k: fixtures._ScriptedDriver(
            [D(text="Anker." if k == table.leader else "Turn.", save_payload=saves[k], origin_source="fake")]
            + ([D(text="Debrief.", origin_source="fake")] if k == table.leader else [])
            + [D(text="OK.", origin_source="fake")]
        )
        for k in table.members
    }

    def call(drivers):
        return app_service.run_play_session(
            lobby, table, gm, TableController(leader_key=table.leader, drivers=drivers), sid,
            {k: {"user": "ctx-" + k} for k in table.members}, states_dir, "2026-12-19", "2026-12-19T12:00:00",
            fixtures.COMPLETION_MARKER, fixtures.ZeitrissHarvestValidator(), ps_store,
            fixtures.zeitriss_saves.harvest_from_debrief, event_log=fixtures.EventLog(run_dir),
        )

    guard = store._completion_guard_path(run_dir, cid, sid)
    seq = 4 if case.startswith("gap") else 2
    version = Path("current_saves") / (pk + "__versions") / f"{seq:04d}.json"
    direct = Path("current_saves") / (pk + ".json")
    plan = store._completion_plan_path(run_dir, sid)
    late = case.startswith("late_")

    def published_now():
        return sum(
            ps_store.load_state(k, states_dir=states_dir).get("current_save_version", {}).get("seq", 1) != 1
            for k in table.members
        )

    def guards_now():
        return sum(
            store._completion_guard_path_for_read(run_dir, i, sid).exists()
            for i in table.chrononaut_ids.values()
        )

    if late:
        drivers = first_drivers
        prior_events = 0
        info = dict(case=case, phase="finalize")
    else:
        class _Interruption(BaseException):
            pass

        def _before_guard(frame, event, arg):
            if event == "call" and frame.f_code.co_name == "write_text" and frame.f_locals.get("self") == guard:
                raise _Interruption

        sys.setprofile(_before_guard)
        try:
            call(first_drivers)
        except _Interruption:
            pass
        else:
            raise AssertionError("Testaufbau: Abbruch vor dem zweiten Guard nicht erreicht.")
        finally:
            sys.setprofile(None)
        assert len(gm.calls) == 6 and not store.has_final_record(run_dir, table.table_id)
        prior_events = len(fixtures.EventLog(run_dir).read_all())
        plan_data = json.loads(plan.read_bytes())
        assert not guard.exists()
        assert plan_data["members"][pk]["expected_prev_ref"] == initial_ref
        assert (
            plan_data["members"][pk]["save"]
            == json.loads((run_dir / version).read_bytes())
            == json.loads((run_dir / direct).read_bytes())
        )
        state = ps_store.load_state(pk, states_dir=states_dir)
        assert state["current_save_version"]["seq"] == seq
        if case == "float_no_guard":
            # Der eigentliche Fehlerspritzer: dieselbe Generation, aber als
            # JSON-Float statt -Integer -- Pythons `==` haelt das fuer
            # identisch mit dem erwarteten Integer-Vorgaenger.
            state["current_save_version"]["seq"] = 2.0
            ps_store.save_state(pk, state, states_dir=states_dir)
        assert (published_now(), guards_now()) == (2, 1)
        info = dict(case=case, phase="reentry")
        lobby = store.Lobby(run_dir, table_size_policy=fixtures.ZeitrissTableSizePolicy())
        table = store.Table.load(run_dir, table.table_id)
        assert len(table.sl_log) == 6 and table.status == "active"
        assert all(lobby.is_locked(c) for c in table.chrononaut_ids.values())
        gm = fixtures._GroupGm([])
        drivers = {k: fixtures._ScriptedDriver([D(text="Reflexion", origin_source="fake")]) for k in table.members}

    def protected():
        return {
            p: p.read_bytes()
            for folder in (run_dir / "completion", run_dir / "current_saves", states_dir)
            for p in folder.rglob("*") if p.is_file()
        }

    before = protected() if not late else {}
    injected = []

    def _before_final(frame, event, arg):
        if event != "call" or frame.f_code.co_name != "finalize_section_after_reflection":
            return
        assert not injected and guards_now() == 5 and published_now() == 5
        assert all(lobby.is_locked(c) for c in table.chrononaut_ids.values())
        plan_data = json.loads(plan.read_bytes())
        assert set(plan_data["members"]) == set(table.members)
        assert all(
            store.load_current_save_or_raise(run_dir, k, ps_store, states_dir=states_dir) == saves[k]
            for k in table.members
        )
        if case in ("late_member", "late_member_and_ref"):
            # Ein Planeintrag fehlt jetzt KOMPLETT fuer `pk` -- der echte
            # Review-Befund, kein konstruierter Edge-Case.
            del plan_data["members"][pk]
            plan.write_text(json.dumps(plan_data))
            if case == "late_member_and_ref":
                state = ps_store.load_state(pk, states_dir=states_dir)
                del state["current_save_version"]
                ps_store.save_state(pk, state, states_dir=states_dir)
        elif case == "late_version":
            (run_dir / version).write_bytes((run_dir / version).with_name("0001.json").read_bytes())
        injected.append(protected())

    if late:
        sys.setprofile(_before_final)
    try:
        comp = call(drivers).completion
        info.update(success=comp.success, reported=len(comp.members_completed), reason_text=comp.reason)
    except Exception as exc:  # pragma: no cover -- soll in keinem Fall auftreten
        info.update(exception=type(exc).__name__)
    finally:
        sys.setprofile(None)
    if late:
        assert len(injected) == 1

    n = 0
    strict_errors = []
    for k in table.members:
        try:
            loaded = store.load_current_save_or_raise(run_dir, k, ps_store, states_dir=states_dir)
            if loaded == saves[k]:
                n += 1
        except Exception as exc:
            strict_errors.append(type(exc).__name__)

    return dict(
        info,
        published_after=published_now(), guards_after=guards_now(),
        gm_extra=len(gm.calls) - (6 if late else 0),
        locked=sum(bool(lobby.is_locked(c)) for c in table.chrononaut_ids.values()),
        status=store.Table.load(run_dir, table.table_id).status,
        final=store.has_final_record(run_dir, table.table_id),
        guard_added=guard.exists(),
        events=[e["event_type"] for e in fixtures.EventLog(run_dir).read_all()[prior_events:]],
        matching=n, strict_errors=strict_errors,
        protected_unchanged=(before == protected()) if case == "float_no_guard" else None,
        protected_after_injection=(injected[0] == protected()) if (late and case != "late_control") else None,
    )


class TestBereich1AllFiveMembersClosure(unittest.TestCase):
    """Die sieben Bereich-1-Faelle (01_REVIEW.md "Abschluss aller fuenf
    Spieler") -- drei rot-vor-Fix/gruen-nach-Fix-Regressionen plus zwei
    bereits vorher korrekte Kontrollfaelle, die der Fix nicht brechen darf,
    plus die beiden `float_no_guard`-Nachbarfaelle."""

    def test_after_publish_before_guard_still_closes_cleanly(self):
        """Kontrollfall: der Wiedereinstieg zwischen Veroeffentlichung und
        zweitem Guard (OHNE Float-Drift) muss weiterhin sauber mit allen
        fuenf Staenden abschliessen -- der `float_no_guard`-Fix darf diesen
        validen Resume-Pfad nicht anfassen."""
        row = _run_scenario("after_publish_before_guard")
        self.assertTrue(row.get("success"), row.get("reason_text"))
        self.assertEqual(row.get("reported"), 5)
        self.assertEqual(row.get("matching"), 5)
        self.assertTrue(row["final"])
        self.assertEqual(row["locked"], 0)
        self.assertEqual(row["status"], "closed")
        self.assertEqual(row["events"].count("section_completed"), 1)
        self.assertFalse(row["gm_extra"])

    def test_gap_missing_guard_still_closes_cleanly(self):
        """Kontrollfall: eine Versionsluecke OHNE fehlenden Guard muss
        weiterhin sauber abschliessen."""
        row = _run_scenario("gap_missing_guard")
        self.assertTrue(row.get("success"), row.get("reason_text"))
        self.assertEqual(row.get("reported"), 5)
        self.assertEqual(row.get("matching"), 5)
        self.assertTrue(row["final"])
        self.assertEqual(row["locked"], 0)
        self.assertEqual(row["status"], "closed")

    def test_float_no_guard_holds_without_further_write_or_resend(self):
        """Der Kernbefund: eine Float-Drift (`seq`: 2.0 statt 2) in der
        bereits veroeffentlichten Vorgaengerreferenz darf NICHT in den
        frischen Schreibzweig fallen -- sofortiger HOLD, kein weiterer
        Schreibfortschritt, alle fuenf Locks bleiben gehalten."""
        row = _run_scenario("float_no_guard")
        self.assertFalse(row.get("success"))
        self.assertEqual(row.get("reported"), 0)
        self.assertEqual(row["locked"], 5)
        self.assertFalse(row["final"])
        self.assertEqual(row["status"], "active")
        self.assertNotIn("section_completed", row["events"])
        self.assertFalse(row["guard_added"], "kein neuer Guard-Write fuer das betroffene Mitglied.")
        self.assertTrue(row["protected_unchanged"], "keine Byte-Aenderung an Completion/Current-Saves/States.")
        self.assertFalse(row["gm_extra"], "kein erneuter GM-/Reflexionsversand.")

    def test_late_control_still_closes_cleanly(self):
        """Kontrollfall ohne jede Injektion zwischen Phase 1 und Phase 2 --
        muss weiterhin normal mit allen fuenf Staenden abschliessen."""
        row = _run_scenario("late_control")
        self.assertTrue(row.get("success"), row.get("reason_text"))
        self.assertEqual(row.get("reported"), 5)
        self.assertEqual(row.get("matching"), 5)
        self.assertTrue(row["final"])
        self.assertEqual(row["locked"], 0)
        self.assertEqual(row["status"], "closed")

    def test_late_member_removed_from_plan_holds_before_release(self):
        """Ein waehrend der Pflicht-Reflexion aus dem gepinnten Plan
        entfernter Mitgliedseintrag darf die zweite Vertragspruefung NICHT
        mehr unbemerkt passieren -- HOLD, keine Lockfreigabe, kein Final."""
        row = _run_scenario("late_member")
        self.assertFalse(row.get("success"))
        self.assertEqual(row.get("reported"), 0)
        self.assertEqual(row["locked"], 5)
        self.assertFalse(row["final"])
        self.assertEqual(row["status"], "active")
        self.assertNotIn("section_completed", row["events"])
        self.assertTrue(row["protected_after_injection"], "keine Byte-Aenderung nach der Injektion.")

    def test_late_member_and_ref_removed_holds_before_release(self):
        """Wie oben, zusaetzlich die veroeffentlichte Referenz entfernt --
        muss GENAUSO halten (nicht nur 4 von 5 melden)."""
        row = _run_scenario("late_member_and_ref")
        self.assertFalse(row.get("success"))
        self.assertEqual(row.get("reported"), 0)
        self.assertEqual(row["locked"], 5)
        self.assertFalse(row["final"])
        self.assertEqual(row["status"], "active")
        self.assertNotIn("section_completed", row["events"])
        self.assertTrue(row["protected_after_injection"])

    def test_late_version_content_swap_holds_with_readable_reason_not_valueerror(self):
        """Ein spaet getauschter Versionsinhalt darf im Produktpfad KEINEN
        `ValueError` mehr durchschlagen lassen -- verstaendlicher HOLD
        (`CompletionResult(success=False, ...)`), Locks bleiben gehalten."""
        row = _run_scenario("late_version")
        self.assertNotEqual(row.get("exception"), "ValueError", "der interne ValueError darf im Produktpfad nicht mehr durchschlagen.")
        self.assertFalse(row.get("success"))
        self.assertEqual(row.get("reported"), 0)
        self.assertEqual(row["locked"], 5)
        self.assertFalse(row["final"])
        self.assertEqual(row["status"], "active")
        self.assertNotIn("section_completed", row["events"])
        self.assertTrue(row["protected_after_injection"])


# ────────────── Bereich 2: Pending-Valid-Cache-Eindeutigkeit ──────────────


def _long_synthetic_identity(tag: str):
    """Liefert `(table_id, section_id)` mit einer rein synthetischen
    Buchstaben-Wiederholungskette (`"K"*98`, kein echter Name), lang genug,
    dass `table_id__section_id__char_id.json` die 200-Byte-Schreibschwelle
    aus `core._pathnames.bounded_filename` ueberschreitet (char_id bleibt
    kurz) -- NUR dadurch kann der fuer `digest`/`legacy`/`twins_save`/
    `write` noetige Doppelpfad (bounded- UND legacy-natuerlicher Name)
    ueberhaupt entstehen (Gegenprobe: mit kurzen Identitaeten waere `cur
    == old`, keine Ambiguitaet moeglich)."""
    table_id = f"t-{tag}-" + "K" * 98
    section_id = table_id + "-section"
    return table_id, section_id


def _run_check(mode: str) -> dict:
    """Portiert dieselbe Pruefsemantik wie die (externe) Probe fuer die
    vier Bereich-2-Faelle auf echte, repo-native Produktionsaufrufe."""
    leader = "ldr-zr7check"
    guests = [f"gst{i}-zr7check" for i in range(1, 5)]
    members = [leader] + guests
    chrono_ids = {pk: f"CHR-ZR7CHECK-{i}" for i, pk in enumerate(members)}
    table_id, sid = _long_synthetic_identity(mode)

    lobby, table, run_dir, states_dir, ps_store, saves = _patched_five_member_table(
        table_id, sid, leader, members, chrono_ids,
    )
    for pk, b in saves.items():
        store.publish_current_save(run_dir, pk, dict(b, save_id="previous-" + b["save_id"]), ps_store, states_dir)

    pk = guests[0]
    cid = chrono_ids[pk]
    cur = store._pending_valid_cache_path(run_dir, table_id, sid, cid)
    old = cur.with_name(table_id + "__" + sid + "__" + cid + ".json")
    assert cur != old, "Testaufbau: die synthetische Identitaet muss lang genug fuer einen Doppelpfad sein."
    if mode != "legacy":
        store._store_pending_valid_block(run_dir, table_id, sid, cid, saves[pk])
    if mode != "digest":
        alt = dict(saves[pk], save_id="alternative") if mode != "legacy" else saves[pk]
        old.write_text(json.dumps(dict(table_id=table_id, section_id=sid, char_id=cid, block=alt)))
    before = {p: p.read_bytes() for p in (old, cur) if p.exists()}

    def play(play_table, gm, initial):
        drivers = {}
        for k in members:
            turns = []
            if initial:
                turns.append(D(text="Zug", save_payload=saves[k], origin_source="fake"))
                if k == leader:
                    turns.append(D(text="Wir kehren zum HQ zurueck.", origin_source="fake"))
            elif k == leader:
                turns.append(D(text="!save", origin_source="fake"))
            turns.append(D(text="Reflexion", origin_source="fake"))
            drivers[k] = fixtures._ScriptedDriver(turns)
        return app_service.run_play_session(
            lobby, play_table, gm, TableController(leader_key=leader, drivers=drivers), sid,
            {k: {"user": "ctx-" + k} for k in members}, states_dir, "2026-12-19", "2026-12-19T12:00:00",
            fixtures.COMPLETION_MARKER, fixtures.ZeitrissHarvestValidator(), ps_store,
            fixtures.zeitriss_saves.harvest_from_debrief, event_log=fixtures.EventLog(run_dir),
            max_turns=6 if initial else 1,
            completion_fallback=pol.build_save_command_completion_fallback(play_table),
            harvest_conflict_detector=pol.build_harvest_conflict_detector(),
            explicit_completion_attempt=pol.is_save_command,
            save_guard_rejection_detector=pol.is_saveguard_rejection,
        ).completion

    omit = guests[1] if mode == "write" else pk
    fence = "`" * 3
    reply = "\n".join(fence + "json\n" + json.dumps(saves[k]) + "\n" + fence for k in members if k != omit)
    if mode == "write":
        reply += "\n" + fixtures.COMPLETION_MARKER
    gm = fixtures._GroupGm(["Anker"] + ["Gast"] * 4 + [reply])
    exc = None
    result = None
    start = 0
    try:
        result = play(table, gm, True)
        if mode != "write":
            assert not result.success and len(gm.calls) == 6
            start = len(fixtures.EventLog(run_dir).read_all())
            result = play(store.Table.load(run_dir, table_id), gm, False)
    except store.AmbiguousLegacyStateError as err:
        exc = type(err).__name__

    return dict(
        case=mode, exception=exc,
        success=None if exc else result.success,
        gm_added=len(gm.calls) - 6,
        final=store._completion_final_path_for_read(run_dir, sid).exists(),
        locks=sum(bool(lobby.is_locked(c)) for c in chrono_ids.values()),
        reason=bool(not exc and result.reason),
        events=[e["event_type"] for e in fixtures.EventLog(run_dir).read_all()[start:]],
        plan=store._completion_plan_path_for_read(run_dir, sid).exists(),
        matching=sum(
            store.load_current_save_or_raise(run_dir, k, ps_store, states_dir=states_dir) == saves[k]
            for k in members
        ),
        both_unchanged=len(before) == 2 and all(p.exists() and p.read_bytes() == b for p, b in before.items()),
    )


class TestBereich2PendingValidCacheUniqueness(unittest.TestCase):
    """Die vier Bereich-2-Faelle (01_REVIEW.md "Eindeutigkeit des
    Pending-Valid-Cache") -- zwei Kontrollfaelle (`digest`/`legacy` allein
    bleiben 5/5 nutzbar) plus die beiden Lese-/Schreibstellen, die den
    Doppelbestand bisher roh durchschlagen liessen."""

    def test_digest_only_cache_still_completes_five_of_five(self):
        row = _run_check("digest")
        self.assertIsNone(row["exception"])
        self.assertTrue(row["success"])
        self.assertEqual(row["matching"], 5)
        self.assertEqual(row["locks"], 0)
        self.assertTrue(row["final"])
        self.assertFalse(row["gm_added"])

    def test_legacy_only_cache_still_completes_five_of_five(self):
        row = _run_check("legacy")
        self.assertIsNone(row["exception"])
        self.assertTrue(row["success"])
        self.assertEqual(row["matching"], 5)
        self.assertEqual(row["locks"], 0)
        self.assertTrue(row["final"])
        self.assertFalse(row["gm_added"])

    def test_twins_save_holds_with_named_reason_no_technical_paths(self):
        """`!save` gegen einen widerspruechlichen Doppelbestand (bounded
        UND legacy existieren gleichzeitig) darf KEIN ungefangenes
        `AmbiguousLegacyStateError` mehr durchschlagen lassen -- kontrol-
        lierter HOLD mit mitglied-benanntem Grund, beide Dateien
        bytegleich, keine zusaetzliche GM-Anfrage, keine Freigabe."""
        row = _run_check("twins_save")
        self.assertIsNone(row["exception"], "kein ungefangenes AmbiguousLegacyStateError mehr.")
        self.assertFalse(row["success"])
        self.assertFalse(row["final"])
        self.assertEqual(row["locks"], 5)
        self.assertTrue(row["reason"], "der HOLD-Grund muss gesetzt sein.")
        self.assertNotIn("section_completed", row["events"])
        self.assertFalse(row["plan"], "kein Plan darf gepinnt worden sein.")
        self.assertTrue(row["both_unchanged"], "beide Cache-Dateien bleiben bytegleich erhalten.")
        self.assertEqual(row["matching"], 0)
        self.assertFalse(row["gm_added"], "keine zusaetzliche GM-Nachforderung.")

    def test_write_path_double_cache_holds_with_named_reason_no_technical_paths(self):
        """Dieselbe Doppelbestands-Ausnahme, aber beim SCHREIBEN
        (`complete_section`s `missing`-Zweig) -- muss GENAUSO kontrolliert
        halten, nicht nur die Lese-Stelle."""
        row = _run_check("write")
        self.assertIsNone(row["exception"], "kein ungefangenes AmbiguousLegacyStateError mehr.")
        self.assertFalse(row["success"])
        self.assertFalse(row["final"])
        self.assertEqual(row["locks"], 5)
        self.assertTrue(row["reason"])
        self.assertNotIn("section_completed", row["events"])
        self.assertFalse(row["plan"])
        self.assertTrue(row["both_unchanged"])
        self.assertEqual(row["matching"], 0)
        self.assertFalse(row["gm_added"])


if __name__ == "__main__":
    unittest.main()
