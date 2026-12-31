"""ZR3330. Private v7-Importe sind Ladevorgänge. Neue Saves bleiben streng."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[2]), str(Path(__file__).resolve().parent)]
import test_r2_r6_fresh_start_durable_identity_2026_10_02 as fixtures
from mmo_sim.core import save_correction, store, table_admission
from mmo_sim.domain.zeitriss import catalog, import_export, onboarding
from mmo_sim.domain.zeitriss.policy import ZeitrissHarvestValidator
from mmo_sim.ui import tui

PID = "guest1"
CID = "CHR-FIRST-1"


class ImportValidation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sd, self.rd, self.od, self.cd = fixtures._new_env(self.root)
        fixtures.write_test_profile(self.rd)
        self.ps = fixtures.PersonaStateStore(schema_path=fixtures._SCHEMA)
        self.old = fixtures.full_v7_save(CID, name="Testfigur")
        self.old["continuity"]["active_npc_ids"] = ["N0"]
        self.strict = ZeitrissHarvestValidator()

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def session(self, pid, *inputs):
        return tui.TuiSession(
            self.od, self.cd, pid, input_fn=fixtures._queued_input(inputs), print_fn=lambda *_: None,
            run_dir=self.rd, states_dir=self.sd, schema_path=fixtures._SCHEMA,
        )

    def interactive(self, block, *choices):
        self.session(PID, json.dumps(block), "ENDE", *choices)._cmd_import()

    def direct(self, block, publish=True, validator=None):
        opts = dict(states_dir=self.sd, persona_state_store=self.ps) if publish else {}
        return tui.import_save_for_participant_noninteractive(
            catalog_dir=self.cd, onboarding_dir=self.od, run_dir=self.rd, participant_id=PID,
            raw_save_text=json.dumps(block), harvest_validator=validator or self.strict, **opts,
        )

    def offer(self, block):
        table_admission.offer_table(self.rd, host_id="host", table_key="mesa")
        table_admission.request_join(self.rd, table_key="mesa", guest_id=PID)
        tui._write_table_guest_offer(self.rd, "mesa", PID, chrononaut_id=CID, save=block)

    def check_import(self, block, *, publish=True, best_effort=False):
        self.assertEqual(catalog.find_registration(self.cd, CID).participant_id, PID)
        self.assertEqual(catalog.load_figure_save(self.cd, PID, CID), block)
        state = onboarding.peek(self.od, PID)
        self.assertEqual(state.status, "completed")
        self.assertEqual(state.final_save, block)
        self.assertEqual(state.final_save_best_effort, best_effort)
        self.assertEqual(store.load_current_save_or_raise(self.rd, PID, self.ps, self.sd),
                         block if publish else None)

    def test_interactive_and_keep_existing(self):
        self.interactive(self.old, "j")
        self.check_import(self.old)
        self.assertEqual(catalog.active_chrononaut_id(self.cd, PID), CID)
        self.interactive(fixtures.full_v7_save(CID, name="Andere Fassung"), "k")
        self.check_import(self.old)
        self.assertFalse(self.strict.validate_block(self.old, CID))

    def test_adopt_incoming(self):
        fixtures._give_existing_figure(self.sd, self.rd, self.cd, self.od, PID, CID, "Initial")
        self.interactive(self.old, "a")
        self.check_import(self.old)

    def test_direct_publish(self):
        self.assertFalse(self.strict.validate_block(self.old, CID))
        self.direct(self.old)
        self.check_import(self.old)
        self.assertFalse(self.strict.validate_block(self.old, CID))

    def test_direct_without_publish(self):
        self.assertEqual(self.direct(self.old, publish=False), self.old)
        self.check_import(self.old, publish=False)

    def check_guest(self):
        self.offer(self.old)
        self.session("host")._cmd_table_accept(["mesa", PID])
        self.assertIn(PID, table_admission.load_record(self.rd, "mesa")["roster"])
        self.check_import(self.old)

    def test_guest(self):
        self.check_guest()

    def test_identical_guest_without_host_projection(self):
        onboarding.ensure_participant_persona_state(self.ps, self.sd, PID, CID, self.old)
        store.publish_current_save(self.rd, PID, self.old, self.ps, self.sd)
        self.check_guest()

    def test_invalid_before_first_write(self):
        for ids in (["N0", "N0"], [[]], ["N0"] * 7):
            with self.subTest(ids=ids):
                block = fixtures.full_v7_save(CID)
                block["continuity"]["npc_roster"] = [{"id": i} for i in ids]
                before = self.snapshot()
                self.interactive(block, "j")
                self.assertEqual(self.snapshot(), before)
                with self.assertRaises(tui.NonInteractiveImportError):
                    self.direct(block)
                self.assertEqual(self.snapshot(), before)

    def test_invalid_guest_keeps_roster_and_offer(self):
        self.old["continuity"]["npc_roster"] = [{"id": "N0"}, {"id": "N0"}]
        self.offer(self.old)
        before = self.snapshot()
        self.session("host")._cmd_table_accept(["mesa", PID])
        self.assertEqual(self.snapshot(), before)

    def test_only_cap_overflow_remains_best_effort(self):
        block = fixtures.full_v7_save(CID)
        block["continuity"]["npc_roster"] = [{"id": f"N{i}"} for i in range(7)]
        self.assertTrue(import_export.preview_import_tolerant(json.dumps(block)).tolerated)
        self.interactive(block, PID, "j")
        self.check_import(block, best_effort=True)

    def test_cap_with_legacy_reference_is_import_only(self):
        self.old["continuity"]["npc_roster"] = [{"id": f"N{i}"} for i in range(1, 8)]
        self.assertFalse(save_correction.has_residual_structural_cap_overflow(self.old, CID))
        self.direct(self.old)
        self.check_import(self.old, best_effort=True)
        self.assertFalse(save_correction.has_residual_structural_cap_overflow(self.old, CID))

    def test_keep_existing_does_not_inherit_incoming_cap_warning(self):
        self.interactive(self.old, "j")
        incoming = fixtures.full_v7_save(CID)
        incoming["continuity"]["npc_roster"] = [{"id": f"N{i}"} for i in range(7)]
        self.interactive(incoming, PID, "k")
        self.check_import(self.old)

    def test_full_import_clears_previous_cap_warning(self):
        block = fixtures.full_v7_save(CID)
        block["continuity"]["npc_roster"] = [{"id": f"N{i}"} for i in range(7)]
        self.interactive(block, PID, "j")
        self.check_import(block, best_effort=True)
        self.interactive(self.old, "a")
        self.check_import(self.old)

    def test_injected_validator_can_veto_before_write(self):
        calls = []

        class Veto(ZeitrissHarvestValidator):
            def validate_block(self, block, expected_chrononaut_id):
                calls.append((block, expected_chrononaut_id))
                return False

        block = fixtures.full_v7_save(CID)
        before = self.snapshot()
        with self.assertRaises(tui.NonInteractiveImportError):
            self.direct(block, validator=Veto())
        self.assertEqual(calls, [(block, CID)])
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
