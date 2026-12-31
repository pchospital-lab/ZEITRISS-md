#!/usr/bin/env python3
"""Erste menschliche Figur nach einem Zielkonflikt im Menü wiederaufnehmen."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _path in (str(_HERE.parents[1]), str(_HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import test_r2_r6_fresh_start_durable_identity_2026_10_02 as r  # noqa: E402
from test_zr3330_save_publication_2026_12_31 import _deny_read  # noqa: E402
from mmo_sim.core import store  # noqa: E402
from mmo_sim.domain.zeitriss import catalog, onboarding  # noqa: E402

_PK, _CID = "synth_user", "CHR-FIRST-1"


class FirstPublicationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.states, self.rd, self.od, self.cat = r._new_env(Path(tmp.name))
        r.write_test_profile(self.rd)
        self.ps = r.PersonaStateStore(schema_path=r._SCHEMA)
        self.versions = self.rd / "current_saves" / f"{_PK}__versions"
        self.direct = self.versions.parent / f"{_PK}.json"
        self.persona = self.states / f"{_PK}.json"
        self.block = r.full_v7_save(_CID, name="Testfigur")
        self.gm = r._GM([r._v7_block(_CID, "Testfigur")])
        self.factories = []

    def _menu(self):
        def factory(chat_id):
            self.factories.append(chat_id)
            return self.gm

        shown = []
        session = r.TuiSession(
            self.od, self.cat, _PK, input_fn=r._queued_input([]), print_fn=shown.append,
            run_dir=self.rd, states_dir=self.states, schema_path=r._SCHEMA,
            gm_transport_factory=factory,
        )
        session._cmd_new_or_switch_character()
        return shown

    def _unpublished(self):
        self.assertEqual(catalog.list_for_participant(self.cat, _PK), [])
        self.assertIsNone(catalog.load_figure_save(self.cat, _PK, _CID))
        self.assertIsNone(catalog.active_chrononaut_id(self.cat, _PK))
        self.assertFalse(self.persona.exists() or self.direct.exists())
        self.assertEqual(list(self.versions.glob("*.json")), [])

    def _blocked(self, target):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"old")
        with _deny_read(target):
            shown = self._menu()
        self.assertTrue(shown)
        self.assertFalse(any("jetzt tischbereit" in line for line in shown))
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual(onboarding.peek(self.od, _PK).final_save, self.block)
        self.assertEqual((len(self.factories), len(self.gm.calls)), (1, 1))
        self._unpublished()

    def _published_once(self):
        self.assertEqual((len(self.factories), len(self.gm.calls)), (1, 1))
        entries = catalog.list_for_participant(self.cat, _PK)
        self.assertEqual([e.chrononaut_id for e in entries], [_CID])
        self.assertEqual(catalog.active_chrononaut_id(self.cat, _PK), _CID)
        self.assertEqual(catalog.load_figure_save(self.cat, _PK, _CID), self.block)
        state = self.ps.load_state(_PK, states_dir=self.states)
        self.assertEqual(state["plays_char"]["character_id"], _CID)
        self.assertEqual(json.loads(self.direct.read_bytes()), self.block)
        self.assertEqual(list(self.versions.glob("*.json")), [self.versions / "0001.json"])
        self.assertEqual(store.load_current_save_or_raise(self.rd, _PK, self.ps, self.states), self.block)

    def test_healthy_first_creation(self):
        self._menu()
        self._published_once()

    def test_retry_after_version_temp_conflict(self):
        self._blocked(self.versions / ".0001.json.tmp")
        self._menu()
        self._published_once()

    def test_retry_after_persona_temp_conflict(self):
        self._blocked(self.persona.with_suffix(".json.tmp"))
        self._menu()
        self._published_once()

    def test_completed_onboarding_alone_does_not_authorize_publication(self):
        onboarding.start_or_resume(self.od, _PK)
        onboarding.complete_with_save(self.od, _PK, self.block, r.ZeitrissHarvestValidator(), _CID)
        self._menu()
        self._unpublished()
        self.assertEqual((self.factories, self.gm.calls), ([], []))

    def test_retry_preserves_an_intervening_current(self):
        self._blocked(self.persona.with_suffix(".json.tmp"))
        other = r.full_v7_save("CHR-OTHER-1", name="Andere Figur")
        onboarding.ensure_participant_persona_state(self.ps, self.states, _PK, "CHR-OTHER-1", other)
        store.publish_current_save(self.rd, _PK, other, self.ps, self.states)
        self._menu()
        self.assertEqual((len(self.factories), len(self.gm.calls)), (1, 1))
        self.assertIsNone(catalog.find_registration(self.cat, _CID))
        self.assertEqual(store.load_current_save_or_raise(self.rd, _PK, self.ps, self.states), other)
        self.assertEqual(list(self.versions.glob("*.json")), [self.versions / "0001.json"])

    def test_import_with_publication_can_retry_without_partial_registration(self):
        from mmo_sim.ui.tui import import_save_for_participant_noninteractive

        def submit():
            return import_save_for_participant_noninteractive(
                catalog_dir=self.cat, onboarding_dir=self.od, run_dir=self.rd, participant_id=_PK,
                raw_save_text=json.dumps(self.block), harvest_validator=r.ZeitrissHarvestValidator(),
                states_dir=self.states, persona_state_store=self.ps,
            )

        self.versions.mkdir(parents=True)
        tmp = self.versions / ".0001.json.tmp"
        tmp.write_bytes(b"old")
        with _deny_read(tmp):
            self.assertEqual(submit().status, "blocked")
        self._unpublished()
        self.assertIsNone(onboarding.peek(self.od, _PK))
        self.assertEqual(submit().status, "completed")
        self.assertEqual(store.load_current_save_or_raise(self.rd, _PK, self.ps, self.states), self.block)

    def test_repair_of_persona_keeps_existing_current_readable(self):
        from mmo_sim.domain.zeitriss.community_creation import _publication_reconcile

        self._menu()
        state = self.ps.load_state(_PK, states_dir=self.states)
        state["plays_char"]["character_id"] = "CHR-OTHER"
        self.ps.save_state(_PK, state, states_dir=self.states)
        original = self.persona.read_bytes()
        tmp = self.persona.with_suffix(".json.tmp")
        tmp.write_bytes(b"old")

        def reconcile():
            return _publication_reconcile(
                run_dir=self.rd, states_dir=self.states, onboarding_dir=self.od, catalog_dir=self.cat,
                persona_key=_PK, final_save=self.block, ps_store=self.ps,
            )

        with _deny_read(tmp):
            self.assertEqual(reconcile().status, "blocked")
            self.assertEqual(self.persona.read_bytes(), original)
        self.assertEqual(reconcile().status, "completed")
        self._published_once()

    def _held_first(self):
        self._blocked(self.persona.with_suffix(".json.tmp"))
        self.assertTrue(onboarding.peek(self.od, _PK).pending_first_publication)

    def _still_held(self):
        self._unpublished()
        self.assertTrue(onboarding.peek(self.od, _PK).pending_first_publication)
        self.assertEqual((len(self.factories), len(self.gm.calls)), (1, 1))

    def test_retry_cannot_duplicate_an_unreadable_foreign_registration(self):
        self._held_first()
        catalog.register(self.cat, catalog.CatalogEntry("other", _CID, "other"))
        foreign = catalog._path(self.cat, "other")
        original = foreign.read_bytes()
        with _deny_read(foreign):
            self._menu()
        self._still_held()
        self.assertEqual(foreign.read_bytes(), original)
        self._menu()
        self._still_held()

    def test_retry_waits_for_catalog_listing_before_ruling_out_foreign_owner(self):
        self._held_first()
        catalog.register(self.cat, catalog.CatalogEntry("other", "CHR-OTHER", "other"))
        with _deny_read(self.cat):
            self._menu()
        self._still_held()
        self._menu()
        self._published_once()

    def test_retry_checks_open_order_even_without_lock(self):
        self._held_first()
        (self.rd / "tables").mkdir(exist_ok=True)
        (self.rd / "completion").mkdir(exist_ok=True)
        store.Table("one", _PK, [_PK], {_PK: _CID}, self.rd).persist()
        plan = store._completion_plan_path(self.rd, "s1")
        plan.write_text(json.dumps({"table_id": "one", "section_id": "s1",
                                    "members": {_PK: {"round_no": 1, "save": self.block}}}))
        self.assertTrue(store.chrononaut_open_completion_order(self.rd, _CID))
        with _deny_read(plan):
            self._menu()
        self._still_held()
        self._menu()
        self._still_held()

    def _retry_with_temp(self, path):
        self._held_first()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"old")
        with _deny_read(path):
            self._menu()
        self._still_held()
        self.assertEqual(path.read_bytes(), b"old")
        self._menu()
        self._published_once()

    def test_retry_checks_catalog_temp_before_registration(self):
        self._retry_with_temp(catalog._path(self.cat, _PK).with_suffix(".json.tmp"))

    def test_retry_checks_archive_temp_before_registration(self):
        self._retry_with_temp(catalog._figure_save_path(self.cat, _PK, _CID).with_suffix(".json.tmp"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
