#!/usr/bin/env python3
"""tests/mmo_sim/test_arena_vertrag_preset_und_gm_caller_beleg_20261128.py —
Caller-/Preset-Beleg fuer ZR-ALTAIR-ARENA-VERTRAG-NACHZUG-20261128-r1
(02_AUFTRAG.md §2: "ein JS-Fix allein aendert diese Spielleitung nicht").

Belegt zwei getrennte, ECHTE Code-Pfade statt eines reinen Markdown-Greps:

1. `scripts/setup.py:run_setup` (der tatsaechliche Preset-Erstellungs-/
   Sync-Caller) liest `meta/masterprompt_v6.md` 1:1 als `system_prompt`
   und schreibt ihn in `payload["params"]["system"]` fuer
   `client.upsert_model(payload)`. Dieser Test treibt `run_setup` ECHT
   durch (gleiche Fake-API-Client-Konvention wie
   `scripts/tests/test_setup_run_setup_coverage_wording_2026_11_24_r2.py`/
   `test_setup_upd1_readiness_2026_11_23.py` -- Double nur an der
   aeusseren OWUI-HTTP-Schicht) und liest die ECHTE, nach diesem Nachzug
   editierte `meta/masterprompt_v6.md` (Byte-Kopie in ein isoliertes
   Tempverzeichnis, kein Stub-Text) -- der erfasste Payload muss den
   neuen "Verbindlicher Arena-Abschluss-/Export-Vertrag"-Abschnitt samt
   seinen Kerninvarianten tragen.
2. `mmo_sim.adapters.gm_owui.GmOwuiTransport` -> ECHTES
   `internal/qa/harness/agent_mp/sl_client.py:SLSession` ->
   `owui_client.OWUIChat.say()` wird mit demselben `preset_id` wie oben
   konstruiert und ECHT aufgerufen -- `urllib.request.urlopen` ist
   gepatcht (aufgezeichneter Fake-Transport, kein Socket/Provider-Call).
   Beweist die Bindung "derselbe Caller-Pfad nutzt dieselbe Preset-ID",
   NICHT, dass das Modell die Arena-Regeln online tatsaechlich befolgt
   (das bleibt unverifizierbar ohne echten Modell-Turn, s. Report) --
   ein reines Markdown-Grep waere KEIN Auslieferungsbeleg, dieser
   Offline-Transportbeleg ist seinerseits KEIN Modellbefolgungs-PASS.

Double-Grenzen (offen gelegt): (1) `setup.APIClient` wird durch einen
Fake ersetzt (reine Kwargs-/Payload-Aufzeichnung, kein HTTP) -- `run_setup`
selbst laeuft unveraendert real gegen ein echtes Tempverzeichnis. (2)
`urllib.request.urlopen` wird global gepatcht (identische Technik wie an
anderer Stelle in diesem Repo per Kommentar referenziert, z.B. der lokale
HTTP-Doppel-Aufbau in `test_r4_01_cloud_gm_output_limit_2026_11_18.py`) --
`SLSession`/`OWUIChat` selbst laufen unveraendert real."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
import unittest.mock as mock
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_SETUP_PY = _REPO_ROOT / "scripts" / "setup.py"
_SL_CLIENT_PATH = _REPO_ROOT / "internal" / "qa" / "harness" / "agent_mp" / "sl_client.py"
_MASTERPROMPT_REAL = _REPO_ROOT / "meta" / "masterprompt_v6.md"

# `scripts/setup.py` fuegt sich selbst vor den Repo-Root in sys.path ein
# (ZR-LOCAL-TOKENHOST-L1-Kommentar dort) -- denselben Eintrag nach dem
# Laden wieder entfernen (Konvention aus scripts/tests/test_setup_*).
_sys_path_before_setup = list(sys.path)
_setup_spec = importlib.util.spec_from_file_location(
    "arena_vertrag_r1_setup_under_test", _SETUP_PY,
)
setup_mod = importlib.util.module_from_spec(_setup_spec)
_setup_spec.loader.exec_module(setup_mod)
for _p in list(sys.path):
    if _p not in _sys_path_before_setup:
        sys.path.remove(_p)

from mmo_sim.adapters.gm_owui import GmOwuiTransport  # noqa: E402

_PRESET_ID = "zeitriss-arena-vertrag-r1-test"


class _FakeOwuiApiClient:
    """Minimaler Fake am aeusseren API-Rand -- genug, um run_setup bis zum
    Model-Preset-Schritt durchlaufen zu lassen (frisches Setup: keine
    bestehende KB -> KEIN list_files()-Aufruf vor dem Coverage-Check;
    files_for_coverage deckt die beiden kb/-Dateien vollstaendig ab, damit
    run_setup NICHT am Coverage-Gate abbricht, BEVOR es den Preset-Schritt
    erreicht)."""

    def __init__(self):
        self.upsert_calls: list[dict] = []
        self._next_id = 0
        self.last_knowledge_status = 200
        self.last_knowledge_body_ok = True
        self.last_model_status = 404

    def check_health(self):
        return True

    def check_auth(self):
        return True

    def test_model(self, model_id):
        return True

    def get_model(self, model_id):
        self.last_model_status = 404
        return None

    def get_embedding_config(self):
        return {
            "RAG_EMBEDDING_ENGINE": "",
            "RAG_EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2",
        }

    def list_knowledge(self):
        return []

    def create_knowledge(self, name, description):
        return "kb-arena-vertrag-test-1"

    def do_upload_file(self, filepath):
        self._next_id += 1
        return f"file-{self._next_id}"

    def get_file(self, file_id):
        return 200, {"id": file_id, "data": {"status": "completed", "content": "Inhalt"}}

    def add_file_to_knowledge(self, kb_id, file_id):
        return True

    def list_files(self):
        return [
            {"id": "file-1", "filename": "a.md",
             "meta": {"collection_name": "kb-arena-vertrag-test-1", "name": "a.md"}},
            {"id": "file-2", "filename": "b.md",
             "meta": {"collection_name": "kb-arena-vertrag-test-1", "name": "b.md"}},
        ]

    def upsert_model(self, payload):
        self.upsert_calls.append(payload)
        return True, "created"


def _build_isolated_repo(tmp: Path) -> Path:
    (tmp / "kb").mkdir()
    (tmp / "kb" / "a.md").write_text("Modul A (Platzhalter fuer Preset-Test)", encoding="utf-8")
    (tmp / "kb" / "b.md").write_text("Modul B (Platzhalter fuer Preset-Test)", encoding="utf-8")
    (tmp / "meta").mkdir()
    # ECHTE, nach diesem Nachzug editierte masterprompt_v6.md -- byte-identische
    # Kopie, kein handschriebener Stub-Text.
    real_text = _MASTERPROMPT_REAL.read_text(encoding="utf-8")
    (tmp / "meta" / "masterprompt.md").write_text(real_text, encoding="utf-8")
    return tmp


def _cfg_with_real_masterprompt() -> dict:
    return {
        "project": "ZEITRISS-ArenaVertragTest",
        "kb_name": "ZEITRISS Arena-Vertrag Testwissen",
        "masterprompt": "meta/masterprompt.md",
        "params": {"temperature": 0.8, "max_tokens": 64000},
        "suggestions": ["Start"],
        "default_variant": "default",
        "variants": {
            "default": {
                "preset_id": _PRESET_ID,
                "preset_name": "ZEITRISS Arena-Vertrag Test",
                "model": "openrouter/deepseek/deepseek-v3.2",
                "cache": False,
            },
        },
    }


def _run_setup_against_fake(tmp: Path, client: _FakeOwuiApiClient):
    saved_env = dict(os.environ)
    os.environ["OPENWEBUI_API_KEY"] = "test-key-not-a-secret"
    os.environ["OPENWEBUI_URL"] = "http://127.0.0.1:8080"
    try:
        with mock.patch.object(setup_mod, "_auto_load_owui_env", return_value=False), \
             mock.patch.object(setup_mod, "APIClient", return_value=client), \
             mock.patch.object(setup_mod, "resolve_model_provider", return_value=("legacy", None, None)):
            buf = __import__("io").StringIO()
            exit_code = None
            with redirect_stdout(buf), redirect_stderr(buf):
                try:
                    setup_mod.run_setup(tmp, _cfg_with_real_masterprompt(), {"assume_yes": True})
                except SystemExit as exc:
                    exit_code = exc.code
            return exit_code, buf.getvalue()
    finally:
        os.environ.clear()
        os.environ.update(saved_env)


def _run_sync_against_fake(tmp: Path, client: _FakeOwuiApiClient):
    """WIRE-2: derselbe Fake-/Env-Aufbau wie über run_setup oben, aber für den
    echten inkrementellen Sync-Caller (scripts/setup.py:run_sync, CALLER-UND-CI.md
    Zeile 4743–4758/4875–4975)."""
    saved_env = dict(os.environ)
    os.environ["OPENWEBUI_API_KEY"] = "test-key-not-a-secret"
    os.environ["OPENWEBUI_URL"] = "http://127.0.0.1:8080"
    try:
        with mock.patch.object(setup_mod, "_auto_load_owui_env", return_value=False), \
             mock.patch.object(setup_mod, "APIClient", return_value=client), \
             mock.patch.object(setup_mod, "resolve_model_provider", return_value=("legacy", None, None)):
            buf = __import__("io").StringIO()
            exit_code = None
            with redirect_stdout(buf), redirect_stderr(buf):
                try:
                    setup_mod.run_sync(tmp, _cfg_with_real_masterprompt(), {"assume_yes": True})
                except SystemExit as exc:
                    exit_code = exc.code
            return exit_code, buf.getvalue()
    finally:
        os.environ.clear()
        os.environ.update(saved_env)


class _StatefulFakeOwuiApiClient(_FakeOwuiApiClient):
    """WIRE-2: wie _FakeOwuiApiClient, aber get_model/upsert_model führen einen
    echten serverseitigen Modellzustand je Preset-ID (Dict), damit ein zweiter
    echter run_sync()-Lauf reale Idempotenz zeigen kann (0 erneute Presetpatches
    ohne lokale Änderung) -- keine erfundene Funktion, die den erwarteten Text
    selbst zusammensetzt."""

    def __init__(self):
        super().__init__()
        self._models: dict[str, dict] = {}

    def get_model(self, model_id):
        model = self._models.get(model_id)
        if model is None:
            self.last_model_status = 404
            return None
        self.last_model_status = 200
        return json.loads(json.dumps(model))

    def upsert_model(self, payload):
        self.upsert_calls.append(payload)
        action = "updated" if payload["id"] in self._models else "created"
        self._models[payload["id"]] = json.loads(json.dumps(payload))
        return True, action


class TestRealPresetCreationCallerCarriesNewArenaVertrag(unittest.TestCase):
    """(1) echter `run_setup`-Preset-Caller: der gelieferte Preset-
    Systemtext muss die neue Arena-Vertrag-Fassung tragen."""

    @classmethod
    def setUpClass(cls):
        assert _MASTERPROMPT_REAL.exists(), "meta/masterprompt_v6.md muss existieren"
        cls.tmpdir = tempfile.TemporaryDirectory()
        tmp = _build_isolated_repo(Path(cls.tmpdir.name))
        cls.client = _FakeOwuiApiClient()
        cls.exit_code, cls.output = _run_setup_against_fake(tmp, cls.client)

    @classmethod
    def tearDownClass(cls):
        cls.tmpdir.cleanup()

    def test_run_setup_succeeds_and_creates_exactly_one_preset(self):
        self.assertIsNone(self.exit_code, self.output)
        self.assertEqual(len(self.client.upsert_calls), 1, self.output)

    def test_preset_payload_targets_correct_preset_id(self):
        payload = self.client.upsert_calls[0]
        self.assertEqual(payload["id"], _PRESET_ID)

    def test_preset_system_text_is_byte_identical_to_real_masterprompt(self):
        payload = self.client.upsert_calls[0]
        system_text = payload["params"]["system"]
        self.assertEqual(system_text, _MASTERPROMPT_REAL.read_text(encoding="utf-8"))

    def test_preset_system_text_carries_new_arena_abschluss_export_vertrag(self):
        system_text = self.client.upsert_calls[0]["params"]["system"]
        self.assertIn("Verbindlicher Arena-Abschluss-/Export-Vertrag", system_text)
        self.assertIn("rewarded_runs_this_contract` um genau **+1**", system_text)
        self.assertIn("tier1", system_text)
        self.assertIn("tier5", system_text)
        self.assertIn("niemals** eine Teamgröße", system_text)
        self.assertIn("250 + 1 %", system_text)


class TestRealGmCallerBindsToSamePresetViaFakeTransport(unittest.TestCase):
    """(2) echter GM-Caller (GmOwuiTransport -> SLSession -> OWUIChat.say)
    mit aufgezeichnetem Fake-Transport -- bindet an dieselbe Preset-ID wie
    der Preset-Creation-Caller oben, ohne echten Provider-Call."""

    def test_gm_turn_posts_to_same_preset_id_with_recorded_fake_transport_no_network(self):
        recorded_requests: list[dict] = []

        def _fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            recorded_requests.append({
                "url": req.full_url,
                "body": body,
                "headers": dict(req.headers),
            })
            response_payload = {
                "choices": [{"message": {
                    "content": "Kodex: Arena initiiert (Fake-Transport-Antwort, kein echter Provider-Call).",
                }}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "sources": [],
            }
            return BytesIO(json.dumps(response_payload).encode("utf-8"))

        saved_env = dict(os.environ)
        os.environ["OPENWEBUI_API_KEY"] = "test-key-not-a-secret"
        os.environ["OPENWEBUI_URL"] = "http://127.0.0.1:8080"
        try:
            with tempfile.TemporaryDirectory() as run_dir, \
                 mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                transport = GmOwuiTransport(
                    _SL_CLIENT_PATH, run_dir, table_id="arena-vertrag-r1-test",
                    sl_model=_PRESET_ID, kb_id="kb-arena-vertrag-test-1",
                    transport_max_retries=1,
                )
                result = transport.turn(0, "Arena betreten: Testnachricht an die SL.")
        finally:
            os.environ.clear()
            os.environ.update(saved_env)

        # Kein echter Netzwerkaufruf: urlopen wurde vollstaendig durch das
        # Fake ersetzt, GENAU EIN Aufruf fuer GENAU EINEN Turn.
        self.assertEqual(len(recorded_requests), 1)
        posted_model = recorded_requests[0]["body"]["model"]
        self.assertEqual(
            posted_model, _PRESET_ID,
            "Der echte GM-Caller muss dieselbe Preset-ID ansprechen, die der "
            "Preset-Creation-Caller (run_setup) oben mit dem neuen Arena-"
            "Vertrag ausgestattet hat.",
        )
        # WIRE-3: nicht nur die Modell-ID, auch die KB-ID des gesendeten Bodys
        # pruefen (owui_client.py:say -> body["files"] = [{"type":"collection",
        # "id": kb_id}]) -- der gebundene Preset muss BEIDE IDs tragen, nicht
        # nur die Modell-ID.
        posted_files = recorded_requests[0]["body"].get("files") or []
        posted_kb_ids = [f.get("id") for f in posted_files if isinstance(f, dict)]
        self.assertIn(
            "kb-arena-vertrag-test-1", posted_kb_ids,
            "Der echte GM-Caller muss dieselbe KB-ID ansprechen, die der "
            "Preset-Creation-Caller oben verlinkt hat (nicht nur die Modell-ID).",
        )
        self.assertEqual(result["content"], "Kodex: Arena initiiert (Fake-Transport-Antwort, kein echter Provider-Call).")
        # Ehrliche Grenze (s. Docstring/Report): dieser Test beweist die
        # Caller-/Preset-Bindung offline, NICHT, dass ein echtes Modell die
        # Arena-Regeln in einem echten Turn tatsaechlich befolgt.


class TestRealSyncCallerPatchesExistingPresetIdempotently(unittest.TestCase):
    """WIRE-2: echtes run_setup legt ein frisches Preset + Sync-Manifest an;
    danach wird NUR der synthetische Remote-Presettext (im Fake-Serverzustand)
    auf einen klaren Alttext zurueckgesetzt. Ein echter run_sync-Lauf muss den
    aktuellen vollstaendigen Systemtext an DIESELBE Preset-ID patchen,
    Basismodell/KB bleiben korrekt. Ein zweiter, unveraenderter run_sync-Lauf
    darf KEINEN erneuten Presetpatch ausloesen (echte Idempotenz) -- masterprompt_
    md5 ist dabei nur Pruefinfo (setup.py 4894-4898); der Beleg ist die
    tatsaechliche Anzahl der upsert_model-Aufrufe, nicht ein Hashvergleich."""

    def test_sync_pushes_full_current_text_once_then_stays_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = _build_isolated_repo(Path(tmp_name))
            client = _StatefulFakeOwuiApiClient()

            # 1) Echtes run_setup: legt das Preset frisch an (ein upsert_model-Aufruf).
            exit_code, output = _run_setup_against_fake(tmp, client)
            self.assertIsNone(exit_code, output)
            self.assertEqual(len(client.upsert_calls), 1, output)
            self.assertIn(_PRESET_ID, client._models)

            # 2) NUR den synthetischen Remote-Presettext auf klaren Alttext setzen
            #    (zustandsbehafteter Fake-Presetbestand -- kein echter Server,
            #    aber ein echter, zwischen den Caller-Aufrufen persistenter Zustand).
            stale_text = "ALT-PRESETTEXT (synthetisch veraltet, vor Arena-Vertrag-Nachzug)"
            client._models[_PRESET_ID]["params"]["system"] = stale_text
            self.assertEqual(client.get_model(_PRESET_ID)["params"]["system"], stale_text)

            # 3) Echtes run_sync: muss den Drift erkennen und patchen.
            sync_exit, sync_output = _run_sync_against_fake(tmp, client)
            self.assertIsNone(sync_exit, sync_output)
            self.assertEqual(
                len(client.upsert_calls), 2,
                "Der erste Sync nach Presettext-Drift muss genau EINEN neuen Presetpatch "
                f"senden. Output: {sync_output}",
            )

            synced_payload = client.upsert_calls[-1]
            self.assertEqual(synced_payload["id"], _PRESET_ID)
            current_masterprompt = _MASTERPROMPT_REAL.read_text(encoding="utf-8")
            self.assertEqual(
                synced_payload["params"]["system"], current_masterprompt,
                "run_sync muss den AKTUELLEN vollstaendigen Systemtext an dieselbe "
                "Preset-ID uebertragen, nicht einen selbst zusammengesetzten Text.",
            )
            self.assertIn("Verbindlicher Arena-Abschluss-/Export-Vertrag", synced_payload["params"]["system"])
            self.assertEqual(
                synced_payload["base_model_id"], "deepseek/deepseek-v3.2",
                "Basismodell muss beim Sync erhalten bleiben.",
            )
            synced_kb_ids = [
                entry.get("id") for entry in (synced_payload["meta"].get("knowledge") or [])
                if isinstance(entry, dict)
            ]
            self.assertIn(
                "kb-arena-vertrag-test-1", synced_kb_ids,
                "KB-Verknuepfung muss beim Sync erhalten bleiben.",
            )

            # 4) Zweiter, unveraenderter run_sync-Lauf: KEIN erneuter Presetpatch
            #    (echte Idempotenz -- masterprompt_md5 allein ist nur Pruefinfo,
            #    der Beleg ist die tatsaechliche upsert_model-Aufrufanzahl).
            second_exit, second_output = _run_sync_against_fake(tmp, client)
            self.assertIsNone(second_exit, second_output)
            self.assertEqual(
                len(client.upsert_calls), 2,
                "Ein zweiter Sync ohne weitere Aenderung darf KEINEN erneuten "
                f"Presetpatch ausloesen (Idempotenz, WIRE-2). Output: {second_output}",
            )


if __name__ == "__main__":
    unittest.main()
