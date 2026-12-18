#!/usr/bin/env python3
"""
tests/mmo_sim/test_group_section_path_rework_r4_20261218.py -- REWORK r4
(Nachzug-Pruefung PR #3329) des ENAMETOOLONG-Gruppenstart-Fixes.

Verankert die vom unabhaengigen Review (`01_REVIEW.md`) belegten, von der
eigenen Offline-Verhaltensspezifikation (`offline/probe.py`) bestaetigten
Regressionen fuer:

(F2) SIBYLLE-Falscherfolg: `store._resume_and_harvest`/`store.finalize_
     section_after_reflection` ueberspringen/finalisieren bisher bei BLOSSER
     Existenz einer Completion-Guard-Datei, ohne deren Inhalt gegen die
     tatsaechliche Identitaet (table_id/section_id/chrononaut_id/persona_
     key/status/Hash/Referenzen) zu pruefen -- ein fremder oder leerer
     Guard an genau diesem Pfad fuehrte bisher zu einem gemeldeten Erfolg
     (`completion_success`, 5 Mitglieder, Tisch `closed`), OBWOHL das
     betroffene Mitglied NIE einen neuen Save/Version erhalten hat.

(F3) Altbestand-Wiederkehr: `bounded_filename` erzeugt beim Schreiben einer
     Identitaet im Kompat-Fenster `(200,255]` Byte IMMER den Digest-Namen,
     auch wenn am selben Ort bereits ein natuerlich benannter Altbestand
     liegt -- aus EINER Altdatei werden zwei lebende Staende; ein folgendes
     `_clear_*`/ein Scan trifft nur noch einen davon. Verankert die
     KORRIGIERTEN Erwartungen aus `offline/probe.py`s Legacy-Block (NICHT
     die dort dokumentierten, als falsch markierten Werte).

Pure `unittest.TestCase`, reale Produktionsfunktionen ueber den vollen
Produktweg (`core.runtime.SectionRuntime.run_full_section`), Offline-Doubles
(kein Modellaufruf). Synthetische Identitaeten (keine echten Table-/Save-
Daten)."""
from __future__ import annotations

import errno
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from types import SimpleNamespace  # noqa: E402
from unittest.mock import patch  # noqa: E402

import mmo_sim.adapters.gm_owui as gm_owui  # noqa: E402
import mmo_sim.core._pathnames as pathnames  # noqa: E402
import mmo_sim.core.admission as admission  # noqa: E402
import mmo_sim.core.save_compatibility as save_compatibility  # noqa: E402
import mmo_sim.core.recovery_ops as recovery_ops  # noqa: E402
import mmo_sim.core.save_correction as save_correction  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
import mmo_sim.reports.report as report  # noqa: E402
from _full_v7_fixture import full_v7_save  # noqa: E402
from mmo_sim.core.admission import write_test_profile  # noqa: E402
from mmo_sim.core.persona_state import PersonaStateStore  # noqa: E402
from mmo_sim.domain.zeitriss import onboarding as ob  # noqa: E402
from mmo_sim.domain.zeitriss.policy import ZeitrissHarvestValidator  # noqa: E402
from mmo_sim.domain.zeitriss.save_correction import group_repair_key  # noqa: E402
from mmo_sim.ui.tui import TuiSession  # noqa: E402

_SCHEMA_PATH = _REPO_ROOT / "internal" / "qa" / "fixtures" / "persona-state.schema.json"

import test_group_section_path_enametoolong_fix_20261218 as f  # noqa: E402


# ═══════════════════════ F2: SIBYLLE-Falscherfolg ═══════════════════════════


def _run_full_group_completion(lobby, table, run_dir, states_dir, ps_store):
    """Identisches Muster zu `f.TestRealGroupSaveCompletionAndPublication` --
    ein regulaerer Fuenferabschluss ueber den vollen Produktweg, ohne jede
    Fehlerinjektion. Aufrufer injiziert VOR diesem Aufruf (per Pfadschreiben
    unter `run_dir`) einen Guard-Defekt, falls gewuenscht."""
    saves = f._case_saves()
    non_leader = [m for m in table.members if m != table.leader]
    blocks = "\n".join(f"```json\n{json.dumps(saves[pk])}\n```" for pk in table.members)
    debrief_text = f"Abschnitt beendet.\n{blocks}\n{f.COMPLETION_MARKER}"
    gm_script = (
        ["SL-Antwort-Anker."]
        + [f"SL-Antwort-Gast-{i}." for i in range(len(non_leader))]
        + [debrief_text]
    )
    gm = f._GroupGm(gm_script)
    drivers = {
        table.leader: f._ScriptedDriver([
            f.ParticipantDecision(text="Anker.", save_payload=saves[table.leader], origin_source="fake:leader"),
            f.ParticipantDecision(text="Debrief.", origin_source="fake:leader-debrief"),
            f.ParticipantDecision(text="Reflexion: ok.", origin_source="fake:leader-reflect"),
        ]),
    }
    for m in non_leader:
        drivers[m] = f._ScriptedDriver([
            f.ParticipantDecision(text="Turn.", save_payload=saves[m], origin_source=f"fake:{m}"),
            f.ParticipantDecision(text="Reflexion: ok.", origin_source=f"fake:{m}-reflect"),
        ])
    controller = f.TableController(leader_key=table.leader, drivers=drivers)
    event_log = f.EventLog(run_dir)
    runtime = f.SectionRuntime(
        lobby=lobby, table=table, gm_transport=gm, marker=f.COMPLETION_MARKER,
        harvest_validator=f.ZeitrissHarvestValidator(), persona_state_store=ps_store,
        harvest_extractor=f.zeitriss_saves.harvest_from_debrief, event_log=event_log,
    )
    contexts = {pk: {"user": f"ctx-{pk}"} for pk in table.members}
    outcome = runtime.run_full_section(
        controller, f.CASE_SECTION_ID, contexts_by_persona=contexts,
        states_dir=states_dir, today="2026-12-18", ts="2026-12-18T12:00:00",
    )
    return outcome, saves, gm


def _oracle_persona_key(table) -> str:
    return next(k for k in table.members if k.startswith("oracle_"))


class TestSibylleFalseSuccessOnCleanCompletion(unittest.TestCase):
    """Positiv: ein ungestoerter Fuenferabschluss bleibt unveraendert
    erfolgreich -- der Fix fuer F2 darf den sauberen Normalfall NICHT
    anfassen (SIBYLLE/oracle bekommt wie jedes andere Mitglied ihre erste
    Version, Tisch schliesst, Final wird geschrieben)."""

    def test_clean_five_member_completion_all_reach_first_version_and_close(self):
        lobby, table, run_dir, states_dir, ps_store = f._build_case_five_member_table()
        outcome, saves, gm = _run_full_group_completion(lobby, table, run_dir, states_dir, ps_store)
        self.assertTrue(outcome.completion.success, outcome.completion.reason)
        self.assertEqual(sorted(outcome.completion.members_completed), sorted(table.members))
        oracle_pk = _oracle_persona_key(table)
        oracle_state = ps_store.load_state(oracle_pk, states_dir=states_dir)
        self.assertEqual(oracle_state["current_save_version"]["seq"], 1)
        self.assertEqual(
            store.load_current_save(run_dir, oracle_pk, ps_store, states_dir=states_dir),
            saves[oracle_pk],
        )
        self.assertTrue(store.has_final_record(run_dir, table.table_id))
        self.assertEqual(store.Table.load(run_dir, table.table_id).status, "closed")


class TestSibylleFalseSuccessOnForeignOrEmptyGuard(unittest.TestCase):
    """Negativ (F2, Prioritaet 1): ein fremd gebundener ODER leerer Guard
    GENAU an SIBYLLEs (oracle) Completion-Guard-Pfad darf NIE zu einem
    gemeldeten Erfolg/Tischabschluss fuehren, waehrend SIBYLLE tatsaechlich
    KEINE neue Version erhalten hat (`offline/BEOBACHTUNG.json`: ungefixt
    `completion_success=True, reported_members=5, final=True, status=
    closed`, obwohl `oracle_has_new_save=False`)."""

    def _inject_guard(self, run_dir, table, *, content: bytes | None, foreign: bool):
        oracle_pk = _oracle_persona_key(table)
        cid = table.chrononaut_ids[oracle_pk]
        guard = store._completion_guard_path(run_dir, cid, f.CASE_SECTION_ID)
        guard.parent.mkdir(parents=True, exist_ok=True)
        if foreign:
            guard.write_text(json.dumps({
                "table_id": "other", "section_id": "wrong", "chrononaut_id": "CHR-OTHER",
                "persona_key": "other", "status": "completed",
            }), encoding="utf-8")
        else:
            guard.write_bytes(content or b"")
        return oracle_pk, cid

    def _assert_held_not_false_success(self, outcome, run_dir, table, oracle_pk, oracle_cid, lobby):
        # Kein falscher Erfolg:
        self.assertFalse(outcome.completion.success, "ein widerspruechlicher Guard darf NIE Erfolg melden.")
        self.assertNotIn(oracle_pk, outcome.completion.members_completed)
        # Kein falscher Tischabschluss, kein Final, Lock bleibt gehalten:
        self.assertFalse(store.has_final_record(run_dir, table.table_id))
        self.assertNotEqual(store.Table.load(run_dir, table.table_id).status, "closed")
        self.assertTrue(lobby.is_locked(oracle_cid), "Lock fuer SIBYLLE darf NICHT verloren gehen.")

    def test_foreign_guard_holds_without_false_success_or_lock_loss(self):
        lobby, table, run_dir, states_dir, ps_store = f._build_case_five_member_table()
        oracle_pk, oracle_cid = self._inject_guard(run_dir, table, content=None, foreign=True)
        outcome, saves, gm = _run_full_group_completion(lobby, table, run_dir, states_dir, ps_store)
        self._assert_held_not_false_success(outcome, run_dir, table, oracle_pk, oracle_cid, lobby)
        # SIBYLLE bleibt auf ihrem Vorstand -- hier: nie eine Version
        # erhalten (die Tischerstellung legt den Persona-State zwar an,
        # aber OHNE `current_save_version`).
        oracle_state = ps_store.load_state(oracle_pk, states_dir=states_dir)
        self.assertNotIn("current_save_version", oracle_state)

    def test_empty_guard_holds_without_false_success_or_lock_loss(self):
        lobby, table, run_dir, states_dir, ps_store = f._build_case_five_member_table()
        oracle_pk, oracle_cid = self._inject_guard(run_dir, table, content=b"", foreign=False)
        outcome, saves, gm = _run_full_group_completion(lobby, table, run_dir, states_dir, ps_store)
        self._assert_held_not_false_success(outcome, run_dir, table, oracle_pk, oracle_cid, lobby)
        oracle_state = ps_store.load_state(oracle_pk, states_dir=states_dir)
        self.assertNotIn("current_save_version", oracle_state)


class TestCompletionGuardConsistencyHelperDirect(unittest.TestCase):
    """Direkte Pruefung von `store._completion_guard_is_consistent` ohne
    volle Orchestrierung -- jedes einzelne Pruefkriterium (Identitaetsfeld,
    Status, Hash, Referenz) separat negativ belegt, plus der positive Fall."""

    def _run_dir(self) -> Path:
        d = Path(tempfile.mkdtemp(prefix="f2-guard-"))
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        return d

    def _valid_guard(self, run_dir: Path):
        current_saves_dir = run_dir / "current_saves"
        current_saves_dir.mkdir(parents=True)
        version_path = store._current_save_versions_dir(current_saves_dir, "pk") / "0001.json"
        version_path.parent.mkdir(parents=True, exist_ok=True)
        version_path.write_text(json.dumps({"v": 1}), encoding="utf-8")
        direct_path = current_saves_dir / "pk.json"
        direct_path.write_text(json.dumps({"v": 1}), encoding="utf-8")
        import hashlib
        guard_path = run_dir / "guard.json"
        guard_path.write_text(json.dumps({
            "chrononaut_id": "CHR-X", "section_id": "sec", "persona_key": "pk",
            "table_id": "tid", "status": "completed",
            "save_path": str(version_path.relative_to(run_dir)),
            "current_save_path": str(direct_path.relative_to(run_dir)),
            "save_sha256": hashlib.sha256(version_path.read_bytes()).hexdigest(),
        }), encoding="utf-8")
        return guard_path

    def _kwargs(self):
        return dict(table_id="tid", section_id="sec", persona_key="pk", chrononaut_id="CHR-X")

    def test_valid_guard_is_consistent(self):
        d = self._run_dir()
        guard_path = self._valid_guard(d)
        self.assertTrue(store._completion_guard_is_consistent(d, guard_path, **self._kwargs()))

    def test_empty_file_is_not_consistent(self):
        d = self._run_dir()
        guard_path = d / "guard.json"
        guard_path.write_bytes(b"")
        self.assertFalse(store._completion_guard_is_consistent(d, guard_path, **self._kwargs()))

    def test_foreign_identity_fields_not_consistent(self):
        d = self._run_dir()
        guard_path = self._valid_guard(d)
        data = json.loads(guard_path.read_text(encoding="utf-8"))
        data["chrononaut_id"] = "CHR-OTHER"
        guard_path.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(store._completion_guard_is_consistent(d, guard_path, **self._kwargs()))

    def test_tampered_hash_not_consistent(self):
        d = self._run_dir()
        guard_path = self._valid_guard(d)
        data = json.loads(guard_path.read_text(encoding="utf-8"))
        data["save_sha256"] = "0" * 64
        guard_path.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(store._completion_guard_is_consistent(d, guard_path, **self._kwargs()))

    def test_missing_referenced_version_file_not_consistent(self):
        d = self._run_dir()
        guard_path = self._valid_guard(d)
        data = json.loads(guard_path.read_text(encoding="utf-8"))
        (d / data["save_path"]).unlink()
        self.assertFalse(store._completion_guard_is_consistent(d, guard_path, **self._kwargs()))

    def test_non_completed_status_not_consistent(self):
        d = self._run_dir()
        guard_path = self._valid_guard(d)
        data = json.loads(guard_path.read_text(encoding="utf-8"))
        data["status"] = "pending"
        guard_path.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(store._completion_guard_is_consistent(d, guard_path, **self._kwargs()))


# ══════════════════════ F3: Altbestand-Wiederkehr ═══════════════════════════


class TestLegacyGroupRoundMarkerNeverReturnsAfterClear(unittest.TestCase):
    """Negativ (F3, Prioritaet 1), `offline/probe.py`-Legacy-Block:
    ein VOR diesem Fix natuerlich benannter Rundenmarker (206 B) + Zaehler
    (201 B) darf nach Update+Clear NIE wiederkehren -- `_load_open_round`
    MUSS nach `_clear_open_round` `None` liefern (probe.py dokumentiert die
    FALSCHE 1; die KORRIGIERTE Erwartung ist `None`)."""

    def test_marker_and_counter_are_none_after_clear_not_reverted_to_legacy(self):
        t = "t" * 93
        s = t + "-section"
        c = "CHR-X"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            q = p / "save_corrections" / "_group_rounds"
            q.mkdir(parents=True)
            members = [{"persona_key": "p", "char_id": c, "original_block": None}]
            write = admission._atomic_write_json
            refs = {"p": None}
            # Alter natuerlicher Marker (206 B) + Zaehler (201 B) -- VOR
            # diesem Fix ohne Laengenbegrenzung geschrieben.
            legacy_marker_name = pathnames.legacy_natural_filename(
                natural_stem=f"{t}__{s}", suffix=".open.json")
            legacy_counter_name = pathnames.legacy_natural_filename(
                natural_stem=f"{t}__{s}", suffix=".json")
            self.assertGreater(len(legacy_marker_name.encode("utf-8")), 200)
            self.assertGreater(len(legacy_counter_name.encode("utf-8")), 200)
            write(q / legacy_marker_name, dict(
                table_id=t, section_id=s, round=1, members=members,
                expected_prev_ref_by_member=refs, require_hq=False,
            ))
            write(q / legacy_counter_name, dict(table_id=t, section_id=s, round=1))

            n = save_correction._next_round_no(d, t, s)
            save_correction._write_open_round(d, t, s, n, members, expected_prev_ref_by_member=refs)
            before = save_correction._load_open_round(d, t, s)
            self.assertIsNotNone(before)

            save_correction._clear_open_round(d, t, s)
            after = save_correction._load_open_round(d, t, s)
            self.assertIsNone(after, "nach Clear darf KEIN Alt-/Neustand mehr gefunden werden.")

            # Derselbe Fix gilt fuer den Zaehler: kein Reset auf 1, aber
            # auch KEIN zweiter lebender Zaehler -- ein frischer Peek nach
            # dem Clear zaehlt von GENAU dem zuletzt geschriebenen Stand
            # (n) weiter, nicht vom verwaisten Altzaehler (1).
            n2 = save_correction._next_round_no(d, t, s)
            self.assertEqual(n2, n + 1)


class TestLegacyPendingValidCacheNeverReturnsAfterClear(unittest.TestCase):
    """Negativ (F3): derselbe Wiederkehr-Defekt fuer die Pending-Valid-
    Cache-Familie -- `cache_after_clear` MUSS `None` sein, nicht der
    wiederkehrende Altwert."""

    def test_cache_is_none_after_clear_not_reverted_to_legacy_value(self):
        t, c = "t" * 93, "CHR-X"
        s = t + "-section"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            cache_dir = store._pending_valid_cache_dir(p)
            legacy_name = pathnames.legacy_natural_filename(
                natural_stem=f"{t}__{s}__{c}", suffix=".json")
            self.assertGreater(len(legacy_name.encode("utf-8")), 200)
            (cache_dir / legacy_name).write_text(
                json.dumps({"table_id": t, "section_id": s, "char_id": c, "block": {"v": 1}}),
                encoding="utf-8",
            )
            store._store_pending_valid_block(p, t, s, c, {"v": 2})
            before = store._load_pending_valid_block(p, t, s, c)
            self.assertEqual(before, {"v": 2})

            store._clear_pending_valid_block(p, t, s, c)
            after = store._load_pending_valid_block(p, t, s, c)
            self.assertIsNone(after, "nach Clear darf der Altwert NICHT wiederkehren.")


class TestLegacyRepairRecordScanConsistentWithSingleLookup(unittest.TestCase):
    """Negativ (F3): ein Einzellookup und ein Scan MUESSEN fuer denselben
    Record denselben Zustand sehen -- `has_unfinished_group_round` darf
    NICHT `True` melden, waehrend `load_record` bereits `adopted` liefert
    (probe.py: `by_key=\"adopted\"` vs. `unfinished_by_scan=True`, als
    inkonsistent markiert)."""

    def test_scan_sees_adopted_consistently_with_single_lookup(self):
        t, s, c = "t" * 93, "t" * 93 + "-section", "CHR-X"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            records_dir = p / "save_corrections"
            records_dir.mkdir(parents=True)
            key = group_repair_key(t, s, c)
            legacy_name = pathnames.legacy_natural_filename(natural_stem=key, suffix=".json")
            self.assertGreater(len(legacy_name.encode("utf-8")), 200)
            write = admission._atomic_write_json
            write(records_dir / legacy_name, dict(
                operation_key=save_correction.ROLE_GROUP, table_id=t, section_id=s,
                char_id=c, persona_key="p", repair_key=key, state="correction_received",
                attempts_used=3,
            ))
            save_correction.mark_adopted(p, key, adopted_block={"adopted": True})

            by_key = save_correction.load_record(p, key)["state"]
            self.assertEqual(by_key, "adopted")
            self.assertFalse(
                save_correction.has_unfinished_group_round(p, t, s),
                "Scan muss denselben 'adopted'-Zustand sehen wie der Einzellookup.",
            )


class TestForeignBoundCounterNotAdopted(unittest.TestCase):
    """Negativ (F3, verschaerft Nachzug r2): ein fremd gebundener Zaehler
    (Inhalt gehoert zu einer ANDEREN table_id/section_id als der Pfad-
    Identitaet) darf NICHT als eigener Zaehlerstand uebernommen werden --
    `_next_round_no` darf WEDER den fremden Stand (49) weiterzaehlen NOCH
    ihn stillschweigend mit einem frischen `round=1` ueberschreiben (das
    ist bei fremder Bindung GENAUSO ein Datenverlust wie das Weiterzaehlen,
    nur unauffaelliger). Einzig zulaessig: der fremd gebundene Bestand
    bleibt bytegleich erhalten, der Aufruf haelt kontrolliert."""

    def test_foreign_bound_counter_preserved_not_overwritten_or_continued(self):
        u = "u" * 140
        v = u + "-section"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            write = admission._atomic_write_json
            counter_path = save_correction._round_counter_path_for_write(p, u, v)
            write(counter_path, dict(table_id="other", section_id="other", round=49))
            original_bytes = counter_path.read_bytes()
            with self.assertRaises(save_correction.CounterReadUnresolvedError):
                save_correction._next_round_no(p, u, v)
            self.assertEqual(
                counter_path.read_bytes(), original_bytes,
                "ein fremd gebundener Zaehler muss BYTEGLEICH erhalten bleiben -- weder "
                "Weiterzaehlen (50) noch stillschweigendes Ueberschreiben mit 1 ist bei "
                "fremder Bindung vertretbar.",
            )


class TestResolveForMutationAmbiguousConflictHalts(unittest.TestCase):
    """Grenzfall (F3): existieren bounded- UND legacy-Pfad GLEICHZEITIG
    (bereits eingetretener Widerspruch), haelt `resolve_for_mutation` die
    Mutation an -- kein stilles Bevorzugen einer Seite, keine Loeschung auf
    Verdacht, beide Belege bleiben unangetastet."""

    def test_both_bounded_and_legacy_present_raises_without_touching_either(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            identity = ("x" * 250,)
            natural_stem = identity[0]
            bounded_name = pathnames.bounded_filename(
                kind="k", identity=identity, natural_stem=natural_stem, suffix=".json")
            legacy_name = pathnames.legacy_natural_filename(natural_stem=natural_stem, suffix=".json")
            self.assertNotEqual(bounded_name, legacy_name)
            (directory / bounded_name).write_text("{}", encoding="utf-8")
            (directory / legacy_name).write_text("{}", encoding="utf-8")
            with self.assertRaises(pathnames.AmbiguousLegacyStateError):
                pathnames.resolve_for_mutation(
                    directory, kind="k", identity=identity, natural_stem=natural_stem, suffix=".json")
            # Beide Belege unangetastet:
            self.assertTrue((directory / bounded_name).exists())
            self.assertTrue((directory / legacy_name).exists())

    def test_short_identity_degenerates_to_bounded_only(self):
        """Fuer jede kurze Identitaet (Mehrheit der bestehenden Aufrufer)
        bleibt `resolve_for_mutation` bytegleich zu `bounded_filename` --
        unveraendertes Verhalten, kein Legacy-Fenster erreichbar."""
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            resolved = pathnames.resolve_for_mutation(
                directory, kind="k", identity=("short",), natural_stem="short", suffix=".json")
            self.assertEqual(resolved.name, "short.json")


# F4a: Temp-Name unabhaengig vom langen Ziel (errno 36)


class TestAtomicWriteTempNameIndependentOfTargetLength(unittest.TestCase):
    """Negativ (Finding 4): `core.admission._atomic_write_json` haengte den
    Temp-Suffix bisher an den VOLLEN Zielnamen an -- ein 239-Byte-Altname
    (PID 42, kurzer Suffix) passte noch unter NAME_MAX=255, derselbe Write
    mit PID 4321 (laengerer Suffix) ergab einen 257-Byte-Tempnamen und
    `OSError(errno=36)` (`offline/BEOBACHTUNG.json`:
    `raw_pid_4321/load_pid_4321 = {errno:36, tmp_bytes:257}`). Belegt an
    `save_compatibility.archive_raw_response`/`_write_compat_load_record`
    (Roharchiv UND Ladedatensatz), identisches Muster zu `offline/probe.py`."""

    def test_pid_42_alt_then_pid_4321_update_no_errno(self):
        t = "t" * 105
        s = t + "-section"
        c = "CHR-X"
        key = group_repair_key(t, s, c)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            write = admission._atomic_write_json
            actions = {
                "raw": (
                    save_compatibility._raw_archive_dir(p), [],
                    lambda: save_compatibility.archive_raw_response(
                        p, repair_key=key, char_id=c, table_id=t, section_id=s,
                        attempt_no=2, raw_text="synthetic", request_id="synthetic",
                    ),
                ),
                "load": (
                    save_compatibility._compat_load_records_dir(p),
                    dict(repair_key=key, attempts_used=1),
                    lambda: save_compatibility._write_compat_load_record(
                        p, key, dict(repair_key=key, attempts_used=2),
                    ),
                ),
            }
            for pid in (42, 4321):
                with patch.object(admission.os, "getpid", return_value=pid):
                    for label, (directory, old, fn) in actions.items():
                        if pid == 42:
                            write(directory / (key + ".json"), old)
                        try:
                            fn()
                            status = "OK"
                        except OSError as exc:
                            status = {"errno": exc.errno}
                        self.assertEqual(
                            status, "OK",
                            f"{label}_pid_{pid}: Write darf NIE mit ENAMETOOLONG scheitern "
                            f"(Temp-Name ist jetzt unabhaengig von PID-Stellenzahl).",
                        )
            # Beide PID-Schreibvorgaenge muessen dieselbe (kontinuierliche)
            # Datei fortgeschrieben haben -- kein zweiter Stand durch den
            # PID-Wechsel.
            archive = save_compatibility.read_raw_archive(p, key)
            self.assertEqual(len(archive), 2, "beide archive_raw_response-Aufrufe muessen an EIN Archiv gehen.")
            load_record = save_compatibility.load_or_init_compat_load_record(p, key)
            self.assertEqual(load_record["attempts_used"], 2)


# F4b: GM-Session-Verzeichnis eindeutig vor mkdir (200/201 B)


class TestGmSessionHistoryResolvedConsistentlyAcrossBoundary(unittest.TestCase):
    """Negativ (Finding 4): mit bestehendem `sl_history.jsonl` waehlte der
    Konstruktor bisher bei 200 Byte `resume`, bei 201 Byte (derselbe Tisch,
    nur ein Byte laenger) `new` -- ein bereits begonnener Chat wuerde
    verworfen, nur weil `table_id` die 200-Byte-Schwelle ueberschreitet."""

    def _stub_module(self):
        return SimpleNamespace(
            SLSession=SimpleNamespace(from_history=lambda *a, **kw: "resume"),
            new_sl_session=lambda *a, **kw: "new",
        )

    def test_200_and_201_byte_table_id_both_resume_same_history(self):
        for size in (200, 201):
            with tempfile.TemporaryDirectory() as d:
                p = Path(d)
                tid = "g" * size
                old = p / "gm_sessions" / tid
                old.mkdir(parents=True)
                (old / "sl_history.jsonl").write_text('{"chat_id":"prior"}\n', encoding="utf-8")
                with patch.object(gm_owui, "_load_sl_client_module", return_value=self._stub_module()):
                    session = gm_owui.GmOwuiTransport("unused", p, table_id=tid)._session
                self.assertEqual(session, "resume", f"table_id-Laenge {size} B muss den bestehenden Verlauf fortsetzen.")


# F4c: report.py liest den tatsaechlichen Tischdateipfad


class TestReportFindsActualTableFileAcrossDigestBoundary(unittest.TestCase):
    """Negativ (Finding 4): `build_source_report` baute den Tischpfad
    bisher naiv als `tables/{table_id}.json` -- `store.Table.persist()`
    schreibt ab ~196 Byte `table_id` aber bereits Digest-benannt (`store.
    table_json_name`). Ab dieser Grenze meldete der Bericht die Pflicht-
    quelle faelschlich als fehlend, obwohl die Tischdatei real existiert
    (`report_195=source_read`, `report_196=table_missing`)."""

    def test_195_and_196_byte_table_id_both_read_the_real_table_file(self):
        for size in (195, 196):
            with tempfile.TemporaryDirectory() as d:
                p = Path(d)
                (p / "tables").mkdir()
                tid = "z" * size
                store.Table(tid, "p", ["p"], {"p": "CHR-X"}, p).persist()
                try:
                    out = report.build_source_report(p, tid, tid + "-section")
                    status = "source_read"
                except report.A13SourceError as exc:
                    status = "table_missing" if "unlesbar/fehlend" in str(exc) else "other_hold"
                self.assertEqual(status, "source_read", f"table_id-Laenge {size} B muss die reale Tischdatei lesen.")
                self.assertEqual(out["table"]["table_id"], tid)


# F4d: recovery_ops P5-Grant findet denselben Alt-/Neunamen wie der Scan


class TestP5GrantAlreadyAppliedMatchesListScan(unittest.TestCase):
    """Negativ (Finding 4): ein synthetischer alter P5-Grant unter dem
    natuerlichen Altnamen wird von `list_p5_grants` (Verzeichnis-Scan)
    korrekt gelistet, aber `plan_p5`s `already_applied`-Pruefung sah bisher
    NUR den bounded-Digest-Pfad und meldete faelschlich `False` (belegt:
    `old_p5={listed:1, already_applied:false}`, muss `already_applied=True`
    sein)."""

    def test_legacy_grant_is_seen_as_already_applied(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            old = p / "recovery" / "p5_grants"
            old.mkdir(parents=True)
            write = admission._atomic_write_json
            write(p / "run_id.json", {"run_id": "synthetic"})
            t = "t" * 90
            s = t + "-section"
            c = "CHR-XY"
            key = group_repair_key(t, s, c)
            write(save_correction._records_dir(p) / (key + ".json"), dict(
                operation_key=save_correction.ROLE_GROUP, repair_key=key,
                table_id=t, section_id=s, persona_key="p", char_id=c, state="hold",
                last_reason=recovery_ops.P5_REQUIRED_REASON,
                attempts_used=recovery_ops.P5_REQUIRED_ATTEMPTS_USED,
            ))
            plan = recovery_ops.plan_p5(p, repair_key=key)
            self.assertFalse(plan["already_applied"], "vor dem Grant darf noch nichts angewandt sein.")
            grant = {k: v for k, v in plan.items() if k not in ("already_applied", "existing_grant")}
            grant.update(
                consumed=False, grant_id="synthetic", granted_ts=1, consumed_ts=None,
                operator_decision="test", reason="test", evidence_ref="synthetic",
            )
            legacy_name = pathnames.legacy_natural_filename(natural_stem=key, suffix=".json")
            self.assertGreater(len(legacy_name.encode("utf-8")), 200)
            write(old / legacy_name, grant)

            self.assertEqual(len(recovery_ops.list_p5_grants(p)), 1)
            replanned = recovery_ops.plan_p5(p, repair_key=key)
            self.assertTrue(
                replanned["already_applied"],
                "ein bereits gelisteter Alt-Grant muss als already_applied erkannt werden.",
            )


# F5: tui.py-Diagnose unterscheidet Fehlerklassen, kein falscher Retry-Rat


def _scripted_input(lines):
    it = iter(lines)

    def _fn(prompt: str = "") -> str:
        try:
            return next(it)
        except StopIteration:
            raise EOFError()
    return _fn


def _onboard_solo_participant(data_dir: Path, participant_id: str) -> None:
    save = full_v7_save(f"CHR-{participant_id.upper()}", name=participant_id, save_id=f"fixture-{participant_id}-initial-001")
    char_id = save["characters"][0]["id"]
    ps_store = PersonaStateStore(schema_path=_SCHEMA_PATH)
    ob.start_or_resume(data_dir / "onboarding", participant_id)
    ob.complete_with_save(data_dir / "onboarding", participant_id, save, ZeitrissHarvestValidator(), char_id)
    ob.ensure_participant_persona_state(ps_store, data_dir / "states", participant_id, char_id, save)


class _OSErrorRaisingGm:
    """GM-Stub: wirft beim Spielzug ein `OSError` mit gewaehltem `errno` UND
    einem SYNTHETISCHEN, sensibel wirkenden Pfad als `filename` -- prueft,
    dass dieser Pfad NIE im Terminal landet (nur `errno`/Fehlerklasse)."""

    _SENSITIVE_PATH = "/synthetic/sensitive/operator-secret/marker-CHR-GEHEIM.json"

    def __init__(self, errno_value: int):
        self._errno = errno_value
        self.calls: list[str] = []

    def turn(self, turn_idx: int, user_text: str, **kwargs) -> dict:
        self.calls.append(user_text)
        raise OSError(self._errno, "synthetic", self._SENSITIVE_PATH)


class TestTuiDiagnosisDistinguishesErrorClasses(unittest.TestCase):
    """Negativ (Finding 5): `ui/tui.py`s Abschluss-Handler meldete bisher
    bei JEDEM `OSError` pauschal "Storage gesperrt/keine Schreibrechte",
    versprach Verlustfreiheit und empfahl einen Retry -- auch fuer einen
    unklaren Statusfehler (EIO/ENAMETOOLONG) beim Aufloesen/Lesen, bei dem
    diese Zusage NICHT gerechtfertigt ist. Treibt den ECHTEN TUI-Spieler-
    einstieg ('l') mit einem injizierten Fehler am GM-Transport."""

    def _run_with_errno(self, errno_value: int):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            _onboard_solo_participant(d, "sniper")
            write_test_profile(d / "run")
            gm = _OSErrorRaisingGm(errno_value)
            printed: list[str] = []
            session = TuiSession(
                onboarding_dir=d / "onboarding", catalog_dir=d / "catalog", participant_id="sniper",
                input_fn=_scripted_input(["l", "Ich pruefe die Lage.", "x"]),
                print_fn=printed.append,
                run_dir=d / "run", states_dir=d / "states", schema_path=_SCHEMA_PATH,
                gm_transport_factory=lambda: gm,
            )
            rc = session.run()
            return rc, printed, gm

    def _assert_no_leak(self, printed):
        joined = "\n".join(printed)
        self.assertNotIn("Traceback", joined)
        self.assertNotIn("File \"", joined)
        self.assertNotIn(_OSErrorRaisingGm._SENSITIVE_PATH, joined, "kein Rohpfad im Terminal.")
        self.assertNotIn("synthetic", joined, "kein roher OSError-strerror-Text im Terminal.")

    def test_enametoolong_gets_unclear_state_message_no_loss_claim_no_retry(self):
        rc, printed, gm = self._run_with_errno(errno.ENAMETOOLONG)
        self.assertEqual(rc, 0, "ein OSError darf die TUI nicht abstuerzen lassen.")
        self._assert_no_leak(printed)
        joined = "\n".join(printed)
        self.assertIn("Abschluss unbestaetigt", joined)
        self.assertIn(f"errno={errno.ENAMETOOLONG}", joined, "numerischer errno muss sichtbar bleiben.")
        self.assertNotIn("kein Datenverlust", joined, "keine Verlustfreiheits-Zusage aus unklarem Zustand.")
        self.assertNotIn("Storage gesperrt", joined, "ENAMETOOLONG ist kein Rechte-/Sperrfehler.")
        self.assertEqual(len(gm.calls), 1, "kein weiterer Versand nach dem unklaren Fehler.")

    def test_eio_gets_unclear_state_message_no_loss_claim_no_retry(self):
        rc, printed, gm = self._run_with_errno(errno.EIO)
        self.assertEqual(rc, 0)
        self._assert_no_leak(printed)
        joined = "\n".join(printed)
        self.assertIn("Abschluss unbestaetigt", joined)
        self.assertIn(f"errno={errno.EIO}", joined)
        self.assertNotIn("kein Datenverlust", joined)
        self.assertEqual(len(gm.calls), 1)

    def test_eacces_keeps_lossless_retry_message_distinct_from_unclear_state(self):
        """Positiv/Bewahren: ein echter Rechte-/Sperrfehler (kein Write
        begonnen) behaelt die bestehende, zutreffende Meldung -- der Fix
        darf diesen bereits korrekten Fall NICHT verschlechtern."""
        rc, printed, gm = self._run_with_errno(errno.EACCES)
        self.assertEqual(rc, 0)
        self._assert_no_leak(printed)
        joined = "\n".join(printed)
        self.assertIn("Storage gesperrt oder keine Schreibrechte", joined)
        self.assertIn("kein Datenverlust", joined)
        self.assertNotIn("Abschluss unbestaetigt", joined)


if __name__ == "__main__":
    unittest.main()
