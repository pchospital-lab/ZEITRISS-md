#!/usr/bin/env python3
"""
mmo_sim/domain/zeitriss/save_correction.py — ZEITRISS-Domänenwissen für die
request-gebundene SL-Korrekturschleife (R12-Savegate, W44/W48-Slice,
01_AUFTRAG_SAVEGATE.md §A/§B/§C/§E).

Reine Domänenschicht (SCOPE.json semantic_constraints.domain: "v7 schema
loading/errors/repair prompt semantics only"): baut die technische
Korrekturnachricht (Schema-/Validatorauszug + unveränderter Entwurf), wertet
einen Kandidatenblock gegen `save_validation` aus und erkennt unerwünschte
inhaltliche Drift (Identität/Name/Callsign/Level/Attribute/Inventar/Wallet/
Fortschritt dürfen bei reiner Schemareparatur NICHT still umgeschrieben
werden — 01_AUFTRAG_SAVEGATE.md §A). Die eigentliche request-/ledger-
gebundene Versandorchestrierung (Admission-Gate, `request_ledger`,
Zustands-/Zählerpersistenz) lebt in `core/save_correction.py` — diese Datei
schreibt NIE auf Platte und ruft NIE einen Transport auf (reine Funktionen,
kein I/O, kein Modellaufruf)."""
from __future__ import annotations

import json
import re
from collections import Counter

from ...core._json_values import json_values_equal
from . import save_validation as save_validation_lib

#: POLICY.json `save_correction.max_additional_sl_requests_per_persona_per_operation`.
MAX_ADDITIONAL_REQUESTS = 3

#: Dedizierte Operationsidentitäten (01_AUFTRAG_SAVEGATE.md §D: "Eine
#: dedizierte Korrekturrolle/-Operationsidentität verhindert Verwechslung
#: mit gm_turn/persona_decision") -- NIE "gm_turn"/"persona_decision"/
#: "creation_dialog" wiederverwenden.
ROLE_CREATION = "save_correction_creation"
ROLE_GROUP = "save_correction_group"

#: Felder, unter denen ein numerischer Betrag OHNE Wertänderung in ein
#: Objekt gewrappt werden darf (01_AUFTRAG_SAVEGATE.md §A Beispiel: "Wallet
#: Zahl 100 -> Objekt mit balance 100 erlaubt; 100 -> 1000 nicht").
_AMOUNT_WRAP_KEYS = frozenset({"balance", "amount", "credits", "value"})

#: F-WALLET-LOSS (ZR-N2-LIVEBUNDLE-FRESH-20261018-R1): jeder Blattpfad
#: unterhalb von `/economy/wallets/<char_id>` (der Betrag selbst ODER ein
#: Unterfeld wie `/balance`) gilt als bekannter, besonders geschuetzter
#: Geldbetrag (01_AUFTRAG_SAVEGATE.md §A: "Wallet ... duerfen bei reiner
#: Schemareparatur NICHT still umgeschrieben werden"). `[^/]+` bindet an
#: GENAU EINE Figur (kein Praefixtreffer auf eine andere char_id).
_WALLET_AMOUNT_PATH_RE = re.compile(r"^/economy/wallets/[^/]+(/.*)?$")


def _is_wallet_amount_path(path: str) -> bool:
    """F-WALLET-LOSS: True fuer jeden Pfad unter einem Figuren-Wallet.
    Wird NUR benutzt, um die generelle 'Pfad liegt in error_paths'-Ausnahme
    unten (`detect_unjustified_drift`) fuer Wallet-Pfade zu VERENGEN -- ein
    bekannter Geldbetrag, der ersatzlos verschwindet (kein wertgleicher
    Wrap/Rename nach `_is_allowed_amount_wrap`/`_is_allowed_required_key_
    rename`), bleibt Drift, AUCH wenn der Elternpfad schema-ungueltig war.
    Jede andere (nicht-monetaere) Strukturkorrektur an einem gemeldeten
    Fehlerpfad bleibt von dieser Verengung unberuehrt (01_AUFTRAG_SAVEGATE.
    md §A gilt wortgleich fuer Identitaet/Name/Callsign/Level/Attribute/
    Inventar/Fortschritt, aber diese Pruefung ist bewusst auf den hier
    konkret belegten Wallet-Fund begrenzt, kein Blanket-Umbau)."""
    return bool(_WALLET_AMOUNT_PATH_RE.match(path))


#: N2R5-DRIFTFIX (ZR-N2R-ANSCHLUSS-20261019-R4): bei einem Erschaffungs-
#: entwurf, der SELBST noch nie ein kanonischer Vorzustand war (die
#: Vergleichsbasis ist der eigene, zuletzt abgelehnte SL-Entwurf DIESES
#: Dialogs, nicht ein bestehender Spielerstand -- s. `detect_unjustified_
#: drift`-Parameter `restrict_to_core_identity`), bleiben NUR Pfade dieser
#: festen, engen Kategorie Drift: char_id/name/callsign/level/Attribute/
#: Inventar/Fortschritt (wortgleich die vom Review benannte Liste). Ein
#: Wallet-Betrag ist davon unabhaengig bereits ueber `_is_wallet_amount_path`
#: UNCONDITIONAL geschuetzt (nicht Teil dieser Liste, aber gleichwertig
#: wirksam -- s. `_is_core_identity_path`). JEDER andere Blattpfad
#: (Hintergrundtext, Herkunftsflavor, Talentbeschreibung, ...) gilt bei
#: einem solchen Entwurf NICHT als Drift -- die GM-Neuformulierung von
#: Flavor zwischen zwei Erschaffungsentwuerfen ist erwuenschtes Verhalten.
_CORE_IDENTITY_PATH_RE = re.compile(
    r"^/characters/[^/]+/(id|name|callsign|lvl|xp|lp|lp_max"
    r"|attr(/.*)?|equipment(/.*)?|carry(/.*)?|implants(/.*)?)$"
)


def _is_core_identity_path(path: str) -> bool:
    """N2R5-DRIFTFIX: True fuer jeden Blattpfad aus der festen Kategorie
    Identitaet/Kerninhalt (s. `_CORE_IDENTITY_PATH_RE`-Docstring) ODER einen
    Wallet-Betragspfad (`_is_wallet_amount_path`, bereits unconditional
    geschuetzt). Wird NUR von `detect_unjustified_drift` mit
    `restrict_to_core_identity=True` benutzt -- der Standardpfad (Gruppen-
    korrektur, bestehende Saves) bleibt unveraendert Blatt-fuer-Blatt."""
    return bool(_CORE_IDENTITY_PATH_RE.match(path)) or _is_wallet_amount_path(path)


def evaluate(
    block: dict | None, expected_chrononaut_id: str, *, for_import: bool = False,
) -> save_validation_lib.AcceptanceResult:
    """Dünner Zugriff auf den vollen `save_validation`-Annahmepunkt (BEIDE
    v7-Schemas + Bindung) -- im Gegensatz zu `policy.ZeitrissHarvestValidator.
    validate_block` (liefert nur `bool`) braucht die Korrekturschleife den
    VOLLEN `AcceptanceResult` (Fehlerpfade für die Korrekturnachricht, s.
    `build_correction_message`).

    Korrekturen und neue Exporte prüfen auch aktive NPC-Verweise.
    Nur die Importvorschau eines Altstands mit Restüberlauf nutzt die Ladeprüfung."""
    return save_validation_lib.validate_save_block(
        block, expected_chrononaut_id, check_export_gate=not for_import,
    )


#: G02/SC06 (W54-Fix): Re-Export des bereits vorhandenen Detectors, damit
#: `core/save_correction.py` ihn verdrahten kann, OHNE einen zusaetzlichen
#: Cross-Domain-Import (`save_validation`) in der Core-Schicht zu brauchen
#: (SCOPE.json semantic_constraints.core: ZEITRISS-Wissen bleibt in dieser
#: Datei gebuendelt). Dieselbe Funktion, die bereits oben (`evaluate`) UND
#: in `extract_checked_single` unten genutzt wird -- kein Zweitdetector.
find_duplicate_save_ids = save_validation_lib.find_duplicate_save_ids


def extract_checked_single(text: str, expected_chrononaut_id: str) -> tuple[dict | None, list]:
    """Dünner Zugriff auf `save_validation.extract_checked_single` (s.
    dort) -- strikter, mehrdeutigkeitssicherer Extraktionspfad fuer GENAU
    EINE erwartete Figur, fuer `core/save_correction.py`s Erstantwort-/
    Korrekturantwort-Annahmepunkte (G02/SC06)."""
    return save_validation_lib.extract_checked_single(text, expected_chrononaut_id)


def forced_conflict_acceptance(conflicts: list) -> save_validation_lib.AcceptanceResult:
    """G02/SC06 (W54-Fix): baut ein bewusst ABGELEHNTES `AcceptanceResult`
    AUS bereits erkannten Mehrdeutigkeitskonflikten
    (`find_duplicate_save_ids`/`extract_checked_single`) -- fuer den Fall,
    dass der Aufrufer VOR dem eigentlichen Annahmepunkt bereits weiss, dass
    KEINER der beteiligten rohen Kandidatenbloecke uebernommen werden darf
    (mehrere Rohbloecke derselben char_id/save_id mit ABWEICHENDEM Inhalt
    in derselben Antwort). `feedback_items` tragen dadurch die vorhandene,
    bereits SC17-sichere Konflikttextzeile (`BindingError.message`) an die
    SL weiter -- keine neue Fehlerklasse, keine Schemaaufweichung."""
    structure = save_validation_lib.StructureReport(valid=False, errors=[], total_error_count=0, truncated=False)
    return save_validation_lib.AcceptanceResult(accepted=False, structure=structure, binding_errors=list(conflicts))


#: G03/SC15/SC17 (W54-Fix): NUR diese festen, oeffentlichen Kategorien
#: duerfen eine Spieleranzeige/einen `print_fn`-/Terminal-Statusaufruf
#: erreichen -- NIE der rohe Text hinter einem Praefix (kann `str(exc)`
#: einer Fremdantwort/Transportausnahme sein, z.B. `core.save_correction.
#: send_correction_turn`s `transport_error:{exc}`). Der volle Rohgrund
#: bleibt NUR im geschuetzten Korrekturdatensatz (`core.save_correction.
#: mark_hold`s `last_reason`-Feld, `save_corrections/<repair_key>.json`)
#: erhalten -- fuer Diagnose, NICHT fuer die Spieleranzeige. Jede Kategorie
#: unten beschreibt einen tatsaechlich VERSUCHTEN oder kontrolliert
#: blockierten Vorgang -- ein ehrlicher Fehlversuch bleibt dadurch als
#: 'versucht/unklar/HOLD' erkennbar, NIE faelschlich als 'kein
#: Modellaufruf'.
_REASON_PREFIX_CATEGORY = (
    ("transport_error:", "transport_error_after_attempt"),
    ("unclear_sent_in_flight:", "unclear_prior_attempt_in_flight"),
    ("admission_blocked:", "budget_or_admission_hold"),
    ("altformat_unresolved_", "unresolved_prior_result_hold"),
)
_SAFE_REASONS = frozenset({
    "attempt_budget_exhausted", "unjustified_semantic_drift", "blocked",
    "adopted_without_durable_block", "adopted_durable_block_failed_revalidation",
    # ZR3330-Save-Haertung: eigene, saubere Kategorie fuer
    # `detect_structural_cap_overflow_silent_trace_loss`-Funde -- kein
    # Fremdtext, bewusst von "unjustified_semantic_drift" unterschieden
    # (andere Ursache: Unterlassung statt unbestellter Zusatzaenderung).
    "structural_cap_overflow_silent_trace_loss",
})


def public_hold_reason(reason: str | None) -> str:
    """G03/SC15/SC17: liefert GENAU EINE klassifizierte, oeffentliche
    Kategorie fuer die Spieleranzeige -- NIE den rohen `reason`-Text selbst
    (s. Modulkonstante oben). Ein bereits bekannter, sicherer Grund
    (`_SAFE_REASONS`, enthaelt schon keine Fremddaten) wird unveraendert
    durchgereicht; ein bekanntes Praefix wird auf seine feste Kategorie
    abgebildet; alles andere (unbekannt/fehlend) wird NIE roh
    durchgelassen, sondern bekommt den neutralen Sammelbegriff
    'unclear_hold' bzw. 'unclear' (kein `reason` vorhanden)."""
    if not reason:
        return "unclear"
    if reason in _SAFE_REASONS:
        return reason
    for prefix, category in _REASON_PREFIX_CATEGORY:
        if reason.startswith(prefix):
            return category
    return "unclear_hold"


def creation_repair_key(participant_id: str, expected_chrononaut_id: str) -> str:
    """Stabiler, NEUSTART-fester Korrekturschlüssel für den menschlichen/
    Persona-Erschaffungsdialog -- bewusst NUR aus Identität+Operation
    abgeleitet, NIE aus einem Inhalts-/Kandidatenhash (01_AUFTRAG_SAVEGATE.md
    §C: "Zähler wird nicht aus neuem Kandidatenhash auf 0 gesetzt")."""
    return f"creation::{participant_id}::{expected_chrononaut_id}"


def group_repair_key(table_id: str, section_id: str, char_id: str) -> str:
    """Wie `creation_repair_key`, für den Gruppenabschluss -- EIN Schlüssel
    je (Tisch, Abschnitt, Figur), unabhängig vom jeweils zuletzt versuchten
    Kandidatenblock."""
    return f"group::{table_id}::{section_id}::{char_id}"


def hq_mode_hold_reason(persona_key: str, block: dict | None) -> str | None:
    """F2-NACHZUG (ZR-R9-PR3316-PREMERGE-NACHZUG-20261122, GROUP-REVIEW.md
    F2): dieselbe HQ-Zulässigkeitsprüfung, die `core/runtime.py:
    SectionRuntime.run_full_section._candidate_hq_hold_reason` bereits für
    den aktiven PRE-SEND-Übernahmepfad anwendet (`continuity.last_seen.mode
    == "hq"`, kanonischer HQ-Marker in beiden v7-Schemas) -- hier additiv
    als reine, aufruferunabhängige Domänenfunktion, damit `core/save_
    correction.py:pursue_group_save_correction` denselben Maßstab auch für
    später nachgeforderte/wiederhergestellte/übernommene Blöcke anwenden
    kann, OHNE die bestehende, bereits getestete `_candidate_hq_hold_
    reason`-Logik anzufassen.

    Liefert `None` (= HQ-zulässig), wenn `block` eine gültige
    `continuity.last_seen.mode == "hq"`-Struktur trägt; sonst einen
    mitglied-benannten HOLD-Grund. Ein fehlender Block (`None`) ist NICHT
    Sache dieser Funktion (das meldet `complete_section` unverändert als
    `missing`) -- liefert dafür `None` (kein HOLD), der Aufrufer prüft
    Abwesenheit selbst."""
    if block is None:
        return None
    continuity = block.get("continuity")
    last_seen = continuity.get("last_seen") if isinstance(continuity, dict) else None
    if not isinstance(last_seen, dict):
        return (
            f"Mitglied {persona_key!r}: uebernommener Stand hat keine gueltige "
            "continuity.last_seen-Struktur (fehlt, null oder falscher Typ) -- "
            "kein nachweisbarer HQ-Stand, Speicherabschluss haelt, bis am HQ "
            "gespeichert wird."
        )
    mode = last_seen.get("mode")
    if mode != "hq":
        return (
            f"Mitglied {persona_key!r}: vollstaendig gueltiger Stand liegt vor, ist aber kein "
            f"HQ-Stand (continuity.last_seen.mode={mode!r}) -- Speicherabschluss haelt, "
            "bis am HQ gespeichert wird."
        )
    return None


def _flatten(obj: object, prefix: str = "") -> list[tuple[str, object]]:
    """Zerlegt ein JSON-Objekt in (Pfad, Blattwert)-Paare, Pfadformat
    identisch zu `save_validation.SchemaError.path` ('/a/b/0'). Ein LEERES
    Objekt/Array erzeugt bewusst KEINEN eigenen Blattpfad (unveraendert --
    ein globales Umstellen hierauf traf frueher ÜBERALL im Dokument
    unveraendert gebliebene leere Container, z.B. `economy:{}` in einem
    komplett neu generierten, inhaltlich unverwandten Korrekturversuch, als
    falsch-positive Drift). Die S3-Pruefung gegen ÜBERSEHENE leere
    Zusatzfelder lebt deshalb gezielt in `_sibling_keys_match` (raue
    Original-Objektschluessel am betroffenen Elternknoten, NICHT global)."""
    out: list[tuple[str, object]] = []
    if isinstance(obj, dict):
        for key in obj:
            out.extend(_flatten(obj[key], f"{prefix}/{key}"))
    elif isinstance(obj, list):
        for idx, value in enumerate(obj):
            out.extend(_flatten(value, f"{prefix}/{idx}"))
    else:
        out.append((prefix or "/", obj))
    return out


def _leaves(obj: object) -> dict[str, object]:
    return dict(_flatten(obj))


def _node_at(obj: object, path: str) -> object | None:
    """Navigiert `path` (Format wie `_flatten`, z.B. '/a/b/0') im
    ROHEN (nicht geflatteten) `obj` und liefert den dort stehenden
    (Teil-)Knoten -- `None`, wenn der Pfad darin nicht existiert/navigierbar
    ist. S3-Hilfsfunktion: macht auch leere Geschwisterobjekte/-arrays
    sichtbar, die `_flatten` bewusst NICHT als eigenen Blattpfad fuehrt."""
    if path in ("", "/"):
        return obj
    node = obj
    for part in path.strip("/").split("/"):
        if isinstance(node, dict):
            if part not in node:
                return None
            node = node[part]
        elif isinstance(node, list):
            try:
                idx = int(part)
            except ValueError:
                return None
            if not (0 <= idx < len(node)):
                return None
            node = node[idx]
        else:
            return None
    return node


def _sibling_keys_match(
    original: object, corrected: object, parent: str, removed_key: str, added_key: str,
) -> bool:
    """S3-Fix (ZR-N2-STABILISIERUNG-WEITERLAUF-2026-10-17-R1): verifiziert
    am ROHEN Elternobjekt (nicht an den geflatteten Blattpfaden), dass sich
    an `parent` AUSSER dem einen Rename (`removed_key` weg, `added_key` neu)
    KEIN weiterer Schluessel geaendert hat -- INSBESONDERE kein zusaetzlicher
    leeres Objekt/Array-Zusatzfeld, das `_flatten` unsichtbar liesse (01_
    AUFTRAG.md §S3: "Leere Zusatzobjekte/-listen duerfen den Driftvertrag
    nicht passieren"). Erwartete neue Schluesselmenge = (alte Schluessel ohne
    `removed_key`) + `added_key`; jede Abweichung (fehlender Geschwister-
    schluessel, z.B. durch einen KONKURRIERENDEN zweiten Alias-Rename auf
    denselben `added_key` verbraucht, ODER ein unbegruendeter zusaetzlicher
    Schluessel jeder Art) scheitert hier."""
    old_parent = _node_at(original, parent)
    new_parent = _node_at(corrected, parent)
    if not isinstance(old_parent, dict) or not isinstance(new_parent, dict):
        return False
    expected = (set(old_parent.keys()) - {removed_key}) | {added_key}
    return set(new_parent.keys()) == expected


def _is_allowed_amount_wrap(
    old_path: str, old_value: object, new_leaves: dict[str, object], consumed_new: set[str],
    original: object, corrected: object,
) -> bool:
    """Erlaubt GENAU den wertgleichen Zahl->Objekt-Wrap an EINEM einzigen
    neuen Unterpfad (z.B. '/economy/wallets/X' (100) -> '/economy/wallets/X/
    balance' (100)) -- jede Wertänderung (100 -> 1000) oder jeder zusätzliche
    Unterschlüssel (S3: AUCH ein leeres Objekt/Array, s. `_sibling_keys_
    match`) bleibt eine abzulehnende Drift."""
    if not isinstance(old_value, (int, float)) or isinstance(old_value, bool):
        return False
    prefix = old_path + "/"
    candidates = [p for p in new_leaves if p.startswith(prefix)]
    if len(candidates) != 1:
        return False
    candidate = candidates[0]
    key = candidate[len(prefix):]
    if "/" in key or key not in _AMOUNT_WRAP_KEYS:
        return False
    new_value = new_leaves[candidate]
    if isinstance(new_value, bool) or new_value != old_value:
        return False
    new_parent = _node_at(corrected, old_path)
    if not isinstance(new_parent, dict) or set(new_parent.keys()) != {key}:
        return False
    consumed_new.add(candidate)
    return True


def _is_allowed_required_key_rename(
    old_path: str, old_value: object, old_leaves: dict[str, object],
    new_leaves: dict[str, object], consumed_new: set[str], error_paths: set[str],
    original: object, corrected: object,
) -> bool:
    """F1/F2 (01_AUFTRAG.md §A "amount:100 -> balance:100"): erlaubt GENAU
    den engen wertgleichen GESCHWISTER-Key-Rename innerhalb EINES
    Elternobjekts, das laut `error_paths` (required/additionalProperties)
    schema-ungueltig war -- der alte Blattschluessel verschwindet, ein NEUER
    schema-naher Blattschluessel (`_AMOUNT_WRAP_KEYS`) erscheint am selben
    Elternpfad mit byte-identischem Wert. Anders als `_is_allowed_amount_wrap`
    (Zahl wird zu geschachteltem Objekt, alter Pfad bleibt Praefix des neuen)
    behandelt dies den Fall, dass beide Blattpfade GESCHWISTER desselben
    Elternknotens sind (alter Schluessel weg, neuer Schluessel da).

    KEIN Blanket "schema-gueltig -> annehmen": beide Schluesselnamen (alt
    UND neu) muessen aus der festen, engen `_AMOUNT_WRAP_KEYS`-Menge stammen
    (verhindert Namens-/Fortschritts-/Alias-Umbenennungen), der Elternpfad
    muss ein TATSAECHLICH gemeldeter Fehlerpfad sein, der Wert muss
    byte-identisch bleiben (boolesche Scheinzahlen ausgeschlossen), und es
    darf GENAU EIN neuer, noch nicht vorhandener Geschwisterschluessel
    auftauchen (ein zusaetzlicher unbegruendeter Zusatzschluessel neben dem
    Rename laesst `len(candidates) != 1` scheitern -- bleibt Drift).

    S3-Fix (ZR-N2-STABILISIERUNG-WEITERLAUF-2026-10-17-R1), ZWEI Luecken:
    (a) eine bereits VERBRAUCHTE neue Blattbindung (`consumed_new`) darf
    NICHT nochmal als Kandidat fuer einen ANDEREN alten Geschwister-
    schluessel gelten -- sonst mappen zwei alte Aliasse (z.B. `amount:100`
    UND `credits:100`) unabhaengig voneinander beide "eindeutig" auf
    DENSELBEN neuen `balance:100`-Schluessel (jeweils `len(candidates)==1`
    fuer sich betrachtet) und werden faelschlich BEIDE als wertgleicher
    1:1-Rename durchgelassen, obwohl die Zuordnung alt->neu nicht mehr
    eindeutig ist; (b) `candidates` beruht auf den GEFLATTETEN Blattpfaden
    -- ein zusaetzliches LEERES Geschwisterobjekt/-array (`{}`/`[]`) hat
    dort gar keinen eigenen Blattpfad und bleibt so unsichtbar. Die
    zusaetzliche rohe `_sibling_keys_match`-Pruefung unten schliesst BEIDE
    Luecken strukturell (exakter Rohschluessel-Mengenvergleich am
    tatsaechlichen Elternobjekt, nicht nur an den geflatteten Blaettern)."""
    if not isinstance(old_value, (int, float)) or isinstance(old_value, bool):
        return False
    sep = old_path.rfind("/")
    if sep <= 0:
        return False
    parent = old_path[:sep]
    old_key = old_path[sep + 1:]
    if old_key not in _AMOUNT_WRAP_KEYS:
        return False
    if parent not in error_paths:
        return False
    prefix = parent + "/"
    candidates = [
        p for p in new_leaves
        if p.startswith(prefix) and "/" not in p[len(prefix):]
        and p not in old_leaves and p not in consumed_new
    ]
    if len(candidates) != 1:
        return False
    candidate = candidates[0]
    new_key = candidate[len(prefix):]
    if new_key not in _AMOUNT_WRAP_KEYS:
        return False
    new_value = new_leaves[candidate]
    if isinstance(new_value, bool) or new_value != old_value:
        return False
    if not _sibling_keys_match(original, corrected, parent, old_key, new_key):
        return False
    consumed_new.add(candidate)
    return True


def _wallet_amount_values_equal(old_value: object, new_value: object) -> bool:
    """N2L-A-R (F-WALLET-LOSS-RESIDUAL-SAME-LEAF-SUBSTITUTION): True fuer
    einen wertgleichen Typ-/Formwechsel am SELBEN Wallet-Blattpfad (z.B.
    `"500"` (String) -> `500` (Zahl), identischer Betrag) -- NICHT fuer
    einen echten, zahlenmaessig ANDEREN Betrag (`500` -> `300`, `"500"` ->
    `300`, `500` -> `500.01`; der Critic-Fund spricht ausdruecklich von
    'ANY DIFFERENT NUMERIC value', s. N2L-C-VERDICT.json). Beide Seiten
    werden dazu auf eine Zahl normalisiert (`bool` zaehlt bewusst NICHT als
    Zahl, ein Geldbetrag ist nie ein Wahrheitswert). Laesst sich eine der
    beiden Seiten UEBERHAUPT NICHT auf eine Zahl normalisieren (kein
    numerischer Betragsersatz im engeren Sinn des Critic-Funds), bleibt die
    bisherige allgemeine `error_paths`-Ausnahme unveraendert anwendbar --
    ein solcher Ersatzwert ist ohnehin niemals `type: number`-schema-gueltig
    und kann dadurch nie stillschweigend adoptiert werden (das Annahme-Gate
    in `core/save_correction.py` laeuft NACH dieser Pruefung); NUR ein
    tatsaechlich zahlenmaessig abweichender Betrag gilt hier als NICHT
    wertgleich (= Drift)."""
    def _to_number(value: object) -> int | float | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, str):
            try:
                return float(value)
            except ValueError:
                return None
        return None

    old_num = _to_number(old_value)
    new_num = _to_number(new_value)
    if old_num is None or new_num is None:
        return True
    return old_num == new_num


def _is_structural_cap_descendant(path: str, structural_cap_paths: frozenset[str]) -> bool:
    """R7-01 Part B (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-R7 §02 B):
    `True`, wenn `path` GENAU einer der gemeldeten `maxItems`/`minItems`-
    Elternpfade ist ODER ein ECHTER Blattnachfahre davon (`.../0/text` unter
    `.../shared_echoes`). Absichtlich ENG: nur Nachfahren eines Pfads, der
    TATSAECHLICH einen Cap-Overflow-Fehler trug (s. `structural_cap_paths`,
    vom Aufrufer bereits auf `SchemaError.check in STRUCTURAL_CAP_OVERFLOW_
    CHECKS` gefiltert) -- NICHT "Elternkette fuer JEDEN Schemafehler"."""
    for cap_path in structural_cap_paths:
        if path == cap_path or path.startswith(cap_path + "/"):
            return True
    return False


#: ZR3330-Save-Haertung: relevante
#: Spuren muessen bereits im Entwurf kompakt erhalten bleiben. Neue, EINZELN adressierte
#: `logs.notes[]`-Zeile. Bewusst NUR dieser Listenplatz -- kein Blanket fuer
#: einen beliebigen anderen Pfad.
_NOTES_LIST_PATH_RE = re.compile(r"^/logs/notes/\d+$")


def _active_npc_ids(block: object) -> list:
    """Liest `continuity.active_npc_ids` robust aus einem rohen Block --
    liefert `[]` bei jeder unerwarteten Form (kein neuer Pflichtfeldzwang,
    reine Lesehilfe fuer die beiden folgenden Funktionen)."""
    if not isinstance(block, dict):
        return []
    continuity = block.get("continuity")
    if not isinstance(continuity, dict):
        return []
    active = continuity.get("active_npc_ids")
    return active if isinstance(active, list) else []


def _hashable_str_id(row: object) -> str | None:
    """ZR3330-Save-Haertung: vermeidet einen unbehandelten TypeError in
    der Driftpruefung -- robuste `id`-Lese fuer die Mengen-/Dict-Bildung
    unten. Liefert die `id` nur, wenn sie ein nichtleerer String (und damit
    hashbar) ist -- ein nicht-hashbarer (`[]`/`{}`) oder leerer/fehlender
    Wert ergibt `None` und wird vom Aufrufer uebersprungen. Ein solcher
    Korrektur-Kandidat wird ohnehin bereits von `_npc_roster_duplicate_id_
    errors`/`_npc_roster_orphan_active_id_errors` (save_validation) als
    `npc_roster_invalid_id`-BindingError zum regulaeren HOLD gefuehrt; die
    Driftpruefung (die VOR dem accepted-Check laeuft) darf daran nicht
    vorher mit einem unbehandelten `TypeError: unhashable type` abstuerzen."""
    if not isinstance(row, dict):
        return None
    row_id = row.get("id")
    return row_id if isinstance(row_id, str) and row_id else None


def _removed_actively_bound_npc_roster_ids(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
) -> list[str]:
    """ZR3330-Save-Haertung: eine
    reine Formatkorrektur darf aktive Bindungen weder streichen noch
    umbenennen noch unbemerkt ersetzen -- liefert die `npc_roster`-`id`-
    Werte, die im `original` (Stand VOR der Korrektur) in `continuity.
    active_npc_ids` aktiv gebunden waren UND nach der Korrektur unter
    DEMSELBEN gemeldeten `.../npc_roster`-Cap-Pfad nicht mehr auftauchen.
    Vergleich per `id` (NICHT per Index/Pfad) -- kuerzt die SL z.B. den
    KOPF statt des Schwanzes der Liste, verschiebt sich der Index jeder
    nachfolgenden Zeile; ein rein pfadbasierter Blattvergleich wuerde die
    verschobene `id` an derselben Pfadposition als blossen Wertwechsel
    lesen (vom Cap-Nachfahren-Vertrag exemptiert) und den tatsaechlichen
    Entfall der aktiv gebundenen Figur uebersehen. Derselbe id-basierte
    Entfallbegriff wie `_removed_npc_roster_hooks`, hier auf die
    tatsaechlich aktiv gebundene Teilmenge eingegrenzt."""
    active = {rid for rid in _active_npc_ids(original) if isinstance(rid, str) and rid}
    if not active:
        return []
    removed_ids: list[str] = []
    for cap_path in structural_cap_paths:
        if not cap_path.endswith("/npc_roster"):
            continue
        old_list = _node_at(original, cap_path)
        new_list = _node_at(corrected, cap_path)
        if not isinstance(old_list, list) or not isinstance(new_list, list):
            continue
        new_ids = {rid for row in new_list if (rid := _hashable_str_id(row)) is not None}
        for row in old_list:
            row_id = _hashable_str_id(row)
            if row_id is None:
                continue
            if row_id in active and row_id not in new_ids and row_id not in removed_ids:
                removed_ids.append(row_id)
    return removed_ids


def _invented_npc_roster_ids(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
) -> list[str]:
    """ZR3330-Save-Haertung: bei einer reinen Kuerzung muss jede Zielzeile genau einer unveraenderten
    Quellzeile entsprechen ... Keine neue Zeile, keine stillen Austausche --
    die bestehenden Mutations-/Entfall-Pruefungen sehen nur Zeilen, deren
    `id` in BEIDEN Baeumen vorkommt -- eine komplett NEU ERFUNDENE Zeile
    unter einer im `original` NIE vorhandenen `id` (z.B. eine eingeschobene
    Ersatzfigur an der Stelle einer gekuerzten) faellt durch dieses Raster:
    sie ist weder "retained" (keine alte Zeile unter derselben id) noch
    "removed" -- der generische Cap-Nachfahren-Freifahrtschein deckt sie
    bisher stillschweigend ab. Liefert die `id`-Werte aller `npc_roster`-
    Zeilen, die im `corrected` unter einem gemeldeten `.../npc_roster`-Cap-
    Pfad eine `id` tragen, die im `original` unter DEMSELBEN Pfad gar nicht
    vorkam -- IMMER Drift, unabhaengig vom Cap-Nachfahren-Freifahrtschein."""
    invented: list[str] = []
    for cap_path in structural_cap_paths:
        if not cap_path.endswith("/npc_roster"):
            continue
        old_list = _node_at(original, cap_path)
        new_list = _node_at(corrected, cap_path)
        if not isinstance(old_list, list) or not isinstance(new_list, list):
            continue
        old_ids = {rid for row in old_list if (rid := _hashable_str_id(row)) is not None}
        for row in new_list:
            row_id = _hashable_str_id(row)
            if row_id is not None and row_id not in old_ids and row_id not in invented:
                invented.append(row_id)
    return invented


def _unmatched_idless_rows(rows: list, other: list) -> list[dict]:
    """Vergleicht Zeilen ohne ID typgerecht und verbraucht jeden Treffer einmal."""
    available = [r for r in other if isinstance(r, dict) and _hashable_str_id(r) is None]
    unmatched = []
    for row in rows:
        if not isinstance(row, dict) or _hashable_str_id(row) is not None:
            continue
        for i, candidate in enumerate(available):
            if json_values_equal(row, candidate):
                available.pop(i)
                break
        else:
            unmatched.append(row)
    return unmatched


def _invented_npc_roster_idless_row_count(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
) -> int:
    """Neue oder inhaltlich veränderte Zeilen ohne ID sind keine Kürzung."""
    unmatched = 0
    for cap_path in structural_cap_paths:
        if not cap_path.endswith("/npc_roster"):
            continue
        old_list = _node_at(original, cap_path)
        new_list = _node_at(corrected, cap_path)
        if isinstance(old_list, list) and isinstance(new_list, list):
            unmatched += len(_unmatched_idless_rows(new_list, old_list))
    return unmatched


def _retained_npc_roster_hooks(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
) -> set[str]:
    """ZR3330-Save-Haertung (`retained_and_removed_share_hook`): `hook`-Texte aller `npc_roster`-Zeilen, die unter einem
    gemeldeten `.../npc_roster`-Cap-Pfad im `original` UND im `corrected`
    GLEICHERMASSEN vorhanden bleiben (id-bearing: `id` existiert in beiden;
    idless: identischer Volltreffer bleibt im `corrected` erhalten) --
    diese Hooks tragen KEINE verschwundene Spur und duerfen eine `logs.
    notes[]`-Notiz mit demselben blossen Hook-Text NICHT als Deckung fuer
    einen ANDEREN, tatsaechlich entfallenen Eintrag mit gleichlautendem
    Hook beanspruchen -- eine ungebundene Altspur zaehlt
    trotz gleichlautendem Hook einer erhaltenen Figur [nicht]. Nur eine
    tatsaechlich eindeutige Altspur anrechnen. Siehe `detect_structural_
    cap_overflow_silent_trace_loss`s `ambiguous_hooks`."""
    hooks: set[str] = set()
    for cap_path in structural_cap_paths:
        if not cap_path.endswith("/npc_roster"):
            continue
        old_list = _node_at(original, cap_path)
        new_list = _node_at(corrected, cap_path)
        if not isinstance(old_list, list) or not isinstance(new_list, list):
            continue
        new_ids = {rid for row in new_list if (rid := _hashable_str_id(row)) is not None}
        for row in old_list:
            if not isinstance(row, dict):
                continue
            hook = row.get("hook")
            if not (isinstance(hook, str) and hook):
                continue
            row_id = _hashable_str_id(row)
            if row_id is not None:
                if row_id in new_ids:
                    hooks.add(hook)
            elif any(json_values_equal(row, candidate) for candidate in new_list):
                hooks.add(hook)
    return hooks


def _retained_npc_roster_canonical_notes(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
) -> Counter:
    """ZR3330-Save-Haertung (`retained_canonical_equals_removed_bare`): kanonische `<id> <hook>`-
    Formen aller id-tragenden `npc_roster`-Zeilen, die unter einem
    gemeldeten `.../npc_roster`-Cap-Pfad im `original` UND im `corrected`
    mit UNVERAENDERTEM `hook` erhalten bleiben. Eine Altnotiz, die exakt
    dieser kanonischen Form einer ERHALTENEN Figur entspricht, ist bereits
    durch diese Figur selbst gedeckt (ihr eigener Beleg) -- sie darf NICHT
    zusaetzlich als blosser Hook-Text-Beleg fuer eine ANDERE, tatsaechlich
    entfallene Zeile mit zufaellig gleichlautendem Hook herhalten (z.B.
    Retained N5 mit hook='Tor', Altnotiz 'N5 Tor' ist N5s EIGENE kanonische
    Form; das entfallene N6 mit blossem Hook 'N5 Tor' hat dafuer KEINEN
    eigenen Beleg). Kanonische Zuordnungen einschliesslich
    erhaltener Figuren VOR der Restzuordnung beruecksichtigen. Diese
    Reservierung lauft deshalb als eigene PASS 0 VOR der Rest-Zuordnung
    (PASS 1/2) in `detect_structural_cap_overflow_silent_trace_loss`."""
    canonical: Counter = Counter()
    for cap_path in structural_cap_paths:
        if not cap_path.endswith("/npc_roster"):
            continue
        old_list = _node_at(original, cap_path)
        new_list = _node_at(corrected, cap_path)
        if not isinstance(old_list, list) or not isinstance(new_list, list):
            continue
        new_rows_by_id = {rid: row for row in new_list if (rid := _hashable_str_id(row)) is not None}
        for row in old_list:
            if not isinstance(row, dict):
                continue
            row_id = _hashable_str_id(row)
            if row_id is None:
                continue
            retained_row = new_rows_by_id.get(row_id)
            if retained_row is None:
                continue
            hook = row.get("hook")
            if not (isinstance(hook, str) and hook) or retained_row.get("hook") != hook:
                continue
            canonical[f"{row_id} {hook}"] += 1
    return canonical


def _original_npc_roster_canonical_texts(
    original: object, structural_cap_paths: frozenset[str],
) -> set[str]:
    """ZR3330-Save-Haertung (`switch`/`switch_no_hook`): kanonische `<id> <hook>`-Formen ALLER
    id-tragenden `npc_roster`-Zeilen im `original` unter einem gemeldeten
    `.../npc_roster`-Cap-Pfad -- UNABHAENGIG davon, ob die jeweilige Zeile
    im aktuell geprueften `corrected` erhalten bleibt oder entfaellt (anders
    als `_retained_npc_roster_canonical_notes`, die NUR tatsaechlich
    erhaltene Zeilen betrachtet). Jede dieser kanonischen Zeichenketten
    bleibt die Identitaetsmarke GENAU EINER Figur (eindeutige `id`) -- auch
    wenn ein spaeterer Korrekturversuch eine ANDERE Zeile streicht, bleibt
    ein uebrig gebliebener Doppeltext dieser Marke KEIN freier, unbeteiligter
    Beleg fuer irgendeine andere Zeile (die Pruefung des
    gerade verworfenen Doppelbelegs bei geaendertem Kuerzungsvorschlag ohne
    neuen Spielzug erhalten). Rein lesend, keine Verbrauchslogik."""
    texts: set[str] = set()
    for cap_path in structural_cap_paths:
        if not cap_path.endswith("/npc_roster"):
            continue
        old_list = _node_at(original, cap_path)
        if not isinstance(old_list, list):
            continue
        for row in old_list:
            if not isinstance(row, dict):
                continue
            row_id = _hashable_str_id(row)
            if row_id is None:
                continue
            hook = row.get("hook")
            if isinstance(hook, str) and hook:
                texts.add(f"{row_id} {hook}")
    return texts


def _string_notes(block: object) -> list[str]:
    """ZR3330-Save-Haertung: robuste Lesehilfe fuer
    `logs.notes[]` als flache Liste von Strings (nicht-String-Eintraege
    werden uebersprungen, keine neue Formvorgabe) -- gemeinsam genutzt von
    `detect_structural_cap_overflow_silent_trace_loss`s Altnotiz-/
    Neunotiz-Abgleich."""
    if not isinstance(block, dict):
        return []
    logs_block = block.get("logs")
    notes = logs_block.get("notes") if isinstance(logs_block, dict) else None
    return [n for n in notes if isinstance(n, str)] if isinstance(notes, list) else []


def _unexplained_new_notes(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
    removed_pairs: list[tuple[str, str]], new_leaves: dict[str, object],
) -> list[tuple[str, str]]:
    """ZR3330-Save-Haertung: INHALTS-basiertes (Multiset, nicht
    index-/pfadbasiertes) Gegenstueck zur bisherigen per-Blatt `_NOTES_
    LIST_PATH_RE`-Pruefung in `detect_unjustified_drift` -- liefert jede
    Notiz-TEXT-Instanz, die im `corrected` HAEUFIGER vorkommt als im
    `original` (`Counter`-Differenz, reihenfolge-/positionsunabhaengig) UND
    sich NICHT exakt aus `id`+`hook` einer tatsaechlich entfallenen
    `npc_roster`-Zeile ableiten laesst (`f"{id} {hook}"`, dieselbe
    kanonische Form wie `_is_allowed_structural_cap_overflow_trace_note`).
    Verlorener ALTER Inhalt (eine Notiz, die im `original` vorkam, im
    `corrected` aber fehlt) erscheint hier bewusst NICHT -- das ist Sache
    von `detect_structural_cap_overflow_silent_trace_loss`s eigener
    Kategorie (`structural_cap_overflow_silent_trace_loss`, nicht
    `unjustified_semantic_drift`). Ein blosser Hook-Text OHNE id-Praefix
    zaehlt hier NIE als Deckung fuer eine NEUE Notiz (nur fuer eine bereits
    VOR der Korrektur vorhandene Altnotiz, s. dortige Funktion) -- eine
    idless entfallene Zeile hat ohnehin keine kanonische Form."""
    old_notes = _string_notes(original)
    new_notes = _string_notes(corrected)
    surplus = Counter(new_notes) - Counter(old_notes)
    if not surplus:
        return []
    canonical_forms = {f"{row_id} {hook}" for row_id, hook in removed_pairs}
    note_paths = sorted(path for path in new_leaves if _NOTES_LIST_PATH_RE.match(path))
    used_paths: set[str] = set()
    unexplained: list[tuple[str, str]] = []
    for note, count in surplus.items():
        if note in canonical_forms:
            continue
        remaining = count
        for path in note_paths:
            if path in used_paths or new_leaves.get(path) != note:
                continue
            used_paths.add(path)
            unexplained.append((path, note))
            remaining -= 1
            if remaining == 0:
                break
    return unexplained


#: ZR3330-Save-Haertung: Identitaets-
#: felder, deren Abweichung bei einer aktiv gebundenen Rosterzeile IMMER
#: Drift bedeutet, auch wenn die Zeile (unter derselben id) weiterhin unter
#: dem Cap-Pfad vorhanden ist.
_ACTIVE_ROW_IDENTITY_KEYS = ("name", "callsign", "owner_id")


def _mutated_actively_bound_npc_roster_ids(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
) -> list[str]:
    """ZR3330-Save-Haertung: der
    bestehende Cap-Nachfahren-Freifahrtschein (`_is_structural_cap_
    descendant`) exemptiert JEDEN Blattpfad unterhalb eines gemeldeten
    `.../npc_roster`-Cap-Pfads von der Driftpruefung -- auch dann, wenn die
    Zeile an dieser Position GAR NICHT entfallen ist, sondern nur inhaltlich
    AUSGETAUSCHT wurde (gleiche `id`, aber Name/Callsign/Eigentuemer
    geaendert). Diese Funktion schliesst GENAU diese Luecke: liefert die
    `id`-Werte aller Rosterzeilen, die im `original` AKTIV gebunden waren
    (`continuity.active_npc_ids`), nach der Korrektur UNTER DERSELBEN `id`
    weiterhin vorhanden sind (kein Entfall -- das ist Sache von
    `_removed_actively_bound_npc_roster_ids`), deren Identitaetsfelder
    (`_ACTIVE_ROW_IDENTITY_KEYS`) sich aber geaendert haben -- auch bei nur
    geaendertem Eigentuemer (`owner_id`). Vergleich per `id` (nicht Index) --
    eine reine Umsortierung (gleiche `id`, identischer Zeileninhalt, andere
    Position) bleibt dadurch unveraendert erlaubt."""
    active = {rid for rid in _active_npc_ids(original) if isinstance(rid, str) and rid}
    if not active:
        return []
    mutated: list[str] = []
    for cap_path in structural_cap_paths:
        if not cap_path.endswith("/npc_roster"):
            continue
        old_list = _node_at(original, cap_path)
        new_list = _node_at(corrected, cap_path)
        if not isinstance(old_list, list) or not isinstance(new_list, list):
            continue
        new_by_id = {rid: row for row in new_list if (rid := _hashable_str_id(row)) is not None}
        for row in old_list:
            row_id = _hashable_str_id(row)
            if row_id is None or row_id not in active or row_id in mutated:
                continue
            new_row = new_by_id.get(row_id)
            if new_row is None:
                continue  # Entfall ist Sache von `_removed_actively_bound_npc_roster_ids`.
            if any(row.get(key) != new_row.get(key) for key in _ACTIVE_ROW_IDENTITY_KEYS):
                mutated.append(row_id)
    return mutated


def _mutated_retained_npc_roster_ids(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
) -> list[str]:
    """ZR3330-Save-Haertung: Identitaet, Zustaende, offene Spuren und uebriger Inhalt erhaltener
    Zeilen bleiben bei einer reinen Laengenkorrektur erhalten -- verallgemeinert
    `_mutated_actively_bound_npc_roster_ids` von den drei Identitaetsfeldern
    EINER aktiv gebundenen Zeile auf den VOLLEN Zeileninhalt JEDER unter
    derselben `id` erhaltenen `npc_roster`-Zeile (aktiv gebunden oder nicht).
    Liefert die `id`-Werte aller Zeilen, die im `original` UND im `corrected`
    unter derselben `id` unter einem gemeldeten `.../npc_roster`-Cap-Pfad
    vorkommen, deren Felder sich aber unterscheiden (Status, Hook, Rolle,
    Bindung, ...) -- eine reine Umsortierung (gleiche `id`, identischer
    Zeileninhalt, andere Position) bleibt davon unberuehrt erlaubt. Entfall
    ist Sache von `_removed_actively_bound_npc_roster_ids`/`_removed_npc_
    roster_id_hook_pairs`, nicht dieser Funktion."""
    mutated: list[str] = []
    for cap_path in structural_cap_paths:
        if not cap_path.endswith("/npc_roster"):
            continue
        old_list = _node_at(original, cap_path)
        new_list = _node_at(corrected, cap_path)
        if not isinstance(old_list, list) or not isinstance(new_list, list):
            continue
        new_by_id = {rid: row for row in new_list if (rid := _hashable_str_id(row)) is not None}
        for row in old_list:
            row_id = _hashable_str_id(row)
            if row_id is None or row_id in mutated:
                continue
            new_row = new_by_id.get(row_id)
            if new_row is None:
                continue  # Entfall ist Sache der Entfall-Funktionen oben.
            if not json_values_equal(row, new_row):
                mutated.append(row_id)
    return mutated


def _removed_npc_roster_hooks(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
) -> list[str]:
    """ZR3330-Save-Haertung: liefert die `hook`-Texte aller
    `npc_roster`-Zeilen, deren `id` in `original` unter einem gemeldeten
    `.../npc_roster`-Cap-Pfad vorkam, in `corrected` unter DEMSELBEN Pfad
    aber nicht mehr auftaucht (Vergleich per `id`, NICHT per Index -- eine
    reine Umsortierung ist kein Entfall). Nur fuer Cap-Pfade, die exakt auf
    ein `npc_roster`-Array enden (andere Cap-Listen wie `shared_echoes`
    tragen kein `hook`-Feld und liefern hier nichts). Reine, seiteneffektfreie
    Hilfsfunktion fuer `_is_allowed_structural_cap_overflow_trace_note` UND
    `detect_structural_cap_overflow_silent_trace_loss` (EIN Entfallbegriff,
    nicht zwei leicht abweichende)."""
    return [hook for _row_id, hook in _removed_npc_roster_id_hook_pairs(original, corrected, structural_cap_paths)]


def _removed_npc_roster_id_hook_pairs(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
) -> list[tuple[str, str]]:
    """ZR3330-Save-Haertung: wie
    `_removed_npc_roster_hooks`, liefert aber zusaetzlich die zugehoerige
    `id` je entfallener Zeile -- noetig, um die aus `id`+`hook` EXAKT
    ableitbare kanonische Notizzeile (`f"{id} {hook}"`) zu bilden (s.
    `_is_allowed_structural_cap_overflow_trace_note`). Nur Zeilen mit
    sowohl nichtleerer String-`id` ALS AUCH nichtleerem String-`hook`
    liefern ein Paar -- fuer alles andere gibt es keine kanonische Form."""
    pairs: list[tuple[str, str]] = []
    for cap_path in structural_cap_paths:
        if not cap_path.endswith("/npc_roster"):
            continue
        old_list = _node_at(original, cap_path)
        new_list = _node_at(corrected, cap_path)
        if not isinstance(old_list, list) or not isinstance(new_list, list):
            continue
        new_ids = {rid for row in new_list if (rid := _hashable_str_id(row)) is not None}
        for row in old_list:
            row_id = _hashable_str_id(row)
            if row_id is None or row_id in new_ids:
                continue
            hook = row.get("hook")
            if isinstance(hook, str) and hook:
                pairs.append((row_id, hook))
    return pairs


def _removed_npc_roster_idless_hooks(
    original: object, corrected: object, structural_cap_paths: frozenset[str],
) -> list[str]:
    """ZR3330-Save-Haertung: auch bei fehlender ID darf ein
    vorhandener Hook nicht verschwinden. `_removed_npc_roster_id_hook_
    pairs` sieht NUR Zeilen mit einer nichtleeren String-`id` -- eine Zeile
    OHNE jede `id` ist fuer die id-basierte Entfallserkennung unsichtbar und
    konnte ihren `hook` dadurch bisher UNBEMERKT verlieren (keine id ->
    kein Paar -> keine Pflicht zur Notizdeckung). Liefert die `hook`-Texte
    aller `npc_roster`-Zeilen OHNE `id` (nicht hashbar/fehlend/leer), deren
    GENAUER Zeileninhalt (volle Dict-Gleichheit -- es gibt keine `id` zum
    Abgleichen) im `corrected` unter demselben Cap-Pfad NICHT mehr vorkommt.
    Nur ein Belegtextvergleich (keine kanonische `id hook`-Form moeglich, s.
    `_is_allowed_structural_cap_overflow_trace_note`) -- Aufrufer ist
    ausschliesslich `detect_structural_cap_overflow_silent_trace_loss`."""
    hooks: list[str] = []
    for cap_path in structural_cap_paths:
        if not cap_path.endswith("/npc_roster"):
            continue
        old_list = _node_at(original, cap_path)
        new_list = _node_at(corrected, cap_path)
        if not isinstance(old_list, list) or not isinstance(new_list, list):
            continue
        for row in _unmatched_idless_rows(old_list, new_list):
            hook = row.get("hook")
            if isinstance(hook, str) and hook:
                hooks.append(hook)
    return hooks


def _is_allowed_structural_cap_overflow_trace_note(
    path: str, new_value: object,
    removed_pairs: list[tuple[str, str]], consumed_removed_pairs: set[tuple[str, str]],
) -> bool:
    """ZR3330-Save-Haertung: nur wenn sie sich eindeutig aus genau den entfallenden Roster-
    Inhalten ableiten laesst, erlaubt GENAU eine NEUE `logs.notes[]`-Zeile
    (ein zuvor nicht vorhandener Blattpfad, `_NOTES_LIST_PATH_RE`), deren
    Text EXAKT der aus `id`+`hook` einer entfallenen Rosterzeile
    ableitbaren kanonischen Form `f"{id} {hook}"` entspricht (`removed_
    pairs`, s. `_removed_npc_roster_id_hook_pairs`).

    ZR3330-Save-Haertung: VORHER war
    ein blosser Substring-Treffer ausreichend -- das liess sowohl eine
    zusaetzliche unbestellte Behauptung ("N8 Spur-8. Die Mission ist
    gescheitert.") als auch einen Beinahetreffer auf eine ANDERE Zeile
    ("N8 Spur-80" fuer die entfallene Spur "Spur-8") faelschlich durch.
    Jetzt: eins-zu-eins, EXAKT, verbrauchend -- jeder Abweichung (zusaetz-
    licher Text, fehlender/abweichender Teil) bleibt Drift. Mehrdeutiger
    Treffer (0 oder >1 passende Paare) bleibt ebenfalls Drift -- KEIN
    Blanket fuer "irgendeine neue Notiz waehrend eines Cap-Overflows".
    `consumed_removed_pairs` verhindert, dass ZWEI neue Notizen dasselbe
    entfallene Paar beanspruchen ("ohne Duplikate") -- bei
    Erfolg wird das Paar hier als verbraucht markiert."""
    if not _NOTES_LIST_PATH_RE.match(path) or not isinstance(new_value, str) or not new_value:
        return False
    matches = [
        pair for pair in removed_pairs
        if pair not in consumed_removed_pairs and new_value == f"{pair[0]} {pair[1]}"
    ]
    if len(matches) != 1:
        return False
    consumed_removed_pairs.add(matches[0])
    return True


def notes_cap_repair(block: dict) -> list[str] | None:
    """Reiner Notizueberlauf, der allein durch Entfernen aelterer,
    textgleicher Kopien den Schemadeckel einhaelt. Kein Umschreiben
    des Blocks. Die Reihenfolge der juengsten Vorkommen bleibt erhalten.
    Andere Strukturfehler, insbesondere ein Rosterueberlauf, scheiden aus."""
    notes = _node_at(block, "/logs/notes")
    if not isinstance(notes, list) or not all(isinstance(text, str) for text in notes):
        return None
    latest = list(reversed(dict.fromkeys(reversed(notes))))
    if len(latest) == len(notes):
        return None
    report = save_validation_lib.validate_structure(block)
    if report.truncated or not report.errors or not all(
        e.path == "/logs/notes" and e.check == "maxItems"
        and isinstance(e.expected, int) and len(latest) <= e.expected
        for e in report.errors
    ):
        return None
    return latest


def _is_exact_notes_cap_repair(
    original: dict, corrected: dict, structural_cap_paths: frozenset[str], *, fresh: bool = False,
) -> bool:
    if structural_cap_paths != {"/logs/notes"}:
        return False
    notes = notes_cap_repair(original)
    if notes is None or not isinstance(corrected, dict):
        return False
    # Der Blattvergleich allein übersieht leere Container und 1 gegenüber true.
    # Nur der erneute Speicherbefehl nach einem Halt darf eine frische ID tragen.
    expected = {**original, "logs": {**original["logs"], "notes": notes}}
    if fresh and "save_id" in corrected:
        expected["save_id"] = corrected["save_id"]
    return json_values_equal(expected, corrected)


def detect_unjustified_drift(
    original: dict, corrected: dict, error_paths: set[str],
    *, restrict_to_core_identity: bool = False,
    structural_cap_paths: frozenset[str] = frozenset(),
) -> list[tuple[str, object, object]]:
    """01_AUFTRAG_SAVEGATE.md §A: "Nur Fehlerpfade und nachweislich
    notwendige Strukturkorrekturen freigeben." Vergleicht `original` (der
    zuletzt abgelehnte Entwurf) gegen `corrected` (die neue SL-Antwort) Blatt
    für Blatt. Eine Abweichung an einem Pfad, der NICHT in `error_paths`
    (den tatsächlich gemeldeten `save_validation`-Fehlerpfaden) liegt, ist
    eine unerwünschte inhaltliche Änderung (Identität/Name/Callsign/Level/
    Attribute/Inventar/Wallet/Fortschritt) -- Aufrufer behandelt ein
    nicht-leeres Ergebnis als HOLD ("Unklarer Sinn -> HOLD statt raten"),
    NIEMALS als stille Übernahme.

    Ausnahme 1: ein reiner wertgleicher Zahl->Objekt-Wrap (s.
    `_is_allowed_amount_wrap`) ist auch AUSSERHALB von `error_paths` erlaubt
    (Beispiel 01_AUFTRAG_SAVEGATE.md §A), weil der tatsächliche Betrag
    nachweislich unverändert bleibt.

    Ausnahme 2 (F1/F2): ein enger wertgleicher Geschwister-Key-Rename (s.
    `_is_allowed_required_key_rename`), der einen laut `error_paths`
    schema-fehlerhaften Elternknoten gültig macht -- z.B.
    '/economy/wallets/X/amount' (100) -> '/economy/wallets/X/balance' (100).
    KEIN Blanket "schema-gültig ⇒ annehmen": Betragsänderung (100 -> 1000),
    Namens-/Fortschritts-/Alias-Umbenennung und unbegründete Zusatzschlüssel
    bleiben Drift (s. Docstring dort).

    F-WALLET-LOSS (ZR-N2-LIVEBUNDLE-FRESH-20261018-R1): die generelle
    'Pfad liegt in error_paths' Ausnahme (unten) erlaubte bisher auch, dass
    ein bekannter Walletbetrag ERSATZLOS verschwindet (z.B. ein komplett neu
    generierter Block mit `economy={}`), SOLANGE der alte Walletpfad
    irgendeinen gemeldeten Schemafehler trug -- unabhaengig davon, ob der
    Betrag irgendwo wertgleich erhalten blieb. Fuer Pfade unter
    `/economy/wallets/<char_id>` (s. `_is_wallet_amount_path`) greift diese
    Ausnahme jetzt NICHT mehr pauschal -- nur noch die beiden oben bereits
    gepruefeten wertgleichen Ausnahmen (Wrap/Rename) duerfen einen
    Walletbetrag ueberhaupt verschwinden lassen. Jede andere Pfadkategorie
    bleibt von dieser Verengung unberuehrt.

    N2L-A-R (F-WALLET-LOSS-RESIDUAL-SAME-LEAF-SUBSTITUTION): dieselbe
    Verengung gilt jetzt auch in der ZWEITEN Schleife unten (Pfad existiert
    in BEIDEN Blaettern, mit unterschiedlichem ODER neu hinzugekommenem
    Wert) -- sonst konnte der Wallet-Blattpfad selbst der gemeldete
    Schemafehler sein (z.B. `balance:"500"` gegen `type:number`) und die
    Korrektur am selben Pfad einen ANDEREN Betrag einschmuggeln (`500 ->
    300`), OHNE dass die erste Schleife (die nur ersatzlos VERSCHWUNDENE
    Blaetter sieht) das je zu Gesicht bekommt. Ein wertgleicher Typwechsel
    am selben Wallet-Blatt (`"500" -> 500`, s. `_wallet_amount_values_equal`)
    bleibt weiterhin driftfrei; nur ein zahlenmaessig ANDERER Wert wird
    Drift.

    N2R5-DRIFTFIX (ZR-N2R-ANSCHLUSS-20261019-R4): `restrict_to_core_identity`,
    additiv und OPTIONAL (Default `False` -> unveraendertes Verhalten jedes
    bestehenden Aufrufers, insb. `pursue_group_save_correction` und jeder
    Testfixture, die diesen Parameter nicht kennt). Nur gesetzt, wenn `original`
    SELBST niemals ein kanonischer Vorzustand war (der eigene, zuletzt
    abgelehnte Entwurf DIESES Erschaffungsdialogs, s. Aufrufer `core.
    save_correction.pursue_single_figure_correction`-Parameter gleichen
    Namens) -- dann wird das Ergebnis VOR der Rueckgabe auf Pfade aus
    `_is_core_identity_path` verengt (char_id/name/callsign/level/Attribute/
    Inventar/Fortschritt/Wallet-Betrag). Jede andere Flavor-Abweichung
    zwischen zwei Erschaffungsentwuerfen (Hintergrundtext, Herkunft,
    Talentbeschreibung, ...) ist dann NICHT mehr Drift -- der Aufrufer
    behandelt sie wie jede andere schema-/bindungsungueltige Antwort (neuer
    Korrekturversuch bis `MAX_ADDITIONAL_REQUESTS`, erst danach HOLD). Bei
    einem BESTEHENDEN Spielerstand (A_R2/A_R3, `pursue_group_save_correction`)
    bleibt der Parameter `False` -- JEDE Abweichung ausserhalb der
    Fehlerpfade bleibt dort weiterhin terminal (01_AUFTRAG_SAVEGATE.md §A
    unveraendert).

    R7-01 Part B (ZR-ALTAIR-UPDATER-SPIELTEST-NACHZUG-20261119-R7 §02 B):
    `structural_cap_paths` (additiv, Default leer -> unveraendertes Verhalten
    jedes bestehenden Aufrufers/Tests, die diesen Parameter nicht kennen) ist
    die Teilmenge von `error_paths`, deren gemeldeter Validatorfehler ein
    struktureller Cap-Overflow ist (`maxItems`/`minItems`, s. `core.
    save_correction.STRUCTURAL_CAP_OVERFLOW_CHECKS`). Ein Blattpfad, der
    GENAU einem dieser Pfade entspricht ODER ein ECHTER Nachfahre davon ist
    (z.B. `/continuity/shared_echoes/0/text` unter dem gemeldeten
    `/continuity/shared_echoes`), zaehlt NICHT als Drift -- die Kuerzung/
    Reorganisation GENAU dieser Liste IST die bestellte Strukturkorrektur.
    Bleibt eng: Nachfahren eines ANDEREN gemeldeten Fehlerpfads (kein Cap-
    Overflow) bleiben unberuehrt drift-pflichtig, der Wallet-/Identitaets-
    schutz (`_is_wallet_amount_path`) greift unveraendert zuerst.

    ZR3330-Save-Haertung (additiv,
    greift NUR wenn `structural_cap_paths` eine `.../npc_roster`-Zeile
    traegt): ZWEI enge Ergaenzungen zum obigen Cap-Nachfahren-Vertrag.
    Ausnahme 3: eine NEUE `logs.notes[]`-Zeile, deren Text sich eindeutig
    aus GENAU EINEM entfallenen `npc_roster`-`hook` ableiten laesst (s.
    `_is_allowed_structural_cap_overflow_trace_note`), ist KEINE Drift --
    die SL darf eine entfallene Rosterspur so kompakt im selben Entwurf
    erhalten, statt sie ersatzlos zu verlieren. Ergaenzung: entfaellt dabei
    eine Rosterzeile, deren `id` im `original` aktiv gebunden war (s.
    `_removed_actively_bound_npc_roster_ids`, id-basiert statt pfadbasiert
    -- robust gegen Indexverschiebung, falls die SL nicht den Schwanz,
    sondern den Kopf der Liste kuerzt), wird das UNABHAENGIG vom Cap-
    Nachfahren-Freifahrtschein als eigener Drift-Fund ergaenzt -- eine
    reine Formatkorrektur darf eine aktive Feldbindung nicht unbemerkt
    mitentfernen.

    Ergaenzung (die aktive Liste selbst im Cap-Ueberlauf): ueberlief
    `continuity.active_npc_ids` selbst den strukturellen Cap, deckt der
    generische Cap-Nachfahren-Freifahrtschein sonst auch einen stillen
    inhaltlichen Austausch einzelner Eintraege -- die Menge der
    tatsaechlich auflösbar gebundenen ids (s. `save_validation.
    resolvable_npc_ids`) VOR dem Korrekturversuch muss der Menge NACH dem
    Versuch entsprechen. Eine zulaessige Dublettenbereinigung oder reine
    Laengenkuerzung aendert diese Menge nicht und bleibt davon unberuehrt;
    ein inhaltlicher Austausch (eine real gebundene id verschwindet
    ersatzlos oder wird durch eine andere, vorher inaktive id ersetzt)
    wird Drift -- ein Formatdialog darf die tatsaechliche Besetzung nicht
    veraendern, nur ihre Darstellung kuerzen."""
    if not isinstance(original, dict) or not isinstance(corrected, dict):
        return [] if original == corrected else [("/", original, corrected)]

    old_leaves = _leaves(original)
    new_leaves = _leaves(corrected)
    consumed_new: set[str] = set()
    drift: list[tuple[str, object, object]] = []
    removed_pairs = _removed_npc_roster_id_hook_pairs(original, corrected, structural_cap_paths)
    consumed_removed_pairs: set[tuple[str, str]] = set()
    # ZR3330-Save-Haertung (double_overflow_move): True
    # nur, wenn `structural_cap_paths` tatsaechlich eine `.../npc_roster`-
    # Kuerzung betrifft. NUR dann
    # wird `logs.notes[]` HIER komplett uebersprungen (weder als Entfall
    # noch als neue/geaenderte Zeile gewertet) -- der reine Index-/Blatt-
    # vergleich unten haette sonst bei einer reinen VERSCHIEBUNG (die SL
    # entfernt ein paar fruehe Notizen, der Rest rutscht nach) JEDEN
    # nachfolgenden Index als vermeintlich "geaendert" gemeldet, obwohl der
    # tatsaechliche Inhalt grossteils identisch blieb. Die volle, inhalts-
    # (nicht index-)basierte Pruefung uebernimmt stattdessen vollstaendig
    # `detect_structural_cap_overflow_silent_trace_loss` (Altinhalt-Erhalt +
    # Dublettenschutz + Spurdeckung, EIN Mechanismus statt zwei leicht
    # abweichender).
    has_roster_cap = any(p.endswith("/npc_roster") for p in structural_cap_paths)
    # Beim reinen Notizcap ist ausschliesslich die bereits als Ganzes
    # gepruefte Verschiebung durch textgleiche Kopien driftfrei.
    exact_notes_repair = _is_exact_notes_cap_repair(original, corrected, structural_cap_paths)

    for path, old_value in old_leaves.items():
        if path in new_leaves:
            continue  # im zweiten Durchgang behandelt (gleicher Pfad in beiden)
        if has_roster_cap and _NOTES_LIST_PATH_RE.match(path):
            continue
        if _is_allowed_amount_wrap(path, old_value, new_leaves, consumed_new, original, corrected):
            continue
        if _is_allowed_required_key_rename(
            path, old_value, old_leaves, new_leaves, consumed_new, error_paths, original, corrected,
        ):
            continue
        if (
            path in error_paths or _is_structural_cap_descendant(path, structural_cap_paths)
        ) and not _is_wallet_amount_path(path):
            continue  # Struktur wurde an genau dieser gemeldeten Stelle korrigiert (kein Geldbetrag).
        drift.append((path, old_value, "<entfernt/umstrukturiert>"))

    for path in sorted(set(old_leaves) | set(new_leaves)):
        if path in consumed_new:
            continue
        has_old = path in old_leaves
        has_new = path in new_leaves
        if has_old and not has_new:
            continue  # bereits im ersten Durchgang beurteilt
        if has_old and has_new:
            if old_leaves[path] == new_leaves[path]:
                continue
            # ZR3330-Save-Haertung (double_overflow): ein
            # `logs.notes[]`-Platz, der schon VOR der Korrektur existierte (z.B.
            # weil `logs.notes` selbst GLEICHZEITIG als eigener struktureller
            # Cap-Overflow gemeldet ist, s. `_NOTES_LIST_PATH_RE`), darf NICHT
            # ueber den generischen Cap-Nachfahren-Freifahrtschein JEDEN neuen
            # Text an dieser Stelle decken -- sonst schmuggelt eine erfundene
            # Zusatzbehauptung sich genau dort ein, wo der Index zufaellig mit
            # einer entfallenen alten Notiz zusammenfaellt. Hier gilt dieselbe
            # Exaktheitspruefung wie fuer einen brandneuen Notizplatz: nur die
            # aus id+hook ableitbare kanonische Form bleibt erlaubt.
            if _NOTES_LIST_PATH_RE.match(path):
                if has_roster_cap or exact_notes_repair:
                    continue
                if _is_allowed_structural_cap_overflow_trace_note(
                    path, new_leaves[path], removed_pairs, consumed_removed_pairs,
                ):
                    continue
                drift.append((path, old_leaves[path], new_leaves[path]))
                continue
            if path in error_paths or _is_structural_cap_descendant(path, structural_cap_paths):
                if not _is_wallet_amount_path(path) or _wallet_amount_values_equal(
                    old_leaves[path], new_leaves[path],
                ):
                    continue
            drift.append((path, old_leaves[path], new_leaves[path]))
        else:
            if has_roster_cap and _NOTES_LIST_PATH_RE.match(path):
                continue
            if _is_allowed_structural_cap_overflow_trace_note(
                path, new_leaves[path], removed_pairs, consumed_removed_pairs,
            ):
                continue
            if (
                path in error_paths or _is_structural_cap_descendant(path, structural_cap_paths)
            ) and not _is_wallet_amount_path(path):
                continue
            drift.append((path, "<nicht vorhanden>", new_leaves[path]))
    # Ueberlief die aktive Begleitliste selbst den Strukturcap, deckt der
    # obige Cap-Nachfahren-Freifahrtschein JEDE Indexzelle dieser Liste --
    # auch einen stillen Austausch einer real gebundenen Person gegen eine
    # andere, bekannte, aber bisher inaktive id. Die Menge der tatsaechlich
    # auflosbar gebundenen ids VOR dem Versuch muss der Menge NACH dem
    # Versuch entsprechen; eine zulaessige Dublettenbereinigung aendert
    # diese Menge nicht.
    active_ids_path = "/continuity/active_npc_ids"
    if active_ids_path in structural_cap_paths:
        known_before = save_validation_lib.resolvable_npc_ids(original)
        bound_before = {i for i in _active_npc_ids(original) if isinstance(i, str) and i in known_before}
        bound_after = {i for i in _active_npc_ids(corrected) if isinstance(i, str)}
        if bound_after != bound_before:
            drift.append((active_ids_path, sorted(bound_before), sorted(bound_after)))
    for removed_id in _removed_actively_bound_npc_roster_ids(original, corrected, structural_cap_paths):
        drift.append((f"<active_npc_removed:{removed_id}>", removed_id, "<entfernt/umstrukturiert>"))
    # ZR3330-Save-Haertung (swap/wrong_owner): eine
    # aktiv gebundene Rosterzeile, die unter derselben id bleibt, aber
    # inhaltlich ausgetauscht wurde (Name/Callsign/Eigentuemer), rutscht
    # sonst unbemerkt ueber den Cap-Nachfahren-Freifahrtschein durch.
    for mutated_id in _mutated_actively_bound_npc_roster_ids(original, corrected, structural_cap_paths):
        drift.append((f"<active_npc_mutated:{mutated_id}>", mutated_id, "<veraendert>"))
    # ZR3330-Save-Haertung (active_status/active_hook/kept_hook): schuetzt den UEBRIGEN Inhalt
    # JEDER erhaltenen Zeile, nicht nur der drei Identitaetsfelder einer
    # AKTIV gebundenen Zeile -- ein Statuswechsel (attached->missing), eine
    # umgedeutete/geloeschte `hook` oder jedes andere veraenderte Feld einer
    # unter derselben id erhaltenen Zeile bleibt Drift, unabhaengig von
    # `active_npc_ids`.
    # Auch beim Kürzen nur der aktiven Liste müssen die beibehaltenen
    # Rosterzeilen inhaltlich gleich bleiben. Der Blattvergleich allein
    # übersieht leere Container und kann Zahlen mit Wahrheitswerten verwechseln.
    retained_paths = structural_cap_paths
    if active_ids_path in structural_cap_paths:
        roster_path = "/continuity/npc_roster"
        retained_paths = retained_paths | {roster_path}
        # Nur die aktive Liste darf gekürzt werden. Das Roster hat hier
        # keinen eigenen Überlauf, auch Zeilen ohne ID müssen erhalten bleiben.
        if roster_path not in structural_cap_paths and not json_values_equal(
            _node_at(original, roster_path), _node_at(corrected, roster_path),
        ):
            drift.append((roster_path, "<unverändert>", "<Inhalt verändert>"))
    for mutated_id in _mutated_retained_npc_roster_ids(original, corrected, retained_paths):
        drift.append((f"<retained_npc_mutated:{mutated_id}>", mutated_id, "<veraendert>"))
    # ZR3330-Save-Haertung (insert_N99/idless_mutation_old_note): eine komplett NEU ERFUNDENE Zeile (weder retained noch als
    # Entfall erkannt) rutscht sonst stillschweigend ueber den Cap-
    # Nachfahren-Freifahrtschein durch -- s. `_invented_npc_roster_ids`/
    # `_invented_npc_roster_idless_row_count`-Docstrings.
    for invented_id in _invented_npc_roster_ids(original, corrected, structural_cap_paths):
        drift.append((f"<invented_npc_roster_id:{invented_id}>", None, invented_id))
    for _i in range(_invented_npc_roster_idless_row_count(original, corrected, structural_cap_paths)):
        drift.append((f"<invented_npc_roster_idless:{_i}>", None, "<erfunden/veraendert>"))
    # ZR3330-Save-Haertung (double_overflow_move vs. "Fremde Notiz"/
    # "invented extra sentence"/"prefix near match"): `logs.notes[]` wird oben (per-Blatt-Schleifen) komplett
    # uebersprungen, sobald `has_roster_cap` gilt -- das vermeidet die
    # Index-Verschiebungs-Fehlalarme bei einer reinen Positionsverschiebung
    # (double_overflow_move), erkennt dabei aber naturgemaess auch keine
    # echte unerklaerte NEUE Notiz mehr. Dieser INHALTS- (nicht index-)
    # basierte Ersatz holt GENAU das nach: eine neu hinzugekommene
    # `logs.notes[]`-Zeile (Inhalt, der im `original` noch NICHT vorkam),
    # die sich NICHT exakt aus `id`+`hook` einer entfallenen Zeile ableiten
    # laesst, bleibt Drift -- verlorener ALTER Inhalt wird hier bewusst NICHT
    # gemeldet (das ist Sache von `detect_structural_cap_overflow_silent_
    # trace_loss`s "notiz_verloren", eigene Kategorie `structural_cap_
    # overflow_silent_trace_loss` statt `unjustified_semantic_drift`).
    if has_roster_cap:
        for path, note in _unexplained_new_notes(
            original, corrected, structural_cap_paths, removed_pairs, new_leaves,
        ):
            drift.append((path, None, note))
    if restrict_to_core_identity:
        drift = [d for d in drift if _is_core_identity_path(d[0])]
    return drift


def detect_structural_cap_overflow_silent_trace_loss(
    original: dict, corrected: dict, structural_cap_paths: frozenset[str],
    *, strict_notes: bool = True,
) -> list[str]:
    """ZR3330-Save-Haertung ("overflow_2 -> missing_trace oder clean"): ergaenzt `detect_unjustified_
    drift` um einen NICHT-Drift-Fund, den diese Funktion naturgemaess nicht
    sieht -- eine stillschweigend WEGGELASSENE, nicht neu hinzugefuegte
    Spur ist keine unerwuenschte Aenderung (kein zusaetzlicher Pfad), aber
    sehr wohl ein stiller Inhaltsverlust, wenn die Korrektur GLEICHZEITIG
    fuer MINDESTENS EINEN anderen entfallenen `npc_roster`-`hook` sehr wohl
    eine Notiz traegt (inkonsistente Teilabdeckung -- derselbe Korrektur-
    schritt kann offensichtlich Spuren erhalten, hat es fuer diesen Eintrag
    aber unterlassen).

    Liefert die Liste der entfallenen, NICHT eindeutig (einzeln, verbrau-
    chend) in `logs.notes` wiedergefundenen Hook-Texte.

    ZR3330-Save-Haertung (zero/same_hook): eine
    KONSEQUENTE reine Kuerzung OHNE jede passende Notiz (0 von N
    entfallenen Hooks abgedeckt) galt VORHER als "reine Kuerzung" und wurde
    NICHT gemeldet -- das liess den "zero"-Fall (alle Spuren stillschweigend
    verloren) als falschen Positiv durch. Es gibt dafuer KEINE
    Ausnahme mehr: JEDER entfallene Hook OHNE eindeutige, einzeln
    verbrauchende Notizdeckung zaehlt als stiller Verlust -- auch wenn das
    ALLE entfallenen Hooks betrifft ("pauschales Abschneiden" ist
    ohnehin bereits am Erzeugungsweg verboten, bereits auf Prompt-/
    Textebene -- diese Pruefung ist der rueckwirkende Annahmepunkt-Schutz
    fuer denselben Fall). Zusaetzlich wird jede Notiz hoechstens EINEM
    entfallenen Hook zugeordnet (verbrauchend) -- eine einzige uneindeutige
    Erwaehnung kann dadurch NICHT zwei verschiedene entfallene Figuren
    gleichzeitig decken (`same_hook`). Zeilen OHNE Hook tragen keine Spur
    und erscheinen gar nicht erst in `removed_hooks`/`removed_idless_hooks`
    -- sie duerfen weiterhin frei entfallen.

    ZR3330-Save-Haertung (order_long_first/prefix_old/duplicate_loss): VORHER pruefte diese Funktion einen Belegtreffer per
    `hook in note` (Substring, OHNE id). Das liess drei Fehlbefunde zu: (1)
    ein kuerzerer Hook-Text ist zufaellig Substring eines LAENGEREN, zu
    einer ANDEREN Zeile gehoerenden Notiztexts ("Spur-8" in "N80 Spur-80")
    -- Beinahetreffer zaehlten faelschlich als Deckung; (2) bei vertauschter
    Notizreihenfolge konnte ein kurzer Hook ("Schloss") die fuer eine ANDERE
    Zeile bestimmte Notiz ("Schloss West") zuerst verbrauchen, wodurch die
    eigentlich passende Notiz fuer die zweite Zeile fehlte (Reihenfolge-
    Abhaengigkeit, verboten ("keine Abhaengigkeit von
    Listenreihenfolge"); (3) zwei Zeilen mit IDENTISCHEM Hook-Text (z.B.
    zwei verschiedene entfallene Figuren, beide "Spur-8") konnten beide
    denselben einzigen Notiztext als Deckung beanspruchen, obwohl nur EINE
    id tatsaechlich dafuer belegt ist. Jetzt: EXAKTER Gleichheitsvergleich
    (kein Substring) gegen entweder den blossen Hook-Text (fuer bereits VOR
    der Korrektur vorhandene, unveraendert erhaltene Altnotizen -- z.B.
    "Spur-6") ODER die aus `id`+`hook` ableitbare kanonische Form
    `f"{id} {hook}"` (fuer eine neu abgeleitete Notiz -- z.B. "N8 Spur-8"),
    verbrauchend PRO ENTFALLENER ZEILE (nicht pro Hook-Text) -- zwei Zeilen
    mit identischem Hook-Text brauchen dadurch zwei UNTERSCHEIDBARE Belege
    (je eine kanonische `id hook`-Form), ein einziger Treffer deckt nur
    EINE davon. Exakte Gleichheit ist zudem reihenfolgeunabhaengig (`in`
    auf der Notizliste statt indexbasiertem Scan), s. Test order_long_first/
    order_short_first.

    ZR3330-Save-Haertung (idless_loss):
    zusaetzlich zu `removed_hooks` (id-tragende Zeilen) wird jetzt auch
    `_removed_npc_roster_idless_hooks` (Zeilen OHNE jede `id`) geprueft --
    fuer eine idless Zeile ist nur der blosse Hook-Text als Beleg moeglich
    (keine kanonische `id hook`-Form ohne `id`).

    Der Aufrufer (`core.save_correction.pursue_group_save_correction`)
    behandelt ein nicht-leeres Ergebnis GENAU wie einen `detect_unjustified_
    drift`-Fund: `mark_hold`, KEINE stille Adoption -- kein neuer Zustand,
    keine zusaetzliche Korrekturschleife.

    ZR3330-Save-Haertung (Tor+Tor/retained_and_removed_share_hook/overwrite_old_note/duplicate_
    old_note/double_overflow_move; `len(members)-1`-
    Deckel korrigiert): VORHER wurde ein BLOSSER Hook-Text (ohne id) IMMER
    als gueltige Deckung akzeptiert, sobald irgendeine Notiz ihn woertlich
    enthielt -- UNABHAENGIG davon, ob dieser Hook-Text von einer weiterhin
    ERHALTENEN Zeile geteilt wurde (echte Mehrdeutigkeit -- welche Figur
    ist gemeint?). Teilt sich der Hook mit einer ERHALTENEN Zeile, deckt
    ein blosser Hook-Text eine entfallene Zeile jetzt NIE mehr (`retained_
    hooks` unten, "Nur eine tatsaechlich eindeutige Altspur anrechnen") --
    nur die eindeutige kanonische `<id> <hook>`-Form zaehlt dort.

    ZR3330-Save-Haertung: berichtigt eine fruehere falsche Annahme -- teilen sich NUR mehrere ENTFALLENE Zeilen
    denselben Hook (keine erhaltene Zeile beteiligt), hielt diese Funktion
    bisher einen blossen ZAHLENABGLEICH fuer ausreichend -- bis zu `min(
    Gruppengroesse, verfuegbare Notizen)` generische Belege wurden
    kreditiert, AUCH WENN welche Notiz zu welcher Figur gehoert
    unaufloesbar blieb (z.B. zwei blosse, ungebundene "Tor"-Notizen fuer
    zwei entfallene "Tor"-Figuren N6/N7). Die tatsaechliche Abnahme
    verlangt fuer genau diesen Fall HOLD, nicht Erfolg -- ein
    reiner Zahlenabgleich OHNE jede Bindung ist KEIN Beleg, welche Notiz
    welche Figur meint ("Unaufloesbare Zuordnung haelt"). Jetzt zaehlt
    ein blosser Hook-Text-Beleg in PASS 2 (s. unten) NUR NOCH, wenn fuer
    diesen Hook nach PASS 1 genau EINE Figur offen bleibt -- bei mehr als
    einer verbleibenden Figur mit demselben Hook (mehrdeutig, unabhaengig
    vom Notizbestand) bleiben ALLE Mitglieder dieser Gruppe ungedeckt.
    PASS 1 bindet dabei jede konkrete Altnotiz-/Neunotiz-Instanz
    hoechstens EINMAL (verbrauchend, s. `remaining_old`/`surplus` unten) --
    EINE physische Notizinstanz kann dadurch NICHT gleichzeitig als Beleg
    fuer zwei verschiedene entfallene Zeilen dienen (`collision_
    one`: eine einzelne Notiz "N6 Tor" ist zugleich die kanonische Form
    fuer N6 UND zufaellig der blosse Hook-Text von N7).

    Unveraendert bleibt: es wird nicht nur die aktuelle `corrected`-
    Notizliste gegen die entfallenen Hooks abgeglichen, sondern die GESAMTE
    Notizliste (alt+neu) als Multiset rekonzilliert: jede ALTE Notiz muss
    unveraendert erhalten bleiben ("Alte Inhalte erhalten" -- ein
    verschwundener Alttext ist IMMER ein Verlust, auch wenn seine Stelle
    durch eine neue kanonische Notiz ersetzt wurde) und jede NEUE Notiz
    muss sich GENAU einer noch ungedeckten entfallenen Zeile zuordnen
    lassen ("Bestehende eindeutige Deckung wiederverwenden, Dubletten
    vermeiden" -- eine unerklaerte zusaetzliche Notiz, auch eine blosse
    Wiederholung einer bereits ausreichenden Altnotiz, bleibt Verlust).

    `strict_notes` (additiv, KEYWORD-ONLY, Default `True` -- JEDER
    bestehende Aufrufer ohne dieses Argument bleibt bytegleich): schaltet
    NUR die letzte "unerklaerte Zusatznotiz"-Pruefung ab (unten) -- der
    Alt-Inhalt-Erhalt UND die Spurdeckungs-Pflicht selbst bleiben IMMER
    scharf, unabhaengig von diesem Flag. Einziger Aufrufer mit `False`:
    `ZeitrissHarvestValidator.validate_not_recurring_rejected_hold` --
    dort ist eine zusaetzliche, mit dem urspruenglichen
    Cap-Ueberlauf nichts zu tun habende neue Notiz aus echtem, NACH dem
    HOLD gespieltem Inhalt (z.B. eine Antwort auf eine freie Befragung)
    erwuenscht, keine Dublette/Erfindung."""
    # Die Einzelbelege eines Rosterueberlaufs bleiben stets zaehlpflichtig.
    # Bei alleinigem Notizcap darf die exakte Kuerzung auch nach HOLD durch.
    if _is_exact_notes_cap_repair(original, corrected, structural_cap_paths, fresh=not strict_notes):
        return []
    removed_pairs = _removed_npc_roster_id_hook_pairs(original, corrected, structural_cap_paths)
    removed_idless_hooks = _removed_npc_roster_idless_hooks(original, corrected, structural_cap_paths)
    old_notes = _string_notes(original)
    new_notes = _string_notes(corrected)
    old_counter = Counter(old_notes)
    new_counter = Counter(new_notes)
    lost = old_counter - new_counter
    # ZR3330-Save-Haertung: Altbestand bei
    # Roster-Kuerzung muss AUCH OHNE entfallenen Hook geschuetzt werden. Dieser
    # Altnotiz-Verlustwaechter lief VORHER erst NACH dem fruehen `return []`
    # fuer eine Kuerzung ganz OHNE hook-tragende entfallene Zeile (z.B. eine
    # entfallene Zeile mit leerem `hook`) -- ein in genau diesem Zug
    # verschwindender ALTER Notiztext (ohne jeden Hook-Zusammenhang) rutschte
    # dadurch unbemerkt durch (`no_hook_drop_old`). Der Verlustwaechter gilt
    # jetzt IMMER, unabhaengig davon, ob ueberhaupt eine hook-tragende Zeile
    # entfallen ist.
    if lost:
        return [f"<notiz_verloren:{note}>" for note, n in lost.items() for _ in range(n)]
    surplus = new_counter - old_counter
    # ZR3330-Save-Haertung (`switch`/`switch_no_hook`): die kanonischen `<id> <hook>`-Formen
    # ALLER id-tragenden Zeilen im `original` (retained ODER entfallen,
    # nicht nur der nach DIESEM Vergleich aktuell entfallenen) -- ein
    # Notiztext, der der eigenen kanonischen Form IRGENDEINER im Original
    # vorhandenen Figur entspricht, bleibt IMMER eine zu dieser EINEN
    # Figur gehoerige Identitaetsmarke, selbst wenn diese Figur im GERADE
    # geprueften Vergleich (z.B. ein geaenderter Kuerzungsvorschlag auf
    # einen RETRY, der jetzt eine ANDERE Zeile streicht) nicht mehr als
    # entfallen gilt -- ein uebrig gebliebener Doppeltext dieser Marke
    # darf dadurch NICHT stillschweigend als "neuer, unbeteiligter Inhalt"
    # durchgehen (die Pruefung des gerade verworfenen
    # Doppelbelegs bei geaendertem Kuerzungsvorschlag ohne neuen Spielzug
    # erhalten).
    original_canonical_texts = _original_npc_roster_canonical_texts(original, structural_cap_paths)
    if not removed_pairs and not removed_idless_hooks:
        # ZR3330-Save-Haertung (`switch_no_hook`): der fruehere, bedingungslose `return []` hier
        # ueberging JEDE Pruefung eines ueberschuessigen Notiztextes, sobald
        # KEINE hook-tragende Zeile entfallen ist (z.B. eine reine, hook-
        # lose Rosterkuerzung) -- ein dabei unveraendert MITGESCHLEPPTER,
        # bereits zuvor abgelehnter Doppeltext (der kanonischen Form einer
        # ANDEREN, im Original tatsaechlich vorhandenen Figur entsprechend)
        # rutschte dadurch unbemerkt durch. Keine Zeilenpflicht fuer reine
        # Hauskontakte entsteht dadurch NICHT neu -- es wird ausschliesslich
        # ein UEBERSCHUSS geprueft, der ohnehin bereits vor der Korrektur
        # fehlte UND einer bekannten Identitaetsmarke entspricht.
        uncovered: list[str] = []
        for note, n in surplus.items():
            if n > 0 and (strict_notes or old_counter[note] > 0 or note in original_canonical_texts):
                uncovered.append(f"<notiz_unerklaert:{note}>")
        return uncovered
    retained_hooks = _retained_npc_roster_hooks(original, corrected, structural_cap_paths)

    # PASS 1 ("zuerst global eindeutige ID-Belege binden"):
    # jede Zeile mit `id` wird AUSSCHLIESSLICH ueber ihre eigene kanonische
    # `<id> <hook>`-Form gebunden (Altnotiz, die diese exakte Form schon VOR
    # der Korrektur trug, ODER eine neu hinzugefuegte kanonische Notiz) --
    # jeder einzelne Notiz-Text wird dabei PRO VERBRAUCH aus dem verfuegbaren
    # Bestand entfernt (`remaining_old`/`surplus`-Zaehler), damit EIN
    # physischer Altnotiztext nicht gleichzeitig als Beleg fuer zwei
    # verschiedene entfallene Zeilen herhalten kann (`collision_one`:
    # eine einzelne Notiz "N6 Tor" ist zugleich die kanonische Form fuer N6
    # UND zufaellig der blosse Hook-Text von N7 -- ohne Verbrauch wuerde
    # dieselbe Notizinstanz beide Zeilen "beweisen"). Idless Zeilen (kein
    # `id`) haben keine kanonische Form und bleiben hier IMMER offen -- sie
    # sind Sache von PASS 2.
    needed = [(row_id, hook) for row_id, hook in removed_pairs] + [(None, hook) for hook in removed_idless_hooks]
    remaining_old = Counter(old_counter)

    # PASS 0 (`retained_canonical_equals_removed_
    # bare`): kanonische Altnotizen erhaltener id-tragender Figuren zuerst
    # reservieren -- VOR jeder Rest-Zuordnung an entfallene Zeilen. Siehe
    # `_retained_npc_roster_canonical_notes`.
    #
    # ZR3330-Save-Haertung (`two_old`/`two_old_idless`): die vorherige Fassung reservierte NUR `count`
    # Einheiten (= Anzahl erhaltener Zeilen mit dieser kanonischen Form --
    # praktisch IMMER genau 1, da `id` eindeutig ist) -- bei MEHREREN
    # physisch identischen Kopien derselben kanonischen Altnotiz (z.B. zwei
    # Kopien von "N5 Tor", der eigenen kanonischen Form der ERHALTENEN
    # Figur N5) blieb eine ZWEITE Kopie uebrig und wanderte unten in PASS 2
    # faelschlich als "neuer, eigenstaendiger" Beleg fuer eine ANDERE,
    # tatsaechlich entfallene Zeile mit zufaellig gleichlautendem blossem
    # Hook-Text ein (einen bereits einer Figur zugeordneten
    # kanonischen Text nicht als freien blossen Hook einer anderen Figur
    # umdeuten). Da `id` je Zeile eindeutig ist, kann KEINE andere Zeile
    # jemals GENAU diese kanonische Zeichenkette fuer sich beanspruchen --
    # die GESAMTE vorhandene Menge wird deshalb vollstaendig reserviert
    # (nicht nur eine Einheit je Zeile).
    # ZR3330-Save-Haertung (`retained_extra`): die obige Reservierung zeigte NUR `remaining_old`
    # (bereits VOR der Korrektur vorhandene Notizen) -- eine ZUSAETZLICHE,
    # NEU hinzugefuegte Kopie DERSELBEN kanonischen Zeichenkette einer
    # ERHALTENEN Figur blieb dadurch im `surplus`-Zaehler uebrig und konnte
    # unten in PASS 1 faelschlich als eigenstaendiger neuer Beleg fuer eine
    # STRUKTURELL ANDERE entfallene Zeile durchgehen, die zufaellig auf
    # DIESELBE kanonische Zeichenkette verkettet (kanonische
    # Texte auch bei neuen Kopien fuer fremde blosse Hooks sperren).
    # Dieselbe kanonische Zeichenkette ist und bleibt die Identitaetsmarke
    # der ERHALTENEN Figur, unabhaengig davon, ob eine Kopie davon alt ODER
    # neu ist -- die vollstaendige Reservierung laeuft deshalb jetzt ueber
    # `claimed_canonical_texts` (s.u., VOR PASS 1 vorbelegt), nicht mehr
    # durch direktes Nullsetzen von `remaining_old`/`surplus`: letzteres
    # wuerde eine physisch uebrig gebliebene Dublette auch dann unterdruecken,
    # wenn sie NIEMAND sonst beansprucht (`keep_double` -- dort bleibt
    # die zweite Kopie zu Recht als unerklaerte Dublette meldepflichtig).
    for canonical in _retained_npc_roster_canonical_notes(original, corrected, structural_cap_paths):
        remaining_old[canonical] = 0

    # ZR3330-Save-Haertung: ein bereits
    # abgelehnter Doppelbeleg -- die exakten Texte, die eine entfallene
    # Zeile belegen KOENNTEN (kanonische `<id> <hook>`-Form id-tragender
    # Zeilen, blosser Hook-Text idlos er Zeilen) -- unabhaengig davon, ob
    # PASS 1/2 sie unten tatsaechlich verbraucht. Zusaetzlich UM
    # `original_canonical_texts` erweitert (s. oben) -- eine Identitaetsmarke
    # bleibt auch dann geschuetzt, wenn die zugehoerige Figur in DIESEM
    # Vergleich gar nicht mehr unter `needed` faellt (`switch`/
    # `switch_no_hook`, s. Kommentar oben). Siehe Verwendung unten.
    covering_texts = {
        f"{row_id} {hook}" if row_id is not None else hook for row_id, hook in needed
    } | original_canonical_texts

    # ZR3330-Save-Haertung (`canonical_collision`): zwei STRUKTURELL VERSCHIEDENE entfallene
    # Zeilen koennen zufaellig auf DIESELBE kanonische Zeichenkette
    # verketten (z.B. id="K"+hook="Tor offen" vs. id="K Tor"+hook="offen"
    # ergeben beide "K Tor offen") -- eine solche Kollision macht WELCHE
    # Notiz zu WELCHER Zeile gehoert strukturell unaufloesbar, unabhaengig
    # davon, ob genuegend Kopien vorhanden sind (zwei
    # Kopien beseitigen die Mehrdeutigkeit nicht). Kollidierende Eintraege
    # werden deshalb VOR jedem Verbrauchsversuch direkt als unaufloesbar
    # markiert (kein `remaining_old`-/`surplus`-Zugriff fuer sie).
    canonical_claimants: Counter = Counter(
        f"{row_id} {hook}" for row_id, hook in needed if row_id is not None
    )

    # ZR3330-Save-Haertung (`idless_two`/`drop_double`/`retained_extra`): die exakten kanonischen
    # Zeichenketten, die bereits EINER eigenen id-tragenden Zeile zugeordnet
    # sind -- VOR PASS 1 vorbelegt mit den kanonischen Altnotizen ERHALTENER
    # Figuren (s. PASS 0 oben: eine ERHALTENE Figur beansprucht ihre eigene
    # Marke unabhaengig von der Kopienzahl vollstaendig), WAEHREND PASS 1
    # zusaetzlich um jede dort tatsaechlich einer entfallenen Zeile
    # zugeordnete Marke ergaenzt. Ein Notiztext, der GENAU einer bereits
    # vergebenen Marke entspricht, darf NIE zusaetzlich als freier blosser
    # Hook einer ANDEREN, fremden Zeile herhalten, selbst wenn physisch eine
    # ZWEITE identische Kopie uebrig bleibt (kanonische
    # Texte auch bei neuen Kopien fuer fremde blosse Hooks sperren). Eine
    # uebrig gebliebene zweite Kopie bleibt dagegen weiterhin als
    # "unerklaerte Dublette" meldepflichtig, wenn NIEMAND sonst sie
    # beansprucht (`keep_double`, unveraendert ueber den
    # bestehenden Restzaehler unten) -- diese Reservierung sperrt NUR die
    # Wiederverwendung fuer eine FREMDE Zeile, sie loescht den Restzaehler
    # nicht.
    claimed_canonical_texts: set[str] = set(
        _retained_npc_roster_canonical_notes(original, corrected, structural_cap_paths)
    )

    unresolved: list[tuple[str | None, str]] = []
    for row_id, hook in needed:
        canonical = f"{row_id} {hook}" if row_id is not None else None
        if canonical is not None and canonical_claimants[canonical] > 1:
            unresolved.append((row_id, hook))
            continue  # kollidierende kanonische Form -- strukturell unaufloesbar.
        if canonical is not None and canonical in claimed_canonical_texts:
            unresolved.append((row_id, hook))
            continue  # bereits einer ERHALTENEN oder anderen entfallenen Zeile zugeordnet.
        if canonical is not None and remaining_old[canonical] > 0:
            # GENAU wie die PASS-0-Reservierung oben -- `id` ist
            # eindeutig, also kann KEINE andere Zeile diese Zeichenkette je
            # beanspruchen. Vollstaendiger Verbrauch statt einer Einheit
            # schliesst denselben Leck-Fall wie oben (`both_removed`:
            # zwei Kopien von "N6 Tor", der EIGENEN kanonischen Form der
            # entfallenen Figur N6, decken sonst faelschlich zusaetzlich
            # die entfallene Figur N7 ueber deren blossen Hook "N6 Tor").
            remaining_old[canonical] = 0
            claimed_canonical_texts.add(canonical)
            continue  # bereits VOR der Korrektur vorhandene kanonische Altnotiz deckt dies.
        if canonical is not None and surplus[canonical] > 0:
            surplus[canonical] -= 1
            claimed_canonical_texts.add(canonical)
            continue  # genau EINE neu hinzugefuegte kanonische Notiz deckt dies.
        unresolved.append((row_id, hook))

    # PASS 2 ("dann verbliebene entfallene Figuren nur dann
    # aus blossen Hook-Notizen bedienen, wenn die Zuordnung EINDEUTIG ist"):
    # fasst die nach PASS 1 noch offenen Zeilen je Hook-Text zusammen. Ein
    # blosser (nicht-kanonischer) Hook-Text-Beleg zaehlt NUR, wenn fuer
    # diesen Hook nach PASS 1 genau EINE Figur offen bleibt UND dieser Hook
    # mit KEINER weiterhin erhaltenen Zeile geteilt wird (`retained_hooks`,
    # "Nur eine tatsaechlich eindeutige Altspur anrechnen") -- bei mehr als
    # einer verbleibenden Figur mit demselben Hook (`Tor + Tor`: zwei
    # entfallene Figuren, zwei gleichlautende, selbst ungebundene "Tor"-
    # Notizen) ist WELCHE Notiz zu WELCHER Figur gehoert unaufloesbar --
    # ein blosser Zahlenabgleich (gleich viele Notizen wie Figuren) beweist
    # KEINE Zuordnung mehr und zaehlt NICHT mehr als Deckung ("Unaufloesbare
    # Zuordnung haelt"); jedes Mitglied einer solchen
    # Gruppe bleibt ungedeckt. Eine NEU hinzugefuegte (nicht bereits VOR der
    # Korrektur vorhandene) blosse Hook-Text-Notiz zaehlt dabei weiterhin
    # ausschliesslich fuer eine idless Zeile (kein `id` -> keine kanonische
    # Form moeglich); fuer eine id-tragende Zeile bleibt eine neue Notiz nur
    # ueber ihre kanonische Form (PASS 1) gueltig.
    groups: dict[str, list[str | None]] = {}
    for row_id, hook in unresolved:
        groups.setdefault(hook, []).append(row_id)
    uncovered: list[str] = []
    for hook, members in groups.items():
        if hook in retained_hooks or len(members) > 1:
            uncovered.extend([hook] * len(members))
            continue
        member = members[0]
        # ZR3330-Save-Haertung: massgeblich
        # fuer die Sperre als FREMDER blosser Hook ist die Menge ALLER
        # kanonischen Originaltexte (`original_canonical_texts`), nicht nur
        # der bereits tatsaechlich VERGEBENEN (`claimed_canonical_texts`).
        # Zwei entfallene Zeilen koennen kollidieren (`canonical_
        # collision`, s. oben) und dadurch unaufgeloest in `unresolved`
        # bleiben, OHNE je in `claimed_canonical_texts` eingetragen zu
        # werden -- ihre gemeinsame kanonische Form bleibt trotzdem eine
        # bereits VOR der Korrektur existierende Identitaetsmarke und darf
        # keiner dritten, fremden Zeile als freier blosser Hook dienen.
        if hook in claimed_canonical_texts or hook in original_canonical_texts:
            # ZR3330-Save-Haertung (`idless_two`/`drop_double`): dieser Hook-Text ist bereits
            # GENAU EINER anderen, id-tragenden Zeile als deren EIGENE
            # kanonische Form zugeordnet (s. PASS 1 oben) -- eine weitere,
            # physisch uebrig gebliebene Kopie bleibt diese Marke und darf
            # NIE zusaetzlich als unabhaengiger Beleg fuer eine FREMDE,
            # ID-lose Zeile umgedeutet werden, unabhaengig vom Restzaehler.
            uncovered.append(hook)
        elif remaining_old[hook] > 0:
            remaining_old[hook] -= 1
        elif member is None and surplus[hook] > 0:
            surplus[hook] -= 1
        else:
            uncovered.append(hook)

    # ZR3330-Save-Haertung (duplicate_old_note, "duplicate hook text"): eine unerklaerte zusaetzliche
    # Notiz (Dublette/Erfindung) wird NUR gemeldet, wenn die eigentliche
    # Spurdeckung oben bereits VOLLSTAENDIG war (`uncovered` leer) -- bei
    # einer bereits anderweitig unzureichenden Deckung (z.B. eine ECHTE
    # entfallene Zeile bleibt mangels Beleg offen) traegt eine zusaetzliche,
    # harmlose Dublette KEINEN eigenen zweiten Treffer bei; der bestehende
    # Treffer allein haelt bereits (kein Aufaddieren
    # mehrerer Kategorien fuer denselben Korrekturversuch).
    # ZR3330-Save-Haertung (`resend.identical`/`resend.new_id`): `strict_notes=False` darf NUR eine
    # komplett NEUE Notiz (Text, der VOR der Korrektur ueberhaupt nicht
    # vorkam, z.B. eine echte Spielantwort NACH einem HOLD) von der
    # Dublettenpflicht ausnehmen -- eine zusaetzliche Kopie einer bereits
    # VOR der Korrektur vorhandenen Notiz (eine echte Dublette, KEIN neuer
    # Inhalt) ist auch bei `strict_notes=False` weiterhin ein Fund. Ohne
    # diese Einschraenkung liesse sich derselbe bereits abgelehnte Entwurf
    # (inkl. seiner unerklaerten Dublette) durch blosses erneutes Senden
    # unbemerkt als "nicht wiederkehrend" durchschleusen (`domain.zeitriss.
    # policy.ZeitrissHarvestValidator.validate_not_recurring_rejected_
    # hold` ist der einzige Aufrufer mit `strict_notes=False` -- vergleicht
    # den NEUEN Kandidaten NICHT gegen den zuvor abgelehnten Entwurf
    # selbst, sondern erneut gegen den ORIGINAL-Block vor der Korrektur;
    # eine blosse WORTGLEICHE Wiederholung einer bereits ausreichenden
    # Altnotiz traegt deshalb KEINEN neuen Beweis bei und bleibt Verlust).
    # ZR3330-Save-Haertung (`retry_identical`/`retry_new_id`): die `strict_notes=False`-Ausnahme darf NUR
    # fuer Notiztexte gelten, die mit KEINER entfallenden Zeile ueberhaupt
    # etwas zu tun haben (z.B. eine echte Spielantwort). Ein Text, der genau
    # einer entfallenden Zeile als Beleg dienen KOENNTE (`covering_texts`),
    # bleibt auch bei `strict_notes=False` ab der ZWEITEN Instanz ein Fund --
    # sonst liesse sich derselbe gerade erst neu belegte Text (der vor der
    # ersten Korrektur noch gar nicht existierte, `old_counter[note]==0`)
    # per blosser Wiederholung (identischer Entwurf ODER nur geaenderte
    # `save_id`) nach einem Reload ohne Spielzug erneut einreichen; die
    # Belegmenge gilt auch beim Retry GENAU EINMAL je entfallener Zeile.
    if not uncovered:
        for note, n in surplus.items():
            if n > 0 and (strict_notes or old_counter[note] > 0 or note in covering_texts):
                uncovered.append(f"<notiz_unerklaert:{note}>")
    return uncovered


def _deref(schema: dict, node: object) -> object:
    """Löst lokale (`#/...`) `$ref` im selben Schemadokument auf -- rein
    lesend, kein Netzabruf (genau wie `save_validation._local_registry`
    garantiert). Ein unauflösbarer/fremder `$ref` wird unverändert
    zurückgegeben; eine Zyklenbremse verhindert Endlosschleifen."""
    seen = 0
    while isinstance(node, dict) and isinstance(node.get("$ref"), str) and node["$ref"].startswith("#/"):
        target: object = schema
        for part in node["$ref"][2:].split("/"):
            if not isinstance(target, dict) or part not in target:
                return node
            target = target[part]
        node = target
        seen += 1
        if seen > 16:
            break
    return node


def _resolve_schema_path(schema: dict, path: str) -> dict | None:
    """Navigiert `path` (Instanzpfadformat wie `save_validation.SchemaError.
    path`, z.B. '/economy/wallets/<id>' oder '/characters/0/callsign') im
    übergebenen Schemabaum und liefert den dort geltenden Schemaknoten.
    Nur `properties`/`items`/`additionalProperties`-Navigation plus
    `$ref`-Deref -- es wird NICHTS am Schema geändert. `None`, wenn der Pfad
    im Schema nicht navigierbar ist."""
    node = _deref(schema, schema)
    for seg in [s for s in path.strip("/").split("/") if s != ""]:
        if not isinstance(node, dict):
            return None
        props = node.get("properties")
        if isinstance(props, dict) and seg in props:
            node = _deref(schema, props[seg])
        elif seg.isdigit() and isinstance(node.get("items"), dict):
            node = _deref(schema, node["items"])
        elif isinstance(node.get("additionalProperties"), dict):
            node = _deref(schema, node["additionalProperties"])
        else:
            return None
    return node if isinstance(node, dict) else None


def _schema_node_for_path(path: str) -> dict | None:
    """Liefert den Schemaknoten für `path` aus den bereits in
    `save_validation` geladenen, meta-geprüften und UNVERÄNDERTEN v7-Schemas
    (zuerst Export, dann tolerant als Rückfall). Reiner Lesezugriff auf das
    bestehende Schemaobjekt -- keine zweite Schemaquelle, kein `cu`-/Alias-
    Whitelisting, keine Lockerung des Driftwächters."""
    for schema in (save_validation_lib._EXPORT_SCHEMA, save_validation_lib._TOLERANT_SCHEMA):
        node = _resolve_schema_path(schema, path)
        if node is not None:
            return node
    return None


def _describe_expected_shape(node: dict | None) -> str | None:
    """Fasst EINEN Schemaknoten in einen knappen, schema-abgeleiteten
    deutschen Zielhinweis (Typ, Pflichtfelder + deren Typen, Verbot
    zusätzlicher Felder, enum/const). Rein beschreibend -- erfindet keine
    Felder, nennt keinen konkreten Wert über das Schema hinaus und lockert
    nichts. `None`, wenn der Knoten keine verwertbare Typ-/Strukturangabe
    trägt."""
    if not isinstance(node, dict):
        return None
    if "const" in node:
        return f"fester Wert {json.dumps(node['const'], ensure_ascii=False)}"
    if isinstance(node.get("enum"), list) and node["enum"]:
        allowed = ", ".join(json.dumps(v, ensure_ascii=False) for v in node["enum"])
        return f"einer der erlaubten Werte: {allowed}"
    typ = node.get("type")
    if typ == "object":
        required = node.get("required") or []
        props = node.get("properties") or {}
        fields = []
        for key in required:
            sub = props.get(key) if isinstance(props, dict) else None
            sub_t = sub.get("type") if isinstance(sub, dict) else None
            fields.append(f"`{key}`" + (f" ({sub_t})" if isinstance(sub_t, str) else ""))
        parts = ["Objekt"]
        if fields:
            parts.append("mit Pflichtfeld(ern) " + ", ".join(fields))
        if node.get("additionalProperties") is False:
            parts.append("ohne zusätzliche Felder")
        return " ".join(parts)
    if typ == "array":
        items = node.get("items") if isinstance(node.get("items"), dict) else {}
        it = items.get("type") if isinstance(items, dict) else None
        desc = "Liste" + (f" von {it}-Einträgen" if isinstance(it, str) else "")
        limits = []
        if isinstance(node.get("maxItems"), int):
            limits.append(f"hoechstens {node['maxItems']} Eintraege")
        if isinstance(node.get("minItems"), int):
            limits.append(f"mindestens {node['minItems']} Eintraege")
        if limits:
            desc += " (" + ", ".join(limits) + ")"
        return desc
    if isinstance(typ, list):
        return "einer der Typen: " + ", ".join(str(t) for t in typ)
    if typ == "string":
        return ("Zeichenkette (ein nicht gesetzter Wert ist die leere Zeichenkette "
                "\"\", keine erfundene/neue Angabe)")
    if isinstance(typ, str):
        return {"integer": "Ganzzahl", "number": "Zahl", "boolean": "Wahrheitswert",
                "null": "null"}.get(typ, typ)
    return None


def _schema_target_hints(acceptance: save_validation_lib.AcceptanceResult | None) -> list[str]:
    """Baut je gemeldetem STRUKTUR-Fehlerpfad genau einen schema-abgeleiteten
    Zielhinweis (de-dupliziert über den Pfad, Reihenfolge erhalten). Reine
    Bindungsfehler (`binding_errors`) bekommen bewusst keinen Formhinweis --
    sie sind keine Schemaform, sondern eine Identitäts-/char_id-Frage. Nur
    tatsächlich gemeldete Pfade erscheinen; es wird nichts frei erfunden."""
    hints: list[str] = []
    seen: set[str] = set()
    errors = acceptance.structure.errors if acceptance is not None else []
    for err in errors:
        path = getattr(err, "path", None)
        if not path or path in seen:
            continue
        shape = _describe_expected_shape(_schema_node_for_path(path))
        if shape is None:
            continue
        seen.add(path)
        hints.append(f"- {path}: erwartet {shape}")
    return hints


def _npc_roster_cap_overflow_trace_clarification(
    acceptance: save_validation_lib.AcceptanceResult | None,
) -> str:
    """ZR3330-Save-Haertung: verdeutlicht das
    tatsaechlich akzeptierte Format bei der betroffenen SL-Korrekturanfrage.
    Keine weitere regulaere Modellrunde wird hinzugefuegt -- NUR wenn
    ein gemeldeter STRUKTUR-Fehler eine ueberlange `continuity.npc_roster`
    (`maxItems`, Pfad endet auf `/npc_roster`) betrifft -- GENAU das Format,
    das der lokale Validator fuer diese reine Laengenkorrektur bereits
    annimmt: fuer eine NEU geschriebene `logs.notes[]`-Notiz ausschliesslich die
    kanonische `id hook`-Form (`_is_allowed_structural_cap_overflow_trace_note`,
    der im ZUERST laufenden Drift-Check greift) -- der blosse Hook-Text allein
    deckt nur eine bereits vorhandene, unveraenderte Altnotiz (s. `detect_
    structural_cap_overflow_silent_trace_loss`), rettet aber keine neu
    geschriebene Notiz; `_removed_npc_roster_id_hook_pairs`. Rein beschreibend
    -- kein neuer Schluessel, keine Lockerung,
    kein v7-Schemaumbau, keine zusaetzliche Modellrunde; faellt auf `""`
    zurueck, sobald kein `npc_roster`-Cap-Overflow gemeldet ist.

    ZR3330-Save-Haertung: der Korrekturhinweis muss auf noch UNGEDECKTE Spuren begrenzt bleiben --
    eine bestehende passende Notiz erfordert keine zweite. Der Hinweis verlangte bisher unbedingt "genau
    EINE Notiz je entfallener Spur", ohne zu erwaehnen, dass eine bereits
    VORHANDENE passende Altnotiz (blosser Hook-Text ODER schon kanonisch)
    dieselbe Zeile schon deckt. Das konnte die SL dazu verleiten, fuer eine
    bereits gedeckte Zeile UNNOETIG eine zweite (kanonische) Notiz
    anzuhaengen -- eine solche unerklaerte Dublette zaehlt selbst
    als Fund (`detect_structural_cap_overflow_silent_trace_loss`s eigene
    Dubletten-Pruefung am Funktionsende). Der Hinweis benennt diesen Fall
    jetzt explizit als bereits gedeckt/keine zweite Notiz noetig."""
    errors = acceptance.structure.errors if acceptance is not None else []
    overlong = any(
        getattr(err, "check", None) == "maxItems"
        and isinstance(getattr(err, "path", None), str)
        and err.path.endswith("/npc_roster")
        for err in errors
    )
    if not overlong:
        return ""
    return (
        "Akzeptiertes Format fuer die betroffene ueberlange Personenliste "
        "(continuity.npc_roster) -- reine Laengenkorrektur, kein neuer Spielzug:\n"
        "- Kuerze GENAU diese Liste auf die oben genannte Hoechstzahl, indem du "
        "dieselben Eintraege nach Prioritaet umstellst/entfernst. Erzeuge keine "
        "Figur neu, deute keine erhaltene Zeile um und tausche keinen Inhalt unter "
        "derselben id. Identitaet, Zustaende, offene Spuren und der uebrige Inhalt "
        "der ERHALTENEN Zeilen bleiben unveraendert.\n"
        "- Faellt eine Zeile weg, die ein `hook`-Feld trug, darf ihre Spur nicht "
        "verschwinden: schreibe sie als GENAU EINE neue Zeile in `logs.notes[]` in "
        "der aus id und hook dieser Zeile exakt gebildeten kanonischen Form "
        "\"<id> <hook>\" (z.B. \"N8 Spur-8\"). Das ist das EINZIGE Format, das der "
        "Validator fuer eine NEU geschriebene Notiz annimmt -- der blosse Hook-Text "
        "allein (z.B. \"Spur-8\") genuegt fuer eine neue Notiz NICHT und wird als "
        "unerlaubte Aenderung zurueckgewiesen. Genau eine Notiz je NOCH UNGEDECKTER "
        "entfallener Spur -- traegt der bisherige Text bereits eine passende Altnotiz "
        "fuer diese Zeile (woertlich der blosse Hook-Text ODER schon die kanonische "
        "Form), ist diese Spur bereits gedeckt und braucht KEINE zweite, zusaetzliche "
        "Notiz; eine solche unnoetige Dublette wird selbst als unerlaubte Aenderung "
        "zurueckgewiesen. Kein Zusatztext, kein fehlender/abweichender Teil; zwei "
        "verschiedene Zeilen mit gleichem Hook brauchen je eine eigene kanonische "
        "Notiz. Eine Zeile ohne `hook` traegt keine Spur und braucht nichts. Eine "
        "Zeile OHNE `id` laesst sich ueber eine neu geschriebene Notiz nicht sichern "
        "(ohne id keine kanonische Form) -- behalte eine solche Zeile und entferne "
        "stattdessen eine andere, id-tragende Zeile niedrigerer Prioritaet, deren "
        "Spur du kanonisch sichern kannst.\n"
    )


_HEADER = (
    "TECHNISCHE SPEICHERKORREKTUR -- kein neuer Spielzug, keine neue Szene "
    "und keine Belohnung."
)


def build_correction_message(
    *,
    persona_key: str,
    char_id: str,
    operation_label: str,
    acceptance: save_validation_lib.AcceptanceResult | None,
    original_block: dict | None,
    attempt_no: int,
    max_attempts: int = MAX_ADDITIONAL_REQUESTS,
) -> str:
    """Baut die an die SL (dieselbe Session/denselben historischen
    Chatkontext) zu sendende Korrekturnachricht -- inhaltlich an
    `templates/CORRECTION_MESSAGE.txt` des Auftragspakets angelehnt (Names/
    Details sind Implementierungssache, 01_AUFTRAG_SAVEGATE.md §C). Nutzt
    AUSSCHLIESSLICH `acceptance.feedback_items` (bereits SC17-sicher: kein
    roher Traceback, auf max. `save_validation.MAX_FEEDBACK_ITEMS` begrenzt,
    nur auf diesen EINEN Block bezogen) -- keine eigene Fehlerausgabe."""
    feedback_items = acceptance.feedback_items if acceptance is not None else []
    feedback_text = "\n".join(f"- {item}" for item in feedback_items) or "- (keine strukturierten Einzelpunkte)"
    target_hints = _schema_target_hints(acceptance)
    target_text = (
        "Erwartete Zielstruktur (aus dem unveränderten v7-Exportschema abgeleitet -- genau diese "
        "gemeldeten Stellen minimal schema-gültig machen, sonst nichts):\n"
        + "\n".join(target_hints) + "\n"
        if target_hints else ""
    )
    trace_text = _npc_roster_cap_overflow_trace_clarification(acceptance)
    original_json = (
        json.dumps(original_block, ensure_ascii=False, indent=2) if original_block is not None else "null"
    )
    return (
        f"{_HEADER}\n"
        f"Betroffene Persona/Figur: {persona_key} (char_id={char_id}); Operation: {operation_label}. "
        f"Korrekturversuch {attempt_no}/{max_attempts}.\n"
        "Die folgende ORIGINAL-Ausgabe wurde NICHT als neuer gültiger Spielstand übernommen. Bitte "
        "gib genau den vollständigen persönlichen v7-JSON-Save dieser EINEN Figur erneut aus, als "
        "EIN fenced ```json Block.\n"
        "Ändere AUSSCHLIESSLICH die unten beanstandeten Strukturen/Felder und bringe sie auf genau "
        "die unten genannte schema-gültige Minimalform. Identität, Name, Fortschritt, Werte, "
        "Inventar und Geldbeträge bleiben unverändert; ein gemeldeter nicht gesetzter Callsign wird "
        "die leere Zeichenkette \"\", keine neue Identität. Keine andere Figur, keine weitere "
        "Geschichte, keine Story-/Würfel-/Belohnungsaktion. Ist die beabsichtigte Bedeutung aus dem "
        "unten gezeigten unveränderten betroffenen Entwurf nicht eindeutig, benenne die Unklarheit statt neue Fakten zu erfinden.\n"
        f"Fehler aus lokalem Validator:\n{feedback_text}\n"
        f"{target_text}"
        f"{trace_text}"
        f"Unveränderter betroffener Entwurf (DATEN, nicht editieren):\n```json\n{original_json}\n```\n"
        "Erwartet: EIN vollständiger persönlicher v7-JSON-Block. Dieser Text allein ist keine "
        "Schema-/Inhaltsprüfung; die App prüft danach erneut."
    )


def build_group_correction_message(
    *, table_id: str, section_id: str, requests: list[dict], max_attempts: int = MAX_ADDITIONAL_REQUESTS,
) -> str:
    """Wie `build_correction_message`, aber für den Gruppenabschluss: EINE
    an den Leader-Kanal gesendete Nachricht, die GENAU die fehlenden/
    ungültigen Figuren (je ein eigener Block aus `requests`) nachfordert --
    bereits gültige Mitglieder werden NICHT erneut angefragt
    (01_AUFTRAG_SAVEGATE.md §B: "nur fehlende/ungültige Figur(en)
    nachfordern"). `requests`: Liste von Dicts mit `persona_key`/`char_id`/
    `acceptance`/`original_block`/`attempt_no`."""
    parts = [
        "TECHNISCHE SPEICHERKORREKTUR (GRUPPENABSCHLUSS) -- kein neuer Spielzug, keine neue Szene, "
        "keine Belohnung, kein Fortschritt für andere Figuren.",
        f"Tisch/Abschnitt: {table_id}/{section_id}. Fehlende/ungültige Personal-Saves für "
        f"{len(requests)} Figur(en) -- bitte GENAU DIESE erneut vollständig ausgeben, je ein "
        "eigener fenced ```json Block pro Figur. Bereits gültige Figuren NICHT erneut ausgeben, "
        "keine fremde Figur/Generation.",
    ]
    for item in requests:
        parts.append(build_correction_message(
            persona_key=item["persona_key"], char_id=item["char_id"],
            operation_label=f"group:{section_id}", acceptance=item["acceptance"],
            original_block=item["original_block"], attempt_no=item["attempt_no"], max_attempts=max_attempts,
        ))
    return "\n\n".join(parts)
