#!/usr/bin/env python3
"""
tests/mmo_sim/test_budget_provenance_release_boundary_20261130.py -- ZEITRISS
Budget-Provenance-Nachzug (Doc 02, PR #3324, General-Review-Befund
NO_GO_SCOPED_BUDGET_PROVENANCE, 2026-11-30).

B1 -- die kausale Luecke: `request_ledger.finish_received`/`settle_received`
bildeten das vorzeichenbehaftete Freigabe-/Nachbuchungsdelta bisher ueber
`admission.compute_turn_usd(usage)` -- dieselbe Funktion liefert bei
FEHLENDEM Geldfeld einen SYNTHETISCHEN Token-Fallback (Schaetzung, keine
reale Abrechnung). Dadurch gaben gueltige Token-only-Antworten Reserve frei
OHNE realen USD-Beleg, und stark negative/NaN-Tokens erzeugten ein stark
negatives Delta, dessen Nullklemme in `admission.record_usd_delta` fremden,
bereits abgerechneten Verbrauch loeschte.

Fix: beide Freigabestellen nutzen jetzt `admission.real_turn_usd(usage)` --
liefert NUR eine erkannte+validierte reale Geldangabe (`usd`/`cost_usd`/
`total_cost_usd`/`cost`, `_is_finite_number(val) and val>=0`, explizites
`0.0` gueltig) oder `None`. Der synthetische Token-Fallback fliesst NIE mehr
in dieses Delta ein -- ein Token-only-Abschluss ODER ein ERKANNTER-aber-
UNGUELTIGER Geldwert bleibt ein unklarer Abschluss: `delta=None`, keine
Buchung, die in `begin()` gebuchte Reserve bleibt unveraendert, fremder
Verbrauch bleibt erhalten.

Dieses File deckt den Mehrrequest-Fall aus der Review ab: Request A ist
bereits REAL abgerechnet (echter Fremdverbrauch), Request B durchlaeuft die
Freigabegrenze mit verschiedenen `usage`-Formen -- UEBER BEIDE Produktwege
(`finish_received` direkt UND der regulaer ueber einen `received`-Checkpoint
erzeugte `settle_received`-Recoverypfad). Geld-Sollwerte sind durchgaengig
unabhaengige Literale, NIE mit `real_turn_usd`/`compute_turn_usd` selbst
nachgerechnet. Providerfreies Testprofil (`write_test_profile`), kein
echter Modellcall, keine bezahlten Requests.

Lauf: `python3 -m unittest
tests.mmo_sim.test_budget_provenance_release_boundary_20261130 -v`"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from mmo_sim.core import admission, request_ledger  # noqa: E402
from mmo_sim.core.admission import write_test_profile  # noqa: E402

# Vorbelegung (woertlich aus dem Review-Mehrrequest-Fall): Request A ist
# bereits REAL mit `cost=0.05` abgeschlossen (echter Fremdverbrauch, der
# durch KEINE Operation auf Request B geloescht werden darf). Request B
# reserviert `0.02`. Stand `0.05 + 0.02 = 0.07`. Cap `0.075` -- eine
# Folgereserve von `0.01` ist bei Stand `0.07` zunaechst blockiert
# (`0.07 + 0.01 = 0.08 > 0.075`).
_CAP_MAX_USD = 0.075
_RESERVED_A_USD = 0.05
_REAL_A_USD = 0.05
_RESERVED_B_USD = 0.02
_STAND_NACH_VORBELEGUNG = 0.07
_FOLGERESERVE_USD = 0.01


class _ProvenanceBoundaryTestCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.run_dir = Path(self._td.name) / "run"
        write_test_profile(self.run_dir, max_turns=10, max_usd=_CAP_MAX_USD)
        rid_a = request_ledger.begin(
            self.run_dir, role="gm_turn", content="a", reserved_usd=_RESERVED_A_USD,
        )
        request_ledger.finish_received(self.run_dir, rid_a, usage={"cost": _REAL_A_USD})
        self.rid_b = request_ledger.begin(
            self.run_dir, role="gm_turn", content="b", reserved_usd=_RESERVED_B_USD,
        )
        self.assertAlmostEqual(self._usd_spent(), _STAND_NACH_VORBELEGUNG, places=9)

    def tearDown(self):
        self._td.cleanup()

    def _status(self):
        return json.loads((self.run_dir / "lab.status.json").read_text(encoding="utf-8"))

    def _usd_spent(self):
        return self._status()["usd_spent"]

    def _blocked_for_follow_up_reserve(self):
        blocked, reason = admission.read_admission_block(self.run_dir, _FOLGERESERVE_USD)
        return blocked, reason

    def _produce_received_checkpoint(self, request_id, *, usage, seconds=0.0):
        """Erzeugt einen ECHTEN `state=received`-Checkpoint ueber den
        regulaeren ersten `finish_received`-Schreibschritt -- ein
        simulierter Schreibfehler GENAU vor dem zweiten Schritt (state=
        accounted) bricht die Funktion ab (wie
        `test_i2_write_failure_between_received_and_accounted_keeps_
        reservation_committed`), der zurueckgelieferte Datensatz ist danach
        ein regulaer erzeugter `received`-Checkpoint fuer `settle_received`."""
        real_write = request_ledger._write_request
        call_count = {"n": 0}

        def _flaky_write(rd, rid, data):
            call_count["n"] += 1
            if call_count["n"] == 2:
                raise OSError("simulierter Schreibfehler zwischen received und accounted")
            return real_write(rd, rid, data)

        with patch.object(request_ledger, "_write_request", side_effect=_flaky_write):
            with self.assertRaises(OSError):
                request_ledger.finish_received(
                    self.run_dir, request_id, usage=usage, seconds=seconds,
                )
        record = request_ledger.load_request(self.run_dir, request_id)
        self.assertEqual(record["state"], "received")
        return record


class TestFinishReceivedReleaseBoundary(_ProvenanceBoundaryTestCase):
    """Freigabegrenze ueber den direkten `finish_received`-Weg."""

    def test_real_lower_cost_releases_remainder_and_unblocks_follow_up(self):
        blocked_before, _ = self._blocked_for_follow_up_reserve()
        self.assertTrue(blocked_before)

        request_ledger.finish_received(self.run_dir, self.rid_b, usage={"cost": 0.003})
        self.assertAlmostEqual(self._usd_spent(), 0.053, places=9)

        blocked_after, reason = self._blocked_for_follow_up_reserve()
        self.assertFalse(blocked_after, reason)

    def test_real_zero_cost_is_a_known_zero_and_releases_full_reservation(self):
        request_ledger.finish_received(self.run_dir, self.rid_b, usage={"cost": 0.0})
        self.assertAlmostEqual(self._usd_spent(), 0.05, places=9)

    def test_token_only_usage_stays_reserved_and_follow_up_stays_blocked(self):
        request_ledger.finish_received(
            self.run_dir, self.rid_b, usage={"prompt_tokens": 1, "completion_tokens": 1},
        )
        self.assertAlmostEqual(self._usd_spent(), _STAND_NACH_VORBELEGUNG, places=9)

        blocked, reason = self._blocked_for_follow_up_reserve()
        self.assertTrue(blocked, reason)

    def test_token_only_large_negative_prompt_tokens_does_not_wipe_foreign_spend(self):
        # B1-Regressionskern: VOR dem Fix haette der synthetische
        # Token-Fallback hier ein stark negatives Delta erzeugt, dessen
        # Nullklemme in `record_usd_delta` den fremden, bereits
        # abgerechneten Verbrauch von Request A (0.05) geloescht haette.
        request_ledger.finish_received(
            self.run_dir, self.rid_b,
            usage={"prompt_tokens": -1_000_000, "completion_tokens": 0},
        )
        self.assertAlmostEqual(self._usd_spent(), _STAND_NACH_VORBELEGUNG, places=9)
        self.assertNotEqual(self._usd_spent(), 0.0)

    def test_token_only_nan_prompt_tokens_does_not_wipe_foreign_spend(self):
        request_ledger.finish_received(
            self.run_dir, self.rid_b,
            usage={"prompt_tokens": float("nan"), "completion_tokens": 1},
        )
        self.assertAlmostEqual(self._usd_spent(), _STAND_NACH_VORBELEGUNG, places=9)
        self.assertNotEqual(self._usd_spent(), 0.0)

    def test_explicit_nan_cost_is_fail_closed_conservative(self):
        request_ledger.finish_received(self.run_dir, self.rid_b, usage={"cost": float("nan")})
        self.assertAlmostEqual(self._usd_spent(), _STAND_NACH_VORBELEGUNG, places=9)

    def test_double_completion_same_request_id_is_a_no_op(self):
        request_ledger.finish_received(self.run_dir, self.rid_b, usage={"cost": 0.003})
        first = self._usd_spent()
        request_ledger.finish_received(self.run_dir, self.rid_b, usage={"cost": 0.003})
        second = self._usd_spent()
        self.assertAlmostEqual(first, 0.053, places=9)
        self.assertEqual(first, second)


class TestSettleReceivedReleaseBoundary(_ProvenanceBoundaryTestCase):
    """Dieselbe Freigabegrenze ueber den regulaer erzeugten `received`-
    Recoverypfad (`settle_received`) -- normaler Abschluss und Recovery
    nutzen dieselbe Grenze, muessen also identisch entscheiden."""

    def test_real_lower_cost_releases_remainder_and_unblocks_follow_up(self):
        blocked_before, _ = self._blocked_for_follow_up_reserve()
        self.assertTrue(blocked_before)

        record = self._produce_received_checkpoint(self.rid_b, usage={"cost": 0.003})
        settled = request_ledger.settle_received(self.run_dir, record)
        self.assertEqual(settled["state"], "accounted")
        self.assertAlmostEqual(self._usd_spent(), 0.053, places=9)

        blocked_after, reason = self._blocked_for_follow_up_reserve()
        self.assertFalse(blocked_after, reason)

    def test_real_zero_cost_is_a_known_zero_and_releases_full_reservation(self):
        record = self._produce_received_checkpoint(self.rid_b, usage={"cost": 0.0})
        settled = request_ledger.settle_received(self.run_dir, record)
        self.assertEqual(settled["state"], "accounted")
        self.assertAlmostEqual(self._usd_spent(), 0.05, places=9)

    def test_token_only_usage_stays_reserved_and_follow_up_stays_blocked(self):
        record = self._produce_received_checkpoint(
            self.rid_b, usage={"prompt_tokens": 1, "completion_tokens": 1},
        )
        settled = request_ledger.settle_received(self.run_dir, record)
        self.assertEqual(settled["state"], "accounted")
        self.assertAlmostEqual(self._usd_spent(), _STAND_NACH_VORBELEGUNG, places=9)

        blocked, reason = self._blocked_for_follow_up_reserve()
        self.assertTrue(blocked, reason)

    def test_token_only_large_negative_prompt_tokens_does_not_wipe_foreign_spend(self):
        record = self._produce_received_checkpoint(
            self.rid_b, usage={"prompt_tokens": -1_000_000, "completion_tokens": 0},
        )
        settled = request_ledger.settle_received(self.run_dir, record)
        self.assertEqual(settled["state"], "accounted")
        self.assertAlmostEqual(self._usd_spent(), _STAND_NACH_VORBELEGUNG, places=9)
        self.assertNotEqual(self._usd_spent(), 0.0)

    def test_token_only_nan_prompt_tokens_does_not_wipe_foreign_spend(self):
        record = self._produce_received_checkpoint(
            self.rid_b, usage={"prompt_tokens": float("nan"), "completion_tokens": 1},
        )
        settled = request_ledger.settle_received(self.run_dir, record)
        self.assertEqual(settled["state"], "accounted")
        self.assertAlmostEqual(self._usd_spent(), _STAND_NACH_VORBELEGUNG, places=9)
        self.assertNotEqual(self._usd_spent(), 0.0)

    def test_explicit_nan_cost_is_fail_closed_conservative(self):
        record = self._produce_received_checkpoint(self.rid_b, usage={"cost": float("nan")})
        settled = request_ledger.settle_received(self.run_dir, record)
        self.assertEqual(settled["state"], "accounted")
        self.assertAlmostEqual(self._usd_spent(), _STAND_NACH_VORBELEGUNG, places=9)

    def test_double_settle_after_already_accounted_is_a_no_op(self):
        record = self._produce_received_checkpoint(self.rid_b, usage={"cost": 0.003})
        settled_once = request_ledger.settle_received(self.run_dir, record)
        first = self._usd_spent()
        settled_twice = request_ledger.settle_received(self.run_dir, settled_once)
        second = self._usd_spent()
        self.assertAlmostEqual(first, 0.053, places=9)
        self.assertEqual(first, second)
        self.assertEqual(settled_twice, settled_once)


class TestComputeTurnUsdFallbackUnaffected(unittest.TestCase):
    """Negativabgrenzung (B1): `admission.compute_turn_usd` bleibt als
    dokumentierter synthetischer Offline-Vertrag UNVERAENDERT bestehen --
    NUR seine Nutzung als Freigabequelle in `request_ledger` wurde entfernt
    (s. `admission.real_turn_usd`). Dieser Test waere bei einer
    versehentlichen Logikaenderung an `compute_turn_usd` selbst rot."""

    def test_compute_turn_usd_still_falls_back_to_synthetic_tokens(self):
        price_in, price_out = admission._synthetic_prices()
        usage = {"prompt_tokens": 1000, "completion_tokens": 1000}
        self.assertAlmostEqual(
            admission.compute_turn_usd(usage), price_in + price_out, places=9,
        )

    def test_real_turn_usd_never_falls_back_to_synthetic_tokens(self):
        usage = {"prompt_tokens": 1000, "completion_tokens": 1000}
        self.assertIsNone(admission.real_turn_usd(usage))

    def test_real_turn_usd_recognizes_cost_field_same_as_compute_turn_usd(self):
        usage = {"prompt_tokens": 20000, "completion_tokens": 5000, "cost": 0.0866514}
        self.assertEqual(admission.real_turn_usd(usage), 0.0866514)
        self.assertEqual(admission.real_turn_usd(usage), admission.compute_turn_usd(usage))

    def test_real_turn_usd_fail_closed_on_recognized_invalid_value(self):
        self.assertIsNone(admission.real_turn_usd({"cost": float("nan")}))
        self.assertIsNone(admission.real_turn_usd({"cost": True}))
        self.assertIsNone(admission.real_turn_usd({"cost": -0.01}))

    def test_real_turn_usd_accepts_explicit_zero(self):
        self.assertEqual(admission.real_turn_usd({"cost": 0.0}), 0.0)


if __name__ == "__main__":
    unittest.main()
