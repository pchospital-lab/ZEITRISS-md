#!/usr/bin/env python3
"""
mmo_sim/core/store.py — neutraler, serialisierter Publikations-Store.

Extrahiert aus `internal/qa/harness/lobby/rooms.py` (P1, 1326 Zeilen). Enthaelt
die Lobby-/Tisch-/Leader-only-Send-/Completion-Idempotenz-Mechanik UNVERAENDERT
in ihrem Ablauf (Guards, `__plan`/`__final`-Journal, `run_id`-Bindung,
Current-Save-Versionierung).

Auflage A1 (PLAN-CRITIC.md, BLOCKER): dieser Kern kennt WEDER `TABLE_MAX_SIZE=5`
NOCH v7-/char-id-Validierung als Modulkonstanten oder harte Checks. Beides ist
hier als injiziertes Policy-Objekt modelliert (`TableSizePolicy`,
`HarvestValidator`) — die konkreten ZEITRISS-Instanzen liefert
`domain/zeitriss/policy.py`. Ein neutraler Dummyfall ohne Char-ID darf hier
NICHT an einer generischen Spielklassenpflicht scheitern (A27).

Auflage A2 (BLOCKER): kein `__file__`-relativer Schema-/Fixture-Pfad-Patch mehr
— Persona-State-Zugriff laeuft ausschliesslich ueber eine vom Aufrufer
uebergebene `PersonaStateStore`-Instanz (siehe `core/persona_state.py`), deren
Schema-Pfad explizit konfiguriert wurde.

Auflage A5: `complete_section` hat KEIN Default fuer `today` mehr — ein
implizites, stehengelassenes Testdatum darf nie unbemerkt greifen.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from . import _section_completion_recovery
from ._json_values import json_values_equal as _json_values_equal
from .admission import read_table_decision, try_commit_table_decision
from .persona_state import PersonaStateStore, persona_state_write_targets
from .persona_state import jsonschema as _jsonschema

#: Fehlertypen, die beim Bilden/Validieren/Serialisieren eines frischen
#: Folgezustands VOR dem ersten Write entstehen koennen -- ein berechenbarer
#: Datenfehler an genau diesem einen Mitglied haelt den gesamten Abschnitt
#: kontrolliert, bevor irgendein Write stattfand (s. `_resume_and_harvest`
#: PASS 1). Reine Datentypfehler (`update_state`/`json.dumps`) plus, falls
#: ein echter Validator geladen ist, dessen eigene Fehlerklassen.
_PREPARATION_ERRORS: tuple[type[Exception], ...] = (TypeError, AttributeError, KeyError, ValueError, OSError)
if _jsonschema is not None:
    _PREPARATION_ERRORS += (_jsonschema.ValidationError, _jsonschema.SchemaError)

# K1/K1-Nachzug: additives Current-Save-Ref-Feld im Persona-State — traegt EIN
# JSON-OBJEKT {"run_id": <str>, "seq": <int>} (nicht eine bare Sequenznummer):
# die Sequenznummer referenziert current_saves/<pk>__versions/<seq>.json, die
# run_id bindet diese Referenz zusaetzlich an den Speicherbereich (run_dir).
_CURRENT_SAVE_REF_FIELD = "current_save_version"

_SECTION_ID_RE = re.compile(r"^[A-Za-z0-9_-]+\Z")


# ── Policy-Protokolle (A1) — Domaene injiziert Implementierung ─────────────────


class TableSizePolicy(Protocol):
    min_size: int
    max_size: int

    def validate_size(self, size: int) -> bool: ...


class HarvestValidator(Protocol):
    """Domaenenregel fuer die Save-Ernte. `core/store.py` kennt weder "v7" noch
    "char_id" — nur diese zwei Methoden."""

    def validate_block(self, block: dict, expected_id: str) -> bool: ...

    def validate_identity(self, state: dict, persona_key: str, expected_id: str) -> bool: ...


# ────────────── Laengensicherer Dateiname (ENAMETOOLONG-Fix 20261218) ──────
#
# REWORK r2: die Benamungslogik (`bounded_filename`/`resolve_for_read`/
# `table_json_name`) lebt jetzt im Leaf-Modul `_pathnames.py` (nur
# `hashlib`/`json`, keine schweren Deps) -- `population_backup.py` kann sie
# dadurch importieren, OHNE die dort bewusst vermiedene `store`-Importkante
# zu verletzen (s. `_pathnames.py`-Moduldocstring). `store.py` re-exportiert
# unveraendert, bestehender Aufrufcode (`store.bounded_filename(...)`,
# `save_correction.py`/`save_compatibility.py`/`recovery_ops.py`) bleibt
# bytegleich funktionsfaehig.
from ._pathnames import (  # noqa: E402
    _NATURAL_NAME_MAX_BYTES, AmbiguousLegacyStateError, _safe_component, bounded_filename,
    legacy_natural_filename, resolve_for_mutation, resolve_for_read, table_json_name,
)


# ── Chrononaut-Locks: gemeinsamer, dateibasierter Speicher ──────────────────


def _locks_path(run_dir: str | Path) -> Path:
    return Path(run_dir) / "locks.json"


def _read_locks(run_dir: str | Path) -> dict:
    p = _locks_path(run_dir)
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _write_locks(run_dir: str | Path, data: dict) -> None:
    _locks_path(run_dir).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ── Speicherbereichs-Identitaet: stabile run_id pro run_dir ─────────────────


def _run_id_path(run_dir: str | Path) -> Path:
    return Path(run_dir) / "run_id.json"


def _run_id(run_dir: str | Path) -> str:
    run_dir = Path(run_dir)
    p = _run_id_path(run_dir)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = None
        if isinstance(data, dict):
            rid = data.get("run_id")
            if isinstance(rid, str) and rid:
                return rid
    rid = uuid.uuid4().hex
    run_dir.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"run_id": rid}, ensure_ascii=False, indent=2), encoding="utf-8")
    return rid


# ── Gruppen-/Leader-Ableitung aus Offer-/Consent-Log ────────────────────────


@dataclass
class GroupDerivation:
    leader: str | None
    members: list[str]
    dissenters: dict[str, str]
    source_offer_id: str | None
    reason: str


def derive_group_and_leader(offer_log_events: list[dict]) -> GroupDerivation:
    offers: dict[str, dict] = {}
    order: list[str] = []
    dissenters: dict[str, str] = {}

    for ev in offer_log_events:
        if ev.get("type") == "offer":
            oid = ev["id"]
            offers[oid] = {
                "from": ev["from"],
                "wants": set(ev.get("wants") or []),
                "accepted": set(),
                "declined": set(),
            }
            order.append(oid)
        elif ev.get("type") == "consent":
            oid = ev.get("offer_id")
            if oid not in offers:
                continue
            frm = ev["from"]
            if ev.get("accept"):
                offers[oid]["accepted"].add(frm)
            else:
                offers[oid]["declined"].add(frm)
                dissenters[frm] = ev.get("reason", "(kein Grund angegeben)")

    for oid in order:
        o = offers[oid]
        complete = o["wants"].issubset(o["accepted"]) and o["declined"].isdisjoint(o["wants"])
        if complete:
            members = sorted({o["from"]} | o["wants"])
            return GroupDerivation(
                leader=o["from"], members=members, dissenters=dict(dissenters),
                source_offer_id=oid, reason=f"erste vollstaendig angenommene Offer '{oid}'",
            )

    return GroupDerivation(
        leader=None, members=[], dissenters=dict(dissenters),
        source_offer_id=None, reason="keine vollstaendig angenommene Offer im Log",
    )


class ChrononautLockedError(RuntimeError):
    pass


class TableSizeError(ValueError):
    pass


class LeaderOnlySendError(PermissionError):
    pass


class VisibilityError(PermissionError):
    pass


class TableClosedError(PermissionError):
    pass


class TablePendingError(TableClosedError):
    pass


# ── Lobby ────────────────────────────────────────────────────────────────────


class Lobby:
    """Persistente Lobby-Mitgliedschaft (JSON-Datei), kein Dauerprozess.

    `table_size_policy` (A1) bestimmt die zulaessige Tischgroesse — die Lobby
    selbst kennt keine Zahl."""

    def __init__(self, run_dir: str | Path, table_size_policy: TableSizePolicy):
        self.run_dir = Path(run_dir)
        self.table_size_policy = table_size_policy
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "tables").mkdir(exist_ok=True)
        (self.run_dir / "completion").mkdir(exist_ok=True)
        (self.run_dir / "current_saves").mkdir(exist_ok=True)
        self.run_id = _run_id(self.run_dir)
        self._path = self.run_dir / "lobby.json"
        self._messages_path = self.run_dir / "lobby_messages.json"
        if not self._path.exists():
            self._write({"members": []})
        if not self._locks_path().exists():
            _write_locks(self.run_dir, {})
        if not self._messages_path.exists():
            self._write_messages([])

    def _locks_path(self) -> Path:
        return _locks_path(self.run_dir)

    def _read(self) -> dict:
        return json.loads(self._path.read_text(encoding="utf-8"))

    def _write(self, data: dict) -> None:
        self._path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _read_messages(self) -> list[dict]:
        return json.loads(self._messages_path.read_text(encoding="utf-8"))["messages"]

    def _write_messages(self, data: list[dict]) -> None:
        self._messages_path.write_text(
            json.dumps({"messages": data}, ensure_ascii=False, indent=2), encoding="utf-8")

    def join(self, persona_key: str) -> None:
        data = self._read()
        if persona_key not in data["members"]:
            data["members"].append(persona_key)
            self._write(data)

    def members(self) -> list[str]:
        return list(self._read()["members"])

    def post_lobby_message(self, persona_key: str, text: str) -> dict:
        if persona_key not in self.members():
            raise VisibilityError(f"'{persona_key}' ist kein Lobby-Mitglied — kein Sende-Recht im Lobby-Kanal.")
        record = {"from": persona_key, "text": text}
        msgs = self._read_messages()
        msgs.append(record)
        self._write_messages(msgs)
        return record

    def lobby_messages(self, persona_key: str) -> list[dict]:
        if persona_key not in self.members():
            raise VisibilityError(f"'{persona_key}' ist kein Lobby-Mitglied — kein Lese-Recht im Lobby-Kanal.")
        return list(self._read_messages())

    def lock_chrononaut(self, chrononaut_id: str, table_id: str) -> None:
        locks = _read_locks(self.run_dir)
        held_by = locks.get(chrononaut_id)
        if held_by is not None and held_by != table_id:
            raise ChrononautLockedError(
                f"Chrononaut {chrononaut_id} ist bereits an Tisch {held_by} aktiv "
                f"(gleichzeitiger Fortschritt an zwei Tischen ist untersagt)."
            )
        locks[chrononaut_id] = table_id
        _write_locks(self.run_dir, locks)

    def release_chrononaut(self, chrononaut_id: str, expected_table_id: str) -> None:
        locks = _read_locks(self.run_dir)
        if locks.get(chrononaut_id) == expected_table_id:
            del locks[chrononaut_id]
            _write_locks(self.run_dir, locks)

    def is_locked(self, chrononaut_id: str) -> str | None:
        return _read_locks(self.run_dir).get(chrononaut_id)


# ── Table ────────────────────────────────────────────────────────────────────


@dataclass
class Table:
    table_id: str
    leader: str
    members: list[str]
    chrononaut_ids: dict[str, str]
    run_dir: Path
    sl_log: list[dict] = field(default_factory=list)
    table_messages: list[dict] = field(default_factory=list)
    operator_meta: dict = field(default_factory=dict)
    status: str = "active"

    @property
    def _path(self) -> Path:
        # REWORK r2 Befund 2: `table_id` wird u.a. in `core.lobby_flow.py`
        # als `"lobby-" + "-".join(sorted(members))` komponiert (kann
        # Member-Namen enthalten) -- dieselbe Ueberlaengen-Klasse wie
        # table_id/section_id/repair_key anderswo. `persist()` schreibt
        # OHNE Temp-Suffix direkt per `write_text` (Limit 255, kein
        # `_atomic_write_json`) -- GENAU deshalb MUSS auch dieser Writer
        # auf dem neuen bounded-Schema bleiben (`table_json_name`), sonst
        # wirft `persist()` bei einem langen `table_id` sofort ENAMETOOLONG.
        #
        # REWORK r4 (Finding 3): `resolve_for_mutation` statt `table_json_
        # name` direkt -- fuer eine Identitaet im Kompat-Fenster `(200,255]`
        # Byte mit bereits bestehendem Alt-Tisch (natuerlicher Name) wird
        # GENAU dieser fortgeschrieben, statt einen ZWEITEN lebenden Tisch
        # unter dem neuen Digest-Namen anzulegen (sonst zwei `tables/*.json`
        # fuer dieselbe `table_id`, Scans/`persist()` sehen nur noch einen).
        # Fuer jede kurze `table_id` (die weit ueberwiegende Mehrheit) ist
        # der Legacy-Name bytegleich dem bounded-Namen -- unveraendertes
        # Verhalten.
        return resolve_for_mutation(
            self.run_dir / "tables", kind="table", identity=(self.table_id,),
            natural_stem=self.table_id, suffix=".json",
        )

    def persist(self) -> None:
        # REWORK r4 (Finding 3, Grenzfall): eine bereits bestehende Datei an
        # diesem Pfad, die zu einer ANDEREN `table_id` gehoert (kurze ID ==
        # Stamm/Digest eines fremden langen Tisches, s. Fix-Spec), darf
        # NIEMALS ueberschrieben werden -- kein Ueberschreiben eines fremden
        # Tisches ohne echte SHA-Kollision.
        path = self._path
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing = None
            if isinstance(existing, dict) and existing.get("table_id") not in (None, self.table_id):
                raise ValueError(
                    f"Tischdatei {path} gehoert bereits zu table_id={existing.get('table_id')!r} "
                    f"-- kein Ueberschreiben eines fremden Tisches durch {self.table_id!r}."
                )
        payload = {
            "table_id": self.table_id,
            "leader": self.leader,
            "members": self.members,
            "chrononaut_ids": self.chrononaut_ids,
            "sl_log": self.sl_log,
            "table_messages": self.table_messages,
            "operator_meta": self.operator_meta,
            "status": self.status,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, run_dir: str | Path, table_id: str) -> "Table":
        # REWORK r2 Befund 1+2: bevorzugt den neuen bounded-Namen, faellt
        # aber auf den ALTEN natuerlichen Namen zurueck, falls ein VOR
        # diesem Fix unter dem alten Schema geschriebener Tisch im
        # Kompat-Fenster `(200, 255]` Byte existiert (`persist()` schrieb
        # OHNE Temp-Suffix, Altlimit dort real 255, nicht 234).
        run_dir = Path(run_dir)
        tables_dir = run_dir / "tables"
        path = resolve_for_read(
            tables_dir, kind="table", identity=(table_id,), natural_stem=table_id, suffix=".json",
        )
        data = json.loads(path.read_text(encoding="utf-8"))
        # REWORK r4 (Finding 3, Grenzfall): die gefundene Datei muss zur
        # ANGEFRAGTEN `table_id` gehoeren -- ein kurzer `table_id`, der
        # zufaellig dem Digest-Stamm eines ANDEREN, langen Tisches
        # entspricht, darf NIE dessen Inhalt als eigenen Tisch zurueckliefern.
        if data.get("table_id") != table_id:
            raise ValueError(
                f"Tischdatei {path} gehoert zu table_id={data.get('table_id')!r}, "
                f"nicht zu angefragtem {table_id!r} -- kein fremder Tisch wird geliefert."
            )
        return cls(
            table_id=data["table_id"], leader=data["leader"], members=data["members"],
            chrononaut_ids=data["chrononaut_ids"], run_dir=run_dir,
            sl_log=data.get("sl_log", []), table_messages=data.get("table_messages", []),
            operator_meta=data.get("operator_meta", {}), status=data.get("status", "active"),
        )

    def chrononaut_id_to_persona(self) -> dict[str, str]:
        return {cid: pk for pk, cid in self.chrononaut_ids.items()}

    def join_more(self, persona_key: str, chrononaut_id: str, table_size_policy: TableSizePolicy) -> bool:
        """Nachtraeglicher Beitrittsversuch — in diesem Slice AUSDRUECKLICH
        NICHT unterstuetzt (kein legitimierender Konsens-/Offer-Beleg fuer
        einen ueber die urspruengliche Offer hinausgehenden Beitritt).
        Mutiert nie, liefert immer `False`."""
        persisted = Table.load(self.run_dir, self.table_id)
        if persisted.status == "closed":
            return False
        if len(self.members) >= table_size_policy.max_size:
            return False
        if persona_key in self.members:
            return False
        locks = _read_locks(self.run_dir)
        held_by = locks.get(chrononaut_id)
        if held_by is not None and held_by != self.table_id:
            return False
        return False


def create_table_from_offer_log(
    lobby: Lobby, table_id: str, offer_log_events: list[dict],
    chrononaut_ids: dict[str, str], *, require_writer_exclusivity: bool = False,
) -> tuple[Table | None, GroupDerivation]:
    """Leitet Gruppe/Leader aus dem Offer-Log ab und erzeugt bei Erfolg einen
    Tisch. Tischgroesse wird gegen `lobby.table_size_policy` geprueft (A1) —
    diese Funktion kennt keine feste Zahl.

    F5/K12/A6 (WEGKARTE §6): existiert unter `table_id` bereits ein OFFENER
    Tisch, ist das eine RESUME-Situation (derselbe Aufrufer -- z.B.
    `ui/tui.py`s lokale Runde -- fragt erneut an, z.B. nach einem Neustart),
    kein Fehlerfall. Der persistierte Tisch wird geladen und zurueckgegeben
    (samt seinem tatsaechlichen `sl_log`/Status), NICHT `None` -- vorher
    lieferte dieser Zweig `None` UND faelschlich die Erfolgs-`reason` der
    (fuer den erneuten Aufruf irrelevanten) Ableitung, was Aufrufer dazu
    brachte, eine gueltige Wiederaufnahme als gescheiterten Neuversuch zu
    melden (beobachtet in `results/new-final/observations.json` Test 09).

    D5/A6 (WEGKARTE §6 BLOCKER, PLAN-CRITIC-ABSCHLUSS.md HINWEIS, Test 05):
    ist der bereits existierende Tisch unter `table_id` hingegen
    GESCHLOSSEN (Abschnitt erfolgreich abgeschlossen), ist das KEIN Resume,
    sondern derselbe Aufrufer will einen NEUEN Abschnitt derselben Gruppe
    beginnen -- kein Wiederbeleben des geschlossenen Tisches
    (`TableClosedError`), sondern ein NEUER Tisch unter einer generations-
    weise hochgezaehlten Kennung (`<table_id>__2`, `__3`, ...). "Resume
    eines offenen Abschnitts" und "neuer Abschnitt nach Abschluss" bleiben
    damit an EINER Stelle klar getrennt (statt den Bug nur eine Ebene hoeher
    zu verschieben). Der Aufrufer MUSS die tatsaechlich zurueckgegebene
    `table.table_id` (nicht das urspruenglich angefragte `table_id`) fuer
    Folgeoperationen (z.B. `section_id`) verwenden.

    Eine WIRKLICH gescheiterte Ableitung (keine vollstaendig angenommene
    Offer) bleibt weiterhin `None` mit der Ableitungs-`reason`.

    `require_writer_exclusivity` (R9-Nachzug, B1, General-Review R8 §4 +
    AUFTRAG-UND-ABNAHME.md §2 "der normale Gruppen-Erzeuger darf ... nicht
    ungeschuetzt neu binden"): Default `False` -- ALLE bestehenden Aufrufer
    (`core/lobby_flow.py:542`/`:1164`, also der komplette LabRunner-Pfad, und
    jede bestehende Testfixture) bleiben dadurch bytegleich unveraendert.
    NUR `ui/tui.py`s `_cmd_local_round` (der einzige reale, menschliche
    Gruppen-Neuanlagepfad) setzt `True` und erzwingt damit, dass die
    eigentliche Neuanlage dieser Funktion (Member-Lock-Vorabcheck + `Table`-
    Konstruktion + `lobby.lock_chrononaut` + `table.persist()`, NICHT der
    bereits bestehende `stopped`-Nachzugzweig weiter oben in dieser Funktion)
    unter derselben `_SharedWriterExclusivity` laeuft wie ein gleichzeitiger
    Recovery-Reader -- kein ungeschuetztes Neubinden waehrend eine
    Readersperre bereits haelt. Bewusst NICHT fuer den `stopped`-Nachzugzweig
    (der erwirbt die Exclusivity bereits selbst, eigener `with`-Block weiter
    oben): beide Zweige sind innerhalb EINES Aufrufs strukturell gegenseitig
    exklusiv (der `stopped`-Zweig GIBT IMMER zurueck, bevor die Neuanlage
    weiter unten je erreicht wird) -- ein verschachtelter Erwerb im selben
    Prozess ist damit ausgeschlossen, auch wenn ein Aufrufer `True` setzt.
    NICHT im LabRunner-Pfad verwendet (bliebe dort Default `False`), weil der
    LabRunner ueber `lab/cli.py:504->652` bereits einen ECHTEN eigenen
    `fcntl.flock` auf GENAU derselben Datei (`lab.lock.json`) haelt, waehrend
    er diese Funktion erreicht (`core/catchup.py:263`->`core/lobby_flow.py:
    542/1164`) -- eine zweite Acquisition DORT waere verschachtelter Erwerb
    im selben Prozess (Deadlock/falsche Ablehnung des legitimen Laufs, s.
    CALLER-STATE-REVIEW.md §17)."""
    base_table_id = table_id
    generation = 1
    while True:
        candidate_id = base_table_id if generation == 1 else f"{base_table_id}__{generation}"
        # REWORK r2 Befund 1+2: derselbe bounded-oder-Legacy-Lesefallback
        # wie `Table.load` -- ein langer `candidate_id` darf diese Pruefung
        # nicht mit ENAMETOOLONG abbrechen, und ein VOR diesem Fix im
        # Kompat-Fenster geschriebener Alttisch muss weiterhin als
        # "existiert bereits" erkannt werden (sonst wuerde eine neue
        # Generation faelschlich ueber einen bereits offenen Tisch gelegt).
        candidate_path = resolve_for_read(
            lobby.run_dir / "tables", kind="table", identity=(candidate_id,),
            natural_stem=candidate_id, suffix=".json",
        )
        if not candidate_path.exists():
            table_id = candidate_id
            break
        existing_table = Table.load(lobby.run_dir, candidate_id)
        if existing_table.status != "closed" and not _table_has_final(lobby.run_dir, candidate_id):
            # ZR-DISCARD-UNPLAYED-SOLO-20261126-N2-WINDOW2 (General-Nachzug
            # 2026-11-27, geschaerft General-Nachzug r4 N2-R2,
            # ZEITRISS-ALTAIR-DISCARD-RECOVERY-20261127-r4, Fall
            # `lockfree_window2_while_other_os_writer_holds_exclusivity`):
            # der Lock kann hier bereits freigegeben sein, OBWOHL der
            # durable Entscheid-Slot dieses Tisches laengst auf "stopped"
            # gefallen ist (Absturz zwischen `release_chrononaut` und dem
            # `status="closed"`-Persist in `_finalize_genuine_table_abort`,
            # Window 2). Ohne diesen Check wuerde der laengst verworfene
            # Tisch HIER als offener Resume zurueckgegeben -- der laengst
            # gefallene Entscheid wird deshalb VOR jedem Resume konsultiert
            # und terminal nachgefuehrt (idempotent, kein erneuter Write
            # wenn bereits `closed`), KEINE neue Generation, KEIN Resume.
            decision = read_table_decision(lobby.run_dir, candidate_id)
            if decision is not None and decision.get("decision") == "stopped":
                if existing_table.status != "closed":
                    # r4-N2-R2-Haertung: dieser Nachzug-Persist ist selbst
                    # ein schreibender Pfad (status active->closed) und lief
                    # bisher OHNE gemeinsame Schreiber-Exklusivitaet -- ein
                    # echtes zweites OS-Kind, das waehrenddessen
                    # `_SharedWriterExclusivity` haelt (z.B. ein aktiver
                    # `LabRunner`), konnte so unter gehaltener fremder Sperre
                    # ueberschrieben werden. Deferred Import (NICHT
                    # top-level) -- `recovery_ops` importiert `store` nicht,
                    # aber der Import bleibt hier bewusst function-local, um
                    # jede Ladeordnungsabhaengigkeit auszuschliessen.
                    # Re-Entrancy: `create_table_from_offer_log` wird an
                    # KEINER bestehenden Aufrufstelle (lobby_flow.py,
                    # tui.py, Testharness) aus einem im selben Prozess
                    # bereits gehaltenen `_SharedWriterExclusivity`-Block
                    # heraus aufgerufen (die einzigen bestehenden Erwerbs-
                    # stellen -- tui.py `_follow_through_authorized_discard`/
                    # `_discard_unplayed_solo_section`, recovery_ops.py
                    # `apply_p3`/`apply_p5`/`apply_orphan_recovery` --
                    # rufen diese Funktion nicht auf); ein verschachtelter
                    # Erwerb im selben Prozess ist damit ausgeschlossen.
                    from .recovery_ops import (
                        RecoveryExclusivityUnavailableError,
                        _SharedWriterExclusivity,
                        discard_candidate_hard_identity_match,
                        discard_recovery_blocking_reason,
                        discard_recovery_fresh_decision_confirmed,
                    )
                    # R10-Nachzug (C1-Rest, AUFTRAG-UND-ABNAHME.md §3,
                    # C1-CRITIC.md): dieser Zweig erwarb die Exklusivitaet
                    # bisher UNBEDINGT -- unabhaengig davon, ob DIESER
                    # Prozess den echten Lab-flock auf GENAU demselben Pfad
                    # (`lab.lock.json`, s. `_lab_lock_path`) bereits selbst
                    # haelt (z.B. `lab/cli.py`s `lab.start()` ->
                    # `core/catchup.py`s `run_catch_up` ->
                    # `core/lobby_flow.py` -> hierher, mit noch offenem
                    # LabRunner-flock). `fcntl.flock` ist PRO offener
                    # Dateibeschreibung, NICHT pro Prozess (s. `_SharedWriter
                    # Exclusivity`-Docstring) -- ein zweiter `os.open`+
                    # `flock(LOCK_EX|LOCK_NB)` auf GENAU dieser Datei
                    # schlaegt deshalb auch im EIGENEN Prozess fehl, solange
                    # die erste fd (die des LabRunner) den Lock noch haelt.
                    # Das fuehrte zur Selbst-Fehldiagnose "anderer aktiver
                    # Schreiber" fuer den eigenen, bereits gehaltenen Lock
                    # (derselbe Fail-Open-GEGENTEIL-Fehler, den der
                    # TUI-Neuanlagepfad -- `ui/tui.py:10772`s
                    # `require_writer_exclusivity=not process_holds_lab_lock
                    # (self.run_dir)` -- fuer die Gruppenneuanlage bereits
                    # loest). Deferred Import wie `_SharedWriterExclusivity`
                    # oben (keine neue top-level Abhaengigkeit `core.store`->
                    # `lab.runner`; `lab/runner.py` importiert `core.store`
                    # nicht, kein Zirkel). `process_holds_lab_lock` ist
                    # dasselbe In-Prozess-Register (KEIN PID-Bypass, KEINE
                    # PID-Datei-Vertrauensannahme) -- haelt DIESER Prozess
                    # den Lab-flock genuine, serialisiert dessen bereits
                    # gehaltene echte Sperre schon gegen JEDEN ANDEREN
                    # Prozess; eine zweite Erwerbsrunde hier ist dann
                    # unnoetig und selbstschaedigend, der Guard wird analog
                    # zum TUI-Pfad als billiger No-op durchlaufen (KEIN
                    # zweites Lockprotokoll, KEIN Ueberspringen einer
                    # tatsaechlich fremden Sperre: haelt ein ANDERER Prozess
                    # den Lab-flock, meldet das Register hier False -- die
                    # echte `_SharedWriterExclusivity` wird dann wie bisher
                    # erworben bzw. bei echtem Konflikt kontrolliert
                    # gehalten).
                    from ..lab.runner import process_holds_lab_lock
                    exclusivity_guard = (
                        contextlib.nullcontext()
                        if process_holds_lab_lock(lobby.run_dir)
                        else _SharedWriterExclusivity(lobby.run_dir)
                    )
                    try:
                        with exclusivity_guard:
                            fresh_existing = Table.load(lobby.run_dir, candidate_id)
                            if fresh_existing.status != "closed":
                                # R9-Nachzug (B2, General-Review R8 §5): der
                                # `decision=="stopped"`-Read, der diesen
                                # Zweig ueberhaupt erst betritt, geschah
                                # WEITER OBEN (vor dem Exclusivity-Erwerb) --
                                # ein frueher positiver Treffer ist nach
                                # Vertrag KEINE spaetere Mutationsautoritaet.
                                # Derselbe gemeinsame Helfer wie Window 1
                                # (`ui/tui.py`, keine Duplikat-Teilmenge)
                                # bestaetigt den Entscheid deshalb HIER,
                                # FRISCH unter der tatsaechlich gehaltenen
                                # Exclusivity und VOR jedem `closed`-Persist,
                                # ERNEUT. Eine erst JETZT entstandene
                                # Abweichung ist ein geschuetzter Halt
                                # (dieselbe Form wie Fall 3 unten): KEIN
                                # `closed`-Persist, KEINE Requestanlage, der
                                # alte Entscheid und alle bestehenden Locks
                                # bleiben unangetastet.
                                if not discard_recovery_fresh_decision_confirmed(
                                    lobby.run_dir, candidate_id
                                ):
                                    return None, GroupDerivation(
                                        leader=fresh_existing.leader, members=list(fresh_existing.members),
                                        dissenters={}, source_offer_id=None,
                                        reason=(
                                            f"Tisch {candidate_id!r}: der vor dem Sperrenerwerb erkannte "
                                            "bereits autorisierte Verwurf bestaetigt sich unter der "
                                            "tatsaechlich gehaltenen Schreibsperre nicht mehr frisch "
                                            "(Entscheid) -- geschuetzter Halt, kein Abschluss, kein "
                                            "Resume, keine neue Generation."
                                        ),
                                    )
                                # R11-Nachzug (B2-Rest 2, AUFTRAG-UND-ABNAHME.md
                                # §3, B2-CRITIC.md §4): dieser Zweig zog bisher
                                # NUR `fresh_existing.leader -> chrononaut_ids`
                                # + dessen Lock -- KEINE harte Identitaet gegen
                                # die ECHTEN, bei DIESEM Aufruf tatsaechlich
                                # uebergebenen Caller-Daten (`offer_log_events`/
                                # `chrononaut_ids`, Funktionsparameter oben).
                                # `Table.load` ist kein versteckter Validator --
                                # es uebernimmt die Felder der gelesenen Datei
                                # unbesehen, gleicht insbesondere NICHT gegen
                                # den tatsaechlichen Aufrufer ab. Ein Lab-Host
                                # ist nicht automatisch der Figuren-Owner des
                                # ausgewaehlten Persona-Kandidaten. Derselbe
                                # gemeinsame Helfer wie Window 1 (`ui/tui.py`s
                                # `_discard_candidate_hard_identity_match`,
                                # jetzt `core.recovery_ops.discard_candidate_
                                # hard_identity_match`, keine Duplikat-
                                # Teilmenge) wird HIER mit dem aus den ECHTEN
                                # `offer_log_events` abgeleiteten Leader und
                                # dessen Figur aus den ECHTEN `chrononaut_ids`
                                # ausgewertet (NICHT aus `fresh_existing`
                                # selbst -- sonst waere der Vergleich zirkulaer).
                                # Operator-/Gruppenfaelle werden NICHT dem
                                # Solo-Vertrag unterworfen (byte-genauer
                                # Spiegel von `_discard_recovery_new_section_
                                # work_present`s Operatorfilter): nur ein
                                # eigener, bereits 'stopped' entschiedener
                                # Solo-Verwurf (structural Vorbedingung dafuer,
                                # dass dieser Entscheid je committet wurde)
                                # erreicht diesen Pfad als Nicht-Operator.
                                if (fresh_existing.operator_meta or {}).get("operator_id") is None:
                                    reuse_owner = derive_group_and_leader(offer_log_events).leader
                                    reuse_chrononaut_id = (
                                        chrononaut_ids.get(reuse_owner) if reuse_owner is not None else None
                                    )
                                    if not discard_candidate_hard_identity_match(
                                        fresh_existing, reuse_owner, reuse_chrononaut_id
                                    ):
                                        return None, GroupDerivation(
                                            leader=fresh_existing.leader, members=list(fresh_existing.members),
                                            dissenters={}, source_offer_id=None,
                                            reason=(
                                                f"Tisch {candidate_id!r}: die frische Kandidatenidentitaet "
                                                "(Leader/Mitgliederkreis/Figurenzuordnung) stimmt nicht "
                                                "eindeutig mit den tatsaechlichen Caller-Daten ueberein -- "
                                                "geschuetzter Halt, kein Abschluss, kein Resume, keine neue "
                                                "Generation."
                                            ),
                                        )
                                # r5-Nachzug (General-Nachzug r5,
                                # ZEITRISS-ALTAIR-DISCARD-RECOVERY-20261127-r5,
                                # Fall `lockfree_window2_with_sent`): dieser
                                # Store-Pfad pruefte bisher NUR
                                # `decision=="stopped"` und persistierte
                                # danach blind `closed` -- KEINE Open-
                                # Request-/Unklarheits-Bewertung, obwohl
                                # genau wie an Window1 (`ui/tui.py`s
                                # `_follow_through_authorized_discard`) ein
                                # separater OS-Prozess unter echter
                                # `_SharedWriterExclusivity` zwischen dem
                                # durablen 'stopped'-Commit und diesem
                                # Resume einen Requestdatensatz angelegt
                                # haben kann, ODER ein zielgebundenes
                                # Artefakt gerade unklar/unlesbar sein kann.
                                # DERSELBE gemeinsame Helfer wie Window1
                                # (`discard_recovery_blocking_reason`, keine
                                # Duplikat-Teilmenge) wird HIER jetzt unter
                                # der bereits gehaltenen Exclusivity, VOR
                                # dem `closed`-Persist, ausgewertet. Der
                                # Lock ist in diesem Fenster bereits frei
                                # (s. Funktions-Docstring oben, Absturz
                                # zwischen `release_chrononaut` und dem
                                # `closed`-Persist) -- dieser Zweig ruehrt
                                # KEINEN Lock an, ein geschuetzter Halt
                                # laesst ihn deshalb unveraendert frei
                                # (keine Rekonstruktion).
                                owner_chrononaut_id = fresh_existing.chrononaut_ids.get(
                                    fresh_existing.leader
                                )
                                locked_table_id = lobby.is_locked(owner_chrononaut_id)
                                if locked_table_id is not None and locked_table_id != candidate_id:
                                    # r7-Nachzug Window-2-Spiegel (Fall `stopped_solo_tisch_start_after_
                                    # real_group_rebind`, Befund E): der durable 'stopped'-Entscheid liegt
                                    # vor, aber die Figur ist inzwischen regulaer an einen ANDEREN eigenen
                                    # Tisch gebunden -- Fall 3. Geschuetzter Halt VOR dem `closed`-Persist:
                                    # kein Finalize, keine Requestanlage, der alte Entscheid, die neue
                                    # Bindung und alle bestehenden Locks bleiben unangetastet. Spiegelt die
                                    # bereits angenommene Window-1-Logik (`ui/tui.py`
                                    # `_follow_through_authorized_discard`), damit beide Fenster denselben
                                    # Dreifall-Vertrag teilen (keine Teilmenge an zwei Stellen).
                                    return None, GroupDerivation(
                                        leader=fresh_existing.leader, members=list(fresh_existing.members),
                                        dissenters={}, source_offer_id=None,
                                        reason=(
                                            f"Tisch {candidate_id!r}: der bereits autorisierte Verwurf bleibt geschuetzt -- "
                                            "die Figur ist inzwischen regulaer an eine andere Bindung uebergegangen (kein "
                                            "Abschluss, keine Requestanlage; neue Bindung und bestehende Locks unangetastet)."
                                        ),
                                    )
                                elif locked_table_id == candidate_id:
                                    # R11-Nachzug (C1, AUFTRAG-UND-ABNAHME.md
                                    # §2, C1-CRITIC.md §5): der Kommentar
                                    # oben ("Der Lock ist in diesem Fenster
                                    # bereits frei") gilt NUR fuer das
                                    # tatsaechliche Window 2 (Absturz NACH
                                    # `release_chrononaut`, VOR dem `closed`-
                                    # Persist). Zeigt der frisch gelesene
                                    # Lock noch auf GENAU diesen Alttisch, ist
                                    # das Window 1 (Absturz VOR dem Finalizer,
                                    # `_finalize_genuine_table_abort`) -- die
                                    # Figur ist noch an diesen Tisch gebunden,
                                    # KEIN `release_chrononaut` geschah je.
                                    # Ein `closed`-Persist HIER wuerde einen
                                    # geschlossenen Tisch mit weiterhin
                                    # gebundener Figur erzeugen: normales
                                    # Fortsetzen (`_resolve_bound_table_for_
                                    # resume` lehnt `status != "active"` ab)
                                    # UND Solo-Neustart (Lock-Gate bei neuer
                                    # Anlage) blieben danach BEIDE blockiert
                                    # (reproduziert in `c1_regular_followup_
                                    # probe.py`). Zutreffender PROTECTED HOLD
                                    # VOR `closed`: `active/stopped`, Lock,
                                    # Current und Belege bleiben erhalten --
                                    # KEIN Finalize, KEIN `closed`-Persist,
                                    # KEIN Resume, KEINE Requestanlage, KEIN
                                    # Lock-Release/-Reconstruct. Der regulaere
                                    # Owner-Folgeweg (frische Session, normales
                                    # Fortsetzen, nach `lab.release()`) erreicht
                                    # danach die bestehende autorisierte
                                    # Window-1-Recovery unveraendert ueber
                                    # `_follow_through_authorized_discard` ->
                                    # `_finalize_genuine_table_abort`. KEIN
                                    # universeller Finalizer, KEINE zusaetzliche
                                    # Locklöschung, KEIN Auto-Close beliebiger
                                    # stopped-Tische, KEIN PID-Bypass.
                                    return None, GroupDerivation(
                                        leader=fresh_existing.leader, members=list(fresh_existing.members),
                                        dissenters={}, source_offer_id=None,
                                        reason=(
                                            f"Tisch {candidate_id!r}: der bereits autorisierte Verwurf bleibt "
                                            "geschuetzt -- die Figur ist weiterhin an GENAU diesen Tisch "
                                            "gebunden (kein Abschluss hat die Bindung je freigegeben); "
                                            "kein `closed`-Persist, kein Resume, keine neue Generation, "
                                            "kein Lock-Release. Erreichbar ueber normales Fortsetzen nach "
                                            "Freigabe der haltenden Sperre."
                                        ),
                                    )
                                blocking_reason = discard_recovery_blocking_reason(
                                    lobby.run_dir, fresh_existing, owner_chrononaut_id,
                                )
                                if blocking_reason is not None:
                                    return None, GroupDerivation(
                                        leader=fresh_existing.leader,
                                        members=list(fresh_existing.members),
                                        dissenters={}, source_offer_id=None,
                                        reason=(
                                            f"Tisch {candidate_id!r}: ein bereits autorisierter "
                                            "Verwurf kann gerade nicht abgeschlossen werden -- "
                                            f"{blocking_reason}"
                                        ),
                                    )
                                fresh_existing.status = "closed"
                                fresh_existing.persist()
                            existing_table = fresh_existing
                    except RecoveryExclusivityUnavailableError:
                        return None, GroupDerivation(
                            leader=existing_table.leader, members=list(existing_table.members),
                            dissenters={}, source_offer_id=None,
                            reason=(
                                f"Tisch {candidate_id!r}: ein bereits autorisierter Verwurf kann "
                                "gerade nicht abgeschlossen werden -- ein anderer aktiver Schreiber "
                                "haelt die gemeinsame Schreibsperre (kein Abschluss, kein Resume, "
                                "keine neue Generation)."
                            ),
                        )
                return None, GroupDerivation(
                    leader=existing_table.leader, members=list(existing_table.members),
                    dissenters={}, source_offer_id=None,
                    reason=(
                        f"Tisch {candidate_id!r} wurde dauerhaft verworfen (Discard) -- Bindung "
                        "frei, kein Resume, keine neue Generation."
                    ),
                )
            return existing_table, GroupDerivation(
                leader=existing_table.leader, members=list(existing_table.members),
                dissenters={}, source_offer_id=None,
                reason=f"table_id {candidate_id!r} existiert bereits (offen) — Wiederaufnahme (kein Neuanlegen).",
            )
        generation += 1
    derivation = derive_group_and_leader(offer_log_events)
    if derivation.leader is None or not derivation.members:
        return None, derivation
    size = len(derivation.members)
    if not lobby.table_size_policy.validate_size(size):
        return None, derivation

    def _bind_new_table() -> tuple[Table | None, GroupDerivation]:
        # R9-Nachzug (B1): die eigentliche Mutation (Member-Lock-Vorabcheck
        # + `Table`-Konstruktion + `lock_chrononaut` + `persist()`) bleibt
        # EIN zusammenhaengender Block -- bei `require_writer_exclusivity`
        # laeuft er unten GESCHLOSSEN unter derselben `_SharedWriterExclusivity`
        # wie ein gleichzeitiger Recovery-Reader (fresh reads UND der
        # schreibende Abschluss unter derselben gehaltenen Sperre, kein
        # TOCTOU-Fenster zwischen Lock-Vorabcheck und `lock_chrononaut`).
        for pk in derivation.members:
            cid = chrononaut_ids.get(pk)
            held_by = lobby.is_locked(cid) if cid else None
            if held_by is not None:
                return None, derivation
            if cid is not None and _member_bound_by_open_order(lobby.run_dir, cid):
                return None, derivation

        table = Table(
            table_id=table_id, leader=derivation.leader, members=list(derivation.members),
            chrononaut_ids={pk: chrononaut_ids[pk] for pk in derivation.members},
            run_dir=lobby.run_dir,
            operator_meta={
                "offer_log": offer_log_events,
                "derivation_reason": derivation.reason,
                "source_offer_id": derivation.source_offer_id,
                "dissenters": derivation.dissenters,
            },
        )
        for pk in derivation.members:
            lobby.lock_chrononaut(table.chrononaut_ids[pk], table_id)
        table.persist()
        return table, derivation

    if not require_writer_exclusivity:
        return _bind_new_table()

    # R9-Nachzug (B1): Deferred Import wie beim bestehenden `stopped`-
    # Nachzugzweig oben (keine top-level Abhaengigkeit `recovery_ops`->
    # `store`). Dieser Zweig wird NIE erreicht, waehrend der obige
    # `stopped`-Nachzugzweig seine EIGENE Exclusivity haelt (beide Zweige
    # sind innerhalb EINES Aufrufs strukturell gegenseitig exklusiv, s.
    # Docstring oben) -- ein verschachtelter Erwerb im selben Prozess ist
    # damit ausgeschlossen.
    from .recovery_ops import RecoveryExclusivityUnavailableError, _SharedWriterExclusivity
    try:
        with _SharedWriterExclusivity(lobby.run_dir):
            return _bind_new_table()
    except RecoveryExclusivityUnavailableError:
        return None, GroupDerivation(
            leader=derivation.leader, members=list(derivation.members),
            dissenters={}, source_offer_id=None,
            reason=(
                f"Neue Gruppe ({table_id!r}) kann gerade nicht gebunden werden -- ein anderer "
                "aktiver Schreiber haelt die gemeinsame Schreibsperre (kein Erzeugen, keine "
                "Figuren-Lockvergabe, kontrollierter Halt statt ungeschuetzter Neubindung)."
            ),
        )


# ── Leader-only-Send ─────────────────────────────────────────────────────────


def _table_has_final(run_dir: str | Path, table_id: str) -> bool:
    completion_dir = Path(run_dir) / "completion"
    if not completion_dir.exists():
        return False
    for p in completion_dir.glob("*__final.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if data.get("table_id") == table_id:
            return True
    return False


def sections_played_by_participant(run_dir: str | Path) -> dict[str, int]:
    """SPIELFLUSS-SPEC.md "Abschnitts-Zaehler" -- reiner Lese-Helfer, KEIN
    neuer Schreibspeicher: zaehlt, wie viele Abschnitte (`completion/
    *__final.json`) JEDE Person (Mensch oder Persona, ueber das dortige
    `members`-Feld -- `finalize_section_after_reflection` schreibt dort
    IMMER `list(table.members)`, kein Unterschied zwischen Mensch/KI)
    bereits vollstaendig abgeschlossen hat. Eine Person, die noch nie in
    einem `__final.json` auftaucht, fehlt im Rueckgabe-Dict (Aufrufer nutzt
    `.get(pk, 0)`, kein erfundener Nulleintrag fuer die ganze Community)."""
    run_dir = Path(run_dir)
    completion_dir = run_dir / "completion"
    counts: dict[str, int] = {}
    if not completion_dir.exists():
        return counts
    for p in completion_dir.glob("*__final.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for member in data.get("members") or []:
            counts[member] = counts.get(member, 0) + 1
    return counts


def table_progress_lengths(run_dir: str | Path) -> dict[str, int]:
    """Reiner Lese-Helfer: `sl_log`-Laenge je Tisch als Fortschrittsmass --
    oeffentliche Fassung der bisher privaten, nur in `lab/cli.py` lebenden
    `_table_sl_lengths`-Mechanik (R4-Fix3), jetzt auch fuer
    `core.catchup.run_catch_up` wiederverwendbar (EIN Lesepfad statt zwei
    Kopien, "Reuse vor Neubau"). Ein nicht lesbarer/teilweiser Tisch zaehlt
    als 0 und blockiert die Messung nicht."""
    run_dir = Path(run_dir)
    tables_dir = run_dir / "tables"
    lengths: dict[str, int] = {}
    if not tables_dir.exists():
        return lengths
    for p in tables_dir.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        tid = data.get("table_id") or p.stem
        sl_log = data.get("sl_log")
        lengths[tid] = len(sl_log) if isinstance(sl_log, list) else 0
    return lengths


def current_or_recent_table_members(run_dir: str | Path, persona_key: str) -> set[str]:
    """SPIELFLUSS-SPEC.md Schluessel-Invariante -- reiner Lese-Helfer: liefert
    die Mitglieder des Tisches, an dem `persona_key` GERADE gebunden ist
    (aktiv, ueber `locks.json`), oder -- falls aktuell frei (der normale
    Fall direkt NACH einem abgeschlossenen Abschnitt, der Chrononaut-Lock
    wird bei `finalize_section_after_reflection` sofort freigegeben) -- die
    Mitglieder des zuletzt GESCHLOSSENEN Tisches, an dem `persona_key`
    beteiligt war. "Zuletzt" wird ueber die echte Dateisystem-mtime der
    Tischdatei bestimmt (kein neues Zeitstempelfeld, kein Raten) -- ein
    bewusster, ehrlicher Recency-Beleg, kein harter Datensatz. Liefert eine
    leere Menge, wenn weder ein aktiver noch ein geschlossener Tisch mit
    `persona_key` gefunden wird (kein erfundener Tisch).

    M2-Fix (BL1-FIX-SPEC.md, CRITIC-REPORT-R3.md): bei einem mtime-
    Gleichstand zwischen mehreren geschlossenen Tischen entscheidet NICHT
    mehr die (dateisystemabhaengige, nicht deterministische) Glob-
    Iterationsreihenfolge -- ein Gleichstand wird deterministisch ueber
    `table_id` aufgeloest (kleinste ID gewinnt), unabhaengig davon, in
    welcher Reihenfolge die Tischdateien gelesen wurden."""
    run_dir = Path(run_dir)
    tables_dir = run_dir / "tables"
    if not tables_dir.exists():
        return set()
    locks = _read_locks(run_dir)
    best_closed_members: set[str] | None = None
    best_closed_mtime = -1.0
    best_closed_table_id: str | None = None
    for p in tables_dir.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        members = data.get("members") or []
        if persona_key not in members:
            continue
        status = data.get("status", "active")
        chrono_ids = data.get("chrononaut_ids") or {}
        own_cid = chrono_ids.get(persona_key)
        if status == "active" and own_cid is not None and locks.get(own_cid) == data.get("table_id"):
            return set(members)
        if status == "closed":
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            table_id = data.get("table_id") or p.stem
            is_new_best = mtime > best_closed_mtime or (
                mtime == best_closed_mtime
                and (best_closed_table_id is None or table_id < best_closed_table_id)
            )
            if is_new_best:
                best_closed_mtime = mtime
                best_closed_members = set(members)
                best_closed_table_id = table_id
    return best_closed_members or set()


def current_active_table_members(run_dir: str | Path, persona_key: str) -> set[str]:
    """BL1-FIX-SPEC-R4 (P1) -- reiner Lese-Helfer: liefert NUR die Mitglieder
    eines Tisches, an dem `persona_key` GERADE AKTIV gebunden ist
    (`status == "active"` UND `locks.get(own_cid) == table_id`, identische
    Aktiv-Erkennung wie in `current_or_recent_table_members`). KEIN Closed-
    Fallback -- anders als `current_or_recent_table_members` liefert dieser
    Helfer eine leere Menge, sobald `persona_key` an keinem aktiv gebundenen
    Tisch sitzt, auch wenn ein zuletzt geschlossener Tisch existiert. Zweck:
    Vorspielen (TUI-Menuepunkt [5]) darf die Mitglieder eines bereits
    abgeschlossenen gemeinsamen Abschnitts wieder als Kandidaten sehen --
    nur ein WIRKLICH laufender gemeinsamer Abschnitt soll geschuetzt sein."""
    run_dir = Path(run_dir)
    tables_dir = run_dir / "tables"
    if not tables_dir.exists():
        return set()
    locks = _read_locks(run_dir)
    for p in tables_dir.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        members = data.get("members") or []
        if persona_key not in members:
            continue
        status = data.get("status", "active")
        chrono_ids = data.get("chrononaut_ids") or {}
        own_cid = chrono_ids.get(persona_key)
        if status == "active" and own_cid is not None and locks.get(own_cid) == data.get("table_id"):
            return set(members)
    return set()


def submit_to_sl(
    table: Table, actor_persona_key: str, gm_transport, turn_idx: int, text: str,
    origin_persona_key: str | None = None, origin_source: str | None = None,
    save_payload: dict | None = None, output_limit_tokens: float | None = None,
    *, section_id: str | None = None,
    expected_prev_ref_by_member: dict[str, dict | None] | None = None,
    gm_request_id: str | None = None,
    origin_raw_input: str | None = None,
) -> dict:
    """Transport fuehrt eine vom Leader freigegebene Nachricht aus. `gm_transport`
    ist ein beliebiges Objekt mit `.turn(turn_idx, text) -> {content, usage,
    sources, latency_s, chat_id}` (Fake, SLStub, echter Produktionsadapter —
    identischer Vertrag, s. adapters/base.py:GMTransport).

    E2 (Auflage 2, MAIN-ENTSCHEIDUNG I2-Nachzug GM-Weg): `output_limit_tokens`
    wird NUR dann als drittes Argument an `gm_transport.turn(...)` durchgereicht,
    wenn der Aufrufer (`core.runtime.SectionRuntime.submit`) tatsaechlich eine
    konfigurierte Grenze duck-typed vom Transport gelesen hat -- bestehende
    Test-Fakes mit der alten Zweiargument-Signatur (`.turn(idx, text)`, kein
    `**kwargs`) bleiben dadurch unveraendert aufrufbar (P1/Regressionsschutz).

    R12-AUTORECOVERY (additiv, KEYWORD-ONLY, Default `None` -- bestehende
    Aufrufer aus `save_correction.py`/der P1-QA-Fassade bleiben unveraendert):
    `section_id` und `expected_prev_ref_by_member` werden -- falls vom
    Aufrufer mitgegeben -- IN GENAU DEMSELBEN sl_log-Append + `persist()`-
    Write wie die rohe SL-Antwort selbst gespeichert, zusammen mit dem
    bereits vom Transport gelieferten `chat_id`. Das schliesst das
    Crash-Fenster "Rohantwort durabel, aber Checkpoint fehlt noch" komplett
    -- es gibt keinen zweiten Schreibvorgang, der dazwischen scheitern
    koennte. `expected_prev_ref_by_member` ist ein reiner Schnappschuss (s.
    `current_save_ref_snapshot`) des `current_save_version`-Standes JE
    Mitglied, erhoben VOM AUFRUFER, BEVOR diese Antwort ueberhaupt auf einen
    Abschluss-Marker geprueft wird -- nicht die beim Abschluss-Auftrag
    (`complete_section`) sonst frisch gelesene Fassung. `core/runtime.py:
    SectionRuntime.run_full_section` nutzt genau diesen frueh gebundenen
    Stand, um nach einem Neustart dieselbe urspruengliche Generations-
    erwartung zu pruefen, statt sie zur Recoveryzeit neu zu erfinden.

    AR3 (01_ORIGINALREQUEST_VERTRAG.md Teil B, additiv, KEYWORD-ONLY, Default
    `None` -- bestehende Aufrufer aus `save_correction.py`/der P1-QA-Fassade
    bleiben unveraendert aufrufbar): `gm_request_id` ist die von
    `request_ledger.begin()` VOR diesem Versand reservierte `request_id`
    (`core/runtime.py:SectionRuntime.submit` bindet sie hier). Sie wird IN
    GENAU DEMSELBEN sl_log-Append + `persist()`-Write wie die Antwort selbst
    gespeichert -- kein zweiter Checkpoint-Write NACH der Antwortpersistenz,
    kein neuer Crashspalt. Recovery (`core/runtime.py:_request_binding_error`)
    liest darueber GENAU den originalen Requestdatensatz (`request_ledger.
    load_request`, bereits bestehender oeffentlicher Leser, unveraendert) statt
    den zuletzt passenden Treffer ueber `find_durable_result` zu erraten."""
    if actor_persona_key != table.leader:
        raise LeaderOnlySendError(
            f"Nur der Leader ({table.leader}) darf an die SL senden, nicht '{actor_persona_key}'."
        )
    persisted = Table.load(table.run_dir, table.table_id)
    if persisted.status == "closed" or _table_has_final(table.run_dir, table.table_id):
        raise TableClosedError(f"Tisch {table.table_id} ist geschlossen — kein weiterer Versand.")
    open_section = _open_completion_order_for_table(table.run_dir, table.table_id)
    if open_section is not None:
        raise TablePendingError(
            f"Tisch {table.table_id} hat einen offenen Abschluss-Auftrag fuer section_id "
            f"{open_section!r} — kein weiterer Versand, bis dieser konsistent finalisiert ist."
        )
    locks = _read_locks(table.run_dir)
    stale_members = [
        pk for pk in table.members
        if locks.get(table.chrononaut_ids[pk]) not in (None, table.table_id)
    ]
    if stale_members:
        raise TableClosedError(
            f"Tisch {table.table_id} besitzt nicht mehr alle Chrononaut-Locks (veraltetes Tisch-Handle): {stale_members}."
        )
    if output_limit_tokens is not None:
        result = gm_transport.turn(turn_idx, text, output_limit_tokens=output_limit_tokens)
    else:
        result = gm_transport.turn(turn_idx, text)

    current = Table.load(table.run_dir, table.table_id)
    current.sl_log.append({
        "turn_idx": turn_idx,
        "leader_message": text,
        "origin_persona_key": origin_persona_key if origin_persona_key is not None else actor_persona_key,
        "origin_source": origin_source,
        "save_payload": save_payload,
        "content": result["content"],
        # R12-AUTORECOVERY (additiv): dieselbe Schreiboperation wie "content"
        # oben -- kein zweites Crash-Fenster. `chat_id` kommt unveraendert aus
        # dem bestehenden Transport-Vertrag (s. Docstring), war bisher aber
        # nicht Teil des dauerhaften sl_log-Eintrags selbst.
        "section_id": section_id,
        "chat_id": result.get("chat_id"),
        "expected_prev_ref_by_member": expected_prev_ref_by_member,
        # AR3 (additiv): dieselbe Schreiboperation wie die Felder oben -- kein
        # zweiter Write, kein neuer Crashspalt (s. Docstring).
        "gm_request_id": gm_request_id,
        # OPTION2-CMD (additiv, Default None): der ROHE, NICHT eingebettete
        # Origin-Input dieses Turns (`leader_message` oben ist der gesendete
        # Wire-Text, bei Anker-/Importturns inkl. eingebettetem Save-JSON).
        # Die kommando-gestuetzte Crash-Recovery (`core.runtime` `_entry_
        # matches`) liest DIESES Feld (exakter `!save`-Match wie der Live-Pfad
        # ueber `last_leader_input`), nicht den eingebetteten `leader_message`.
        "origin_raw_input": origin_raw_input,
    })
    current.persist()
    table.sl_log = current.sl_log
    table.table_messages = current.table_messages
    table.status = current.status
    return result


def post_table_message(table: Table, persona_key: str, text: str) -> dict:
    if persona_key not in table.members:
        raise VisibilityError(f"'{persona_key}' ist nicht Mitglied von Tisch {table.table_id} — kein Sende-Recht.")
    persisted = Table.load(table.run_dir, table.table_id)
    if persisted.status == "closed" or _table_has_final(table.run_dir, table.table_id):
        raise TableClosedError(f"Tisch {table.table_id} ist geschlossen — kein Absprachekanal-Versand mehr.")
    open_section = _open_completion_order_for_table(table.run_dir, table.table_id)
    if open_section is not None:
        raise TablePendingError(
            f"Tisch {table.table_id} hat einen offenen Abschluss-Auftrag fuer section_id "
            f"{open_section!r} — kein Absprachekanal-Versand, bis dieser konsistent finalisiert ist."
        )
    locks = _read_locks(table.run_dir)
    stale_members = [
        pk for pk in table.members
        if locks.get(table.chrononaut_ids[pk]) not in (None, table.table_id)
    ]
    if stale_members:
        raise TableClosedError(
            f"Tisch {table.table_id} besitzt nicht mehr alle Chrononaut-Locks (veraltetes Tisch-Handle): {stale_members}."
        )

    current = Table.load(table.run_dir, table.table_id)
    record = {"from": persona_key, "text": text}
    current.table_messages.append(record)
    current.persist()
    table.sl_log = current.sl_log
    table.table_messages = current.table_messages
    table.status = current.status
    return record


# ── Sichtfilter ──────────────────────────────────────────────────────────────


def persona_view(table: Table, persona_key: str) -> dict:
    if persona_key not in table.members:
        raise VisibilityError(f"'{persona_key}' ist nicht Mitglied von Tisch {table.table_id}.")
    return {
        "table_id": table.table_id,
        "leader": table.leader,
        "members": list(table.members),
        "status": table.status,
        "sl_log": [dict(e) for e in table.sl_log],
        "table_messages": [dict(m) for m in table.table_messages],
    }


def operator_view(table: Table) -> dict:
    return {
        "table_id": table.table_id,
        "leader": table.leader,
        "members": list(table.members),
        "chrononaut_ids": dict(table.chrononaut_ids),
        "status": table.status,
        "sl_log": list(table.sl_log),
        "table_messages": list(table.table_messages),
        "operator_meta": dict(table.operator_meta),
    }


def spectator_view(table: Table) -> dict:
    """O6: Oeffentlicher Zuschauer-Feed fuer das Terminal. STRIKTE Whitelist --
    es wird nur oeffentlicher Spielinhalt projiziert: die GM-/SL-Narration
    (`content`) je Zug, sowie Tisch-Id, Leader, Mitglieder und Status. Der
    oeffentliche Verlauf (die SL-Narration je Zug) traegt O1 ("oeffentlicher
    Zuschauer-Verlauf/-Status, auch wenn nur Personas spielen") vollstaendig.

    Bewusst NIE enthalten (Blacklist waere unsicher, darum Whitelist):
    - `table_messages` (Tischabsprache) -> interner Koordinations-/Absprache-
      kanal der Mitspieler, kein oeffentlicher Zuschauer-Inhalt (design.md §4:
      "privater Absprachekanal"). Ein Zuschauer sieht die gespielte Geschichte
      (SL-Narration), nicht die strategische Absprache zwischen den Figuren.
    - `save_payload`, `expected_prev_ref_by_member` -> private Saves/Refs
    - `chat_id`, `gm_request_id`, `origin_source` -> Auth-/Provider-Daten
    - `leader_message`, `origin_raw_input` -> Roh-Inputs, koennen auf
      Anker-/Import-Zuegen eingebettetes Save-JSON tragen
    - `chrononaut_ids`, `operator_meta` -> interne Identitaets-/Betreiber-Metadaten
    - Persona-Erinnerungen/Reflexionen liegen ohnehin ausserhalb (`reflections.jsonl`)
      und sind hier strukturell unerreichbar.
    """
    public_log = [
        {"turn_idx": e.get("turn_idx"), "content": e.get("content")}
        for e in table.sl_log
    ]
    return {
        "table_id": table.table_id,
        "leader": table.leader,
        "members": list(table.members),
        "status": table.status,
        "sl_log": public_log,
    }


# ── Completion-Idempotenz + Save/State-Rueckkehr ────────────────────────────


@dataclass
class CompletionResult:
    success: bool
    already_completed: bool
    written: bool
    members_completed: list[str]
    missing: list[str]
    reason: str


# REWORK r3 (B): `section_id = f"{table_id}-section"` (`ui/tui.py:3257`) --
# dieselbe Ueberlaengen-Klasse wie `table_id` selbst (belegt bereits in r1/r2,
# CASE: 172 Byte). `chrononaut_id` ist strukturell kurz (Figurenname/-kuerzel),
# wird aber trotzdem ueber denselben Helfer entschaerft (Konsistenz).
def _completion_guard_path(run_dir: Path, chrononaut_id: str, section_id: str) -> Path:
    filename = bounded_filename(
        kind="completion_guard", identity=(chrononaut_id, section_id),
        natural_stem=f"{chrononaut_id}__{section_id}", suffix=".json",
    )
    return run_dir / "completion" / filename


def _completion_guard_path_for_read(run_dir: Path, chrononaut_id: str, section_id: str) -> Path:
    return resolve_for_read(
        run_dir / "completion", kind="completion_guard", identity=(chrononaut_id, section_id),
        natural_stem=f"{chrononaut_id}__{section_id}", suffix=".json",
    )


# REWORK r3 (B, Nachbesserung): `suffix` traegt bewusst den VOLLEN
# `__plan.json`/`__final.json`-Schwanz (NICHT nur `.json`) -- mehrere
# bestehende Funktionen entdecken Plaene/Finals per `completion_dir.glob(
# "*__plan.json")`/`glob("*__final.json")` (s. `_open_completion_order_for_
# table`/`_member_bound_by_open_order` unten, `_table_has_final`,
# `sections_played_by_participant`, `population_backup.reconstruct_missing_
# backup_tasks`). Ein Digest-Name OHNE diesen Schwanz (z.B. `completion_
# plan-<hash>.json`) wuerde von KEINEM dieser Globs gefunden -- der
# gesamte Discovery-Mechanismus bliebe fuer lange section_ids blind. Mit
# `suffix="__plan.json"` endet auch der Digest-Zweig auf `...__plan.json`
# (`completion_plan-<hash>__plan.json`) und bleibt damit glob-sichtbar.
# Der NATUERLICHE (kurze) Name bleibt dabei UNVERAENDERT bytegleich, da
# `natural_stem=section_id` + `suffix="__plan.json"` exakt dieselbe
# Verkettung wie vorher ergibt.
def _completion_plan_path(run_dir: Path, section_id: str) -> Path:
    filename = bounded_filename(
        kind="completion_plan", identity=(section_id,),
        natural_stem=section_id, suffix="__plan.json",
    )
    return run_dir / "completion" / filename


def _completion_plan_path_for_read(run_dir: Path, section_id: str) -> Path:
    return resolve_for_read(
        run_dir / "completion", kind="completion_plan", identity=(section_id,),
        natural_stem=section_id, suffix="__plan.json",
    )


def _completion_final_path(run_dir: Path, section_id: str) -> Path:
    filename = bounded_filename(
        kind="completion_final", identity=(section_id,),
        natural_stem=section_id, suffix="__final.json",
    )
    return run_dir / "completion" / filename


def _completion_final_path_for_read(run_dir: Path, section_id: str) -> Path:
    return resolve_for_read(
        run_dir / "completion", kind="completion_final", identity=(section_id,),
        natural_stem=section_id, suffix="__final.json",
    )


def _plan_section_id_from_payload_or_filename(p: Path, data: dict) -> str:
    """REWORK r3 (B): der Plan-Payload traegt bislang KEIN `section_id`-Feld
    (`complete_section`s `plan_data` hatte nur `table_id`/`members`) -- die
    Discovery-Funktionen unten leiteten `section_id` deshalb bisher IMMER
    aus dem Dateinamen ab (`p.name[: -len('__plan.json')]`). Fuer einen
    DIGEST-benannten Plan (section_id >200 Byte) ist der Dateiname aber NICHT
    mehr der section_id -- `complete_section` schreibt `section_id` jetzt
    ADDITIV mit in den Plan (s. dort), diese Funktion bevorzugt das. Ein
    Altplan (vor diesem Fix, zwangslaeufig NATUERLICH benannt -- `plan_path.
    write_text` ohne Temp-Suffix, Altlimit real 255 Byte) hat dieses Feld
    noch nicht; der Dateiname-Fallback bleibt fuer ihn weiterhin korrekt
    (natuerlicher Name == section_id, keine Migration noetig)."""
    section_id = data.get("section_id")
    if isinstance(section_id, str) and section_id:
        return section_id
    return p.name[: -len("__plan.json")]


def _open_completion_order_for_table(
    run_dir: Path, table_id: str, exclude_section_id: str | None = None,
) -> str | None:
    completion_dir = run_dir / "completion"
    if not completion_dir.exists():
        return None
    for p in completion_dir.glob("*__plan.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        # NACHZUG r4 (01_REVIEW.md "SIBYLLE", completion_damaged_plan):
        # ungueltiges UTF-8 in einem gepinnten Plan ist GENAUSO unlesbar wie
        # kaputtes JSON oder ein OS-Fehler -- dieser Entry-Gate-Aufrufer
        # (`core/runtime.py`s allererster Wiedereinstiegscheck) lief vorher
        # roh bis zum Aufrufer durch, statt den betroffenen Plan wie jeden
        # anderen unlesbaren Plan einfach zu uebergehen.
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            continue
        if data.get("table_id") != table_id:
            continue
        # REWORK r3 (B): section_id jetzt bevorzugt aus dem Payload (s.
        # `_plan_section_id_from_payload_or_filename`) -- der Ausschluss-
        # Vergleich wandert deshalb HINTER den Read (vorher: reine
        # Dateinamen-Kurzschluss-Pruefung VOR dem Read; funktional
        # unveraendert fuer jeden lesbaren Plan, nur die Reihenfolge
        # verschiebt sich um einen -- ohnehin bereits erfolgenden -- Read).
        section_id = _plan_section_id_from_payload_or_filename(p, data)
        if exclude_section_id is not None and section_id == exclude_section_id:
            continue
        if not _completion_final_path_for_read(run_dir, section_id).exists():
            return section_id
    return None


def has_open_completion_plan(run_dir: str | Path, table_id: str) -> bool:
    """Oeffentlicher Lesewrapper um `_open_completion_order_for_table` fuer
    Aufrufer ausserhalb dieses Moduls (ZR-DISCARD-UNPLAYED-SOLO-20261126,
    ui/tui.py's Precondition fuer einen beweisbar-unbenutzten Solo-
    Abschnitt): True, wenn fuer `table_id` bereits IRGENDEIN Completion-Plan
    OHNE passendes `__final.json` existiert -- ein bereits gewonnener
    Abschlussplan darf NIE durch 'leer verwerfen' entwertet werden."""
    return _open_completion_order_for_table(Path(run_dir), table_id) is not None


def has_final_record(run_dir: str | Path, table_id: str) -> bool:
    """Oeffentlicher Lesewrapper um `_table_has_final` -- s. `has_open_
    completion_plan`-Docstring fuer den Verwendungszweck."""
    return _table_has_final(run_dir, table_id)


def resolve_gm_session_history_dir(run_dir: str | Path, table_id: str) -> Path:
    """NACHZUG r4 (01_REVIEW.md "Doppelbestand vor Auswahl und Versand",
    history_discard_gate): gemeinsame Historienentscheidung fuer einen GM-
    Sitzungsordner, GENAU wie `adapters.gm_owui.GmOwuiTransport.__init__`
    sie bereits (korrekt) trifft -- `ui/tui.py`s `_discard_unplayed_solo_
    eligible` UND `recovery_ops._discard_recovery_new_section_work_present`
    nutzten bislang die reine `resolve_for_read`-Praeferenz (bounded VOR
    legacy, allein nach Verzeichnis-EXISTENZ, nicht nach tatsaechlicher
    Historie): ein leerer, nachtraeglich angelegter Digest-Ordner neben
    einem einzigen echten legacy-natuerlichen Historienordner (Kompat-
    Fenster um 200/201 Byte) lieferte dadurch faelschlich den LEEREN
    Ordner -- die vorhandene Historie wurde NIE gesehen, ein 'beweisbar
    unbenutzter' Solo-Abschnitt durfte dadurch verworfen werden, obwohl
    bereits echte Arbeit vorlag.

    Bindet stattdessen an die tatsaechlich VORHANDENE `sl_history.jsonl`:
    bevorzugt den bounded-Ordner, WENN er echte Historie traegt; sonst den
    legacy-Ordner, WENN ER sie traegt; traegt BEIDES Historie (ein bereits
    eingetretener Widerspruch), haelt `AmbiguousLegacyStateError` statt
    eine Seite stillschweigend zu bevorzugen. Fehlt beides (echter neuer
    Tisch), liefert diese Funktion wie bisher den bounded-Pfad."""
    run_dir = Path(run_dir)
    bounded_name = bounded_filename(
        kind="gm_session_dir", identity=(table_id,), natural_stem=table_id, suffix="",
    )
    bounded_dir = run_dir / "gm_sessions" / bounded_name
    legacy_name = legacy_natural_filename(natural_stem=table_id, suffix="")
    candidate_dirs = [bounded_dir]
    if legacy_name != bounded_name and len(legacy_name.encode("utf-8")) <= 255:
        candidate_dirs.append(run_dir / "gm_sessions" / legacy_name)
    history_dirs = [d for d in candidate_dirs if (d / "sl_history.jsonl").exists()]
    if len(history_dirs) > 1:
        raise AmbiguousLegacyStateError(history_dirs[0], history_dirs[1])
    return history_dirs[0] if history_dirs else bounded_dir


def _member_bound_by_open_order(
    run_dir: str | Path, chrononaut_id: str, *, strict: bool = False,
) -> bool:
    run_dir = Path(run_dir)
    completion_dir = run_dir / "completion"
    if not completion_dir.exists() and not (strict and completion_dir.is_symlink()):
        return False
    # Nur die automatische Erstveröffentlichung braucht einen vollständigen
    # Negativnachweis. Ein Lesefehler darf dort keine Freigabe ergeben.
    plans = (
        (p for p in completion_dir.iterdir() if p.name.endswith("__plan.json"))
        if strict else completion_dir.glob("*__plan.json")
    )
    for p in plans:
        try:
            plan_data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            if strict:
                raise
            continue
        # REWORK r3 (B): section_id bevorzugt aus dem Payload (s.
        # `_plan_section_id_from_payload_or_filename`), der Read erfolgt
        # deshalb jetzt VOR der Final-Pruefung (die den section_id braucht).
        section_id = _plan_section_id_from_payload_or_filename(p, plan_data)
        if _completion_final_path_for_read(run_dir, section_id).exists():
            continue
        table_id = plan_data.get("table_id")
        if strict and (not isinstance(table_id, str) or not table_id):
            raise ValueError("Offener Abschluss ohne eindeutigen Tisch.")
        if not table_id:
            continue
        try:
            bound_table = Table.load(run_dir, table_id)
        except (OSError, json.JSONDecodeError):
            if strict:
                raise
            continue
        if strict and any(
            not isinstance(bound_table.chrononaut_ids.get(member), str) or not bound_table.chrononaut_ids[member]
            for member in bound_table.members
        ):
            raise ValueError("Offener Abschluss mit unklarer Figurenbindung.")
        if chrononaut_id in bound_table.chrononaut_ids.values():
            return True
    return False


def find_bound_active_unplayed_table(
    run_dir: str | Path, ready_chrononaut_ids: dict[str, str], bound_table_ids: dict[str, str],
    *, marker: str | None = None,
    marker_matches: "Callable[[str, str, str, str], bool] | None" = None,
    ai_personas: "frozenset[str] | None" = None,
) -> "Table | None":
    """R2-Nachzug (Hauptbefund 2, MAIN-DATENWEGENTSCHEIDUNG-TISCHWIEDERAUFNAHME.md
    Punkt 1-2): liefert einen bereits angelegten, `active`, noch NICHT
    gespielten Tisch, dem ALLE aktuell laut `locks.json` gebundenen
    Community-Mitglieder eindeutig zugeordnet sind -- OHNE das Offer-Log zu
    befragen. Das Offer-Log kann nach einem gemeinsamen Schreibausfall von
    Offer-, Antwort- UND Resolution-Append leer sein (B1), oder das Angebot
    ist dort bereits als `resolution`/`table_bound` verbraucht markiert und
    wird von `reconstruct_pending_offer_events` deshalb NICHT mehr als offen
    zurueckgegeben, obwohl der zugehoerige Tisch nie gespielt wurde (B2). Der
    Aufrufer (`ui/tui.py:_cmd_lobby_initiative`) fragt bei `confirmed_
    derivation is None` UND nicht-leerem `bound`-Roster-Mapping HIER nach,
    BEVOR er die generische "niemand frei"-Rueckkehr waehlt.

    `ready_chrononaut_ids` ist die (bereits vorhandene) persona_key ->
    chrononaut_id-Zuordnung ALLER bereiten Community-Mitglieder (bound UND
    frei); `bound_table_ids` das ebenfalls bereits vorhandene Roster-`bound`-
    Mapping (persona_key -> Tisch-ID aus `locks.json`, nur bereits gebundene
    Mitglieder). Beide kommen unveraendert aus `lobby_service.
    community_roster` -- kein zweiter Save-/Lock-Leser.

    BL1-FIX (BL1-FIX-SPEC.md, R4-Nachzug 2026-10-21): `ai_personas` ist
    OPTIONAL (Default `None` = unveraendertes Verhalten fuer Alt-Aufrufer,
    analog zum bereits bestehenden Gate in `lobby_flow.play_bound_table`).
    Wenn gesetzt: ein ansonsten gefundener Tisch, dessen Mitglieder NICHT
    VOLLSTAENDIG in `ai_personas` liegen (also in DIESEM Aufrufkontext
    ohnehin nicht ohne menschliche/fremde Entscheidung spielbar), wird NICHT
    als "der" eindeutige wiederaufnehmbare Tisch zurueckgegeben (`None`) --
    PRE-STEP faellt dann durch zu STEP 1 (freie Initiative der tatsaechlich
    auswaehlbaren Figuren), statt einen fuer DIESEN Aufruf irrelevanten
    gebundenen Tisch jedes Fenster erneut zu "gewinnen" (BL1,
    CRITIC-REPORT-R3.md: starvt sonst die gesamte Catch-up-/Vorspiel-
    Initiative fuer die tatsaechlich ausgewaehlten Kandidaten).

    R12-AUTORECOVERY-Nachzug (S2, ZR-N2-STABILISIERUNG-WEITERLAUF-2026-10-17):
    `marker`/`marker_matches` sind OPTIONAL und domain-neutral injiziert (A1 --
    kein ZEITRISS-Importat in diesem Modul), analog `TableSizePolicy`/
    `HarvestValidator`. Ohne beide Parameter bleibt das bisherige Verhalten
    (JEDES nicht-leere `sl_log` gilt als "schon gespielt") unveraendert --
    bestehende Aufrufer/Regressionen sind nicht betroffen. NUR wenn BEIDE
    gesetzt sind, wird ein nicht-leeres `sl_log` zusaetzlich gegen
    `_section_completion_recovery.find_recoverable_entry` fuer die
    deterministische Resume-Section-ID (`f"{table_id}-section"`, s.
    `lobby_flow.py:play_bound_table`) geprueft: liefert diese Pruefung einen
    EINDEUTIG positiv gebundenen Eintrag (kein `hold_reason`, volle AR2-
    Bindungspruefung -- Section-Bindung, Marker-Treffer, Generations-
    Schnappschuss), ist der Tisch trotz `sl_log` weiterhin "unplayed" im
    Sinne dieses Helfers: der bereits dauerhaft empfangene Abschluss wurde
    NIE geerntet (kein `__plan.json`, s.u.), nur die Antwort selbst ist
    schon durabel. Die Original-Request-Bindung (`request_ledger`) wird HIER
    bewusst NICHT nochmal geprueft -- das bleibt alleinige Aufgabe von
    `core/runtime.py:SectionRuntime.run_full_section`, das denselben Fund
    unmittelbar danach ERNEUT und vollstaendig (inkl. Request-Ledger-Bindung)
    prueft, bevor irgendetwas finalisiert wird. Jede Mehrdeutigkeit/jeder
    HOLD-Grund an dieser Stelle bleibt darum weiterhin `None` (konservativ
    reserviert, kein Teil-Vertrauen) -- echte Mehrdeutigkeit wird NICHT hier,
    sondern beim tatsaechlichen Resume-Versuch sichtbar gemacht.

    Liefert `None` (kontrolliert "nicht zuverlaessig zuordenbar"), wenn:
    - die gebundenen Mitglieder auf mehr als eine Tisch-ID verweisen
      (uneindeutig -- kein Raten, welcher der "der" Tisch ist);
    - die Tisch-Datei nicht ladbar ist (fehlt/korrupt);
    - der Tisch nicht `active` ist (z.B. bereits geschlossen -- ein
      geschlossener Tisch wird NIE wiederbelebt);
    - bereits ein offener Abschnitt (`__plan.json` ohne `__final.json`)
      existiert -- das ist der bereits bestehende, hier NICHT angefasste
      Resume-Pfad fuer einen BEGONNENEN Abschnitt;
    - der Tisch bereits ein `__final.json` traegt (widerspruechlicher
      Status, fail-closed);
    - der Tisch bereits echte SL-Historie hat (`sl_log`), also schon
      gespielt wurde -- AUSSER die neue, optionale R12-AUTORECOVERY-Pruefung
      oben erkennt darin eindeutig NUR einen noch nicht geernteten,
      dauerhaft gebundenen Abschlussbeleg fuer genau diesen Tisch;
    - `Table.chrononaut_ids` NICHT exakt mit den uebergebenen bereiten
      chrononaut_ids UND dem gebundenen Mitgliederkreis uebereinstimmt
      (Konsistenzabgleich -- kein fremder/zufaellig gleichnamiger Tisch,
      keine Teilbindung an einen anderen Tisch)."""
    run_dir = Path(run_dir)
    candidate_ids = set(bound_table_ids.values())
    if len(candidate_ids) != 1:
        return None
    (table_id,) = candidate_ids
    try:
        table = Table.load(run_dir, table_id)
    except (OSError, json.JSONDecodeError):
        return None
    if table.status != "active":
        return None
    if _table_has_final(run_dir, table_id):
        return None
    if _open_completion_order_for_table(run_dir, table_id) is not None:
        return None
    if table.sl_log:
        if marker is None or marker_matches is None:
            return None
        candidate_section_id = f"{table_id}-section"
        recoverable_entry, _hold_reason = _section_completion_recovery.find_recoverable_entry(
            table.sl_log, candidate_section_id, table_id, marker, marker_matches,
        )
        if recoverable_entry is None:
            return None
    for pk, cid in table.chrononaut_ids.items():
        if ready_chrononaut_ids.get(pk) != cid:
            return None
    for pk in bound_table_ids:
        if pk not in table.members:
            return None
    if ai_personas is not None and set(table.members) - set(ai_personas):
        return None
    return table


def find_bound_active_continuable_table(
    run_dir: str | Path, ready_chrononaut_ids: dict[str, str], bound_table_ids: dict[str, str],
    *,
    ai_personas: "frozenset[str] | None" = None,
) -> "Table | None":
    """R4-Fix1 (02_JETZT_ENTWICKELN.md §1 "Den Ein-Zug-Stillstand beheben",
    ABSCHNITT-A-ROOTCAUSE.md §5), erweitert um R4-FixB1 (B1-FIX-SPEC.md
    "Multi-Tisch-Fortsetzung"): liefert einen bereits angelegten, `active`,
    BEREITS BEGONNENEN (nicht-leeres `sl_log`), aber noch NICHT abgeschlossenen
    Tisch, dem die ZU IHM gebundenen Community-Mitglieder eindeutig zugeordnet
    sind -- damit ein begonnener organischer Tisch in jedem weiteren
    Lobbyfenster einen WEITEREN regulaeren Zug bekommt, statt nach genau einem
    Zug stillzustehen.

    MULTI-TISCH (R4-FixB1): anders als die urspruengliche Fix1-Fassung ist
    `bound_table_ids` HIER NICHT mehr auf eine einzige Tisch-ID beschraenkt --
    es werden ALLE DISTINCTen Tisch-IDs in `bound_table_ids.values()`
    durchsucht (mehrere organische Tische koennen gleichzeitig aktiv/
    fortsetzbar sein). Unter allen fortsetzbaren Kandidaten gewinnt der mit
    dem KLEINSTEN `len(sl_log)` (am wenigsten fortgeschritten -- faire
    Round-Robin-Progression statt dass ein einziger Tisch immer weiter vorab
    gespielt wird); Ties werden deterministisch nach `table_id` aufgeloest
    (kleinste ID zuerst durchsucht). Jeder Tisch wird FAIL-CLOSED PRO TISCH
    geprueft -- ein inkonsistenter/fremder/abgeschlossener Tisch wird
    uebersprungen, bricht aber NICHT die Suche nach den anderen Kandidaten ab.

    BEWUSSTE ABGRENZUNG zu `find_bound_active_unplayed_table` (NORMALE
    FORTSETZUNG getrennt von Wiederherstellung und einmaliger Endsave-Ernte,
    02 §1): diese Funktion deckt GENAU den Mid-Play-Fall ab --
    - `sl_log` ist NICHT leer (ein leerer `sl_log` ist der unplayed-/Recovery-
      Fall B1/B2 und bleibt alleinige Sache von `find_bound_active_unplayed_
      table`; diese Funktion gibt dafuer `None` zurueck);
    - KEIN `__final.json` (ein abgeschlossener Tisch wird NIE wiederbelebt);
    - KEIN offener Abschnitts-Record (`__plan.json` ohne `__final.json`) -- das
      ist der bereits bestehende, hier NICHT angefasste Finalisierungs-/Ernte-
      Resume-Pfad fuer einen bereits geernteten Abschluss.
    Die noch nicht geerntete R12-Abschlussbindung (durabler Marker im `sl_log`
    OHNE `__plan.json`) wird von `find_bound_active_unplayed_table` abgedeckt
    und von DIESEM Helfer bewusst NICHT dupliziert: der Aufrufer ruft erst
    jene Funktion (Recovery/Ernte), und NUR wenn sie `None` liefert, diese
    (reine Mid-Play-Fortsetzung) -- so bleibt die Ernte-Recovery strikt
    vorrangig (s. `lobby_flow.run_lobby_window`).

    Konsistenzpruefung PRO TISCH (fail-closed, kein fremder/teilgebundener
    Tisch, kein Raten bei widersprechenden Bindungen):
    - die zu GENAU diesem `table_id` gebundenen Mitglieder muessen eine
      Teilmenge von `table.members` sein;
    - KEIN Mitglied von `table.members`, das laut `bound_table_ids` an einen
      ANDEREN Tisch gebunden ist (widerspruechliche/ueberlappende Bindung --
      derselbe Schutz wie die urspruengliche Einzeltisch-Mehrdeutigkeitspruefung,
      jetzt pro Tisch statt global);
    - fuer jedes `pk` in `table.chrononaut_ids` muss `ready_chrononaut_ids.
      get(pk) == cid` gelten (Charakter-Identitaet, kein veralteter/ersetzter
      Spielstand).

    Die eigentliche Spielentscheidung bleibt unveraendert bei
    `play_bound_table`/`run_full_section` (resume-aware: `self._turn_idx =
    len(table.sl_log)`); dieser Helfer OEFFNET nur die Tuer zum erneuten
    Aufruf."""
    run_dir = Path(run_dir)
    candidate_table_ids = sorted(set(bound_table_ids.values()))
    best_table: "Table | None" = None
    for table_id in candidate_table_ids:
        try:
            table = Table.load(run_dir, table_id)
        except (OSError, json.JSONDecodeError):
            continue
        if table.status != "active":
            continue
        if _table_has_final(run_dir, table_id):
            continue
        if _open_completion_order_for_table(run_dir, table_id) is not None:
            continue
        if not table.sl_log:
            # Leer -> unplayed-/Recovery-Fall, NICHT hier (s. Docstring).
            continue
        if ai_personas is not None and set(table.members) - set(ai_personas):
            # R4-FixB1-STEP2-SYMMETRIE (Critic-R4-Restluecke): analog zum
            # ai_personas-Filter in `find_bound_active_unplayed_table` (PRE-STEP).
            # Ein Tisch, dessen Mitglieder NICHT vollstaendig in der aktuellen
            # Auswahl (`ai_personas`) liegen, ist in DIESEM Aufrufkontext ohnehin
            # nicht ohne fremde/menschliche Entscheidung spielbar -- er darf die
            # Fortsetzungsphase (STEP 2) fuer die tatsaechlich auswaehlbaren
            # Figuren NICHT an sich reissen (sonst dasselbe Starvation-/
            # WAITING_HUMAN-Muster wie BL1, nur ueber einen mid-play-Fremdtisch).
            # ai_personas=None (TUI-Default = alle freien) laesst alles unveraendert.
            continue
        members_bound_here = {pk for pk, tid in bound_table_ids.items() if tid == table_id}
        if not members_bound_here <= set(table.members):
            continue
        conflicting_binding = False
        for pk in table.members:
            other_tid = bound_table_ids.get(pk)
            if other_tid is not None and other_tid != table_id:
                conflicting_binding = True
                break
        if conflicting_binding:
            continue
        chrononaut_mismatch = False
        for pk, cid in table.chrononaut_ids.items():
            if ready_chrononaut_ids.get(pk) != cid:
                chrononaut_mismatch = True
                break
        if chrononaut_mismatch:
            continue
        if best_table is None or len(table.sl_log) < len(best_table.sl_log):
            best_table = table
    return best_table


def find_bound_active_open_plan_table(
    run_dir: str | Path, ready_chrononaut_ids: dict[str, str], bound_table_ids: dict[str, str],
    *, ai_personas: "frozenset[str] | None" = None,
) -> "Table | None":
    """R4-Fix-OffenerPlan (01-CODE-REVIEW.md §1 Hauptblocker, 02-AUFTRAG.md
    §1, 01-LIVE-BEFUNDE.md §2): liefert einen bereits angelegten, `active`
    Tisch mit einem bereits GEPINNTEN, aber noch NICHT finalisierten
    Abschluss-Auftrag (`__plan.json` ohne `__final.json`, s.
    `_open_completion_order_for_table`), dem die ZU IHM gebundenen
    Community-Mitglieder eindeutig zugeordnet sind.

    BEWUSSTE ABGRENZUNG zu `find_bound_active_unplayed_table` (reine
    Recovery/Ernte VOR jedem ersten GM-Turn) und `find_bound_active_
    continuable_table` (Mid-Play-Fortsetzung): BEIDE Helfer geben fuer einen
    Tisch mit offenem Abschluss-Auftrag ausdruecklich `None` zurueck (s.
    deren Docstrings) -- ein solcher Tisch ist weder "noch nicht gespielt"
    noch "normaler naechster Spielzug", sondern wartet NUR noch auf den
    bereits vorhandenen idempotenten Runtime-Resume (`core/runtime.py:
    run_full_section`, der bei `open_section_id is not None` SOFORT
    `finalize("", resume_section_id=open_section_id)` aufruft -- KEIN neuer
    GM-Turn, KEINE doppelte Reflexion/Ernte). Ohne DIESEN dritten Helfer
    erreichte der Lobby-Dispatch diesen bereits vorhandenen Resume-Zweig im
    beobachteten Mehrtisch-Zustand NIE (01-CODE-REVIEW.md §1): `find_bound_
    active_unplayed_table` verlangt zusaetzlich GENAU EINEN gebundenen Tisch
    insgesamt (`len(candidate_ids) != 1: return None`) -- bei zwei
    gleichzeitig gebundenen Tischen (hier: Trio mit offenem Plan, Duo ohne)
    liefert sie bereits VOR der Plan-Pruefung `None`. `find_bound_active_
    continuable_table` iteriert zwar bereits ueber ALLE gebundenen
    Tisch-IDs, schliesst den Tisch mit offenem Plan aber ausdruecklich aus
    und waehlt unter den VERBLEIBENDEN den am wenigsten fortgeschrittenen --
    das erklaert die beobachteten 81 weiteren Requests fuer den ANDEREN
    (Duo-)Tisch, waehrend der Trio-Tisch mit offenem Plan nie wieder
    aufgerufen wurde.

    Iteriert daher -- wie `find_bound_active_continuable_table` -- ueber
    ALLE DISTINCTen Tisch-IDs in `bound_table_ids.values()`; fail-closed PRO
    TISCH (ein inkonsistenter/fremder Tisch wird uebersprungen, bricht aber
    nicht die Suche nach anderen Kandidaten ab). Deterministisch nach
    `table_id` aufgeloest, falls mehrere Tische gleichzeitig einen offenen
    Plan haben (seltener Fall, kein Produktanspruch auf eine bestimmte
    Reihenfolge zwischen ihnen -- nur Determinismus).

    Konsistenzpruefung PRO TISCH (identisch zu `find_bound_active_
    continuable_table`, s. dortiger Docstring): die zu GENAU diesem
    `table_id` gebundenen Mitglieder muessen eine Teilmenge von
    `table.members` sein; KEIN Mitglied von `table.members`, das laut
    `bound_table_ids` an einen ANDEREN Tisch gebunden ist; fuer jedes `pk`
    in `table.chrononaut_ids` muss `ready_chrononaut_ids.get(pk) == cid`
    gelten -- eine Mehrdeutigkeit/ein fremder Zustand gibt `None`, NIE das
    aeltere/andere der widerspruechlichen Mitglieder. `ai_personas`
    (optional): ein Tisch, dessen Mitglieder NICHT VOLLSTAENDIG in
    `ai_personas` liegen, wird NICHT zurueckgegeben (H-F, analog beiden
    anderen Helfern) -- der Resume selbst darf genau wie ein normaler
    Spielzug keinen KI-Treiber fuer ein nicht ausgewaehltes/menschliches
    Mitglied konstruieren."""
    run_dir = Path(run_dir)
    candidate_table_ids = sorted(set(bound_table_ids.values()))
    for table_id in candidate_table_ids:
        try:
            table = Table.load(run_dir, table_id)
        except (OSError, json.JSONDecodeError):
            continue
        if table.status != "active":
            continue
        if _table_has_final(run_dir, table_id):
            continue
        if _open_completion_order_for_table(run_dir, table_id) is None:
            continue
        if ai_personas is not None and set(table.members) - set(ai_personas):
            continue
        members_bound_here = {pk for pk, tid in bound_table_ids.items() if tid == table_id}
        if not members_bound_here <= set(table.members):
            continue
        conflicting_binding = False
        for pk in table.members:
            other_tid = bound_table_ids.get(pk)
            if other_tid is not None and other_tid != table_id:
                conflicting_binding = True
                break
        if conflicting_binding:
            continue
        chrononaut_mismatch = False
        for pk, cid in table.chrononaut_ids.items():
            if ready_chrononaut_ids.get(pk) != cid:
                chrononaut_mismatch = True
                break
        if chrononaut_mismatch:
            continue
        return table
    return None


def write_target_available(path: Path, *, replace: bool = False) -> bool:
    """Prüft die für den seriellen Schreiber erforderlichen Rechte, ohne zu schreiben.

    Eine schon vorhandene Tempdatei behält beim Umbenennen ihren Modus.
    Die Veröffentlichung muss anschließend auch gelesen werden können.
    Beim Ersetzen des Ziels selbst sind dagegen die Verzeichnisrechte maßgeblich.
    """
    try:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            return False
        if not replace and path.is_file():
            return os.access(path, os.R_OK | os.W_OK)
        parent = path.parent
        while not parent.exists() and parent.parent != parent:
            if parent.is_symlink():
                return False
            parent = parent.parent
        return parent.is_dir() and os.access(parent, os.W_OK | os.X_OK)
    except OSError:
        return False


def _current_save_versions_dir(current_saves_dir: Path, persona_key: str) -> Path:
    return current_saves_dir / f"{persona_key}__versions"


def _latest_version_number(versions_dir: Path) -> int | None:
    """Nur ein fehlender oder nachweislich leerer Bestand hat keine Nummer.

    glob kann Zugriffsfehler verschlucken. Bei unklarer Aufzählung müssen
    Vorbereitung und Schreiber anhalten, damit keine Version ersetzt wird.
    """
    try:
        entries = os.scandir(versions_dir)
    except FileNotFoundError:
        if versions_dir.is_symlink():
            raise
        return None
    with entries:
        if not os.access(versions_dir, os.X_OK):
            raise PermissionError(f"Versionsverzeichnis nicht durchsuchbar: {versions_dir}")
        stems = (Path(entry.name).stem for entry in entries if entry.name.endswith(".json"))
        return max((int(stem) for stem in stems if stem.isdigit()), default=None)


def _next_current_save_version_seq(versions_dir: Path) -> int:
    return (_latest_version_number(versions_dir) or 0) + 1


def _current_save_version_tmp_path(versions_dir: Path, seq: int) -> Path:
    return versions_dir / f".{seq:04d}.json.tmp"


def _write_current_save_version(current_saves_dir: Path, persona_key: str, block: dict) -> Path:
    versions_dir = _current_save_versions_dir(current_saves_dir, persona_key)
    versions_dir.mkdir(exist_ok=True)
    seq = _next_current_save_version_seq(versions_dir)
    version_path = versions_dir / f"{seq:04d}.json"
    # Auch ein unerwartet belegtes Ziel darf nie als neue Version dienen.
    if version_path.exists() or version_path.is_symlink():
        raise FileExistsError(version_path)
    tmp_path = _current_save_version_tmp_path(versions_dir, seq)
    tmp_path.write_text(json.dumps(block, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(version_path)
    return version_path


def _newest_current_save_version(current_saves_dir: Path, persona_key: str) -> "tuple[int, dict] | None":
    """R5 B (ZR-BETREIBER-GASTERSCHAFFUNG-20261105-R5, 01_NACHZUG.md §3,
    GUEST-OPERATOR.md §4, STATIC-CROSSCHECK (a)): liefert `(seq, block)` der
    HOECHSTEN vorhandenen Versionsdatei fuer `persona_key`, oder `None`, wenn
    keine existiert bzw. die hoechste nicht lesbar ist. Reiner Lesevorgang,
    keine Auswahl-/Rekonstruktionslogik -- dient ausschliesslich der
    idempotenten Wiederaufnahme eines bereits GESCHRIEBENEN Versionsschritts
    in `publish_current_save` (Unterbrechung zwischen Versionsdatei und
    State-Zeiger)."""
    versions_dir = _current_save_versions_dir(current_saves_dir, persona_key)
    seq = _latest_version_number(versions_dir)
    if seq is None:
        return None
    try:
        block = json.loads((versions_dir / f"{seq:04d}.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return seq, block


class CurrentSaveUnavailableError(RuntimeError):
    """I4-Nachzug Vertrag §3 B: ein BEKANNTER, bereits veroeffentlichter
    Current-Save (gueltige `current_save_version`-Ref mit Sequenznummer)
    konnte gerade NICHT gelesen werden (I/O-/Parsefehler an der
    referenzierten Versionsdatei) -- klar unterschieden von 'noch keine
    Fassung vorhanden' (dafuer liefert `load_current_save` weiterhin `None`,
    UNVERAENDERT). Aufrufer, fuer die dieser Unterschied sicherheitsrelevant
    ist (z.B. ein Aktivfigurenwechsel, der die AUSGEHENDE Fassung sichern
    muss, bevor er eine neue Figur aktiviert), verwenden `load_current_save_
    or_raise` statt `load_current_save` und muessen diesen Fehler
    kontrolliert behandeln, statt den Uebergang mit einer stillen 'kein Save
    vorhanden'-Annahme fortzusetzen."""


def _current_save_version_path(
    run_dir: Path, persona_key: str, persona_state_store: PersonaStateStore, states_dir: Path,
) -> Path | None:
    """Gemeinsame Ref-Aufloesung fuer `load_current_save`/`load_current_
    save_or_raise`: liefert den Pfad der referenzierten Versionsdatei, oder
    `None`, wenn (noch) gar keine gueltige Ref fuer diesen `run_dir`
    existiert -- in BEIDEN Funktionen identisch. Der Unterschied zwischen
    ihnen liegt einzig darin, wie sie einen anschliessenden Lesefehler AN
    dieser (dann bekannten) Datei behandeln."""
    try:
        state = persona_state_store.load_state(persona_key, states_dir=states_dir)
    except FileNotFoundError:
        return None
    ref = state.get(_CURRENT_SAVE_REF_FIELD)
    if not isinstance(ref, dict) or ref.get("run_id") != _run_id(run_dir):
        return None
    seq = ref.get("seq")
    if seq is None:
        return None
    return _current_save_versions_dir(run_dir / "current_saves", persona_key) / f"{int(seq):04d}.json"


def load_current_save(
    run_dir: str | Path, persona_key: str, persona_state_store: PersonaStateStore,
    states_dir: str | Path | None = None,
) -> dict | None:
    """Liest den zuletzt VEROEFFENTLICHTEN AKTUELLEN Save fuer `persona_key`.
    `persona_state_store` (A2/A6) ersetzt den frueheren globalen
    `persona_state`-Modulimport. UNVERAENDERTE Semantik (P1/P2/G2 -- kein
    pauschaler Umbau aller alten Aufrufer, I4-Nachzug Vertrag §3 B): liefert
    `None` sowohl bei echter Absenz (keine/keine gueltige Ref) ALS AUCH bei
    einem I/O-/Parsefehler an der referenzierten Versionsdatei. Aufrufer, die
    diese beiden Faelle unterscheiden MUESSEN, verwenden `load_current_save_
    or_raise`."""
    run_dir = Path(run_dir)
    if states_dir is None:
        states_dir = run_dir.parent / "states"
    version_path = _current_save_version_path(run_dir, persona_key, persona_state_store, states_dir)
    if version_path is None:
        return None
    try:
        return json.loads(version_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _has_publication_trail(run_dir: str | Path, persona_key: str) -> bool:
    """I4-Referenzvertrag (2026-09-25, Vertrag §3 A): eine eigene, NICHT
    leere `current_saves/<persona_key>__versions/`-Verzeichnisspur belegt,
    dass in diesem `run_dir` fuer `persona_key` bereits mindestens einmal
    veroeffentlicht wurde. Dient in der strengen Kette AUSSCHLIESSLICH als
    Sperr-/Unklarheitsdiagnose bei fehlendem/fehlerhaftem State oder
    fehlender/ungueltiger Ref -- NIE zur Auswahl oder Rekonstruktion einer
    Fassung aus den vorhandenen Versionsdateien.

    I4-Nachzug (2026-09-25, Fehlertransparenz-Nachzug, Vertrag §3 A Rest):
    `is_dir()` verschluckt ENOENT/ENOTDIR/EBADF/ELOOP an seinem `os.stat`-Seam
    (-> `False`) und laesst andere Fehler (z.B. EIO) roh durch; `glob()`
    verschluckt PermissionError/OSError an seinem `os.scandir`-Seam (-> leerer
    Iterator). Beide Faelle liessen einen blossen I/O-Fehler an der
    Spurpruefung faelschlich wie eine sicher leere/erstmalige Spur aussehen,
    statt wie das, was er ist: ein gerade NICHT pruefbarer Zustand. Diese
    Funktion unterscheidet die drei Zustaende jetzt transparent ueber ZWEI
    unabhaengige, fehlerbehandelte `os.scandir`-Aufrufe.

    I4-Nachzug (2026-09-25, Elternscan-Nachzug, Vertrag §3 A Rest): auch der
    ERSTE Scan (`current_saves/` selbst) unterschied bislang nicht zwischen
    "echter Erstzustand" und "gerade nicht pruefbar" -- ein pauschales
    `except (FileNotFoundError, NotADirectoryError): return False` um
    `os.scandir(current_saves_dir)` fing sowohl ein ENOENT/ENOTDIR beim
    OEFFNEN als auch waehrend der ITERATION (der `with ... as it: any(...)`
    deckt beides ab) und deutete beides als "nie angelegt" -- selbst wenn der
    Ordner tatsaechlich existiert (TOCTOU/transiente Faelle), eine echte
    DATEI statt eines Verzeichnisses dort liegt, oder die Auflistung bereits
    Eintraege geliefert hat und ERST DANACH scheitert. Die damals eingefuehrte
    Existenz-/Typpruefung war ein direktes `os.stat(current_saves_dir)`, dessen
    `FileNotFoundError` pauschal zu `False` wurde -- SELBST ein einmaliger,
    isolierter Fehlschlag dieses EINEN Probezugriffs (transient, oder ein
    dangling Symlink, den `os.stat` aufloest) wurde dadurch wieder faelschlich
    als "Ordner nachweislich nie angelegt" gewertet.

    I4-Nachzug (2026-09-25, Erstzustandsnachweis-Nachzug, Vertrag §3 A/B
    Rest): ein fehlgeschlagener `os.stat(current_saves_dir)` allein ist KEIN
    Abwesenheitsbeleg -- er sagt nur, dass DIESER EINE Zugriff gerade nicht
    aufgeloest werden konnte, nicht ob der Eintrag existiert. Die
    Existenzfrage wird jetzt vorgelagert durch eine UNABHAENGIGE, erfolgreich
    abgeschlossene Auflistung des bekannten `run_dir`-Containers beantwortet
    (kein `entry.is_dir()`/`os.path.isdir` auf die einzelnen Eintraege -- das
    waere ein zweiter, redundanter `os.stat`-Aufruf auf denselben Pfad):
    (i)   `os.scandir(run_dir)` erfolgreich, `current_saves` NICHT unter den
          Eintraegen -> `False` (positiv belegte Abwesenheit -- noch nie
          fuer irgendeinen Teilnehmer in diesem Speicherbereich
          veroeffentlicht);
    (ii)  `os.scandir(run_dir)` wirft `FileNotFoundError` (beim OEFFNEN ODER
          waehrend der ITERATION, auch nach bereits gelesenen Eintraegen wie
          `run_id.json`) -> KEINE automatische Abwesenheit -- ein begonnener,
          dann unterbrochener Scan belegt kein "nie angelegt". Statt des
          frueheren pauschalen `False` erfolgt jetzt eine EINMALIGE
          Disambiguierung gegen den bereits bekannten, festen Datencontainer
          `run_dir.parent` (dieselbe Basis wie `states_dir = run_dir.parent /
          "states"`; KEINE FS-Rekursion -- Vertrag §3 B erlaubt genau diese
          eine begrenzte Pruefung eines bereits bekannten Containers):
          - `os.scandir(run_dir.parent)` selbst schlaegt fehl (jeder
            `OSError`, inkl. erneutem `FileNotFoundError` DES CONTAINERS
            SELBST) -> `raise CurrentSaveUnavailableError` (terminale
            Grenze dieser Disambiguierung -- KEINE neue ENOENT-Ausnahme,
            kein weiteres Hoehersteigen, 02_ABNAHME: "Keine neue erlaubte
            ENOENT-Ausnahme im aeusseren Helfer");
          - `run_dir.parent` vollstaendig aufgelistet, `run_dir.name` darunter
            vorhanden -> `raise CurrentSaveUnavailableError` (der
            Speicherbereich existiert laut dieser unabhaengigen Auflistung
            nachweislich, nur seine EIGENE Auflistung ist gerade gescheitert
            -- ungeklaerte bekannte Autoritaet, kein Erstzustand);
          - `run_dir.parent` vollstaendig aufgelistet, `run_dir.name` fehlt
            darunter wirklich -> `False` (echter Erstzustand -- die einzige
            erfolgreich ABGESCHLOSSENE Auflistung kann eine Abwesenheit
            positiv belegen). Ersetzt die fruehere Docstring-Passage
            "vertraglich akzeptiert/kein Bug": diese Ausnahme war NIE Flos
            Freigabe (MAIN-QUELLENENTSCHEIDUNG.md 2026-09-25 §0);
    (iii) `os.scandir(run_dir)` wirft einen anderen `OSError` -> `raise
          CurrentSaveUnavailableError` (Speicherbereich gerade nicht
          auflistbar, Existenz von `current_saves` nicht feststellbar);
    (iv)  `current_saves` ist laut dieser Elternauflistung vorhanden (als
          Verzeichnis, Datei ODER Symlink inkl. dangling -- die Auflistung
          liest nur Namen, keinen Typ) -> Typ jetzt ueber das UNVERAENDERTE
          `os.stat(current_saves_dir)` aufloesen (folgt Symlinks):
          - JEDER `OSError` (erneutes ENOENT bei einem dangling Symlink,
            EACCES, EIO, ENOTDIR-artige Fehler) -> `raise
            CurrentSaveUnavailableError` -- der Eintrag ist durch (i)
            bereits unabhaengig als existent belegt, ein Fehler an DIESEM
            Zugriff macht ihn nicht wieder zu "nie angelegt";
          - kein Verzeichnis (`not stat.S_ISDIR(st.st_mode)`) -> `raise
            CurrentSaveUnavailableError` (struktureller Widerspruch -- eine
            vorhandene Datei am erwarteten Verzeichnispfad ist kein leerer/
            neuer Teilnehmer);
          - Verzeichnis bestaetigt -> weiter mit (v);
    (v)   `os.scandir(current_saves_dir)` darf ab hier keinen Fehler mehr als
          Abwesenheit werten: JEDER `OSError` (inkl. erneutem
          `FileNotFoundError`/`NotADirectoryError`, beim OEFFNEN oder
          waehrend der Iteration) -> `raise CurrentSaveUnavailableError`
          (unvollstaendige Enumeration ist keine erfolgreich-leere Liste);
    (vi)  `os.scandir` erfolgreich, kein Eintrag `<persona_key>__versions`
          -> `False` (echter Erstzustand fuer DIESEN Teilnehmer, auch bei
          bereits bestehender `current_saves`-Struktur anderer Teilnehmer);
    (vii) Eintrag vorhanden -> unveraenderter Kindscan (siehe unten):
    (viii) nachweislich vorhanden -- der Eintrag existiert (durch die
          UNABHAENGIGE Elternauflistung bestaetigt) und sein Inhalt enthaelt
          mindestens eine ziffern-stemmige `NNNN.json`-Datei -> `True`;
    (ix)  nicht pruefbar -- der Eintrag existiert laut Elternauflistung,
          aber sein Inhalt ist gerade nicht auflistbar (z.B. EACCES/EIO, oder
          ein erneutes ENOENT als TOCTOU-Widerspruch zur soeben bestaetigten
          Existenz) -> `raise CurrentSaveUnavailableError`.
    Sobald ein Eintrag durch eine unabhaengige Elternauflistung als existent
    belegt ist, macht ein nachfolgender Fehler beim Lesen/Aufloesen SEINES
    Inhalts die Spur nicht wieder zu einer leeren Menge (Vertrag §3 A/B) --
    unabhaengig von dessen Errno-Klasse, da die Existenz bereits unabhaengig
    belegt ist. Der `os.stat(current_saves_dir)`-Aufruf selbst bleibt dabei
    UNVERAENDERT die Nahtstelle fuer die Typaufloesung -- er entscheidet nur
    nicht mehr allein ueber Existenz."""
    run_dir = Path(run_dir)
    data_dir = run_dir.parent
    current_saves_dir = run_dir / "current_saves"
    current_saves_name = "current_saves"
    versions_name = f"{persona_key}__versions"
    try:
        with os.scandir(run_dir) as it:
            current_saves_exists = any(entry.name == current_saves_name for entry in it)
    except FileNotFoundError as e:
        # Oeffnen ODER Iteration von run_dir warf ENOENT -- das ist NICHT
        # automatisch Abwesenheit (ein bereits begonnener, dann
        # unterbrochener Scan hat schon Eintraege gesehen). Einmalige
        # Disambiguierung gegen den festen, bereits bekannten Datencontainer
        # run_dir.parent (KEINE FS-Rekursion, Vertrag §3 B).
        try:
            with os.scandir(data_dir) as dit:
                run_present = any(entry.name == run_dir.name for entry in dit)
        except OSError as e2:
            raise CurrentSaveUnavailableError(
                f"Speicherbereich {run_dir} ist gerade nicht auflistbar, und auch der "
                f"uebergeordnete Datencontainer {data_dir} ist gerade nicht auflistbar "
                f"(I/O-Fehler) -- Existenz des Publikationsverzeichnisses fuer "
                f"{persona_key!r} ist dadurch nicht feststellbar: {e2}"
            ) from e2
        if run_present:
            raise CurrentSaveUnavailableError(
                f"Speicherbereich {run_dir} ist laut vollstaendiger Auflistung von "
                f"{data_dir} vorhanden, seine eigene Auflistung ist aber gerade "
                f"fehlgeschlagen -- Existenz des Publikationsverzeichnisses fuer "
                f"{persona_key!r} ist dadurch nicht feststellbar."
            ) from e
        return False
    except OSError as e:
        raise CurrentSaveUnavailableError(
            f"Speicherbereich {run_dir} ist gerade nicht auflistbar (I/O-Fehler beim "
            f"Verzeichnis-Scan) -- Existenz des Publikationsverzeichnisses fuer {persona_key!r} "
            f"ist dadurch nicht feststellbar: {e}"
        ) from e
    if not current_saves_exists:
        return False
    try:
        parent_st = os.stat(current_saves_dir)
    except OSError as e:
        raise CurrentSaveUnavailableError(
            f"Publikationsverzeichnis fuer {persona_key!r} unter {current_saves_dir} ist laut "
            f"Elternauflistung vorhanden, aber gerade nicht pruefbar (I/O-Fehler bei der "
            f"Typaufloesung): {e}"
        ) from e
    if not stat.S_ISDIR(parent_st.st_mode):
        raise CurrentSaveUnavailableError(
            f"Publikationsverzeichnis fuer {persona_key!r} unter {current_saves_dir} ist laut "
            "Elternauflistung vorhanden, aber kein Verzeichnis (struktureller Widerspruch, kein "
            "leerer/neuer Teilnehmer)."
        )
    try:
        with os.scandir(current_saves_dir) as it:
            versions_entry_exists = any(entry.name == versions_name for entry in it)
    except OSError as e:
        raise CurrentSaveUnavailableError(
            f"Publikationsverzeichnis fuer {persona_key!r} unter {current_saves_dir} ist gerade "
            f"nicht auflistbar (I/O-Fehler beim Verzeichnis-Scan): {e}"
        ) from e
    if not versions_entry_exists:
        return False
    versions_dir = current_saves_dir / versions_name
    try:
        with os.scandir(versions_dir) as it:
            return any(
                entry.name.endswith(".json") and entry.name[: -len(".json")].isdigit()
                for entry in it
            )
    except OSError as e:
        raise CurrentSaveUnavailableError(
            f"Vorhandene Publikationsspur fuer {persona_key!r} unter {versions_dir} ist gerade "
            "nicht auflistbar (I/O-Fehler beim Verzeichnis-Scan), obwohl der uebergeordnete "
            f"Ordner den Eintrag bereits listet: {e}"
        ) from e


def _persona_state_or_raise(
    persona_state_store: PersonaStateStore, persona_key: str, states_dir: Path, run_dir: Path,
) -> dict | None:
    """I4-Nachzug Vertrag §3 A/R2: strenge Persona-State-Lesung fuer die
    Referenzkette von `load_current_save_or_raise`. `PersonaStateStore.
    load_state` selbst bleibt UNVERAENDERT (P1/P2/G2-Aufrufer) -- dieselbe
    `FileNotFoundError` kann fuer eine tatsaechlich fehlende State-Datei
    (echte Absenz) ODER einen einmaligen transienten Fehler AN einer
    vorhandenen Datei stehen. Nur die tatsaechliche Pfadexistenz entscheidet,
    welcher der beiden Faelle vorliegt -- kein gewoehnlicher Fehler an einer
    bekannten Datei wird still zu 'noch nie vorhanden' umgedeutet.

    I4-Referenzvertrag (2026-09-25, Vertrag §3 A Rest A Fall 02): eine
    tatsaechlich fehlende State-Datei ist NUR dann der legitime Erstzustand
    (`None`), wenn fuer `persona_key` in DIESEM `run_dir` noch NIE
    veroeffentlicht wurde. Existiert bereits eine eigene, nicht leere
    Versionsspur (`_has_publication_trail`), ist der fehlende State eine
    ungeklaerte bekannte Autoritaet -- Sperre statt Onboarding-/Katalog-
    fallback. Die Spur dient hier ausschliesslich als Sperrdiagnose, NIE zur
    Auswahl einer Ersatzfassung aus den vorhandenen Versionsdateien."""
    state_path = Path(states_dir) / f"{persona_key}.json"
    try:
        state = persona_state_store.load_state(persona_key, states_dir=states_dir)
    except FileNotFoundError as e:
        if state_path.exists():
            raise CurrentSaveUnavailableError(
                f"Persona-State fuer {persona_key!r} existiert unter {state_path}, ist gerade "
                f"aber nicht lesbar: {e}"
            ) from e
        if _has_publication_trail(run_dir, persona_key):
            raise CurrentSaveUnavailableError(
                f"Persona-State fuer {persona_key!r} existiert nicht unter {state_path}, es "
                "bestehen jedoch bereits eigene veroeffentlichte Save-Versionen fuer diesen "
                "Speicherbereich -- fehlender State ist hier keine Ersteinrichtung, sondern "
                "ungeklaerte Autoritaet (kein Onboarding-/Katalogfallback)."
            ) from e
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise CurrentSaveUnavailableError(
            f"Persona-State fuer {persona_key!r} unter {state_path} ist gerade nicht "
            f"lesbar/parsebar: {e}"
        ) from e
    # Eine strukturell unerwartete Form (z.B. ein JSON-Array statt eines
    # Objekts) ist weder ein Lese- noch ein Parsefehler -- ohne diese
    # Pruefung erreicht sie den Aufrufer als rohen Attributzugriffsfehler
    # auf einer fremden Form, statt als dieselbe kontrollierte Sperre wie
    # jeder andere Persona-State-Defekt hier.
    if not isinstance(state, dict):
        raise CurrentSaveUnavailableError(
            f"Persona-State fuer {persona_key!r} unter {state_path} hat keine erwartete "
            "Objektform -- kontrolliert als gerade nicht verfuegbar behandelt, kein "
            "Attributzugriff auf eine fremde Form."
        )
    return state


def _run_id_or_raise(run_dir: str | Path) -> str | None:
    """I4-Nachzug Vertrag §3 A/R2: nicht-schreibende, strenge run_id-Lesung
    fuer die Referenzkette von `load_current_save_or_raise`. Anders als
    `_run_id()` (P1-Semantik, UNVERAENDERT fuer alle anderen/schreibenden
    Aufrufer) initialisiert diese Variante NIE eine neue run_id: eine
    fehlende `run_id.json` ist hier echte Absenz (`None`, noch nie ein
    Speicherbereich veroeffentlicht -- kein Init-Write), ein gewoehnlicher
    Lese-/Parsefehler AN einer VORHANDENEN Datei ist eine bekannte, gerade
    nicht pruefbare Autoritaet (`CurrentSaveUnavailableError`) -- kein
    stiller Rueckfall auf 'noch nie da' und kein Neuaufbau."""
    run_dir = Path(run_dir)
    p = _run_id_path(run_dir)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise CurrentSaveUnavailableError(
            f"run_id-Datei {p} ist registriert, aber gerade nicht lesbar/parsebar: {e}"
        ) from e
    if isinstance(data, dict):
        rid = data.get("run_id")
        if isinstance(rid, str) and rid:
            return rid
    raise CurrentSaveUnavailableError(
        f"run_id-Datei {p} existiert, enthaelt aber keine gueltige run_id — bekannte "
        "Autoritaet mit unklarem Inhalt (kein Neuaufbau)."
    )


def _current_save_version_path_or_raise(
    run_dir: Path, persona_key: str, persona_state_store: PersonaStateStore, states_dir: Path,
) -> Path | None:
    """I4-Nachzug Vertrag §3 A/R2: strenges Gegenstueck zu
    `_current_save_version_path`, ausschliesslich fuer `load_current_save_
    or_raise`. Persona-State, run_id und der Ref-Abgleich bilden hier EINE
    zusammenhaengende strenge Lesekette -- ein gewoehnlicher Fehler an
    irgendeinem noetigen, bereits existierenden Kettenglied wird NICHT still
    in 'noch nie vorhanden' umgedeutet (`CurrentSaveUnavailableError` statt
    `None`). Echte Absenz (State-Datei existiert wirklich nicht) bleibt
    weiterhin `None`, OHNE die run_id ueberhaupt zu pruefen (kein Init-Write,
    Erstzustand bleibt moeglich, Test 07). `load_current_save`s eigene,
    fehlertolerante `_current_save_version_path` bleibt davon UNBERUEHRT
    (kein pauschales Umschreiben aller P1-Loader).

    I4-Referenzvertrag (2026-09-25, Vertrag §3 A/B Rest A/B Fall 03/04/05):
    - Fall 03: eine fehlende/unvollstaendige Ref (kein Ref-Objekt, `null`,
      leeres Objekt, fehlende/`null`-Sequenz) ist bei vorhandener eigener
      Publikationsspur (`_has_publication_trail`) ebenfalls eine ungeklaerte
      bekannte Autoritaet, keine Ersteinrichtung -- Sperre statt `None`. Ohne
      Spur bleibt `None` (Erstzustand, Test 07) unveraendert.
    - Fall 04: eine formal gueltige Ref, die auf einen ANDEREN tatsaechlich
      angelegten Speicherbereich (`run_id`) verweist, ist ein
      Zuordnungsproblem -- Sperre statt stiller `None`/Onboardingfreigabe,
      NIE Erben des lokalen Bereichs oder Umschreiben der Ref.
    - Fall 05: die Sequenznummer muss ein echter `int` (kein `bool`, keine
      Bruchzahl) sein -- kein `int()`-Coerce auf eine bestehende aeltere
      Version; dokumentierte Bestandsformen (echter `int`) bleiben gueltig."""
    state = _persona_state_or_raise(persona_state_store, persona_key, states_dir, run_dir)
    if state is None:
        return None
    ref = state.get(_CURRENT_SAVE_REF_FIELD)
    if not isinstance(ref, dict) or ref.get("seq") is None:
        if _has_publication_trail(run_dir, persona_key):
            raise CurrentSaveUnavailableError(
                f"Persona-State fuer {persona_key!r} hat keine gueltige "
                f"{_CURRENT_SAVE_REF_FIELD!r}-Referenz ({ref!r}), es bestehen jedoch bereits "
                "eigene veroeffentlichte Save-Versionen -- fehlende/unvollstaendige Ref ist hier "
                "keine Ersteinrichtung, sondern ungeklaerte Autoritaet (kein Raten einer "
                "Ersatzfassung aus vorhandenen Versionen)."
            )
        return None
    seq = ref["seq"]
    if not isinstance(seq, int) or isinstance(seq, bool):
        raise CurrentSaveUnavailableError(
            f"Persona-State fuer {persona_key!r} hat eine {_CURRENT_SAVE_REF_FIELD!r}-Referenz "
            f"mit ungueltiger Sequenzform ({seq!r}, Typ {type(seq).__name__}) -- Bool/Bruchzahl/"
            "sonstige Werte werden nicht auf eine bestehende aeltere Version gekuerzt "
            "(kein int()-Coerce)."
        )
    current_run_id = _run_id_or_raise(run_dir)
    if current_run_id is None:
        # Eine vorhandene Ref referenziert einen Speicherbereich, der noch
        # nie eine eigene run_id hatte -- widerspruechliche bekannte
        # Autoritaet, kein Neuaufbau/kein Raten.
        raise CurrentSaveUnavailableError(
            f"Persona-State fuer {persona_key!r} referenziert einen Speicherbereich ({run_dir}), "
            "der noch keine eigene run_id besitzt — widerspruechliche Ref, kein Neuaufbau."
        )
    if ref.get("run_id") != current_run_id:
        raise CurrentSaveUnavailableError(
            f"Persona-State fuer {persona_key!r} referenziert einen anderen Speicherbereich "
            f"(run_id {ref.get('run_id')!r}) als der aktuell konfigurierte run_dir "
            f"({current_run_id!r}) -- Zuordnungsproblem, keine Freigabe fuer einen alten "
            "Onboardingstand und keine automatische Uebernahme des fremden Bereichs oder "
            "Umschreiben der Ref."
        )
    return _current_save_versions_dir(run_dir / "current_saves", persona_key) / f"{seq:04d}.json"


def load_current_save_or_raise(
    run_dir: str | Path, persona_key: str, persona_state_store: PersonaStateStore,
    states_dir: str | Path | None = None, *, raw_bytes_sink: dict | None = None,
) -> dict | None:
    """Wie `load_current_save`, unterscheidet aber 'noch keine Fassung
    vorhanden' (weiterhin `None`) von 'bekannte Fassung gerade nicht lesbar'
    (`CurrentSaveUnavailableError`, s. dort) -- I4-Nachzug Vertrag §3 B. Fuer
    sicherheitsrelevante Aufrufer (aktueller Aktivfigurenwechsel in
    `ui/tui.py`), denen ein stiller Rueckfall auf 'kein Save' bei einem
    transienten Lesefehler eine bereits veroeffentlichte Fassung verlieren
    wuerde.

    I4-Nachzug (Vertrag §3 A/R2): nutzt die STRENGE Referenzkette
    (`_current_save_version_path_or_raise`, Persona-State+run_id+Ref
    gemeinsam), nicht die fehlertolerante `_current_save_version_path` von
    `load_current_save` -- ein gewoehnlicher Fehler an Persona-State ODER
    run_id einer bekannten Autoritaet erreicht dadurch ebenfalls diesen
    `CurrentSaveUnavailableError`-Pfad, nicht nur ein Fehler an der zuletzt
    referenzierten Versionsdatei.

    ZR3330-Save-Haertung: genau einen
    Rohpuffer fuer Hash, Dekodierung, Validierung und Uebernahme
    verwenden. `raw_bytes_sink` ist additiv und OPTIONAL (Default `None`
    -- jeder bestehende Aufrufer bleibt bytegleich unveraendert, da er
    diesen Parameter nicht angibt). Wird ein leeres `dict` uebergeben,
    traegt diese Funktion dort NACH einer erfolgreichen Dekodierung GENAU
    die rohen Bytes ein (`raw_bytes_sink["raw_bytes"]`), aus denen diese
    EINE Lesung dekodiert wurde -- ein Aufrufer, der zusaetzlich zum
    dekodierten Save-Objekt auch dessen Hash pruefen will (z.B. `ui/tui.py:
    _writeback_registered_guest_saves`, Guard-Bindung), liest die
    Versionsdatei dafuer NICHT ein zweites Mal separat (kein TOCTOU-Fenster
    zwischen zwei getrennten Lesungen derselben Datei)."""
    run_dir = Path(run_dir)
    if states_dir is None:
        states_dir = run_dir.parent / "states"
    version_path = _current_save_version_path_or_raise(run_dir, persona_key, persona_state_store, states_dir)
    if version_path is None:
        return None
    try:
        # ZR3330-Save-Haertung: der Wechsel auf `read_bytes()`
        # fuer JEDEN Aufrufer umging fuenf bestehende Fehlerinjektionen bei
        # `Path.read_text` (`test_i4_current_readpaths.py`) -- diese Injek-
        # tionen treffen den bisherigen strikten Leseweg, nicht `read_bytes`.
        # Nur der Gastpfad (`raw_bytes_sink is not None`, s. Docstring oben)
        # braucht die rohen Bytes fuer die EINE gemeinsame Hashpruefung; JEDER
        # andere Aufrufer bleibt beim bisherigen `read_text`-Vertrag im
        # SELBEN try-Block (derselbe Fehlervertrag, keine zusaetzliche
        # Lesung nur zum Ausloesen eines Tests).
        if raw_bytes_sink is None:
            raw = None
            decoded = json.loads(version_path.read_text(encoding="utf-8"))
        else:
            raw = version_path.read_bytes()
            decoded = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        # ZR3330-Save-Haertung (`guest.bad_utf8`): `UnicodeDecodeError` (ungueltige Bytes an
        # genau diesem Pfad) fehlte bisher im Fangbereich -- erreichte
        # ungefangen bis zum Aufrufer (`ui/tui.py:_writeback_registered_
        # guest_saves`) und brach dort die Verarbeitung JEDES weiteren
        # registrierten Gasts ab, statt wie jeder andere Lesefehler dieser
        # Funktion als `CurrentSaveUnavailableError` kontrolliert zu halten.
        raise CurrentSaveUnavailableError(
            f"Current-Save-Ref fuer {persona_key!r} verweist auf {version_path}, die gerade nicht "
            f"lesbar/parsebar ist: {e}"
        ) from e
    if raw_bytes_sink is not None:
        raw_bytes_sink["raw_bytes"] = raw
    return decoded


def current_save_ref_snapshot(
    table: Table, persona_state_store: PersonaStateStore, states_dir: str | Path,
) -> dict[str, dict | None]:
    """R12-AUTORECOVERY: reiner Lese-Schnappschuss von `_CURRENT_SAVE_REF_FIELD`
    JE Mitglied von `table`, AKTUELL zum Zeitpunkt des Aufrufs -- keine
    Validierung, keine Domaenenregel (A1/A27 bleiben unberuehrt), kein
    Schreibzugriff. `core/runtime.py:SectionRuntime.submit` ruft dies
    UNMITTELBAR VOR dem Versand einer Leader-Nachricht an die SL auf und
    bindet das Ergebnis additiv in denselben sl_log-Eintrag ein, der auch die
    Antwort selbst traegt (s. `submit_to_sl`) -- das ist dieselbe Referenz,
    die `_resume_and_harvest` spaeter (beim tatsaechlichen Abschluss) gegen
    den dann AKTUELLEN Stand vergleicht, hier aber bereits VOR jeder
    Markerpruefung/Plan-Pinnung durabel gebunden, statt sie erst beim
    Recovery frisch (und damit potenziell bereits driftend) zu lesen.

    Ein fehlender Persona-State (`FileNotFoundError`, z.B. ein Mitglied ohne
    jede bisherige Veroeffentlichung) liefert `None` fuer dieses Mitglied --
    exakt dieselbe Bedeutung wie `identity_states[pk].get(_CURRENT_SAVE_REF_FIELD)`
    an jeder bestehenden Aufrufstelle."""
    snapshot: dict[str, dict | None] = {}
    for pk in table.members:
        try:
            state = persona_state_store.load_state(pk, states_dir=states_dir)
        except FileNotFoundError:
            snapshot[pk] = None
            continue
        snapshot[pk] = state.get(_CURRENT_SAVE_REF_FIELD)
    return snapshot


def _pending_valid_cache_dir(run_dir: str | Path) -> Path:
    d = Path(run_dir) / "save_corrections" / "_pending_valid_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _pending_valid_cache_path(run_dir: str | Path, table_id: str, section_id: str, char_id: str) -> Path:
    # ENAMETOOLONG-Fix 20261218: bei einem realen Fuenfertisch ist
    # `table_id__section_id__char_id` bis zu ~367 Byte lang (s.
    # `bounded_filename`-Docstring oben) -- `.replace("/", "_")` allein
    # entschaerft nur Separatoren, begrenzt aber NICHT die Laenge.
    filename = bounded_filename(
        kind="pending_valid_cache", identity=(table_id, section_id, char_id),
        natural_stem=f"{table_id}__{section_id}__{char_id}", suffix=".json",
    )
    return _pending_valid_cache_dir(run_dir) / filename


def _pending_valid_cache_path_for_write(
    run_dir: str | Path, table_id: str, section_id: str, char_id: str,
) -> Path:
    # REWORK r4 (Finding 3): `resolve_for_mutation` statt `bounded_filename`
    # direkt, NUR fuer den tatsaechlichen Schreibziel-Aufruf (`_store_
    # pending_valid_block` unten) -- ein bereits bestehender natuerlicher
    # Alt-Cache im Kompat-Fenster `(200, 255]` wird fortgeschrieben statt
    # dupliziert (Fix-Spec Finding 3). `_pending_valid_cache_path` selbst
    # bleibt der reine, zustandslose Namensbuilder (von bestehenden Tests
    # als reine Namensberechnung genutzt).
    return resolve_for_mutation(
        _pending_valid_cache_dir(run_dir), kind="pending_valid_cache",
        identity=(table_id, section_id, char_id),
        natural_stem=f"{table_id}__{section_id}__{char_id}", suffix=".json",
    )


def _pending_valid_cache_path_for_read(
    run_dir: str | Path, table_id: str, section_id: str, char_id: str,
) -> Path:
    # REWORK r3 (Familie #4 Pending-Valid-Cache, Lesen/Loeschen kompatibel):
    # der Writer oben schreibt fuer eine Identitaet > 200 Byte einen
    # Digest-Namen. Ein Tisch im Kompat-Fenster (200, 255] Byte, dessen
    # Cache-Datei VOR diesem Fix noch unter dem natuerlichen Namen entstand,
    # wuerde vom Digest-Pfad nicht gefunden -- `resolve_for_read` findet den
    # Alt-Namen und haelt Lesen/Loeschen damit symmetrisch zum Schreiben
    # (identisches Muster wie `_completion_guard_path_for_read` /
    # `save_correction._open_round_path_for_read`).
    #
    # NACHZUG r4 (01_REVIEW.md "Doppelbestand vor Auswahl und Versand",
    # cache_twins): `resolve_for_mutation` statt `resolve_for_read` --
    # beide bevorzugen identisch den bounded- vor dem legacy-Pfad,
    # `resolve_for_mutation` wirft zusaetzlich `AmbiguousLegacyStateError`,
    # wenn BEIDE physischen Namen GLEICHZEITIG existieren, statt den
    # bounded-Treffer (Digest) stillschweigend als "die" Fassung auszuwaehlen.
    # Reiner Pfadaufloesungsaufruf ohne Seiteneffekt -- fuer einen lesenden
    # Aufrufer identisch sicher nutzbar. Der Aufrufer (`_load_pending_valid_
    # block`) laesst die Ausnahme durchreichen, `complete_section` haelt
    # kontrolliert VOR jeder Auswahl/Planbindung/Veroeffentlichung.
    return resolve_for_mutation(
        _pending_valid_cache_dir(run_dir), kind="pending_valid_cache",
        identity=(table_id, section_id, char_id),
        natural_stem=f"{table_id}__{section_id}__{char_id}", suffix=".json",
    )


def _load_pending_valid_block(
    run_dir: str | Path, table_id: str, section_id: str, char_id: str,
) -> dict | None:
    """J4-ROOTFIX (ZR-R8-LIVESYNC-PALIMPSEST-20261119-R1 Stage J Lauf 4,
    Mischgruppen-Korrektheitsfehler): schliesst die Durabilitaetsluecke, die
    Lauf 3 am Mischgruppen-Entry-Re-Entry aufgedeckt hat. Ein Mitglied B,
    dessen Block in einem FRUEHEREN -- insgesamt NUR wegen eines ANDEREN
    Mitglieds gescheiterten -- `complete_section`-Versuch bereits gueltig
    war (`_validate_harvest` hat es NICHT in `missing` gelistet), wurde
    bisher NIE durabel gepinnt (`__plan.json` entsteht erst, wenn ALLE
    Mitglieder in EINEM Durchlauf valide sind) -- B's gueltiger Stand lebte
    NUR im RAM des damaligen Prozesses. Ein spaeterer Resume/Entry-Re-Entry
    mit leerem Harvest (`finalize("", resume_section_id=...)`, s.
    `core/runtime.py`s Entry-Gates) sah B DADURCH faelschlich ebenfalls als
    `missing` -- `pursue_group_save_correction` fragte B TROTZDEM bezahlt
    nach, obwohl B's Save nie fehlerhaft war.

    Dieser rein additive Seiten-Cache (s. `_store_pending_valid_block`
    unten) schliesst GENAU diese Luecke: `complete_section` schreibt den
    zuletzt validierten Block JEDES NICHT-`missing`-Mitglieds, sobald die
    Gesamtrunde (wegen eines ANDEREN Mitglieds) scheitert, und liest ihn
    HIER zurueck, um einen sonst leeren `harvested_saves[pk]`-Eintrag VOR
    der naechsten `_validate_harvest`-Pruefung zu befuellen -- NUR fuer
    Mitglieder, die der Aufrufer selbst GAR NICHT uebergeben hat (`None`),
    NIE ein Ueberschreiben eines tatsaechlich frisch gelieferten Blocks (s.
    Aufrufstelle unten). `validate_identity` bleibt fuer JEDES Mitglied --
    auch ein aus diesem Cache befuelltes -- UNVERAENDERT scharf, da
    `_validate_harvest` den zurueckgegebenen Block ganz normal durch die
    bestehende Pruefkette laufen laesst.

    Liefert `None`, wenn kein Cache-Eintrag existiert oder er nicht zu
    `table_id`/`section_id`/`char_id` passt (Provenienz-Pruefung, kein
    blindes Vertrauen auf die zufaellig passende Dateiposition -- analog
    zur bestehenden Marker-/Memberrecord-Identitaetspruefung in
    `save_correction.pursue_group_save_correction`)."""
    p = _pending_valid_cache_path_for_read(run_dir, table_id, section_id, char_id)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if (
        not isinstance(data, dict)
        or data.get("table_id") != table_id
        or data.get("section_id") != section_id
        or data.get("char_id") != char_id
    ):
        return None
    return data.get("block")


def _store_pending_valid_block(
    run_dir: str | Path, table_id: str, section_id: str, char_id: str, block: dict,
) -> None:
    """Gegenstueck zu `_load_pending_valid_block` oben -- reiner additiver
    Seiten-Cache, ruehrt `save_corrections/<repair_key>.json` (den
    tatsaechlichen Korrekturdatensatz, von `core.save_correction` verwaltet)
    NICHT an und wird von diesem Modul selbst nie gelesen/interpretiert."""
    p = _pending_valid_cache_path_for_write(run_dir, table_id, section_id, char_id)
    p.write_text(
        json.dumps(
            {"table_id": table_id, "section_id": section_id, "char_id": char_id, "block": block},
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )


def _clear_pending_valid_block(run_dir: str | Path, table_id: str, section_id: str, char_id: str) -> None:
    """Hygiene-Gegenstueck: geschrieben, sobald `section_id` fuer `table_id`
    tatsaechlich einen Plan pinnt (danach uebernimmt der gepinnte Plan die
    alleinige Autoritaet, s. `complete_section`s `plan_path.exists()`-Zweig
    -- dieser Cache wird fuer diese `section_id` nie wieder gelesen).

    NACHZUG r2 (F3, `twins_cache`): nutzt `_pending_valid_cache_path_for_
    write` (= `resolve_for_mutation`) statt der reinen `_for_read`-Variante
    -- liegen fuer dieselbe Identitaet GLEICHZEITIG ein bounded- UND ein
    legacy-natuerlicher Cache vor, loeschte die vorherige `_for_read`-
    basierte Aufloesung NUR den bevorzugten (bounded) Treffer, der Alt-
    bestand blieb unberuehrt liegen und wurde beim naechsten Lesen wieder
    sichtbar ("nach '2' erscheint wieder '1'"). `resolve_for_mutation`
    wirft stattdessen `AmbiguousLegacyStateError` -- der Aufrufer (`complete_
    section`) haelt dann kontrolliert, OHNE eine der beiden Dateien
    anzufassen (s. dort)."""
    p = _pending_valid_cache_path_for_write(run_dir, table_id, section_id, char_id)
    if p.exists():
        p.unlink()


def _validate_harvest(
    table: Table, harvest: dict[str, dict], states_dir: str | Path,
    harvest_validator: HarvestValidator, persona_state_store: PersonaStateStore,
    *, best_effort_pks: frozenset[str] = frozenset(), run_dir: str | Path | None = None,
    section_id: str | None = None, prefer_resume_validation: bool = False,
) -> tuple[list[str], dict[str, dict], set[str]]:
    """A1/A27: alle Domaenenregeln (v7/char-id/Ein-Figur o.ae.) leben
    ausschliesslich in `harvest_validator` — dieser Kern ruft nur die zwei
    generischen Protokoll-Methoden auf.

    R4-STARTFRESH (Owner-Vertrag, additiv/OPTIONAL, Default leere Menge --
    JEDER bestehende Aufrufer ohne dieses Keyword bleibt bytegleich):
    `best_effort_pks` benennt Mitglieder, fuer die ein scheiterndes
    `validate_block` NICHT zu `missing` fuehrt (harter Reject uebersprungen)
    -- ein fehlender Block (`blk is None`) bleibt dabei IMMER `missing`,
    unabhaengig von `best_effort_pks` (es gibt nichts best-effort
    zu tolerieren). `validate_identity` bleibt fuer JEDES Mitglied
    UNVERAENDERT scharf -- der Bypass gilt NUR fuer die reine Schema-/
    Strukturpruefung. Der dritte Rueckgabewert nennt genau die Mitglieder,
    fuer die der Bypass TATSAECHLICH gegriffen hat (Teilmenge von
    `best_effort_pks ∩ table.members`, nur wenn `validate_block` fuer sie
    wirklich fehlschlug) -- der Aufrufer persistiert das ehrlich
    (`complete_section`s Plan-/Final-Markierung)."""
    missing: list[str] = []
    identity_states: dict[str, dict] = {}
    best_effort_applied: set[str] = set()
    # ZR3330-Save-Haertung:
    # `prefer_resume_validation` (additiv, Default `False` -- JEDER
    # bestehende Aufrufer bleibt bytegleich) laesst `_resume_and_harvest`
    # (Wiederaufnahme eines bereits GEPINNTEN Abschluss-Auftrags, KEIN
    # neuer Export/keine neue Adoption) bevorzugt die optionale, duck-typed
    # `validate_block_for_resume` nutzen -- faellt der Validator diese
    # Methode nicht an, bleibt `validate_block` unveraendert die Quelle
    # (Rueckwaertskompatibilitaet fuer jeden Validator ohne diese Methode).
    block_validator = harvest_validator.validate_block
    if prefer_resume_validation:
        block_validator = getattr(harvest_validator, "validate_block_for_resume", block_validator)
    for pk in table.members:
        expected_id = table.chrononaut_ids[pk]
        blk = harvest.get(pk)
        if blk is None:
            missing.append(pk)
            continue
        if not block_validator(blk, expected_id):
            if pk not in best_effort_pks:
                missing.append(pk)
                continue
            best_effort_applied.add(pk)
        try:
            state = persona_state_store.load_state(pk, states_dir=states_dir)
        except FileNotFoundError:
            missing.append(pk)
            continue
        if not harvest_validator.validate_identity(state, pk, expected_id):
            missing.append(pk)
            continue
        # ZR3330 (00_AUFTRAG.md, pending-valid/Publish-Gate): zusaetzliche,
        # OPTIONALE (duck-typed) Vorgaenger-Pruefung -- NUR aktiv, wenn der
        # Aufrufer `run_dir` mitgibt (die `_resume_and_harvest`-Revalidierung
        # eines bereits gepinnten/committeten Plans tut das NICHT, s.
        # Docstring oben) UND `harvest_validator` die optionale Methode
        # traegt. Ein fremder/abweichender Vorgaenger zaehlt wie jeder
        # andere scheiternde Block als `missing` -- kein Plan/Pin/Publish
        # fuer diesen Block, derselbe Nachforder-/HOLD-Weg wie sonst.
        if run_dir is not None:
            lineage_check = getattr(harvest_validator, "validate_lineage", None)
            if lineage_check is not None:
                own_current_block = load_current_save(run_dir, pk, persona_state_store, states_dir)
                own_state_reliable = True
                if own_current_block is None:
                    # ZR3330-Vorgaenger r2: None = Absenz ODER Lesefehler; nur
                    # hier disambiguieren. Bekannter, gerade unlesbarer Stand
                    # (`CurrentSaveUnavailableError`) ist kein Erstzustand --
                    # fremder Vorgaenger faellt wie sonst in `missing`.
                    try:
                        own_current_block = load_current_save_or_raise(run_dir, pk, persona_state_store, states_dir)
                    except CurrentSaveUnavailableError:
                        own_state_reliable = False
                if not lineage_check(blk, own_current_block, own_state_reliable=own_state_reliable):
                    missing.append(pk)
                    continue
            # ZR3330-Save-Haertung: zusaetzliche, OPTIONALE (duck-typed) Pruefung -- NUR
            # aktiv mit `run_dir` UND `section_id` (die Resume-Revalidierung
            # eines bereits gepinnten Plans gibt wie `validate_lineage` oben
            # KEINS von beiden mit) UND wenn `harvest_validator` die
            # optionale Methode traegt. Ein schema-/bindungs-valider Block,
            # der eine fuer DIESE Figur/Section bereits terminal GEHALTENE
            # Korrektur (z.B. `structural_cap_overflow_silent_trace_loss`)
            # unveraendert wiederholt, darf NICHT allein deshalb als
            # regulaerer FRISCHER Abschluss durchgehen, weil er -- anders
            # als beim Korrekturpfad -- schema-valide eintraf (z.B. innerhalb
            # des Rosterzeilen-Caps liegt): die fehlende Spur bleibt
            # prüfbar, auch wenn der Entwurf nur umsortiert ist.
            if run_dir is not None and section_id is not None:
                recurrence_check = getattr(harvest_validator, "validate_not_recurring_rejected_hold", None)
                if recurrence_check is not None and not recurrence_check(
                    blk, run_dir=run_dir, table_id=table.table_id, section_id=section_id, char_id=expected_id,
                ):
                    missing.append(pk)
                    continue
        identity_states[pk] = state
    return missing, identity_states, best_effort_applied


def _completion_guard_is_consistent(
    run_dir: Path, guard_path: Path, *, table_id: str, section_id: str,
    persona_key: str, chrononaut_id: str,
    published_ref: dict | None = None, plan_entry: dict | None = None,
    known_version_bytes: bytes | None = None,
) -> bool:
    """REWORK r4 (Finding 2, Prioritaet 1 -- SIBYLLE-Falscherfolg): eine
    vorhandene Guard-Datei darf einen Write NUR ueberspringen (`_resume_and_
    harvest` unten) bzw. Finalisierung/Lock-Release NUR erlauben
    (`finalize_section_after_reflection` unten), wenn sie NACHWEISLICH zu
    GENAU dieser Identitaet gehoert UND in sich konsistent ist (Status,
    gespeicherte Version, Hash, urspruengliche Referenzen) -- eine fremd-
    gebundene, leere oder unlesbare Datei an diesem Pfad ist KEIN Beleg fuer
    einen tatsaechlichen frueheren Abschluss dieses Mitglieds (belegt durch
    `offline/BEOBACHTUNG.json`: ein fremder/leerer Guard liess den Lauf
    bisher trotzdem `completion_success`/`closed` melden, obwohl SIBYLLE nie
    neu publiziert wurde).

    Prueft: Identitaetsfelder (`table_id`/`section_id`/`chrononaut_id`/
    `persona_key`/`status=="completed"`), UND dass die referenzierte
    Versions-/Current-Save-Datei tatsaechlich existiert UND ihr Inhalt zum
    gespeicherten `save_sha256` passt -- eine reine Existenzpruefung des
    Guards allein (die bisherige, fehlerhafte Pruefung) wird hier NICHT
    wiederholt.

    NACHZUG r2 (F1, Finding 2-Rest -- SIBYLLE-Falscherfolg bleibt moeglich,
    wenn NUR der Guard selbst konsistent aussieht): drei zusaetzliche
    Haertungen, additiv/OPTIONAL (Default `None` -- der bestehende Aufruf
    aus `finalize_section_after_reflection`s rein defensiver, dokumentiert
    nie-im-Produktpfad-erreichbarer Vorbedingungspruefung bleibt dadurch
    bytegleich unveraendert, da er beide neuen Parameter nicht angibt):

      1. Ein gleichzeitig bestehender bounded- UND legacy-natuerlicher Pfad
         fuer GENAU diese Guard-Identitaet (`chrononaut_id`/`section_id`)
         ist ein unaufgeloester Widerspruch -- `guard_path` (von
         `_completion_guard_path_for_read` geliefert) wuerde den bounded-
         Pfad still bevorzugen und den Zwilling NIE melden. Diese reine
         Pfadberechnung (kein Write) deckt genau das auf.
      2. `published_ref` (wenn angegeben) ist der GERADE FRISCH geladene
         `identity_states[pk].get(_CURRENT_SAVE_REF_FIELD)`-Stand (der
         tatsaechlich AKTUELL veroeffentlichte Verweis) -- er MUSS exakt
         der vom Guard referenzierten Version entsprechen (`run_id`+`seq`
         aus `save_path`). Ohne diese Pruefung genuegte ein unveraendert
         konsistenter Guard, OBWOHL der veroeffentlichte `current_save_
         version` zwischenzeitlich extern auf eine AELTERE Generation
         zurueckgesetzt wurde (H5 allein haertet nur den Direktpfad, nicht
         den tatsaechlich massgeblichen Ladeverweis).
      3. `plan_entry` (wenn angegeben) ist der gepinnte Plan-Eintrag dieses
         Mitglieds (`members_plan[pk]`) -- sein `"save"`-Feld MUSS dem
         Inhalt der vom Guard referenzierten Version entsprechen. Ohne
         diese Pruefung koennte ein NACH dem Pinnen inhaltlich veraenderter
         Plan (gleiche Identitaet, andere Save-Generation) unbemerkt
         bleiben, weil der Guard selbst unveraendert auf die ECHTE,
         korrekte Version zeigt.

    NACHZUG r3 (Vera-NO-GO F1-Rest -- `published_ref=None` machte den Guard
    wieder blind): Haertung 2 oben griff nur, wenn `published_ref` angegeben
    war (`if published_ref is not None:`). Ein Aufrufer im Resume-Kontext
    uebergibt aber IMMER `plan_entry` (non-None, `members_plan[pk]`), waehrend
    `published_ref` ein reines `identity_states[pk].get(_CURRENT_SAVE_REF_
    FIELD)` ist -- fehlt/wurde geloescht das Feld im Live-State, ist das
    Ergebnis `None`, OBWOHL eine echte Completion dieses Feld IMMER setzt
    (s. Schreibpfad oben, `state[_CURRENT_SAVE_REF_FIELD] = ...` vor dem
    Guard-Write). Dieses `None` war bisher ununterscheidbar von "Aufrufer
    will bewusst keine Bindung" (Finalize-Pfad, der `plan_entry` NIE
    uebergibt) und liess die Pruefung wieder auf Identitaet+Hash allein
    zurueckfallen -- exakt der v1-Fallback, den diese Funktion schliessen
    soll. Analog zu `_current_save_version_path_or_raise` (fehlende Ref BEI
    vorhandener Publikationsspur ist dort `CurrentSaveUnavailableError`,
    NICHT `None`/Skip): ist `plan_entry` angegeben (Resume-Kontext) UND
    `published_ref` ist `None`, ist das ein ungeklaerter Widerspruch
    (Completed-Guard ohne Live-Ref) -- `False`, KEIN Blind-Fallback. Der
    Finalize-Pfad (`plan_entry=None`) ist davon unberuehrt, da dort
    `published_ref=None` weiterhin "keine Bindung angefordert" bedeutet.

    Jede dieser Pruefungen liefert bei Widerspruch `False` (kontrollierter
    Halt beim Aufrufer, s. dort) -- KEIN Auto-Reset, KEIN Ueberschreiben,
    Bytes bleiben unveraendert."""
    try:
        resolve_for_mutation(
            run_dir / "completion", kind="completion_guard", identity=(chrononaut_id, section_id),
            natural_stem=f"{chrononaut_id}__{section_id}", suffix=".json",
        )
    except AmbiguousLegacyStateError:
        return False
    try:
        data = json.loads(guard_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    if (
        data.get("table_id") != table_id
        or data.get("section_id") != section_id
        or data.get("chrononaut_id") != chrononaut_id
        or data.get("persona_key") != persona_key
        or data.get("status") != "completed"
    ):
        return False
    save_path = data.get("save_path")
    current_save_path = data.get("current_save_path")
    save_sha256 = data.get("save_sha256")
    if not isinstance(save_path, str) or not isinstance(current_save_path, str) or not isinstance(save_sha256, str):
        return False
    try:
        # ZR3330-Save-Haertung: genau EIN
        # Puffer fuer Hash/Dekodierung/Validierung/Uebernahme -- keine
        # zweite ungeschuetzte Lesung. Ein Aufrufer, der die Versions-
        # datei fuer DIESE Pruefung bereits SELBST gelesen hat (der private
        # Gast-Rueckschreibpfad, s. `ui/tui.py:_confirmed_guest_save_
        # identity`), uebergibt genau diesen Puffer -- ein zweiter,
        # unabhaengiger Plattenzugriff auf dieselbe Datei entfiele sonst
        # genau das Zeitfenster, das der bereits bestehende Einzelpuffer-
        # Vertrag schliessen soll (`between_reads`). Jeder andere
        # Aufrufer (kein `known_version_bytes`) bleibt bytegleich.
        version_bytes = known_version_bytes if known_version_bytes is not None else (run_dir / save_path).read_bytes()
        current_bytes = (run_dir / current_save_path).read_bytes()
    except OSError:
        return False
    actual_sha256 = hashlib.sha256(version_bytes).hexdigest()
    if actual_sha256 != save_sha256:
        return False
    try:
        actual_save = json.loads(version_bytes.decode("utf-8"))
        direct_save = json.loads(current_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not _json_values_equal(direct_save, actual_save):
        # Auch im Ueberspringpfad muss die bestehende Zuordnung
        # vollstaendig geprueft werden --
        # die bisherige Pruefung bestaetigte fuer `current_save_path` nur
        # dessen EXISTENZ (`.stat()`), nie seinen INHALT -- ein nachtraeglich
        # verfaelschter direkter Spiegel (z.B. `cut_bad_first`) bestand den
        # Guard damit trotzdem, obwohl `load_current_save` genau diese
        # Datei liest. Der direkte Spiegel MUSS inhaltlich der kanonischen
        # Version entsprechen, sonst ist der Guard KEIN Beleg fuer einen
        # tatsaechlich konsistenten Stand.
        return False
    if plan_entry is not None and published_ref is None:
        # NACHZUG r3 (F1-Rest): Resume-Kontext (plan_entry uebergeben), aber
        # keine Live-Referenz -- ungeklaerter Widerspruch (eine echte
        # Completion setzt die Referenz immer VOR dem Guard-Write), kein
        # Blind-Fallback auf Identitaet+Hash allein.
        return False
    if published_ref is not None:
        try:
            guard_seq = int(Path(save_path).stem)
        except ValueError:
            return False
        # NACHZUG r4 (01_REVIEW.md "SIBYLLE vor dem Ueberspringen und vor der
        # Freigabe", Guard-Vergleich): `published_ref != {...}` allein nutzt
        # Pythons `==`, bei dem `2.0 == 2` gilt -- ein durch `float`-Drift
        # (JSON-Rundung, externer Schreibfehler) auf `2.0` statt `2` gesetztes
        # `seq` haette die Identitaetspruefung bislang stillschweigend
        # bestanden. Derselbe Vertrag wie der strikte Leader (echter `int`,
        # kein `bool`) wird hier ZUERST erzwungen, bevor der eigentliche
        # Wertevergleich ueberhaupt stattfindet.
        published_seq = published_ref.get("seq") if isinstance(published_ref, dict) else None
        if not isinstance(published_seq, int) or isinstance(published_seq, bool):
            return False
        if published_ref != {"run_id": _run_id(run_dir), "seq": guard_seq}:
            return False
        # NACHZUG r4 (01_REVIEW.md "SIBYLLE", "erwartete Pfade"): `save_path`/
        # `current_save_path` muessen GENAU den kanonischen Pfaden fuer
        # DIESE Person/Sequenznummer entsprechen -- ein gleich benannter
        # Pfad an ANDERER Stelle (z.B. eine Sicherungskopie) mit zufaellig
        # korrektem Hash ist KEIN Beleg fuer den tatsaechlich aktiven,
        # kanonischen Stand. Der strikte Leader (`load_current_save_or_
        # raise`) liest ausschliesslich den kanonischen Pfad -- ein Guard,
        # der auf eine Kopie verweist, darf diesen Vertrag nicht umgehen.
        expected_save_path = f"current_saves/{persona_key}__versions/{guard_seq:04d}.json"
        expected_current_save_path = f"current_saves/{persona_key}.json"
        if save_path != expected_save_path or current_save_path != expected_current_save_path:
            return False
    if plan_entry is not None:
        if not _json_values_equal(plan_entry.get("save"), actual_save):
            return False
    return True


def _resume_and_harvest(
    lobby: Lobby, table: Table, section_id: str, plan_data: dict,
    states_dir: str | Path, today: str,
    guard_paths: dict[str, Path],
    harvest_validator: HarvestValidator, persona_state_store: PersonaStateStore,
) -> CompletionResult:
    """A3/D5 (PLAN-CRITIC-ABSCHLUSS.md BLOCKER, WEGKARTE §6): PHASE 1 der
    Abschluss-Autoritaet -- schreibt/aktualisiert Saves+States je Mitglied
    gemaess dem gepinnten Plan (idempotent ueber die Guard-Dateien: ein
    Retry ueberspringt bereits geschriebene Mitglieder, kein Doppelzaehlen,
    A08 unveraendert). Ruehrt WEDER den `__final`-Marker NOCH den
    Chrononaut-Lock-Release NOCH den Tisch-Status an -- das ist PHASE 2
    (`finalize_section_after_reflection`), die der Aufrufer (`core/runtime.
    py:SectionRuntime.run_full_section`) ERST NACH erfolgreicher Pflicht-
    KI-Reflexion aufruft (Test 10: eine fehlgeschlagene Pflicht-Reflexion
    haelt den Abschnitt offen/wiederaufnehmbar -- bereits geerntete
    Saves/States bleiben dabei gueltig, kein Doppelspiel bei Recovery)."""
    run_dir = lobby.run_dir
    members_plan: dict[str, dict] = plan_data.get("members", {})

    # ZR3330-Save-Haertung: die Form des Containers muss vor der
    # Iteration geprueft werden (`members_null`): ein insgesamt null-/
    # nicht-dict-foermiger `members`-Container (statt nur eines einzelnen
    # Eintrags, s. `bad_entry` unten) warf bisher bereits bei `.items()`
    # einen ungefangenen `AttributeError`, VOR jeder weiteren Pruefung.
    # Derselbe kontrollierte HOLD VOR jedem Schreibzugriff.
    if not isinstance(members_plan, dict):
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=(
                f"gepinnter Plan fuer {section_id!r} hat einen strukturell ungueltigen "
                "'members'-Container (kein Objekt) -- Abschnitt bleibt haltend (kein "
                "Teilschreibvorgang, kein Final, kein Versand)."
            ),
        )

    # ZR3330-Save-Haertung: die Mitgliedsform muss vor der Nutzung
    # geprueft werden (`bad_entry`): ein null-/nicht-
    # dict-foermiger Mitgliedseintrag (z.B. extern beschaedigter Plan) warf
    # unten (`entry.get("save")`) bisher einen ungefangenen `AttributeError`
    # -- derselbe kontrollierte HOLD VOR jedem Schreibzugriff wie jeder
    # andere strukturelle Plandefekt hier (kein Teilschreibvorgang, kein
    # Final, kein Versand).
    for _bad_pk, _bad_entry in members_plan.items():
        if not isinstance(_bad_entry, dict):
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"gepinnter Plan fuer {section_id!r} hat einen strukturell ungueltigen "
                    f"Mitgliedseintrag fuer {_bad_pk!r} -- Abschnitt bleibt haltend (kein "
                    "Teilschreibvorgang, kein Final, kein Versand)."
                ),
            )

    pinned_harvest = {pk: entry.get("save") for pk, entry in members_plan.items()}
    # R4-STARTFRESH (Owner-Vertrag): ein bereits GEPINNTER Plan ist eine
    # committete Entscheidung (s. Funktionsdocstring oben/`complete_section`s
    # `plan_path.exists()`-Zweig) -- trug er beim urspruenglichen Pinnen
    # (`complete_section`s Fresh-Zweig) fuer ein Mitglied bereits ehrlich
    # `"best_effort": True`, bleibt DIESELBE Toleranz bei jedem Resume
    # bestehen (sonst wuerde ein wiederaufgenommener best-effort-Abschluss
    # beim naechsten Prozess faelschlich wieder `missing`). Rein aus dem
    # bereits persistierten Plan abgeleitet -- KEIN neuer Parameter hier,
    # KEIN Vertrauen auf einen (ggf. gar nicht mitgegebenen) Aufrufer-Flag.
    # ZR3330-Save-Haertung: echte boolesche Werte muessen erhalten
    # bleiben (`orphan_string`): `entry.get("best_effort")`
    # allein ist eine Wahrheitswertpruefung -- ein beliebiger nicht-leerer
    # String (z.B. der Text `"false"`) ist in Python WAHR und aktivierte den
    # Bypass bisher genauso wie ein echtes `True`. Nur das echte boolesche
    # `True` (die bisher erlaubte Ausnahme) zaehlt als best-effort-Markierung.
    best_effort_pks = frozenset(
        pk for pk, entry in members_plan.items() if isinstance(entry, dict) and entry.get("best_effort") is True
    )
    # ZR3330-Save-Haertung: prefer_resume_
    # validation=True gilt derzeit schon vor Veroeffentlichungsnachweis --
    # das ist der Fehler. VORHER wurde die nachsichtige `validate_block_
    # for_resume` fuer JEDEN Resume bedingungslos verwendet, auch fuer den
    # ALLERERSTEN Schreibversuch eines frisch gepinnten Plans (kein Mitglied
    # hat bis hierher je eine konsistente Guard-Datei gesehen) -- ein
    # heute unzulaessiger Stand (verwaister/doppelter Roster-Verweis) kam
    # dadurch trotzdem zur regulaeren Veroeffentlichung. Die Kompatibilitaets-
    # ausnahme gilt jetzt NUR noch, wenn JEDES Mitglied bereits VOR diesem
    # Aufruf eine tatsaechlich konsistente Guard-Datei traegt (Person/Figur/
    # Tisch/Abschnitt/Live-Referenz/Version/Hash/Guard/Planinhalt passen
    # zusammen, `_completion_guard_is_consistent` -- dieselbe Pruefung wie
    # im Schreibloop unten) -- also eine lueckenlos belegte VOLLSTAENDIGE
    # fruehere Veroeffentlichung, kein blosses Vorhandensein irgendeiner
    # Datei. Fehlt dieser Nachweis fuer auch nur EIN Mitglied, validiert
    # `_validate_harvest` wieder scharf (`validate_block`) -- ein heute
    # invalider Kandidat landet dann VOR jedem Schreibzugriff in `missing`
    # und haelt (kein Teilerfolg, kein neuer Guard/Final, kein Versand).
    try:
        live_refs_before_write = current_save_ref_snapshot(table, persona_state_store, states_dir)
    except (OSError, ValueError, AttributeError) as exc:
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=f"Persona-Referenzen unlesbar ({type(exc).__name__}). Abschnitt bleibt offen.",
        )
    all_members_already_published = bool(table.members) and all(
        guard_paths[pk].exists()
        and pk in members_plan
        and _completion_guard_is_consistent(
            run_dir, guard_paths[pk], table_id=table.table_id, section_id=section_id,
            persona_key=pk, chrononaut_id=table.chrononaut_ids[pk],
            published_ref=live_refs_before_write.get(pk), plan_entry=members_plan[pk],
        )
        for pk in table.members
    )
    missing, identity_states, _best_effort_applied = _validate_harvest(
        table, pinned_harvest, states_dir, harvest_validator, persona_state_store,
        best_effort_pks=best_effort_pks, prefer_resume_validation=all_members_already_published,
    )
    if missing:
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=missing,
            reason=f"gepinnter Abschluss-Auftrag fuer {section_id!r} ist inkonsistent/unvollstaendig: {missing}.",
        )

    current_saves_dir = run_dir / "current_saves"

    # ZR3330-Save-Haertung (`conflict_
    # last`/`guard_last`): VORHER wurde dieser Schreibloop IN EINEM einzigen
    # Durchlauf je Mitglied gelesen UND sofort geschrieben -- ein erst beim
    # ZWEITEN/LETZTEN Mitglied erkannter Konflikt (bad_guard/ungueltige
    # Sequenzform/fremde Vorgaengergeneration) fuehrte zu insgesamt
    # `success=False`, hatte dabei aber fuer JEDES zuvor in DIESEM Durchlauf
    # bereits verarbeitete Mitglied unwiderruflich Current/Version/Persona-
    # State/Guard geschrieben (Teilveroeffentlichung) -- genau der verbotene
    # "Konflikt WAEHREND des Schreibens". PASS 1 prueft
    # jetzt REIN LESEND (kein einziger Schreibzugriff) ALLE Mitglieder vorab
    # auf GENAU dieselben drei Konfliktarten; nur wenn KEIN Mitglied
    # konfliktet, startet PASS 2 ueberhaupt einen Schreibzugriff -- ein vorher
    # erkennbarer Konflikt hinterlaesst dadurch `written=False` fuer ALLE
    # Mitglieder (keine Teilveroeffentlichung, keine verlorene Sperre, kein
    # erneuter Versand). `identity_states`/`members_plan`/`pinned_harvest`
    # sind bereits VOR diesem Loop (oben, `_validate_harvest`) einmalig
    # gelesen/gebunden und aendern sich durch PASS 2s Schreibzugriffe NICHT
    # rueckwirkend -- beide Paesse sehen dieselben Werte, keine Race zwischen
    # Klassifikation und Schreibzugriff innerhalb DIESES Aufrufs.
    plans: dict[str, tuple[str, object]] = {}
    for pk in table.members:
        cid = table.chrononaut_ids[pk]
        guard_path = guard_paths[pk]
        if guard_path.exists():
            if _completion_guard_is_consistent(
                run_dir, guard_path, table_id=table.table_id, section_id=section_id,
                persona_key=pk, chrononaut_id=cid,
                published_ref=identity_states[pk].get(_CURRENT_SAVE_REF_FIELD),
                plan_entry=members_plan[pk],
            ):
                plans[pk] = ("skip", None)
                continue
            # REWORK r4 (Finding 2): eine vorhandene, aber unlesbare/leere/
            # widerspruechliche/fremd gebundene Guard-Datei ist KEIN Beleg
            # fuer einen echten Vorabschluss dieses Mitglieds -- der Write
            # wird HIER NICHT faelschlich uebersprungen, aber auch NICHT
            # stillschweigend ueberschrieben (kein Send/Ernte-Fortsetzung
            # auf widerspruechlicher Grundlage). Haltend: kein falscher
            # Erfolg, kein Lockverlust (kein Finalize/Release erreicht,
            # `missing=[]` loest KEINE teure GM-Nachforderung aus), kein
            # Ueberschreiben eines evtl. echten neueren Standes.
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"vorhandene Abschluss-Guard-Datei fuer {pk!r} (chrononaut_id={cid!r}, "
                    f"section_id={section_id!r}) ist unlesbar/leer/widerspruechlich oder "
                    f"fremd gebunden -- kein Beleg fuer einen echten Vorabschluss dieses "
                    f"Mitglieds. Abschnitt bleibt haltend (kein falscher Erfolg, kein "
                    f"Lockverlust, kein Ueberschreiben, kein neuer Send)."
                ),
            )

        blk = pinned_harvest[pk]
        # ZR3330-Save-Haertung (`missing_round`): `round_no` wird unten in PASS 2 fuer JEDES nicht
        # uebersprungene Mitglied gelesen (`members_plan[pk]["round_no"]`,
        # auch im "catchup"-Zweig, obwohl dort ungenutzt) -- OHNE vorab-
        # Pruefung fuehrte ein fehlendes Feld bei einem SPAETEREN Mitglied
        # zu einem `KeyError` erst WAEHREND PASS 2, NACHDEM fuer ein
        # fruiheres Mitglied bereits geschrieben wurde (genau die verbotene
        # Teilveroeffentlichung). Dieselbe vorab-lesende
        # Pruefung wie der Konfliktabgleich unten -- ein strukturell
        # unvollstaendiger Plan haelt VOR jedem Schreibzugriff, fuer ALLE
        # Mitglieder.
        if "round_no" not in members_plan[pk]:
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"gepinnter Plan fuer {section_id!r} hat kein 'round_no' fuer {pk!r} -- "
                    "strukturell unvollstaendiger Plan, Abschnitt bleibt haltend (kein "
                    "Teilschreibvorgang, kein Final, kein Versand)."
                ),
            )
        # ZR3330-Save-Haertung (`null_round`/`false_round`): die blosse Anwesenheitspruefung oben
        # liess JEDEN vorhandenen Wert durch -- `None` erreichte PASS 2 erst
        # dort als ungefangener `TypeError` (`persona_state.update_state`s
        # `round_no <= rounds_played`, NACHDEM fuer ein frueheres Mitglied
        # bereits geschrieben wurde) und `False` (als `bool`-Unterklasse von
        # `int` von `<=` klaglos akzeptiert, `False <= 0` ist wahr) wurde
        # als "Runde bereits verarbeitet" fehlgedeutet -- ein erfolgreiches
        # Final bei unveraendertem Rundenzaehler 0. Derselbe Vertrag wie
        # der strikte Leader weiter oben (echter `int`, kein `bool`, keine
        # Bruchzahl, kein `None`) wird jetzt VORAB, fuer ALLE Mitglieder, in
        # DIESEM lesenden Durchlauf erzwungen -- kein Teilwrite, bevor
        # PASS 2 ueberhaupt startet.
        round_no_value = members_plan[pk]["round_no"]
        if not isinstance(round_no_value, int) or isinstance(round_no_value, bool):
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"gepinnter Plan fuer {section_id!r} hat fuer {pk!r} ein 'round_no' mit "
                    f"ungueltiger Form ({round_no_value!r}, Typ {type(round_no_value).__name__}) -- "
                    "weder `bool` noch `None` noch Bruchzahl ist eine zulaessige ganzzahlige "
                    "Folgerunde. Abschnitt bleibt haltend (kein Teilschreibvorgang, kein Final, "
                    "kein Versand)."
                ),
            )
        expected_prev_ref = members_plan[pk].get("expected_prev_ref")
        actual_prev_ref = identity_states[pk].get(_CURRENT_SAVE_REF_FIELD)
        # NACHZUG r5 (01_REVIEW.md "float_no_guard"): `expected_prev_ref !=
        # actual_prev_ref` nutzt Pythons `==`, bei dem `2.0 == 2` gilt -- ein
        # durch Float-Drift (JSON-Rundung, externer Schreibfehler) auf
        # `2.0` statt `2` gesetztes `seq` in der tatsaechlich bereits
        # veroeffentlichten Referenz liesse den Vergleich faelschlich
        # "keine Abweichung" melden und in den FRISCHEN Schreibzweig unten
        # fallen (erneute Veroeffentlichung/Reflexion einer Generation, die
        # bereits existiert). Die bereits veroeffentlichte Generation wird
        # deshalb VOR jeder Uebernahme strikt gegen den erwarteten Typ
        # geprueft (derselbe Vertrag wie der strikte Leader `load_current_
        # save_or_raise`/`_current_save_version_path_or_raise`, echter
        # `int`, kein `bool`, kein `int()`-Coerce) -- bei einer ungueltigen
        # Referenz sofortiger HOLD, OHNE weiteren Schreibfortschritt oder
        # Versand, alle Locks bleiben gehalten.
        if isinstance(actual_prev_ref, dict):
            actual_prev_seq = actual_prev_ref.get("seq")
            if not isinstance(actual_prev_seq, int) or isinstance(actual_prev_seq, bool):
                return CompletionResult(
                    success=False, already_completed=False, written=False,
                    members_completed=[], missing=[],
                    reason=(
                        f"veroeffentlichte Vorgaengergeneration fuer {pk!r} hat eine ungueltige "
                        f"Sequenzform -- Abschnitt bleibt haltend (kein Ueberschreiben, kein "
                        f"weiterer Schreibfortschritt, kein erneuter Versand)."
                    ),
                )
        if expected_prev_ref != actual_prev_ref:
            referenced = load_current_save(run_dir, pk, persona_state_store, states_dir=states_dir)
            if not _json_values_equal(referenced, blk):
                return CompletionResult(
                    success=False, already_completed=False, written=False,
                    members_completed=[], missing=[],
                    reason=(
                        f"Abschluss-Auftrag fuer {section_id!r} erwartet fuer {pk!r} eine andere "
                        f"Vorgaengergeneration als aktuell veroeffentlicht — Recovery abgelehnt "
                        f"(kein Ueberschreiben einer neueren Generation)."
                    ),
                )
            # ZR3330-Save-Haertung (`catchup_missing_direct`): `load_current_save` oben liest
            # AUSSCHLIESSLICH die versionierte Datei -- der "catchup"-
            # Schreibzweig in PASS 2 schreibt NUR die Guard-Datei und
            # verweist darin blind auf die direkte `current_saves/<pk>.
            # json`, OHNE sie selbst zu pruefen oder neu zu schreiben. Fehlt
            # diese direkte Datei (z.B. nach einem Teilausfall zwischen
            # Version und Direktdatei), wuerde der Guard auf eine nicht
            # existierende Datei zeigen -- dieselbe vorab-lesende Pruefung
            # wie jeder andere Konflikt hier: fehlt die fuer Final noetige
            # Konsistenz, haelt der GESAMTE Abschnitt VOR jedem Schreibzugriff
            # (kein Teilschreibvorgang, kein Final, kein Versand). Keine
            # Behauptung vollstaendiger Atomaritaet fuer spaetere Laufzeit-/
            # Hardwareausfaelle -- nur dieser EINE, vorab sichtbare Defekt.
            direct_catchup_path = current_saves_dir / f"{pk}.json"
            if not direct_catchup_path.is_file():
                return CompletionResult(
                    success=False, already_completed=False, written=False,
                    members_completed=[], missing=[],
                    reason=(
                        f"fuer {pk!r} existiert die versionierte Vorgaengergeneration, aber die "
                        f"direkte 'current_saves/{pk}.json' fehlt -- kein Beleg fuer einen "
                        "konsistenten Nachholstand. Abschnitt bleibt haltend (kein "
                        "Teilschreibvorgang, kein Final, kein Versand)."
                    ),
                )
            # ZR3330-Save-Haertung (`catchup_invalid`): die Pruefung oben verlangte bisher NUR,
            # dass die direkte Datei EXISTIERT -- ihr INHALT wurde nie gegen
            # die bereits bestaetigte versionierte Generation (`referenced`/
            # `blk`, s. oben) abgeglichen. Eine direkte Datei mit abweichendem
            # (z.B. strukturell invalidem `[]`) Inhalt bestand diese reine
            # Existenzpruefung trotzdem -- PASS 2 schrieb dafuer NUR die
            # Guard-Datei und liess sie blind auf die inhaltlich abweichende
            # Direktdatei zeigen. Derselbe Inhaltsabgleich wie direkt oberhalb
            # (`referenced != blk`) gilt jetzt auch fuer die DIREKTE Datei --
            # bei Abweichung (oder unlesbarem/invalidem Inhalt) haelt der
            # GESAMTE Abschnitt, bevor PASS 2 ueberhaupt den Guard schreibt.
            try:
                direct_content = json.loads(direct_catchup_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                direct_content = None
            if not _json_values_equal(direct_content, blk):
                return CompletionResult(
                    success=False, already_completed=False, written=False,
                    members_completed=[], missing=[],
                    reason=(
                        f"fuer {pk!r} weicht der Inhalt der direkten 'current_saves/{pk}.json' "
                        "von der bestaetigten versionierten Vorgaengergeneration ab -- kein Beleg "
                        "fuer einen konsistenten Nachholstand. Abschnitt bleibt haltend (kein "
                        "Teilschreibvorgang, kein Final, kein Versand)."
                    ),
                )
            if not write_target_available(guard_path):
                return CompletionResult(
                    success=False, already_completed=False, written=False, members_completed=[], missing=[],
                    reason=f"Abschlussbeleg für {pk!r} nicht schreibbar.",
                )
            plans[pk] = ("catchup", actual_prev_ref)
            continue
        # ZR3330-Save-Haertung (`direct_dir`/`versions_file`): PASS 2 schreibt fuer einen frischen
        # Abschluss zuerst die DIREKTE Datei (`direct_path.write_text`) und
        # danach eine neue Versionsdatei unterhalb von `<pk>__versions/`
        # (`versions_dir.mkdir(exist_ok=True)`) -- belegt ein VERZEICHNIS
        # bereits GENAU den direkten Dateipfad oder eine DATEI bereits GENAU
        # den Versionsverzeichnis-Pfad, wirft der jeweilige Schreibzugriff
        # eine ungefangene `IsADirectoryError`/`FileExistsError`, NACHDEM
        # fuer ein frueheres Mitglied in DIESEM Durchlauf bereits geschrieben
        # wurde. Dieselbe vorab-lesende Pfadtyppruefung wie jeder andere
        # Konflikt hier: ein belegter, FALSCH typisierter Pfad haelt den
        # GESAMTEN Abschnitt VOR jedem Schreibzugriff.
        fresh_direct_path = current_saves_dir / f"{pk}.json"
        fresh_versions_dir = _current_save_versions_dir(current_saves_dir, pk)
        if fresh_direct_path.exists() and not fresh_direct_path.is_file():
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"fuer {pk!r} ist der direkte Speicherpfad 'current_saves/{pk}.json' durch "
                    "ein Verzeichnis (oder einen sonstigen Nicht-Datei-Eintrag) belegt -- kein "
                    "Schreibzugriff moeglich. Abschnitt bleibt haltend (kein Teilschreibvorgang, "
                    "kein Final, kein Versand)."
                ),
            )
        if fresh_versions_dir.exists() and not fresh_versions_dir.is_dir():
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"fuer {pk!r} ist der Versionsverzeichnis-Pfad 'current_saves/{pk}__versions' "
                    "durch eine Datei (oder einen sonstigen Nicht-Verzeichnis-Eintrag) belegt -- "
                    "kein Schreibzugriff moeglich. Abschnitt bleibt haltend (kein "
                    "Teilschreibvorgang, kein Final, kein Versand)."
                ),
            )
        # ZR3330-Save-Haertung (`tmp_dir`): `_write_current_save_version`s temporaeres Schreibziel
        # (`.{seq:04d}.json.tmp`) wurde bisher NIE vorab geprueft -- ein
        # bereits EXISTIERENDES Verzeichnis genau dort (statt einer Datei)
        # erreichte die Veroeffentlichung erst als ungefangene
        # `IsADirectoryError` WAEHREND PASS 2, ggf. NACHDEM fuer ein
        # frueheres Mitglied bereits geschrieben wurde. Derselbe vorab
        # berechnete Zielpfad (`_next_current_save_version_seq`, dieselbe
        # Funktion wie der tatsaechliche Schreibvorgang -- keine zweite
        # Sequenzermittlung) wird hier rein lesend auf einen Typkonflikt
        # geprueft.
        # Dieselbe Sequenzermittlung wie der tatsaechliche Writer (`_write_
        # current_save_version`), hier rein lesend VOR jedem Write berechnet
        # -- unveraendert, solange zwischen dieser Klassifikation und PASS 2
        # fuer `pk` kein weiterer Prozess in denselben Ordner schreibt
        # (serialisierter Schreiber, s. Modulvertrag oben).
        try:
            fresh_seq = _next_current_save_version_seq(fresh_versions_dir)
        except (ValueError, OSError) as exc:
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=f"Versionsfolge fuer {pk!r} nicht bestimmbar ({type(exc).__name__}).",
            )
        if fresh_versions_dir.is_dir():
            fresh_tmp_path = _current_save_version_tmp_path(fresh_versions_dir, fresh_seq)
            if fresh_tmp_path.exists() and not fresh_tmp_path.is_file():
                return CompletionResult(
                    success=False, already_completed=False, written=False,
                    members_completed=[], missing=[],
                    reason=(
                        f"fuer {pk!r} ist das temporaere Schreibziel der naechsten Versionsdatei "
                        "durch ein Verzeichnis (oder einen sonstigen Nicht-Datei-Eintrag) belegt -- "
                        "kein Schreibzugriff moeglich. Abschnitt bleibt haltend (kein "
                        "Teilschreibvorgang, kein Final, kein Versand)."
                    ),
                )
        # ZR3330-Save-Haertung (`state_tmp`):
        # `persona_state_store.save_state` schreibt fuer diesen frischen
        # Abschluss anschliessend atomar nach GENAU dem Ziel-/Zwischenpfad,
        # den `persona_state_write_targets` liefert (dieselbe Ableitung wie
        # der Writer selbst, kein zweiter Berechnungsweg) -- ein bereits
        # EXISTIERENDES Verzeichnis genau dort erreichte die Veroeffent-
        # lichung bisher erst als ungefangene `IsADirectoryError` WAEHREND
        # PASS 2, ggf. NACHDEM fuer ein frueheres Mitglied bereits
        # geschrieben wurde. Derselbe vorab-lesende Typkonflikt-Check wie
        # jeder andere Zielpfad hier.
        fresh_state_target, fresh_state_tmp = persona_state_write_targets(states_dir, pk)
        if fresh_state_target.exists() and not fresh_state_target.is_file():
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"fuer {pk!r} ist der Persona-Zielpfad 'states/{pk}.json' durch ein "
                    "Verzeichnis (oder einen sonstigen Nicht-Datei-Eintrag) belegt -- kein "
                    "Schreibzugriff moeglich. Abschnitt bleibt haltend (kein Teilschreibvorgang, "
                    "kein Final, kein Versand)."
                ),
            )
        if fresh_state_tmp.exists() and not fresh_state_tmp.is_file():
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"fuer {pk!r} ist das temporaere Persona-Schreibziel 'states/{pk}.json.tmp' "
                    "durch ein Verzeichnis (oder einen sonstigen Nicht-Datei-Eintrag) belegt -- "
                    "kein Schreibzugriff moeglich. Abschnitt bleibt haltend (kein "
                    "Teilschreibvorgang, kein Final, kein Versand)."
                ),
            )
        # ZR3330-Save-Haertung (`history_null`):
        # `persona_state.update_state` haengt die neue Rundenerzeugung ueber
        # `st.setdefault("round_history", {})` an -- ist der Schluessel
        # bereits mit einem NICHT-dict-foermigen Wert (z.B. JSON `null`)
        # vorhanden, liefert `setdefault` genau diesen Wert zurueck
        # (kein Ersatz, der Schluessel existiert ja schon) und der folgende
        # Zuweisungszugriff wirft `TypeError`, bisher erst WAEHREND PASS 2.
        # Dieselbe Containerform-Pruefung VOR jedem Schreibzugriff wie jeder
        # andere strukturelle Defekt hier.
        existing_round_history = identity_states[pk].get("round_history")
        if "round_history" in identity_states[pk] and not isinstance(existing_round_history, dict):
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"persona state fuer {pk!r} hat ein strukturell ungueltiges 'round_history' "
                    "(kein Objekt) -- Abschnitt bleibt haltend (kein Teilschreibvorgang, kein "
                    "Final, kein Versand)."
                ),
            )
        # ZR3330-Save-Haertung (`counter_null`):
        # `identity_states[pk].get("rounds_played", 0) + 1` unten nahm bisher
        # JEDEN vorhandenen Wert ungeprueft an -- ein nicht-numerischer Wert
        # (z.B. JSON `null`) wirft dort `TypeError`, bisher ungefangen
        # waehrend dieser rein lesenden Vorab-Pruefung (betrifft also bereits
        # VOR PASS 2 kein weiteres Mitglied). Derselbe strikte
        # Zaehlervertrag wie ueberall hier: echter `int`, kein `bool`.
        existing_rounds_played = identity_states[pk].get("rounds_played", 0)
        if not isinstance(existing_rounds_played, int) or isinstance(existing_rounds_played, bool):
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"persona state fuer {pk!r} hat ein 'rounds_played' mit ungueltiger Form "
                    f"({existing_rounds_played!r}) -- Abschnitt bleibt haltend (kein "
                    "Teilschreibvorgang, kein Final, kein Versand)."
                ),
            )
        # ZR3330-Save-Haertung: bei frischer
        # Veroeffentlichung muss die Planrunde der individuellen Folgerunde
        # aus der Planerzeugung entsprechen. Die Typpruefung oben liess
        # JEDEN ganzzahligen Wert durch, auch einen, der mit der tatsaechlich
        # individuellen naechsten Runde dieses Mitglieds (zum Pinnzeitpunkt
        # GENAU `rounds_played + 1`, s. `complete_section`s Plan-Erzeugung)
        # NICHT uebereinstimmt -- ein gepinnter, aber nachtraeglich auf einen
        # falschen Wert verschobener/zurueckgesetzter/uebersprungener
        # Rundenzaehler wurde dadurch trotzdem frisch veroeffentlicht. Dieser
        # Vergleich gilt NUR fuer den FRISCHEN Zweig (ein `catchup`-Mitglied
        # hat seinen Rundenzaehler bereits in einem frueheren Versuch
        # uebernommen -- `persona_state.update_state` wird fuer ihn hier gar
        # nicht erneut aufgerufen, s. PASS 2 unten).
        expected_round_no = identity_states[pk].get("rounds_played", 0) + 1
        if round_no_value != expected_round_no:
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"gepinnter Plan fuer {section_id!r} hat fuer {pk!r} eine Planrunde "
                    f"({round_no_value!r}) ungleich der individuellen Folgerunde zum Pinnzeitpunkt "
                    f"({expected_round_no!r}) -- kein Sprung/Ueberspringen/Zurueckfallen. Abschnitt "
                    "bleibt haltend (kein Teilschreibvorgang, kein Final, kein Versand)."
                ),
            )
        # Alle frischen Mitglieder vor der ersten Publikation prüfen.
        fresh_tmp_path = _current_save_version_tmp_path(fresh_versions_dir, fresh_seq)
        fresh_version = fresh_versions_dir / f"{fresh_seq:04d}.json"
        if not (
            all(write_target_available(p) for p in (fresh_direct_path, fresh_tmp_path, fresh_state_tmp, guard_path))
            and write_target_available(fresh_state_target, replace=True)
            and write_target_available(fresh_version, replace=True)
        ):
            return CompletionResult(
                success=False, already_completed=False, written=False, members_completed=[], missing=[],
                reason=f"Schreibziel für {pk!r} nicht verfügbar. Abschnitt bleibt offen.",
            )
        # Den echten Folgezustand samt gueltigem Veroeffentlichungsverweis
        # bereits HIER (vor dem ersten Write fuer IRGENDEIN Mitglied) mit
        # den vorhandenen Methoden bilden, validieren und auf
        # Serialisierbarkeit pruefen -- ein fachlicher oder struktureller
        # Defekt an genau diesem Zustand (z.B. ein bereits vorher
        # fehlerhaftes Feld, das erst durch die Validierung sichtbar wird)
        # haelt den GESAMTEN Abschnitt, BEVOR fuer ein frueheres Mitglied in
        # PASS 2 bereits geschrieben wurde. PASS 2 verwendet GENAU diesen
        # bereits gepruefeten Zustand erneut, statt ihn ein zweites Mal zu
        # bilden.
        try:
            fresh_state = persona_state_store.update_state(
                identity_states[pk], round_no=round_no_value,
                kernereignis=f"Abschnitt {section_id} am Tisch {table.table_id} abgeschlossen.",
                now=today, datum=today, mission=section_id,
            )
            fresh_state[_CURRENT_SAVE_REF_FIELD] = {"run_id": lobby.run_id, "seq": fresh_seq}
            persona_state_store.validate_state(fresh_state)
            # JSON kann einzelne Surrogate als Escape enthalten, die ein
            # UTF-8-Writer ablehnen muss. Beide Dokumente vorab kodieren.
            json.dumps(fresh_state, ensure_ascii=False, indent=2).encode("utf-8")
            json.dumps(blk, ensure_ascii=False, indent=2).encode("utf-8")
        except _PREPARATION_ERRORS as exc:
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"Folgezustand fuer {pk!r} ist strukturell ungueltig ({type(exc).__name__}: {exc}) -- "
                    "Abschnitt bleibt haltend (kein Teilschreibvorgang, kein Final, kein Versand)."
                ),
            )
        plans[pk] = ("fresh", fresh_state)

    current_saves_dir.mkdir(exist_ok=True)
    written_any = False
    for pk in table.members:
        kind, payload = plans[pk]
        if kind == "skip":
            continue
        cid = table.chrononaut_ids[pk]
        guard_path = guard_paths[pk]
        blk = pinned_harvest[pk]
        if kind == "catchup":
            catchup_prev_ref = payload
            version_path = _current_save_versions_dir(current_saves_dir, pk) / f"{int(catchup_prev_ref['seq']):04d}.json"
            save_sha256 = hashlib.sha256(version_path.read_bytes()).hexdigest()
            direct_path = current_saves_dir / f"{pk}.json"
            guard_path.write_text(
                json.dumps({
                    "chrononaut_id": cid, "section_id": section_id, "persona_key": pk,
                    "table_id": table.table_id, "status": "completed",
                    "save_path": str(version_path.relative_to(run_dir)),
                    "current_save_path": str(direct_path.relative_to(run_dir)),
                    "save_sha256": save_sha256,
                }, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            written_any = True
            continue

        direct_path = current_saves_dir / f"{pk}.json"
        direct_path.write_text(json.dumps(blk, ensure_ascii=False, indent=2), encoding="utf-8")
        version_path = _write_current_save_version(current_saves_dir, pk, blk)
        save_sha256 = hashlib.sha256(version_path.read_bytes()).hexdigest()

        # Bereits in PASS 1 gebildeter, validierter Folgezustand (s. dort) --
        # keine zweite Bildung hier, dieselben Werte wie der vorab gepruefte
        # Zustand.
        persona_state_store.save_state(pk, payload, states_dir=states_dir)

        guard_path.write_text(
            json.dumps({
                "chrononaut_id": cid, "section_id": section_id, "persona_key": pk,
                "table_id": table.table_id, "status": "completed",
                "save_path": str(version_path.relative_to(run_dir)),
                "current_save_path": str(direct_path.relative_to(run_dir)),
                "save_sha256": save_sha256,
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        written_any = True

    return CompletionResult(
        success=True, already_completed=False, written=written_any,
        members_completed=list(table.members), missing=[],
        reason="Saves/States vollstaendig geerntet -- Pflicht-Reflexion aussteht vor endgueltigem Abschluss.",
    )


def finalize_section_after_reflection(
    lobby: Lobby, table: Table, section_id: str,
    *, persona_state_store: "PersonaStateStore | None" = None, states_dir: str | Path | None = None,
) -> CompletionResult:
    """A3/D5 (PLAN-CRITIC-ABSCHLUSS.md BLOCKER, WEGKARTE §6): PHASE 2 der
    Abschluss-Autoritaet -- wird vom Aufrufer NUR aufgerufen, wenn PHASE 1
    (`_resume_and_harvest`, ueber `complete_section`) erfolgreich war UND
    alle Pflicht-KI-Reflexionen erfolgreich waren
    (`SectionRuntime._collect_reflections` lieferte `True`). Schreibt den
    `__final`-Marker, loest ALLE Chrononaut-Locks UND markiert den Tisch
    `closed` -- exakt das, was `_resume_and_harvest`s Vorgaenger
    (`_resume_and_finalize`) vorher ATOMAR mit der Save-Ernte erledigte.
    Idempotent: existiert der `__final`-Marker bereits, ist ein weiterer
    Aufruf ein No-op-Erfolg (kein doppeltes Lock-Release/Doppel-`closed`).

    R4-STARTFRESH (Owner-Vertrag): traegt der bereits gepinnte Plan
    (`__plan.json`, s. `complete_section`s `best_effort`-Zweig) fuer
    mindestens ein Mitglied `"best_effort": True`, wird das additiv UND
    ehrlich in dasselbe `__final.json` uebernommen (`best_effort`/
    `best_effort_members`) -- KEIN Fake-DONE, der best-effort-Abschluss
    bleibt auch im geschriebenen Final sichtbar. Ein ganz normaler Abschluss
    (kein Mitglied best-effort) schreibt GENAU dieselbe `__final.json`-Form
    wie vor diesem Fix (keine neuen Schluessel).

    NACHZUG r4 (01_REVIEW.md "SIBYLLE vor dem Ueberspringen und vor der
    Freigabe pruefen"): `persona_state_store`/`states_dir` additiv/
    keyword-only, Default `None` -- JEDER bestehende Aufrufer ohne diese
    Argumente bleibt bytegleich. Werden sie mitgegeben (der einzige echte
    Produktionsaufrufer, `core/runtime.py:SectionRuntime.run_full_section`),
    prueft diese Funktion unmittelbar VOR dem ersten Lock-Release/`__final`-
    Write ein zweites Mal denselben vollen Vertrag wie der strikte Leader
    (`_completion_guard_is_consistent` MIT `published_ref`/`plan_entry`,
    nicht nur die reine Existenz-/Selbstkonsistenzpruefung von oben) -- ein
    zwischen Phase 1 und dieser Freigabe extern veraenderter/widerspruech-
    licher Live-Stand haelt kontrolliert, OHNE Erfolgsevent, Final oder
    Lockverlust."""
    # REWORK r3 (B): durchgehend die `_for_read`-Varianten -- jeder dieser
    # drei Pfade wird hier NUR gelesen (Idempotenz-/Validierungscheck); der
    # einzige Write unten (`final_path.write_text`) erfolgt ausschliesslich
    # im 'noch nicht final'-Zweig, in dem `resolve_for_read` wegen der
    # vorab bereits gepruefeten Abwesenheit ohnehin den bounded-Pfad liefert
    # (Fallback-auf-bounded-Verhalten von `resolve_for_read`, s. Report) --
    # schreibende UND lesende Seite bleiben dadurch garantiert konsistent.
    run_dir = lobby.run_dir
    final_path = _completion_final_path_for_read(run_dir, section_id)
    if final_path.exists():
        # REWORK r4 (Finding 2): eine vorhandene Final-Datei an diesem Pfad
        # muss NACHWEISLICH zu GENAU diesem Tisch/dieser section_id gehoeren,
        # bevor sie als "bereits abgeschlossen" durchgeht -- unlesbar/leer/
        # fremd gebunden ist KEIN Beleg fuer einen echten Vorabschluss
        # (identisches Prinzip wie `complete_section`s eigene `final_path`-
        # Pruefung weiter oben). Bei Mismatch faellt dieser Zweig durch und
        # die normale Guard-/Finalize-Pruefung unten greift unveraendert.
        #
        # NACHZUG r2 (F1, Analogon zu `complete_section`s `final_no_members_
        # core`-Fix): eine leere/fehlende Mitgliederliste ist KEIN Beleg,
        # WER abgeschlossen hat -- `table.members` darf hier nicht als
        # Ersatz fabriziert werden (kontrollierter Halt statt Fake-Erfolg).
        try:
            final_data = json.loads(final_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            final_data = None
        final_members = final_data.get("members") if isinstance(final_data, dict) else None
        if (
            isinstance(final_data, dict)
            and final_data.get("table_id") == table.table_id
            and final_data.get("section_id") == section_id
            and isinstance(final_members, list)
            and final_members
            # NACHZUG r4 (01_REVIEW.md "SIBYLLE", Analogon zu `complete_
            # section`s `completion_final_partial`-Fix): eine nichtleere,
            # aber zu den aktuellen Tischmitgliedern NICHT passende Liste
            # ist GENAUSO wenig ein Beleg fuer einen echten Vorabschluss
            # wie eine leere -- GENAU die aktuellen Tischmitglieder, nicht
            # irgendeine nichtleere Teilmenge.
            and set(final_members) == set(table.members)
        ):
            return CompletionResult(
                success=True, already_completed=True, written=False,
                members_completed=list(final_members), missing=[],
                reason="section_id bereits final abgeschlossen (idempotent) — kein zweiter Write.",
            )
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=(
                f"finalize_section_after_reflection: vorhandene Final-Datei fuer section_id "
                f"{section_id!r} ist unlesbar/leer/ohne verwertbare Mitgliederliste oder gehoert "
                f"zu einem anderen Tisch -- kein Beleg fuer einen echten Vorabschluss, kein "
                f"falscher Erfolg, Lock bleibt gehalten."
            ),
        )
    guard_paths = {
        pk: _completion_guard_path_for_read(run_dir, table.chrononaut_ids[pk], section_id)
        for pk in table.members
    }
    missing_guards = [
        pk for pk, p in guard_paths.items()
        if not p.exists() or not _completion_guard_is_consistent(
            run_dir, p, table_id=table.table_id, section_id=section_id,
            persona_key=pk, chrononaut_id=table.chrononaut_ids[pk],
        )
    ]
    if missing_guards:
        # REWORK r4 (Finding 2): "fehlend" schliesst jetzt eine vorhandene,
        # aber unlesbare/leere/widerspruechliche/fremd gebundene Guard-
        # Datei mit ein -- vor Abschluss/Freigabe (Lock-Release/`__final`/
        # `closed`) muss GENAU dieselbe Konsistenzpruefung wie vor dem
        # Write-Skip (`_resume_and_harvest`) gelten. In der normalen
        # Produktkette (`complete_section` -> `_resume_and_harvest` IMMER
        # unmittelbar vor diesem Aufruf) ist das bereits durch den Fix dort
        # ausgeschlossen -- dieser Pfad bleibt ein interner Aufrufer-Fehler.
        #
        # NACHZUG r5 (01_REVIEW.md "late_version"): ein nach Phase 1 SPAET
        # veraenderter Versionsinhalt (Guard-Hash passt nicht mehr zur
        # aktuellen Versionsdatei) macht genau diese Inkonsistenz wahr --
        # im Produktpfad (`persona_state_store` mitgegeben, der einzige
        # echte Aufrufer `core/runtime.py:SectionRuntime.run_full_section`)
        # ist das KEIN interner Programmierfehler, sondern ein erkannter
        # spaeter Versionskonflikt, der kontrolliert als HOLD zurueckgegeben
        # wird (Locks bleiben gehalten, kein `__final`, kein Erfolgsevent).
        # Der dokumentierte interne Fehlgebrauch OHNE `persona_state_store`
        # bleibt unveraendert ein `ValueError` (kein Nutzerpfad).
        if persona_state_store is not None:
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"finalize_section_after_reflection: Abschluss-Guard fuer {missing_guards} ist "
                    f"gegen den tatsaechlich veroeffentlichten Stand nicht mehr widerspruchsfrei "
                    f"(spaet veraenderter Versionsinhalt) -- kein Erfolgsevent, kein Final, kein "
                    f"Lockverlust, kein Ueberschreiben."
                ),
            )
        raise ValueError(
            f"finalize_section_after_reflection: PHASE 1 (Ernte) fuer section_id {section_id!r} "
            f"ist nicht vollstaendig/konsistent -- fehlende oder widerspruechliche Guard-Dateien "
            f"fuer {missing_guards} (interner Aufrufer-Fehler, kein Nutzerpfad)."
        )
    # NACHZUG r2 (F1, "ein nach Phase 1 geleerter Plan hindert die
    # Freigabe nicht"): Phase 1 (`complete_section`) pinnt `__plan.json`
    # VOR jedem Guard-Write -- der Plan ist deshalb GENAUSO Teil der
    # Phase-1-Konsistenzgrundlage wie die Guards selbst. Diese Pruefung
    # laeuft jetzt VOR dem Lock-Release (vorher gab Phase 2 Locks frei,
    # BEVOR der Plan ueberhaupt gelesen wurde): ein nach Phase 1 extern
    # geleertes/beschaedigtes/fremd gebundenes `__plan.json` haelt hier
    # kontrolliert (kein Lock-Release, kein `__final`-Write), STATT den
    # Abschnitt auf widerspruechlicher Grundlage freizugeben.
    plan_path = _completion_plan_path_for_read(run_dir, section_id)
    try:
        plan_data = json.loads(plan_path.read_text(encoding="utf-8")) if plan_path.exists() else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        plan_data = None
    # NACHZUG r4 (01_REVIEW.md "SIBYLLE", completion_late_section): der
    # Vergleich pruefte bislang NUR `table_id` -- ein waehrend der Pflicht-
    # Reflexion extern auf eine ANDERE `section_id` umgebundener Plan
    # (gleicher Tisch) bestand diese Pruefung deshalb unveraendert, obwohl
    # der Plan nicht mehr zu DIESER Section gehoert. `section_id` ist
    # GENAUSO Teil der Plan-Identitaet wie `table_id` -- ein komplett
    # FEHLENDES Feld (Altplan von VOR diesem Feld, s. `mode=="legacy"`)
    # bleibt dabei unveraendert zulaessig, NUR ein explizit ANDERER Wert
    # ist ein Widerspruch.
    if (
        not isinstance(plan_data, dict)
        or plan_data.get("table_id") != table.table_id
        or plan_data.get("section_id") not in (None, section_id)
    ):
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=(
                f"finalize_section_after_reflection: der Phase-1-Abschluss-Auftrag (__plan.json) "
                f"fuer section_id {section_id!r} ist nicht mehr lesbar/konsistent -- kein "
                f"Lock-Release, kein Final-Write auf widerspruechlicher Grundlage."
            ),
        )
    # NACHZUG r4 (01_REVIEW.md "SIBYLLE vor dem Ueberspringen und vor der
    # Freigabe pruefen"): unmittelbar VOR der ersten tatsaechlichen
    # Freigabe (Lock-Release/`__final`-Write unten) denselben VOLLEN
    # Vertrag wie beim strikten Laden ein zweites Mal pruefen -- die
    # `missing_guards`-Pruefung oben deckt nur Identitaet + eigenen Hash
    # des Guards ab, NICHT, ob der Guard noch zum TATSAECHLICH aktuell
    # veroeffentlichten Stand (`published_ref`) und zum gepinnten Plan-
    # eintrag (`plan_entry`, Vorgaengerbindung + Save-Inhalt) passt. Ohne
    # `persona_state_store` (bestehende Aufrufer, s. Docstring) bleibt
    # dieser Block wirkungslos.
    if persona_state_store is not None:
        for pk in table.members:
            cid = table.chrononaut_ids[pk]
            guard_path = guard_paths[pk]
            try:
                live_state = persona_state_store.load_state(pk, states_dir=states_dir)
            except FileNotFoundError:
                live_state = None
            published_ref = (
                live_state.get(_CURRENT_SAVE_REF_FIELD) if isinstance(live_state, dict) else None
            )
            plan_entry = (plan_data.get("members") or {}).get(pk)
            # NACHZUG r5 (01_REVIEW.md "late_member"/"late_member_and_ref"):
            # `_completion_guard_is_consistent` behandelt ein fehlendes
            # `plan_entry` bzw. `published_ref` je fuer sich als "keine
            # Bindung angefordert" (Default-Semantik fuer Aufrufer, die den
            # Parameter bewusst weglassen) -- hier IST die Bindung aber
            # IMMER angefordert (Produktpfad), ein tatsaechlich fehlender
            # Planeintrag oder eine fehlende veroeffentlichte Referenz fuer
            # ein Tischmitglied darf die Pruefung NICHT faelschlich
            # uebersprungen werden lassen, nur weil die jeweils ANDERE
            # Seite (noch) vorhanden ist.
            if plan_entry is None or published_ref is None:
                return CompletionResult(
                    success=False, already_completed=False, written=False,
                    members_completed=[], missing=[],
                    reason=(
                        f"finalize_section_after_reflection: fuer {pk!r} (chrononaut_id={cid!r}, "
                        f"section_id={section_id!r}) fehlt der gepinnte Planeintrag oder die "
                        f"tatsaechlich veroeffentlichte Referenz -- die Bindungspruefung kann "
                        f"nicht uebersprungen werden, kein Erfolgsevent, kein Final, kein "
                        f"Lockverlust."
                    ),
                )
            if not _completion_guard_is_consistent(
                run_dir, guard_path, table_id=table.table_id, section_id=section_id,
                persona_key=pk, chrononaut_id=cid,
                published_ref=published_ref, plan_entry=plan_entry,
            ):
                return CompletionResult(
                    success=False, already_completed=False, written=False,
                    members_completed=[], missing=[],
                    reason=(
                        f"finalize_section_after_reflection: Abschluss-Guard fuer {pk!r} "
                        f"(chrononaut_id={cid!r}, section_id={section_id!r}) ist gegen den "
                        f"tatsaechlich veroeffentlichten Stand/Plan nicht mehr widerspruchsfrei -- "
                        f"kein Erfolgsevent, kein Final, kein Lockverlust, kein Ueberschreiben."
                    ),
                )
    for pk in table.members:
        lobby.release_chrononaut(table.chrononaut_ids[pk], table.table_id)
    # ZR3330-Save-Haertung: derselbe
    # Vertrag wie `_resume_and_harvest`s `best_effort_pks` gilt hier: nur ein echtes
    # boolesches `True` zaehlt als best-effort-Markierung, kein beliebiger
    # truthy-Wert (z.B. ein nicht-leerer String).
    best_effort_members = [
        pk for pk, entry in (plan_data.get("members") or {}).items()
        if isinstance(entry, dict) and entry.get("best_effort") is True
    ]
    final_payload: dict = {
        "section_id": section_id, "table_id": table.table_id,
        "members": list(table.members),
    }
    if best_effort_members:
        final_payload["best_effort"] = True
        final_payload["best_effort_members"] = best_effort_members
    final_path.write_text(
        json.dumps(final_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    persisted = Table.load(run_dir, table.table_id)
    persisted.status = "closed"
    persisted.persist()
    table.status = "closed"

    return CompletionResult(
        success=True, already_completed=False, written=False,
        members_completed=list(table.members), missing=[],
        reason="Abschnitt nach erfolgreicher Pflicht-Reflexion vollstaendig abgeschlossen, Saves/States deponiert.",
    )


def _valid_prev_ref_value(value: dict | None) -> bool:
    """AR2 (01_ABSCHLUSSVERTRAG.md Teil B): ein sauber typisierter Vorgaenger-
    bezug ist entweder explizit `None` (legitime, positiv belegte ERSTE
    Generation) oder ein Dict mit genau der Form, die `current_save_ref_
    snapshot`/`complete_section` selbst schreiben (`{"run_id": str, "seq":
    int}`). Jeder andere Typ (Liste, String, Zahl, Dict ohne diese Felder)
    ist eine defekt typisierte Referenz -- der Aufrufer haelt das als HOLD,
    nie als geratene/ersetzte Erwartung."""
    if value is None:
        return True
    return (
        isinstance(value, dict)
        and isinstance(value.get("run_id"), str)
        and isinstance(value.get("seq"), int) and not isinstance(value.get("seq"), bool)
    )


def _prev_ref_override_hold_reason(
    table: "Table", prev_ref_override: dict[str, dict | None] | None,
) -> str | None:
    """AR2 (01_ABSCHLUSSVERTRAG.md Teil B, GENERATION-OBSERVATIONS.json
    missing_leader_ref/empty_all_refs): ein vom Aufrufer (R12-AUTORECOVERY-
    Pfad in `core/runtime.py`) mitgegebener Checkpoint-Override MUSS die
    EXAKTE damalige Mitglieder-/Figurenmenge binden -- ein FEHLENDER
    Mitgliedsschluessel ist NICHT dasselbe wie ein bewusst gesetztes `None`
    (das bleibt eine legitime, positiv belegte erste Generation). Teilmap,
    eine leere Map bei tatsaechlich vorhandenen Mitgliedern, fremde Keys
    oder ein defekter Referenztyp sind alle eine unzureichend gebundene
    Erwartung -- `complete_section` haelt das kontrolliert an (HOLD, kein
    neuer Plan), STATT (wie vor diesem Fix) den fehlenden Wert aus dem beim
    Recovery FRISCH gelesenen aktuellen Stand zu erraten -- genau das liess
    eine bereits neuere Currentgeneration mit der aelteren, durabel
    gebundenen Antwort ueberschreiben (AR06-Bruch). Normale alte `complete_
    section`-Aufrufer OHNE jeden Override (`prev_ref_override is None`)
    bleiben von dieser Pruefung komplett unberuehrt -- sie behalten ihren
    bisherigen, bereits bestehenden Weg (frisch gelesener `identity_states`-
    Stand) unveraendert."""
    if prev_ref_override is None:
        return None
    if not isinstance(prev_ref_override, dict):
        return (
            "Checkpoint-Override ist kein Objekt (defekter Referenztyp) -- "
            "kontrollierter HOLD statt geratener Vorgaengererwartung."
        )
    members = set(table.members)
    override_keys = set(prev_ref_override.keys())
    missing_members = members - override_keys
    if missing_members:
        return (
            "Checkpoint-Override bindet nicht ALLE damaligen Mitglieder -- fehlende "
            f"Vorgaengerreferenz fuer: {sorted(missing_members)} (ein fehlender Schluessel "
            "ist NICHT dasselbe wie ein bewusst gesetztes None) -- kontrollierter HOLD, kein "
            "Ersatzwert aus dem beim Recovery frisch gelesenen aktuellen Stand."
        )
    foreign_keys = override_keys - members
    if foreign_keys:
        return (
            "Checkpoint-Override bindet fremde Mitgliedsschluessel ausserhalb dieses "
            f"Tisches: {sorted(foreign_keys)} -- widerspruechliche Zuordnung, kontrollierter HOLD."
        )
    for pk in table.members:
        if not _valid_prev_ref_value(prev_ref_override.get(pk)):
            return (
                f"Checkpoint-Override traegt fuer {pk!r} eine defekt typisierte "
                f"Vorgaengerreferenz ({prev_ref_override.get(pk)!r}) -- kontrollierter HOLD."
            )
    return None


def complete_section(
    lobby: Lobby, table: Table, section_id: str,
    harvested_saves: dict[str, dict], states_dir: str | Path, today: str,
    harvest_validator: HarvestValidator, persona_state_store: PersonaStateStore,
    *, prev_ref_override: dict[str, dict | None] | None = None, best_effort: bool = False,
    best_effort_pks: frozenset[str] | None = None,
) -> CompletionResult:
    """Wertet eine Save-Ernte fuer `section_id` aus. Ablauf/Idempotenz-Logik
    IDENTISCH zu P1 `rooms.complete_section` — Domaenenwissen (v7/char-id) ist
    jedoch komplett in `harvest_validator` ausgelagert (A1).

    A5 (bindend): `today` hat KEINEN Default mehr — jeder Aufrufer MUSS das
    reale Tagesdatum explizit uebergeben.

    R4-STARTFRESH (Owner-Vertrag, additiv/KEYWORD-ONLY, Default `False` --
    JEDER bestehende Aufrufer ohne dieses Keyword bleibt bytegleich): wirkt
    NUR auf dem Zweig, der HIER UNTEN einen NEUEN `__plan.json` pinnt (ein
    bereits gepinnter Plan bleibt -- wie bei `prev_ref_override` -- die
    alleinige, bereits beim urspruenglichen Pinnen entschiedene Autoritaet,
    s. `_resume_and_harvest`s eigene Ableitung aus dem persistierten Plan).
    `best_effort=True` laesst Mitglieder, deren Block `harvest_validator.
    validate_block` NICHT besteht, TROTZDEM zu (harter Reject uebersprungen,
    `validate_identity` bleibt UNVERAENDERT scharf) -- jedes so angenommene
    Mitglied wird ehrlich `"best_effort": True` im Plan markiert (pro
    Mitglied) und `finalize_section_after_reflection` uebernimmt diese
    Markierung additiv in `__final.json` (`best_effort`/`best_effort_
    members`, s. dort). Ein fehlender Block (`None`) bleibt IMMER `missing`,
    unabhaengig von `best_effort` -- es gibt nichts best-effort zu
    tolerieren. KEIN Fake-DONE: ein Mitglied, das AUCH mit Bypass noch
    `missing` bleibt (z.B. `validate_identity` scheitert), haelt den
    gesamten Abschluss unveraendert `success=False`.

    ZR3330-Save-Haertung: `best_effort_pks`
    (additiv/OPTIONAL, Default `None`) grenzt den Bypass auf GENAU diese
    Mitglieder ein -- VORHER erfasste `best_effort=True` IMMER ALLE
    `table.members`, auch solche, fuer die der Aufrufer gar KEINE eigene
    Rettung/Vetting vorgenommen hatte (ein ANDERES, weiterhin gehaltenes
    Mitglied mit einem ungeprueften/abgelehnten Kandidaten rutschte dadurch
    ueber den Bypass eines GANZ ANDEREN Mitglieds unbemerkt mit durch). Ist
    `best_effort_pks` gesetzt, hat es Vorrang vor der blanket `table.members`-
    Ableitung; JEDER bestehende Aufrufer OHNE dieses Keyword (`None`) bleibt
    bytegleich (blanket `table.members`, wenn `best_effort=True`).

    R12-AUTORECOVERY (additiv, KEYWORD-ONLY, Default `None` -- alle
    bestehenden Aufrufer unveraendert): `prev_ref_override` wirkt NUR auf dem
    Zweig, der HIER UNTEN einen NEUEN `__plan.json` erst anlegt (ein bereits
    gepinnter Plan bleibt wie bisher die alleinige Autoritaet, s.
    `plan_path.exists()`-Zweig oben -- UNVERAENDERT). Ist er gesetzt, ersetzt
    er je Mitglied den sonst HIER FRISCH (zur Aufrufzeit) gelesenen
    `expected_prev_ref` durch den vom Aufrufer mitgegebenen, bereits VOR der
    Markerpruefung durabel gebundenen Original-Stand (s. `core/runtime.py:
    SectionRuntime.run_full_section`s Auto-Recovery-Pfad, `store.
    current_save_ref_snapshot`). Das verhindert, dass eine erst NACH einem
    Prozessabbruch (und damit potenziell bereits driftende) frisch gelesene
    Erwartung in den Plan einfliesst -- `_resume_and_harvest`s bestehende
    Drift-Pruefung (`expected_prev_ref != actual_prev_ref`) bleibt dadurch
    exakt so scharf wie im ununterbrochenen Normalfall."""
    if not _SECTION_ID_RE.match(section_id):
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=(
                f"section_id {section_id!r} enthaelt unzulaessige Zeichen "
                f"(erlaubt: [A-Za-z0-9_-]) — kein Abschluss."
            ),
        )

    # REWORK r3 (B): `_for_read`-Varianten durchgehend -- s. Begruendung in
    # `finalize_section_after_reflection` oben (identisches read-dann-
    # eventuell-write-Muster, `resolve_for_read` liefert bei Abwesenheit
    # automatisch den bounded-Pfad fuer den spaeteren Write).
    run_dir = lobby.run_dir
    guard_paths = {
        pk: _completion_guard_path_for_read(run_dir, table.chrononaut_ids[pk], section_id)
        for pk in table.members
    }
    final_path = _completion_final_path_for_read(run_dir, section_id)
    plan_path = _completion_plan_path_for_read(run_dir, section_id)

    if final_path.exists():
        try:
            final_data = json.loads(final_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            final_data = {}
        final_members = final_data.get("members") if isinstance(final_data, dict) else None
        # NACHZUG r4 (01_REVIEW.md "SIBYLLE", completion_final_partial): eine
        # NICHT-leere Mitgliederliste allein war bislang ausreichend -- ein
        # direkter Store-Aufruf mit nur EINEM von fuenf Mitgliedern im Final
        # meldete dadurch faelschlich Erfolg. Ein historisches Final muss zu
        # seinen Mitgliedern PASSEN: GENAU die aktuellen Tischmitglieder,
        # nicht irgendeine nichtleere Teilmenge.
        if (
            final_data.get("table_id") == table.table_id and final_data.get("section_id") == section_id
            and isinstance(final_members, list) and final_members
            and set(final_members) == set(table.members)
        ):
            persisted = Table.load(run_dir, table.table_id)
            if persisted.status != "closed":
                persisted.status = "closed"
                persisted.persist()
            return CompletionResult(
                success=True, already_completed=True, written=False,
                members_completed=list(final_members), missing=[],
                reason="section_id bereits vollstaendig abgeschlossen (finalisiert) — kein zweiter Write.",
            )
        if final_data.get("table_id") == table.table_id and final_data.get("section_id") == section_id:
            # NACHZUG r2 (F1, `final_no_members_core`): eine Final-Datei fuer
            # GENAU diesen Tisch/diese section_id OHNE verwertbare
            # Mitgliederliste ist KEIN Beleg, WER abgeschlossen hat --
            # `table.members` darf hier NICHT als Ersatz fabriziert werden
            # (das wuerde einen Abschnitt mit 0 tatsaechlichen Veroeffent-
            # lichungen als 5 Abschluesse zaehlen). Kontrollierter Halt:
            # kein Fake-Erfolg, kein neuer Plan/Harvest auf widerspruech-
            # licher Grundlage, Tisch bleibt unangetastet. NACHZUG r4
            # (completion_final_partial): dieselbe Haltung gilt JETZT auch
            # fuer eine vorhandene, aber zu den aktuellen Tischmitgliedern
            # NICHT passende (unvollstaendige/fremde) Mitgliederliste.
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"section_id {section_id!r} hat eine Final-Datei fuer Tisch {table.table_id!r} "
                    f"ohne verwertbare Mitgliederliste -- kein Beleg fuer einen echten Abschluss, "
                    f"kontrollierter Halt (kein Fake-Erfolg, kein neuer Plan)."
                ),
            )
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=(
                f"section_id {section_id!r} ist bereits von Tisch {final_data.get('table_id')!r} "
                f"abgeschlossen — Kollision, Tisch {table.table_id!r} erbt keinen fremden Abschluss."
            ),
        )

    if plan_path.exists():
        try:
            plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
        # NACHZUG r4 (01_REVIEW.md "SIBYLLE", completion_damaged_plan):
        # ungueltiges UTF-8 im Plan (`UnicodeDecodeError`) ist GENAUSO ein
        # unlesbarer Plan wie ein OS-Fehler oder kaputtes JSON -- bislang
        # NICHT abgefangen, lief roh bis zum Aufrufer durch, statt wie
        # jeder andere unlesbare Plan kontrolliert zu halten (`plan_data =
        # {}` faellt unten konsistent auf den "table_id passt nicht"-Zweig).
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            plan_data = {}
        if plan_data.get("table_id") != table.table_id:
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"section_id {section_id!r} hat bereits einen Abschluss-Auftrag von Tisch "
                    f"{plan_data.get('table_id')!r} — Kollision, Tisch {table.table_id!r} erbt keinen fremden Auftrag."
                ),
            )
        # NACHZUG r2 (F1, `wrong_section_core`): table_id allein genuegt
        # nicht -- ein an diesem Pfad liegender Plan, der INHALTLICH an
        # eine ANDERE section_id bindet (expliziter Widerspruch im Payload,
        # s. `_plan_section_id_from_payload_or_filename`), darf NIE geerntet
        # werden, bloss weil der Dateiname/die table_id zufaellig passen --
        # kein Fallback ueberdeckt den expliziten Widerspruch. Ein Altplan
        # OHNE eigenes `section_id`-Feld bleibt ueber den Dateiname-Fallback
        # unveraendert vertrauenswuerdig (keine Migration noetig).
        plan_section_id = _plan_section_id_from_payload_or_filename(plan_path, plan_data)
        if plan_section_id != section_id:
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"Abschluss-Auftrag an diesem Pfad bindet inhaltlich an section_id "
                    f"{plan_section_id!r}, nicht an das angefragte {section_id!r} -- Widerspruch, "
                    f"kein Ernten auf widerspruechlicher Grundlage."
                ),
            )
        return _resume_and_harvest(
            lobby, table, section_id, plan_data, states_dir, today, guard_paths,
            harvest_validator, persona_state_store,
        )

    other_open = _open_completion_order_for_table(run_dir, table.table_id, exclude_section_id=section_id)
    if other_open is not None:
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=(
                f"Tisch {table.table_id} ist an einen offenen Abschluss-Auftrag fuer section_id "
                f"{other_open!r} gebunden — kein weiterer Abschluss, bis dieser konsistent finalisiert ist."
            ),
        )

    persisted = Table.load(run_dir, table.table_id)
    if persisted.status == "closed" or _table_has_final(run_dir, table.table_id):
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=f"Tisch {table.table_id} ist geschlossen (persistierter Stand) — kein weiterer Abschluss auf altem Tisch.",
        )
    locks = _read_locks(run_dir)
    stale_members = [
        pk for pk in table.members
        if locks.get(table.chrononaut_ids[pk]) not in (None, table.table_id)
    ]
    if stale_members:
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=f"Tisch {table.table_id} besitzt nicht mehr alle Chrononaut-Locks (veraltetes Tisch-Handle): {stale_members}.",
        )

    # J4-ROOTFIX (Mischgruppen-Korrektheitsfehler, s. `_load_pending_valid_
    # block`-Docstring): NUR Mitglieder befuellen, die der Aufrufer selbst
    # GAR NICHT uebergeben hat (`None`, z.B. der leere Entry-Re-Entry-
    # Harvest `finalize("", resume_section_id=...)`) -- ein tatsaechlich
    # mitgegebener (auch ungueltiger) Block wird NIE durch den Cache
    # ueberschrieben.
    # NACHZUG r4 (01_REVIEW.md "Doppelbestand vor Auswahl und Versand",
    # cache_twins): ein widerspruechlicher Doppelbestand im Cache
    # (`AmbiguousLegacyStateError`) darf NICHT durch eine stillschweigende
    # Namenswahl (die bisherige, fehlerhafte Digest-Praeferenz) verdeckt
    # werden -- kontrollierter Halt VOR jeder Auswahl/Planbindung/
    # Veroeffentlichung fuer DIESE Section, keine weitere GM-Nachforderung.
    # Beide Belege bleiben unangetastet.
    for pk in table.members:
        if harvested_saves.get(pk) is not None:
            continue
        try:
            cached_block = _load_pending_valid_block(run_dir, table.table_id, section_id, table.chrononaut_ids[pk])
        except AmbiguousLegacyStateError:
            return CompletionResult(
                success=False, already_completed=False, written=False,
                members_completed=[], missing=[],
                reason=(
                    f"section_id {section_id!r}: widerspruechlicher Doppelbestand im Pending-Valid-"
                    f"Cache fuer {pk!r} (bounded UND legacy-natuerlicher Pfad existieren gleichzeitig) "
                    f"-- kontrollierter Halt, keine Auswahl/Veroeffentlichung auf widerspruechlicher "
                    f"Grundlage."
                ),
            )
        if cached_block is not None:
            harvested_saves[pk] = cached_block

    effective_best_effort_pks = (
        frozenset(best_effort_pks) if best_effort_pks is not None
        else (frozenset(table.members) if best_effort else frozenset())
    )
    # Vor dem Schreiben einer Teilmenge in den Cache zuerst alle prüfen.
    try:
        for pk in table.members:
            json.dumps(harvested_saves.get(pk), ensure_ascii=False).encode("utf-8")
    except (ValueError, TypeError) as exc:
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=f"Save nicht serialisierbar ({type(exc).__name__}).",
        )
    missing, identity_states, best_effort_applied = _validate_harvest(
        table, harvested_saves, states_dir, harvest_validator, persona_state_store,
        best_effort_pks=effective_best_effort_pks, run_dir=run_dir, section_id=section_id,
    )
    if missing:
        # J4-ROOTFIX: jedes NICHT-missing Mitglied hat `_validate_harvest`
        # SOEBEN bestanden (gueltiger Block + Identitaet) -- sein Stand wird
        # additiv durabel gecacht, BEVOR die Runde (wegen eines ANDEREN
        # Mitglieds) als `missing` zurueckgegeben wird. Kein Plan wird hier
        # gepinnt/veroeffentlicht -- reiner Lese-Cache fuer den naechsten
        # `complete_section`-Aufruf (s. oben).
        missing_set = set(missing)
        for pk in table.members:
            if pk in missing_set:
                continue
            # NACHZUG r5 (01_REVIEW.md "write"): dieselbe Doppelbestands-
            # Gefahr wie beim Lese-Cache oben (`AmbiguousLegacyStateError`)
            # besteht auch hier auf der SCHREIBENDEN Seite -- bislang
            # ungefangen, liesse diesen Zweig mit einer rohen Ausnahme statt
            # einem kontrollierten Halt durchschlagen. Kontrollierter Halt
            # VOR jedem weiteren Fortschritt (keine Auswahl/Planbindung/
            # Veroeffentlichung/Nachforderung fuer DIESE Section), beide
            # widerspruechlichen Belege bleiben unangetastet.
            try:
                _store_pending_valid_block(run_dir, table.table_id, section_id, table.chrononaut_ids[pk], harvested_saves[pk])
            except AmbiguousLegacyStateError:
                return CompletionResult(
                    success=False, already_completed=False, written=False,
                    members_completed=[], missing=[],
                    reason=(
                        f"section_id {section_id!r}: widerspruechlicher Doppelbestand im Pending-"
                        f"Valid-Cache fuer {pk!r} -- kontrollierter Halt, keine Auswahl/"
                        f"Veroeffentlichung auf widerspruechlicher Grundlage."
                    ),
                )
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=missing,
            reason=f"fehlende/falsch zugeordnete/falsch identifizierte Saves fuer: {missing} — kein Abschluss.",
        )

    # AR2 (Teil B): ein mitgegebener Checkpoint-Override muss VOLLSTAENDIG
    # und sauber typisiert sein, sonst HOLD -- s. `_prev_ref_override_hold_
    # reason`-Docstring. Die beschaedigte Eingangsquelle (der sl_log-
    # Eintrag/`prev_ref_override`) bleibt dabei unveraendert fuer die
    # Diagnose erhalten; es wird hier nichts repariert/erraten/geschrieben.
    override_hold_reason = _prev_ref_override_hold_reason(table, prev_ref_override)
    if override_hold_reason is not None:
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=override_hold_reason,
        )

    # REWORK r3 (B): `section_id` jetzt ADDITIV im Plan-Payload (vorher nur
    # `table_id`/`members`) -- `_open_completion_order_for_table`/`_member_
    # bound_by_open_order` leiteten `section_id` bisher AUSSCHLIESSLICH aus
    # dem Dateinamen ab (`p.name[: -len('__plan.json')]`); fuer einen
    # DIGEST-benannten Plan (section_id >200 Byte) ist das nicht mehr der
    # echte section_id. Ein zusaetzliches dict-Feld bricht KEINEN
    # bestehenden Leser (alle lesen ueber `.get(...)`), s. `_plan_section_
    # id_from_payload_or_filename`.
    plan_data = {
        "table_id": table.table_id, "section_id": section_id,
        "members": {
            pk: {
                "round_no": identity_states[pk].get("rounds_played", 0) + 1,
                "save": harvested_saves[pk],
                "expected_prev_ref": (
                    # AR2: `override_hold_reason` ist oben bereits `None` --
                    # bei einem UEBERGEBENEN Override ist JEDER `pk` jetzt
                    # GARANTIERT (per Pflichtvalidierung) als Schluessel
                    # vorhanden; kein Fallback auf den frisch gelesenen
                    # `identity_states`-Stand mehr fuer einen vorhandenen
                    # Override (das war der AR06-Bruch). Aufrufer OHNE jeden
                    # Override (`None`) behalten ihren alten Weg unveraendert.
                    prev_ref_override[pk] if prev_ref_override is not None
                    else identity_states[pk].get(_CURRENT_SAVE_REF_FIELD)
                ),
                # R4-STARTFRESH: NUR gesetzt, wenn dieses Mitglied den
                # `validate_block`-Bypass tatsaechlich gebraucht hat (s.
                # `_validate_harvest`) -- ein normal valider Mitgliedsstand
                # traegt diesen Schluessel GAR NICHT (byte-identische
                # Plaenemenge wie vor diesem Fix, solange `best_effort_
                # applied` leer ist, also IMMER fuer `best_effort=False`).
                **({"best_effort": True} if pk in best_effort_applied else {}),
            }
            for pk in table.members
        },
    }
    if best_effort_applied:
        plan_data["best_effort"] = True
    # ZR-BETREIBER R2 F2 (2026-11-04): gemeinsamer ATOMARER Entscheid Stop<->
    # Abschluss. Der Plan-Pin unten ist der Point-of-no-Return; er darf nur
    # erfolgen, wenn dieser Abschluss den EINEN Entscheid-Slot dieses Tisches
    # gewinnt. Gewinnt stattdessen der Betreiber-Stop (atomar -- auch bei einem
    # Interleaving GENAU zwischen Entscheid und Write), wird NICHTS gebunden
    # (kein Plan, kein Primaersave, kein Lockrelease) -> der Gast behaelt seine
    # akzeptierte Startdatei mit Originalbytes (O3). Ein bereits committeter
    # Plan ist oben (Resume-Zweig, plan_path.exists()) abgezweigt; `plan_
    # committed` HIER bedeutet denselben Abschnitt nach Crash/Neustart ZWISCHEN
    # Entscheid und Write -> idempotent weiter (kein Rollback, O4). Ein fremder/
    # beschaedigter Entscheid ('unknown') bindet fail-safe NICHT. Deckt alle
    # Wege (runtime-Gate, save_correction-Direktaufrufe, frischer Prozess)
    # durabel ab, da der Entscheid auf Platte liegt.
    # Vor der dauerhaften Entscheidung das exakte UTF-8-Dokument bilden.
    try:
        plan_text = json.dumps(plan_data, ensure_ascii=False, indent=2)
        plan_text.encode("utf-8")
    except (ValueError, TypeError) as exc:
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=f"Abschlussplan nicht serialisierbar ({type(exc).__name__}).",
        )
    commit_won, decision = try_commit_table_decision(
        run_dir, table.table_id, "plan_committed", section_id=section_id,
    )
    if not commit_won and decision.get("decision") != "plan_committed":
        return CompletionResult(
            success=False, already_completed=False, written=False,
            members_completed=[], missing=[],
            reason=(
                "Abschnitt durch Betreiber-Stop abgebrochen (atomarer Entscheid "
                f"verloren, Slot={decision.get('decision')!r})."
            ),
        )
    plan_path.write_text(plan_text, encoding="utf-8")
    # J4-ROOTFIX: ab hier ist der gepinnte Plan die alleinige Autoritaet
    # fuer `section_id` (s. `plan_path.exists()`-Zweig oben) -- der
    # Lese-Cache oben wird fuer diese `section_id` nie wieder gelesen,
    # reine Hygiene (kein Korrektheitserfordernis).
    #
    # NACHZUG r2 (F3): `_clear_pending_valid_block` kann seit dem
    # `twins_cache`-Fix `AmbiguousLegacyStateError` werfen (bounded- UND
    # legacy-Cache gleichzeitig vorhanden) -- der Plan ist an dieser Stelle
    # bereits committet (Point-of-no-Return, s.o.), der Cache wird fuer
    # diese `section_id` ohnehin nie wieder gelesen. Ein nicht aufloesbarer
    # Zwilling an diesem rein additiven Hygienepfad darf den bereits
    # gewonnenen Abschluss NICHT zum Absturz bringen -- beide Altbestaende
    # bleiben dann einfach unberuehrt liegen.
    for pk in table.members:
        try:
            _clear_pending_valid_block(run_dir, table.table_id, section_id, table.chrononaut_ids[pk])
        except AmbiguousLegacyStateError:
            pass

    return _resume_and_harvest(
        lobby, table, section_id, plan_data, states_dir, today, guard_paths,
        harvest_validator, persona_state_store,
    )


def return_to_lobby(lobby: Lobby, table: Table) -> None:
    for pk in table.members:
        lobby.join(pk)


# ── K4/D1 (WEGKARTE §6, A1): Current-Publikation ausserhalb eines Abschluss-
# Turns (z.B. beim Import) -- ERWEITERT dieselbe Current-Save-Versionierung,
# die `_resume_and_finalize` fuer erspielte Abschluesse verwendet (kein
# zweiter Publikationsweg, D5-Grenze "erweitern, nicht neu bauen"). ─────────


def _direct_save_path(run_dir: Path, persona_key: str) -> Path:
    return run_dir / "current_saves" / f"{persona_key}.json"


def _reusable_save_seq(current_saves_dir: Path, persona_key: str, block: dict) -> int | None:
    newest = _newest_current_save_version(current_saves_dir, persona_key)
    return newest[0] if newest is not None and _json_values_equal(newest[1], block) else None


class CurrentSaveConflictError(ValueError):
    """Vor der Veröffentlichung festgestellter Konflikt im Speicherbereich."""


def preflight_persona_target(states_dir: str | Path, persona_key: str) -> None:
    target, tmp = persona_state_write_targets(Path(states_dir), persona_key)
    if not (write_target_available(target, replace=True) and write_target_available(tmp)):
        raise CurrentSaveConflictError("Persona-Ziel nicht verfügbar.")


def preflight_current_save(
    run_dir: str | Path, persona_key: str, block: dict,
    persona_state_store: PersonaStateStore, states_dir: str | Path,
    *, state: dict | None = None,
) -> None:
    """Prüft vor Änderungen am Katalog, Onboarding oder an der Persona.

    Auch ein Erstimport ohne bisherige Persona ist zulässig. Der Writer prüft
    vor seinem ersten Write zusätzlich den tatsächlich vorliegenden Zustand.
    """
    try:
        preflight_persona_target(states_dir, persona_key)
        json.dumps(block, ensure_ascii=False).encode("utf-8")
        if state is None and (Path(states_dir) / f"{persona_key}.json").exists():
            state = persona_state_store.load_state(persona_key, states_dir=states_dir)
        check_current_save_targets(Path(run_dir), persona_key, block, state, persona_state_store)
    except CurrentSaveConflictError:
        raise
    except (*_PREPARATION_ERRORS, CurrentSaveUnavailableError) as exc:
        raise CurrentSaveConflictError("Spielstand kann nicht sicher veröffentlicht werden.") from exc


def check_current_save_targets(
    run_dir: Path, persona_key: str, block: dict, state: dict | None, state_store: PersonaStateStore,
) -> None:
    """Prüft Direktdatei, tatsächlich benötigte Version und den künftigen Verweis."""
    direct = _direct_save_path(run_dir, persona_key)
    if not write_target_available(direct):
        raise ValueError("Direktdatei nicht schreibbar.")
    run_file = _run_id_path(run_dir)
    if run_file.is_symlink() or (run_file.exists() and not run_file.is_file()):
        raise ValueError("Ungültiges Ziel für die Speicherkennung.")
    run_id = _run_id_or_raise(run_dir)
    if run_id is None:
        if not write_target_available(run_file):
            raise ValueError("Speicherkennung kann nicht angelegt werden.")
    seq = _reusable_save_seq(direct.parent, persona_key, block)
    if seq is None:
        versions = _current_save_versions_dir(direct.parent, persona_key)
        seq = _next_current_save_version_seq(versions)
        if not (
            write_target_available(_current_save_version_tmp_path(versions, seq))
            and write_target_available(versions / f"{seq:04d}.json", replace=True)
        ):
            raise ValueError("Versionsziel nicht schreibbar.")
    # Nur eine bestehende Kennung kann ungültige Unicode-Werte enthalten.
    # Bei Erstanlage erzeugt der Writer seine ASCII-Kennung selbst.
    if run_id is not None:
        run_id.encode("utf-8")
    if state is not None:
        final_state = dict(state)
        if run_id is not None:
            final_state[_CURRENT_SAVE_REF_FIELD] = {"run_id": run_id, "seq": seq}
        state_store.validate_state(final_state)
        json.dumps(final_state, ensure_ascii=False).encode("utf-8")


def publish_current_save(
    run_dir: str | Path, persona_key: str, block: dict,
    persona_state_store: PersonaStateStore, states_dir: str | Path,
) -> None:
    """Veroeffentlicht `block` als NEUE aktuelle Version fuer `persona_key`
    (z.B. eine bestaetigte Import-Uebernahme, `ui/tui.py:_cmd_import`) --
    OHNE Rundenzaehler zu erhoehen (Import ist kein erspielter Abschnitt).
    Setzt voraus, dass fuer `persona_key` bereits ein gueltiger Persona-State
    existiert (s. `domain.zeitriss.onboarding.ensure_participant_persona_state`)."""
    run_dir = Path(run_dir)
    state = persona_state_store.load_state(persona_key, states_dir=states_dir)
    preflight_current_save(run_dir, persona_key, block, persona_state_store, states_dir, state=state)
    new_seq = _reusable_save_seq(run_dir / "current_saves", persona_key, block)
    direct_path = _direct_save_path(run_dir, persona_key)
    current_saves_dir = direct_path.parent
    current_saves_dir.mkdir(parents=True, exist_ok=True)
    direct_path.write_text(json.dumps(block, ensure_ascii=False, indent=2), encoding="utf-8")
    # R5 B (ZR-BETREIBER-GASTERSCHAFFUNG-20261105-R5, 01_NACHZUG.md §3,
    # GUEST-OPERATOR.md §4, STATIC-CROSSCHECK (a)): idempotente Wiederaufnahme
    # eines bereits erreichten Publikationsschritts. Diese Funktion schreibt
    # direct -> NEUE Versionsdatei -> State-Zeiger. Wird der Prozess GENAU
    # zwischen Versionsdatei und State-Zeiger unterbrochen, existiert die
    # hoechste Versionsdatei bereits mit exakt `block`, aber der State-Zeiger
    # fehlt/zeigt nicht darauf; der tolerante `load_current_save` liefert dann
    # `None`, und ein normaler Retry legte bisher inhaltsgleich `0002.json` an.
    # Ist die HOECHSTE vorhandene Version inhaltsgleich zu `block` (genau der
    # erreichte eigene Schritt DERSELBEN Operation), wird dieser Schritt
    # UEBERNOMMEN: KEINE zweite Version, der State-Zeiger wird auf die
    # vorhandene Version gesetzt. Bei abweichendem Inhalt (echte neue
    # Publikation, z.B. Import eines anderen Stands) bleibt die bisherige
    # Semantik unveraendert: neue Version + erhoehtes seq.
    if new_seq is None:
        version_path = _write_current_save_version(current_saves_dir, persona_key, block)
        new_seq = int(version_path.stem)
    state[_CURRENT_SAVE_REF_FIELD] = {"run_id": _run_id(run_dir), "seq": new_seq}
    persona_state_store.save_state(persona_key, state, states_dir=states_dir)


def open_completion_order_for_table(run_dir: str | Path, table_id: str) -> str | None:
    """A1/D5 (WEGKARTE §8, Plan-Critic A1, Test 07): oeffentliche Sicht auf
    `_open_completion_order_for_table` -- liefert die section_id eines
    offenen (`__plan.json` ohne `__final.json`) Abschluss-Auftrags fuer
    `table_id`, sonst `None`. `core/runtime.py:run_full_section` nutzt dies,
    um beim Resume NUR den fehlenden Abschlussschritt (Reflexion/
    Finalisierung) fortzusetzen statt einen neuen Spielzug/GM-Request
    auszuloesen (kein `TablePendingError`)."""
    return _open_completion_order_for_table(Path(run_dir), table_id)


def chrononaut_active_binding(run_dir: str | Path, chrononaut_id: str) -> bool:
    """D1/A1 (K3, PLAN-CRITIC-ABSCHLUSS.md): echte Lock-Pruefung fuer
    Import-Konflikte -- ersetzt das zuvor hart verdrahtete `active_binding=
    False` in `ui/tui.py:_cmd_import`. Sicher auch ohne existierenden
    `run_dir` (noch keine Lobby angelegt) -- `_read_locks` liefert dann `{}`."""
    return _read_locks(Path(run_dir)).get(chrononaut_id) is not None


def locked_table_id(run_dir: str | Path, chrononaut_id: str) -> str | None:
    """G03/P03 (ZEITRISS Terminal UX-1, Korrekturzyklus 2): rein lesender
    Begleiter zu `chrononaut_active_binding` -- liefert nicht nur das
    Vorhandensein (bool), sondern die tatsaechliche `table_id`, an die
    `chrononaut_id` aktuell gebunden ist (derselbe `_read_locks`-Datensatz,
    kein zweiter Speicherort, kein Write). `ui/tui.py:_build_resume_card`
    nutzt dies, um die offene Abschnitts-ID auf der Fortsetzen-Karte
    anzuzeigen, statt sie durch den Platzhaltertext 'aktiv' zu verdecken;
    `_cmd_menu_fortsetzen` nutzt denselben Wert, um GENAU diesen Tisch (nicht
    einen falschen Solo-Namensraum) als Dispatch-Ziel aufzuloesen (P09).
    Sicher auch ohne existierenden `run_dir` -- `_read_locks` liefert dann
    `{}`, also `None`."""
    return _read_locks(Path(run_dir)).get(chrononaut_id)


def chrononaut_open_completion_order(
    run_dir: str | Path, chrononaut_id: str, *, strict: bool = False,
) -> bool:
    """D1/A1 (K3): echte Pruefung auf einen offenen (noch nicht
    finalisierten) Abschluss-Auftrag, der diese Chrononaut-ID bindet."""
    return _member_bound_by_open_order(run_dir, chrononaut_id, strict=strict)
