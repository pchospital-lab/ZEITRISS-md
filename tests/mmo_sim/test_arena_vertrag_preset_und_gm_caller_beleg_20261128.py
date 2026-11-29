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
import copy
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
from _full_v7_fixture import full_v7_save  # noqa: E402
from mmo_sim.domain.zeitriss import save_validation  # noqa: E402
from mmo_sim.domain.zeitriss import saves as save_lib  # noqa: E402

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



# -----------------------------------------------------------------------
# N3-Erhaltungstest (Nachzug r3, additive Berichtigung zu r2 CLAIM-4/5/6/7,
# s. GENERAL-URTEIL.md "Belegkorrektur"): echter, begrenzter Save-
# Transporttest ueber die Pflichtstrecke (wie tools/probe_save_transport.py,
# bereits bestandene Generalprobe): vollstaendige synthetische v7-Fixture
# -> fenced JSON -> save_validation.extract_checked_single ->
# validate_save_block gegen BEIDE v7-Schemas -> vorhandene
# saves.extract_personal_saves-Serialisierung -> erneutes Einlesen.
# Verglichen werden Owner, Anspruch, Contract-/Checkpointbezug, Status und
# unveraenderte Wallets ueber den gesamten Transportweg.
#
# Additive r2-Berichtigung (ersetzt NICHT die alten Berichte): die fuenf
# r2-Tests mutierten nur Fixture-Dictionaries und riefen eigene Regex-/
# Listenhelfer auf -- KEINE Schemaannahme, KEINE echte Save-Extraktion.
# CLAIM-4/5/6/7 der r2-Rueckgabe war damit zu weit ausgewiesen. Dieser
# Nachzug schliesst genau diese Luecke mit der echten Pflichtstrecke.
#
# Ehrliche Grenze (bleibt wie im General-Urteil benannt): reiner Transport-/
# Strukturtest. Belegt NICHT, dass eine spielende KI-SL dieses Notizformat
# (gameplay/kampagnenstruktur.md Persoenliche Pending-Anspruche Regel 6)
# tatsaechlich befolgt (kein Live-Arenalauf, keine bezahlte Inferenz, kein
# ausgefuehrter Cashout, kein Live-Mehrfachimport). Format ist reiner
# Testcode fuer dieses Nachzug-Beispiel, keine Produktlogik in runtime.js.
# -----------------------------------------------------------------------

_ARENA_PENDING_PREFIX = "ARENA-PENDING "


def _make_arena_pending_note(char_id, contract, checkpoint, status, amount_cu):
    """Testhelper: kompakter logs.notes[]-Eintrag im kanonischen
    ARENA-PENDING {json}-Format (gameplay/kampagnenstruktur.md Persoenliche
    Pending-Anspruche Regel 6; JSON-in-String vermeidet Leerzeichen-in-IDs
    und die unzulaessige Ganzzahl-Verengung von amount_cu)."""
    payload = {
        "char_id": char_id, "contract": contract, "checkpoint": checkpoint,
        "status": status, "amount_cu": amount_cu,
    }
    return _ARENA_PENDING_PREFIX + json.dumps(payload, ensure_ascii=False)


def _parse_arena_pending_note(note):
    """Testhelper: liest EINEN ARENA-PENDING-Eintrag zurueck (reiner
    Testparser fuer Assertions, keine Produktlogik)."""
    assert note.startswith(_ARENA_PENDING_PREFIX), note
    return json.loads(note[len(_ARENA_PENDING_PREFIX):])


def _prune_notes(notes, cap=24):
    """Testhelper (Demonstrationszweck, s. GENERAL-URTEIL.md
    'Belegkorrektur'): ein selbstgeschriebener notes[-cap:]-Pruner ist KEIN
    Beleg fuer produktive KI-Logverdichtung -- er zeigt hier NUR am
    Testhelper selbst, dass naives Tail-Pruning einen AELTEREN offenen
    Anspruch vor neueren Flavor-Notizen verlieren kann (Gegenbeispiel zum
    Helper, kein Produktbefund). Von den echten Transporttests unten NICHT
    als Erhaltungsbeleg verwendet -- s. test_notes_cap_is_schema_transport_
    boundary_not_self_written_pruning fuer die tatsaechlich wirkende
    Schema-/Transportgrenze."""
    return notes[-cap:] if len(notes) > cap else list(notes)


def _fenced(block):
    return "```json\n" + json.dumps(block, ensure_ascii=False) + "\n```"


class TestArenaPendingPersonalClaimsSurviveRealSaveTransport(unittest.TestCase):
    """N3-Erhaltungstest (F4, additive r2-Berichtigung): persoenliche
    Pending-Anspruche ueberleben die ECHTE v7-Pflichtstrecke
    (extract_checked_single -> validate_save_block gegen beide Schemas ->
    extract_personal_saves -> erneutes Einlesen) unveraendert -- Owner,
    Anspruch, Contract-/Checkpointbezug, Status und Wallet. Pflicht-
    Asymmetriefaelle 375/300 und 300/375 (UNIT-1b) bleiben erhalten; bereits
    gebankter Zustand, Notizen-Cap als Schema-/Transportgrenze, identische
    Wiederholung und Konflikt werden GETRENNT behandelt."""

    _CONTRACT = "contract-2026-11-29-arena-r3"
    _CHECKPOINT = "checkpoint-04"

    def _fixture(self, char_id, name, amount_cu, status="open", wallet=1000.0, notes=None):
        save = full_v7_save(char_id, name=name, wallet=wallet)
        save["arena"].update(contract_id=self._CONTRACT, resume_token=self._CHECKPOINT)
        pending_note = _make_arena_pending_note(
            char_id, self._CONTRACT, self._CHECKPOINT, status, amount_cu,
        )
        save["logs"]["notes"] = (notes if notes is not None else []) + [pending_note]
        return save

    def _assert_real_transport_preserves(self, block, label):
        """Faehrt EXAKT die Pflichtstrecke (wie tools/probe_save_transport.py):
        extract_checked_single -> validate_save_block (beide Schemas) ->
        extract_personal_saves -> erneutes fenced Einlesen -> erneute
        Annahme. Vergleicht den vollstaendigen Block (Owner, Anspruch,
        Contract-/Checkpointbezug, Status, Wallet) auf Gleichheit."""
        cid = block["characters"][0]["id"]
        text = _fenced(block)
        found, conflicts = save_validation.extract_checked_single(text, cid)
        self.assertEqual(conflicts, [], label)
        self.assertEqual(found, block, label)
        accepted = save_validation.validate_save_block(found, cid)
        self.assertTrue(accepted.accepted, (label, accepted.feedback_items))
        with tempfile.TemporaryDirectory(prefix="zr-r3-test-save-") as run_dir:
            records = save_lib.extract_personal_saves(
                text, run_dir, 1, {cid: "r3-test-persona"}, write=True,
            )
            self.assertEqual(len(records), 1, label)
            self.assertTrue(records[0]["single_char_ok"], label)
            disk_block = json.loads(Path(records[0]["path"]).read_text(encoding="utf-8"))
            self.assertEqual(disk_block, block, (label, "Serializer hat Daten veraendert"))
            reread, reread_conflicts = save_validation.extract_checked_single(_fenced(disk_block), cid)
            self.assertEqual(reread_conflicts, [], label)
            reread_accepted = save_validation.validate_save_block(reread, cid)
            self.assertTrue(reread_accepted.accepted, (label, reread_accepted.feedback_items))
            self.assertEqual(reread, block, (label, "Re-Read hat Daten veraendert"))
        return disk_block

    def test_asymmetric_run_a375_b300_claim_survives_real_v7_save_transport(self):
        save_a = self._fixture("CHR-A-TEST", "Aria", 375)
        save_b = self._fixture("CHR-B-TEST", "Boro", 300)
        after_a = self._assert_real_transport_preserves(save_a, "open-375-A")
        after_b = self._assert_real_transport_preserves(save_b, "open-300-B")
        claim_a = _parse_arena_pending_note(after_a["logs"]["notes"][-1])
        claim_b = _parse_arena_pending_note(after_b["logs"]["notes"][-1])
        self.assertEqual(claim_a["char_id"], "CHR-A-TEST")
        self.assertEqual(claim_a["amount_cu"], 375)
        self.assertEqual(claim_a["status"], "open")
        self.assertEqual(claim_a["contract"], self._CONTRACT)
        self.assertEqual(claim_a["checkpoint"], self._CHECKPOINT)
        self.assertEqual(claim_b["char_id"], "CHR-B-TEST")
        self.assertEqual(claim_b["amount_cu"], 300)
        # Gleiche Teilnahme (Contract/Checkpoint) != gleiche Auszahlung.
        self.assertNotEqual(claim_a["amount_cu"], claim_b["amount_cu"])
        self.assertEqual(claim_a["amount_cu"] + claim_b["amount_cu"], 675)
        # Wallets unveraendert durch blossen Transport (kein ausgefuehrter Cashout).
        self.assertEqual(save_a["characters"][0]["wallet"], after_a["characters"][0]["wallet"])
        self.assertEqual(save_b["characters"][0]["wallet"], after_b["characters"][0]["wallet"])

    def test_mirrored_asymmetric_run_a300_b375_claim_survives_real_v7_save_transport(self):
        save_a = self._fixture("CHR-A-TEST", "Aria", 300)
        save_b = self._fixture("CHR-B-TEST", "Boro", 375)
        after_a = self._assert_real_transport_preserves(save_a, "open-300-A")
        after_b = self._assert_real_transport_preserves(save_b, "open-375-B")
        claim_a = _parse_arena_pending_note(after_a["logs"]["notes"][-1])
        claim_b = _parse_arena_pending_note(after_b["logs"]["notes"][-1])
        self.assertEqual(claim_a["amount_cu"], 300)
        self.assertEqual(claim_b["amount_cu"], 375)
        self.assertEqual(claim_a["amount_cu"] + claim_b["amount_cu"], 675)
        # Die Spiegelung darf nicht mit dem ersten Fall verwechselbar sein --
        # derselbe Owner (CHR-A-TEST) traegt in den zwei Faellen einen
        # unterscheidbaren Anspruch (375 vs. 300).
        self.assertNotEqual(claim_a["amount_cu"], 375)

    def test_null_resume_token_claim_keeps_first_export_reference_in_transport(self):
        """Vorgebaute neue HQ-Exportstaende mit resume_token=null: der
        vorhandene erste save_id-Bezug ueberlebt weitere Exporte und einen
        vorgebauten banked-Stand. Belegt Daten-Erhalt, keine KI-Erzeugung
        der Referenz und keinen ausgefuehrten Cashout."""
        first = self._fixture("CHR-A-TEST", "Aria", 375)
        first["arena"]["resume_token"] = None
        first["arena"]["phase"] = "completed"
        first["arena"]["pending_rewards"]["cu"] = 375
        first_save_id = first["save_id"]
        first["logs"]["notes"][-1] = _make_arena_pending_note(
            "CHR-A-TEST", first["arena"]["contract_id"], first_save_id, "open", 375,
        )
        after_first = self._assert_real_transport_preserves(first, "null-token-first-export")

        later = copy.deepcopy(after_first)
        later["parent_save_id"] = first_save_id
        later["save_id"] = first_save_id + "-next-export"
        after_later = self._assert_real_transport_preserves(later, "null-token-later-export")
        self.assertNotEqual(after_later["save_id"], first_save_id)
        self.assertEqual(after_later["characters"][0]["wallet"], first["characters"][0]["wallet"])

        banked = copy.deepcopy(after_later)
        banked["parent_save_id"] = later["save_id"]
        banked["save_id"] = first_save_id + "-banked-fixture"
        banked["arena"]["pending_rewards"]["cu"] = 0
        banked["characters"][0]["wallet"] += 375
        banked["logs"]["notes"][-1] = _make_arena_pending_note(
            "CHR-A-TEST", banked["arena"]["contract_id"], first_save_id, "banked", 375,
        )
        after_banked = self._assert_real_transport_preserves(banked, "null-token-prebuilt-banked")
        for block, status in [(after_first, "open"), (after_later, "open"), (after_banked, "banked")]:
            self.assertIsNone(block["arena"]["resume_token"])
            claim = _parse_arena_pending_note(block["logs"]["notes"][-1])
            self.assertEqual(claim["checkpoint"], first_save_id)
            self.assertEqual(claim["char_id"], "CHR-A-TEST")
            self.assertEqual(claim["contract"], block["arena"]["contract_id"])
            self.assertEqual(claim["amount_cu"], 375)
            self.assertEqual(claim["status"], status)

    def test_banked_claim_wallet_and_status_unchanged_by_load_export(self):
        save_a = self._fixture("CHR-A-TEST", "Aria", 375, status="banked", wallet=1375.0)
        after_a = self._assert_real_transport_preserves(save_a, "prebuilt-banked-A")
        claim_before = _parse_arena_pending_note(save_a["logs"]["notes"][-1])
        claim_after = _parse_arena_pending_note(after_a["logs"]["notes"][-1])
        self.assertEqual(claim_before["status"], "banked")
        self.assertEqual(
            claim_after["status"], "banked",
            "Load/Export darf einen bereits gebankten Anspruch nicht erneut als offen fuehren",
        )
        self.assertEqual(
            save_a["characters"][0]["wallet"], after_a["characters"][0]["wallet"],
            "Export/Load darf das Wallet eines bereits gebankten Anspruchs nicht veraendern "
            "(kein ausgefuehrter Cashout durch blossen Transport)",
        )

    def test_notes_cap_is_schema_transport_boundary_not_self_written_pruning(self):
        """Cap 24 (logs.notes max) ist eine SCHEMA-/Transportgrenze, kein
        produktiver KI-Erhaltungsbeleg (GENERAL-URTEIL.md Belegkorrektur):
        ein aelterer offener Anspruch VOR 23 neueren Flavor-Notizen (= 24
        Notizen gesamt) wird vom echten Schema akzeptiert und transportiert
        die Pflichtstrecke unveraendert; bei 25 Notizen weist das
        VORHANDENE, unveraenderte Exportschema den Block zurueck (maxItems)
        -- das ist die wirkende Grenze, nicht ein selbst geschriebener
        notes[-24:]-Pruner. Offene Modellbefolgungsgrenze (NICHT hier
        bewiesen): ob eine spielende KI-SL diesen Cap tatsaechlich einhaelt
        bzw. den aelteren offenen Anspruch beim eigenen Logverdichten
        erhaelt, bleibt ohne echten Modell-Turn unverifiziert -- s. Report."""
        pending_note = _make_arena_pending_note(
            "CHR-A-TEST", self._CONTRACT, self._CHECKPOINT, "open", 375,
        )
        save_a = full_v7_save("CHR-A-TEST", name="Aria", wallet=1000.0)
        save_a["arena"].update(contract_id=self._CONTRACT, resume_token=self._CHECKPOINT)
        save_a["logs"]["notes"] = [pending_note] + [f"Flavor-{i}" for i in range(23)]
        self.assertEqual(len(save_a["logs"]["notes"]), 24)
        after_a = self._assert_real_transport_preserves(save_a, "claim-first-at-24-note-cap")
        self.assertEqual(
            after_a["logs"]["notes"][0], pending_note,
            "der AELTERE offene Anspruch bleibt an erster Stelle real erhalten (24 Notizen, "
            "gueltiges Schema) -- keine Reihenfolgeaenderung durch den Transport",
        )

        over_cap = copy.deepcopy(save_a)
        over_cap["logs"]["notes"].append("Flavor-over-cap")
        self.assertEqual(len(over_cap["logs"]["notes"]), 25)
        rejected = save_validation.validate_save_block(over_cap, "CHR-A-TEST")
        self.assertFalse(
            rejected.accepted,
            "25 Notizen muessen vom VORHANDENEN Exportschema zurueckgewiesen werden "
            "(Schema-/Transportgrenze), nicht durch einen selbstgeschriebenen Testpruner",
        )
        self.assertTrue(
            any(e.path == "/logs/notes" and e.check == "maxItems" for e in rejected.structure.errors),
            rejected.structure.errors,
        )

    def test_naive_tail_pruner_loses_older_open_claim_negative_control(self):
        """NEGATIV-KONTROLLE (fuehrt das bisher nur im Docstring von
        _prune_notes behauptete Gegenbeispiel tatsaechlich aus): ein
        selbstgeschriebener notes[-cap:]-Tailpruner VERLIERT den aelteren
        offenen Anspruch, sobald neuere Flavor-Notizen ihn ueber den Cap
        druecken -- genau DESHALB ist er kein Erhaltungsbeleg. Die wirkende
        Grenze ist die Schema-maxItems-Zurueckweisung (s.
        test_notes_cap_is_schema_transport_boundary_not_self_written_pruning),
        nicht dieser Pruner."""
        pending_note = _make_arena_pending_note(
            "CHR-A-TEST", self._CONTRACT, self._CHECKPOINT, "open", 375,
        )
        notes = [pending_note] + [f"Flavor-{i}" for i in range(24)]
        self.assertEqual(len(notes), 25)
        self.assertIn(pending_note, notes)
        pruned = _prune_notes(notes, cap=24)
        self.assertEqual(len(pruned), 24)
        self.assertNotIn(
            pending_note, pruned,
            "naives Tail-Pruning verliert den aelteren offenen Anspruch -- "
            "deshalb ist ein selbstgeschriebener Pruner KEIN Erhaltungsbeleg",
        )

    def test_identical_duplicate_note_block_no_conflict_in_real_strict_extraction(self):
        """Identische Wiederholung (gleicher Inhalt mehrfach im Text) ist
        KEIN Konflikt -- der echte strikte Extraktor liefert deterministisch
        den ersten Treffer, keine Konfliktliste."""
        save_a = self._fixture("CHR-A-TEST", "Aria", 375)
        identical_duplicate_text = _fenced(save_a) + "\n" + _fenced(copy.deepcopy(save_a))
        found, conflicts = save_validation.extract_checked_single(identical_duplicate_text, "CHR-A-TEST")
        self.assertEqual(conflicts, [])
        self.assertEqual(found, save_a)
        self.assertTrue(save_validation.validate_save_block(found, "CHR-A-TEST").accepted)

    def test_conflicting_same_owner_blocks_rejected_by_real_strict_extraction(self):
        """Ein widersprechender Block fuer DENSELBEN Owner (abweichender
        amount_cu im Pending-Eintrag) wird vom echten strikten Extraktor
        verworfen (SC06) -- getrennt von der identischen Wiederholung oben."""
        save_a = self._fixture("CHR-A-TEST", "Aria", 375)
        conflicting_block = copy.deepcopy(save_a)
        conflicting_block["logs"]["notes"][-1] = _make_arena_pending_note(
            "CHR-A-TEST", self._CONTRACT, self._CHECKPOINT, "open", 300,
        )
        conflicting_text = _fenced(save_a) + "\n" + _fenced(conflicting_block)
        found, conflicts = save_validation.extract_checked_single(conflicting_text, "CHR-A-TEST")
        self.assertIsNone(
            found,
            "ein widersprechender Block fuer denselben Owner darf NIE als einer der "
            "beiden Bloecke uebernommen werden (SC06)",
        )
        self.assertTrue(conflicts)

    def test_shared_group_sum_control_note_not_double_counted_on_multi_import(self):
        """Gemeinsame Kontrollsummen (Flavor-Notiz, die 675 nennt) duerfen
        beim echten Mehrfachimport beider Personal-Saves NICHT zusaetzlich
        zu den eigenen ARENA-PENDING-Anspruechen aufsummiert werden."""
        shared_flavor = "Gruppenrueckblick: gemeinsame Arena-Serie, Gruppensumme 675 CU (geteilter Kontext)."
        save_a = self._fixture("CHR-A-TEST", "Aria", 375, notes=[shared_flavor])
        save_b = self._fixture("CHR-B-TEST", "Boro", 300, notes=[shared_flavor])

        combined_text = _fenced(save_a) + "\n" + _fenced(save_b)
        found_a, conflicts_a = save_validation.extract_checked_single(combined_text, "CHR-A-TEST")
        found_b, conflicts_b = save_validation.extract_checked_single(combined_text, "CHR-B-TEST")
        self.assertEqual(conflicts_a, [])
        self.assertEqual(conflicts_b, [])
        self.assertEqual(found_a, save_a)
        self.assertEqual(found_b, save_b)
        self.assertTrue(save_validation.validate_save_block(found_a, "CHR-A-TEST").accepted)
        self.assertTrue(save_validation.validate_save_block(found_b, "CHR-B-TEST").accepted)

        claim_a = _parse_arena_pending_note(found_a["logs"]["notes"][-1])
        claim_b = _parse_arena_pending_note(found_b["logs"]["notes"][-1])
        self.assertEqual(
            claim_a["amount_cu"] + claim_b["amount_cu"], 675,
            "Gruppensumme entsteht einmal aus der Summe der eigenen Anspruche, nicht durch "
            "Mitzaehlen der geteilten Kontrollsummen-Notiz",
        )

if __name__ == "__main__":
    unittest.main()
