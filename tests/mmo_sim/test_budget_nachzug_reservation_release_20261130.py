#!/usr/bin/env python3
"""
tests/mmo_sim/test_budget_nachzug_reservation_release_20261130.py -- ZEITRISS
Budgetnachzug (Doc 02, 2026-11-30, Beobachtung 35 Requests real 3,0309165 USD
vs. synthetisch 35,49129975 USD).

A -- Normalisierung (`admission.compute_turn_usd`): `usage['cost']` (reale
OpenRouter-Form, `mmo_sim/adapters/persona_api.py` L211 reicht `usage`
verbatim durch) wird jetzt als autoritative Realzahl erkannt -- VORHER fiel
sie durch alle drei Alt-Schluessel (`usd`/`cost_usd`/`total_cost_usd`) und
landete im synthetischen Token-Fallback. Ein ERKANNTER, aber ungueltiger Wert
(bool/NaN/Infinity/negativ) liefert jetzt `None` (fail-closed) statt
stillschweigend akzeptiert zu werden.

B -- Freigabe (`request_ledger.finish_received`/`settle_received`): der
unverbrauchte Teil einer zuverlaessig abgerechneten Reservierung wird jetzt
freigegeben (vorher: NUR Nachbuchung bei Ueberschreitung, NIE Freigabe bei
Unterschreitung -- die volle Worst-Case-Reserve blieb dauerhaft auf
`usd_spent` stehen und blockierte `max_usd` mit nie ausgegebenem Geld).
Timeout/unklare Usage bleiben weiterhin konservativ voll reserviert
(Eigenschaft 3, unveraendert).

Pruft NUR echte Geldzustandsuebergaenge ueber die Produktionsfunktionen
(`admission.compute_turn_usd`/`record_usd_delta`/`read_admission_block`,
`request_ledger.begin`/`finish_received`/`finish_error`/`settle_received`) --
baut die Formel NICHT nach. Providerfreies Testprofil (`write_test_profile`),
kein echter Modellcall, keine bezahlten Requests.

Lauf: `python3 -m unittest
tests.mmo_sim.test_budget_nachzug_reservation_release_20261130 -v`"""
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


class TestComputeTurnUsdCostField(unittest.TestCase):
    """A -- Normalisierung: `usage['cost']` wird erkannt, inklusive der
    Validitaetsregeln aus Eigenschaft 1 (bool/NaN/Infinity/negativ sind
    ungueltig und fail-closed, ein explizites `0.0` ist gueltig)."""

    def test_cost_field_wins_over_synthetic_token_fallback(self):
        # Derselbe Faktor-Effekt wie die reale Beobachtung (Doc 02): grosse
        # Tokenzahlen wuerden synthetisch TEURER geschaetzt als die reale,
        # vom Provider gemeldete `cost`.
        usage = {"prompt_tokens": 20000, "completion_tokens": 5000, "cost": 0.0866514}
        self.assertEqual(admission.compute_turn_usd(usage), 0.0866514)

    def test_cost_zero_is_a_valid_known_zero_not_missing(self):
        self.assertEqual(admission.compute_turn_usd({"cost": 0.0}), 0.0)

    def test_cost_missing_key_falls_through_to_token_fallback(self):
        price_in, price_out = admission._synthetic_prices()
        usage = {"prompt_tokens": 1000, "completion_tokens": 1000}
        self.assertAlmostEqual(
            admission.compute_turn_usd(usage), price_in + price_out, places=9,
        )

    def test_cost_bool_true_is_invalid_fail_closed_not_one_dollar(self):
        self.assertIsNone(admission.compute_turn_usd({"cost": True}))

    def test_cost_bool_false_is_invalid_fail_closed_not_zero(self):
        # False ist eine int-Unterklasse (==0) -- ohne die _is_finite_number-
        # Pruefung wuerde das stillschweigend als gueltige 0.0 durchgehen.
        self.assertIsNone(admission.compute_turn_usd({"cost": False}))

    def test_cost_nan_is_invalid_fail_closed(self):
        self.assertIsNone(admission.compute_turn_usd({"cost": float("nan")}))

    def test_cost_infinity_is_invalid_fail_closed(self):
        self.assertIsNone(admission.compute_turn_usd({"cost": float("inf")}))

    def test_cost_negative_is_invalid_fail_closed(self):
        self.assertIsNone(admission.compute_turn_usd({"cost": -0.01}))

    def test_cost_details_upstream_inference_cost_not_separately_added(self):
        # HANDOFF-Bestaetigung (Report Abschnitt 1): cost_details ist KEINE
        # zweite addierbare Zahl -- nur `cost` selbst wird gelesen.
        usage = {"cost": 0.0027, "cost_details": {"upstream_inference_cost": 0.0027}}
        self.assertEqual(admission.compute_turn_usd(usage), 0.0027)

    def test_valid_earlier_key_keeps_precedence_over_cost(self):
        # Praezedenz bleibt erhalten: ein gueltiger frueher Schluessel
        # gewinnt gegen `cost` (Reihenfolge der Tupel-Iteration unveraendert).
        self.assertEqual(admission.compute_turn_usd({"usd": 0.005, "cost": 0.03}), 0.005)

    def test_invalid_earlier_key_fails_closed_does_not_fall_through_to_cost(self):
        # Bewusste fail-closed-Entscheidung (Diff-Kommentar/Vera-Review): ein
        # ERKANNTER, aber ungueltiger frueher Schluessel bricht sofort mit
        # None ab und faellt NICHT auf ein spaeter stehendes gueltiges `cost`
        # durch -- eine strukturell kaputte Angabe ist ein unklarer Abschluss.
        # (Heute unerreichbar: kein Adapter schreibt usd/cost_usd/total_cost_usd;
        # dieser Test sichert die Entscheidung gegen kuenftige Regression.)
        self.assertIsNone(admission.compute_turn_usd({"usd": float("nan"), "cost": 0.03}))


class _RunDirTestCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.run_dir = Path(self._td.name) / "run"

    def tearDown(self):
        self._td.cleanup()

    def _status(self):
        return json.loads((self.run_dir / "lab.status.json").read_text(encoding="utf-8"))


class TestReservationReleaseOnReliableLowerRealCost(_RunDirTestCase):
    """B -- Freigabe: Reservierung -> niedrigere echte Kosten -> freier Rest
    -> ein vorher blockierter weiterer Turn wird erlaubt."""

    def test_lower_real_cost_releases_remainder_and_unblocks_next_turn(self):
        write_test_profile(self.run_dir, max_turns=10, max_usd=0.021)
        rid = request_ledger.begin(self.run_dir, role="gm_turn", content="x", reserved_usd=0.02)
        self.assertAlmostEqual(self._status()["usd_spent"], 0.02, places=9)

        # VOR der Abrechnung wuerde ein zweiter Turn (0.01 Reservierung)
        # blockiert: 0.02 + 0.01 > 0.021 max_usd.
        blocked_before, _ = admission.read_admission_block(self.run_dir, 0.01)
        self.assertTrue(blocked_before)

        request_ledger.finish_received(self.run_dir, rid, usage={"cost": 0.001})
        self.assertAlmostEqual(self._status()["usd_spent"], 0.001, places=9)

        # NACH der Freigabe ist der Rahmen fuer den zweiten Turn frei.
        blocked_after, reason = admission.read_admission_block(self.run_dir, 0.01)
        self.assertFalse(blocked_after, reason)

    def test_settle_received_also_releases_remainder(self):
        write_test_profile(self.run_dir, max_turns=10, max_usd=10)
        rid = request_ledger.begin(self.run_dir, role="gm_turn", content="x", reserved_usd=0.02)
        record = request_ledger.load_request(self.run_dir, rid)
        record["state"] = "received"
        record["usage"] = {"cost": 0.003}
        record["received_seconds"] = 1.5
        settled = request_ledger.settle_received(self.run_dir, record)
        self.assertEqual(settled["state"], "accounted")
        self.assertAlmostEqual(self._status()["usd_spent"], 0.003, places=9)

    def test_real_zero_cost_releases_full_reservation(self):
        write_test_profile(self.run_dir, max_turns=10, max_usd=10)
        rid = request_ledger.begin(self.run_dir, role="gm_turn", content="x", reserved_usd=0.015)
        request_ledger.finish_received(self.run_dir, rid, usage={"cost": 0.0})
        self.assertAlmostEqual(self._status()["usd_spent"], 0.0, places=9)

    def test_release_bounded_by_this_requests_own_reservation_not_global_spend(self):
        # Erster Request: real TEURER als reserviert (Nachbuchung, vorhandenes
        # Verhalten). Zweiter Request: real GUENSTIGER als reserviert
        # (Freigabe). Die Freigabe des zweiten darf NUR seinen eigenen
        # Reserveanteil zurueckgeben, nicht den kumulierten usd_spent
        # unterlaufen (der die Nachbuchung des ersten enthaelt).
        write_test_profile(self.run_dir, max_turns=10, max_usd=10)
        rid1 = request_ledger.begin(
            self.run_dir, role="gm_turn", content="x", reserved_usd=0.01,
            table_id="t", section_id="s", turn_idx=0, participant="p",
        )
        request_ledger.finish_received(self.run_dir, rid1, usage={"cost": 0.05})
        self.assertAlmostEqual(self._status()["usd_spent"], 0.05, places=9)

        rid2 = request_ledger.begin(
            self.run_dir, role="gm_turn", content="y", reserved_usd=0.02,
            table_id="t", section_id="s", turn_idx=1, participant="p",
        )
        self.assertAlmostEqual(self._status()["usd_spent"], 0.07, places=9)
        request_ledger.finish_received(self.run_dir, rid2, usage={"cost": 0.002})
        # 0.07 - (0.02 - 0.002) = 0.052 -- NICHT 0.05 (das waere ein
        # faelschlich gegen den gesamten usd_spent statt gegen die eigene
        # Reservierung gerechneter Rueckbezug).
        self.assertAlmostEqual(self._status()["usd_spent"], 0.052, places=9)


class TestIdempotentReleaseNoDoubleCounting(_RunDirTestCase):
    """B -- Doppel-Abschluss/Retry darf eine Freigabe weder doppelt anwenden
    noch rueckgaengig machen (`reconciled_request_ids`, vorzeichen-agnostisch)."""

    def setUp(self):
        super().setUp()
        write_test_profile(self.run_dir, max_turns=10, max_usd=10)

    def test_double_finish_received_same_lower_usage_no_double_release(self):
        rid = request_ledger.begin(self.run_dir, role="gm_turn", content="x", reserved_usd=0.02)
        request_ledger.finish_received(self.run_dir, rid, usage={"cost": 0.005})
        first = self._status()["usd_spent"]
        request_ledger.finish_received(self.run_dir, rid, usage={"cost": 0.005})
        second = self._status()["usd_spent"]
        self.assertAlmostEqual(first, 0.005, places=9)
        self.assertEqual(first, second)

    def test_settle_received_after_already_accounted_is_noop(self):
        rid = request_ledger.begin(self.run_dir, role="gm_turn", content="x", reserved_usd=0.02)
        request_ledger.finish_received(self.run_dir, rid, usage={"cost": 0.004})
        before = self._status()
        record = request_ledger.load_request(self.run_dir, rid)
        self.assertEqual(record["state"], "accounted")
        result = request_ledger.settle_received(self.run_dir, record)
        self.assertEqual(result, record)
        self.assertEqual(self._status(), before)

    def test_crash_before_accounted_then_retry_releases_exactly_once(self):
        # Analog zu `test_i2_gm_output_bound_and_reconciliation.py::
        # test_reconciliation_write_failure_after_delta_booked_before_accounted_
        # is_retry_safe`, aber fuer die NEUE Freigaberichtung (negatives
        # Delta) -- derselbe R1-Fix-Vertrag darf fuer eine Freigabe nicht
        # anders funktionieren als fuer eine Nachbuchung.
        rid = request_ledger.begin(self.run_dir, role="gm_turn", content="x", reserved_usd=0.02)
        real_write = request_ledger._write_request
        call_count = {"n": 0}

        def _flaky_write(rd, rec_id, data):
            call_count["n"] += 1
            if call_count["n"] == 2:  # received -> accounted, NACH der Freigabe-Buchung.
                raise OSError("simulierter Schreibfehler nach Freigabe-Delta, vor accounted")
            return real_write(rd, rec_id, data)

        with patch.object(request_ledger, "_write_request", side_effect=_flaky_write):
            with self.assertRaises(OSError):
                request_ledger.finish_received(self.run_dir, rid, usage={"cost": 0.003})

        status_after_failure = self._status()
        self.assertAlmostEqual(status_after_failure["usd_spent"], 0.003, places=9)
        self.assertEqual(request_ledger.load_request(self.run_dir, rid)["state"], "received")

        # Retry (frischer Aufruf, dieselbe request_id/Usage) darf die
        # Freigabe NICHT ein zweites Mal buchen.
        request_ledger.finish_received(self.run_dir, rid, usage={"cost": 0.003})
        self.assertAlmostEqual(self._status()["usd_spent"], 0.003, places=9)
        self.assertEqual(request_ledger.load_request(self.run_dir, rid)["state"], "accounted")


class TestUnclearCompletionStaysReserved(_RunDirTestCase):
    """Eigenschaft 3 (unveraendert, hier bestaetigt): Timeout/fehlende Usage/
    ein ERKANNTER-aber-ungueltiger Realwert bleiben konservativ voll
    reserviert -- keine Freigabe auf Hoffnung."""

    def setUp(self):
        super().setUp()
        write_test_profile(self.run_dir, max_turns=10, max_usd=10)

    def test_usage_none_keeps_full_reservation(self):
        rid = request_ledger.begin(self.run_dir, role="gm_turn", content="x", reserved_usd=0.02)
        request_ledger.finish_received(self.run_dir, rid, usage=None)
        self.assertAlmostEqual(self._status()["usd_spent"], 0.02, places=9)

    def test_finish_error_timeout_keeps_full_reservation(self):
        rid = request_ledger.begin(self.run_dir, role="gm_turn", content="x", reserved_usd=0.02)
        request_ledger.finish_error(self.run_dir, rid, error=TimeoutError("synthetic timeout"))
        self.assertAlmostEqual(self._status()["usd_spent"], 0.02, places=9)
        self.assertEqual(request_ledger.load_request(self.run_dir, rid)["state"], "accounted")

    def test_usage_with_invalid_cost_value_keeps_full_reservation(self):
        # Ein ERKANNTER, aber ungueltiger Realwert (NaN) ist Eigenschaft-1
        # fail-closed -- UND damit (Eigenschaft 3) ein unklarer Abschluss,
        # der die Reservierung unveraendert laesst, keine Freigabe.
        rid = request_ledger.begin(self.run_dir, role="gm_turn", content="x", reserved_usd=0.02)
        request_ledger.finish_received(self.run_dir, rid, usage={"cost": float("nan")})
        self.assertAlmostEqual(self._status()["usd_spent"], 0.02, places=9)


class TestCapAtItsBoundary(_RunDirTestCase):
    """Eine Freigabe muss das Budget exakt an die konfigurierte Obergrenze
    zurueckfuehren koennen -- weder darueber (Unterlaufklemme waere falsch
    herum) noch mit einem Rundungsfehler darunter/darueber."""

    def test_release_lands_exactly_on_max_usd_boundary(self):
        write_test_profile(self.run_dir, max_turns=10, max_usd=0.02)
        # Bewusst UEBER dem Cap reserviert (Worst-Case-Reservierung einer
        # grossen Ausgabegrenze, bevor die reale Antwort bekannt ist).
        rid = request_ledger.begin(self.run_dir, role="gm_turn", content="x", reserved_usd=0.05)
        self.assertAlmostEqual(self._status()["usd_spent"], 0.05, places=9)

        request_ledger.finish_received(self.run_dir, rid, usage={"cost": 0.02})
        self.assertAlmostEqual(self._status()["usd_spent"], 0.02, places=9)

        # Exakt an der Grenze (usd_spent >= max_usd) -- ein weiterer Request
        # ist blockiert, OHNE dass die Freigabe das Budget faelschlich unter
        # die Grenze zurueckfuehrt.
        blocked, reason = admission.read_admission_block(self.run_dir, 0.001)
        self.assertTrue(blocked, reason)
        self.assertIn("max_usd erreicht", reason)


class TestRecordUsdDeltaUnderflowClamp(_RunDirTestCase):
    """Defensive Absicherung (kein erwarteter Betriebsfall): ein Delta, das
    rechnerisch groesser ist als der aktuell gebuchte `usd_spent`, darf das
    Feld nicht negativ werden lassen."""

    def setUp(self):
        super().setUp()
        write_test_profile(self.run_dir, max_turns=10, max_usd=10)

    def test_release_larger_than_recorded_usd_spent_clamps_to_zero(self):
        status_path = self.run_dir / "lab.status.json"
        data = json.loads(status_path.read_text(encoding="utf-8"))
        data["usd_spent"] = 0.01
        status_path.write_text(json.dumps(data), encoding="utf-8")
        admission.record_usd_delta(self.run_dir, "synthetic-request-id", -0.05)
        self.assertEqual(self._status()["usd_spent"], 0.0)


if __name__ == "__main__":
    unittest.main()
