#!/usr/bin/env python3
"""scripts/tests/test_setup_owui_caps_lockdown_2026_12_06.py —
ZR-OWUI-CAPS-LOCKDOWN-20261206-r1.

Belegt am ECHTEN `run_sync`-Aufrufer (setup.py:4743ff, Anker Z.4939-4945)
zwei Eigenschaften der neu auf `GOLDEN_CAPABILITIES`/setup.json ergänzten
Capabilities-Keys (`builtin_tools`, `memory`, `terminal`,
`status_updates`, alle False):

1. Normalisierung: ein Preset, dessen `meta.capabilities` noch das alte
   7-Key-Preset trägt (die 4 neuen Keys fehlen — der live verifizierte
   OpenWebUI-Zustand vor diesem Fix), wird beim Sync auf die vollen 11
   Keys gepatcht.
2. Idempotenz: ein Preset, dessen `meta.capabilities` bereits die vollen
   11 Keys trägt, löst KEINEN zweiten Patch aus ("bereits synchron").

Double-Grenze: `_FakeCapsClient` ersetzt nur die äußere API-Schicht
(dieselbe Konvention wie `test_setup_upd1_readiness_2026_11_23.py`
`_FakeAPIClient`) — `run_sync` selbst läuft unverändert real gegen ein
echtes temporäres Repo. Kein Docker/Netzwerk-Call. Masterprompt und KB-
Datei sind bewusst manifest-synchron gehalten (MD5-Match), damit NUR die
Capabilities-Normalisierung isoliert beobachtet wird — Params/KB bleiben
in beiden Fällen unverändert (ausserhalb dieses Auftrags-Scopes)."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock as mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
_SETUP_PY = _REPO_ROOT / "scripts" / "setup.py"

# Dieselbe sys.path-Hygiene wie test_setup_upd1_readiness_2026_11_23.py:
# setup.py fuegt sich beim Laden selbst vor den Repo-Root in sys.path ein;
# nach dem exec_module wird der Eintrag sofort wieder entfernt, damit ein
# spaeter in DIESEM Prozess entdecktes `scripts/tests/__init__.py` nicht
# ein unabhaengiges Top-Level-`tests`-Paket verschattet.
_sys_path_before_setup_exec = list(sys.path)
_spec = importlib.util.spec_from_file_location(
    "caps_lockdown_setup_under_test", _SETUP_PY,
)
setup_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(setup_mod)
for _p in list(sys.path):
    if _p not in _sys_path_before_setup_exec:
        sys.path.remove(_p)


_KB_ID = "kb-caps-lockdown-test-1"

# Live-verifizierter Alt-Zustand (Kickoff-Protokoll Abschnitt 3, 2026-12-06):
# genau die 7 Keys, die das reale OpenWebUI-Preset vor diesem Fix trug.
# Bewusst hier als eigenes Literal (NICHT setup_mod.GOLDEN_CAPABILITIES),
# damit der Test den alten Zustand unabhängig vom aktuellen Modulinhalt
# nachstellt.
_OLD_7KEY_CAPABILITIES = {
    "vision": True,
    "file_upload": True,
    "image_generation": False,
    "code_interpreter": False,
    "web_search": False,
    "citations": False,
    "usage": False,
}

_NEW_KEYS = ("builtin_tools", "memory", "terminal", "status_updates")


def _sync_cfg() -> dict:
    return {
        "project": "Proj", "kb_name": "Proj Wissensspeicher",
        "masterprompt": "meta/masterprompt.md",
        "params": {}, "suggestions": [],
        "variants": {
            "default": {"preset_id": "p1", "preset_name": "Proj",
                        "model": "openrouter/deepseek/deepseek-v3.2", "cache": False},
        },
        "default_variant": "default",
    }


class _FakeCapsClient:
    """Nur die von `run_sync` im „alles synchron"-Pfad benötigte Oberfläche
    — KEINE Upload-/Readiness-Simulation nötig, da Masterprompt+KB-Datei
    bewusst manifest-synchron gehalten werden (siehe Moduldoc)."""

    def __init__(self, preset: dict):
        self._preset = preset
        self.upsert_calls: list[dict] = []

    def check_health(self):
        return True

    def check_auth(self):
        return True

    def get_model(self, model_id):
        return self._preset

    def upsert_model(self, payload):
        self.upsert_calls.append(payload)
        return True, "created"

    def list_files(self):
        return []


def _build_repo(tmp: Path, *, mp_text: str, kb_text: str) -> None:
    (tmp / "kb").mkdir()
    (tmp / "kb" / "a.md").write_text(kb_text, encoding="utf-8")
    (tmp / "meta").mkdir()
    (tmp / "meta" / "masterprompt.md").write_text(mp_text, encoding="utf-8")


def _run_sync(tmp: Path, client: "_FakeCapsClient"):
    saved = dict(os.environ)
    os.environ["OPENWEBUI_API_KEY"] = "test-key-not-a-secret"
    os.environ["OPENWEBUI_URL"] = "http://127.0.0.1:8080"
    try:
        with mock.patch.object(setup_mod, "_auto_load_owui_env", return_value=False), \
             mock.patch.object(setup_mod, "APIClient", return_value=client):
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(buf):
                setup_mod.run_sync(tmp, _sync_cfg(), {"no_verify": True, "assume_yes": True})
            return buf.getvalue()
    finally:
        os.environ.clear()
        os.environ.update(saved)


class _CapsSyncTestCase(unittest.TestCase):
    MP_TEXT = "Du bist die SL."
    KB_TEXT = "FESTER-KB-INHALT"

    def setUp(self) -> None:
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmp_ctx.name)
        self.addCleanup(self.tmp_ctx.cleanup)
        _build_repo(self.tmp, mp_text=self.MP_TEXT, kb_text=self.KB_TEXT)
        # Manifest manifest-synchron (MD5-Match) fuer Masterprompt+KB-Datei,
        # damit NUR meta.capabilities die Patch-Entscheidung treibt.
        (self.tmp / ".openwebui-sync.json").write_text(json.dumps({
            "masterprompt_md5": setup_mod._text_md5(self.MP_TEXT),
            "masterprompt_path": "meta/masterprompt.md",
            "kb_files": {"a.md": {
                "md5": hashlib.md5(self.KB_TEXT.encode("utf-8")).hexdigest(),
                "file_id": "file-a-1",
            }},
            "last_sync": "2026-12-06T00:00:00",
        }), encoding="utf-8")

    def _make_preset(self, capabilities: dict) -> dict:
        return {
            "id": "p1", "name": "Proj",
            "base_model_id": "openrouter/deepseek/deepseek-v3.2",
            "meta": {
                "capabilities": dict(capabilities),
                "knowledge": [{"id": _KB_ID}],
            },
            # Params bewusst identisch zum Sync-Sollwert (Scope-Grenze:
            # dieser Auftrag ruehrt NUR Capabilities an, nicht Params).
            "params": {"system": self.MP_TEXT},
        }


class TestOwuiCapsLockdownNormalization(_CapsSyncTestCase):
    """(a) Altes 7-Key-Preset ohne die 4 neuen Keys -> Sync patcht auf die
    vollen 11 Keys (Normalisierung)."""

    def test_old_7key_preset_is_patched_to_full_11_keys(self):
        preset = self._make_preset(_OLD_7KEY_CAPABILITIES)
        client = _FakeCapsClient(preset)
        out = _run_sync(self.tmp, client)

        self.assertEqual(
            len(client.upsert_calls), 1,
            f"genau EIN Patch erwartet (Normalisierung) — Output:\n{out}",
        )
        patched_caps = client.upsert_calls[0]["meta"]["capabilities"]
        self.assertEqual(
            patched_caps, setup_mod.GOLDEN_CAPABILITIES,
            "gepatchte Caps muessen exakt dem aktuellen GOLDEN_CAPABILITIES-Sollwert entsprechen",
        )
        self.assertEqual(len(patched_caps), 11, "voller Satz: 7 Alt-Keys + 4 neue Keys")
        for key in _NEW_KEYS:
            self.assertIn(key, patched_caps, f"neuer Key '{key}' fehlt im Patch-Payload")
            self.assertFalse(patched_caps[key], f"neuer Key '{key}' muss False sein")
        # Erhaltene Alt-Keys unveraendert.
        self.assertTrue(patched_caps["vision"])
        self.assertTrue(patched_caps["file_upload"])
        self.assertIn("Preset gepatcht", out)


class TestOwuiCapsLockdownIdempotency(_CapsSyncTestCase):
    """(b) Preset bereits mit den vollen 11 Keys -> zweiter identischer
    Sync loest KEINEN Patch aus (Idempotenz, "bereits synchron")."""

    def test_full_11key_preset_triggers_no_patch(self):
        preset = self._make_preset(setup_mod.GOLDEN_CAPABILITIES)
        client = _FakeCapsClient(preset)
        out = _run_sync(self.tmp, client)

        self.assertEqual(
            client.upsert_calls, [],
            f"bereits synchrones Preset darf KEINEN upsert_model-Call ausloesen — Output:\n{out}",
        )
        self.assertIn("bereits synchron", out)


if __name__ == "__main__":
    unittest.main()
