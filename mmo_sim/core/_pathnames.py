#!/usr/bin/env python3
"""
mmo_sim/core/_pathnames.py — Laengensicherer Dateiname (ENAMETOOLONG-Fix
20261218, REWORK r2). Reines Leaf-Modul OHNE schwere Produktabhaengigkeiten
(nur `hashlib`/`json`) — bewusst getrennt von `store.py`, damit
`population_backup.py` (vermeidet absichtlich einen `store`-Import, s.
dessen `_table_status`-Docstring) diese Benamungslogik GENAUSO importieren
kann wie `store.py` selbst, OHNE die Importkante zu verletzen.

Mehrere Aufrufer (`store.py`, `save_correction.py`, `save_compatibility.py`,
`recovery_ops.py`, `population_backup.py`, `lab/cli.py`) bauen Dateinamen
direkt aus vollen fachlichen Identitaeten (table_id/section_id/char_id/
repair_key). Bei einem realen Fuenfertisch ueberschreiten diese Namen (bis
zu ~374 Byte, belegt ueber den Offline-Zeugen `reproduce_section_path.py`)
`NAME_MAX=255` (ext4) — `Path.exists()`/`.touch()`/`admission.
_atomic_write_json`/`Path.write_text` werfen dann `OSError(ENAMETOOLONG)`.

`store.py` importiert `bounded_filename`/`resolve_for_read`/`table_json_name`
von hier und re-exportiert sie unveraendert (`from ._pathnames import ...`) —
bestehender Aufrufcode (`store.bounded_filename(...)`) bleibt bytegleich
funktionsfaehig, kein Breaking-Change an der bisherigen Oberflaeche."""
from __future__ import annotations

import hashlib
import json


def _safe_component(value: str) -> str:
    return value.replace("/", "_")


# Budget-Begruendung: `admission._atomic_write_json` haengt beim Schreiben
# bis zu 21 Byte Temp-Suffix an (".tmp-" + bis zu 7-stellige PID + "-" + 8
# Hex-Zeichen = 5+7+1+8=21 Byte); `Table.persist()` schreibt dagegen direkt
# per `write_text` OHNE Temp-Suffix (reales Limit dort: 255 Byte). Mit 34
# Byte zusaetzlicher Sicherheitsreserve (UTF-8-Mehrbytezeichen in table_id/
# char_id, kuenftig evtl. laengere Suffixe) ergibt sich eine konservative
# Schwelle von 255-21-34=200 Byte fuer den NATUERLICHEN Namen (inkl.
# Dateisuffix, OHNE Temp-Suffix) -- deutlich unter dem realen Limit, aber
# grosszuegig genug, dass JEDE bestehende kurze Datei (Marker/Zaehler/
# Record/Cache/Tisch) unveraendert denselben Namen behaelt.
_NATURAL_NAME_MAX_BYTES = 200


def legacy_natural_filename(*, natural_stem: str, suffix: str) -> str:
    """Der Name, den der ALTE Code (`stem.replace('/', '_') + suffix`, OHNE
    jede Laengenbegrenzung) fuer `natural_stem`/`suffix` geschrieben haette.
    Reine Berechnung, kein Dateisystemzugriff -- wird von `bounded_filename`
    selbst (kurzer Zweig) UND vom Kompat-Fenster-Fallback `resolve_for_read`
    unten genutzt, damit beide Stellen GARANTIERT dieselbe Formel teilen."""
    return f"{_safe_component(natural_stem)}{suffix}"


def bounded_filename(*, kind: str, identity: tuple[str, ...], natural_stem: str, suffix: str) -> str:
    """Laengensicherer, deterministischer Dateiname fuer einen Builder, der
    volle fachliche Identitaeten (table_id/section_id/char_id/repair_key)
    direkt in EINE Dateinamenskomponente steckt. Gemeinsamer Home-Helfer fuer
    `store.py`/`save_correction.py`/`save_compatibility.py`/
    `recovery_ops.py`/`population_backup.py`/`lab/cli.py` -- KEINE
    duplizierte Logik je Aufrufer.

    Passt der NATUERLICHE Name (`natural_stem` mit `/`->`_` entschaerft via
    `legacy_natural_filename`) UTF-8-byte-sicher unter
    `_NATURAL_NAME_MAX_BYTES`, wird er UNVERAENDERT zurueckgegeben --
    Rueckwaertskompatibilitaet: bestehende KURZE Marker/Zaehler/Records/
    Caches/Tische bleiben exakt auffindbar. Fuer eine zu lange Identitaet
    gab es VORHER nie einen gueltigen natuerlichen Pfad, DEN DER ALTE
    `_atomic_write_json`-SCHREIBWEG je angelegt haette (die Anlage warf
    sofort `ENAMETOOLONG` auf dem Temp-Pfad, sobald natural>234 Byte) --
    ABER `Table.persist()` schreibt OHNE Temp-Suffix direkt per
    `write_text` (reales Altlimit dort: 255 Byte, nicht 234) — fuer das
    Fenster `(200, 255]` KANN es deshalb bereits bestehende Alt-Dateien
    geben (s. `resolve_for_read` unten, REWORK r2 Befund 1/2).

    Sonst wird ein deterministischer Digest-Name geliefert: `kind` plus
    SHA256 ueber `(kind,) + identity`. `identity` sind die ROHEN Felder VOR
    jeder `/`->`_`-Ersetzung (kanonisch kodiert via `json.dumps(...,
    ensure_ascii=True)`), NICHT der bereits entschaerfte Name -- das haelt
    `a/b` und `a_b` auseinander (sonst wuerden zwei verschiedene Identitaeten
    denselben entschaerften Namen UND denselben Digest teilen). `kind`
    unterscheidet die Datensatzart (z.B. `group_open_round` vs.
    `group_round_counter`) -- zwei Datensatzarten mit identischer `identity`
    erhalten dadurch GARANTIERT verschiedene Digest-Namen, kein gemeinsamer
    Namensraum.

    Die vollen Identitaeten bleiben in JEDEM Fall im JSON-PAYLOAD der
    jeweiligen Datei -- dieser Dateiname/Digest ERSETZT KEINE inhaltliche
    Pruefung (bestehende Provenienz-Checks der Aufrufer bleiben scharf)."""
    natural_name = legacy_natural_filename(natural_stem=natural_stem, suffix=suffix)
    if len(natural_name.encode("utf-8")) <= _NATURAL_NAME_MAX_BYTES:
        return natural_name
    canonical = json.dumps([kind, *identity], ensure_ascii=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"{kind}-{digest}{suffix}"


def resolve_for_read(directory, *, kind: str, identity: tuple[str, ...], natural_stem: str, suffix: str):
    """REWORK r2, Befund 1 (Kompat-Fenster `(200, 255]` Byte): liefert den
    fuer einen LESENDEN Zugriff zu verwendenden Pfad unter `directory`.

    Schreibende Zugriffe bleiben IMMER beim neuen Schema (`bounded_filename`,
    natural<=200 sonst Digest) -- diese Funktion aendert NICHTS am
    Schreibverhalten, sie wird NUR an Lesestellen genutzt.

    Ablauf (deterministisch, KEIN `mkdir`/KEIN Rename/KEIN Write):
      1. Existiert der neue bounded-Pfad? -> den nehmen (Normalfall).
      2. Sonst: ist der ALTE natuerliche Name (`legacy_natural_filename`)
         hoechstens `255` UTF-8-Byte lang (das physische `NAME_MAX`-Limit,
         NICHT die 200-Byte-Schreibschwelle) UND existiert er tatsaechlich
         unter `directory`? -> den nehmen (ein bereits VOR diesem Fix unter
         dem alten Schema erfolgreich geschriebener Marker im Fenster
         `(200, 255]` -- z.B. `Table.persist()` ohne Temp-Suffix-Overhead,
         oder ein `_atomic_write_json`-Schreiber im engeren Fenster
         `(200, 234]` -- wird dadurch GEFUNDEN statt faelschlich als
         'nicht vorhanden' behandelt, s. Invarianten 3/5 der Fix-Spec).
      3. Sonst: den bounded-Pfad zurueckgeben (auch wenn er noch nicht
         existiert -- das ist exakt das Verhalten, das ein Aufrufer ohne
         Fallback ohnehin bekommen haette: 'nicht vorhanden', ein
         nachfolgender Write landet konsistent auf dem neuen Schema).

    Die Laengenpruefung VOR jedem `exists()`-Aufruf auf dem legacy-Pfad ist
    zwingend -- sonst wuerde das Probing selbst fuer eine Identitaet >255
    Byte erneut `OSError(ENAMETOOLONG)` werfen (derselbe Fehler, den dieser
    Fix beheben soll, nur verlagert in die Fallback-Pruefung selbst)."""
    bounded_name = bounded_filename(kind=kind, identity=identity, natural_stem=natural_stem, suffix=suffix)
    bounded_path = directory / bounded_name
    if bounded_path.exists():
        return bounded_path
    legacy_name = legacy_natural_filename(natural_stem=natural_stem, suffix=suffix)
    if legacy_name != bounded_name and len(legacy_name.encode("utf-8")) <= 255:
        legacy_path = directory / legacy_name
        if legacy_path.exists():
            return legacy_path
    return bounded_path


class AmbiguousLegacyStateError(RuntimeError):
    """Finding 3 (Nachzug r4, Grenzfall "bereits vorhandene Doppelbestaende"):
    fuer EINE Identitaet existieren gleichzeitig ein bounded- UND ein legacy-
    natuerlicher Pfad -- ein bereits eingetretener Widerspruch, den
    `resolve_for_mutation` NICHT selbst aufloest (keine Loeschung auf
    Verdacht, kein stilles Bevorzugen einer Seite). Der Aufrufer MUSS halten:
    keine Mutation, beide Belege bleiben unangetastet, kein Folge-Send."""

    def __init__(self, bounded_path, legacy_path):
        super().__init__(
            f"widerspruechlicher Altbestand fuer dieselbe Identitaet: "
            f"{bounded_path} UND {legacy_path} existieren gleichzeitig."
        )
        self.bounded_path = bounded_path
        self.legacy_path = legacy_path


def resolve_for_mutation(directory, *, kind: str, identity: tuple[str, ...], natural_stem: str, suffix: str):
    """Finding 3 (Nachzug r4): Pfadaufloesung fuer SCHREIBENDE/LOESCHENDE
    Zugriffe (Write/Update/Delete) derselben vier Kernfamilien, die
    `resolve_for_read` fuer LESENDE Zugriffe bereits bedient. `bounded_
    filename` allein (der bisherige Schreibweg) erzeugt fuer eine Identitaet
    im Kompat-Fenster `(200, 255]` Byte IMMER den Digest-Namen -- existierte
    dort bereits ein VOR diesem Fix natuerlich benannter Altbestand, entstand
    dadurch ein ZWEITER lebender Stand aus EINER Altdatei (Loeschen/Scans
    trafen danach nur noch eine der beiden, s. Fix-Spec Finding 3). Diese
    Funktion schreibt stattdessen GENAU DEN bereits bestehenden Altbestand
    fort, solange kein bounded-Pfad existiert -- kein zweiter Stand entsteht.

    Reihenfolge (deterministisch, KEIN Write/Delete/Rename selbst):
      1. Existiert der bounded-Pfad? -> den nehmen (Normalfall, auch fuer
         einen bereits NACH diesem Fix migrierten Bestand).
      2. Sonst: existiert der Legacy-Pfad (<=255 Byte, != bounded)? -> GENAU
         diesen fortschreiben (kein neuer Digest-Name neben einem noch
         lebenden Altbestand).
      3. Sonst: den bounded-Pfad liefern (echte Erstanlage).

    Existieren SCHRITT 1 und 2 gleichzeitig (ein bereits eingetretener
    Widerspruch -- z.B. aus einem fruehereren Lauf ohne diesen Fix), haelt
    `AmbiguousLegacyStateError` die Mutation an, OHNE eine der beiden
    Dateien anzufassen -- kein stilles Bevorzugen, keine Loeschung."""
    bounded_name = bounded_filename(kind=kind, identity=identity, natural_stem=natural_stem, suffix=suffix)
    bounded_path = directory / bounded_name
    legacy_name = legacy_natural_filename(natural_stem=natural_stem, suffix=suffix)
    legacy_path = None
    if legacy_name != bounded_name and len(legacy_name.encode("utf-8")) <= 255:
        legacy_path = directory / legacy_name
    bounded_exists = bounded_path.exists()
    legacy_exists = legacy_path is not None and legacy_path.exists()
    if bounded_exists and legacy_exists:
        raise AmbiguousLegacyStateError(bounded_path, legacy_path)
    if legacy_exists:
        return legacy_path
    return bounded_path


def table_json_name(table_id: str) -> str:
    """REWORK r2, Befund 2: gemeinsamer Dateiname fuer `tables/<table_id>.
    json` -- `Table._path`/`Table.load`/die Resume-Kandidatensuche in
    `create_table_from_offer_log` (alle `store.py`), der Status-Reader in
    `population_backup._table_status` (vermeidet bewusst den `store`-
    Import) UND der `--resume-only-table`-Check in `lab/cli.py` MUESSEN
    sich auf GENAU denselben physischen Namen einigen. `table_id` wird in
    `core.lobby_flow.py` u.a. als `'lobby-' + '-'.join(sorted(members))`
    komponiert (kann Member-Namen enthalten) -- dieselbe Ueberlaengen-
    Klasse wie table_id/section_id/repair_key anderswo."""
    return bounded_filename(kind="table", identity=(table_id,), natural_stem=table_id, suffix=".json")
