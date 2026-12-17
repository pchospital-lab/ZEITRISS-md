#!/usr/bin/env python3
"""
mmo_sim/adapters/base.py — Protokolle fuer Persona-/GM-Adapter (03_PROVIDER,
PLAN.md §2/§3 Antwort 1+5).

`ParticipantDriver` liefert eine validierte Entscheidung — Human-Driver
(Terminal/geskriptet) und Persona-Driver (API/CLI/Fake) implementieren
DASSELBE Protokoll, damit `core/controller.py` beide gleich behandeln kann.

`GMTransport` ist der Vertrag, den `sl_stub.SLStub` UND
`agent_mp/sl_client.SLSession` bereits erfuellen: `{content, usage, sources,
latency_s, chat_id}` (Contract-Naht, s. P1 `sl_stub.py`-Docstring). Ein
Adapter, der diesen Vertrag nicht exakt erfuellt, ist nicht austauschbar.
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from typing import Protocol


class ProviderAuthError(RuntimeError):
    """Fehlende Anmeldung / falscher API-Key — MUSS vor einem teuren Request
    sichtbar werden (03 §4, A02/A15). Kein stiller Fallback."""


class ProviderQuotaError(RuntimeError):
    """Abo-Limit/Kontingent-Ende erreicht — Pause statt Fallback (03 §4)."""


class ProviderUnavailableError(RuntimeError):
    """CLI/Client nicht vorhanden oder Isolation nicht herstellbar — Adapter
    liefert `unavailable`, kein unsicherer Betrieb (03 §5)."""


class ProviderQuotaPausedError(ProviderUnavailableError):
    """FIX5 (Kontingent-/Budgetpause): Abo-Session-Limit der Persona-Route
    ODER Geldlimit der GM-Route erkannt -- ein NORMALES, erholbares Ereignis
    mitten im Spiel, KEIN echter Defekt. Bleibt eine `ProviderUnavailableError`-
    Unterklasse (jeder bestehende generische `except ProviderUnavailableError`
    -Fang bleibt unveraendert wirksam), traegt aber eine EIGENE, distinkte
    Klassensignatur: der Lab-Step-Caller (`driver.integrated.py`) erkennt
    eine Kontingent-Pause GETYPT am Klassennamen im Subprozess-Traceback
    (`_is_quota_paused_lab_crash`), statt einen freien Text-/Schluesselwort-
    Scan ueber beliebige Fehlermeldungen zu fahren. Ausgeloest von
    `persona_claude_code.PersonaClaudeCodeDriver.decide` (strukturiertes
    `result`-Feld traegt ein Kontingent-/Limit-Vokabular) und
    `gm_owui.GmOwuiTransport.turn` (HTTP 402/429 bzw. `insufficient_quota`)."""


class ProviderContentUnavailable(Exception):
    """B (General-Nachzug 2026-12-16, Werk #2 gemeinsamer Content-
    Klassifikationsvertrag -- Leiter-Entscheidung, da Nemotron-Live
    503-gelatcht, kein belegter Providerkontrakt): reiner Werte-Traeger,
    den `classify_provider_message_content` wirft, wenn `message["content"]`
    leer/fehlt. `truncated` ist NUR True bei einem erkannten Abbruchsignal
    (`finish_reason == "length"`); `had_reasoning` ist NUR True, wenn
    mindestens ein `reasoning_content`/`reasoning`-Feld gefuellt war --
    beide Felder sind reine Diagnoseflags. Rohes Reasoning wird NIEMALS als
    Ersatzantwort zurueckgegeben (gefuelltes Reasoning beweist keine fertige
    Erzaehler-/Spielerantwort, 01_AUFTRAG_ALTAIR.md §3) -- jeder Aufrufer
    MUSS diese Ausnahme in seinen eigenen, lauten Fehlertyp uebersetzen, NIE
    einen stillen Leer-/Erfolgsturn daraus machen."""

    def __init__(self, *, truncated: bool, had_reasoning: bool):
        self.truncated = truncated
        self.had_reasoning = had_reasoning
        super().__init__(
            f"kein verwertbarer Endinhalt (truncated={truncated}, had_reasoning={had_reasoning})"
        )


class ProviderMessageStructureError(Exception):
    """B1-Nachzug (General-PR-Nachzug 2026-12-17, Werk B1 verwendbare
    Endantwort): reiner Werte-Traeger, den `classify_provider_message_
    content` wirft, wenn `message["content"]` wahrheitswertig, aber kein
    `str` ist (z.B. ein `dict`/`list`-Body eines formfalschen Providers --
    kein verwertbarer Textinhalt, aber auch kein leerer/fehlender Content).
    Jeder Aufrufer MUSS dies auf denselben "unerwartete Response-Struktur"-
    Fehlertyp abbilden, den er bereits fuer andere Formfehler (fehlende
    `choices`/`message`) besitzt -- kein roher `AttributeError` bis in die
    Decision-/Narrationsschicht, kein stiller Erfolg, kein dict/list-Eintrag
    in der Verlaufshistorie."""

    def __init__(self, content: object):
        self.content = content
        super().__init__(f"content hat unerwarteten Typ {type(content).__name__!r} (kein str)")


def classify_provider_message_content(message: dict, finish_reason: str | None) -> str:
    """B1-Nachzug (General-PR-Nachzug 2026-12-17, Werk B1): gemeinsamer
    Content-Klassifikationsvertrag fuer OpenAI-kompatible `choices[0].
    message`/`finish_reason`-Antworten -- GENAU EINE Pruefung fuer
    `persona_api.PersonaApiDriver.decide` UND `owui_client.OWUIChat.say`
    (beide lesen dieselbe Antwortform).

    Akzeptierter Endinhalt = ein `str` MIT mindestens einem Nicht-
    Whitespace-Zeichen UND `finish_reason != "length"`. Ein gueltiger
    String wird byteidentisch 1:1 zurueckgegeben (kein Trimmen/Umschreiben),
    UNABHAENGIG davon, ob `reasoning_content`/`reasoning` zusaetzlich
    gefuellt sind.

    Jede andere Form ist ein benannter Fehler, NIE ein stiller Erfolg:

    - `content` ist wahrheitswertig, aber KEIN `str` (z.B. `dict`/`list`) ->
      wirft `ProviderMessageStructureError` -- ein Providerformfehler, kein
      Textvertrag.
    - `content` ist ein `str`, aber nur Whitespace (oder leer/fehlend) ODER
      ein inhaltlich gueltiger `str` mit `finish_reason == "length"`
      (Teiltext, aber abgeschnitten) -> wirft `ProviderContentUnavailable`
      (`truncated=True` NUR bei `finish_reason == "length"`, dem ueblichen
      Truncation-Signal OpenAI-kompatibler APIs). Ein gefuelltes
      `reasoning_content`/`reasoning` wird NIE als Ersatz zurueckgegeben --
      `had_reasoning` traegt das nur als Diagnoseflag fuer eine redigierte
      Fehlermeldung ("ein Reasoning-Feld lag vor"), NICHT als Inhalt.

    `message` muss `.get` unterstuetzen (dict-artig); ein strukturell
    unerwarteter Typ (z.B. `None`, Liste) laesst den resultierenden
    `AttributeError` unveraendert zum Aufrufer durch -- derselbe generelle
    "unerwartete Response-Struktur"-Fehlerpfad, den beide Aufrufer bereits
    fuer andere Formfehler besitzen (kein zweiter, abweichender Fehlertyp
    nur fuer diesen Randfall)."""
    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise ProviderMessageStructureError(content)
    text = content if isinstance(content, str) else None
    if text is not None and text.strip() and finish_reason != "length":
        return text
    had_reasoning = bool(message.get("reasoning_content") or message.get("reasoning"))
    raise ProviderContentUnavailable(truncated=(finish_reason == "length"), had_reasoning=had_reasoning)


# FIX5B (Review-Blocker Punkt 1, CRITIC-FIX5-REVIEW.md): die ruhige
# Spielermeldung lebte bisher AUSSCHLIESSLICH in `driver.integrated.py`
# (privater Lab-/Harness-Driver) -- der echte Endnutzer-Terminalpfad
# (`mmo_sim/ui/tui.py` -> `scripts/mmo_sim.py`) hatte dadurch gar keinen
# Zugriff auf denselben Text. Beide Produkt-/Harness-Stellen nutzen ab
# jetzt GENAU diese eine Quelle (keine zweite, abweichende Kopie).
_QUOTA_RESET_HINT_IN_MESSAGE_RE = re.compile(
    r"reset_hint=(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')"
)
# P4 (R4-Rundenabschluss): dasselbe maschinell auslesbare Anhang-Muster wie
# `reset_hint=...` oben, NUR von `adapters.gm_owui` angehaengt, wenn die
# HTTP-Antwort GENAU 429 OHNE das Guthaben-/Limit-Markerwort
# `insufficient_quota` im Body war (reines Ratenlimit, KEIN Guthaben-
# problem, s. `gm_owui._gm_quota_pause_detail`). Jede Persona-Pause und
# jede 402-/Guthaben-GM-Pause laesst diesen Anhang weg (Default `False`).
_QUOTA_RATE_LIMITED_IN_MESSAGE_RE = re.compile(r"rate_limited=(True|False)")


def quota_pause_reset_hint(message: str | None) -> str | None:
    """Liest -- rein informativ fuers Terminal-UX -- den optionalen
    `reset_hint='...'`-Anhang aus der Exception-Message einer
    `ProviderQuotaPausedError` (von Persona-/GM-Adapter je nach verfuegbarem
    Reset-Zeitpunkt angehaengt, s. `persona_claude_code._quota_reset_hint_
    suffix`). `None` ohne Treffer -- z.B. eine GM-Kontingent-Pause, die
    keinen Reset-Zeitpunkt kennt, oder eine Persona-Pause ohne Reset-Angabe
    im Signal."""
    m = _QUOTA_RESET_HINT_IN_MESSAGE_RE.search(message or "")
    if not m:
        return None
    try:
        hint = ast.literal_eval(m.group(1))
    except (ValueError, SyntaxError):
        return None
    if not isinstance(hint, str):
        return None
    hint = hint.strip()
    return hint or None


def quota_pause_is_rate_limited(message: str | None) -> bool:
    """Liest -- rein informativ fuers Terminal-UX -- den optionalen
    `rate_limited=True`-Anhang aus der Exception-Message einer
    `ProviderQuotaPausedError` (P4, R4-Rundenabschluss). `False` ohne
    Treffer (Default fuer jede Persona-Pause und jede 402-/Guthaben-GM-
    Pause)."""
    m = _QUOTA_RATE_LIMITED_IN_MESSAGE_RE.search(message or "")
    return bool(m and m.group(1) == "True")


def quota_pause_player_message(reset_hint: str | None, *, rate_limited: bool = False) -> str:
    """EINZIGE Quelle fuer die ruhige, nicht-technische Spielermeldung bei
    einer Kontingent-/Budgetpause -- WAS (KI-Kontingent/Guthaben erschoepft),
    WANN/WIE (Reset-Zeitpunkt falls bekannt, sonst je nach `rate_limited`
    ein Warte-/Retry-Hinweis ODER 'bitte Guthaben/Abo aufladen'),
    BERUHIGUNG (der zuletzt bestaetigte, dauerhaft gespeicherte Stand ist
    erhalten -- KEINE Behauptung, dieser Zug selbst sei gespeichert worden,
    P4), WIE WEITER (einfach fortsetzen, es geht genau hier weiter). Kein
    Stacktrace, kein Crash-Look, keine Secrets. Genutzt vom ECHTEN TUI-
    Spielerpfad (`mmo_sim.ui.tui`, FIX5B) UND vom privaten Lab-/Harness-
    Driver (`driver.integrated.py`, der hierher delegiert) -- eine Quelle,
    keine Dopplung.

    P4 (R4-Rundenabschluss): `rate_limited=True` (NUR vom GM-Adapter bei
    einem reinen HTTP-429-Ratenlimit OHNE Guthabenproblem gesetzt, s.
    `quota_pause_is_rate_limited`) zeigt einen Warte-/Retry-Hinweis statt
    des Aufladehinweises -- Stoppen bleibt in BEIDEN Faellen konservativ
    (kein automatischer Retry), nur der Text unterscheidet sich."""
    if reset_hint:
        wann = f"Verfuegbar wieder ab: {reset_hint}."
    elif rate_limited:
        wann = "Reines Ratenlimit, kein Guthabenproblem -- bitte in Kuerze erneut versuchen."
    else:
        wann = "Kein Reset-Zeitpunkt im Signal -- bitte Guthaben/Abo aufladen."
    return (
        "KI-Kontingent/Guthaben ist aktuell erschoepft (Abo-Sitzungslimit oder Guthabenlimit). "
        f"{wann} Der zuletzt bestaetigte, dauerhaft gespeicherte Stand ist erhalten. Sobald wieder "
        "verfuegbar: einfach fortsetzen -- es geht genau hier weiter."
    )


@dataclass
class ParticipantDecision:
    """Validierte Entscheidung eines Teilnehmers (Mensch ODER Persona) —
    identischer Vertrag fuer beide (PLAN.md §3 Antwort 1).

    A4/D2 (WEGKARTE §8, Plan-Critic A4, Test 03): `decision` ist ein
    STRUKTURELLES Feld -- "accept" | "reject" | "invalid" | `None` (nicht
    anwendbar, z.B. normale Spielzug-Entscheidungen statt einer Ja/Nein-
    Einladungsfrage). Der ADAPTER setzt es selbst (s. `interpret_yes_no_
    decision` unten); die Runtime/UI durchsucht NICHT selbststaendig den
    Fliesstext nach Zustimmung -- eine erfolgreich zugestellte Antwort
    (kein Exception, HTTP 200) ist NIE automatisch eine Zusage."""

    text: str
    save_payload: dict | None = None
    origin_source: str = ""  # z.B. "human:terminal" / "persona_api:gpt-x" / "fake:scripted"
    meta: dict = field(default_factory=dict)
    decision: str | None = None


_ACCEPT_LEAD_WORDS = ("ja", "jep", "jo", "yes", "yep", "j")
_REJECT_LEAD_WORDS = ("nein", "ne", "no", "nope", "n")


def interpret_yes_no_decision(text: str) -> str:
    """A4/D2 (WEGKARTE §7/§8, R02/R03-Restintegrationsfix, Test 02/03):
    wertet die Antwort auf eine ausdruecklich als Ja-/Nein-Frage gestellte
    Einladung aus. KEINE Liste deutscher Negationswoerter (kein Scan nach
    'nicht'/'kein'/'niemals'/... irgendwo im Fliesstext) -- geprueft wird
    ausschliesslich das FUEHRENDE Wort der Antwort gegen zwei kleine,
    geschlossene Woertermengen (ein Ja- und ein Nein-Protokollwort samt
    engster Kurzformen).

    R02-Restintegrationsfix (REVIEW-P2R.md R-B, bindend): der DEFAULT ist
    NICHT mehr 'accept'. 'Ein Text, der das vereinbarte positive
    Entscheidungsformat nicht erfuellt, darf nicht standardmaessig accept
    werden' -- eine Antwort, die weder mit einem Ja- noch mit einem
    Nein-Protokollwort beginnt (z.B. eine Ablehnung in freier Formulierung
    wie 'Ich lehne ab...', oder ein reiner Platzhaltertext), ist 'invalid'
    (keine Aufnahme, kein automatischer Beitritt bei Unklarheit) -- SYMMETRISCH
    zur bereits vorhandenen leeren-Antwort-Behandlung. Eine leere Antwort
    bleibt ebenfalls 'invalid'.

    Bewusste Grenze: eine reale Persona/ein Mensch, die/der trotz expliziter
    Protokollanweisung ('Antworte mit einem klaren Ja oder Nein am Anfang
    deiner Antwort') nicht mit diesem Wort beginnt, wird NICHT aufgenommen
    (invalid statt Rateversuch) -- das ist die im Auftrag geforderte
    Umkehr des Defaults, kein Bug. Fuer einen echten Live-Piloten bleibt ein
    vom Modell erzwungenes strukturiertes Antwortformat (z.B. JSON
    {'decision': 'accept'|'reject'}) ein moeglicher spaeterer Ausbau, kein
    Fix in diesem Restintegrations-Scope (WEGKARTE §5 'kein
    Store-/Protokollneubau').

    W1-Fix (F..., PLAN-CRITIC.md, Test 02 review_p2w_boundaries.py):
    'vollstaendig positiv/negativ' statt nur 'beginnt mit' -- eine Antwort
    wie 'Ja, ich habe die Einladung gelesen. Ich lehne dieses Angebot ab
    und bleibe draussen.' darf trotz fuehrendem Ja-Wort NICHT als Zusage
    gelten (das fuehrende Wort beantwortet hier nur "gelesen?", nicht die
    eigentliche Frage). Geprueft wird das STRUKTURELL, ohne jede
    Negationswortliste: eine Antwort bleibt nur dann vollstaendig positiv/
    negativ, wenn sie aus GENAU EINEM Satz besteht (hoechstens EIN
    Satzendezeichen '.'/'!'/'?', und dieses steht -- falls vorhanden -- am
    Ende, nicht mittendrin). Ein zweiter, eigenstaendiger Satz NACH dem
    ersten (weiteres Satzendezeichen mit folgendem Text, oder mehr als ein
    Satzendezeichen insgesamt) macht die Antwort unklar -- 'invalid', auch
    wenn das fuehrende Wort ein Protokollwort war. Einfache Antworten ohne
    oder mit nur einem abschliessenden Satzendezeichen ('Ja', 'Ja.',
    'Ja, ich nehme an.', 'Nein, ich lehne ab.') bleiben unveraendert
    accept/reject -- nur echte Mehrsatz-Antworten wechseln zu invalid."""
    stripped = (text or "").strip()
    if not stripped:
        return "invalid"
    first_word = stripped.split(None, 1)[0].strip(".,!?:;").lower()
    if first_word in _ACCEPT_LEAD_WORDS:
        decision = "accept"
    elif first_word in _REJECT_LEAD_WORDS:
        decision = "reject"
    else:
        return "invalid"
    # W1-B1-Fix (Main-Nacharbeit, End-Critic BLOCKER 1): Zeilenumbruch
    # zaehlt ebenfalls als Satzgrenze -- eine Antwort wie
    # 'Ja\nIch lehne ab und bleibe draussen' (zweiter, widersprechender
    # Satz nur per Newline abgetrennt) umging zuvor die Mehrsatz-Pruefung
    # und wurde faelschlich accept. Fuehrende/abschliessende Umbrueche
    # sind durch das obige .strip() entfernt und bleiben unschaedlich.
    sentence_enders = [i for i, ch in enumerate(stripped) if ch in ".!?\n\r"]
    if sentence_enders:
        trailing_after_last = stripped[sentence_enders[-1] + 1:].strip()
        if trailing_after_last or len(sentence_enders) > 1:
            return "invalid"
    return decision


_DECISION_CONTRACT_VALUES = ("accept", "reject")
_DECISION_CONTRACT_JSON_KEYS = frozenset({"offer_id", "participant_id", "decision", "explanation"})
_DECISION_CONTRACT_REQUIRED_KEYS = frozenset({"offer_id", "participant_id", "decision"})
_DECISION_LINE_RE = re.compile(
    r"^\s*ENTSCHEIDUNG\s+offer_id=(?P<offer_id>\S+)\s+participant_id=(?P<participant_id>\S+)\s+"
    r"decision=(?P<decision>accept|reject)(?:\s+explanation=(?P<explanation>.*))?\s*$",
    re.IGNORECASE,
)


def decision_contract_instruction(offer_id: str, participant_id: str) -> str:
    """I1 (WEGKARTE §"eindeutiges Entscheidungsereignis", MAIN-ENTSCHEIDUNG
    I1-Kontrollform): Protokolltext, der einer Persona VOR ihrer Entscheidung
    mitteilt, mit welcher vollstaendig validierbaren Kontrollform sie
    antworten muss -- IDs erreichen so tatsaechlich den Modellprompt (nicht
    nur nachtraeglich das Audit-Log, s. `mmo_sim/ui/tui.py` invite_ctx)."""
    offer_json = json.dumps(offer_id)
    participant_json = json.dumps(participant_id)
    return (
        "Antworte AUSSCHLIESSLICH mit einer der beiden folgenden Formen (kein "
        "Fliesstext, keine weitere Zeile davor/danach ausserhalb der Felder):\n"
        f'  1) JSON-Objekt: {{"offer_id": {offer_json}, "participant_id": {participant_json}, '
        '"decision": "accept"|"reject", "explanation": "<optional>"}\n'
        f"  2) Textzeile: ENTSCHEIDUNG offer_id={offer_id} participant_id={participant_id} "
        "decision=accept|reject [explanation=<optionaler Text ohne Zeilenumbruch>]\n"
        "offer_id und participant_id MUESSEN exakt den oben genannten Werten entsprechen -- "
        "jede andere/fehlende/zusaetzliche Form ist ungueltig und wird NICHT aufgenommen."
    )


def interpret_decision_contract(
    text: str, *, offer_id: str, participant_id: str,
) -> tuple[str, str | None]:
    """I1 (WEGKARTE, MAIN-ENTSCHEIDUNG I1-Kontrollform, PLAN-CRITIC F1/F2):
    vollstaendig validierbare Kontrollform fuer eine Einladungs-/
    Leaderentscheidung -- JSON ODER eine gleichwertige enge Textgrammatik,
    BEIDE mit geprueftem Bezug (offer_id/participant_id MUESSEN exakt zum
    tatsaechlichen Angebot/Entscheider passen, VOR jeder Aufnahme geprueft).
    Falscher Bezug, widersprechende/unbekannte Zusatzfelder, unvollstaendige
    oder sonstige Form -> ('invalid', None) -- keine Aufnahme.

    Ersetzt die alte 'fuehrendes Wort + Satzanzahl'-Heuristik fuer
    Einladungs-/Leaderentscheidungen: Case 02 ('Ja, ich habe die Einladung
    gelesen und lehne sie ab.') ist strukturell IMMER invalid, unabhaengig
    vom Wortlaut -- kein Rateversuch an natuerlicher Sprache mehr fuer genau
    diese Entscheidungsklasse. Normale Spiel-/Abspracheturns durchlaufen
    diese Funktion NICHT (WEGKARTE: 'Normale Spielturns bleiben frei')."""
    stripped = (text or "").strip()
    if not stripped:
        return "invalid", None
    decision: str | None = None
    got_offer: object = None
    got_participant: object = None
    explanation: object = None
    try:
        # PLAN-CRITIC F10/Auflage 7 (bindend): `json.loads` kollabiert
        # doppelte Objekt-Keys BEIM PARSEN SELBST auf den letzten Wert --
        # eine Pruefung auf dem fertigen `dict` (z.B. Feldanzahl) kann ein
        # Duplikat wie {"decision":"reject","decision":"accept"} STRUKTURELL
        # nicht mehr erkennen (Python hat den ersten Wert bereits verworfen).
        # `object_pairs_hook` sieht die ROHE (key, value)-Paarliste VOR dem
        # Kollabieren -- ein doppelter Key in dieser Liste macht das Objekt
        # sofort 'invalid', unabhaengig davon, welcher Wert "gewinnen" wuerde.
        def _reject_duplicate_keys(pairs):
            seen = set()
            for key, _value in pairs:
                if key in seen:
                    raise ValueError(f"doppelter JSON-Key: {key!r}")
                seen.add(key)
            return dict(pairs)

        parsed_json = json.loads(stripped, object_pairs_hook=_reject_duplicate_keys)
    except (json.JSONDecodeError, ValueError):
        parsed_json = None
    if isinstance(parsed_json, dict):
        if not set(parsed_json.keys()) <= _DECISION_CONTRACT_JSON_KEYS:
            return "invalid", None  # widerspruechliche/unbekannte Zusatzfelder
        if not _DECISION_CONTRACT_REQUIRED_KEYS <= set(parsed_json.keys()):
            return "invalid", None  # unvollstaendig
        got_offer = parsed_json.get("offer_id")
        got_participant = parsed_json.get("participant_id")
        raw_decision = parsed_json.get("decision")
        explanation = parsed_json.get("explanation")
        if not isinstance(raw_decision, str) or raw_decision.lower() not in _DECISION_CONTRACT_VALUES:
            return "invalid", None
        decision = raw_decision.lower()
    else:
        m = _DECISION_LINE_RE.match(stripped)
        if not m:
            return "invalid", None
        got_offer = m.group("offer_id")
        got_participant = m.group("participant_id")
        decision = m.group("decision").lower()
        explanation = m.group("explanation")
    if str(got_offer) != str(offer_id) or str(got_participant) != str(participant_id):
        return "invalid", None  # falscher Bezug -- kein Auto-Accept durch Namensgleichheit
    return decision, explanation


_CREATION_PAUSE_CONTROL_LINE = "STEUERUNG erschaffung_pause"


def creation_pause_control_instruction() -> str:
    """C4 (P2-Community-Ergebnisuebergabe 2026-09-25, MAIN-DATENWEGENTSCHEIDUNG.md
    §4; 11_EINSTIEG_CHARAKTERE_UND_KOOP.md §8: KI-Personas "treffen eigene
    Entscheidungen und koennen auch ablehnen, pausieren oder andere Ziele
    waehlen"): Protokolltext fuer den strukturierten Pause-/Abbruch-
    Kontrollvertrag im persona-getriebenen Erschaffungsdialog -- ANALOG
    `decision_contract_instruction` (dieselbe Bauart: eine EXAKTE, allein-
    stehende Kontrollzeile statt eines Keyword-/Negationswort-Scans im
    Fliesstext, s. `interpret_creation_pause_control`). Der echte
    Entscheider (der Persona-Driver, NICHT der Harness) erhaelt diese
    Instruktion VOR seiner Antwort -- ein Transportfehler oder eine
    erschoepfte Fake-Antwortliste bleibt davon unberuehrt kein Willensbeweis
    (02_ABNAHME 'Eigener Kontext/Pause')."""
    return (
        "Falls du diesen Erschaffungsdialog jetzt bewusst pausieren/abbrechen "
        "willst (kein weiterer Schritt in diesem Versuch -- dein bisheriger "
        "Fortschritt bleibt erhalten und ist spaeter fortsetzbar), antworte "
        f"AUSSCHLIESSLICH mit der Zeile: {_CREATION_PAUSE_CONTROL_LINE}\n"
        "Jede andere Antwort ist eine gewoehnliche inhaltliche Antwort auf die "
        "obige Frage der Spielleitung -- auch wenn sie das Wort 'Pause' erwaehnt."
    )


def interpret_creation_pause_control(text: str) -> bool:
    """`True` NUR bei einer EXAKTEN, alleinstehenden Kontrollzeile -- kein
    Keyword-/Negationswort-Scan im Fliesstext (derselbe strukturelle Grundsatz
    wie `interpret_yes_no_decision`/`interpret_decision_contract`: der
    ADAPTER/die Runtime durchsucht NICHT selbststaendig freien Text nach
    einem Steuerungswunsch). Eine gewoehnliche Antwort, die dieses Wort
    irgendwo ERWAEHNT (z.B. 'Mein Chrononaut braucht eine Gefechtspause von
    der Front') bleibt eine gewoehnliche Figurenantwort, keine Pause."""
    return (text or "").strip().lower() == _CREATION_PAUSE_CONTROL_LINE.lower()


def human_menu_decision(raw_answer: str) -> tuple[str, str | None]:
    """I1 (MAIN-ENTSCHEIDUNG: 'Human-Ja/Nein im eindeutig bezeichneten Menue
    wird technisch in denselben Ereignisvertrag umgesetzt -- kein JSON fuer
    Menschen'). Die UI-Frage selbst stellt die Bindung an offer_id/
    participant_id her (genau EINE offene Frage an genau EINEN Entscheider);
    der Mensch tippt nur ein einfaches Ja/Nein. Liefert dieselbe (decision,
    explanation)-Form wie `interpret_decision_contract`, damit beide Pfade
    strukturell denselben Vertrag bedienen."""
    return interpret_yes_no_decision(raw_answer), None


_INITIATIVE_ACTIONS = ("propose", "pause")


def initiative_proposal_contract_instruction(candidate_ids: list[str]) -> str:
    """I1-analog fuer die begrenzte Lobbyinitiative (01_AUFTRAG_LOBBY_INITIATIVE.md
    §4 A/B): eine Persona OHNE bereits an sie gerichtetes offenes Angebot
    entscheidet in einem Initiativfenster, ob sie selbst einen Vorschlag
    macht (und wen sie dafuer wuenscht) oder dieses Fenster auslaesst
    (pausiert). Dieselbe strukturelle Bauart wie
    `decision_contract_instruction` -- EXAKTE Kontrollform, kein Keyword-/
    Negationswort-Scan im Fliesstext; eine Antwort, die diese Form nicht
    erfuellt, ist 'invalid' (kein Vorschlag, keine versteckte
    Ersatzentscheidung, s. `interpret_initiative_proposal`).

    K3-Nachzug (01_AUFTRAG_LOBBY_KONTINUITAET.md §3 B, REVIEW-LOBBY.md §5):
    additiv um `leader` (Self-Leader bleibt Default, aber NICHT mehr die
    einzige Rolle -- ein anderer Kandidat aus `wants` kann als Leader
    vorgeschlagen werden, muss aber selbst zustimmen, s. Aufrufer),
    `activity` (freier Aktivitaetswunsch, reiner Transport/Audit) und
    `message` (normale oeffentliche Lobbyaeusserung, wird -- falls gesetzt
    -- tatsaechlich in den erlaubten oeffentlichen Lobbykanal
    (`core.store.Lobby.post_lobby_message`) geschrieben, s. Aufrufer)
    erweitert. Alle drei Felder sind OPTIONAL -- eine Antwort ohne sie
    bleibt strukturell identisch zur alten Form (Rueckwaertskompatibilitaet
    zu bestehenden L01-L10-Kontrolleingaben)."""
    candidates_json = json.dumps(sorted(candidate_ids), ensure_ascii=False)
    return (
        "Du hast jetzt ein begrenztes eigenes Lobby-Initiativfenster (kein offenes Angebot "
        "wartet gerade auf deine Antwort). Antworte AUSSCHLIESSLICH mit EINEM der beiden "
        "folgenden JSON-Objekte (kein Fliesstext, keine weitere Zeile davor/danach):\n"
        '  1) {"action": "propose", '
        f'"wants": [<0..4 Teilnehmer-IDs aus {candidates_json}>], '
        '"leader": "self" | <eine ID aus "wants">, '
        '"activity": "<optionaler Aktivitaetswunsch>", '
        '"message": "<optionale oeffentliche Lobbyaeusserung>"}\n'
        '  2) {"action": "pause", "message": "<optionale oeffentliche Lobbyaeusserung>"}\n'
        "\"wants\" darf NUR IDs aus der oben genannten Liste bereits spielbereiter, freier "
        "Mitglieder enthalten (leere Liste = du willst solo spielen); \"leader\" ist OPTIONAL "
        "(fehlt es, bist automatisch DU Leader deines eigenen Vorschlags) -- schlaegst du "
        "stattdessen jemand ANDEREN aus \"wants\" als Leader vor, muss diese Person selbst "
        "zustimmen (blosses Nennen ist KEINE Zusage); \"activity\"/\"message\" sind OPTIONAL "
        "und duerfen fehlen. Jede andere Form (fehlendes/falsches 'action'-Feld, unbekannte ID, "
        "zusaetzliche Felder, Fliesstext) ist ungueltig und loest KEIN Angebot aus."
    )


def interpret_initiative_proposal(
    text: str, *, candidate_ids: list[str],
) -> tuple[str, list[str], dict]:
    """Gegenstueck zu `interpret_decision_contract` fuer die freie
    Lobbyinitiative: liefert ('propose', wants, extra) | ('pause', [], extra)
    | ('invalid', [], {}). Strukturell geprueft (JSON-Objekt, geschlossene
    Feldmenge, 'wants' eine Teilmenge der tatsaechlich uebergebenen
    Kandidaten-IDs) -- KEIN Rateversuch an natuerlicher Sprache.

    K3-Nachzug: `extra` traegt `leader` ("self" | <ID aus wants> | None fuer
    pause), `activity` (str | None) und `message` (str | None). Ein
    `leader`-Wert, der NICHT "self" und NICHT Teil von `wants` ist
    (fremdgebunden/unbekannt), macht die GESAMTE Antwort 'invalid' -- kein
    Konsens durch eine unklare/fremde Bindung (01_AUFTRAG §3 B: "ungueltige/
    falsche/mehrdeutige Zuordnung erzeugt keinen Konsens")."""
    stripped = (text or "").strip()
    if not stripped:
        return "invalid", [], {}
    try:
        def _reject_duplicate_keys(pairs):
            seen = set()
            for key, _value in pairs:
                if key in seen:
                    raise ValueError(f"doppelter JSON-Key: {key!r}")
                seen.add(key)
            return dict(pairs)

        parsed = json.loads(stripped, object_pairs_hook=_reject_duplicate_keys)
    except (json.JSONDecodeError, ValueError):
        return "invalid", [], {}
    if not isinstance(parsed, dict):
        return "invalid", [], {}
    action = parsed.get("action")
    if action == "pause":
        if not set(parsed.keys()) <= {"action", "message"}:
            return "invalid", [], {}
        message = parsed.get("message")
        if message is not None and not isinstance(message, str):
            return "invalid", [], {}
        return "pause", [], {"leader": None, "activity": None, "message": message or None}
    if action == "propose":
        if not set(parsed.keys()) <= {"action", "wants", "leader", "activity", "message"}:
            return "invalid", [], {}
        wants = parsed.get("wants", [])
        if not isinstance(wants, list) or not all(isinstance(w, str) for w in wants):
            return "invalid", [], {}
        candidate_set = set(candidate_ids)
        if not set(wants) <= candidate_set:
            return "invalid", [], {}
        if len(set(wants)) != len(wants):
            return "invalid", [], {}  # kein Duplikat -- keine erfundene Mehrfachbindung
        leader = parsed.get("leader", "self")
        if leader is None:
            leader = "self"
        if not isinstance(leader, str):
            return "invalid", [], {}
        if leader != "self" and leader not in set(wants):
            return "invalid", [], {}  # fremdgebunden/unbekannt -- kein Konsens (01_AUFTRAG §3 B)
        activity = parsed.get("activity")
        if activity is not None and not isinstance(activity, str):
            return "invalid", [], {}
        message = parsed.get("message")
        if message is not None and not isinstance(message, str):
            return "invalid", [], {}
        return "propose", list(wants), {"leader": leader, "activity": activity, "message": message}
    return "invalid", [], {}


class ParticipantDriver(Protocol):
    """Human- und Persona-Driver implementieren dasselbe Protokoll."""

    def decide(self, context: dict) -> ParticipantDecision: ...


class GMTransport(Protocol):
    """Identischer Vertrag zu `sl_stub.SLStub.turn()` / `agent_mp.sl_client.
    SLSession.turn()`: {content, usage, sources, latency_s, chat_id}.

    E4 (Auflage 4, MAIN-ENTSCHEIDUNG I2-Nachzug GM-Weg): additiv um ein
    optionales `output_limit_tokens` erweitert -- Default `None` haelt jeden
    bestehenden Aufrufer/Fake ohne dieses Argument unveraendert lauffaehig
    (P1-Konsistenz, s. `mmo_sim/core/store.py:submit_to_sl`, das den
    Parameter nur uebergibt, wenn er tatsaechlich bekannt ist)."""

    def turn(self, turn_idx: int, user_text: str, output_limit_tokens: float | None = None) -> dict: ...


def render_public_wire_text(context: dict) -> str:
    """F1 (K7): serialisiert die VOLLE erlaubte oeffentliche Sicht
    (`context["table_view"]`, s. `core/store.persona_view`) zusammen mit dem
    eigentlichen `user`-Prompt in den Text, der tatsaechlich an den Persona-
    Empfaenger (HTTP-Body/CLI-STDIN) geht. Ohne `table_view` (z.B. reine
    Preflight-/Isolationstests) bleibt das Verhalten unveraendert -- nur der
    rohe `user`-Text. Fremde private States/Operatorwissen gehen NIE in
    `table_view` ein (das filtert bereits `core/store.persona_view`) -- diese
    Funktion serialisiert nur, was der Aufrufer bereits als erlaubt
    markiert hat.

    R10-Restintegrationsfix (WEGKARTE §7, REVIEW-P2R.md R-D, Test 10):
    `context["own_context"]` (der eigene aktuelle Persona-/Chrononaut-State,
    von `core/runtime.py:_collect_reflections` gesetzt, WEIL `system` dort
    bewusst der generische Reflexions-Sentinel bleibt) wird -- falls vom
    Aufrufer gesetzt -- ZUSAETZLICH in denselben Wire-Text eingebettet, der
    tatsaechlich an den Empfaenger (HTTP-Body/CLI-STDIN) geht. Normale
    Spiel-/Absprache-Turns setzen `own_context` nicht (ihr eigener State
    steht bereits im `system`-Feld) -- fuer sie aendert sich nichts."""
    user = context.get("user", "")
    own_context = context.get("own_context")
    table_view = context.get("table_view")
    parts = [user]
    if own_context:
        parts.append(f"\n\n[EIGENER_KONTEXT]\n{own_context}")
    if table_view:
        parts.append(f"\n\n[OEFFENTLICHE_TISCHSICHT]\n{json.dumps(table_view, ensure_ascii=False, sort_keys=True)}")
    return "".join(parts)
