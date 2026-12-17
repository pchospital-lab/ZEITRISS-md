#!/usr/bin/env python3
"""
tests/mmo_sim/test_general_nachzug_player_factory_and_classify_20261216.py —
GENERAL-ALTAIR-NACHZUG-20261216-r1.

Zwei getrennte, deterministische Belege ohne jeden echten Datei-/
Netzzugriff:

  - Werk #2 (B): `mmo_sim/adapters/base.py:classify_provider_message_
    content` als reine Funktion -- Antwortpraezedenz, leer/finish_reason,
    Reasoning-Diagnoseflag, formfalsche Response.
  - Werk #1 (A.2/A.3): `mmo_sim/adapters/factories.py:default_player_
    driver_factory` -- UNGESETZTES Player-Ziel delegiert 1:1 an die
    (hier per Test-Double ersetzte) bestehende Persona-Factory; GESETZTES
    Player-Ziel baut einen eigenen `PersonaApiDriver` mit `is_dollar_
    billed=False`. `setup.resolve_model_provider` wird am bereits
    geladenen Modulobjekt gepatcht -- `Path.home()`/die echte
    `~/.openwebui_env` werden in diesem Test NIE erreicht."""
from __future__ import annotations

import sys
import types
import unittest
import unittest.mock as mock
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
# O6-A (identisches Muster zu `test_local_tokenhost_routing_2026_11_14.py`):
# `mmo_sim` (das echte Paket an REPO_ROOT) MUSS importiert/gecacht werden,
# BEVOR `scripts/` auf sys.path landet -- `setup.py` fuegt sich selbst an
# sys.path[0] an (fuer `import local_model_profile`), was einen SPAETEREN
# frischen `import mmo_sim` sonst auf das gleichnamige Launcher-Shim
# `scripts/mmo_sim.py` statt des echten Pakets treffen liesse.
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from mmo_sim.adapters.base import (  # noqa: E402
    ProviderContentUnavailable,
    ProviderMessageStructureError,
    ProviderUnavailableError,
    classify_provider_message_content,
)
from mmo_sim.adapters import factories as factories_mod  # noqa: E402
from mmo_sim.adapters.persona_api import PersonaApiConfig, PersonaApiDriver  # noqa: E402

_SCRIPTS_DIR = _REPO_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
import setup as setup_mod  # noqa: E402

# B1-Nachzug (General-PR-Nachzug 2026-12-17): `owui_client.py` liegt unter
# `internal/qa/harness/` OHNE `__init__.py` (kein Paket) -- identisches
# Muster zu `scripts/setup.py` oben: Verzeichnis an sys.path, dann als
# Top-Level-Modul importieren (owui_client.py insertiert `_REPO_ROOT`
# bereits selbst fuer seinen eigenen `mmo_sim.adapters.base`-Import).
_HARNESS_DIR = _REPO_ROOT / "internal" / "qa" / "harness"
if str(_HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(_HARNESS_DIR))
import owui_client  # noqa: E402
from owui_client import OWUIChat, OWUIError  # noqa: E402

import json as _json  # noqa: E402


class _FakeHttpResponse:
    """Minimaler `urllib.request.urlopen`-Ersatz: liefert EINEN vorbereiteten
    JSON-Body, egal welcher Request kommt (reicht fuer die Ein-Request-Tests
    hier; kein echtes Netz, kein Retry-/Backoff-Pfad beruehrt)."""

    def __init__(self, payload: dict):
        self._body = _json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _fake_urlopen(payload: dict):
    def _call(req, timeout=None, context=None):  # noqa: ARG001 -- Signatur muss passen
        return _FakeHttpResponse(payload)

    return _call


class ClassifyProviderMessageContentTests(unittest.TestCase):
    """B: reine Funktionspruefung, kein HTTP/Adapter noetig."""

    def test_good_stop_valid_content_returned_unchanged(self):
        """B1-Nachzug (General-PR-Nachzug 2026-12-17): gueltiger str OHNE
        `finish_reason=length` bleibt unveraendert -- ERSETZT die alte
        Annahme `test_truthy_content_wins_regardless_of_finish_reason`, die
        `finish_reason=length` noch MIT Teiltext akzeptierte (jetzt B1-
        Fehlerfall, s. `test_nonempty_content_with_finish_reason_length_is_
        now_rejected` unten)."""
        self.assertEqual(
            classify_provider_message_content({"content": "Text."}, "stop"), "Text.",
        )
        self.assertEqual(
            classify_provider_message_content({"content": "Text."}, None), "Text.",
        )

    def test_good_stop_with_reasoning_present_content_unchanged(self):
        """Zusaetzliches `reasoning_content` aendert den akzeptierten String
        nicht -- bleibt unveraendert gueltig."""
        self.assertEqual(
            classify_provider_message_content(
                {"content": "Text.", "reasoning_content": "irrelevant"}, None,
            ),
            "Text.",
        )

    def test_nonempty_content_with_finish_reason_length_is_now_rejected(self):
        """B1-Nachzug (01_NACHZUG_ALTAIR.md §B1): ein nichtleerer Teiltext MIT
        `finish_reason=length` ist jetzt ein benannter Fehler, kein
        Teilerfolg -- der Teiltext wird NICHT uebernommen."""
        with self.assertRaises(ProviderContentUnavailable) as ctx:
            classify_provider_message_content(
                {"content": "Er oeffnet die Tuer und sieht"}, "length",
            )
        self.assertTrue(ctx.exception.truncated)

    def test_whitespace_only_content_is_rejected_as_no_usable_content(self):
        """B1-Nachzug: ein reiner Whitespace-String ist kein verwertbarer
        Endinhalt (Alt-Bug: war truthy, wurde deshalb vorher unveraendert
        zurueckgegeben) -- `truncated=False`, da `finish_reason != \"length\"`."""
        with self.assertRaises(ProviderContentUnavailable) as ctx:
            classify_provider_message_content({"content": "  \n\t"}, "stop")
        self.assertFalse(ctx.exception.truncated)
        self.assertFalse(ctx.exception.had_reasoning)

    def test_dict_content_raises_message_structure_error(self):
        """B1-Nachzug: wahrheitswertiger, aber nicht-str `content` (`dict`)
        -> `ProviderMessageStructureError`, kein stiller dict-Erfolg."""
        with self.assertRaises(ProviderMessageStructureError):
            classify_provider_message_content(
                {"content": {"text": "kein Textvertrag"}}, "stop",
            )

    def test_list_content_raises_message_structure_error(self):
        with self.assertRaises(ProviderMessageStructureError):
            classify_provider_message_content({"content": ["kein Textvertrag"]}, "stop")

    def test_empty_content_finish_reason_length_is_truncated(self):
        with self.assertRaises(ProviderContentUnavailable) as ctx:
            classify_provider_message_content({"content": ""}, "length")
        self.assertTrue(ctx.exception.truncated)
        self.assertFalse(ctx.exception.had_reasoning)

    def test_empty_content_no_finish_reason_no_reasoning(self):
        with self.assertRaises(ProviderContentUnavailable) as ctx:
            classify_provider_message_content({"content": None}, None)
        self.assertFalse(ctx.exception.truncated)
        self.assertFalse(ctx.exception.had_reasoning)

    def test_empty_content_with_reasoning_flags_had_reasoning_not_truncated(self):
        with self.assertRaises(ProviderContentUnavailable) as ctx:
            classify_provider_message_content(
                {"content": "", "reasoning_content": "denkt nach..."}, "stop",
            )
        self.assertFalse(ctx.exception.truncated)
        self.assertTrue(ctx.exception.had_reasoning)

    def test_empty_content_with_reasoning_and_length_both_flags_true(self):
        with self.assertRaises(ProviderContentUnavailable) as ctx:
            classify_provider_message_content({"content": "", "reasoning": "x"}, "length")
        self.assertTrue(ctx.exception.truncated)
        self.assertTrue(ctx.exception.had_reasoning)

    def test_non_dict_message_raises_attribute_error_not_a_new_error_type(self):
        """Formfalsche Response (`message` kein dict): derselbe generelle
        `AttributeError`-Fehlerpfad, den beide Aufrufer (persona_api.py/
        owui_client.py) bereits fuer andere Strukturfehler besitzen -- kein
        zweiter, abweichender Fehlertyp nur fuer diesen Randfall."""
        with self.assertRaises(AttributeError):
            classify_provider_message_content(None, None)


class DefaultPlayerDriverFactoryTests(unittest.TestCase):
    """A.2/A.3: Delegations-/Baukontrakt, OHNE echten Datei-/Netzzugriff."""

    def test_unset_player_target_delegates_identically_to_persona_factory(self):
        sentinel_driver = object()
        build_calls: list[tuple] = []

        def fake_persona_factory(data_dir, profile=None):
            build_calls.append((data_dir, profile))

            def inner(persona_key):
                inner.calls.append(persona_key)
                return sentinel_driver

            inner.calls = []
            return inner

        with mock.patch.object(factories_mod, "default_persona_driver_factory", fake_persona_factory), \
             mock.patch.object(setup_mod, "resolve_model_provider", return_value=("legacy", None, None)):
            factory = factories_mod.default_player_driver_factory(Path("/tmp/does-not-matter"))
            driver = factory("leader_pk")
        self.assertIs(driver, sentinel_driver, "UNGESETZT muss den Fallback-Treiber 1:1 zurueckgeben.")
        self.assertEqual(len(build_calls), 1, "die Fallback-Factory wird genau einmal gebaut (nicht pro Aufruf neu).")

    def test_player_target_configured_builds_own_persona_api_driver_not_dollar_billed(self):
        fake_profile = types.SimpleNamespace(
            player_base_url="http://127.0.0.1:18092/v1",
            player_model="qwen-3-local-fake",
            player_api_key="test-player-token-not-secret",
            player_max_tokens=256,
        )
        with mock.patch.object(
            setup_mod, "resolve_model_provider", return_value=("local", fake_profile, None),
        ):
            factory = factories_mod.default_player_driver_factory(Path("/tmp/does-not-matter"))
            driver = factory("leader_pk")
        self.assertIsInstance(driver, PersonaApiDriver)
        self.assertEqual(driver.config.base_url, fake_profile.player_base_url)
        self.assertEqual(driver.config.model, fake_profile.player_model)
        self.assertEqual(driver.config.api_key, fake_profile.player_api_key)
        self.assertEqual(driver.config.max_tokens, fake_profile.player_max_tokens)
        self.assertFalse(driver.is_dollar_billed)
        self.assertFalse(getattr(driver, "is_human_driver", False))

    def test_hold_raises_visibly_no_silent_fallback(self):
        with mock.patch.object(
            setup_mod, "resolve_model_provider",
            return_value=("hold", None, "widerspruechliche Testbedingung"),
        ):
            factory = factories_mod.default_player_driver_factory(Path("/tmp/does-not-matter"))
            with self.assertRaises(RuntimeError) as ctx:
                factory("leader_pk")
        self.assertIn("widerspruechliche Testbedingung", str(ctx.exception))


class PersonaApiDriverContentContractTests(unittest.TestCase):
    """B1-Nachzug: derselbe Antwortvertrag ueber den ECHTEN Aufruferpfad
    `PersonaApiDriver.decide` -- simulierter Transport (`urllib.request.
    urlopen` gepatcht), kein Netz."""

    def _driver(self) -> PersonaApiDriver:
        config = PersonaApiConfig(
            base_url="http://127.0.0.1:18099/v1", api_key="test-fixture-token-not-secret",
            model="fixture-model", max_tokens=64,
        )
        return PersonaApiDriver(config, "fixture-persona")

    def test_good_stop_content_returned_unchanged(self):
        driver = self._driver()
        payload = {
            "choices": [{"message": {"content": "Vollstaendige Antwort."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            decision = driver.decide({"system": "s", "user": "u"})
        self.assertEqual(decision.text, "Vollstaendige Antwort.")

    def test_good_stop_with_reasoning_present_content_unchanged(self):
        driver = self._driver()
        payload = {
            "choices": [{
                "message": {"content": "Vollstaendige Antwort.", "reasoning_content": "denkt nach..."},
                "finish_reason": None,
            }],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            decision = driver.decide({"system": "s", "user": "u"})
        self.assertEqual(decision.text, "Vollstaendige Antwort.")

    def test_nonempty_length_is_named_error_no_partial_turn(self):
        driver = self._driver()
        payload = {
            "choices": [{"message": {"content": "Er oeffnet die Tuer und sieht"}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(ProviderUnavailableError) as ctx:
                driver.decide({"system": "s", "user": "u"})
        self.assertIn("Antwort abgeschnitten", str(ctx.exception))
        self.assertIn("finish_reason=length", str(ctx.exception))

    def test_whitespace_only_content_is_named_error(self):
        driver = self._driver()
        payload = {
            "choices": [{"message": {"content": "  \n\t"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(ProviderUnavailableError) as ctx:
                driver.decide({"system": "s", "user": "u"})
        self.assertIn("kein verwertbarer Endinhalt", str(ctx.exception))

    def test_dict_content_is_unexpected_structure_error_not_raw_attribute_error(self):
        driver = self._driver()
        payload = {
            "choices": [{"message": {"content": {"text": "kein Textvertrag"}}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(ProviderUnavailableError) as ctx:
                driver.decide({"system": "s", "user": "u"})
        self.assertIn("unerwartete Response-Struktur", str(ctx.exception))

    def test_dict_content_structure_error_does_not_leak_body_or_reasoning(self):
        """P1-Nachzug (General-PR-Nachzug-20261217-r2): der ProviderMessage
        StructureError-Zweig darf WEDER den dict-Content NOCH ein Reasoning-
        Feld in die Fehlermeldung uebernehmen -- nur der Typname (`dict`)
        als Diagnose ist erlaubt; Fehlertyp/`err.usage` bleiben erhalten."""
        driver = self._driver()
        payload = {
            "choices": [{
                "message": {
                    "content": {"leak_marker": "SENTINEL_BODY_DO_NOT_LEAK_7Z"},
                    "reasoning": "SENTINEL_REASONING_DO_NOT_LEAK_7Z",
                },
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(ProviderUnavailableError) as ctx:
                driver.decide({"system": "s", "user": "u"})
        err = ctx.exception
        self.assertNotIn("SENTINEL_BODY_DO_NOT_LEAK_7Z", str(err))
        self.assertNotIn("SENTINEL_REASONING_DO_NOT_LEAK_7Z", str(err))
        self.assertIn("dict", str(err))
        self.assertEqual(getattr(err, "usage", "MISSING"), {"prompt_tokens": 12, "completion_tokens": 8})

    def test_reasoning_only_is_named_error_with_diagnostic_note(self):
        driver = self._driver()
        payload = {
            "choices": [{"message": {"content": "", "reasoning": "denkt nach..."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(ProviderUnavailableError) as ctx:
                driver.decide({"system": "s", "user": "u"})
        self.assertIn("ein Reasoning-Feld lag vor", str(ctx.exception))

    def test_empty_length_is_named_truncated_error(self):
        driver = self._driver()
        payload = {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(ProviderUnavailableError) as ctx:
                driver.decide({"system": "s", "user": "u"})
        self.assertIn("Antwort abgeschnitten", str(ctx.exception))


class OWUIChatContentContractTests(unittest.TestCase):
    """B1-Nachzug: derselbe Antwortvertrag ueber den ECHTEN Aufruferpfad
    `OWUIChat.say` (echter Produktions-GM-Pfad) -- simulierter Transport,
    kein Netz."""

    def _chat(self) -> OWUIChat:
        return owui_client.OWUIChat(
            base_url="http://127.0.0.1:18011", api_key="test-fixture-owui-token-not-secret",
            model="fixture-owui-model",
        )

    def test_good_stop_content_returned_unchanged_and_appended_to_history(self):
        chat = self._chat()
        payload = {
            "choices": [{"message": {"content": "Vollstaendige Antwort."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            result = chat.say("Nutzertext")
        self.assertEqual(result["content"], "Vollstaendige Antwort.")
        self.assertEqual(chat.history[-1], {"role": "assistant", "content": "Vollstaendige Antwort."})

    def test_nonempty_length_is_named_error_no_partial_turn_no_history_entry(self):
        chat = self._chat()
        payload = {
            "choices": [{"message": {"content": "Er oeffnet die Tuer und sieht"}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(OWUIError) as ctx:
                chat.say("Nutzertext")
        self.assertIn("Antwort abgeschnitten", str(ctx.exception))
        self.assertFalse(any(m.get("role") == "assistant" for m in chat.history))

    def test_whitespace_only_content_is_named_error(self):
        chat = self._chat()
        payload = {
            "choices": [{"message": {"content": "  \n\t"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(OWUIError) as ctx:
                chat.say("Nutzertext")
        self.assertIn("kein verwertbarer Endinhalt", str(ctx.exception))

    def test_dict_content_is_unexpected_structure_error_no_history_entry(self):
        """Alt-Bug (RESPONSE-REPRO.json dict_content/OWUIChat.say): ein dict-
        `content` wurde bisher als scheinbar erfolgreiche Antwort direkt in
        `self.history` geschrieben -- jetzt ein benannter Fehler, KEIN
        dict-Eintrag in der Verlaufshistorie."""
        chat = self._chat()
        payload = {
            "choices": [{"message": {"content": {"text": "kein Textvertrag"}}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(OWUIError) as ctx:
                chat.say("Nutzertext")
        self.assertIn("Unerwartete Response-Struktur", str(ctx.exception))
        self.assertFalse(any(m.get("role") == "assistant" for m in chat.history))

    def test_dict_content_structure_error_does_not_leak_body_or_reasoning(self):
        """P1-Nachzug (General-PR-Nachzug-20261217-r2): der ProviderMessage
        StructureError-Zweig darf WEDER den dict-Content NOCH ein Reasoning-
        Feld in Fehlermeldung ODER `self.history` uebernehmen -- nur der
        Typname (`dict`) als Diagnose ist erlaubt; `err.usage` bleibt erhalten."""
        chat = self._chat()
        payload = {
            "choices": [{
                "message": {
                    "content": {"leak_marker": "SENTINEL_BODY_DO_NOT_LEAK_7Z"},
                    "reasoning": "SENTINEL_REASONING_DO_NOT_LEAK_7Z",
                },
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(OWUIError) as ctx:
                chat.say("Nutzertext")
        err = ctx.exception
        self.assertNotIn("SENTINEL_BODY_DO_NOT_LEAK_7Z", str(err))
        self.assertNotIn("SENTINEL_REASONING_DO_NOT_LEAK_7Z", str(err))
        self.assertIn("dict", str(err))
        self.assertFalse(any(
            "SENTINEL_BODY_DO_NOT_LEAK_7Z" in str(m) or "SENTINEL_REASONING_DO_NOT_LEAK_7Z" in str(m)
            for m in chat.history
        ))
        self.assertEqual(getattr(err, "usage", "MISSING"), {"prompt_tokens": 12, "completion_tokens": 8})

    def test_reasoning_only_is_named_error_with_diagnostic_note(self):
        chat = self._chat()
        payload = {
            "choices": [{"message": {"content": "", "reasoning_content": "denkt nach..."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(OWUIError) as ctx:
                chat.say("Nutzertext")
        self.assertIn("ein Reasoning-Feld lag vor", str(ctx.exception))

    def test_empty_length_is_named_truncated_error(self):
        chat = self._chat()
        payload = {
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }
        with mock.patch("urllib.request.urlopen", _fake_urlopen(payload)):
            with self.assertRaises(OWUIError) as ctx:
                chat.say("Nutzertext")
        self.assertIn("Antwort abgeschnitten", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
