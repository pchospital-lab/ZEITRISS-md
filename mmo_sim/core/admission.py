#!/usr/bin/env python3
"""
mmo_sim/core/admission.py — zentrales Admission-Gate (I5, PLAN-CRITIC.md A1
BLOCKER, verifiziert `review_p2_integration.py:162-169`).

Liest den persistierten Pause-/Budget-Zustand DIREKT aus dem `run_dir` —
unabhaengig davon, ob eine `LabRunner`-Instanz zur Konstruktionszeit
injiziert wurde (Test 12 baut `SectionRuntime` VOR dem `LabRunner`). Nutzt
dieselben Dateipfade wie `lab/runner.py` (`lab.stop`, `lab.status.json`) rein
lesend — keine LabRunner-Abhaengigkeit, kein Schreibzugriff auf Locks.

`record_turn_usage` ist die passende Schreibgegenseite: `core/runtime.py`
ruft sie nach JEDEM echten GM-Turn auf (unabhaengig von einer LabRunner-
Instanz), damit `lab.status.json` — falls ein Lab-Lauf fuer dieses `run_dir`
aktiv ist/war — in Echtzeit die tatsaechlich verbrauchten Turns/Sekunden
nachfuehrt. `lab/runner.LabStatus` persistiert dafuer zusaetzlich die
Budget-Obergrenzen (`max_turns`/`max_seconds`/`max_usd`) mit, damit dieses
Modul die Stop-Entscheidung komplett von der Platte treffen kann, ohne die
Budget-Objekt-Semantik zu duplizieren oder zu kennen."""
from __future__ import annotations

import ipaddress
import json
import math
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

# ENAMETOOLONG-Fix 20261218, REWORK r3 (A): Leaf-Modul-Import (nur hashlib/
# json) -- `store.py` importiert `admission` (`from .admission import
# read_table_decision, try_commit_table_decision`), also darf `admission.py`
# NICHT `store` importieren (Zyklus). `_pathnames.py` importiert nichts aus
# `mmo_sim` zurueck -- zyklenfrei, s. Report.
from ._pathnames import bounded_filename, resolve_for_read

# A9/D4 (WEGKARTE §8, Plan-Critic A9, Vertrag 03 §6): SYNTHETISCHE,
# konfigurierbare Tarife fuer die Offline-Budgetreservierung -- reale
# Provider-Preise sind fuer diesen Bauauftrag ausdruecklich NICHT noetig
# (WEGKARTE §5: "Provider-konkrete Preise NICHT noetig"). Ueberschreibbar per
# Env (Testprofile/Operator), niemals stillschweigend ein anderer Tarif.
_DEFAULT_SYNTHETIC_USD_PER_1K_PROMPT = 0.003
_DEFAULT_SYNTHETIC_USD_PER_1K_COMPLETION = 0.015
# I2 (Case 05, MAIN-ENTSCHEIDUNG): konservativer Zeichen-je-Token-Umrechner
# fuer die INPUT-Reservierung (s. `reservation_for_request`) -- ueberschreibbar
# per Env wie die Preise selbst, niemals stillschweigend ein anderer Wert.
_DEFAULT_SYNTHETIC_CHARS_PER_PROMPT_TOKEN = 4.0


def _synthetic_prices() -> tuple[float, float]:
    price_in = float(os.environ.get("MMO_SIM_SYNTHETIC_USD_PER_1K_PROMPT", _DEFAULT_SYNTHETIC_USD_PER_1K_PROMPT))
    price_out = float(os.environ.get("MMO_SIM_SYNTHETIC_USD_PER_1K_COMPLETION", _DEFAULT_SYNTHETIC_USD_PER_1K_COMPLETION))
    return price_in, price_out


def _synthetic_chars_per_token() -> float:
    return float(os.environ.get(
        "MMO_SIM_SYNTHETIC_CHARS_PER_PROMPT_TOKEN", _DEFAULT_SYNTHETIC_CHARS_PER_PROMPT_TOKEN,
    ))


def compute_turn_usd(usage: dict | None) -> float | None:
    """A9/D4 (WEGKARTE §8, Plan-Critic A9, Test-Nachbarschaft V04/V09):
    `None` ("unknown", 03 §4 "Nicht beobachtbare Werte heissen unknown,
    nicht null") wenn die Adapterantwort keine auswertbaren Kosten-/Token-
    Angaben enthaelt. Meldet der Provider bereits eine ECHTE USD-Zahl
    (`usage['usd']`/`usage['cost_usd']`/`usage['total_cost_usd']`/
    `usage['cost']`), wird DIESE uebernommen -- der synthetische Tarif ist
    nur der Offline-Fallback aus Prompt-/Completion-Tokens (`result['usage']`
    aus dem GM-/Persona-Transport-Vertrag, bisher ungenutzt verworfen).

    BUDGET-NACHZUG (2026-11-30, Beobachtung 35 Requests real 3,0309165 USD
    vs. synthetisch 35,49129975 USD): `usage['cost']` ist das reale
    OpenRouter-Feld (`mmo_sim/adapters/persona_api.py` reicht `resp['usage']`
    verbatim durch, s. dortigen Kommentar) -- OHNE diesen Schluessel fiel
    JEDE reale Kostenangabe durch alle drei Alt-Schluessel und landete im
    Token-Fallback (Faktor-12-17-Diskrepanz, kein Tarifproblem).
    `usage['cost_details']['upstream_inference_cost']` ist in der
    beobachteten Provider-Evidenz (`internal/qa/evidence/playtest-2026-03-0*`)
    durchgaengig IDENTISCH zu `usage['cost']` -- EINE autoritative Realzahl,
    kein zweiter addierbarer Betrag, deshalb hier NICHT zusaetzlich gelesen.

    Jeder erkannte Schluessel wird gegen `_is_finite_number(val) and val>=0`
    geprueft (vorher `isinstance(val, (int, float))`, was `bool` -- eine
    `int`-Unterklasse -- und `NaN`/`Infinity` stillschweigend akzeptierte).
    Ein ERKANNTER, aber ungueltiger Wert (bool/NaN/Infinity/negativ) liefert
    sofort `None` (fail-closed wie "unknown") -- er faellt NICHT auf einen
    anderen Kandidaten-Schluessel oder den Token-Fallback durch: eine
    strukturell kaputte Realkosten-Angabe ist ein unklarer Abschluss, kein
    Anlass, stillschweigend eine Synthetik-Schaetzung einzusetzen. Ein
    EXPLIZITES `0`/`0.0` ist dagegen eine gueltige bekannte Nullkostenangabe
    (ungleich fehlend/unbekannt) und wird normal als `0.0` zurueckgegeben."""
    if not usage:
        return None
    for key in ("usd", "cost_usd", "total_cost_usd", "cost"):
        if key not in usage:
            continue
        val = usage.get(key)
        if _is_finite_number(val) and val >= 0:
            return float(val)
        return None
    ptok = usage.get("prompt_tokens")
    ctok = usage.get("completion_tokens")
    if not isinstance(ptok, (int, float)) and not isinstance(ctok, (int, float)):
        return None
    price_in, price_out = _synthetic_prices()
    return (float(ptok or 0) / 1000.0) * price_in + (float(ctok or 0) / 1000.0) * price_out


def real_turn_usd(usage: dict | None) -> float | None:
    """BUDGET-NACHZUG (2026-11-30, B1, NO_GO_SCOPED_BUDGET_PROVENANCE-Nachzug):
    reiner Realkosten-Ausschnitt aus `compute_turn_usd` (s. dessen Docstring)
    -- OHNE den synthetischen Token-Fallback (dortige L96-101). Das vorzeichen-
    behaftete Freigabe-/Nachbuchungsdelta in `request_ledger.finish_received`/
    `settle_received` darf NUR auf einem tatsaechlich vom Provider gemeldeten
    USD-Betrag beruhen, NIE auf einer Tarif-Schaetzung aus Tokenzahlen -- eine
    Schaetzung ist keine reale Abrechnung und darf keine Reserve freigeben
    oder nachbuchen.

    Identische Schluessel-/Validierungslogik wie `compute_turn_usd` (erkannter
    Schluessel aus `usd`/`cost_usd`/`total_cost_usd`/`cost`, `_is_finite_
    number(val) and val >= 0`, explizites `0.0` gueltig als bekannte
    Nullkostenangabe). Ein ERKANNTER, aber UNGUELTIGER Wert (bool/NaN/
    Infinity/negativ) liefert `None` (fail-closed) -- kein Durchfallen auf
    einen spaeteren Schluessel. Ist KEINER der vier Schluessel vorhanden
    (Token-only-Usage, leeres/fehlendes `usage`), liefert dies ebenfalls
    `None` -- anders als `compute_turn_usd` wird hier NIE auf den Token-
    Tarif zurueckgefallen. Der Aufrufer behandelt `None` als unklaren
    Abschluss: die in `begin()` gebuchte Reserve bleibt unveraendert
    stehen, kein Delta, keine Buchung."""
    if not usage:
        return None
    for key in ("usd", "cost_usd", "total_cost_usd", "cost"):
        if key not in usage:
            continue
        val = usage.get(key)
        if _is_finite_number(val) and val >= 0:
            return float(val)
        return None
    return None


def _is_finite_number(value: object) -> bool:
    """Q04 (PLAN-CRITIC/MAIN-ENTSCHEIDUNG, Test 04): strukturelle Freigabe-/
    Limitwerte muessen ECHTE endliche Zahlen sein -- `NaN`/`Infinity` (von
    Pythons `json.loads` standardmaessig AKZEPTIERT, obwohl kein gueltiges
    JSON-Zahlenliteral), `bool` (technisch eine `int`-Unterklasse, aber
    keine sinnvolle Budgetzahl) oder ein falscher Typ gelten NICHT als
    finite -- der Aufrufer behandelt das wie einen beschaedigten Zustand
    (fail-closed), nicht wie eine gueltige Freigabe/Grenze."""
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _route_is_controlled(route: str) -> bool:
    """Q03 (PLAN-CRITIC F5/Auflage, MAIN-ENTSCHEIDUNG bestaetigt): ein
    providerfreies Testprofil (`write_test_profile`) darf NUR ausdruecklich
    kontrollierte Antwort-/Prozessdoubles an FESTGELEGTEN (Loopback-)Routen
    freigeben -- sein Boolean allein darf KEINE beliebige konfigurierte
    externe Route (auch keine `.invalid`-Adresse) freischalten. Eine echte
    Betreiber-Live-/Budgetfreigabe (`LabRunner.start()`, setzt NIE
    `provider_free=True`) ist von dieser Einschraenkung nicht betroffen --
    sie darf echte Provider-Routen ansprechen (eigener, hier nicht
    beruehrter Live-Vertrag, 03 §6)."""
    try:
        host = urlparse(route).hostname
    except ValueError:
        return False
    if not host:
        return False
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _stop_flag_path(run_dir: Path) -> Path:
    return run_dir / "lab.stop"


# ZR-BETREIBER O2/O3 (2026-11-03): tisch-adressierter Stop -- die bestehende
# `lab.stop`-Flag (oben) ist strikt run_dir-weit und kann einen EINZELNEN
# Betreibertisch nicht gezielt abbrechen. Dieser additive Pfad bindet einen
# Stop an genau eine (bereits gebundene) Store-`table_id`; er wird VOR der
# erstmaligen Abschlussbindung (`store.complete_section`, vor dem Plan-Pin)
# UND an jeder bestehenden Gate-Grenze (`read_admission_block` mit
# `table_id=`) gelesen. Setzen/Autoritaetspruefung liegt in
# `table_admission.request_table_stop` (dort die Host-/Operatorbindung).
def _safe_table_component(table_id: str) -> str:
    """Begrenzt die `table_id` auf dateinamentaugliche Zeichen (die realen
    IDs sind `local-<pid>[-<gast>...]` bzw. mit `__N`-Suffix, s. store.py) --
    kein Pfad-Escape, kein Trennzeichen-Konflikt."""
    return "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in table_id)


def _table_stop_path(run_dir: Path, table_id: str) -> Path:
    # REWORK r3 (A): `natural_stem` ist bereits der von `_safe_table_
    # component` ESCAPTE String inkl. Praefix -- `legacy_natural_filename`
    # (nur `/`->`_`) ist darauf ein No-op, der KURZE Name bleibt dadurch
    # BYTE-IDENTISCH zur Altformel. `identity` traegt die ROHE `table_id`
    # (Digest-Distinktheit), `kind` unterscheidet Stop von Decision.
    filename = bounded_filename(
        kind="table_stop", identity=(table_id,),
        natural_stem=f"lab.stop.table.{_safe_table_component(table_id)}", suffix=".json",
    )
    return Path(run_dir) / filename


def _table_stop_path_for_read(run_dir: Path, table_id: str) -> Path:
    """LESENDES Pendant zu `_table_stop_path` -- Kompat-Fenster-Fallback
    (`resolve_for_read`), s. REWORK r2 Befund 1 fuer die volle Herleitung."""
    return resolve_for_read(
        Path(run_dir), kind="table_stop", identity=(table_id,),
        natural_stem=f"lab.stop.table.{_safe_table_component(table_id)}", suffix=".json",
    )


def read_table_stop(run_dir: str | Path, table_id: str) -> tuple[bool, str | None]:
    """`(blocked, reason)` fuer genau diesen Tisch. Rein lesend, fail-safe:
    existiert die Datei, ist der Tisch gestoppt (auch bei beschaedigtem
    Inhalt -- ein vorhandener Stopmarker gibt NIE still frei)."""
    path = _table_stop_path_for_read(Path(run_dir), table_id)
    if not path.exists():
        return False, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return True, data.get("reason") or "Betreiber-Stop fuer diesen Tisch aktiv (persistiert)"


# ZR-BETREIBER R2 F2 (2026-11-04): gemeinsamer ATOMARER Entscheid zwischen
# Betreiber-Stop und erstmaliger Abschlussbindung. Ein blosser Stopfile-Read
# mit spaeterem ungeschuetztem Plan-Write (R1) laesst ein Interleaving zu, in
# dem Stop UND Plan beide wirksam erscheinen. Loesung: EIN Entscheid-Slot pro
# Tisch, den beide Seiten per `O_CREAT|O_EXCL` atomar zu belegen versuchen --
# genau ein Erzeuger gewinnt, prozess- und neustart-durabel (eine Datei auf
# Platte). Kein Lock ueber einen Provideraufruf; der Test-and-Set liegt exakt
# am Entscheidungspunkt. `request_table_stop` (Stop) und `complete_section`
# (Plan-Pin) konkurrieren um denselben Slot.
def _table_decision_path(run_dir: Path, table_id: str) -> Path:
    # REWORK r3 (A): s. `_table_stop_path`-Kommentar -- identisches Muster,
    # eigener `kind` ("table_decision") fuer Digest-Distinktheit.
    filename = bounded_filename(
        kind="table_decision", identity=(table_id,),
        natural_stem=f"lab.decide.table.{_safe_table_component(table_id)}", suffix=".json",
    )
    return Path(run_dir) / filename


def _table_decision_path_for_read(run_dir: Path, table_id: str) -> Path:
    """LESENDES Pendant zu `_table_decision_path`, Kompat-Fenster-Fallback."""
    return resolve_for_read(
        Path(run_dir), kind="table_decision", identity=(table_id,),
        natural_stem=f"lab.decide.table.{_safe_table_component(table_id)}", suffix=".json",
    )


def read_table_decision(run_dir: str | Path, table_id: str) -> dict | None:
    """Liest den Entscheid-Record (oder `None`, wenn noch keiner gefallen ist).
    Fail-safe: ein vorhandener, aber beschaedigter Record gibt NIE still frei,
    sondern `{"decision": "unknown"}` -- ein gefallener Entscheid wird nie als
    'kein Entscheid' fehlinterpretiert."""
    path = _table_decision_path_for_read(Path(run_dir), table_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"decision": "unknown"}
    if not isinstance(data, dict):
        return {"decision": "unknown"}
    return data


def try_commit_table_decision(
    run_dir: str | Path, table_id: str, decision: str, **meta: object
) -> tuple[bool, dict]:
    """Atomarer Test-and-Set auf den EINEN Entscheid-Slot dieses Tisches.
    `O_CREAT|O_EXCL` -> genau ein Aufrufer legt die Datei an und gewinnt; jeder
    spaetere Aufrufer erhaelt `FileExistsError` und liest den bereits
    gefallenen Entscheid. Rueckgabe `(won, record)`: bei `won=True` ist
    `record` der eigene (soeben geschriebene) Entscheid, bei `won=False` der
    bereits vorhandene fremde Entscheid. Durabel ueber Prozesse/Neustarts."""
    path = _table_decision_path(Path(run_dir), table_id)
    # REWORK r3 (A): VOR dem bounded `O_CREAT|O_EXCL`-Versuch den kompat-
    # bewussten Leser befragen. Ein VOR diesem Fix unter dem NATUERLICHEN
    # Namen (Kompat-Fenster (200, 255]) gefallener Entscheid liegt NICHT am
    # bounded Digest-Pfad -- ohne diese Vorabpruefung gewaenne `O_CREAT|O_EXCL`
    # dort faelschlich einen ZWEITEN Slot, und `read_table_decision` (bounded
    # zuerst) lieferte danach still den NEUEN statt des alten Entscheids (O4-
    # Verstoss: ein gefallener `plan_committed` darf nie unsichtbar werden).
    # Identisches Muster wie `table_admission.request_table_stop`s `already`-
    # Check. Die atomare Test-and-Set-Garantie fuer zwei GLEICHZEITIGE Neu-
    # Erstbelegungen bleibt unveraendert: beide sehen `None` und werden
    # weiterhin allein durch `O_CREAT|O_EXCL` entschieden (Legacy-Dateien
    # entstehen nur durch Vor-Fix-Code, nie nebenlaeufig).
    existing_decision = read_table_decision(run_dir, table_id)
    if existing_decision is not None:
        return False, existing_decision
    record: dict = {
        "schema": "table-decision/1",
        "table_id": table_id,
        "decision": decision,
        "ts": time.time(),
    }
    record.update(meta)
    blob = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8")
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        existing = read_table_decision(run_dir, table_id)
        return False, (existing if existing is not None else {"decision": "unknown"})
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
            fh.flush()
            os.fsync(fh.fileno())
    except Exception:
        # Falls das Schreiben nach erfolgreichem exklusivem Anlegen scheitert,
        # den leeren Slot wieder entfernen, damit der Tisch nicht ohne Inhalt
        # dauerhaft 'entschieden' wirkt.
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return True, record


def _status_path(run_dir: Path) -> Path:
    return run_dir / "lab.status.json"


def _atomic_write_json(path: Path, data: dict) -> None:
    """R2 (MAIN-KORREKTUR I2-Nacharbeit 2026-09-24, REVIEW-I2.md §3 Fall 03):
    ALLE `lab.status.json`-Schreiber in diesem Modul schreiben zuerst in eine
    temporaere Datei im selben Verzeichnis und ersetzen das eigentliche Ziel
    erst danach per `os.replace` (atomarer Rename auf POSIX/NTFS). Ein
    gewoehnlicher Teilschreib-`OSError` auf dem Temp-Pfad hinterlaesst `path`
    dadurch UNVERAENDERT -- der letzte gueltige JSON-Stand bleibt lesbar,
    statt eines halb geschriebenen/korrupten Dokuments (die alte
    `write_text`-Direktschreibung auf die Zieldatei war keine
    Ganz-Dokument-Garantie). Kein fsync-/OS-Powerloss-Haertungsprojekt (nicht
    beauftragt) -- deckt gewoehnliche Python-Ausnahmen waehrend des
    Schreibens ab. Ein Fehler wird NICHT verschluckt: die verwaiste
    Temp-Datei wird bestmoeglich aufgeraeumt, die Ausnahme propagiert an den
    Aufrufer (R1-Prinzip: ein Schreibfehler ist kein stiller Erfolg)."""
    # REWORK r4 (Finding 4, Nachzug PR#3329): der bisherige Temp-Suffix
    # (`.tmp-{pid}-{hex8}`) ist VARIABEL lang, weil `os.getpid()` je nach
    # Prozess 1 bis ~7 Ziffern liefert -- ein Ziel von 239 Byte + kurzer PID
    # (".tmp-42-"...) passt noch unter NAME_MAX=255, dieselbe Operation mit
    # einer laengeren PID (".tmp-4321-"...) ueberschreitet es (errno 36,
    # belegt sowohl am Roharchiv- als auch am Ladedatensatz-Schreiber in
    # `save_compatibility.py`). Der Suffix bleibt bewusst an `path.name`
    # PRAEFIGIERT (mehrere bestehende Tests pruefen `*.tmp-*`-Verwaisung
    # ueber genau dieses Praefix, z.B. `test_i2_gm_output_bound_and_
    # reconciliation.py`/`test_e1_e2_lease_exit_paths_2026_09_28.py`) --
    # NUR die PID entfaellt (keine variable Laenge mehr): `.tmp-` + 8 Hex-
    # Ziffern ist FEST 13 Byte, UNABHAENGIG vom Prozess -- kuerzer als
    # jeder bisherige (variable) Suffix, deckt also jeden Fall ab, den die
    # alte Formel fuer IRGENDEINE PID je erreicht hat.
    tmp_path = path.with_name(f"{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, path)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise


def reservation_for_max_tokens(max_output_tokens: float) -> float:
    """W2 (F..., Test 04 review_p2w_boundaries.py): rechnet eine am
    Aufrufer/Treiber tatsaechlich KONFIGURIERTE Ausgabeobergrenze (z.B.
    `PersonaApiConfig.max_tokens`) in eine konservative USD-Reservierung
    um -- DERSELBE Tarif wie `record_turn_usage`s Unknown-Schaetzung
    (`_synthetic_prices()`), damit Vor- und Nachher-Schaetzung nicht
    auseinanderdriften (A1, s. `read_admission_block`-Docstring)."""
    _, price_out = _synthetic_prices()
    return (float(max_output_tokens) / 1000.0) * price_out


def reservation_for_driver(driver: object) -> float | None:
    """W2 (F..., "anfragebezogene Reservierung ... statt Pauschalschwelle"):
    liest eine ggf. am TREIBER konfigurierte Ausgabeobergrenze (aktuell:
    `driver.config.max_tokens`, z.B. `PersonaApiConfig`) und liefert die
    daraus berechnete Reservierung. Treiber ohne erkennbare, konfigurierte
    Obergrenze (Hybrid-CLI-Profil ohne Tokenparameter, Human-Driver, ...)
    liefern `None` -- der Aufrufer faellt dann auf die unveraenderte
    Pauschalreservierung (`_synthetic_prices()`s `price_out`) zurueck, exakt
    wie vor diesem Fix. Reine Namens-/Attributpruefung (duck typing, kein
    Import der Adapter hier noetig -- admission.py bleibt providerfrei)."""
    cfg = getattr(driver, "config", None)
    max_tokens = getattr(cfg, "max_tokens", None)
    if isinstance(max_tokens, (int, float)) and max_tokens > 0:
        return reservation_for_max_tokens(max_tokens)
    return None


def _estimate_wire_chars(context: dict) -> int:
    """I2 (Case 05): dieselbe Textzusammensetzung wie `adapters.base.
    render_public_wire_text` (user + own_context + table_view) -- als
    bewusste kleine Duplikation OHNE die Adapterschicht zu importieren
    (admission.py bleibt providerfrei, `reservation_for_driver`s Docstring-
    Prinzip). Kein neuer Store/Protokollneubau, nur dieselbe Textgroesse."""
    user = context.get("user", "") or ""
    own_context = context.get("own_context")
    table_view = context.get("table_view")
    total = len(user)
    if own_context:
        total += len(str(own_context)) + 20
    if table_view:
        total += len(json.dumps(table_view, ensure_ascii=False, sort_keys=True)) + 20
    return total


def reservation_for_request(
    driver: object, context: dict | None = None,
) -> tuple[float | None, bool]:
    """I2 (Case 05, MAIN-ENTSCHEIDUNG: 'Gesamtbudget Input+Output vor
    Versand pruefen+reservieren'): Gesamtreservierung AUS Input- UND
    Output-Anteil. Output-Anteil wie zuvor (`reservation_for_driver`s
    `driver.config.max_tokens`-Logik). Input-Anteil konservativ aus der
    TATSAECHLICHEN Anfragegroesse (system + user/table_view/own_context,
    dieselbe Textmenge, die tatsaechlich beim Empfaenger ankommt) geschaetzt
    -- Case 05: ein grosser Systemkontext OHNE Beruecksichtigung des
    Inputanteils unterlief bisher die Obergrenze (0,030015 USD trotz 0,02
    Budget, weil nur die Outputobergrenze reserviert wurde). `context=None`
    (Aufrufer ohne bereits gebauten Kontext) liefert nur die reine
    Outputreservierung -- unveraendert identisch zu `reservation_for_driver`.

    Liefert (reserved_usd, output_bound_known) (Q07-Fix, PLAN-CRITIC/
    MAIN-ENTSCHEIDUNG): `output_bound_known` ist NUR dann `True`, wenn der
    Treiber eine ECHTE, konfigurierte Ausgabeobergrenze traegt (z.B.
    `PersonaApiConfig.max_tokens`, IMMER gesetzt, Default 400) ODER der
    Treiber ueberhaupt kein `.config`-Objekt hat (Human-Driver -- verursacht
    laut Vertrag KEINE Modellkosten, s. `core/runtime.py:_bill_decision`,
    wird hier NICHT als 'unbounded-kostenpflichtig' behandelt). Ein Treiber
    MIT `.config`, aber OHNE erkennbares Ausgabelimit (Hybrid-CLI-Profil,
    `ClaudeCodeConfig` hat KEIN `max_tokens`-Feld) liefert `False` -- der
    Aufrufer (`read_admission_block`) lehnt eine solche Anfrage unter einer
    hart konfigurierten `max_usd`-Obergrenze ab, STATT die fehlende
    Ausgabegrenze stillschweigend als 0 zu behandeln (Case 07: 'Ohne
    konfigurierte UND durchsetzbare Gesamt-/Ausgabegrenze muss eine
    budgetlimitierte Hybrid-Anfrage abgelehnt werden, nicht Output=0
    behandelt')."""
    cfg = getattr(driver, "config", None)
    max_tokens = getattr(cfg, "max_tokens", None)
    has_known_output_bound = isinstance(max_tokens, (int, float)) and max_tokens > 0
    output_bound_known = (cfg is None) or has_known_output_bound
    out_usd = reservation_for_max_tokens(max_tokens) if has_known_output_bound else None
    in_usd = None
    if context is not None:
        system_text = context.get("system", "") or ""
        total_chars = len(system_text) + _estimate_wire_chars(context)
        if total_chars > 0:
            price_in, _ = _synthetic_prices()
            chars_per_token = _synthetic_chars_per_token()
            est_tokens = total_chars / chars_per_token if chars_per_token > 0 else 0.0
            in_usd = (est_tokens / 1000.0) * price_in
    if out_usd is None and in_usd is None:
        return None, output_bound_known
    return (out_usd or 0.0) + (in_usd or 0.0), output_bound_known


def _kb_rag_conservative_margin_usd() -> float:
    """COST-1-Fix (ZR-UPDATE-RESUME-REPARATUR 2026-11-23, 05 §B1): fuer
    OWUI-serverseitig NACH dem Client-Body hinzukommenden RAG-Kontext
    (`files:[{"type":"collection", ...}]` in `owui_client.py:say`, OWUI
    fuehrt das Retrieval SELBST aus -- der Client sieht die eingefuegten
    Chunks nie) gibt es HIER keine am realen Retrieval gemessene Groesse
    (`setup.json`s `top_k` ist die Chunk-ANZAHL, keine Chunk-GROESSE).
    Fehlende Kenntnis wird NICHT als 0/'guenstig' behandelt (Q07-Prinzip) --
    stattdessen ein konservativer, ausdruecklich NICHT gemessener Pauschal-
    aufschlag in derselben Grossenordnung wie die bestehenden `_synthetic_
    prices()`-Testtarife (ebenfalls explizit als synthetisch gekennzeichnet,
    kein neues Abrechnungssystem). additiv/optional per env ueberschreibbar
    (gleiches Muster wie `MMO_SIM_GM_TRANSPORT_MAX_RETRIES`) -- ein Operator
    mit echten Retrieval-Messwerten kalibriert hier, ohne Codeaenderung."""
    raw = os.environ.get("MMO_SIM_GM_KB_RAG_MARGIN_USD")
    if raw is not None and raw.strip():
        try:
            value = float(raw.strip())
        except ValueError:
            raise ValueError(
                f"MMO_SIM_GM_KB_RAG_MARGIN_USD={raw!r} ist nicht lesbar -- fail-closed, "
                "kein stiller Fallback."
            ) from None
        # BF-3 (PR #3317-Nachzug 2026-11-23, BUDGET_FLOW_REVIEW BF-3): `float(raw)`
        # allein akzeptierte `nan`/`inf`/negative Werte -- eine nicht endliche
        # oder negative Margin ist keine konservative Obergrenze (nan vergiftet
        # jede Reservierungssumme, inf blockiert jeden Request, negativ
        # unterlaeuft die Grenze). Endlich UND nichtnegativ erzwingen, sonst
        # fail-closed (kein stiller Fallback auf die Pauschale).
        if not math.isfinite(value) or value < 0:
            raise ValueError(
                f"MMO_SIM_GM_KB_RAG_MARGIN_USD={raw!r} muss endlich und nichtnegativ sein "
                "-- fail-closed, kein stiller Fallback."
            )
        return value
    # Konservativer, ausdruecklich UNGEMESSENER Standard: dieselbe
    # Outputpauschale wie `_synthetic_prices()`s price_out fuer ~2000
    # zusaetzliche Tokens (grobe Named-top_k=5-Chunk-Annahme) -- siehe
    # Docstring oben, kein belegter Messwert.
    _, price_out = _synthetic_prices()
    return (2000.0 / 1000.0) * price_out


def reservation_for_wire_text(
    wire_text: str, output_limit_tokens: float | None = None, *,
    additional_wire_chars: int = 0, kb_configured: bool = False,
) -> float:
    """I2 (Case 06, PLAN-CRITIC F2/F3, Auflage 1): Reservierung AUS DEM
    TATSAECHLICH zu sendenden Text (Body-Groesse, inkl. Historie/Save/
    Huelle) -- nicht der starren 0,015-USD-Pauschale. Schliesst den Fall, in
    dem ein grosser konsolidierter Wire-Text (Human-Aktion, GM-Body ist
    VIEL groesser als der Persona-Input) die feste Pauschale unterlaeuft
    (Test 06: 63.960 Zeichen erreichen den GM ungeprueft). Verwendbar fuer
    JEDE Rolle, die Text an einen Transport sendet, OHNE dass eine
    `driver.config.max_tokens`-Grenze existiert (GM-Transport,
    Erschaffungsdialog) -- `output_limit_tokens` optional, faellt ohne
    bekannte Grenze auf dieselbe Pauschale wie bisher zurueck (NICHT auf 0,
    Q07-Prinzip).

    COST-1-Fix (05 §B1): `additional_wire_chars` (NEU, additiv/optional,
    Default `0` -- KEIN Verhaltenswechsel fuer bestehende Aufrufer ohne
    dieses Argument) traegt bereits TATSAECHLICH angesammelten, bei diesem
    Versand ERNEUT mitgesendeten Kontext (z.B. `OWUIChat.history` --
    `owui_client.py:say` schickt bei JEDEM Turn die GESAMTE bisherige
    Konversation erneut, nicht nur den aktuellen `wire_text`; belegte
    Luecke: Admission bildete bisher NUR `len(wire_text)` ab). `kb_configured`
    (NEU, additiv/optional, Default `False`) addiert `_kb_rag_conservative_
    margin_usd()` fuer serverseitig nachtraeglich eingefuegten RAG-Kontext,
    den der Client nie sieht -- NUR wenn eine KB tatsaechlich konfiguriert
    ist (kein pauschaler Aufschlag fuer KB-freie Transporte)."""
    price_in, price_out = _synthetic_prices()
    chars_per_token = _synthetic_chars_per_token()
    total_chars = len(wire_text or "") + max(0, int(additional_wire_chars))
    est_tokens = total_chars / chars_per_token if chars_per_token > 0 else 0.0
    in_usd = (est_tokens / 1000.0) * price_in
    out_usd = (
        reservation_for_max_tokens(output_limit_tokens)
        if isinstance(output_limit_tokens, (int, float)) and output_limit_tokens > 0
        else price_out
    )
    kb_margin_usd = _kb_rag_conservative_margin_usd() if kb_configured else 0.0
    return in_usd + out_usd + kb_margin_usd


def _has_recognized_authorization(data: dict) -> bool:
    """I2/A1 (MAIN-ENTSCHEIDUNG A1, PLAN-CRITIC F7): erkennt EXPLIZITE
    Autorisierung in `lab.status.json` -- entweder (a) ein sichtbar
    gesetztes providerfreies Testprofil (`write_test_profile`, zentral in
    der gemeinsamen Testinfrastruktur, `regressions/helpers_p2r.py:Rig`)
    ODER (b) eine ausdruecklich eingerichtete Betreiber-Live-/
    Budgetfreigabe (`lab.runner.LabRunner.start()` schreibt IMMER
    `max_turns`/`max_seconds`/`max_usd`, alle drei Pflichtfelder von
    `LabBudget` -- ein expliziter Operator-Start ZAEHLT bereits als
    Live-/Budgetfreigabe). KEIN Typ-Sniffing auf Driver/Fake-Adapter --
    reine Namens-/Feldpruefung derselben Datei, providerfrei."""
    if data.get("provider_free") is True:
        return True
    # Q04-Fix (PLAN-CRITIC/MAIN-ENTSCHEIDUNG, Test 04): ein vorhandenes
    # Limitfeld zaehlt nur als Autorisierung, wenn es ein ECHTER endlicher
    # Zahlenwert ist -- `{"max_usd": NaN}` ist strukturell KEINE gueltige
    # Freigabe (fail-closed statt "not None" ueber `NaN` durchzuwinken).
    return any(_is_finite_number(data.get(k)) for k in ("max_turns", "max_seconds", "max_usd"))


def write_test_profile(
    run_dir: str | Path, *, max_turns: int | None = None, max_seconds: float | None = None,
    max_usd: float | None = None,
) -> None:
    """I2/A1 (MAIN-ENTSCHEIDUNG A1, PLAN-CRITIC A1): EXPLIZITER, sichtbarer
    Setup-Aufruf fuer ein kontrolliertes providerfreies Testprofil --
    zentral in der gemeinsamen Testinfrastruktur aufgerufen
    (`regressions/helpers_p2r.py:Rig.ui`), KEIN Typ-Sniffing auf
    Fake-Adapter/Loopback (verboten, hebelt die synthetic-Hintertuer-
    Invariante aus). Schreibt `lab.status.json` (dieselbe Datei, die
    `lab.runner.LabRunner` fuer eine echte Betreiberfreigabe schreibt) mit
    `provider_free=True`. Ohne Budgetobergrenzen (Default `None`) bleibt
    die Requestzahl technisch unbegrenzt -- identisch zum bisherigen
    Verhalten OHNE `lab.status.json` (nur die Autorisierung selbst wird
    jetzt explizit belegt statt implizit aus Abwesenheit gefolgert, I2
    fail-closed). Ueberschreibt bewusst NICHT bereits vorhandene
    turns_used/usd_spent-Zaehler (Resume-vertraeglich, A1-Konsistenz)."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    status_path = _status_path(run_dir)
    data: dict = {}
    if status_path.exists():
        try:
            data = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("running", True)
    data.setdefault("pid", None)
    data.setdefault("turns_used", 0)
    data.setdefault("seconds_elapsed", 0.0)
    data.setdefault("usd_spent", 0.0)
    data.setdefault("stop_requested", False)
    data.setdefault("stop_reason", None)
    data.setdefault("usd_unknown_turns", 0)
    data["provider_free"] = True
    if max_turns is not None:
        data["max_turns"] = max_turns
    if max_seconds is not None:
        data["max_seconds"] = max_seconds
    if max_usd is not None:
        data["max_usd"] = max_usd
    _atomic_write_json(status_path, data)


class OperatorBudgetAlreadyGrantedError(RuntimeError):
    """s. `grant_operator_budget`-Docstring."""


class OperatorBudgetCorruptedStatusError(RuntimeError):
    """R4-02-Fix (01_GENERAL_REVIEW.md R4-02, 02_NACHZUG_AUFTRAG.md Block
    B): eine VORHANDENE, aber beschaedigte/unlesbare `lab.status.json`
    (kaputtes JSON ODER kein Objekt) wird von `grant_operator_budget` NICHT
    stillschweigend als leeres Profil mit auf 0 zurueckgesetzten Zaehlern
    behandelt -- ein moeglicher vorheriger Verbrauchsstand (turns_used/
    usd_spent/usd_unknown_turns) darf nicht unbemerkt verschwinden. Der
    Aufrufer (TUI) muss diesen Zustand sichtbar melden, OHNE zu schreiben;
    ein ECHTES erstmaliges Fehlen der Datei bleibt davon unberuehrt (dieser
    Fall synthetisiert weiterhin ganz normal ein frisches Profil, s.
    unten)."""


def grant_operator_budget(
    run_dir: str | Path, *, max_turns: int, max_seconds: float, max_usd: float | None = None,
    allow_overwrite: bool = False,
) -> None:
    """R3-06 (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261118-r3): die normale
    Bedienoberflaeche (TUI) muss eine Betreiber-Live-/Budgetfreigabe
    HERSTELLEN koennen, ohne `lab.status.json` von Hand anzulegen UND ohne
    eine echte Cloud-/API-Route als `provider_free` zu kennzeichnen (das
    Feld ist ausschliesslich fuer kontrollierte Test-Doubles reserviert,
    s. `write_test_profile`). Schreibt dieselbe Autorisierungsform, die
    `lab.runner.LabRunner.start()` fuer einen headless Lauf schreiben
    wuerde (Variante (b) in `_has_recognized_authorization`: `max_turns`/
    `max_seconds`/`max_usd`), OHNE dessen Singleton-Lock-/Laufschleifen-
    Semantik zu uebernehmen -- eine interaktive TUI-Session ist kein
    Lab-Lauf, sondern treibt `record_turn_usage` direkt (s. Moduldoc oben).

    Ueberschreibt bewusst NICHT bereits vorhandene turns_used/usd_spent-
    Zaehler (Resume-vertraeglich, wie `write_test_profile`). Ist BEREITS
    eine Betreibergrenze gesetzt (`max_turns`/`max_seconds`/`max_usd` schon
    vorhanden), wird NICHTS geaendert, es sei denn `allow_overwrite=True`
    wird explizit gesetzt -- das verhindert ein heimliches Hochsetzen einer
    bestehenden Grenze durch einen erneuten Aufruf mit anderen Werten; der
    Aufrufer (TUI) muss ein Hochsetzen separat und sichtbar bestaetigen
    lassen."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    status_path = _status_path(run_dir)
    data: dict = {}
    if status_path.exists():
        # R4-02-Fix: eine VORHANDENE, aber beschaedigte/unlesbare Datei ist
        # NICHT dasselbe wie ein ECHTES erstmaliges Fehlen -- vorher wurde
        # beides identisch zu `data = {}` kollabiert, wodurch ein etwaiger
        # vorheriger Verbrauchsstand (turns_used/usd_spent) beim naechsten
        # Schreiben stillschweigend auf 0 zurueckfiel ("als leeres Profil
        # reparieren"). Fail-closed: sichtbar halten statt synthetisieren.
        try:
            data = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OperatorBudgetCorruptedStatusError(
                f"'{status_path}' ist vorhanden, aber beschaedigt/nicht lesbar "
                f"({exc.__class__.__name__}: {exc}) -- KEIN automatisches Zuruecksetzen auf ein "
                "leeres Profil mit Null-Zaehlern (ein moeglicher vorheriger Verbrauchsstand "
                "bliebe sonst stillschweigend verloren). Datei pruefen/sichern, bevor eine neue "
                "Betreibergrenze gesetzt wird."
            ) from exc
        if not isinstance(data, dict):
            raise OperatorBudgetCorruptedStatusError(
                f"'{status_path}' hat keine gueltige Objektstruktur (kein JSON-Objekt) -- KEIN "
                "automatisches Zuruecksetzen auf ein leeres Profil mit Null-Zaehlern."
            )
    if not allow_overwrite and any(
        _is_finite_number(data.get(k)) for k in ("max_turns", "max_seconds", "max_usd")
    ):
        raise OperatorBudgetAlreadyGrantedError(
            "lab.status.json hat bereits eine Betreibergrenze -- grant_operator_budget() "
            "ueberschreibt die NICHT implizit (allow_overwrite=True explizit setzen, falls "
            "das Hochsetzen tatsaechlich gewollt und vom Betreiber sichtbar bestaetigt ist)."
        )
    data.setdefault("running", True)
    data.setdefault("pid", None)
    data.setdefault("turns_used", 0)
    data.setdefault("seconds_elapsed", 0.0)
    data.setdefault("usd_spent", 0.0)
    data.setdefault("stop_requested", False)
    data.setdefault("stop_reason", None)
    data.setdefault("usd_unknown_turns", 0)
    data["max_turns"] = max_turns
    data["max_seconds"] = max_seconds
    if max_usd is not None:
        data["max_usd"] = max_usd
    _atomic_write_json(status_path, data)


def read_admission_block(
    run_dir: str | Path, reserved_usd: float | None = None, *,
    output_bound_known: bool = True, route: str | None = None, dollar_billed: bool = True,
    table_id: str | None = None,
) -> tuple[bool, str | None]:
    """Vor JEDEM Modellrequest aufzurufen (I1 Plan §1 Punkt 7). Liefert
    `(blocked, reason)`.

    I2/A1-Fix (MAIN-ENTSCHEIDUNG, PLAN-CRITIC F5/F7, Case 04): FAIL-CLOSED
    -- fehlende ODER kaputte `lab.status.json` heisst ab jetzt KEINE
    Freigabe (`(True, reason)`), NICHT mehr '(False, None), keine
    Einschraenkung' (der alte Zustand liess einen echten Persona-HTTP- UND
    GM-Request durch, obwohl weder ein providerfreies Testprofil noch eine
    Betreiber-Live-/Budgetfreigabe existierte). Eine Anfrage ist nur mit
    EXPLIZITER Autorisierung zulaessig: (a) ein sichtbar gesetztes
    providerfreies Testprofil (`write_test_profile`) ODER (b) eine
    ausdruecklich eingerichtete Betreiber-Live-/Budgetfreigabe
    (`lab.runner.LabRunner.start()`) -- s. `_has_recognized_authorization`.
    Toolisolation (I3 `check_isolation`) ersetzt diese Freigabe NIE (auch
    ein isolierter CLI-Call verbraucht Kontingent).

    W2-Ergaenzung (F..., Test 04/05): `reserved_usd` ist eine optionale,
    ANFRAGEBEZOGENE Vor-Versand-Reservierung (s. `reservation_for_request`)
    -- der Aufrufer, der die konkrete Route/Konfiguration der naechsten
    Anfrage kennt, kann eine praezisere Schaetzung als die Pauschale
    liefern. Ohne Angabe (Default `None`) bleibt die Pauschalreservierung
    (ein `price_out` je unbekannter Anfrage) unveraendert erhalten.

    Q07-Fix (PLAN-CRITIC/MAIN-ENTSCHEIDUNG, bindend): `output_bound_known`
    (s. `reservation_for_request`) -- `False` heisst "dieser Treiber hat
    UEBERHAUPT KEIN Mittel, seine Ausgabemenge zu begrenzen" (Hybrid-CLI-
    Profil ohne Tokenparameter). Ist DANN zusaetzlich ein hartes `max_usd`
    konfiguriert, wird die Anfrage abgelehnt -- eine fehlende Grenze darf
    unter einer harten Dollarobergrenze NICHT stillschweigend als 0
    behandelt werden (Hybrid DARF weiterhin ueber Kontingent-/Request-/
    Zeitgrenzen ohne erfundenen API-Dollar laufen, 03 §4).

    Q03-Fix (PLAN-CRITIC F5/Auflage, MAIN-ENTSCHEIDUNG bestaetigt): `route`
    (optional, die tatsaechliche Zieladresse dieser konkreten Anfrage) wird
    NUR unter einer providerfreien Testprofil-Autorisierung (`provider_free
    =True`) geprueft -- ein solches Profil gibt NUR kontrollierte Loopback-
    Antwort-/Prozessdoubles frei, niemals eine beliebige konfigurierte
    externe Route. Eine echte Betreiber-Live-/Budgetfreigabe ist davon nicht
    betroffen (eigener, hier nicht beruehrter Live-Vertrag).

    G2b-Ergaenzung (Headless-/Lab-Lobbydurchstich, Bau-GO 2026-09-27,
    ANSCHLUSSPLAN-HEADLESS.md ERGAENZUNG 2): `dollar_billed` (Default `True`,
    unveraendertes Verhalten fuer alle bestehenden Aufrufer) -- `False`
    bedeutet "dieser KONKRETE Request laeuft ueber eine CLI-/Abo-Rolle mit
    eigenen Turn-/Zeit-/Kontingentgrenzen und UNBEKANNTER Quota (H-E), NICHT
    ueber ein abgerechnetes API". `turns_used`/`seconds_elapsed`/
    `wall_deadline`/`stop_requested` gaten UNVERAENDERT fuer JEDE Rolle --
    NUR der Q07-Output-Bound-Zwang UND die `usd_spent`/`max_usd`-Pruefung
    werden fuer `dollar_billed=False` uebersprungen. Ohne diese Trennung
    wuerde ein fuer die GM-Rolle (H08: "GM weiterhin Loopback-HTTP", IMMER
    dollarbegrenzt) benoetigtes hartes `max_usd` unter Hybrid JEDE
    CLI-Personaanfrage blockieren (`PersonaClaudeCodeDriver`/
    `ClaudeCodeConfig` traegt kein `max_tokens`-Feld, also
    `output_bound_known=False` -- Q07 wuerde sonst faelschlich JEDE
    Nicht-API-Rolle als 'unbegrenzt ausgebender Treiber' ablehnen, obwohl sie
    strukturell gar kein Dollarbudget verbraucht). Der Aufrufer bestimmt
    `dollar_billed` je Request aus dem TATSAECHLICH verwendeten Treiber
    (`getattr(driver, 'is_dollar_billed', True)`, s. `core.runtime.
    SectionRuntime._admitted_decision`/`core.lobby_service.
    request_admitted_decision`) -- die GM-Rolle selbst setzt es nicht
    explizit (Default `True` trifft bereits zu, `GmOwuiTransport` hat keinen
    solchen Marker und ist IMMER dollarbegrenzt)."""
    run_dir = Path(run_dir)

    stop_path = _stop_flag_path(run_dir)
    if stop_path.exists():
        try:
            data = json.loads(stop_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        return True, data.get("reason") or "Lab-Stop aktiv (persistiert)"

    # ZR-BETREIBER O2 (2026-11-03): zusaetzlich zum run-weiten `lab.stop` den
    # tisch-adressierten Stop pruefen, wenn der Aufrufer die konkrete
    # `table_id` kennt (`core.runtime._check_gate` reicht `self.table.
    # table_id` durch). Additive Grenze -- gilt UNABHAENGIG von einer
    # vorhandenen Betreiber-Live-/Budgetfreigabe, genau wie `lab.stop`.
    if table_id is not None:
        table_blocked, table_reason = read_table_stop(run_dir, table_id)
        if table_blocked:
            # ZR-BETREIBER R2 F3b (2026-11-04): Hat der Abschluss den
            # gemeinsamen Entscheid gewonnen (`plan_committed`, Point-of-no-
            # Return passiert), darf der Table-Stop die auf den RESTABSCHLUSS
            # (Reflexion/Finalisierung GENAU dieses gebundenen Abschnitts)
            # begrenzten Gate-Grenzen nicht mehr blockieren -- sonst bliebe der
            # bereits committete Abschnitt dauerhaft unvollendbar. Neue Runden
            # laufen ueber eine neue table_id/Section (eigener Entscheid-Slot)
            # bzw. sind durch den schliessenden Tisch gesperrt. Der run-weite
            # `lab.stop` und die `stop_requested`/Budget-Gates (unten) bleiben
            # unberuehrt -- nur dieser tisch-adressierte Stop wird fuer den
            # Restabschluss freigegeben.
            decision = read_table_decision(run_dir, table_id)
            if not (isinstance(decision, dict) and decision.get("decision") == "plan_committed"):
                return True, table_reason

    status_path = _status_path(run_dir)
    if not status_path.exists():
        return True, (
            "Keine lab.status.json vorhanden -- weder providerfreies Testprofil noch "
            "Betreiber-Live-/Budgetfreigabe (I2 fail-closed, A1)."
        )
    try:
        data = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True, "lab.status.json beschaedigt/nicht lesbar -- keine Freigabe (I2 fail-closed, A1)."

    if not isinstance(data, dict) or not _has_recognized_authorization(data):
        return True, (
            "lab.status.json ohne erkennbares Autorisierungsprofil (weder provider_free=True "
            "noch max_turns/max_seconds/max_usd als endliche Zahl) -- keine Freigabe "
            "(I2 fail-closed, A1)."
        )

    if route is not None and data.get("provider_free") is True and not _route_is_controlled(route):
        return True, (
            f"Providerfreies Testprofil autorisiert keine externe Route ({route!r}) -- nur "
            f"kontrollierte Test-Doubles/Loopback-Routen sind gedeckt (I2 Q03, A1)."
        )

    # Q04-Fix (PLAN-CRITIC/MAIN-ENTSCHEIDUNG, Test 04): jedes vorhandene
    # Zaehler-/Limitfeld muss ein ECHTER endlicher Zahlenwert sein -- ein
    # beschaedigter/nicht-numerischer Wert (NaN, falscher Typ, ...) gilt als
    # kaputter Zustand (fail-closed), NICHT als "keine Grenze"/gueltiger
    # Zaehler.
    for counter_key in ("turns_used", "seconds_elapsed", "usd_spent"):
        if counter_key in data and not _is_finite_number(data.get(counter_key)):
            return True, (
                f"lab.status.json: {counter_key} kein gueltiger endlicher Zahlenwert -- "
                f"beschaedigter Zustand, keine Freigabe (I2 fail-closed, Q04)."
            )
    for limit_key in ("max_turns", "max_seconds", "max_usd", "wall_deadline"):
        if data.get(limit_key) is not None and not _is_finite_number(data.get(limit_key)):
            return True, (
                f"lab.status.json: {limit_key} kein gueltiger endlicher Zahlenwert -- "
                f"beschaedigter Zustand, keine Freigabe (I2 fail-closed, Q04)."
            )

    turns_used = data.get("turns_used", 0)
    seconds_elapsed = data.get("seconds_elapsed", 0.0)
    usd_spent = data.get("usd_spent", 0.0)
    max_turns = data.get("max_turns")
    max_seconds = data.get("max_seconds")
    max_usd = data.get("max_usd")
    wall_deadline = data.get("wall_deadline")

    if max_turns is not None and turns_used >= max_turns:
        return True, f"max_turns erreicht ({max_turns}, frisch von Platte)"
    if max_seconds is not None and seconds_elapsed >= max_seconds:
        return True, f"max_seconds erreicht ({max_seconds}, frisch von Platte)"
    # G2b (Bau-GO 2026-09-27): der Q07-Output-Bound-Zwang UND die
    # `usd_spent`/`max_usd`-Pruefung gelten NUR fuer dollarbepflichtete
    # Rollen (Default `True`, unveraendert fuer alle Aufrufer ohne diesen
    # Parameter, unveraenderte relative Pruefreihenfolge zu max_turns/
    # max_seconds) -- s. Docstring oben. `wall_deadline`/`stop_requested`
    # bleiben UNVERAENDERT fuer JEDE Rolle wirksam (weiter unten).
    if dollar_billed and max_usd is not None and not output_bound_known:
        return True, (
            "Kein durchsetzbares Ausgabe-/Gesamtlimit fuer diesen Treiber ermittelbar "
            f"(z.B. Hybrid-CLI-Profil ohne Tokenparameter) UND hartes max_usd ({max_usd}) "
            "konfiguriert -- fehlende Grenze wird NICHT als 0 behandelt, Anfrage abgelehnt "
            "(I2 Q07, A1)."
        )
    if dollar_billed and max_usd is not None:
        if usd_spent >= max_usd:
            return True, f"max_usd erreicht ({max_usd}, frisch von Platte)"
        # A1 (WEGKARTE §6/§7 Plan-Critic-Auflage, R12-Restintegrationsfix):
        # Vor-Versand-Reservierung MIT DEMSELBEN `_synthetic_prices()`-Tarif
        # wie die Nachher-Verbuchung fuer unbekannte Kosten
        # (`compute_turn_usd`/`record_turn_usage`) -- sonst driften Vor- und
        # Nachher-Schaetzung auseinander. Wuerde eine konservativ geschaetzte
        # naechste Anfrage (unbekannte Kosten) die Obergrenze ueberschreiten,
        # wird SIE GAR NICHT ERST GESENDET (Test 12: `gm.calls<=1`).
        #
        # W2-Fix (F..., Test 04): eine vom Aufrufer mitgegebene
        # ANFRAGEBEZOGENE Reservierung (`reserved_usd`, s.
        # `reservation_for_driver`) ersetzt die Pauschale, wenn bekannt --
        # eine konfigurierte Ausgabeobergrenze von z.B. 10000 Tokens kostet
        # im schlimmsten Fall spuerbar mehr als die pauschale Ein-Turn-
        # Schaetzung und darf die Anfrage NICHT unter der Pauschale
        # durchrutschen lassen.
        if reserved_usd is None:
            _, price_out = _synthetic_prices()
            reserved_usd = price_out
        if usd_spent + reserved_usd > max_usd:
            return True, (
                f"Vor-Versand-Reservierung: naechste Anfrage (konservativ {reserved_usd} USD, "
                f"gleicher Tarif wie record_turn_usage) wuerde max_usd ({max_usd}) "
                f"ueberschreiten — frisch von Platte."
            )
    # F2-Fix (Critic-Nacharbeit, Bau-GO 2026-09-27, ANSCHLUSSPLAN-HEADLESS.md
    # Entscheidung 4: "Stop + Deadline werden vor JEDEM Request frisch
    # geprueft ... NICHT NUR ZWISCHEN ZWEI FENSTERN"): `wall_deadline`
    # (`lab.runner.LabRunner.start()` schreibt sie EINMAL als ABSOLUTEN
    # `time.time()`-Wert aus `--max-wall-seconds`, s. `LabStatus.
    # wall_deadline`-Docstring) wird HIER -- am tatsaechlichen Gate vor
    # JEDEM Persona-/GM-/Reflexions-/Initiative-/Consent-Request -- frisch
    # von der Platte geprueft. Vorher lebte diese Grenze NUR als lokale
    # `time.monotonic()`-Variable in `lab.cli._run_controller`s eigener
    # Fensterschleife und wirkte deshalb erst NACH einem bereits laufenden,
    # ggf. sehr langsamen Request des aktuellen Fensters.
    if wall_deadline is not None and time.time() >= wall_deadline:
        return True, (
            f"reale Laufzeitgrenze (Wall-Clock) erreicht (Deadline {wall_deadline}, "
            "frisch von Platte, H-E)."
        )
    if data.get("stop_requested"):
        return True, data.get("stop_reason") or "Lab-Budget erschoepft (persistiert)"
    return False, None


def record_turn_usage(
    run_dir: str | Path, seconds: float, usd: float | None, *, require_authority: bool = False,
    once_request_id: str | None = None, count_turn: bool = True,
    booked_reservation_id: str | None = None, booked_reservation_usd: float | None = None,
) -> None:
    """Nach einem ECHTEN GM-Turn aufzurufen (`core/runtime.py:submit`, ueber
    `request_ledger.begin()`). Rein dateibasiert (A1-Konsistenz).

    G1-Fix (MAIN-KORREKTUR I2-Reservierungsabschluss 2026-09-24, REVIEW-
    RESERVIERUNGSABSCHLUSS.md §4 Fall 02): `require_authority=True` (von
    `request_ledger.begin()`, dem einzigen buchungspflichtigen
    Reservierungsweg, IMMER gesetzt) macht eine fehlende `lab.status.json`
    zu einem ECHTEN Fehler statt eines stillen No-op -- der vorgelagerte
    Gatecheck (`read_admission_block`) hat zu diesem Zeitpunkt bereits ein
    gueltiges Profil verlangt/gelesen; verschwindet die Datei GENAU an
    dieser Stelle (z.B. externe Loeschung), darf `begin()` keinen scheinbar
    versandbereiten Auftrag (`state=sent`) liefern -- der Aufrufer erreicht
    sonst den tatsaechlichen GM-/Persona-Transport, OBWOHL keine
    Reservierung gebucht wurde. `require_authority=False` (Default) bleibt
    fuer einen etwaigen zukuenftigen reinen Offline-Telemetrie-Aufrufer
    OHNE vorgelagertes Gate ein legitimer No-op -- alle aktuellen Aufrufer
    liegen aber ausschliesslich in `request_ledger` (buchungspflichtige
    Reservierungs-/Settlement-/K-Rebook-Topup-Wege) und setzen immer
    `require_authority=True`.

    B-Fix (MAIN-KORREKTUR I2-Nacharbeit 2026-09-24, REVIEW-BUCHUNGSGRENZEN.md
    §4 Fall 04): ein Read-/Parsefehler einer VORHANDENEN `lab.status.json`
    ist KEIN No-op, sondern propagiert ungefangen an den Aufrufer
    (`request_ledger.begin()`, s. dessen Docstring) -- ein Reservierungs-
    Lesefehler darf `begin()` keinen scheinbar versandbereiten Auftrag
    (`state=sent`) liefern lassen, sonst erreicht der Aufrufer den
    tatsaechlichen GM-/Persona-Transport, OBWOHL keine Reservierung gebucht
    wurde.

    A9/D4 (WEGKARTE §8, Vertrag 03 §6 "In-flight Kosten konservativ
    beruecksichtigen"): `usd=None` ("unknown", s. `compute_turn_usd`) wird
    NICHT als 0.0 verbucht -- fuer die Budget-PRUEFUNG (`max_usd`) zaehlt
    stattdessen konservativ der synthetische Completion-Tarif fuer eine
    Referenzmenge Output-Tokens (kein Unterlaufen der Obergrenze durch
    unbeobachtbare Kosten); `usd_unknown_turns` macht die Schaetzung
    getrennt sichtbar (kein stiller "0.0 USD"-Bluff).

    REC-2-Idempotenz (Vera-BLOCKER 2026-11-23): `once_request_id` (nur von
    `request_ledger.commit_authorized_retry` gesetzt) bindet die Buchung an
    eine request-id und schreibt Pruefung+Buchung+Marke in EINEM atomaren
    `lab.status.json`-Write (`booked_reservation_request_ids`, analog
    `record_usd_delta`s `reconciled_request_ids`). Steht die ID bereits in
    der Liste, ist der Aufruf ein No-op -- ein Absturz GENAU ZWISCHEN dieser
    Buchung und dem `state="sent"`-Write in `commit_authorized_retry`
    (Record bleibt `reserved`, Budget ist schon gebucht) fuehrt beim
    deterministischen Caller-Retry NICHT zu einer zweiten Buchung. Der
    regulaere `begin()`-Weg setzt `once_request_id` NICHT (jeder Aufruf
    traegt eine frische Zufalls-id und bucht genau einmal; ein Absturz dort
    fuehrt zu einer kontrollierten Pause des Callers, nicht zu einem
    Re-Commit derselben id)."""
    run_dir = Path(run_dir)
    status_path = _status_path(run_dir)
    if not status_path.exists():
        if require_authority:
            raise FileNotFoundError(
                f"lab.status.json fehlt bei {status_path} -- eine buchungspflichtige "
                "Reservierung (request_ledger.begin) verlangt bereits bestehende Autoritaet "
                "(G1 fail-closed, kein stiller Offline-No-op im Requestweg, REVIEW-"
                "RESERVIERUNGSABSCHLUSS.md §4 Fall 02)."
            )
        return
    data = json.loads(status_path.read_text(encoding="utf-8"))
    if once_request_id is not None:
        booked = data.get("booked_reservation_request_ids")
        if not isinstance(booked, list):
            booked = []
        if once_request_id in booked:
            return
        booked.append(once_request_id)
        data["booked_reservation_request_ids"] = booked
    # K (PR #3317-Nachzug r2, RECOVERY_REVIEW.md §3 "monetaere Korrektur
    # zaehlt einen weiteren Turn"): eine REINE Geldnachbuchung (K-Rebook-
    # Topup) ist KEIN neuer Modellversuch -- `count_turn=False` haelt den
    # Turnzaehler korrekt (ein Original + ein Child = zwei Turns, die
    # Betragskorrektur dazwischen zaehlt nicht). Reservierung/Settlement
    # (Default `count_turn=True`) bleiben unveraendert.
    if count_turn:
        data["turns_used"] = data.get("turns_used", 0) + 1
    data["seconds_elapsed"] = data.get("seconds_elapsed", 0.0) + seconds
    if usd is None:
        data["usd_unknown_turns"] = data.get("usd_unknown_turns", 0) + 1
        _, price_out = _synthetic_prices()
        data["usd_spent"] = data.get("usd_spent", 0.0) + price_out
    else:
        data["usd_spent"] = data.get("usd_spent", 0.0) + usd
    # K (PR #3317-Nachzug r2, RECOVERY_REVIEW.md §3 "den tatsaechlich
    # nachgebuchten Betrag/aktuellen Buchungsstand an den Child binden"): der
    # KUMULATIVE gebuchte Reservebetrag je request-id wird ATOMAR mit der
    # Buchung in `lab.status.json` festgehalten (parallel zur bestehenden
    # `booked_reservation_request_ids`-Liste -- derselbe statusseitige
    # Buchungsnachweis, jetzt mit Betrag). `commit_authorized_retry` rechnet
    # eine Nachbuchung gegen DIESEN autoritativen, crashfesten Stand statt
    # gegen die ggf. nach einem Crash veraltete `reserved_usd` des Records --
    # so entsteht nach jedem Crash nur die noch fehlende Verpflichtung, und
    # der Record behauptet keine ungebookte Basis. Keine neue Budgetengine.
    if booked_reservation_id is not None and booked_reservation_usd is not None:
        booked_usd_map = data.get("reservation_booked_usd")
        if not isinstance(booked_usd_map, dict):
            booked_usd_map = {}
        booked_usd_map[booked_reservation_id] = booked_reservation_usd
        data["reservation_booked_usd"] = booked_usd_map
    _atomic_write_json(status_path, data)


def is_reservation_booked(run_dir: str | Path, once_request_id: str) -> bool:
    """REC-2/R3 (PR #3317-Nachzug 2026-11-23, RECOVERY_REVIEW R3): rein lesende
    Pruefung, ob die EINMALIGE Retry-Reservierung `once_request_id` in
    `lab.status.json` BEREITS gebucht wurde (`booked_reservation_request_ids`,
    s. `record_turn_usage`). `core.request_ledger.commit_authorized_retry` nutzt
    dies, um einen crashfesten Wiedereintritt (Record noch `reserved`, Buchung
    aber schon erfolgt) zu erkennen und die bereits gebuchten Versandparameter
    NICHT mit frisch berechneten (ggf. hoeheren) Werten zu ueberschreiben --
    sonst rechnete `finish_received` das spaetere Delta gegen eine nie gebuchte
    hoehere `reserved_usd`-Basis und unterschlueg den bereits gebuchten Betrag.

    Fail-closed: eine fehlende/nicht lesbare/nicht parsebare `lab.status.json`
    propagiert ungefangen (analog `record_turn_usage(require_authority=True)`) --
    der Aufrufer darf bei unklarer Buchungsautoritaet KEINE frischen
    Versandparameter in den Record schreiben. Rein lesend, kein Write."""
    status_path = _status_path(Path(run_dir))
    data = json.loads(status_path.read_text(encoding="utf-8"))
    booked = data.get("booked_reservation_request_ids")
    return isinstance(booked, list) and once_request_id in booked


def booked_reservation_amount(run_dir: str | Path, request_id: str) -> float | None:
    """K (PR #3317-Nachzug r2, RECOVERY_REVIEW.md §3): rein lesender Zugriff
    auf den KUMULATIVEN, crashfest in `lab.status.json` festgehaltenen
    gebuchten Reservebetrag fuer `request_id` (`reservation_booked_usd`, s.
    `record_turn_usage`). `None`, wenn kein Eintrag existiert (z.B. ein vor
    diesem Feld gebuchter Altrecord) -- der Aufrufer faellt dann auf den
    bisherigen record-basierten Vergleich zurueck (Rueckwaertskompatibilitaet,
    kein erfundener Nullstand). Fail-closed wie `is_reservation_booked`: eine
    fehlende/unlesbare Statusdatei propagiert ungefangen. Rein lesend."""
    status_path = _status_path(Path(run_dir))
    data = json.loads(status_path.read_text(encoding="utf-8"))
    booked_usd_map = data.get("reservation_booked_usd")
    if not isinstance(booked_usd_map, dict):
        return None
    value = booked_usd_map.get(request_id)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def record_usd_delta(run_dir: str | Path, request_id: str, delta: float) -> None:
    """E5 (Auflage 5, MAIN-ENTSCHEIDUNG I2-Nachzug GM-Weg) + B1 (MAIN-
    KORREKTUR I2-Nacharbeit 2026-09-24, REVIEW-I2.md §3): bucht eine
    NACHTRAEGLICHE, VORZEICHENBEHAFTETE Korrektur, wenn der real via
    `compute_turn_usd` ermittelte Betrag von der VOR dem Versand committeten
    Reservierung abweicht (`core.request_ledger.finish_received`/
    `settle_received`) -- rein additiv auf `usd_spent`, OHNE `turns_used`
    erneut zu erhoehen (der Turn wurde bereits in `begin()`/
    `record_turn_usage` gezaehlt, kein Doppel-Anrechnen).

    BUDGET-NACHZUG (2026-11-30, Eigenschaft 2 "nur unverbuchte moegliche
    Belastung bleibt reserviert"): `delta` ist seit diesem Nachzug NICHT mehr
    garantiert positiv -- der Aufrufer ruft dies jetzt fuer JEDES bekannte
    `real_usd` auf (`real_usd - reserved_usd`), auch wenn `real_usd <
    reserved_usd` (zuverlaessig bekannte GUENSTIGERE Kosten). Ein negatives
    Delta gibt GENAU den unverbrauchten Reserveanteil DIESER EINEN Anfrage
    frei -- niemals mehr, weil `delta` aus der je-Request gebuchten
    `reserved_usd` abgeleitet ist, nie aus dem kumulierten `usd_spent`.
    Case 05 (Antwortverlust/`real_usd is None`) bleibt UNVERAENDERT: der
    Aufrufer berechnet dann gar kein Delta (`real_usd is None`), diese
    Funktion wird fuer solche Faelle nicht aufgerufen -- konservativ
    weiterhin reserviert, keine Freigabe auf Hoffnung.

    Schutz gegen `usd_spent`-Unterlauf: das Ergebnis wird auf `0.0` als
    Untergrenze geklemmt (s.u.). Mathematisch sollte dieser Fall nicht
    eintreten (jede Reservierung wurde ueber `record_turn_usage` bereits
    additiv in `usd_spent` gebucht, ein Delta gibt hoechstens denselben
    Betrag wieder frei), die Klemme ist eine zusaetzliche defensive
    Absicherung gegen einen beschaedigten/fremd manipulierten Stand, keine
    erwartete Betriebsbedingung.

    No-op NUR in zwei EXPLIZIT legitimen Faellen: (1) `not delta` -- es gibt
    gar nichts zu buchen; (2) `request_id` steht bereits in
    `reconciled_request_ids` -- das Delta wurde nachweislich schon
    angewandt (Idempotenz, s.u.). Fehlende/nicht lesbare/ungueltige
    `lab.status.json` bei OFFENEM Delta ist KEIN dritter No-op-Fall mehr
    (A-Fix, MAIN-KORREKTUR I2-Nacharbeit 2026-09-24, REVIEW-BUCHUNGSGRENZEN.md
    §3 Fall 02: die fehlende Buchungsautoritaet ist kein erfolgreicher
    Abschluss -- das fruehere `if not status_path.exists(): return` liess
    `finish_received` faelschlich `state=accounted` setzen, OBWOHL das reale
    Delta nie gebucht wurde). JEDER Fehler beim Lesen/Schreiben von
    `lab.status.json` (fehlende Datei, `OSError`, `json.JSONDecodeError`)
    propagiert deshalb ungefangen an den Aufrufer -- `status_path.
    read_text()` wirft von selbst `FileNotFoundError` (eine `OSError`-
    Unterklasse), kein expliziter `exists()`-Vorabcheck mehr noetig. Der
    Aufrufer (`finish_received`) faengt diese Ausnahme NICHT ab -- der
    Requestdatensatz bleibt dadurch ehrlich `received` (offen), bis ein
    Retry (frischer Prozess/erneuter Aufruf, dieselbe `request_id`) das
    Delta tatsaechlich bucht (keine Doppelzaehlung, da `reconciled_
    request_ids` den Retry bereits vor einer zweiten Buchung schuetzt).

    B1-Fix: der Aufrufer (`finish_received`) berechnet `delta` bei JEDEM
    Aufruf (auch einem Retry nach Prozessabsturz/-neustart fuer DIESELBE
    `request_id`) neu aus dem stabilen, bereits geladenen Requestdatensatz --
    OHNE selbst zu wissen, ob dieses Delta bereits angewandt wurde. DIESE
    Funktion ist deshalb die alleinige Idempotenz-Instanz: sie prueft+bucht+
    markiert `request_id` als angewandt in EINEM einzigen ATOMAREN
    Schreibvorgang auf `lab.status.json` (`LabStatus.reconciled_request_ids`,
    R2: Temp-Datei + `os.replace`, s. `_atomic_write_json`) -- ein Absturz
    VOR diesem Write (Fall 02, REVIEW-I2.md §3) hinterlaesst weder eine
    Buchung noch eine Markierung (Retry bucht real nach, da der propagierte
    Fehler `finish_received` daran hindert, `accounted` zu setzen); ein
    Absturz NACH diesem Write, aber vor dem naechsten `_write_request`-
    Aufruf in `finish_received` (Fall 03), hinterlaesst BEIDES bereits
    konsistent (Retry erkennt `request_id` bereits in
    `reconciled_request_ids` und bucht nicht doppelt). Ein gewoehnlicher
    Teilschreibfehler WAEHREND dieses Writes zerstoert dank R2 nicht mehr
    den zuletzt gueltigen Stand (`_atomic_write_json` laesst `path` bei
    einem Fehler unveraendert) -- es gibt kein Fenster, in dem eine
    Markierung ohne die zugehoerige Buchung (oder umgekehrt) bestehen
    bleiben kann, weil beides in derselben atomaren Operation passiert."""
    if not delta:
        return
    run_dir = Path(run_dir)
    status_path = _status_path(run_dir)
    data = json.loads(status_path.read_text(encoding="utf-8"))
    reconciled = data.get("reconciled_request_ids")
    if not isinstance(reconciled, list):
        reconciled = []
    if request_id in reconciled:
        return
    new_usd_spent = data.get("usd_spent", 0.0) + delta
    data["usd_spent"] = new_usd_spent if new_usd_spent > 0.0 else 0.0
    reconciled.append(request_id)
    data["reconciled_request_ids"] = reconciled
    _atomic_write_json(status_path, data)


def add_seconds(run_dir: str | Path, request_id: str, seconds: float) -> None:
    """I2-Nachzug (`core/request_ledger.py`): reine Latenz-Nachtragung NACH
    Abschluss eines Requests, dessen Turn-/USD-Verbrauch bereits VOR dem
    Versand ueber `record_turn_usage` committet wurde (Case 05: Reservierung
    passiert VOR dem Request, nicht erst nach einer Antwort) -- vermeidet
    ein zweites `turns_used`/`usd_spent`-Anrechnen fuer DIESELBE Anfrage
    (Auflage 6, kein Doppel-Anrechnen).

    G3-Fix (MAIN-KORREKTUR I2-Reservierungsabschluss 2026-09-24, REVIEW-
    RESERVIERUNGSABSCHLUSS.md §4 Fall 04/05): KEIN stiller No-op mehr bei
    fehlender/nicht lesbarer/ungueltiger `lab.status.json` -- der einzige
    Aufrufer (`request_ledger.finish_received`/`finish_error`) ruft diese
    Funktion erst NACH einem bereits erfolgreich autorisierten `begin()`
    auf (das seit dem G1-Fix `require_authority=True` verlangt); eine
    anschliessend verschwundene/kaputte Datei ist deshalb kein legitimer
    Offline-Fall mehr, sondern ein Fehlerzustand -- Lese-/Parsefehler
    propagieren ungefangen an den Aufrufer (analog `record_usd_delta`,
    `status_path.read_text()` wirft von selbst `FileNotFoundError`, eine
    `OSError`-Unterklasse). `finish_received` faengt das NICHT ab: der
    Requestdatensatz bleibt ehrlich `received` (offen) statt faelschlich
    `accounted` mit `seconds_elapsed=0` (Fall 04).

    `request_id`-Deduplizierung (Fall 05): dieselbe Idempotenz-Idee wie
    `record_usd_delta`s `reconciled_request_ids`, aber in einer EIGENEN
    Liste (`reconciled_seconds_request_ids`) -- Zeit- und Geld-Wirkung
    sind unabhaengige Effekte DESSELBEN Requests und duerfen sich beim
    Dedup-Marker nicht gegenseitig blockieren (ein Retry, bei dem nur die
    Geld-Buchung bereits angewandt war, muss die Zeit trotzdem noch genau
    einmal nachtragen, und umgekehrt). Ein Retry NACH einem Fehler vor dem
    finalen Requestmarker (dieselbe `request_id`, derselbe `seconds`-Wert)
    findet die ID bereits in `reconciled_seconds_request_ids` und laesst
    `seconds_elapsed` unveraendert (Fall 05: bleibt bei 2, wird nicht 4)."""
    if not seconds:
        return
    run_dir = Path(run_dir)
    status_path = _status_path(run_dir)
    data = json.loads(status_path.read_text(encoding="utf-8"))
    applied = data.get("reconciled_seconds_request_ids")
    if not isinstance(applied, list):
        applied = []
    if request_id in applied:
        return
    data["seconds_elapsed"] = data.get("seconds_elapsed", 0.0) + seconds
    applied.append(request_id)
    data["reconciled_seconds_request_ids"] = applied
    _atomic_write_json(status_path, data)
