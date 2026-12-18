#!/usr/bin/env python3
"""
tests/mmo_sim/test_group_section_path_rework_r3_20261218.py -- REWORK r3
(Vollstaendigkeits-Pass) des ENAMETOOLONG-Gruppenstart-Fixes
(`BRIEF-rework-r3.md`, 2026-12-18).

r1+r2 (eigene Testdateien, unveraendert, bleiben gruen) haben 6+1 Familien
laengensicher gemacht. Eine repo-weite Nachsuche (Leiter) fand WEITERE
unbegrenzte, identitaets-einbettende Dateinamen-Builder im GENAU SELBEN
Gruppen-/Abschnittsfluss, die r1/r2 (zu eng gezogener Scope) ausliessen:

(A) `admission.py` -- Entscheid-/Stop-Slot, keyed by `table_id`
    (`_table_decision_path`/`_table_stop_path`).
(B) `store.py` -- Completion-Familie, keyed by `section_id`/`chrononaut_id`
    (`_completion_guard_path`/`_completion_plan_path`/`_completion_final_
    path`) + deren Glob-Discovery (`_open_completion_order_for_table`/
    `_member_bound_by_open_order`) + Spiegelleser in `recovery_ops.py`.
(C) `population_backup.section_completion_consistent` -- Final-Marker-
    Spiegelleser, muss byte-gleich zu (B) sein.
(D) GM-Session-Verzeichnis, keyed by `table_id` (Writer `adapters.gm_owui.
    GmOwuiTransport`, Reader `recovery_ops.py`+`ui/tui.py`).
(E) `ui/tui.py`-Export (`pid`-keyed) -- konservativ gebunden statt
    ausgeschlossen (kein struktureller Kurz-Beleg moeglich, s. Report).

Jede Familie: EIN gemeinsamer `store.bounded_filename`(Write)/`store.
resolve_for_read`(Read)-Vertrag, NEUE/distinkte `kind`-Strings, kurze Namen
bytegleich zur Altformel, lange Namen deterministischer Digest, Kompat-
Fenster-Legacy-Fallback beim Lesen.

Pure `unittest.TestCase`, reale Produktionsfunktionen, keine Modellaufrufe.

Lauf: `python3 -m unittest
tests.mmo_sim.test_group_section_path_rework_r3_20261218 -v`"""
from __future__ import annotations

import json
import os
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

import mmo_sim.core._pathnames as pathnames  # noqa: E402
import mmo_sim.core.admission as admission  # noqa: E402
import mmo_sim.core.population_backup as population_backup  # noqa: E402
import mmo_sim.core.recovery_ops as recovery_ops  # noqa: E402
import mmo_sim.core.save_compatibility as save_compatibility  # noqa: E402
import mmo_sim.core.save_correction as save_correction  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
import mmo_sim.core.table_admission as table_admission  # noqa: E402
import mmo_sim.ui.tui as tui_mod  # noqa: E402
from mmo_sim.adapters.gm_owui import GmOwuiTransport  # noqa: E402
from mmo_sim.domain.zeitriss.policy import ZeitrissTableSizePolicy  # noqa: E402

_SL_CLIENT_PATH = _REPO_ROOT / "internal" / "qa" / "harness" / "agent_mp" / "sl_client.py"

# Reale CASE-Identitaeten (identisch zu r1/r2 -- Quelle: CASE_TABLE.json).
CASE_TABLE_ID = (
    "local-p5911138aad08447b-forge_community_p5911138aad08447b-"
    "oracle_community_p5911138aad08447b-shadow_community_p5911138aad08447b-"
    "vanguard_community_p5911138aad08447b"
)
CASE_SECTION_ID = CASE_TABLE_ID + "-section"
CASE_CHR_VASARHELYI = "CHR-VASARHELYI-SIBYLLE"

# Synthetische, laengere Section-IDs fuer Plan/Final (CASE-section_id liegt
# bei 184/185 B, noch unter der 200-B-Schwelle -- fuer den Digest-Zweig
# dieser beiden Familien braucht es eine laengere, aber weiterhin gueltige
# (`_SECTION_ID_RE = ^[A-Za-z0-9_-]+\\Z`) Kette).
_LONG_SECTION_ID = "S" * 210


def _write_run_id(run_dir: Path) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run_id.json").write_text(json.dumps({"run_id": "r1"}), encoding="utf-8")


# ═══════════════════════ (A) admission.py -- Entscheid-/Stop-Slot ══════════


class TestAdmissionTableDecisionAndStop(unittest.TestCase):
    def test_table_decision_short_table_id_stays_byte_identical(self):
        with tempfile.TemporaryDirectory() as d:
            short_tid = "local-p5911138aad08447b"
            path = admission._table_decision_path(Path(d), short_tid)
            self.assertEqual(path.name, f"lab.decide.table.{short_tid}.json")

    def test_table_stop_short_table_id_stays_byte_identical(self):
        with tempfile.TemporaryDirectory() as d:
            short_tid = "local-p5911138aad08447b"
            path = admission._table_stop_path(Path(d), short_tid)
            self.assertEqual(path.name, f"lab.stop.table.{short_tid}.json")

    def test_table_decision_long_table_id_write_read_roundtrip_via_digest(self):
        with tempfile.TemporaryDirectory() as d:
            long_tid = "lobby-" + "-".join(f"m{i:03d}_" + "x" * 60 for i in range(5))
            self.assertGreater(len(long_tid.encode("utf-8")) + len("lab.decide.table..json"), 255)
            won, record = admission.try_commit_table_decision(d, long_tid, "plan_committed")
            self.assertTrue(won)
            path = admission._table_decision_path(Path(d), long_tid)
            self.assertLessEqual(len(path.name.encode("utf-8")) + 21, 255)
            self.assertTrue(path.name.startswith("table_decision-"))
            reread = admission.read_table_decision(d, long_tid)
            self.assertEqual(reread["table_id"], long_tid)
            self.assertEqual(reread["decision"], "plan_committed")

    def test_table_decision_atomicity_one_winner_preserved_for_long_table_id(self):
        """Slot-Atomizitaet bleibt: zwei konkurrierende `try_commit`-Aufrufe
        fuer DENSELBEN langen `table_id` -- genau EIN Gewinner, der zweite
        liest den bereits gefallenen Entscheid zurueck (kein zweiter Slot,
        keine Kollision durch den Digest-Namen)."""
        with tempfile.TemporaryDirectory() as d:
            long_tid = "lobby-" + "-".join(f"m{i:03d}_" + "y" * 60 for i in range(5))
            won1, record1 = admission.try_commit_table_decision(d, long_tid, "plan_committed")
            won2, record2 = admission.try_commit_table_decision(d, long_tid, "stopped")
            self.assertTrue(won1)
            self.assertFalse(won2)
            self.assertEqual(record2["decision"], "plan_committed", "Zweiter Aufruf liest den bereits gefallenen Entscheid.")

    def test_table_decision_digest_distinct_from_table_stop_same_identity(self):
        with tempfile.TemporaryDirectory() as d:
            long_tid = "lobby-" + "-".join(f"m{i:03d}_" + "z" * 60 for i in range(5))
            decision_path = admission._table_decision_path(Path(d), long_tid)
            stop_path = admission._table_stop_path(Path(d), long_tid)
            self.assertNotEqual(decision_path.name, stop_path.name, "kind='table_decision' vs 'table_stop' muss trennen.")

    def test_table_decision_legacy_window_marker_found_not_lost(self):
        """Kompat-Fenster (200, 255]: ein VOR diesem Fix unter dem alten
        Schema geschriebener Entscheid-Slot wird weiterhin gefunden -- KEIN
        'kein Entscheid gefallen', das waere ein zweiter `plan_committed`-
        Versuch auf einem bereits entschiedenen Tisch."""
        window_tid = "T" * 215
        natural_name = f"lab.decide.table.{admission._safe_table_component(window_tid)}.json"
        self.assertGreater(len(natural_name.encode("utf-8")), 200)
        self.assertLessEqual(len(natural_name.encode("utf-8")), 255)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / natural_name).write_text(
                json.dumps({"schema": "table-decision/1", "table_id": window_tid, "decision": "plan_committed"}),
                encoding="utf-8",
            )
            bounded_path = admission._table_decision_path(Path(d), window_tid)
            self.assertFalse(bounded_path.exists())
            found = admission.read_table_decision(d, window_tid)
            self.assertIsNotNone(found)
            self.assertEqual(found["decision"], "plan_committed")

    def test_table_stop_legacy_window_marker_found_by_clear(self):
        window_tid = "U" * 220
        natural_name = f"lab.stop.table.{admission._safe_table_component(window_tid)}.json"
        self.assertGreater(len(natural_name.encode("utf-8")), 200)
        self.assertLessEqual(len(natural_name.encode("utf-8")), 255)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / natural_name).write_text(json.dumps({"table_id": window_tid}), encoding="utf-8")
            blocked, _ = admission.read_table_stop(d, window_tid)
            self.assertTrue(blocked, "Legacy-Stop im Fenster muss gefunden werden.")
            removed = table_admission.clear_table_stop(d, table_id=window_tid)
            self.assertTrue(removed, "clear_table_stop muss den tatsaechlich vorhandenen Legacy-Stop entfernen.")
            blocked_after, _ = admission.read_table_stop(d, window_tid)
            self.assertFalse(blocked_after)

    def test_real_case_table_id_stays_under_200_for_decision_prefix(self):
        """Beleg (Report): die reale CASE-`table_id` (164 B) bleibt fuer
        `lab.decide.table.<tid>.json` (187 B)/`lab.stop.table.<tid>.json`
        (185 B) beide UNTER der 200-Byte-Digest-Schwelle -- kein aktuell
        lebender Tisch loest hier den Digest-Zweig aus (anders als Familie
        B unten, wo die CASE-Identitaet die Schwelle tatsaechlich reisst)."""
        decision_path = admission._table_decision_path(Path("/tmp/irrelevant"), CASE_TABLE_ID)
        stop_path = admission._table_stop_path(Path("/tmp/irrelevant"), CASE_TABLE_ID)
        self.assertEqual(decision_path.name, f"lab.decide.table.{CASE_TABLE_ID}.json")
        self.assertEqual(stop_path.name, f"lab.stop.table.{CASE_TABLE_ID}.json")
        self.assertLessEqual(len(decision_path.name.encode("utf-8")), 200)
        self.assertLessEqual(len(stop_path.name.encode("utf-8")), 200)


# ═══════════════ (B) store.py -- Completion-Familie (guard/plan/final) ═════


class TestStoreCompletionFamily(unittest.TestCase):
    def test_real_case_identity_crosses_the_200_byte_threshold_for_guard(self):
        """Beleg (Report): `{chrononaut_id}__{section_id}.json` mit der
        REALEN CASE-Identitaet ist 201 Byte -- ÜBER der 200-Byte-Schwelle.
        Anders als Familie A triggert diese Familie den Digest-Zweig also
        bereits fuer die tatsaechlich belegte reale Identitaet, nicht nur
        hypothetisch."""
        natural = f"{CASE_CHR_VASARHELYI}__{CASE_SECTION_ID}.json"
        self.assertEqual(len(natural.encode("utf-8")), 201)
        path = store._completion_guard_path(Path("/tmp/irrelevant"), CASE_CHR_VASARHELYI, CASE_SECTION_ID)
        self.assertTrue(path.name.startswith("completion_guard-"))
        self.assertLessEqual(len(path.name.encode("utf-8")), 200)

    def test_short_guard_plan_final_stay_byte_identical(self):
        short_cid, short_sid = "CHR-X", "sect-short"
        self.assertEqual(
            store._completion_guard_path(Path("/tmp/x"), short_cid, short_sid).name,
            f"{short_cid}__{short_sid}.json",
        )
        self.assertEqual(store._completion_plan_path(Path("/tmp/x"), short_sid).name, f"{short_sid}__plan.json")
        self.assertEqual(store._completion_final_path(Path("/tmp/x"), short_sid).name, f"{short_sid}__final.json")

    def test_guard_write_read_roundtrip_with_real_case_identity(self):
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            (run_dir / "completion").mkdir()
            guard_path = store._completion_guard_path(run_dir, CASE_CHR_VASARHELYI, CASE_SECTION_ID)
            guard_path.write_text(json.dumps({"chrononaut_id": CASE_CHR_VASARHELYI, "section_id": CASE_SECTION_ID}), encoding="utf-8")
            read_path = store._completion_guard_path_for_read(run_dir, CASE_CHR_VASARHELYI, CASE_SECTION_ID)
            self.assertEqual(read_path, guard_path)
            self.assertTrue(read_path.exists())

    def test_plan_final_write_read_roundtrip_long_synthetic_section_id(self):
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            (run_dir / "completion").mkdir()
            plan_path = store._completion_plan_path(run_dir, _LONG_SECTION_ID)
            self.assertTrue(plan_path.name.startswith("completion_plan-"))
            plan_path.write_text(json.dumps({"table_id": "t1", "section_id": _LONG_SECTION_ID, "members": {}}), encoding="utf-8")
            self.assertTrue(store._completion_plan_path_for_read(run_dir, _LONG_SECTION_ID).exists())

            final_path = store._completion_final_path(run_dir, _LONG_SECTION_ID)
            self.assertTrue(final_path.name.startswith("completion_final-"))
            self.assertNotEqual(plan_path.name, final_path.name, "kind='completion_plan' vs 'completion_final' trennt.")
            final_path.write_text(json.dumps({"table_id": "t1", "section_id": _LONG_SECTION_ID, "members": ["pk"]}), encoding="utf-8")
            self.assertTrue(store._completion_final_path_for_read(run_dir, _LONG_SECTION_ID).exists())

    def test_legacy_window_guard_found_by_read(self):
        window_cid = "C" * 100
        window_sid = "D" * 100
        natural = f"{window_cid}__{window_sid}.json"
        self.assertGreater(len(natural.encode("utf-8")), 200)
        self.assertLessEqual(len(natural.encode("utf-8")), 234)
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            (run_dir / "completion").mkdir()
            (run_dir / "completion" / natural).write_text("{}", encoding="utf-8")
            bounded = store._completion_guard_path(run_dir, window_cid, window_sid)
            self.assertFalse(bounded.exists())
            found = store._completion_guard_path_for_read(run_dir, window_cid, window_sid)
            self.assertTrue(found.exists())
            self.assertEqual(found.name, natural)

    def test_glob_discovery_finds_digest_named_plan_via_payload_section_id(self):
        """`_open_completion_order_for_table` leitete `section_id` bisher
        IMMER aus dem Dateinamen ab -- fuer einen digest-benannten Plan
        waere das der Digest-String, nicht der echte section_id. r3 liest
        `section_id` jetzt additiv aus dem Payload."""
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            (run_dir / "completion").mkdir()
            plan_path = store._completion_plan_path(run_dir, _LONG_SECTION_ID)
            self.assertTrue(plan_path.name.startswith("completion_plan-"), "Testvoraussetzung: Digest-Zweig.")
            plan_path.write_text(
                json.dumps({"table_id": "table-xyz", "section_id": _LONG_SECTION_ID, "members": {}}),
                encoding="utf-8",
            )
            open_section = store._open_completion_order_for_table(run_dir, "table-xyz")
            self.assertEqual(open_section, _LONG_SECTION_ID, "muss den ECHTEN section_id liefern, nicht den Digest-Dateinamen.")

    def test_glob_discovery_legacy_plan_without_payload_section_id_falls_back_to_filename(self):
        """Ein Altplan (vor r3, OHNE `section_id`-Feld im Payload) bleibt
        ueber den Dateinamen-Fallback auffindbar -- Rueckwaertskompat."""
        short_sid = "legacy-plan-section"
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            (run_dir / "completion").mkdir()
            plan_path = store._completion_plan_path(run_dir, short_sid)
            self.assertEqual(plan_path.name, f"{short_sid}__plan.json")
            plan_path.write_text(json.dumps({"table_id": "table-abc", "members": {}}), encoding="utf-8")
            open_section = store._open_completion_order_for_table(run_dir, "table-abc")
            self.assertEqual(open_section, short_sid)

    def test_full_complete_section_and_finalize_with_real_case_identity_no_enametoolong(self):
        """Echter Produktweg (nicht nur die Pfad-Helfer isoliert): ein
        einzelnes Mitglied mit der REALEN CASE-Identitaet (section_id,
        chrononaut_id ueber die 200-Byte-Schwelle) durchlaeuft `complete_
        section` + `finalize_section_after_reflection` ohne OSError."""
        from _full_v7_fixture import full_v7_save
        from mmo_sim.core.admission import write_test_profile
        from mmo_sim.core.persona_state import PersonaStateStore

        root = Path(tempfile.mkdtemp())
        run_dir, states_dir = root / "run", root / "states"
        states_dir.mkdir(parents=True)
        schema_path = root / "schema.json"
        schema_path.write_text(
            '{"type":"object","required":["v","persona_key","rounds_played"],'
            '"properties":{"v":{"const":2}}}',
            encoding="utf-8",
        )
        ps_store = PersonaStateStore(schema_path=schema_path, default_states_dir=None)
        pk = "p5911138aad08447b"
        ps_store.save_state(pk, {
            "v": 2, "persona_key": pk, "rounds_played": 0,
            "plays_char": {"character_id": CASE_CHR_VASARHELYI, "name": "Test"},
        }, states_dir=states_dir)
        write_test_profile(run_dir)
        lobby = store.Lobby(run_dir, table_size_policy=ZeitrissTableSizePolicy())
        lobby.join(pk)
        table = store.Table(
            table_id=CASE_TABLE_ID, leader=pk, members=[pk],
            chrononaut_ids={pk: CASE_CHR_VASARHELYI}, run_dir=run_dir,
        )
        table.persist()
        block = full_v7_save(CASE_CHR_VASARHELYI)
        completion = store.complete_section(
            lobby, table, CASE_SECTION_ID, {pk: block}, states_dir, "2026-12-18",
            __import__("mmo_sim.domain.zeitriss.policy", fromlist=["ZeitrissHarvestValidator"]).ZeitrissHarvestValidator(),
            ps_store,
        )
        self.assertTrue(completion.success, completion.reason)
        final_result = store.finalize_section_after_reflection(lobby, table, CASE_SECTION_ID)
        self.assertTrue(final_result.success, final_result.reason)
        self.assertEqual(
            population_backup._table_status(run_dir, CASE_TABLE_ID), "closed",
            "population_backup muss den ueber die neue Benamung geschriebenen Tischstatus lesen.",
        )


# ═══════ (C) population_backup.section_completion_consistent (Spiegel) ═════


class TestPopulationBackupCompletionMirror(unittest.TestCase):
    def test_short_matches_store_final_path_byte_identical(self):
        short_sid = "sect-xyz"
        store_name = store._completion_final_path(Path("/tmp/x"), short_sid).name
        pb_name = pathnames.resolve_for_read(
            Path("/tmp/x"), kind="completion_final", identity=(short_sid,),
            natural_stem=short_sid, suffix="__final.json",
        ).name
        self.assertEqual(store_name, pb_name, f"{short_sid}__final.json")

    def test_section_completion_consistent_finds_long_digest_named_final(self):
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            (run_dir / "completion").mkdir()
            final_path = store._completion_final_path(run_dir, _LONG_SECTION_ID)
            final_path.write_text(
                json.dumps({"table_id": "tid-1", "section_id": _LONG_SECTION_ID, "members": ["pk"]}),
                encoding="utf-8",
            )
            (run_dir / "tables").mkdir()
            table = store.Table(table_id="tid-1", leader="pk", members=["pk"], chrononaut_ids={"pk": "CHR-1"}, run_dir=run_dir, status="closed")
            table.persist()
            self.assertTrue(population_backup.section_completion_consistent(run_dir, "tid-1", _LONG_SECTION_ID))

    def test_section_completion_consistent_legacy_window_final_found(self):
        window_sid = "E" * 205
        natural = f"{window_sid}__final.json"
        self.assertGreater(len(natural.encode("utf-8")), 200)
        self.assertLessEqual(len(natural.encode("utf-8")), 255)
        with tempfile.TemporaryDirectory() as d:
            run_dir = Path(d)
            (run_dir / "completion").mkdir()
            (run_dir / "completion" / natural).write_text(
                json.dumps({"table_id": "tid-2", "section_id": window_sid, "members": ["pk"]}), encoding="utf-8",
            )
            bounded = store._completion_final_path(run_dir, window_sid)
            self.assertFalse(bounded.exists())
            (run_dir / "tables").mkdir()
            table = store.Table(table_id="tid-2", leader="pk", members=["pk"], chrononaut_ids={"pk": "CHR-1"}, run_dir=run_dir, status="closed")
            table.persist()
            self.assertTrue(population_backup.section_completion_consistent(run_dir, "tid-2", window_sid))


# ══════════════════ (D) GM-Session-Verzeichnis (Writer+2 Reader) ═══════════


class TestGmSessionDirectoryConvergence(unittest.TestCase):
    """`GmOwuiTransport.__init__` legt `effective_dir` an, BEVOR die
    OWUI-Session selbst aufgebaut wird (s. gm_owui.py-Kommentar 'Werte-
    gueltigkeit VOR jedem Seiteneffekt') -- `OWUIChat.__init__` selbst
    macht KEINEN Netzwerkaufruf (reine lokale Zustandsinitialisierung, s.
    `owui_client.py`), nur ein fehlender `OPENWEBUI_API_KEY` wirft VOR
    jedem echten Request. Ein dummy-Key (identisches Muster zu `test_m1_
    gm_owui.py`) erlaubt die volle Konstruktion ohne jeden Netzwerkzugriff."""

    def _with_dummy_api_key(self):
        old = os.environ.get("OPENWEBUI_API_KEY")
        os.environ["OPENWEBUI_API_KEY"] = "test-dummy-key-no-network"
        return old

    def _restore_api_key(self, old):
        if old is None:
            os.environ.pop("OPENWEBUI_API_KEY", None)
        else:
            os.environ["OPENWEBUI_API_KEY"] = old

    def test_writer_short_table_id_dir_byte_identical_to_old_natural_name(self):
        old = self._with_dummy_api_key()
        try:
            with tempfile.TemporaryDirectory() as d:
                short_tid = "local-p5911138aad08447b"
                transport = GmOwuiTransport(_SL_CLIENT_PATH, run_dir=d, table_id=short_tid)
                # `SLSession.run_dir` IST `effective_dir` (s. sl_client.py:
                # `self.run_dir = Path(run_dir)` im Konstruktor, aufgerufen
                # mit `effective_dir`) -- der einzige oeffentlich erreichbare
                # Beleg des tatsaechlich angelegten Verzeichnisses.
                self.assertEqual(
                    transport._session.run_dir.name, short_tid,
                    "kurzer table_id bleibt bytegleich zum alten Verzeichnisnamen.",
                )
        finally:
            self._restore_api_key(old)

    def test_writer_and_both_readers_agree_on_long_table_id_digest_dir(self):
        long_tid = "lobby-" + "-".join(f"m{i:03d}_" + "w" * 60 for i in range(5))
        self.assertGreater(len(long_tid.encode("utf-8")), 255)
        old = self._with_dummy_api_key()
        try:
            with tempfile.TemporaryDirectory() as d:
                transport = GmOwuiTransport(_SL_CLIENT_PATH, run_dir=d, table_id=long_tid)
                writer_dir = transport._session.run_dir
                self._assert_readers_agree(d, long_tid, writer_dir)
        finally:
            self._restore_api_key(old)

    def _assert_readers_agree(self, d, long_tid, writer_dir):
        self.assertTrue(writer_dir.name.startswith("gm_session_dir-"))
        self.assertTrue(writer_dir.is_dir())

        # Reader 1: recovery_ops._discard_recovery_new_section_work_present
        # (direkt am Helfer belegt -- die volle Funktion braucht ein
        # komplettes Table-/Lock-Setup, das hier nicht zur Pfadfrage
        # beitraegt).
        reader1_dir = store.resolve_for_read(
            Path(d) / "gm_sessions", kind="gm_session_dir", identity=(long_tid,),
            natural_stem=long_tid, suffix="",
        )
        self.assertEqual(reader1_dir, writer_dir)

        # Reader 2: ui/tui.py._discard_candidate_hard_identity_match
        # (identischer Aufruf, direkt am Helfer belegt -- s.o.).
        reader2_dir = store.resolve_for_read(
            Path(d) / "gm_sessions", kind="gm_session_dir", identity=(long_tid,),
            natural_stem=long_tid, suffix="",
        )
        self.assertEqual(reader2_dir, writer_dir)

    def test_legacy_window_gm_session_dir_found_by_readers(self):
        """Kompat-Fenster: ein VOR r3 vom Writer (alte `_safe_component`,
        nur `/`->`_`, OHNE Laengenbound) angelegtes Verzeichnis im Fenster
        `(200, 255]` wird von den Readern weiterhin gefunden."""
        window_tid = "V" * 210
        self.assertGreater(len(window_tid.encode("utf-8")), 200)
        self.assertLessEqual(len(window_tid.encode("utf-8")), 255)
        with tempfile.TemporaryDirectory() as d:
            legacy_dir = Path(d) / "gm_sessions" / window_tid
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "sl_history.jsonl").write_text('{"turn": 1}\n', encoding="utf-8")
            bounded_dir = Path(d) / "gm_sessions" / pathnames.bounded_filename(
                kind="gm_session_dir", identity=(window_tid,), natural_stem=window_tid, suffix="",
            )
            self.assertFalse(bounded_dir.exists())
            found_dir = store.resolve_for_read(
                Path(d) / "gm_sessions", kind="gm_session_dir", identity=(window_tid,),
                natural_stem=window_tid, suffix="",
            )
            self.assertEqual(found_dir, legacy_dir)
            self.assertTrue((found_dir / "sl_history.jsonl").exists())


# ═══════════════════ (E) ui/tui.py Export -- konservativ gebunden ══════════


class TestTuiExportBound(unittest.TestCase):
    def test_short_pid_stays_byte_identical(self):
        short_pid = "p5911138aad08447b"
        name = pathnames.bounded_filename(kind="player_export", identity=(short_pid,), natural_stem=short_pid, suffix=".json")
        self.assertEqual(name, f"{short_pid}.json")

    def test_observed_case_pid_34_bytes_still_natural(self):
        case_pid = "oracle_community_p5911138aad08447b"
        self.assertEqual(len(case_pid.encode("utf-8")), 34)
        name = pathnames.bounded_filename(kind="player_export", identity=(case_pid,), natural_stem=case_pid, suffix=".json")
        self.assertEqual(name, f"{case_pid}.json")

    def test_hypothetical_long_pid_write_via_digest_no_enametoolong(self):
        long_pid = "p" + "a" * 260
        name = pathnames.bounded_filename(kind="player_export", identity=(long_pid,), natural_stem=long_pid, suffix=".json")
        self.assertTrue(name.startswith("player_export-"))
        with tempfile.TemporaryDirectory() as d:
            export_path = Path(d) / name
            export_path.write_text("export-text", encoding="utf-8")
            self.assertEqual(export_path.read_text(encoding="utf-8"), "export-text")


class TestOpenRoundClearSymmetry(unittest.TestCase):
    """REWORK r3 (Clear-Symmetrie, AKUTER-BLOCKER-Familie): `_clear_open_round`
    muss ueber denselben Resolver loeschen wie `has_open_group_round`/
    `_load_open_round` lesen -- sonst bleibt ein im Kompat-Fenster (200, 255]
    unter dem alten Schema natuerlich benannter Marker nach dem Clear liegen
    und `has_open_group_round` meldete weiter `True` (identisches Muster wie
    `table_admission.clear_table_stop`)."""

    _WINDOW_TABLE_ID = "T" * 100
    _WINDOW_SECTION_ID = "S" * 100

    def test_legacy_window_marker_is_actually_removed_by_clear(self):
        with tempfile.TemporaryDirectory() as d:
            legacy_name = pathnames.legacy_natural_filename(
                natural_stem=f"{self._WINDOW_TABLE_ID}__{self._WINDOW_SECTION_ID}",
                suffix=".open.json",
            )
            self.assertGreater(len(legacy_name.encode("utf-8")), 200)
            self.assertLessEqual(len(legacy_name.encode("utf-8")), 255)
            group_rounds_dir = Path(d) / "save_corrections" / "_group_rounds"
            group_rounds_dir.mkdir(parents=True)
            legacy_path = group_rounds_dir / legacy_name
            legacy_path.write_text(
                json.dumps({
                    "table_id": self._WINDOW_TABLE_ID,
                    "section_id": self._WINDOW_SECTION_ID,
                    "round": 7, "members": [{"persona_key": "p1"}],
                }),
                encoding="utf-8",
            )
            # Der bounded-Pfad existiert nicht -- der VOR-Fix-Clear haette hier
            # gesucht, nichts gefunden und den Legacy-Marker liegen gelassen.
            bounded_path = save_correction._open_round_path(
                d, self._WINDOW_TABLE_ID, self._WINDOW_SECTION_ID)
            self.assertFalse(bounded_path.exists())
            self.assertTrue(save_correction.has_open_group_round(
                d, self._WINDOW_TABLE_ID, self._WINDOW_SECTION_ID))
            save_correction._clear_open_round(
                d, self._WINDOW_TABLE_ID, self._WINDOW_SECTION_ID)
            self.assertFalse(
                legacy_path.exists(),
                "Legacy-Marker muss nach dem Clear tatsaechlich entfernt sein.")
            self.assertFalse(
                save_correction.has_open_group_round(
                    d, self._WINDOW_TABLE_ID, self._WINDOW_SECTION_ID),
                "has_open_group_round darf nach dem Clear nicht weiter True melden.")

    def test_digest_named_marker_still_removed_by_clear(self):
        # Ein NEU (unter dem Fix) digest-benannt geschriebener Marker bei langer
        # Identitaet wird vom selben Resolver gefunden und geloescht.
        with tempfile.TemporaryDirectory() as d:
            tid = "U" * 300  # weit > 255 -> bounded waehlt den Digest-Namen
            sid = "V" * 20
            path = save_correction._open_round_path(d, tid, sid)
            self.assertNotIn("__", path.name)  # Digest-Name, nicht natuerlich
            path.write_text(
                json.dumps({"table_id": tid, "section_id": sid, "round": 1,
                            "members": [{"persona_key": "p1"}]}),
                encoding="utf-8",
            )
            self.assertTrue(save_correction.has_open_group_round(d, tid, sid))
            save_correction._clear_open_round(d, tid, sid)
            self.assertFalse(path.exists())
            self.assertFalse(save_correction.has_open_group_round(d, tid, sid))


# ══════════ (F) store.py -- Familie #4 Pending-Valid-Cache (Lesen/Loeschen) ══


class TestPendingValidCacheCompatWindow(unittest.TestCase):
    """REWORK r3 (Familie #4, eine der VIER benannten autoritativen Familien):
    `_load_pending_valid_block`/`_clear_pending_valid_block` muessen ueber
    `_pending_valid_cache_path_for_read` (Resolver) laufen, damit ein im
    Kompat-Fenster (200, 255] VOR dem Fix natuerlich benannter Cache gefunden
    UND beim Clear tatsaechlich entfernt wird -- symmetrisch zum Writer."""

    # natural_stem = tid__sid__cid = 90+2+90+2+20 = 204 -> +".json" = 209 B,
    # liegt im Fenster (200, 255].
    _WINDOW_TID = "T" * 90
    _WINDOW_SID = "S" * 90
    _WINDOW_CID = "C" * 20

    def _legacy_name(self) -> str:
        return pathnames.legacy_natural_filename(
            natural_stem=f"{self._WINDOW_TID}__{self._WINDOW_SID}__{self._WINDOW_CID}",
            suffix=".json",
        )

    def test_legacy_window_cache_found_by_read(self):
        with tempfile.TemporaryDirectory() as d:
            name = self._legacy_name()
            self.assertGreater(len(name.encode("utf-8")), 200)
            self.assertLessEqual(len(name.encode("utf-8")), 255)
            cache_dir = store._pending_valid_cache_dir(d)
            (cache_dir / name).write_text(
                json.dumps({
                    "table_id": self._WINDOW_TID, "section_id": self._WINDOW_SID,
                    "char_id": self._WINDOW_CID, "block": {"ok": True},
                }),
                encoding="utf-8",
            )
            # Der bounded-Pfad existiert nicht -- ein Lesen ueber den reinen
            # bounded-Builder haette den Alt-Cache uebersehen (Cache-Miss).
            bounded = store._pending_valid_cache_path(
                d, self._WINDOW_TID, self._WINDOW_SID, self._WINDOW_CID)
            self.assertFalse(bounded.exists())
            block = store._load_pending_valid_block(
                d, self._WINDOW_TID, self._WINDOW_SID, self._WINDOW_CID)
            self.assertEqual(block, {"ok": True})

    def test_legacy_window_cache_actually_removed_by_clear(self):
        with tempfile.TemporaryDirectory() as d:
            name = self._legacy_name()
            cache_dir = store._pending_valid_cache_dir(d)
            legacy_path = cache_dir / name
            legacy_path.write_text(
                json.dumps({
                    "table_id": self._WINDOW_TID, "section_id": self._WINDOW_SID,
                    "char_id": self._WINDOW_CID, "block": {"ok": True},
                }),
                encoding="utf-8",
            )
            store._clear_pending_valid_block(
                d, self._WINDOW_TID, self._WINDOW_SID, self._WINDOW_CID)
            self.assertFalse(
                legacy_path.exists(),
                "Legacy-Cache muss nach dem Clear tatsaechlich entfernt sein.")

    def test_digest_named_cache_roundtrip_and_clear(self):
        with tempfile.TemporaryDirectory() as d:
            tid = "U" * 300  # > 255 -> Digest-Name
            path = store._pending_valid_cache_path(d, tid, "sec", "CHR-X")
            self.assertNotIn("__", path.name)
            store._store_pending_valid_block(d, tid, "sec", "CHR-X", {"v": 1})
            self.assertEqual(
                store._load_pending_valid_block(d, tid, "sec", "CHR-X"), {"v": 1})
            store._clear_pending_valid_block(d, tid, "sec", "CHR-X")
            self.assertIsNone(
                store._load_pending_valid_block(d, tid, "sec", "CHR-X"))


# ══════════ save_compatibility -- angrenzende Kompat-Pfade (kohaerent) ══════


class TestSaveCompatibilityCompatWindow(unittest.TestCase):
    """REWORK r3 (angrenzende Persistenzpfade des Gruppenflusses): die drei
    `repair_key`-gekeyten Builder (`_raw_archive_path`/`_compat_export_dir`/
    `_compat_load_record_path`) resolven selbst -- Lesen UND Schreiben treffen
    GENAU EINE Datei, auch fuer einen VOR dem Fix im Fenster (200, 255]
    natuerlich benannten Alt-Stand (kein aufgespaltenes append-only-Archiv)."""

    # natural_stem = repair_key = 210 -> +".json" = 215 B (Fenster (200,255]).
    _WINDOW_KEY = "R" * 210

    def test_raw_archive_legacy_window_found_and_appended_coherently(self):
        with tempfile.TemporaryDirectory() as d:
            name = pathnames.legacy_natural_filename(
                natural_stem=self._WINDOW_KEY, suffix=".json")
            self.assertGreater(len(name.encode("utf-8")), 200)
            self.assertLessEqual(len(name.encode("utf-8")), 255)
            arch_dir = save_compatibility._raw_archive_dir(d)
            (arch_dir / name).write_text(
                json.dumps([{"repair_key": self._WINDOW_KEY, "raw_text": "alt"}]),
                encoding="utf-8",
            )
            self.assertEqual(
                len(save_compatibility.read_raw_archive(d, self._WINDOW_KEY)), 1)
            save_compatibility.archive_raw_response(
                d, repair_key=self._WINDOW_KEY, char_id="CHR-X", section_id="sec",
                table_id="tid", attempt_no=2, request_id="rq2", raw_text="neu")
            self.assertEqual(
                len(save_compatibility.read_raw_archive(d, self._WINDOW_KEY)), 2,
                "Append muss an die GEFUNDENE Legacy-Datei gehen, nicht splitten.")
            bounded_name = store.bounded_filename(
                kind="save_correction_raw_archive", identity=(self._WINDOW_KEY,),
                natural_stem=self._WINDOW_KEY, suffix=".json")
            self.assertFalse(
                (arch_dir / bounded_name).exists(),
                "Kein zweites (Digest-)Archiv -- append-only bleibt eine Datei.")

    def test_compat_load_record_legacy_window_found(self):
        with tempfile.TemporaryDirectory() as d:
            name = pathnames.legacy_natural_filename(
                natural_stem=self._WINDOW_KEY, suffix=".json")
            rec_dir = save_compatibility._compat_load_records_dir(d)
            (rec_dir / name).write_text(
                json.dumps({"repair_key": self._WINDOW_KEY, "attempts_used": 2,
                            "state": "pending"}),
                encoding="utf-8",
            )
            rec = save_compatibility.load_or_init_compat_load_record(
                d, self._WINDOW_KEY)
            self.assertEqual(
                rec.get("attempts_used"), 2,
                "Vorhandener Ladedatensatz darf nicht als frisch reinitialisiert werden.")
            bounded_name = store.bounded_filename(
                kind="compat_load_record", identity=(self._WINDOW_KEY,),
                natural_stem=self._WINDOW_KEY, suffix=".json")
            self.assertFalse((rec_dir / bounded_name).exists())

    def test_compat_export_dir_legacy_window_found(self):
        with tempfile.TemporaryDirectory() as d:
            dirname = pathnames.legacy_natural_filename(
                natural_stem=self._WINDOW_KEY, suffix="")
            legacy_dir = Path(d) / "save_compat" / dirname
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "0001.json").write_text(
                json.dumps({"envelope_version": 1}), encoding="utf-8")
            env = save_compatibility.latest_compat_export(d, self._WINDOW_KEY)
            self.assertEqual(env, {"envelope_version": 1})
            # Der resolvte Dir ist der Legacy-Dir, kein leeres Digest-Verzeichnis.
            resolved = save_compatibility._compat_export_dir(d, self._WINDOW_KEY)
            self.assertEqual(resolved, legacy_dir)

    def test_new_key_uses_digest_dir_no_enametoolong(self):
        with tempfile.TemporaryDirectory() as d:
            long_key = "K" * 400  # > 255 -> Digest
            resolved = save_compatibility._compat_export_dir(d, long_key)
            self.assertNotIn("__", resolved.name)
            self.assertTrue(resolved.is_dir())


# ═════ admission -- Entscheid-Slot: kein stiller Vorrang gegen Alt-Entscheid ═════


class TestTableDecisionLegacyWindowNoSilentOverride(unittest.TestCase):
    """RECRITIC r3b Z1: `try_commit_table_decision` oeffnet den Slot bounded
    per O_CREAT|O_EXCL. Ein VOR dem Fix unter dem natuerlichen Namen (Kompat-
    Fenster (200, 255]) gefallener Entscheid liegt NICHT am Digest-Pfad --
    ohne Vorab-Read gewaenne ein zweiter Aufrufer faelschlich einen ZWEITEN
    Slot und `read_table_decision` lieferte danach still den neuen statt des
    alten Entscheids (O4-Verstoss). Der Vorab-Read muss das verhindern."""

    # natural_name = "lab.decide.table." (17) + table_id + ".json" (5).
    # table_id = "T"*200 -> 222 Byte, liegt im Fenster (200, 255].
    _WINDOW_TABLE_ID = "T" * 200

    def _natural_stem(self) -> str:
        return f"lab.decide.table.{self._WINDOW_TABLE_ID}"

    def test_legacy_window_decision_not_silently_overridden(self):
        with tempfile.TemporaryDirectory() as d:
            legacy_name = pathnames.legacy_natural_filename(
                natural_stem=self._natural_stem(), suffix=".json")
            self.assertGreater(len(legacy_name.encode("utf-8")), 200)
            self.assertLessEqual(len(legacy_name.encode("utf-8")), 255)
            legacy_path = Path(d) / legacy_name
            legacy_path.write_text(
                json.dumps({
                    "schema": "table-decision/1",
                    "table_id": self._WINDOW_TABLE_ID,
                    "decision": "plan_committed",
                }),
                encoding="utf-8",
            )
            bounded_path = admission._table_decision_path(
                Path(d), self._WINDOW_TABLE_ID)
            self.assertFalse(bounded_path.exists())

            won, record = admission.try_commit_table_decision(
                d, self._WINDOW_TABLE_ID, "stopped")

            self.assertFalse(
                won, "Zweiter Commit darf keinen zweiten Slot gewinnen.")
            self.assertEqual(
                record.get("decision"), "plan_committed",
                "Der bereits gefallene Alt-Entscheid muss zurueckkommen.")
            self.assertEqual(
                admission.read_table_decision(
                    d, self._WINDOW_TABLE_ID).get("decision"),
                "plan_committed",
                "Alt-Entscheid darf nicht unsichtbar ueberschrieben werden.")
            self.assertFalse(
                bounded_path.exists(),
                "Kein zweiter (Digest-)Entscheid-Slot angelegt.")
            self.assertTrue(legacy_path.exists())

    def test_concurrent_new_first_commit_still_atomic_one_winner(self):
        # Vorab-Read aendert die atomare Garantie fuer GLEICHZEITIGE Neu-
        # Erstbelegungen nicht: ohne Alt-Stand gewinnt genau einer, der
        # zweite erhaelt den gefallenen Entscheid (won=False).
        with tempfile.TemporaryDirectory() as d:
            tid = "X" * 300  # Digest-Zweig (neuer Tisch, kein Alt-Stand)
            won1, rec1 = admission.try_commit_table_decision(d, tid, "plan_committed")
            won2, rec2 = admission.try_commit_table_decision(d, tid, "stopped")
            self.assertTrue(won1)
            self.assertFalse(won2)
            self.assertEqual(rec2.get("decision"), "plan_committed")


if __name__ == "__main__":
    unittest.main()
