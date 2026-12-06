#!/usr/bin/env python3
"""
Universal Setup for OpenWebUI-based AI projects.

Works on Windows, macOS, Linux, and Android (Termux).
Zero external dependencies — uses only Python standard library.

Usage:
    python setup.py                    # Interactive OpenWebUI setup
    python setup.py --export           # Export knowledge pack for alternative chat platforms
    python setup.py --export --flat    # Export flat (no subdirs, numbered)

Reads project config from setup.json in the repo root.
Auto-detects knowledge files from master-index.json (slot:true)
or kb/ directory.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from datetime import datetime
from getpass import getpass
from pathlib import Path
from typing import Any, Callable, Optional

# ZR-LOCAL-TOKENHOST-L1: lokaler Resolver liegt im selben scripts/-Verzeichnis.
# Expliziter sys.path-Eintrag, damit `import local_model_profile` auch
# funktioniert, wenn setup.py per `importlib.util.spec_from_file_location`
# (wie in den bestehenden Tests) statt per normalem Paketimport geladen wird.
# Fail-soft (try/except statt hartem Import): bestehende Testfixturen
# kopieren an mehreren Stellen NUR `setup.py` in ein isoliertes Fake-Repo
# (ohne `local_model_profile.py` daneben) -- ein harter ImportError wuerde
# `import setup` dort komplett zum Absturz bringen und JEDE bestehende
# Funktion dieser Datei unbenutzbar machen, nicht nur die neuen lokalen
# Profilfunktionen. Fehlt die Datei, bleibt `local_model_profile is None`;
# `resolve_model_provider`/`local_payload_overrides` etc. werten das unten
# explizit aus und verhalten sich dann wie das unveraenderte Altverhalten
# (kein lokales Profil verfuegbar -> 'legacy').
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import local_model_profile  # noqa: E402
except ImportError:
    local_model_profile = None  # noqa: E402

# N4-02: Literal-Duplikat von `local_model_profile.ENV_KEY_PROVIDER`, NUR fuer
# den Fail-soft-Zweig oben (`local_model_profile is None`) -- dort ist die
# echte Konstante nicht erreichbar. "Fehlendes Resolvermodul bei vorhandenem
# Profil darf keine Cloudroute freigeben": `resolve_model_provider` prueft
# unten mit dieser Konstante, ob der Schluessel ueberhaupt in der Datei
# STEHT (unabhaengig vom Wert), bevor es auf 'legacy' statt 'hold' entscheidet.
_PROVIDER_KEY_FALLBACK_LITERAL = "ZEITRISS_MODEL_PROVIDER"


# Golden preset defaults — live-verified 2026-09 against OpenWebUI chat UI.
# Fallback only: setup.json's own `capabilities` block (if present) wins.
GOLDEN_CAPABILITIES = {
    "vision": True,
    "file_upload": True,
    "image_generation": False,
    "code_interpreter": False,
    "web_search": False,
    "citations": False,
    "usage": False,
    # ZR-OWUI-CAPS-LOCKDOWN-20261206-r1: unnoetige Assistenzfaehigkeiten
    # explizit aus, statt serverseitig undefiniert (Live-Preset trug diese
    # 4 Keys bisher gar nicht). status_updates ist reine Anzeige (Tool-/
    # Statusstream) ohne eigene Assistenzfunktion -- mit allen Tool-
    # Faehigkeiten aus gibt es nichts anzuzeigen, daher ebenfalls False.
    "builtin_tools": False,
    "memory": False,
    "terminal": False,
    "status_updates": False,
}

# B5-Fix (02_NACHARBEIT.md Gruppe B.5, O2/O6): "Lokale Route erbt weder
# 64000/reasoning_effort noch Vision-/Toolfähigkeiten." Dieselbe Feldform
# wie GOLDEN_CAPABILITIES, aber JEDE Nicht-Text-Faehigkeit explizit False --
# ein rein lokales Textmodell darf nicht stillschweigend Cloud-Vision/-Tools
# tragen, nur weil setup.json das fuer die Cloud-Variante konfiguriert.
LOCAL_TEXT_ONLY_CAPABILITIES = {
    "vision": False,
    "file_upload": False,
    "image_generation": False,
    "code_interpreter": False,
    "web_search": False,
    "citations": False,
    "usage": False,
    # ZR-OWUI-CAPS-LOCKDOWN-20261206-r1: dieselben 4 neuen Keys wie
    # GOLDEN_CAPABILITIES, konsistent all-false (lokale Textroute erbt
    # ohnehin keine Assistenz-/Toolfaehigkeiten).
    "builtin_tools": False,
    "memory": False,
    "terminal": False,
    "status_updates": False,
}


def is_anthropic_model(model: str) -> bool:
    """True if the model id references an Anthropic model (any provider prefix).

    `reasoning_effort` is an Anthropic-specific param — forcing it onto
    OpenRouter models like DeepSeek or Mistral breaks those variants.
    """
    return "anthropic" in model.lower()


def _docker_slug(s: str) -> str:
    """Docker-taugliches Slug aus einem Projektnamen ableiten.

    Docker-Ressourcennamen (Container, Compose-Projekt) erlauben nur
    `[a-z0-9_-]`. Projektnamen mit Leerzeichen/Sonderzeichen (z.B.
    "Mein Projekt") erzeugen sonst ungültige Namen wie
    "litellm-mein projekt". Alles außerhalb der erlaubten Zeichen wird
    zu einem `-` zusammengefasst, führende/trailing `-` werden entfernt.
    Für einwortige Namen ist das Ergebnis identisch zum bisherigen
    `.lower()` — idempotent.
    """
    return re.sub(r"[^a-z0-9_-]+", "-", s.lower()).strip("-")


# ── Helpers ─────────────────────────────────────────────────────────

def find_repo_root() -> Path:
    """Walk up from this script to find the repo root (has setup.json)."""
    here = Path(__file__).resolve().parent
    for candidate in [here.parent, here, Path.cwd()]:
        if (candidate / "setup.json").exists():
            return candidate
    # Fallback: try cwd
    if (Path.cwd() / "setup.json").exists():
        return Path.cwd()
    print_error("setup.json not found. Run from the repo root or scripts/ dir.")
    sys.exit(1)


def load_config(repo: Path) -> dict:
    """Load and validate setup.json, then normalise to the variants model.

    Backward compatibility is non-negotiable: a setup.json WITHOUT a `variants`
    block behaves exactly as before. We synthesise a single implicit variant
    "default" from the legacy top-level fields (preset_id/preset_name/
    default_model), so every existing repo keeps working unchanged.
    """
    cfg_path = repo / "setup.json"
    with open(cfg_path, encoding="utf-8") as f:
        cfg = json.load(f)

    # `project`, `masterprompt`, `params` are always required. `preset_id`/
    # `preset_name` are only required in the LEGACY (no-variants) shape.
    base_required = ["project", "masterprompt", "params"]
    missing = [k for k in base_required if k not in cfg]
    if missing:
        print_error(f"setup.json missing keys: {', '.join(missing)}")
        sys.exit(1)

    _normalise_variants(repo, cfg)
    return cfg


def _normalise_variants(repo: Path, cfg: dict) -> None:
    """In-place: guarantee cfg has a valid `variants` dict + `default_variant`.

    Two shapes are accepted:
    - LEGACY (no `variants`): synthesise one variant "default" from
      preset_id/preset_name/default_model, cache=True (today's behaviour).
    - MODERN (`variants` present): validate each variant has preset_id,
      preset_name, model. Top-level preset_id/preset_name then optional.
    """
    variants = cfg.get("variants")

    if not variants:
        # LEGACY shape — preset_id/preset_name are required here.
        legacy_required = ["preset_id", "preset_name"]
        missing = [k for k in legacy_required if k not in cfg]
        if missing:
            print_error(
                "setup.json missing keys: " + ", ".join(missing)
                + " (required unless a `variants` block is present)."
            )
            sys.exit(1)
        cfg["variants"] = {
            "default": {
                "preset_id": cfg["preset_id"],
                "preset_name": cfg["preset_name"],
                "model": cfg.get("default_model", "anthropic/claude-sonnet-4.6"),
                "litellm_routing": _litellm_routing_model_id(repo, cfg),
                # Today's recommended path routes through LiteLLM for caching.
                "cache": True,
            }
        }
        cfg["default_variant"] = "default"
        return

    # MODERN shape — validate the variants dict.
    if not isinstance(variants, dict) or not variants:
        print_error("setup.json `variants` must be a non-empty object.")
        sys.exit(1)

    for key, v in variants.items():
        if not isinstance(v, dict):
            print_error(f"setup.json variant '{key}' must be an object.")
            sys.exit(1)
        v_missing = [k for k in ("preset_id", "preset_name", "model") if k not in v]
        if v_missing:
            print_error(
                f"setup.json variant '{key}' missing: {', '.join(v_missing)}."
            )
            sys.exit(1)
        v.setdefault("cache", False)
        if v["cache"]:
            v.setdefault("litellm_routing", _litellm_routing_model_id(repo, cfg))

    # default_variant: explicit, else first inserted key.
    dv = cfg.get("default_variant")
    if dv is None:
        dv = next(iter(variants))
        cfg["default_variant"] = dv
    elif dv not in variants:
        print_error(
            f"setup.json `default_variant` = '{dv}' is not a defined variant "
            f"(have: {', '.join(variants)})."
        )
        sys.exit(1)


def resolve_variant_selection(
    cfg: dict, variant: Optional[str], all_variants: bool
) -> list[str]:
    """Map CLI flags to the list of variant-keys to operate on.

    --all-variants  -> every key
    --variant X     -> [X]  (error if X unknown)
    (neither)       -> [default_variant]   (safe, predictable)
    """
    variants = cfg["variants"]
    if all_variants:
        return list(variants)
    if variant:
        if variant not in variants:
            print_error(
                f"Unbekannte Variante '{variant}'. "
                f"Verfügbar: {', '.join(variants)}."
            )
            sys.exit(1)
        return [variant]
    return [cfg["default_variant"]]


def variant_base_model(repo: Path, cfg: dict, variant_key: str) -> str:
    """Effective base_model_id for a variant.

    cache=True -> the LiteLLM routing model id (so OWUI talks to the proxy).
    cache=False -> the variant's raw `model` (direct provider via OpenRouter),
                   ohne `openrouter/`-Provider-Präfix: OpenWebUIs OpenRouter-
                   Connection listet die Modelle als bare id (z.B.
                   `deepseek/deepseek-v3.2`). Das Präfix `openrouter/`
                   gilt nur für LiteLLM-Provider-Routing (config.yaml) — als
                   OWUI-base_model_id führt es zu "Model not found".
    """
    v = cfg["variants"][variant_key]
    if v.get("cache"):
        return v.get("litellm_routing") or _litellm_routing_model_id(repo, cfg)
    model = v["model"]
    if model.startswith("openrouter/"):
        model = model[len("openrouter/"):]
    return model


def variant_capabilities(cfg: dict, variant_key: str) -> dict:
    """Effective capabilities dict for a variant.

    Precedence: per-variant override > setup.json-level `capabilities` >
    GOLDEN_CAPABILITIES fallback. Same dict for Create and Update since both
    paths build the payload from this one function.
    """
    v = cfg["variants"][variant_key]
    return v.get("capabilities", cfg.get("capabilities", GOLDEN_CAPABILITIES))


def variant_reasoning_effort(cfg: dict, variant_key: str) -> Optional[str]:
    """Effective `reasoning_effort` for a variant, or None to omit it entirely.

    Precedence: per-variant override > setup.json-level default > "low" for
    Anthropic models. Returns None for non-Anthropic models (DeepSeek,
    Mistral, ...) so the param is never forced onto them.
    """
    v = cfg["variants"][variant_key]
    if "reasoning_effort" in v:
        return v["reasoning_effort"]
    if "reasoning_effort" in cfg:
        return cfg["reasoning_effort"]
    if is_anthropic_model(v["model"]):
        return "low"
    return None


# ── Knowledge file discovery ────────────────────────────────────────

def discover_knowledge_files(repo: Path, cfg: dict) -> list[Path]:
    """
    Find knowledge files. Strategy:
    1. If master-index.json exists and has slot:true modules → use those
    2. Else if kb/ dir exists → use all .md (and .json) files in it
    3. Else → error
    """
    files: list[Path] = []

    # Strategy 1: master-index.json with slots
    idx_path = repo / "master-index.json"
    if idx_path.exists():
        with open(idx_path, encoding="utf-8") as f:
            idx = json.load(f)
        seen: set[str] = set()
        for mod in idx.get("modules", []):
            if mod.get("slot") is True:
                rel = mod["path"].split("#")[0]  # strip anchors
                if rel in seen:
                    print_error(f"Duplicate slot file in master-index.json: {rel}")
                    sys.exit(1)
                seen.add(rel)
                fp = repo / rel
                if fp.exists():
                    files.append(fp)
                else:
                    print_error(f"Required slot file missing: {rel}")
                    sys.exit(1)
        if files:
            return files

    # Strategy 2: kb/ directory
    kb_dir = repo / "kb"
    if kb_dir.is_dir():
        for p in sorted(kb_dir.rglob("*")):
            if p.suffix in (".md", ".json") and p.is_file():
                files.append(p)
        if files:
            return files

    print_error("No knowledge files found (no master-index.json slots and no kb/ dir).")
    sys.exit(1)


# ── Terminal output (cross-platform) ───────────────────────────────

_SUPPORTS_COLOR: Optional[bool] = None


def _color_supported() -> bool:
    global _SUPPORTS_COLOR
    if _SUPPORTS_COLOR is not None:
        return _SUPPORTS_COLOR
    if os.environ.get("NO_COLOR"):
        _SUPPORTS_COLOR = False
    elif os.environ.get("FORCE_COLOR"):
        _SUPPORTS_COLOR = True
    elif platform.system() == "Windows":
        _SUPPORTS_COLOR = os.environ.get("TERM") == "xterm" or hasattr(
            sys.stdout, "isatty"
        ) and sys.stdout.isatty() and os.environ.get("WT_SESSION")
    else:
        _SUPPORTS_COLOR = hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
    return _SUPPORTS_COLOR


def _c(code: str, text: str) -> str:
    if _color_supported():
        return f"\033[{code}m{text}\033[0m"
    return text


def print_ok(msg: str) -> None:
    print(f"  {_c('32', '✓')}  {msg}", flush=True)


def print_warn(msg: str) -> None:
    print(f"  {_c('33', '⚠')}  {msg}", flush=True)


def print_error(msg: str) -> None:
    print(f"  {_c('31', '✗')}  {msg}", file=sys.stderr, flush=True)


def print_info(msg: str) -> None:
    print(f"  {_c('36', 'ℹ')}  {msg}", flush=True)


def print_header(text: str) -> None:
    width = max(len(text) + 6, 40)
    border = "═" * (width - 2)
    print(flush=True)
    print(f"  {_c('1', '╔' + border + '╗')}", flush=True)
    print(f"  {_c('1', '║')}  {text.ljust(width - 4)}  {_c('1', '║')}", flush=True)
    print(f"  {_c('1', '╚' + border + '╝')}", flush=True)
    print(flush=True)


# ── HTTP client (stdlib only) ──────────────────────────────────────

class APIClient:
    """Minimal HTTP client for OpenWebUI REST API."""

    def __init__(self, base_url: str, api_key: str, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        # WP-N3-1c: letzter HTTP-Status der zustandsentscheidenden Reads --
        # `get_model`/`list_knowledge` kollabieren jeden Nicht-Erfolg auf
        # None/[] (brauchbar für die meisten Caller), aber `_detect_install_
        # state` muss einen echten Fehler (401/500/0/unlesbar) von einer
        # bestätigten Antwort unterscheiden können, bevor es "fresh"/leer
        # annimmt. Default None = "noch kein Call" (kein falsches Signal).
        self.last_model_status: Optional[int] = None
        self.last_knowledge_status: Optional[int] = None
        # WP-N4-1 P3(a): Koerper-Lesbarkeit GETRENNT vom Status -- ein
        # HTTP-200 mit unbrauchbarem/formfalschem Koerper (kein JSON-Objekt)
        # ist NICHT dasselbe wie eine bestaetigte leere/vorhandene Antwort.
        # None = noch kein Call. True = Status != 200 (Lesbarkeits-Frage
        # dann nicht relevant, der Status selbst ist schon das Signal) ODER
        # Status == 200 UND Koerper hat die erwartete Form (dict). False =
        # Status == 200, aber Koerper NICHT die erwartete Form -- unklar,
        # darf NICHT wie "bestaetigt leer"/"bestaetigt nicht gefunden"
        # behandelt werden.
        self.last_model_body_ok: Optional[bool] = None
        self.last_knowledge_body_ok: Optional[bool] = None
        # WP-N6-1b: wie oben, aber fuer `list_files()` -- True NUR bei
        # tatsaechlich vollstaendiger Liste (s. `list_files`-Docstring).
        # None = noch kein Call.
        self.last_files_complete: Optional[bool] = None
        # WP-N6-1b: Duplicate-Content-Orakel fuer `add_file_to_knowledge`.
        self.last_add_file_duplicate: Optional[bool] = None
        # U4: roher HTTP-Code des letzten `add_file_to_knowledge`-Calls --
        # `0` markiert einen reinen Transportfehler (keine Serverantwort,
        # s. `_request`), NICHT dasselbe wie ein definitiver 4xx/5xx. None =
        # noch kein Call.
        self.last_add_file_code: Optional[int] = None
        # Allow self-signed certs for localhost
        self._ctx = ssl.create_default_context()
        if "localhost" in base_url or "127.0.0.1" in base_url:
            self._ctx.check_hostname = False
            self._ctx.verify_mode = ssl.CERT_NONE

    def _request(
        self,
        method: str,
        path: str,
        data: Any = None,
        content_type: str = "application/json",
        timeout: Optional[float] = None,
    ) -> tuple[int, bytes]:
        url = f"{self.base_url}{path}"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        body = None

        if data is not None:
            if content_type == "application/json":
                body = json.dumps(data).encode("utf-8")
                headers["Content-Type"] = "application/json"
            else:
                # multipart handled separately
                body = data
                headers["Content-Type"] = content_type

        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(
                # U4-Restnachzug (UPDATE_UX_REVIEW.md U4): `timeout` ist ein
                # Optional[float]; ein auf exakt 0.0 geclampter aeusserer Rest
                # (Budget erschoepft) ist ein GUELTIGER, vom Default
                # verschiedener Wert. Das fruehere `timeout or self.timeout`
                # liess das falsy `0.0` lautlos auf den vollen Default
                # zurueckfallen -- genau im Erschoepfungsfall, den der
                # Pro-Request-Clamp (get_file/add_file_to_knowledge/upload_file)
                # abfangen soll. `is not None` ist die korrekte Optional-Pruefung.
                req, timeout=timeout if timeout is not None else self.timeout, context=self._ctx
            ) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except (urllib.error.URLError, OSError) as e:
            return 0, str(e).encode()

    def get(self, path: str, **kw: Any) -> tuple[int, Any]:
        code, body = self._request("GET", path, **kw)
        try:
            return code, json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return code, body

    def post_json(self, path: str, data: dict, **kw: Any) -> tuple[int, Any]:
        code, body = self._request("POST", path, data=data, **kw)
        try:
            return code, json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return code, body

    def delete(self, path: str) -> tuple[int, Any]:
        code, body = self._request("DELETE", path)
        try:
            return code, json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return code, body

    def upload_file(
        self, path: str, filepath: Path, *, outer_remaining_s: Optional[float] = None,
    ) -> tuple[int, Any]:
        """Multipart file upload using stdlib.

        Timeout länger als der 30-s-Default (via OWUI_UPLOAD_TIMEOUT, Default
        120 s): große Wissensdateien (>100 kB) plus langsame Hardware
        (Ollama-CPU, thermisch gedrosselte NUCs) können beim Upload den
        30-s-Default reßen und würden fälschlich als Fehler gezählt.

        U4-Restnachzug (UPDATE_UX_REVIEW.md U4, 02_RESTAUFTRAG.md §U4):
        `outer_remaining_s`, falls gesetzt, deckelt den tatsaechlich
        uebergebenen HTTP-Timeout auf `min(konfigurierter_timeout,
        outer_remaining_s)` -- fuer ein bereits (teilweise) verbrauchtes
        aeusseres Prozessbudget. Ohne `outer_remaining_s` (Default None)
        bleibt der konfigurierte Default unveraendert.
        """
        boundary = f"----PythonSetup{hashlib.md5(str(time.time()).encode()).hexdigest()}"
        filename = filepath.name
        with open(filepath, "rb") as f:
            file_data = f.read()

        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        body += file_data
        body += f"\r\n--{boundary}--\r\n".encode("utf-8")

        try:
            timeout = float(os.environ.get("OWUI_UPLOAD_TIMEOUT", "120"))
        except ValueError:
            timeout = 120.0
        if outer_remaining_s is not None:
            timeout = min(timeout, outer_remaining_s)

        return self._request(
            "POST",
            path,
            data=body,
            content_type=f"multipart/form-data; boundary={boundary}",
            timeout=timeout,
        )

    # ── High-level methods ──────────────────────────────────────────

    def check_health(self) -> bool:
        code, _ = self._request("GET", "/api/config", timeout=5)
        return code == 200

    def check_auth(self) -> bool:
        code, _ = self.get("/api/v1/files/")
        return code == 200

    def test_model(self, model_id: str) -> bool:
        code, _ = self.post_json(
            "/api/chat/completions",
            {
                "model": model_id,
                "messages": [{"role": "user", "content": "OK"}],
                "max_tokens": 5,
                "stream": False,
            },
            timeout=15,
        )
        return code == 200

    def list_knowledge(self) -> list[dict]:
        code, data = self.get("/api/v1/knowledge/")
        self.last_knowledge_status = code
        # WP-N5-1a: ein Dict ALLEIN ist keine gültige Körperform -- eine
        # KB-Antwort ohne passendes `items`-Feld (anderes Schema, Fehler-
        # Objekt mit `detail` o.ä.) würde sonst über `data.get("items", [])`
        # stumm als bestätigt-leer durchlaufen. `items` muss selbst eine
        # Liste sein, sonst ist der Körper formfalsch -- genauso unklar wie
        # ein unlesbarer Körper, NICHT bestätigt leer.
        items_ok = isinstance(data, dict) and isinstance(data.get("items"), list)
        self.last_knowledge_body_ok = (code != 200) or items_ok
        if code == 200 and items_ok:
            return data["items"]
        return []

    def delete_knowledge(self, kb_id: str) -> bool:
        code, _ = self.delete(f"/api/v1/knowledge/{kb_id}/delete")
        return code == 200

    def create_knowledge(self, name: str, description: str) -> Optional[str]:
        code, data = self.post_json(
            "/api/v1/knowledge/create",
            {"name": name, "description": description},
        )
        if code == 200 and isinstance(data, dict):
            return data.get("id")
        return None

    def add_file_to_knowledge(
        self, kb_id: str, file_id: str, *, outer_remaining_s: Optional[float] = None,
    ) -> bool:
        """Link a file to a KB. HTTP 200 is the primary success signal.

        Timeout deliberately long (360 s default): OpenWebUI runs the file's
        embedding pass synchronously before responding. On Ollama-CPU with
        80 kB files that can easily take 60–120 s per file. Default (30 s)
        would false-negative. Override via OWUI_ADD_FILE_TIMEOUT env var for
        very large files or slow hardware (Low-End-NUC, thermal throttling).

        Note: OpenWebUI's `GET /knowledge/{id}` sometimes returns `files: null`
        (known bug across 0.8.x/0.9.x), so post-link verification via GET is
        unreliable as a definitive check. We trust HTTP 200 here; the caller
        (run_sync) does an additional end-to-end retrieval check.

        WP-N6-1b: `self.last_add_file_duplicate` -- best-effort-Marker (wie
        `last_model_status` etc.), True NUR bei HTTP 400 mit "duplicate" im
        Fehlertext (OpenWebUIs dokumentierte "400: Duplicate content
        detected"-Eigenschaft, s. `run_sync`). Dient `complete_orphaned_kb_
        install` als Orakel, um einen inhaltlich identischen (noch
        haengenden) Altbestand von einem echten Link-Fehler zu unterscheiden,
        OHNE einen neuen Remote-Content-Read. Default None = noch kein Call.
        """
        try:
            timeout = float(os.environ.get("OWUI_ADD_FILE_TIMEOUT", "360"))
        except ValueError:
            timeout = 360.0
        # U4-Restnachzug (UPDATE_UX_REVIEW.md U4, 02_RESTAUFTRAG.md §U4):
        # `outer_remaining_s`, falls vom Caller gesetzt, deckelt den
        # tatsaechlich uebergebenen HTTP-Timeout auf das Minimum aus dem
        # konfigurierten Default und dem noch verbleibenden AEUSSEREN
        # Prozessbudget -- ein kurzer positiver Rest darf NICHT wieder den
        # vollen 360s-/konfigurierten Default erlauben. Ohne gesetzten
        # Rest (Default None) bleibt der konfigurierte Default unveraendert.
        if outer_remaining_s is not None:
            timeout = min(timeout, outer_remaining_s)
        code, data = self.post_json(
            f"/api/v1/knowledge/{kb_id}/file/add",
            {"file_id": file_id},
            timeout=timeout,
        )
        self.last_add_file_code = code
        detail = ""
        if isinstance(data, dict):
            detail = str(data.get("detail") or "")
        elif isinstance(data, bytes):
            detail = data.decode("utf-8", errors="replace")
        self.last_add_file_duplicate = code == 400 and "duplicate" in detail.lower()
        return code == 200

    def get_file(self, file_id: str, *, outer_remaining_s: Optional[float] = None) -> tuple[int, Any]:
        """UPD-1: rohe File-Entity (`GET /api/v1/files/{id}`) -- Grundlage
        für `wait_for_file_ready`s Readiness-Polling. Reiner Passthrough
        (code, body); der Aufrufer MUSS Form/Identität selbst prüfen (kein
        implizites "leer heißt nicht gefunden").

        U4-Restnachzug (UPDATE_UX_REVIEW.md U4, 02_RESTAUFTRAG.md §U4):
        `outer_remaining_s`, falls gesetzt, deckelt den HTTP-Timeout dieses
        einzelnen GETs auf `min(self.timeout, outer_remaining_s)` -- fuer
        einen bereits geschrumpften aeusseren Rest, der den regulaeren 30s-
        Default sonst unveraendert liesse. Ohne `outer_remaining_s` (Default
        None) bleibt der reguläre Default unveraendert."""
        kw = {} if outer_remaining_s is None else {"timeout": min(self.timeout, outer_remaining_s)}
        return self.get(f"/api/v1/files/{urllib.parse.quote(file_id, safe='')}", **kw)

    def remove_file_from_knowledge(self, kb_id: str, file_id: str) -> bool:
        """Unlink a file from a KB (reverse of add_file_to_knowledge).
        HTTP 200 indicates the KB link was removed.

        N7-A2 (Backendsemantik korrigiert): bei OpenWebUIs Default-Config
        (`ENABLE_KNOWLEDGE_FILE_RETENTION` nicht gesetzt) löscht dieser
        `/file/remove`-Endpoint die File-Entity GLEICH MIT (knowledge.py:1657-
        1659, live v0.11.3 bestätigt) -- die Entity bleibt also NICHT zwingend
        bestehen. Ein nachfolgender separater `delete_file` trifft dann im
        Normalfall bereits eine entfernte Entity (404 = bestätigte Abwesenheit,
        kein Fehler). Caller dürfen `delete_file` daher nur als best-effort-
        Aufräumung NACH erfolgreichem Unlink behandeln.
        """
        code, _data = self.post_json(
            f"/api/v1/knowledge/{kb_id}/file/remove",
            {"file_id": file_id},
            timeout=60.0,
        )
        return code == 200

    def get_model(self, model_id: str) -> Optional[dict]:
        """Fetch a single model preset by id. Returns None if missing.

        `model_id` is URL-escaped so slugs with `/`, `&`, spaces etc. work.
        """
        import urllib.parse
        code, data = self.get(
            f"/api/v1/models/model?id={urllib.parse.quote(model_id, safe='')}"
        )
        self.last_model_status = code
        # WP-N6-1a: `isinstance(data, dict)` allein ist keine gueltige
        # Modellkoerperform -- ein HTTP-200-Fehlerobjekt wie
        # {"detail": "unexpected shape"} ist auch ein dict und wurde bisher
        # unbesehen als vorhandenes Preset zurueckgegeben (s. downstream
        # `preset.get("id", preset_id)`, setup.py:2155, und `upsert_model`s
        # Payload-Aufbau -- ein echtes OWUI-Modellpreset TRAEGT ein `id`-Feld,
        # ein Fehlerobjekt nicht). Verlange einen nicht-leeren String `id`
        # als Marker; `meta` ist dafuer ungeeignet, weil es bei einem echten
        # Preset leer sein darf.
        is_model_shape = (
            isinstance(data, dict)
            and isinstance(data.get("id"), str)
            and data.get("id") != ""
        )
        self.last_model_body_ok = (code != 200) or is_model_shape
        if code != 200 or not is_model_shape:
            return None
        return data

    def get_knowledge_files(self, kb_id: str) -> Optional[list[str]]:
        """WP-N1-A2: File-IDs, die eine KB laut `GET /knowledge/{id}` SELBST
        als Mitglied fuehrt -- die einzige verfuegbare Quelle fuer eine
        Mehrfachzugehoerigkeit, die ein Files eigenes `meta.collection_name`
        NICHT zeigt (ein File kann per `add_file_to_knowledge` in eine
        ZWEITE KB verlinkt sein, ohne dass sich sein `collection_name`
        aendert -- das Feld spiegelt nur die KB, in die es urspruenglich
        eingebettet wurde). Bekannter OWUI-Bug (mehrere 0.8.x/0.9.x-
        Versionen, s. `add_file_to_knowledge`-Docstring): `files` kommt
        manchmal als `null` zurueck -- das ist KEINE bestaetigte Leerliste.

        Gibt `None` bei HTTP-Fehler ODER wenn `files` nicht lesbar ist/keine
        Liste ist -- Caller DUERFEN `None` NICHT wie "keine Mitglieder"
        behandeln, sondern muessen konservativ bleiben (s. `run_setup`/
        `run_reset`: unlesbare fremde KB schuetzt die Kandidaten-Dateien).
        """
        import urllib.parse
        code, data = self.get(
            f"/api/v1/knowledge/{urllib.parse.quote(kb_id, safe='')}"
        )
        if code != 200 or not isinstance(data, dict):
            return None
        files = data.get("files")
        if not isinstance(files, list):
            return None
        ids: list[str] = []
        for f in files:
            if isinstance(f, dict) and isinstance(f.get("id"), str) and f["id"] != "":
                ids.append(f["id"])
            elif isinstance(f, str) and f != "":
                ids.append(f)
            else:
                # WP-N2-A-R3: ein nicht sicher interpretierbares Mitglied
                # (falscher Typ, fehlende/leere ID) darf die Liste NICHT
                # stillschweigend verkleinern -- vorher wurde z.B.
                # {"files":[{"unlesbar":true}]} zu `[]`, eine formal
                # vorhandene, aber teilweise unlesbare Mitgliedschaft wurde
                # so zur bestaetigten Leerliste. Konservativ: die GESAMTE
                # Lesung als unklar werten (None) statt eine geratene
                # Teilliste zurueckzugeben -- dieselbe Behandlung wie beim
                # bereits bestehenden `files: null`-Bug.
                return None
        return ids

    def list_files(self) -> list[dict]:
        """Listet ALLE File-Entities — paginiert.

        OpenWebUI 0.9.5 hat `/api/v1/files/` auf serverseitige Pagination
        umgestellt (Default 50 Items pro Seite, `?page=N`, plus `total`-Feld).
        Frueher kam die komplette Liste in einem Rutsch. Ohne Pagination liest
        der Coverage-Check nur die erste 50er-Seite und meldet je nach
        Seiten-Reihenfolge wild schwankende Fehlalarme (z. B. "1/20 in der KB",
        obwohl alle Dateien verknuepft sind), weil die KB-Files auf spaeteren
        Seiten liegen. Wir sammeln daher alle Seiten ein, bis `total` erreicht
        ist oder eine Seite nichts Neues mehr liefert.

        Aeltere OpenWebUI-Versionen, die eine reine Liste (statt `{items,total}`)
        zurueckgeben, kennen keine Pagination — dann brechen wir nach der ersten
        Antwort ab (rueckwaertskompatibel).

        Dedupe: ueberlappende Seiten (gleiches File auf zwei Seiten) werden
        ueber ein `seen`-Set abgefangen, damit kein File doppelt gezaehlt wird.

        WP-N6-1b: `self.last_files_complete` ist ein best-effort-Marker
        (analog zu `last_model_body_ok`) -- True NUR, wenn die Rueckgabe
        wirklich vollstaendig ist: alt-unpaginierte Liste in einem Rutsch,
        ODER paginiert mit `total` tatsaechlich erreicht. Jeder andere
        Ausstieg (HTTP-Fehler auf irgendeiner Seite, formfalscher Koerper,
        abgebrochene Pagination VOR Erreichen von `total`, Seitenlimit-
        Abbruch) laesst den Marker auf False -- Caller MUESSEN das vor
        jeder darauf aufbauenden Mutation prüfen (s. `getattr(client,
        'last_files_complete', True)` fuer Doubles ohne dieses Attribut --
        altes Verhalten dort unveraendert).
        """
        out: list[dict] = []
        seen: set[str] = set()
        page = 1
        self.last_files_complete = False
        while True:
            code, data = self.get(f"/api/v1/files/?page={page}")
            if code != 200:
                break
            if isinstance(data, list):
                # Alte API ohne Pagination: komplette Liste, fertig -- vollstaendig.
                self.last_files_complete = True
                return data
            if not isinstance(data, dict):
                break
            items = data.get("items")
            if not isinstance(items, list):
                # Formfalscher Koerper (kein `items`-Feld bzw. falscher Typ) --
                # NICHT stumm als leere Seite werten, sonst taeuscht eine
                # Fehlerantwort eine bestaetigte (Teil-)Vollstaendigkeit vor.
                break
            added_this_page = 0
            for f in items:
                fid = f.get("id")
                if fid and fid not in seen:
                    seen.add(fid)
                    out.append(f)
                    added_this_page += 1
            total = data.get("total")
            if total is not None and len(out) >= total:
                self.last_files_complete = True
                break
            if added_this_page == 0:
                # Keine neuen Items mehr -- wenn `total` bekannt war, haette
                # der Check oben schon vollstaendig gemeldet; hier fehlt
                # `total` oder wir sind davor steckengeblieben -> NICHT
                # vollstaendig (Marker bleibt False).
                break
            page += 1
            # Sicherung gegen Endlosschleife: 200 Seiten x 50 Items ~ 10k Files.
            # Bei einer Instanz mit mehr als ~10k Files hier erhoehen, sonst
            # liefert list_files() wieder unvollstaendig (stiller Teil-Read,
            # UND last_files_complete bleibt korrekt False).
            if page > 200:
                break
        return out

    def delete_file(self, file_id: str) -> bool:
        code, _ = self.delete(f"/api/v1/files/{file_id}")
        return code == 200

    def get_file_content(self, file_id: str) -> Optional[bytes]:
        """R7-02-N2 (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-R7, Flo-
        Direktive 2026-11-19): holt den ROHEN gespeicherten Inhalt einer
        File-Entity (`GET /api/v1/files/{id}/content`) als Bytes -- fuer eine
        inhalts-/identitaetsgebundene Bestaetigung, wenn `meta.file_hash`
        NICHT als roher SHA-256 verlaesslich ist (OWUI 0.11.3 verifiziert:
        `meta.file_hash` kann vom rohen Content-SHA-256 abweichen, OBWOHL der
        gespeicherte Inhalt byte-identisch zum lokalen Kandidaten ist). Nutzt
        `_request` direkt (Rohbytes, KEIN json-Decode). Liefert `None` bei
        jeder Nicht-200-/unlesbaren Antwort -- der Aufrufer DARF `None` NIE
        wie eine bestaetigte Uebereinstimmung behandeln."""
        import urllib.parse
        code, body = self._request(
            "GET", f"/api/v1/files/{urllib.parse.quote(file_id, safe='')}/content"
        )
        if code != 200 or not isinstance(body, (bytes, bytearray)):
            return None
        return bytes(body)

    def do_upload_file(
        self, filepath: Path, *, retries: int = 2, outer_remaining_s: Optional[float] = None,
    ) -> Optional[str]:
        """Upload one file, mit Retry bei transienten Fehlern.

        `retries` = Anzahl ZUSÄTZLICHER Versuche nach dem ersten (Default 2 →
        bis zu 3 Versuche gesamt). Backoff: 2 s, 4 s. Transiente HTTP-/Timeout-
        Schluckaufe beim Hochladen waren die häufigste Ursache stiller
        Teil-Installationen — jede Wissensdatei MUSS hochkommen, ein fehlendes
        Modul macht ein anderes (kaputtes) Spiel.

        U4-Restnachzug-r4 (ZR-PR3317-RESTNACHZUG-20261124-r4, "Rest U4"):
        `outer_remaining_s` wird jetzt vor JEDEM Versuch frisch um die bereits
        verstrichene Zeit (eigene Requests + Backoffs) reduziert, statt
        unveraendert (derselbe Rest) an jeden Retry durchgereicht zu werden --
        ein 2. Versuch nach einem 8s-Fehlversuch + 2s-Backoff bekam vorher
        faelschlich wieder den vollen aeusseren Rahmen statt des tatsaechlich
        noch verbleibenden Rests. Ist der Rest vor einem Versuch/Backoff
        bereits <= 0, wird kontrolliert `None` zurueckgegeben statt einen
        weiteren (zu langen) POST zu starten bzw. mit vollem Backoff zu
        schlafen. Nur wenn `outer_remaining_s is not None`; ohne aeusseren
        Rahmen (None) bleibt das Verhalten EXAKT unveraendert (voller
        Default-Pfad, Backoff 2 s/4 s, volle `retries`-Anzahl)."""
        start = time.monotonic()
        for attempt in range(retries + 1):
            attempt_remaining_s = None
            if outer_remaining_s is not None:
                attempt_remaining_s = outer_remaining_s - (time.monotonic() - start)
                if attempt_remaining_s <= 0:
                    return None
            _code, body = self.upload_file(
                "/api/v1/files/", filepath, outer_remaining_s=attempt_remaining_s,
            )
            try:
                data = json.loads(body) if isinstance(body, bytes) else body
            except (json.JSONDecodeError, TypeError):
                data = None
            if isinstance(data, dict) and data.get("id"):
                return data.get("id")
            # Fehlversuch — vor dem nächsten Versuch kurz warten (Backoff),
            # auf den noch verbleibenden aeusseren Rest begrenzt.
            if attempt < retries:
                backoff_s = 2 * (attempt + 1)
                if outer_remaining_s is not None:
                    backoff_remaining_s = outer_remaining_s - (time.monotonic() - start)
                    if backoff_remaining_s <= 0:
                        return None
                    backoff_s = min(backoff_s, backoff_remaining_s)
                time.sleep(backoff_s)
        return None


# ── UPD-1: Readiness am gemeinsam genutzten Upload→Link-Übergang ────

    def list_models(self) -> list[dict]:
        code, data = self.get("/api/models")
        if code != 200:
            return []
        if isinstance(data, dict) and "data" in data:
            return data["data"]
        if isinstance(data, list):
            return data
        return []

    def upsert_model(self, payload: dict) -> tuple[bool, str]:
        """Create or update a model preset. Returns (success, action)."""
        models = self.list_models()
        exists = any(m.get("id") == payload["id"] for m in models)

        if exists:
            code, data = self.post_json("/api/v1/models/model/update", payload)
            return code == 200, "updated"
        else:
            code, data = self.post_json("/api/v1/models/create", payload)
            return code == 200, "created"

    def delete_model(self, model_id: str) -> tuple[bool, bool]:
        """Delete a model preset by id. Returns (existed, ok).

        OWUI 0.11.x: Model-Delete ist POST auf /models/model/delete mit
        JSON-Body {"id": ...}; das alte DELETE ?id= liefert 405. Ein
        nicht-existentes Modell antwortet 404 — für die delete-if-exists-
        Semantik kein Fehler.

        WP-N3-K2: HTTP 401 ist NICHT gleichbedeutend mit 404. 401 ist ein
        Auth-/Scope-Fehler auf den eigentlichen Request, keine bestaetigte
        Objekt-Abwesenheit -- ein vorher per GET200 bestaetigt vorhandenes
        Preset bleibt bei Delete-401 unbestaetigt geloescht. Caller MUESSEN
        das als echten Teilfehler behandeln (ok=False), nicht als "war schon
        weg". Nur ein bestaetigtes 404 zaehlt als Abwesenheit.
        """
        code, _ = self.post_json("/api/v1/models/model/delete", {"id": model_id})
        if code == 200:
            return True, True
        if code == 404:
            return False, True
        return False, False

    # ── RAG / embedding plumbing ────────────────────────────────────

    def get_embedding_config(self) -> dict:
        """Current embedding config. Empty dict if the endpoint is unavailable."""
        code, data = self.get("/api/v1/retrieval/embedding")
        if code == 200 and isinstance(data, dict):
            return data
        return {}

    def patch_embedding_config(self, payload: dict) -> bool:
        """Update embedding config. OpenWebUI uses POST /update on this endpoint."""
        code, _ = self.post_json("/api/v1/retrieval/embedding/update", payload)
        return code == 200

    def reset_kb_vectors(self, kb_id: str) -> bool:
        """Ask OpenWebUI to rebuild embeddings for a knowledge base.
        The endpoint name changes between versions; try the known variants."""
        for path in (
            f"/api/v1/knowledge/{kb_id}/reset",
            f"/api/v1/knowledge/{kb_id}/reindex",
        ):
            code, _ = self.post_json(path, {})
            if code == 200:
                return True
        return False

    def query_kb(
        self, kb_id: str, query: str, k: int = 5, timeout: float = 30.0
    ) -> dict:
        """Directly query a knowledge base via the retrieval endpoint.

        This hits OpenWebUI's native retrieval path (embed query + vector search),
        NOT /api/chat/completions — the chat endpoint does no RAG injection.

        Returns dict with 'ok' (bool), 'hits' (int), 'snippets' (list[str]),
        'distances' (list[float]), 'code' (int).
        """
        result = {
            "ok": False, "hits": 0, "snippets": [], "distances": [],
            "names": [], "code": 0,
        }
        code, data = self.post_json(
            "/api/v1/retrieval/query/collection",
            {
                "query": query,
                "collection_names": [kb_id],
                "k": k,
            },
            timeout=timeout,
        )
        result["code"] = code
        if code != 200 or not isinstance(data, dict):
            return result

        docs = data.get("documents") or []
        dists = data.get("distances") or []
        metas = data.get("metadatas") or []
        # OpenWebUI wraps in one list per collection, unwrap:
        if docs and isinstance(docs[0], list):
            docs = docs[0]
        if dists and isinstance(dists[0], list):
            dists = dists[0]
        if metas and isinstance(metas[0], list):
            metas = metas[0]

        result["snippets"] = [str(d) for d in docs]
        result["distances"] = [float(x) for x in dists if isinstance(x, (int, float))]
        # Quell-Dateinamen je Chunk (Diagnose: aus welcher Datei stammt ein
        # Treffer). OpenWebUI legt den KB-Dateinamen in metadata.name
        # (Fallback: source). Coverage wird separat über die File-Zuordnung
        # geprüft (_run_coverage_check), nicht über dieses Ranking.
        names: list[str] = []
        for m in metas:
            if isinstance(m, dict):
                nm = m.get("name") or m.get("source") or ""
                if nm:
                    # nur Basename, damit Pfad-Varianten (kb/x.md vs x.md) matchen
                    names.append(str(nm).replace("\\", "/").split("/")[-1])
        result["names"] = names
        result["hits"] = len(result["snippets"])
        result["ok"] = result["hits"] > 0
        # Diagnostic: if the endpoint returned 200 but we got nothing, surface
        # the top-level shape so troubleshooting isn't a blind exercise.
        if result["hits"] == 0 and isinstance(data, dict):
            result["response_keys"] = sorted(data.keys())
        return result


# ── Export mode ─────────────────────────────────────────────────────

class FileReadiness:
    """Ergebnis eines `wait_for_file_ready`-Laufs. `ready=True` ist die
    EINZIGE Bedingung, unter der ein Caller danach `add_file_to_knowledge`
    feuern darf. Jeder andere `status` ist ein eigener, unterscheidbarer
    Abbruchgrund -- kein Caller darf sie zu einem einzigen "fehlgeschlagen"
    zusammenfassen (03_UPDATE_UND_KB.md, Implementierungsauftrag 1).

    Bewusst eine PLAIN Klasse statt `@dataclasses.dataclass`: mehrere
    Bestandstests laden `setup.py` über `importlib.util.spec_from_file_
    location` + `exec_module`, OHNE das resultierende Modulobjekt vorher in
    `sys.modules` einzutragen (bestehende Konvention, s. z.B. `tests/
    mmo_sim/test_f1_n4_orphaned_kb_completion_2026_11_10.py`) -- `@dataclass`
    löst unter Python 3.12 dabei einen `AttributeError` aus (`sys.modules.
    get(cls.__module__)` liefert `None`). Eine simple `__init__` vermeidet
    das, ohne die etablierte Testlade-Konvention in dutzenden bestehenden
    Testdateien anzufassen."""

    def __init__(self, ready: bool, status: str, detail: str, elapsed_s: float, attempts: int):
        # status: "ready" | "pending_deadline" | "empty_content" |
        #         "auth_error" | "unreachable" | "unknown_form"
        self.ready = ready
        self.status = status
        self.detail = detail
        self.elapsed_s = elapsed_s
        self.attempts = attempts

    def __repr__(self) -> str:
        return (
            f"FileReadiness(ready={self.ready!r}, status={self.status!r}, "
            f"detail={self.detail!r}, elapsed_s={self.elapsed_s!r}, attempts={self.attempts!r})"
        )


def wait_for_file_ready(
    client: "APIClient",
    file_id: str,
    *,
    deadline_s: Optional[float] = None,
    poll_interval_s: Optional[float] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], float] = time.monotonic,
) -> FileReadiness:
    """UPD-1: wartet begrenzt + zustandsbasiert auf die Verarbeitung des
    GENAU zugehörigen File-Objects (identitätsgebunden über `id` im
    Antwortkörper), bevor ein Caller `add_file_to_knowledge` feuert. Löst
    die Readiness am gemeinsam genutzten Übergang (jeder Upload→Link-
    Caller ruft diese EINE Funktion), kein Sonderfall für eine einzelne
    Datei.

    Zustandsmodell (aus dem Auftragstext abgeleitet -- NICHT eine am
    rohen OpenWebUI-Quellcode verifizierte exakte JSON-Form, siehe
    Report/offene Annahmen):

      1. `data` im File-Objekt fehlt / ist kein dict → Extraktion läuft
         noch ("Verarbeitung läuft"). Es wird bis zur Deadline weiter
         gepollt.
      2. `data` ist ein dict (Extraktion ABGESCHLOSSEN):
         - `data["content"]` ist ein nicht-leerer String → READY.
         - sonst (fehlt/leer) → `empty_content`: ein ECHTER, TERMINALER
           Fehler (kein weiteres Polling -- die Verarbeitung IST fertig,
           das Ergebnis ist nur leer). Das ist exakt das vom Auftrag
           verlangte "EMPTY_CONTENT nach nachgewiesener Bereitschaft
           bleibt ein echter Fehler".

    HTTP 401/403 → `auth_error` (sofort, terminal — kein Sinn, eine
    Berechtigung wegzupollen). HTTP 0 (Netzfehler/Timeout, s. `_request`)
    wird bis zur Deadline als transiente Störung behandelt; hält sie an,
    endet der Lauf als `unreachable`. Jeder andere Status, ein 200 mit
    unlesbarem Körper, oder eine Antwort auf eine ANDERE `id` ist
    `unknown_form` (sofort, kein Raten über eine fremde Antwort).

    `deadline_s`/`poll_interval_s` sind per `OWUI_FILE_READY_TIMEOUT` /
    `OWUI_FILE_READY_POLL_INTERVAL` (Default 90 s / 3 s) überschreibbar —
    analog zu `OWUI_UPLOAD_TIMEOUT`/`OWUI_ADD_FILE_TIMEOUT`. `sleep_fn`/
    `now_fn` sind für Offline-Tests injizierbar (kontrollierte Uhr statt
    echtem `time.sleep`/`time.monotonic`); kein blindes langes Sleep,
    kein Endlospolling."""
    # WP-UPD1-A: analog zu `getattr(client, "last_files_complete", True)`
    # (bestehende Konvention, s. `list_files`) -- ein Caller mit einer
    # ALTEN, rein methodenbasierten Testfixture ohne `get_file` (kein
    # echter `APIClient`, kein HTTP-Double) bekommt das alte Verhalten
    # (sofort "bereit"), statt mit `AttributeError` zu crashen. Ein echter
    # `APIClient` hat `get_file` immer -- dieser Zweig greift NIE im
    # Produktivbetrieb.
    if not hasattr(client, "get_file"):
        return FileReadiness(
            True, "ready",
            "Client ohne get_file-Unterstützung (Altfixture) — Readiness-Wait übersprungen.",
            0.0, 0,
        )
    if deadline_s is None:
        try:
            deadline_s = float(os.environ.get("OWUI_FILE_READY_TIMEOUT", "90"))
        except ValueError:
            deadline_s = 90.0
    if poll_interval_s is None:
        try:
            poll_interval_s = float(os.environ.get("OWUI_FILE_READY_POLL_INTERVAL", "3"))
        except ValueError:
            poll_interval_s = 3.0
    poll_interval_s = max(poll_interval_s, 0.1)

    start = now_fn()
    attempts = 0
    status = None
    last_network_error: Optional[str] = None
    while True:
        # U4-Restnachzug-r4 (ZR-PR3317-RESTNACHZUG-20261124-r4, "Rest U4"):
        # frischen Rest VOR jedem GET berechnen, statt in jeder Iteration das
        # konstante `deadline_s` unveraendert durchzureichen -- vorher lief
        # z.B. ein zweiter GET nach einer verstrichenen Pause mit dem vollen
        # (laengst nicht mehr zutreffenden) `deadline_s` als Timeout-Deckel.
        # Ist der Rest bereits <= 0, startet KEIN weiterer GET mehr -- der
        # Ausgang ist derselbe `pending_deadline`-Zweig wie zuvor (gleiche
        # Form/Message), bzw. nach einem vorangegangenen Netzfehler der
        # `unreachable`-Zweig unten (bewusst, damit der bestehende Transient-
        # Netzfehlertest `test_unreachable_is_transient_until_deadline_then_
        # terminal` terminal `unreachable` statt `pending_deadline` behaelt);
        # `attempts` wird fuer einen nicht ausgefuehrten GET NICHT hochgezaehlt.
        elapsed = now_fn() - start
        remaining = deadline_s - elapsed
        if remaining <= 0:
            if last_network_error is not None:
                return FileReadiness(
                    False, "unreachable",
                    f"Backend beim Readiness-Check nicht erreichbar: {last_network_error}",
                    elapsed, attempts,
                )
            return FileReadiness(
                False, "pending_deadline",
                f"Verarbeitung lief nach {elapsed:.1f}s noch nicht belegt "
                f"abgeschlossen (Deadline {deadline_s:.0f}s erreicht, zuletzt "
                f"status={status!r}).",
                elapsed, attempts,
            )
        attempts += 1
        # derselbe `deadline_s`, der diese Pollschleife selbst begrenzt,
        # deckelt jetzt auch den einzelnen GET-Request -- vorher lief der
        # GET mit dem vollen regulaeren HTTP-Default (30s), unabhaengig vom
        # laengst geschrumpften aeusseren Budget. Ohne `deadline_s` (kein
        # aeusserer Rahmen) bleibt der reguläre Default unveraendert.
        code, body = _call_with_capped_timeout(client.get_file, file_id, outer_remaining_s=remaining)
        elapsed = now_fn() - start
        if code == 200:
            last_network_error = None
            if not isinstance(body, dict) or body.get("id") != file_id:
                return FileReadiness(
                    False, "unknown_form",
                    f"Antwortform unerwartet oder ID-Mismatch (HTTP {code}).",
                    elapsed, attempts,
                )
            # UPD-1/N02 (ZR-PR3317-Nachzug 2026-11-23, U-R1): am tatsaechlich
            # unterstuetzten OWUI-v0.11.3-Status-/Content-Vertrag ausrichten statt
            # "jedes data-dict == abgeschlossen". Offizielle Quelle (gebunden an
            # Commit 2a960a59…): Upload legt die Datei SOFORT mit
            # data={"status":"pending"} an (routers/files.py:399-408) und verarbeitet
            # im Hintergrund; Status endet bei "completed"/"failed"
            # (routers/files.py:637-662); Fehler schreiben status="failed"+error
            # (250-259), evtl. neben stehengebliebenem Teilcontent
            # (models/files.py:370-378). Ein Dictionary ODER ein fehlender Status
            # beweist daher KEINEN Abschluss und keine abgeschlossene leere Extraktion.
            data = body.get("data")
            status = data.get("status") if isinstance(data, dict) else None
            content = data.get("content") if isinstance(data, dict) else None
            has_content = isinstance(content, str) and bool(content.strip())

            # Explizites Scheitern ist terminal -- auch mit Teilcontent.
            if isinstance(data, dict) and status == "failed":
                err = data.get("error")
                return FileReadiness(
                    False, "failed",
                    "Backend meldet fehlgeschlagene Verarbeitung (status=failed"
                    + (f": {err}" if isinstance(err, str) and err.strip() else "")
                    + ").",
                    elapsed, attempts,
                )
            # Belegter Abschluss: NUR ein ausdrueckliches status="completed" erlaubt
            # die Leer-Aussage; leerer Inhalt ist dann der echte terminale empty_content.
            if isinstance(data, dict) and status == "completed":
                if has_content:
                    return FileReadiness(
                        True, "ready",
                        f"Inhalt bereit nach {elapsed:.1f}s ({attempts} Abfrage(n)).",
                        elapsed, attempts,
                    )
                return FileReadiness(
                    False, "empty_content",
                    "Verarbeitung laut Backend abgeschlossen (status=completed), der "
                    "extrahierte Inhalt ist aber leer.",
                    elapsed, attempts,
                )
            # Legacy/aeltere unterstuetzte Form OHNE Statusfeld, aber mit bereits
            # nicht-leerem Inhalt: positiver Abschlussbeleg -> ready (ausdruecklich
            # gebunden, kein Raten aus einem fremden Schema).
            if status is None and has_content:
                return FileReadiness(
                    True, "ready",
                    f"Inhalt bereit nach {elapsed:.1f}s (Form ohne Status, "
                    f"{attempts} Abfrage(n)).",
                    elapsed, attempts,
                )
            # Alles andere -- fehlendes data, status pending/processing/unbekannt,
            # oder fehlender Status ohne Inhalt -- ist NICHT belegter Abschluss:
            # weiter pollen bis zur Deadline (kein voreiliges empty_content).
            if elapsed >= deadline_s:
                return FileReadiness(
                    False, "pending_deadline",
                    f"Verarbeitung lief nach {elapsed:.1f}s noch nicht belegt "
                    f"abgeschlossen (Deadline {deadline_s:.0f}s erreicht, zuletzt "
                    f"status={status!r}).",
                    elapsed, attempts,
                )
            # U4-Restnachzug-r4: Pause nicht ueber den noch verbleibenden
            # aeusseren Rest hinaus -- sonst koennte der naechste GET-Versuch
            # (nach dem Aufwachen) bereits erschoepft sein, aber trotzdem
            # erst nach dem VOLLEN Pollintervall gestartet werden.
            sleep_fn(min(poll_interval_s, deadline_s - elapsed))
            continue
        if code in (401, 403):
            return FileReadiness(
                False, "auth_error",
                f"Zugriff beim Readiness-Check verweigert (HTTP {code}).",
                elapsed, attempts,
            )
        if code == 0:
            # Netzfehler/Timeout (s. `APIClient._request`) -- bis zur
            # Deadline als transient behandeln, kein sofortiger Abbruch.
            network_detail = (
                body.decode("utf-8", errors="replace")
                if isinstance(body, (bytes, bytearray)) else str(body)
            )
            last_network_error = network_detail
            if elapsed >= deadline_s:
                return FileReadiness(
                    False, "unreachable",
                    f"Backend beim Readiness-Check nicht erreichbar: {network_detail}",
                    elapsed, attempts,
                )
            sleep_fn(min(poll_interval_s, deadline_s - elapsed))
            continue
        return FileReadiness(
            False, "unknown_form",
            f"Unerwarteter HTTP-Status {code} beim Readiness-Check.",
            elapsed, attempts,
        )


def _file_ready_deadline_s(elapsed_s: float, default_s: float) -> Optional[float]:
    """U4 (UPDATE_UX_REVIEW.md R4, 02_RESTAUFTRAG.md §U4): deckelt den
    PRO-DATEI-Readiness-Deadline (sonst unabhängig per `OWUI_FILE_READY_
    TIMEOUT`, Default 90s) am noch verbleibenden ÄUSSEREN Prozessbudget, das
    `launcher_update.run_sync_subprocess` dem Kindprozess über die Env-Var
    `ZEITRISS_SYNC_OUTER_DEADLINE_S` mitgibt -- ohne diese Bindung laufen
    äußerer (fester 600s-)Rahmen und innerer Rahmen unabhängig voneinander:
    ein später Batch von Dateien in einem großen Sync kann den äußeren
    Rahmen überlaufen, der Launcher killt dann den Kindprozess hart.

    `elapsed_s`: bereits seit Sync-Start verstrichene Zeit (Caller misst via
    `time.monotonic()`). Ohne bekannten äußeren Rahmen (z.B. direkter CLI-
    Aufruf von `setup.py --sync` ohne Launcher, oder `run_setup`/
    `complete_orphaned_kb_install`, die diese Env-Var nicht setzen) bleibt
    das Verhalten unverändert (`None` -> `wait_for_file_ready` nutzt seinen
    eigenen Default). Kleine Sicherheitsmarge (15s), damit nach dem letzten
    Poll noch Zeit für Link/Cleanup/Coverage/Manifest-Write bleibt, statt
    exakt an der äußeren Kante zu kappen."""
    raw = os.environ.get("ZEITRISS_SYNC_OUTER_DEADLINE_S")
    if not raw:
        return None
    try:
        outer_deadline_s = float(raw)
    except ValueError:
        return None
    remaining = outer_deadline_s - elapsed_s - 15.0
    if remaining <= 0:
        return 0.0
    return min(default_s, remaining)


def _remaining_outer_budget_s(elapsed_s: float) -> Optional[float]:
    """U4-Restnachzug (UPDATE_UX_REVIEW.md U4, 02_RESTAUFTRAG.md §U4): roher
    verbleibender AEUSSERER Prozessrest (ohne die 15s-Sicherheitsmarge aus
    `_file_ready_deadline_s`, die fuer NACHFOLGENDE Schritte reserviert ist,
    nicht fuer das Clampen EINES einzelnen Requests). `None` ohne gesetzten
    aeusseren Rahmen (`ZEITRISS_SYNC_OUTER_DEADLINE_S`) -- derselbe Fall, der
    `_file_ready_deadline_s` ebenfalls unveraendert laesst (30s/360s wie
    gehabt). Dieselbe Env-Var, keine neue Policy."""
    raw = os.environ.get("ZEITRISS_SYNC_OUTER_DEADLINE_S")
    if not raw:
        return None
    try:
        outer_deadline_s = float(raw)
    except ValueError:
        return None
    return max(0.0, outer_deadline_s - elapsed_s)


def _call_with_capped_timeout(bound_method, *args, outer_remaining_s):
    """U4-Restnachzug: reicht `outer_remaining_s` nur weiter, wenn die
    Methode den Parameter kennt -- Alt-/Test-Fixtures ohne Timeout-Kenntnis
    (einfache Fakes in scripts/tests/) bleiben unveraendert aufrufbar. Python
    bindet Keyword-Argumente VOR der Funktionsausfuehrung; ein TypeError bei
    unbekanntem Kwarg passiert daher IMMER vor jedem Seiteneffekt, der
    Fallback-Call unten ist kein zweiter echter Versuch."""
    if outer_remaining_s is None:
        return bound_method(*args)
    try:
        return bound_method(*args, outer_remaining_s=outer_remaining_s)
    except TypeError:
        return bound_method(*args)


def run_export(
    repo: Path,
    cfg: dict,
    flat: bool = False,
    out_dir: Optional[str] = None,
    require_clean: bool = False,
) -> Path:
    """Export a knowledge pack for manual setup on alternative chat platforms."""
    project = cfg["project"]
    repo = repo.resolve()
    # Herkunft vor dem Schreiben in den Ausgabeordner feststellen. Nur ein
    # Git-Worktree, dessen Toplevel exakt dieses Projekt ist, gilt als belegt.
    commit: Optional[str] = None
    dirty: Optional[bool] = None
    provenance = "unconfirmed"
    try:
        git_root = Path(subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "--show-toplevel"],
            text=True, stderr=subprocess.DEVNULL,
        ).strip()).resolve()
        if git_root == repo and (repo / ".git").exists():
            commit = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            dirty = bool(subprocess.check_output(
                ["git", "-C", str(repo), "status", "--porcelain"], text=True
            ).strip())
            provenance = "confirmed-git"
    except (OSError, subprocess.CalledProcessError, ValueError):
        pass
    if require_clean and (provenance != "confirmed-git" or dirty is not False):
        print_error(
            "Veröffentlichungsbuild abgebrochen: Herkunft und sauberer "
            "Git-Arbeitsbaum müssen eindeutig bestätigt sein."
        )
        sys.exit(1)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = Path(out_dir) if out_dir else repo / ".exports"
    slug = project.lower().replace(" ", "-")
    layout = "flat" if flat else "structured"
    stem = f"{slug}-knowledge-pack-{layout}-{stamp}"
    dest = base / stem
    suffix = 2
    while dest.exists() or dest.with_suffix(".zip").exists():
        dest = base / f"{stem}-{suffix}"
        suffix += 1
    know_dir = dest / "knowledge"
    sys_dir = dest / "system"

    # UPD-2: die Sollanzahl ist, was `discover_knowledge_files` aus der
    # Projektkonfiguration (master-index.json `slot:true` bzw. `kb/`)
    # tatsächlich liefert -- NICHT eine fest verdrahtete Zahl. Ein Vergleich
    # der Liste gegen eine feste Konstante würde bei jeder legitimen
    # Modul-Änderung (neues Wissensmodul, entferntes Modul) brechen, obwohl
    # die Konfiguration selbst in sich konsistent ist. Einzige verbleibende
    # Sanity-Prüfung: es muss überhaupt mindestens ein Modul geben.
    kb_files = discover_knowledge_files(repo, cfg)
    if not kb_files:
        print_error("Export erwartet mindestens ein eindeutiges slot:true-Modul, gefunden: 0")
        sys.exit(1)
    mp_path = repo / cfg["masterprompt"]

    if not mp_path.exists():
        print_error(f"Masterprompt not found: {cfg['masterprompt']}")
        sys.exit(1)

    required_sources = [repo / "LICENSE"]
    for key, label in (
        ("project_bootstrap_instructions", "Project bootstrap"),
        ("creator_bootstrap_instructions", "Creator bootstrap"),
    ):
        rel = cfg.get(key)
        if rel and not (repo / rel).is_file():
            print_error(f"{label} not found: {rel}")
            sys.exit(1)
    for required in required_sources:
        if not required.is_file():
            print_error(f"Required license notice not found: {required.name}")
            sys.exit(1)

    print_header(f"{project} – Export Knowledge Pack")

    know_dir.mkdir(parents=True, exist_ok=True)
    sys_dir.mkdir(parents=True, exist_ok=True)
    source_map: dict[str, str] = {}

    if flat:
        # Flat mode: numbered files, no subdirs
        for i, fp in enumerate(kb_files, 1):
            dst = know_dir / f"{i:02d}-{fp.name}"
            shutil.copy2(fp, dst)
            source_map[dst.relative_to(dest).as_posix()] = fp.relative_to(repo).as_posix()
            print_ok(f"[{i}/{len(kb_files)}] {dst.name}")
    else:
        # Structured: preserve relative paths
        for i, fp in enumerate(kb_files, 1):
            try:
                rel = fp.relative_to(repo)
            except ValueError:
                rel = Path(fp.name)
            dst = know_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fp, dst)
            source_map[dst.relative_to(dest).as_posix()] = fp.relative_to(repo).as_posix()
            print_ok(f"[{i}/{len(kb_files)}] {rel}")

    # Copy masterprompt
    shutil.copy2(mp_path, sys_dir / "SYSTEM_PROMPT_ONLY.md")
    source_map["system/SYSTEM_PROMPT_ONLY.md"] = mp_path.relative_to(repo).as_posix()
    print_ok(f"System prompt: system/SYSTEM_PROMPT_ONLY.md")

    shutil.copy2(repo / "LICENSE", dest / "LICENSE")
    source_map["LICENSE"] = "LICENSE"
    print_ok("License notice: LICENSE")

    bootstrap_exported = False
    bootstrap_rel = cfg.get("project_bootstrap_instructions")
    if bootstrap_rel:
        bootstrap_path = repo / bootstrap_rel
        if bootstrap_path.exists():
            shutil.copy2(bootstrap_path, sys_dir / "PROJECT_BOOTSTRAP_INSTRUCTIONS.md")
            source_map["system/PROJECT_BOOTSTRAP_INSTRUCTIONS.md"] = bootstrap_path.relative_to(repo).as_posix()
            bootstrap_exported = True
            print_ok("Project bootstrap: system/PROJECT_BOOTSTRAP_INSTRUCTIONS.md")
        else:
            print_error(f"Project bootstrap not found: {bootstrap_rel}")
            sys.exit(1)

    creator_bootstrap_exported = False
    creator_bootstrap_rel = cfg.get("creator_bootstrap_instructions")
    if creator_bootstrap_rel:
        creator_bootstrap_path = repo / creator_bootstrap_rel
        if creator_bootstrap_path.exists():
            shutil.copy2(
                creator_bootstrap_path,
                sys_dir / "CREATOR_BOOTSTRAP_INSTRUCTIONS.md",
            )
            source_map["system/CREATOR_BOOTSTRAP_INSTRUCTIONS.md"] = creator_bootstrap_path.relative_to(repo).as_posix()
            creator_bootstrap_exported = True
            print_ok("Creator bootstrap: system/CREATOR_BOOTSTRAP_INSTRUCTIONS.md")
        else:
            print_error(f"Creator bootstrap not found: {creator_bootstrap_rel}")
            sys.exit(1)

    # Generate setup instructions
    _write_setup_readme(
        dest,
        cfg,
        len(kb_files),
        flat,
        knowledge_files=[p for p in source_map if p.startswith("knowledge/")],
        has_bootstrap=bootstrap_exported,
        has_creator_bootstrap=creator_bootstrap_exported,
    )
    print_ok("Setup instructions: SETUP-ANLEITUNG.md")

    files = []
    for path in sorted(p for p in dest.rglob("*") if p.is_file()):
        files.append({
            "path": path.relative_to(dest).as_posix(),
            "source": source_map.get(path.relative_to(dest).as_posix()),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes": path.stat().st_size,
        })
    manifest = {
        "format": "zeitriss-knowledge-pack-v1",
        "project_version": cfg.get("version"),
        "source_commit": commit,
        "source_dirty": dirty,
        "source_provenance": provenance,
        "source_confirmed": provenance == "confirmed-git",
        "knowledge_slots": len(kb_files),
        "files": files,
    }
    (dest / "BUILD-MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print_ok("Build manifest: BUILD-MANIFEST.json")

    zip_path = dest.with_suffix(".zip")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(p for p in dest.rglob("*") if p.is_file()):
            archive.write(path, Path(dest.name) / path.relative_to(dest))
    print_ok(f"ZIP: {zip_path}")

    print()
    print_info(f"Export complete: {dest}")
    print_info(f"Knowledge files: {len(kb_files)}")
    print_info(f"Total size: {_dir_size_human(dest)}")
    print()

    # Gitignore exports
    gitignore = base / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*\n", encoding="utf-8")
    return dest


def _write_setup_readme(
    dest: Path,
    cfg: dict,
    file_count: int,
    flat: bool,
    knowledge_files: Optional[list[str]] = None,
    has_bootstrap: bool = False,
    has_creator_bootstrap: bool = False,
) -> None:
    """Write a human-readable setup guide into the export pack."""
    project = cfg["project"]
    params = cfg.get("params", {})
    suggestions = cfg.get("suggestions", [])
    start_cmd = suggestions[0] if suggestions else "Start"
    default_model = cfg.get("default_model", "anthropic/claude-sonnet-4.6")
    preset_name = cfg.get("preset_name", project)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")

    flat_note = ""
    if flat:
        flat_note = (
            "\n  Die Dateien sind nummeriert und liegen alle in einem Ordner —\n"
            "  perfekt für Plattformen die keine Unterordner unterstützen.\n"
        )

    bootstrap_line = (
        "- `system/PROJECT_BOOTSTRAP_INSTRUCTIONS.md` — kurze "
        "Projekt-Anweisung, falls dein Anweisungsfeld für den Masterprompt "
        "zu klein ist"
        if has_bootstrap
        else "- Optionaler Bootstrap fehlt im Export; nutze bei Bedarf "
        "`meta/project_bootstrap_instructions.md` aus dem Repo"
    )
    creator_bootstrap_line = (
        "- `system/CREATOR_BOOTSTRAP_INSTRUCTIONS.md` — separate "
        "Projekt-Anweisung für das Creator Studio"
        if has_creator_bootstrap
        else None
    )

    lines = [
        f"# {project} – Setup-Anleitung",
        "",
        f"Dieses Paket enthält alles, um {project} auf einer geeigneten",
        "KI-/Chat-Plattform als portable LLM-RPG-Engine einzurichten.",
        "",
        "Das ist der optionale, nachgeordnete Weg, das Regelwerk auf einer",
        "eigenen Plattform auszuprobieren. Die verbindliche Produkt-",
        "Saveführung (Start, Fortsetzen, Abschluss, persönlicher",
        "Dateiumzug) liegt im ZEITRISS-Terminalspiel für Linux Mint, nicht",
        "in diesem Exportpaket.",
        "",
        "## Inhalt",
        "",
        "- `system/SYSTEM_PROMPT_ONLY.md` — vollständiger Masterprompt",
        bootstrap_line,
    ]
    if creator_bootstrap_line:
        lines.append(creator_bootstrap_line)
    lines.append(f"- `knowledge/` — {file_count} Wissensmodule")
    if flat_note:
        lines.append(flat_note.rstrip())
    lines += [
        "- Diese Anleitung (`SETUP-ANLEITUNG.md`) — nur für dich, nicht hochladen",
        "- `BUILD-MANIFEST.json` — Herkunft und SHA-256-Prüfsummen; nicht hochladen",
        "- `LICENSE` — erforderlicher Lizenzhinweis; nicht als Spielwissen hochladen",
        "",
        "### Enthaltene Wissensmodule",
        "",
        *[f"- `{path}`" for path in (knowledge_files or [])],
        "",
        "**Wichtig:** Dateien gehören in projektweite Quellen / Projektwissen /",
        "Knowledge Base. Reine Chat-Anhänge zählen bei vielen Plattformen nur",
        f"für den aktuellen Chat und sind für {project} nicht ausreichend.",
        "",
        "## Einrichtung: Wähle den passenden Runtime-Weg",
        "",
        "### Weg A — Ideal: langer System-Prompt / lange Projekt-Anweisungen",
        "",
        "1. Neues Projekt / Custom AI / Assistant / Preset erstellen.",
        f"   Name: `{preset_name}`",
        "2. Inhalt von `system/SYSTEM_PROMPT_ONLY.md` vollständig in das Feld",
        "   für System-Prompt, Projekt-Anweisungen oder Instructions einfügen.",
        "3. Alle Dateien aus `knowledge/` in das projektweite Wissen / die",
        "   projektweiten Quellen hochladen.",
        "4. Nichts anderes hochladen: keine README, keine SETUP-ANLEITUNG,",
        "   keine Archivdateien.",
        f"5. Neuen Chat im Projekt starten und `{start_cmd}` schreiben.",
        "6. Alternativ einen persönlichen Save direkt in diesen neuen Chat",
        "   einfügen und `Spiel laden` oder `!laden` schreiben.",
        "",
        "### Weg B — Kleines Anweisungsfeld: Bootstrap + Masterprompt als Projektquelle",
        "",
        "Nutze diesen Weg, wenn das Anweisungsfeld zu klein für den vollständigen",
        "Masterprompt ist, die Plattform aber projektweite Quellen / Projektwissen",
        "mit Retrieval unterstützt.",
        "",
        "1. Inhalt von `system/PROJECT_BOOTSTRAP_INSTRUCTIONS.md` in die",
        "   Projekt-Anweisungen einfügen.",
        "2. Alle Dateien aus `knowledge/` in das projektweite Wissen / die",
        "   projektweiten Quellen hochladen.",
        "3. Zusätzlich `system/SYSTEM_PROMPT_ONLY.md` als projektweite Quelle hochladen.",
        "4. Wichtig: Diese Dateien müssen in den projektweiten Quellen / im",
        "   Projektwissen liegen, nicht nur als Dateianhang in einem einzelnen Chat.",
        f"5. Neuen Chat im Projekt starten und `{start_cmd}` schreiben.",
        "6. Alternativ einen persönlichen Save direkt in diesen neuen Chat",
        "   einfügen und `Spiel laden` oder `!laden` schreiben.",
        "",
        "Falls `PROJECT_BOOTSTRAP_INSTRUCTIONS.md` nicht vorhanden ist, nutze",
        "`meta/project_bootstrap_instructions.md` aus dem Repo.",
        "",
    ]
    if has_creator_bootstrap:
        lines += [
            "### Creator Studio – separates Projekt",
            "",
            "1. Neues separates Projekt / Custom AI / Assistant anlegen.",
            "2. Ausschließlich `CREATOR_BOOTSTRAP_INSTRUCTIONS.md` ins",
            "   Instructions-Feld einfügen.",
            f"3. Die {file_count} Wissensmodule plus `SYSTEM_PROMPT_ONLY.md` ins",
            "   Projektwissen hochladen.",
            "4. Benötigte Bild-/Video-/Sprachfähigkeiten nach Plattform aktivieren.",
            "5. Ausgewählte Saves, Transkripte und Referenzassets als Arbeitsmaterial laden.",
            "6. Konkreten Medienauftrag direkt beginnen; `Creator Board` nur für Ideen nutzen.",
            "",
            "**Spiel- und Creator-Bootstrap niemals kombinieren; das Creator Studio ist ein separates Projekt.**",
            "",
        ]
    lines += [
        "### Weg C — Kein dauerhaftes Anweisungsfeld",
        "",
        "Nutze diesen Weg nur, wenn deine Plattform kein persistentes",
        "System-/Projekt-Anweisungsfeld hat.",
        "",
        "1. Falls möglich, die Dateien aus `knowledge/` als projektweite",
        "   Quellen hochladen.",
        "2. Den vollständigen Inhalt von `system/SYSTEM_PROMPT_ONLY.md`",
        "   als erste Nachricht in jeden neuen Spielabschnitts-Chat einfügen.",
        "3. Danach Save oder Startbefehl senden. Dieser nachgeordnete Weg ist",
        "   ungeprüft und muss in jedem neuen Abschnitt wiederholt werden.",
        "",
        "## Was die Zielplattform können muss",
        "",
        "Die Zielplattform braucht mindestens:",
        "",
        "- persistente Projekt-Anweisungen oder einen verlässlichen Weg, den",
        "  Masterprompt pro Chat vorzuschalten,",
        "- projektweite Quellen / Knowledge Base mit Retrieval,",
        "- genug Dateispeicher für 19 Wissensmodule, bei Weg B für 20 Dateien",
        "  inklusive Masterprompt,",
        "- ein starkes Modell mit ausreichend Kontext und stabiler Regelbefolgung.",
        "",
        "Plattformen ohne projektweites Wissen/Quellen oder ohne Retrieval "
        f"sind für {project} ungeeignet.",
        "",
        "## Regelquellen und persönliche Saves",
        "",
        "Die Regelmodule bleiben dauerhaft im Projektwissen. `!speichern` /",
        "`!save` erzeugt im HQ pro Spielerfigur einen persönlichen JSON-Save im",
        "Chat; bewahre ihn extern auf. Für den nächsten Abschnitt fügst du genau",
        "diesen Save in einen neuen Spielchat ein und nutzt `!laden`, `Spiel laden`",
        "oder direktes Einfügen als Ladeauftrag. ZEITRISS verspricht keine",
        "automatische Dateiablage. Saves gehören nicht dauerhaft zwischen die",
        "Regelquellen.",
        "",
        "## Parameter (falls einstellbar)",
        "",
        f"- Temperature: {params.get('temperature', 0.8)}",
        f"- Max Tokens: {params.get('max_tokens', 64000)}",
        "",
        "> ⚠️ **Kalibriert wird ausschließlich gegen das Komplett-Setup in",
        "> OpenWebUI (Sonnet 4.6 + LiteLLM).** Alle anderen Plattformen laufen",
        "> im Do-it-yourself-Modus: technisch möglich, aber ohne Regel-QA und",
        "> ohne Gewähr bei Regel-Glitches.",
    ]

    # Save management section — use project-specific text if provided
    save_info = cfg.get("save_info")
    if save_info and isinstance(save_info, list):
        lines.append("")
        lines.extend(save_info)
    else:
        # Default: generic save management (override via cfg["save_info"])
        lines += [
        "",
        "## Spielstände verwalten",
        "",
        "Beim Speichern (`!save` oder `!speichern` im HQ) erzeugt die KI je",
        "Spielerfigur einen vollständigen persönlichen v7-JSON-Block. Bewahre",
        "diese Saves extern auf und füge sie beim Laden direkt in den Chat ein;",
        "Save-Dateien gehören nicht ins Projektwissen und werden nicht automatisch abgelegt.",
        "`!laden`, `Spiel laden` und JSON-First nutzen denselben Load-Pfad.",
        "Der erste gültige Save eines neuen Chats wählt seine Kampagne; weitere",
        "Figuren sind Gäste und behalten ihre pausierenden eigenen Kampagnen.",
        "Identische Saves nicht mehrfach einfügen; Konflikte derselben Figur klären.",
        ]

    lines += [
        "",
        "## Erwartungsmanagement",
        "",
        f"Das Referenz-Erlebnis ist aktuell `{default_model}`.",
        "Andere Modelle und Plattformen können bei Regeltreue und Tiefe abweichen.",
        "",
        "---",
        f"Erstellt am {stamp} mit setup.py",
    ]

    content = "\n".join(lines) + "\n"

    (dest / "SETUP-ANLEITUNG.md").write_text(content, encoding="utf-8")


def _dir_size_human(path: Path) -> str:
    total = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    if total < 1024:
        return f"{total} B"
    if total < 1024 * 1024:
        return f"{total / 1024:.1f} KB"
    return f"{total / (1024 * 1024):.1f} MB"


# ── Setup mode (OpenWebUI) ─────────────────────────────────────────

DEFAULT_EMBED_ENGINE = ""  # OWUI built-in SentenceTransformers/MiniLM = leerer Engine-String (get_ef feuert nur bei engine=="")
DEFAULT_EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def _ensure_embedding_engine(
    client: "APIClient",
    wanted: Optional[str],
    ollama_url: Optional[str],
    ollama_model: Optional[str],
) -> None:
    """Pre-flight: make sure a supported embedding engine is configured.

    Behaviour:
      - wanted == 'default' -> explicitly set sentence-transformers / MiniLM.
      - wanted == 'ollama'  -> set engine=ollama with model/url from args.
      - wanted is None      -> inspect current config, warn on mismatch,
                               never touch it.

    After any PATCH we read the config back and verify the change really landed
    (OpenWebUI silently keeps the old value in some error branches).
    Never raises: problems are reported but don't abort the whole setup.
    """
    current = client.get_embedding_config()
    engine = (current.get("RAG_EMBEDDING_ENGINE") or "").strip().lower()
    model = current.get("RAG_EMBEDDING_MODEL") or ""

    def _pretty(e: str, m: str) -> str:
        if not e:
            return "default (OpenWebUI built-in, z.B. MiniLM)"
        return f"{e} / {m or '?'}"

    print_info(f"Embedding-Engine aktuell: {_pretty(engine, model)}")

    def _apply_and_verify(label: str, payload: dict, expect_engine: str, expect_model: str) -> None:
        print_info(f"Setze Embedding-Engine auf {label}...")
        ok = client.patch_embedding_config(payload)
        if not ok:
            print_warn(f"Konnte Embedding-Engine nicht aktualisieren — weiter mit bestehender Config.")
            return
        # Read-after-write verify
        after = client.get_embedding_config()
        got_engine = (after.get("RAG_EMBEDDING_ENGINE") or "").strip().lower()
        got_model = (after.get("RAG_EMBEDDING_MODEL") or "").strip()
        if got_engine == expect_engine and (not expect_model or got_model == expect_model):
            print_ok(f"Embedding-Engine auf {label} gesetzt und verifiziert.")
        else:
            print_warn(
                f"Engine-Update nicht wirksam: wollte {expect_engine}/{expect_model or '?'}, "
                f"OpenWebUI meldet {got_engine or '(leer)'}/{got_model or '(leer)'}.\n"
                f"     Prüfe OpenWebUI Admin → Dokumente → Embedding Model."
            )

    if wanted == "default":
        if engine == DEFAULT_EMBED_ENGINE and model == DEFAULT_EMBED_MODEL:
            print_ok("Embedding-Engine bereits auf Default — nichts zu tun.")
            return
        _apply_and_verify(
            "Default (MiniLM)",
            {
                "RAG_EMBEDDING_ENGINE": DEFAULT_EMBED_ENGINE,
                "RAG_EMBEDDING_MODEL": DEFAULT_EMBED_MODEL,
            },
            DEFAULT_EMBED_ENGINE,
            DEFAULT_EMBED_MODEL,
        )
        return

    if wanted == "ollama":
        target_model = ollama_model or "nomic-embed-text"
        target_url = ollama_url or "http://host.docker.internal:11434"
        if engine == "ollama" and model == target_model:
            print_ok(f"Embedding-Engine bereits Ollama/{target_model} — nichts zu tun.")
            return
        _apply_and_verify(
            f"Ollama ({target_model} via {target_url})",
            {
                "RAG_EMBEDDING_ENGINE": "ollama",
                "RAG_EMBEDDING_MODEL": target_model,
                "ollama_config": {"url": target_url, "key": ""},
            },
            "ollama",
            target_model,
        )
        return

    # wanted is None — only warn if something looks fishy, never touch it
    if engine and engine not in ("ollama", "openai", "sentence-transformers"):
        print_warn(
            f"Unbekannte Embedding-Engine '{engine}'. Das Retrieval könnte fehlschlagen.\n"
            f"     Tipp: python setup.py --embedding default   (zurück auf OpenWebUI-Default)"
        )


def _run_verify_retrieval(
    client: "APIClient",
    kb_id: str,
    verify_cfg: dict,
) -> bool:
    """Run a canary retrieval against the freshly built KB.

    Queries the vector store directly (not the chat endpoint — that doesn't RAG).
    Returns True if retrieval is functional, False otherwise.
    Never raises; prints clear diagnostics.
    """
    query = verify_cfg.get("query") or verify_cfg.get("prompt")
    expect_any = verify_cfg.get("expect_any") or []
    expect_sources_min = max(1, int(verify_cfg.get("expect_sources_min") or 1))
    top_k = int(verify_cfg.get("top_k") or 5)

    if not query:
        print_info("Kein Verify-Query in setup.json — überspringe Retrieval-Check.")
        return True

    print_info(f"Retrieval-Check: query='{query[:60]}...' gegen KB {kb_id}")
    result = client.query_kb(kb_id, query, k=top_k)

    if not result["ok"]:
        extra = ""
        if result.get("response_keys"):
            extra = f" [top-level-keys: {', '.join(result['response_keys'])}]"
        print_error(
            f"Retrieval-Check fehlgeschlagen (HTTP {result['code']}, hits={result['hits']}){extra}."
        )
        return False

    hits = result["hits"]
    joined = " \n".join(result["snippets"])
    hit_phrases = [p for p in expect_any if p in joined]

    # Compact snippet preview
    if result["snippets"]:
        preview = result["snippets"][0].strip().replace("\n", " ")[:140]
        print_info(f"Top-Treffer: {preview!r}")
    if result["distances"]:
        print_info(
            f"Hits: {hits}, Top-Distanzen: "
            + ", ".join(f"{d:.3f}" for d in result["distances"][:3])
        )
    if expect_any:
        print_info(f"Erwartete Phrasen gefunden: {hit_phrases or '—'}")

    ok_hits = hits >= expect_sources_min
    ok_phrase = bool(hit_phrases) if expect_any else True

    if ok_hits and ok_phrase:
        print_ok("KB-Retrieval funktioniert — Chunks gefunden und Regel-Phrase matched.")
        return True

    if not ok_hits:
        print_error(
            f"KB-Retrieval failed: nur {hits} Treffer zurückgegeben "
            f"(mindestens {expect_sources_min} erwartet). "
            "Meist: Embedding-Engine passt nicht zu den Vektoren."
        )
    if expect_any and not ok_phrase:
        # Weniger alarmistisch: Treffer existieren, nur die konkrete Canary-
        # Phrase rankt nicht in Top-K. Das ist meistens Query-Tuning, nicht
        # kaputte KB. Klärt den 'ist das ein Bug?'-Moment für First-Time-User.
        print_warn(
            f"KB-Retrieval funktioniert ({hits} Treffer gefunden), aber die "
            f"erwartete Regel-Phrase aus setup.json ('verify.expect_any') rankt "
            f"nicht in den Top {top_k}. Das ist häufig ein Query-Tuning-Problem, "
            f"**nicht** zwingend ein kaputtes Setup."
        )
        print_info(
            "Schnelltest: Öffne einen Chat im Preset und stell eine konkrete "
            "Regel-Frage. Wenn die SL korrekt antwortet, ist alles OK. "
            "Fehlen Citations oder sind die Regeln falsch, greift Troubleshooting:"
        )
    elif not ok_hits:
        print_info("Troubleshooting:")

    print_info(
        "     • Live-Chat im Preset testen (Regel-Frage stellen)\n"
        "     • Embedding-Engine prüfen (Admin → Dokumente → Embedding Model)\n"
        "     • python setup.py --reset-embeddings     (Vektor-DB dieser KB neu bauen)\n"
        "     • python setup.py --embedding default    (zurück auf OpenWebUI-Default)"
    )
    return False


def _run_coverage_check(
    client: "APIClient",
    kb_id: str,
    expected_files: list[str],
    repo: Optional[Path] = None,
    manifest: Optional[dict] = None,
) -> tuple[Optional[list[str]], bool]:
    """Prüft deterministisch, dass JEDE erwartete Wissensdatei wirklich in der
    KB liegt — nicht über das (verrauschte) Vektor-Ranking, sondern über die
    harte File-Zuordnung.

    Das ist die Antwort auf den GAU „Setup meldet top, obwohl der Datensatz
    unvollständig ist“. Der bestehende Retrieval-Check (eine Query, eine
    Phrase) kann grün melden, während einzelne Module fehlen.

    WARUM nicht über Retrieval-Sonden: OpenWebUI cappt die Treffer pro Query
    (RAG_TOP_K, oft 8), und auf CPU-Embedding (nomic) verdrängen „laute“
    Dateien leise aus den Top-Treffern. Empirisch decken selbst 19 gezielte
    Sonden nicht zuverlässig alle Dateien ab → ständige Fehlalarme bei
    gesundem Setup. Deshalb prüfen wir die WAHRHEIT: OpenWebUI legt pro
    KB-Datei ein File-Entity mit `meta.collection_name == kb_id` an
    (`GET /api/v1/files/`). Diese Zuordnung ist exakt, kein Ranking.

    U3 (UPDATE_UX_REVIEW.md R3): Rückgabe JETZT `None` (bestätigt vollständig)
    oder eine NICHT-leere Liste der betroffenen Dateinamen -- vorher ein
    reines `bool`, das einen echten Fehlteil-Befund nicht an den Caller
    weitergeben konnte (der musste `kb_failed`/die Summary separat aus
    `link_failures` füllen, ohne von EINEM Coverage-Fehlteil zu wissen).
    Bricht nie hart ab — der Caller entscheidet über sys.exit.

    U3-Restnachzug (UPDATE_UX_REVIEW.md U3, 02_RESTAUFTRAG.md §U3): die
    Liste allein unterscheidet "nachweislich fehlend" nicht von "aktuell
    nicht prüfbar" (z.B. `list_files()` leer/unauswertbar) -- Full-Setup
    machte daraus pauschal "Wissensdateien fehlen". Rückgabe jetzt EIN
    kleiner Zusatzstatus mehr: `(betroffene_namen_oder_None, unbestimmt)`.
    `unbestimmt=True` heißt: KEIN nachgewiesener Fehlbestand, nur eine
    nicht abschließend mögliche Prüfung (kein erfundener "fehlt wirklich"-
    Befund). `unbestimmt=False` bei einer nicht-leeren Namensliste heißt:
    nachweislich fehlend (Content-Beleg lag vor, der Name war trotzdem
    nicht gebunden). Der Nicht-Erfolg bei `unbestimmt=True` bleibt (ein
    Nicht-Erfolg für eine nicht abschließend prüfbare Installation ist
    nicht an sich falsch) -- nur die WORTWAHL/Hilfe beim Caller darf
    keinen Fehlbestand erfinden.
    """
    expected = {Path(f).name for f in expected_files}
    if not expected:
        print_info("Coverage-Check: keine erwarteten Dateien — übersprungen.")
        return None, False

    print_info(
        f"Coverage-Check: alle {len(expected)} Wissensdateien wirklich in der KB? "
        f"(KB {kb_id})"
    )

    files = client.list_files()
    if not files:
        # U3 (UPDATE_UX_REVIEW.md R3, 02_RESTAUFTRAG.md §U3): eine unbestimmte
        # Prüfung darf weder eine frische Bestätigung noch Gesamtgrün
        # erzeugen -- VORHER wurde das hier stillschweigend als Erfolg (True)
        # gewertet, obwohl /api/v1/files/ keine auswertbare Antwort lieferte.
        # Kein erfundener "Datei fehlt wirklich"-Befund (deshalb eigener Text,
        # NICHT die "Coverage-Check FEHLGESCHLAGEN"-Meldung unten), aber auch
        # kein stilles "alles aktuell" ohne Beleg -- der Caller bricht den
        # Lauf ab, Manifest/Bisherstand bleiben unangetastet.
        print_warn(
            "Coverage-Check unbestimmt: /api/v1/files/ lieferte keine auswertbare "
            "Liste — NICHT als bestätigt gewertet (kein stilles Gesamtgrün ohne Beleg). "
            "Menü [4] im Launcher (oder `python setup.py --sync`) erneut ausführen, "
            "wenn OpenWebUI wieder zuverlässig antwortet."
        )
        # Keine Datei nachweisbar -- ALLE erwarteten Dateien bleiben
        # unbestätigt (ehrlich: wir haben für KEINE von ihnen einen Beleg,
        # nicht nur für einen Teil). U3-Restnachzug: das ist "unbestimmt",
        # KEIN nachgewiesener Fehlbestand.
        return sorted(expected), True

    def _collect_in_kb(file_list: list) -> set[str]:
        acc: set[str] = set()
        for f in file_list:
            meta = f.get("meta") or {}
            if meta.get("collection_name") == kb_id:
                nm = meta.get("name") or f.get("filename")
                if nm:
                    acc.add(str(nm).replace("\\", "/").split("/")[-1])
        return acc

    in_kb = _collect_in_kb(files)
    missing = sorted(expected - in_kb)
    print_info(f"Abgedeckt: {len(expected & in_kb)}/{len(expected)} Dateien in der KB")

    if missing:
        # Self-Healing: Die häufigste Ursache für Coverage-rot bei VORHANDENEM
        # Content ist eine VERWAISTE Verknüpfung — die Datei wurde hochgeladen
        # (File-Entity existiert, Content stimmt), aber `meta.collection_name`
        # zeigt auf die eigene File-ID statt die KB. Das passiert, wenn OpenWebUI
        # auf `file/add` HTTP 200 meldet, den Link aber nicht persistiert
        # (beobachtet 2026-06-21 nach Re-Upload einer geänderten Datei). In dem
        # Fall heilt `--sync` NICHT, weil der MD5-Match die Datei überspringt
        # → der Nutzer säße in einer Endlos-rot-Schleife ohne Ausweg außer Reset.
        # Darum hängen wir die fehlenden, aber bereits vorhandenen File-Entities
        # hier direkt (erneut) in die KB ein und prüfen danach neu.
        missing_set = set(missing)
        # Pro Basename das FRISCHESTE Entity wählen (created_at/updated_at),
        # statt blind auf die list_files()-Iterationsreihenfolge zu vertrauen
        # — OpenWebUI sortiert nicht vertraglich nach Erstelldatum.
        cand: dict[str, tuple[float, str]] = {}
        for f in files:
            nm = (f.get("meta") or {}).get("name") or f.get("filename")
            fid = f.get("id")
            if not nm or not fid:
                continue
            base = str(nm).replace("\\", "/").split("/")[-1]
            if base not in missing_set:
                continue
            ts = f.get("updated_at") or f.get("created_at") or 0
            try:
                ts = float(ts)
            except (TypeError, ValueError):
                ts = 0.0
            if base not in cand or ts >= cand[base][0]:
                cand[base] = (ts, fid)
        repairable = {base: fid for base, (_ts, fid) in cand.items()}

        if repairable:
            print_warn(
                f"Coverage-rot, aber {len(repairable)} fehlende Datei(en) "
                f"existieren bereits als File-Entity — versuche Re-Link in die KB "
                f"(verwaiste Verknüpfung heilen)..."
            )
            healed: dict[str, str] = {}
            for base, fid in repairable.items():
                # UPD-1: Readiness VOR dem Link-Versuch statt blindem "1s
                # warten, einmal retry".
                readiness = wait_for_file_ready(client, fid)
                ok = readiness.ready and client.add_file_to_knowledge(kb_id, fid)
                if ok:
                    print_ok(f"     ↺ re-linked: {base}")
                    healed[base] = fid
                elif not readiness.ready:
                    print_warn(
                        f"     ✗ Re-Link übersprungen ({base}): Inhalt nicht "
                        f"rechtzeitig verarbeitungsbereit ({readiness.status})."
                    )
                else:
                    print_warn(f"     ✗ Re-Link fehlgeschlagen: {base}")
            # Manifest mitziehen: der Re-Link kann eine andere (frischere)
            # File-ID verknüpft haben als die im Manifest vermerkte (z.B. wenn
            # ein alter Eintrag auf ein gelöschtes Entity zeigte). Ohne dieses
            # Update bliebe eine stille ID-Drift, die den nächsten --sync-Lauf
            # eine tote ID entlinken ließe. Nur die md5 erhalten, falls vorhanden.
            if healed and repo is not None and manifest is not None:
                kbm = manifest.setdefault("kb_files", {})
                for base, fid in healed.items():
                    entry = kbm.get(base) or {}
                    entry["file_id"] = fid
                    kbm[base] = entry
                _save_sync_manifest(repo, manifest)
            # Neu einlesen und Coverage erneut bestimmen.
            files = client.list_files()
            in_kb = _collect_in_kb(files)
            missing = sorted(expected - in_kb)
            print_info(
                f"Abgedeckt nach Re-Link: {len(expected & in_kb)}/{len(expected)} "
                f"Dateien in der KB"
            )

    if missing:
        print_error(
            f"Coverage-Check FEHLGESCHLAGEN: {len(missing)} Wissensdatei(en) "
            f"fehlen in der KB:"
        )
        for m in missing:
            print_error(f"     ✗ {m}")
        print_info(
            "     Diese Module sind NICHT in der KB — die KI-SL würde mit "
            "Lücken spielen (anderes, kaputtes Spiel).\n"
            "     Der automatische Re-Link hat nicht gegriffen — die Datei fehlt "
            "also wirklich (nicht nur verwaist).\n"
            "     Reparatur (holt nur die fehlenden Dateien nach):\n"
            "       Menü [4] im Launcher (oder `python setup.py --sync`)"
        )
        # U3-Restnachzug: Content-Beleg lag vor (`files` war auswertbar),
        # der Name war trotzdem nicht gebunden -- nachweislich fehlend,
        # KEIN "unbestimmt".
        return list(missing), False

    print_ok(
        f"Coverage-Check grün — alle {len(expected)} Wissensdateien sind "
        "nachweisbar in der KB."
    )
    return None, False


def _file_md5(path: Path) -> str:
    """Compute MD5 hash of a file's bytes (used for sync-manifest comparison)."""
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_sha256(path: Path) -> str:
    """Compute SHA-256 of a file's bytes.

    WP-N7-A1: OpenWebUIs File-Entity exponiert `meta.file_hash` (bei fertig
    verarbeiteten Dateien auch als Top-Level `hash`), das der Server bei
    Upload OHNE client-mitgeschicktes `file_hash` aus dem Rohinhalt als
    SHA-256 berechnet (files.py:394, live v0.11.3 verifiziert). Dieser Hash
    ist die belastbare, pro-Datei/pro-ID gebundene Inhaltsquelle, um GENAU die
    eigene `existing_fid` zu bestätigen -- der collectionweite Duplicate-
    Status (retrieval.py:1666-1685) tut das NICHT. Lokal gleich berechnet
    erlaubt er den direkten Identitätsabgleich ohne neuen Remote-Content-Read.

    GRENZE (N7-A2-Nachtrag, Vera A1.1b): `meta.file_hash` ist NICHT
    unbedingt serververifiziert -- schickt ein Client beim Upload ein eigenes
    `file_hash`-Metadatenfeld, übernimmt der Server es ungeprüft
    (`file_metadata.get('file_hash') or sha256(...)`). Für DIESE KB ist der
    Abgleich dennoch belastbar, WEIL `do_upload_file`/`upload_file` (setup.py)
    NIE ein `metadata`/`file_hash`-Feld senden -- jede von uns selbst
    hochgeladene Datei trägt also den echten Server-SHA-256. Nur eine per
    Web-UI manuell in dieselbe KB nachgeholfene Datei könnte einen client-
    asserted Hash tragen; das bricht das zweckgebundene Nutzungsmodell dieser
    KB und ist kein Regressionsrisiko ggü. dem Vorzustand."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _text_md5(text: str) -> str:
    """Compute MD5 hash of a string (used for Masterprompt comparison)."""
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _load_sync_manifest(repo: Path) -> dict:
    """Load the local sync manifest if present. Returns empty dict otherwise.

    The manifest tracks {filename: {md5, file_id}} and
    {'masterprompt_md5': ...} so --sync can do incremental updates without
    rebuilding the whole KB. It's per-install (git-ignored).
    """
    manifest_path = repo / ".openwebui-sync.json"
    if not manifest_path.exists():
        return {}
    try:
        with open(manifest_path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (json.JSONDecodeError, OSError) as exc:
        print_warn(f"Sync-Manifest beschädigt, ignoriert: {exc}")
    return {}


def _save_sync_manifest(repo: Path, manifest: dict) -> None:
    """Persist the sync manifest. Best-effort; warn on failure but never fatal."""
    manifest_path = repo / ".openwebui-sync.json"
    try:
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, sort_keys=True)
    except OSError as exc:
        print_warn(f"Sync-Manifest konnte nicht geschrieben werden: {exc}")


def _print_sync_machine_summary(
    kb_files: list[Path], files_manifest: dict, *,
    kb_failed: Optional[list[str]] = None, preset_ok: bool = True,
    coverage_undetermined: bool = False,
) -> None:
    """UPD-2: EINE maschinenlesbare Abschlusszeile je `--sync`-Lauf, die
    `launcher_update.run_sync_subprocess` aus dem gepufferten Prozess-
    Output parst (s. dortige Doku) -- keine neue Jobengine, nur ein
    strukturiertes Zusatzfeld auf dem bereits bestehenden stdout-Kanal.

    `kb_total` stammt aus den TATSÄCHLICH konfigurierten Wissensdateien
    (`discover_knowledge_files`), NICHT aus einer fest verdrahteten Zahl.
    Eine Datei gilt als `kb_failed`, wenn der Caller sie EXPLIZIT in
    diesem Lauf als fehlgeschlagen meldet (`kb_failed`-Parameter, z.B.
    `link_failures`) ODER wenn ihr Name im Manifest komplett fehlt --
    NICHT allein danach, ob irgendein (ggf. veralteter) Manifest-Eintrag
    aus einem FRÜHEREN Lauf noch dasteht. Ein in DIESEM Lauf erneut
    gescheiterter, aber weiterhin stehender Alteintrag (UPD-2: „Manifest
    erst nach Erfolg" je Dateischritt, kein Rollback) darf NICHT als
    frisch bestätigt gezählt werden.

    U3 (UPDATE_UX_REVIEW.md R3): ein Name in `kb_failed`, der NICHT mehr zu
    `expected` gehört (z.B. ein aus dem Soll gestrichener Name, dessen
    Entfernen/Unlink fehlschlug), fiel bisher durch `& expected` komplett aus
    der gemeldeten Liste -- ein stiller Aufräumrest, den weder Launcher noch
    Diagnose je sahen. `kb_total`/`kb_confirmed` bleiben bewusst NUR am
    aktuellen Soll-Umfang (`expected`) gemessen (unverändert); der Aufräum-
    rest erscheint zusätzlich, aber unabhängig, in `kb_failed`.

    U3-Restnachzug (UPDATE_UX_REVIEW.md U3, 02_RESTAUFTRAG.md §U3):
    `coverage_undetermined` reicht den von `_run_coverage_check` bereits
    gelieferten Zusatzstatus (nicht nachgewiesen fehlend, sondern aktuell
    nicht abschließend prüfbar) bis in diese Zeile weiter -- Parser/State/
    Anzeige lesen ihn jetzt mit, statt dass beide `run_sync`-Caller ihn
    verwerfen. Ändert `kb_total`/`kb_confirmed`/`kb_failed` NICHT -- nur ein
    zusätzliches, rein lesendes Unterscheidungsfeld."""
    expected = {fp.name for fp in kb_files}
    all_failed = set(kb_failed or [])
    explicit_failed_in_scope = all_failed & expected
    cleanup_rest = all_failed - expected
    missing_from_manifest = expected - set(files_manifest.keys())
    failed_in_scope = sorted(explicit_failed_in_scope | missing_from_manifest)
    confirmed_count = len(expected) - len(failed_in_scope)
    failed_display = sorted(set(failed_in_scope) | cleanup_rest)
    print(
        "SYNC_RESULT "
        f"preset_ok={1 if preset_ok else 0} "
        f"kb_total={len(expected)} "
        f"kb_confirmed={confirmed_count} "
        f"kb_failed={','.join(failed_display)} "
        f"coverage_undetermined={1 if coverage_undetermined else 0}",
        flush=True,
    )


def _mask_secret(s: str, keep_prefix: int = 8, keep_suffix: int = 4) -> str:
    """`sk-litellm-abcd…wxyz` Fingerprint statt Klartext.

    Für stdout/Logging: User erkennt den Key wieder (Prefix + 4er-Suffix
    matchen den `.env`-Eintrag und die OpenWebUI-Connection), aber niemand
    kann ihn aus einem Terminal-Screenshot oder Session-Transcript abgreifen.
    Klartext bleibt nur in `scripts/litellm/.env` (chmod 600).
    """
    if not s or len(s) <= keep_prefix + keep_suffix + 3:
        return "sk-…"
    return f"{s[:keep_prefix]}…{s[-keep_suffix:]}"


def _read_env_file_with_conflicts(path: Path) -> tuple[dict, frozenset]:
    """N4-02: EIN gemeinsamer Parservertrag fuer `_read_env_file`,
    `_auto_load_owui_env` UND `launcher.py:_parse_env_file` --
    `local_model_profile.parse_env_text` (optionales `export `-Praefix,
    genau EIN umschliessendes Quote-Paar, Kommentare/leere Zeilen, keine
    Shellauswertung). Liefert zusaetzlich `conflicting_keys` (Keys mit
    MEHREREN unterschiedlichen Werten in derselben Datei) -- nur dieser
    Helfer hier kennt den Rohtext; `_read_env_file` selbst bleibt fuer alle
    bestehenden Aufrufer (die kein Konfliktsignal erwarten) ein reines
    flaches dict. Fail-soft: ohne `local_model_profile` (s. Importkommentar
    oben) faellt dieser Helfer auf eine inline-aequivalente Parse-Schleife
    zurueck, statt hart zu crashen."""
    if not path.is_file():
        return {}, frozenset()
    text = path.read_text(encoding="utf-8")
    if local_model_profile is not None:
        return local_model_profile.parse_env_text(text)
    out: dict = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        if "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out, frozenset()


def _read_env_file(path: Path) -> dict:
    """Liest eine KEY=VALUE-.env-Datei flach in ein dict.

    A3-Fix (02_NACHARBEIT.md Gruppe A.3, "alle beteiligten Leser verstehen
    denselben dokumentierten KEY=VALUE-/export-/Quote-Vertrag"): VORHER
    erkannte dieser Leser WEDER ein `export `-Praefix NOCH umschliessende
    Quotes, obwohl der Writer (`_update_env_file_preserving`), `_auto_load_
    owui_env()` UND `launcher.py:_parse_env_file` beide Formen bereits
    akzeptieren/erzeugen -- eine in der Datei mit `export `-Praefix
    gespeicherte (z.B. manuell editierte) `ZEITRISS_MODEL_PROVIDER=local`-
    Zeile wurde von `resolve_model_provider()` (liest ueber GENAU diese
    Funktion) als fehlender Schluessel ('legacy') fehlgedeutet, statt die
    bereits getroffene lokale Wahl zu erkennen.

    N4-02: delegiert jetzt an `_read_env_file_with_conflicts`/
    `local_model_profile.parse_env_text` -- EIN gemeinsamer Parservertrag
    fuer alle drei Leser, statt drei unabhaengig gepflegter Schleifen.
    Fehlende Datei -> leeres dict. Diese Funktion selbst verwirft das
    Konfliktsignal (die meisten Aufrufer hier wollen nur ein flaches dict);
    `resolve_model_provider` nutzt stattdessen direkt
    `_read_env_file_with_conflicts`, um widerspruechliche Duplikate bei
    `ZEITRISS_MODEL_PROVIDER`/`ZEITRISS_LOCAL_*` sichtbar zu halten."""
    out, _conflicts = _read_env_file_with_conflicts(path)
    return out


def _pending_marker_path(path: Path) -> Path:
    """N4-03: fester, geheimnisfreier Nebenartefaktname `<profile_env_path>.
    local-pending` (SCOPE.json `runtime_side_artifact_permission`) -- EIN
    Name pro Zieldatei, kein Secret/Fingerprint/Konfigurationsinhalt."""
    return path.with_name(f"{path.name}.local-pending")


def _is_publish_pending(path: Path) -> bool:
    """N4-03: True, wenn der Pending-Marker vorhanden ODER seine Abwesenheit
    NICHT zuverlaessig pruefbar ist (jeder `OSError` ausser "existiert
    nicht" gilt als unprüfbar -> fail-closed). Aufrufer wie
    `resolve_model_provider` MUESSEN bei `True` sichtbar halten (kein
    legacy-/Cloudfallback, keine Aktivierung) -- 'irgendein gueltiges
    Profil auf der Platte' reicht waehrend einer laufenden/unklaren
    Transaktion nicht."""
    marker = _pending_marker_path(path)
    try:
        marker.stat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _update_env_file_preserving(
    path: Path,
    updates: dict,
    *,
    remove: set = frozenset(),
) -> bool:
    """Aktualisiert/ergänzt Felder in einer KEY=VALUE-.env-Datei, ohne den
    Rest der Datei zu verwerfen.

    PF1.2/PF1.3-Fix: vorher baute `launcher.py:action_rekeys` `~/.openwebui_env`
    aus nur URL/OWUI/OR-Key neu, `run_install_litellm` die LiteLLM-`.env`
    aus genau 4 Feldern neu — jeweils gingen alle anderen Zeilen (Kommentare,
    fremde/unbekannte Felder) verloren. Dieser EINE Helfer (3 Aufrufer:
    `launcher.py:action_install`, `action_rekeys`, `setup.py:run_install_litellm`)
    ersetzt beide Rewrites durch ein feldweises Update.

    Erhält Zeilenreihenfolge + Kommentare + unbekannte Felder. Bekannte Keys
    werden in-place aktualisiert (inkl. `export `-Präfix, falls vorhanden),
    neue Keys ans Ende angehängt, Keys in `remove` gestrichen. chmod 600
    nach dem Schreiben -- WP-N2-1e: ein chmod-Fehlschlag wird NICHT mehr
    stumm als Erfolg behandelt (die Rückgabe muss widerspiegeln, ob die
    Datei tatsächlich geschützt persistiert wurde), nur auf Windows-NTFS
    ist chmod grundsätzlich wirkungslos (dort bleibt es bewusst stumm/True,
    weil es dort nie funktioniert und kein Nutzer-Alarm wäre).

    KEIN neuer Secret-Store — reines Datei-Update derselben bestehenden
    `.env`/`~/.openwebui_env`-Dateien. Gibt True nur zurück, wenn Schreiben
    UND Rechte-Setzen gelungen sind; False bei einem Schreibfehler ODER
    einem chmod-Fehlschlag (inkl. `print_warn` mit der Ursache — kein
    stiller Fallback, aber auch kein harter Crash für einen Hilfsschritt
    wie Key-Persistierung). WP-N2-1e: eine EXISTIERENDE, aber nicht lesbare
    Datei wird NIE neu gebaut (das würde fremde Felder unwiderruflich
    verwerfen) -- stattdessen bytegleich unangetastet gelassen und `False`
    zurückgegeben, damit der Aufrufer das nicht als "persistiert" missdeutet.

    N4-03 (geschuetzte Profiltransaktion, SCOPE.json `runtime_side_artifact_
    permission`): VOR der eigentlichen Veroeffentlichung wird ein fester,
    geheimnisfreier Pending-Marker (`_pending_marker_path(path)`) angelegt
    -- solange er steht (oder seine Abwesenheit nicht zuverlaessig pruefbar
    ist), MUSS `resolve_model_provider` sichtbar halten (kein legacy-/
    Cloudfallback). Nach dem atomaren `os.replace` folgt GENAU EIN
    verpflichtender Readback (`_read_env_file`, das selbst NICHT gegen den
    Marker gated ist -- nur `resolve_model_provider` prueft ihn) INNERHALB
    derselben Transaktion: stimmen die tatsaechlich persistierten Werte
    NICHT exakt mit `updates`/`remove` ueberein (IO-Fehler beim Readback
    zaehlt genauso), bleibt der Marker stehen -- 'irgendein gueltiges
    Profil' genuegt NICHT, es muss die GEWAEHLTE Auswahl sein. Erst nach
    bestaetigtem Readback wird der Marker entfernt und `True` zurueckgegeben;
    schlaegt die Markerentfernung selbst fehl, bleibt der Zustand trotz
    erfolgreicher Veroeffentlichung sicherheitshalber HOLD (der Primaererfolg
    wird dadurch NICHT verdeckt/behauptet). Jeder Fehlerpfad VOR der
    Veroeffentlichung laesst entweder die alten Bytes bytegleich stehen ODER
    den Marker aktiv (beides sind gueltige HOLD-Zustaende) -- ein spaeterer
    ausdruecklich neuer vollstaendiger Aufruf dieser Funktion darf die
    Transaktion jederzeit neu verifizieren und erfolgreich abschliessen
    (kein Startup-Code loescht den Marker blind, das ist hier bewusst NICHT
    implementiert). Kein garantierter Rollback bei beliebigen gleichzeitigen
    Mehrfachfehlern/Stromausfall/konkurrierenden Writern -- nur die hier
    benannten einzelnen Fehlerpunkte."""
    existing_lines: list[str] = []
    if path.is_file():
        try:
            existing_lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            print_warn(
                f"{path} existiert, ist aber nicht lesbar ({exc.__class__.__name__}) — "
                "unangetastet gelassen, NICHT neu gebaut (fremde Felder blieben sonst verloren)."
            )
            return False

    seen: set = set()
    out_lines: list[str] = []
    for line in existing_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            out_lines.append(line)
            continue
        raw = stripped
        prefix = ""
        if raw.startswith("export "):
            prefix = "export "
            raw = raw[len("export "):]
        if "=" not in raw:
            out_lines.append(line)
            continue
        key = raw.split("=", 1)[0].strip()
        if key in remove:
            seen.add(key)
            continue
        if key in updates:
            out_lines.append(f"{prefix}{key}={updates[key]}")
            seen.add(key)
            continue
        out_lines.append(line)

    for key, value in updates.items():
        if key not in seen:
            out_lines.append(f"{key}={value}")

    content = "\n".join(out_lines) + "\n"
    # A2/O1-C-Fix (02_NACHARBEIT.md Gruppe A, "kein write-then-chmod mit
    # trotzdem aktivem provider=local"): VORHER schrieb dieser Helfer den
    # neuen Inhalt DIREKT auf `path` (die bereits aktiv gelesene Datei) und
    # setzte die Rechte ERST danach -- ein chmod-Fehlschlag liess die neuen
    # Werte (z.B. ZEITRISS_MODEL_PROVIDER=local + Token) bereits LIVE/aktiv
    # auf Platte stehen, nur ungeschuetzt, obwohl die Funktion ehrlich
    # `False` zurueckgab. JETZT: Temp-Datei im selben Verzeichnis, 0600
    # VOR der Veroeffentlichung gesetzt, Veroeffentlichung per `os.replace`
    # (atomarer Rename) ERST, wenn Schreiben UND chmod auf der Temp-Datei
    # beide gelungen sind. Schlaegt irgendein Schritt fehl, bleibt `path`
    # BYTEGLEICH beim alten Stand (die Transaktion wird VOR dem Rename
    # abgebrochen, die Temp-Datei bestmoeglich aufgeraeumt) -- es gibt kein
    # Fenster, in dem ein unvollstaendiger/ungeschuetzter Neuzustand aktiv
    # gelesen werden koennte.
    # N4-03: Pending-Marker VOR der Veroeffentlichung anlegen (geheimnisfrei,
    # leere Datei -- `touch()` ist idempotent, ein bereits bestehender
    # Marker aus einem fruehereren fehlgeschlagenen Versuch blockiert einen
    # ausdruecklich neuen vollstaendigen Speicherversuch NICHT). Ab hier
    # bleibt der Marker im Fehlerfall einfach stehen (HOLD) -- kein
    # zusaetzliches Aufraeumen VOR der Veroeffentlichung noetig/verlangt.
    pending_marker = _pending_marker_path(path)
    try:
        pending_marker.touch()
    except OSError as exc:
        print_warn(
            f"{path}: Pending-Marker konnte nicht angelegt werden "
            f"({exc.__class__.__name__}) — NICHT veroeffentlicht, alte Datei bytegleich "
            "unangetastet."
        )
        return False
    tmp_path = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    # R2-Fix (01 §"Materielle Restfehler", 02 Block A): VORHER entstand die
    # Temp-Datei ueber `Path.write_text` (ein `open()` mit dem UMASK-
    # abhaengigen Default-Modus, typischerweise 0644) und wurde ERST DANACH
    # per `chmod` auf 0600 verengt -- zwischen Erzeugung/erstem Secretbyte
    # und dem Chmod-Aufruf existierte ein ungeschuetztes Zeitfenster
    # (z.B. unter umask 022 fuer jeden anderen lokalen Nutzer mit Zugriff
    # auf dieses Verzeichnis lesbar). JETZT: `os.open` mit `O_CREAT|
    # O_EXCL` UND explizitem Modus 0600 ab der Dateierzeugung selbst --
    # kein Secretbyte wird je in einen Deskriptor geschrieben, der nicht
    # von Anfang an auf 0600 steht. Ein atomarer Austausch (`os.replace`
    # unten) alleine genuegt nicht, wenn der Weg zu diesem Austausch bereits
    # ein ungeschuetztes Fenster enthielt.
    try:
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        print_warn(
            f"{path}: Temp-Datei konnte nicht von Anfang an geschuetzt angelegt werden "
            f"({exc.__class__.__name__}) — NICHT veroeffentlicht, alte Datei bytegleich "
            "unangetastet."
        )
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
    except OSError as exc:
        print_warn(f"{path} konnte nicht geschrieben werden: {exc.__class__.__name__}: {exc}")
        tmp_path.unlink(missing_ok=True)
        return False
    try:
        os.replace(tmp_path, path)
    except OSError as exc:
        print_warn(f"{path} konnte nicht atomar ersetzt werden: {exc.__class__.__name__}: {exc}")
        tmp_path.unlink(missing_ok=True)
        return False

    # N4-03: Pflicht-Readback INNERHALB derselben Transaktion -- Rohread
    # ueber `_read_env_file` (NICHT gegen `pending_marker` gated, nur
    # `resolve_model_provider` prueft den Marker auf der Leserseite) bestaetigt
    # die TATSAECHLICH persistierten effektiven Werte gegen die gewaehlte
    # Auswahl. 'irgendein gueltiges Profil' reicht nicht -- ein IO-Fehler
    # beim Readback ODER ein Wert, der von `updates`/`remove` abweicht
    # (z.B. ein falsches-aber-gueltiges Profil), laesst den Marker stehen
    # (HOLD), OHNE einen falschen Erfolg zu melden.
    try:
        reread = _read_env_file(path)
    except OSError as exc:
        print_warn(
            f"{path}: Pflicht-Readback nach Veroeffentlichung fehlgeschlagen "
            f"({exc.__class__.__name__}) — Pending bleibt aktiv (HOLD), kein falscher Erfolg."
        )
        return False
    mismatched = sorted(
        {k for k, v in updates.items() if reread.get(k) != v} | {k for k in remove if k in reread}
    )
    if mismatched:
        print_warn(
            f"{path}: Readback stimmt nicht mit der gewaehlten Auswahl ueberein "
            f"({', '.join(mismatched)}) — Pending bleibt aktiv (HOLD), kein falscher Erfolg."
        )
        return False

    try:
        pending_marker.unlink()
    except OSError as exc:
        # Primaererfolg (Veroeffentlichung + Readback bestaetigt) wird durch
        # diesen Cleanup-Fehler NICHT ueberdeckt/behauptet -- die Funktion
        # bleibt ehrlich bei `False`, der Marker bleibt sicherheitshalber
        # aktiv (HOLD) bis zu einem spaeteren vollstaendigen Speicherversuch.
        print_warn(
            f"{path}: veroeffentlicht und Readback bestaetigt, aber Pending-Marker konnte nicht "
            f"entfernt werden ({exc.__class__.__name__}) — bleibt sicherheitshalber aktiv (HOLD)."
        )
        return False
    return True


def _home_env_path() -> Path:
    """IO-Seam: Produktcode ruft immer diese Funktion statt
    `Path.home() / ".openwebui_env"` direkt zu inlinen, damit Tests den
    Pfad per Fixture umlenken können, ohne die echte Nutzerdatei zu
    berühren."""
    return Path.home() / ".openwebui_env"


def resolve_model_provider(env_path: Optional[Path] = None):
    """ZR-LOCAL-TOKENHOST-L1: liest `env_path` (Default `_home_env_path()`)
    frisch von der Platte -- kein Modul-/Prozessstatus wird hier gecacht,
    jeder Aufruf bewertet den aktuellen Dateiinhalt neu -- und liefert
    `(provider, local_profile_or_None, hold_reason_or_None)`.

    `provider` ist 'legacy' | 'cloud' | 'local' | 'hold'. Bei 'hold' MUSS
    der Aufrufer sichtbar stoppen: kein Cloudfallback, keine
    Session-only-Aktivierung. Dies ist die EINE gemeinsame Priorisierungs-
    logik für setup.py; `launcher.py:resolve_model_provider_choice` nutzt
    DIESE Funktion direkt (kein zweiter Resolver mehr, N4-02).

    N4-03: VOR jedem Lesen wird der Pending-Marker der geschuetzten
    Profiltransaktion geprueft (`_is_publish_pending`) -- steht er (oder ist
    seine Abwesenheit nicht zuverlaessig pruefbar), haelt diese Funktion
    sofort sichtbar ('hold'), OHNE die Datei ueberhaupt zu parsen: eine
    laufende/unklare Veroeffentlichung darf nie als legacy/cloud/local
    durchgereicht werden.

    N4-02: fehlt `local_model_profile` SELBST (Fail-soft-Importfehler),
    durfte das VORHER immer stillschweigend 'legacy' liefern -- auch wenn
    in der Datei bereits ein `ZEITRISS_MODEL_PROVIDER`-Schluessel (also ein
    schon getroffenes Profil) stand. "Fehlendes Resolvermodul bei
    vorhandenem Profil darf keine Cloudroute freigeben": jetzt wird in
    diesem Fall NUR dann 'legacy' geliefert, wenn der Schluessel in der
    Datei wirklich komplett fehlt; steht er (mit irgendeinem Wert) drin,
    haelt die Funktion sichtbar ('hold'), weil ohne das Modul keine echte
    Auflösung möglich ist."""
    path = env_path if env_path is not None else _home_env_path()
    if _is_publish_pending(path):
        return "hold", None, (
            "Profiltransaktion steht aus (Pending-Marker vorhanden oder nicht prüfbar) -- "
            "kein Cloud-/Legacyfallback."
        )
    if local_model_profile is None:
        # Fail-soft-Fall (s. Importkommentar oben): ohne die begleitende
        # Datei ist keine echte Profilaufloesung moeglich. Ein bereits
        # vorhandenes Profil (der Schluessel STEHT in der Datei, unabhaengig
        # vom Wert) darf trotzdem nicht als 'legacy' durchgereicht werden.
        raw_values, _conflicts = _read_env_file_with_conflicts(path)
        if _PROVIDER_KEY_FALLBACK_LITERAL in raw_values:
            return "hold", None, (
                "scripts/local_model_profile.py ist nicht importierbar, aber ein Profil "
                f"({_PROVIDER_KEY_FALLBACK_LITERAL}) ist in der Datei vorhanden -- "
                "kein automatischer Cloudfallback."
            )
        return "legacy", None, None
    env, conflicting_keys = _read_env_file_with_conflicts(path)
    provider = local_model_profile.resolve_provider(env, conflicting_keys)
    if provider != local_model_profile.PROVIDER_LOCAL:
        return provider, None, None
    try:
        profile = local_model_profile.resolve_local_profile(env, conflicting_keys)
    except local_model_profile.ProfileHold as exc:
        return "hold", None, str(exc)
    return "local", profile, None


def local_payload_overrides(profile: "local_model_profile.LocalModelProfile", *, role: str) -> dict:
    """Liefert die Textinferenz-Parameter für create/orphan/sync-Payloads im
    lokalen Profil: endliches `max_tokens` je Rolle ('gm'|'persona'), keine
    ungefragt geerbten `reasoning_effort`/Vision-/Tool-/Cloudparameter.
    `role` wählt zwischen GM- und Persona-Grenze (02: 4096/400-Startwerte,
    vorhandene strengere explizite Grenze hat weiterhin Vorrang beim
    jeweiligen Aufrufer -- dieser Helfer liefert nur den Profilwert)."""
    max_tokens = profile.gm_max_tokens if role == "gm" else profile.persona_max_tokens
    return {
        "max_tokens": max_tokens,
        "temperature": 0.7,
        "stream": False,
    }


def _ensure_owui_local_connection(
    owui_url: str, owui_key: str, profile: "local_model_profile.LocalModelProfile",
) -> tuple[bool, str]:
    """Lokales Gegenstück zu `_ensure_owui_litellm_connection`, OHNE die
    Docker-Netz-Mutation (`_ensure_owui_on_litellm_network`) und OHNE
    host.docker.internal/Tunnel-Umbinden -- die 02-Vorgabe verbietet genau
    das im lokalen Zweig. Zieladresse ist die vom Profil gewählte
    `base_url` (ggf. per `owui_base_url` überschrieben), nicht aus dem
    OWUI-Netzwerkkontext abgeleitet. Idempotent wie das Vorbild: nur
    POSTen, wenn Key/Pin/Enable tatsächlich abweichen."""
    import urllib.request
    import urllib.error

    target_url = (profile.owui_base_url or profile.base_url).rstrip("/")

    def _api(method: str, path: str, payload: Optional[dict] = None) -> tuple[int, Any]:
        body = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            f"{owui_url.rstrip('/')}{path}",
            data=body, method=method,
            headers={
                "Authorization": f"Bearer {owui_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
                try:
                    return resp.status, json.loads(raw)
                except json.JSONDecodeError:
                    return resp.status, raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read())
            except (json.JSONDecodeError, OSError):
                return e.code, str(e)
        except (urllib.error.URLError, OSError) as e:
            return 0, str(e)

    code, data = _api("GET", "/openai/config")
    if code != 200 or not isinstance(data, dict):
        return False, f"OpenWebUI /openai/config nicht erreichbar (HTTP {code})"

    urls = list(data.get("OPENAI_API_BASE_URLS") or [])
    keys = list(data.get("OPENAI_API_KEYS") or [])
    configs = dict(data.get("OPENAI_API_CONFIGS") or {})
    while len(keys) < len(urls):
        keys.append("")

    # N1-03: Mehrdeutigkeit erkennen und VOR jeder Mutation halten -- nicht
    # einfach den ersten Treffer nehmen oder eine fremde Verbindung
    # uebernehmen.
    target_indices = [i for i, u in enumerate(urls) if u == target_url]
    if len(target_indices) > 1:
        return False, (
            f"Mehrdeutig: Ziel-URL {target_url} ist bereits {len(target_indices)}-fach in der "
            "OpenWebUI-Connection-Liste vorhanden -- kein automatisches Zusammenfassen/"
            "Ersttreffer, erst manuell bereinigen."
        )
    for j, u in enumerate(urls):
        if u == target_url:
            continue
        other_cfg = dict(configs.get(str(j)) or {})
        if other_cfg.get("enable") and profile.model in (other_cfg.get("model_ids") or []):
            return False, (
                f"Mehrdeutig: Modell '{profile.model}' ist bereits an einer ANDEREN wirksamen "
                f"Connection ({u}) angepinnt -- kein automatisches Umhaengen, erst manuell "
                "bereinigen."
            )

    if target_url in urls:
        idx = urls.index(target_url)
        old_key = keys[idx] if idx < len(keys) else ""
        old_cfg = dict(configs.get(str(idx)) or {})
        old_pins = list(old_cfg.get("model_ids") or [])
        # B2-Fix (02_NACHARBEIT.md Gruppe B.2, O3-B): eine bereits vorhandene
        # Connection an GENAU dieser URL mit einer vom erwarteten Vertrag
        # (`auth_type="bearer"`, `prefix_id=""`) ABWEICHENDEN Auth-/Prefix-
        # Konfiguration haelt VOR jeder Mutation -- vorher wurde ein
        # abweichender `auth_type`/`prefix_id` per `setdefault()` stillschweigend
        # beibehalten (nur fehlende Felder wurden ergaenzt), ohne die
        # Inkompatibilitaet jemals sichtbar zu machen oder den Versand zu
        # stoppen. Ein leerer/abwesender Wert ist kein Konflikt (Default).
        existing_auth_type = old_cfg.get("auth_type")
        existing_prefix = old_cfg.get("prefix_id")
        if existing_auth_type not in (None, "", "bearer") or existing_prefix not in (None, ""):
            return False, (
                f"Mehrdeutig: bestehende Connection {target_url} hat abweichende Auth-/Prefix-"
                f"Konfiguration (auth_type={existing_auth_type!r}, prefix_id={existing_prefix!r}) -- "
                "kein automatisches Ueberschreiben, erst manuell bereinigen."
            )
        # O3-B.B1-Fix (RELEASE-CASES.json: "bestehende idempotente Connection
        # bei global deaktiviertem ENABLE_OPENAI_API wird nicht als korrekt
        # bestaetigt"): die Idempotenzpruefung oben verglich NUR die eigene
        # Connection (Key/Pins/per-Connection-`enable`) -- der GLOBALE
        # `ENABLE_OPENAI_API`-Schalter des GET-Koerpers wurde dabei nie
        # gelesen. Eine an sich korrekt gepinnte Connection unter global
        # deaktiviertem OpenAI-API-Zugriff waere so faelschlich als "bereits
        # vorhanden, kein Update noetig" bestaetigt worden, obwohl der ganze
        # OpenAI-API-Integrationsweg serverseitig AUS ist.
        needs_write = (
            old_key != profile.api_key
            or profile.model not in old_pins
            or not old_cfg.get("enable", False)
            or not data.get("ENABLE_OPENAI_API")
        )
        if not needs_write:
            return True, f"Connection bereits vorhanden ({target_url} → {profile.model}) — kein Update nötig."
        keys[idx] = profile.api_key
        cfg_for_idx = old_cfg or {
            "tags": ["local"], "prefix_id": "",
            "connection_type": "external", "auth_type": "bearer",
        }
        cfg_for_idx["enable"] = True
        cfg_for_idx.setdefault("tags", ["local"])
        cfg_for_idx.setdefault("prefix_id", "")
        cfg_for_idx.setdefault("connection_type", "external")
        cfg_for_idx.setdefault("auth_type", "bearer")
        if profile.model not in old_pins:
            old_pins.append(profile.model)
        cfg_for_idx["model_ids"] = old_pins
        configs[str(idx)] = cfg_for_idx
        action = "updated"
    else:
        urls.append(target_url)
        keys.append(profile.api_key)
        configs[str(len(urls) - 1)] = {
            "enable": True,
            "tags": ["local"],
            "prefix_id": "",
            "model_ids": [profile.model],
            "connection_type": "external",
            "auth_type": "bearer",
        }
        action = "created"

    assert len(urls) == len(keys), f"len drift: urls={len(urls)} keys={len(keys)} — OWUI-State inkonsistent"

    payload = {
        "ENABLE_OPENAI_API": True,
        "OPENAI_API_BASE_URLS": urls,
        "OPENAI_API_KEYS": keys,
        "OPENAI_API_CONFIGS": configs,
    }
    code, data = _api("POST", "/openai/config/update", payload)
    if code != 200:
        return False, f"OpenWebUI /openai/config/update fehlgeschlagen (HTTP {code})"

    # N1-03: Config NACH dem Update erneut lesen -- Backend-Verify auf exakte
    # URL+Token+Modell, statt dem POST-Echo blind zu vertrauen.
    reread_code, reread_data = _api("GET", "/openai/config")
    if reread_code != 200 or not isinstance(reread_data, dict):
        return False, f"Connection {action}, aber Readback fehlgeschlagen (HTTP {reread_code})."
    reread_urls = list(reread_data.get("OPENAI_API_BASE_URLS") or [])
    reread_keys = list(reread_data.get("OPENAI_API_KEYS") or [])
    reread_configs = dict(reread_data.get("OPENAI_API_CONFIGS") or {})
    # B2-Fix (02_NACHARBEIT.md Gruppe B.2, O3-B): der POST setzt
    # `ENABLE_OPENAI_API=True`, aber das Readback bestaetigte das vorher
    # NIE -- ein Backend, das den globalen Schalter ignoriert/zuruecksetzt
    # (z.B. fremde gleichzeitige Deaktivierung), wurde als Erfolg gemeldet,
    # obwohl die gesamte OpenAI-API-Integration serverseitig AUS war.
    if not reread_data.get("ENABLE_OPENAI_API"):
        return False, f"Connection {action}, aber globales ENABLE_OPENAI_API ist nach Readback nicht aktiv."
    # A4-Fix (evidence/INDEPENDENT-GENERAL-REVIEW.md A4, O3-B.B2): vorher
    # verwendete das Readback `.index(target_url)` -- den ERSTEN Treffer,
    # ohne die Eindeutigkeits-/Fremdpin-/Prefix-Auth-Pruefungen von VOR der
    # Mutation (oben, Zeilen ~2199-2232) zu wiederholen. Entstand
    # Mehrdeutigkeit erst durch/nach dem Update (z.B. ein zweiter Prozess
    # schrieb gleichzeitig), wurde das als Erfolg behandelt. Jetzt gilt
    # dieselbe Eindeutigkeitspruefung auch im Readback.
    reread_target_indices = [i for i, u in enumerate(reread_urls) if u == target_url]
    if len(reread_target_indices) != 1:
        return False, (
            f"Connection {action}, aber Readback zeigt {target_url} "
            + ("nicht mehr." if not reread_target_indices else "mehrfach (mehrdeutig).")
        )
    r_idx = reread_target_indices[0]
    for j, u in enumerate(reread_urls):
        if u == target_url:
            continue
        other_cfg = dict(reread_configs.get(str(j)) or {})
        if other_cfg.get("enable") and profile.model in (other_cfg.get("model_ids") or []):
            return False, (
                f"Connection {action}, aber Readback zeigt Modell '{profile.model}' zusaetzlich an "
                f"ANDERER wirksamer Connection ({u}) -- mehrdeutig."
            )
    r_key = reread_keys[r_idx] if r_idx < len(reread_keys) else ""
    r_cfg = dict(reread_configs.get(str(r_idx)) or {})
    r_auth_type = r_cfg.get("auth_type")
    r_prefix = r_cfg.get("prefix_id")
    if (
        r_key != profile.api_key
        or not r_cfg.get("enable")
        or profile.model not in (r_cfg.get("model_ids") or [])
        or r_auth_type not in (None, "", "bearer")
        or r_prefix not in (None, "")
    ):
        return False, (
            f"Connection {action}, aber Readback bestaetigt NICHT exakt URL+Token+Modell/Prefix/Auth "
            f"({target_url} → {profile.model})."
        )
    return True, f"Connection {action} ({target_url} → {profile.model})"


def _rewire_preset_base_model_local(
    repo: Path, cfg: dict, owui_url: str, owui_key: str,
    profile: "local_model_profile.LocalModelProfile",
) -> tuple[bool, str]:
    """Lokales Gegenstück zu `_rewire_preset_base_model`: setzt
    `base_model_id` der cache-fähigen Presets auf die gemeinsame
    served-model-ID des Profils statt auf das LiteLLM-Routing-Modell.
    `Request.model`/Preset-ID selbst bleibt unverändert -- NUR
    `base_model_id` (der Upstream) wird umgebogen; diese beiden IDs werden
    hier bewusst nicht gleichgesetzt.

    B5-Fix (02_NACHARBEIT.md Gruppe B.5, O2/O6): VORHER kopierte diese
    Funktion `params`/`meta.capabilities` UNVERAENDERT vom bestehenden
    Preset -- ein vorher Cloud-genutztes Preset (64000/reasoning_effort/
    Vision-Capabilities) behielt diese Cloud-Parameter trotz Rewire auf den
    lokalen Upstream. JETZT: dieselben endlichen lokalen Textparameter wie
    beim Neuanlegen (`local_payload_overrides`) UND `LOCAL_TEXT_ONLY_
    CAPABILITIES` (kein Vision/Tool-Erbe) werden tatsaechlich gesetzt;
    Masterprompt (`params.system`) bleibt unveraendert erhalten. Eine
    bereits vorhandene STRENGERE (kleinere) explizite `max_tokens`-Grenze
    bleibt bestehen (B.5: "bewusst strengere Grenzen erhalten"), statt vom
    lokalen GM4096-Startwert ueberschrieben zu werden. Idempotenz prueft
    jetzt base_model_id UND Params UND Capabilities -- vorher wurde ein
    bereits korrektes base_model_id als "nichts zu tun" gewertet, selbst
    wenn Params/Capabilities noch auf dem alten Cloud-Stand standen."""
    client = APIClient(owui_url, owui_key)
    cache_variants = [(vk, v) for vk, v in cfg["variants"].items() if v.get("cache")]
    if not cache_variants:
        return True, "Keine cache=True-Variante — kein Rewire nötig."
    msgs: list[str] = []
    all_ok = True
    for vk, v in cache_variants:
        preset_id = v["preset_id"]
        preset = client.get_model(preset_id)
        if preset is None:
            all_ok = False
            msgs.append(f"'{vk}': Preset '{preset_id}' nicht gefunden — Setup zuerst.")
            continue
        existing_params = dict(preset.get("params") or {})
        existing_meta = dict(preset.get("meta") or {})
        desired_params = dict(local_payload_overrides(profile, role="gm"))
        existing_max_tokens = existing_params.get("max_tokens")
        # R8-Fix (01 §"Materielle Restfehler", 02 Block D): "strengere
        # (kleinere) Grenze erhalten" (B5-Fix oben) darf nur fuer einen
        # GUELTIGEN Wert gelten -- `0`, negativ, `-inf`/`nan` oder ein
        # Bruchwert sind keine gueltige Ganzzahl-Obergrenze und wurden
        # vorher trotzdem uebernommen, weil nur `isinstance`+`<` geprueft
        # wurde. Jetzt: nur eine echte positive endliche Ganzzahl (`bool`
        # weiterhin ausgeschlossen) gilt als vorhandene strengere Grenze;
        # jeder andere Wert faellt auf den lokalen GM-Startwert
        # (`desired_params["max_tokens"]`) zurueck statt eine kaputte
        # Grenze fortzuschreiben.
        existing_max_tokens_valid = (
            isinstance(existing_max_tokens, (int, float))
            and not isinstance(existing_max_tokens, bool)
            and math.isfinite(existing_max_tokens)
            and existing_max_tokens == int(existing_max_tokens)
            and existing_max_tokens > 0
        )
        if existing_max_tokens_valid and existing_max_tokens < desired_params["max_tokens"]:
            desired_params["max_tokens"] = int(existing_max_tokens)
        desired_params["system"] = existing_params.get("system", "")
        desired_meta = dict(existing_meta)
        desired_meta["capabilities"] = LOCAL_TEXT_ONLY_CAPABILITIES
        if (
            preset.get("base_model_id") == profile.model
            and existing_params == desired_params
            and existing_meta.get("capabilities") == LOCAL_TEXT_ONLY_CAPABILITIES
        ):
            msgs.append(f"'{vk}': bereits auf `{profile.model}` mit lokalen Textparametern/Capabilities.")
            continue
        form = {
            "id": preset.get("id", preset_id),
            "base_model_id": profile.model,
            "name": preset.get("name", v["preset_name"]),
            "meta": desired_meta,
            "params": desired_params,
            "is_active": preset.get("is_active", True),
        }
        ok, action = client.upsert_model(form)
        if not ok:
            all_ok = False
            msgs.append(f"'{vk}': Update fehlgeschlagen (action={action}).")
            continue
        # A4-Fix (evidence/INDEPENDENT-GENERAL-REVIEW.md A4, O2-A.A3):
        # vorher bestaetigte das Readback NUR `base_model_id` -- ein Backend
        # kann die gewuenschte Modell-ID uebernehmen, alte Params/
        # Capabilities aber behalten, und die Funktion meldete trotzdem
        # Erfolg. Jetzt werden dieselben Felder erneut geprueft, die oben
        # tatsaechlich gesetzt wurden (`desired_params`/`LOCAL_TEXT_ONLY_
        # CAPABILITIES`).
        verify = client.get_model(preset_id)
        verify_params = dict((verify or {}).get("params") or {})
        verify_caps = ((verify or {}).get("meta") or {}).get("capabilities")
        if (
            not verify
            or verify.get("base_model_id") != profile.model
            or verify_params != desired_params
            or verify_caps != LOCAL_TEXT_ONLY_CAPABILITIES
        ):
            all_ok = False
            msgs.append(
                f"'{vk}': Update lief, aber Re-GET zeigt base_model_id="
                f"{verify.get('base_model_id') if verify else 'None'} oder veraltete Params/Capabilities."
            )
            continue
        msgs.append(f"'{vk}': zeigt jetzt auf `{profile.model}`.")
    return all_ok, " | ".join(msgs)


def _litellm_routing_model_id(repo: Path, cfg: dict) -> str:
    """Bestimmt das LiteLLM-Routing-Modell, auf das das OpenWebUI-Preset
    nach Cache-Install zeigen soll.

    Reihenfolge:
      1. `cfg['litellm']['routing_model']` — explizit in setup.json.
      2. Erstes `model_name` aus `scripts/litellm/config.yaml`.
      3. Convention-Fallback: `<project-lowercased>-sonnet`.

    Kein yaml-Import nötig — wir machen einen schmalen Regex, der für
    unsere kleine config.yaml ausreicht. Das spart Bausätzen einen
    pyyaml-Pflicht-Install.
    """
    explicit = (cfg.get("litellm") or {}).get("routing_model")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    config_yaml = repo / "scripts" / "litellm" / "config.yaml"
    if config_yaml.is_file():
        try:
            import re
            text = config_yaml.read_text(encoding="utf-8")
            m = re.search(r"^\s*-\s*model_name:\s*([^\s#]+)\s*$", text, re.MULTILINE)
            if m:
                return m.group(1).strip()
        except OSError:
            pass

    return f"{str(cfg.get('project', 'assistant')).lower()}-sonnet"


def _owui_container_network_mode() -> Optional[str]:
    """Docker-`NetworkMode` des vom Produkt selbst gestarteten `open-webui`-
    Containers (s. `launcher.py:_start_openwebui`), oder `None` wenn nicht
    ermittelbar (kein Docker, Container nicht vorhanden/anders benannt,
    `docker inspect`-Fehler).

    WP-N2-1b: Nur dieser EINE Containername wird geprüft -- das ist genau
    der Name, den das Produkt selbst vergibt. Ein `None`-Ergebnis heißt
    "nicht vom Produkt selbst als Docker-Container erkennbar" (z.B. OWUI
    läuft nativ, oder unter einem fremden Namen/Setup) -- in dem Fall bleibt
    die bisherige Loopback-Annahme als bewusste Fremdkonfig unverändert.
    """
    try:
        r = subprocess.run(
            ["docker", "inspect", "--format", "{{.HostConfig.NetworkMode}}", "open-webui"],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:
        return None
    if r.returncode != 0:
        return None
    mode = r.stdout.strip()
    return mode or None


def _owui_litellm_target_host(project: str) -> str:
    """Bestimmt die Adresse, unter der der OWUI-Container den LiteLLM-Proxy
    erreichen kann (WP-N2-1b, "der harte Punkt"; F1-N2-Nachzug nach realem
    Erreichbarkeits-Beweis — reiner Host-Getter OHNE Seiteneffekt).

    `127.0.0.1` aus Sicht eines gebridgeten OWUI-Containers ist der Container
    selbst, NICHT der Host. LiteLLM wird per `docker-compose.litellm.yml`
    BEWUSST loopback-only (`127.0.0.1:<port>:<port>`) published -- der Port ist
    damit aus einem anderen Container AUCH über die Bridge-Gateway-Adresse
    (`host.docker.internal`) NICHT erreichbar: die DNAT-Publish-Bindung matcht
    nur `127.0.0.1` des Hosts, nicht die Gateway-IP der Pakete aus dem
    Container (empirisch belegt 2026-11-09). Der kleinste funktionierende
    Anschluss, der die loopback-only-Sicherheitsentscheidung NICHT aufweicht
    und KEINEN Port nach außen öffnet, ist das gemeinsame Docker-Netz: OWUI
    wird an das Netz des LiteLLM-Containers gehängt
    (`_ensure_owui_on_litellm_network`, Seiteneffekt im echten Wiring-Pfad)
    und erreicht ihn dann über den Container-NAMEN auf dem internen Port.

    Drei Fälle:
      - `open-webui` läuft mit `NetworkMode=host`: teilt den Host-Namespace
        -> `127.0.0.1` ist korrekt.
      - `open-webui` läuft gebridgt (Produkt-Default): -> LiteLLM-Container-
        NAME (`litellm-<slug>`), erreichbar über das gemeinsame Netz.
      - Netzwerkmodus nicht ermittelbar (kein Docker, Container fehlt/anders
        benannt, OWUI bewusst anders betrieben) -> bisherige `127.0.0.1`-
        Annahme NICHT überschreiben (bewusste Fremdkonfig bleibt erhalten).
    """
    mode = _owui_container_network_mode()
    if mode is not None and mode != "host":
        return f"litellm-{_docker_slug(project)}"
    return "127.0.0.1"


def _ensure_owui_on_litellm_network(project: str) -> tuple[bool, str]:
    """Hängt den gebridgeten `open-webui`-Container an das Docker-Netz des
    LiteLLM-Containers (`litellm-<slug>`), damit OWUI den Proxy über den
    Container-Namen erreichen kann (WP-N2-1b).

    Idempotent: ein bereits verbundenes OWUI (`docker network connect` meldet
    "already exists") gilt als Erfolg. ÖFFNET KEINEN Port nach außen und ändert
    die loopback-only-Publish-Bindung des Compose-Stacks NICHT.

    Returns (ok, detail). ok=False, wenn LiteLLM-Container/Netz nicht
    ermittelbar sind -- der Aufrufer behandelt das als "Verbindung aus dem
    nötigen Kontext nicht herstellbar", NICHT als stillen Erfolg.
    """
    litellm_name = f"litellm-{_docker_slug(project)}"
    try:
        r = subprocess.run(
            ["docker", "inspect", "--format",
             "{{range $k, $v := .NetworkSettings.Networks}}{{$k}}\n{{end}}",
             litellm_name],
            capture_output=True, text=True, timeout=5,
        )
    except Exception as exc:
        return False, f"docker inspect {litellm_name} fehlgeschlagen ({exc.__class__.__name__})"
    if r.returncode != 0:
        return False, f"LiteLLM-Container {litellm_name} nicht gefunden"
    nets = [n.strip() for n in r.stdout.splitlines()
            if n.strip() and n.strip() not in ("host", "none")]
    if not nets:
        return False, f"{litellm_name} hat kein nutzbares Docker-Netz"
    net = nets[0]
    try:
        c = subprocess.run(
            ["docker", "network", "connect", net, "open-webui"],
            capture_output=True, text=True, timeout=5,
        )
    except Exception as exc:
        return False, f"docker network connect fehlgeschlagen ({exc.__class__.__name__})"
    if c.returncode == 0:
        return True, f"open-webui an Netz {net} angehängt"
    err = (c.stderr or "").lower()
    if "already exists" in err or "already in network" in err:
        return True, f"open-webui bereits in Netz {net}"
    return False, f"network connect {net}: {c.stderr.strip()[:120]}"


def _ensure_owui_litellm_connection(
    owui_url: str,
    owui_key: str,
    master_key: str,
    project: str,
    litellm_port: int = 4000,
) -> tuple[bool, str]:
    """Stellt sicher, dass OpenWebUI eine Connection auf den LiteLLM-Proxy hat.

    Idempotent: prüft `GET /openai/config`, ob die Zieladresse (s.
    `_owui_litellm_target_host`) schon als Base-URL angemeldet ist. Wenn ja:
    nichts tun. Wenn nein: Connection per `POST /openai/config/update`
    ergänzen und den Routing-Modell-Pin (`<project>-sonnet`) setzen, damit
    OWUI nur das eine LiteLLM-Modell als „cached“-Variante anbietet (nicht
    das ganze OpenRouter-Modell-Inventar via LiteLLM doppelt).

    WP-N2-1b: Die Zieladresse ist NICHT mehr hartcodiert `127.0.0.1` --
    aus einem gebridgeten OWUI-Container heraus ist das der Container
    selbst, nicht der Host. `_owui_litellm_target_host()` wählt die aus dem
    tatsächlichen OWUI-Netzwerkkontext korrekte Adresse (oder bewahrt die
    bisherige Annahme, wenn der Kontext nicht ermittelbar ist).

    Returns (ok, message). Bei API-Fehlern: ok=False, message ist die
    Diagnose; Caller druckt das und fällt auf die Hand-Anleitung zurück.
    """
    import urllib.request
    import urllib.error

    # WP-N2-1b: ein gebridgeter OWUI-Container muss sich das Docker-Netz des
    # LiteLLM-Containers teilen, um ihn über den Container-Namen zu erreichen
    # (loopback-only-Publish bleibt unverändert, KEIN Port nach außen). Der
    # Host-Getter unten ist seiteneffektfrei; die Netz-Anbindung passiert hier
    # im echten Wiring-Pfad, einmalig vor dem Verbindungsaufbau.
    _net_mode = _owui_container_network_mode()
    if _net_mode is not None and _net_mode != "host":
        _net_ok, _net_msg = _ensure_owui_on_litellm_network(project)
        if not _net_ok:
            return False, (
                f"OWUI-Container konnte nicht mit dem LiteLLM-Netz verbunden "
                f"werden ({_net_msg}) — Verbindung aus dem nötigen Backend-"
                f"Kontext nicht herstellbar."
            )

    target_url = f"http://{_owui_litellm_target_host(project)}:{litellm_port}/v1"

    def _api(method: str, path: str, payload: Optional[dict] = None) -> tuple[int, Any]:
        body = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            f"{owui_url.rstrip('/')}{path}",
            data=body, method=method,
            headers={
                "Authorization": f"Bearer {owui_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
                try:
                    return resp.status, json.loads(raw)
                except json.JSONDecodeError:
                    return resp.status, raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read())
            except (json.JSONDecodeError, OSError):
                return e.code, str(e)
        except (urllib.error.URLError, OSError) as e:
            return 0, str(e)

    code, data = _api("GET", "/openai/config")
    if code != 200 or not isinstance(data, dict):
        return False, f"OpenWebUI /openai/config nicht erreichbar (HTTP {code})"

    urls = list(data.get("OPENAI_API_BASE_URLS") or [])
    keys = list(data.get("OPENAI_API_KEYS") or [])
    configs = dict(data.get("OPENAI_API_CONFIGS") or {})
    routing_model = _litellm_routing_model_id(
        Path(__file__).resolve().parent.parent,
        {"project": project},
    )

    # Längen-Sync: ältere OWUI-Versionen lieferten gelegentlich `keys`
    # kürzer als `urls` (z.B. wenn ein Key nie gesetzt war). Wir dürfen
    # keinen Längen-Drift produzieren — sonst liest OWUI später `keys[idx]`
    # mit dem falschen Key. `configs` darf lückenhaft sein (OWUI nutzt
    # Defaults), nur URL/Key müssen 1:1 synchron sein.
    while len(keys) < len(urls):
        keys.append("")

    if target_url in urls:
        idx = urls.index(target_url)
        old_key = keys[idx] if idx < len(keys) else ""
        old_cfg = dict(configs.get(str(idx)) or {})
        old_pins = list(old_cfg.get("model_ids") or [])

        # Drift-Check: nur POSTen, wenn Key, Pin oder Enable-Flag
        # tatsächlich abweichen. Hält die "kein Re-Write bei identischem
        # State"-Idempotenz-Garantie ein.
        needs_write = (
            old_key != master_key
            or routing_model not in old_pins
            or not old_cfg.get("enable", False)
        )
        if not needs_write:
            return True, (
                f"Connection bereits vorhanden ({target_url} → Routing-Pin: "
                f"{routing_model}) — kein Update nötig."
            )

        keys[idx] = master_key
        cfg_for_idx = old_cfg or {
            "tags": ["cached"], "prefix_id": "",
            "connection_type": "external", "auth_type": "bearer",
        }
        cfg_for_idx["enable"] = True
        cfg_for_idx.setdefault("tags", ["cached"])
        cfg_for_idx.setdefault("prefix_id", "")
        cfg_for_idx.setdefault("connection_type", "external")
        cfg_for_idx.setdefault("auth_type", "bearer")
        # Pin auf Routing-Modell setzen, bestehende Pins anderer Modelle
        # bleiben erhalten.
        if routing_model not in old_pins:
            old_pins.append(routing_model)
        cfg_for_idx["model_ids"] = old_pins
        configs[str(idx)] = cfg_for_idx
        action = "updated"
    else:
        urls.append(target_url)
        keys.append(master_key)
        configs[str(len(urls) - 1)] = {
            "enable": True,
            "tags": ["cached"],
            "prefix_id": "",
            "model_ids": [routing_model],
            "connection_type": "external",
            "auth_type": "bearer",
        }
        action = "created"

    # Pflicht-Invariante vor dem POST: urls und keys synchron in der Länge.
    assert len(urls) == len(keys), (
        f"len drift: urls={len(urls)} keys={len(keys)} — OWUI-State inkonsistent"
    )

    payload = {
        "ENABLE_OPENAI_API": True,
        "OPENAI_API_BASE_URLS": urls,
        "OPENAI_API_KEYS": keys,
        "OPENAI_API_CONFIGS": configs,
    }
    code, data = _api("POST", "/openai/config/update", payload)
    if code != 200:
        return False, f"OpenWebUI /openai/config/update fehlgeschlagen (HTTP {code})"
    return True, f"Connection {action} ({target_url} → Routing-Pin: {routing_model})"


def _wait_for_owui_model_visible(
    owui_url: str, owui_key: str, model_id: str, max_wait_s: float = 6.0,
) -> Optional[bool]:
    """Probe `GET /api/models`, bis das frisch hinzugefügte Connection-Modell
    in der OpenWebUI-Modell-Liste auftaucht. Vermeidet die Race zwischen
    Connection-Update und Preset-Rewire (OWUI muss intern die LiteLLM-
    Modell-Liste neu pollen, bevor `routing_model` als gültige
    base_model_id akzeptiert wird).

    Returns True, wenn das Modell sichtbar wurde (auch sofort).
    Returns False, wenn mindestens EINE lesbare Antwort kam, das Modell
    darin aber bis `max_wait_s` nie auftauchte — eine bestätigte, nur
    (noch) negative Aussage.
    Returns None, wenn in der GESAMTEN Wartezeit KEINE einzige lesbare
    Antwort kam (jeder Versuch Netzwerk-/HTTP-/Parse-Fehler) — WP-N3-1d:
    das ist unklar/nicht prüfbar, keine bestätigte Abwesenheit. Der Caller
    darf None NICHT wie False behandeln (sonst wird "OWUI kurz nicht
    erreichbar" zu einer falschen "nicht verbunden"-Aussage).
    """
    import urllib.request
    import urllib.error

    got_any_valid_response = False
    deadline = time.monotonic() + max_wait_s
    delay = 0.5
    while time.monotonic() < deadline:
        try:
            req = urllib.request.Request(
                f"{owui_url.rstrip('/')}/api/models",
                headers={"Authorization": f"Bearer {owui_key}"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read())
                got_any_valid_response = True
                items = data.get("data", data) if isinstance(data, dict) else data
                if any(m.get("id") == model_id for m in items or []):
                    return True
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, json.JSONDecodeError):
            pass
        time.sleep(delay)
        delay = min(delay * 1.5, 2.0)
    return False if got_any_valid_response else None


def _verify_owui_connection_route(
    owui_url: str, owui_key: str, target_url: str, master_key: str, model_id: str,
) -> Optional[bool]:
    """WP-N4-1 P4/WP-N5-1c: nichtgenerativer Check der EIGENEN Connection-
    Route aus dem erforderlichen OWUI-Backend-Kontext -- UND Abgleich der
    Antwort auf das konkret benötigte Modell.

    `POST /openai/verify` ist derselbe Endpoint hinter dem "Verify
    Connection"-Button in OpenWebUIs Admin-UI (Workspace → Verbindungen):
    OWUI selbst ruft `GET {target_url}/models` mit `master_key` auf, AUS
    SEINEM EIGENEN Netzwerkkontext (wichtig bei gebridgten Containern --
    ein Check vom Setup-Skript aus liefe über einen anderen Netzwerkpfad
    als OWUI selbst und könnte deshalb fälschlich positiv oder negativ
    ausfallen, s. `_owui_container_network_mode`/`_ensure_owui_on_litellm_
    network`). Keine Chat-Completion, kein Modellcall, kein bezahlter
    Request -- nur ein Models-Listing GEGEN DIE EXAKTE target_url+
    master_key-Kombination der soeben gesetzten Connection.

    Das ist bewusst UNABHÄNGIG vom aggregierten `/api/models`-Listing
    (`_wait_for_owui_model_visible`) und von den dort selbst gesetzten
    `model_ids`-Pins: Pins filtern nur die Anzeige, sie beweisen nicht,
    dass OWUI die Ziel-URL tatsächlich erreicht.

    WP-N5-1c: HTTP 200 + IRGENDEIN parsebarer Körper war vorher schon
    ausreichend -- ein erreichbares Backend mit leerem/falschem Modell-
    Listing wurde so als bestätigt erreichbar gewertet, obwohl das konkret
    benötigte `model_id` darin nie geprüft wurde. Jetzt wird der Körper wie
    bei `_wait_for_owui_model_visible` als Modell-Liste ausgewertet
    (`{"data": [...]}` ODER eine blanke Liste) und auf `model_id` geprüft.

    Returns True nur, wenn der Körper lesbar eine Modell-Liste ist UND
    `model_id` darin vorkommt (bestätigt erreichbar UND das benötigte
    Modell ist da). Returns False bei einer bestätigten negativen Antwort
    (lesbarer Fehlerstatus/-körper ODER eine lesbare Modell-Liste ohne
    `model_id` -- erreichbar, aber das Modell fehlt). Returns None, wenn
    der Check selbst nicht lesbar beantwortet wurde (Netzwerk-/Parse-
    Fehler/falsche Form) -- nicht prüfbar, NICHT als "nicht verbunden"
    werten. Keine generative Modellantwort -- reines Models-Listing.
    """
    import urllib.request
    import urllib.error

    try:
        body = json.dumps({"url": target_url, "key": master_key}).encode("utf-8")
        req = urllib.request.Request(
            f"{owui_url.rstrip('/')}/openai/verify",
            data=body, method="POST",
            headers={
                "Authorization": f"Bearer {owui_key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200:
                return False
            raw = resp.read()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                return None  # Status 200, aber Körper nicht lesbar -- unklar.
            items = data.get("data", data) if isinstance(data, dict) else data
            if not isinstance(items, list):
                return None  # lesbar, aber keine Modell-Liste -- unklar, kein Treffer prüfbar.
            if any(isinstance(m, dict) and m.get("id") == model_id for m in items):
                return True
            return False  # lesbare Modell-Liste, aber `model_id` fehlt -- bestätigt negativ.
    except urllib.error.HTTPError as e:
        try:
            e.read()
        except OSError:
            return None
        return False  # lesbarer Fehlerstatus -- bestätigt negativ.
    except (urllib.error.URLError, OSError):
        return None  # kein lesbares Ergebnis -- nicht prüfbar.


def _verify_owui_connection_unique_and_enabled(
    owui_url: str, owui_key: str, target_url: str, api_key: str, model_id: str,
) -> Optional[bool]:
    """A2 (evidence/INDEPENDENT-GENERAL-REVIEW.md A2, O2-C.C1/C2, O3-A.A1):
    rein lesendes Gegenstück zu den Vormutations-Eindeutigkeitschecks in
    `_ensure_owui_local_connection` -- `_verify_owui_connection_route` prüft
    nur den GEWÜNSCHTEN Endpoint via `/openai/verify`, nicht die tatsächlich
    aktive `/openai/config`-Zuordnung. Doppelte Connections an derselben
    URL, eine global/pro-Connection deaktivierte Route, abweichender
    Prefix/Auth oder derselbe Modellname an einer ANDEREN wirksamen
    Connection bleiben dort unsichtbar. Dieser Check liest NUR (`GET
    /openai/config`), mutiert nichts, ruft kein Modell auf.

    Returns True nur, wenn GENAU EINE Connection an `target_url` existiert,
    diese aktiviert ist (Connection- UND globaler `ENABLE_OPENAI_API`-
    Schalter), Token und Modellpin übereinstimmen, Prefix/Auth dem
    erwarteten Vertrag entsprechen, UND keine ANDERE aktivierte Connection
    `model_id` ebenfalls anpinnt. Returns False bei einer bestätigten
    negativen Antwort (lesbar, aber eine Bedingung verletzt). Returns
    `None`, wenn der Check selbst nicht lesbar beantwortet wurde (Netzwerk-/
    Parse-Fehler) -- nicht prüfbar, NICHT als "nicht verbunden" werten.
    """
    import urllib.request
    import urllib.error

    try:
        req = urllib.request.Request(
            f"{owui_url.rstrip('/')}/openai/config",
            method="GET",
            headers={"Authorization": f"Bearer {owui_key}"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200:
                return None
            try:
                data = json.loads(resp.read())
            except json.JSONDecodeError:
                return None
    except (urllib.error.URLError, urllib.error.HTTPError, OSError):
        return None

    if not isinstance(data, dict):
        return None
    if not data.get("ENABLE_OPENAI_API"):
        return False  # globaler Schalter aus -- bestätigt negativ.

    urls = list(data.get("OPENAI_API_BASE_URLS") or [])
    keys = list(data.get("OPENAI_API_KEYS") or [])
    configs = dict(data.get("OPENAI_API_CONFIGS") or {})
    while len(keys) < len(urls):
        keys.append("")

    target_indices = [i for i, u in enumerate(urls) if u == target_url]
    if len(target_indices) != 1:
        return False  # fehlend oder mehrdeutig -- kein Ersttreffer.
    idx = target_indices[0]

    for j, u in enumerate(urls):
        if u == target_url:
            continue
        other_cfg = dict(configs.get(str(j)) or {})
        if other_cfg.get("enable") and model_id in (other_cfg.get("model_ids") or []):
            return False  # derselbe Modellname auch an ANDERER wirksamer Connection.

    own_cfg = dict(configs.get(str(idx)) or {})
    own_key = keys[idx] if idx < len(keys) else ""
    auth_type = own_cfg.get("auth_type")
    prefix_id = own_cfg.get("prefix_id")
    if (
        not own_cfg.get("enable")
        or own_key != api_key
        or model_id not in (own_cfg.get("model_ids") or [])
        or auth_type not in (None, "", "bearer")
        or prefix_id not in (None, "")
    ):
        return False
    return True


def _rewire_preset_base_model(
    repo: Path, cfg: dict, owui_url: str, owui_key: str,
) -> tuple[bool, str]:
    """Stellt das `base_model_id` des Presets auf das LiteLLM-Routing-Modell.

    Ohne diesen Schritt zeigt das Preset weiterhin auf `anthropic/claude-
    sonnet-4.6` direkt → OWUI routet über OpenRouter ohne LiteLLM →
    kein Caching → User zahlt ~10× pro Turn. Diese Funktion macht den
    dritten Browser-Klick aus der alten Setup-Anleitung obsolet.

    Idempotent: prüft erst den aktuellen Wert; nur Update bei Drift.
    Multi-Variant: rewired ALLE cache=True-Varianten auf ihr jeweiliges
    litellm_routing-Modell. cache=False-Varianten (z.B. DeepSeek) bleiben
    unberührt — die sollen direkt über OpenRouter laufen.
    Returns (ok, message) — ok=True nur wenn ALLE betroffenen Presets sitzen.
    """
    client = APIClient(owui_url, owui_key)
    cache_variants = [
        (vk, v) for vk, v in cfg["variants"].items() if v.get("cache")
    ]
    if not cache_variants:
        return True, "Keine cache=True-Variante — kein Rewire nötig."

    msgs: list[str] = []
    all_ok = True
    for vk, v in cache_variants:
        preset_id = v["preset_id"]
        routing_model = v.get("litellm_routing") or _litellm_routing_model_id(repo, cfg)
        preset = client.get_model(preset_id)
        if preset is None:
            all_ok = False
            msgs.append(f"'{vk}': Preset '{preset_id}' nicht gefunden — Setup zuerst.")
            continue
        if preset.get("base_model_id") == routing_model:
            msgs.append(f"'{vk}': bereits auf `{routing_model}`.")
            continue
        form = {
            "id": preset.get("id", preset_id),
            "base_model_id": routing_model,
            "name": preset.get("name", v["preset_name"]),
            "meta": preset.get("meta", {}),
            "params": preset.get("params", {}),
            "is_active": preset.get("is_active", True),
        }
        ok, action = client.upsert_model(form)
        if not ok:
            all_ok = False
            msgs.append(
                f"'{vk}': Update fehlgeschlagen (action={action}) — manuell: "
                f"Workspace → Models → '{preset.get('name', preset_id)}' → Base `{routing_model}`."
            )
            continue
        verify = client.get_model(preset_id)
        if not verify or verify.get("base_model_id") != routing_model:
            all_ok = False
            msgs.append(
                f"'{vk}': Update lief, aber Re-GET zeigt "
                f"{verify.get('base_model_id') if verify else 'None'} — manuell prüfen."
            )
            continue
        msgs.append(f"'{vk}': zeigt jetzt auf `{routing_model}`.")
    return all_ok, " | ".join(msgs)


def _cache_probe_requested(opts: dict) -> bool:
    """Ob der kostenpflichtige 2-Call-Cache-Test (Schritt 7 in
    `run_install_litellm`) laufen soll. Default AUS (PF2) — eine explizite,
    kostenbenannte Wahl per `opts["cache_probe"]` (CLI `--cache-probe`) ODER
    `ZEITRISS_LITELLM_CACHE_PROBE=1` schaltet ihn ein. Der Normalpfad
    (`launcher.py:action_install` → `run_install_litellm(repo, load_cfg())`,
    kein `opts`) setzt keines von beidem → 0 generative POSTs."""
    if opts.get("cache_probe"):
        return True
    return os.environ.get("ZEITRISS_LITELLM_CACHE_PROBE", "").strip() == "1"


def run_install_litellm(repo: Path, cfg: dict, opts: Optional[dict] = None) -> None:
    """Install + start LiteLLM proxy for Anthropic prompt caching.

    Schritte:
      1. Docker verfügbar?
      2. OpenRouter-Key holen (Env oder Abfrage).
      3. Master-Key erzeugen (falls noch keiner in .env ist).
      4. .env schreiben (chmod 600, gitignored).
      5. `docker compose up -d` für den Proxy.
      6. Health-Check abwarten.
      7. 2-Call-Cache-Test gegen den Proxy.
      8. OpenWebUI-Connection auf http://localhost:<litellm.port> anlegen/aktualisieren
         (idempotent, via `/openai/config/update`).
      9. Preset-Base-Modell auf LiteLLM-Routing-Modell rewiren (sonst
         routet OWUI weiter über OpenRouter direkt = kein Caching).

    Idempotent: Läuft mehrfach ok, erzeugt keinen Doppel-Container.
    """
    opts = opts or {}
    project = cfg["project"]
    # Container-Name folgt der Repo-Konvention (docker-compose.litellm.yml:
    # container_name: litellm-<project>). Aus project abgeleitet und via
    # LITELLM_CONTAINER_NAME in die generierte .env geschrieben — die YAML
    # templated darauf, damit Fehlertexte UND der echte Container in jeder
    # Blaupause-Kopie übereinstimmen (siehe .env-Schreibschritt unten).
    litellm_container = f"litellm-{_docker_slug(project)}"
    # Routing-Modell früh berechnen: der Cache-Test (Schritt 7) braucht es
    # bereits, nicht erst beim Connection-Rewire (Schritt 8).
    routing_model = _litellm_routing_model_id(repo, cfg)
    # Port aus setup.json (litellm.port), Default 4000. setup.py nutzt ihn für
    # alle eigenen Calls + die OWUI-Connection-URL. Wird zusätzlich als
    # LITELLM_PORT in die .env geschrieben — docker-compose.litellm.yml
    # templated ports/--port/Healthcheck darauf, kein manuelles YAML-Edit
    # mehr nötig (siehe .env-Schreibschritt unten).
    litellm_port = int((cfg.get("litellm") or {}).get("port", 4000))
    litellm_base = f"http://127.0.0.1:{litellm_port}"

    print_header(f"{project} — LiteLLM-Proxy einrichten")

    lite_dir = repo / "scripts" / "litellm"
    if not lite_dir.is_dir():
        print_error(f"Erwartetes Verzeichnis fehlt: {lite_dir}")
        print_info("Ist das Repo vollständig ausgecheckt?")
        sys.exit(1)

    compose_file = lite_dir / "docker-compose.litellm.yml"
    env_file = lite_dir / ".env"
    env_example = lite_dir / ".env.example"
    if not compose_file.is_file() or not env_example.is_file():
        print_error("docker-compose.litellm.yml oder .env.example fehlen im Repo.")
        sys.exit(1)

    # 1. Docker verfügbar?
    import subprocess
    try:
        subprocess.run(
            ["docker", "compose", "version"],
            check=True, capture_output=True, timeout=10,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        print_error(
            "Docker (mit Compose-Plugin) nicht verfügbar. "
            "LiteLLM läuft als Docker-Container, ohne Docker geht es nicht.\n"
            "Installation: https://docs.docker.com/engine/install/"
        )
        sys.exit(1)
    print_ok("Docker verfügbar.")

    # 2. + 3. Keys besorgen
    existing = _read_env_file(env_file)

    or_key = (
        os.environ.get("OPENROUTER_API_KEY")
        or existing.get("OPENROUTER_API_KEY")
        or ""
    )
    if not or_key or or_key.startswith("sk-or-v1-REPLACE") or or_key == "":
        if opts.get("assume_yes"):
            print_error(
                "OPENROUTER_API_KEY nicht gesetzt (Env + .env leer) und "
                "--yes aktiv. Bitte erst `export OPENROUTER_API_KEY=sk-or-...` "
                "oder .env vorab anlegen."
            )
            sys.exit(1)
        try:
            # F1-2 (03_F1_AUFTRAG.md §F1-2: "einmalige VERDECKTE Eingabe des
            # externen OpenRouter-Keys"): vorher `input()` -- der Key stand
            # beim Tippen im Klartext im Terminal. `getpass` ist bereits das
            # Muster für den OpenWebUI-API-Key (s. scripts/launcher.py
            # action_install). Persistierung/Wiederverwendung über die .env
            # oben bleibt unverändert; nur die Eingabe wird verdeckt.
            or_key = getpass("OpenRouter-API-Key (sk-or-..., Eingabe ist unsichtbar): ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            print_error("Abgebrochen.")
            sys.exit(1)
        if not or_key.startswith("sk-or-"):
            print_error("Das sieht nicht nach einem OpenRouter-Key aus. Erwartet: sk-or-...")
            sys.exit(1)

    master_key = existing.get("LITELLM_MASTER_KEY") or ""
    if not master_key or master_key.startswith("sk-litellm-REPLACE"):
        import secrets
        master_key = "sk-litellm-" + secrets.token_urlsafe(32)
        print_ok("LiteLLM-Master-Key generiert (zufällig, 32 Byte).")
    else:
        print_info("Bestehender LiteLLM-Master-Key in .env wird weiter genutzt.")

    # 4. .env feldweise erhaltend schreiben (WP1b, Aufrufer 3: vorher ein
    # 4-Feld-Rewrite, der jede andere Zeile in der Datei verworfen hätte —
    # jetzt derselbe `_update_env_file_preserving`-Helfer wie
    # `action_install`/`action_rekeys` in launcher.py). Templaten von
    # container_name/ports/--port/Healthcheck in docker-compose.litellm.yml
    # via Compose-Interpolation (${VAR:-default}) — macht Blaupause-Forks/
    # Mehr-Instanz-Betrieb kollisionsfrei, ohne die YAML manuell anzufassen.
    if not env_file.is_file():
        env_file.write_text(
            "# Generiert von scripts/setup.py --install-litellm\n"
            "# Diese Datei enthält Secrets — bitte nicht committen.\n",
            encoding="utf-8",
        )
    env_ok = _update_env_file_preserving(
        env_file,
        {
            "OPENROUTER_API_KEY": or_key,
            "LITELLM_MASTER_KEY": master_key,
            "LITELLM_CONTAINER_NAME": litellm_container,
            "LITELLM_PORT": str(litellm_port),
        },
    )
    if not env_ok:
        print_error(f"{env_file} konnte nicht geschrieben werden — Abbruch.")
        sys.exit(1)
    print_ok(f".env geschrieben ({env_file}).")

    # 5. Container starten
    # WICHTIG: `-p <projektname>` erzwingen. Ohne expliziten Projektnamen
    # leitet Compose ihn vom Parent-Ordner ab — und der heißt bei JEDEM
    # Bausatz `litellm` (scripts/litellm/). Folge: alle Repos teilen sich das
    # Compose-Projekt `litellm`, und jeder `up -d` ersetzt den Service des
    # vorherigen Repos und reißt dessen Container ab (nur der letzte überlebt).
    # Der eindeutige Container-Name allein reicht NICHT — das Projekt muss
    # eindeutig sein. Siehe Vorfall 2026-06-10.
    print_info("Starte LiteLLM-Container...")
    try:
        res = subprocess.run(
            [
                "docker", "compose",
                "-p", litellm_container,
                "-f", str(compose_file),
                "--env-file", str(env_file),
                "up", "-d",
            ],
            capture_output=True, text=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        print_error("docker compose up hing >120s fest — bitte manuell prüfen.")
        sys.exit(1)
    if res.returncode != 0:
        print_error(f"docker compose up fehlgeschlagen:\n{res.stderr}")
        sys.exit(1)
    print_ok("Container gestartet.")

    # 6. Health-Check
    import urllib.request
    import urllib.error
    print_info("Warte auf LiteLLM-Health-Endpoint (max. 60 s)...")
    healthy = False
    for i in range(30):
        time.sleep(2)
        try:
            req = urllib.request.Request(f"{litellm_base}/health/liveness")
            with urllib.request.urlopen(req, timeout=3) as resp:
                if resp.status == 200:
                    healthy = True
                    break
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
            continue
    if not healthy:
        print_error(
            "LiteLLM antwortet nach 60 s nicht auf /health/liveness.\n"
            f"Logs prüfen: docker logs {litellm_container}"
        )
        sys.exit(1)
    print_ok(f"LiteLLM erreichbar auf {litellm_base}.")

    # 7. 2-Call-Cache-Test — opt-in, kostenbenannt (PF2: vorher bedingungslos
    # im Normalpfad; jeder `launcher.py`-Install-Lauf (Menü [1], Zeile ~779)
    # löste dabei bis zu zwei echte, kostenpflichtige POST
    # /v1/chat/completions gegen OpenRouter aus — ohne das explizit zu sagen.
    # Default jetzt AUS: Healthcheck (Schritt 6) + Auto-Wire/Model-List
    # (Schritt 8+9, alles GET/idempotente Updates) laufen unabhängig davon
    # weiter; nur dieser generative Call ist eine bewusste Wahl.
    cache_probe = _cache_probe_requested(opts)
    if not cache_probe:
        print_info(
            "Cache-Test übersprungen (Default) — er würde zwei echte, "
            "kostenpflichtige Chat-Calls an OpenRouter senden, nur um das "
            "Caching zu verifizieren. Health-Check, Live-Auth, Modell-Liste "
            "und KB-Retrieval laufen unabhängig davon per GET weiter.\n"
            "  Bewusst aktivieren: --cache-probe oder "
            "ZEITRISS_LITELLM_CACHE_PROBE=1 (optionale, kostenbenannte Liveprobe)."
        )
    else:
        print_info("Prüfe Prompt-Caching mit Mini-Test (zwei identische, kostenpflichtige Calls)...")
        big_system = "You are a concise assistant. " * 400  # ~2000 Tokens
        test_body = json.dumps({
            "model": routing_model,
            "messages": [
                {"role": "system", "content": big_system},
                {"role": "user", "content": "Say only: OK"},
            ],
            "temperature": 0.1,
            "max_tokens": 8,
        }).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {master_key}",
            "Content-Type": "application/json",
        }

        def _call() -> Optional[dict]:
            try:
                req = urllib.request.Request(
                    f"{litellm_base}/v1/chat/completions",
                    data=test_body, headers=headers, method="POST",
                )
                with urllib.request.urlopen(req, timeout=120) as resp:
                    return json.loads(resp.read())
            except (urllib.error.URLError, urllib.error.HTTPError,
                    ConnectionError, TimeoutError, json.JSONDecodeError) as exc:
                print_warn(f"Cache-Test-Call fehlgeschlagen: {exc}")
                return None

        call1 = _call()
        if call1 is None:
            print_warn(
                "Cache-Test nicht möglich — Container läuft aber. "
                "Häufige Ursachen: OpenRouter-Credits leer, OpenRouter-Privacy "
                "blockiert den Anthropic-Provider, falscher Key."
            )
        else:
            time.sleep(3)
            call2 = _call()
            if call2:
                usage2 = call2.get("usage", {}) or {}
                cached = (usage2.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                if cached and cached > 0:
                    print_ok(
                        f"Prompt-Caching aktiv: {cached} Tokens aus Cache in Call 2. "
                        f"Ersparnis pro Folge-Turn ~90 %."
                    )
                else:
                    print_warn(
                        "Caching-Check neutral: Call 2 hat keine `cached_tokens` > 0 "
                        "gemeldet. Kann an OpenRouter-Routing liegen. "
                        "Privacy-Settings auf openrouter.ai prüfen."
                    )

    # 8 + 9. Auto-Wire: OpenWebUI-Connection + Preset-Base-Modell setzen.
    # WP-N2-1a: ausgelagert nach `ensure_litellm_autowire`, damit derselbe
    # idempotente Check-Code auch dann läuft, wenn `launcher.py:action_install`
    # bereits einen passenden laufenden Container vorfindet (kein zweites
    # Setupmotor -- ein Aufrufer mehr für denselben Helfer).
    ensure_litellm_autowire(repo, cfg)


def ensure_litellm_autowire(repo: Path, cfg: dict) -> bool:
    """Idempotenter Auto-Wire-/Connection-Check: OpenWebUI-Connection auf den
    LiteLLM-Proxy + Preset-Rewire auf das Routing-Modell, inkl. bestätigter
    Modellsichtbarkeit (WP-N2-1a/1c).

    Eigenständig aufrufbar -- nicht nur als Tail von `run_install_litellm`.
    `launcher.py:action_install` ruft dies AUCH, wenn `_litellm_ok()` schon
    einen laufenden passenden Container meldet: ein laufender Container ist
    nur ein Komponentenhinweis (der Prozess existiert), kein Beleg für eine
    funktionierende OWUI<->LiteLLM-Connection/Route. Diese Funktion dupliziert
    eine bereits korrekt verbundene Route NICHT -- die Connection-/Rewire-
    Checks darunter sind selbst idempotent (s. `_ensure_owui_litellm_connection`
    + `_rewire_preset_base_model`: beide prüfen den Live-Zustand vor jedem
    Schreib-Call).

    Liest den LiteLLM-Master-Key aus der bestehenden `scripts/litellm/.env`
    (KEIN neuer Secret-Store) -- fehlt die Datei/der Key (z.B. LiteLLM nie
    installiert), bricht der Connection-Schritt sauber mit einer Warnung ab,
    statt zu raten oder leer zu verbinden.

    Returns True nur, wenn Connection + Preset-Rewire + Modellsichtbarkeit
    ALLE DREI bestätigt sind ("live verkabelt"); sonst False (Caller/diese
    Funktion selbst druckt die granularen fehlenden Schritte).
    """
    project = cfg["project"]
    routing_model = _litellm_routing_model_id(repo, cfg)
    litellm_port = int((cfg.get("litellm") or {}).get("port", 4000))
    litellm_container = f"litellm-{_docker_slug(project)}"
    env_file = repo / "scripts" / "litellm" / ".env"
    master_key = _read_env_file(env_file).get("LITELLM_MASTER_KEY") or ""

    print()
    print_info("Verknüpfe OpenWebUI mit dem LiteLLM-Proxy…")
    _auto_load_owui_env()
    owui_url = (
        os.environ.get("OPENWEBUI_URL")
        or cfg.get("url")
        or "http://localhost:8080"
    ).rstrip("/")
    owui_key = os.environ.get("OPENWEBUI_API_KEY", "").strip()

    # Pro Step ein Bool, damit der Manual-Fallback weiter unten weiss,
    # welcher Schritt noch übrig ist. (Critic-Befund: voller Fallback nach
    # teilweisem Erfolg = User legt eine zweite, doppelte Connection an.)
    ok_conn = False
    ok_rewire = False
    # WP-N2-1c: Sichtbarkeit ist jetzt Teil der Abschlusslage, nicht nur
    # eine Warnung -- Default False, bis `_wait_for_owui_model_visible`
    # sie tatsächlich bestätigt.
    visible = False
    # WP-N4-1 P4: tri-state wie `visible`, aber NICHT dieselbe Aussage --
    # das ist der nichtgenerative Check der eigenen Route, nicht das
    # aggregierte Listing. None = (noch) nicht geprüft/nicht erreicht.
    route_check: Optional[bool] = None

    if not master_key:
        print_warn(
            f"Kein LITELLM_MASTER_KEY in {env_file} gefunden -- Auto-Verknüpfung "
            "übersprungen. Menü [1]/--install-litellm schreibt die .env zuerst."
        )
    elif not owui_key:
        print_warn(
            "Kein OPENWEBUI_API_KEY in der Umgebung — Auto-Verknüpfung übersprungen.\n"
            "Setup [1] oder Menü [5] API-Keys ändern füllt den Wert; danach Menü [4] für Sync."
        )
    else:
        # Enge Exception-Filter: erwartete Klassen für Netzwerk/JSON/Config.
        # Alle anderen (KeyError in setup.json etc.) lassen wir hochlaufen —
        # die sollen den User wachrütteln, nicht in Manual-Fallback verschwinden.
        import urllib.error
        try:
            ok_conn, msg_conn = _ensure_owui_litellm_connection(
                owui_url, owui_key, master_key, project, litellm_port,
            )
            if ok_conn:
                print_ok(f"OpenWebUI-Connection: {msg_conn}")
            else:
                print_warn(f"OpenWebUI-Connection: {msg_conn}")
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, json.JSONDecodeError) as exc:
            print_warn(
                f"OpenWebUI-Connection-Update fehlgeschlagen: {exc.__class__.__name__}: {exc}"
            )

        # Race-Fix: nach Connection-Update muss OWUI intern die LiteLLM-
        # Modell-Liste pollen, bevor `routing_model` als gültige
        # base_model_id akzeptiert wird. Auf langsamen Hosts kann das
        # ein paar Sekunden dauern.
        if ok_conn:
            visible = _wait_for_owui_model_visible(
                owui_url, owui_key, routing_model, max_wait_s=6.0,
            )
            if not visible:
                print_warn(
                    f"Modell `{routing_model}` taucht noch nicht in OpenWebUIs Modell-Liste auf. "
                    "Versuche den Preset-Rewire trotzdem; bei Fehlschlag in 10s nochmal."
                )

        try:
            ok_rewire, msg_rewire = _rewire_preset_base_model(
                repo, cfg, owui_url, owui_key,
            )
            if ok_rewire:
                print_ok(f"Preset-Rewire: {msg_rewire}")
            else:
                print_warn(f"Preset-Rewire: {msg_rewire}")
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, json.JSONDecodeError) as exc:
            print_warn(
                f"Preset-Rewire fehlgeschlagen: {exc.__class__.__name__}: {exc}"
            )

        # WP-N4-1 P4: die Fertigmeldung braucht einen tatsächlichen
        # nichtgenerativen Check der EIGENEN Route aus dem OWUI-Kontext --
        # Pin/aggregiertes `/api/models`-Listing (`visible` oben) allein
        # genügt nicht, weil die Connection selbst `model_ids`-Pins setzt
        # (s. `_ensure_owui_litellm_connection`), die das Listing fuellen
        # koennen, OHNE dass die Route tatsaechlich traegt.
        if ok_conn and ok_rewire:
            target_url = f"http://{_owui_litellm_target_host(project)}:{litellm_port}/v1"
            try:
                route_check = _verify_owui_connection_route(
                    owui_url, owui_key, target_url, master_key, routing_model,
                )
            except Exception:
                route_check = None

    print()
    print_header("LiteLLM-Proxy läuft.")
    print()
    # WP-N2-1c: "live verkabelt" braucht ALLE DREI -- Connection, Rewire UND
    # bestätigte Modellsichtbarkeit. Vorher ignorierte `auto_wired` die
    # Sichtbarkeit komplett (nur eine Warnung ohne Konsequenz) -- ein Preset,
    # das auf ein Modell zeigt, das OWUI noch nicht in seiner Modell-Liste
    # hat, ist nicht bestätigt "live", auch wenn Connection+Rewire-API-Calls
    # technisch durchliefen.
    # WP-N4-1 P4/WP-N5-1c: "live verkabelt" braucht den nichtgenerativen
    # `route_check` (eigene Route, EIGENER OWUI-Backend-Kontext, jetzt
    # zusätzlich auf das konkret benötigte Modell geprüft) GEMEINSAM MIT
    # der weiterhin erforderlichen OWUI-Sichtbarkeit (`visible`, s.
    # WP-N2-1c). `route_check` allein beweist nur, dass OWUI die Ziel-URL
    # erreicht und das Modell dort listet -- NICHT, dass OWUI dasselbe
    # Modell auch selbst in seinem eigenen `/api/models`-Listing anbietet
    # (das ist, was der Nutzer im Terminalspiel/Browser-Chat auswählen
    # kann). Die Connection setzt eigene `model_ids`-Pins, die `visible`
    # füllen können, ohne dass die Route trägt -- und umgekehrt kann die
    # Route tragen, während OWUI das Modell (noch) nicht gelistet hat.
    # Beide Bedingungen bleiben daher eigenständig geführt (`is True`
    # statt nur truthy, damit ein None NICHT als falsches "nicht
    # verbunden"/"verbunden" in die Fertigmeldung einfliesst).
    auto_wired = bool(ok_conn and ok_rewire and visible is True and route_check is True)
    visibility_note = (
        f" (aggregiertes Listing: `{routing_model}` {'sichtbar' if visible is True else 'nicht sichtbar' if visible is False else 'nicht pruefbar'}.)"
    )
    if auto_wired:
        print_ok(
            f"Cache ist live verkabelt: Preset → `{routing_model}` → LiteLLM → OpenRouter.\n"
            "  Der nichtgenerative Routecheck der eigenen Connection war erfolgreich.\n"
            "  Nichts mehr zu klicken — der normale Weg ist jetzt das Terminalspiel "
            f"[M] im {project}-Starter. Der Browser-Chat ist optional (Menü [3])."
            f"{visibility_note}"
        )
    elif ok_conn and ok_rewire and route_check is True and visible is not True:
        # WP-N5-1c: reinstanziiert den N2-Gegenfall (WP-N2-1c), den die
        # N4-Routecheck-Einführung aus der Erfolgsvoraussetzung entfernt
        # hatte -- der nichtgenerative Routecheck bestätigt zwar die
        # eigene Verbindung UND das benötigte Modell beim Zielbackend,
        # aber OWUIs eigenes aggregiertes Modell-Listing bestätigt das
        # Modell (noch) nicht als sichtbar. Das ist weder "fertig
        # verbunden" noch "ein fehlender Konfig-Schritt", also ein
        # eigener, ehrlicher Zwischenstand.
        print_warn(
            f"Connection + Preset-Rewire sind gesetzt, der nichtgenerative Routecheck "
            f"zur eigenen Verbindung war erfolgreich, aber `{routing_model}` ist in "
            "OpenWebUIs Modell-Liste noch nicht als sichtbar bestätigt -- daher (noch) "
            "nicht als 'live verkabelt' gemeldet, keine behauptete externe "
            f"Modellantwort.{visibility_note} In ein paar Sekunden Menü [6] Diagnose "
            "erneut prüfen; Connection/Rewire selbst müssen dafür nicht wiederholt werden."
        )
    elif ok_conn and ok_rewire and route_check is False:
        # Konfiguriert (beide API-Calls liefen durch), UND der Routecheck
        # kam zu einer klaren (negativen) Antwort -- das ist weder "fertig
        # verbunden" noch nur "ein fehlender Konfig-Schritt", also ein
        # eigener, ehrlicher Zwischenstand statt einer Erfolgsmeldung oder
        # einer Anleitung zum Wiederholen bereits erledigter Schritte.
        print_warn(
            f"Connection + Preset-Rewire sind gesetzt, aber der nichtgenerative "
            f"Routecheck zur eigenen Verbindung ist bestätigt fehlgeschlagen -- die "
            "Route trägt noch nicht, auch wenn Konfiguration/Pins das vermuten "
            f"lassen. Keine Fertigmeldung.{visibility_note} In ein paar Sekunden "
            "Menü [6] Diagnose erneut prüfen; Connection/Rewire selbst müssen dafür "
            "nicht wiederholt werden."
        )
    elif ok_conn and ok_rewire and route_check is None:
        # Der Routecheck selbst kam zu KEINER lesbaren Antwort (Netzwerk-/
        # HTTP-/Parse-Fehler) -- das ist unklar/nicht prüfbar, NICHT
        # dasselbe wie eine bestätigte negative Antwort (route_check is
        # False) und erst recht keine Fertigmeldung.
        print_warn(
            f"Connection + Preset-Rewire sind gesetzt, aber der nichtgenerative "
            "Routecheck zur eigenen Verbindung konnte nicht eindeutig beantwortet "
            "werden (OpenWebUI hat während der Prüfung nicht lesbar geantwortet) -- "
            f"unklar/nicht prüfbar, weder 'live verkabelt' noch eine Aussage, dass "
            f"die Route nicht funktioniert.{visibility_note} In ein paar Sekunden "
            "Menü [6] Diagnose erneut prüfen."
        )
    else:
        # Granularer Fallback: nur die Schritte zeigen, die wirklich noch
        # offen sind. Verhindert doppelte Connections, wenn der User
        # einer falschen 3-Klick-Anleitung folgt.
        missing_steps = []
        if not ok_conn:
            missing_steps.append((
                "OpenWebUI-Verbindung zum LiteLLM-Proxy einrichten",
                [
                    f"OpenWebUI öffnen: {owui_url}",
                    "Profil-Icon oben rechts → Einstellungen → Verbindungen",
                    "→ '+ Verbindung hinzufügen' (engl.: '+ Add Connection'):",
                    f"  URL:  http://{_owui_litellm_target_host(project)}:{litellm_port}/v1",
                    f"  Key:  {_mask_secret(master_key)}  (Klartext in scripts/litellm/.env)",
                    f"  Name: LiteLLM ({project} Cache)",
                    "Speichern.",
                ],
            ))
        if not ok_rewire:
            missing_steps.append((
                "Preset auf das LiteLLM-Routing-Modell umstellen",
                [
                    "Im linken Menü: Arbeitsbereich → Modelle",
                    f"(engl.: Workspace → Models) → das/die cache=True-Preset(s) anklicken.",
                    f"Im Preset-Editor: Base-Modell-Dropdown auf `{routing_model}` umstellen → Speichern.",
                ],
            ))

        if missing_steps:
            print(f"  {len(missing_steps)} Schritt(e) noch offen — manuell nachholen:\n")
            for i, (title, steps) in enumerate(missing_steps, 1):
                print(f"  {i}. {title}")
                for step in steps:
                    print(f"     {step}")
                print()
            print("  Danach läuft jeder Chat über LiteLLM → OpenRouter → Anthropic,")
            print("  und der Masterprompt wird gecached. Erwartete Ersparnis: ~90 % auf")
            print("  den Prompt-Anteil jedes Folge-Turns.")
    print()
    print(f"  Master-Key (Fingerprint): {_mask_secret(master_key)}")
    print("  Klartext-Speicher: scripts/litellm/.env (chmod 600).")
    print(f"  Container-Logs:    docker logs {litellm_container}")
    return auto_wired


#: A3-Fix (evidence/INDEPENDENT-GENERAL-REVIEW.md A3, O6-B.B1/B2/B3):
#: Praefix fuer den Herkunftsmarker, den `_auto_load_owui_env()` neben
#: jedem tatsaechlich AUS DER DATEI nachgeladenen Key setzt (Marker-Wert =
#: der geladene Wert selbst, nicht nur ein Flag). Ein spaeterer Aufrufer
#: (`mmo_sim/adapters/factories.py:_maybe_default_local_tokenhost_persona_
#: env`) kann damit unterscheiden "dieser Wert steht nur, weil der GM ihn
#: GERADE aus dem Datei-Altbestand nachgeladen hat" von "hier stand schon
#: VORHER ein echter, bewusst gesetzter Prozessoverride" -- ohne diese
#: Markierung wurde ein vom GM vorab autoloaded alter Cloudwert
#: faelschlich als bewusster Override behandelt (A3, Fall "GM-vorab-
#: autoloaded Dateialtwerte").
_AUTOLOAD_ORIGIN_PREFIX = "_MMO_SIM_AUTOLOADED_ORIGIN__"


def _forget_file_autoload_origin(*keys: str) -> None:
    """Eine neue eigene Aufloesung uebernimmt die Herkunft dieser Felder.

    Nur Prozessmetadaten entfernen, weder Werte noch persistierte Konfiguration.
    Ein alter URL-Marker darf keinen spaeteren lokalen Vollsnapshot entwerten.
    """
    for key in keys:
        os.environ.pop(_AUTOLOAD_ORIGIN_PREFIX + key, None)


def _is_file_autoloaded_and_unmodified(key: str) -> bool:
    """A3-Fix: True nur, wenn der aktuelle Wert von `key` exakt der zuletzt
    von `_auto_load_owui_env()` aus der Datei nachgeladene ist (seitdem von
    niemandem veraendert) -- dann ist er KEIN bewusster Prozessoverride.
    Weicht der aktuelle Wert vom Marker ab (oder fehlt der Marker), ist der
    jetzige Wert ein echter Override (explizit gesetzt oder seitdem
    ueberschrieben) und zaehlt als bewusste Wahl."""
    marker = os.environ.get(_AUTOLOAD_ORIGIN_PREFIX + key)
    return marker is not None and os.environ.get(key) == marker


def _auto_load_owui_env() -> bool:
    """Lade ~/.openwebui_env in os.environ, wenn Keys fehlen.

    Unterstützt beide Formate:
        OPENWEBUI_API_KEY=sk-...      (ohne export)
        export OPENWEBUI_API_KEY=sk-...

    Bestehende Umgebungs-Werte werden NICHT überschrieben — die Env-Datei
    ist Fallback, nicht Override. Fehler werden geschluckt (die Datei ist
    optional).

    Rückgabe: True, wenn mindestens ein Key aus der Datei tatsächlich in
    os.environ geschrieben wurde (Aufrufer kann das nutzen, um sichtbar zu
    machen, dass die effektive Instanz aus dem Fallback-File stammt).

    WP-N2-2c: vorher brach die Funktion sofort mit `return False` ab, sobald
    `OPENWEBUI_API_KEY` schon im Prozess-Env stand -- eine NUR in der Datei
    gespeicherte bewusste Wahl (z.B. `MMO_SIM_PERSONA_CLI`/`_API_*`) wurde
    dann NIE geladen. Jetzt wird die Datei immer gelesen und fehlende Werte
    nachgeladen; bereits gesetzte Prozesswerte werden (wie bisher) NIE
    überschrieben (`not os.environ.get(k)`-Guard unverändert).

    A3-Fix: jeder tatsaechlich aus der Datei nachgeladene Key bekommt
    zusaetzlich seinen eigenen Herkunftsmarker (s. `_AUTOLOAD_ORIGIN_
    PREFIX`/`_is_file_autoloaded_and_unmodified`) -- reine Zusatzinfo, das
    bestehende Rueckgabeverhalten (`bool`) bleibt fuer jeden Aufrufer
    unveraendert."""
    home_env = Path.home() / ".openwebui_env"
    if not home_env.exists():
        return False
    loaded = False
    try:
        # N4-02: derselbe Parservertrag wie `_read_env_file`/
        # `launcher._parse_env_file` (`_read_env_file_with_conflicts` ->
        # `local_model_profile.parse_env_text`) statt einer dritten,
        # unabhaengig gepflegten Kopie derselben export-/Quote-Logik.
        values, _conflicts = _read_env_file_with_conflicts(home_env)
    except OSError:
        # Stumm — wir versuchen unser Bestes; wenn die Datei nicht lesbar ist,
        # fällt das Script gleich auf die normale Env-fehlt-Fehlermeldung zurück.
        return False
    for k, v in values.items():
        if k and v and not os.environ.get(k):
            os.environ[k] = v
            os.environ[_AUTOLOAD_ORIGIN_PREFIX + k] = v
            loaded = True
    return loaded


def _link_outcome_unclear(client) -> bool:
    """U4: `add_file_to_knowledge` reduziert jeden Nicht-200-Ausgang auf
    `False` -- bei `last_add_file_code == 0` kam aber gar KEINE Serverantwort
    an (`APIClient._request` faengt nur `urllib.error.URLError`/`OSError` auf
    0 ab, s. dort). Der Server kann den Link in diesem Fall bereits gesetzt
    haben, bevor die Antwort verlorenging -- ein blinder Delete der neuen
    File-Entity waere dann ein Delete auf bereits gebundenen Inhalt. Ein
    definitiver HTTP-Fehlercode (4xx/5xx) ist dagegen eine echte, vom Server
    bestaetigte Ablehnung -- dort bleibt der Delete weiterhin korrekt."""
    return getattr(client, "last_add_file_code", None) == 0


def complete_orphaned_kb_install(repo: Path, cfg: dict, kb_id: str) -> bool:
    """WP-N3-1b: ERHALTENDE Fortführung für den orphaned-KB-Teilbestand --
    eine eindeutig namensgleiche Knowledge Base existiert bereits (typischer
    Abbruch zwischen KB- und Preset-Anlage in `run_setup`), aber Preset/
    Manifest fehlen. Ergänzt NUR die fehlenden eigenen Teile (Preset-Link,
    Sync-Manifest) über die bestehenden Bausteine (`APIClient.upsert_model`,
    dieselbe Preset-Payload wie `run_setup`, `_save_sync_manifest`) -- legt
    KEINE neue KB an, löscht/ersetzt KEINE vorhandene KB oder Datei. Die
    Connection selbst ergänzt der Caller danach über `ensure_litellm_
    autowire` (gleicher Baustein wie im `installed`-Pfad, WP-N3-1a).

    Returns True nur, wenn JEDE Variante erfolgreich auf die bestehende KB
    verlinkt wurde; False mit gedruckten Details sonst (Caller zeigt dann
    [6] Diagnose / [7] Reset als eigene, nicht vorbelegte Wahl).
    """
    project = cfg["project"]
    _auto_load_owui_env()
    url = (
        os.environ.get("OPENWEBUI_URL")
        or cfg.get("url")
        or "http://localhost:8080"
    ).rstrip("/")
    api_key = os.environ.get("OPENWEBUI_API_KEY", "").strip()
    if not api_key:
        print_error("OPENWEBUI_API_KEY fehlt — Ergänzung abgebrochen.")
        return False

    client = APIClient(url, api_key)
    if not client.check_health():
        print_error(f"OpenWebUI nicht erreichbar unter {url} — Ergänzung abgebrochen.")
        return False

    # ZR-LOCAL-TOKENHOST-N1-01: derselbe Resolver/Vertrag wie `run_setup` --
    # 'hold' haelt sichtbar vor jeder Mutation, 'local' bindet Connection +
    # Preset-Upstream an das lokale Profil statt an Cloud-Defaults.
    provider, local_profile, hold_reason = resolve_model_provider()
    if provider == "hold":
        print_error(f"Lokales Modell-Profil haelt: {hold_reason} — Ergänzung abgebrochen.")
        return False
    local_active = provider == "local"
    if local_active:
        conn_ok, conn_msg = _ensure_owui_local_connection(url, api_key, local_profile)
        if not conn_ok:
            print_error(f"Lokale Connection konnte nicht eingerichtet werden: {conn_msg}")
            return False
        print_ok(f"Lokale Connection: {conn_msg}")

    kb_name = cfg.get("kb_name", f"{project} Wissensspeicher")
    print()
    print_header(f"{project} – Teilbestand ergänzen (vorhandene KB erhalten)")
    print_ok(f"Bestehende Knowledge Base übernommen (ID: {kb_id}) — keine Neuanlage, keine Löschung.")

    mp_path = repo / cfg["masterprompt"]
    if not mp_path.exists():
        print_error(f"Masterprompt nicht gefunden: {cfg['masterprompt']}")
        return False
    system_prompt = mp_path.read_text(encoding="utf-8")
    params = cfg.get("params", {})
    suggestions = [{"content": s} for s in cfg.get("suggestions", [])]

    profile_image_url = ""
    icon_path = repo / "docs" / "gameicon.png"
    if icon_path.exists():
        with open(icon_path, "rb") as img_f:
            b64 = base64.b64encode(img_f.read()).decode()
        profile_image_url = f"data:image/png;base64,{b64}"

    # Gleiche Preset-Payload-Form wie `run_setup`s Preset-Block -- nur das
    # Ziel ist die BESTEHENDE kb_id statt einer frisch angelegten.
    all_ok = True
    for vk in cfg["variants"]:
        v = cfg["variants"][vk]
        if local_active:
            v_base_model = local_profile.model
            v_params = dict(local_payload_overrides(local_profile, role="gm"))
            v_params["system"] = system_prompt
        else:
            v_base_model = variant_base_model(repo, cfg, vk)
            v_reasoning_effort = variant_reasoning_effort(cfg, vk)
            v_params = {
                "system": system_prompt,
                "temperature": params.get("temperature", 0.8),
                "max_tokens": params.get("max_tokens", 64000),
            }
            if v_reasoning_effort:
                v_params["reasoning_effort"] = v_reasoning_effort
        payload = {
            "id": v["preset_id"],
            "name": v["preset_name"],
            "base_model_id": v_base_model,
            "meta": {
                "description": v.get("preset_description", cfg.get("preset_description", "")),
                "profile_image_url": profile_image_url,
                "capabilities": LOCAL_TEXT_ONLY_CAPABILITIES if local_active else variant_capabilities(cfg, vk),
                "knowledge": [
                    {"id": kb_id, "name": kb_name, "type": "collection"}
                ],
                "suggestion_prompts": suggestions,
            },
            "params": v_params,
        }
        success, action = client.upsert_model(payload)
        if success:
            print_ok(f"Preset {action} und an bestehende KB verlinkt: {v['preset_name']} (Variante '{vk}')")
        else:
            print_error(f"Preset für Variante '{vk}' konnte nicht ergänzt werden.")
            all_ok = False

    # WP-N4-1 P2: fehlende Wissensdateien tatsächlich ergänzen statt nur
    # anzunähern. Echte KB-Zugehörigkeit wird -- wie im normalen `run_sync`-
    # Delta-Check oben -- über `list_files()` gefiltert nach
    # `meta.collection_name == kb_id` bestimmt. NICHT über `GET
    # /knowledge/{id}` (liefert `files` auf mehreren OpenWebUI-Versionen
    # null/leer) und NICHT über einen globalen Dateinamen-Match (der würde
    # eine gleichnamige Datei EINER ANDEREN KB auf einer geteilten Instanz
    # fälschlich als "schon in dieser KB" ausweisen).
    kb_files = discover_knowledge_files(repo, cfg)
    # WP-N5-1b/WP-N6-1b: `list_files()` wirft im echten Betrieb praktisch nie
    # (jeder HTTP-/Parse-Fehler/abgebrochene Pagination landet schon dort als
    # leere/formfalsche/abgebrochene Seite -- der `try/except` unten ist nur
    # ein Netz für exotische Doubles, kein echter Fehlerpfad). Der ECHTE
    # Fehlerpfad ist der `last_files_complete`-Marker (s. `list_files`-
    # Docstring): ein HTTP-Fehler auf irgendeiner Seite, ein formfalscher
    # Körper oder eine vor Erreichen von `total` abgebrochene Pagination
    # lässt ihn False -- das ist KEINE bestätigte (Teil-)Vollständigkeit und
    # darf NICHT wie eine echte, abschließend gelesene Liste behandelt
    # werden (sonst fehlklassifiziert der Namensabgleich unten ALLE
    # `kb_files` als "nicht in der KB" und laedt sie blind hoch). Default
    # True (Doubles ohne dieses Attribut -> altes Verhalten unverändert).
    try:
        all_files = client.list_files()
    except Exception as e:
        print_error(
            f"Dateibestand von OpenWebUI nicht lesbar ({e.__class__.__name__}: {e}) — "
            "Ergänzung abgebrochen, keine Uploads ausgelöst. Erneut [1] ausführen, "
            "wenn OpenWebUI wieder zuverlässig antwortet."
        )
        return False
    if not isinstance(all_files, list):
        print_error(
            "Dateibestand von OpenWebUI unklar (kein lesbares Listenergebnis) — "
            "Ergänzung abgebrochen, keine Uploads ausgelöst."
        )
        return False
    files_complete = getattr(client, "last_files_complete", True)
    if not files_complete:
        print_error(
            "Dateibestand von OpenWebUI unvollständig/unklar gelesen (HTTP-Fehler, "
            "formfalscher Körper oder abgebrochene Pagination auf einer der Seiten) — "
            "Ergänzung abgebrochen, keine Uploads ausgelöst. Erneut [1] ausführen, "
            "wenn OpenWebUI wieder zuverlässig antwortet."
        )
        return False
    in_kb_by_name: dict[str, str] = {}
    in_kb_hash_by_name: dict[str, str] = {}
    for f in all_files:
        if not isinstance(f, dict):
            continue
        if (f.get("meta") or {}).get("collection_name") != kb_id:
            continue
        fname, fid = f.get("filename"), f.get("id")
        if fname and fid:
            in_kb_by_name[fname] = fid
            # WP-N7-A1: Pro-Datei-Content-Hash (SHA-256) mitführen -- OWUI
            # liefert ihn als `meta.file_hash` (bei fertig verarbeiteten
            # Dateien auch top-level `hash`), am laufenden v0.11.3-Backend
            # verifiziert. Das ist die EINZIGE belastbare Quelle, um GENAU
            # diese `fid` inhaltlich zu bestätigen (statt aus dem collection-
            # weiten Duplicate-Status zu raten). Fehlt er -> None -> Fallback
            # auf erhaltenden Halt unten.
            fmeta = f.get("meta") or {}
            in_kb_hash_by_name[fname] = fmeta.get("file_hash") or f.get("hash")

    # Manifest NUR aus bestätigten eigenen Zuordnungen -- entweder von uns
    # gerade tatsächlich hochgeladen (`do_upload_file`) UND verlinkt
    # (`add_file_to_knowledge`). Kein ungeprüfter Namensmatch, keine
    # Synchronitätsbehauptung für eine fehlgeschlagene Ergänzung.
    confirmed: dict[str, dict] = {}
    upload_failures: list[str] = []
    for fp in kb_files:
        existing_fid = in_kb_by_name.get(fp.name)
        if existing_fid:
            # WP-N7-A1: GENAU die eigene `existing_fid` inhaltlich bestätigen
            # -- über den pro-Datei gebundenen OWUI-Content-Hash
            # (`meta.file_hash`/`hash` = SHA-256, am laufenden v0.11.3-Backend
            # verifiziert), NICHT über den collectionweiten Duplicate-Status.
            existing_hash = in_kb_hash_by_name.get(fp.name)
            local_sha = _file_sha256(fp)
            if existing_hash and existing_hash == local_sha:
                # Der bereits verlinkte Altbestand TRÄGT nachweislich (gleicher
                # SHA-256) den lokalen Inhalt -> bestätigt korrekt, kein Ersatz,
                # kein Upload. Schließt den häufigen "schon korrekt"-Fall einer
                # orphaned KB (aus abgebrochenem Vorlauf) sauber ab -- der
                # normale unterstützte Erfolgsfall bleibt abschließbar.
                confirmed[fp.name] = {"md5": _file_md5(fp), "file_id": existing_fid}
                print_ok(
                    f"Unverändert: {fp.name} — Inhalt der bereits verlinkten Datei "
                    f"({existing_fid[:12]}…) per Content-Hash bestätigt identisch."
                )
                continue
            # Ab hier: der Content-Hash unterscheidet sich NACHWEISLICH
            # (`existing_hash != local_sha`) ODER ist nicht verlässlich lesbar
            # (`existing_hash` fehlt). In beiden Fällen ist `existing_fid` NICHT
            # als "trägt den lokalen Inhalt" bestätigt.
            #
            # WP-N6-1b: eine gleichnamige Datei IN DIESER KB ist KEIN
            # bestätigter Inhaltsabgleich -- die orphaned KB hat per
            # Definition KEIN Manifest (sonst wäre sie nicht "orphaned"),
            # ihr Inhalt kann älter/abweichend sein als die lokale Datei.
            # Ein lokaler Sollhash allein bescheinigt keinen bestätigten
            # Remote-Inhalt (Hashabgleich oben nutzt die ECHTE Remote-Quelle).
            #
            # VORHER (WP-N5-1b, jetzt korrigiert): entlinken+löschen VOR dem
            # Upload, UNBEDINGT -- Rückgaben von remove/delete ignoriert. Bei
            # Erfolg ging die korrekte alte ID verloren (unnötig, wenn der
            # Inhalt eh identisch war); scheiterte der Upload NACH dem
            # Löschen, war der korrekte alte Inhalt ersatzlos weg.
            #
            # JETZT: erhaltende Reihenfolge, die OpenWebUIs dokumentierte
            # Duplicate-Content-Eigenschaft als Orakel nutzt (setup.py
            # ~3310/`run_sync`: "400: Duplicate content detected", wenn eine
            # inhaltsgleiche Datei noch in der KB hängt). Die ALTE Datei
            # bleibt zunächst unangetastet; wir laden den lokalen Inhalt
            # separat hoch und versuchen ihn an dieselbe KB zu linken,
            # WÄHREND die alte Version noch hängt:
            #   - Link gelingt -> Inhalt war NICHT identisch (sonst hätte
            #     OpenWebUI den Link verweigert) -> neuer Inhalt ist jetzt
            #     bestätigt verlinkt, ERST JETZT ist das Entfernen der alten
            #     Version sicher (kein Verlust möglich, Ersatz ist schon da).
            #     N7-A2: die realen remove_file_from_knowledge/delete_file-
            #     Rückgaben werden jetzt ausgewertet statt verworfen -- ein
            #     fehlgeschlagenes UNLINK bleibt sichtbar+unbestätigt (s.u.).
            #   - Link scheitert MIT der dokumentierten Duplicate-Signatur
            #     (`last_add_file_duplicate`) -> N7-A1-KORREKTUR: das ist
            #     KEINE Bestätigung, dass GENAU `existing_fid` den lokalen
            #     Inhalt trägt. OWUIs Duplicate-Check (retrieval.py:1666-1685)
            #     ist COLLECTION-WEIT nach Content-Hash und vergleicht nur
            #     "existing_file_id != NEUE file_id" -- jeder Treffer gegen
            #     IRGENDEINE bereits indizierte Datei der Collection löst ihn
            #     aus, nicht nur ein Treffer gegen existing_fid. Die 400-
            #     Antwort (knowledge.py:1477-1482) nennt keine file_id. Ohne
            #     einen belegten Pro-Datei-Hash (files.py exponiert keinen
            #     client-sichtbaren Hash in der gebundenen Quelle) bleibt die
            #     Zuordnung zu existing_fid UNBESTÄTIGT -- erhaltender Halt:
            #     existing_fid bleibt unangetastet, aber NICHT verbucht, der
            #     ungenutzte Zweit-Upload wird verworfen.
            #   - Link scheitert OHNE Duplicate-Signatur (echter Fehler) ->
            #     unklar, ob der Inhalt wirklich übereinstimmt -- alte Datei
            #     bleibt unangetastet, aber NICHT als bestätigt verbucht
            #     (sichtbare Unvollständigkeit statt stiller Erfolgsmeldung).
            # In KEINEM Zweig wird der bestätigte Altbestand vor einem
            # bestätigten Ersatz angefasst.
            new_file_id = client.do_upload_file(fp)
            if not new_file_id:
                print_error(
                    f"Upload fehlgeschlagen: {fp.name} — bereits verlinkter Altbestand "
                    f"({existing_fid[:12]}…) bleibt unangetastet, aber unbestätigt. "
                    "KB bleibt unvollständig."
                )
                upload_failures.append(fp.name)
                all_ok = False
                continue
            # UPD-1: Readiness VOR dem Link-Versuch -- ein blindes "1s warten,
            # einmal retry" prüft keinen Zustand und reicht für die berichtete
            # asynchrone Verarbeitung nicht. Nicht-Bereitschaft wird hier sofort
            # und erhaltend behandelt (NIE existing_fid anfassen), bevor die
            # unten folgende Duplicate-/Link-Fehler-Klassifikation überhaupt
            # erreicht wird -- sonst würde ein stehengebliebenes
            # `last_add_file_duplicate` aus einem früheren Call fälschlich
            # mitgelesen.
            readiness = wait_for_file_ready(client, new_file_id)
            if not readiness.ready:
                if new_file_id != existing_fid:
                    client.delete_file(new_file_id)
                print_error(
                    f"{fp.name}: neuer Inhalt wurde nicht rechtzeitig verarbeitungsbereit "
                    f"({readiness.status}: {readiness.detail}) — bereits verlinkter Altbestand "
                    f"({existing_fid[:12]}…) bleibt unangetastet, aber unbestätigt. "
                    "KB bleibt unvollständig."
                )
                upload_failures.append(fp.name)
                all_ok = False
                continue
            linked = client.add_file_to_knowledge(kb_id, new_file_id)
            # WP-N6-1b (Defense-in-Depth): die erhaltende Reihenfolge setzt
            # voraus, dass `do_upload_file` eine FRISCHE File-ID liefert (nie
            # die bereits verlinkte `existing_fid`). Das gilt beim aktuellen
            # OpenWebUI-Backend (Upload erzeugt unbedingt eine neue uuid4-ID,
            # Content-Dedupe greift erst beim KB-Link), ist aber eine EXTERNE,
            # unversionierte Zusicherung. Erzwinge die No-Loss-Invariante lokal:
            # eine Löschung darf NIE die einzige Kopie treffen. Bei (praktisch
            # unmöglicher) ID-Gleichheit wird NICHT gelöscht -- der bestätigte
            # Bestand bleibt erhalten (03 §13: "Der konkrete Fehlerpfad darf
            # nicht ungeprüft bereits richtigen vorhandenen Inhalt vernichten").
            distinct = bool(new_file_id) and new_file_id != existing_fid
            if linked:
                # Bestätigt verlinkter Ersatz steht -- jetzt sicher, die alte
                # Version zu entfernen (nur wenn sie eine ANDERE Entity als
                # der frisch verlinkte Ersatz ist). N7-A2: reale Rückgaben
                # auswerten statt verwerfen. Backendsemantik (OWUI knowledge.
                # py:1593-1659): das Unlink beendet die KB-Bindung des alten
                # Inhalts UND löscht per Default (not ENABLE_KNOWLEDGE_FILE_
                # RETENTION) die File-Entity GLEICH MIT (1658-1659) -- ein
                # separates delete_file danach trifft im Normalfall bereits
                # eine entfernte Entity (bestätigte Abwesenheit, KEIN Fehler;
                # kein zweiter redundanter 200 verlangt). Nur ein
                # fehlgeschlagenes UNLINK ist der echte Korrektheitsfehler:
                # alte UND neue Version blieben dann gleichzeitig verlinkt.
                unlink_ok = True
                if distinct:
                    unlinked = client.remove_file_from_knowledge(kb_id, existing_fid)
                    unlink_ok = unlinked
                    # N7-A2 (Vera-BLOCKER behoben): delete_file NUR nach
                    # erfolgreichem Unlink. `delete_file` (DELETE /files/{id})
                    # ist eine SEPARATE, NICHT an die KB-Bindung gekoppelte
                    # Route (nur Owner/Admin) -- sie würde bei FEHLGESCHLAGENEM
                    # Unlink die alte File-Entity trotzdem löschen, während die
                    # KB-Bindung (laut gescheitertem Unlink) noch besteht -> tote
                    # Referenz auf eine gelöschte file_id, und die „alte bleibt
                    # verlinkt"-Meldung unten wäre faktisch falsch. Bei
                    # erfolgreichem Unlink ist delete_file dagegen reine
                    # best-effort-Aufräumung: das /file/remove hat die Entity
                    # bei Default-Retention oft schon mitgelöscht (dann 404 =
                    # bestätigte Abwesenheit, kein Fehler; kein zweiter 200
                    # verlangt).
                    if unlinked:
                        deleted = client.delete_file(existing_fid)
                        if not deleted:
                            print_warn(
                                f"{fp.name}: Alte File-Entity ({existing_fid[:12]}…) "
                                "nach erfolgreichem Unlink nicht per delete_file "
                                "bestätigt — laut Backend entweder bereits "
                                "mitentfernt (Retention aus) oder bewusst "
                                "zurückgehalten (Retention an). KB-Bindung ist in "
                                "jedem Fall sicher beendet."
                            )
                if unlink_ok:
                    confirmed[fp.name] = {"md5": _file_md5(fp), "file_id": new_file_id}
                    print_ok(
                        f"Ersetzt: {fp.name} — Inhalt unterschied sich vom bereits "
                        f"verlinkten Altbestand, neu hochgeladen und verlinkt ({new_file_id[:12]}…)."
                    )
                else:
                    print_error(
                        f"Alte Version von {fp.name} ({existing_fid[:12]}…) konnte "
                        "nicht entlinkt werden — neuer Inhalt ist verlinkt, aber der "
                        "alte bleibt ZUSÄTZLICH verlinkt (beide auffindbar). NICHT "
                        "als bestätigt ersetzt verbucht. KB bleibt unvollständig."
                    )
                    upload_failures.append(fp.name)
                    all_ok = False
            elif getattr(client, "last_add_file_duplicate", False):
                # N7-A1: Hierher gelangt nur, wessen Content-Hash sich oben
                # NACHWEISLICH von `existing_fid` unterschied (oder nicht
                # lesbar war) -- der "schon korrekt"-Fall ist über den
                # Hashabgleich bereits sauber abgeschlossen. Ein Duplicate
                # hier bedeutet also: der lokale Inhalt existiert zwar bereits
                # in der Collection, aber unter einer ANDEREN Datei (B), NICHT
                # unter `existing_fid` (dessen Hash ja abwich). OWUIs
                # Duplicate-Check (retrieval.py:1666-1685) ist collectionweit
                # nach Content-Hash ("existing_file_id != NEUE file_id";
                # files.py:356 vergibt je Upload eine frische uuid4) und die
                # 400-Antwort (knowledge.py:1477-1482) nennt keine file_id.
                # `existing_fid` kann den lokalen Inhalt also weiterhin NICHT
                # tragen -- erhaltender Halt: existing_fid bleibt unangetastet,
                # aber NICHT verbucht. Der unbenutzte
                # Vergleichs-Upload wird verworfen (er wurde nie verlinkt,
                # trifft also keinen bestätigten Bestand).
                if distinct:
                    client.delete_file(new_file_id)
                print_error(
                    f"Unklar: {fp.name} — OpenWebUI meldet Duplicate-Content, "
                    f"das bestätigt aber NICHT, dass der bereits verlinkte "
                    f"Altbestand ({existing_fid[:12]}…) selbst den lokalen "
                    "Inhalt trägt (der Treffer kann von einer anderen Datei "
                    "derselben Wissensbasis stammen). Altbestand bleibt "
                    "unangetastet, aber unbestätigt. KB bleibt unvollständig."
                )
                upload_failures.append(fp.name)
                all_ok = False
            else:
                # Echter Link-Fehler (keine Duplicate-Signatur) -- unklar, ob
                # der alte Inhalt wirklich übereinstimmt. Alten Bestand NICHT
                # anfassen, aber auch NICHT als bestätigt verbuchen.
                if distinct and _link_outcome_unclear(client):
                    # U4: Transportfehler, keine Serverantwort -- der Link
                    # kann serverseitig trotzdem gesetzt worden sein. Neue
                    # File-Entity NICHT blind löschen, als offen vermerken.
                    print_error(
                        f"Unklar: {fp.name} — Linkausgang ohne Serverantwort "
                        f"(Transportfehler), neue File-Entity ({new_file_id[:12]}…) "
                        f"NICHT gelöscht. Altbestand ({existing_fid[:12]}…) bleibt "
                        "unangetastet, aber unbestätigt. KB bleibt unvollständig."
                    )
                    upload_failures.append(fp.name)
                    all_ok = False
                    continue
                if distinct:
                    client.delete_file(new_file_id)
                print_error(
                    f"KB-Link fehlgeschlagen für {fp.name} — Altbestand "
                    f"({existing_fid[:12]}…) bleibt unangetastet, aber unbestätigt. "
                    "KB bleibt unvollständig."
                )
                upload_failures.append(fp.name)
                all_ok = False
            continue
        new_file_id = client.do_upload_file(fp)
        if not new_file_id:
            print_error(f"Upload fehlgeschlagen: {fp.name} — KB bleibt unvollständig.")
            upload_failures.append(fp.name)
            all_ok = False
            continue
        readiness = wait_for_file_ready(client, new_file_id)
        if not readiness.ready:
            client.delete_file(new_file_id)
            print_error(
                f"{fp.name}: neuer Inhalt wurde nicht rechtzeitig verarbeitungsbereit "
                f"({readiness.status}: {readiness.detail}) — Upload verworfen, KB bleibt unvollständig."
            )
            upload_failures.append(fp.name)
            all_ok = False
            continue
        linked = client.add_file_to_knowledge(kb_id, new_file_id)
        if linked:
            confirmed[fp.name] = {"md5": _file_md5(fp), "file_id": new_file_id}
            print_ok(f"Ergänzt: {fp.name} — hochgeladen und an KB verlinkt ({new_file_id[:12]}…).")
        elif _link_outcome_unclear(client):
            # U4: Transportfehler, keine Serverantwort -- Link kann serverseitig
            # trotzdem gesetzt worden sein. Neue File-Entity NICHT blind löschen.
            print_error(
                f"Unklar: {fp.name} — Linkausgang ohne Serverantwort (Transportfehler), "
                f"neue File-Entity ({new_file_id[:12]}…) NICHT gelöscht, aber unbestätigt. "
                "KB bleibt unvollständig."
            )
            upload_failures.append(fp.name)
            all_ok = False
        else:
            client.delete_file(new_file_id)
            print_error(f"KB-Link fehlgeschlagen für {fp.name} — Upload verworfen, KB bleibt unvollständig.")
            upload_failures.append(fp.name)
            all_ok = False

    if upload_failures:
        print_error(
            f"{len(upload_failures)} Wissensdatei(en) nicht ergänzt: "
            f"{', '.join(upload_failures)}. NICHT als synchron verbucht — "
            "erneut [1] ausführen, um es nachzuholen."
        )

    # Manifest spiegelt den wahren (ggf. unvollständigen) Stand -- wird
    # IMMER geschrieben (reiner Datei-Zustand, unabhängig vom Preset-Erfolg
    # oben), aber enthält nur die oben bestätigten Einträge.
    manifest = {
        "masterprompt_md5": _text_md5(system_prompt),
        "masterprompt_path": cfg["masterprompt"],
        "kb_files": confirmed,
        "last_sync": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "written_by": "complete_orphaned_kb_install",
    }
    _save_sync_manifest(repo, manifest)
    if all_ok:
        print_ok("Sync-Manifest ergänzt (nur bestätigte Zuordnungen).")
    else:
        print_warn("Sync-Manifest geschrieben — spiegelt einen unvollständigen Stand (Details oben).")

    return all_ok


def _classify_kb_name_candidates(entries: list[dict], local_sha: str):
    """WP-F1-N8 (R2/R3): gleichnamige Dateien DIESER KB nach Content-Hash
    klassifizieren -- dieselbe `meta.file_hash`/`hash`-SHA-256-Quelle wie
    N7-A1 (am laufenden v0.11.3-Backend verifiziert), NICHT der
    collectionweite Duplicate-Status (der liefert keine file_id,
    knowledge.py:1477-1482). `entries`: Liste von {"id":..., "hash":...},
    bereits auf Dateiname+KB gefiltert.

    Rückgabe (target_fid, stale_ids): `target_fid` ist eine bereits
    verlinkte Kopie, deren Hash NACHWEISLICH dem lokalen Inhalt entspricht
    (Ziel Y ist schon korrekt -- kein erneuter Upload nötig; vermeidet die
    Duplicate-Dauerschleife, die entsteht, wenn ein zuvor unvollständig
    gebliebener Ersatz -- Y verlinkt, altes X-Unlink gescheitert -- erneut
    hochgeladen würde und OWUIs collectionweiter Duplicate-Check den
    Vergleichs-Upload gegen GENAU dieses Y zurückweist, ohne dass die
    fällige Altentfernung je erreicht wird). `stale_ids`: alle ÜBRIGEN
    gleichnamigen Kopien (abweichender/fehlender Hash -- Altentfernungs-
    kandidaten, A2-Semantik: Unlink prüfen, delete nur nach Erfolg)."""
    target_fid = None
    stale_ids: list[str] = []
    for entry in entries:
        fid = entry.get("id")
        if not fid:
            continue
        fhash = entry.get("hash")
        if target_fid is None and fhash and fhash == local_sha:
            target_fid = fid
        else:
            stale_ids.append(fid)
    return target_fid, stale_ids


def _confirm_active_kb_file_by_content(client, candidate_ids, local_sha: str):
    """R7-02-N2 (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-R7, Flo-
    Direktive 2026-11-19): inhalts-/identitaetsgebundene Rueckfall-
    Bestaetigung, wenn der Metadaten-Hashvergleich (`_classify_kb_name_
    candidates`, Quelle `meta.file_hash`/`hash`) KEINEN Treffer liefert,
    OBWOHL der tatsaechlich in der aktiven KB gespeicherte Inhalt bereits
    byte-identisch zum lokalen Kandidaten ist.

    Beleg (OWUI 0.11.3, am laufenden Backend verifiziert): `meta.file_hash`
    kann vom rohen SHA-256 DESSELBEN Inhalts abweichen -- die Metadaten-
    Gleichsetzung ist daher KEIN verlaesslicher Identitaetsvertrag. Dieser
    Helper holt je Kandidat den ROHEN Inhalt (`get_file_content`) und
    vergleicht dessen SHA-256 mit `local_sha`. Liefert die ERSTE id mit
    byte-identischem Inhalt, sonst `None`.

    Enge Schutzgrenzen (Flo-Gegenfaelle):
    - `candidate_ids` sind vom Aufrufer bereits auf Dateiname UND aktive KB
      (`meta.collection_name == kb_id`) gefiltert -- ein NUR ausserhalb der
      aktiven KB vorhandener identischer Inhalt wird hier gar nicht erst als
      Kandidat uebergeben (keine Ableitung einer aktiven Bindung aus einer
      fremden Kopie).
    - Inhalt abweichend/aelter -> kein Treffer -> `None` -> Aufrufer nimmt
      den sicheren regulaeren Upload-/Aktualisierungspfad (kein falsches
      "aktuell").
    - Inhalt nicht lesbar/unvollstaendig (`get_file_content` -> `None`) ->
      KEINE Bestaetigung (uebersprungen) -> offen gelassen, kein erfundener
      Erfolg.
    Dies behandelt NICHT den 'duplicate'-Status als Erfolg, unterdrueckt
    keine Fehlermeldung und erzwingt keinen Manifestwert -- es bestaetigt
    ausschliesslich einen tatsaechlich byte-identischen, lesbaren Inhalt in
    der aktiven KB."""
    import hashlib
    for fid in candidate_ids:
        if not fid:
            continue
        content = client.get_file_content(fid)
        if content is None:
            continue
        if hashlib.sha256(content).hexdigest() == local_sha:
            return fid
    return None


def _find_unbound_reuse_candidate(client, all_files_now: list, fp_name: str, local_sha: str):
    """U2 (UPDATE_UX_REVIEW.md R2, 02_RESTAUFTRAG.md §U2): findet einen
    sichtbaren, gleichnamigen Kandidaten, der NOCH NICHT an eine FREMDE
    aktive KB gebunden ist -- weder per leerem `collection_name` (der
    bereits akzeptierte Positivfall) NOCH per dem ursprünglichen rohen
    Upload-Zustand, in dem OWUI `meta.collection_name` auf die EIGENE
    Datei-ID setzt (exakt die Form aus dem Originalwitness,
    `collection_name == file_id`, BEVOR die Datei an irgendeine KB
    verlinkt wurde -- "keine Ziel-KB-Bindung" ist NICHT gleichbedeutend
    mit einem leeren Metadatenfeld). Eine Bindung an eine ANDERE, echte
    aktive KB bleibt außen vor -- keine Übernahme einer fremden Datei
    (dieselbe Schutzgrenze wie `_confirm_active_kb_file_by_content`).

    Rückgabe (candidate_id_or_None, has_visible_candidate): `has_visible_
    candidate` ist True, sobald mindestens ein solcher Kandidat sichtbar
    war -- auch wenn er NICHT bestätigt werden konnte. Der Aufrufer nutzt
    das, um bei einer ungeklärten eigenen offenen Änderung offen zu
    bleiben, statt blind einen zusätzlichen Upload zu starten."""
    unbound_entries = [
        f for f in all_files_now
        if f.get("filename") == fp_name
        and (
            not (f.get("meta") or {}).get("collection_name")
            or (f.get("meta") or {}).get("collection_name") == f.get("id")
        )
    ]
    if not unbound_entries:
        return None, False
    for f in unbound_entries:
        fid = f.get("id")
        if not fid:
            continue
        fhash = (f.get("meta") or {}).get("file_hash") or f.get("hash")
        if fhash and fhash == local_sha:
            return fid, True
    confirmed = _confirm_active_kb_file_by_content(
        client, [f.get("id") for f in unbound_entries if f.get("id")], local_sha,
    )
    return confirmed, True


def run_sync(repo: Path, cfg: dict, opts: Optional[dict] = None) -> None:
    """Incremental sync mode: update only what changed since last setup/sync.

    Compares local files (via MD5) against the persisted manifest, then:
    - Patcht je betroffener Variante das komplette Preset (params.system =
      Masterprompt, params aus cfg["params"] + reasoning_effort,
      meta.capabilities) in-place gegen den gewünschten Zustand aus
      setup.json — idempotent, ein 2. Lauf ohne lokale Änderungen patcht 0
      Presets. Alles andere in meta (KB-Link, profile_image_url,
      description, suggestion_prompts) bleibt unangetastet.
    - Uploads changed KB files, links them, unlinks+deletes the old entries.
    - Leaves untouched files alone — no embedding rebuild, no preset destroy.

    Fallback: If no manifest exists, the preset is missing, or the KB is
    missing, we explicitly bail with a clear message rather than silently
    rebuilding — that’s what `run_setup` is for.
    """
    opts = opts or {}
    project = cfg["project"]
    _auto_load_owui_env()
    # U4: Startzeit für die äußere/innere Fristenbindung (s.
    # `_file_ready_deadline_s`) -- rein lokal gemessen, kein neuer Prozess-
    # übergreifender Zustand.
    sync_start_ts = time.monotonic()
    try:
        _default_file_ready_s = float(os.environ.get("OWUI_FILE_READY_TIMEOUT", "90"))
    except ValueError:
        _default_file_ready_s = 90.0

    print_header(f"{project} – OpenWebUI Sync (inkrementell)")

    # ── Preconditions ─────────────────────────────────────────────────
    url = (
        os.environ.get("OPENWEBUI_URL")
        or cfg.get("url")
        or "http://localhost:8080"
    )
    api_key = os.environ.get("OPENWEBUI_API_KEY", "").strip()
    if not api_key:
        print_error(
            "OPENWEBUI_API_KEY fehlt.\n"
            "  Lege ~/.openwebui_env an (wird beim nächsten Start automatisch geladen):\n"
            "      OPENWEBUI_URL=http://localhost:8080\n"
            "      OPENWEBUI_API_KEY=sk-...\n"
            "  (Repos mit eigenem Launcher-Skript bieten dafür auch ein Menü an.)"
        )
        sys.exit(1)

    client = APIClient(url, api_key)
    if not client.check_health():
        print_error(f"OpenWebUI nicht erreichbar unter {url}.")
        sys.exit(1)
    if not client.check_auth():
        print_error("API-Key ungültig oder ohne Rechte.")
        sys.exit(1)
    print_ok(f"OpenWebUI erreichbar: {url}")

    # ZR-LOCAL-TOKENHOST-N1-01: derselbe Resolver wie `run_setup`/
    # `complete_orphaned_kb_install` -- Sync darf im lokalen Profil den
    # bestehenden `base_model_id` NICHT anfassen (bleibt unten unveraendert
    # vom Remote-Preset uebernommen), muss aber die TEXTPARAMETER
    # (`max_tokens`/`temperature`) auf dem lokalen Startwert halten statt
    # sie mit `cfg["params"]`s Cloud-Default (`64000`/`reasoning_effort`)
    # zu ueberschreiben.
    sync_provider, sync_local_profile, sync_hold_reason = resolve_model_provider()
    if sync_provider == "hold":
        print_error(f"Lokales Modell-Profil haelt: {sync_hold_reason} — Sync abgebrochen.")
        sys.exit(1)
    sync_local_active = sync_provider == "local"

    # Variant-aware: --sync arbeitet gegen die KB EINES Presets (KB + Masterprompt
    # sind geteilt). Default: default_variant; --variant X wählt gezielt. Wenn der
    # Caller mehrere Varianten schickt (--all-variants), patchen wir den
    # Masterprompt unten in JEDES betroffene Preset — die KB-Delta-Logik läuft
    # nur einmal (geteilte KB).
    sync_variant_keys = (opts.get("variants") or [cfg["default_variant"]])
    primary_vk = sync_variant_keys[0]
    preset_id = cfg["variants"][primary_vk]["preset_id"]
    preset = client.get_model(preset_id)
    if preset is None:
        hint = "Für Erstinstallation bitte `python scripts/setup.py` (ohne --sync) nutzen."
        if len(cfg["variants"]) > 1:
            hint += (
                " Bei mehreren installierten Varianten: `python scripts/setup.py --all-variants` "
                "(sonst wandert der KB-Link-Bruch nur zur anderen Variante)."
            )
        print_error(
            f"Preset „{preset_id}“ (Variante '{primary_vk}') existiert nicht in OpenWebUI. "
            f"{hint}"
        )
        sys.exit(1)
    print_ok(f"Preset gefunden: {preset.get('name', preset_id)} (Variante '{primary_vk}')")
    if len(sync_variant_keys) > 1:
        print_info(
            f"Preset-Sync geht an {len(sync_variant_keys)} Varianten: "
            f"{', '.join(sync_variant_keys)} (KB-Delta nur einmal — geteilte KB)."
        )

    # KB-Id aus Preset-Meta ziehen (OWUI 0.9.1+ legt sie unter meta.knowledge[0].id)
    kb_id: Optional[str] = None
    preset_kb_meta = (preset.get("meta") or {}).get("knowledge") or []
    if preset_kb_meta and isinstance(preset_kb_meta, list):
        first = preset_kb_meta[0]
        if isinstance(first, dict):
            kb_id = first.get("id")
    if not kb_id:
        hint = "Für Reparatur bitte `python scripts/setup.py` (Full-Rebuild) nutzen."
        if len(cfg["variants"]) > 1:
            hint += (
                " Bei mehreren installierten Varianten: `python scripts/setup.py --all-variants` "
                "(sonst wandert der KB-Link-Bruch nur zur anderen Variante)."
            )
        print_error(f"Preset hat keine verknüpfte Knowledge Base. {hint}")
        sys.exit(1)
    print_ok(f"Knowledge Base verknüpft: {kb_id}")

    # Die KB ist über alle Varianten GETEILT. Das komplette knowledge-Objekt des
    # Primär-Presets (nicht nur die id) wird unten in JEDE Varianten-Preset-meta
    # gespiegelt, damit auch Nebenvarianten (z.B. Budget-Modell) dieselbe KB
    # retrieven — sonst hängt ein Variant-Preset ohne RAG in der Luft.
    shared_knowledge = (preset.get("meta") or {}).get("knowledge") or []

    manifest = _load_sync_manifest(repo)
    if not manifest:
        print_warn(
            "Kein Sync-Manifest gefunden (.openwebui-sync.json). "
            "Erster --sync-Lauf wird alle Dateien als „geneu“ behandeln und "
            "ein Manifest anlegen. Bei größeren Drifts ist `python scripts/setup.py` "
            "(Full-Rebuild) schneller und sauberer."
        )

    # ── 1. Masterprompt-Sync ──────────────────────────────────────────
    mp_path = repo / cfg["masterprompt"]
    if not mp_path.exists():
        print_error(f"Masterprompt nicht gefunden: {cfg['masterprompt']}")
        sys.exit(1)
    mp_text = mp_path.read_text(encoding="utf-8")
    mp_md5_local = _text_md5(mp_text)
    mp_md5_remote = _text_md5(
        (preset.get("params") or {}).get("system", "") or ""
    )
    mp_md5_last = manifest.get("masterprompt_md5", "")

    if mp_md5_local == mp_md5_remote:
        print_ok(f"Masterprompt synchron (MD5 {mp_md5_local[:8]}).")
    else:
        print_info(
            f"Masterprompt-Drift: lokal {mp_md5_local[:8]} vs. OpenWebUI {mp_md5_remote[:8]} "
            f"(zuletzt gesynct: {mp_md5_last[:8] or '—'})."
        )

    # Preset-Sync läuft für JEDE betroffene Variante — unabhängig davon, ob
    # oben Masterprompt-Drift erkannt wurde. Der obige MD5-Vergleich betrifft
    # nur das primäre Preset und ist rein informativ; er darf den Sync von
    # Capabilities/Params NICHT überspringen, sonst kommen Params/Caps nie an,
    # solange der Masterprompt zufällig schon synchron ist.
    #
    # Golden-Zustand je Variante = Masterprompt (geteilt, params.system) +
    # cfg["params"] (temperature, max_tokens, …) + reasoning_effort (nur wenn
    # variant_reasoning_effort() nicht None liefert) + variant_capabilities().
    # Remote-params werden NICHT übernommen — dadurch fallen veraltete Keys
    # (z.B. top_p, frequency_penalty aus älteren Preset-Ständen) beim Sync weg,
    # statt für immer stehen zu bleiben. meta wird sonst vollständig vom
    # Remote-Preset übernommen (KB-Link, profile_image_url, description,
    # suggestion_prompts) — nur meta.capabilities wird ersetzt.
    #
    # Minimal-Payload (NICHT das komplette GET-Dict) — strengere OWUI-
    # Versionen lehnen user_id/created_at/access_grants mit 422 ab.
    for vk in sync_variant_keys:
        v_pid = cfg["variants"][vk]["preset_id"]
        v_preset = preset if v_pid == preset_id else client.get_model(v_pid)
        if v_preset is None:
            print_warn(f"Variante '{vk}': Preset '{v_pid}' nicht gefunden — übersprungen.")
            continue

        remote_meta = dict(v_preset.get("meta") or {})
        remote_params = dict(v_preset.get("params") or {})

        if sync_local_active:
            # N1-01: lokale endliche Textparameter statt Cloud-`cfg["params"]`
            # (sonst wuerde ein Sync den lokalen `max_tokens`-Startwert mit
            # `64000` ueberschreiben) -- base_model_id bleibt unten unver-
            # aendert (kein Rewire hier, das passiert in run_setup/orphan).
            desired_params = dict(local_payload_overrides(sync_local_profile, role="gm"))
            desired_params["system"] = mp_text
        else:
            desired_params = dict(cfg.get("params", {}))
            desired_params["system"] = mp_text
            reff = variant_reasoning_effort(cfg, vk)
            if reff is not None:
                desired_params["reasoning_effort"] = reff
            else:
                # Nicht-Anthropic-Varianten dürfen den Key nicht tragen — sonst
                # bleibt er von einem früheren (falschen) Sync-Stand stehen.
                desired_params.pop("reasoning_effort", None)

        desired_caps = LOCAL_TEXT_ONLY_CAPABILITIES if sync_local_active else variant_capabilities(cfg, vk)
        desired_meta = dict(remote_meta)
        desired_meta["capabilities"] = desired_caps
        # Geteilte KB an jede Variante spiegeln (idempotent — nur wenn vorhanden).
        if shared_knowledge:
            desired_meta["knowledge"] = shared_knowledge

        if remote_params == desired_params and remote_meta == desired_meta:
            print_ok(f"Variante '{vk}': Preset bereits synchron (Masterprompt+Params+Caps+KB).")
            continue

        payload = {
            "id": v_preset.get("id") or v_pid,
            "name": v_preset.get("name") or cfg["variants"][vk]["preset_name"],
            "base_model_id": v_preset.get("base_model_id"),
            "meta": desired_meta,
            "params": desired_params,
        }
        if not payload["base_model_id"]:
            print_error(
                f"Variante '{vk}': Preset hat kein `base_model_id` — vermutlich "
                f"inkonsistenter Zustand. Bitte `python scripts/setup.py --variant {vk}` "
                f"(Full-Rebuild) laufen lassen."
            )
            sys.exit(1)
        success, action = client.upsert_model(payload)
        if success:
            print_ok(f"Variante '{vk}': Preset gepatcht (Masterprompt+Params+Caps+KB, Preset {action}).")
        else:
            print_error(f"Variante '{vk}': Preset-Patch fehlgeschlagen — Sync abgebrochen.")
            sys.exit(1)

    manifest["masterprompt_md5"] = mp_md5_local
    manifest["masterprompt_path"] = cfg["masterprompt"]

    # ── 2. KB-Files-Sync (Delta via MD5) ──────────────────────────────
    kb_files = discover_knowledge_files(repo, cfg)
    files_manifest = dict(manifest.get("kb_files", {}))  # copy

    # Server-Side-Drift-Check: erkenne KB-Dateien, die laut Manifest "in der KB"
    # sind, aber serverseitig fehlen, und forciere ihren Re-Upload im Delta-Check
    # — auch wenn sich der MD5 lokal nicht geändert hat. Fängt manuell in der UI
    # gelöschte Dateien UND stille Migrations-Verluste ab (z.B. beim
    # nomic→MiniLM-Reindex: eine Datei fehlte in der KB, --sync übersprang sie
    # wegen MD5-Match, der Coverage-Check konnte sie nur re-linken, nicht neu
    # hochladen → Endlos-rot ohne Ausweg).
    #
    # WICHTIG: NICHT über `GET /knowledge/{id}.files` bestimmen — OpenWebUI 0.11.x
    # liefert dieses Feld leer/None (Shape-Wechsel: Files hängen an
    # /api/v1/files/ mit meta.collection_name). Die Wahrheit steht in list_files()
    # gefiltert nach collection_name (dieselbe Quelle wie der Coverage-Check).
    # Nur wenn wir überhaupt KB-Files sehen, vertrauen wir der Liste — sonst
    # (leere Antwort/Endpoint-Problem) still überspringen, um False-Positive-
    # Massen-Re-Uploads zu vermeiden.
    # WP-F1-N8 (R3): derselbe Read wird jetzt zu einem Name->Kandidaten-
    # Index ausgebaut (id + Content-Hash), statt nur ein flaches Namens-Set
    # zu liefern -- das erlaubt unten (vor "alles aktuell") eine
    # identitätsgebundene Rekonstruktion offener Altentfernungsreste, OHNE
    # einen zusätzlichen `list_files()`-Call pro Datei.
    kb_name_index: dict[str, list[dict]] = {}
    for f in (client.list_files() or []):
        if not isinstance(f, dict):
            continue
        if (f.get("meta") or {}).get("collection_name") != kb_id:
            continue
        fname = (
            str((f.get("meta") or {}).get("name") or f.get("filename") or "")
            .replace("\\", "/").split("/")[-1]
        )
        if not fname:
            continue
        fid = f.get("id")
        if not fid:
            continue
        fmeta = f.get("meta") or {}
        fhash = fmeta.get("file_hash") or f.get("hash")
        kb_name_index.setdefault(fname, []).append({"id": fid, "hash": fhash})

    in_kb_names = set(kb_name_index.keys())
    if in_kb_names:
        lost = [name for name in list(files_manifest.keys()) if name not in in_kb_names]
        for name in lost:
            files_manifest.pop(name, None)
        if lost:
            print_warn(
                f"Server-Drift: {len(lost)} Datei(en) laut Manifest in KB, "
                f"aber serverseitig nicht vorhanden — werden neu hochgeladen: "
                f"{', '.join(lost)}"
            )

    print()
    print_info(f"Prüfe {len(kb_files)} KB-Dateien auf Änderungen…")

    changed: list[tuple[Path, str]] = []  # (Path, new_md5)
    unchanged_count = 0

    local_filenames = {fp.name for fp in kb_files}

    for fp in kb_files:
        md5_now = _file_md5(fp)
        tracked = files_manifest.get(fp.name) or {}
        md5_last = tracked.get("md5", "")
        if md5_now == md5_last:
            unchanged_count += 1
        else:
            changed.append((fp, md5_now))

    # Dateien die aus kb_files verschwunden sind, aber im Manifest drin:
    removed_names = [name for name in files_manifest.keys() if name not in local_filenames]

    if not changed and not removed_names:
        # WP-F1-N8 (R3): ein unveränderter lokaler MD5 belegt NUR, dass der
        # Sollinhalt stabil ist -- er belegt NICHT, dass ein früherer
        # Lauf seinen offenen Altentfernungs-Rest (cleanup_ok=False weiter
        # unten: Y verlinkt + Manifest aktualisiert, aber Unlink von X
        # gescheitert, X nur in der flüchtigen `link_failures`-Liste
        # vermerkt) inzwischen erledigt hat. Rekonstruktion aus der
        # Backendquelle (derselbe `kb_name_index` wie der Server-Drift-
        # Check oben, KEIN zusätzlicher `list_files()`-Call): trägt noch
        # eine gleichnamige same-KB-Kopie mit ABWEICHENDEM Hash (stale alte
        # X) dieselbe KB, wird die Altentfernung hier nachgeholt (A2-
        # Semantik), BEVOR "alles aktuell" gilt. Bei erneutem Unlink-Fehler
        # bleibt der Lauf ehrlich unvollständig statt eines falschen
        # Erfolgs.
        pending_cleanup_failed: list[str] = []
        for fp in kb_files:
            tracked = files_manifest.get(fp.name) or {}
            if not tracked.get("file_id"):
                continue
            target_fid, stale_ids = _classify_kb_name_candidates(
                kb_name_index.get(fp.name, []), _file_sha256(fp)
            )
            # WP-F1-N8 (R3 Defense-in-Depth): die Altentfernung läuft NUR, wenn
            # eine gleichnamige Kopie mit NACHWEISLICH passendem Inhalt (Hash ==
            # lokaler SHA-256) bereits verlinkt ist (`target_fid`). Fehlt sie
            # (keine verlinkte Kopie trägt den Sollinhalt — z.B. extern
            # mutierter Zustand), dürfen die übrigen gleichnamigen Kopien NICHT
            # entfernt werden: sonst risse der Rekonstruktions-Check die letzte
            # noch vorhandene Kopie dieses Namens heraus (dieselbe
            # „einzige-Kopie"-Gefahr wie beim N7-A2-Guard). Dann unangetastet
            # lassen — der Coverage-Check unten bleibt der harte
            # Vollständigkeitsbeleg.
            if not (target_fid and stale_ids):
                continue
            for old_id in stale_ids:
                if old_id == target_fid:
                    continue
                unlinked = client.remove_file_from_knowledge(kb_id, old_id)
                if not unlinked:
                    pending_cleanup_failed.append(fp.name)
                    print_error(
                        f"{fp.name}: offener Altentfernungs-Rest — Version "
                        f"({old_id[:12]}…) konnte weiterhin nicht entlinkt "
                        "werden, alter UND aktueller Inhalt bleiben "
                        "gleichzeitig verlinkt."
                    )
                    continue
                deleted = client.delete_file(old_id)
                if not deleted:
                    print_warn(
                        f"{fp.name}: Alte File-Entity ({old_id[:12]}…) nach "
                        "erfolgreichem Unlink nicht per delete_file bestätigt "
                        "— laut Backend entweder bereits mitentfernt "
                        "(Retention aus) oder bewusst zurückgehalten "
                        "(Retention an). KB-Bindung ist in jedem Fall sicher "
                        "beendet."
                    )
                print_ok(
                    f"{fp.name}: offener Altentfernungs-Rest nachgeholt "
                    f"({old_id[:12]}… entlinkt, Zielbestand unangetastet)."
                )
        if pending_cleanup_failed:
            print_error(
                f"{len(pending_cleanup_failed)} Datei(en) tragen weiterhin eine "
                f"zusätzlich verlinkte Altversion: {', '.join(pending_cleanup_failed)}. "
                "Erneut `python setup.py --sync` ausführen."
            )
            sys.exit(1)

        print_ok(f"Alle {len(kb_files)} KB-Dateien laut Manifest synchron.")
        _save_sync_manifest(repo, manifest)
        # WICHTIG: "Manifest synchron" (MD5 lokal == zuletzt hochgeladen) belegt
        # NICHT, dass die Datei noch in der KB liegt — ein früherer Abbruch
        # könnte sie rausgeworfen haben. Genau hier (häufigster Update-Fall:
        # "nichts geändert") muss die Vollständigkeit trotzdem bewiesen werden,
        # sonst meldet das Update "alles aktuell", während ein Modul fehlt.
        if not opts.get("no_verify"):
            print()
            # U3-Restnachzug: die Unbestimmt/Fehlend-Unterscheidung wird
            # bereits oben in `_run_coverage_check` selbst ausgegeben
            # (eigener Text je Fall) -- dieser Caller reicht den Zusatzstatus
            # jetzt zusätzlich an die Summary weiter, statt ihn zu verwerfen.
            coverage_missing, coverage_undetermined = _run_coverage_check(
                client, kb_id, [fp.name for fp in kb_files], repo, manifest
            )
            if coverage_missing:
                # U3: der Coverage-Fehlteil wird an die Summary weitergegeben,
                # statt stillschweigend gar keine SYNC_RESULT-Zeile für diesen
                # Lauf zu melden. U3-Restnachzug: `coverage_undetermined` geht
                # jetzt mit, damit Parser/State/Anzeige unbestimmt von
                # nachgewiesen fehlend unterscheiden können.
                _print_sync_machine_summary(
                    kb_files, files_manifest, kb_failed=coverage_missing,
                    coverage_undetermined=coverage_undetermined,
                )
                sys.exit(1)
        print()
        print_header("Sync abgeschlossen — alles aktuell.")
        _print_sync_machine_summary(kb_files, files_manifest)
        return

    print_info(
        f"Änderungen: {len(changed)} geändert/neu, "
        f"{unchanged_count} unverändert, {len(removed_names)} entfernt."
    )

    # Zeitschätzung für Endspieler: Ollama-CPU-Embeddings brauchen 60–120 s
    # pro 80-kB-File. Bei GPU oder OpenWebUI-Default-Embedder (BGE) geht das
    # in 5–10 s. Worst-Case-Signal vermeidet die "sieht eingefroren aus"-Falle.
    if changed:
        def _fmt(s: int) -> str:
            if s >= 60:
                return f"{s // 60} Min {s % 60:02d} s"
            return f"{s} s"
        eta_lo = len(changed) * 10   # Fast-path (BGE/GPU)
        eta_hi = len(changed) * 120  # Ollama-CPU worst case
        print_info(
            f"Geschätzte Dauer: {_fmt(eta_lo)} (GPU/BGE) bis {_fmt(eta_hi)} "
            f"(Ollama-CPU). Embeddings laufen serverseitig — Script bitte durchlaufen lassen."
        )

    if not opts.get("assume_yes"):
        if not sys.stdin.isatty():
            # Nicht-interaktiver Kontext (Pipe, CI, Subprozess): input() würde
            # sofort mit EOFError crashen. Impliziter Consent — wer ohne TTY
            # laufen lässt, will keine Rückfrage. Gleiches Verhalten wie -y.
            print_info("Nicht-interaktive Session erkannt (kein TTY) — fahre automatisch fort.")
        else:
            answer = input("Fortfahren? [Y/n] ").strip().lower()
            if answer in ("n", "no", "nein"):
                print_info("Abgebrochen, kein Upload durchgeführt.")
                return

    link_failures: list[str] = []
    sync_t0 = time.time()

    # 2a. Geänderte/neue Dateien: N7-A3-KORREKTUR -- ERST neue Version
    # hochladen + verlinken, DANN (nur bei bestätigtem Ersatz/Duplicate-
    # Orakel) alte Version(en) entfernen. Dieselbe erhaltende Reihenfolge
    # wie `complete_orphaned_kb_install` (N7-A1/A2): VORHER wurde die alte
    # Version hier bedingungslos VOR dem Upload entlinkt+gelöscht (egal ob
    # `old_file_id` aus dem Manifest bekannt war ODER erst über den
    # Namensfallback gefunden wurde) -- scheiterte der anschließende Upload
    # oder Link, war die einzige richtige Kopie ersatzlos weg. Das ist genau
    # der Folgepfad, den ein normaler Wiederanlauf nach einem zuvor
    # unvollständig gebliebenen Ersatz erreicht (installed -> [1] -> Update
    # -> run_sync, s. complete_orphaned_kb_install oben): der fehlende
    # Manifest-Eintrag führt hierher über den Namensfallback.
    total_changed = len(changed)
    for idx, (fp, md5_new) in enumerate(changed, start=1):
        tracked = files_manifest.get(fp.name) or {}
        old_file_id = tracked.get("file_id")

        # Alte Kandidaten NUR ermitteln, NICHT anfassen. Fallback: fehlt der
        # Manifest-Eintrag (z. B. erste --sync-Runde nach manuellem Full-
        # Setup ODER nach einem zuvor unvollständig gebliebenen Ersatz),
        # Namens-Kollision in der Files-Liste prüfen -- NUR innerhalb DIESER
        # KB (meta.collection_name == kb_id). Ein globaler filename-Match
        # würde die gleichnamige Datei eines ANDEREN Bausatzes mitlöschen
        # (Cross-KB-Datenverlust, beobachtet 2026-09-14).
        target_fid = None
        # U2 (UPDATE_UX_REVIEW.md R2, 02_RESTAUFTRAG.md §U2): EIN
        # `list_files()`-Call pro Datei, UNABHÄNGIG davon, ob ein
        # getrackter `old_file_id` aktiv gebunden ist -- vorher lief der
        # Suchpfad für einen sichtbaren, noch UNGEBUNDENEN Kandidaten NUR
        # in der `else`-Verzweigung (kein getrackter Altbestand). Der
        # normale Ersatz einer aktiv getrackten Altversion (`tracked_
        # active` unten) erreichte diesen Suchpfad dadurch NIE, selbst
        # wenn der eigene offene Kandidat sichtbar war (UPDATE_UX_REVIEW.md
        # R2, Tabelle Zeile 3). `reused_candidate_id` wird nach BEIDEN
        # Verzweigungen einheitlich ermittelt, s. unten.
        all_files_now = client.list_files() or []
        reused_candidate_id = None
        # R8-01 (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-R8 §3): ein
        # getrackter `old_file_id` darf die beiden Bestätigungspfade unten
        # NUR betreten, wenn er nachweislich unter `fp.name` zur AKTIVEN KB
        # gehört (geprüft gegen `kb_name_index`, bereits auf
        # `collection_name == kb_id` gefiltert -- kein zusätzlicher
        # `list_files()`-Call). Ohne dieses Gate bestätigte eine fremde,
        # gleich benannte Datei-ID aus einer ANDEREN KB (Manifest zeigt
        # noch auf sie) sich selbst per Metadaten- ODER Rohinhalts-Treffer
        # als "aktuell", obwohl die aktive KB weiterhin nur eine alte
        # gleichnamige Kopie trägt -- Coverage sah den Namen dort und
        # meldete fälschlich grün. Fehlt die aktive Bindung, fällt der Fall
        # in den bestehenden Namensfallback (unten), die fremde
        # `old_file_id` bleibt dabei außen vor und wird dort folglich
        # weder bestätigt noch entlinkt/gelöscht.
        active_name_entries = kb_name_index.get(fp.name, [])
        tracked_active = bool(old_file_id) and any(
            e.get("id") == old_file_id for e in active_name_entries
        )
        if tracked_active:
            old_candidates = [old_file_id]
            # R7-02 (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-R7 §03):
            # derselbe identitätsgebundene Hashabgleich wie im Namens-
            # fallback unten (WP-F1-N8 R2) fehlte bisher GENAU für den
            # getrackten Fall -- ein getrackter `old_file_id` wurde IMMER
            # blind erneut hochgeladen, selbst wenn er am Backend
            # NACHWEISLICH bereits den aktuellen lokalen Inhalt trägt (z.B.
            # weil ein früherer Lauf erfolgreich hochgeladen+verlinkt hat,
            # der periodische Manifest-Zwischen-Write — `if idx % 3 == 0`
            # — den Fortschritt aber noch nicht persistiert hatte, bevor
            # der Prozess abbrach: lokale MD5 im Manifest bleibt dadurch
            # "stale", der Dateiname gilt beim nächsten Lauf fälschlich
            # als "geändert"). Der blinde Re-Upload erzeugt dann eine
            # ZWEITE Kopie desselben Inhalts; OWUIs collectionweiter
            # Duplicate-Check (retrieval.py:1666-1685) weist den
            # Vergleichs-Upload beim Link-Versuch zurück (400), OHNE dass
            # `old_file_id` je als bereits korrekt bestätigt wird — GENAU
            # die reale r6-Launcher-Ursache der 7 unbestätigten Dateien
            # (0/7), NICHT ein Backend-/Preset-/KB-Bindungsdefekt. Kleinster
            # kausaler Fix: denselben Content-Hash-Vergleich VORHER auch
            # hier ausführen -- trägt `old_file_id` bereits den lokalen
            # Inhalt, wird GENAU der bestehende `target_fid`-Zweig unten
            # (idempotenter Abgleich, KEIN Upload) genutzt, unverändert wie
            # im Namensfallback-Fall.
            old_hash = next(
                (e.get("hash") for e in active_name_entries if e.get("id") == old_file_id),
                None,
            )
            if old_hash and old_hash == _file_sha256(fp):
                target_fid = old_file_id
            if target_fid is None:
                # R7-02-N2 (Flo-Direktive 2026-11-19): `meta.file_hash` ist in
                # OWUI 0.11.3 NICHT verlaesslich der rohe SHA-256 -- der
                # Metadaten-Vergleich oben verfehlt sonst einen bereits korrekt
                # getrackten, byte-identischen Altbestand (eingebetteter Inhalt
                # identisch, meta.file_hash abweichend) und wuerde blind
                # re-uploaden -> Duplicate-Dauerschleife. Content-gebunden
                # bestaetigen (roher Inhaltsvergleich), bevor hochgeladen wird.
                if _confirm_active_kb_file_by_content(client, [old_file_id], _file_sha256(fp)):
                    target_fid = old_file_id
        else:
            same_name = [
                f for f in all_files_now
                if f.get("filename") == fp.name
                and (f.get("meta") or {}).get("collection_name") == kb_id
            ]
            # WP-F1-N8 (R2): BEVOR erneut hochgeladen wird, identitätsgebunden
            # prüfen (dieselbe meta.file_hash-SHA-256-Quelle wie N7-A1), ob
            # unter den gleichnamigen same-KB-Kopien bereits eine mit dem
            # lokalen Inhalt verlinkt ist. Das passiert, wenn ein zuvor
            # unterbrochener complete_orphaned_kb_install Y erfolgreich
            # verlinkt, aber das alte X nicht entlinken konnte (kein
            # Manifest-Eintrag, daher landet die Datei hier über den
            # fehlenden Eintrag als "geändert"). Ohne diesen Check würde
            # gleich darunter ein Vergleichs-Upload von Y ausgelöst, den
            # OWUIs collectionweiter Duplicate-Check gegen GENAU dieses Y
            # zurückweist (400) -- die fällige Altentfernung von X würde NIE
            # erreicht (Dauerschleife).
            same_name_entries = [
                {"id": dup.get("id"),
                 "hash": (dup.get("meta") or {}).get("file_hash") or dup.get("hash")}
                for dup in same_name
            ]
            target_fid, old_candidates = _classify_kb_name_candidates(
                same_name_entries, _file_sha256(fp)
            )
            if target_fid is None and same_name_entries:
                # R7-02-N2 (Flo-Direktive 2026-11-19): die ungetrackten Module
                # landen hier; `meta.file_hash` (OWUI 0.11.3) weicht vom rohen
                # SHA-256 ab, OBWOHL der in DIESER KB gespeicherte Inhalt
                # byte-identisch ist -> `_classify_kb_name_candidates` verfehlt
                # ihn -> Vergleichs-Upload -> serverweite Duplicate-Kollision
                # (gegen die 5 fremden gleichnamigen Kopien) -> falsches
                # "fehlgeschlagen", obwohl der Inhalt bereits korrekt in DIESER
                # KB gebunden ist. Content-gebunden bestaetigen (nur die bereits
                # auf Dateiname UND aktive KB gefilterten Kandidaten), bevor
                # erneut hochgeladen wird.
                content_confirmed = _confirm_active_kb_file_by_content(
                    client, [e.get("id") for e in same_name_entries], _file_sha256(fp)
                )
                if content_confirmed:
                    target_fid = content_confirmed
                    old_candidates = [
                        e.get("id") for e in same_name_entries
                        if e.get("id") and e.get("id") != content_confirmed
                    ]

        # U2 (UPDATE_UX_REVIEW.md R2, 02_RESTAUFTRAG.md §U2): kein bereits
        # an DIESE KB gebundener Kandidat gefunden -- BEVOR neu hochgeladen
        # wird, nach einem sichtbaren, NOCH UNGEBUNDENEN Kandidaten mit
        # demselben Dateinamen und nachweislich identischem Inhalt suchen.
        # Entsteht typisch, wenn ein voriger Lauf den Kandidaten per
        # `_link_outcome_unclear`/Duplicate-Unklarheit erhalten (nicht
        # gelöscht), aber nie gebunden hat. LÄUFT jetzt unabhängig davon,
        # ob ein getrackter Altbestand aktiv gebunden war (s. Kommentar
        # oben an `all_files_now`) -- auch der normale Ersatz einer aktiv
        # getrackten Altversion erreicht diesen Suchpfad. Ein sichtbarer,
        # aber NICHT bestätigter Kandidat (`visible_unresolved_candidate`)
        # bleibt unten bewusst offen statt eines blinden Zweit-Uploads.
        visible_unresolved_candidate = False
        if target_fid is None:
            local_sha = _file_sha256(fp)
            reused_candidate_id, visible_unresolved_candidate = _find_unbound_reuse_candidate(
                client, all_files_now, fp.name, local_sha,
            )
            if reused_candidate_id:
                visible_unresolved_candidate = False

        if target_fid:
            # Y ist bereits identitätsgebunden verlinkt -- NICHT erneut
            # hochladen. Nur die übrigen gleichnamigen Kopien mit
            # abweichendem Hash (alte X) entfernen (A2-Semantik: Unlink
            # prüfen, delete nur nach Erfolg).
            distinct_old = [c for c in old_candidates if c and c != target_fid]
            cleanup_ok = True
            for old_id in distinct_old:
                unlinked = client.remove_file_from_knowledge(kb_id, old_id)
                if not unlinked:
                    cleanup_ok = False
                    print_error(
                        f"{fp.name}: Alte Version ({old_id[:12]}…) konnte nicht "
                        "entlinkt werden — alter UND neuer Inhalt bleiben "
                        "gleichzeitig verlinkt."
                    )
                    continue
                deleted = client.delete_file(old_id)
                if not deleted:
                    print_warn(
                        f"{fp.name}: Alte File-Entity ({old_id[:12]}…) nach "
                        "erfolgreichem Unlink nicht per delete_file bestätigt "
                        "— laut Backend entweder bereits mitentfernt "
                        "(Retention aus) oder bewusst zurückgehalten "
                        "(Retention an). KB-Bindung ist in jedem Fall sicher "
                        "beendet."
                    )
            if cleanup_ok:
                files_manifest[fp.name] = {"md5": md5_new, "file_id": target_fid}
                if idx % 3 == 0:
                    manifest["kb_files"] = files_manifest
                    _save_sync_manifest(repo, manifest)
                print_ok(
                    f"[{idx}/{total_changed}] {fp.name} — bereits korrekt verlinkt "
                    f"({target_fid[:12]}…), kein erneuter Upload; Altbestand entfernt."
                )
            else:
                link_failures.append(fp.name)
            continue

        if reused_candidate_id:
            # U2 (UPDATE_UX_REVIEW.md R2, 02_RESTAUFTRAG.md §U2): derselbe
            # bestehende Readiness-Vertrag wie beim frischen Upload -- ein
            # Content-/Uploadhash allein ist KEIN Beleg abgeschlossener
            # Extraktion. Bei Nicht-Bereitschaft bleibt der Kandidat
            # UNANGETASTET (kein Delete, er ist ein erhaltener Rest, keine
            # in DIESEM Lauf frisch erzeugte Orphan-Entity) -- derselbe
            # Deadline-Vertrag wie unten (`_file_ready_deadline_s`).
            file_ready_deadline_s = _file_ready_deadline_s(
                time.monotonic() - sync_start_ts, _default_file_ready_s,
            )
            if file_ready_deadline_s == 0.0:
                # U4 (UPDATE_UX_REVIEW.md U4, 02_RESTAUFTRAG.md §U4): das
                # äußere Prozessbudget ist bereits erschöpft -- selbst ein
                # sofortiges "completed" darf JETZT keinen neuen GET/Link-
                # Request mit vollem regulärem Timeout mehr starten (der
                # äußere Prozess kann während eines bereits laufenden
                # mutierenden Requests jederzeit hart beendet werden).
                print_warn(
                    f"[{idx}/{total_changed}] {fp.name}: erhaltener Kandidat "
                    f"({reused_candidate_id[:12]}…) — äußeres Prozessbudget bereits "
                    "erschöpft, kein neuer Link-Versuch mehr in diesem Lauf. NICHT "
                    "gelöscht, NICHT erneut hochgeladen. Nächster `--sync` versucht "
                    "erneut mit frischem Budget."
                )
                link_failures.append(fp.name)
                continue
            print_info(
                f"[{idx}/{total_changed}] {fp.name}: warte auf Verarbeitungsbereitschaft "
                f"des erhaltenen Kandidaten ({reused_candidate_id[:12]}…)…"
            )
            readiness = wait_for_file_ready(
                client, reused_candidate_id, deadline_s=file_ready_deadline_s,
            )
            if not readiness.ready:
                print_warn(
                    f"[{idx}/{total_changed}] {fp.name}: erhaltener Kandidat "
                    f"({reused_candidate_id[:12]}…) nicht rechtzeitig verarbeitungsbereit "
                    f"({readiness.status}: {readiness.detail}) — NICHT gelöscht, NICHT "
                    "erneut hochgeladen, Manifest NICHT aktualisiert. Nächster `--sync` "
                    "prüft erneut."
                )
                link_failures.append(fp.name)
                continue

            # U2: der Kandidat ist bereits hochgeladen und inhaltlich
            # bestätigt (nachweislich gleicher SHA-256) -- NUR noch verlinken,
            # KEIN zweiter Upload. Bei jedem Nicht-Erfolg bleibt der Kandidat
            # UNANGETASTET (kein Delete) -- er ist kein in DIESEM Lauf frisch
            # erzeugter Orphan, sondern ein erhaltener Rest aus einem früheren
            # Lauf; dieselbe erhaltende Grenze wie B2/`_link_outcome_unclear`
            # gilt hier genauso, nur jetzt auch für den WIEDERHOLTEN Versuch.
            print_info(
                f"[{idx}/{total_changed}] {fp.name}: verknüpfe erhaltenen Kandidaten "
                f"({reused_candidate_id[:12]}…) mit Knowledge Base…"
            )
            # U4-Restnachzug (UPDATE_UX_REVIEW.md U4, 02_RESTAUFTRAG.md §U4):
            # die waehrend des Readiness-Waits verstrichene Zeit wird HIER,
            # direkt vor dem Link (einer neuen Mutation), erneut eingerechnet
            # -- vorher blieb der Rest nach dem Readiness-Read ungeprueft und
            # der Link lief mit dem vollen 360s-/konfigurierten Default.
            link_outer_remaining_s = _remaining_outer_budget_s(time.monotonic() - sync_start_ts)
            linked = _call_with_capped_timeout(
                client.add_file_to_knowledge, kb_id, reused_candidate_id,
                outer_remaining_s=link_outer_remaining_s,
            )
            if linked:
                # U2 (Tabelle Zeile 3, UPDATE_UX_REVIEW.md R2): eine bereits
                # aktiv gebundene Altversion (`old_candidates`, z.B. aus dem
                # getrackten `tracked_active`-Zweig) wird erst JETZT, nach
                # erfolgreich bestätigtem Ersatz, bereinigt -- dieselbe A2-
                # Semantik (Unlink prüfen, delete nur nach Erfolg) wie beim
                # `target_fid`-Zweig oben. Bestätigte Altversion bleibt bis
                # zum gültigen Ersatz erhalten.
                distinct_old = [c for c in old_candidates if c and c != reused_candidate_id]
                cleanup_ok = True
                for old_id in distinct_old:
                    unlinked = client.remove_file_from_knowledge(kb_id, old_id)
                    if not unlinked:
                        cleanup_ok = False
                        print_error(
                            f"{fp.name}: Alte Version ({old_id[:12]}…) konnte nicht "
                            "entlinkt werden — alter UND neuer Inhalt bleiben "
                            "gleichzeitig verlinkt."
                        )
                        continue
                    deleted = client.delete_file(old_id)
                    if not deleted:
                        print_warn(
                            f"{fp.name}: Alte File-Entity ({old_id[:12]}…) nach "
                            "erfolgreichem Unlink nicht per delete_file bestätigt "
                            "— laut Backend entweder bereits mitentfernt "
                            "(Retention aus) oder bewusst zurückgehalten "
                            "(Retention an). KB-Bindung ist in jedem Fall sicher "
                            "beendet."
                        )
                if not cleanup_ok:
                    link_failures.append(fp.name)
                    continue
                files_manifest[fp.name] = {"md5": md5_new, "file_id": reused_candidate_id}
                if idx % 3 == 0:
                    manifest["kb_files"] = files_manifest
                    _save_sync_manifest(repo, manifest)
                print_ok(
                    f"[{idx}/{total_changed}] {fp.name} — erhaltener Kandidat "
                    f"({reused_candidate_id[:12]}…) jetzt verlinkt, kein erneuter Upload."
                )
            elif getattr(client, "last_add_file_duplicate", False):
                print_error(
                    f"Unklar: {fp.name} — erhaltener Kandidat ({reused_candidate_id[:12]}…) "
                    "kollidiert mit einem collection-weiten Duplicate-Content-Signal; das "
                    "bestätigt NICHT, dass ausgerechnet dieser Kandidat schon gebunden ist. "
                    "NICHT gelöscht, NICHT erneut hochgeladen, aber unbestätigt. Manifest "
                    "NICHT aktualisiert."
                )
                link_failures.append(fp.name)
            elif _link_outcome_unclear(client):
                print_warn(
                    f"[{idx}/{total_changed}] Unklar: {fp.name} — erhaltener Kandidat "
                    f"({reused_candidate_id[:12]}…), Linkausgang erneut ohne Serverantwort "
                    "(Transportfehler). NICHT gelöscht, NICHT erneut hochgeladen, aber "
                    "weiterhin unbestätigt. Nächster `--sync` prüft erneut."
                )
                link_failures.append(fp.name)
            else:
                print_warn(
                    f"[{idx}/{total_changed}] KB-Link erneut fehlgeschlagen für erhaltenen "
                    f"Kandidaten {fp.name} ({reused_candidate_id[:12]}…) — NICHT gelöscht, "
                    "NICHT erneut hochgeladen, Manifest NICHT aktualisiert. Nächster `--sync` "
                    "versucht erneut."
                )
                link_failures.append(fp.name)
            continue

        if visible_unresolved_candidate:
            # U2 (UPDATE_UX_REVIEW.md R2, 02_RESTAUFTRAG.md §U2): ein
            # sichtbarer, gleichnamiger, noch ungebundener Kandidat konnte
            # WEDER per Hash NOCH per Content-Fallback bestätigt werden --
            # die Frage, ob das dieselbe eigene offene Änderung ist, bleibt
            # ungeklärt. "Bei ungeklärter eigener offener Änderung offen
            # bleiben" heißt hier: KEIN blinder Zweit-Upload der lokalen
            # Solldatei, KEIN Delete des ungeklärten Kandidaten. Nächster
            # `--sync` prüft erneut (z.B. wenn die Extraktion inzwischen
            # abgeschlossen und damit per Content-Fallback lesbar ist).
            print_warn(
                f"[{idx}/{total_changed}] Unklar: {fp.name} — ein sichtbarer gleichnamiger, "
                "noch ungebundener Kandidat konnte nicht als derselbe offene Änderung bestätigt "
                "werden. NICHT gelöscht, KEIN zweiter Upload. Nächster `--sync` prüft erneut."
            )
            link_failures.append(fp.name)
            continue

        # Neue Version hochladen, WÄHREND die alte(n) Version(en) noch hängen.
        # U4 (UPDATE_UX_REVIEW.md U4, 02_RESTAUFTRAG.md §U4): echter
        # Produkttext VOR dem langen Schritt, nicht erst nach dessen
        # Ergebnis -- sichtbar im gestreamten Prozessoutput.
        print_info(f"[{idx}/{total_changed}] {fp.name}: Upload startet…")
        # U4-Restnachzug (UPDATE_UX_REVIEW.md U4, 02_RESTAUFTRAG.md §U4): die
        # bis hierhin verstrichene Zeit wird VOR dieser Mutation eingerechnet
        # -- derselbe Nachzug wie bei Readiness-GET/Link-POST oben.
        upload_outer_remaining_s = _remaining_outer_budget_s(time.monotonic() - sync_start_ts)
        new_file_id = _call_with_capped_timeout(
            client.do_upload_file, fp, outer_remaining_s=upload_outer_remaining_s,
        )
        if not new_file_id:
            print_error(f"Upload fehlgeschlagen: {fp.name} — überspringe, Altbestand unangetastet.")
            # WP-F1-N8 (R1): vorher KEIN link_failures-Append -- die Datei
            # war weder im Manifest (gut) noch in link_failures (schlecht),
            # die Summary zählte sie fälschlich als "geändert erfolgreich"
            # und `sys.exit(1)` blieb aus. Ein echter erneuter Uploadfehler
            # muss den Lauf ehrlich unvollständig machen.
            link_failures.append(fp.name)
            continue

        # UPD-1: Readiness VOR dem Link-Versuch -- siehe `wait_for_file_ready`-
        # Docstring. Nicht-Bereitschaft wird hier sofort behandelt (vor jeder
        # Unlink/Delete-Logik der alten Version(en)); `old_candidates` bleibt
        # dabei vollständig unangetastet (kein `distinct_old` wird überhaupt
        # berechnet).
        # U4: Deadline am noch verbleibenden ÄUSSEREN Prozessbudget deckeln
        # (s. `_file_ready_deadline_s`) -- ein später Batch in `changed`
        # bekommt damit weniger Wartezeit zugestanden, statt den äußeren
        # 600s-Rahmen zu überlaufen und den Prozess hart killen zu lassen.
        file_ready_deadline_s = _file_ready_deadline_s(
            time.monotonic() - sync_start_ts, _default_file_ready_s,
        )
        if file_ready_deadline_s == 0.0:
            # U4-Restnachzug: äußeres Prozessbudget bereits erschöpft --
            # KEIN neuer GET/Link-Request mehr mit vollem regulärem
            # Timeout. Die verwaiste neue File-Entity wird trotzdem
            # entfernt (derselbe Aufräumpfad wie bei `pending_deadline`
            # unten) -- sie trägt noch keinen bestätigten Link.
            client.delete_file(new_file_id)
            print_warn(
                f"[{idx}/{total_changed}] {fp.name}: äußeres Prozessbudget bereits "
                "erschöpft, kein neuer Readiness-/Link-Versuch mehr in diesem Lauf. "
                "Altbestand unangetastet, verwaiste neue File-Entity entfernt. "
                "Nächster `--sync` wiederholt den Upload mit frischem Budget."
            )
            link_failures.append(fp.name)
            continue
        print_info(f"[{idx}/{total_changed}] {fp.name}: warte auf Verarbeitungsbereitschaft…")
        readiness = wait_for_file_ready(client, new_file_id, deadline_s=file_ready_deadline_s)
        if not readiness.ready:
            client.delete_file(new_file_id)
            print_warn(
                f"[{idx}/{total_changed}] {fp.name}: neuer Inhalt wurde nicht rechtzeitig "
                f"verarbeitungsbereit ({readiness.status}: {readiness.detail}) — Altbestand "
                "unangetastet, verwaiste neue File-Entity entfernt. Nächster `--sync` "
                "wiederholt den Upload."
            )
            link_failures.append(fp.name)
            continue
        print_info(f"[{idx}/{total_changed}] {fp.name}: verknüpfe mit Knowledge Base…")

        # An KB anhängen (nach bestätigter Readiness).
        # U4-Restnachzug (UPDATE_UX_REVIEW.md U4, 02_RESTAUFTRAG.md §U4): die
        # waehrend des Readiness-Waits verstrichene Zeit wird HIER, direkt vor
        # dieser Mutation, erneut eingerechnet -- derselbe Nachzug wie im
        # Reuse-Pfad oben.
        link_outer_remaining_s = _remaining_outer_budget_s(time.monotonic() - sync_start_ts)
        linked = _call_with_capped_timeout(
            client.add_file_to_knowledge, kb_id, new_file_id,
            outer_remaining_s=link_outer_remaining_s,
        )

        # No-Loss-Guard (wie complete_orphaned_kb_install): niemals eine
        # alte ID löschen, die zufällig mit der frischen new_file_id
        # identisch wäre.
        distinct_old = [c for c in old_candidates if c and c != new_file_id]

        if linked:
            # Ersatz steht bestätigt -- jetzt sicher, die alte(n) Version(en)
            # zu entfernen. Backendsemantik (OWUI knowledge.py:1593-1659):
            # das Unlink beendet die KB-Bindung UND löscht per Default (not
            # ENABLE_KNOWLEDGE_FILE_RETENTION) die File-Entity gleich mit --
            # ein separates delete_file danach trifft normal bereits eine
            # entfernte Entity (bestätigte Abwesenheit, KEIN Fehler; kein
            # zweiter redundanter 200 verlangt). Nur ein fehlgeschlagenes
            # Unlink ist der echte Korrektheitsfehler (alte UND neue Version
            # blieben gleichzeitig verlinkt).
            cleanup_ok = True
            for old_id in distinct_old:
                unlinked = client.remove_file_from_knowledge(kb_id, old_id)
                if not unlinked:
                    # N7-A2 (Vera-BLOCKER behoben): KEIN delete_file bei
                    # fehlgeschlagenem Unlink -- sonst löscht die ungated
                    # DELETE-Route die alte Entity, obwohl die KB-Bindung noch
                    # besteht (tote Referenz), und die Meldung „bleiben
                    # gleichzeitig verlinkt" wäre falsch. Alte Version bleibt
                    # unangetastet + verlinkt, sichtbar + wiederaufnehmbar.
                    cleanup_ok = False
                    print_error(
                        f"{fp.name}: Alte Version ({old_id[:12]}…) konnte nicht "
                        "entlinkt werden — alter UND neuer Inhalt bleiben "
                        "gleichzeitig verlinkt."
                    )
                    continue
                deleted = client.delete_file(old_id)
                if not deleted:
                    print_warn(
                        f"{fp.name}: Alte File-Entity ({old_id[:12]}…) nach "
                        "erfolgreichem Unlink nicht per delete_file bestätigt "
                        "— laut Backend entweder bereits mitentfernt "
                        "(Retention aus) oder bewusst zurückgehalten "
                        "(Retention an). KB-Bindung ist in jedem Fall sicher "
                        "beendet."
                    )
            files_manifest[fp.name] = {"md5": md5_new, "file_id": new_file_id}
            # Alle 3 Files ein Manifest-Zwischen-Write, damit bei Abbruch
            # (Strom weg, User Ctrl-C) der bisherige Fortschritt nicht verloren ist.
            if idx % 3 == 0:
                manifest["kb_files"] = files_manifest
                _save_sync_manifest(repo, manifest)
            elapsed_total = int(time.time() - sync_t0)
            if cleanup_ok:
                print_ok(
                    f"[{idx}/{total_changed}] {fp.name} — neu {new_file_id[:12]}… "
                    f"(laufend: {elapsed_total // 60}m {elapsed_total % 60:02d}s)"
                )
            else:
                # Neuer Inhalt ist verlinkt und im Manifest, aber die alte
                # Version hängt noch zusätzlich -- sichtbar + wiederaufnehmbar,
                # kein stiller Erfolg.
                link_failures.append(fp.name)
        elif getattr(client, "last_add_file_duplicate", False):
            # N7-A1, übertragen: das Duplicate-Signal ist COLLECTION-WEIT
            # (retrieval.py:1666-1685), die 400-Antwort nennt keine file_id
            # (knowledge.py:1477-1482) -- es gibt keine Möglichkeit, daraus
            # abzulesen, dass ausgerechnet einer der `old_candidates` (und
            # nicht eine andere Datei derselben KB) den passenden Inhalt
            # trägt. Alte Kandidaten bleiben unangetastet UND unbestätigt --
            # der unbenutzte Vergleichs-Upload wird verworfen (er wurde nie
            # verlinkt, trifft also keinen bestätigten Bestand).
            client.delete_file(new_file_id)
            print_error(
                f"Unklar: {fp.name} — OpenWebUI meldet Duplicate-Content, das "
                "bestätigt aber NICHT, dass ausgerechnet der bisherige "
                "Altbestand selbst den neuen Inhalt trägt (der Treffer kann "
                "von einer anderen Datei derselben Wissensbasis stammen). "
                "Altbestand bleibt unangetastet, aber unbestätigt. Manifest "
                "NICHT aktualisiert."
            )
            link_failures.append(fp.name)
        elif _link_outcome_unclear(client):
            # U4: Transportfehler, keine Serverantwort -- der Link kann
            # serverseitig bereits gesetzt worden sein, bevor die Antwort
            # verlorenging. Neue File-Entity NICHT blind löschen (kein
            # Delete auf Verdacht), Altbestand bleibt ebenfalls unangetastet.
            print_warn(
                f"[{idx}/{total_changed}] Unklar: {fp.name} — Linkausgang ohne "
                f"Serverantwort (Transportfehler), neue File-Entity "
                f"({new_file_id[:12]}…) NICHT gelöscht, aber unbestätigt. "
                f"Manifest NICHT aktualisiert. Nächster `--sync` prüft erneut."
            )
            link_failures.append(fp.name)
        else:
            # WICHTIG: Kein Manifest-Update bei fehlgeschlagenem Link, echter
            # Link-Fehler (keine Duplicate-Signatur) -- Altbestand bleibt
            # unangetastet (wurde NICHT vorab gelöscht), aber auch NICHT
            # bestätigt. Nur die verwaiste (nie verlinkte) neue File-Entity
            # wird aufgeräumt.
            client.delete_file(new_file_id)
            # U4 (UPDATE_UX_REVIEW.md R4, 02_RESTAUFTRAG.md §U4): ein
            # einzelner Link-Fehler bei EINER Datei ist kein Full-Rebuild-
            # Fall -- der bisherige Pauschalrat "Bei wiederholtem Fehler:
            # python setup.py (Full-Rebuild)" erschien unbedingt, auch beim
            # allerersten Fehlschlag. Stattdessen den konkreten erhaltenen
            # Rest (GENAU diese Datei, Altbestand unangetastet) und den
            # vorhandenen gezielten Menüretry nennen ([4] im Launcher ruft
            # genau diesen `--sync` erneut, holt NUR die offenen Dateien
            # nach).
            print_warn(
                f"[{idx}/{total_changed}] KB-Link fehlgeschlagen für {fp.name} — "
                f"Manifest NICHT aktualisiert, Altbestand unangetastet, "
                f"verwaiste neue File-Entity entfernt. Betrifft nur diese Datei; "
                f"Menü [4] (oder `python setup.py --sync`) holt gezielt nur "
                f"{fp.name} nach."
            )
            link_failures.append(fp.name)

    # 2b. Entfernte Dateien: entlinken + löschen
    for name in removed_names:
        tracked = files_manifest.get(name) or {}
        fid = tracked.get("file_id")
        if not fid:
            files_manifest.pop(name, None)
            continue
        # U6: dieselbe erhaltende Behandlung wie im Ersatzpfad oben --
        # ein fehlgeschlagenes Unlink ist ein Halt, kein stilles Weiterlöschen.
        # Manifesteintrag bleibt stehen, Entity bleibt verlinkt + sichtbar,
        # naechster `--sync` versucht Unlink + Entfernen erneut.
        unlinked = client.remove_file_from_knowledge(kb_id, fid)
        if not unlinked:
            print_error(
                f"{name}: Unlink fehlgeschlagen — Datei bleibt in der KB "
                "verlinkt und im Manifest, Entfernen NICHT bestätigt."
            )
            link_failures.append(name)
            continue
        deleted = client.delete_file(fid)
        if not deleted:
            print_warn(
                f"{name}: File-Entity nach erfolgreichem Unlink nicht per "
                "delete_file bestätigt — laut Backend entweder bereits "
                "mitentfernt (Retention aus) oder bewusst zurückgehalten "
                "(Retention an). KB-Bindung ist in jedem Fall sicher beendet."
            )
        print_ok(f"Entfernt: {name}")
        files_manifest.pop(name, None)

    manifest["kb_files"] = files_manifest
    manifest["last_sync"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _save_sync_manifest(repo, manifest)

    print()
    if link_failures:
        print_header("Sync abgeschlossen (mit Fehlern).")
        print_info(
            f"Preset: {preset.get('name', preset_id)} · KB: {kb_id} · "
            f"geändert erfolgreich: {len(changed) - len(link_failures)}, "
            f"fehlgeschlagen: {len(link_failures)}, entfernt: {len(removed_names)}."
        )
        # Harter Fehler-Exit: Der Manifest-Eintrag der gescheiterten Dateien
        # wurde bewusst NICHT aktualisiert, ein erneuter `--sync` holt sie also
        # automatisch nach. Aber der Lauf darf nicht als Erfolg gelten — sonst
        # meldet der Launcher [4] "fertig", obwohl Module fehlen.
        print_error(
            f"{len(link_failures)} Datei(en) nicht verknüpft/entfernt: {', '.join(link_failures)}."
        )
        # U4 (UPDATE_UX_REVIEW.md R4, 02_RESTAUFTRAG.md §U4): statt einer
        # unbedingten Shell-/Timeoutvariable-Empfehlung ("Bei wiederholtem
        # Fehler / langsamer Hardware: export OWUI_ADD_FILE_TIMEOUT=600 ...")
        # den bereits vorhandenen GEZIELTEN Menüretry nennen -- der holt
        # exakt diese offen gebliebenen Dateien nach, kein globales
        # Timeout-Hochsetzen und keine neue Pauschale.
        print_info(
            "     Menü [4] im Launcher (oder `python setup.py --sync`) holt "
            "gezielt nur die oben genannten offenen Dateien nach — bisherige "
            "Version bleibt bis dahin erhalten."
        )
        _print_sync_machine_summary(kb_files, files_manifest, kb_failed=link_failures)
        sys.exit(1)

    print_header("Sync abgeschlossen.")
    print_info(
        f"Preset: {preset.get('name', preset_id)} · KB: {kb_id} · "
        f"geändert erfolgreich: {len(changed) - len(link_failures)}, "
        f"fehlgeschlagen: {len(link_failures)}, entfernt: {len(removed_names)}."
    )
    if opts.get("no_verify"):
        _print_sync_machine_summary(kb_files, files_manifest, kb_failed=link_failures)
        return
    # Retrieval-Verify als Smoke-Check (wenn verify-Block vorhanden)
    verify_cfg = cfg.get("verify") or {}
    if verify_cfg:
        print()
        _run_verify_retrieval(client, kb_id, verify_cfg)

    # Coverage-Check: beweist auch beim Update, dass ALLE Wissensdateien in
    # der KB liegen — nicht nur die in diesem Lauf geänderten. Fängt den Fall
    # "eine alte Datei ist irgendwann aus der KB gefallen" (z.B. früherer
    # abgebrochener Lauf). Fehlende Datei → harter Exit, damit Launcher [4]
    # nicht fälschlich "fertig" meldet.
    print()
    coverage_missing, coverage_undetermined = _run_coverage_check(
        client, kb_id, [fp.name for fp in kb_files], repo, manifest
    )
    if coverage_missing:
        # U3 (UPDATE_UX_REVIEW.md R3, 02_RESTAUFTRAG.md §U3): der Coverage-
        # Fehlteil gehört in DIESELBE Summary wie `link_failures` -- vorher
        # verschwand er dort (die Summary kannte nur `link_failures`, nicht
        # den Coverage-eigenen Fehlteil), ein Re-Check hätte "kb_confirmed"
        # ggf. fälschlich hoch gezeigt. U3-Restnachzug: `coverage_undetermined`
        # geht jetzt mit, statt am Caller verworfen zu werden.
        _print_sync_machine_summary(
            kb_files, files_manifest, kb_failed=list(link_failures) + coverage_missing,
            coverage_undetermined=coverage_undetermined,
        )
        sys.exit(1)
    _print_sync_machine_summary(kb_files, files_manifest, kb_failed=link_failures)


def run_reset(repo: Path, cfg: dict, opts: Optional[dict] = None) -> None:
    """Totales Reset: OpenWebUI-State (Preset + KB + Vektoren + Files +
    lokales Sync-Manifest) komplett plattmachen, dann `run_setup()` neu starten.

    Behalten bleiben bewusst:
      - `~/.openwebui_env` (Keys — damit der Rebuild ohne Browser-A/B/C auskommt)
      - Der OpenWebUI-Container und dessen Admin-Account
      - LiteLLM-Container (nur wenn ``opts['reset_litellm']`` gesetzt wird,
        dann wird der Container inklusive `scripts/litellm/.env` entfernt
        und der LiteLLM-Install-Schritt im `run_setup` bietet sich erneut an)

    Wird vom Launcher-Menüpunkt [7] aufgerufen mit expliziter Bestaetigung.
    """
    opts = opts or {}
    project = cfg["project"]
    # Multi-Variant: ALLE Varianten-Presets löschen, nicht nur eins.
    reset_preset_ids = [v["preset_id"] for v in cfg["variants"].values()]
    _auto_load_owui_env()

    print_header(f"{project} – Reset")

    # 1) OpenWebUI erreichbar?
    url = os.environ.get("OPENWEBUI_URL", "").strip() or "http://localhost:8080"
    api_key = os.environ.get("OPENWEBUI_API_KEY", "").strip()
    if not api_key:
        print_error(
            "OPENWEBUI_API_KEY fehlt — Reset kann OpenWebUI nicht aufräumen.\n"
            "  Nutze Menüpunkt [5] (API-Keys ändern), dann Reset erneut."
        )
        sys.exit(1)

    client = APIClient(url, api_key)
    if not client.check_health():
        print_error(f"OpenWebUI nicht erreichbar unter {url}. Reset abgebrochen.")
        sys.exit(1)

    # ══ WP-N1-A1/A2: derselbe Preflight-Vorabentscheid wie in `run_setup` --
    # ALLE nötigen Lesungen (KB-Liste, Datei-Zugehörigkeit + Sharing-Schutz)
    # VOR der ersten destruktiven Mutation (bisher löschte Schritt 2 die
    # Presets, bevor KB/Datei-Zugehörigkeit überhaupt gelesen war). Unklare
    # Lage stoppt HIER mit sys.exit(1), bevor überhaupt etwas gelöscht
    # wird. Kein realer Reset, kein produktiver Rebuild -- nur derselbe
    # Vorabentscheid wie im betroffenen Setup-Pfad. ══

    # WP-P2-A2: exakte Namensgleichheit statt `startswith(project)` -- ein
    # reiner Projektpräfix-Match würde auch fremde KBs mit ähnlichem Namen
    # (z.B. eine Test-KB "<Projekt>-P1-Test") als "projektzugehörig"
    # einstufen und mitreißen. `project` selbst ist nur der Default-
    # Teilstring dieses Namens, keine eigenständige Identität.
    kb_name = cfg.get("kb_name", f"{project} Wissensspeicher")

    all_kbs = client.list_knowledge()
    if client.last_knowledge_status != 200 or not client.last_knowledge_body_ok:
        print_error(
            f"Knowledge-Base-Bestand von OpenWebUI nicht lesbar/unklar "
            f"(HTTP {client.last_knowledge_status}) — Reset abgebrochen VOR "
            "jeder Mutation (sicherer Halt)."
        )
        sys.exit(1)

    target_kbs = [kb for kb in all_kbs if (kb.get("name") or "") == kb_name]
    target_kb_ids = {kb["id"] for kb in target_kbs if kb.get("id")}
    other_existing_kbs = [kb for kb in all_kbs if kb.get("id") not in target_kb_ids]

    kb_files = discover_knowledge_files(repo, cfg)
    our_filenames = {fp.name for fp in kb_files}
    old_files: list[dict] = []
    if target_kb_ids:
        try:
            all_files = client.list_files()
        except Exception as e:
            print_error(
                f"Dateibestand von OpenWebUI nicht lesbar ({e.__class__.__name__}: {e}) — "
                "Reset abgebrochen VOR jeder Mutation (sicherer Halt)."
            )
            sys.exit(1)
        files_complete = getattr(client, "last_files_complete", True)
        if not (isinstance(all_files, list) and files_complete):
            print_error(
                "Dateibestand von OpenWebUI unvollständig/unklar gelesen — Reset "
                "abgebrochen VOR jeder Mutation (sicherer Halt)."
            )
            sys.exit(1)
        old_files = [
            f for f in all_files
            if f.get("filename") in our_filenames
            and (f.get("meta") or {}).get("collection_name") in target_kb_ids
        ]

        # WP-N1-A2: derselbe Schutz-Check wie in `run_setup` -- `collection_
        # name` allein beweist keine Exklusivität gegenüber einer fremden
        # KB; unbelegbare Exklusivität bleibt konservativ erhalten.
        protected_ids: set[str] = set()
        if old_files and other_existing_kbs:
            candidate_ids = {f.get("id") for f in old_files if f.get("id")}
            for other_kb in other_existing_kbs:
                other_id = other_kb.get("id")
                if not other_id:
                    continue
                member_ids = client.get_knowledge_files(other_id)
                if member_ids is None:
                    protected_ids |= candidate_ids
                    continue
                protected_ids |= (candidate_ids & set(member_ids))
        if protected_ids:
            print_warn(
                f"{len(protected_ids)} Datei(en) bleiben erhalten — Exklusivität "
                "gegenüber einer fremden Knowledge Base nicht sicher belegt oder "
                "Datei wird dort nachweislich mitverwendet."
            )
            old_files = [f for f in old_files if f.get("id") not in protected_ids]

    # WP-N3-K3-1: dieselbe begrenzte Zielbindung wie der Setup-Preflight fuer
    # das gewaehlte Preset (s. unten "Gewaehltes Preset" in `run_setup`) --
    # bisher wurden die Reset-Presets ungelesen geloescht; ein Preset mit
    # positiv fremder oder unlesbarer `meta.knowledge`-Bindung war danach
    # nicht mehr rekonstruierbar (ein spaeterer Setup-Guard sieht nur noch
    # ein bestaetigtes 404). Rein lesend VOR dem ersten Presetdelete klaeren,
    # keine Mutation in dieser Schleife.
    # WP-N4-A1: den je-ID bestaetigten Praesenzentscheid aus GENAU diesem
    # Preflight bis zur Deletephase mitfuehren -- bisher fuehrte ein
    # bestaetigtes GET404 hier nur zu `continue` (keine Mutation in DIESER
    # Schleife), die SPAETERE Delete-Schleife rief `delete_model` trotzdem
    # fuer jede konfigurierte ID auf. Ein bestaetigt fehlendes Preset bekam
    # dadurch unnoetig einen Delete-POST (und im negativen Fall einen
    # erfundenen Fehler, wenn das Backend auf ein bereits bestaetigt
    # abwesentes Objekt z.B. mit 401 statt 404 antwortet). Nur IDs, die hier
    # ein gueltiges GET200 mit zulaessiger Zielbindung durchlaufen, gelten
    # als bestaetigt vorhanden und werden unten tatsaechlich an
    # `delete_model` gegeben.
    confirmed_present_preset_ids: set[str] = set()
    for preset_id in reset_preset_ids:
        existing_preset = client.get_model(preset_id)
        if existing_preset is None:
            if client.last_model_status == 404:
                continue  # bestätigt nicht installiert — nichts zu binden
            print_error(
                f"Preset '{preset_id}' nicht lesbar (HTTP {client.last_model_status}) — "
                "Zielbindung vor dem Reset nicht bestätigbar. Reset abgebrochen VOR "
                "jeder Mutation (sicherer Halt)."
            )
            sys.exit(1)
        preset_knowledge = (existing_preset.get("meta") or {}).get("knowledge")
        if preset_knowledge is None:
            print_error(
                f"Preset '{preset_id}' hat kein belegtes `meta.knowledge`-Feld "
                "(fehlend/None) — ohne bestätigte Backend-Semantik keine "
                "stillschweigende Gleichsetzung mit einer bestätigten Leerliste. "
                "Reset abgebrochen VOR jeder Mutation (sicherer Halt)."
            )
            sys.exit(1)
        if not isinstance(preset_knowledge, list):
            print_error(
                f"Preset '{preset_id}' hat ein unklares/formfalsches "
                "`meta.knowledge`-Feld — Zielbindung nicht bestimmbar. Reset "
                "abgebrochen VOR jeder Mutation (sicherer Halt)."
            )
            sys.exit(1)
        for entry in preset_knowledge:
            if not (isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry.get("id") != ""):
                print_error(
                    f"Preset '{preset_id}' hat einen nicht interpretierbaren "
                    "`meta.knowledge`-Eintrag — Zielbindung nicht bestimmbar. Reset "
                    "abgebrochen VOR jeder Mutation (sicherer Halt)."
                )
                sys.exit(1)
            if entry["id"] not in target_kb_ids:
                print_error(
                    f"Preset '{preset_id}' zeigt aktuell auf Knowledge Base "
                    f"'{entry['id']}' — das stimmt NICHT mit der über den Namen "
                    "gefundenen Projekt-KB überein. Reset abgebrochen VOR jeder "
                    "Mutation (sicherer Halt, keine geratene Zielbindung)."
                )
                sys.exit(1)
        confirmed_present_preset_ids.add(preset_id)

    # ══ Ab hier beginnen die eigentlichen destruktiven Mutationen. ══

    # 2) Alle Varianten-Presets löschen (falls vorhanden)
    # WP-N2-A-R0: `ok` VOR der Abwesenheitsklassifikation auswerten --
    # `delete_model` liefert bei einem echten HTTP-Fehler (z.B. 500)
    # `(False, False)`; das vorherige `elif not existed` griff dafür genauso
    # wie fuer ein bestaetigtes 404/401 und meldete den Fehlerfall faelschlich
    # als "war nicht vorhanden". Ein Lesefehler ist KEINE bestaetigte
    # Abwesenheit -- hier ehrlich als Fehler melden.
    # WP-N3-K1: ein fehlgeschlagener Preset-Delete darf NICHT mehr nur
    # geloggt werden und den Reset trotzdem bis zur KB-/Datei-/Manifest-
    # Aufraeumung und zum automatischen Neuaufbau durchlaufen lassen -- ein
    # ueberlebender Sibling zeigt dann weiterhin auf die gleich entfernte
    # alte KB, die trotzdem geloescht wird, und ein spaeterer Neuaufbau
    # erkennt den kaputten Sibling nicht mehr (die alte KB ist schon weg).
    # Jeder einzelne Delete-VERSUCH laeuft hier noch zu Ende (keine komplette
    # Atomizitaet, s. Kommentar oben); DANACH haelt ein Fehlerende VOR den
    # abhaengigen Schritten.
    failed_preset_ids: list[str] = []
    for preset_id in reset_preset_ids:
        # WP-N4-A1: fuer eine im Preflight bereits bestaetigt ABWESENDE ID
        # (GET404) findet hier kein Delete-POST mehr statt -- der
        # Preflight-Entscheid wird tatsaechlich verwendet statt nur gelesen
        # und verworfen. Nur bestaetigt VORHANDENE IDs werden geloescht.
        if preset_id not in confirmed_present_preset_ids:
            print_info(f"Preset '{preset_id}' war nicht vorhanden — übersprungen.")
            continue
        existed, ok = client.delete_model(preset_id)
        if not ok:
            failed_preset_ids.append(preset_id)
            print_error(
                f"Preset '{preset_id}' nicht loeschbar (HTTP-/Auth-Fehler) — "
                "kein bestaetigtes Nichtvorhandensein, echter Teilfehler."
            )
        elif existed:
            print_ok(f"Preset '{preset_id}' entfernt.")
        else:
            print_info(f"Preset '{preset_id}' war nicht vorhanden — übersprungen.")

    if failed_preset_ids:
        print_error(
            "Reset abgebrochen: mindestens ein Preset konnte nicht entfernt werden "
            f"({', '.join(failed_preset_ids)}). Kein KB-/Datei-/Vektor-/Manifest-"
            "Schritt, kein 'Reset abgeschlossen', kein automatischer Neuaufbau auf "
            "Basis eines Teilzustands."
        )
        sys.exit(1)

    # 3) Die KB mit dem tatsächlichen Projekt-KB-Namen (identisch zu
    #    `run_setup`s `kb_name`-Berechnung, meist genau eine) — inklusive
    #    Vektoren.
    removed_kbs = 0
    removed_kb_ids: set[str] = set()
    failed_kb_ids: list[str] = []
    for kb in target_kbs:
        kb_id = kb.get("id")
        if not kb_id:
            continue
        # Erst Vektor-Collection leeren, dann KB-Entry killen (verhindert
        # verwaiste Chroma-Ordner auf dem OpenWebUI-Volume).
        client.reset_kb_vectors(kb_id)
        # WP-N1-A3: Mutationserfolg auswerten -- ein konkreter Fehler darf
        # nicht als gelungene Entfernung durchlaufen oder eine ungesicherte
        # Dateilöschung auf Basis einer nur angenommenen Entfernung auslösen.
        if client.delete_knowledge(kb_id):
            removed_kbs += 1
            removed_kb_ids.add(kb_id)
        else:
            failed_kb_ids.append(kb_id)
            print_error(
                f"Knowledge Base '{kb_id}' konnte nicht entfernt werden "
                f"({removed_kbs}/{len(target_kbs)} vor diesem Fehler erfolgreich entfernt)."
            )

    # WP-N2-A-R2: ein fehlgeschlagenes KB-Delete muss HIER als Teilfehler
    # enden -- bisher lief der Reset trotz Fehler bis zu Manifest-Loeschung,
    # "Reset abgeschlossen" und automatischem run_setup-Neuaufbau weiter;
    # bei NULL erfolgreichen Deletes erschien zusaetzlich die irrefuehrende
    # "Keine projektzugehörige KB gefunden"-Meldung, obwohl eine bekannte KB
    # nur nicht entfernt werden konnte. Kein Manifest-Write/-Delete, keine
    # Dateiloeschung, kein Neuaufbau auf Basis dieses Teilzustands.
    if failed_kb_ids:
        print_error(
            "Reset abgebrochen: mindestens eine Knowledge Base konnte nicht entfernt "
            f"werden ({removed_kbs}/{len(target_kbs)} erfolgreich entfernt; weiterhin "
            f"vorhanden: {', '.join(failed_kb_ids)}). Kein Sync-Manifest-Löschen, kein "
            "'Reset abgeschlossen', kein automatischer Neuaufbau auf Basis eines "
            "Teilzustands."
        )
        sys.exit(1)

    if removed_kbs:
        print_ok(f"{removed_kbs} Knowledge Base(s) entfernt.")
    else:
        print_info("Keine projektzugehörige KB gefunden — übersprungen.")

    # 4) Files, die NACHWEISLICH zu einer TATSÄCHLICH entfernten KB gehörten
    #    (`meta.collection_name` in `removed_kb_ids`, nicht im nur
    #    GEPLANTEN `target_kb_ids` -- eine fehlgeschlagene KB-Entfernung
    #    darf keine zugehörige Dateilöschung mehr auslösen). `old_files` ist
    #    bereits im Preflight um Schutz-Fälle bereinigt.
    delete_candidates = [
        f for f in old_files
        if (f.get("meta") or {}).get("collection_name") in removed_kb_ids
    ]
    # WP-N3-K4: fehlgeschlagene/ausgelassene Datei-IDs bis zum Gesamtausgang
    # mitfuehren -- der Batch-Stop selbst war schon korrekt, aber der Fehler
    # verschwand bisher vor der 'Reset abgeschlossen'-Meldung und einem
    # anschliessend erfolgreichen Neuaufbau. Kein neues Cleanup-/Rollback-
    # framework, nur ehrliche Weitergabe des bereits bekannten Teilfehlers.
    old_file_cleanup_failures: list[str] = []
    if delete_candidates:
        # WP-P2-A2: realen Loescherfolg je Datei pruefen -- bei einem
        # Fehlschlag KEINE weiteren Loeschungen in diesem Batch blind
        # fortsetzen und KEIN pauschales Erfolgsschild fuer nicht
        # entfernte Dateien ausgeben.
        removed = 0
        for idx, f in enumerate(delete_candidates):
            if not client.delete_file(f["id"]):
                remaining = delete_candidates[idx:]
                old_file_cleanup_failures = [
                    f"{rf.get('filename', rf['id'])} (ID {rf['id']})" for rf in remaining
                ]
                print_warn(
                    f"Datei '{f.get('filename', f['id'])}' (ID {f['id']}) konnte "
                    "nicht entfernt werden — weitere Löschungen in diesem Batch "
                    "abgebrochen."
                )
                break
            removed += 1
        if removed:
            suffix = f" (von {len(delete_candidates)})" if removed < len(delete_candidates) else ""
            print_ok(f"{removed} alte Projekt-Datei(en) entfernt{suffix}.")

    # 5) Lokales Sync-Manifest löschen (sonst versucht `--sync` später inkrementell
    #    gegen tote IDs zu mergen).
    manifest = repo / ".openwebui-sync.json"
    if manifest.exists():
        try:
            manifest.unlink()
            print_ok(f"Lokales Sync-Manifest entfernt: {manifest.name}")
        except OSError as e:
            print_warn(f"Konnte {manifest.name} nicht löschen: {e}")

    # 6) Optional: LiteLLM-Container + .env wegpacken.
    if opts.get("reset_litellm"):
        import subprocess  # lazy, konsistent mit dem Rest des Files
        litellm_env = repo / "scripts" / "litellm" / ".env"
        try:
            compose = repo / "scripts" / "litellm" / "docker-compose.litellm.yml"
            if compose.exists() and shutil.which("docker"):
                # `-p` muss dem `up`-Projektnamen entsprechen (litellm-<project>),
                # sonst findet `down` den falschen/keinen Stack. Siehe up-Schritt.
                _proj = f"litellm-{_docker_slug(cfg['project'])}"
                subprocess.run(
                    ["docker", "compose", "-p", _proj, "-f", str(compose), "down"],
                    capture_output=True, text=True, timeout=30,
                )
                print_ok("LiteLLM-Container gestoppt/entfernt (docker compose down).")
        except Exception as e:
            print_warn(f"LiteLLM-Container konnte nicht sauber gestoppt werden: {e}")
        if litellm_env.exists():
            try:
                litellm_env.unlink()
                print_ok(f"{litellm_env.relative_to(repo)} entfernt.")
            except OSError as e:
                print_warn(f"Konnte {litellm_env.name} nicht löschen: {e}")

    print()
    if old_file_cleanup_failures:
        print_error(
            "Reset mit Teilfehler: alte Projekt-Datei(en) konnten nicht entfernt "
            "werden — " + "; ".join(old_file_cleanup_failures) + ". Neuaufbau "
            "startet trotzdem (unabhängig von diesem Dateibestand)."
        )
    else:
        print_info("Reset abgeschlossen — starte jetzt sauberen Neuaufbau.")
    print()

    # 7) Frischer Aufbau. run_setup legt KB + Files + Preset neu an;
    #    Caller im Launcher macht danach ggf. run_install_litellm wieder.
    # WP-N3-K4: ein spaeter erfolgreicher Neuaufbau darf den bereits
    # festgestellten Datei-Cleanup-Teilfehler NICHT durch einen impliziten
    # Exit 0 verschlucken -- der Neuaufbau selbst bleibt unabhaengig und darf
    # fertig werden.
    run_setup(repo, cfg, opts)
    if old_file_cleanup_failures:
        sys.exit(1)


def run_setup(repo: Path, cfg: dict, opts: Optional[dict] = None) -> None:
    """Interactive OpenWebUI setup: KB + files + preset."""
    opts = opts or {}
    project = cfg["project"]
    env_loaded = _auto_load_owui_env()

    print_header(f"{project} – OpenWebUI Setup")

    assume_yes = bool(opts.get("assume_yes"))

    # ── URL ──────────────────────────────────────────────────────────
    # OpenWebUI 0.9.1 default port is 8080 (was 3000 in <= 0.9.0).
    url = os.environ.get("OPENWEBUI_URL", "").strip()
    default_url = "http://localhost:8080"
    if not url:
        if assume_yes:
            url = default_url
        else:
            url = input(f"  OpenWebUI URL [{default_url}]: ").strip()
            if not url:
                url = default_url

    # ── API Key ──────────────────────────────────────────────────────
    api_key = os.environ.get("OPENWEBUI_API_KEY", "").strip()
    if not api_key:
        env_model_key = f"{project.upper().replace(' ', '_').replace('-', '_')}_API_KEY"
        api_key = os.environ.get(env_model_key, "").strip()
    if not api_key:
        print()
        print(f"  OpenWebUI API-Key benötigt.")
        print(f"  (Erstellen unter: {url} → Einstellungen → Konto → API-Schlüssel)")
        print()
        api_key = getpass("  API-Key eingeben: ")
        if not api_key:
            print_error("Kein API-Key angegeben.")
            sys.exit(1)

    client = APIClient(url, api_key)

    # ── Connectivity ─────────────────────────────────────────────────
    if env_loaded:
        print_info(f"Zugangsdaten aus ~/.openwebui_env geladen (URL: {url})")
    print_info("Verbindung prüfen...")
    if not client.check_health():
        print_error(f"OpenWebUI nicht erreichbar: {url}")
        sys.exit(1)
    print_ok(f"OpenWebUI erreichbar: {url}")

    if not client.check_auth():
        print_error("API-Key ungültig oder nicht autorisiert.")
        sys.exit(1)
    print_ok("API-Key gültig")

    # ── Variant-Auswahl ──────────────────────────────────────────────
    # Welche Presets dieser Lauf anlegt, bestimmt der Caller via
    # opts["variants"] (Liste von Variant-Keys). Default: die Default-Variante.
    variant_keys = opts.get("variants") or [cfg["default_variant"]]
    print_info(
        f"Varianten in diesem Lauf: {', '.join(variant_keys)} "
        f"(geteilte Knowledge Base)."
    )

    # ZR-LOCAL-TOKENHOST-L1: lokales Profil vor dem Cloudkey-Zweig auflösen.
    # 'hold' (unbekannter/inkonsistenter Provider ODER unvollständige
    # ZEITRISS_LOCAL_*-Felder) haelt sichtbar vor jeder Mutation/Completion
    # -- kein stiller Cloudfallback, keine Session-only-Aktivierung.
    provider, local_profile, hold_reason = resolve_model_provider()
    if provider == "hold":
        print_error(f"Lokales Modell-Profil haelt: {hold_reason}")
        sys.exit(1)
    local_active = provider == "local"
    if local_active:
        conn_ok, conn_msg = _ensure_owui_local_connection(url, api_key, local_profile)
        if not conn_ok:
            print_error(f"Lokale Connection konnte nicht eingerichtet werden: {conn_msg}")
            sys.exit(1)
        print_ok(f"Lokale Connection: {conn_msg}")
        # Nichtgenerativer Verify -- derselbe Vertrag wie der LiteLLM-Pfad,
        # KEIN APIClient.test_model (würde eine echte Completion senden).
        verified = _verify_owui_connection_route(
            url, api_key, local_profile.owui_base_url or local_profile.base_url,
            local_profile.api_key, local_profile.model,
        )
        if verified is not True:
            print_error(
                "Lokaler Backend-Kontext nicht bestätigt erreichbar "
                f"(verify={verified!r}) — kein Fallback, kein Completion-Versuch."
            )
            sys.exit(1)
        print_ok(f"Lokaler Backend-Kontext bestätigt: {local_profile.model} @ {local_profile.base_url}")

    # Erreichbarkeit der Base-Modelle prüfen (Typo-Schutz). cache=True-Varianten
    # zeigen auf das LiteLLM-Routing-Modell, das erst nach --install-litellm
    # erreichbar ist — daher dort kein harter Fehler, nur Hinweis. Im lokalen
    # Profil ist die Erreichbarkeit bereits oben nichtgenerativ bestätigt;
    # `client.test_model` wird im lokalen Zweig NICHT aufgerufen.
    for vk in variant_keys:
        bm = variant_base_model(repo, cfg, vk)
        is_cached = bool(cfg["variants"][vk].get("cache"))
        if local_active:
            ok, msg = _rewire_preset_base_model_local(repo, cfg, url, api_key, local_profile)
            if not ok:
                print_warn(f"  Variante '{vk}': lokaler Upstream-Rewire unvollständig ({msg}).")
            else:
                print_ok(f"  Variante '{vk}': Upstream = {local_profile.model} (bereits bestätigt).")
        elif is_cached:
            print_info(
                f"  Variante '{vk}': Base-Model {bm} (über LiteLLM — "
                f"erst nach --install-litellm erreichbar)."
            )
        else:
            if client.test_model(bm):
                print_ok(f"  Variante '{vk}': Base-Model {bm} erreichbar.")
            else:
                print_warn(
                    f"  Variante '{vk}': Base-Model {bm} nicht erreichbar — "
                    f"Preset wird trotzdem angelegt (prüfe die Model-ID)."
                )

    # ── Discover knowledge files ─────────────────────────────────────
    kb_files = discover_knowledge_files(repo, cfg)
    print_info(f"{len(kb_files)} Wissensdateien erkannt")

    # Size check
    for fp in kb_files:
        sz = fp.stat().st_size
        if sz > 1_000_000:
            print_info(f"{fp.name}: {sz/1024:.0f} KB — große Datei, Embedding dauert etwas länger (aktuelles OpenWebUI hat kein Dateigrößen-Limit)")

    # ══ WP-N1-A1/A2: Preflight -- ALLE noetigen Lesungen + Entscheidungen
    # VOR der ersten destruktiven Mutation (bisher loeschte der Preset-
    # Aufraeumschritt direkt hier, bevor KB/Sibling/File-Zugehoerigkeit
    # ueberhaupt gelesen war -- s. SETUP_FINAL_REVIEW.md §3). Jede unklare/
    # unvollstaendige Lage stoppt HIER mit sys.exit(1), bevor ueberhaupt
    # etwas geloescht wird: KEIN Preset-/KB-/Vektor-/Datei-Delete und KEIN
    # Create-/Upload-/Link-/Manifest-Write. ══
    kb_name = cfg.get("kb_name", f"{project} Wissensspeicher")
    kb_desc = cfg.get("kb_description", f"Wissensspeicher für {project}")

    print()
    print_info("Knowledge Base vorbereiten...")

    all_kbs = client.list_knowledge()
    if client.last_knowledge_status != 200 or not client.last_knowledge_body_ok:
        print_error(
            f"Knowledge-Base-Bestand von OpenWebUI nicht lesbar/unklar "
            f"(HTTP {client.last_knowledge_status}) — Setup abgebrochen VOR "
            "jeder Mutation (sicherer Halt, keine Preset-/KB-/Dateischreibaktion)."
        )
        sys.exit(1)

    # WP-P2-A1: KB-IDs binden, die dieser Lauf tatsächlich ersetzt -- die
    # "other_vks"-Nachzugslogik weiter unten darf NUR Nebenvarianten
    # anfassen, deren meta.knowledge auf GENAU eine dieser IDs zeigt (leere
    # Menge bei Erstinstallation einer neuen KB -> kein Nachzug).
    existing_kbs = [kb for kb in all_kbs if kb.get("name") == kb_name]
    old_kb_ids = {kb["id"] for kb in existing_kbs if kb.get("id")}
    other_existing_kbs = [kb for kb in all_kbs if kb.get("id") not in old_kb_ids]

    # WP-N1-A1/A2: Datei-Kandidaten + Schutz-Check VORAB lesen (nicht erst
    # nach dem KB-Delete). Dateien nur als Loeschkandidat vormerken, wenn
    # sie NACHWEISLICH zu einer der gleich zu entfernenden KBs gehörten
    # (`meta.collection_name` in `old_kb_ids`) -- ein reiner Dateiname-Match
    # über ALLE Files einer Instanz würde gleichnamige Dateien FREMDER KBs
    # mitreißen. Vor diesem destruktiven Schritt muss `list_files()`
    # nachweislich vollständig gelesen sein (`last_files_complete`); eine
    # leere/unvollständige Liste ist KEIN Sicherheitsbeleg für "keine
    # Kollision" und stoppt den gesamten destruktiven Pfad.
    our_filenames = {fp.name for fp in kb_files}
    old_files: list[dict] = []
    if old_kb_ids:
        try:
            all_files = client.list_files()
        except Exception as e:
            print_error(
                f"Dateibestand von OpenWebUI nicht lesbar ({e.__class__.__name__}: {e}) — "
                "Setup abgebrochen VOR jeder Mutation (sicherer Halt)."
            )
            sys.exit(1)
        files_complete = getattr(client, "last_files_complete", True)
        if not (isinstance(all_files, list) and files_complete):
            print_error(
                "Dateibestand von OpenWebUI unvollständig/unklar gelesen (HTTP-Fehler, "
                "formfalscher Körper oder abgebrochene Pagination) — Setup abgebrochen "
                "VOR jeder Mutation (sicherer Halt). Bei Bedarf manuell in OpenWebUI prüfen."
            )
            sys.exit(1)
        old_files = [
            f for f in all_files
            if f.get("filename") in our_filenames
            and (f.get("meta") or {}).get("collection_name") in old_kb_ids
        ]

        # WP-N1-A2: Schutz-Check -- `collection_name` allein (die KB, in die
        # eine Datei urspruenglich eingebettet wurde) beweist KEINE
        # Exklusivitaet. Ein spaeteres `add_file_to_knowledge` in eine
        # ZWEITE (Schutz-)KB aendert `collection_name` nicht. Vor dem
        # globalen `delete_file` wird deshalb geprueft, ob dieselbe File-ID
        # auch von einer der UEBRIGEN, nicht zu entfernenden KBs gefuehrt
        # wird. Kann die Exklusivitaet gegenueber einer fremden KB nicht
        # sicher belegt werden (unlesbare/formfalsche Antwort), bleibt die
        # Datei konservativ ERHALTEN statt geraten zu werden.
        protected_ids: set[str] = set()
        if old_files and other_existing_kbs:
            candidate_ids = {f.get("id") for f in old_files if f.get("id")}
            for other_kb in other_existing_kbs:
                other_id = other_kb.get("id")
                if not other_id:
                    continue
                member_ids = client.get_knowledge_files(other_id)
                if member_ids is None:
                    protected_ids |= candidate_ids
                    continue
                protected_ids |= (candidate_ids & set(member_ids))
        if protected_ids:
            print_warn(
                f"{len(protected_ids)} Datei(en) bleiben erhalten — Exklusivität "
                "gegenüber einer fremden Knowledge Base nicht sicher belegt oder "
                "Datei wird dort nachweislich mitverwendet."
            )
            old_files = [f for f in old_files if f.get("id") not in protected_ids]

    # WP-N1-A1: Sibling-Zuordnung VORAB klären -- vor dem alten KB-Delete,
    # nicht erst danach (bisher las `other_vks` erst ganz am Schluss, s.
    # SETUP_FINAL_REVIEW.md §3: "Auch die Sibling-Lesung erfolgt... erst am
    # Schluss, nachdem die alten KBs entfernt wurden"). `get_model()==None`
    # bedeutet "nicht installiert ODER Lesefehler" -- nur ein bestätigtes
    # HTTP 404 gilt als "nicht installiert"; jeder andere Fehlercode ist ein
    # Lesefehler und stoppt VOR jeder Mutation. Ein formfalsches/fehlendes
    # `meta.knowledge` oder >1 Treffer sind ebenfalls KEIN Zugehörigkeits-
    # beweis für "unverwandt" -- auch das stoppt, statt zu raten.
    other_vks = [vk for vk in cfg["variants"] if vk not in variant_keys]
    sibling_relinks: dict[str, tuple[dict, int]] = {}  # vk -> (preset, matching_index)
    if old_kb_ids:
        for vk in other_vks:
            v = cfg["variants"][vk]
            v_pid = v["preset_id"]
            existing = client.get_model(v_pid)
            if existing is None:
                if client.last_model_status == 404:
                    continue  # bestätigt nicht installiert — nichts nachzuziehen
                print_error(
                    f"Preset der Nebenvariante '{vk}' (Id {v_pid}) nicht lesbar "
                    f"(HTTP {client.last_model_status}) — Zugehörigkeit zur zu "
                    "ersetzenden Knowledge Base nicht bestätigbar. Setup abgebrochen "
                    "VOR jeder Mutation (sicherer Halt)."
                )
                sys.exit(1)
            knowledge = (existing.get("meta") or {}).get("knowledge")
            if not isinstance(knowledge, list):
                print_error(
                    f"Preset der Nebenvariante '{vk}' hat ein unklares/formfalsches "
                    "`meta.knowledge`-Feld — Zugehörigkeit nicht bestimmbar. Setup "
                    "abgebrochen VOR jeder Mutation (sicherer Halt)."
                )
                sys.exit(1)
            # WP-N2-A-R3: nicht interpretierbare Einträge (falscher Typ,
            # fehlende/leere ID) wurden hier bisher bei `matching_idx`
            # stillschweigend ausgelassen -- null verbleibende Treffer
            # wurden dann als "eindeutig fremd, vollständig gelesen"
            # gewertet, OBWOHL die Liste gar nicht vollständig lesbar war.
            # WP-N3-K3-2: ein bestaetigter Zieltreffer macht zusaetzliche
            # unlesbare Knowledge-Elemente NICHT sicher -- die alte Fassung
            # wertete `unreadable_knowledge_entries` nur bei NULL Treffern
            # aus und reichte eine Mischliste wie [{"id":"kb-old-1"},{}]
            # trotz des unlesbaren zweiten Elements ungeprueft zum Relink
            # durch. Jetzt: unlesbare Eintraege halten IMMER, unabhaengig
            # davon, ob daneben schon ein Zieltreffer bestaetigt ist.
            unreadable_knowledge_entries = [
                entry for entry in knowledge
                if not (isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry.get("id") != "")
            ]
            if unreadable_knowledge_entries:
                print_error(
                    f"Preset der Nebenvariante '{vk}' hat "
                    f"{len(unreadable_knowledge_entries)} nicht interpretierbare(n) "
                    "`meta.knowledge`-Eintrag/Einträge — Zugehörigkeit zur zu "
                    "ersetzenden Knowledge Base nicht sicher ausschließbar, auch nicht "
                    "neben einem ggf. vorhandenen bestätigten Zieltreffer. Setup "
                    "abgebrochen VOR jeder Mutation (sicherer Halt)."
                )
                sys.exit(1)
            matching_idx = [
                i for i, entry in enumerate(knowledge)
                if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry.get("id") in old_kb_ids
            ]
            if len(matching_idx) == 0:
                continue  # eindeutig fremd, vollständig gelesen, null Zieltreffer
            if len(matching_idx) > 1:
                print_error(
                    f"Preset der Nebenvariante '{vk}' hat mehrdeutige Treffer "
                    "(>1 `meta.knowledge`-Eintrag auf eine zu ersetzende KB) — Setup "
                    "abgebrochen VOR jeder Mutation (sicherer Halt)."
                )
                sys.exit(1)
            sibling_relinks[vk] = (existing, matching_idx[0])

    # WP-N2-A1-Zielbindung: bisher wurden fuer die Zielbindung NUR die
    # ungewählten Sibling-Presets oben gelesen; `old_kb_ids` selbst stammt
    # ausschließlich aus Namensgleichheit (`kb.get("name") == kb_name`).
    # Die in DIESEM Lauf gewählten Presets (`variant_keys`, werden gleich
    # geloescht+neu angelegt) wurden nie gegen diese Namens-Bindung
    # gegengelesen. Rein lesend/bestätigend ergänzen: zeigt ein bereits
    # installiertes gewähltes Preset aktuell auf eine KB, die die
    # Namenssuche NICHT als `old_kb_ids` erfasst hat, ist die Zielbindung
    # nicht vollständig -- Halt VOR jeder Mutation statt geratener Bindung.
    # Keine allgemeine Bestandsinventur, keine Ausweitung der Löschmenge.
    # WP-N4-A1: den je-ID bestaetigten Praesenzentscheid aus GENAU diesem
    # Preflight bis zur Deletephase mitfuehren -- analog zu `run_reset`
    # (s. dort). Nur IDs, die hier ein gueltiges GET200 mit zulaessiger
    # Zielbindung durchlaufen, gelten als bestaetigt vorhanden und werden
    # unten tatsaechlich an `delete_model` gegeben; ein bestaetigtes
    # GET404 bekommt keinen Delete-POST mehr.
    confirmed_present_chosen_pids: set[str] = set()
    for vk in variant_keys:
        v_pid = cfg["variants"][vk]["preset_id"]
        existing_chosen = client.get_model(v_pid)
        if existing_chosen is None:
            if client.last_model_status == 404:
                continue  # bestätigt noch nicht installiert — nichts zu binden
            print_error(
                f"Gewähltes Preset '{vk}' (Id {v_pid}) nicht lesbar "
                f"(HTTP {client.last_model_status}) — aktuelle Ziel-KB-Bindung nicht "
                "bestätigbar. Setup abgebrochen VOR jeder Mutation (sicherer Halt)."
            )
            sys.exit(1)
        chosen_knowledge = (existing_chosen.get("meta") or {}).get("knowledge")
        # WP-N3-K3-3: `None`/fehlendes Feld ist KEINE bestaetigte Leerliste --
        # die alte Fassung liess `for entry in (chosen_knowledge or []):` ein
        # fehlendes Feld stillschweigend wie ein echtes `[]` durchlaufen.
        # Ohne belegte Backend-Semantik fuer dieses Verhalten darf diese
        # Gleichsetzung nicht gelten; ein tatsaechlich bestaetigtes `[]`
        # bleibt weiterhin zulaessig (isinstance-Check darunter).
        if chosen_knowledge is None:
            print_error(
                f"Gewähltes Preset '{vk}' hat kein belegtes `meta.knowledge`-Feld "
                "(fehlend/None) — ohne bestätigte Backend-Semantik keine "
                "stillschweigende Gleichsetzung mit einer bestätigten Leerliste. "
                "Setup abgebrochen VOR jeder Mutation (sicherer Halt)."
            )
            sys.exit(1)
        if not isinstance(chosen_knowledge, list):
            print_error(
                f"Gewähltes Preset '{vk}' hat ein unklares/formfalsches "
                "`meta.knowledge`-Feld — aktuelle Ziel-KB-Bindung nicht bestimmbar. "
                "Setup abgebrochen VOR jeder Mutation (sicherer Halt)."
            )
            sys.exit(1)
        for entry in chosen_knowledge:
            if not (isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry.get("id") != ""):
                print_error(
                    f"Gewähltes Preset '{vk}' hat einen nicht interpretierbaren "
                    "`meta.knowledge`-Eintrag — aktuelle Ziel-KB-Bindung nicht "
                    "bestimmbar. Setup abgebrochen VOR jeder Mutation (sicherer Halt)."
                )
                sys.exit(1)
            if entry["id"] not in old_kb_ids:
                print_error(
                    f"Gewähltes Preset '{vk}' zeigt aktuell auf Knowledge Base "
                    f"'{entry['id']}' — das stimmt NICHT mit der über den Namen "
                    "gefundenen zu ersetzenden KB überein. Setup abgebrochen VOR "
                    "jeder Mutation (sicherer Halt, keine geratene Zielbindung)."
                )
                sys.exit(1)
        confirmed_present_chosen_pids.add(v_pid)

    # ── Embedding-Engine Precheck ────────────────────────────────────
    # WP-N2-A-T1: dieser Aufruf stand bisher VOR dem kompletten Preflight
    # oben (direkt nach dem Auth-Check) -- mit der bestehenden expliziten
    # `--embedding default|ollama`-Option kann `_ensure_embedding_engine`
    # ueber `patch_embedding_config` eine Config-Mutation schreiben, BEVOR
    # die Inventur-/Zugehörigkeits-Vorentscheidung ueberhaupt gelaufen war.
    # Jetzt: nur nach bestandenem Preflight (keine offene sys.exit(1)-
    # Moeglichkeit mehr vor dieser Zeile). Reine Reihenfolge-/Guard-
    # Korrektur, keine Engine-/Payload-/Runtimeänderung.
    _ensure_embedding_engine(
        client,
        wanted=opts.get("embedding"),
        ollama_url=opts.get("ollama_url"),
        ollama_model=opts.get("ollama_model"),
    )

    # ══ Ab hier beginnen die eigentlichen destruktiven Mutationen -- jede
    # vorangehende Lesung ist abgeschlossen und eindeutig. ══

    # ── Presets aufräumen (alle Varianten dieses Laufs) ─────────────
    # Jede Variante hat ihre eigene preset_id; wir räumen genau die auf, die
    # dieser Lauf gleich neu anlegt — NICHT die der anderen Varianten.
    # WP-N2-A-R0: `ok` VOR der Abwesenheitsklassifikation auswerten -- ein
    # echter HTTP-Fehler (`(False, False)`) ist KEIN bestaetigtes
    # Nichtvorhandensein. Anders als in `run_reset` haengen hier KB-/Datei-/
    # Preset-Neuanlageschritte direkt an dieser Entscheidung -- ein
    # unentdeckt weiter existierendes Preset (das noch auf die gleich zu
    # loeschende alte KB zeigt) darf NICHT stillschweigend uebersprungen
    # werden. Abbruch VOR den abhaengigen KB-/Dateischritten.
    for vk in variant_keys:
        v_pid = cfg["variants"][vk]["preset_id"]
        # WP-N4-A1: fuer eine im Preflight bereits bestaetigt ABWESENDE ID
        # (GET404) findet hier kein Delete-POST mehr statt -- der
        # Preflight-Entscheid wird tatsaechlich verwendet statt nur gelesen
        # und verworfen. Nur bestaetigt VORHANDENE IDs werden geloescht.
        if v_pid not in confirmed_present_chosen_pids:
            print_info(f"Kein vorhandenes Preset für Variante '{vk}' — Neuanlage.")
            continue
        existed, ok = client.delete_model(v_pid)
        if not ok:
            print_error(
                f"Preset '{v_pid}' (Variante '{vk}') nicht loeschbar (HTTP-/Auth-Fehler) — "
                "kein bestaetigtes Nichtvorhandensein. Setup abgebrochen VOR "
                "abhaengigen KB-/Dateischritten (sicherer Halt)."
            )
            sys.exit(1)
        elif existed:
            print_ok(f"Altes Preset aufgeräumt (Variante '{vk}', Id: {v_pid}).")
        else:
            print_info(f"Kein vorhandenes Preset für Variante '{vk}' — Neuanlage.")

    # ── Knowledge Base (destroy & recreate) ──────────────────────────
    # WP-N3-K4: fehlgeschlagene/ausgelassene Datei-IDs bis zum Gesamtausgang
    # mitfuehren -- der Batch-Stop unten war schon korrekt, der Fehler
    # verschwand aber bisher vor der Summary/dem Exitcode (unqualifiziertes
    # "Setup abgeschlossen!" trotz echtem Teilfehler).
    old_file_cleanup_failures: list[str] = []
    if existing_kbs:
        print_info(f"{len(existing_kbs)} bestehende KB(s) entfernen...")
        removed_kb_ids: set[str] = set()
        for kb in existing_kbs:
            kb_id_to_remove = kb["id"]
            if opts.get("reset_embeddings"):
                # Best-effort: drop the old vector collection *before* deleting
                # the KB entry, so Chroma doesn't leave an orphan directory
                # around. The rebuilt KB gets a brand-new collection UUID
                # anyway — the real embedding-engine fix goes through
                # --embedding default|ollama, not through this flag.
                client.reset_kb_vectors(kb_id_to_remove)
            # WP-N1-A3: Mutationserfolg auswerten -- ein konkreter Fehler
            # darf nicht als gelungene Ersetzung durchlaufen oder blinde
            # Folgelöschungen (Dateien, Preset-Neuanlage) auslösen.
            if client.delete_knowledge(kb_id_to_remove):
                removed_kb_ids.add(kb_id_to_remove)
            else:
                print_error(
                    f"Knowledge Base '{kb_id_to_remove}' konnte nicht entfernt werden "
                    f"({len(removed_kb_ids)}/{len(existing_kbs)} vor diesem Fehler "
                    "erfolgreich entfernt)."
                )
                print_error(
                    "Setup abgebrochen: eine fehlgeschlagene KB-Entfernung löst keine "
                    "Dateilöschung oder Preset-Neuanlage auf Basis einer nur "
                    "angenommenen Ersetzung aus."
                )
                sys.exit(1)

        # WP-P2-A2/N1-A2: realen Loescherfolg je Datei pruefen -- bei einem
        # Fehlschlag KEINE weiteren Loeschungen in diesem Batch blind
        # fortsetzen und KEIN pauschales Erfolgsschild fuer tatsaechlich
        # nicht entfernte Dateien ausgeben. `old_files` ist bereits im
        # Preflight um Schutz-Faelle bereinigt.
        if old_files:
            print_info(f"{len(old_files)} alte Dateien aufräumen...")
            removed = 0
            for idx, f in enumerate(old_files):
                if not client.delete_file(f["id"]):
                    remaining = old_files[idx:]
                    old_file_cleanup_failures = [
                        f"{rf.get('filename', rf['id'])} (ID {rf['id']})" for rf in remaining
                    ]
                    print_warn(
                        f"Datei '{f.get('filename', f['id'])}' (ID {f['id']}) konnte nicht "
                        "entfernt werden — weitere Löschungen in diesem Batch abgebrochen."
                    )
                    break
                removed += 1
            if removed:
                suffix = f" (von {len(old_files)})" if removed < len(old_files) else ""
                print_ok(f"{removed} alte Datei(en) entfernt{suffix}")

    # Create new KB
    kb_id = client.create_knowledge(kb_name, kb_desc)
    if not kb_id:
        print_error("Knowledge Base konnte nicht erstellt werden.")
        sys.exit(1)
    action = "aktualisiert" if existing_kbs else "erstellt"
    print_ok(f"Knowledge Base {action} (ID: {kb_id})")

    # ── Upload files ─────────────────────────────────────────────────
    print()
    print_info(f"Lade {len(kb_files)} Dateien hoch...")
    print()

    uploaded_ids: list[str] = []
    uploaded_map: dict[str, tuple[str, str]] = {}  # name -> (file_id, md5) for manifest
    upload_failures: list[str] = []

    for i, fp in enumerate(kb_files, 1):
        file_id = client.do_upload_file(fp)
        if file_id:
            uploaded_ids.append(file_id)
            uploaded_map[fp.name] = (file_id, _file_md5(fp))
            try:
                rel = fp.relative_to(repo)
            except ValueError:
                rel = fp.name
            print_ok(f"[{i}/{len(kb_files)}] {rel}")
        else:
            print_error(f"[{i}/{len(kb_files)}] {fp.name} — Upload fehlgeschlagen (nach Retries)")
            upload_failures.append(fp.name)

    print()
    if upload_failures:
        # Harter Abbruch: Es gibt keinen sinnvollen Teil-Zustand. Eine fehlende
        # Wissensdatei macht ein anderes (kaputtes) Spiel — die KI-SL hätte
        # stille Lücken, die der Spieler erst mitten in einer Mission merkt.
        # Lieber jetzt laut scheitern als später leise falsch spielen.
        print_error(
            f"{len(kb_files) - len(upload_failures)}/{len(kb_files)} Dateien hochgeladen — "
            f"{len(upload_failures)} fehlgeschlagen: {', '.join(upload_failures)}"
        )
        print_error(
            f"Setup abgebrochen: {project} braucht ALLE Wissensdateien. "
            "Ein unvollständiger Wissensspeicher ist kein abgespecktes, sondern "
            "ein kaputtes Setup."
        )
        print_info(
            "     So geht's weiter (holt automatisch nur die fehlenden Dateien nach):\n"
            "       python setup.py            # erneut versuchen (Full-Rebuild)\n"
            "     Bei langsamer Hardware / wiederholtem Timeout vorher:\n"
            "       export OWUI_UPLOAD_TIMEOUT=300"
        )
        sys.exit(1)
    else:
        print_ok(f"Alle {len(kb_files)} Dateien hochgeladen")

    # ── Link files to KB ─────────────────────────────────────────────
    print_info("Verknüpfe Dateien mit Knowledge Base...")

    api_ok = 0
    link_failures: list[str] = []
    # uploaded_ids und uploaded_map sind gleich befüllt; Name für Reporting holen.
    id_to_name = {fid: name for name, (fid, _md5) in uploaded_map.items()}
    for fid in uploaded_ids:
        # UPD-1: Readiness VOR dem Link-Versuch statt blindem "1s warten,
        # einmal retry" -- s. `wait_for_file_ready`-Docstring.
        readiness = wait_for_file_ready(client, fid)
        if readiness.ready and client.add_file_to_knowledge(kb_id, fid):
            api_ok += 1
        else:
            name = id_to_name.get(fid, fid)
            if not readiness.ready:
                print_warn(
                    f"{name}: Inhalt nicht rechtzeitig verarbeitungsbereit "
                    f"({readiness.status}: {readiness.detail})."
                )
            link_failures.append(name)

    # Truth source: HTTP 200 on /file/add means the link was persisted.
    # `GET /knowledge/{id}.files` is null across several OpenWebUI versions,
    # so we don't count on it. The real end-to-end signal is the Retrieval-Check
    # below — if it returns chunks from the expected files, linkage is good.
    expected = len(uploaded_ids)
    if not link_failures:
        print_ok(f"Alle {api_ok} Dateien verknüpft (HTTP 200)")
    else:
        # Gleiche Logik wie beim Upload: eine nicht verlinkte Datei ist eine
        # stille Retrieval-Lücke. Kein grünes Weiterlaufen bei Teil-Zustand.
        print_error(
            f"{api_ok}/{expected} Dateien verknüpft — "
            f"{len(link_failures)} fehlgeschlagen: {', '.join(link_failures)}"
        )
        print_error(
            "Setup abgebrochen: Eine nicht verknüpfte Wissensdatei fällt aus dem "
            "Retrieval — die KI-SL spielt dann mit Lücken."
        )
        print_info(
            "     So geht's weiter (holt die fehlenden Dateien nach):\n"
            "       python setup.py --sync     # nur fehlende/geänderte Dateien\n"
            "     Bei wiederholtem Fehler / langsamer Hardware:\n"
            "       export OWUI_ADD_FILE_TIMEOUT=600 && python setup.py"
        )
        sys.exit(1)

    # ── Model preset ─────────────────────────────────────────────────
    print()
    print_info("Model-Preset einrichten...")

    mp_path = repo / cfg["masterprompt"]
    if not mp_path.exists():
        print_error(f"Masterprompt nicht gefunden: {cfg['masterprompt']}")
        sys.exit(1)
    system_prompt = mp_path.read_text(encoding="utf-8")

    params = cfg.get("params", {})
    suggestions = [{"content": s} for s in cfg.get("suggestions", [])]

    # ── Profile image (docs/gameicon.png → data URL) ────────────────
    profile_image_url = ""
    icon_path = repo / "docs" / "gameicon.png"
    if icon_path.exists():
        with open(icon_path, "rb") as img_f:
            b64 = base64.b64encode(img_f.read()).decode()
        profile_image_url = f"data:image/png;base64,{b64}"
        print_ok(f"Game Icon geladen: {icon_path.name} ({icon_path.stat().st_size // 1024} KB)")
    else:
        print_info("Kein Game Icon gefunden (docs/gameicon.png) — übersprungen")

    # Ein Preset pro Variante — alle zeigen auf dieselbe (geteilte) KB.
    created_presets: list[tuple[str, str]] = []  # (variant_key, base_model)
    for vk in variant_keys:
        v = cfg["variants"][vk]
        # ZR-LOCAL-TOKENHOST-N1-01: im lokalen Profil zeigt das Preset auf
        # den tatsaechlich gewaehlten lokalen Upstream mit endlichen lokalen
        # Textparametern (`local_payload_overrides`) -- KEIN geerbtes
        # Cloud-`max_tokens`/`reasoning_effort`/Vision/Variant-Base-Model.
        if local_active:
            v_base_model = local_profile.model
            v_params = dict(local_payload_overrides(local_profile, role="gm"))
            v_params["system"] = system_prompt
        else:
            v_base_model = variant_base_model(repo, cfg, vk)
            v_reasoning_effort = variant_reasoning_effort(cfg, vk)
            v_params = {
                "system": system_prompt,
                "temperature": params.get("temperature", 0.8),
                "max_tokens": params.get("max_tokens", 64000),
            }
            if v_reasoning_effort:
                v_params["reasoning_effort"] = v_reasoning_effort
        payload = {
            "id": v["preset_id"],
            "name": v["preset_name"],
            "base_model_id": v_base_model,
            "meta": {
                "description": v.get("preset_description", cfg.get("preset_description", "")),
                "profile_image_url": profile_image_url,
                "capabilities": LOCAL_TEXT_ONLY_CAPABILITIES if local_active else variant_capabilities(cfg, vk),
                # OpenWebUI 0.9.1+ needs type='collection' to trigger KB retrieval in chat.
                # Without it, middleware.py line ~2334 falls through the `else` branch
                # and the KB reference never hits the retrieval pipeline.
                "knowledge": [
                    {"id": kb_id, "name": kb_name, "type": "collection"}
                ],
                "suggestion_prompts": suggestions,
            },
            "params": v_params,
        }
        success, action = client.upsert_model(payload)
        if success:
            print_ok(f"Preset {action}: {v['preset_name']} (Variante '{vk}', Base {v_base_model})")
            created_presets.append((vk, v_base_model))
        else:
            print_error(f"Preset für Variante '{vk}' konnte nicht erstellt/aktualisiert werden.")
            sys.exit(1)

    # ── KB-Link-Nachzug für nicht-adressierte, aber installierte Varianten ──
    # variant_keys oben deckt nur die in diesem Lauf gewählten Varianten ab
    # (Default: default_variant, oder --variant/--all-variants). Eine bereits
    # installierte Nebenvariante, die HIER nicht adressiert wurde, würde sonst
    # weiter auf die ALTE (gelöschte) KB zeigen. Wir ziehen hier NUR meta.knowledge
    # nach — Masterprompt/Params/Capabilities der Fremdvariante bleiben unangetastet,
    # damit bewusster Drift des Nutzers (z.B. manuell geändertes Base-Model) erhalten
    # bleibt.
    #
    # WP-N1-A1: die Zugehörigkeitsentscheidung (welche Siblings einen
    # Treffer auf `old_kb_ids` haben) ist bereits im Preflight oben
    # ABSCHLIESSEND getroffen (`sibling_relinks`) -- hier wird NICHT erneut
    # gelesen/entschieden, nur noch der bereits bestätigte Link-Eintrag auf
    # die NEUE `kb_id` geschrieben. Nur der treffende Link-Eintrag wird
    # ersetzt, der Rest der Liste sowie alle anderen meta/params-Felder
    # bleiben unverändert.
    # WP-N2-A-R1: Gesamt-Teilfehler sammeln -- ein fehlgeschlagener Relink
    # bedeutet, dass das betroffene Sibling-Preset WEITERHIN auf die bereits
    # entfernte alte KB zeigt. Unabhängige, noch mögliche Relinks dürfen
    # trotzdem fertiglaufen (kein Abbruch der Schleife); der Gesamtlauf endet
    # danach aber mit Fehlerstatus statt dem pauschalen "Setup abgeschlossen!"
    # -- und ohne die vorherige pauschale `--all-variants`-Empfehlung, die
    # unbeteiligt fremde Params/Meta aller Varianten überschreiben würde.
    sibling_relink_failures: list[str] = []
    if not old_kb_ids:
        if other_vks:
            print_info(
                "Neue Knowledge Base (keine vorherige KB ersetzt) — keine "
                "Nebenvarianten-Links nachgezogen."
            )
    else:
        for vk in other_vks:
            if vk not in sibling_relinks:
                continue  # im Preflight als unverwandt/nicht installiert eingestuft
            existing, matching_idx = sibling_relinks[vk]
            v = cfg["variants"][vk]
            v_pid = v["preset_id"]
            remote_meta = dict(existing.get("meta") or {})
            knowledge = list(remote_meta.get("knowledge") or [])
            old_kb_entry = knowledge[matching_idx]
            old_kb_entry_id = old_kb_entry.get("id") if isinstance(old_kb_entry, dict) else old_kb_entry
            knowledge[matching_idx] = {
                "id": kb_id, "name": kb_name, "type": "collection",
            }
            remote_meta["knowledge"] = knowledge
            payload = {
                "id": v_pid,
                "name": existing.get("name") or v["preset_name"],
                "base_model_id": existing.get("base_model_id"),
                "meta": remote_meta,
                "params": existing.get("params") or {},
            }
            # Direktes Update statt upsert_model(): Letzteres prüft Existenz über
            # /api/models (nur LIVE Base-Models). Eine installierte Nebenvariante,
            # deren Base-Model gerade nicht geroutet ist (typisch für die Budget-
            # Variante), fehlt dort — upsert würde dann fälschlich `create` auf eine
            # existierende ID versuchen und scheitern. Der Preflight hat die Existenz
            # bereits autoritativ bestätigt, also updaten wir direkt (idempotent).
            code, _ = client.post_json("/api/v1/models/model/update", payload)
            if code == 200:
                print_ok(f"Variante '{vk}': bestehenden KB-Link auf neue KB nachgezogen.")
            else:
                print_error(
                    f"Variante '{vk}' (Preset {v_pid}): KB-Link-Nachzug fehlgeschlagen "
                    f"(HTTP {code}) — zeigt weiterhin auf die bereits entfernte alte KB "
                    f"'{old_kb_entry_id}' statt der neuen KB '{kb_id}'."
                )
                sibling_relink_failures.append(
                    f"{vk} (Preset {v_pid}): alte KB '{old_kb_entry_id}' -> neue KB "
                    f"'{kb_id}' fehlgeschlagen (HTTP {code})"
                )

    # ── Sync-Manifest schreiben (für spätere --sync-Läufe) ──────────────────
    # Nach erfolgreichem Full-Setup ist Masterprompt synchron und alle
    # uploaded_map-Files sind in der KB verlinkt. Das Manifest hier zu schreiben
    # macht `--sync` unmittelbar danach auf "alles synchron" gehen — ohne dass
    # der User erneut Minuten an Embeddings rechnen muss, falls er das Manifest
    # verliert (neuer Rechner, git-clean, Festplatten-Reset).
    sync_manifest_out = {
        "masterprompt_md5": _text_md5(system_prompt),
        "masterprompt_path": cfg["masterprompt"],
        "kb_files": {
            name: {"md5": md5, "file_id": fid}
            for name, (fid, md5) in uploaded_map.items()
        },
        "last_sync": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "written_by": "run_setup",
    }
    _save_sync_manifest(repo, sync_manifest_out)
    print_ok("Sync-Manifest geschrieben — künftige `--sync`-Läufe starten delta-fähig.")

    # ── Verify Retrieval ─────────────────────────────────────────────
    verify_cfg = cfg.get("verify") or {}
    verify_ok = True
    if opts.get("no_verify"):
        print_info("Retrieval-Check per --no-verify übersprungen.")
    elif not verify_cfg:
        print_info("Kein verify-Block in setup.json — Retrieval-Check übersprungen.")
    else:
        print()
        verify_ok = _run_verify_retrieval(client, kb_id, verify_cfg)
    # Coverage-Check läuft IMMER (auch ohne verify-Block): beweist, dass JEDE
    # Wissensdatei wirklich in der KB liegt — schließt den GAU "meldet top
    # trotz fehlendem Modul". Läuft nur bei --no-verify nicht.
    # Anders als der Retrieval-Phrasen-Check (weiche Warnung, Query-Tuning)
    # ist eine fehlende Datei ein HARTER Fehler.
    coverage_ok = True
    # U3-Restnachzug (UPDATE_UX_REVIEW.md U3, 02_RESTAUFTRAG.md §U3):
    # zusätzlich zu `coverage_ok` (Bool, Gate unveraendert) jetzt auch,
    # OB der Nicht-Erfolg ein nachgewiesener Fehlbestand war oder nur eine
    # aktuell nicht abschließend mögliche Prüfung -- Default False, damit
    # ein übersprungener Check (`--no-verify`) nicht fälschlich "unbestimmt"
    # suggeriert.
    coverage_undetermined = False
    if not opts.get("no_verify"):
        print()
        # U3-Nachzug (PR #3317, ZR-PR3317-RESTNACHZUG-20261124-r1):
        # `_run_coverage_check` liefert seit U3 `Optional[list[str]]`
        # (None = alles belegt, nicht-leere Liste = fehlende/unbestimmte
        # Module), NICHT mehr einen Bool. Dieser run_setup-Caller war der
        # letzte, der noch die alte Bool-Semantik annahm -- `coverage_ok =
        # <Liste|None>` haette bei Erfolg (None) faelschlich abgebrochen und
        # bei echten Fehlteilen (nicht-leere Liste = truthy) faelschlich
        # durchgewinkt. Dieselbe Umdeutung wie die beiden run_sync-Caller
        # (None/[] -> erfuellt). Die vier Downstream-Nutzungen (Summary +
        # Gate) bleiben unveraendert Bool.
        coverage_missing, coverage_undetermined = _run_coverage_check(
            client, kb_id, [fp.name for fp in kb_files], repo, sync_manifest_out
        )
        coverage_ok = not coverage_missing

    # ── Summary ──────────────────────────────────────────────────────
    # WP-N2-A-R1: ein fehlgeschlagener Sibling-Relink darf NICHT hinter dem
    # pauschalen "Setup abgeschlossen!"-Schild verschwinden -- dieses Schild
    # betrachtete bisher nur verify_ok/coverage_ok der NEUEN KB, nicht den
    # kaputten Sibling-Link einer Nebenvariante.
    # WP-N3-K4: derselbe Grundsatz fuer einen Datei-Cleanup-Teilfehler weiter
    # oben -- auch der durfte bisher hinter diesem Schild verschwinden.
    print()
    print_header(
        "Setup abgeschlossen!" if (verify_ok and coverage_ok and not sibling_relink_failures and not old_file_cleanup_failures)
        else "Setup abgeschlossen (mit Warnung)" if (coverage_ok and not sibling_relink_failures and not old_file_cleanup_failures)
        # U3-Restnachzug: "fehlen" ist ein nachgewiesener Fehlbestand --
        # eine nur aktuell nicht prüfbare Installation bekommt eine eigene,
        # ehrliche Formulierung statt desselben erfundenen Fehlbestands.
        else "Setup UNVOLLSTÄNDIG — Wissensdateien nicht prüfbar" if (not coverage_ok and coverage_undetermined)
        else "Setup UNVOLLSTÄNDIG — Wissensdateien fehlen" if not coverage_ok
        else "Setup TEILWEISE FEHLGESCHLAGEN — Datei-Cleanup unvollständig" if old_file_cleanup_failures
        else "Setup TEILWEISE FEHLGESCHLAGEN — KB-Link-Nachzug unvollständig"
    )
    print(f"  Presets:       {len(created_presets)} (geteilte Knowledge Base)")
    for vk, v_base in created_presets:
        reff = variant_reasoning_effort(cfg, vk)
        reff_label = f", reasoning_effort={reff}" if reff else ""
        print(f"    • {cfg['variants'][vk]['preset_name']}  [{vk}]  →  {v_base}{reff_label}")
    print(f"  Knowledge:     {len(kb_files)} Dateien")
    print(f"  Temperature:   {params.get('temperature', 0.8)}")
    print(f"  Max Tokens:    {params.get('max_tokens', 64000)}")
    print(f"  Capabilities:  vision+file_upload an; image_generation/code_interpreter/web_search/citations/usage/builtin_tools/memory/terminal/status_updates aus")
    print()

    # HARTER Abbruch bei fehlenden Wissensdateien VOR der Spielstart-Anleitung:
    # kein "top"/"starte das Spiel" bei kaputtem Datensatz. Auch vor dem
    # LiteLLM-Angebot, weil ein unvollständiges Setup nicht "fertig genug"
    # fürs Caching ist.
    # WP-N2-A-R1: Gesamt-Teilfehler beendet den Lauf mit Fehlerstatus -- die
    # neue KB/Presets dieses Laufs sind fertig, aber mindestens ein
    # bestehendes Sibling-Preset zeigt noch auf die bereits entfernte alte
    # KB. Kein Transaktions-/Rollbackframework, nur ein ehrlicher Exitcode
    # mit den konkret betroffenen IDs.
    # WP-N3-K4: ein Datei-Cleanup-Teilfehler weiter oben (Batch-Stop) wird
    # hier ehrlich zu Ende gefuehrt -- sichere unabhaengige Aufbauschritte
    # (neue KB/Presets/Upload) sind bereits fertig geworden, aber kein
    # Exit 0 als Vollerfolg fuer diesen Lauf.
    if old_file_cleanup_failures:
        print_error(
            "Setup mit Teilfehler abgeschlossen: alte Projekt-Datei(en) konnten "
            "nicht entfernt werden — " + "; ".join(old_file_cleanup_failures)
        )
        sys.exit(1)

    if sibling_relink_failures:
        print_error(
            "Setup mit Teilfehler abgeschlossen: KB-Link-Nachzug fehlgeschlagen für "
            + "; ".join(sibling_relink_failures)
        )
        sys.exit(1)

    if not coverage_ok:
        # U3-Restnachzug (UPDATE_UX_REVIEW.md U3, 02_RESTAUFTRAG.md §U3):
        # ein nicht abschließend prüfbarer Bestand ("unbestimmt") ist KEIN
        # nachgewiesener Fehlbestand -- die Hilfe darf das nicht als
        # "fehlen" behaupten. Beide Fälle bleiben ein ehrlicher Nicht-
        # Erfolg (sys.exit(1)); nur die Wortwahl unterscheidet sich.
        if coverage_undetermined:
            print_error(
                "Setup NICHT erfolgreich: Wissensdateien in der KB aktuell nicht "
                "abschließend prüfbar (siehe oben) — kein nachgewiesener Fehlbestand, "
                f"aber auch kein Beleg. {project} braucht alle Module bestätigt — "
                "Menü [4] im Launcher (oder `python setup.py --sync`) erneut ausführen."
            )
        else:
            print_error(
                "Setup NICHT erfolgreich: Es fehlen Wissensdateien in der KB (siehe oben). "
                f"{project} braucht alle Module — bitte erneut laufen lassen:\n"
                "     python setup.py --sync"
            )
        sys.exit(1)

    start_cmd = cfg.get("suggestions", ["Start"])[0]
    first_preset_name = cfg["variants"][created_presets[0][0]]["preset_name"] if created_presets else cfg.get("preset_name", project)
    print(f"  So geht's weiter:")
    print(f"  Der normale Weg ist das Terminalspiel [M] im {project}-Starter.")
    print(f"  Der Browser-Chat ist optional:")
    print(f"  1. Öffne {url} im Browser")
    print(f"  2. Starte einen neuen Chat")
    print(f"  3. Wähle eines der Presets oben (z.B. \"{first_preset_name}\")")
    print(f"  4. Tippe: {start_cmd}")
    print()

    if not verify_ok:
        print_warn(
            "Retrieval-Check war nicht eindeutig grün. "
            "Die SL antwortet zwar, zieht aber evtl. keine KB-Fakten.\n"
            "     Nächster Versuch: python setup.py --reset-embeddings"
        )

    # ── LiteLLM-Caching anbieten (Einschritt-Erlebnis) ──────────────────
    # Damit der Nutzer nicht wissen muss, dass es `--install-litellm` als
    # separaten zweiten Befehl gibt: wenn mindestens eine cache=True-Variante
    # existiert, bieten wir das Caching gleich hier an. Idempotent — ein
    # erneuter Lauf legt keinen Doppel-Container an.
    if opts.get("offer_litellm"):
        cache_variants = [vk for vk, v in cfg["variants"].items() if v.get("cache")]
        if cache_variants:
            print()
            print_info(
                "Mindestens eine Variante nutzt Anthropic-Prompt-Caching "
                f"({', '.join(cache_variants)}). Mit LiteLLM zahlst du ab Turn 2 "
                "nur ~10 % des Masterprompt-Preises."
            )
            do_litellm = False
            if opts.get("assume_yes"):
                do_litellm = True
                print_info("--yes: LiteLLM-Caching wird automatisch eingerichtet.")
            elif not sys.stdin.isatty():
                # Nicht-interaktiv ohne --yes: nicht raten, nur Hinweis.
                print_info(
                    "Nicht-interaktiv — LiteLLM-Caching nicht automatisch eingerichtet. "
                    "Später mit `python scripts/setup.py --install-litellm` nachholen."
                )
            else:
                try:
                    ans = input("  LiteLLM-Caching jetzt einrichten? [Y/n] ").strip().lower()
                except EOFError:
                    ans = "n"
                do_litellm = ans in ("", "y", "j", "ja", "yes")

            if do_litellm:
                try:
                    run_install_litellm(repo, cfg, opts={"assume_yes": opts.get("assume_yes")})
                except SystemExit as exc:
                    # run_install_litellm bricht bei fehlendem Docker/Key mit
                    # sys.exit(1) ab. Das Setup selbst war aber erfolgreich —
                    # wir verschlucken den Abbruch zu einer Warnung, statt den
                    # ganzen Setup-Lauf als Fehler zu werten.
                    if exc.code not in (0, None):
                        print_warn(
                            "LiteLLM-Einrichtung abgebrochen (siehe oben). Das Preset-Setup "
                            "ist fertig; Caching später mit `--install-litellm` nachholen."
                        )

    if not verify_ok and opts.get("strict"):
        # Opt-in: some users wrap this script in CI — Exit 2 so automation
        # notices the warning. Default stays on 0 for doppelklick-friendly
        # behaviour.
        sys.exit(2)


# ── Main ────────────────────────────────────────────────────────────

def _connect_owui_or_exit() -> "APIClient":
    """Baue einen APIClient aus Env/~/.openwebui_env. Klarer Exit ohne Traceback,
    wenn URL/Key fehlen oder OpenWebUI nicht erreichbar/autorisiert ist."""
    loaded = _auto_load_owui_env()
    url = (os.environ.get("OPENWEBUI_URL") or "http://localhost:8080").strip()
    api_key = os.environ.get("OPENWEBUI_API_KEY", "").strip()
    if not api_key:
        print_error(
            "OPENWEBUI_API_KEY fehlt.\n"
            "  Lege ~/.openwebui_env an (OPENWEBUI_URL + OPENWEBUI_API_KEY) "
            "oder setze die Env-Variablen."
        )
        sys.exit(1)
    client = APIClient(url, api_key)
    if not client.check_health():
        print_error(f"OpenWebUI nicht erreichbar unter {url}.")
        sys.exit(1)
    if not client.check_auth():
        print_error("API-Key ungültig oder ohne Rechte.")
        sys.exit(1)
    if loaded:
        print_info(f"Zugangsdaten aus ~/.openwebui_env geladen (URL: {url})")
    print_ok(f"OpenWebUI: {url}")
    return client


def run_list(repo: Path, cfg: dict) -> None:
    """Read-only Übersicht: welche Varianten-Presets + die geteilte KB liegen
    aktuell in OpenWebUI? Beantwortet 'läuft schon was?' ohne Raten."""
    project = cfg["project"]
    print_header(f"{project} – Status in OpenWebUI")
    client = _connect_owui_or_exit()

    live_models = {m.get("id"): m for m in client.list_models() if isinstance(m, dict)}
    kb_name = cfg.get("kb_name", f"{project} Wissensspeicher")
    kb_exists = any(
        kb.get("name") == kb_name for kb in client.list_knowledge()
    )

    print()
    print(f"  Geteilte Knowledge Base '{kb_name}': "
          + ("✓ vorhanden" if kb_exists else "✗ fehlt"))
    print()
    # "installiert?" prüft das Preset selbst (get_model), "live?" prüft nur,
    # ob das dahinterliegende Base-Model über /api/models erreichbar ist —
    # ein Preset kann installiert, aber (falsch verknüpftes Base-Model) nicht
    # live sein, und umgekehrt taucht ein gelöschtes Preset nie in list_models() auf.
    variant_col = max((len(vk) + len(" (default)") for vk in cfg["variants"]), default=8) + 2
    variant_col = max(variant_col, 10)
    print(f"  {'Variante':<{variant_col}}{'preset_id':<28}{'installiert?':<14}{'live?':<8}{'Base-Model'}")
    print(f"  {'-'*(variant_col-1):<{variant_col}}{'-'*27:<28}{'-'*13:<14}{'-'*7:<8}{'-'*30}")
    for vk, v in cfg["variants"].items():
        pid = v["preset_id"]
        preset = client.get_model(pid)
        installed = preset is not None
        live = live_models.get(pid)
        installed_mark = "✓" if installed else "✗"
        live_mark = "✓" if live else "✗"
        base = ((preset or live or {}).get("base_model_id")) or "—"
        flag = " (default)" if vk == cfg["default_variant"] else ""
        print(f"  {vk + flag:<{variant_col}}{pid:<28}{installed_mark:<14}{live_mark:<8}{base}")
    print()


def run_delete(repo: Path, cfg: dict, variant: str, delete_kb: bool = False,
               assume_yes: bool = False) -> None:
    """Löscht das Preset einer Variante. Die geteilte KB bleibt erhalten, es sei
    denn --delete-kb UND keine andere Variante ist noch live."""
    project = cfg["project"]
    if variant not in cfg["variants"]:
        print_error(
            f"Unbekannte Variante '{variant}'. "
            f"Verfügbar: {', '.join(cfg['variants'])}."
        )
        sys.exit(1)
    print_header(f"{project} – Variante '{variant}' löschen")
    client = _connect_owui_or_exit()

    pid = cfg["variants"][variant]["preset_id"]
    if not assume_yes:
        if not sys.stdin.isatty():
            print_info("Nicht-interaktiv — fahre fort.")
        else:
            ans = input(f"  Preset '{pid}' wirklich löschen? [y/N] ").strip().lower()
            if ans not in ("y", "j", "yes", "ja"):
                print_info("Abgebrochen.")
                return

    existed, ok = client.delete_model(pid)
    if existed and ok:
        print_ok(f"Preset '{pid}' gelöscht.")
    elif not existed:
        print_info(f"Kein Preset '{pid}' in OpenWebUI — nichts zu löschen.")
    else:
        print_warn(f"Preset '{pid}' konnte nicht gelöscht werden.")

    if delete_kb:
        # Nur löschen, wenn keine ANDERE Variante noch ein live-Preset hat.
        live_ids = {m.get("id") for m in client.list_models() if isinstance(m, dict)}
        other_live = [
            vk for vk, v in cfg["variants"].items()
            if vk != variant and v["preset_id"] in live_ids
        ]
        if other_live:
            print_warn(
                f"KB NICHT gelöscht — noch genutzt von Varianten: {', '.join(other_live)}."
            )
        else:
            kb_name = cfg.get("kb_name", f"{project} Wissensspeicher")
            kbs = [kb for kb in client.list_knowledge() if kb.get("name") == kb_name]
            for kb in kbs:
                client.delete_knowledge(kb["id"])
            if kbs:
                print_ok(f"Geteilte KB '{kb_name}' gelöscht ({len(kbs)}).")
            else:
                print_info(f"Keine KB '{kb_name}' gefunden.")


def run_add_variant(repo: Path, cfg: dict) -> None:
    """Interaktiver Assistent: neue Variante in setup.json ergänzen. Wählt das
    Modell aus dem optionalen model_catalog ODER per freier ID-Eingabe, validiert
    die Erreichbarkeit (test_model) und schreibt die Variante zurück in setup.json.
    Legt KEIN Preset an — danach `setup.py --variant <neu>` ausführen."""
    project = cfg["project"]
    print_header(f"{project} – Neue Variante anlegen")

    if not sys.stdin.isatty():
        print_error("--add-variant ist interaktiv und braucht ein TTY.")
        sys.exit(1)

    catalog = cfg.get("model_catalog") or {}
    chosen_model = ""
    if catalog:
        print("  Modell-Katalog:")
        items = list(catalog.items())
        for i, (label, mid) in enumerate(items, 1):
            print(f"    [{i}] {label}  →  {mid}")
        print(f"    [f] Freie Model-ID eingeben")
        sel = input("  Auswahl: ").strip().lower()
        if sel != "f":
            try:
                idx = int(sel) - 1
                chosen_model = items[idx][1]
            except (ValueError, IndexError):
                print_error("Ungültige Auswahl.")
                sys.exit(1)
    if not chosen_model:
        chosen_model = input("  Model-ID (z.B. openrouter/anthropic/claude-sonnet-4.6): ").strip()
    if not chosen_model:
        print_error("Keine Model-ID angegeben.")
        sys.exit(1)

    # Erreichbarkeit prüfen (best-effort — nur wenn OWUI erreichbar).
    try:
        client = _connect_owui_or_exit()
        if client.test_model(chosen_model):
            print_ok(f"Modell erreichbar: {chosen_model}")
        else:
            print_warn(f"Modell '{chosen_model}' nicht erreichbar — trotzdem eintragen? [y/N]")
            if input("  ").strip().lower() not in ("y", "j", "yes", "ja"):
                print_info("Abgebrochen.")
                return
    except SystemExit:
        print_warn("OpenWebUI nicht erreichbar — Modell-Check übersprungen, trage trotzdem ein.")

    key = input("  Varianten-Key (kurz, z.B. 'opus'): ").strip()
    if not key or key in cfg["variants"]:
        print_error(f"Key leer oder existiert bereits ({', '.join(cfg['variants'])}).")
        sys.exit(1)
    pname = input(f"  Preset-Anzeigename [{project} ({key})]: ").strip() or f"{project} ({key})"
    pid = input(f"  preset_id [{project.lower()}-{key}]: ").strip() or f"{project.lower()}-{key}"
    use_cache = input("  Über LiteLLM cachen (nur Anthropic sinnvoll)? [y/N] ").strip().lower() in ("y", "j", "yes", "ja")

    new_variant = {"preset_id": pid, "preset_name": pname, "model": chosen_model, "cache": use_cache}
    if use_cache:
        new_variant["litellm_routing"] = f"{project.lower()}-{key}"

    # Zurück in setup.json schreiben (raw JSON, nicht die normalisierte cfg).
    cfg_path = repo / "setup.json"
    with open(cfg_path, encoding="utf-8") as f:
        raw = json.load(f)
    if not raw.get("variants"):
        print_error(
            "setup.json hat noch keinen variants-Block (Legacy-Shape). "
            "Bitte erst auf das variants-Schema heben, dann --add-variant."
        )
        sys.exit(1)
    raw["variants"][key] = new_variant
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print_ok(f"Variante '{key}' in setup.json ergänzt.")
    print_info(f"Jetzt anlegen mit:  python scripts/setup.py --variant {key}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Universal setup for OpenWebUI-based AI projects.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""\
            Examples:
              python setup.py                          # OpenWebUI setup (full install)
              python setup.py --sync                   # Incremental update (only changed files)
              python setup.py --install-litellm        # Prompt-Caching-Proxy einrichten (spart ~90%)
              python setup.py --export                 # Export knowledge pack
              python setup.py --export --flat          # Flat export (no subdirs)
              python setup.py --export -o ~/Desktop/pack  # Export to custom dir
              python setup.py --reset-embeddings       # Clean orphan vectors
              python setup.py --strict                 # Exit 2 on verify fail (CI)
              python setup.py --embedding ollama       # Force Ollama as embedder
              python setup.py --no-verify              # Skip retrieval check
        """),
    )
    parser.add_argument(
        "--export",
        action="store_true",
        help="Export knowledge pack instead of OpenWebUI setup",
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help=(
            "Inkrementeller Sync: nur geänderte Masterprompt/KB-Files pushen, "
            "statt Preset+KB komplett neu zu bauen. Nutzt MD5-Manifest in "
            ".openwebui-sync.json. Nach Repo-Merges der empfohlene Weg."
        ),
    )
    parser.add_argument(
        "--install-litellm",
        action="store_true",
        help=(
            "LiteLLM-Proxy als Docker-Container einrichten. Aktiviert "
            "Anthropic-Prompt-Caching: Folge-Turns in einer Session zahlen "
            "nur ~10%% des Masterprompt-Preises. Benötigt Docker + OpenRouter-Key."
        ),
    )
    parser.add_argument(
        "--flat",
        action="store_true",
        help="Flat export: numbered files, no subdirectories",
    )
    parser.add_argument(
        "-o", "--output",
        help="Output directory for export (default: .exports/)",
    )
    parser.add_argument(
        "--require-clean",
        action="store_true",
        help="Export nur aus einem sauberen, eindeutig identifizierten Git-Arbeitsbaum",
    )
    parser.add_argument(
        "--embedding",
        choices=["default", "ollama"],
        help=(
            "Embedding-Engine vor dem Setup erzwingen. "
            "'default' = OpenWebUI Built-in (empfohlen für Normalos), "
            "'ollama' = lokales Ollama mit nomic-embed-text."
        ),
    )
    parser.add_argument(
        "--ollama-url",
        default=None,
        help="Ollama-URL (nur mit --embedding ollama, Default: http://host.docker.internal:11434).",
    )
    parser.add_argument(
        "--ollama-model",
        default=None,
        help="Ollama-Embedding-Modell (Default: nomic-embed-text).",
    )
    parser.add_argument(
        "--reset-embeddings",
        action="store_true",
        help="Vektor-Collection dieser KB vor dem Rebuild zurücksetzen.",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Retrieval-Check nach Setup überspringen (nicht empfohlen).",
    )
    parser.add_argument(
        "-y", "--yes",
        action="store_true",
        help="Keine Rückfragen stellen (für automatisierte Läufe).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit-Code 2 bei fehlgeschlagenem Retrieval-Check (für CI/CD).",
    )
    parser.add_argument(
        "--no-litellm",
        action="store_true",
        help=(
            "Nach dem Setup NICHT anbieten, LiteLLM-Caching einzurichten. "
            "Für CI/automatisierte Läufe oder wenn kein Docker vorhanden ist."
        ),
    )
    parser.add_argument(
        "--cache-probe",
        action="store_true",
        help=(
            "Mit --install-litellm: zusätzlich einen 2-Call-Cache-Test fahren "
            "(zwei echte, KOSTENPFLICHTIGE Chat-Calls gegen OpenRouter, um "
            "Prompt-Caching zu verifizieren). Default AUS. Alternativ: "
            "ZEITRISS_LITELLM_CACHE_PROBE=1."
        ),
    )
    # ── Multi-Variant ────────────────────────────────────────────────
    parser.add_argument(
        "--variant",
        default=None,
        help=(
            "Nur diese eine Variante (Preset) anlegen/syncen. "
            "Default ohne Flag: die default_variant aus setup.json."
        ),
    )
    parser.add_argument(
        "--all-variants",
        action="store_true",
        help="Alle in setup.json definierten Varianten anlegen/syncen (KB einmal, N Presets).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_variants",
        help="Zeigt, welche Varianten-Presets + die geteilte KB aktuell in OpenWebUI liegen (read-only).",
    )
    parser.add_argument(
        "--delete",
        default=None,
        metavar="VARIANT",
        help="Löscht das Preset dieser Variante in OpenWebUI. KB bleibt (außer --delete-kb).",
    )
    parser.add_argument(
        "--delete-kb",
        action="store_true",
        help="Mit --delete: auch die geteilte Knowledge Base löschen (nur wenn keine andere Variante sie braucht).",
    )
    parser.add_argument(
        "--add-variant",
        action="store_true",
        help="Interaktiver Assistent: neue Variante (Preset) aus Modell-Katalog oder freier ID anlegen.",
    )
    args = parser.parse_args()

    repo = find_repo_root()
    cfg = load_config(repo)

    if args.export:
        run_export(repo, cfg, flat=args.flat, out_dir=args.output, require_clean=args.require_clean)
    elif args.install_litellm:
        run_install_litellm(
            repo,
            cfg,
            opts={
                "assume_yes": args.yes,
                "cache_probe": args.cache_probe,
            },
        )
    elif args.list_variants:
        run_list(repo, cfg)
    elif args.delete:
        run_delete(repo, cfg, args.delete, delete_kb=args.delete_kb, assume_yes=args.yes)
    elif args.add_variant:
        run_add_variant(repo, cfg)
    elif args.sync:
        run_sync(
            repo,
            cfg,
            opts={
                "assume_yes": args.yes,
                "no_verify": args.no_verify,
                "variants": resolve_variant_selection(cfg, args.variant, args.all_variants),
            },
        )
    else:
        run_setup(
            repo,
            cfg,
            opts={
                "embedding": args.embedding,
                "ollama_url": args.ollama_url,
                "ollama_model": args.ollama_model,
                "reset_embeddings": args.reset_embeddings,
                "no_verify": args.no_verify,
                "assume_yes": args.yes,
                "strict": args.strict,
                "offer_litellm": not args.no_litellm,
                "variants": resolve_variant_selection(cfg, args.variant, args.all_variants),
            },
        )


if __name__ == "__main__":
    main()
