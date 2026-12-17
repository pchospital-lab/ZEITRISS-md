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
import os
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
from mmo_sim.adapters.gm_owui import GmOwuiTransport  # noqa: E402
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


# B1-Nachzug (General-PR-Nachzug 2026-12-17): `owui_client.py` liegt unter
# `internal/qa/harness/` OHNE `__init__.py` (kein Paket) -- identisches
# Muster zu `scripts/setup.py`/anderen Testdateien: Verzeichnis an
# sys.path, dann als Top-Level-Modul importieren.
_HARNESS_DIR = _REPO_ROOT / "internal" / "qa" / "harness"
if str(_HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(_HARNESS_DIR))
import owui_client  # noqa: E402
from owui_client import OWUIError  # noqa: E402


class WerkB2UsagePreservedOnErrorTests(unittest.TestCase):
    """B2-Nachzug (General-PR-Nachzug 2026-12-17, Werk B2 bekannte Nutzung
    auch beim Antwortfehler erhalten): acht Fallkombinationen, echte
    Methoden (`PersonaApiDriver`/`runtime._admitted_decision`/
    `request_ledger`), simulierter Transport (`urllib.request.urlopen`
    gepatcht), kein Netz. Eigene Kopie des Tisch-/Runtime-Setups
    (identisches Muster zu `WerkDPlayerTargetLedgerTests` oben -- eigene
    Kopie statt Cross-Test-Import, s. `ScriptedDriver`-Docstring)."""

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
            self.lobby, "t-werk-b2",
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

    def _matches(self):
        return [
            d for d in request_ledger._all_records(self.run_dir)
            if d.get("table_id") == self.table.table_id and d.get("section_id") == SECTION_ID
            and d.get("role") == "persona_decision" and d.get("participant") == "leader_pk"
        ]

    def _run_empty_length_case(self, *, dollar_billed: bool):
        player_config = PersonaApiConfig(
            base_url=FAKE_PLAYER_BASE, api_key=FAKE_PLAYER_TOKEN, model=FAKE_PLAYER_MODEL,
            max_tokens=8, is_dollar_billed=dollar_billed,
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
        matches = self._matches()
        self.assertEqual(len(matches), 1)
        return matches[0]

    def test_cloud_empty_length_preserves_usage_in_error_record(self):
        """Soll (USAGE-REPRO Soll, cloud `dollar_billed=True`): der
        abgeschlossene Fehlerrecord traegt die tatsaechlich empfangenen
        12/8 Tokens -- am Head VOR diesem Nachzug ging das verloren
        (`usage=None`, belegt in USAGE-REPRO.json row 2)."""
        rec = self._run_empty_length_case(dollar_billed=True)
        self.assertEqual(rec["state"], "accounted")
        self.assertTrue(rec["dollar_billed"])
        self.assertEqual(rec["usage"], {"prompt_tokens": 12, "completion_tokens": 8})
        self.assertIsNone(rec.get("result_text"), "kein erfundener Erfolgstext trotz bekannter Usage.")
        self.assertIn("length", rec.get("error", ""))

    def test_local_empty_length_preserves_usage_in_error_record(self):
        """Dieselbe Erhaltung gilt lokal (`dollar_billed=False`, reserved 0.0
        -- USAGE-REPRO.json row 6)."""
        rec = self._run_empty_length_case(dollar_billed=False)
        self.assertEqual(rec["state"], "accounted")
        self.assertFalse(rec["dollar_billed"])
        self.assertEqual(rec["usage"], {"prompt_tokens": 12, "completion_tokens": 8})
        self.assertIsNone(rec.get("result_text"))
        self.assertIn("length", rec.get("error", ""))

    def _run_good_stop_control_case(self, *, dollar_billed: bool):
        player_config = PersonaApiConfig(
            base_url=FAKE_PLAYER_BASE, api_key=FAKE_PLAYER_TOKEN, model=FAKE_PLAYER_MODEL,
            max_tokens=8, is_dollar_billed=dollar_billed,
        )
        player_driver = PersonaApiDriver(player_config, "leader_pk")
        runtime, controller = self._make_runtime(drivers={
            "leader_pk": player_driver, "vanguard": ScriptedDriver([]),
        })
        runtime._turn_idx = 1
        script = _UrlopenScript([(200, {
            "choices": [{"message": {"content": "Ja, vollstaendige Antwort."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        })])
        with mock.patch("urllib.request.urlopen", script):
            runtime._admitted_decision(
                "persona_decision", controller, "leader_pk", {"system": "s", "user": "u"},
            )
        matches = self._matches()
        self.assertEqual(len(matches), 1)
        return matches[0]

    def test_cloud_good_stop_control_retains_usage(self):
        """Kontrolle (USAGE-REPRO Soll, row 3/4): eine gueltige Antwort
        behaelt ihre Usage unveraendert -- bereits vor diesem Nachzug
        korrekt, bleibt es nach den B1/B2-Aenderungen."""
        rec = self._run_good_stop_control_case(dollar_billed=True)
        self.assertEqual(rec["state"], "accounted")
        self.assertEqual(rec["usage"], {"prompt_tokens": 12, "completion_tokens": 8})
        self.assertIsNotNone(rec.get("result_text"))

    def test_local_good_stop_control_retains_usage(self):
        rec = self._run_good_stop_control_case(dollar_billed=False)
        self.assertEqual(rec["state"], "accounted")
        self.assertEqual(rec["usage"], {"prompt_tokens": 12, "completion_tokens": 8})
        self.assertIsNotNone(rec.get("result_text"))

    def test_owui_error_path_preserves_known_usage(self):
        """OWUI mitbehandelt: `OWUIChat.say` wirft VOR dem Setzen von
        `self.last_usage` -- die bekannte Usage haengt jetzt am Fehler
        selbst (`.usage`-Attribut), statt verloren zu gehen. Direkter Test
        auf `OWUIChat.say` (echter Produktions-GM-Transportpfad), kein
        Umweg ueber `runtime`/`request_ledger` (OWUI ist kein Ledger-Treiber
        in diesem Testsetup)."""
        chat = owui_client.OWUIChat(
            base_url="http://127.0.0.1:18011", api_key="test-fixture-owui-token-not-secret",
            model="fixture-owui-model",
        )
        payload = {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }

        class _FakeResp:
            def __init__(self, body):
                self._body = json.dumps(body).encode("utf-8")

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch("urllib.request.urlopen", lambda req, timeout=None, context=None: _FakeResp(payload)):
            with self.assertRaises(OWUIError) as ctx:
                chat.say("Nutzertext")
        self.assertEqual(ctx.exception.usage, {"prompt_tokens": 12, "completion_tokens": 8})

    def test_owui_dict_content_structure_error_preserves_known_usage(self):
        """Rework-Runde 3: der B1-NEU eingefuehrte `ProviderMessageStructure
        Error`-Zweig (wahrheitswertiger, aber nicht-str `content`, z.B.
        `dict`) war der einzige B2-Luecke-Zweig, der die Usage noch NICHT
        trug -- symmetrisch zum `ProviderContentUnavailable`-Zweig (Test
        oben) ergaenzt. Direkter Test auf `OWUIChat.say`, kein Umweg ueber
        `runtime`/`request_ledger`."""
        chat = owui_client.OWUIChat(
            base_url="http://127.0.0.1:18011", api_key="test-fixture-owui-token-not-secret",
            model="fixture-owui-model",
        )
        payload = {
            "choices": [{"message": {"content": {"text": "kein Textvertrag"}}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }

        class _FakeResp:
            def __init__(self, body):
                self._body = json.dumps(body).encode("utf-8")

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch("urllib.request.urlopen", lambda req, timeout=None, context=None: _FakeResp(payload)):
            with self.assertRaises(OWUIError) as ctx:
                chat.say("Nutzertext")
        self.assertIn("Unerwartete Response-Struktur", str(ctx.exception))
        self.assertEqual(ctx.exception.usage, {"prompt_tokens": 12, "completion_tokens": 8})
        self.assertFalse(any(m.get("role") == "assistant" for m in chat.history), "kein dict-Eintrag in der History.")

    def test_persona_api_list_content_structure_error_preserves_known_usage(self):
        """Dieselbe B2-Luecke, geschlossen am zweiten betroffenen Aufrufer
        (`PersonaApiDriver.decide`, `list`-Content statt `dict`, andere
        Formvariante desselben `ProviderMessageStructureError`-Zweigs)."""
        config = PersonaApiConfig(
            base_url=FAKE_PLAYER_BASE, api_key=FAKE_PLAYER_TOKEN, model=FAKE_PLAYER_MODEL,
            max_tokens=8, is_dollar_billed=True,
        )
        driver = PersonaApiDriver(config, "fixture-persona-structure")
        script = _UrlopenScript([(200, {
            "choices": [{"message": {"content": ["kein Textvertrag"]}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        })])
        with mock.patch("urllib.request.urlopen", script):
            with self.assertRaises(ProviderUnavailableError) as ctx:
                driver.decide({"system": "s", "user": "u"})
        self.assertIn("unerwartete Response-Struktur", str(ctx.exception))
        self.assertEqual(ctx.exception.usage, {"prompt_tokens": 12, "completion_tokens": 8})

    def test_malformed_string_usage_from_provider_is_not_persisted_and_record_stays_readable(self):
        """P2-Nachzug (General-PR-Nachzug-20261217-r2): ein formfalscher
        Provider liefert eine String-`usage` statt eines Dicts (z.B. am
        abgeschnittenen `finish_reason=length`-Fehlerzweig, s. `err.usage =
        resp.get("usage") or None` in `persona_api.py`). VOR dem Fix haette
        `finish_error` das Feld roh persistiert (`if usage is not None:
        data["usage"]=usage`) -- ein anschliessender `load_request()`-
        Readback waere an `_classify_or_raise`s `_CONTROL_FIELD_TYPES`-
        Pruefung (`"usage"` muss `dict` sein, wenn praesent) mit
        `IndeterminateRequestRecordError` gescheitert. NACH dem Fix
        (`isinstance(usage, dict)`) bleibt die String-Usage unpersistiert =
        unbekannt, der Record bleibt ein sauberer, lesbarer Fehlerdatensatz."""
        player_config = PersonaApiConfig(
            base_url=FAKE_PLAYER_BASE, api_key=FAKE_PLAYER_TOKEN, model=FAKE_PLAYER_MODEL,
            max_tokens=8, is_dollar_billed=True,
        )
        player_driver = PersonaApiDriver(player_config, "leader_pk")
        runtime, controller = self._make_runtime(drivers={
            "leader_pk": player_driver, "vanguard": ScriptedDriver([]),
        })
        runtime._turn_idx = 1
        script = _UrlopenScript([(200, {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": "not-a-dict-usage-string",
        })])
        with mock.patch("urllib.request.urlopen", script):
            with self.assertRaises(ProviderUnavailableError):
                runtime._admitted_decision(
                    "persona_decision", controller, "leader_pk", {"system": "s", "user": "u"},
                )
        matches = self._matches()
        self.assertEqual(len(matches), 1)
        request_id = matches[0]["id"]
        # Readback ueber den ECHTEN `load_request`-Pfad -- vor dem Fix haette
        # dies `IndeterminateRequestRecordError` geworfen (String statt dict
        # im persistierten `usage`-Feld).
        rec = request_ledger.load_request(self.run_dir, request_id)
        self.assertEqual(rec["state"], "accounted")
        self.assertIsNone(rec.get("result_text"))
        self.assertIsNone(rec.get("usage"), "formfalsche Usage bleibt unbekannt statt persistiert.")
        self.assertIn("length", rec.get("error", ""))

    def test_list_usage_from_provider_is_not_persisted_and_record_stays_readable(self):
        """Dieselbe Formfehlerklasse, andere Nicht-Dict-Variante (`list`
        statt `str`) -- derselbe Schutz."""
        player_config = PersonaApiConfig(
            base_url=FAKE_PLAYER_BASE, api_key=FAKE_PLAYER_TOKEN, model=FAKE_PLAYER_MODEL,
            max_tokens=8, is_dollar_billed=True,
        )
        player_driver = PersonaApiDriver(player_config, "leader_pk")
        runtime, controller = self._make_runtime(drivers={
            "leader_pk": player_driver, "vanguard": ScriptedDriver([]),
        })
        runtime._turn_idx = 1
        script = _UrlopenScript([(200, {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": ["not", "a", "dict"],
        })])
        with mock.patch("urllib.request.urlopen", script):
            with self.assertRaises(ProviderUnavailableError):
                runtime._admitted_decision(
                    "persona_decision", controller, "leader_pk", {"system": "s", "user": "u"},
                )
        matches = self._matches()
        self.assertEqual(len(matches), 1)
        request_id = matches[0]["id"]
        rec = request_ledger.load_request(self.run_dir, request_id)
        self.assertEqual(rec["state"], "accounted")
        self.assertIsNone(rec.get("result_text"))
        self.assertIsNone(rec.get("usage"), "formfalsche Usage bleibt unbekannt statt persistiert.")

    def test_valid_dict_usage_still_preserved_through_real_persona_path_readback(self):
        """Regression/Erhalt: eine gueltige 12/8-Dict-Usage bleibt durch
        `load_request` sichtbar -- derselbe Pfad wie oben, NUR mit gueltigem
        Dict statt String/List."""
        rec_direct = self._run_empty_length_case(dollar_billed=True)
        request_id = rec_direct["id"]
        rec = request_ledger.load_request(self.run_dir, request_id)
        self.assertEqual(rec["state"], "accounted")
        self.assertEqual(rec["usage"], {"prompt_tokens": 12, "completion_tokens": 8})

    def test_no_double_counting_single_record_and_single_add_seconds_call(self):
        """Keine Doppelbuchung: genau EIN Ledgereintrag UND `add_seconds`
        genau EINMAL aufgerufen (kein zweiter Nachtrag durch eine der
        beiden `_write_request`-Phasen in `finish_error`)."""
        with mock.patch(
            "mmo_sim.core.request_ledger.add_seconds", wraps=request_ledger.add_seconds,
        ) as spy:
            rec = self._run_empty_length_case(dollar_billed=True)
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(len(self._matches()), 1)
        self.assertEqual(rec["usage"], {"prompt_tokens": 12, "completion_tokens": 8})

    def test_no_usd_delta_synthesized_from_token_only_error_usage(self):
        """G2b/B1-Nachzug-Vertrag bleibt unveraendert: ein Token-only-
        Fehlerabschluss bucht KEIN `usd_reconciled=True` und KEIN Delta --
        `finish_error` ruft (anders als `finish_received`) `record_usd_
        delta` nie auf. `reserved_usd` bleibt exakt der VOR dem Versand
        committete Wert (Case 05, kein Refund)."""
        with mock.patch(
            "mmo_sim.core.request_ledger.record_usd_delta", wraps=request_ledger.record_usd_delta,
        ) as spy:
            rec = self._run_empty_length_case(dollar_billed=True)
        spy.assert_not_called()
        self.assertFalse(rec["usd_reconciled"], "finish_error darf usd_reconciled nie auf True setzen.")
        self.assertIsInstance(rec["reserved_usd"], float)

    def test_finish_error_without_usage_argument_is_backward_compatible(self):
        """Bestehende Aufrufer von `finish_error` ohne `usage` muessen weiter
        funktionieren (Default `None` -> Verhalten wie vor diesem Nachzug,
        direkt auf Ledger-Ebene geprueft, ohne Adapter-Transport)."""
        request_id = request_ledger.begin(
            self.run_dir, role="persona_decision", content="c", reserved_usd=0.25,
            route=FAKE_PLAYER_BASE, output_limit_tokens=8,
            table_id=self.table.table_id, section_id=SECTION_ID,
            turn_idx=99, participant="leader_pk", dollar_billed=True,
        )
        request_ledger.finish_error(self.run_dir, request_id, error=RuntimeError("boom"), seconds=0.01)
        data = request_ledger.load_request(self.run_dir, request_id)
        self.assertEqual(data["state"], "accounted")
        self.assertIsNone(data["usage"], "ohne uebergebene usage bleibt das Feld wie vor dem Nachzug None.")
        self.assertIn("boom", data["error"])


_GM_SL_CLIENT_PY = _REPO_ROOT / "internal" / "qa" / "harness" / "agent_mp" / "sl_client.py"
FAKE_GM_OWUI_URL = "http://127.0.0.1:18080"
FAKE_GM_OWUI_KEY = "owui-fake-key-not-secret"  # noqa: S105 -- erkennbar unecht
FAKE_GM_PRESET_ID = "zeitriss-sonnet"
FAKE_GM_KB_ID = "9ad88aff-aaaa-bbbb-cccc-fakekbid0001"


class WerkB2GmSubmitUsagePreservedOnErrorTests(unittest.TestCase):
    """Rework-Runde 1 (B2 OWUI/1129, 01_NACHZUG_ALTAIR.md §B2 nennt OWUI
    ausdruecklich): fuehrt den Turn ueber den ECHTEN Produktions-GM-Pfad aus
    -- `SectionRuntime.submit()` -> `store.submit_to_sl()` ->
    `GmOwuiTransport.turn()` -> `agent_mp.sl_client.SLSession.turn()` ->
    `owui_client.OWUIChat.say()` -- NICHT nur `OWUIChat.say` isoliert (s.
    `WerkB2UsagePreservedOnErrorTests.test_owui_error_path_preserves_known_
    usage` oben). Prueft `runtime.py:1129` wirklich an der echten Naht.
    NUR `urllib.request.urlopen` als Transportgrenze gefaked, kein Netz."""

    def setUp(self) -> None:
        self._env_backup = dict(os.environ)
        self._td = tempfile.TemporaryDirectory()
        root = Path(self._td.name)
        self.run_dir = root / "run"
        self.gm_run_dir = root / "gm-run"
        self.states_dir = root / "states"
        self.states_dir.mkdir(parents=True)
        schema_path = root / "schema.json"
        schema_path.write_text(_DUMMY_SCHEMA, encoding="utf-8")
        self.ps_store = PersonaStateStore(schema_path=schema_path, default_states_dir=None)
        self.lobby = store.Lobby(self.run_dir, table_size_policy=ZeitrissTableSizePolicy())
        self.lobby.join("leader_pk")
        self.lobby.join("vanguard")
        self.table, derivation = store.create_table_from_offer_log(
            self.lobby, "t-werk-b2-gm",
            offer_log_events=[
                {"type": "offer", "id": "o1", "from": "leader_pk", "wants": ["vanguard"]},
                {"type": "consent", "offer_id": "o1", "from": "vanguard", "accept": True},
            ],
            chrononaut_ids={"leader_pk": "chrono-leader", "vanguard": "chrono-vanguard"},
        )
        self.assertIsNotNone(self.table, f"Tisch haette entstehen muessen: {derivation}")
        write_test_profile(self.run_dir)
        os.environ["OPENWEBUI_URL"] = FAKE_GM_OWUI_URL
        os.environ["OPENWEBUI_API_KEY"] = FAKE_GM_OWUI_KEY

    def tearDown(self) -> None:
        self._td.cleanup()
        os.environ.clear()
        os.environ.update(self._env_backup)

    def _make_runtime(self, gm_transport):
        controller = TableController(leader_key="leader_pk", drivers={
            "leader_pk": ScriptedDriver([]), "vanguard": ScriptedDriver([]),
        })
        runtime = SectionRuntime(
            lobby=self.lobby, table=self.table, gm_transport=gm_transport,
            marker="MARKER-UNUSED", harvest_validator=ZeitrissHarvestValidator(),
            persona_state_store=self.ps_store, harvest_extractor=lambda text, cid_map: {},
        )
        runtime._current_section_id = SECTION_ID
        runtime._states_dir = self.states_dir
        return runtime, controller

    def _gm_matches(self):
        return [
            d for d in request_ledger._all_records(self.run_dir)
            if d.get("table_id") == self.table.table_id and d.get("role") == "gm_turn"
        ]

    def test_real_gm_submit_path_empty_length_usage_outcome(self):
        """Beleg ueber die ECHTE Kette (kein Fake-GM-Transport):
        `finish_reason=length` + leerer `content`, Usage 12/8 bekannt. Prueft
        kein erfundener Erfolg, keine Doppelbuchung, kein synthetischer
        $-Wert -- UND dass die bekannte Usage end-to-end im Ledger-
        Fehlerrecord ankommt (Rework-Runde 2 hat den Transfer in
        `sl_client.py:turn`s Exception-Rekonstruktion ergaenzt; positive
        Assertion unten, kein Negativbefund mehr)."""
        transport = GmOwuiTransport(
            _GM_SL_CLIENT_PY, self.gm_run_dir, table_id=self.table.table_id,
            sl_model=FAKE_GM_PRESET_ID, kb_id=FAKE_GM_KB_ID, is_dollar_billed=True,
        )
        runtime, controller = self._make_runtime(transport)
        runtime._turn_idx = 1
        script = _UrlopenScript([(200, {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        })])
        with mock.patch("urllib.request.urlopen", script):
            with self.assertRaises(Exception) as ctx:
                runtime.submit(
                    controller, "leader_pk", "Wire-Text.", "2026-12-17T12:00:00", reserved_usd=0.25,
                )
        self.assertIn("Antwort abgeschnitten", str(ctx.exception))
        matches = self._gm_matches()
        self.assertEqual(len(matches), 1, "der Versandversuch bleibt sichtbar im Ledger.")
        rec = matches[0]
        self.assertEqual(rec["state"], "accounted")
        self.assertIsNone(rec.get("result_text"), "kein erfundener Erfolgstext.")
        self.assertIn("length", rec.get("error", ""))
        self.assertFalse(rec.get("usd_reconciled", False), "kein synthetischer $-Wert ueber finish_error.")
        self.assertEqual(rec["reserved_usd"], 0.25, "Reservierung bleibt unangetastet (Case 05, kein Refund).")
        # Rework-Runde 2 (B2 sl_client.py-Fix): die Usage ueberlebt jetzt die
        # Exception-Rekonstruktion in `agent_mp/sl_client.py:SLSession.turn()`
        # und erreicht den Ledger-Fehlerrecord -- echte positive Assertion
        # statt des vorherigen Negativbefund-`print` (Rework-Runde 1).
        self.assertEqual(
            rec.get("usage"), {"prompt_tokens": 12, "completion_tokens": 8},
            "bekannte Usage des fehlgeschlagenen GM-Turns bleibt im Fehlerledger erhalten.",
        )
        print(f"[REWORK-2-GM-SUBMIT-USAGE-OUTCOME] usage={rec.get('usage')!r}")

    def test_real_gm_submit_path_malformed_string_usage_is_not_persisted_and_record_stays_readable(self):
        """P2-Nachzug (General-PR-Nachzug-20261217-r2): derselbe Schutz ueber
        den ECHTEN Produktions-GM-Pfad (`SectionRuntime.submit()` ->
        `GmOwuiTransport`-> `sl_client`-> `OWUIChat.say`) -- ein formfalscher
        Provider liefert eine String-`usage`; `finish_error` darf sie NICHT
        persistieren, der anschliessende `load_request()`-Readback muss
        lesbar bleiben (state accounted, result_text None, KEINE Usage)."""
        transport = GmOwuiTransport(
            _GM_SL_CLIENT_PY, self.gm_run_dir, table_id=self.table.table_id,
            sl_model=FAKE_GM_PRESET_ID, kb_id=FAKE_GM_KB_ID, is_dollar_billed=True,
        )
        runtime, controller = self._make_runtime(transport)
        runtime._turn_idx = 1
        script = _UrlopenScript([(200, {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": "not-a-dict-usage-string",
        })])
        with mock.patch("urllib.request.urlopen", script):
            with self.assertRaises(Exception) as ctx:
                runtime.submit(
                    controller, "leader_pk", "Wire-Text.", "2026-12-17T12:00:00", reserved_usd=0.25,
                )
        self.assertIn("Antwort abgeschnitten", str(ctx.exception))
        matches = self._gm_matches()
        self.assertEqual(len(matches), 1)
        request_id = matches[0]["id"]
        # Readback ueber den ECHTEN `load_request`-Pfad -- vor dem Fix haette
        # dies `IndeterminateRequestRecordError` geworfen.
        rec = request_ledger.load_request(self.run_dir, request_id)
        self.assertEqual(rec["state"], "accounted")
        self.assertIsNone(rec.get("result_text"), "kein erfundener Erfolgstext.")
        self.assertIsNone(rec.get("usage"), "formfalsche Usage bleibt unbekannt statt persistiert.")
        self.assertIn("length", rec.get("error", ""))
        self.assertFalse(rec.get("usd_reconciled", False), "kein synthetischer $-Wert ueber finish_error.")
        self.assertEqual(rec["reserved_usd"], 0.25, "Reservierung bleibt unangetastet (Case 05, kein Refund).")

    def test_real_gm_submit_path_valid_dict_usage_still_preserved_through_readback(self):
        """Regression/Erhalt am GM-Pfad: 12/8-Dict-Usage bleibt im Readback
        erhalten -- derselbe Pfad wie `test_real_gm_submit_path_empty_
        length_usage_outcome` oben, zusaetzlich ueber `load_request`
        verifiziert."""
        transport = GmOwuiTransport(
            _GM_SL_CLIENT_PY, self.gm_run_dir, table_id=self.table.table_id,
            sl_model=FAKE_GM_PRESET_ID, kb_id=FAKE_GM_KB_ID, is_dollar_billed=True,
        )
        runtime, controller = self._make_runtime(transport)
        runtime._turn_idx = 1
        script = _UrlopenScript([(200, {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        })])
        with mock.patch("urllib.request.urlopen", script):
            with self.assertRaises(Exception):
                runtime.submit(
                    controller, "leader_pk", "Wire-Text.", "2026-12-17T12:00:00", reserved_usd=0.25,
                )
        matches = self._gm_matches()
        self.assertEqual(len(matches), 1)
        request_id = matches[0]["id"]
        rec = request_ledger.load_request(self.run_dir, request_id)
        self.assertEqual(rec["state"], "accounted")
        self.assertEqual(rec["usage"], {"prompt_tokens": 12, "completion_tokens": 8})

    def test_real_gm_submit_path_no_double_counting(self):
        with mock.patch(
            "mmo_sim.core.request_ledger.add_seconds", wraps=request_ledger.add_seconds,
        ) as spy:
            transport = GmOwuiTransport(
                _GM_SL_CLIENT_PY, self.gm_run_dir, table_id=self.table.table_id,
                sl_model=FAKE_GM_PRESET_ID, kb_id=FAKE_GM_KB_ID, is_dollar_billed=True,
            )
            runtime, controller = self._make_runtime(transport)
            runtime._turn_idx = 1
            script = _UrlopenScript([(200, {
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8},
            })])
            with mock.patch("urllib.request.urlopen", script):
                with self.assertRaises(Exception):
                    runtime.submit(
                        controller, "leader_pk", "Wire-Text.", "2026-12-17T12:00:00", reserved_usd=0.25,
                    )
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(len(self._gm_matches()), 1)


if __name__ == "__main__":
    unittest.main()
