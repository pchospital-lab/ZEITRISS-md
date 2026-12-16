#!/usr/bin/env python3
"""
tests/mmo_sim/test_zr_stage_c_player_env_override_2026_12_16.py --
ZR-NEMOTRON-QWEN-INTEGRATION-20261216 Stage C, Linus-Briefing (C2/C3).

Prueft, dass der interne QA-Harness-Spielervertreter (`PLAYER_MODEL` +
dessen Base-URL/Key in `internal/qa/harness/solo_journey.py` und
`internal/qa/harness/group-harness.py`) per Env-Variable ueberschreibbar ist
-- OHNE den Default-Lauf zu veraendern. Beide Harness-Module lesen ihre
Config-Konstanten auf Modulebene aus `os.environ` beim Import; dieser Test
laedt sie deshalb mit `importlib.util.spec_from_file_location` unter einer
frischen Modul-ID je Lauf und einer vollstaendig kontrollierten Umgebung
(`patch.dict(os.environ, ..., clear=True)`), damit kein Host-Environment-Wert
durchsickert.

Netzwerk: NUR echter Loopback-`FakeHTTPServer` (mmo_sim/adapters/fakes.py,
127.0.0.1, zufaelliger Port) -- 0 Live-Calls, 0 bezahlte Modellaufrufe. Die
jeweils NICHT ueberschriebene SL-Base-URL zeigt bewusst auf einen Port ohne
Listener (`http://127.0.0.1:1`): wuerde `persona_turn()`/`player_turn()`
versehentlich dorthin greifen statt auf die ueberschriebene Player-Base-URL,
schlaegt der Test mit einem echten Verbindungsfehler fehl (kein stiller
Fallback-Bug).

Pure Python, nur `assert`, echter Exitcode (Muster aus test_m1_adapters.py).
"""
from __future__ import annotations

import importlib.util
import sys
import traceback
import uuid
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from mmo_sim.adapters.fakes import FakeHTTPServer  # noqa: E402

_HARNESS_DIR = _REPO_ROOT / "internal" / "qa" / "harness"
_SOLO_JOURNEY_PATH = _HARNESS_DIR / "solo_journey.py"
_GROUP_HARNESS_PATH = _HARNESS_DIR / "group-harness.py"
_DEAD_BASE_URL = "http://127.0.0.1:1"  # kein Listener -- jeder echte Request dorthin crasht sofort


def _load_module(path: Path):
    """Laedt ein Harness-Modul unter einer frischen Modul-ID, damit
    Modulebene-Konstanten (PLAYER_MODEL etc.) die GERADE gesetzte
    `os.environ` widerspiegeln statt eines gecachten Vorlaufs."""
    name = f"_stage_c_test_{path.stem.replace('-', '_')}_{uuid.uuid4().hex[:8]}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


def test_solo_journey_player_env_defaults_unchanged():
    """Ohne PLAYER_BASE_URL/PLAYER_API_KEY/PLAYER_MODEL im Env bleibt das
    bisherige Verhalten erhalten: Spieler-Call geht an dieselbe Base-URL/Key
    wie SL, mit dem alten Default-Modellnamen."""
    with FakeHTTPServer([(200, {"choices": [{"message": {"content": "ok"}}], "usage": {}})]) as srv:
        with patch.dict("os.environ", {
            "OPENWEBUI_URL": srv.base_url, "OPENWEBUI_API_KEY": "sl-key-default",
        }, clear=True):
            mod = _load_module(_SOLO_JOURNEY_PATH)
            assert mod.PLAYER_MODEL == "anthropic/claude-sonnet-4.6"
            assert mod.PLAYER_BASE_URL == mod.BASE_URL == srv.base_url
            assert mod.PLAYER_API_KEY == mod.API_KEY == "sl-key-default"
            reply = mod.persona_turn({"system": "Du bist Testperson."}, "SL sagt etwas.", "")
        assert reply == "ok"
        assert len(srv.calls) == 1
        import json as _json
        body = _json.loads(srv.calls[0]["body"])
        assert body["model"] == "anthropic/claude-sonnet-4.6"


def test_solo_journey_player_env_override_points_at_separate_endpoint():
    """Mit PLAYER_BASE_URL/PLAYER_API_KEY/PLAYER_MODEL gesetzt (z.B. fuer
    Qwen@127.0.0.1:<PORT>/v1) geht der Spieler-Call an den ueberschriebenen
    Endpunkt -- die SL-Base-URL (toter Port) wird dabei NICHT beruehrt."""
    with FakeHTTPServer([(200, {"choices": [{"message": {"content": "qwen antwortet"}}], "usage": {}})]) as player_srv:
        with patch.dict("os.environ", {
            "OPENWEBUI_URL": _DEAD_BASE_URL, "OPENWEBUI_API_KEY": "sl-key-unused",
            "PLAYER_MODEL": "qwen-r4-local",
            "PLAYER_BASE_URL": player_srv.base_url,
            "PLAYER_API_KEY": "player-placeholder-key",
        }, clear=True):
            mod = _load_module(_SOLO_JOURNEY_PATH)
            assert mod.PLAYER_MODEL == "qwen-r4-local"
            assert mod.PLAYER_BASE_URL == player_srv.base_url
            assert mod.PLAYER_API_KEY == "player-placeholder-key"
            reply = mod.persona_turn({"system": "Du bist Testperson."}, "SL sagt etwas.", "")
        assert reply == "qwen antwortet"
        assert len(player_srv.calls) == 1, "Spieler-Call muss am ueberschriebenen Endpunkt ankommen"
        assert player_srv.calls[0]["headers"]["Authorization"] == "Bearer player-placeholder-key"
        import json as _json
        body = _json.loads(player_srv.calls[0]["body"])
        assert body["model"] == "qwen-r4-local"
        assert body.get("max_tokens", 0) <= 8192, "Qwen-r4-Vertrag: max_tokens darf 8192 nicht ueberschreiten"
        assert "num_ctx" not in body, "Qwen-r4-Vertrag: KEIN num_ctx im OpenAI-Branch"
        assert "keep_alive" not in body, "Qwen-r4-Vertrag: KEIN keep_alive im OpenAI-Branch"


def test_group_harness_player_env_defaults_unchanged():
    """group-harness.py: gleiche Default-Erhaltung wie solo_journey.py --
    `_post()`/`player_turn()` treffen ohne Override weiterhin BASE_URL/API_KEY."""
    with FakeHTTPServer([(200, {"choices": [{"message": {"content": "ok-group"}}], "usage": {}})]) as srv:
        with patch.dict("os.environ", {
            "OPENWEBUI_URL": srv.base_url, "OPENWEBUI_API_KEY": "sl-key-default",
        }, clear=True):
            mod = _load_module(_GROUP_HARNESS_PATH)
            assert mod.PLAYER_MODEL == "anthropic/claude-sonnet-4.6"
            assert mod.PLAYER_BASE_URL == mod.BASE_URL == srv.base_url
            assert mod.PLAYER_API_KEY == mod.API_KEY == "sl-key-default"
            reply = mod.player_turn("sarah", "SL sagt etwas.")
        assert reply == "ok-group"
        assert len(srv.calls) == 1
        import json as _json
        body = _json.loads(srv.calls[0]["body"])
        assert body["model"] == "anthropic/claude-sonnet-4.6"


def test_group_harness_player_env_override_points_at_separate_endpoint():
    """group-harness.py: `player_turn()` mit ueberschriebenem PLAYER_BASE_URL/
    PLAYER_API_KEY/PLAYER_MODEL trifft den Qwen-Vertreter, NICHT die (tote)
    SL-Base-URL."""
    with FakeHTTPServer([(200, {"choices": [{"message": {"content": "qwen-group-antwort"}}], "usage": {}})]) as player_srv:
        with patch.dict("os.environ", {
            "OPENWEBUI_URL": _DEAD_BASE_URL, "OPENWEBUI_API_KEY": "sl-key-unused",
            "PLAYER_MODEL": "qwen-r4-local",
            "PLAYER_BASE_URL": player_srv.base_url,
            "PLAYER_API_KEY": "player-placeholder-key",
        }, clear=True):
            mod = _load_module(_GROUP_HARNESS_PATH)
            assert mod.PLAYER_MODEL == "qwen-r4-local"
            assert mod.PLAYER_BASE_URL == player_srv.base_url
            assert mod.PLAYER_API_KEY == "player-placeholder-key"
            reply = mod.player_turn("sarah", "SL sagt etwas.")
        assert reply == "qwen-group-antwort"
        assert len(player_srv.calls) == 1, "Spieler-Call muss am ueberschriebenen Endpunkt ankommen"
        assert player_srv.calls[0]["headers"]["Authorization"] == "Bearer player-placeholder-key"
        import json as _json
        body = _json.loads(player_srv.calls[0]["body"])
        assert body["model"] == "qwen-r4-local"
        assert body.get("max_tokens", 0) <= 8192, "Qwen-r4-Vertrag: max_tokens darf 8192 nicht ueberschreiten"
        assert "num_ctx" not in body, "Qwen-r4-Vertrag: KEIN num_ctx im OpenAI-Branch"
        assert "keep_alive" not in body, "Qwen-r4-Vertrag: KEIN keep_alive im OpenAI-Branch"


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"OK   {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
        except Exception:
            failed += 1
            print(f"ERROR {t.__name__}:")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} Tests bestanden.")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
