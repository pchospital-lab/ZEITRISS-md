#!/usr/bin/env python3
"""
tests/mmo_sim/test_general_nachzug_player_target_ledger_20261216.py —
GENERAL-ALTAIR-NACHZUG-20261216-r1, Werk D (Nutzung/Ledger-Zuordnung).

Belegt per deterministischem Test, dass ein Spielervertreter-Turn (Werk A:
`PersonaApiDriver` auf das Player-Ziel, z.B. via `default_player_driver_
factory` an den Leader-Sitz gebunden) als NICHT-menschlicher Treiber laeuft:

  - Route: `core.runtime.SectionRuntime._route_for` liest `driver.config.
    base_url` == Player-Ziel (NICHT das Hauptlokalziel/GM-Ziel).
  - Modellidentitaet: der tatsaechliche HTTP-Request traegt das Player-
    Fakemodell (Qwen-Platzhalter), nicht das Nemotron-Fakemodell.
  - Request-Ledger-Eintrag vorhanden, `dollar_billed=False` ABER
    `state=accounted` -- echte Reservierung+Ledger+Abschluss, KEIN
    `is_human_driver`-Skip (`core/runtime.py:_admitted_decision`).

Faehrt den ECHTEN `core.runtime.SectionRuntime._admitted_decision`/
`core.request_ledger`-Pfad direkt an (minimaler Harness-Zuschnitt analog
`test_rec1_recovery_wiring_20261123_r1.py:_Rec1Base`) -- NUR
`urllib.request.urlopen` als Transportgrenze gefaked, kein echtes Netz/
Docker/Modell. Fixtureadressen/Keys erkennbar unecht (04)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import unittest.mock as mock
import urllib.error
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import mmo_sim.core.request_ledger as request_ledger  # noqa: E402
import mmo_sim.core.store as store  # noqa: E402
from mmo_sim.adapters.base import ParticipantDecision, ProviderUnavailableError  # noqa: E402
from mmo_sim.adapters.persona_api import PersonaApiConfig, PersonaApiDriver  # noqa: E402
from mmo_sim.core.admission import write_test_profile  # noqa: E402
from mmo_sim.core.controller import TableController  # noqa: E402
from mmo_sim.core.persona_state import PersonaStateStore  # noqa: E402
from mmo_sim.core.runtime import SectionRuntime  # noqa: E402
from mmo_sim.domain.zeitriss.policy import ZeitrissHarvestValidator, ZeitrissTableSizePolicy  # noqa: E402

_DUMMY_SCHEMA = (
    '{"type":"object","required":["v","persona_key","rounds_played"],'
    '"properties":{"v":{"const":2}}}'
)
SECTION_ID = "section-d-player-target"

# Zwei ERKENNBAR unechte, getrennte lokale Ziele (04) -- Hauptlokalziel
# (Nemotron-Fake, hier NICHT benutzt) vs. Player-Ziel (Qwen-Fake, Werk A).
FAKE_PLAYER_BASE = "http://127.0.0.1:18092/v1"
FAKE_PLAYER_MODEL = "qwen-3-local-fake"
FAKE_PLAYER_TOKEN = "test-player-token-not-secret"  # noqa: S105 -- erkennbar unecht


class ScriptedDriver:
    """Minimaler Fake-Treiber fuer den NICHT unter Test stehenden zweiten
    Tischplatz (Vertrag identisch zu `test_rec1_recovery_wiring_20261123_
    r1.py:ScriptedDriver`, eigene Kopie statt Cross-Test-Import)."""

    def __init__(self, script: list[ParticipantDecision]):
        self._script = list(script)
        self.calls = 0

    def decide(self, context: dict) -> ParticipantDecision:
        self.calls += 1
        if not self._script:
            raise RuntimeError("ScriptedDriver: Skript erschoepft")
        return self._script.pop(0)


class _FakeResponse:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _UrlopenScript:
    """Skriptierbarer `urllib.request.urlopen`-Double (identisches Muster
    zu `test_local_tokenhost_routing_2026_11_14.py:_UrlopenScript`):
    liefert pro Aufruf die naechste vorbereitete Antwort, zeichnet jeden
    Request (url/body) auf."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, req, timeout=None, context=None):
        body = req.data
        try:
            parsed_body = json.loads(body) if body else None
        except (json.JSONDecodeError, TypeError):
            parsed_body = body
        self.calls.append({"url": req.full_url, "headers": dict(req.headers), "body": parsed_body})
        if not self._responses:
            raise AssertionError(f"_UrlopenScript: keine weitere Antwort fuer Aufruf #{len(self.calls)}")
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        status, payload = nxt
        return _FakeResponse(status, json.dumps(payload).encode("utf-8"))


class WerkDPlayerTargetLedgerTests(unittest.TestCase):
    """Gemeinsamer Tisch (Leader `leader_pk` + Gast `vanguard`) -- `leader_pk`
    ist in diesen Tests der Spielervertreter-Sitz (Werk A), hier direkt als
    `PersonaApiDriver` auf das Player-Ziel konstruiert (so, wie
    `default_player_driver_factory` ihn bauen wuerde, wenn das Player-Ziel
    konfiguriert ist)."""

    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        root = Path(self._td.name)
        self.run_dir = root / "run"
        self.states_dir = root / "states"
        self.states_dir.mkdir(parents=True)
        schema_path = root / "schema.json"
        schema_path.write_text(_DUMMY_SCHEMA, encoding="utf-8")
        self.ps_store = PersonaStateStore(schema_path=schema_path, default_states_dir=None)
        self.lobby = store.Lobby(self.run_dir, table_size_policy=ZeitrissTableSizePolicy())
        self.lobby.join("leader_pk")
        self.lobby.join("vanguard")
        self.table, derivation = store.create_table_from_offer_log(
            self.lobby, "t-werk-d",
            offer_log_events=[
                {"type": "offer", "id": "o1", "from": "leader_pk", "wants": ["vanguard"]},
                {"type": "consent", "offer_id": "o1", "from": "vanguard", "accept": True},
            ],
            chrononaut_ids={"leader_pk": "chrono-leader", "vanguard": "chrono-vanguard"},
        )
        self.assertIsNotNone(self.table, f"Tisch haette entstehen muessen: {derivation}")
        write_test_profile(self.run_dir)

    def tearDown(self) -> None:
        self._td.cleanup()

    def _make_runtime(self, drivers: dict) -> tuple[SectionRuntime, TableController]:
        controller = TableController(leader_key="leader_pk", drivers=drivers)
        runtime = SectionRuntime(
            lobby=self.lobby, table=self.table, gm_transport=None,
            marker="MARKER-UNUSED", harvest_validator=ZeitrissHarvestValidator(),
            persona_state_store=self.ps_store, harvest_extractor=lambda text, cid_map: {},
        )
        runtime._current_section_id = SECTION_ID
        runtime._states_dir = self.states_dir
        return runtime, controller

    def test_player_target_driver_is_ledgered_nonhuman_route_and_model_match_player_target(self):
        player_config = PersonaApiConfig(
            base_url=FAKE_PLAYER_BASE, api_key=FAKE_PLAYER_TOKEN, model=FAKE_PLAYER_MODEL,
            max_tokens=256, is_dollar_billed=False,
        )
        player_driver = PersonaApiDriver(player_config, "leader_pk")
        # Werk D Kernanspruch: NIE `is_human_driver` (sonst verdeckte
        # Kosten-/Ledger-Abkuerzung in `core/runtime.py:_admitted_decision`).
        self.assertFalse(getattr(player_driver, "is_human_driver", False))

        runtime, controller = self._make_runtime(drivers={
            "leader_pk": player_driver, "vanguard": ScriptedDriver([]),
        })
        runtime._turn_idx = 1

        script = _UrlopenScript([(200, {
            "choices": [{"message": {"content": "Der Spielervertreter entscheidet sich fuer Vorsicht."}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 7},
        })])
        with mock.patch("urllib.request.urlopen", script):
            record = runtime._admitted_decision(
                "persona_decision", controller, "leader_pk", {"system": "s", "user": "u"},
            )

        self.assertEqual(record.decision.text, "Der Spielervertreter entscheidet sich fuer Vorsicht.")
        self.assertEqual(len(script.calls), 1)
        # Modellidentitaet: der tatsaechlich gesendete Request traegt das
        # Player-Fakemodell (Qwen), NICHT irgendein anderes lokales Ziel.
        self.assertEqual(script.calls[0]["body"]["model"], FAKE_PLAYER_MODEL)
        self.assertEqual(script.calls[0]["url"], FAKE_PLAYER_BASE.rstrip("/") + "/chat/completions")

        matches = [
            d for d in request_ledger._all_records(self.run_dir)
            if d.get("table_id") == self.table.table_id and d.get("section_id") == SECTION_ID
            and d.get("role") == "persona_decision" and d.get("participant") == "leader_pk"
        ]
        self.assertEqual(len(matches), 1, "genau ein Ledgereintrag fuer diesen Spielervertreter-Turn.")
        rec = matches[0]
        # Route: `_route_for` liest `driver.config.base_url` -- das Player-
        # Ziel, nicht das (in diesem Test gar nicht konfigurierte) GM-/
        # Hauptlokalziel.
        self.assertEqual(rec["route"], FAKE_PLAYER_BASE)
        # is_dollar_billed=False, ABER verbucht: kein is_human_driver-Skip
        # (der haette `reserved_usd=None`/`route=None`/keinen Ledgereintrag
        # erzeugt, s. `core/runtime.py:_admitted_decision`).
        self.assertFalse(rec["dollar_billed"])
        self.assertEqual(rec["state"], "accounted")
        self.assertEqual(rec["usage"]["prompt_tokens"], 12)
        self.assertEqual(rec["usage"]["completion_tokens"], 7)
        # R2-Vertrag (s. `core/runtime.py`): `result_text` traegt die
        # serialisierte Decision (`_decision_to_ledger_text`), kein roher
        # String -- der tatsaechliche Spielzugtext muss darin enthalten sein.
        self.assertIn("Der Spielervertreter entscheidet sich fuer Vorsicht.", rec["result_text"])

    def test_player_target_empty_content_finish_reason_length_is_ledgered_error_not_silent_turn(self):
        """C/D zusammen: derselbe Spielervertreter-Pfad, aber eine knapp
        limitierte Antwort (leerer `content`, `finish_reason=length`) --
        weder stiller Erfolgszug noch unbehandelter `KeyError`, UND der
        gescheiterte Versandversuch bleibt sichtbar im Ledger (state=sent,
        nicht accounted) statt spurlos zu verschwinden."""
        player_config = PersonaApiConfig(
            base_url=FAKE_PLAYER_BASE, api_key=FAKE_PLAYER_TOKEN, model=FAKE_PLAYER_MODEL,
            max_tokens=8, is_dollar_billed=False,
        )
        player_driver = PersonaApiDriver(player_config, "leader_pk")
        runtime, controller = self._make_runtime(drivers={
            "leader_pk": player_driver, "vanguard": ScriptedDriver([]),
        })
        runtime._turn_idx = 1

        script = _UrlopenScript([(200, {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        })])
        with mock.patch("urllib.request.urlopen", script):
            with self.assertRaises(ProviderUnavailableError) as ctx:
                runtime._admitted_decision(
                    "persona_decision", controller, "leader_pk", {"system": "s", "user": "u"},
                )
        self.assertIn("length", str(ctx.exception))

        matches = [
            d for d in request_ledger._all_records(self.run_dir)
            if d.get("table_id") == self.table.table_id and d.get("section_id") == SECTION_ID
            and d.get("role") == "persona_decision" and d.get("participant") == "leader_pk"
        ]
        self.assertEqual(len(matches), 1, "der Versandversuch bleibt sichtbar im Ledger, auch wenn er fehlschlaegt.")
        rec = matches[0]
        self.assertEqual(rec["route"], FAKE_PLAYER_BASE)
        # `state` erreicht IMMER "accounted" (G3-Fix: `finish_error` schliesst
        # die lokale Buchung ab -- Lifecycle-Status, keine Erfolgsaussage);
        # die tatsaechliche Fehlklassifikation steht im `error`-Feld, UND es
        # gibt KEINEN erfundenen `result_text` (kein stiller Erfolgszug).
        self.assertEqual(rec["state"], "accounted")
        self.assertIn("length", rec.get("error", ""), "der Truncation-Fehler muss im Ledger-Datensatz sichtbar sein.")
        self.assertIsNone(rec.get("result_text"), "kein erfundener Erfolgstext im Ledgerdatensatz.")


if __name__ == "__main__":
    unittest.main()
