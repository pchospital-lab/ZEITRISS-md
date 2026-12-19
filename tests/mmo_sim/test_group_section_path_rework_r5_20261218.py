#!/usr/bin/env python3
"""
tests/mmo_sim/test_group_section_path_rework_r5_20261218.py -- REWORK r5
(Nachzug-Pruefung PR #3329, Vera-NO-GO auf dem r2-Baum, `worker/vera-r2-
report.md`): verankert die zwei bestaetigten Restbefunde als echte Repo-
native `unittest`-Faelle -- vorher existierten die schaerfsten Szenarien NUR
extern in `inbox/offline/probe.py` (nicht Teil des Repos, keine CI-
Regressionsabsicherung).

(F1-Rest) SIBYLLE-v1-Fallback bei GANZ ENTFERNTER Live-Referenz: `store.
_completion_guard_is_consistent` prueft die Sequenz-/Run-Bindung (Check #2)
bisher NUR, wenn `published_ref` angegeben ist (`if published_ref is not
None:`) -- ein Resume-Aufrufer uebergibt aber IMMER `plan_entry`, waehrend
`published_ref` ein reines `identity_states[pk].get(_CURRENT_SAVE_REF_
FIELD)` ist. Fehlt das Feld im Live-State GANZ (statt nur auf eine aeltere
Version zurueckgesetzt zu sein), ist das Ergebnis `None` -- ununterscheidbar
von "Aufrufer will bewusst keine Bindung" (Finalize-Pfad) und die Pruefung
faellt wieder auf Identitaet+Hash allein zurueck (der dokumentierte v1-
Fallback). Verankert sowohl die ROT-vor-Fix/GRUEN-nach-Fix-Regression (a)
als auch den bereits VOR diesem Nachzug korrekt behandelten Nachbarfall
"Ref auf aeltere, aber valide Version zurueckgesetzt" (b, `resume_old_ref`),
der bisher ebenfalls nur extern (Probe) belegt war.

(F3-Rest) GM-Historie: ein leerer bounded-Digest-Ordner neben einer echten
natuerlichen Legacy-`sl_history.jsonl` darf die einzige echte Historie
NICHT verdecken; tragen BEIDE Kandidaten echte (widerspruechliche) Historie,
haelt die Konstruktion mit `AmbiguousLegacyStateError` (c).

Pure `unittest.TestCase`, reale Produktionsfunktionen (`core.store.
complete_section`/`finalize_section_after_reflection`/`adapters.gm_owui.
GmOwuiTransport`), Offline-Doubles (kein Modellaufruf). Synthetische
Identitaeten -- `leader_pk`/`guest_pk`/`chrono-leader`/`chrono-guest` sind
dieselben rein synthetischen Platzhalter wie in `_section_completion_
resume_fixtures.py`, keine neue reale ID."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import mmo_sim.adapters.gm_owui as gm_owui  # noqa: E402
import mmo_sim.core._pathnames as pathnames  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
from mmo_sim.domain.zeitriss.policy import ZeitrissHarvestValidator  # noqa: E402

from _section_completion_resume_fixtures import (  # noqa: E402
    build_two_member_table, make_env, save_block,
)


# ══════════ (a)/(b): F1-Rest -- SIBYLLE-v1-Fallback bei entfernter Ref ══════


class TestCompletionGuardBlindToMissingLiveRef(unittest.TestCase):
    """(a) Befund-1-Regression: eine intern konsistente Completed-Guard-
    Datei + ein Live-State, dessen `current_save_version` GANZ ENTFERNT
    wurde (statt nur auf eine aeltere Version zurueckgesetzt), darf NIE zu
    einem gemeldeten Erfolg fuehren -- `complete_section`s Resume-Pfad muss
    `success=False` (HOLD) liefern, OHNE die betroffene Version/den Guard
    anzufassen und OHNE das Mitglied als `members_completed` zu melden."""

    def _resume_scenario(self, *, corrupt_ref: bool):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        env = make_env(Path(d.name))
        lobby, table, ps_store = build_two_member_table(env, table_id="t-f1rest-a")
        validator = ZeitrissHarvestValidator()
        leader_save = save_block("chrono-leader")
        guest_save = save_block("chrono-guest")

        first = store.complete_section(
            lobby, table, "sec-f1rest-a",
            {"leader_pk": leader_save, "guest_pk": guest_save},
            env.states_dir, "2026-12-18", validator, ps_store,
        )
        self.assertTrue(first.success, first.reason)
        self.assertEqual(sorted(first.members_completed), ["guest_pk", "leader_pk"])

        guard_path = store._completion_guard_path_for_read(env.run_dir, table.chrononaut_ids["guest_pk"], "sec-f1rest-a")
        self.assertTrue(guard_path.exists())
        guard_bytes_before = guard_path.read_bytes()
        version_path = env.run_dir / store.json.loads(guard_bytes_before)["save_path"]
        version_bytes_before = version_path.read_bytes()
        direct_path = env.run_dir / store.json.loads(guard_bytes_before)["current_save_path"]
        direct_bytes_before = direct_path.read_bytes()

        if corrupt_ref:
            state = ps_store.load_state("guest_pk", states_dir=env.states_dir)
            self.assertIn("current_save_version", state, "Testaufbau: eine echte Completion muss die Ref setzen.")
            del state["current_save_version"]
            ps_store.save_state("guest_pk", state, states_dir=env.states_dir)
            self.assertNotIn(
                "current_save_version", ps_store.load_state("guest_pk", states_dir=env.states_dir),
                "Testaufbau: die Ref muss nach dem Entfernen tatsaechlich fehlen.",
            )

        second = store.complete_section(
            lobby, table, "sec-f1rest-a", {}, env.states_dir, "2026-12-18", validator, ps_store,
        )
        return (
            second, lobby, table, ps_store, env.states_dir, guard_path, guard_bytes_before,
            version_path, version_bytes_before, direct_path, direct_bytes_before,
        )

    def test_clean_resume_without_corruption_still_succeeds(self):
        """Gegenprobe: OHNE die Korruption bleibt der zweite (idempotente)
        Resume-Aufruf wie zuvor erfolgreich -- der Fix darf den unveraenderten
        Normalfall NICHT anfassen."""
        second = self._resume_scenario(corrupt_ref=False)[0]
        self.assertTrue(second.success, second.reason)
        self.assertEqual(sorted(second.members_completed), ["guest_pk", "leader_pk"])

    def test_missing_live_ref_with_consistent_guard_holds_not_false_success(self):
        """Nach dem Fix: eine entfernte Live-Ref bei bereits bestehendem,
        intern konsistentem Guard haelt kontrolliert (HOLD) -- kein v1-
        Fallback-Erfolg, keine Byte-Aenderung, `guest_pk` nicht in
        `members_completed`."""
        (
            second, lobby, table, ps_store, states_dir, guard_path, guard_bytes_before,
            version_path, version_bytes_before, direct_path, direct_bytes_before,
        ) = self._resume_scenario(corrupt_ref=True)

        self.assertFalse(
            second.success,
            "eine Completed-Guard-Datei ohne Live-Ref im Resume-Kontext ist ein ungeklaerter "
            "Widerspruch -- darf NIE als Erfolg gemeldet werden (v1-Fallback).",
        )
        self.assertFalse(second.already_completed)
        self.assertNotIn("guest_pk", second.members_completed)
        self.assertEqual(second.members_completed, [], second.reason)

        # Keine Byte-Aenderung an Guard/Version/Direktstand:
        self.assertEqual(guard_path.read_bytes(), guard_bytes_before)
        self.assertEqual(version_path.read_bytes(), version_bytes_before)
        self.assertEqual(direct_path.read_bytes(), direct_bytes_before)

        # Kein Lockverlust ausgeloest (finalize wurde nicht erreicht):
        self.assertTrue(lobby.is_locked(table.chrononaut_ids["guest_pk"]))
        self.assertTrue(lobby.is_locked(table.chrononaut_ids["leader_pk"]))

        # Die fehlende Ref wird NICHT stillschweigend repariert/erraten:
        self.assertNotIn("current_save_version", ps_store.load_state("guest_pk", states_dir=states_dir))


class TestCompletionGuardResumeOldRefStillHolds(unittest.TestCase):
    """(b) `resume_old_ref` (bisher nur in `offline/probe.py`, nicht im
    Repo): die Live-Referenz eines Mitglieds mit bereits bestehendem,
    intern konsistentem Guard wird zwischenzeitlich extern auf eine
    AELTERE, aber weiterhin gueltige Version zurueckgesetzt (statt ganz
    entfernt, s. Fall (a) oben) -- die VORHANDENE Sequenz-/Run-Bindungs-
    pruefung (Check #2, unveraendert durch den r3-Fix) muss das weiterhin
    als Widerspruch erkennen und HOLDen, bevor UND nach dem Fix fuer
    Fall (a) identisch."""

    def test_live_ref_reset_to_older_valid_version_holds(self):
        with tempfile.TemporaryDirectory() as d:
            env = make_env(Path(d))
            lobby, table1, ps_store = build_two_member_table(env, table_id="t-f1rest-b")
            validator = ZeitrissHarvestValidator()

            # Runde 1: vollstaendiger, finalisierter Abschluss -- etabliert
            # fuer guest_pk eine erste veroeffentlichte Version (seq=1).
            first = store.complete_section(
                lobby, table1, "sec-f1rest-b-1",
                {"leader_pk": save_block("chrono-leader", wallet=1.0), "guest_pk": save_block("chrono-guest", wallet=1.0)},
                env.states_dir, "2026-12-18", validator, ps_store,
            )
            self.assertTrue(first.success, first.reason)
            final1 = store.finalize_section_after_reflection(lobby, table1, "sec-f1rest-b-1")
            self.assertTrue(final1.success, final1.reason)
            ref_seq1 = ps_store.load_state("guest_pk", states_dir=env.states_dir)["current_save_version"]
            self.assertEqual(ref_seq1["seq"], 1)

            # Runde 2 (neuer Tisch, gleiche Mitglieder, A6/D5-Mechanik):
            # Phase 1 (NICHT finalisiert) etabliert seq=2.
            table2, derivation = store.create_table_from_offer_log(
                lobby, "t-f1rest-b",
                offer_log_events=[
                    {"type": "offer", "id": "o2", "from": "leader_pk", "wants": ["guest_pk"]},
                    {"type": "consent", "offer_id": "o2", "from": "guest_pk", "accept": True},
                ],
                chrononaut_ids={"leader_pk": "chrono-leader", "guest_pk": "chrono-guest"},
            )
            self.assertIsNotNone(table2, derivation)
            second = store.complete_section(
                lobby, table2, "sec-f1rest-b-2",
                {"leader_pk": save_block("chrono-leader", wallet=2.0), "guest_pk": save_block("chrono-guest", wallet=2.0)},
                env.states_dir, "2026-12-18", validator, ps_store,
            )
            self.assertTrue(second.success, second.reason)
            ref_seq2 = ps_store.load_state("guest_pk", states_dir=env.states_dir)["current_save_version"]
            self.assertEqual(ref_seq2["seq"], 2)

            guard_path = store._completion_guard_path_for_read(env.run_dir, "chrono-guest", "sec-f1rest-b-2")
            guard_bytes_before = guard_path.read_bytes()

            # Korruption: Live-Ref extern auf die AELTERE, aber weiterhin
            # gueltige seq=1-Version zurueckgesetzt (nicht entfernt).
            state = ps_store.load_state("guest_pk", states_dir=env.states_dir)
            state["current_save_version"] = {"run_id": ref_seq2["run_id"], "seq": 1}
            ps_store.save_state("guest_pk", state, states_dir=env.states_dir)

            third = store.complete_section(
                lobby, table2, "sec-f1rest-b-2", {}, env.states_dir, "2026-12-18", validator, ps_store,
            )
            self.assertFalse(
                third.success,
                "eine auf eine aeltere, aber valide Version zurueckgesetzte Live-Ref muss weiterhin "
                "HOLDen -- diese Bindungspruefung ist NICHT Teil des r3-Fixes, muss aber weiterhin gelten.",
            )
            self.assertEqual(guard_path.read_bytes(), guard_bytes_before, "kein Ueberschreiben des bestehenden Guards.")
            self.assertNotIn("guest_pk", third.members_completed)


# ══════════ (c): F3-Rest -- GM-Historie leerer Digest-Ordner/Zwilling ══════


class TestGmSessionHistoryEmptyDigestAndTwinsAmbiguity(unittest.TestCase):
    """(c) bisher nur extern (`offline/probe.py`) geprueft: ein bereits
    angelegter, aber LEERER bounded-Digest-Ordner (keine `sl_history.
    jsonl`) neben einem echten natuerlichen Legacy-Ordner MIT Historie darf
    den einzigen echten Verlauf NICHT verdecken (1); tragen BEIDE
    Kandidaten echte Historie, haelt die Konstruktion mit
    `AmbiguousLegacyStateError`, OHNE eines der beiden Verzeichnisse
    anzufassen (2)."""

    def _stub_module(self, captured: list):
        return SimpleNamespace(
            SLSession=SimpleNamespace(from_history=lambda d, **kw: captured.append(d) or "resume"),
            new_sl_session=lambda d, **kw: captured.append(d) or "new",
        )

    def _bounded_dir(self, p: Path, tid: str) -> Path:
        return p / "gm_sessions" / pathnames.bounded_filename(
            kind="gm_session_dir", identity=(tid,), natural_stem=tid, suffix="",
        )

    def test_empty_bounded_digest_dir_does_not_hide_real_legacy_history(self):
        tid = "W" * 210
        self.assertGreater(len(tid.encode("utf-8")), 200)
        self.assertLessEqual(len(tid.encode("utf-8")), 255)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            legacy_dir = p / "gm_sessions" / tid
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "sl_history.jsonl").write_text('{"turn": 1}\n', encoding="utf-8")
            bounded_dir = self._bounded_dir(p, tid)
            bounded_dir.mkdir(parents=True)  # leerer Digest-Ordner, OHNE sl_history.jsonl
            captured: list = []
            with patch.object(gm_owui, "_load_sl_client_module", return_value=self._stub_module(captured)):
                session = gm_owui.GmOwuiTransport("unused", p, table_id=tid)._session
            self.assertEqual(
                session, "resume",
                "ein leerer bounded-Digest-Ordner darf die echte Legacy-Historie nicht verdecken.",
            )
            self.assertEqual(
                captured, [legacy_dir],
                "die Session muss an den LEGACY-Ordner mit der tatsaechlichen Historie gebunden werden.",
            )

    def test_both_candidates_with_real_history_raise_ambiguous_without_touching_either(self):
        tid = "X" * 210
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            legacy_dir = p / "gm_sessions" / tid
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "sl_history.jsonl").write_text('{"turn": 1}\n', encoding="utf-8")
            bounded_dir = self._bounded_dir(p, tid)
            bounded_dir.mkdir(parents=True)
            (bounded_dir / "sl_history.jsonl").write_text('{"turn": 2}\n', encoding="utf-8")
            legacy_bytes_before = (legacy_dir / "sl_history.jsonl").read_bytes()
            bounded_bytes_before = (bounded_dir / "sl_history.jsonl").read_bytes()
            captured: list = []
            with patch.object(gm_owui, "_load_sl_client_module", return_value=self._stub_module(captured)):
                with self.assertRaises(gm_owui.AmbiguousLegacyStateError):
                    gm_owui.GmOwuiTransport("unused", p, table_id=tid)
            self.assertEqual(captured, [], "bei einem widerspruechlichen Zwilling darf KEINE Session aufgebaut werden.")
            self.assertEqual((legacy_dir / "sl_history.jsonl").read_bytes(), legacy_bytes_before)
            self.assertEqual((bounded_dir / "sl_history.jsonl").read_bytes(), bounded_bytes_before)


if __name__ == "__main__":
    unittest.main()
