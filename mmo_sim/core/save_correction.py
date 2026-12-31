#!/usr/bin/env python3
"""
mmo_sim/core/save_correction.py — persistente, request-gebundene,
wiederaufnehmbare SL-Korrekturschleife + realer Gruppenabschluss (R12-
Savegate, W44/W48-Slice, 01_AUFTRAG_SAVEGATE.md §B/§C/§D).

Generische Staging-/Repair-Orchestrierung (SCOPE.json semantic_constraints.
core: "generic staging/repair orchestration/request-bound calls; no
project-specific JSON field names in neutral storage; existing owner/run/
section/generation/claim/reflection guards preserved"). ZEITRISS-spezifisches
Wissen (Korrekturnachricht/Drift-Erkennung) kommt ausschliesslich aus
`domain.zeitriss.save_correction` (`save_correction_domain` unten) und aus
dem vom Aufrufer übergebenen `harvest_extractor` -- dieses Modul kennt
weder "wallet" noch "campaign.mode".

Zustandsmaschine je Korrekturdatensatz (01_AUFTRAG_SAVEGATE.md §C):

    validating -> correction_pending -> correction_received -> (erneut
    validating, bis akzeptiert ODER Budget erschöpft) -> adopted
                                                        -> hold / aborted

R4-STARTFRESH (Owner-Vertrag, 2026-10-28 -- ueberschreibt die fruehere §C-
Formulierung "kein kuenstlicher Erfolg", die ein General-Drift war): der
Save-Gate ist BEST-EFFORT. Pro Chrononaut gibt die KI-SL bis zu
`MAX_ADDITIONAL_REQUESTS` Nachbesserungen aus. Bleiben danach noch Schema-
Imperfektionen, nimmt die App den MAXIMAL-KONFORMEN Kandidaten (= die
waehrend der Schleife beobachtete Antwort mit den WENIGSTEN Strukturfehlern,
s. `update_best_candidate`) und schliesst den Abschnitt ab -- ehrlich als
`best_effort=True` geflaggt (KEIN Fake-DONE, s. `mark_adopted`/`store.
complete_section`). Das gilt sowohl fuer den Einzelfigurpfad
(`pursue_single_figure_correction`s `attempt_budget_exhausted`-Zweig, bereits
bestehend, s. `core.creation_service.run_admitted_creation_dialog` ->
`onboarding.complete_with_save_best_effort`) ALS AUCH -- NEU, dieser Fix --
fuer den GRUPPENPFAD (`pursue_group_save_correction`s erschoepfter-Budget-
Zweig unten). Ein per `detect_unjustified_drift` abgelehnter Kandidat bleibt
in BEIDEN Pfaden terminal HOLD (KEIN best-effort) -- Drift ist kein Schema-/
Kompatibilitaetsfehler, sondern ein inhaltlicher Vertrauensbruch.

RECONCILIATION-V3 (Owner-/Lead-Entscheidung, 2026-10-29, verfeinert
RECONCILIATION-V2): Prinzip -- SAVECOMPAT = Wert-/Form-/Typ-Reparatur
(Wallet-Zahl->balance, CU-currency-Entfernung, modellgestuetzte
Typkorrektur ueber `core.compat_load_service.build_compat_repair_fn`); JEDER
dieser Fehler hat einen deterministisch ODER per SL ableitbaren KORREKTEN
Einzelwert. Best-Effort im Gruppenpfad = NUR fuer strukturelle Cap-
Ueberlaeufe (`maxItems`/`minItems`, z.B. zu viele `continuity.
shared_echoes`/`npc_roster`-Eintraege) -- kein korrekter Einzelwert, die SL
prunt das beim naechsten Laden/Speichern selbst (s. `has_residual_
structural_cap_overflow`/`STRUCTURAL_CAP_OVERFLOW_CHECKS`). Der Diskriminator
wendet ZUERST dieselbe deterministische Wallet-Projektion an, die `core.
compat_load_service.build_compat_repair_fn`s `_repair` als ERSTEN,
kostenlosen Schritt faehrt (ein reiner Wallet-Fall zaehlt dadurch GAR NICHT
erst als 'Rest'), und prueft DANACH, ob der best-konforme Kandidat noch
MINDESTENS einen `maxItems`/`minItems`-Fehler traegt (`any(...)`, nicht
"ausschliesslich diese Klasse"). Trifft das zu -> Best-Effort. Sonst (schon
wallet-projiziert gueltig, ODER Rest-Fehler sind Typ-/Wert-/required-/enum-
Fehler ohne Cap-Ueberlauf) -> KEIN Best-Effort, der bestehende Zwei-Prozess-
Compat-Ladeweg (`_write_compat_export_on_exhaustion` -> `core.save_
compatibility.attempt_compat_load`) bleibt die ALLEINIGE Bruecke. Die
Pruefung erfolgt SYNCHRON an der Erschoepfungsstelle (`pursue_group_save_
correction`, kein zusaetzlicher Transportaufruf -- die Wallet-Projektion ist
reine, lokale Funktion; ein echter modellgestuetzter Reparaturversuch
findet hier NICHT statt, der bleibt dem spaeteren Compat-Ladeweg
vorbehalten).

Persistiert unter `run_dir/save_corrections/<repair_key>.json`, atomar über
dieselbe Hilfsfunktion wie `lab.status.json`/`request_ledger`
(`core.admission._atomic_write_json` -- `request_ledger.py` importiert sie
bereits genauso, `admission.py` bleibt dabei unverändert/byteggleich). Der
Versuchszähler (`attempts_used`) wird VOR jedem Versand erhöht+persistiert
("jede gesendete Nachricht zählt, auch ohne passende Antwort") und NIE aus
einem neuen Kandidaten-/Originalhash auf 0 zurückgesetzt -- `load_or_init_
record` gibt einen bereits vorhandenen Datensatz UNVERÄNDERT zurück
(restart-fest, s. `repair_key`-Ableitung in `domain.zeitriss.save_correction`).

Der eigentliche Versand (`send_correction_turn`) ist EXAKT derselbe
Requestweg wie jeder andere Modellschritt (`core.creation_service.
run_admitted_creation_dialog`-Muster): Admission-Gate frisch von Platte,
body-basierte Reservierung, `request_ledger.begin`/`finish_received`/
`finish_error`, UND die bestehende crash-sichere Wiederaufnahme über
`find_durable_result`/`find_answered_without_text`/`settle_received` --
kein 'direkt Transport + später Journal'."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import recovery_ops
from . import request_ledger, store
from . import _save_correction_window as _window
from . import save_compatibility as save_compatibility_core
from ..adapters.base import ProviderQuotaPausedError
from .admission import _atomic_write_json, read_admission_block, reservation_for_wire_text
from ..domain.zeitriss import save_correction as save_correction_domain
from ..domain.zeitriss import save_compatibility as save_compatibility_domain

STATE_VALIDATING = "validating"
STATE_CORRECTION_PENDING = "correction_pending"
STATE_CORRECTION_RECEIVED = "correction_received"
STATE_ADOPTED = "adopted"
STATE_HOLD = "hold"
STATE_ABORTED = "aborted"
# R12-W73 (01_AUFTRAG_SAVEGATE.md §C/§D-Nachzug, Invarianten 1/3/4/5):
# NICHT terminal -- s. `mark_window_paused` unten/Modul-Helfer
# `_save_correction_window.py`. Ein NACHWEISLICH unversandter Deadline-vor-
# Versand-Block (`admission_blocked:` + exakter Wall-Clock-Marker, Slot
# ohne JEDEN Ledger-Datensatz) landet hier statt in `STATE_HOLD` -- derselbe
# Slot (`attempts_used` unveraendert) wird beim naechsten Aufruf regulaer
# erneut versucht, OHNE `STATE_VALIDATING`/`begin_attempt` (kein Inkrement).
STATE_WINDOW_PAUSED = "window_paused"

ROLE_CREATION = save_correction_domain.ROLE_CREATION
ROLE_GROUP = save_correction_domain.ROLE_GROUP
MAX_ADDITIONAL_REQUESTS = save_correction_domain.MAX_ADDITIONAL_REQUESTS


# ─────────────────────────── Persistenz (Zustand/Zähler) ───────────────────


def _records_dir(run_dir: str | Path) -> Path:
    d = Path(run_dir) / "save_corrections"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _record_filename(repair_key: str) -> str:
    """Nur der physische Dateiname fuer `repair_key` (OHNE Verzeichnis) --
    ENAMETOOLONG-Fix 20261218: ein group-`repair_key`
    (`domain.zeitriss.save_correction.group_repair_key`) ist bei einem
    realen Fuenfertisch bis zu ~374 Byte lang, `.replace("/", "_")` allein
    begrenzt die Laenge nicht (s. `store.bounded_filename`). Separat
    aufrufbar, damit `recovery_ops._read_save_correction_record_strict`
    GENAU DENSELBEN Namen fuer ihre Symlink-Sicherheitspruefung berechnen
    kann, BEVOR `_record_path` (via `_records_dir`s `mkdir(exist_ok=True)`)
    irgendeinen Seiteneffekt ausloest."""
    return store.bounded_filename(
        kind="save_correction_record", identity=(repair_key,), natural_stem=repair_key, suffix=".json",
    )


def _record_path(run_dir: str | Path, repair_key: str) -> Path:
    return _records_dir(run_dir) / _record_filename(repair_key)


def _record_path_for_write(run_dir: str | Path, repair_key: str) -> Path:
    # REWORK r4 (Finding 3): `resolve_for_mutation` statt des reinen Digest-
    # Namens, NUR fuer den tatsaechlichen Schreibziel-Aufruf (`_write_record`
    # unten) -- ein bereits bestehender natuerlicher Alt-Record im Kompat-
    # Fenster `(200, 255]` wird fortgeschrieben statt dupliziert (s.
    # Fix-Spec Finding 3). `_record_path` selbst bleibt der reine,
    # zustandslose Digest-/Natural-Namensbuilder (von vielen bestehenden
    # Tests als reine Namensberechnung genutzt) -- NUR der Schreibzugriff
    # wird mutationsbewusst.
    return store.resolve_for_mutation(
        _records_dir(run_dir), kind="save_correction_record", identity=(repair_key,),
        natural_stem=repair_key, suffix=".json",
    )


def _record_filename_for_read(run_dir: str | Path, repair_key: str) -> str:
    """REWORK r2 (ENAMETOOLONG-Fix 20261218, Befund 1 -- Kompat-Fenster
    `(200, 255]` Byte): LESENDES Pendant zu `_record_filename`. Bevorzugt
    den neuen bounded-Namen, faellt aber auf den ALTEN natuerlichen Namen
    zurueck, wenn der bounded-Pfad (noch) nicht existiert, der natuerliche
    Name jedoch <=255 Byte lang ist UND tatsaechlich existiert -- ein VOR
    diesem Fix unter dem alten Schema erfolgreich geschriebener Datensatz
    (moeglich fuer `natural_stem` zwischen 201 und 234 Byte, s. `store.
    bounded_filename`s Budget-Begruendung: `_atomic_write_json`s Temp-Suffix
    erlaubte bis 234 Byte natuerlichen Namen) wird dadurch GEFUNDEN statt
    faelschlich als 'nicht vorhanden' behandelt (sonst Rundenzaehler-Reset/
    doppelter Versand -- Verletzung der Invarianten 3/5 der Fix-Spec)."""
    return store.resolve_for_read(
        _records_dir(run_dir), kind="save_correction_record", identity=(repair_key,),
        natural_stem=repair_key, suffix=".json",
    ).name


def _record_path_for_read(run_dir: str | Path, repair_key: str) -> Path:
    return _records_dir(run_dir) / _record_filename_for_read(run_dir, repair_key)


def load_record(run_dir: str | Path, repair_key: str) -> dict | None:
    p = _record_path_for_read(run_dir, repair_key)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _write_record(run_dir: str | Path, repair_key: str, data: dict) -> None:
    _atomic_write_json(_record_path_for_write(run_dir, repair_key), data)


#: R12-W74 (F02 Entwurfs-/Original-Bindung): Sentinel fuer "dieser optionale
#: Originalentwurf-Parameter wurde vom Aufrufer GAR NICHT angegeben" --
#: unterscheidbar von einem bewusst uebergebenen `None` (z.B. der
#: Mehrdeutigkeitskonflikt-Zweig in `pursue_single_figure_correction`, der
#: `current_block=None` fuehrt und das GENAU SO persistiert haben will).
_UNSET_ORIGINAL_BLOCK = object()

#: R12-W75 (F02-PROVENANCE): Sentinel fuer "die positive Legacy-Herkunfts-
#: pruefung in `_verify_legacy_provenance` hat ABGELEHNT" -- unterscheidbar
#: von einem tatsaechlich verifizierten Baseline-Block (immer ein `dict`,
#: NIE `None`: ohne einen wohldefinierten Block gibt es keine Drift-
#: Baseline, s. dort).
_LEGACY_PROVENANCE_REJECTED = object()


def load_or_init_record(
    run_dir: str | Path, repair_key: str, *, persona_key: str, char_id: str, operation_key: str,
    table_id: str | None = None, section_id: str | None = None, generation: int | None = None,
    errors: list[str] | None = None, original_block: dict | None = None,
    expected_prev_ref_by_member: dict[str, dict | None] | None = None,
    require_hq: bool = False,
) -> dict:
    """Restart-fest (01_AUFTRAG_SAVEGATE.md §C): existiert für `repair_key`
    bereits ein Datensatz, wird er UNVERÄNDERT zurückgegeben -- insbesondere
    bleibt `attempts_used` erhalten, unabhängig davon, mit welchem
    (ggf. neuen) Kandidaten/Originalhash dieser Aufruf erfolgt. NUR beim
    allerersten Aufruf für `repair_key` wird ein frischer Datensatz
    (`attempts_used=0`) angelegt+persistiert.

    R12-W74 (F02 Entwurfs-/Original-Bindung): `original_block` (additiv,
    Default `None`, bestehende direkte Aufrufer -- z.B. `test_r12_window_
    hold_*.py` -- bleiben unveraendert) wird NUR bei dieser ALLERERSTEN
    Anlage als `"bound_block"` mitpersistiert -- der dauerhaft an diesen
    Pausenrecord gebundene Originalentwurf, gegen den ein spaeterer Resume
    Drift misst, STATT gegen einen (evtl. ausgetauschten) aktuellen
    Caller-Kandidaten (s. `pursue_single_figure_correction`). Ein bereits
    vorhandener Datensatz behaelt sein `bound_block` unveraendert (dieselbe
    Restart-Festigkeit wie `attempts_used`).

    F1-NACHZUG (ZR-R9-PR3316-PREMERGE-NACHZUG-20261122, GROUP-REVIEW.md F1):
    `expected_prev_ref_by_member` (additiv, Default `None`, bestehende direkte
    Aufrufer bleiben unveraendert) wird GENAUSO wie `bound_block` NUR bei der
    allerersten Anlage als `"bound_prev_ref_by_member"` mitpersistiert -- der
    dauerhaft an diese Korrekturrunde gebundene ORIGINAL-Snapshot (alle
    Tischmitglieder), gegen den ein spaeterer Resume (`has_unfinished_group_
    round`/`has_resumable_group_hold`) die Generationserwartung bindet, STATT
    einen beim Resume frisch gelesenen (potenziell schon gedrifteten) Current
    zu uebernehmen. Ein bereits vorhandener Datensatz behaelt seine eigene
    Bindung unveraendert.

    F2-R-NACHZUG (ZR-R9-PR3316-HQ-RESUME-NACHZUG-20261123): `require_hq`
    (additiv, Default `False`, bestehende direkte Aufrufer bleiben
    unveraendert) wird GENAUSO wie `expected_prev_ref_by_member` NUR bei der
    allerersten Anlage als `"bound_require_hq"` mitpersistiert -- die
    dauerhaft an dieses Mitgliedsrecord gebundene PRE-SEND-HQ-Pflicht, gegen
    die ein spaeterer Resume (`pursue_group_save_correction`s Eintritt) die
    Policy wiederherstellt, STATT den beim Resume hereingereichten Default
    `False` zu uebernehmen. Ein bereits vorhandener Datensatz behaelt seine
    eigene Bindung unveraendert."""
    existing = load_record(run_dir, repair_key)
    if existing is not None:
        return existing
    data = {
        "repair_key": repair_key, "persona_key": persona_key, "char_id": char_id,
        "operation_key": operation_key, "table_id": table_id, "section_id": section_id,
        "generation": generation, "errors": list(errors or []),
        "attempts_used": 0, "state": STATE_VALIDATING,
        "created_ts": time.time(), "updated_ts": time.time(),
        "last_request_id": None, "last_reason": None,
        "bound_block": original_block,
        "bound_prev_ref_by_member": expected_prev_ref_by_member,
        "bound_require_hq": require_hq,
    }
    _write_record(run_dir, repair_key, data)
    return data


def attempts_exhausted(record: dict, max_attempts: int = MAX_ADDITIONAL_REQUESTS) -> bool:
    """`attempts_used >= max_attempts`.

    R4-STARTFRESH (Owner-Vertrag, Revert von FIX3): die vormalige FIX3-
    Zusatzkorrektur ("`record['recovery_extra_attempts']` hebt die Schwelle
    an") ist entfernt -- der Owner-Vertrag ist best-effort NACH den
    bestehenden `MAX_ADDITIONAL_REQUESTS` Versuchen (s. `pursue_single_
    figure_correction`s `attempt_budget_exhausted`-Zweig/`pursue_group_save_
    correction`s best-effort-Abschluss unten), NICHT "mehr Versuche
    zulassen". `MAX_RECOVERY_EXTRA_ATTEMPTS` existiert deshalb nicht mehr."""
    return record.get("attempts_used", 0) >= max_attempts


def begin_attempt(
    run_dir: str | Path, repair_key: str, *, original_block=_UNSET_ORIGINAL_BLOCK,
    consume_fresh_resend_grant: bool = False,
) -> dict:
    """Erhöht den Versuchszähler SOFORT und persistiert ihn, BEVOR die
    Nachricht tatsächlich gesendet wird -- "jede gesendete Nachricht zählt,
    auch ohne passende Antwort" (01_AUFTRAG_SAVEGATE.md §C). Muss NACH
    `load_or_init_record` für denselben `repair_key` aufgerufen worden sein.

    R12-W74 (F02 Entwurfs-/Original-Bindung): `original_block` (additiv,
    Default der private `_UNSET_ORIGINAL_BLOCK`-Sentinel -- bestehende
    direkte Aufrufer, z.B. `test_r12_window_hold_*.py`, lassen `bound_block`
    dadurch unveraendert) stempelt bei ANGABE (auch `None`, der
    Mehrdeutigkeitskonflikt-Fall) den fuer DIESEN NEUEN Versuchs-Slot
    gueltigen Baseline-Entwurf durabel in den Datensatz -- ueberlebt einen
    Crash GENAU zwischen diesem Aufruf und der Antwortauswertung, sodass ein
    Resume (`pursue_single_figure_correction`) denselben Baseline-Entwurf
    wiederfindet, STATT den (evtl. zwischenzeitlich ausgetauschten)
    `candidate_block`-Parameter eines spaeteren Aufrufs zu uebernehmen.

    ZR-PLAYTEST-ANSCHLUSS-20261125 (Linus-Fix, G1-Nachzug): `consume_fresh_
    resend_grant` (additiv, KEYWORD-ONLY, Default `False` -- JEDER bestehende
    Aufrufer bleibt bytegleich) klappt `fresh_resend_grant_pending` auf
    `False` und `fresh_resend_grant_consumed` auf `True`, ATOMAR in
    DERSELBEN Persistenz wie der Attemptzaehler. Nur der Gruppenpfad
    (`pursue_group_save_correction`) uebergibt hier `True`, und NUR fuer
    einen Kandidaten, dessen Datensatz GENAU JETZT (dieser `begin_attempt`-
    Aufruf oeffnet den physischen Sendeversuch) den von `authorize_
    transport_error_fresh_resend` gesetzten, noch unverbrauchten
    `fresh_resend_grant_pending` traegt -- der Versand selbst (`send_
    correction_turn`) kann DANACH noch admission-/transportseitig
    scheitern, OHNE dass dieser Flag zurueckgesetzt wird (bewusst: ein
    nachweislich NIE physisch versandter Block, s. `mark_window_paused`/
    `quota_paused`-Zweig, verbraucht weder Attemptbudget noch diesen
    Marker erneut -- derselbe bereits verbrauchte Marker bleibt fuer den
    Resume einfach bestehen, kein zweites Mal gesetzt)."""
    record = load_record(run_dir, repair_key)
    if record is None:
        raise ValueError(f"kein Korrekturdatensatz für repair_key={repair_key!r} -- load_or_init_record zuerst.")
    record = dict(record)
    record["attempts_used"] = record.get("attempts_used", 0) + 1
    record["state"] = STATE_CORRECTION_PENDING
    if original_block is not _UNSET_ORIGINAL_BLOCK:
        record["bound_block"] = original_block
    if consume_fresh_resend_grant:
        record["fresh_resend_grant_pending"] = False
        record["fresh_resend_grant_consumed"] = True
    record["updated_ts"] = time.time()
    _write_record(run_dir, repair_key, record)
    return record


def record_correction_received(run_dir: str | Path, repair_key: str, *, request_id: str | None) -> dict:
    record = dict(load_record(run_dir, repair_key))
    record["state"] = STATE_CORRECTION_RECEIVED
    record["last_request_id"] = request_id
    record["updated_ts"] = time.time()
    _write_record(run_dir, repair_key, record)
    return record


def mark_adopted(
    run_dir: str | Path, repair_key: str, *, adopted_block: dict | None = None, best_effort: bool = False,
) -> dict:
    """`adopted_block`, falls uebergeben, wird ATOMAR zusammen mit
    `state="adopted"` als neues internes Corrector-Metadatum persistiert
    (W53-SS7, 01_AUFTRAG_SAVEGATE.md §C-Bruecke "neue interne Corrector-
    Metadaten innerhalb der erlaubten save_correction-Mechanik sind
    zulaessig") -- ermoeglicht `pursue_group_save_correction`, einen bereits
    akzeptierten Block nach einem Absturz GENAU zwischen `_clear_open_round`
    und `store.complete_section` beim naechsten Aufruf aus DIESEM Datensatz
    zurueckzuspielen, statt ihn dauerhaft zu verlieren (s. dort).

    R4-STARTFRESH (Owner-Vertrag, additiv/OPTIONAL, Default `False` -- JEDER
    bestehende Aufrufer ohne dieses Keyword bleibt bytegleich): `best_effort
    =True` markiert ehrlich, dass `adopted_block` NICHT die volle Schema-/
    Bindungspruefung bestanden hat, sondern der waehrend der Korrekturschleife
    beobachtete, maximal-konforme (wenigste Strukturfehler, NICHT per
    `detect_unjustified_drift` abgelehnte) Kandidat ist (`pursue_group_save_
    correction`s erschoepfter-Budget-Zweig, s. dort) -- KEIN Fake-DONE, nur
    eine ehrliche Flagge im Korrekturdatensatz selbst."""
    record = dict(load_record(run_dir, repair_key))
    record["state"] = STATE_ADOPTED
    if adopted_block is not None:
        record["adopted_block"] = adopted_block
    if best_effort:
        record["best_effort"] = True
    record["updated_ts"] = time.time()
    _write_record(run_dir, repair_key, record)
    return record


def public_hold_reason(reason: str | None) -> str:
    """G03/SC15/SC17 (W54-Fix): oeffentliche, Terminal-/`print_fn`-sichere
    Kategorie fuer ein `CorrectionOutcome.reason`/`SendOutcome.reason` --
    NIE der rohe Text (kann `str(exc)` einer Fremdantwort/Transport-
    ausnahme sein, s. `send_correction_turn` unten). Reiner Durchreicher zu
    `domain.zeitriss.save_correction.public_hold_reason` (ZEITRISS-
    unabhaengige Kategorien waeren denkbar, aber die vorhandene
    Praefixkonvention -- `transport_error:`/`admission_blocked:`/... --
    gehoert bereits der Domainschicht, s. dort fuer die volle
    Kategorienliste/Begruendung)."""
    return save_correction_domain.public_hold_reason(reason)


def mark_hold(
    run_dir: str | Path, repair_key: str, *, reason: str, original_block=_UNSET_ORIGINAL_BLOCK,
) -> dict:
    """ZR3330-Save-Haertung:
    `original_block` (additiv, KEYWORD-ONLY, Default der private `_UNSET_
    ORIGINAL_BLOCK`-Sentinel -- JEDER bestehende Aufrufer ohne dieses
    Argument bleibt bytegleich) stempelt bei ANGABE (auch `None`) denselben
    `bound_block` wie `begin_attempt`/`load_or_init_record` -- der
    GRUPPENPFAD (`pursue_group_save_correction`s Drift-/stiller-Verlust-
    Fund) ruft bislang NIE `begin_attempt`/`load_or_init_record` MIT einem
    `original_block` auf (reiner Gegenwarts-Resume-Pfad, s. dort), wodurch
    `bound_block` fuer einen terminal gehaltenen Gruppendatensatz bisher
    IMMER `None` blieb -- ohne durabel gebundenen Referenzentwurf kann ein
    spaeterer, ausserhalb der Korrekturschleife eintreffender Kandidat
    (`domain.zeitriss.policy.ZeitrissHarvestValidator.validate_not_
    recurring_rejected_hold`) NICHT gegen dieselbe Ablehnung geprueft
    werden. Reiner additiver Zusatz-Write IN DEMSELBEN `_write_record`-
    Aufruf wie `state`/`last_reason` -- kein zweiter Schreibvorgang, kein
    neuer Crashspalt."""
    record = dict(load_record(run_dir, repair_key))
    record["state"] = STATE_HOLD
    record["last_reason"] = reason
    if original_block is not _UNSET_ORIGINAL_BLOCK:
        record["bound_block"] = original_block
    record["updated_ts"] = time.time()
    _write_record(run_dir, repair_key, record)
    return record


def update_best_candidate(run_dir: str | Path, repair_key: str, *, block: dict, error_count: int) -> dict:
    """R4-STARTFRESH (Owner-Vertrag, best-effort Gruppenabschluss, s.
    Moduldocstring-Nachtrag unten bei `pursue_group_save_correction`):
    persistiert je Korrekturdatensatz den bislang beobachteten, am wenigsten
    strukturfehlerhaften Kandidaten -- `error_count` ist IMMER
    `save_correction_domain.evaluate(block, char_id).structure.
    total_error_count` (0 bei einem vollstaendig schema-validen Block),
    NIE eine andere Fehlermetrik. Bei Gleichstand gewinnt der SPAETERE
    Aufruf (`<=`, nicht `<`) -- der chronologisch juengste Kandidat ist bei
    gleicher Fehlerzahl die naechstliegende/aktuellste Information.

    Der Aufrufer (`pursue_group_save_correction`) ruft dies NUR fuer einen
    tatsaechlich empfangenen, extrahierbaren, NICHT per `detect_
    unjustified_drift` abgelehnten Kandidaten auf -- ein gedrifteter oder
    nie empfangener/mehrdeutiger Kandidat darf hier NIE ankommen, sonst
    wuerde ein best-effort-Abschluss faelschlich auch fuer ein Mitglied
    ohne sauberen Einzelkandidaten moeglich. Reiner additiver
    Seitenzustand -- aendert NICHT `state`/`attempts_used`/`adopted_block`."""
    record = dict(load_record(run_dir, repair_key))
    current_best = record.get("best_candidate_error_count")
    if current_best is None or error_count <= current_best:
        record["best_candidate_block"] = block
        record["best_candidate_error_count"] = error_count
    record["updated_ts"] = time.time()
    _write_record(run_dir, repair_key, record)
    return record


#: RECONCILIATION-V3 (Owner-/Lead-Entscheidung, 2026-10-29): SAVECOMPAT
#: (Wert-/Form-/Typ-Reparatur -- Wallet-Zahl->balance, CU-currency-
#: Entfernung, modellgestuetzte Typkorrektur ueber `core.compat_load_
#: service`) deckt JEDEN Fehler ab, fuer den es einen deterministisch ODER
#: per SL ableitbaren KORREKTEN Einzelwert gibt. Best-Effort ist NUR fuer
#: die Fehlerklasse zustaendig, die SAVECOMPAT STRUKTURELL NICHT reparieren
#: kann: Cap-Ueberlaeufe (`maxItems`/`minItems` -- "zu viele Echos/NPCs",
#: kein korrekter Einzelwert, die SL prunt das beim naechsten Laden/
#: Speichern selbst).
STRUCTURAL_CAP_OVERFLOW_CHECKS = frozenset({"maxItems", "minItems"})


def has_residual_structural_cap_overflow(
    block: dict, expected_chrononaut_id: str, *, for_import: bool = False,
) -> bool:
    """RECONCILIATION-V3 (Owner-/Lead-Entscheidung, Verfeinerung des
    SAVECOMPAT-Vorrang-Diskriminators): wendet ZUERST dieselbe
    deterministische Wallet-Projektion an, die `core.compat_load_service.
    build_compat_repair_fn`s `_repair` als ERSTEN, kostenlosen Schritt
    faehrt (`domain.zeitriss.save_compatibility.project_wallets_in_block`)
    -- ein reiner Wallet-Fall (Zahl->balance, CU-currency-Entfernung) zaehlt
    dadurch GAR NICHT erst als 'Rest'. Prueft DANACH die verbleibenden
    Strukturfehler (`save_correction_domain.evaluate(...).structure.
    errors`, Feld `check`) auf MINDESTENS einen Treffer in
    `STRUCTURAL_CAP_OVERFLOW_CHECKS` -- `any(...)`, NICHT "ausschliesslich
    diese Klasse" (ein Kandidat mit `maxItems` PLUS einem weiteren Typfehler
    gilt ebenfalls als best-effort-faehig, s. Owner-Vorgabe).

    Liefert `False` (= KEIN Best-Effort, SAVECOMPAT bleibt zustaendig),
    wenn die Wallet-Projektion den Kandidaten bereits vollstaendig schema-
    gueltig macht (dann gibt es gar keinen Rest) ODER wenn die
    verbleibenden Fehler ALLE einer anderen Klasse angehoeren (Typ/
    required/enum/const/... -- SAVECOMPATs modellgestuetzte Reparaturbruecke,
    `core.compat_load_service.build_compat_repair_fn`, bleibt fuer DIESE
    Klasse zustaendig, auch wenn sie HIER am Erschoepfungspunkt noch keinen
    echten Reparaturversuch unternimmt -- der Zwei-Prozess-Compat-Ladeweg
    tut das spaeter).

    HAERTUNG (ZR-N2R-ANSCHLUSS-20261019-R4, PRODUCT-REVIEW.md §Haertung):
    liefert ebenfalls `False`, sobald `acceptance.binding_errors` NICHT
    leer ist -- ein `maxItems`/`minItems`-Treffer in `acceptance.structure.
    errors` allein darf einen tatsaechlich FALSCH GEBUNDENEN Envelope
    (falsche/fremde char_id-Bindung) NICHT best-effort-faehig machen, bloss
    weil er GLEICHZEITIG ueberlang ist. KEIN Umbau des Speichersystems --
    reiner zusaetzlicher Check auf dem bereits vorhandenen
    `AcceptanceResult` an genau diesem Annahmepunkt."""
    try:
        projection = save_compatibility_domain.project_wallets_in_block(block)
        projected_block = projection.canonical_candidate
    except TypeError:
        projected_block = block
    # Bei der Importvorschau gilt dieselbe Bindung wie für den normalen Ladeweg.
    acceptance = save_correction_domain.evaluate(projected_block, expected_chrononaut_id, for_import=for_import)
    if acceptance.accepted:
        return False
    if acceptance.binding_errors:
        return False
    return any(e.check in STRUCTURAL_CAP_OVERFLOW_CHECKS for e in acceptance.structure.errors)


def _drift_best_effort_allowed(best_block: dict) -> bool:
    """Ein allein durch textgleiche Kopien zu langer Notizbestand darf
    einen frischen, korrekten Entwurf beim Wiedereinstieg nicht verdraengen.
    Weder alte noch neu erzeugte Korrekturakten automatisch umschreiben."""
    return save_correction_domain.notes_cap_repair(best_block) is None


def resume_hold_via_structural_best_effort(
    run_dir: str | Path, repair_key: str, *, char_id: str, table_id: str, section_id: str,
) -> dict | None:
    """R7-01 Part C (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-R7 §02 C):
    enger, nachvollziehbarer Wiederaufnahmepfad fuer einen TERMINAL
    `STATE_HOLD`-Datensatz mit `last_reason="unjustified_semantic_drift"` --
    reicht das bereits VOR der gedrifteten Antwort driftfrei beobachtete
    `best_candidate_block` (s. `update_best_candidate`s P2-Registrierung VOR
    der ersten Nachbesserung) durch DENSELBEN bereits bestehenden Best-
    effort-Strukturvertrag (`has_residual_structural_cap_overflow` +
    `mark_adopted(best_effort=True)`), den `pursue_group_save_correction`s
    erschoepfter-Budget-Zweig bereits fuer NICHT-gedriftete Kandidaten
    verwendet (s. dort). Die tatsaechlich archivierte (gedriftete) Antwort
    selbst wird dabei NIE herangezogen oder nachtraeglich fuer gueltig
    erklaert -- NUR der zuvor unveraendert gebundene Entwurf.

    Eng ABSICHTLICH NUR fuer genau diese Kombination zulaessig (KEINE
    pauschale Entsperrung jedes `unjustified_semantic_drift`-Falls):
      - Datensatz existiert, `state == STATE_HOLD`, `last_reason ==
        "unjustified_semantic_drift"` -- jeder andere HOLD-Grund (Konflikt,
        Blockade, fremde Bindung, ...) bleibt UNVERAENDERT terminal.
      - Eigentuemer-/Figur-/Abschnittsbindung passt EXAKT: `char_id`/
        `table_id`/`section_id` des Datensatzes == der vom Aufrufer bereits
        gepruefte aktuelle Gruppenidentitaet (Provenienz-Check -- verhindert
        eine Wiederaufnahme unter falscher/fremder Bindung).
      - noch KEINE erfolgte Uebernahme (`adopted_block` ist noch nicht
        gesetzt) -- schliesst Doppel-Adoption/-Buchung aus.
      - ein tatsaechlich beobachteter `best_candidate_block` existiert UND
        besteht GENAU dieselbe Best-effort-Pruefung wie der bestehende
        erschoepfte-Budget-Pfad (nur ein reiner struktureller Cap-Ueberlauf,
        keine Identitaets-/Bindungsabweichung).

    Liefert bei erfolgreicher Wiederaufnahme den aktualisierten Datensatz
    (jetzt `state=adopted`, `best_effort=True`) -- der Aufrufer behandelt
    ihn danach ueber den bereits bestehenden `restored_from_adopted`-Zweig
    exakt wie jeden anderen zurueckgespielten Best-effort-Kandidaten, KEIN
    neuer Kontrollfluss dafuer. Liefert `None` (Datensatz bleibt dabei
    UNVERAENDERT, kein Teil-Write), sobald irgendeine der Bedingungen oben
    nicht zutrifft."""
    record = load_record(run_dir, repair_key)
    if record is None or record.get("state") != STATE_HOLD:
        return None
    if record.get("last_reason") != "unjustified_semantic_drift":
        return None
    if (
        record.get("char_id") != char_id
        or record.get("table_id") != table_id
        or record.get("section_id") != section_id
    ):
        return None
    if record.get("adopted_block") is not None:
        return None
    best_block = record.get("best_candidate_block")
    if best_block is None:
        return None
    if not has_residual_structural_cap_overflow(best_block, char_id):
        return None
    if not _drift_best_effort_allowed(best_block):
        return None
    return mark_adopted(run_dir, repair_key, adopted_block=best_block, best_effort=True)


#: ZR-R8-LIVESYNC-PALIMPSEST-20261119-R1 Stage I (M7-Save-Fix): derselbe
#: interne Praefix, den `send_correction_turn`s generischer
#: `except Exception`-Zweig (s.o., `reason=f"transport_error:{exc}"`) in
#: `mark_hold`s `last_reason` schreibt, UND den `domain.zeitriss.
#: save_correction._REASON_PREFIX_CATEGORY` auf die oeffentliche Kategorie
#: `transport_error_after_attempt` abbildet. Modulkonstante statt
#: wiederholtem Literal, damit Guard hier und Pruefung in Tests/anderen
#: Aufrufern denselben String teilen.
TRANSPORT_ERROR_REASON_PREFIX = "transport_error:"


#: ZR-PLAYTEST-ANSCHLUSS-20261125 (Linus-Fix, G1-Nachzug): terminaler
#: `last_reason`, sobald der EINE physische Versand, den eine Freigabe von
#: `authorize_transport_error_fresh_resend` erlaubt hat, tatsaechlich
#: verbraucht wurde UND dabei kein annehmbarer persoenlicher Save
#: ankam (weiterhin fehlend, HQ-Verstoss oder nicht akzeptiert -- s.
#: `pursue_group_save_correction`s Antwortverarbeitung). Bewusst OHNE das
#: `TRANSPORT_ERROR_REASON_PREFIX`/`"unjustified_semantic_drift"`: keiner
#: der beiden bestehenden `resume_hold_via_*_best_effort`-Pfade und KEIN
#: zweiter Aufruf von `authorize_transport_error_fresh_resend` (s. dessen
#: `fresh_resend_grant_consumed`-Guard) darf diesen Datensatz je wieder
#: automatisch sendefaehig machen -- "ein spaeterer weiterer Versuch
#: braucht einen passenden NEUEN bewussten Produktentscheid", nicht eine
#: wiederholte Bedienung desselben Menuepunkts.
FRESH_RESEND_GRANT_EXHAUSTED_REASON = "fresh_resend_grant_exhausted:single_authorized_resend_already_used"


def resume_hold_via_transport_error_best_effort(
    run_dir: str | Path, repair_key: str, *, char_id: str, table_id: str, section_id: str,
) -> dict | None:
    """ZR-R8-LIVESYNC-PALIMPSEST-20261119-R1 Stage I (M7-Save-Fix): enger,
    zu `resume_hold_via_structural_best_effort` (s.o.) analoger
    Wiederaufnahmepfad -- GLEICHE Vorbedingungen, GLEICHER Best-effort-
    Strukturvertrag (`has_residual_structural_cap_overflow` +
    `mark_adopted(best_effort=True)`), NUR die terminale `last_reason`-
    Bedingung unterscheidet sich: hier `last_reason` beginnt mit
    `TRANSPORT_ERROR_REASON_PREFIX` (= derselbe interne Praefix, den
    `send_correction_turn`s generischer `except Exception`-Zweig fuer JEDEN
    Transportfehler nach einem tatsaechlich unternommenen Sendeversuch
    schreibt, oeffentlich kategorisiert als `transport_error_after_attempt`)
    statt `"unjustified_semantic_drift"`.

    Ursache (belegt, s. I-A-Report): ein `send_correction_turn`-Versand fuer
    EINE grosse Gruppen-Korrekturantwort kann am client-seitigen Transport-
    Timeout (`OWUIChat`-Default 420s x 3 Versuche, `MMO_SIM_GM_TRANSPORT_
    TIMEOUT` unkonfiguriert) scheitern, OHNE dass das Modell je geantwortet
    hat (`find_durable_result`s Praedikat `error is None AND result_text is
    not None` schliesst einen solchen Datensatz bewusst aus -- korrektes
    Verhalten, keine stillschweigende Wiederverwendung eines Fehlschlags).
    `update_best_candidate` hat VOR diesem Sendeversuch bereits die zuvor
    tatsaechlich empfangene (nicht aus dem fehlgeschlagenen Versand
    stammende) Antwort als `best_candidate_block` registriert -- ein
    tatsaechlich beobachteter, NIE per Drift abgelehnter Kandidat, der
    GENAUSO wie der Drift-Fall oben best-effort-faehig sein kann, wenn seine
    einzigen Restfehler reine Cap-Ueberlaeufe sind.

    Dieselben Schutzbedingungen wie oben (siehe dortige Docstring-Punkte 2-4
    fuer die vollstaendige Begruendung jeder Bedingung):
      - Datensatz existiert, `state == STATE_HOLD`, `last_reason` beginnt
        mit `TRANSPORT_ERROR_REASON_PREFIX` -- jeder andere HOLD-Grund
        bleibt UNVERAENDERT terminal (insbesondere `unjustified_semantic_
        drift` bleibt exklusiv bei der Funktion oben).
      - Eigentuemer-/Figur-/Abschnittsbindung passt EXAKT (`char_id`/
        `table_id`/`section_id`).
      - noch KEINE erfolgte Uebernahme (`adopted_block is None`) --
        schliesst Doppel-Adoption/-Buchung aus (idempotent: ein zweiter
        Aufruf fuer denselben Datensatz liefert `None`, weil `adopted_block`
        dann bereits gesetzt ist).
      - ein tatsaechlich beobachteter `best_candidate_block` existiert UND
        besteht `has_residual_structural_cap_overflow` (nur Cap-Ueberlaeufe,
        keine Bindungsfehler).

    Liefert bei erfolgreicher Wiederaufnahme den aktualisierten Datensatz
    (jetzt `state=adopted`, `best_effort=True`) -- der Aufrufer behandelt
    ihn danach ueber denselben bereits bestehenden `restored_from_adopted`-
    Zweig wie jeden anderen Best-effort-Kandidaten (s. `pursue_group_save_
    correction`, kein neuer Kontrollfluss dafuer noetig). Liefert `None`
    (Datensatz bleibt UNVERAENDERT), sobald irgendeine Bedingung oben nicht
    zutrifft."""
    record = load_record(run_dir, repair_key)
    if record is None or record.get("state") != STATE_HOLD:
        return None
    last_reason = record.get("last_reason")
    if not isinstance(last_reason, str) or not last_reason.startswith(TRANSPORT_ERROR_REASON_PREFIX):
        return None
    if (
        record.get("char_id") != char_id
        or record.get("table_id") != table_id
        or record.get("section_id") != section_id
    ):
        return None
    if record.get("adopted_block") is not None:
        return None
    best_block = record.get("best_candidate_block")
    if best_block is None:
        return None
    if not has_residual_structural_cap_overflow(best_block, char_id):
        return None
    return mark_adopted(run_dir, repair_key, adopted_block=best_block, best_effort=True)


def authorize_transport_error_fresh_resend(
    run_dir: str | Path, repair_key: str, *, char_id: str, table_id: str, section_id: str,
    max_attempts: int = MAX_ADDITIONAL_REQUESTS,
) -> dict | None:
    """ZR-PLAYTEST-ANSCHLUSS-20261125 (Linus-Fix): bedienbarer, NUR vom
    Betreiber/Spielleiter ausgeloester Recoverypfad fuer GENAU den
    `transport_error:`-HOLD, fuer den weder `resume_hold_via_transport_
    error_best_effort` NOCH `resume_hold_via_structural_best_effort` je
    greifen -- weil KEIN `best_candidate_block` existiert (das Mitglied war
    bei JEDEM bisherigen Versand vollstaendig abwesend, s. `pursue_group_
    save_correction`s `update_best_candidate`-Aufruf: der setzt NUR, wenn
    `original_block is not None`). Ohne diesen Pfad bleibt ein solcher
    Datensatz TERMINAL HOLD -- die beiden bestehenden Best-effort-Funktionen
    liefern `best_block is None -> return None`, und der normale Re-Send-
    Zweig in `pursue_group_save_correction` sendet nur fuer `state==
    STATE_VALIDATING` (ein terminaler `STATE_HOLD` wird dort NIE automatisch
    zurueckgesetzt, s. Modulkommentar/Docstring dort).

    NICHT automatisch: diese Funktion wird NIRGENDS innerhalb von
    `pursue_group_save_correction` selbst aufgerufen (anders als die beiden
    bestehenden `resume_hold_via_*_best_effort`-Funktionen) -- NUR ein
    expliziter Betreiber-Aufrufer (TUI-Menue, s. `ui.tui.TuiSession._offer_
    group_save_transport_resend_menu`) darf sie erreichen. Macht selbst
    KEINEN Modellaufruf: setzt NUR `state` von `STATE_HOLD` zurueck auf
    `STATE_VALIDATING` -- derselbe Normalzustand, den `pursue_group_save_
    correction`s regulaerer Versandzweig fuer ein noch fehlendes Mitglied
    ohnehin erwartet. Der tatsaechliche Versand (inkl. `begin_attempt`, also
    regulaerem Attempt-Budget-Verbrauch, UND Ledger-Reservierung ueber
    `send_correction_turn`) passiert ERST beim naechsten regulaeren Aufruf
    von `pursue_group_save_correction` (naechstes 'fortsetzen') -- kein
    neuer Transport-/Sendecode hier, reine Zustandsfreigabe.

    `attempts_used`/`bound_prev_ref_by_member`/`bound_block`/
    `bound_require_hq` bleiben UNVERAENDERT -- derselbe bereits gebundene
    Originalvorgang (`bound_prev_ref_by_member`) traegt den naechsten
    Versand, NICHT ein frisch gelesener (evtl. gedrifteter) Current.

    Guards (ALLE muessen gelten, sonst `None`, Datensatz UNVERAENDERT --
    kein Teil-Write):
      - Datensatz existiert, `state == STATE_HOLD` -- insbesondere macht
        das IDEMPOTENT: ein zweiter Aufruf nach einer bereits erfolgten
        Freigabe (Zustand jetzt `STATE_VALIDATING`/`STATE_CORRECTION_
        PENDING`/...) liefert `None`, OHNE einen zweiten Versand
        auszuloesen -- die Freigabe selbst geschieht GENAU EINMAL pro
        HOLD-Episode (HOLD -> VALIDATING), ein laufender Folgezustand wird
        nur erneut gelesen, nie ein zweites Mal geschrieben.
      - `last_reason` beginnt mit `TRANSPORT_ERROR_REASON_PREFIX` -- jeder
        andere HOLD-Grund (Drift, Konflikt, fremde Bindung, ...) bleibt
        UNVERAENDERT terminal, GENAUSO wie bei den beiden bestehenden
        Best-effort-Funktionen.
      - Eigentuemer-/Figur-/Abschnittsbindung passt EXAKT (`char_id`/
        `table_id`/`section_id`).
      - `adopted_block is None` -- schliesst eine Freigabe NACH bereits
        erfolgter (Best-effort-)Uebernahme aus.
      - `best_candidate_block is None` -- GENAU die Abgrenzung zu den
        beiden bestehenden Best-effort-Pfaden: existiert bereits ein
        beobachteter Kandidat, ist `resume_hold_via_transport_error_best_
        effort`/`resume_hold_via_structural_best_effort` der zustaendige,
        kostenlose (kein neuer Versand) Weg -- dieser hier bleibt NUR fuer
        den Fall ohne jeden Kandidaten.
      - NICHT `attempts_exhausted(record, max_attempts)` -- kein Budget
        mehr bedeutet den bestehenden SAVECOMPAT-/Best-effort-Abschlussweg
        (s. `pursue_group_save_correction`s erschoepfter-Budget-Zweig),
        NICHT einen weiteren Versand.
      - NICHT `fresh_resend_grant_consumed` (G1-Nachzug, ZR-PLAYTEST-
        ANSCHLUSS-20261125): eine FRUEHERE Freigabe hat ihren EINEN
        physischen Versand bereits verbraucht -- selbst wenn der
        Datensatz danach erneut mit einem `transport_error:`-Praefix HOLD
        ist, darf diese Funktion ihn NICHT ein zweites Mal freigeben
        (G1-C: "keine implizite Neufreigabe" durch erneutes Oeffnen
        desselben Bedienwegs).

    Liefert bei erfolgreicher Freigabe den aktualisierten Datensatz (jetzt
    `state=validating`, `fresh_resend_grant_pending=True` -- der naechste
    physische Versandversuch fuer DIESEN Datensatz verbraucht die Freigabe,
    s. `begin_attempt`/`pursue_group_save_correction`)."""
    record = load_record(run_dir, repair_key)
    if record is None or record.get("state") != STATE_HOLD:
        return None
    last_reason = record.get("last_reason")
    if not isinstance(last_reason, str) or not last_reason.startswith(TRANSPORT_ERROR_REASON_PREFIX):
        return None
    if (
        record.get("char_id") != char_id
        or record.get("table_id") != table_id
        or record.get("section_id") != section_id
    ):
        return None
    if record.get("adopted_block") is not None:
        return None
    if record.get("best_candidate_block") is not None:
        return None
    if attempts_exhausted(record, max_attempts):
        return None
    # ZR-PLAYTEST-ANSCHLUSS-20261125 (Linus-Fix, G1-Nachzug): ein bereits
    # DURCH EINE FRUEHERE Freigabe verbrauchter Datensatz (`fresh_resend_
    # grant_consumed`, s. `begin_attempt`) bleibt gesperrt, UNABHAENGIG
    # davon, ob sein aktueller `last_reason` erneut mit `TRANSPORT_ERROR_
    # REASON_PREFIX` beginnt (z.B. weil GENAU der eine autorisierte Versand
    # selbst wieder an einem Transportfehler scheiterte, s. `pursue_group_
    # save_correction`s generischer `outcome.blocked`-Zweig). Ohne diesen
    # Guard wuerde ein erneutes Oeffnen desselben TUI-Menues (G1-C: "keine
    # implizite Neufreigabe") automatisch einen ZWEITEN physischen Versand
    # aus demselben Grant erlauben -- genau der vom Auftrag ausgeschlossene
    # Fall. Ein tatsaechlich NEUER, bewusster Produktentscheid (ausserhalb
    # dieser Funktion) bleibt davon unberuehrt.
    if record.get("fresh_resend_grant_consumed"):
        return None
    record = dict(record)
    record["state"] = STATE_VALIDATING
    # G1-Nachzug: durabel, an GENAU diesen Datensatz gebundene Markierung
    # "ein Grant ist aktiv und noch nicht verbraucht" -- `pursue_group_save_
    # correction` liest sie beim Aufbau des naechsten Kandidaten (s. dort)
    # und uebergibt sie an `begin_attempt(consume_fresh_resend_grant=True)`,
    # GENAU im Moment des naechsten physischen Sendeversuchs fuer diesen
    # Datensatz -- NICHT hier, dieser Aufruf selbst sendet nichts.
    record["fresh_resend_grant_pending"] = True
    record["updated_ts"] = time.time()
    _write_record(run_dir, repair_key, record)
    return record


def _pre_send_resumable_own_record(
    run_dir: str | Path, table_id: str, section_id: str, record: dict, block: dict,
) -> bool:
    """ZR-R8-PR3314-Nachzug (F2, 2026-11-21): erkennt GENAU den eigenen,
    originalgebundenen Nullversuchs-Zwischenstand, den `pursue_pre_send_
    structural_best_effort` selbst in einem frueheren, unterbrochenen
    Aufruf angelegt hat -- `validating`/`attempts_used=0` nach einem Abbruch
    ZWISCHEN `load_or_init_record` und `mark_adopted`, ODER `adopted`/
    `attempts_used=0,best_effort=True` nach einem Abbruch ZWISCHEN
    `mark_adopted` und dem zweiten `store.complete_section`. NICHT jeder
    beliebige Record mit `attempts_used==0` -- jede Abweichung (fremder/
    laufender Record, ein ANDERER Kandidat, ein offener Gruppenrunden-
    marker) liefert `False`. Der pauschale Guard im Aufrufer bleibt fuer
    JEDEN anderen Fall (`attempts_used>=1`, `correction_pending`/
    `correction_received`/`hold`/`aborted`/`window_paused`, `adopted` OHNE
    `best_effort`, ein `.open.json`-Marker, oder ein an einen ANDEREN
    Kandidaten gebundener Record) unveraendert wirksam -- diese Funktion
    WEITET den Guard NICHT auf, sie erkennt nur den eigenen Zwischenstand
    innerhalb des bereits bestehenden Guards."""
    if record.get("operation_key") != ROLE_GROUP:
        return False
    if record.get("table_id") != table_id or record.get("section_id") != section_id:
        return False
    if record.get("attempts_used", 0) != 0:
        return False
    state = record.get("state")
    if state == STATE_ADOPTED:
        if not record.get("best_effort"):
            return False
        bound = record.get("adopted_block")
    elif state == STATE_VALIDATING:
        bound = record.get("bound_block")
    else:
        return False
    if bound != block:
        return False
    if has_open_group_round(run_dir, table_id, section_id):
        return False
    return True


def pursue_pre_send_structural_best_effort(
    *, lobby, table, section_id: str, harvested: dict, harvest_completion,
    states_dir, today: str, harvest_validator, persona_state_store, emit=None,
    prev_ref_override: dict[str, dict | None] | None = None,
):
    """ZR-R8-M12 (Save-Correction-Reachability-Fix, 2026-11-21): macht den
    BEREITS BESTEHENDEN Best-effort-Strukturvertrag (`has_residual_
    structural_cap_overflow` + `mark_adopted(best_effort=True)`, s.
    `resume_hold_via_structural_best_effort`/`resume_hold_via_transport_
    error_best_effort` oben UND `pursue_group_save_correction`s erschoepfter-
    Budget-Zweig) fuer eine PRE-SEND-Uebernahme (`core.runtime.act`s
    `finalize(..., pre_send=True)`) erreichbar, OHNE jemals
    `pursue_group_save_correction`s teuren, GM-Call-ausloesenden
    Nachbesserungspfad zu betreten -- GENAU das war der kausale Grund, warum
    `runtime.py`s `and not pre_send`-Gate diesen gesamten Korrekturweg fuer
    PRE-SEND bisher blockte (s. dortiger Kommentar: verhindert eine
    VERSTECKTE bezahlte Nachforderung fuer einen fehlenden/fremden Gast).
    PRE-SEND verlangt dabei weiterhin HQ fuer JEDEN Kandidaten (unveraendert,
    s. `act()`) -- "!save ausserhalb HQ" ist keine zutreffende Beschreibung
    dieses Pfades. Ein eigener, bereits VOLLSTAENDIG gebundener PRE-SEND-
    Kandidat, dessen Restfehler den bereits bestehenden, request-losen
    Best-effort-Strukturvertrag erfuellt (`has_residual_structural_cap_
    overflow`: mindestens EIN `maxItems`/`minItems`-Treffer, KEINE
    Bindungsfehler -- `any(...)`, NICHT "ausschliesslich diese Fehlerklasse";
    ein Kandidat mit einem Cap-Ueberlauf PLUS einem weiteren, davon
    unabhaengigen Strukturfehler ist durch diesen Check NICHT automatisch
    ausgeschlossen), braucht dafuer KEINEN einzigen neuen GM-/Correction-
    Call: der bereits beobachtete Block selbst ist der best-moegliche
    Kandidat.

    Die unmittelbare Uebernahme bei `attempts_used==0` OHNE vorherigen
    Korrekturdatensatz ist eine ZUSAETZLICHE Eintrittsregel dieses Pfades --
    die historischen Pfade (`resume_hold_via_*`/`pursue_group_save_
    correction`s erschoepfter-Budget-Zweig) setzen stets erschoepfte
    Versuche oder einen bestimmten vorherigen HOLD-/Best-Kandidaten-Zustand
    voraus. Dieser Pfad macht NICHT nur bestehende Voraussetzungen
    erreichbar, sondern erlaubt zusaetzlich den Nullversuch-Fall.

    All-oder-nichts (wie der bestehende erschoepfter-Budget-Zweig): NUR wenn
    FUER JEDES `harvest_completion.missing`-Mitglied (a) ein tatsaechlich
    uebergebener Block existiert, (b) dieser Block `has_residual_structural_
    cap_overflow` erfuellt, (c) die Identitaet (`persona_state_store.
    load_state` + `harvest_validator.validate_identity`) VORAB (vor jedem
    Write) besteht -- exakt wie `store._validate_harvest`, nur frueher --
    (d) ein mitgegebener `prev_ref_override` (ZR-R8-PR3314-Nachzug F1,
    2026-11-21) seine Formpruefung besteht (`store._prev_ref_override_
    hold_reason` -- dieselbe Store-Autoritaet, hier VOR jedem Write
    aufgerufen, KEINE Zweitimplementierung der Formregeln) UND (e) das
    Mitglied entweder noch GAR KEINEN Korrekturdatensatz traegt ODER sein
    vorhandener Record der EIGENE, originalgebundene Nullversuchs-
    Zwischenstand eines frueheren, unterbrochenen Aufrufs dieser Funktion
    ist (`_pre_send_resumable_own_record` -- JEDER andere vorhandene Record,
    auch die drei OFFENEN Zwischenzustaende aus `_OPEN_GROUP_CORRECTION_
    STATES`, nicht nur die vier terminalen, laesst diesen schnellen Pfad
    weiterhin abbrechen -- strenger als `pursue_group_save_correction`s
    `member_fallback_eligible`, damit ein laufender/fremder/besserer Versuch
    nie stillschweigend adoptiert wird), wird best-effort uebernommen.
    Scheitert auch nur EIN Mitglied an einer dieser Bedingungen, bleibt
    `harvested`/`harvest_completion` BYTEGLEICH unveraendert zurueck -- der
    Aufrufer faellt auf den bestehenden, ehrlichen `missing`-HOLD oder den
    regulaeren Resume-Pfad zurueck (kein Teil-Write, keine neue Semantik).

    Legt fuer jedes tatsaechlich uebernommene Mitglied genau EINEN
    Korrekturdatensatz an bzw. nimmt den eigenen Zwischenstand idempotent
    wieder auf (`load_or_init_record(..., original_block=block)` + `mark_
    adopted(best_effort=True)`, `attempts_used` bleibt dabei `0` -- ehrlich
    sichtbar: NULL Zusatzversuche, NULL GM-Calls -- KEIN `begin_attempt`,
    KEIN Zaehler-Inkrement/-Reset, KEINE Doppelversion) und ruft danach
    `store.complete_section(..., best_effort=True, prev_ref_override=
    prev_ref_override)` erneut auf, exakt wie der bestehende erschoepfter-
    Budget-Zweig -- der mitgegebene `prev_ref_override` (ZR-R8-PR3314-
    Nachzug F1) wird dabei additiv durchgereicht, damit der ORIGINALE,
    durabel gebundene Vorgaenger-Snapshot (NICHT der beim Abschluss frisch
    gelesene Current) als `expected_prev_ref` gepinnt wird."""
    emit = emit or (lambda *_a, **_k: None)
    run_dir = lobby.run_dir
    missing_pks = list(harvest_completion.missing)
    if not missing_pks:
        return harvested, harvest_completion
    adoptable: dict[str, tuple[str, str, dict]] = {}
    for pk in missing_pks:
        char_id = table.chrononaut_ids.get(pk)
        if char_id is None:
            return harvested, harvest_completion
        block = harvested.get(pk)
        if block is None:
            return harvested, harvest_completion
        if not has_residual_structural_cap_overflow(block, char_id):
            return harvested, harvest_completion
        # ZR-R8-M12 Nachzug (Vera-Critic, 2026-11-21): Identitaet VORAB pruefen,
        # BEVOR irgendein `mark_adopted` schreibt. `store.complete_section`s
        # ERSTER Aufruf (ohne `best_effort`, runtime.py vor dieser Funktion)
        # bricht in `_validate_harvest` (store.py:1792-1795) bei einem
        # fehlschlagenden `validate_block` sofort mit `continue` ab -- die
        # Identitaetspruefung (store.py:1797-1804) lief fuer ein ueberlaufendes
        # Mitglied also NIE. Ohne diese Vorabpruefung schriebe `mark_adopted`
        # unten zuerst und `complete_section(best_effort=True)` scheiterte
        # DANACH erst an der Identitaet -- der Korrekturdatensatz bliebe
        # dauerhaft faelschlich `adopted` (neuer, schlimmerer Dead-End). Gleiche
        # All-oder-nichts-Logik wie `store._validate_harvest`, nur VOR dem Write.
        try:
            identity_state = persona_state_store.load_state(pk, states_dir=states_dir)
        except FileNotFoundError:
            return harvested, harvest_completion
        if not harvest_validator.validate_identity(identity_state, pk, char_id):
            return harvested, harvest_completion
        # ZR-R8-PR3314-Nachzug (F1, 2026-11-21): Override-FORMpruefung VOR
        # jedem Write, neben der Identitaets-Vorabpruefung oben -- derselbe
        # Fehlerklasse: `store.complete_section`s eigene `_prev_ref_
        # override_hold_reason`-Pruefung (store.py:2252) liefe sonst erst
        # NACH dem `mark_adopted`-Write unten, der Korrekturdatensatz bliebe
        # bei einem unvollstaendigen/falsch getypten Override dann faelschlich
        # `adopted`, obwohl der Abschluss selbst HOLD zurueckgibt. Dieselbe
        # Store-Autoritaet (`store._prev_ref_override_hold_reason`), hier nur
        # VOR jedem Write aufgerufen -- keine Zweitimplementierung der
        # Formregeln.
        if (
            prev_ref_override is not None
            and store._prev_ref_override_hold_reason(table, prev_ref_override) is not None
        ):
            return harvested, harvest_completion
        repair_key = save_correction_domain.group_repair_key(table.table_id, section_id, char_id)
        existing_record = load_record(run_dir, repair_key)
        # ZR-R8-M12 Nachzug (Vera-Critic, 2026-11-21): JEDER bereits bestehende
        # Korrekturdatensatz bricht diesen schnellen PRE-SEND-Pfad ab -- nicht
        # nur die 4 terminalen Zustaende, sondern AUCH die drei OFFENEN
        # Zwischenzustaende (`_OPEN_GROUP_CORRECTION_STATES`:
        # validating/correction_pending/correction_received, erreichbar nach
        # Crash/Admission-Pause mitten in `pursue_group_save_correction`).
        # Sonst biegt `mark_adopted` einen noch LAUFENDEN Versuch -- oder einen
        # bereits von der SL gelieferten, besseren Kandidaten -- stillschweigend
        # auf `adopted` um und umgeht die Zustandsmaschine. Fuer den
        # diagnostizierten `__15`-Fall existiert KEIN Record -> `existing_record
        # is None` -> no-op. Bei vorhandenem Record uebernimmt der bestehende,
        # unveraenderte `pursue_group_save_correction`-/Resume-Pfad regulaer --
        # AUSSER (ZR-R8-PR3314-Nachzug F2, 2026-11-21) der Record ist der
        # EIGENE, originalgebundene Nullversuchs-Zwischenstand eines frueheren,
        # durch genau DIESEN Pfad unterbrochenen Aufrufs (`_pre_send_
        # resumable_own_record`) -- sonst sperrte dieser Pfad dauerhaft seine
        # eigenen Zwischenstaende (`adopted`/0 bzw. `validating`/0 ohne
        # `.open.json`-Marker), ohne dass eines der drei bestehenden Reentry-
        # Praedikate (`has_unfinished_group_round`/`has_resumable_group_hold`/
        # `has_open_group_round`) je greift -- der Guard selbst wird dadurch
        # NICHT aufgeweicht, nur der eigene Fall innerhalb des Guards erkannt.
        if existing_record is not None and not _pre_send_resumable_own_record(
            run_dir, table.table_id, section_id, existing_record, block,
        ):
            return harvested, harvest_completion
        adoptable[pk] = (repair_key, char_id, block)
    for pk, (repair_key, char_id, block) in adoptable.items():
        load_or_init_record(
            run_dir, repair_key, persona_key=pk, char_id=char_id,
            operation_key=ROLE_GROUP, table_id=table.table_id, section_id=section_id,
            original_block=block,
        )
        mark_adopted(run_dir, repair_key, adopted_block=block, best_effort=True)
        emit("save_correction_best_effort", {
            "section_id": section_id, "table_id": table.table_id, "persona_key": pk,
        })
        harvested[pk] = block
    harvest_completion = store.complete_section(
        lobby, table, section_id, harvested, states_dir, today, harvest_validator, persona_state_store,
        best_effort=True, prev_ref_override=prev_ref_override,
    )
    return harvested, harvest_completion


def mark_window_paused(run_dir: str | Path, repair_key: str, *, reason: str) -> dict:
    """R12-W73 (Invarianten 1/3/4/5): wie `mark_hold`, aber NICHT terminal --
    markiert einen NACHWEISLICH unversandten Deadline-vor-Versand-Block als
    regulaer im GLEICHEN Slot fortsetzbar (`attempts_used`/`last_request_id`
    bleiben dabei UNVERAENDERT, s. Aufrufer in `pursue_single_figure_
    correction`/`pursue_group_save_correction`). Idempotent: ist der
    Datensatz bereits `STATE_WINDOW_PAUSED` mit GENAU demselben `reason`,
    erfolgt KEIN weiterer Schreibzugriff (Invariante 5 -- wiederholte
    Aufrufe bei weiter geschlossenem Fenster duerfen NACH der ersten
    Migration keine ueberfluessigen Metadaten-Writes mehr ausloesen).

    R12-W74 (F02 "Keine spekulative Migration vor Admission"): dieselbe
    Idempotenz gilt jetzt AUCH, wenn der Datensatz bereits `STATE_HOLD` mit
    GENAU demselben `reason` ist -- ein bereits VOR diesem Modul
    gespeicherter Legacy-HOLD, dessen Admissionfenster bei einem erneuten
    Resume-Versuch NACHWEISLICH WEITERHIN geschlossen ist, bleibt dadurch
    `PRE==POST` bytegleich (kein Label-Wechsel `hold` -> `window_paused`
    allein aus Anlass der Pruefung). Der Datensatz transitioniert erst bei
    tatsaechlich zulaessiger Wiederaufnahme -- `pursue_single_figure_
    correction`s HOLD/WINDOW_PAUSED-Zweig ruft diese Funktion NICHT mehr
    spekulativ VOR einem echten `send_correction_turn`-Versuch auf, sondern
    nur noch aus dessen bestehendem `outcome.blocked`-Zweig, NACH einer
    frischen Admission-Pruefung.

    R12-W75 (F02-UNCHANGED-HOLD-Fix): die Idempotenz von oben verglich
    bisher NUR den exakten `reason`-TEXT -- ein weiterer Resume-Versuch
    GENAU derselben bereits HOLD/WINDOW_PAUSED-Identitaet, bei dem die
    Admission-Pruefung einen ANDEREN, aber ebenfalls abgelaufenen
    Deadlinewert liefert (anderer Text, z.B. ein frischer `time.time()`-
    Stempel in der Fehlermeldung), erfuellte die Textgleichheit NICHT und
    wurde faelschlich als neue Migration geschrieben (`hold`->
    `window_paused`, `last_reason` ueberschrieben) -- obwohl die Admission
    WEITERHIN geschlossen war und GAR KEIN neuer, in DIESEM Aufruf frisch
    via `begin_attempt` eroeffneter Slot vorliegt. Ein bereits HOLD/
    WINDOW_PAUSED-Datensatz, dessen GESPEICHERTER `last_reason` SELBST
    bereits ein Deadline-vor-Versand-Grund ist (`_window.
    is_pre_send_deadline_reason` -- das ist fuer JEDEN Datensatz, der diese
    Funktion ueberhaupt mit `state in (HOLD, WINDOW_PAUSED)` erreicht,
    GARANTIERT der Fall, s. `pursue_single_figure_correction`s/`pursue_
    group_save_correction`s `is_resumable_pre_send_pause`/`is_pre_send_
    deadline_reason`-Vorpruefung), bleibt deshalb JETZT bytegleich
    (`PRE==POST`), UNABHAENGIG vom exakten Deadlinewert im neuen `reason`-
    Text -- NUR ein Datensatz, der bei diesem Aufruf NOCH NICHT HOLD/
    WINDOW_PAUSED war (ein genuin frischer, soeben via `begin_attempt`
    eroeffneter Slot), darf weiterhin regulaer migrieren."""
    record = dict(load_record(run_dir, repair_key))
    if record["state"] in (STATE_WINDOW_PAUSED, STATE_HOLD) and (
        record.get("last_reason") == reason or _window.is_pre_send_deadline_reason(record.get("last_reason"))
    ):
        return record
    record["state"] = STATE_WINDOW_PAUSED
    record["last_reason"] = reason
    record["updated_ts"] = time.time()
    _write_record(run_dir, repair_key, record)
    return record


def _reset_for_next_attempt(
    run_dir: str | Path, repair_key: str, *, errors: list[str], original_block=_UNSET_ORIGINAL_BLOCK,
) -> dict:
    """Markiert den aktuellen Versuchs-Slot als vollstaendig ausgewertet
    (nicht akzeptiert, keine Drift) -- `state` kehrt auf `validating`
    zurueck, DAS ist das Signal fuer die naechste Schleifenrunde, einen NEUEN
    Slot zu eroeffnen (s. `pursue_single_figure_correction`). `attempts_used`
    bleibt dabei unveraendert (wird NUR von `begin_attempt` erhoeht).

    R12-W74 (F02 Entwurfs-/Original-Bindung): `original_block` (additiv,
    Default der private `_UNSET_ORIGINAL_BLOCK`-Sentinel, bestehende
    Aufrufer -- z.B. der Gruppenpfad, der seine eigene Bindung bereits ueber
    den `_open_round`-Marker haelt -- bleiben unveraendert) stempelt bei
    ANGABE den NEUEN, fuer den naechsten Versuch gueltigen Baseline-Entwurf
    durabel nach (derselbe Mechanismus wie `begin_attempt`s gleichnamiger
    Parameter) -- der Einzelfigurpfad ruft dies mit dem jeweils aktuellen
    `current_block` auf, damit ein Crash VOR dem naechsten `begin_attempt`
    denselben Baseline-Entwurf fuer einen spaeteren Resume durabel
    wiederfindet."""
    record = dict(load_record(run_dir, repair_key))
    record["state"] = STATE_VALIDATING
    record["errors"] = list(errors)
    if original_block is not _UNSET_ORIGINAL_BLOCK:
        record["bound_block"] = original_block
    record["updated_ts"] = time.time()
    _write_record(run_dir, repair_key, record)
    return record


# ─────────────────────────── Request-gebundener Versand ────────────────────


@dataclass
class SendOutcome:
    blocked: bool
    text: str | None = None
    request_id: str | None = None
    reason: str | None = None


def send_correction_turn(
    run_dir: str | Path, *, role: str, table_id: str | None, section_id: str | None,
    participant: str, turn_idx: int, outgoing_text: str, gm_transport, table=None,
    output_limit_tokens_override: float | None = None,
) -> SendOutcome:
    """EIN request-gebundener Korrektur-Einzelversand -- derselbe Weg wie
    jeder andere Modellschritt (s. Moduldocstring). `table`, falls übergeben
    (Gruppenabschluss), leitet den tatsächlichen Transport-Call über
    `store.submit_to_sl` (Leader-only-/Tisch-geschlossen-/Lock-Prüfung,
    schreibt denselben `sl_log` fort -- "dieselbe SL-Session/denselben
    historischen Chatkontext"). Ohne `table` (Erschaffungsdialog, noch kein
    Tisch) wird `gm_transport.turn(...)` direkt aufgerufen, exakt wie
    `core.creation_service.run_admitted_creation_dialog`.

    FIX2 (R4-Rundenabschluss, 01-PRODUCT-REVIEW.md "Die tatsaechliche
    Nachforderung muss in die Ausgabe passen"): `output_limit_tokens_
    override`, additiv und OPTIONAL (Default `None`), ersetzt -- NUR fuer
    GENAU DIESEN Versand -- das sonst von `gm_transport.output_limit_
    tokens` gelesene Limit (`pursue_group_save_correction` skaliert es mit
    der Mitgliederzahl der aktuellen Runde). `None` (Default, JEDER
    bestehende Aufrufer inkl. `pursue_single_figure_correction`) belaesst
    das bisherige Verhalten vollstaendig unveraendert."""
    recovered = request_ledger.find_durable_result(
        run_dir, table_id=table_id, section_id=section_id, role=role,
        turn_idx=turn_idx, participant=participant,
    )
    if recovered is not None:
        if recovered.get("state") == "received":
            recovered = request_ledger.settle_received(run_dir, recovered)
            if recovered.get("state") != "accounted":
                return SendOutcome(blocked=True, reason="altformat_unresolved_received_seconds")
        return SendOutcome(blocked=False, text=recovered["result_text"], request_id=recovered["id"])
    answered_without_text = request_ledger.find_answered_without_text(
        run_dir, table_id=table_id, section_id=section_id, role=role,
        turn_idx=turn_idx, participant=participant,
    )
    if answered_without_text is not None:
        return SendOutcome(blocked=True, reason="altformat_unresolved_missing_result_text")

    gm_output_limit = (
        output_limit_tokens_override
        if output_limit_tokens_override is not None
        else getattr(gm_transport, "output_limit_tokens", None)
    )
    gm_route = getattr(gm_transport, "base_url", None)
    # D (02_NACHARBEIT.md Gruppe D, O4/O5): derselbe tatsaechliche
    # GM-Instanzmarker wie `core.runtime.SectionRuntime._admitted_decision`
    # (`getattr(driver, "is_dollar_billed", True)`) -- Default `True` fuer
    # jeden Alt-/Cloudtransport ohne diesen Marker (unveraendertes Verhalten).
    # Ein lokaler unpriced-Transport (`is_dollar_billed=False`) darf bei
    # `max_usd=0` nicht am Cloud-Dollarbudget haengen -- gilt fuer diesen
    # Korrektur-Sendepfad genauso wie fuer jeden regulaeren GM-Turn.
    dollar_billed = getattr(gm_transport, "is_dollar_billed", True)
    # BF-3 (PR #3317-Nachzug 2026-11-23): derselbe History-/RAG-Kostenbezug wie
    # der normale Runtime-GM-Turn (`core.runtime` Z.1526-1531, FROZEN) --
    # duck-typed/optional (Default 0/False); vorher unterreservierte dieser
    # Savekorrektur-Sendepfad denselben GM-Transport.
    gm_history_chars = getattr(gm_transport, "wire_history_chars", 0)
    gm_kb_configured = getattr(gm_transport, "kb_configured", False)
    reserved = reservation_for_wire_text(
        outgoing_text, output_limit_tokens=gm_output_limit,
        additional_wire_chars=gm_history_chars, kb_configured=gm_kb_configured,
    )
    blocked, reason = read_admission_block(
        run_dir, reserved_usd=reserved, output_bound_known=(gm_output_limit is not None), route=gm_route,
        table_id=table_id, dollar_billed=dollar_billed,
    )
    if blocked:
        return SendOutcome(blocked=True, reason=f"admission_blocked:{reason}")

    # R4 (RECOVERY_REVIEW R4 "save_correction.send_correction_turn
    # verbraucht keine Freigabe"): derselbe Orphan-Dreischritt wie jeder
    # andere Produktaufrufer -- vorher ging dieser Weg direkt in `begin()`
    # und fing dessen `OpenReservationExistsError` pauschal als
    # `unclear_sent_in_flight` ab; ein ausdruecklich via `dispose_open_
    # orphan`/`authorize_bound_retry` autorisierter, noch `reserved`er
    # Folger wurde dadurch NIE verbraucht (sicher kein Zweitversand, aber
    # dauerhaft HOLD trotz Freigabe). Ein echtes Unknown (kein
    # `recovery_of`, ODER bereits wieder `state="sent"`) bleibt UNVERAENDERT
    # derselbe `unclear_sent_in_flight`-Grund (Rueckgabevertrag erhalten).
    open_orphan = request_ledger.find_open_orphan(
        run_dir, table_id=table_id, section_id=section_id, role=role,
        turn_idx=turn_idx, participant=participant,
    )
    if open_orphan is not None and (
        not open_orphan.get("recovery_of") or open_orphan.get("state") != "reserved"
    ):
        return SendOutcome(
            blocked=True,
            reason=(
                f"unclear_sent_in_flight:ein frueherer Versandversuch (id={open_orphan.get('id')!r}) "
                "fuer dieselbe Operation ist noch offen, Ausgang unbekannt."
            ),
        )
    try:
        if open_orphan is not None:
            request_id = open_orphan["id"]
            request_ledger.commit_authorized_retry(
                run_dir, request_id, content=outgoing_text, reserved_usd=reserved, route=gm_route,
                output_limit_tokens=gm_output_limit, dollar_billed=dollar_billed,
            )
        else:
            request_id = request_ledger.begin(
                run_dir, role=role, content=outgoing_text, reserved_usd=reserved, route=gm_route,
                output_limit_tokens=gm_output_limit, turn_idx=turn_idx, participant=participant,
                table_id=table_id, section_id=section_id, dollar_billed=dollar_billed,
            )
    except request_ledger.OpenReservationExistsError as exc:
        # SC10 (01_AUFTRAG_SAVEGATE.md §D): `begin()`s eigene letzte
        # Verteidigungslinie -- bleibt bestehen fuer den (nach dem obigen
        # Vorab-Lesecheck praktisch nie auftretenden) Fall eines
        # zwischenzeitlich NEU entstandenen offenen Requestdatensatzes.
        return SendOutcome(blocked=True, reason=f"unclear_sent_in_flight:{exc}")
    t0 = time.monotonic()
    try:
        if table is not None:
            # ZR3330-Save-Haertung: die bereits reservierte `request_id` (oben, `request_
            # ledger.begin`/`commit_authorized_retry`) IM SELBEN Schreib-
            # vorgang wie der sl_log-Append ueber das bestehende `gm_
            # request_id`-Feld mitgeben (`store.submit_to_sl` persistiert es
            # bereits im selben Append + `persist()`-Write, s. dortiger
            # Docstring) -- KEINE nachtraegliche zweite Speicherung noetig.
            if gm_output_limit is not None:
                result = store.submit_to_sl(
                    table, participant, gm_transport, turn_idx, outgoing_text,
                    output_limit_tokens=gm_output_limit, gm_request_id=request_id,
                )
            else:
                result = store.submit_to_sl(
                    table, participant, gm_transport, turn_idx, outgoing_text, gm_request_id=request_id,
                )
        elif gm_output_limit is not None:
            result = gm_transport.turn(turn_idx, outgoing_text, output_limit_tokens=gm_output_limit)
        else:
            result = gm_transport.turn(turn_idx, outgoing_text)
    except ProviderQuotaPausedError as exc:
        # P2 (R4-Rundenabschluss): eine getypte Kontingent-/Budgetpause ist
        # HIER bereits vollstaendig verbucht (`finish_error` bucht die
        # Reservierung unveraendert nach `accounted`, s. `request_ledger.
        # finish_error`-Docstring) -- aber SEMANTISCH keine unklare
        # Versandsituation und kein gewoehnlicher Transportdefekt. Eigener,
        # getypt erkannter Reason-Praefix (`quota_paused:`, NICHT
        # `transport_error:`) laesst den Aufrufer (`pursue_group_save_
        # correction`) diesen Fall VON der generischen terminalen
        # Behandlung unterscheiden, ohne `request_ledger.py` selbst
        # anzufassen.
        request_ledger.finish_error(run_dir, request_id, error=exc, seconds=time.monotonic() - t0)
        return SendOutcome(blocked=True, reason=f"quota_paused:{exc}")
    except Exception as exc:
        request_ledger.finish_error(run_dir, request_id, error=exc, seconds=time.monotonic() - t0)
        return SendOutcome(blocked=True, reason=f"transport_error:{exc}")
    text = result.get("content", "")
    request_ledger.finish_received(
        run_dir, request_id, usage=result.get("usage"), seconds=time.monotonic() - t0, result_text=text,
    )
    return SendOutcome(blocked=False, text=text, request_id=request_id)


# ─────────────────────── Einzelfigur-Korrektur (Erschaffung) ───────────────


@dataclass
class CorrectionOutcome:
    status: str  # "accepted" | "hold" | "stopped"
    block: dict | None = None
    reason: str = ""
    drift: list = field(default_factory=list)
    # R-SCF-A (02_SAVEVERTRAG.md §D, additiv/OPTIONAL -- Default `None`
    # aendert KEIN bestehendes Aufruferverhalten/keine Dataclass-Gleichheit
    # gegen einen Vergleichswert ohne dieses Feld): Pfad des versionierten
    # Kompatibilitaetsumschlags, NUR gesetzt, wenn das additive Re-Export-
    # Budget dieses Laufs tatsaechlich erschoepft wurde (s.
    # `_write_compat_export_on_exhaustion` unten) -- "Nach drei erfolglosen
    # Neuausgaben: weiter, aber nicht luegen" (02.D). `None` bei jedem
    # anderen HOLD-Grund (Drift/Blockade/Fensterpause/Mehrdeutigkeit) --
    # diese sind KEIN Schema-/Kompatibilitaetsfehler.
    compat_export_path: str | None = None


def _verify_legacy_provenance(
    run_dir: str | Path, *, record: dict, participant_id: str, expected_chrononaut_id: str,
    table_id: str | None, section_id: str | None, original_request_id: str | None,
    original_evidence: dict | None, original_role: str | None, original_turn_idx: int | None,
    original_generation: int | None,
):
    """R12-W75/W76 (F02-PROVENANCE): POSITIVE Herkunftsbindung fuer einen
    Datensatz OHNE konkret gebundenen Originalentwurf -- entweder ein echter
    VOR diesem Fix geschriebener Legacy-HOLD-Datensatz, der GAR KEIN
    `"bound_block"` traegt, ODER (R12-W76) ein Datensatz MIT dem Schluessel,
    dessen Wert `None` ist, FALLS der Aufrufer dafuer ueberhaupt eine
    Herkunftsbehauptung mitbringt (s. Aufrufer `needs_legacy_verification`).
    Ein Datensatz mit einem KONKRETEN `dict`-`"bound_block"` geht NIE hier
    durch. Liefert den verifizierten Original-Entwurf (`dict`, die Drift-Baseline)
    NUR, wenn ALLE der folgenden Bedingungen zutreffen -- sonst den
    `_LEGACY_PROVENANCE_REJECTED`-Sentinel (der Aufrufer haelt dann
    kontrolliert HOLD, VOR jedem Transport/jeder Adoption):

      1. `original_request_id`/`original_evidence` wurden ueberhaupt
         uebergeben (beide, nicht nur eines).
      2. `original_request_id` loest tatsaechlich auf einen vorhandenen
         Requestledger-Datensatz auf (`request_ledger.load_request`).
      2a. R12-W76 (R02-Nachzug): dieser Datensatz ist ein durabler ERFOLG --
          dasselbe Praedikat wie `request_ledger.find_durable_result`/
          `request_ledger.py:439-441` (`state in ("received", "accounted")`
          UND `error is None` UND `result_text is not None`). Ein passender
          Text MIT gesetztem `error` (oder ein noch offener/unklarer
          Zustand) ist KEINE erfolgreiche Originalantwort.
      3. Dieser Datensatz gehoert NACHWEISLICH zur erwarteten
         Originaloperation -- `participant`/`table_id`/`section_id` MUESSEN
         mit der aktuellen Calleridentitaet uebereinstimmen; `role`/
         `turn_idx` MUESSEN mit `original_role`/`original_turn_idx`
         uebereinstimmen, FALLS der Aufrufer sie mitgibt (additiv/optional --
         ein Aufrufer ohne diese Felder bekommt dafuer keine zusaetzliche
         Pruefung, s. Funktionssignatur `pursue_single_figure_correction`);
         `generation` wird GENAUSO nur verglichen, wenn sowohl
         `original_generation` ALS AUCH der gespeicherte Korrekturdatensatz
         selbst (`record.get("generation")`) tatsaechlich einen Wert tragen
         ("soweit tatsaechlich vorhanden" -- kein Requestledger-Datensatz
         kennt ueberhaupt ein `generation`-Feld).
      4. Die TATSAECHLICH gespeicherte Antwort dieses Requests
         (`result_text`) enthaelt -- ueber denselben strikten Domainreader
         wie jede reguläre Korrekturantwort (`save_correction_domain.
         extract_checked_single`) -- GENAU EINEN eindeutigen Block fuer
         `expected_chrononaut_id` (kein fehlender, kein mehrdeutiger Fund).
      5. Dieser extrahierte Block ist BYTEGLEICH mit dem vom Aufrufer
         uebergebenen `original_evidence` -- NUR dann ist `original_evidence`
         tatsaechlich die historische Antwort dieses Requests und nicht ein
         (versehentlich oder absichtlich) ausgetauschter aktueller Kandidat.

    C36s verworfene Auslegung ("fail-closed = keine Drift-Annahme erfinden,
    nicht Resume verweigern") wird hier bewusst NICHT mehr angewandt -- eine
    fehlende/fremde/beschaedigte/widersprüchliche Herkunft fuehrt NICHT mehr
    zu `current_block=None` (Drift-Pruefung uebersprungen, jede Antwort
    durchgelassen), sondern zu einem kontrollierten HOLD VOR jedem Transport/
    jeder Adoption (s. Aufrufer)."""
    if original_request_id is None or original_evidence is None:
        return _LEGACY_PROVENANCE_REJECTED
    original_request = request_ledger.load_request(run_dir, original_request_id)
    if original_request is None:
        return _LEGACY_PROVENANCE_REJECTED
    # R12-W76 (F02-PROVENANCE-Nachzug/R02): dieselbe Durable-Erfolgspruefung
    # wie `request_ledger.find_durable_result` (state in received/accounted,
    # `error is None`, `result_text` gesetzt) -- ein passender `result_text`
    # MIT gesetztem `error` (oder ein noch nicht abgeschlossener/unklarer
    # Zustand) ist KEINE erfolgreiche Originalantwort und legitimiert keine
    # Herkunft, auch wenn Identitaet/Text andernfalls passen wuerden.
    if (
        original_request.get("state") not in ("received", "accounted")
        or original_request.get("error") is not None
        or original_request.get("result_text") is None
    ):
        return _LEGACY_PROVENANCE_REJECTED
    if (
        original_request.get("participant") != participant_id
        or original_request.get("table_id") != table_id
        or original_request.get("section_id") != section_id
    ):
        return _LEGACY_PROVENANCE_REJECTED
    if original_role is not None and original_request.get("role") != original_role:
        return _LEGACY_PROVENANCE_REJECTED
    if original_turn_idx is not None and original_request.get("turn_idx") != original_turn_idx:
        return _LEGACY_PROVENANCE_REJECTED
    # R12-W77 (F02-GENERATION-Fix, 01_BINDUNGSERHALT.md §C, L08-GENERATION):
    # W76 verglich hier mit `!=` (Python-Wertgleichheit) -- `1 == True`, eine
    # einseitig fehlende Gegenseite schaltete die ganze Pruefung automatisch
    # ab (GENERALREVIEW.md §5: `(1, True)`/`(True, 1)` wurden akzeptiert,
    # ein Einzelwert wurde nie gefordert). Fix: `None`/`None` (generationloser
    # Weg) bleibt unveraendert korrekt; TRAEGT irgendeine Seite tatsaechlich
    # einen Wert, wird die NOTWENDIGE Gegenseite jetzt gefordert (einseitig
    # vorhanden -> HOLD, KEIN erfundenes Requestledgerfeld) UND beide Seiten
    # muessen BEIDE denselben Typ (bool ausdruecklich NICHT int, keine
    # stille Typkonvertierung -- float/string/int-Widerspruch -> HOLD) UND
    # denselben Wert tragen.
    record_generation = record.get("generation")
    if original_generation is not None or record_generation is not None:
        if original_generation is None or record_generation is None:
            return _LEGACY_PROVENANCE_REJECTED
        if type(original_generation) is not type(record_generation):
            return _LEGACY_PROVENANCE_REJECTED
        if original_generation != record_generation:
            return _LEGACY_PROVENANCE_REJECTED
    extracted, conflicts = save_correction_domain.extract_checked_single(
        original_request.get("result_text") or "", expected_chrononaut_id,
    )
    if extracted is None or conflicts:
        return _LEGACY_PROVENANCE_REJECTED
    if extracted != original_evidence:
        return _LEGACY_PROVENANCE_REJECTED
    return original_evidence


def _write_compat_export_on_exhaustion(
    run_dir: str | Path, *, repair_key: str, participant_id: str, char_id: str, role: str,
    table_id: str | None, section_id: str | None, best_view: dict | None, errors: list[str],
    reason: str,
) -> Path | None:
    """R-SCF-A (02_SAVEVERTRAG.md §D, additiv/zusaetzlich -- schliesst die
    in GAPS.md/review/INTAKE.md dokumentierte Luecke "Compat-Kernfunktionen
    werden nur aus Tests gerufen, nicht aus normalen Consumern"): wird NUR
    an den bereits bestehenden, terminalen Re-Export-Budget-Erschoepfungs-
    HOLD-Stellen unten aufgerufen (NICHT bei Drift/Blockade/Fensterpause --
    02.D beschreibt ausdruecklich den Fall "reine Schema-/Kompatibilitaets-
    fehler"). Reiner additiver Seiteneffekt (schreibt eine NEUE versionierte
    Datei, s. `core.save_compatibility.build_and_write_compat_export`) --
    AENDERT NICHT die bestehende Rueckgabe/den bestehenden Kontrollfluss
    dieser Datei, nur `CorrectionOutcome.compat_export_path` (additiv,
    Default `None`) traegt das Ergebnis weiter. Best-effort: ein Fehler beim
    Export (z.B. strukturell ungueltiges `best_view`) darf den bestehenden,
    bereits korrekten HOLD-Rueckgabepfad NICHT verdecken -- wird geschluckt,
    `None` zurueckgegeben (Aufrufer behandelt das wie "kein Export
    geschrieben", niemals wie ein zusaetzlicher Fehlerzustand)."""
    try:
        _envelope, path = save_compatibility_core.build_and_write_compat_export(
            run_dir, repair_key=repair_key, char_id=char_id, participant_id=participant_id,
            operation_key=role, table_id=table_id, section_id=section_id,
            best_view=best_view, last_valid=None, progress_evidence=[], conflicts=[],
            extensions={}, errors=list(errors or []),
            provenance={"source": "core.save_correction", "reason": reason},
            created_ts=time.time(),
        )
    except (ValueError, OSError):
        return None
    return path


def pursue_single_figure_correction(
    *, run_dir: str | Path, participant_id: str, expected_chrononaut_id: str, candidate_block: dict | None,
    gm_transport, role: str = ROLE_CREATION, table_id: str | None = None, section_id: str | None = None,
    max_attempts: int = MAX_ADDITIONAL_REQUESTS, emit=None, forced_conflicts: list | None = None,
    original_request_id: str | None = None, original_evidence: dict | None = None,
    original_role: str | None = None, original_turn_idx: int | None = None, original_generation: int | None = None,
    restrict_drift_to_core_identity: bool = False,
    stop_check=None,
) -> CorrectionOutcome:
    """Treibt bis zu `max_attempts` zusätzliche SL-Ausgaben für EINE Figur
    (01_AUFTRAG_SAVEGATE.md §C) -- wiederaufnehmbar (Restart lädt denselben
    Datensatz über `creation_repair_key`, Zähler bleibt erhalten) und
    request-gebunden (`send_correction_turn`). Gibt `status="accepted"` mit
    dem final gültigen Block ODER `status="hold"` mit Begründung zurück --
    bei HOLD bleibt der zuletzt gültige (ältere) Stand des Aufrufers
    unangetastet (diese Funktion schreibt NIE einen Save, nur den eigenen
    Korrekturdatensatz).

    W51 (01_RESTAUFTRAG.md §3, Operator-/Terminalintegration): `emit`, analog
    zum bereits bestehenden `pursue_group_save_correction`-Parameter
    unten (gleiche Signatur `emit(kind: str, payload: dict)`), ist additiv
    und OPTIONAL (Default `None` -> No-op, exakt wie beim Gruppenpfad) --
    kein bestehender Aufrufer ohne `emit` aendert sein Verhalten. Reine
    Benachrichtigung ueber bereits vorhandene Zustandsuebergaenge (kein
    neuer Zustand, kein zusaetzlicher Versand); der Aufrufer (`core.
    creation_service.run_admitted_creation_dialog`) uebersetzt dies in
    `print_fn`-Text ('Speicherstand wird geprueft' / 'SL korrigiert Format,
    Versuch n/3') -- die bisher stumme Korrekturschleife wird dadurch fuer
    das Terminal (`ui/tui.py`, SCOPE.json semantic_constraints.ui 'pending
    save/correction status and controls') ehrlich sichtbar, OHNE eine neue
    Menuehierarchie oder einen neuen Store-Zustand.

    G02/SC06 (W54-Fix): `forced_conflicts`, additiv und OPTIONAL (Default
    `None` -> unveraendertes Verhalten jedes bestehenden Aufrufers), ist
    gesetzt, wenn der Aufrufer VOR diesem Aufruf bereits ueber
    `save_validation.extract_checked_single`/`find_duplicate_save_ids`
    erkannt hat, dass die Rohantwort mehrere Bloecke fuer
    `expected_chrononaut_id` mit ABWEICHENDEM Inhalt enthielt --
    `candidate_block` ist in diesem Fall `None` (KEIN Block darf als
    Kandidat gelten, 'darf NIE als einer der Bloecke erfolgreich
    uebernommen werden'), und die Ablehnung wird STATT der normalen
    Schema-/Bindungspruefung aus genau diesen Konflikten gebaut
    (`save_correction_domain.forced_conflict_acceptance`) -- die SL erhaelt
    dadurch die tatsaechliche Mehrdeutigkeitsmeldung statt eines
    generischen 'fehlender Block'-Textes.

    R12-W74/W75 (F02 Legacy-D-Herkunft): `original_request_id`/`original_
    evidence`/`original_role`/`original_turn_idx`/`original_generation`,
    ALLE additiv und OPTIONAL (Default `None` -> unveraendertes Verhalten
    jedes bestehenden Aufrufers, z.B. jeder direkte Testaufruf ohne diese
    Parameter). Dienen AUSSCHLIESSLICH als Rueckfall fuer einen bereits
    vorhandenen, echten `STATE_HOLD`-Datensatz, der VOR diesem Fix angelegt
    wurde und deshalb KEIN eigenes `"bound_block"` trägt (die Praesenz
    dieses Schluessels selbst entscheidet, NICHT eine Figuren-/ID-Liste).
    Der Aufrufer (`core.creation_service.run_admitted_creation_dialog`)
    uebergibt dafuer den `sl_request_id` des Onboarding-`pending_step` plus
    den dort zuletzt gespeicherten Originalentwurf, sowie (da die Korrektur-
    operation unter einer ANDEREN Operationsidentitaet laeuft als der
    urspruengliche Onboarding-Turn, s. `ROLE_CREATION` vs. `role=
    "creation_dialog"`) dessen eigenen `role`/`turn_idx` als
    `original_role`/`original_turn_idx`.

    R12-W75 (F02-PROVENANCE-Fix, C36s "fail-closed = keine Drift-Annahme
    erfinden statt Resume verweigern" AUSDRUECKLICH VERWORFEN): die blosse
    Existenz IRGENDEINES auflösbaren `original_request_id` legitimiert
    `original_evidence` NICHT mehr als Baseline. `_verify_legacy_provenance`
    (s. dort) verlangt eine POSITIVE Bindung -- der aufgeloeste Request MUSS
    zur erwarteten Originaloperation passen (Teilnehmer/Tisch/Abschnitt
    immer, Rolle/Turn/Generation soweit uebergeben) UND seine tatsaechlich
    gespeicherte Antwort MUSS -- ueber denselben Domainreader wie jede
    reguläre Korrekturantwort -- zu `expected_chrononaut_id` extrahiert
    BYTEGLEICH mit `original_evidence` sein. Fehlt die Herkunft, ist sie
    fremd/beschaedigt/mehrdeutig/widersprüchlich (getauschtes
    `original_evidence`), ist das Ergebnis `_LEGACY_PROVENANCE_REJECTED` --
    der Aufrufer haelt dann kontrolliert HOLD VOR jedem Transport/jeder
    Adoption (NICHT mehr `current_block=None` mit uebersprungener Drift-
    Pruefung). Der legitime Null-Tisch-/Neu-Figur-/Erstkandidat-Weg
    (`forced_conflicts`, `candidate_block=None` bei Erstanlage) bleibt davon
    UNBERUEHRT -- diese Pruefung greift, wenn der Schluessel GAR NICHT
    vorhanden ist (echter Legacy-Datensatz) ODER (R12-W76, F02-NULL-BINDING-
    Fix) wenn er vorhanden, aber `None` ist UND der Aufrufer dafuer
    UEBERHAUPT eine Herkunftsbehauptung mitbringt (`original_request_id`/
    `original_evidence`, mindestens eines gesetzt) -- bringt der Aufrufer
    GAR KEINE Behauptung mit (beide `None`, der normale Zustand fuer eine
    echte Erstanlage/Mehrdeutigkeit), bleibt `bound_block=None` unveraendert
    `current_block=None` (keine Drift-Baseline, weil nie eine existierte).
    NIE aus dem heutigen `candidate_block` dieses Aufrufs eine alte Bindung
    erfinden, NIE eine D-ID-Allowlist.

    N2R5-DRIFTFIX (ZR-N2R-ANSCHLUSS-20261019-R4): `restrict_drift_to_core_
    identity`, additiv und OPTIONAL (Default `False` -> unveraendertes
    Verhalten jedes bestehenden Aufrufers, insb. `pursue_group_save_
    correction` und jeder direkte Testfixture ohne diesen Parameter, z.B.
    A_R2_CREATION/A_R2_GROUP). NUR der echte Erschaffungsdialog (`core.
    creation_service.run_admitted_creation_dialog`s `_attempt_correction`)
    setzt ihn `True` -- dort ist `current_block` (die Vergleichsbasis fuer
    `detect_unjustified_drift`, s.u.) IMMER der eigene, zuletzt abgelehnte
    SL-Entwurf DIESES Dialogs, NIE ein bestehender kanonischer Spielerstand
    (ein solcher existiert fuer eine brandneue Figur per Definition noch
    nicht). Durchgereicht an `detect_unjustified_drift`s gleichnamigen
    Parameter -- verengt dort das Ergebnis auf Identitaet/Kerninhalt
    (char_id/name/callsign/level/Attribute/Inventar/Fortschritt/Wallet-
    Betrag); jede andere Flavor-Abweichung zwischen zwei Erschaffungs-
    entwuerfen bleibt dann NICHT mehr Drift und faellt durch dieselbe,
    bereits bestehende Schleife unten in `_reset_for_next_attempt` (neuer
    Korrekturversuch, verbraucht ein Attempt-Budget-Slot, erst nach
    `MAX_ADDITIONAL_REQUESTS` HOLD `attempt_budget_exhausted`) -- KEIN
    neuer Zustand, KEIN Bypass von Budget/Admission/Transport."""
    emit = emit or (lambda *_a, **_k: None)
    repair_key = save_correction_domain.creation_repair_key(participant_id, expected_chrononaut_id)
    if forced_conflicts:
        acceptance = save_correction_domain.forced_conflict_acceptance(forced_conflicts)
    else:
        acceptance = save_correction_domain.evaluate(candidate_block, expected_chrononaut_id)
    if acceptance.accepted:
        return CorrectionOutcome(status="accepted", block=candidate_block)
    # R12-SAVECOMPAT (02_SAVEVERTRAG.md §B): KEIN Wallet-Projektionsfallback
    # an DIESER Stelle (v.a. bewusst anders als ein frueherer Entwurf dieses
    # Fixes) -- diese Stelle laeuft fuer JEDEN Erstkandidaten, bevor
    # ueberhaupt ein Korrekturdatensatz existiert, und zahlreiche bestehende
    # Regressionstests nutzen GENAU einen bloss-zahligen Wallet-Fixture-Wert
    # als generischen, bequemen Ausloeser fuer eine beliebige Korrektur-
    # Zustandsmaschine (Legacy-Provenance/Generation-Mismatch/Window-Pause/
    # HOLD-vor-Transport etc.) -- ein hier eingebauter Sofort-Accept wuerde
    # deren gesamten Zustandsmaschinenpfad ueberspringen (empirisch durch
    # einen vollen `run_all.py`-Lauf erhaert: 24 vorher gruene Testdateien
    # schlugen fehl). Die wertgleiche Wallet-Normalisierung greift deshalb
    # NUR innerhalb des bereits laufenden Korrekturzyklus (s. unten, nach
    # einer tatsaechlich empfangenen SL-Antwort) -- dort, wo 02.B den realen
    # Fehlerfall (p01-Teilstand, GENERALREVIEW.md) tatsaechlich zeigte.

    record = load_or_init_record(
        run_dir, repair_key, persona_key=participant_id, char_id=expected_chrononaut_id,
        operation_key=role, table_id=table_id, section_id=section_id,
        errors=acceptance.feedback_items, original_block=candidate_block,
    )
    current_block = candidate_block
    current_acceptance = acceptance
    # R12-W77 (F02-LIFECYCLE-Fix, 01_BINDUNGSERHALT.md §A, L03-CHECKPOINT):
    # ein bereits BEGONNENER (nicht brandneuer) Datensatz -- `attempts_used
    # > 0` ist dafuer der einzige verlaessliche Indikator, s. `begin_attempt`/
    # `_reset_for_next_attempt` -- traegt seine gueltige Vergleichsbasis
    # bereits durabel in `bound_block`. Ein Resume in einem NEUEN
    # Prozessaufruf (Crash GENAU zwischen einem persistierten Konflikt-Reset
    # und dem naechsten `begin_attempt`) darf diese NICHT durch den frisch
    # uebergebenen `candidate_block`-Parameter DIESES Aufrufs ersetzen --
    # sonst genau derselbe Datenverlust wie im Retry-Loop unten, nur ueber
    # eine Prozessgrenze hinweg. STATE_HOLD/STATE_WINDOW_PAUSED/STATE_ADOPTED
    # bleiben ausgenommen -- die haben bereits ihre eigene, speziellere
    # Rueckbindung (Legacy-Provenance bzw. `adopted_block`) weiter unten UND
    # eigene SHAPE-Pruefung fuer einen korrupten `attempts_used` (bool/
    # String/ausserhalb des Bereichs, s. `invalid_resume_slot_shape`-Zweig).
    # Die Zustandspruefung steht deshalb BEWUSST VOR der `attempts_used`-
    # Typpruefung (kurzschliessend) -- sonst wuerde ein korrupter, nicht-
    # numerischer Wert (z.B. `"2"`) in GENAU diesen ausgenommenen Zustaenden
    # hier einen ungefangenen `TypeError` ausloesen, statt kontrolliert dem
    # bestehenden SHAPE-Check weiter unten ueberlassen zu werden.
    if (
        record["state"] not in (STATE_HOLD, STATE_WINDOW_PAUSED, STATE_ADOPTED)
        and isinstance(record.get("attempts_used"), int)
        and not isinstance(record.get("attempts_used"), bool)
        and record.get("attempts_used") > 0
    ):
        current_block = record.get("bound_block")
        current_acceptance = (
            save_correction_domain.evaluate(current_block, expected_chrononaut_id)
            if current_block is not None else acceptance
        )
    # Restart-Sicherheit (SC07): ein bereits TERMINAL abgeschlossener
    # Datensatz (HOLD nach Budget-Erschoepfung/Drift/Blockade, ODER bereits
    # adoptiert) wird NIE erneut angefasst -- kein neuer Versand, kein
    # erneutes Hochzaehlen, unabhaengig vom (ggf. neuen) `candidate_block`
    # dieses Aufrufs.
    #
    # R12-W73/W74 (Invarianten 1/2/3/4, F02 Caller/Record-Bindung): EIN HOLD
    # (auch ein bereits VOR diesem Fix gespeicherter Legacy-Datensatz, s.
    # `_window.is_resumable_pre_send_pause`) ODER ein bereits von einem
    # frueheren Aufruf dieser Funktion auf WINDOW_PAUSED migrierter
    # Datensatz wird NUR dann regulaer fortgesetzt, wenn (a) die AKTUELLEN
    # Caller-Identitaetsfelder (persona/char/role/table/section) GENAU mit
    # den gespeicherten Datensatzfeldern uebereinstimmen (F02: Ledger-
    # Abwesenheit fuer die ALTE Recordidentitaet darf KEINEN Versand unter
    # einer ANDEREN Calleridentitaet legitimieren -- ein Mismatch bleibt
    # TERMINAL, bevor ueberhaupt die Fenster-/Ledger-Pruefung greift) UND
    # (b) er NACHWEISLICH am Deadline-vor-Versand-Marker blockiert wurde UND
    # der Slot ueber die volle Ledger-Abwesenheits-/Durabilitaetspruefung
    # entweder NIE einen Requestdatensatz erhalten hat ODER bereits ein
    # durabler Erfolg vorliegt. Jeder andere HOLD/WINDOW_PAUSED-Grund
    # (Budget/Drift/Blockade/unklarer Versand/...) bleibt TERMINAL -- KEIN
    # STATE_VALIDATING, KEIN `begin_attempt`, `attempts_used` bleibt in
    # BEIDEN Zweigen unveraendert.
    #
    # R12-W74 (F02 "Keine spekulative Migration vor Admission"): KEIN
    # eigener `mark_window_paused`-Aufruf mehr HIER -- der Datensatz bleibt
    # bytegleich (`state` unveraendert `hold`/`window_paused`), solange nur
    # die Resumierbarkeit FESTGESTELLT, aber noch kein echter neuer
    # `send_correction_turn`-Versuch unternommen wurde. Eine tatsaechliche
    # Zustandstransition erfolgt NUR noch ueber den bereits bestehenden
    # `outcome.blocked`-Zweig unten (NACH einer frischen Admission-Pruefung)
    # ODER ueber die regulaere Antwortverarbeitung (`record_correction_
    # received`/`mark_adopted`/`mark_hold`), NIE spekulativ VOR einem
    # tatsaechlichen Versuch.
    if record["state"] in (STATE_HOLD, STATE_WINDOW_PAUSED):
        record_identity = (
            record.get("persona_key"), record.get("char_id"), record.get("operation_key"),
            record.get("table_id"), record.get("section_id"),
        )
        caller_identity = (participant_id, expected_chrononaut_id, role, table_id, section_id)
        # R-P5 (ZR-RECOVERY-OFFLINE-20261015-R1, 03_RECOVERY_VERTRAG.md
        # §R-P5): ein TERMINALER Drift-Hold (state=hold, last_reason=
        # unjustified_semantic_drift) ist per Konstruktion NIE ein
        # `_window.is_resumable_pre_send_pause`-Fall (das deckt nur NACHWEISLICH
        # unversandte Deadline-vor-Versand-Bloecke ab) -- ohne eine vom
        # Betreiber bewusst ueber `recovery_ops.apply_p5` erteilte, exakt
        # gebundene Einmalautorisierung bleibt er deshalb unveraendert
        # terminal (naechster Zweig unten). `try_consume_p5_allowance`
        # liefert NUR dann `True`, wenn genau EINE solche, noch nicht fuer
        # einen ANDEREN Vorzustand verbrauchte Autorisierung existiert --
        # KEIN Anheben von `MAX_ADDITIONAL_REQUESTS`, KEIN Reset des
        # Zaehlers. `recovery_extra_attempt` wird additiv im Datensatz
        # mitgefuehrt, damit ein Neustart NACH diesem Punkt (record bereits
        # `validating`, s.u.) den while-Loop weiterhin auf GENAU diesen
        # einen zusaetzlichen Versuch begrenzt (s. `recovery_extra_attempt_
        # opened` vor dem Loop) -- "bloss HOLD->validating" alleine wuerde
        # sonst das alte Mehrversuchsverhalten (bis `MAX_ADDITIONAL_
        # REQUESTS`) reaktivieren.
        # R2-GATE-Fix (GENERALREVIEW.md §5, 04_NAECHSTER_BAU_R2.md "GATE";
        # Originalbeleg `probe_p5_gates.py`s `stop_before_consume`): ein
        # bereits GESETZTER Stop / ein abgelaufenes Fenster / ein bekannt
        # unzureichendes Budget/Requestcap muss VOR jedem Grantverbrauch
        # UND VOR jeder `attempts_used`-Aenderung blockieren, mit NULL
        # physischen Requests (03_RECOVERY_VERTRAG.md §GATE). Im R1 wurde
        # `recovery_ops.try_consume_p5_allowance` (markiert den Grant
        # `consumed=True`) hier bereits aufgerufen, OBWOHL der naechste
        # `begin_attempt` (erhoeht `attempts_used`) und der eigentliche
        # `send_correction_turn` erst SPAETER im `while`-Loop unten auf das
        # Gate treffen -- ein bereits gesetzter Stop liess den Grant/Slot
        # trotzdem bereits verbraucht zurueck (Beleg: `consumed=true`/
        # `attempts_used=2` VOR dem Stop-Check persistiert). Der Fix prueft
        # das GENAU DIESELBE schreibfreie Gate (`read_admission_block`, auch
        # von `send_correction_turn` selbst verwendet) VOR dem P5-eligiblen
        # Zweig -- blockiert es, wird GAR NICHTS verbraucht/veraendert
        # (Grant bleibt unberuehrt, `attempts_used` bleibt unveraendert),
        # und es wird sofort HOLD zurueckgegeben.
        p5_grant_eligible = (
            record["state"] == STATE_HOLD and record_identity == caller_identity
            and record.get("last_reason") == recovery_ops.P5_REQUIRED_REASON
        )
        p5_consumed = False
        if p5_grant_eligible:
            gm_output_limit = getattr(gm_transport, "output_limit_tokens", None)
            gm_route = getattr(gm_transport, "base_url", None)
            # R2-N1-Fix (GENERALREVIEW.md §4 GATE, `p5_known_reservation_
            # insufficient`): die vorige Fassung rief `read_admission_block`
            # OHNE `reserved_usd` auf -- das faellt dort auf die PAUSCHALE
            # Ein-Turn-Schaetzung zurueck (`_synthetic_prices()[1]`), NICHT
            # auf die tatsaechlich fuer DIESEN P5-Zusatzversuch beabsichtigte
            # Reservierung. Ein Restbudget, das fuer die Pauschale reicht,
            # aber NICHT fuer den echten, deutlich teureren Korrekturtext
            # (realer Wiretext + Outputlimit), liess den Grant/`attempts_
            # used` dadurch VOR dem eigentlichen, spaeteren Dispatchguard in
            # `send_correction_turn` bereits verbrauchen (Originalbeleg:
            # `max_usd=0.11791`, tatsaechliche Reserve `1.50291` ->
            # faelschlich `consumed=true`/`attempts_used=2`, erst danach
            # HOLD). Fix: dieselbe Nachricht, die `send_correction_turn`
            # GLEICH NACH diesem Gate fuer GENAU diesen Versuch senden wuerde
            # (`save_correction_domain.build_correction_message`, identischer
            # `attempt_no`/`acceptance`/`original_block` wie im folgenden
            # `while`-Loop), wird HIER VORAB mit derselben `reservation_for_
            # wire_text`-Funktion wie jeder reale Versand reserviert UND vor
            # jedem Grant-/`attempts_used`-Verbrauch gegen Stop/Deadline/
            # Budget/Requestcap geprueft -- keine neue Preisannahme, keine
            # Timeoutaenderung, nur dieselbe bereits bestehende
            # Reservationsfunktion mit dem tatsaechlich beabsichtigten Text.
            pending_block = record.get("bound_block")
            pending_acceptance = (
                save_correction_domain.evaluate(pending_block, expected_chrononaut_id)
                if pending_block is not None else acceptance
            )
            pending_attempt_no = record.get("attempts_used", 0) + 1
            pending_message = save_correction_domain.build_correction_message(
                persona_key=participant_id, char_id=expected_chrononaut_id,
                operation_label=f"{role}:{participant_id}", acceptance=pending_acceptance,
                original_block=pending_block, attempt_no=pending_attempt_no, max_attempts=max_attempts,
            )
            # BF-3 (PR #3317-Nachzug 2026-11-23): dasselbe History-/RAG-Vorabmass
            # wie der Sendepfad oben und der Runtime-GM-Turn (FROZEN) -- das
            # Vorabgate muss mit demselben Kostenbezug pruefen, mit dem gleich
            # danach reserviert/gebucht wird. Duck-typed/optional (Default 0/False).
            pending_history_chars = getattr(gm_transport, "wire_history_chars", 0)
            pending_kb_configured = getattr(gm_transport, "kb_configured", False)
            pending_reserved_usd = reservation_for_wire_text(
                pending_message, output_limit_tokens=gm_output_limit,
                additional_wire_chars=pending_history_chars, kb_configured=pending_kb_configured,
            )
            # P5-Marker (N3, 01 §"Materielle Restfehler", 02 Block E): dieses
            # Vorabgate prüfte bislang IMMER mit `dollar_billed=True` (Default) --
            # derselbe tatsächliche Instanzmarker wie bei `send_correction_turn`
            # (s. dort, `getattr(gm_transport, "is_dollar_billed", True)`) wird
            # jetzt auch hier weitergegeben, damit ein lokaler unpriced-Transport
            # bei `max_usd=0` nicht am Cloud-Dollarcheck haengenbleibt. Nur diese
            # EINE Weitergabe -- Grant-/Recovery-/Settlement-/Requestlogik
            # unveraendert; Stop-/Zeit-/Deadline-/Cap-Gates bleiben unveraendert
            # VOR jedem Grantverbrauch wirksam (dieselbe `read_admission_block`-
            # Gate-Funktion wie zuvor, nur mit korrektem `dollar_billed`).
            gate_blocked, gate_reason = read_admission_block(
                run_dir, reserved_usd=pending_reserved_usd,
                output_bound_known=(gm_output_limit is not None), route=gm_route,
                table_id=table_id, dollar_billed=getattr(gm_transport, "is_dollar_billed", True),
            )
            if gate_blocked:
                return CorrectionOutcome(status="hold", reason=f"gate_blocked_before_consume:{gate_reason}")
            p5_consumed = recovery_ops.try_consume_p5_allowance(run_dir, repair_key=repair_key, record=record)
        if p5_consumed:
            current_block = record.get("bound_block")
            current_acceptance = (
                save_correction_domain.evaluate(current_block, expected_chrononaut_id)
                if current_block is not None else acceptance
            )
            record = dict(record)
            record["state"] = STATE_VALIDATING
            record["recovery_extra_attempt"] = True
            record["errors"] = list(current_acceptance.feedback_items)
            record["updated_ts"] = time.time()
            _write_record(run_dir, repair_key, record)
        elif record_identity != caller_identity or not _window.is_resumable_pre_send_pause(run_dir, record):
            last_reason = record.get("last_reason") or "hold"
            # N2R5-BESTEFFORT: ein Prozess-Neustart GENAU zwischen diesem
            # `mark_hold(..., reason="attempt_budget_exhausted")` (s.o.) und
            # der Finalisierung durch den Aufrufer darf den bereits dort
            # gebundenen Best-Effort-Kandidaten (`bound_block`) NICHT
            # verlieren -- NUR fuer GENAU diesen Grund; jeder andere
            # terminale Grund (insbesondere `unjustified_semantic_drift`)
            # bleibt UNVERAENDERT ohne `block`.
            #
            # R4-CALLER-BINDUNG (02_JETZT_ENTWICKELN.md §2): der Best-Effort-
            # Block darf NUR an GENAU DENSELBEN Aufrufer zurueckgegeben werden,
            # der den `attempt_budget_exhausted`-Hold erzeugt hat
            # (`record_identity == caller_identity`). Wir erreichen diesen elif
            # auch bei einem FREMDEN Aufrufer (`record_identity !=
            # caller_identity`, erster Oder-Zweig oben) -- ein solcher Fremd-
            # Caller darf KEINEN uebernehmbaren Block erhalten (sonst
            # fremde Caller-Bindung, 02 §2). Nur der passende Resume
            # desselben Callers behaelt Best-Effort.
            resumed_block = (
                record.get("bound_block")
                if last_reason == "attempt_budget_exhausted" and record_identity == caller_identity
                else None
            )
            return CorrectionOutcome(status="hold", reason=last_reason, block=resumed_block)
        else:
            # R12-W75 (F02-SHAPE): `record["attempts_used"]` wird unten DIREKT
            # als `attempt_no` wiederverwendet (der Resume-Zweig des `while`
            # unten erreicht den `STATE_VALIDATING`-Zweig NICHT, der sonst
            # `begin_attempt` vor jedem Versand aufruft) -- ein korrupter Wert
            # (bool statt int, oder ausserhalb des gueltigen offenen Slotbereichs
            # 1..max_attempts, z.B. `4`) darf deshalb HIER, VOR jedem Transport,
            # nicht unbemerkt durchrutschen (W74-Bug: ein solcher Wert erreichte
            # bisher den synthetischen Transport-Versuch und hinterliess einen
            # `sent`-Ledger-Record, bevor der Ledger selbst den Typ ablehnte).
            resumed_attempts_used = record.get("attempts_used")
            if (
                not isinstance(resumed_attempts_used, int) or isinstance(resumed_attempts_used, bool)
                or not (1 <= resumed_attempts_used <= max_attempts)
            ):
                mark_hold(run_dir, repair_key, reason="invalid_resume_slot_shape")
                emit("save_correction_hold", {
                    "participant_id": participant_id, "char_id": expected_chrononaut_id,
                    "reason": "invalid_resume_slot_shape",
                })
                return CorrectionOutcome(status="hold", reason="invalid_resume_slot_shape")
            # F02 Entwurfs-/Original-Bindung: die Drift-Baseline fuer DIESEN
            # Resume ist der durabel GEBUNDENE Originalentwurf -- NIE der
            # (evtl. ausgetauschte) `candidate_block` dieses Aufrufs. Ein
            # Datensatz unter diesem Fix traegt `"bound_block"` IMMER (auch als
            # `None`, s. `load_or_init_record`/`begin_attempt`/`_reset_for_
            # next_attempt`); nur ein echter VOR diesem Fix geschriebener
            # Legacy-Datensatz hat den Schluessel GAR NICHT.
            #
            # R12-W76 (F02-NULL-BINDING-Fix, 01_POSITIVE_WIEDERAUFNAHMEBINDUNG.md
            # §A): `bound_block is None` (Schluessel vorhanden ODER abwesend) ist
            # KEIN Beweis fuer eine erlaubte freie Neuerstellung -- nur die
            # Schluessel-ABWESENHEIT allein darf laenger den caller-gelieferten
            # `_verify_legacy_provenance`-Rueckfall ausloesen (C36s verworfene
            # Lesart). Die Fallunterscheidung (b) vs (c) haengt daran, ob der
            # Aufrufer UEBERHAUPT eine Herkunftsbehauptung mitbringt
            # (`original_request_id`/`original_evidence`, mind. eines gesetzt --
            # NICHT der heutige `candidate_block`, KEINE D-ID-Allowlist):
            #   (b) Behauptung vorhanden (die Figur ist nachweislich KEINE
            #       Erstanlage, z.B. ein bereits belegter Entwurf/Fehler) ->
            #       DIESELBE positive Verifikation wie beim echten Legacy-Pfad;
            #       scheitert sie, kontrolliertes HOLD -- NIE ein Drift-Skip.
            #   (c) KEINE Behauptung (beide `None`) -> echte Erstanlage/
            #       Mehrdeutigkeitskonflikt (`forced_conflicts`/fehlender
            #       Erstkandidat) bleibt UNBERUEHRT ueber den bestehenden Weg
            #       korrigierbar (`current_block=None` -> `acceptance` dieses
            #       Aufrufs, keine Drift-Pruefung -- es gab nie eine
            #       wohldefinierte Baseline, s.u.).
            needs_legacy_verification = "bound_block" not in record or (
                record.get("bound_block") is None
                and (original_request_id is not None or original_evidence is not None)
            )
            if needs_legacy_verification:
                verified_block = _verify_legacy_provenance(
                    run_dir, record=record, participant_id=participant_id,
                    expected_chrononaut_id=expected_chrononaut_id, table_id=table_id, section_id=section_id,
                    original_request_id=original_request_id, original_evidence=original_evidence,
                    original_role=original_role, original_turn_idx=original_turn_idx,
                    original_generation=original_generation,
                )
                if verified_block is _LEGACY_PROVENANCE_REJECTED:
                    # R12-W75/W76 (F02-PROVENANCE): fehlende/fremde/beschaedigte/
                    # widersprüchliche Herkunft ist ein kontrollierter HOLD VOR
                    # jedem Transport/jeder Adoption -- NICHT `current_block=
                    # None` mit uebersprungener Drift-Pruefung (C36s Auslegung
                    # ausdruecklich verworfen, s. Docstring).
                    mark_hold(run_dir, repair_key, reason="legacy_provenance_unverified")
                    emit("save_correction_hold", {
                        "participant_id": participant_id, "char_id": expected_chrononaut_id,
                        "reason": "legacy_provenance_unverified",
                    })
                    return CorrectionOutcome(status="hold", reason="legacy_provenance_unverified")
                current_block = verified_block
            else:
                current_block = record.get("bound_block")
            current_acceptance = (
                save_correction_domain.evaluate(current_block, expected_chrononaut_id)
                if current_block is not None else acceptance
            )
    if record["state"] == STATE_ADOPTED:
        # G01/SC03/SC09/SC13/SC14 (W54-Fix, analog W53-SS7 im Gruppenpfad
        # unten): ein Neustart darf NIE den (hier erneut vom Aufrufer
        # uebergebenen) `candidate_block` als "accepted" zurueckgeben --
        # bei einem Crash NACH diesem `mark_adopted` (s. unten) UND VOR dem
        # terminalen `onboarding.complete_with_save` des Aufrufers ist
        # `candidate_block` dieses Aufrufs IMMER der alte, bereits
        # abgelehnte Entwurf (der Aufrufer kennt die tatsaechlich
        # akzeptierte Antwort an dieser Stelle nicht mehr -- sie wurde nie
        # lokal durabel gemacht). Die einzige vertrauenswuerdige Quelle ist
        # der durabel mit `state="adopted"` persistierte `adopted_block`.
        # Fehlt er (Altrecord vor diesem Fix) oder besteht er die volle
        # Re-Pruefung gegen BEIDE v7-Schemas nicht mehr, ist das ein
        # inkonsistenter Dauerbeleg: kontrolliertes HOLD statt einer
        # Vermutung ueber den Rueckgabewert.
        durable_block = record.get("adopted_block")
        if durable_block is None:
            mark_hold(run_dir, repair_key, reason="adopted_without_durable_block")
            emit("save_correction_hold", {
                "participant_id": participant_id, "char_id": expected_chrononaut_id,
                "reason": "adopted_without_durable_block",
            })
            return CorrectionOutcome(status="hold", reason="adopted_without_durable_block")
        durable_acceptance = save_correction_domain.evaluate(durable_block, expected_chrononaut_id)
        if not durable_acceptance.accepted:
            mark_hold(run_dir, repair_key, reason="adopted_durable_block_failed_revalidation")
            emit("save_correction_hold", {
                "participant_id": participant_id, "char_id": expected_chrononaut_id,
                "reason": "adopted_durable_block_failed_revalidation",
            })
            return CorrectionOutcome(status="hold", reason="adopted_durable_block_failed_revalidation")
        return CorrectionOutcome(status="accepted", block=durable_block)

    emit("save_validation_check", {
        "participant_id": participant_id, "char_id": expected_chrononaut_id, "role": role,
    })

    # R12-W74 (F02): `current_block`/`current_acceptance` sind bereits oben
    # gesetzt -- fuer einen BRANDNEUEN Datensatz unveraendert `candidate_
    # block`/`acceptance` dieses Aufrufs, fuer einen RESUME aus HOLD/
    # WINDOW_PAUSED der durabel GEBUNDENE Originalentwurf (NIE der hier
    # erneut uebergebene `candidate_block`, s. Kommentar oben).
    #
    # R-P5 (03_RECOVERY_VERTRAG.md §R-P5, "Einmaligkeit muss auch den
    # internen while-Loop begrenzen"): additiv im Datensatz gebunden (s.
    # `recovery_ops.try_consume_p5_allowance`-Aufrufstelle oben) -- RESTART-
    # FEST, weil `record.get("recovery_extra_attempt")` hier NEU aus dem
    # (ggf. erst jetzt frisch geladenen) Datensatz gelesen wird, nicht nur
    # innerhalb desselben Aufrufs gesetzt. Ein auf diesem Weg eroeffneter
    # Slot ist IMMER der letzte -- jedes Ergebnis ausser einer vollstaendig
    # akzeptierten Antwort fuehrt unten direkt zu HOLD, NIE zu einem
    # weiteren `_reset_for_next_attempt`/dritten Versand, unabhaengig vom
    # verbleibenden `MAX_ADDITIONAL_REQUESTS`-Budget.
    recovery_extra_attempt_opened = bool(record.get("recovery_extra_attempt"))
    while True:
        # R5 A (ZR-BETREIBER-GASTERSCHAFFUNG-20261105-R5, 01_NACHZUG.md §2,
        # GUEST-OPERATOR.md §3): die Korrekturstrecke honoriert denselben
        # adressierten Betreiber-Stop wie der aeussere Dialogloop -- VOR jedem
        # weiteren Korrektur-Request (`send_correction_turn` -> `gm_transport.
        # turn`) fuer genau diese laufende Operation/Generation pruefen. Gewinnt
        # der Stop, endet die Korrektur terminal ('stopped'); der aeussere
        # Dialog meldet dann ebenfalls 'stopped' und publiziert nicht. `stop_
        # check is None` (Mensch-/Community-/jeder bestehende Aufrufer): bytegleich.
        if stop_check is not None and stop_check():
            return CorrectionOutcome(status="stopped", reason="operator_creation_stop_committed")
        # Restart-Sicherheit (SC09/SC13): `state` unterscheidet "noch kein
        # Slot fuer die naechste Antwort eroeffnet" (`validating` -- gilt
        # initial UND nach jeder vollstaendig ausgewerteten, nicht
        # akzeptierten Antwort ohne Drift) von "Slot `attempts_used` wurde
        # bereits begonnen, aber diese ODER eine fruehere Prozessinstanz
        # hat seine Auswertung noch nicht abgeschlossen" (`correction_
        # pending`/`correction_received`, z.B. nach einem Crash GENAU
        # zwischen Versand und Entscheidung). NUR im ersten Fall wird
        # `attempts_used` erhoeht (ein neuer Slot wird eroeffnet, verbraucht
        # Budget) -- im zweiten Fall wird GENAU DERSELBE Slot erneut
        # angefragt; `send_correction_turn` liefert dafuer die bereits
        # durabel empfangene Antwort zurueck (kein Zweitversand), statt
        # stillschweigend auf den naechsten Slot vorzuruecken oder den
        # bereits gezaehlten Versuch zu verdoppeln.
        if record["state"] == STATE_VALIDATING:
            if attempts_exhausted(record, max_attempts):
                mark_hold(run_dir, repair_key, reason="attempt_budget_exhausted")
                emit("save_correction_hold", {
                    "participant_id": participant_id, "char_id": expected_chrononaut_id,
                    "reason": "attempt_budget_exhausted",
                })
                compat_path = _write_compat_export_on_exhaustion(
                    run_dir, repair_key=repair_key, participant_id=participant_id,
                    char_id=expected_chrononaut_id, role=role, table_id=table_id, section_id=section_id,
                    best_view=current_block, errors=current_acceptance.feedback_items,
                    reason="attempt_budget_exhausted",
                )
                # N2R5-BESTEFFORT (Flo-Design, ZR-N2R-ANSCHLUSS-20261020-
                # FINALRUN3): `block=current_block` ist additiv (Default
                # `None`, kein bestehender Aufrufer liest `.block` bei
                # `status="hold"`) -- liefert dem EINZIGEN vorgesehenen
                # Konsumenten (`core.creation_service.
                # run_admitted_creation_dialog`) den letzten Kandidaten
                # dieser Figur, damit er ihn best-effort finalisieren kann,
                # statt terminal zu pausieren. `current_block` ist hier NIE
                # ein durch Drift abgelehnter Kandidat (der fuehrt weiter
                # unten zu einem eigenen `unjustified_semantic_drift`-HOLD
                # OHNE `block`, UNVERAENDERT terminal) -- nur `None`, wenn
                # es (G02/SC06-Mehrdeutigkeitskonflikt) nie einen
                # wohldefinierten EINEN Kandidaten gab; der Aufrufer bleibt
                # dann unveraendert terminal HOLD.
                return CorrectionOutcome(
                    status="hold", reason="attempt_budget_exhausted", block=current_block,
                    compat_export_path=str(compat_path) if compat_path else None,
                )
            record = begin_attempt(run_dir, repair_key, original_block=current_block)

        attempt_no = record["attempts_used"]
        emit("save_correction_attempt", {
            "participant_id": participant_id, "char_id": expected_chrononaut_id,
            "attempt_no": attempt_no, "max_attempts": max_attempts,
        })
        message = save_correction_domain.build_correction_message(
            persona_key=participant_id, char_id=expected_chrononaut_id,
            operation_label=f"{role}:{participant_id}", acceptance=current_acceptance,
            original_block=current_block, attempt_no=attempt_no, max_attempts=max_attempts,
        )
        outcome = send_correction_turn(
            run_dir, role=role, table_id=table_id, section_id=section_id, participant=participant_id,
            turn_idx=attempt_no, outgoing_text=message, gm_transport=gm_transport,
        )
        if outcome.blocked:
            reason = outcome.reason or "blocked"
            # R12-W73 (Invarianten 1/3/5): ein NACHWEISLICH unversandter
            # Deadline-vor-Versand-Block (egal ob dies der erste Block
            # dieses Slots ist ODER ein wiederholter Block nach einem
            # bereits erfolgten WINDOW_PAUSED-Resume-Versuch, s.o.) wird
            # NICHT terminal -- idempotent (kein Write bei gleichbleibendem
            # `reason`) pausiert, KEIN Loop, KEIN Zaehler-/Metadatenchange.
            if _window.is_pre_send_deadline_reason(reason) and _window.slot_never_sent(
                run_dir, role=role, table_id=table_id, section_id=section_id,
                turn_idx=attempt_no, participant=participant_id,
            ):
                mark_window_paused(run_dir, repair_key, reason=reason)
                emit("save_correction_hold", {
                    "participant_id": participant_id, "char_id": expected_chrononaut_id,
                    "reason": reason,
                })
                return CorrectionOutcome(status="hold", reason=reason)
            mark_hold(run_dir, repair_key, reason=reason)
            emit("save_correction_hold", {
                "participant_id": participant_id, "char_id": expected_chrononaut_id,
                "reason": reason,
            })
            return CorrectionOutcome(status="hold", reason=reason)

        record = record_correction_received(run_dir, repair_key, request_id=outcome.request_id)

        # R-SCF-A (02_SAVEVERTRAG.md §A "Alle Antworten, inklusive
        # abgeschnittener, vor der Weiterverarbeitung dauerhaft und
        # append-only mit Run/Figur/Abschnitt/Requestbindung sichern"):
        # JEDE tatsaechlich empfangene rohe SL-Antwort dieser Figur wird
        # HIER archiviert, BEVOR irgendeine Extraktion/Annahme/Drift-
        # Pruefung stattfindet -- unabhaengig davon, ob sie spaeter
        # akzeptiert/verworfen/mehrdeutig eingestuft wird. Reiner additiver
        # Seiteneffekt (append-only Datei, s. `core.save_compatibility.
        # archive_raw_response`), AENDERT NICHTS am bestehenden `record`/
        # Kontrollfluss.
        save_compatibility_core.archive_raw_response(
            run_dir, repair_key=repair_key, char_id=expected_chrononaut_id, section_id=section_id,
            table_id=table_id, attempt_no=attempt_no, request_id=outcome.request_id,
            raw_text=outcome.text or "",
        )

        # R6 A (ZR-BETREIBER-GASTERSCHAFFUNG-20261105-R6, 01_NACHZUG.md §A,
        # GUEST-PUBLICATION.md §2): die Korrekturantwort ist jetzt durabel
        # empfangen (`record_correction_received` oben) UND roh archiviert
        # (`archive_raw_response`) -- ehrlich verbucht. Der Stopcheck am
        # Loop-Top wird NUR vor einem weiteren Versand erreicht; eine waehrend
        # GENAU DIESES Korrektur-Requests gewonnene Stopentscheidung wuerde bei
        # einer nun GUELTIGEN Antwort sonst nicht gesehen, weil der Weg direkt
        # zu `mark_adopted`/`accepted` (unten) zurueckkehrt, ohne die Schleife
        # erneut zu durchlaufen. Deshalb GENAU HIER, nach der Verbuchung und VOR
        # jeder inneren Annahme/Adoption, denselben generationsgebundenen Stop
        # erneut pruefen. Gewinnt er, endet die Korrektur terminal ('stopped');
        # die empfangene Antwort bleibt verbucht, wird aber NICHT adoptiert/
        # publiziert (der aeussere Dialog meldet dann ebenfalls 'stopped').
        # `stop_check is None` (Mensch-/Community-/jeder bestehende Aufrufer):
        # bytegleich -- kein zweiter Korrekturloop.
        if stop_check is not None and stop_check():
            return CorrectionOutcome(status="stopped", reason="operator_creation_stop_committed")

        # G02/SC06 (W54-Fix): strikter, mehrdeutigkeitssicherer
        # Extraktionspfad fuer die Korrekturantwort -- sieht ALLE rohen
        # Kandidaten fuer `expected_chrononaut_id` in dieser EINEN Antwort,
        # BEVOR irgendeine Auswahl getroffen wird (statt des verlustbehafteten
        # 'erster gewinnt' aus `saves.extract_all_saves`).
        new_candidate, new_conflicts = save_correction_domain.extract_checked_single(
            outcome.text or "", expected_chrononaut_id,
        )
        if new_candidate is None:
            # Entweder keine auswertbare/zur Figur passende Antwort ODER
            # (falls `new_conflicts` nicht leer) mehrere rohe Bloecke
            # derselben char_id/save_id mit ABWEICHENDEM Inhalt -- in
            # BEIDEN Faellen wird KEIN Kandidat uebernommen. Bei einem
            # echten Konflikt wird die SL zusaetzlich explizit auf die
            # Mehrdeutigkeit hingewiesen (statt des zuletzt bekannten
            # generischen Fehlerkatalogs), damit der naechste Versuch (falls
            # Budget verbleibt) gezielt eine EINDEUTIGE Antwort anfordert.
            if new_conflicts:
                # R12-W77 (F02-LIFECYCLE-Fix, 01_BINDUNGSERHALT.md §A): eine
                # mehrdeutige Zwischenantwort hebt die bereits belegte
                # Vergleichsbasis NICHT mehr auf -- `current_block` bleibt
                # der zuletzt durabel gebundene Originalentwurf (NICHT
                # `None`). Konfliktfeedback an die SL (`current_acceptance`
                # fuer die naechste Nachricht) und das Recht auf
                # Inhaltsaenderung bleiben getrennt: die Drift-Pruefung
                # weiter unten rekonstruiert ihre `error_paths` IMMER frisch
                # aus `current_block` selbst (s. dort), NIE aus diesem
                # `current_acceptance`-Objekt -- ein spaeterer Versuch, der
                # GENAU denselben Inhalt (oder eine zulaessige Formatkorrektur
                # an einem tatsaechlich gemeldeten Fehlerpfad) liefert, bleibt
                # deshalb weiterhin annehmbar; eine echte Umbenennung bleibt
                # weiterhin Drift.
                current_acceptance = save_correction_domain.forced_conflict_acceptance(new_conflicts)
            if recovery_extra_attempt_opened:
                # R-P5: der ueber `recovery_ops` gebundene zusaetzliche Slot ist
                # IMMER der letzte -- eine unauswertbare/mehrdeutige Antwort
                # darauf ist KEIN dritter automatischer Korrekturversuch (03
                # §R-P5: "sicherer Abschluss/HOLD ohne automatische dritte
                # Korrekturanfrage").
                mark_hold(run_dir, repair_key, reason="recovery_extra_attempt_exhausted")
                emit("save_correction_hold", {
                    "participant_id": participant_id, "char_id": expected_chrononaut_id,
                    "reason": "recovery_extra_attempt_exhausted",
                })
                compat_path = _write_compat_export_on_exhaustion(
                    run_dir, repair_key=repair_key, participant_id=participant_id,
                    char_id=expected_chrononaut_id, role=role, table_id=table_id, section_id=section_id,
                    best_view=current_block, errors=current_acceptance.feedback_items,
                    reason="recovery_extra_attempt_exhausted",
                )
                return CorrectionOutcome(
                    status="hold", reason="recovery_extra_attempt_exhausted",
                    compat_export_path=str(compat_path) if compat_path else None,
                )
            record = _reset_for_next_attempt(
                run_dir, repair_key, errors=current_acceptance.feedback_items, original_block=current_block,
            )
            continue

        # R12-SAVECOMPAT (02_SAVEVERTRAG.md §B, GENERALREVIEW.md): BEVOR die
        # neue Antwort gegen die bestehende Drift-/Annahmepruefung laeuft,
        # wird sie durch die reine, wertgleiche CU-Retention-Projektion
        # gereicht (ZEITRISS-eigene `currency:"CU"` aus dem geschlossenen
        # Exportwallet entfernt, NIE verworfen -- bleibt in der Rettungs-
        # sicht; der tatsaechlich im p01-Teilstand aufgetretene Fehler).
        # BEWUSST NUR diese eine Regel (NICHT der zusaetzliche Zahl->
        # balance-Wrap, `save_compatibility_domain.RULE_NUMBER_TO_BALANCE`
        # -- der ist bereits lange vor diesem Fix durch die unveraenderte
        # `detect_unjustified_drift`/`_is_allowed_amount_wrap`-Ausnahme
        # abgedeckt UND zahlreiche bestehende Regressionstests verwenden
        # einen DURCHGAENGIG bloss-zahligen Wallet-Fixturewert gezielt als
        # 'die SL liefert NIE eine gueltige Korrektur'-Ausloeser fuer
        # Budget-Erschoepfungs-/HOLD-Pfade, die mit Wallets nichts zu tun
        # haben -- eine zusaetzliche automatische Zahl-Wrap-Projektion
        # GENAU hier wuerde deren Fixture canceln, empirisch belegt durch
        # einen vollen `run_all.py`-Lauf). `new_candidate_for_check`
        # ersetzt den Rohkandidaten NUR fuer die Annahme-/Drift-/
        # Adoptionslogik dieses Versuchs; die Projektion ist durch
        # Konstruktion wertgleich (keine neue Drift-Kategorie noetig).
        new_projection = save_compatibility_domain.project_wallets_in_block(
            new_candidate, rules=save_compatibility_domain.CU_ONLY_RULES,
        )
        new_candidate_for_check = new_projection.canonical_candidate
        new_acceptance = save_correction_domain.evaluate(new_candidate_for_check, expected_chrononaut_id)
        # G02/SC06: `current_block` ist `None`, wenn der zuletzt
        # ausgewertete Slot ein erkannter Mehrdeutigkeitskonflikt war (kein
        # einzelner Caller-Kandidat, s. oben) -- es gibt dann KEINE
        # wohldefinierte EINE vorherige Fassung, gegen die eine Drift
        # sinnvoll gemessen werden koennte (mehrere widersprechende
        # Rohbloecke sind keine gemeinsame Basis). Die neue Antwort wird in
        # diesem Fall NUR auf Schema/Bindung geprueft (wie ein ganz neuer
        # erster Versuch), keine Drift-Pruefung.
        if current_block is None:
            drift = []
        else:
            # R12-SAVECOMPAT: dieselbe (engere, CU-only) Wallet-Projektion
            # wird SYMMETRISCH auch auf die Vergleichsbasis angewendet --
            # sonst wuerde ein bereits im Vorgaengerentwurf vorhandenes
            # CU-Feld eine kuenstliche Drift gegenueber der frisch
            # normalisierten neuen Antwort erzeugen (genau der reale Fehler,
            # der den p01-Teilstand in `last_reason=unjustified_semantic_
            # drift` festsetzte, obwohl Betrag und Save unveraendert waren).
            current_block_for_check = save_compatibility_domain.project_wallets_in_block(
                current_block, rules=save_compatibility_domain.CU_ONLY_RULES,
            ).canonical_candidate
            # R12-W77 (F02-LIFECYCLE-Fix): `error_paths` IMMER frisch aus
            # `current_block` selbst neu ausgewertet (NIE aus dem evtl. durch
            # einen Konfliktzwischenschritt ueberschriebenen
            # `current_acceptance`-Objekt, s. oben) -- dasselbe bereits
            # bestehende Idiom wie beim HOLD/WINDOW_PAUSED-Resume weiter oben
            # (`current_acceptance = evaluate(current_block, ...)`). Eine
            # echte Formatkorrektur nach einer Konfliktantwort (z.B. gleicher
            # Walletwert + gueltiger campaign.mode nach echtem Schemafehler)
            # bleibt dadurch annehmbar; eine Umbenennung bleibt Drift.
            base_acceptance = save_correction_domain.evaluate(current_block_for_check, expected_chrononaut_id)
            error_paths = {e.path for e in base_acceptance.structure.errors}
            drift = save_correction_domain.detect_unjustified_drift(
                current_block_for_check, new_candidate_for_check, error_paths,
                restrict_to_core_identity=restrict_drift_to_core_identity,
            )
        if drift:
            mark_hold(run_dir, repair_key, reason="unjustified_semantic_drift")
            emit("save_correction_hold", {
                "participant_id": participant_id, "char_id": expected_chrononaut_id,
                "reason": "unjustified_semantic_drift",
            })
            return CorrectionOutcome(status="hold", reason="unjustified_semantic_drift", drift=drift)

        if new_acceptance.accepted:
            # G01 (W54-Fix): die adoptierten Blockbytes werden ATOMAR mit
            # state="adopted" persistiert (identisches Muster zum W53-Fix
            # in `pursue_group_save_correction` unten) -- ein Crash GENAU
            # zwischen dieser Zeile und dem terminalen `onboarding.
            # complete_with_save`-Aufruf des Aufrufers findet den gueltigen
            # Block bei Wiederaufnahme durabel wieder (s. STATE_ADOPTED-
            # Zweig oben), statt den unvalidierten Caller-Kandidaten
            # zurueckzuspielen. R12-SAVECOMPAT: der adoptierte/zurueck-
            # gegebene Block ist `new_candidate_for_check` (die kanonische,
            # wertgleiche Projektion) -- NIE der rohe `new_candidate`, damit
            # kein CU-Feld in den kanonischen Store gelangt.
            mark_adopted(run_dir, repair_key, adopted_block=new_candidate_for_check)
            return CorrectionOutcome(status="accepted", block=new_candidate_for_check)

        if recovery_extra_attempt_opened:
            # R-P5: dieselbe Einmaligkeitsgrenze wie oben -- eine schema-/
            # bindungsungueltige (aber driftfreie) Antwort auf den gebundenen
            # zusaetzlichen Slot bleibt ein sicherer Abschluss, KEIN dritter
            # Versand, unabhaengig vom verbleibenden `MAX_ADDITIONAL_REQUESTS`-
            # Budget.
            mark_hold(run_dir, repair_key, reason="recovery_extra_attempt_exhausted")
            emit("save_correction_hold", {
                "participant_id": participant_id, "char_id": expected_chrononaut_id,
                "reason": "recovery_extra_attempt_exhausted",
            })
            compat_path = _write_compat_export_on_exhaustion(
                run_dir, repair_key=repair_key, participant_id=participant_id,
                char_id=expected_chrononaut_id, role=role, table_id=table_id, section_id=section_id,
                best_view=new_candidate_for_check, errors=new_acceptance.feedback_items,
                reason="recovery_extra_attempt_exhausted",
            )
            return CorrectionOutcome(
                status="hold", reason="recovery_extra_attempt_exhausted",
                compat_export_path=str(compat_path) if compat_path else None,
            )

        current_block = new_candidate
        current_acceptance = new_acceptance
        record = _reset_for_next_attempt(
            run_dir, repair_key, errors=new_acceptance.feedback_items, original_block=current_block,
        )


# ───────────────────────── Gruppenabschluss-Korrektur ──────────────────────


def _round_counter_path(run_dir: str | Path, table_id: str, section_id: str) -> Path:
    # ENAMETOOLONG-Fix 20261218: `table_id__section_id` ist bei einem realen
    # Fuenfertisch bis zu ~343 Byte lang (s. `store.bounded_filename`).
    d = _records_dir(run_dir) / "_group_rounds"
    d.mkdir(parents=True, exist_ok=True)
    filename = store.bounded_filename(
        kind="group_round_counter", identity=(table_id, section_id),
        natural_stem=f"{table_id}__{section_id}", suffix=".json",
    )
    return d / filename


def _round_counter_path_for_write(run_dir: str | Path, table_id: str, section_id: str) -> Path:
    # REWORK r4 (Finding 3): `resolve_for_mutation` statt `bounded_filename`
    # direkt, NUR fuer den tatsaechlichen Schreibziel-Aufruf (`_next_round_
    # no` unten) -- s. `_record_path_for_write`-Begruendung (identisches
    # Muster: `_round_counter_path` selbst bleibt der reine Namensbuilder).
    d = _records_dir(run_dir) / "_group_rounds"
    d.mkdir(parents=True, exist_ok=True)
    return store.resolve_for_mutation(
        d, kind="group_round_counter", identity=(table_id, section_id),
        natural_stem=f"{table_id}__{section_id}", suffix=".json",
    )


def _round_counter_path_for_read(run_dir: str | Path, table_id: str, section_id: str) -> Path:
    """REWORK r2 (Befund 1, Kompat-Fenster) -- LESENDES Pendant zu
    `_round_counter_path`, s. `_record_filename_for_read`-Docstring fuer
    die volle Begruendung (identisches Fenster/Mechanismus, andere
    Datensatzart)."""
    d = _records_dir(run_dir) / "_group_rounds"
    return store.resolve_for_read(
        d, kind="group_round_counter", identity=(table_id, section_id),
        natural_stem=f"{table_id}__{section_id}", suffix=".json",
    )


class CounterReadUnresolvedError(RuntimeError):
    """NACHZUG r2 (F2, "FORGE und der Rundenzaehler"): der Zaehlerpfad
    EXISTIERT (s. `_next_round_no`), ist aber nicht lesbar (I/O-Fehler/
    defektes JSON) -- das ist KEIN Beleg fuer einen fehlenden Bestand und
    darf NIE in den Erstanlagezweig (`round=1`) fallen, der einen bereits
    bestehenden Zaehler stillschweigend ueberschreiben wuerde. Der Aufrufer
    MUSS halten: kein weiterer Versuch, kein Grantverbrauch, kein
    Rundenwechsel, kein Archivduplikat, kein Send -- Bytes bleiben
    unveraendert, bis die Stoerung endet (dann liest der naechste Aufruf
    den unveraenderten Zaehler wieder normal)."""


def _next_round_no(run_dir: str | Path, table_id: str, section_id: str) -> int:
    # REWORK r2 Befund 1: der READ (Peek-vor-Increment) nutzt den Kompat-
    # Fenster-Fallback, damit ein VOR diesem Fix geschriebener Zaehler im
    # Fenster `(200, 234]` Byte gefunden wird (kein Reset auf 1). Der WRITE
    # (unten, `_atomic_write_json`) bleibt IMMER beim neuen bounded-Schema
    # -- ab dem ersten Schreiben nach diesem Fix liest der naechste Aufruf
    # den neuen Pfad direkt (bounded existiert dann bereits).
    # NACHZUG r2 (F3, "fremd gebundener Zaehler" verschaerft): ein an diesem
    # Pfad liegender, aber fremd gebundener Zaehler (Inhalt gehoert zu einer
    # ANDEREN Identitaet) darf WEDER als eigener Stand weitergezaehlt werden
    # (fremder Zaehler 49 faelschlich zu 50) NOCH stillschweigend mit einem
    # frischen `round=1` UEBERSCHRIEBEN werden (das vorherige Verhalten --
    # der fremde Bestand ging dabei VERLOREN, nur scheinbar "sicher", weil
    # 50 nicht auftrat). Beides zerstoert fremde Daten auf Verdacht. Einzig
    # zulaessig: der fremd gebundene Bestand bleibt BYTEGLEICH erhalten,
    # der Aufrufer haelt kontrolliert (`CounterReadUnresolvedError`).
    #
    # NACHZUG r2 (F2): ein Lesefehler (OSError/UnicodeDecodeError/
    # JSONDecodeError) an einem EXISTIERENDEN Zaehlerpfad ist etwas ANDERES
    # als "existiert nicht" -- nur Letzteres darf bei 1 beginnen. Vorher
    # fielen BEIDE Faelle in denselben `except -> candidate=None`-Zweig und
    # landeten ununterscheidbar im Erstanlagezweig (belegt: ein EIO auf
    # einen bereits bestehenden Zaehler lieferte faelschlich `round=1` und
    # UEBERSCHRIEB den echten Stand). `CounterReadUnresolvedError` haelt
    # stattdessen kontrolliert -- der Aufrufer (`pursue_group_save_
    # correction`) faengt sie VOR jedem weiteren Seiteneffekt.
    read_path = _round_counter_path_for_read(run_dir, table_id, section_id)
    if not read_path.exists():
        n = 1
    else:
        try:
            candidate = json.loads(read_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
            raise CounterReadUnresolvedError(
                f"Rundenzaehler fuer table_id={table_id!r}/section_id={section_id!r} existiert, "
                f"ist aber nicht lesbar ({type(err).__name__}) -- kein Fallback auf Erstanlage "
                f"(round=1), kein Weiterzaehlen auf Verdacht."
            ) from err
        if not isinstance(candidate, dict):
            raise CounterReadUnresolvedError(
                f"Rundenzaehler fuer table_id={table_id!r}/section_id={section_id!r} ist strukturell "
                f"unlesbar (kein JSON-Objekt) -- kein Fallback auf Erstanlage, kein Ueberschreiben."
            )
        if candidate.get("table_id") == table_id and candidate.get("section_id") == section_id:
            # NACHZUG r4 (01_REVIEW.md "FORGE nach dem Halt"): `int(candidate.
            # get("round", 0))` akzeptierte bislang JEDEN Wert, der sich nach
            # `int()` umwandeln liess -- ein fehlendes Feld (Default 0), ein
            # Boolean (`True`/`False` sind in Python `int`-Subklassen), eine
            # Bruchzahl (`int(1.9)==1`, stiller Datenverlust) oder `null`
            # (`int(None)` wirft zwar, aber erst NACH dem Identitaetscheck,
            # ununterscheidbar von jedem anderen Programmierfehler) wurden
            # dadurch entweder STILL auf einen falschen Wert normalisiert
            # oder liefen in eine nicht klassifizierte Exception. Genau wie
            # ein Lesefehler ODER ein fremd gebundener Bestand (s. oben) ist
            # ein strukturell unbrauchbarer Rundenwert KEIN Beleg fuer eine
            # fehlende Erstanlage -- kein Reset auf 1, kein Ueberschreiben,
            # kein Wiederverwenden, kein Weiterzaehlen; der Aufrufer haelt
            # kontrolliert ueber dieselbe `CounterReadUnresolvedError`.
            round_value = candidate.get("round")
            if (
                not isinstance(round_value, int)
                or isinstance(round_value, bool)
                or round_value < 1
            ):
                raise CounterReadUnresolvedError(
                    f"Rundenzaehler fuer table_id={table_id!r}/section_id={section_id!r} traegt "
                    f"einen unbrauchbaren Rundenwert ({round_value!r}) -- fehlend, boolesch, "
                    f"gebrochen, null oder sonst unbrauchbar darf weder zurueckgesetzt noch "
                    f"ueberschrieben, wiederverwendet oder weitergezaehlt werden; der Bestand "
                    f"bleibt bytegleich erhalten."
                )
            n = round_value + 1
        else:
            raise CounterReadUnresolvedError(
                f"Rundenzaehler-Pfad fuer table_id={table_id!r}/section_id={section_id!r} traegt "
                f"einen fremd gebundenen Bestand (table_id={candidate.get('table_id')!r}/"
                f"section_id={candidate.get('section_id')!r}) -- weder Weiterzaehlen des fremden "
                f"Standes noch Ueberschreiben mit 1 ist zulaessig; der fremd gebundene Bestand "
                f"bleibt bytegleich erhalten."
            )
    _atomic_write_json(
        _round_counter_path_for_write(run_dir, table_id, section_id),
        {"table_id": table_id, "section_id": section_id, "round": n},
    )
    return n


# ───────────────────── Rundenidentitaet restart-fest (W49) ─────────────────
#
# W48-REPORT.md §6 dokumentierte offen: `_next_round_no` wurde bei JEDEM
# rundeneroeffnenden Aufruf unbedingt weitergezaehlt (kein Peek-vor-
# Increment, anders als `attempts_used`/`state` im Einzelfigurpfad) -- ein
# Prozessabsturz GENAU zwischen "Runde eroeffnet" (Zaehler/Budget erhoeht,
# Nachricht gebaut) und "Antwort verarbeitet" (Checkpoint) liess einen
# Neustart eine NEUE Runde (neuer `round_no`) eroeffnen, statt dieselbe
# Ledger-Operationsidentitaet (`table_id, section_id, role, turn_idx=
# round_no, participant`) wiederzuverwenden -- `send_correction_turn`s
# bestehende `find_durable_result`/`find_answered_without_text`/
# `OpenReservationExistsError`-Wiederaufnahme griff dadurch nie, weil die
# Identitaet (der `turn_idx`) sich am naechsten `pursue_group_save_
# correction`-Aufruf bereits geaendert hatte.
#
# Fix (eng, nur dieses Modul, KEIN neuer Transaktionskern): ein
# `_group_rounds/<table>__<section>.open.json`-Marker wird GENAU DANN
# persistiert, wenn eine Runde tatsaechlich NEU eroeffnet wird (Zaehler
# erhoeht, Budget verbraucht) -- VOR dem Versand (`send_correction_turn`).
# Existiert beim naechsten Aufruf bereits ein solcher Marker, ist das KEINE
# neue Runde, sondern die Wiederaufnahme einer bereits eroeffneten, noch
# nicht vollstaendig verarbeiteten Runde: derselbe `round_no`, dasselbe
# Mitgliederset, `begin_attempt` wird NICHT erneut aufgerufen (sonst
# Doppelzaehlung desselben Versuchs). Der Marker wird ERST geloescht, NACHDEM
# die Antwort dieser Runde vollstaendig in `harvested`/die Korrekturdatensaetze
# uebernommen wurde (vor dem naechsten `store.complete_section`-Aufruf, der
# bereits ueber die bestehende idempotente Produktmechanik laeuft und von
# diesem Fix nicht angefasst wird).


def _open_round_path(run_dir: str | Path, table_id: str, section_id: str) -> Path:
    # ENAMETOOLONG-Fix 20261218 (AKUTER BLOCKER): `table_id__section_id` ist
    # bei einem realen Fuenfertisch bis zu ~348 Byte lang -- `has_open_
    # group_round`s `Path.exists()`-Aufruf auf diesem Marker warf VOR dem
    # Fix bereits VOR dem ersten GM-Send (s. `store.bounded_filename`).
    d = _records_dir(run_dir) / "_group_rounds"
    d.mkdir(parents=True, exist_ok=True)
    filename = store.bounded_filename(
        kind="group_open_round", identity=(table_id, section_id),
        natural_stem=f"{table_id}__{section_id}", suffix=".open.json",
    )
    return d / filename


def _open_round_path_for_write(run_dir: str | Path, table_id: str, section_id: str) -> Path:
    # REWORK r4 (Finding 3): `resolve_for_mutation` statt `bounded_filename`
    # direkt, NUR fuer den tatsaechlichen Schreibziel-Aufruf (`_write_open_
    # round` unten) -- s. `_record_path_for_write`-Begruendung (identisches
    # Muster: `_open_round_path` selbst bleibt der reine Namensbuilder).
    d = _records_dir(run_dir) / "_group_rounds"
    d.mkdir(parents=True, exist_ok=True)
    return store.resolve_for_mutation(
        d, kind="group_open_round", identity=(table_id, section_id),
        natural_stem=f"{table_id}__{section_id}", suffix=".open.json",
    )


def _open_round_path_for_read(run_dir: str | Path, table_id: str, section_id: str) -> Path:
    """REWORK r2 (Befund 1, Kompat-Fenster, AKUTER BLOCKER-Lesepfad) --
    LESENDES Pendant zu `_open_round_path`, s. `_record_filename_for_read`-
    Docstring fuer die volle Begruendung (identisches Fenster/Mechanismus,
    andere Datensatzart/Suffix).

    NACHZUG r4 (01_REVIEW.md "Doppelbestand vor Auswahl und Versand",
    marker_twins): `store.resolve_for_mutation` statt `resolve_for_read` --
    beide Funktionen bevorzugen identisch den bounded- vor dem legacy-Pfad,
    `resolve_for_mutation` wirft zusaetzlich `AmbiguousLegacyStateError`,
    wenn BEIDE physischen Namen GLEICHZEITIG existieren, statt den bounded-
    Treffer stillschweigend auszuwaehlen. Reiner Pfadaufloesungsaufruf ohne
    Seiteneffekt (kein Write/Delete/Rename) -- fuer einen LESENDEN Aufrufer
    identisch sicher nutzbar. Der Aufrufer (`_load_open_round`) laesst die
    Ausnahme bewusst durchreichen, die jeweiligen Aufrufstellen entscheiden
    kontrolliert (Hold statt stillschweigender Namenswahl)."""
    d = _records_dir(run_dir) / "_group_rounds"
    return store.resolve_for_mutation(
        d, kind="group_open_round", identity=(table_id, section_id),
        natural_stem=f"{table_id}__{section_id}", suffix=".open.json",
    )


def _load_open_round(run_dir: str | Path, table_id: str, section_id: str) -> dict | None:
    p = _open_round_path_for_read(run_dir, table_id, section_id)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _write_open_round(
    run_dir: str | Path, table_id: str, section_id: str, round_no: int, members: list[dict],
    expected_prev_ref_by_member: dict[str, dict | None] | None = None,
    *, require_hq: bool = False,
) -> None:
    # F1-NACHZUG (ZR-R9-PR3316-PREMERGE-NACHZUG-20261122, GROUP-REVIEW.md F1):
    # additiv, Default `None` -- `expected_prev_ref_by_member` bindet den
    # ORIGINAL-Snapshot (alle Tischmitglieder) durabel IN DIESEM Marker, damit
    # ein Resume ueber `has_open_group_round` (core/runtime.py) genau DIESE
    # Bindung wiederverwendet, STATT den beim Resume frisch gelesenen Current
    # zu uebernehmen (AR06-Bruch, s. `pursue_group_save_correction`).
    #
    # F2-R-NACHZUG (ZR-R9-PR3316-HQ-RESUME-NACHZUG-20261123): additiv,
    # KEYWORD-ONLY, Default `False` -- bestehende Aufrufer ohne dieses
    # kwarg bleiben bytegleich (Feld fehlt/liest als `False`). `require_hq`
    # bindet GENAUSO wie `expected_prev_ref_by_member` die aktive PRE-SEND-
    # HQ-Pflicht durabel IN DIESEM Marker, damit ein Resume ueber
    # `has_open_group_round` genau DIESE Bindung wiederherstellt, STATT den
    # beim Resume hereingereichten Default `False` zu uebernehmen (s.
    # `pursue_group_save_correction`s Eintritt).
    _atomic_write_json(_open_round_path_for_write(run_dir, table_id, section_id), {
        "table_id": table_id, "section_id": section_id, "round": round_no, "members": members,
        "expected_prev_ref_by_member": expected_prev_ref_by_member,
        "require_hq": require_hq,
    })


def _clear_open_round(run_dir: str | Path, table_id: str, section_id: str) -> None:
    # REWORK r3 (Clear-Symmetrie, AKUTER-BLOCKER-Familie): `_load_open_round`/
    # `has_open_group_round` lesen ueber `_open_round_path_for_read` und finden
    # damit auch einen im Kompat-Fenster (200, 255] unter dem alten Schema
    # natuerlich benannten Marker. Das Loeschen MUSS denselben Resolver nutzen
    # (identisches Muster wie `table_admission.clear_table_stop`), sonst bliebe
    # ein Alt-Marker liegen und `has_open_group_round` meldete nach dem Clear
    # weiter `True` -- Lesen/Schreiben/Loeschen gemeinsam geloest.
    #
    # NACHZUG r2 (F3, `twins_marker`): `_clear_open_round` nutzt bewusst
    # `_open_round_path_for_write` (= `resolve_for_mutation`), NICHT die
    # reine Namensberechnung -- bei BEIDEN (bounded UND legacy-natuerlich)
    # gleichzeitig existierenden Pfaden wirft `resolve_for_mutation`
    # `AmbiguousLegacyStateError`, statt NUR den bounded-Treffer zu loeschen
    # und den legacy-Zwilling unberuehrt (und beim naechsten Lesen wieder
    # sichtbar) liegen zu lassen -- der Aufrufer haelt dann kontrolliert,
    # OHNE eine der beiden Dateien anzufassen. NACHZUG r4: `_open_round_
    # path_for_read` (s. dort) nutzt seit diesem Fix DIESELBE Aufloesung --
    # ein widerspruechlicher Altbestand wird jetzt schon beim blossen Lesen
    # erkannt, nicht erst beim Clear.
    p = _open_round_path_for_write(run_dir, table_id, section_id)
    if p.exists():
        p.unlink()


def _clear_open_round_best_effort(run_dir: str | Path, table_id: str, section_id: str) -> None:
    """Hygiene-Wrapper um `_clear_open_round` fuer die Aufrufstellen in
    `pursue_group_save_correction` -- der Marker ist dort IMMER reine
    Nachlaufbereinigung (der eigentliche Zustand ist bereits anderswo
    durabel entschieden: `mark_hold`, Betreiber-Stop, oder eine vollstaendig
    geerntete Runde unmittelbar vor `store.complete_section`). Ein nicht
    aufloesbarer Zwilling (`AmbiguousLegacyStateError`, s. `_clear_open_
    round`) darf diese bereits getroffene Entscheidung NICHT zum Absturz
    bringen -- beide Altbestaende bleiben dann einfach unberuehrt liegen."""
    try:
        _clear_open_round(run_dir, table_id, section_id)
    except store.AmbiguousLegacyStateError:
        pass


def has_open_group_round(run_dir: str | Path, table_id: str, section_id: str) -> bool:
    """FIX1 (R4-Rundenabschluss, 01-PRODUCT-REVIEW.md "Ein verbliebener
    Produktblocker"): oeffentlicher, reiner Lesezugriff auf `_load_open_
    round` fuer den NORMALEN Spieler-/Lobby-Aufrufer (`core.runtime.
    SectionRuntime.run_full_section`) -- eine bereits NEU eroeffnete, aber
    noch nicht vollstaendig verarbeitete Gruppenkorrekturrunde (Marker +
    Mitgliederset, s. Modulkommentar oben) ist GENAUSO ein dauerhaft
    gebundener Korrekturzustand wie ein gepinnter `__plan.json` -- OHNE
    dass der Aufrufer diesen Zustand selbst interpretiert/veraendert.
    Identitaets-/Slot-/Admissionspruefung bleiben ausschliesslich in
    `pursue_group_save_correction` (derselben Funktion, die diese Runde
    auch geschrieben hat); diese Funktion liefert NUR die blosse
    Anwesenheit des Markers.

    NACHZUG r4 (01_REVIEW.md "Doppelbestand", marker_twins): ein wider-
    spruechlicher Doppelbestand (`AmbiguousLegacyStateError`, s. `_open_
    round_path_for_read`) ist KEIN "kein Marker" -- er ist GENAUSO ein
    dauerhaft gebundener (wenn auch widerspruechlicher) Korrekturzustand,
    der den normalen Spielweg sperren MUSS, statt stillschweigend einen
    neuen Spielzug zuzulassen. `pursue_group_save_correction` liest denselben
    Marker selbst erneut und haelt dort kontrolliert (kein Storyzug, kein
    Send) -- diese Funktion muss dafuer NUR `True` liefern, nicht selbst
    entscheiden."""
    try:
        return _load_open_round(run_dir, table_id, section_id) is not None
    except store.AmbiguousLegacyStateError:
        return True


#: FIX2 (R4-Duo-Anschluss): Zustaende einer Gruppen-Korrektur, die eine noch
#: OFFENE (nicht-adoptierte, nicht terminal gehaltene) Abschlussarbeit
#: bedeuten. WINDOW_PAUSED hat seinen eigenen marker-gebundenen Resume
#: (`has_open_group_round`), HOLD/ADOPTED/ABORTED sind terminal.
_OPEN_GROUP_CORRECTION_STATES = frozenset({
    STATE_VALIDATING, STATE_CORRECTION_PENDING, STATE_CORRECTION_RECEIVED,
})


def has_unfinished_group_round(
    run_dir: str | Path, table_id: str, section_id: str, max_attempts: int = MAX_ADDITIONAL_REQUESTS,
    *, exhausted: bool | None = True,
) -> bool:
    """FIX2 (R4-Duo-Anschluss, 02-FRESH-MAIN-AUFTRAG.md "Reparatur 2:
    unerledigte Abschlussarbeit dauerhaft erkennen"): marker-UNABHAENGIGER,
    rein lesender Nachweis einer ERSCHOEPFTEN, aber noch nicht abgeschlossenen
    Gruppenkorrektur fuer GENAU diesen Tisch/diese Section. Deckt das Fenster
    ab, das `has_open_group_round` NICHT sieht: nach ausgeschoepftem
    Korrekturbudget (`attempts_used >= MAX_ADDITIONAL_REQUESTS`) loescht
    `pursue_group_save_correction` den `.open.json`-Marker (`_clear_open_round`),
    die Mitglieds-Korrekturdatensaetze bleiben jedoch in einem offenen,
    NICHT-adoptierten Zustand (`validating`/`correction_pending`/
    `correction_received`) OHNE gepinnten Plan/Final. Genau dann darf der
    normale Spieleinstieg KEINEN Storyzug starten (belegter Duo-B-Fall:
    attempts_used=3, danach 14 unnoetige GM-Zuege), sondern muss den
    idempotenten Abschluss-/Recoveryzweig fuehren.

    BEWUSST eng auf ERSCHOEPFTE Datensaetze beschraenkt (Default `require_
    exhausted=True`): ein offener, aber noch NICHT erschoepfter Korrektur-
    zustand mit verbleibendem Budget gehoert entweder zum markergebundenen
    Resume (`has_open_group_round`) oder zu einem regulaeren Korrekturzug/
    Folgespielzug mit verbleibendem Budget (z.B. die Kompat-/Folgespiel-
    Faelle in `test_savecompat_*`, die nach erfolgreicher Reparatur regulaer
    weiterspielen) -- fuer die darf hier KEIN HOLD erzwungen werden. Reiner
    Lesezugriff (kein `mkdir`, keine Mutation); terminale Zustaende
    (adopted/hold/aborted) zaehlen NICHT als offen.

    NACHZUG r4 (01_REVIEW.md "FORGE nach dem Halt wieder in den Abschluss
    fuehren"): `exhausted=False` (additiv, keyword-only, bestehende
    Aufrufer -- Default bleibt `True` -- bleiben bytegleich) deckt ein
    ENGERES, ANDERES Fenster ab: ein Mitgliedsrecord bleibt in einem
    OFFENEN Zwischenzustand (`_OPEN_GROUP_CORRECTION_STATES`) mit noch
    VERBLEIBENDEM (NICHT erschoepftem) Budget stehen, OHNE Marker, weil
    `pursue_group_save_correction` den Marker der bereits durabel
    verarbeiteten Runde geloescht hatte, BEVOR die naechste Rundennummer
    fuer den Retry ermittelt werden konnte (`CounterReadUnresolvedError`
    o.ae. zwischen Clear und dem naechsten `_write_open_round`). Dieses
    Fenster kann -- anders als das erschoepfte Fenster -- innerhalb EINES
    synchronen `pursue_group_save_correction`-Aufrufs nie nach aussen
    sichtbar werden; es ist deshalb ausschliesslich bei einem NEUEN
    Prozesseinstieg (Resume nach Crash/Prozesswechsel) ueberhaupt
    beobachtbar -- GENAU der Ort, an dem `core/runtime.py` diesen Wert
    verwendet. WICHTIG: `exhausted=False` verlangt EXPLIZIT `NICHT
    erschoepft` -- ein bereits erschoepfter Datensatz (der regulaere
    Kompat-/Best-effort-Weg der `test_savecompat_*`-Faelle, der nach
    einer erfolgreichen Reparatur bewusst wieder ganz normal weiterspielt)
    darf diesen engeren Zweig NICHT zusaetzlich auch noch auf Dauer
    sperren -- das waere dieselbe Breitenregression, die der Docstring
    oben fuer den Normalfall bereits ausschliesst, nur ueber den neuen
    Parameter wieder hereingetragen."""
    records_dir = Path(run_dir) / "save_corrections"
    if not records_dir.is_dir():
        return False
    for path in sorted(records_dir.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            isinstance(record, dict)
            and record.get("operation_key") == ROLE_GROUP
            and record.get("table_id") == table_id
            and record.get("section_id") == section_id
            and record.get("state") in _OPEN_GROUP_CORRECTION_STATES
            and (exhausted is None or attempts_exhausted(record, max_attempts) == exhausted)
        ):
            return True
    return False


def group_member_repair_keys(table: "store.Table", section_id: str) -> set[str]:
    """Stage J (Lauf 3, Entry-Recovery-Fix 20261120): kanonische Repair-Keys
    der AKTUELLEN Tischmitglieder -- reine Live-Ableitung (reuse
    `save_correction_domain.group_repair_key`, GENAU dieselbe Formel wie
    `pursue_group_save_correction`, kein Mirror-Drift). Rein lesend, keine
    Mutation. Dient `has_resumable_group_hold` als optionale Mitglieder-
    Bindung, damit ein beliebiger, fremder (nicht mehr am Tisch sitzender)
    HOLD-Record das Entry-Gate NICHT ausloesen kann."""
    keys: set[str] = set()
    for pk in table.members:
        char_id = table.chrononaut_ids.get(pk)
        if isinstance(char_id, str):
            keys.add(save_correction_domain.group_repair_key(table.table_id, section_id, char_id))
    return keys


def has_resumable_group_hold(
    run_dir: str | Path, table_id: str, section_id: str, max_attempts: int = MAX_ADDITIONAL_REQUESTS,
    member_repair_keys: set[str] | None = None,
) -> bool:
    """Stage J (ZR-R8-LIVESYNC-PALIMPSEST-20261119-R1, Re-Entry-Fix
    20261120): drittes, rein lesendes Runtime-Re-Entry-Praedikat neben
    `has_open_group_round`/`has_unfinished_group_round` -- erkennt GENAU
    das Fenster, das beide NICHT sehen (s. `run/ledger.md` Stage J
    Nachtrag "PRAEZISE URSACHE"): ein TERMINALER Entry-HOLD-Gruppenrecord
    fuer diese `table_id`/`section_id`, dessen bereits bestehender
    Best-effort-Adopt-Vertrag (`resume_hold_via_structural_best_effort`
    ODER `resume_hold_via_transport_error_best_effort`, s. dort) JETZT
    greifen WUERDE, sobald `pursue_group_save_correction` erneut erreicht
    wird.

    Bildet deren Guards 1:1 lesend nach (KEINE Faktorisierung in eine
    gemeinsame Funktion, um die beiden bereits bestehenden, unveraendert
    getesteten Adopt-Funktionen NICHT anzufassen -- 0 Deletions am
    bestehenden Adopt-Vertrag): `state == STATE_HOLD`; `adopted_block is
    None` (noch keine Uebernahme -- schliesst Doppel-Adoption aus);
    `best_candidate_block` vorhanden; `last_reason` ist entweder
    `"unjustified_semantic_drift"` ODER beginnt mit `TRANSPORT_ERROR_
    REASON_PREFIX` (GENAU die beiden von den Adopt-Funktionen anerkannten
    Faelle, kein dritter); `has_residual_structural_cap_overflow` auf dem
    Kandidaten (nur Cap-Ueberlauf, keine Bindungsfehler). Jede Abweichung
    von diesen Guards ist ein Spiegel-Drift-Bug -- s. `test_j_resumable_
    hold_reentry_20261120.py`s Cross-Check-Assertion, die dieses Praedikat
    gegen die tatsaechliche Adoption haelt.

    Rein lesend: kein `mkdir`, kein Write, kein `mark_*`. Terminal-HOLD
    ohne erfuellbare Guards (falsche Bindung, kein Kandidat, reiner
    Konflikt/Drift ohne Cap-Overflow, bereits adoptiert) -> `False`,
    bleibt gesperrt -- `Adopt == None` ist KEINE Freigabe fuer einen neuen
    Re-Entry (Flo-Vorgabe, s. Ledger).

    Lauf 3 (Entry-Recovery-Fix 20261120): optionales `member_repair_keys`
    (s. `group_member_repair_keys`) -- wenn gesetzt, zusaetzlich zu ALLEN
    obigen Guards verlangen, dass `record['repair_key']` zu einem AKTUELLEN
    Tischmitglied gehoert. Reine Zusatzbedingung (UND), bisherige Guard-
    Kette bleibt 1:1 bestehen. Ohne das kwarg (`None`, Default) unveraendert
    -- Rueckwaertskompatibilitaet fuer den bestehenden Z.1420-Aufrufer +
    die bestehenden Lauf-2-Tests."""
    records_dir = Path(run_dir) / "save_corrections"
    if not records_dir.is_dir():
        return False
    for path in sorted(records_dir.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        if record.get("operation_key") != ROLE_GROUP:
            continue
        if record.get("table_id") != table_id or record.get("section_id") != section_id:
            continue
        if record.get("state") != STATE_HOLD:
            continue
        if record.get("adopted_block") is not None:
            continue
        last_reason = record.get("last_reason")
        is_drift_case = last_reason == "unjustified_semantic_drift"
        is_transport_case = isinstance(last_reason, str) and last_reason.startswith(TRANSPORT_ERROR_REASON_PREFIX)
        if not (is_drift_case or is_transport_case):
            continue
        best_block = record.get("best_candidate_block")
        if best_block is None:
            continue
        char_id = record.get("char_id")
        if not isinstance(char_id, str):
            continue
        if not has_residual_structural_cap_overflow(best_block, char_id):
            continue
        if is_drift_case and not _drift_best_effort_allowed(best_block):
            continue
        if member_repair_keys is not None and record.get("repair_key") not in member_repair_keys:
            continue
        return True
    return False


def has_terminal_group_hold_record(run_dir: str | Path, table_id: str, section_id: str) -> bool:
    """ZR3330-Save-Haertung: rein lesendes Praedikat -- existiert fuer `table_id`/
    `section_id` IRGENDEIN Gruppenkorrektur-Record im terminalen Zustand
    `STATE_HOLD` (unabhaengig von `last_reason`, unabhaengig davon, ob er
    ueber `has_resumable_group_hold` adoptierbar waere)? Anders als `has_
    resumable_group_hold` geht es hier NICHT um "kann dieser Record jetzt
    best-effort uebernommen werden", sondern nur um die blosse Tatsache
    "eine Korrekturakte fuer diese Section ist bereits terminal entschieden".
    Einziger Aufrufer: `core.runtime.py`s `_legacy_entry_is_correction_side_
    channel`-Praedikat (injiziert in `_section_completion_recovery.find_
    recoverable_entry`) -- unterscheidet dort einen echten vor-R12-Legacy-
    Eintrag (kann NIE mit einer fuer dieselbe Section bereits bestehenden
    Korrekturakte koexistieren) von einem Korrektur-Seitenkanal-Eintrag
    (`send_correction_turn`, schreibt OHNE `section_id`/`origin_raw_input`
    -- genau DIESER Record ist die Akte, die hier gefunden wird)."""
    records_dir = Path(run_dir) / "save_corrections"
    if not records_dir.is_dir():
        return False
    for path in sorted(records_dir.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        if record.get("table_id") != table_id or record.get("section_id") != section_id:
            continue
        if record.get("state") == STATE_HOLD:
            return True
    return False


def pursue_group_save_correction(
    *, lobby, table, section_id: str, harvested: dict, harvest_completion,
    states_dir, today: str, harvest_validator, persona_state_store, gm_transport,
    cid_to_pk: dict, harvest_extractor, max_attempts: int = MAX_ADDITIONAL_REQUESTS,
    emit=None, prev_ref_override: dict[str, dict | None] | None = None,
    require_hq: bool = False,
    save_guard_rejection_detector=None,
):
    """F2-NACHZUG (ZR-R9-PR3316-PREMERGE-NACHZUG-20261122, GROUP-REVIEW.md
    F2, additiv, KEYWORD-ONLY, Default `False` -- JEDER bestehende Aufrufer
    bleibt bytegleich): `require_hq=True` wird AUSSCHLIESSLICH vom aktiven
    PRE-SEND-Uebernahmepfad gesetzt (`core/runtime.py`s `pre_send_active_
    leader_authority`-Zweig), NICHT vom normalen `not pre_send`-
    Nachforderweg -- der neutrale Store und andere Normalpfade werden
    dadurch NICHT pauschal mit dieser Regel belegt. Ist es gesetzt, wird
    VOR JEDEM der drei `store.complete_section`-Aufrufe unten (Plan/
    Publish) erneut dieselbe Domain-HQ-Pruefung (`save_correction_domain.
    hq_mode_hold_reason`, identische Regel wie `_candidate_hq_hold_reason`s
    Erstpruefung) gegen ALLE aktuell in `harvested` stehenden Bloecke
    angewendet -- schliesst genau die Luecke, die der aktive PRE-SEND-
    Eintritt oeffnet: ein beim Erstcheck noch FEHLENDER Gast wird von
    `_candidate_hq_hold_reason` uebersprungen (Sache von `missing`), aber
    sein SPAETER nachgeforderter/wiederhergestellter/uebernommener Block
    durchlaeuft bisher NIE erneut die HQ-Pruefung. Ein Nicht-HQ-Block haelt
    die GESAMTE Runde kontrolliert (kein Plan, keine Veroeffentlichung,
    keine Lockfreigabe) -- bereits zuvor gueltig uebernommene HQ-Bloecke
    bleiben unangetastet (reine Vorab-Pruefung, kein Schreibzugriff).

    01_AUFTRAG_SAVEGATE.md §B: solange `store.complete_section(...)`
    `missing` Mitglieder meldet, werden GENAU diese (noch mit Budget)
    gezielt bei der SL nachgefordert -- über dieselbe Tisch-/SL-Session
    (`table.leader`-Kanal, `store.submit_to_sl`), bereits gültige Mitglieder
    bleiben unangetastet (nur `harvested[pk]` der tatsächlich angefragten
    `pk`s wird ggf. ersetzt). Jede Runde fragt ALLE aktuell fehlenden
    Mitglieder mit verbleibendem Budget in EINER Nachricht ab und erhöht
    DEREN Zähler vor dem Versand ("jede gesendete Nachricht zählt"). Bricht
    ab (gibt den zuletzt erhaltenen `CompletionResult` unverändert zurück),
    sobald entweder `complete_section` erfolgreich ist, kein Mitglied mehr
    Budget hat, oder ein Versand admission-/transportseitig blockiert.

    R4-STARTFRESH (Owner-Vertrag, 2026-10-28, s. Moduldocstring oben --
    ueberschreibt die fruehere §C-Formulierung "kein kuenstlicher Erfolg",
    die ein General-Drift war): "kein Mitglied mehr Budget hat" fuehrt NICHT
    mehr automatisch zu einem unveraenderten HOLD-Abbruch. Traegt JEDES noch
    fehlende Mitglied einen waehrend der Schleife beobachteten, NICHT per
    `detect_unjustified_drift` abgelehnten Kandidaten (`best_candidate_
    block`), wird DIESER maximal-konforme (wenigste Strukturfehler) Kandidat
    best-effort uebernommen -- `store.complete_section(..., best_effort=
    True)` toleriert dann verbleibende Schema-Imperfektionen und flaggt sie
    ehrlich (KEIN Fake-DONE). Hat auch nur EIN noch fehlendes Mitglied keinen
    solchen Kandidaten (reiner Drift-/Konflikt-Fall), bleibt die GESAMTE
    Runde unveraendert terminal HOLD (altes Verhalten).

    NUR aufzurufen, solange für `section_id` noch KEIN Abschluss-Auftrag
    gepinnt ist (`store.open_completion_order_for_table(...) is None`,
    vom Aufrufer VOR diesem Call geprüft) -- ein bereits gepinnter Plan
    repräsentiert eine COMMITTETE Entscheidung und wird von dieser Funktion
    NICHT angefasst (keine neue Gruppen-Transaktionsengine, Kandidatenstadium
    bleibt strikt vom validierten/gepinnten Stadium getrennt).

    ZR-R8-CHARGEN-GRUPPENABSCHLUSS-20261122 Ziel C (F1, additiv, KEYWORD-ONLY,
    Default `None` -- JEDER bestehende Aufrufer bleibt bytegleich):
    `prev_ref_override` wird UNVERAENDERT an jeden der drei internen
    `store.complete_section`-Aufrufe unten durchgereicht (vorher fehlte er dort
    komplett, GROUP-CODE-REVIEW.md §2 Punkt 6/§4 "Originalsnapshot erhalten").
    Ohne diese Weiterleitung wuerde ein von `core.runtime`s PRE-SEND-Pfad
    durabel gebundener ORIGINAL-Snapshot durch den beim jeweiligen Abschluss
    FRISCH gelesenen Current ersetzt (derselbe AR06-Bruch wie bei
    `pursue_pre_send_structural_best_effort` vor dessen PR3314-Nachzug-Fix).
    `prev_ref_override is None` (jeder bisherige Aufrufer) bleibt exakt
    unveraendert -- `store.complete_section` liest dann wie bisher frisch."""
    from ..domain.zeitriss import saves as zeitriss_saves  # lokal: nur hier benoetigt (G02/SC06)

    emit = emit or (lambda *_a, **_k: None)
    run_dir = lobby.run_dir

    def _hq_violation_hold_reason() -> str | None:
        """F2-NACHZUG: reine Vorab-Pruefung (kein Schreibzugriff) -- nur
        aktiv, wenn `require_hq=True` (s. Docstring oben). Prueft ALLE
        aktuell in `harvested` stehenden Bloecke (bereits zuvor gueltig
        uebernommene HQ-Bloecke bestehen dieselbe Pruefung erneut, aber
        unveraendert -- kein falsches HOLD fuer bereits HQ-gueltige
        Mitglieder; ein (noch) fehlender Block ist kein Fall dieser
        Pruefung, s. `hq_mode_hold_reason`)."""
        if not require_hq:
            return None
        for pk in table.members:
            reason = save_correction_domain.hq_mode_hold_reason(pk, harvested.get(pk))
            if reason is not None:
                return reason
        return None

    def _hold_fresh_resend_grant_exhausted(repair_key: str, persona_key: str) -> None:
        """G1-Nachzug (ZR-PLAYTEST-ANSCHLUSS-20261125): fuer EXAKT die
        Kandidaten, deren einziger erlaubter Grant-Versand soeben (dieser
        Aufruf von `pursue_group_save_correction`) physisch verbraucht
        wurde (`c["fresh_resend_grant"]`, s. Kandidatenaufbau oben) und
        KEINEN annehmbaren persoenlichen Save ergab -- ersetzt an jeder der
        vier betroffenen Stellen unten (weiterhin fehlend/Save-Konflikt/
        HQ-Verstoss/nicht akzeptiert) den sonst dort greifenden retry-faehigen Pfad
        (`continue` ohne Zustandswechsel bzw. `_reset_for_next_attempt`)
        durch ein kontrolliert terminales HOLD -- GENAU der vom Auftrag
        geforderte "kontrolliert offene Abschluss" statt einer weiteren
        automatischen Runde aus demselben Grant."""
        mark_hold(run_dir, repair_key, reason=FRESH_RESEND_GRANT_EXHAUSTED_REASON)
        emit("save_correction_hold", {
            "section_id": section_id, "table_id": table.table_id,
            "persona_key": persona_key, "reason": FRESH_RESEND_GRANT_EXHAUSTED_REASON,
        })

    # R7-01 Part C (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-R7 §02 C):
    # Schnappschuss der repair_keys, die BEREITS VOR diesem Aufruf (einer
    # fruehren, abgeschlossenen Prozessinstanz) terminal STATE_HOLD waren --
    # NUR fuer DIESE darf der Wiederaufnahmeversuch unten greifen. Ein
    # Datensatz, der ERST WAEHREND der eigenen Korrekturschleife DIESES
    # Aufrufs (unten) neu in STATE_HOLD uebergeht, bleibt fuer den Rest
    # GENAU DIESES Aufrufs terminal -- die Wiederaufnahme ist ausdruecklich
    # ein SEPARATER, nachvollziehbarer Schritt am naechsten normalen
    # Gruppenabschlussweg (z.B. nach einer erneuten normalen UI-
    # Bestaetigung), NICHT ein automatisches Selbstheilen innerhalb
    # DESSELBEN Korrekturversuchs, der den HOLD gerade erst ausgeloest hat.
    _entry_hold_repair_keys: set[str] = set()
    for _pk in harvest_completion.missing:
        _char_id = table.chrononaut_ids.get(_pk)
        if _char_id is None:
            continue
        _repair_key = save_correction_domain.group_repair_key(table.table_id, section_id, _char_id)
        _existing_record = load_record(run_dir, _repair_key)
        if _existing_record is not None and _existing_record.get("state") == STATE_HOLD:
            _entry_hold_repair_keys.add(_repair_key)

    # F2-R-NACHZUG (ZR-R9-PR3316-HQ-RESUME-NACHZUG-20261123, 01_REVIEW.md
    # "Ein verbleibender Blocker"): der normale Nachforderweg `finalize()`
    # (core/runtime.py, `and not pre_send`) UND alle drei Resume-Gates in
    # `run_full_section` (gepinnter Marker-Check, `has_open_group_round`,
    # `has_resumable_group_hold`) rufen diese Funktion OHNE `require_hq`
    # auf (Default `False`) -- auch dann, wenn die urspruenglich eroeffnete
    # Operation unter der aktiven PRE-SEND-HQ-Pflicht lief
    # (`pre_send_active_leader_authority`, `require_hq=True`). OHNE diese
    # Wiederherstellung wuerde ein unterbrochener PRE-SEND-Abschluss durch
    # den Default `False` beim naechsten Aufruf STILL zum Normalpfad
    # umgedeutet (derselbe HQ-verbotene Nicht-HQ-Gast wird dann adoptiert/
    # veroeffentlicht). Reiner Lesezugriff auf die bereits bestehende
    # Bindung (s. `_write_open_round`/`load_or_init_record`) -- KEIN
    # Schreibzugriff, KEINE neue Leader-Autoritaet, KEIN globales
    # `require_hq=True`: eine Operation, die NIE unter `require_hq=True`
    # lief, persistiert diese Bindung nirgends -> dieser Block bleibt fuer
    # sie wirkungslos (Normalpfad bytegleich). Reicht der Aufrufer
    # `require_hq=True` selbst herein (aktiver PRE-SEND-Eintritt), bleibt
    # dieser Block komplett unerreicht (`if not require_hq`).
    if not require_hq:
        # NACHZUG r4 (01_REVIEW.md "Doppelbestand", marker_twins): dies ist
        # NUR ein optionaler Zusatz-Read (require_hq-Bindung uebernehmen) --
        # die eigentliche Hold-Entscheidung bei einem widerspruechlichen
        # Doppelbestand faellt UNTEN, im Hauptschleifen-Read (naechster
        # `_load_open_round`-Aufruf). Hier reicht es, die Ambiguitaet
        # defensiv zu tolerieren (keine Bindung uebernehmen), statt
        # unkontrolliert abzustuerzen.
        try:
            _bound_open_round = _load_open_round(run_dir, table.table_id, section_id)
        except store.AmbiguousLegacyStateError:
            _bound_open_round = None
        if _bound_open_round is not None and _bound_open_round.get("require_hq"):
            require_hq = True
        else:
            for _pk in harvest_completion.missing:
                _char_id = table.chrononaut_ids.get(_pk)
                if _char_id is None:
                    continue
                _repair_key = save_correction_domain.group_repair_key(table.table_id, section_id, _char_id)
                _existing_record = load_record(run_dir, _repair_key)
                if _existing_record is not None and _existing_record.get("bound_require_hq"):
                    require_hq = True
                    break

    while not harvest_completion.success and harvest_completion.missing:
        # NACHZUG r4 (01_REVIEW.md "Doppelbestand vor Auswahl und Versand",
        # marker_twins): ein widerspruechlicher Doppelbestand (bounded UND
        # legacy-natuerlicher Marker gleichzeitig, `AmbiguousLegacyState
        # Error`) darf NICHT durch eine stillschweigende Namenswahl verdeckt
        # werden -- kontrollierter Halt, BEVOR irgendeine Auswahl, ein
        # weiterer Versand oder eine Planbindung stattfindet. Beide Belege
        # bleiben UNANGETASTET (kein `_clear_open_round`, kein Member-Write).
        try:
            open_round = _load_open_round(run_dir, table.table_id, section_id)
        except store.AmbiguousLegacyStateError:
            emit("save_correction_hold", {
                "section_id": section_id, "table_id": table.table_id,
                "reason": "group_open_round_ambiguous_legacy_state",
            })
            break
        candidates: list[dict] = []

        if open_round is not None:
            # Wiederaufnahme (W49, s. Modulkommentar oben): eine fruehere
            # Prozessinstanz hat diese Runde bereits eroeffnet (Zaehler
            # bereits erhoeht, Nachricht ggf. schon unterwegs/beantwortet),
            # ist aber VOR der vollstaendigen Verarbeitung gecrasht.
            # Dasselbe `round_no` + dasselbe Mitgliederset werden
            # unveraendert wiederverwendet -- `begin_attempt` NICHT erneut
            # aufrufen (Budget wurde bereits beim urspruenglichen
            # Rundenstart verbraucht).
            #
            # R12-W75 (F02-SHAPE Gruppenpfad): der Marker wird allein ueber
            # `_open_round_path(run_dir, table_id, section_id)` gefunden --
            # `safe = f"{table_id}__{section_id}".replace("/", "_")` kann
            # fuer zwei TATSAECHLICH verschiedene (table_id, section_id)-
            # Paare (falls eines davon "/" enthaelt) auf denselben Dateinamen
            # kollidieren. Die korrekte DATEIPOSITION alleine beweist deshalb
            # NICHT, dass der INHALT zur aktuellen Gruppenidentitaet passt --
            # der Marker TRAEGT seine eigene `table_id`/`section_id` (s.
            # `_write_open_round`) UND jedes betroffene Mitglieds-
            # Korrekturdatensatz traegt dieselben Identitaetsfelder (s.
            # `load_or_init_record`). Ein Widerspruch in IRGENDEINEM davon
            # (Marker ODER ein einzelnes Memberrecord) wird NICHT durch die
            # zufaellig passende Dateiposition verdeckt -> kontrollierter
            # HOLD, Marker/Members/round_no bleiben UNVERAENDERT (kein
            # `_clear_open_round`, kein Member-Write, keine neue Runde wird
            # erfunden) -- der naechste Aufruf sieht denselben Zustand
            # erneut und kann ihn mit der korrekten Identitaet erneut
            # pruefen.
            member_repair_keys = [
                save_correction_domain.group_repair_key(table.table_id, section_id, member["char_id"])
                for member in open_round["members"]
            ]
            member_records = [load_record(run_dir, k) for k in member_repair_keys]
            marker_identity_ok = (
                open_round.get("table_id") == table.table_id and open_round.get("section_id") == section_id
            )
            members_identity_ok = all(
                member_record is not None
                and member_record.get("table_id") == table.table_id
                and member_record.get("section_id") == section_id
                and member_record.get("operation_key") == ROLE_GROUP
                and member_record.get("char_id") == member["char_id"]
                and member_record.get("persona_key") == member["persona_key"]
                for member_record, member in zip(member_records, open_round["members"])
            )
            if not (marker_identity_ok and members_identity_ok):
                emit("save_correction_hold", {
                    "section_id": section_id, "table_id": table.table_id,
                    "reason": "group_round_identity_mismatch",
                })
                break
            # R12-W76 (F02-SHAPE Gruppenpfad, F02 §B): dieselbe SHAPE-Probe
            # wie der Einzelfigurpfad (`_window.is_resumable_pre_send_pause`/
            # `pursue_single_figure_correction`s eigener Check) -- ein
            # korrupter `attempts_used` (bool statt int, oder ausserhalb des
            # gueltigen offenen Slotbereichs 1..max_attempts) darf auch HIER,
            # VOR jedem Resume-Transport, nicht unbemerkt durchrutschen. Der
            # getrennte Gruppen-`round_no` (s.u.) ist NICHT das Versuchs-
            # budget einer Figur -- diese Probe prueft ausschliesslich die
            # pro-Mitglied `attempts_used`-Werte, NICHT `round_no`.
            members_shape_ok = all(
                isinstance(member_record.get("attempts_used"), int)
                and not isinstance(member_record.get("attempts_used"), bool)
                and 1 <= member_record.get("attempts_used") <= max_attempts
                for member_record in member_records
            )
            if not members_shape_ok:
                # R12-W77 (F02-MARKER-Fix, 01_BINDUNGSERHALT.md §B,
                # L06-GROUP-CONTROL): W76 rief hier je Mitglied `mark_hold`
                # UND `_clear_open_round` auf -- das zerstoert GENAU die
                # widerspruechliche Runde (Marker geloescht, BEIDE
                # Memberrecords ueberschrieben), die dieser Vorpruefzweig
                # eigentlich schuetzen soll (GENERALREVIEW.md §4). Die Zahl-/
                # SHAPE-Pruefung selbst bleibt (`members_shape_ok` oben) --
                # die Ablehnung HAELT jetzt NUR noch VOR jedem Transport,
                # OHNE Marker/Memberrecords/round_no/attempts/Requesthistorie
                # anzufassen (PRE==POST, byte-/modegleich). Kein neuer
                # Rundenaufbau beim naechsten Resume -- derselbe Marker und
                # dieselben (weiterhin korrupten) Memberrecords werden beim
                # naechsten Aufruf erneut genau hier abgelehnt (Wiederholung
                # bleibt gleich, keine manuelle Reparatur des Werts).
                emit("save_correction_hold", {
                    "section_id": section_id, "table_id": table.table_id,
                    "reason": "invalid_resume_slot_shape",
                })
                break
            # F1-NACHZUG (ZR-R9-PR3316-PREMERGE-NACHZUG-20261122, GROUP-
            # REVIEW.md F1): die offene Runde bindet seit diesem Nachzug den
            # ORIGINAL-Snapshot selbst (s. `_write_open_round`) -- ein
            # Resume MUSS genau diese Bindung uebernehmen, NICHT den beim
            # naechsten `complete_section`-Aufruf frisch gelesenen Current
            # (AR06-Bruch, s. `repro_open_round_snapshot.py`). Ein Marker
            # OHNE diese Bindung (Legacy, vor diesem Fix geschrieben) ist
            # eine unzureichend gebundene Erwartung -- kontrollierter HOLD,
            # Marker/Members/round_no bleiben unveraendert, KEIN Ersatzwert
            # aus einem frisch gelesenen Current.
            bound_prev_ref_by_member = open_round.get("expected_prev_ref_by_member")
            if bound_prev_ref_by_member is None:
                emit("save_correction_hold", {
                    "section_id": section_id, "table_id": table.table_id,
                    "reason": "group_round_missing_original_snapshot_binding",
                })
                break
            prev_ref_override = bound_prev_ref_by_member
            round_no = open_round["round"]
            # R12-W74 (F01b Gruppen-Nachzug): VOR jedem Resume-Versand fuer
            # DIESE Rundenidentitaet (`table_id`/`section_id`/`ROLE_GROUP`/
            # `turn_idx=round_no`/`participant=table.leader`) dieselbe volle
            # Ledger-Klassifikation wie im Einzelfigurpfad (`_window.slot_
            # resumable`) -- ein bereits `accounted` Requestdatensatz MIT
            # `error` (echter Transportfehler VOR dieser Wiederaufnahme,
            # `finish_error`) oder eine offene/unklare Reservierung bleibt
            # TERMINAL: KEIN zweiter POST fuer dieselbe Runde. Ein durabler
            # Erfolg ODER echte Abwesenheit lassen den bestehenden,
            # unveraenderten Resume-Weg unten unberuehrt -- `send_
            # correction_turn`s eigener `find_durable_result`-Check deckt
            # beide Faelle bereits korrekt ab (kein zusaetzlicher Code
            # noetig).
            if not _window.slot_resumable(
                run_dir, role=ROLE_GROUP, table_id=table.table_id, section_id=section_id,
                turn_idx=round_no, participant=table.leader,
            ):
                for member in open_round["members"]:
                    member_repair_key = save_correction_domain.group_repair_key(
                        table.table_id, section_id, member["char_id"],
                    )
                    mark_hold(run_dir, member_repair_key, reason="unresolved_prior_round_outcome")
                _clear_open_round_best_effort(run_dir, table.table_id, section_id)
                emit("save_correction_hold", {
                    "section_id": section_id, "table_id": table.table_id,
                    "reason": "unresolved_prior_round_outcome",
                })
                break
            for member in open_round["members"]:
                pk = member["persona_key"]
                char_id = member["char_id"]
                repair_key = save_correction_domain.group_repair_key(table.table_id, section_id, char_id)
                record = load_record(run_dir, repair_key)
                original_block = member["original_block"]
                acceptance = save_correction_domain.evaluate(original_block, char_id)
                candidates.append({
                    "persona_key": pk, "char_id": char_id, "repair_key": repair_key,
                    "acceptance": acceptance, "original_block": original_block,
                    "attempt_no": record["attempts_used"] if record is not None else 1,
                    # G1-Nachzug: ein Resume uebernimmt die bereits VOR dem
                    # Crash durabel gesetzte `fresh_resend_grant_consumed`-
                    # Markierung (s. `begin_attempt`) unveraendert -- diese
                    # Runde selbst ruft `begin_attempt` NICHT erneut auf
                    # (s.o.), die Markierung stammt also IMMER aus dem
                    # urspruenglichen, hier fortgesetzten Sendeversuch.
                    "fresh_resend_grant": bool(record.get("fresh_resend_grant_consumed")) if record is not None else False,
                })
        else:
            restored_from_adopted = False
            # ZR3330-Save-Haertung: die `persona_key`s, deren bereits ADOPTIERTER
            # Block in DIESER Iteration aus dem Korrekturdatensatz
            # zurueckgespielt wurde -- noetig, um direkt NACH dem idempotenten
            # Replay-`complete_section`-Aufruf unten zu erkennen, ob GENAU
            # dieser laengst abgeschlossene Kandidat unter den AKTUELL
            # geltenden Regeln (z.B. ein neuerer, strengerer Export-/
            # Bindungscheck) nicht mehr besteht.
            restored_from_adopted_pks: set[str] = set()
            restored_best_effort = False
            # ZR3330-Save-Haertung: GENAU die
            # Mitglieder, deren zurueckgespielter Kandidat best-effort war --
            # s. Aufruf von `store.complete_section` weiter unten.
            restored_best_effort_pks: set[str] = set()
            # F1-NACHZUG (ZR-R9-PR3316-PREMERGE-NACHZUG-20261122, GROUP-
            # REVIEW.md F1): die aktive Abschlussautorität bindet den
            # ORIGINAL-Snapshot GENAU HIER -- beim allerersten Betreten
            # dieses Zweigs fuer diese Rundenidentitaet, VOR dem Marker-
            # Write/dem ersten Versand unten. Eine bereits vorhandene
            # eindeutige Bindung (ein Mitgliedsrecord aus einer frueheren,
            # dann gecrashten Prozessinstanz DIESER Runde, erkennbar z.B.
            # ueber `has_unfinished_group_round`/`has_resumable_group_hold`)
            # wird wiederverwendet, STATT erneut frisch zu lesen -- sonst
            # genau derselbe AR06-Bruch wie beim markerbasierten Resume. Ein
            # vom Aufrufer mitgegebener `prev_ref_override` (R12-AUTORECOVERY)
            # ist die staerkste bereits bestehende Bindung und hat Vorrang.
            _existing_round_records = [
                load_record(run_dir, save_correction_domain.group_repair_key(table.table_id, section_id, char_id))
                for char_id in (
                    table.chrononaut_ids.get(pk) for pk in harvest_completion.missing
                )
                if char_id is not None
            ]
            bound_prev_ref_by_member = prev_ref_override
            if bound_prev_ref_by_member is None:
                bound_prev_ref_by_member = next(
                    (
                        r.get("bound_prev_ref_by_member") for r in _existing_round_records
                        if r is not None and r.get("bound_prev_ref_by_member") is not None
                    ),
                    None,
                )
            if bound_prev_ref_by_member is None:
                bound_prev_ref_by_member = store.current_save_ref_snapshot(table, persona_state_store, states_dir)
            prev_ref_override = bound_prev_ref_by_member
            for pk in harvest_completion.missing:
                char_id = table.chrononaut_ids.get(pk)
                if char_id is None:
                    continue
                repair_key = save_correction_domain.group_repair_key(table.table_id, section_id, char_id)
                record = load_or_init_record(
                    run_dir, repair_key, persona_key=pk, char_id=char_id,
                    operation_key=ROLE_GROUP, table_id=table.table_id, section_id=section_id,
                    expected_prev_ref_by_member=bound_prev_ref_by_member,
                    require_hq=require_hq,
                )
                # R7-01 Part C (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-
                # R7 §02 C): BEVOR ein terminaler STATE_HOLD unten unveraendert
                # uebersprungen wird, einen engen, nachvollziehbaren
                # Wiederaufnahmeversuch ueber den bestehenden Best-effort-
                # Strukturvertrag unternehmen (s. `resume_hold_via_
                # structural_best_effort`-Docstring fuer die vollstaendigen
                # Vorbedingungen). Greift NICHT, bleibt `record` unveraendert
                # STATE_HOLD und der bestehende Skip-Zweig unten verhaelt
                # sich bytegleich zum Vor-Fix-Verhalten.
                if record["state"] == STATE_HOLD and repair_key in _entry_hold_repair_keys:
                    resumed_record = resume_hold_via_structural_best_effort(
                        run_dir, repair_key, char_id=char_id, table_id=table.table_id, section_id=section_id,
                    )
                    if resumed_record is None:
                        # ZR-R8-LIVESYNC-PALIMPSEST-20261119-R1 Stage I
                        # (M7-Save-Fix): zweiter, zum Drift-Fall oben
                        # paralleler Wiederaufnahmeversuch fuer GENAU den
                        # `transport_error:`-Praefix-Fall (s. `resume_hold_
                        # via_transport_error_best_effort`-Docstring) --
                        # greift NICHT fuer `unjustified_semantic_drift`
                        # (das hat die Funktion oben bereits behandelt) und
                        # laesst jeden anderen HOLD-Grund unveraendert
                        # terminal.
                        resumed_record = resume_hold_via_transport_error_best_effort(
                            run_dir, repair_key, char_id=char_id, table_id=table.table_id, section_id=section_id,
                        )
                    if resumed_record is not None:
                        record = resumed_record
                # Restart-Sicherheit (analog SC07 im Einzelfigurpfad): ein
                # bereits TERMINAL abgeschlossener Datensatz (HOLD -- Budget
                # erschoepft, Drift, Blockade -- ODER bereits adoptiert) wird
                # NIE erneut angefragt, unabhaengig vom Zaehlerstand.
                #
                # R12-W73 (Invariante 6, Guard): `STATE_WINDOW_PAUSED`
                # gehoert ausdruecklich in diese Skip-Menge -- ein
                # pausiertes Mitglied wird NIE ueber diesen FRISCHEN Zweig
                # (der unten `begin_attempt`/einen neuen `round_no`
                # eroeffnet) erneut aufgenommen, das waere eine
                # Doppelzaehlung desselben Slots. Der einzige regulaere
                # Resume-Weg fuer ein WINDOW_PAUSED-Mitglied ist der
                # `open_round is not None`-Zweig oben (derselbe `round_no`,
                # dasselbe Mitgliederset, KEIN `begin_attempt`) -- solange
                # dieser Fix den Marker UND den Mitgliedszustand IMMER
                # gemeinsam setzt (s. `outcome.blocked`-Zweig unten), wird
                # dieser Zweig fuer ein WINDOW_PAUSED-Mitglied praktisch nie
                # erreicht; die Skip-Bedingung bleibt trotzdem als
                # Verteidigungslinie bestehen.
                if record["state"] in (STATE_HOLD, STATE_ADOPTED, STATE_WINDOW_PAUSED) or attempts_exhausted(record, max_attempts):
                    # R-SCF-A (02_SAVEVERTRAG.md §D/§E "Fuenfer-Ernte"):
                    # additiver Seiteneffekt, NUR ein Datei-Write in einem
                    # eigenen Verzeichnis (`save_compat/...`) -- RUEHRT
                    # `record`/`state`/`attempts_used`/die bestehende
                    # Skip-/Resume-Logik dieser Funktion NICHT an (bewusst
                    # KEIN `mark_hold` hier, s. Modulkommentar oben zu
                    # empirisch belegten Breitenregressionen durch
                    # Kontrollfluss-Aenderungen an dieser Stelle). Erfasst
                    # genau den Fall "echtes Re-Export-Budget dieser Figur
                    # in dieser Gruppenoperation erschoepft" (nicht HOLD/
                    # ADOPTED/WINDOW_PAUSED, die haben ihre eigene, bereits
                    # bestehende Behandlung).
                    if (
                        record["state"] not in (STATE_HOLD, STATE_ADOPTED, STATE_WINDOW_PAUSED)
                        and save_compatibility_core.latest_compat_export(run_dir, repair_key) is None
                    ):
                        # Nur EINMAL je `repair_key` gebaut (Idempotenz-
                        # Check ueber den bereits vorhandenen, nie
                        # ueberschreibenden Exportspeicher selbst) -- ein
                        # wiederholter Aufruf dieser Funktion (z.B. erneuter
                        # `store.complete_section`-Poll) haeuft sonst
                        # identische Exportversionen fuer unveraendertes
                        # `bound_block` an.
                        # R-SCF-A: `record.get("bound_block")` ist im
                        # Gruppenpfad strukturell IMMER `None` (weder
                        # `load_or_init_record` noch `begin_attempt` erhalten
                        # hier je einen `original_block`-Parameter, anders
                        # als im Einzelfigurpfad) -- `harvested.get(pk)` ist
                        # die tatsaechliche, zuletzt empfangene (wenn auch
                        # nicht akzeptierte) Antwort fuer `pk` und damit die
                        # einzig sinnvolle `best_view`.
                        _write_compat_export_on_exhaustion(
                            run_dir, repair_key=repair_key, participant_id=pk, char_id=char_id,
                            role=ROLE_GROUP, table_id=table.table_id, section_id=section_id,
                            best_view=harvested.get(pk), errors=[],
                            reason="group_attempt_budget_exhausted",
                        )
                    if record["state"] == STATE_ADOPTED and record.get("adopted_block") is not None:
                        # W53-SS7 (CARRY-FORWARD seit W48/W49): dieser
                        # Kandidat wurde in einer frueheren, dann gecrashten
                        # Runde bereits akzeptiert UND die adoptierten
                        # Blockbytes wurden atomar mit state=ADOPTED
                        # persistiert (s. mark_adopted). Ohne dieses
                        # Zurueckspielen wuerde `harvested[pk]` weiterhin den
                        # alten (ungueltigen) Vorabsturz-Stand zeigen und der
                        # bereits akzeptierte Block waere nach einem Absturz
                        # GENAU zwischen `_clear_open_round` und
                        # `store.complete_section` dauerhaft verloren. Kein
                        # neuer Versand, kein `begin_attempt`, `attempts_used`
                        # bleibt unveraendert -- es wird nur der bereits
                        # erledigte Korrekturstand fuer die naechste
                        # `complete_section`-Pruefung sichtbar gemacht.
                        harvested[pk] = record["adopted_block"]
                        restored_from_adopted = True
                        restored_from_adopted_pks.add(pk)
                        if record.get("best_effort"):
                            # R4-STARTFRESH: ein zurueckgespielter Best-
                            # Effort-Kandidat (s. unten) braucht denselben
                            # Store-seitigen Bypass wie bei seiner
                            # urspruenglichen Adoption -- sonst wuerde der
                            # idempotente Replay-`complete_section`-Aufruf
                            # unten ihn faelschlich erneut als `missing`
                            # zurueckmelden.
                            restored_best_effort = True
                            # ZR3330-Save-Haertung: der Bypass gilt NUR fuer GENAU dieses
                            # zurueckgespielte Mitglied -- ein ANDERES, noch
                            # unverarbeitetes/gehaltenes Mitglied in
                            # `harvested` (z.B. weiterhin HOLD via
                            # `structural_cap_overflow_silent_trace_loss`)
                            # darf durch As Rettung KEINEN unzulaessigen
                            # Block geschrieben bekommen -- s. `store.
                            # complete_section`s additives `best_effort_
                            # pks` weiter unten.
                            restored_best_effort_pks.add(pk)
                    continue
                original_block = harvested.get(pk)
                acceptance = save_correction_domain.evaluate(original_block, char_id)
                # P2-FIX (ZR-N2R-ANSCHLUSS-20261019-R4, PRODUCT-REVIEW.md
                # §P2): der bereits eindeutig gebundene, konfliktfreie
                # Ursprungskandidat (die erste GM-Ausgabe VOR jeder
                # Nachbesserung, hier `harvested[pk]` an genau dieser
                # Stelle) nimmt sonst NIE an der Bestwertspur teil -- der
                # einzige produktive `update_best_candidate`-Aufruf stand
                # bisher NUR nach einer empfangenen Korrekturantwort (s.
                # unten), wodurch eine schlechtere Nachbesserung faelschlich
                # gewinnen konnte. `record["attempts_used"] == 0` ist GENAU
                # "VOR der ersten Nachbesserung" (vor dem folgenden
                # `begin_attempt`); Wiederaufnahme (`open_round is not
                # None`-Zweig oben) erreicht diesen Codepfad NICHT erneut
                # und setzt dadurch auch KEINEN vorhandenen Kandidaten
                # zurueck. Dieselbe vollstaendige Fehlermetrik
                # (`acceptance.structure.total_error_count`) wie der
                # bestehende Aufruf unten -- `update_best_candidate`s
                # eigene Gleichstandsregel (spaetere gewinnt) bleibt
                # unveraendert. Ein fehlender Ursprung (`original_block is
                # None`, z.B. die Gruppe hat bisher ueberhaupt noch nichts
                # geliefert) wird NICHT registriert -- kein Kandidat ohne
                # tatsaechlich gebundenen Block.
                if record["attempts_used"] == 0 and original_block is not None:
                    update_best_candidate(
                        run_dir, repair_key, block=original_block,
                        error_count=acceptance.structure.total_error_count,
                    )
                candidates.append({
                    "persona_key": pk, "char_id": char_id, "repair_key": repair_key,
                    "acceptance": acceptance, "original_block": original_block,
                    "attempt_no": record["attempts_used"] + 1,
                    # G1-Nachzug (ZR-PLAYTEST-ANSCHLUSS-20261125): dieser
                    # frische Kandidat loest GLEICH unten den naechsten
                    # physischen Sendeversuch aus (`begin_attempt`). Traegt
                    # der Datensatz einen noch unverbrauchten Grant
                    # (`fresh_resend_grant_pending`, s. `authorize_
                    # transport_error_fresh_resend`), ist DIESER Versand
                    # GENAU der eine, den die Freigabe erlaubt -- markiert
                    # fuer die Antwortverarbeitung unten, die den Grant bei
                    # jedem Nicht-Erfolg terminal HOLDet statt automatisch
                    # erneut anzufragen.
                    "fresh_resend_grant": bool(record.get("fresh_resend_grant_pending")),
                })

            if not candidates:
                if restored_from_adopted:
                    # F2-NACHZUG: der eben zurueckgespielte Block ("wieder-
                    # hergestellt") durchlief NIE die PRE-SEND-HQ-Erstpruefung
                    # (er fehlte zu diesem Zeitpunkt noch komplett) -- hier,
                    # VOR Plan/Publish, erneut pruefen.
                    hq_violation = _hq_violation_hold_reason()
                    if hq_violation is not None:
                        emit("save_correction_hold", {
                            "section_id": section_id, "table_id": table.table_id,
                            "reason": hq_violation,
                        })
                        harvest_completion = store.CompletionResult(
                            success=False, already_completed=False, written=False,
                            members_completed=[], missing=[], reason=hq_violation,
                        )
                        break
                    # Mindestens ein bereits adoptierter Block wurde eben aus
                    # dem Corrector-Metadatum zurueckgespielt -- GENAU DESHALB
                    # jetzt (idempotent, unveraenderter Store) erneut
                    # `complete_section` aufrufen, BEVOR die while-Schleife
                    # terminiert, statt den wiederhergestellten Stand
                    # ungenutzt zu verwerfen (s. Modulkommentar oben).
                    harvest_completion = store.complete_section(
                        lobby, table, section_id, harvested, states_dir, today, harvest_validator, persona_state_store,
                        best_effort=restored_best_effort, best_effort_pks=frozenset(restored_best_effort_pks),
                        prev_ref_override=prev_ref_override,
                    )
                    # ZR3330-Save-Haertung: ein zurueckgespielter `adopted_
                    # block` ist eine HISTORISCHE Tatsache (unter den zum
                    # Adoptionszeitpunkt geltenden Regeln akzeptiert) -- keine
                    # Garantie, dass er unter AKTUELL geltenden Regeln (z.B.
                    # einem neueren, strengeren Export-/Bindungscheck wie dem
                    # verwaisten-aktive-Referenz-/Dopplungs-Check) weiterhin
                    # besteht. Besteht er NICHT mehr (`pk` bleibt trotz
                    # Replay in `missing`), wuerde diese `while`-Schleife
                    # beim naechsten Durchlauf GENAU DENSELBEN, bereits
                    # terminal ADOPTIERTEN Datensatz ERNEUT zurueckspielen --
                    # derselbe Replay-Reject-Zyklus wiederholt sich dann OHNE
                    # jeden Modellaufruf und OHNE jeden Fortschritt endlos
                    # (nachgewiesenes Verhalten: Alternieren zwischen zwei `missing`-
                    # Mengen). Kontrollierter Halt statt Dauerschleife: der
                    # bereits terminale ADOPTED-Datensatz bleibt UNVERAENDERT
                    # (keine nachtraegliche Entwertung einer historisch
                    # korrekten Adoption, kein neuer `mark_hold` darueber),
                    # aber die GRUPPE bleibt hier ehrlich `missing` stehen --
                    # EIN einziger zusaetzlicher `complete_section`-Aufruf,
                    # keine zwoelf.
                    if set(restored_from_adopted_pks) & set(harvest_completion.missing):
                        emit("save_correction_hold", {
                            "section_id": section_id, "table_id": table.table_id,
                            "reason": "adopted_block_no_longer_valid",
                        })
                        break
                    continue
                # R4-STARTFRESH (Owner-Vertrag, 2026-10-28, ueberschreibt die
                # fruehere §C-Formulierung "kein kuenstlicher Erfolg" -- ein
                # General-Drift, s. Moduldocstring oben; RECONCILIATION-V2,
                # 2026-10-29: SAVECOMPAT hat Vorrang, Best-Effort ist NUR
                # Fallback, s. Modulkommentar unten): Budget fuer JEDES noch
                # fehlende Mitglied erschoepft. Statt unveraendert HOLD
                # zurueckzugeben, wird GEPRUEFT, ob JEDES noch fehlende
                # Mitglied einen waehrend der Schleife beobachteten, NICHT per
                # `detect_unjustified_drift` abgelehnten Kandidaten traegt
                # (`best_candidate_block`, s. `update_best_candidate`/die
                # Verarbeitung unten) UND dieser Kandidat NICHT bereits durch
                # die bestehende, deterministische SAVECOMPAT-Wallet-
                # Projektion (`save_compatibility_domain.evaluate_with_
                # wallet_projection` -- EXAKT dieselbe reine Funktion, die
                # `core.compat_load_service.build_compat_repair_fn`s `_repair`
                # als ERSTEN Schritt vor jedem SL-gestuetzten Reparaturversuch
                # anwendet) schema-gueltig gemacht werden koennte. SAVECOMPAT
                # erzeugt in diesem Fall einen ECHTEN, vollstaendig gueltigen
                # Save (ueber den bereits bestehenden Zwei-Prozess-Compat-
                # Ladeweg, `_write_compat_export_on_exhaustion` schreibt den
                # Umschlag bereits weiter oben UNVERAENDERT) -- das ist
                # STRIKT besser als ein best-effort-imperfekter Save. Best-
                # Effort ist deshalb NUR der Fallback fuer die EINE
                # Fehlerklasse, die SAVECOMPAT STRUKTURELL NICHT beheben
                # kann: Cap-Ueberlaeufe (`maxItems`/`minItems`, z.B.
                # `continuity.shared_echoes` -- "zu viele Echos", kein
                # korrekter Einzelwert, s. `has_residual_structural_cap_
                # overflow`/`STRUCTURAL_CAP_OVERFLOW_CHECKS` oben). JEDER
                # andere Rest-Fehler (Typ/required/enum/const/...) hat einen
                # deterministisch ODER per SL ableitbaren KORREKTEN
                # Einzelwert -- SAVECOMPAT (Wallet-Projektion ODER die
                # modellgestuetzte Reparaturbruecke, `core.compat_load_
                # service.build_compat_repair_fn`) bleibt dafuer zustaendig.
                #
                # NUR wenn fuer ALLE noch fehlenden Mitglieder sowohl ein
                # Kandidat existiert ALS AUCH dieser Kandidat NACH der
                # Wallet-Projektion noch mindestens einen `maxItems`/
                # `minItems`-Fehler traegt, wird best-effort abgeschlossen --
                # sonst wuerde `store.complete_section(best_effort=True)`s
                # blanket Bypass (JEDES schema-fehlerhafte `harvested[pk]`
                # wird toleriert) auch ein Mitglied OHNE sauberen
                # Einzelkandidaten (reiner Drift-/Konflikt-Fall) ODER ein
                # SAVECOMPAT-reparierbares Mitglied faelschlich mit
                # durchschleifen. Ein solches Mitglied bleibt deshalb --
                # unveraendert -- terminal HOLD (der `break` unten), die
                # GESAMTE Runde dann ohne jeden best-effort-Abschluss (der
                # bereits geschriebene Compat-Umschlag bleibt die Bruecke
                # zum spaeteren Zwei-Prozess-Ladeweg).
                missing_pks = list(harvest_completion.missing)
                best_effort_candidates: dict[str, tuple[str, dict]] = {}
                all_missing_have_candidate = True
                for pk in missing_pks:
                    char_id = table.chrononaut_ids.get(pk)
                    if char_id is None:
                        all_missing_have_candidate = False
                        continue
                    member_repair_key = save_correction_domain.group_repair_key(table.table_id, section_id, char_id)
                    member_record = load_record(run_dir, member_repair_key)
                    # P1-FIX (ZR-N2R-ANSCHLUSS-20261019-R4, PRODUCT-REVIEW.md
                    # §P1): ein bereits terminal HOLD/WINDOW_PAUSED-Mitglied
                    # (z.B. `unjustified_semantic_drift`, ein ungeklaerter
                    # Requestzustand oder bereits ADOPTED) darf durch DIESEN
                    # Best-Effort-Fallback NIE aufgeloest werden -- auch
                    # dann nicht, wenn ein FRUEHERER `best_candidate_block`
                    # existiert (seit P2 oben kann das sogar schon der
                    # allererste, VOR der ersten Nachbesserung registrierte
                    # Ursprungskandidat sein). Ein explizit terminaler
                    # Kontrollflussentscheid bleibt terminal, unabhaengig
                    # davon, ob der aeltere Kandidat inhaltlich besser ist.
                    # Nur ein echt ERSCHOEPFTER, NICHT terminal abgelehnter
                    # Zustand (`attempts_used >= max_attempts`, state WEDER
                    # HOLD NOCH WINDOW_PAUSED NOCH ADOPTED NOCH ABORTED) ist
                    # fuer diesen Fallback ueberhaupt zulaessig -- GENAU der
                    # vom Owner-Vertrag gemeinte "waehrend der Schleife
                    # beobachtete, NICHT per `detect_unjustified_drift`
                    # abgelehnte" Fall. Diese Pruefung muss fuer ALLE
                    # betroffenen Mitglieder erfolgreich sein, BEVOR das
                    # erste `mark_adopted` unten passiert (`all_missing_
                    # have_candidate` bleibt dafuer EINE gemeinsame Flagge
                    # ueber die gesamte Schleife) -- kein teilweise
                    # umetikettierter Gruppenstand. Fehlt der Record selbst
                    # (sollte hier defensiv nie vorkommen), gilt dasselbe:
                    # kein zulaessiger Fallback. Die bestehende Wiederaufnahme
                    # bereits ADOPTED gespeicherter Bloecke (`restored_from_
                    # adopted`-Zweig oben) bleibt davon unberuehrt -- ein
                    # ADOPTED-Mitglied erreicht diesen Zweig ueberhaupt nicht
                    # (s. `continue` dort), diese Pruefung ist eine reine
                    # Verteidigungslinie.
                    member_fallback_eligible = (
                        member_record is not None
                        and member_record.get("state") not in (
                            STATE_HOLD, STATE_WINDOW_PAUSED, STATE_ADOPTED, STATE_ABORTED,
                        )
                        and attempts_exhausted(member_record, max_attempts)
                    )
                    if not member_fallback_eligible:
                        all_missing_have_candidate = False
                        continue
                    best_block = member_record.get("best_candidate_block")
                    if best_block is None:
                        # RECONCILIATION-V4 (Owner-/Lead-Entscheidung,
                        # 2026-10-29, Resume-Fall): ein bereits ERSCHOEPFTER
                        # Record aus einem FRUEHEREN Prozess (`attempts_used
                        # >= max_attempts`, kein weiterer Schleifendurchlauf
                        # in DIESEM Aufruf -> `update_best_candidate` wurde
                        # fuer DIESEN Prozess nie erreicht) traegt deshalb
                        # KEIN `best_candidate_block`. Der zuletzt tatsaechlich
                        # vom GM produzierte Kandidat ist in GENAU diesem
                        # Fall bereits persistiert: `_write_compat_export_on_
                        # exhaustion` (weiter oben in diesem selben Zweig,
                        # UNVERAENDERT) schreibt `best_view=harvested[pk]`
                        # nach `run_dir/save_compat/<repair_key>/<version>.
                        # json`, sobald ein Mitglied erschoepft UND noch kein
                        # Export vorhanden ist. Reiner Lesezugriff ueber den
                        # bereits bestehenden `latest_compat_export` --- KEIN
                        # neuer GM-Call, KEIN `begin_attempt`. `best_view`
                        # ist IMMER der zuletzt in `harvested[pk]` gelandete
                        # Kandidat, NIE ein per `detect_unjustified_drift`
                        # abgelehnter (ein solcher landet nie in `harvested`,
                        # s. Antwortverarbeitung unten -- `best_view` stammt
                        # ausschliesslich aus `harvested.get(pk)` zum
                        # Erschoepfungszeitpunkt).
                        compat_export = save_compatibility_core.latest_compat_export(run_dir, member_repair_key)
                        best_block = compat_export.get("best_view") if compat_export is not None else None
                    if best_block is None:
                        all_missing_have_candidate = False
                        continue
                    if not has_residual_structural_cap_overflow(best_block, char_id):
                        # SAVECOMPAT (deterministische Wallet-Projektion ODER
                        # die modellgestuetzte Reparaturbruecke) bleibt fuer
                        # diesen Kandidaten zustaendig -- entweder bereits
                        # jetzt schema-gueltig (Wallet-Projektion) ODER die
                        # verbleibenden Fehler sind Wert-/Form-/Typfehler mit
                        # einem ableitbaren korrekten Einzelwert, KEIN
                        # Cap-Ueberlauf. KEIN Best-Effort fuer dieses
                        # Mitglied -- der bestehende Zwei-Prozess-Compat-
                        # Ladeweg liegt strikt vorne.
                        all_missing_have_candidate = False
                        continue
                    best_effort_candidates[pk] = (member_repair_key, best_block)
                if all_missing_have_candidate and best_effort_candidates:
                    # F2-NACHZUG: diese best-effort "uebernommenen" Bloecke
                    # durchliefen NIE die PRE-SEND-HQ-Erstpruefung (sie
                    # fehlten zu diesem Zeitpunkt noch komplett) -- hier,
                    # VOR Adoption/Plan/Publish, erneut pruefen.
                    hq_violation = None
                    if require_hq:
                        for pk, (_member_repair_key, best_block) in best_effort_candidates.items():
                            hq_violation = save_correction_domain.hq_mode_hold_reason(pk, best_block)
                            if hq_violation is not None:
                                break
                    if hq_violation is not None:
                        emit("save_correction_hold", {
                            "section_id": section_id, "table_id": table.table_id,
                            "reason": hq_violation,
                        })
                        harvest_completion = store.CompletionResult(
                            success=False, already_completed=False, written=False,
                            members_completed=[], missing=[], reason=hq_violation,
                        )
                        break
                    for pk, (member_repair_key, best_block) in best_effort_candidates.items():
                        harvested[pk] = best_block
                        mark_adopted(run_dir, member_repair_key, adopted_block=best_block, best_effort=True)
                        emit("save_correction_best_effort", {
                            "section_id": section_id, "table_id": table.table_id, "persona_key": pk,
                        })
                    harvest_completion = store.complete_section(
                        lobby, table, section_id, harvested, states_dir, today, harvest_validator, persona_state_store,
                        best_effort=True, prev_ref_override=prev_ref_override,
                    )
                    continue
                break  # Budget fuer jedes noch fehlende Mitglied erschoepft -- ehrliches HOLD beim Aufrufer

            # NACHZUG r2 (F2, "begin_attempt laeuft schon vor der Ermittlung
            # der naechsten Rundennummer"): die Rundennummer wird jetzt VOR
            # `begin_attempt` ermittelt UND auf Lesbarkeit geprueft -- vorher
            # kostete ein Lesefehler am Zaehlerpfad bereits einen verbrauchten
            # Versuch (Budget war schon weg, BEVOR die Rundennummer je stand),
            # obwohl physisch NIE gesendet wurde. Ein unresolvbarer Zaehler
            # haelt jetzt kontrolliert, BEVOR irgendein Attempt/Marker/Send
            # fuer diese Runde angefasst wird (kein Budgetverbrauch, kein
            # Rundenwechsel, kein Send auf unklarer Grundlage).
            try:
                round_no = _next_round_no(run_dir, table.table_id, section_id)
            except CounterReadUnresolvedError:
                emit("save_correction_hold", {
                    "section_id": section_id, "table_id": table.table_id,
                    "reason": "group_round_counter_unresolved",
                })
                break
            for c in candidates:
                begin_attempt(run_dir, c["repair_key"], consume_fresh_resend_grant=c.get("fresh_resend_grant", False))
            # Marker VOR dem Versand persistieren (Crash-Fenster "vor Send"
            # UND "nach Response vor Checkpoint" werden dadurch identisch
            # behandelt -- beide finden beim Neustart denselben offenen
            # Marker und reichen `send_correction_turn` dieselbe
            # Operationsidentitaet erneut ein, s. Modulkommentar oben).
            _write_open_round(run_dir, table.table_id, section_id, round_no, [
                {"persona_key": c["persona_key"], "char_id": c["char_id"], "original_block": c["original_block"]}
                for c in candidates
            ], expected_prev_ref_by_member=prev_ref_override, require_hq=require_hq)

        message = save_correction_domain.build_group_correction_message(
            table_id=table.table_id, section_id=section_id, requests=candidates, max_attempts=max_attempts,
        )
        emit("save_correction_attempt", {
            "section_id": section_id, "table_id": table.table_id,
            "members": [c["persona_key"] for c in candidates], "round": round_no,
        })
        # FIX2 (01-PRODUCT-REVIEW.md "Die tatsaechliche Nachforderung muss
        # in die Ausgabe passen"): mehrere vollstaendige v7-Personal-Saves
        # in EINER Nachricht, aber demselben EINEN konfigurierten Outputbound
        # anzufordern, trunkiert nachweislich (belegter 12.000-Token-Cap,
        # BREACH-Export mitten im JSON abgeschnitten, waehrend MAHLBERG
        # denselben Rahmen bereits verbraucht hatte). Reine Transport-
        # Grenze, GENAU fuer DIESEN Versand (keine Breitenaenderung an
        # `gm_transport.output_limit_tokens` selbst, kein Einfluss auf
        # andere Rollen/Turns): das deklarierte Limit skaliert mit der
        # Mitgliederzahl DIESER Runde, damit der Transport nachweislich
        # genug Raum fuer ALLE angeforderten vollstaendigen Bloecke
        # deklariert -- bei genau EINEM Mitglied (der ueberwiegende Fall,
        # inkl. jedes bestehenden Resume-Tests) bleibt das Verhalten exakt
        # unveraendert (kein Override, `send_correction_turn` faellt auf
        # `gm_transport.output_limit_tokens` zurueck). Ohne ermittelbaren
        # Basiswert (Fake-/Testtransport ohne `output_limit_tokens`) bleibt
        # ebenfalls unveraendert `None` (kein erfundenes Limit).
        base_output_limit = getattr(gm_transport, "output_limit_tokens", None)
        output_limit_override = (
            base_output_limit * len(candidates)
            if base_output_limit is not None and len(candidates) > 1
            else None
        )
        outcome = send_correction_turn(
            run_dir, role=ROLE_GROUP, table_id=table.table_id, section_id=section_id,
            participant=table.leader, turn_idx=round_no, outgoing_text=message,
            gm_transport=gm_transport, table=table, output_limit_tokens_override=output_limit_override,
        )
        if outcome.blocked:
            reason = outcome.reason or "blocked"
            # R12-W73 (Invariante 6): bei einem NACHWEISLICH unversandten
            # Deadline-vor-Versand-Block (Rundenidentitaet = `role=
            # ROLE_GROUP`, `turn_idx=round_no`, `participant=table.leader`
            # -- GENAU die Identitaet, mit der `send_correction_turn` oben
            # aufgerufen wurde) bleiben die offene Runde (`_open_round`-
            # Marker) UND das Mitgliederset ERHALTEN -- NICHT `_clear_open_
            # round`, NICHT terminal `mark_hold`. Der naechste Aufruf nimmt
            # oben (`open_round is not None`-Zweig) denselben `round_no`
            # und dasselbe Mitgliederset wieder auf, OHNE erneutes
            # `begin_attempt` (kein Doppelzaehlen). Idempotent: `mark_
            # window_paused` schreibt nur, wenn `reason` sich aendert.
            if _window.is_pre_send_deadline_reason(reason) and _window.slot_never_sent(
                run_dir, role=ROLE_GROUP, table_id=table.table_id, section_id=section_id,
                turn_idx=round_no, participant=table.leader,
            ):
                for c in candidates:
                    mark_window_paused(run_dir, c["repair_key"], reason=reason)
                emit("save_correction_hold", {
                    "section_id": section_id, "table_id": table.table_id, "reason": reason,
                })
                break
            # P2 (R4-Rundenabschluss): eine sicher beobachtete, vollstaendig
            # verbuchte Kontingent-/Budgetablehnung (`send_correction_turn`
            # erkennt `ProviderQuotaPausedError` getypt, kein Freitext-
            # Substring, s. dort) ist WEDER ein unklarer Versand NOCH ein
            # gewoehnlicher Transportdefekt -- `request_ledger.finish_error`
            # hat den Request bereits abschliessend `accounted` gebucht
            # (Reservierung/Verbrauch bleiben unangetastet, KEIN Refund).
            # Die offene Runde (Mitgliederset + original_block je Figur)
            # bleibt darum ERHALTEN -- NICHT `mark_hold`, NICHT `_clear_
            # open_round`. Ein NEUER `round_no` (reine Request-IDENTITAET,
            # s. `_next_round_no`-Modulkommentar oben -- NICHT das pro-
            # Figur-Korrekturbudget `attempts_used`) macht den naechsten
            # regulaeren Aufruf wieder sendefaehig: `request_ledger.begin`
            # erlaubt einen frischen Request fuer eine bereits `accounted`
            # Identitaet (nur eine OFFENE/nicht-`accounted` Reservierung
            # blockiert `begin`); `begin_attempt` wird hier NICHT erneut
            # aufgerufen -- kein zusaetzlicher Korrekturslot wird verbraucht,
            # keine alte Request-ID/kein alter Verbrauch/kein erfolgreicher
            # Save wird ueberschrieben. Erneutes Werfen (statt nur `break`)
            # laesst diese Pause denselben Pfad erreichen wie eine Quota-
            # Pause im gewoehnlichen Zug/der Pflichtreflexion -- `finalize`/
            # `run_full_section` fangen `ProviderQuotaPausedError` NICHT
            # (nur `_GateBlocked`), sie durchlaeuft ungefangen bis zum
            # bestehenden `except ProviderQuotaPausedError`-Pausenpfad
            # (`ui/tui.py`) -- dieselbe ruhige Spielermeldung wie jede
            # andere Kontingentpause, kein stilles "nicht abgeschlossen".
            if reason.startswith("quota_paused:"):
                # G1-Nachzug (ZR-PLAYTEST-ANSCHLUSS-20261125): der Transport
                # wurde hier bereits tatsaechlich aufgerufen (der Provider
                # hat mit einer Kontingentpause reagiert, s. `send_
                # correction_turn`s `except ProviderQuotaPausedError`-Zweig
                # oben) -- fuer einen Kandidaten mit einem noch unverbrauchten
                # Grant IST DAS bereits der eine erlaubte physische Versand.
                # Der bestehende Retry-Mechanismus unten (neuer `round_no`,
                # erneut sendefaehig OHNE `begin_attempt`) bleibt NUR fuer
                # Kandidaten OHNE Grant unveraendert bestehen -- sonst wuerde
                # der naechste reguläre Aufruf ueber den markergebundenen
                # Resume-Zweig GENAU DENSELBEN Grant ein zweites Mal physisch
                # senden ("derselbe verbrauchte Grant darf durch neue
                # round_no nicht wieder sendefaehig werden").
                grant_candidates = [c for c in candidates if c.get("fresh_resend_grant")]
                retry_candidates = [c for c in candidates if not c.get("fresh_resend_grant")]
                for c in grant_candidates:
                    _hold_fresh_resend_grant_exhausted(c["repair_key"], c["persona_key"])
                if retry_candidates:
                    # NACHZUG r2 (F2): `_next_round_no` kann seit dem Fix
                    # `CounterReadUnresolvedError` werfen -- die eigentliche
                    # Kontingentpause (`reason`) ist die massgebliche Ursache
                    # dieses Zweigs und MUSS unveraendert propagieren (s.
                    # `raise ProviderQuotaPausedError` unten); ein zusaetzlich
                    # unlesbarer Zaehler haelt die betroffenen Mitglieder nur
                    # terminal, OHNE einen zweiten, unklassifizierten
                    # Exceptiontyp an die Oberflaeche durchzureichen.
                    try:
                        new_round_no = _next_round_no(run_dir, table.table_id, section_id)
                    except CounterReadUnresolvedError:
                        for c in retry_candidates:
                            mark_hold(run_dir, c["repair_key"], reason="group_round_counter_unresolved")
                        _clear_open_round_best_effort(run_dir, table.table_id, section_id)
                    else:
                        _write_open_round(run_dir, table.table_id, section_id, new_round_no, [
                            {"persona_key": c["persona_key"], "char_id": c["char_id"], "original_block": c["original_block"]}
                            for c in retry_candidates
                        ], expected_prev_ref_by_member=prev_ref_override, require_hq=require_hq)
                else:
                    _clear_open_round_best_effort(run_dir, table.table_id, section_id)
                emit("save_correction_hold", {
                    "section_id": section_id, "table_id": table.table_id, "reason": reason,
                })
                raise ProviderQuotaPausedError(reason[len("quota_paused:"):])
            for c in candidates:
                mark_hold(run_dir, c["repair_key"], reason=reason)
            _clear_open_round_best_effort(run_dir, table.table_id, section_id)
            emit("save_correction_hold", {
                "section_id": section_id, "table_id": table.table_id, "reason": reason,
            })
            break

        for c in candidates:
            record_correction_received(run_dir, c["repair_key"], request_id=outcome.request_id)
            # R-SCF-A (02_SAVEVERTRAG.md §A/§E "Fuenfer-Ernte"): dieselbe
            # append-only Rohsicherung wie im Einzelfigurpfad -- JEDES
            # Gruppenmitglied dieser Runde bekommt die EINE empfangene
            # Rundenantwort (`outcome.text`, gemeinsam fuer alle `candidates`
            # dieser Runde) unter der EIGENEN `repair_key`/`char_id`-Bindung
            # archiviert, BEVOR Extraktion/Konfliktpruefung/Adoption
            # stattfindet. Reiner additiver Seiteneffekt.
            save_compatibility_core.archive_raw_response(
                run_dir, repair_key=c["repair_key"], char_id=c["char_id"], section_id=section_id,
                table_id=table.table_id, attempt_no=c["attempt_no"], request_id=outcome.request_id,
                raw_text=outcome.text or "",
            )

        # ZR3330 Fix B (00_AUFTRAG.md B, 01_PRUEFUNG.md B): derselbe injizierte
        # `save_guard_rejection_detector` (s. `core.runtime.SectionRuntime.
        # finalize`s identisches Vorrang-Gate) hat Vorrang vor JEDER weiteren
        # Auswertung DIESER Korrekturantwort -- eine ausdruecklich abgelehnte
        # Gastnachlieferung darf WEDER bester Kandidat (`update_best_
        # candidate`) NOCH uebernommener Stand (`mark_adopted`) werden, auch
        # wenn sie zusaetzlich einen formal gueltigen Save-Block traegt (der
        # belegte Fall: `outcome.text` traegt BEIDES). Der empfangene Block
        # und der verbrauchte Versuch bleiben belegt (Archivierung oben,
        # `begin_attempt` bereits vor dem Versand) -- aber terminal `mark_
        # hold` statt `_reset_for_next_attempt`: keine automatische
        # Folgeanforderung, kein Best-effort aus dieser Sperre (`last_reason`
        # erfuellt bewusst KEINEN der beiden von `has_resumable_group_hold`
        # anerkannten Re-Entry-Gruende), kein Wiederanlaufen der offenen
        # Runde (`_clear_open_round_best_effort` unten). Der Tisch selbst
        # bleibt spielbar -- dieser `break` verlaesst nur die Korrekturrunde,
        # nicht den Abschnitt; eine spaetere frische Antwort (neuer Turn,
        # neue Runde) verwendet wieder die aktuellen, unveraenderten Werte.
        if (
            outcome.text and save_guard_rejection_detector is not None
            and save_guard_rejection_detector(outcome.text)
        ):
            reason = (
                "Ausdrueckliche Protokoll-Verweigerung in der Korrekturantwort (SaveGuard- oder "
                "Level-Up-ausstehend-Meldung) -- hat Vorrang vor jedem gleichzeitig enthaltenen "
                "Save-Block, kein Kandidat, keine Uebernahme, kein Best Effort, keine automatische "
                "Folgeanforderung aus dieser Sperre."
            )
            for c in candidates:
                mark_hold(run_dir, c["repair_key"], reason=reason)
            _clear_open_round_best_effort(run_dir, table.table_id, section_id)
            emit("save_correction_hold", {
                "section_id": section_id, "table_id": table.table_id, "reason": reason,
            })
            break

        new_saves = harvest_extractor(outcome.text or "", cid_to_pk)
        # Die empfangene Antwort bleibt belegt. Vor der ersten Übernahme
        # alle angeforderten Blöcke prüfen, auch für den Korrekturspeicher.
        try:
            for c in candidates:
                json.dumps(new_saves.get(c["persona_key"]), ensure_ascii=False).encode("utf-8")
        except (ValueError, TypeError):
            reason = "Korrekturantwort nicht als UTF-8-JSON speicherbar."
            for c in candidates:
                mark_hold(run_dir, c["repair_key"], reason=reason)
            _clear_open_round_best_effort(run_dir, table.table_id, section_id)
            emit("save_correction_hold", {
                "section_id": section_id, "table_id": table.table_id, "reason": reason,
            })
            break
        # G02/SC06 (W54-Fix): der (unveraenderte, injizierbare)
        # `harvest_extractor` selbst bleibt verlustbehaftet ('erster
        # gewinnt' bei gleicher save_id, s. `saves.harvest_from_debrief`)
        # -- diese ZUSAETZLICHE, enge Pruefung sieht die ROHEN,
        # UNDEDUPLIZIERTEN Bloecke JE char_id in GENAU dieser EINEN
        # Antwort (`saves.extract_all_saves_raw`) und verhindert, dass ein
        # von `harvest_extractor` dennoch gelieferter `new_block` fuer eine
        # char_id uebernommen wird, deren Rohbloecke sich WIDERSPRECHEN
        # (gleiche char_id/save_id, ABWEICHENDER Inhalt). Andere, konflikt-
        # freie Mitglieder derselben Antwort bleiben unberuehrt (Gruppen-
        # Personen getrennt).
        raw_blocks_by_char: dict[str, list] = {}
        for blk in zeitriss_saves.extract_all_saves_raw(outcome.text or ""):
            cid = zeitriss_saves.block_char_id(blk)
            if cid:
                raw_blocks_by_char.setdefault(cid, []).append(blk)
        for c in candidates:
            pk = c["persona_key"]
            char_id = c["char_id"]
            new_block = new_saves.get(pk)
            if new_block is None:
                if c.get("fresh_resend_grant"):
                    # G1-A (Kernfall): der eine autorisierte Versand kam
                    # durch, enthielt aber KEINEN persoenlichen Save --
                    # OHNE diesen Zweig wuerde die naechste Schleifenrunde
                    # (unveraendertes `harvest_completion.missing`) diesen
                    # Datensatz sofort wieder als frischen Kandidaten
                    # aufgreifen und ein ZWEITES Mal `begin_attempt`/senden
                    # (der belegte Defekt, observed_new_transport_calls=2).
                    _hold_fresh_resend_grant_exhausted(c["repair_key"], pk)
                    continue
                continue  # weiterhin fehlend -- naechste complete_section-Pruefung meldet das erneut
            char_group = raw_blocks_by_char.get(char_id) or []
            char_conflicts = save_correction_domain.find_duplicate_save_ids(char_group) if len(char_group) > 1 else []
            if char_conflicts:
                # Mehrere rohe Bloecke fuer GENAU diese char_id mit
                # ABWEICHENDEM Inhalt -- `new_block` (die Auswahl des
                # unveraenderten `harvest_extractor`) wird NICHT uebernommen
                # (weder adoptiert noch in `harvested` geschrieben). Gleiche
                # Behandlung wie eine sonstige nicht akzeptierte Antwort
                # (s. `else`-Zweig unten): Slot gilt als ausgewertet, aber
                # NICHT terminal -- die naechste Runde (falls Budget
                # verbleibt, geprueft beim naechsten Fresh-Zweig-Eintritt
                # oben) fordert erneut an. Die SL erhaelt dabei die
                # tatsaechliche Mehrdeutigkeitsmeldung statt eines
                # generischen Fehlerkatalogs.
                if c.get("fresh_resend_grant"):
                    # G1-KONFLIKT-Nachzug: dieselbe Einmalvertrags-Semantik wie
                    # weiterhin-fehlend/HQ-Verstoss/nicht-akzeptiert -- zwei widerspruechliche
                    # Rohbloecke aus dem EINEN autorisierten Versand duerfen KEINEN
                    # automatischen zweiten Versand ausloesen. Konflikt bleibt kontrolliert
                    # offen (terminal HOLD via _hold_fresh_resend_grant_exhausted); KEIN
                    # Save wird still adoptiert/geharvestet.
                    _hold_fresh_resend_grant_exhausted(c["repair_key"], pk)
                    continue
                _reset_for_next_attempt(run_dir, c["repair_key"], errors=[e.message for e in char_conflicts])
                continue
            new_acceptance = save_correction_domain.evaluate(new_block, char_id)
            old_block = c["original_block"]
            if old_block is not None:
                error_paths = {e.path for e in c["acceptance"].structure.errors}
                # R7-01 Part B (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-R7
                # §02 B): die Teilmenge von `error_paths`, deren gemeldeter
                # Fehler ein struktureller Cap-Overflow ist (maxItems/
                # minItems) -- NUR fuer diese Pfade duerfen Blattnachfahren
                # (z.B. `.../shared_echoes/0/text`) als nicht-driftende
                # Strukturkorrektur gelten (s. `detect_unjustified_drift`).
                structural_cap_paths = frozenset(
                    e.path for e in c["acceptance"].structure.errors
                    if e.check in STRUCTURAL_CAP_OVERFLOW_CHECKS
                )
                drift = save_correction_domain.detect_unjustified_drift(
                    old_block, new_block, error_paths, structural_cap_paths=structural_cap_paths,
                )
                if drift:
                    mark_hold(run_dir, c["repair_key"], reason="unjustified_semantic_drift", original_block=old_block)
                    emit("save_correction_hold", {
                        "section_id": section_id, "table_id": table.table_id,
                        "persona_key": pk, "reason": "unjustified_semantic_drift",
                    })
                    continue  # alten (ungueltigen) Stand NICHT durch die gedriftete Antwort ersetzen
                # ZR3330-Save-Haertung ("overflow_2 -> missing_trace"): `detect_unjustified_drift`
                # sieht naturgemaess nur UNBESTELLTE Zusatzaenderungen, keine
                # stillschweigend UNTERLASSENEN Spuren -- diese zusaetzliche,
                # ENG auf denselben Cap-Overflow begrenzte Pruefung faengt
                # genau den stillen Verlust ab, den eine inkonsistente
                # Teilabdeckung (manche entfallene Hooks notiert, ein ANDERER
                # GENAUSO entfallener nicht) anzeigt. Veralteter Stand
                # berichtigt (ZR3330-Save-Haertung): es gibt KEINE Ausnahme fuer eine konsequente reine
                # Kuerzung ganz OHNE jede Notiz mehr -- JEDER entfallene Hook
                # ohne eindeutige Deckung zaehlt als stiller Verlust, auch
                # wenn das ALLE entfallenen Hooks gleichermassen betrifft (s.
                # Funktionsdocstring "zero/same_hook"). KEIN neuer
                # Zustand, KEINE zusaetzliche Schleife -- derselbe `mark_
                # hold`-Pfad wie beim Drift-Fund oben, nur mit eigener,
                # ehrlicher Kategorie.
                silent_trace_loss = save_correction_domain.detect_structural_cap_overflow_silent_trace_loss(
                    old_block, new_block, structural_cap_paths,
                )
                if silent_trace_loss:
                    mark_hold(
                        run_dir, c["repair_key"], reason="structural_cap_overflow_silent_trace_loss",
                        original_block=old_block,
                    )
                    emit("save_correction_hold", {
                        "section_id": section_id, "table_id": table.table_id,
                        "persona_key": pk, "reason": "structural_cap_overflow_silent_trace_loss",
                    })
                    continue  # alten (ungueltigen) Stand NICHT durch die lueckenhafte Antwort ersetzen
            # ZR3330 (00_AUFTRAG.md, Gastnachlieferung): dieselbe optionale
            # (duck-typed) `validate_lineage`-Pruefung wie `core.runtime.
            # SectionRuntime.finalize`/`core.store._validate_harvest` (s.
            # dort) -- EXAKT wie Fix B (`save_guard_rejection_detector`
            # oben): ein nachgeforderter, sonst schema-/bindungs-valider
            # Kandidat mit ausdruecklich FREMDEM `parent_save_id` wird NIE
            # bester Kandidat (`update_best_candidate`) oder uebernommener
            # Stand (`mark_adopted`) -- terminal `mark_hold`, KEIN Best-
            # Effort, KEINE automatische Folgeanforderung aus dieser Sperre
            # (der bereits verbrauchte Versuch bleibt gezaehlt, `begin_
            # attempt` lief bereits vor dem Versand).
            lineage_check = getattr(harvest_validator, "validate_lineage", None)
            if lineage_check is not None:
                own_current_block = store.load_current_save(run_dir, pk, persona_state_store, states_dir)
                own_state_reliable = True
                if own_current_block is None:
                    # ZR3330-Vorgaenger r2: None = Absenz ODER Lesefehler; nur
                    # hier disambiguieren. Bekannter, gerade unlesbarer Stand
                    # (`CurrentSaveUnavailableError`) ist kein Erstzustand --
                    # terminaler mark_hold wie beim fremden Vorgaenger, kein
                    # Best-Effort/keine Adoption; nach Wiederlesbarkeit regulaer.
                    try:
                        own_current_block = store.load_current_save_or_raise(run_dir, pk, persona_state_store, states_dir)
                    except store.CurrentSaveUnavailableError:
                        own_state_reliable = False
                if not lineage_check(new_block, own_current_block, own_state_reliable=own_state_reliable):
                    mark_hold(run_dir, c["repair_key"], reason="foreign_parent_save_id")
                    emit("save_correction_hold", {
                        "section_id": section_id, "table_id": table.table_id,
                        "persona_key": pk, "reason": "foreign_parent_save_id",
                    })
                    continue  # fremder Vorgaenger -- NIE Kandidat/Adoption fuer diesen Block
            # F2-NACHZUG (ZR-R9-PR3316-PREMERGE-NACHZUG-20261122, GROUP-
            # REVIEW.md F2): dieser nachgeforderte Block fehlte beim aktiven
            # PRE-SEND-Erstcheck noch komplett (Sache von `missing`, s.
            # `_candidate_hq_hold_reason`) -- erreicht ihn `require_hq`,
            # muss er GENAU DIESELBE HQ-Zulaessigkeit bestehen, BEVOR er in
            # `harvested` uebernommen wird. Schema-/Bindungsvalide, aber
            # Nicht-HQ: derselbe retry-faehige Weg wie ein nicht akzeptierter
            # Kandidat oben (`_reset_for_next_attempt`, verbleibendes Budget
            # erlaubt einen weiteren Versuch -- der Gast koennte beim
            # naechsten Versuch tatsaechlich am HQ gespeichert haben); KEIN
            # terminaler Hold, der eine spaetere gueltige HQ-Korrektur
            # ausschliessen wuerde.
            if require_hq:
                hq_violation = save_correction_domain.hq_mode_hold_reason(pk, new_block)
                if hq_violation is not None:
                    if c.get("fresh_resend_grant"):
                        # G1-Nachzug: derselbe Grant-Einmalvertrag wie beim
                        # "weiterhin fehlend"-Zweig oben -- ein Nicht-HQ-
                        # Block aus dem EINEN autorisierten Versand darf
                        # KEINEN automatischen zweiten Versand ausloesen.
                        _hold_fresh_resend_grant_exhausted(c["repair_key"], pk)
                        continue
                    _reset_for_next_attempt(run_dir, c["repair_key"], errors=[hq_violation])
                    emit("save_correction_hold", {
                        "section_id": section_id, "table_id": table.table_id,
                        "persona_key": pk, "reason": hq_violation,
                    })
                    continue  # Nicht-HQ-Block NICHT uebernehmen -- kein Plan/Publish fuer diesen Block.
            harvested[pk] = new_block
            # R4-STARTFRESH (Owner-Vertrag, best-effort Gruppenabschluss):
            # dieser Kandidat hat die Drift-/Konfliktpruefung oben
            # UNVERAENDERT bestanden -- unabhaengig davon, ob er GLEICH
            # akzeptiert wird oder einen weiteren Versuch braucht, wird er
            # hier als (bislang) maximal-konformer Kandidat gespeichert
            # (s. `update_best_candidate`/den erschoepften-Budget-Zweig
            # oben), damit ein spaeterer best-effort-Abschluss den
            # tatsaechlich am wenigsten strukturfehlerhaften Stand waehlt,
            # NICHT bloss den zuletzt empfangenen.
            update_best_candidate(
                run_dir, c["repair_key"], block=new_block, error_count=new_acceptance.structure.total_error_count,
            )
            if new_acceptance.accepted:
                mark_adopted(run_dir, c["repair_key"], adopted_block=new_block)
            elif c.get("fresh_resend_grant"):
                # G1-Nachzug: ein empfangener, aber NICHT akzeptierter Block
                # aus dem EINEN autorisierten Versand bleibt terminal HOLD --
                # derselbe Einmalvertrag wie oben, KEIN `_reset_for_next_
                # attempt` (das wuerde einen automatischen dritten Versand
                # ermoeglichen, solange Restbudget vorhanden ist).
                _hold_fresh_resend_grant_exhausted(c["repair_key"], pk)
            else:
                _reset_for_next_attempt(run_dir, c["repair_key"], errors=new_acceptance.feedback_items)

        # F2-NACHZUG (ZR-R9-PR3316-PREMERGE-NACHZUG-20261122, Stage 2.5
        # Critic-Fund): im GEMISCHTEN Fall (ein Mitglied via Zeile ~2563
        # `restored_from_adopted` zurueckgespielt, ein ANDERES Mitglied mit
        # frischem Kandidaten in `candidates`) ist `candidates` NICHT leer --
        # der einzige restored-HQ-Re-Check oben (`if not candidates:`) wird
        # dadurch uebersprungen, waehrend der Per-Kandidat-`require_hq`-Check
        # im Loop oben NUR den jeweils FRISCHEN Block prueft, nie das
        # zurueckgespielte `harvested[pk]`. Hier, VOR dem Marker-Clear,
        # erneut ALLE aktuell in `harvested` stehenden Bloecke pruefen --
        # byte-strukturgleich zu 2615-2625 (kein Clear vor dem HOLD: Marker +
        # F1-`expected_prev_ref_by_member`-Bindung bleiben erhalten, ein
        # spaeterer Resume HOLDet ueber den restored-Zweig oben idempotent
        # erneut).
        hq_violation = _hq_violation_hold_reason()
        if hq_violation is not None:
            emit("save_correction_hold", {
                "section_id": section_id, "table_id": table.table_id,
                "reason": hq_violation,
            })
            harvest_completion = store.CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[], reason=hq_violation,
            )
            break

        # Diese Runde ist jetzt vollstaendig verarbeitet (Antwort durabel
        # UND in harvested/Korrekturdatensaetze uebernommen) -- der Marker
        # wird GENAU HIER geloescht, VOR dem naechsten (bereits bestehenden,
        # idempotenten) `store.complete_section`-Aufruf. Ein Crash WAEHREND
        # `complete_section` selbst faellt in dessen eigene, von W49 nicht
        # beruehrte Idempotenz-Garantie (Plan wird nur bei vollem Erfolg
        # gepinnt) -- kein neuer Transaktionskern noetig.
        _clear_open_round_best_effort(run_dir, table.table_id, section_id)

        harvest_completion = store.complete_section(
            lobby, table, section_id, harvested, states_dir, today, harvest_validator, persona_state_store,
            prev_ref_override=prev_ref_override,
        )

    return harvested, harvest_completion
