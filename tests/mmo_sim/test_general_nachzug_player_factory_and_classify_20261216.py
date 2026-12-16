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
    classify_provider_message_content,
)
from mmo_sim.adapters import factories as factories_mod  # noqa: E402
from mmo_sim.adapters.persona_api import PersonaApiDriver  # noqa: E402

_SCRIPTS_DIR = _REPO_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
import setup as setup_mod  # noqa: E402


class ClassifyProviderMessageContentTests(unittest.TestCase):
    """B: reine Funktionspruefung, kein HTTP/Adapter noetig."""

    def test_truthy_content_wins_regardless_of_finish_reason(self):
        self.assertEqual(
            classify_provider_message_content({"content": "Text."}, "length"), "Text.",
        )
        self.assertEqual(
            classify_provider_message_content(
                {"content": "Text.", "reasoning_content": "irrelevant"}, None,
            ),
            "Text.",
        )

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


if __name__ == "__main__":
    unittest.main()
