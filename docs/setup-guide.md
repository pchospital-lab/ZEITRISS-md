---
title: "ZEITRISS Setup-Guide"
version: 4.2.6
tags: [meta, setup]
---

# ZEITRISS Setup-Guide

Alles rund um Installation, Konfiguration und Betrieb. Spielinhalte und
Regeln findest du im [Spieler-Handbuch](../core/spieler-handbuch.md).

---

## Inhalt

1. [Überblick: Wie ZEITRISS läuft](#überblick-wie-zeitriss-läuft)
2. [Was der Launcher dir anbietet](#was-der-launcher-dir-anbietet)
3. [Komplett-Setup in OpenWebUI (empfohlen)](#komplett-setup-in-openwebui-empfohlen)
4. [Browser-Einstieg ohne Installation](#browser-einstieg-ohne-installation)
   (optional, nachgeordnet)
5. [Updates und Wartung](#updates-und-wartung)
6. [Weiterführendes](#weiterführendes-gruppenspiel-lokal-gpu-variante-portabler-export)
   — Gruppenspiel, Lokal-GPU-Variante, Export
7. [Troubleshooting](#troubleshooting)
8. [Referenz](#referenz)

---

## Überblick: Wie ZEITRISS läuft

ZEITRISS wird als Terminal-Computerspiel für Linux Mint gespielt
(`python3 scripts/mmo_sim.py`, siehe [Spielerstart](spielerstart.md)). Das
Regelwerk dahinter ist **keine klassische Spiel-Engine**, sondern ein
Masterprompt plus 19 Wissensmodule, Retrieval-Logik, Save-JSON und ein
klarer Spielrhythmus; die KI-Spielleitung läuft als Modellaufruf über den
unten eingerichteten Backend-Stack. Dasselbe Regelwerk lässt sich
zusätzlich, nachgeordnet, direkt in einer Chat-/Projektplattform
ausprobieren.

Das dokumentierte Cloud-Referenzsetup läuft über OpenWebUI +
OpenRouter/LiteLLM. Alternativ bindet der Launcher einen lokalen
OpenAI-kompatiblen Modellserver an. Die Wahl **cloud** oder **local**
erfolgt bereits bei der ersten Einrichtung; die Voraussetzungen stehen
unter [Lokaler Modellserver](#lokaler-modellserver). OpenWebUI verwaltet
in beiden Wegen Wissen, Preset und Modellroute für das Terminal und den
optionalen Browser-Chat. Für den Chatversuch auf anderen Plattformen kann
ZEITRISS zusätzlich laufen, wenn
diese projektweite Anweisungen, projektweite Quellen/Knowledge und Retrieval
sauber unterstützen.

| Komponente des Terminalbackends (inkl. optionalem Chatweg) | Dort nötig? | Wofür |
| --- | --- | --- |
| **OpenWebUI** (Docker-Container) | ✅ nötig | Lokale Verwaltung/API-Backend des Terminalspiels (Wissen, Preset, Modellroute); seine Browseroberfläche ist zusätzlich der optionale Chatweg |
| **ZEITRISS-Repo + Python** | ✅ nötig | Regelwerk + Setup-Script dieses Wegs |
| **OpenRouter-Key** | Im Cloud-Referenzweg nötig | Zugang zum Cloudmodell; im Localpfad nicht erforderlich |
| **OpenWebUI-API-Key** | ✅ nötig | damit Setup-Script Preset + KB schreiben kann |
| **LiteLLM** (Docker-Container) | Bestandteil des Cloud-Referenzwegs | Prompt-Cache und Cloudroute; kein allgemeiner Zwang im Localpfad |
| **Lokaler OpenAI-kompatibler Modellserver** | Bei `local` nötig | Erreichbare Server-Basis-URL, exakte served-model-ID und eigener lokaler Token |
| **Ollama** | Optional, manuelle Sonderwege | Sprachmodell **und/oder** Embedding; konkrete Modell-/Hardwarequalität hier nicht abgenommen |

> 💡 **Was ihr selbst braucht, was der Launcher macht:** Ihr installiert
> einmalig **Docker** und **Python** und richtet den **OpenWebUI-Zugang**
> ein. Für **cloud** kommt der OpenRouter-Key hinzu; für **local**
> braucht ihr einen erreichbaren Modellserver mit genauer Modell-ID und
> eigenem lokalen Token. Der Launcher (`python scripts/zeitriss.py`)
> führt durch OpenWebUI, Preset und Knowledge Base sowie den gewählten
> Modellanschluss. LiteLLM gehört zum Cloud-Referenzweg.

---

## Was der Launcher dir anbietet

Der Launcher (`python scripts/zeitriss.py`) richtet OpenWebUI und den
gewählten Modellanschluss ein: **cloud** über den Cloud-Referenzweg oder
**local** über einen passenden lokalen Modellserver. Nach der Einrichtung
ist **[M] ZEITRISS spielen (Terminal)** der normale Produktstart — siehe
[Spielerstart](spielerstart.md). Der Launcher bietet außerdem:

**[1] ZEITRISS einrichten (empfohlen).** Der Launcher führt durch die
Einrichtung und fragt nach der OpenWebUI-Freigabe nach **cloud** oder
**local**. Der dokumentierte Cloud-Referenzweg verwendet OpenWebUI,
OpenRouter, Claude Sonnet 4.6 und LiteLLM-Cache; die Regel-QA ist gegen
diesen Stack kalibriert. Den lokalen Anschluss erklärt
[Lokaler Modellserver](#lokaler-modellserver). →
[Komplett-Setup in OpenWebUI unten](#komplett-setup-in-openwebui-empfohlen)

**[M] ZEITRISS spielen (Terminal).** Nach der Einrichtung der normale
Produktstart — startet das Terminalspiel direkt, ohne Browser. →
[Spielerstart](spielerstart.md)

**[2] Masterprompt und Wissensdateien exportieren (ohne Gewähr).** Du
willst das Regelwerk zusätzlich auf einer anderen Chat-Plattform
ausprobieren, die projektweite Anweisungen/System-Prompt und
Wissensdateien/Quellen verwaltet? Der Launcher erzeugt dir ein
Export-Paket. Wenn das Anweisungsfeld zu klein für den Masterprompt ist,
liefert das Export-Paket eine kurze Bootstrap-Anweisung; der Masterprompt
wird dann als projektweite Quelle genutzt. Du importierst es manuell in
deine Plattform. **Wir testen nicht gegen andere Plattformen, Regel-Glitches
sind möglich** — das ist Do-it-yourself-Terrain. →
[Portabler Export unten](#portabler-export-ohne-gewähr)

### Getestet / ungetestet

**Getestet und kalibriert:** OpenWebUI + OpenRouter + Sonnet 4.6 + LiteLLM.
Die gesamte Regel-QA (Probenformeln, HUD, Px-Logik, Retrieval-Checks) läuft
gegen diesen Stack. Wer hier bleibt, spielt auf dem Stand, gegen den wir
selbst testen.

**Nicht kalibriert, technisch möglich, DIY:**

- **Andere Chat-Plattformen** (Export-Paket, Menu [2]) — Retrieval- und
  System-Prompt-Verhalten variiert, Regel-Glitches sind möglich.
- **Lokale Sprachmodelle** — der lokale Anschluss ist getrennt von der
  konkreten Modell-, Hardware- und Antwortqualität zu betrachten. Eine
  solche Praxisabnahme ist hier nicht zugesagt; die manuelle
  Ollama-Variante unten bleibt ungeprüft.
- **Lokale Embedding-Engine** via Ollama — reine KB-Indizierung, läuft,
  aber der Default-MiniLM reicht für 19 Dateien ebenso.

Feedback zu allen Pfaden gerne als Issue — aktive Fehlersuche oder
Support leisten wir nur für den Golden Setup.

---

## Komplett-Setup in OpenWebUI (empfohlen)

Dieser Pfad richtet OpenWebUI und den gewählten Modellanschluss ein.
Die gekennzeichneten Cloudschritte beschreiben den Referenzweg; bei
**local** gelten die angegebenen Abzweige und der Abschnitt
[Lokaler Modellserver](#lokaler-modellserver). Du installierst **Docker
und Python** und bringst den jeweils nötigen Modellzugang mit; durch
die weitere Einrichtung führt der Launcher (`python scripts/zeitriss.py`).

> i️ **Zeitaufwand beim ersten Mal (historischer Richtwert, nicht neu
> geprüft):** 30-60 Minuten (inklusive Docker- und Python-Installation).
> Reine Launcher-Laufzeit ohne Installation: 5-10 Minuten. Updates später:
> 1-2 Minuten.

---

### Schritt 1 - Docker installieren

Docker ist die Voraussetzung für OpenWebUI; im Cloud-Referenzweg läuft
zusätzlich LiteLLM als Container auf deinem Rechner. Den Launcher interessiert
das nicht, er ruft einfach `docker`-Befehle auf. Docker muss also
**einmal installiert und gestartet** sein, bevor der Launcher läuft.

1. **Installieren:** <https://docs.docker.com/get-docker/>
   - Linux (Mint und andere Distros): je nach Distro, z. B. Ubuntu/Debian
     `sudo apt install docker.io`.
   - macOS (ungeprüfte Nebenkompatibilität, ohne Laufzusage): "Docker
     Desktop" herunterladen und installieren.
2. **Starten:**
   - Linux: `sudo systemctl start docker` (und optional
     `sudo systemctl enable docker` für Autostart nach Reboot).
   - macOS (ungeprüfte Nebenkompatibilität, ohne Laufzusage): Docker
     Desktop öffnen (Wal-Icon in der Menüleiste), warten bis der Status
     "Docker Desktop is running" erscheint.
3. **Test:** `docker ps` im Terminal. Wenn eine leere Tabelle
   erscheint (nur Kopfzeile), läuft Docker. Fehlermeldungen wie
   "Cannot connect to the Docker daemon" bedeuten: Docker ist zwar
   installiert, aber nicht gestartet.

---

### Schritt 2 - Python 3 installieren

Der Launcher ist ein Python-Script. Du brauchst Python 3.9 oder neuer.

- **Linux:** meist vorinstalliert. Wenn nicht: `sudo apt install python3`.
- **macOS (ungeprüfte Nebenkompatibilität, ohne Laufzusage):** meist
  vorinstalliert. Testen: `python3 --version`. Wenn nicht vorhanden,
  `brew install python3` oder von <https://python.org>.

> Kein Terminal zur Hand? → [Wie öffne ich ein Terminal?](terminal-help.md)

---

### Schritt 3 - OpenRouter-Account + Key besorgen

**Nur für `cloud`:** Dieser Schritt gehört zum Cloud-Referenzweg.
Bei **local** benötigst du keinen OpenRouter-Account oder Cloudkey;
bereite stattdessen den [lokalen Modellserver](#lokaler-modellserver)
vor und fahre mit Schritt 4 fort.

OpenRouter liefert das Sprachmodell (Claude Sonnet 4.6, pay-per-token,
kein Abo). Du brauchst **einen Account, ein kleines Guthaben und einen
API-Key**.

1. **Account anlegen:** <https://openrouter.ai> → "Sign Up".
2. **Guthaben einzahlen:** <https://openrouter.ai/credits> - 5 USD
   reichen laut historischem Richtwert (nicht neu geprüft, keine aktuelle
   Preiszusage) für viele Spielstunden, mit aktivem LiteLLM-Cache in
   Schritt 6 geschätzt ~20+ Spielstunden.
3. **Privacy-Einstellung setzen:** <https://openrouter.ai/settings/privacy>
   → in der Provider-Liste **Anthropic** auf *Allowed / Erlaubt* setzen
   (meistens ein Toggle-Schalter oder eine Checkbox). AWS Bedrock ist
   eine Alternative zu Anthropic, beides zusammen schadet nicht. Ohne
   diesen Schritt blockiert OpenRouter später den LiteLLM-Cache, und
   die ~90-%-Ersparnis (historischer Richtwert) ist weg.
4. **Key erzeugen:** <https://openrouter.ai/keys> → "Create Key" →
   Namen vergeben (z. B. "zeitriss") → Key kopieren. Er beginnt mit
   `sk-or-v1-...`. **Key jetzt sofort wegspeichern** (Notiz-App,
   Passwort-Manager) - OpenRouter zeigt ihn dir nur einmal.

---

### Schritt 4 - ZEITRISS herunterladen

Der normale Weg ist der **ZIP-Download**: Auf GitHub "Code → Download ZIP"
klicken, entpacken, Terminal im entpackten Ordner öffnen (siehe
[Wie öffne ich ein Terminal?](terminal-help.md)). Updates holst du dir
danach direkt im Launcher über **[4] Nach Updates suchen** — ein erneuter
manueller ZIP-Download ist dafür NICHT mehr nötig (s.
[Updates und Wartung](#updates-und-wartung)).

**Entwickleralternative — Git-Checkout:** Wer Git installiert hat und
lieber per `git pull` aktualisiert, kann stattdessen klonen — der
Launcher nutzt in diesem Fall automatisch den Git-Fast-forward-Weg statt
des ZIP-Wegs:

```bash
git clone https://github.com/pchospital-lab/ZEITRISS-md.git
cd ZEITRISS-md
```

Kein Git installiert? <https://git-scm.com/downloads>. Für den normalen
Einstieg reicht aber der ZIP-Download oben.

---

### Schritt 5 - Launcher starten

Der normale Weg ist der Mint-Nutzerstarter: Doppelklick auf `zeitriss.sh`
im Dateimanager (Nemo fragt einmalig nach „Im Terminal ausführen" — siehe
[Wie öffne ich ein Terminal?](terminal-help.md)), oder direkt im bereits
offenen Terminal:

```bash
./zeitriss.sh
```

Entwickler-Direktstart `python scripts/zeitriss.py` funktioniert
nachgeordnet ebenfalls (dieselbe private Projektumgebung, derselbe
Datenspeicherort). Unter macOS (ungeprüfte Nebenkompatibilität, ohne
Laufzusage) ebenfalls `./zeitriss.sh`.

Der Launcher zeigt dir oben einen Status-Block (Python/Docker/OpenWebUI/
Keys als ✓ oder -) und ein Menü, gruppiert in *Einrichtung* und
*Im Betrieb*:

```
  ── Einrichtung (wähle einen Weg) ──────────────
   [1]  ZEITRISS einrichten (empfohlen, Golden Setup)
   [L]  Einrichten mit Einstimmung (optional) — wie [1], eingerahmt als ITI-Bergung
   [2]  Masterprompt und Wissensdateien exportieren (ohne Gewähr)

  ── Im Betrieb ──────────────────────────────
   [M]  ZEITRISS spielen (Terminal)
   [3]  Regelwerk im Chat ausprobieren (Browser öffnen)
   [4]  Nach Updates suchen
   [5]  API-Keys ändern
   [6]  Bei mir läuft was nicht (Diagnose)
   [7]  Reset — Neuinstallation (⚠ destruktiv)

   [X]  Beenden
```

Unten steht eine Eingabezeile **`Auswahl:`**. Für die Erstinstallation
tipp **`1`** und drück Enter.

#### Lore-Setup (optional)

Der Launcher bietet zusätzlich den Menüpunkt **`[L]  Einrichten mit
Einstimmung (optional)`**.
Da läuft exakt dasselbe Setup wie unter `[1]`, nur in einen kurzen
Kodex-Funkspruch eingerahmt (Prolog im Terminal vor dem Setup, Welcome-
Box danach). Pure Kosmetik: die eigentliche Installation, alle Fehler-
meldungen und Retries bleiben genau wie im Standardpfad sichtbar.

Für Screenshots/QA: `ZEITRISS_RITE_INSTANT=1` schaltet die Typewriter-
Animation aus, alles erscheint sofort.

Designnotizen: siehe [`docs/first-contact-rite.md`](first-contact-rite.md).

#### Reset — Neuinstallation (destruktiv)

Menüpunkt **`[7]  Reset — Neuinstallation`** räumt den ZEITRISS-Zustand
in OpenWebUI komplett weg und startet danach automatisch ein frisches
`[1]`-Setup. Gedacht für Situationen, in denen `[6] Diagnose` zwar einen
Fehler findet, aber der Auto-Fix nicht reicht (z.B. nach kaputtem Upgrade
oder manuellen Edits, die sich nicht mehr per Sync einfangen lassen).

Bevor irgendwas gelöscht wird, zeigt der Launcher eine **konkrete
Trefferliste**: welche Presets, KBs und das Sync-Manifest auf deiner
Instanz tatsächlich entfernt würden. Danach zwei Bestätigungen:
LiteLLM-Container-Wahl (Default n, bleibt also drin) und Typo-Schutz
(Wort `RESET` in Großbuchstaben tippen).

Gelöscht werden: das ZEITRISS-Preset, die projektzugehörige Knowledge
Base samt Vektoren und hochgeladenen Dateien, das lokale Sync-Manifest
(`.openwebui-sync.json`). Behalten bleiben: der OpenWebUI-Container samt
Admin-Account, deine API-Keys in `~/.openwebui_env`, alle anderen
Presets/KBs in deiner OpenWebUI-Installation.

> ⚠️ **Exakter KB-Name, nicht Präfix.** Der Reset löscht nur die Knowledge
> Base, deren Name exakt dem Projekt-KB-Namen entspricht — nicht jede KB,
> die mit `ZEITRISS` beginnt. Zusätzlich prüft er vorher, ob die
> konfigurierten Presets tatsächlich auf genau diese KB zeigen; bei einer
> unklaren oder abweichenden Bindung bricht er vor jeder Löschung ab,
> statt zu raten. Eine manuelle Backup-KB mit einem Namen wie
> `ZEITRISS-BACKUP` wird dadurch schon über den Namen nicht getroffen —
> das ist aber keine Erfolgsgarantie für jede denkbare Altinstallation;
> der Launcher zeigt vor der Bestätigung trotzdem eine Trefferliste, dort
> sieht man's im Zweifel rechtzeitig.

---

### Schritt 6 - Was der Launcher dich jetzt fragt

> 💡 **Der Launcher ist dein Reiseleiter.** Er sagt dir im Terminal an
> jeder Stelle selbst, was zu tun ist - inklusive dem Browser-Teil
> (A + B). Die folgenden Unterschritte sind deshalb **eine
> ausführliche Referenz mit Screenshots-in-Prosa**, falls du nachlesen
> willst. Im Regelfall reicht es, dem Launcher-Output zu folgen.

Der Launcher arbeitet Menüpunkt [1] von oben nach unten ab und stoppt
nur dort, wo er etwas von dir braucht. Du musst zwischendrin **einmal
in den Browser wechseln** und den Admin-Account anlegen sowie deinen
OpenWebUI-API-Key erzeugen (A + B unten). Danach wählst du im Terminal
**cloud** oder **local** und gibst den dazugehörigen Modellzugang ein
(Schritt 6.4). Der OpenRouter-Key wird nur bei **cloud** benötigt;
Schlüsseleingaben bleiben verdeckt im Terminal.

#### 6.1 - Docker-Check

Der Launcher prüft, ob Docker läuft. Falls nicht, bricht er ab mit dem
Hinweis "Docker fehlt/läuft nicht". Dann zurück zu Schritt 1.

#### 6.2 - OpenWebUI-Container installieren + starten

Der Launcher fragt: *"Soll ich OpenWebUI jetzt starten? (j/n) [j]:"*

Enter drücken (= Ja). Der Launcher zieht den Docker-Container
`ghcr.io/open-webui/open-webui:main` (beim ersten Mal ~1 GB, 1-2 Min
Download) und startet ihn auf Port 8080.

Danach siehst du: *"✓  OpenWebUI läuft"*.

#### 6.3 - OpenWebUI im Browser einrichten (der Handarbeits-Teil)

Der Launcher fragt nun nach deinem **OpenWebUI-API-Key** und öffnet
dabei automatisch <http://localhost:8080> im Browser.

> ⏸️ **Launcher wartet jetzt auf dich.** Lass das Terminal offen,
> wechsel in den Browser, erledige A + B unten, kopier zum Schluss
> den Key - komm dann zurück ins Terminal (Schritt 6.4). Der Launcher
> ist **nicht** abgestürzt, er wartet.

**A) Admin-Account anlegen** (nur beim allerersten Mal)

Im Browser: Benutzername, E-Mail, Passwort eintragen. Das ist ein
**rein lokaler** Account - er bleibt auf deinem Rechner, keine Daten
werden irgendwohin geschickt.

**B) OpenWebUI-API-Key erzeugen**

Nach dem Anlegen landest du auf der OpenWebUI-Startseite. Nochmal auf
das Profil-Icon oben rechts → **Einstellungen → Account →
API Keys → "Create new key"** (oder **"Neuen Schlüssel erstellen"**)
→ Key kopieren.

> 💡 **OpenWebUI-Zugang und Modellzugang sind getrennt.** Der
> OpenWebUI-API-Key erlaubt dem Launcher, Preset und Knowledge Base
> einzurichten. Der Modellzugang folgt danach im Terminal: bei **cloud**
> der OpenRouter-Key, bei **local** Serveradresse, genaue Modell-ID und
> eigener lokaler Token. Der lokale Token ist kein LiteLLM-Masterkey.

#### 6.4 - Zurück ins Terminal

Der Launcher wartet immer noch auf deinen OpenWebUI-API-Key. Key
einfügen und Enter drücken:

- **Linux Terminal (gnome-terminal, Konsole ...):** **Ctrl+Shift+V**.
- **macOS Terminal / iTerm (ungeprüfte Nebenkompatibilität, ohne
  Laufzusage):** **Cmd+V**.

> ⚠️ **Eingabe ist unsichtbar** - du siehst nichts, während du einfügst.
> Das ist Absicht (wie bei Passwort-Eingaben). Einfach einfügen,
> Enter, fertig.

**C) Modellanschluss wählen: `cloud` oder `local`**

Nach dem OpenWebUI-Zugang fragt der Launcher nach dem Modellanschluss.

- **cloud:** Der folgende OpenRouter-Key-Schritt gehört zu diesem Weg.
- **local:** Gib Server-Basis-URL einschließlich `/v1`, genaue
  served-model-ID und eigenen lokalen Token ein; die Details stehen
  unter [Lokaler Modellserver](#lokaler-modellserver). Ein
  OpenRouter-Key oder LiteLLM-Masterkey wird dafür nicht benötigt.

**Bei `cloud`: OpenRouter-Key eingeben**

Hast du schon einmal einen OpenRouter-Key gespeichert (z. B. aus einem
früheren Lauf), lädt der Launcher ihn automatisch aus
`~/.openwebui_env` nach und fragt nicht erneut. Sonst fragt er jetzt
einmalig danach - Key von <https://openrouter.ai/keys> (`sk-or-v1-...`)
einfügen und Enter drücken, genau wie eben beim OpenWebUI-Key: die
Eingabe bleibt unsichtbar. Erlaube vorher unter
<https://openrouter.ai/settings/privacy> den Provider **Anthropic**,
sonst cached LiteLLM später nicht.

Nach Einrichtung des gewählten Modellanschlusses lädt der Launcher die
19 Wissensmodule nach OpenWebUI hoch, legt das Preset
`ZEITRISS v4.2.6 Uncut` an und prüft am Ende per Retrieval-Check, ob die
KB funktioniert. Dauer: **5-10 Minuten beim
ersten Mal** (Embeddings werden berechnet).

#### 6.5 - LiteLLM-Cache aktivieren

**Nur für `cloud`:** Bei **local** entfällt die LiteLLM-Einrichtung.

Im Cloud-Referenzweg bietet der Launcher die Aktivierung des
LiteLLM-Caches an. **Bestätige sie** für das dokumentierte Referenzsetup
(Sonnet 4.6 + LiteLLM + OpenWebUI). Die Option zum Weiterlaufen ohne
Cache bleibt für vorhandene Ausnahmefälle erhalten, etwa einen
blockierten Port 4000.

Nach einem Key fragt dich der Launcher hier **nicht** nochmal - deinen
OpenRouter-Key hat er bereits in Schritt 6.4 (Teil C) verdeckt erfasst.
Er landet spätestens jetzt in `scripts/litellm/.env` (chmod 600) und
muss bei späteren Starts nicht erneut eingegeben werden.

Der Launcher zieht dann den LiteLLM-Docker-Container, startet ihn auf
Port 4000 (nur lokal, nicht nach außen erreichbar), erzeugt einen
Master-Key, trägt die zugehörige OpenWebUI-Connection **automatisch** ein
und stellt das Preset **automatisch** auf das LiteLLM-Routing-Modell um.
Im Normalfall siehst du dafür nur zwei grüne Zeilen im Terminal
(`OpenWebUI-Connection: ...` und `Preset-Rewire: ...`) und danach *"Cache
ist live verkabelt ... Nichts mehr zu klicken"* — **kein Browser-Wechsel
nötig.**

Nur wenn die automatische Verknüpfung tatsächlich fehlschlägt (z. B.
OpenWebUI kurz nicht erreichbar, abgelaufener OpenWebUI-Key), zeigt der
Launcher stattdessen genau die noch offenen Schritte als Fallback. Die
`Key:`-Zeile zeigt dabei **nur einen maskierten Fingerprint** des
Master-Keys (Anfang + Ende, z. B. `sk-litellm…wxyz`) — keinen Klartext:

1. **Neue Connection in OpenWebUI eintragen.** Zurück in den Browser:
   **Profil-Icon → Einstellungen → Verbindungen → „+ Verbindung
   hinzufügen"**
   - **URL:** die Adresse, die der Launcher **direkt im Terminal** zu
     dieser Fallback-Liste ausgegeben hat, unverändert übernehmen —
     **nicht** pauschal `http://localhost:4000/v1` eintragen. Läuft dein
     OpenWebUI-Container gebridgt (Produkt-Default), ist das der
     Container-Name im gemeinsamen Docker-Netz, z. B.
     `http://litellm-zeitriss:4000/v1` (`litellm-<projektslug>`); nur
     im selteneren Host-Netzwerk-Fall zeigt der Launcher tatsächlich
     `http://localhost:4000/v1` an.
   - **API-Key:** den vollständigen Master-Key holst du dir aus
     `scripts/litellm/.env` (chmod 600, nur für dich lesbar) — dort
     steht er im Klartext; der maskierte Fingerprint im Terminal dient
     nur zum Wiedererkennen.
   - **Name:** `LiteLLM (ZEITRISS Cache)`
   - **Speichern.**
2. **Preset auf LiteLLM umstellen.** Im linken Menü
   **Arbeitsbereich → Modelle** (englisch *Workspace → Models*)
   → Eintrag **`ZEITRISS v4.2.6 Uncut`** anklicken.
3. **Im Preset-Editor** das **Base-Modell-Dropdown** oben auf
   **`zeitriss-sonnet`** umstellen → **Speichern.**

Der Launcher zeigt dabei nur die WIRKLICH noch fehlenden Schritte an
(z. B. nur Schritt 2+3, wenn die Connection schon stand) — folge einfach
seiner Ausgabe. Ein erneuter Start des Launchers wiederholt die
automatische Verknüpfung; eine bereits funktionierende Connection wird
dabei nicht dupliziert.

> 💡 **Cloud-Setup abgebrochen und Menüpunkt [1] später erneut gestartet?**
> Im Cloud-Referenzweg leitet ein bereits erkannter Bestand
> (Preset + verknüpfte Knowledge Base) dich zunächst auf
> **[4] Nach Updates suchen** um. Lehnst du dort ein evtl. angebotenes
> Update ab (oder bist du ohnehin schon aktuell), erreicht der Launcher
> danach trotzdem automatisch denselben Verkabelungs-Check wie
> hier in 6.5 (verknüpft/prüft OWUI↔LiteLLM erneut, idempotent) — nur ein
> tatsächlich bestätigter Neustart nach einem installierten Update
> unterbricht das (dann einfach den Launcher neu starten, [1] zeigt den
> Verkabelungs-Check danach wieder). Dabei
> wird nichts an Preset oder Knowledge Base gelöscht. Lag der Abbruch
> zwischen KB- und Preset-Anlage (eine KB ohne zugehöriges Preset),
> ergänzt der Launcher nur den fehlenden Teil, statt die KB neu
> aufzubauen — ein kompletter Neuaufbau bleibt deine eigene, explizite
> Wahl über **[7] Reset**. Die Fertigmeldung unterscheidet dabei ehrlich
> zwischen **konfiguriert** (Connection + Preset-Rewire gesetzt),
> **tatsächlich verbunden** (zusätzlich in OpenWebUIs Modell-Liste
> bestätigt sichtbar) und **noch offen** (Schritte fehlen noch) — ein
> bloßes Öffnen des Launchers ist dabei noch kein ausgeführter Anschluss.

> 💡 **Master-Key später nochmal gebraucht?** Der Klartext steht
> ausschließlich in `scripts/litellm/.env` (chmod 600, nur für dich
> lesbar) — im Terminal siehst du bei jedem Lauf nur den maskierten
> Fingerprint.

Fertig. Der Launcher hat deine Keys in einer versteckten Datei
gespeichert (`~/.openwebui_env` unter macOS/Linux,
`%USERPROFILE%\.openwebui_env` unter Windows) - **du musst sie nicht
anfassen**. Bei jedem weiteren Launcher-Start werden sie automatisch
geladen, du musst sie nie wieder eintippen.

---

### Schritt 7 - Weiter geht's: Terminal spielen oder Regelwerk im Chat ausprobieren

Die Einrichtung ist jetzt fertig. Der normale Produktstart ist das
Terminalspiel: `python3 scripts/mmo_sim.py` bzw. Launcher-Menüpunkt
**[M] ZEITRISS spielen (Terminal)** — siehe [Spielerstart](spielerstart.md).
OpenWebUI mit dem gewählten Cloud- oder Localanschluss stellt die
KI-Spielleitung für das Terminal bereit.

Zusätzlich, nachgeordnet, lässt sich das Regelwerk direkt im Browser-Chat
ausprobieren: Im Launcher-Menü **[3] Regelwerk im Chat ausprobieren**
wählen. Der Browser öffnet sich auf <http://localhost:8080>. Dort:

1. Neuen Chat öffnen.
2. Oben im Dropdown Preset **ZEITRISS v4.2.6 Uncut** auswählen.
3. Tippen: `Spiel starten (solo klassisch)`

Die KI-Spielleitung begrüßt dich mit einer Szene, ein HUD-Block
`EP 1 · MS 1 · SC ...` taucht auf. Ab hier erklärt dir die SL alles
weitere in-world.

**Varianten:**

- `Spiel starten (gruppe klassisch)` - Gruppen-Chargen, alle nacheinander.
- `Spiel starten (npc-team [0-4] klassisch)` - Solo plus 0-4 NSC-Begleiter.
- Natürliche Sprache funktioniert auch ("Ich will neu starten als
  Gruppe" startet die Gruppen-Chargen).

*Hinweis:* Bis v4.2.5 gab es eine Fast-Lane (`solo schnell` /
`gruppe schnell`), die direkt ins Briefing sprang. Die Variante wurde
entfernt; alte Trigger werden still auf den klassischen Pfad gemappt.

> i️ **Funktioniert's?** Erwartete erste Antwort: Willkommensszene mit
> HUD-Block (`EP 1 · MS 1 · SC ...`) **oder** Fragen zur
> Charaktererschaffung ("Name?", "Vibe?" etc.). Beides ist in Ordnung
> - die SL startet je nach Preset-Variante direkt mit einer Szene oder
> mit der Charaktererstellung. Wenn stattdessen eine leere Antwort oder
> ein Fehler kommt: im Launcher **[6] Bei mir läuft was nicht** starten
> — das prüft alles durch und sagt auf Deutsch, was klemmt. Weitere Hilfe:
> [Troubleshooting](#troubleshooting).

---

## Browser-Einstieg ohne Installation

Das ist der optionale, nachgeordnete Weg, das Regelwerk direkt in einer
Chat-Plattform auszuprobieren — ohne lokale Installation. Der normale
Produktstart ist das Terminalspiel auf Linux Mint, siehe
[Spielerstart](spielerstart.md).

**Download → entpacken → dauerhafte Projektquellen → Anweisung → Start.** Lade
bis zur Freigabe eines fertigen Upload-ZIP das Repository über **Code → Download
ZIP** für einen bewusst gewählten Commit oder Tag herunter. Notiere Commit/Tag
und bewahre ihn mit dem Paket auf. Das Quell-ZIP ist kein bereinigtes
Upload-Paket; daraus wählst du nur die folgenden 19 `slot:true`-Dateien, deren
einzige maschinenlesbare Quelle `master-index.json` bleibt:

1. `core/spieler-handbuch.md`
2. `core/zeitriss-core.md`
3. `core/wuerfelmechanik.md`
4. `core/sl-referenz.md`
5. `characters/charaktererschaffung-grundlagen.md`
6. `characters/ausruestung-cyberware.md`
7. `systems/kp-kraefte-psi.md`
8. `characters/zustaende.md`
9. `characters/hud-system.md`
10. `gameplay/kampagnenstruktur.md`
11. `gameplay/kampagnenuebersicht.md`
12. `gameplay/kreative-generatoren-missionen.md`
13. `gameplay/kreative-generatoren-begegnungen.md`
14. `gameplay/fahrzeuge-konflikte.md`
15. `gameplay/massenkonflikte.md`
16. `systems/currency/cu-waehrungssystem.md`
17. `systems/gameflow/speicher-fortsetzung.md`
18. `systems/gameflow/cinematic-start.md`
19. `systems/toolkit-gpt-spielleiter.md`

Ein von `scripts/setup.py --export` erzeugtes Paket legt sie unter
`knowledge/...` ab. `--flat` nennt sie wirklich `01-spieler-handbuch.md` bis
`19-toolkit-gpt-spielleiter.md` in genau obiger Reihenfolge. Hinzu kommen
`system/SYSTEM_PROMPT_ONLY.md`, `system/PROJECT_BOOTSTRAP_INSTRUCTIONS.md`,
`system/CREATOR_BOOTSTRAP_INSTRUCTIONS.md` und `SETUP-ANLEITUNG.md`.

| Verwendung | Vollständiger Masterprompt | Kurzer Spiel-Bootstrap |
| --- | --- | --- |
| **direkt aus dem Quell-ZIP** | `meta/masterprompt_v6.md` | `meta/project_bootstrap_instructions.md` |
| **erzeugtes Upload-Paket** | `system/SYSTEM_PROMPT_ONLY.md` | `system/PROJECT_BOOTSTRAP_INSTRUCTIONS.md` |

Der Creator-Bootstrap heißt im Quell-ZIP
`meta/creator_bootstrap_instructions.md`, im Paket
`system/CREATOR_BOOTSTRAP_INSTRUCTIONS.md`.

### Zwei getrennte Varianten

- **Direkt:** Kopiere beim Quell-ZIP `meta/masterprompt_v6.md`, beim fertigen
  Paket `system/SYSTEM_PROMPT_ONLY.md` vollständig ins dauerhafte
  Anweisungsfeld. Lade nur die 19 Module als dauerhafte Projektquellen.
- **Kleines Anweisungsfeld:** Kopiere ausschließlich den zur Tabellenzeile
  passenden Bootstrap ins Anweisungsfeld. Lade die 19 Module **plus** den dort
  genannten vollständigen Masterprompt als 20 Projektquellen. Das bleibt ein
  Masterprompt plus 19 Wissensspeicher-Slots, nicht 20 Slots.

Nicht beide Anweisungen stapeln und keine Datei still kürzen. Für einen
**ersten, begrenzten Versuch** reicht auch ein einzelner Chat: vollständigen
Masterprompt als erste Nachricht einfügen und die 19 Wissensdateien direkt
als Dateianhänge in diesen Chat laden. Das garantiert weder dauerhafte
Quellenverfügbarkeit noch, dass die Plattform alle 19 Dateien zuverlässig
aufnimmt/abruft; für einen neuen Chat müssen Masterprompt und Dateien dort
erneut bereitgestellt werden. Dauerhafte Projektquellen (siehe oben) bleiben
die verlässlichere Variante, sobald du öfter oder länger spielen willst.

Nicht als Spielwissen laden: `README.md`, `AGENTS.md`, `master-index.json`,
`docs/`, `internal/`, `runtime.js`, Tests, QA-Artefakte, Archive,
`BUILD-MANIFEST.json` oder `SETUP-ANLEITUNG.md`. Der Creator-Bootstrap ist nur
für ein getrenntes Creator-Projekt und wird nie mit Spielanweisungen gemischt.

### Kurzer Einstiegstest

Im **Einzelchat** bleibst du für Test und Spiel im selben vorbereiteten
Chat weiter — Masterprompt und Dateianhänge gelten dort nur für diesen
einen Chat, ein neuer Chat hätte sie nicht. Bei einem **dauerhaften
Projekt** stehen Anweisung und Quellen dagegen für jeden Chat im Projekt
automatisch wieder bereit.

1. Sichtbare Quellen (Dateianhänge im Einzelchat bzw. Projektquellen)
   einzeln gegen die obige Liste prüfen.
2. Die KI-SL um die Regelstelle `core/wuerfelmechanik.md`, Überschrift
   „Schwierigkeits-Benchmark-Tabelle“, und eine kurze dort überprüfbare Passage
   bitten. Fehlende Quelle melden lassen, nicht ergänzen lassen.
3. Nach Erschaffung oder Load `!bogen` aufrufen und reale Werte mit dem
   aktuellen v7-Save vergleichen. Anzeigen ändert nichts und ist kein Save.
4. Nur bei einem dauerhaften Projekt: einen neuen Chat im selben Projekt
   öffnen und Schritt 2 wiederholen. Im Einzelchat entfällt dieser
   Schritt — dort bleibst du für den weiteren Test im selben Chat.

„Alles geladen“ ist kein Nachweis. Auch eine bestandene Stichprobe beweist
nicht vollständiges Retrieval. Beim Laden genau den aktuellen Save als
Zustandsanker verwenden; keine widersprüchlichen alten Saves desselben
Charakters mitsenden. Projektgedächtnis ersetzt keinen portablen v7-Save.

Zum Spielen geht es im selben vorbereiteten Chat weiter (Einzelchat) bzw.
in einem Chat im Projekt (dauerhaftes Projekt): entweder
`Spiel starten (solo klassisch)` oder einen extern aufbewahrten persönlichen
Save direkt einfügen und `Spiel laden`/`!laden` schreiben. `!save` und
`!speichern` erzeugen im HQ die persönlichen JSON-Saves im Chat; eine
automatische Dateiablage wird nicht versprochen. Saves bleiben außerhalb des
dauerhaften Regelwissens.

**ChatGPT-Projekte (Einrichtungsbeispiel, Stand 11.09.2026):** Zum Spielen
genügt **ZEITRISS – Spiel**. Nur bei Creator-Nutzung kommt das separate Projekt
**ZEITRISS – Creator** hinzu; keines wird pro Mission angelegt. Beide erhalten
dann denselben konsistenten Regelstand. Beim Bootstrap-Weg
liegen 19 Module plus vollständiger Masterprompt in den Projektquellen; ins
Anweisungsfeld kommt je Projekt ausschließlich der passende Bootstrap. Der
direkte Masterprompt-Spielweg oben bleibt eine getrennte Alternative. Im
Creator-Projekt ist der Masterprompt Referenz, keine zweite Spielanweisung.

Die offizielle [Projekt-Hilfe](https://help.openai.com/en/articles/10169521-projects-in-chatgpt)
nennt planabhängig 5 Dateien (Free), 25 (Go/Plus) oder 40
(Edu/Pro/Business/Enterprise) pro Projekt und höchstens zehn gleichzeitige
Uploads. Vor Einrichtung erneut prüfen. Project-only Memory grenzt Kontext
nach außen ab, isoliert aber nicht Chats innerhalb desselben Projekts. Es
garantiert weder korrekte ZEITRISS-Zustandsführung noch Regeltreue und ersetzt
keinen Save; aktuell importierte Saves bleiben maßgeblich. Spiel-Saves gehören direkt in den
Spielchat, nicht ins dauerhafte Regelwissen. Creator bekommt nur ausgewählte
Saves, Transkripte und Referenzen als Arbeitsmaterial; sie werden nicht zu
Regeln.

Wer ein Projekt freigibt, macht dessen Chats, Dateien und Anweisungen den
Projektmitgliedern zugänglich; ein geteiltes Projekt ist trotzdem kein
synchroner gemeinsamer Spielchat. Projekte werden vom Nutzer eingerichtet und
sind nicht die Konfigurationsoberfläche eines Custom GPT. Dessen getrennte
[GPT-Hilfe](https://help.openai.com/en/articles/8554397-creating-a-gpt)
beschreibt Instructions, Knowledge und Capabilities. Deshalb keine
Projekt-Schalter oder automatische Einrichtung für Bild/Video voraussetzen.
Bei Regelupdates alte und neue Fassungen nicht parallel als gleichrangige
Quellen behalten.

**Bekannte Einschränkung Lumo (Nutzerbericht, 10.09.2026):** Mit Bootstrap
wie mit direktem Masterprompt wurde nach der ersten Antwort eine Belegung über
128k beziehungsweise unbrauchbar voller Kontext gemeldet; für Flo derzeit
nicht brauchbar spielbar. Vermutet wird eine abweichende Datei-/Retrieval-
Kontextverarbeitung. Ursache, vollständige Reproduktion und Betroffenheit aller
Konfigurationen sind unbekannt. Daher kein empfohlener Einstieg und keine
Reparaturzusage durch den Bootstrap.

### Download- und Freigabestatus

Das öffentliche Repository ist bereits veröffentlicht und sein Quell-ZIP mit
bewusst gewähltem Commit/Tag ist ein funktionierender Browser-Download. Ein
zusätzliches, bereinigtes Upload-Paket ist eine optionale Bequemlichkeit; ein
GitHub-Release ist weder Voraussetzung für Spielbarkeit noch für den Merge.

Maintainer-Ablauf: sauberer finaler Stand → manuellen Workflow/Build erzeugen
→ genau dessen ZIP gegen Manifest, Bytes und Prüfsummen prüfen → Flo entscheidet
optional über dessen Bereitstellung. Der Workflow veröffentlicht nichts automatisch.


## Updates und Wartung

### Der einfache Weg: Launcher-Menüpunkt [4] "Nach Updates suchen"

```bash
python scripts/zeitriss.py
```

Dann **[4] Nach Updates suchen** wählen — egal ob du per ZIP oder per
`git clone` installiert hast. Der Launcher:

1. **Prüft**, ohne irgendetwas zu verändern: zeigt deinen installierten
   Stand, den zuletzt geprüften verfügbaren Stand und entweder "Aktuell",
   "Update verfügbar" oder eine konkrete Fehlermeldung (z. B. keine
   Internetverbindung). Ein nicht erreichbarer Server oder ein nicht
   sicher bestimmbarer Stand (z. B. eine uralte, nie aktualisierte
   ZIP-Installation) wird NIE stillschweigend als "Aktuell" angezeigt.
2. **Installiert nur nach deiner ausdrücklichen Zustimmung** genau die
   geprüfte Zielrevision — per `git fetch` + Fast-forward bei einem
   Git-Checkout, oder per ZIP-Download + Sicherheitsprüfung + Übernahme
   bei einer ZIP-Installation. Lokale Änderungen an Repo-Dateien oder ein
   divergierter Branch stoppen den Vorgang mit einer konkreten Meldung,
   statt etwas zu überschreiben oder zu verwerfen. Deine Saves, Figuren
   (`internal/mmo_sim_data`), dein OpenWebUI-Sync-Status und deine lokale
   `.env`/Statusdatei sind **immer** ausgeschlossen (nie Teil der
   Übernahme). Eine andere, bisher nie über [4] verwaltete Datei, die vom
   neuen Paketinhalt abweicht, wird NICHT stillschweigend überschrieben —
   der Launcher stoppt, zeigt dir genau diese Datei(en) und fragt erst
   nach deiner ausdrücklichen Bestätigung, bevor er sie ersetzt. Zwei
   gleichzeitige Updateversuche auf derselben Installation blockieren sich
   gegenseitig (Sperrdatei), statt sich zu überschreiben.
3. **Synct danach separat** (`setup.py --sync` in einem frischen
   Python-Prozess) — Programmdateien und Backend-Sync sind getrennte
   Ergebnisse. Scheitert der Sync (z. B. weil kein API-Key gesetzt ist),
   bleibt das sichtbar "offen"; ein erneuter Check verdeckt das nicht als
   "Aktuell".
4. **Verlangt einen Neustart** nach einer erfolgreichen Installation —
   lehnst du ihn ab, sperrt der Launcher [M]/[1]/[L]/[2]/[3], bis du
   tatsächlich neu gestartet hast (kein Weiterspielen mit bereits
   importierten alten Programmdateien).

Das ist der empfohlene Weg für ZIP- UND Git-Nutzer: Saves/Figuren/Config/
Keys sind strukturell ausgeschlossen, und jede andere mögliche Kollision
stoppt mit einer konkreten Nachfrage statt eines stillen Überschreibens —
aber nur eine ausdrücklich bestätigte Übernahme ändert tatsächlich etwas.

### Für CLI-Fans: direkt via `setup.py --sync`

Intern ruft der Launcher für den Sync-Schritt das Script `setup.py` auf -
du kannst es auch direkt nutzen, brauchst du aber nicht. Das deckt NUR
den Sync-Teil ab (Preset/KB) — den Download-/Installationsteil von
**[4]** (Git-Fast-forward oder ZIP-Übernahme) gibt es auf der CLI nicht
separat, dafür bleibt der Launcher der direkte Weg. Direkt via CLI:

```bash
git pull
export $(grep -v '^#' ~/.openwebui_env | xargs)   # Keys aus ~/.openwebui_env laden
python scripts/setup.py --sync
```

> 💡 **Warum `export $(... | xargs)` und nicht `source ~/.openwebui_env`?**
> Die `~/.openwebui_env` enthält Zeilen wie `OPENWEBUI_API_KEY=sk-...` ohne
> `export`-Prefix. Bei `source` werden die Variablen zwar in der
> aktuellen Shell gesetzt, **aber nicht an Python als Kind-Prozess
> vererbt**. Der `export $(... | xargs)`-Einzeiler macht sie explizit
> exportierbar. Das Setup-Script gibt diesen Hinweis auch im Fehlerfall.
>
> Alternativ inline als eine Zeile:
>
> ```bash
> OPENWEBUI_URL=http://localhost:8080 OPENWEBUI_API_KEY=sk-... python scripts/setup.py --sync
> ```

### Was `--sync` intern tut

Der `--sync`-Modus vergleicht die lokalen Dateien mit einem Manifest
(`.openwebui-sync.json`, automatisch angelegt) und überträgt **nur,
was sich geändert hat**:

- Masterprompt geändert → Preset wird gepatcht (<1 s).
- Einzelne Wissensmodule geändert → nur die neu hochladen und neu
  indexieren.
- Nichts geändert → "Alles synchron, nichts zu tun."

Das spart bei typischen Regel-Patches **Minuten bis zu einer halben
Stunde** gegenüber dem Full-Rebuild. Eure KB-IDs bleiben stabil, offene
Browser-Chats überleben.

### Dauer-Erwartung

| Fall | Dauer |
| --- | --- |
| `--sync`, nichts geändert | <1 Sekunde |
| `--sync`, nur Masterprompt | 1-2 Sekunden |
| `--sync`, 1-5 KB-Dateien geändert | 20 s bis 8 min |
| Full-Rebuild / Erstinstallation | 5 min bis 25 min |

Die Spannweite kommt von der **Embedding-Engine**: OpenWebUI-Default
(MiniLM) rechnet in Sekunden, Ollama-CPU braucht pro 80-kB-Datei
60-120 Sekunden. Bei sehr langsamer Hardware das Timeout hochsetzen -
siehe [Troubleshooting](#sync-meldet-timeout-bei-der-datei-verknüpfung).

### Wann Full-Rebuild statt `--sync`?

```bash
python scripts/setup.py
```

Richtig in folgenden Fällen:

- **Erstinstallation** - `--sync` verlangt ein existierendes Preset.
- **Nach OpenWebUI-Major-Upgrade** - Knowledge-Schema kann sich ändern.
- **ZIP neu entpackt statt über [4] aktualisiert** - ein manuell frisch
  entpackter ZIP-Ordner hat noch kein Sync-Manifest; der ERSTE Lauf nach
  so einem manuellen Entpacken behandelt automatisch alle Dateien als
  "geneu" (s. oben) und legt das Manifest neu an. Über **[4]** aktualisierte
  ZIP-Installationen haben ihr Manifest dagegen schon.
- **Zerschossener Zustand** - wenn `--sync` mehrfach fehlschlägt und
  der Fehler unklar bleibt.

Der Full-Rebuild schreibt am Ende automatisch das Manifest, sodass ein
anschließender `--sync`-Lauf sofort "synchron" meldet.

### Manuelle Tweaks in `params` werden zurückgesetzt

`--sync` patcht je betroffener Variante den kompletten `params`-Block
(System-Prompt/Masterprompt, `temperature`/`max_tokens` aus `setup.json`,
`reasoning_effort`) UND `meta.capabilities` auf den Golden-Zustand aus
`setup.json` — manuell in OpenWebUI geänderte Werte wie Temperature,
Top-P oder Frequency werden dabei verworfen, nicht übernommen. Erhalten
bleibt nur, was `--sync` nicht anfasst: `profile_image_url`,
`description`, `suggestion_prompts` sowie die KB-Verknüpfung
(`meta.knowledge`, die ohnehin an den ausgewählten Varianten gespiegelt wird).

### Multi-Install

Pro lokalem Repo-Clone wird genau ein Manifest geführt. Wer gegen
mehrere OpenWebUI-Instanzen syncen will (zwei Rechner, zwei Server),
braucht getrennte Clones.

**Blaupausen-Forks / parallele Installationen auf demselben Host:**
`scripts/litellm/docker-compose.litellm.yml` templated `container_name`,
`ports`, `--port`-Arg und Healthcheck-URL über Compose-Interpolation
(`${LITELLM_CONTAINER_NAME:-litellm-zeitriss}` /
`${LITELLM_PORT:-4000}`). `setup.py --install-litellm` schreibt beide
Werte automatisch aus `setup.json` (`project`, `litellm.port`) in die
generierte `scripts/litellm/.env`, die per `--env-file` an
`docker compose` übergeben wird. Wer dieses Repo forkt (README bewirbt
das explizit als "Blaupause für eigene Projekte") und in `setup.json`
ein eigenes `project` oder einen abweichenden `litellm.port` setzt,
bekommt automatisch einen eindeutigen Container-Namen und Port — **kein
manuelles Editieren von `docker-compose.litellm.yml` mehr nötig.** Ohne
gesetzte Env-Vars (z. B. `docker compose ... config` direkt) bleiben die
Defaults `litellm-zeitriss` / `4000` erhalten.

---

## Weiterführendes: Gruppenspiel, Ollama, portabler Export

Dieser Abschnitt sammelt ergänzende Szenarien: Gruppenspiel am selben
Rechner, Ollama als Alternativ-Modell oder als lokalen Embedder, und
den portablen Export in andere Chat-Plattformen.

### Gruppenspiel im Chat (optionaler Versuch, am selben Rechner)

> **Hinweis:** Der normale gemeinsame Spielweg am selben Rechner ist das
> Terminal - siehe [Spielerstart](spielerstart.md) und den Tisch-Abschnitt
> "Lokal mit Betreiber und Gästen am Tisch" in [Koop & Online zusammen
> spielen](koop-online-spielen.md#lokal-mit-betreiber-und-gästen-am-tisch).
> Dieser Abschnitt hier beschreibt stattdessen einen optionalen
> Chatversuch zum Ausprobieren.

Für diesen optionalen Chatversuch gilt: alle sitzen zusammen um einen
Laptop, ein Spieler moderiert, gespielt wird im Wechsel - wie am
Pen-&-Paper-Tisch, nur mit KI-SL statt Human-SL.

> Remote-Play über Netzwerk (Tailscale, VPN, Multi-User-OpenWebUI) ist
> technisch denkbar, aber ungeprüft und kein zugesagter Produktweg. Für
> gemeinsames Spielen über getrennte Geräte eignet sich heute dieser
> optionale Chatversuch.

**Setup für die Gruppe**: Nur eine Person hostet (folgt dem Happy Path).
Die anderen installieren **nichts** - sie sitzen einfach mit am Rechner.

**Gruppenstart**:

```
Spiel starten (gruppe klassisch)
```

Die SL führt durch Gruppen-Chargen: Jeder Spieler gibt Vibe, Attribute
und Loadout nacheinander durch. Danach HQ, Save, Mission.

**Mitgebrachte Saves laden** (aus Solo- oder früheren Gruppen-Abenden):

```
Spiel laden
```

Danach alle Saves hintereinander in den Chat pasten - ein Save sieht
so aus:

````
```json
{
  "v": 7,
  "save_id": "SAVE-2026-04-20T21:14:00Z-HQ-NOVA",
  "characters": [
    { "id": "CHR-KIRA", "name": "Kira Vasiliev", "lvl": 4, ... }
  ],
  "campaign": { "episode": 2, "mission": 6, ... },
  ...
}
```
````

Der **erste** Save setzt den Kampagnen-Anker (Welt, Episode, Mission),
alle weiteren bringen ihre Charaktere mit. Die SL mergt automatisch.

**Wer tippt, wer würfelt?**

- **Ein Tipper pro Szene** - einer sitzt an der Tastatur, die anderen
  sagen vor, Tipper rotiert nach jeder Mission.
- **Ansage in eckigen Klammern** (empfohlen, nicht Pflicht):
  "[Kira] Ich ziele auf den Wachposten" ist eindeutiger als anonymes
  "Ich schieße". Natürliche Sprache ("Kira zielt...") funktioniert
  genauso - die eckigen Klammern sind nur eine Abkürzung.
- **Würfel macht die SL** - das ist Teil des Spiels. Die Gruppe
  entscheidet die Aktion, die SL berichtet das Ergebnis mit Formel.

**Pausen**: Der Chat läuft nicht weiter, solange niemand tippt. Klo-Pause
ist problemlos.

**Ende des Abends**: `!save` oder `!speichern` im HQ gibt für jede
Spielerfigur einen getrennten vollständigen JSON-Block zurück. Jede Person
bewahrt ihren Save extern auf; Save-JSONs gehören nicht ins Projektwissen.
Beim nächsten Abend direkt einfügen oder zuvor `!laden`/`Spiel laden` senden.
Der erste Save wählt erneut die Kampagne, Gastkampagnen bleiben pausiert.

**Neue Solo- oder Teilgruppe**: Nach dem HQ-Save in einem neuen Chat nur die
gewünschten persönlichen Saves einfügen. Der erste davon setzt die Kampagne;
ein normaler 3/2-Wechsel ist nicht automatisch ein kanonischer Parallel-Split.

> 💡 **Save nach abgeschlossenen Abschnitten**: HQ-only; kein Mid-Mission-
>Deepsave. Save = Figur plus persönliche Kampagne.

### Lokaler Modellserver {#lokaler-modellserver}

Alternative zum Cloud-Pfad (OpenRouter + LiteLLM-Cache): bereits der
**erste** Lauf von **[1] ZEITRISS einrichten** fragt (nach der
OpenWebUI-Konto-/API-Freigabe im Browser) verdeckt im Terminal die
Modell-Anbindung **cloud** oder **local** ab, bevor ein OpenRouter-Key
verlangt wird — keine vorherige gespeicherte Wahl nötig. Menü **[5]
API-Keys ändern** bietet dieselbe Wahl später erneut an (Rekey, gleiche
Validierung/Persistenz). Bei `local` fragt der Launcher Server-Basis-URL
(inkl. `/v1`), die exakte served-model-ID und einen eigenen lokalen Token
ab — **kein** OpenRouter-Key, **kein** LiteLLM-Masterkey nötig. Der
OpenWebUI-Zugang (URL + OpenWebUI-API-Key) bleibt davon getrennt weiterhin
erforderlich.

Derselbe gewählte Server + dieselbe served-model-ID bedienen standardmäßig
GM (über das bestehende ZEITRISS-Preset mit Masterprompt/Knowledge-Base)
und Personas nacheinander im normalen Spielablauf — keine parallele
Mehrfachanfrage. Bewusst gesetzte gültige Modellalternativen behalten
ihren bestehenden Vorrang.
Zwei Netzkontexte können unterschiedlich sein: OpenWebUI (OWUI-Backend)
erreicht den Modellserver ggf. über eine andere Adresse als dein Terminal
(`local_model_profile`-Feld `ZEITRISS_LOCAL_OWUI_BASE_URL`, optional).

**Reuse:** einmal gespeicherte Werte werden bei jedem weiteren Start
automatisch wiederverwendet — Enter in [5] behält den Token. **Rückwechsel**
auf `cloud` ist jederzeit über denselben Menüpunkt möglich; die lokalen
Felder bleiben in `~/.openwebui_env` erhalten (Rückwechsel auf `local`
später ohne Neueingabe). Start-Grenzwerte: 4096 Output-Tokens für GM,
400 für Personas (`ZEITRISS_LOCAL_GM_MAX_TOKENS`/`_PERSONA_MAX_TOKENS`) —
bewusst konservative Startwerte, keine Zusage über Antwortqualität.

**Antwortvertrag fuer `content` (GM + Personas, Nachzug 2026-12-17
praezisiert):** gilt derselbe geteilte Vertrag fuer BEIDE Pfade
(`persona_api.py` UND den echten Produktions-GM-Pfad `owui_client.py`).
Verwendbarer Endinhalt ist AUSSCHLIESSLICH ein `str` MIT mindestens einem
Nicht-Whitespace-Zeichen UND `finish_reason != "length"`:

- Ist `content` ein solcher gueltiger String, wird er byteidentisch
  unveraendert verwendet — unabhaengig davon, ob zusaetzlich
  `reasoning_content`/`reasoning` gefuellt sind (kein Trimmen/Umschreiben).
- Ist `content` ein nichtleerer String, ABER die Antwort wurde
  abgeschnitten (`finish_reason="length"`), wird ebenfalls ein lauter
  Truncation-Fehler ausgeloest — der Teiltext wird NICHT uebernommen
  (kein stiller Teilerfolg; vor diesem Nachzug gewann vorhandener Inhalt
  noch unabhaengig vom Abbruchsignal).
- Ist `content` leer, nur Whitespace oder fehlt ganz (auch wenn
  `reasoning_content`/`reasoning` gefuellt sind), wird ein lauter
  `ProviderUnavailableError` ausgeloest (Truncation-Variante nur bei
  `finish_reason="length"`). Ein gefuelltes Reasoning-Feld wird NICHT
  still als Antwort uebernommen — rohes Reasoning ist keine fertige
  Erzaehler-/Spielerantwort.
- Ist `content` wahrheitswertig, aber KEIN `str` (z. B. `dict`/`list` bei
  einem formfalschen Provider), wird derselbe "unerwartete Response-
  Struktur"-Fehler ausgeloest, den beide Pfade bereits fuer andere
  Formfehler besitzen — kein stiller Erfolg mit einem dict/list-Inhalt.

Die Produkt-Env-Oberfläche bleibt dabei unverändert (siehe die Felder
oben: `ZEITRISS_MODEL_PROVIDER`, `ZEITRISS_LOCAL_BASE_URL`,
`ZEITRISS_LOCAL_MODEL`, `ZEITRISS_LOCAL_API_KEY`,
`ZEITRISS_LOCAL_OWUI_BASE_URL`, `ZEITRISS_LOCAL_GM_MAX_TOKENS`,
`ZEITRISS_LOCAL_PERSONA_MAX_TOKENS`).

**Offene Grenze:** Ob ein konkretes Nemotron-Deployment die finale
Antwort tatsaechlich (auch) in `reasoning_content` legt, statt in
`content`, ist ohne Live-Zugang unbelegt (das Gateway war zum Zeitpunkt
dieser Korrektur gesperrt). Ein spaeterer, verifizierter Opt-in ("nutze
Reasoning als Antwort, wenn konkret belegt") waere separat beauftragte
Folgearbeit — aktuell gilt der obige fail-closed-Vertrag ausnahmslos.

### Optionales Player-Ziel fuer den internen Spielervertreter

Zusaetzlich zum Hauptlokalziel oben (bedient GM + alle Personas seriell)
kann der **interne Spielervertreter** (der KI-Leader-Sitz, falls als
Persona statt als Mensch gefuehrt) optional ein EIGENES zweites lokales
Ziel nutzen — z. B. ein anderes Modell/einen anderen Server als GM/NPC-
Personas. Vier zusaetzliche, rein manuell in `~/.openwebui_env` zu
setzende Felder (noch keine Launcher-Menuefuehrung):

```
ZEITRISS_LOCAL_PLAYER_BASE_URL=http://<host>:<port>/v1
ZEITRISS_LOCAL_PLAYER_MODEL=<served-model-id>
ZEITRISS_LOCAL_PLAYER_API_KEY=<eigener-lokaler-token>
ZEITRISS_LOCAL_PLAYER_MAX_TOKENS=400   # optional, Default 400
```

**UNGESETZT** (keines der drei Pflichtfelder vorhanden): Verhalten
unveraendert — der Spielervertreter nutzt wie bisher das Hauptlokalziel.
**GESETZT** (alle drei Pflichtfelder vorhanden): NUR der Spielervertreter-
Sitz wechselt auf dieses Ziel; GM und alle NPC-Personas bleiben
unveraendert am Hauptlokalziel. Die drei Pflichtfelder muessen gemeinsam
gesetzt sein oder gemeinsam fehlen — ein nur teilweise gesetztes Trio haelt
sichtbar (kein Raten, welches Feld gemeint war). Dieselbe Validierung
(URL-/Secret-/Steuerzeichenpruefung) wie beim Hauptziel gilt unveraendert.

### Lokal-GPU-Variante (Ollama, ungetestet)

> ⚠️ **Nicht kalibriert, DIY-Terrain.** Wir testen und optimieren
> ausschließlich auf OpenWebUI + Sonnet 4.6 + LiteLLM. Die Lokal-GPU-
> Variante ist technisch unterstützt, aber nicht Teil unserer Regel-QA.
> Regel-Abweichungen auf dieser Variante lassen sich von außen kaum
> zuordnen (Modell, GPU-Auslastung oder Prompt?), deshalb können wir da
> nicht gezielt gegensteuern.

Die folgenden Schritte beschreiben eine **manuelle OpenWebUI-Variante**.
Sie sind vom verwalteten Terminalprofilwechsel über **[5] API-Keys ändern**
zu unterscheiden. Für diesen Wechsel zwischen `cloud` und `local` gilt
[Lokaler Modellserver](#lokaler-modellserver).

**Hardware-Anforderung:** aktuell ungeprüft. Eine konkrete Modell-,
Kontext-, Hardware- und Qualitätsprüfung — zum Beispiel für lokale Modelle
bei 24 GB RAM — ist eine spätere, noch nicht beauftragte Idee. Bis dahin
bleibt der Cloud-Pfad (Sonnet 4.6 via LiteLLM) die dokumentierte
Modellreferenz. Den verwalteten Terminalanschluss wechselst du über **[5]**.

#### Ollama als Sprachmodell

**Rolle**: Ollama ersetzt das Cloud-Modell als ungeprüfte Alternative.
Eine vollständig offline laufende Runde, bei der keine Daten den Rechner
verlassen, ist für diesen Stack nicht geprüft und nicht zugesagt.

**Einrichtung**: Ollama wie gewohnt laufen lassen, ein aus eurer Sicht
ausreichend fähiges Modell laden. Eine konkrete Mindestklasse oder ein
VRAM-Bedarf ist, wie oben, ungeprüft und nicht festgelegt. In OpenWebUI unter
**Einstellungen → Verbindungen** die Ollama-Verbindung eintragen (meist
`http://host.docker.internal:11434`). Im ZEITRISS-Preset das Base-Modell-
Dropdown auf dein Ollama-Modell umstellen. Das ändert das manuell
bearbeitete OpenWebUI-Preset. Daraus folgt keine Zusage, dass zugleich
der verwaltete Terminalanschluss für GM und Personas umgestellt ist.

**LiteLLM gehört zur Cloudroute.** Ein vorhandener Cloudstack kann für
seinen Cloudzweig eingerichtet bleiben; der verwaltete Localpfad setzt
LiteLLM und einen Cloudkey nicht voraus. Für den Terminalwechsel zurück
zu `cloud` verwende **[5] API-Keys ändern**.

#### Ollama als Embedding-Engine

**Rolle**: Ollama ersetzt hier **MiniLM** (den Default-Embedder). Nur
beim **Aufbau der Knowledge Base** und bei `--sync` aktiv - nicht beim
Spielen selbst.

**Wann sinnvoll?** Wenn ihr sowieso schon Ollama fahrt und einen
eingebetteten Embedder nutzen wollt. Für Normalspieler ist MiniLM-Default
für 19 Dateien **völlig ausreichend**. Ollama-Embedding lohnt sich nicht
als Selbstzweck.

**Aktivierung**:

```bash
python scripts/setup.py --embedding ollama
```

Voraussetzung: Ollama läuft, `nomic-embed-text` (oder anderes
Embedding-Modell) ist verfügbar, OpenWebUI kann Ollama erreichen.

> 💡 **Die zwei Ollama-Rollen nicht verwechseln**: Sprachmodell-Ollama
> (oben) ist das Hirn, das die SL antreibt. Embedding-Ollama (hier)
> ist der Indexer, der die KB durchsuchbar macht. Beide können parallel
> laufen oder keins - OpenWebUI braucht nur den Default-MiniLM.

### Portabler Export (ohne Gewähr)

Du willst ZEITRISS auf einer anderen Chat-Plattform nutzen? Der
Launcher erzeugt dir ein **Wissenspaket** (Masterprompt + 19
Wissensmodule + Spiel- und Creator-Bootstrap), das du in jede Plattform
hochladen kannst, die projektweite Anweisungen, Quellen/Knowledge und
Retrieval unterstützt.

Der portable Export ist für Plattformen gedacht, auf denen du ein eigenes
Projekt, einen eigenen Assistant, eine Custom AI oder ein Preset mit
projektweiten Quellen anlegen kannst. Wichtig ist nicht der Markenname der
Plattform, sondern die Runtime-Fähigkeit: Anweisungen, Quellen, Retrieval,
Kontext und Regeltreue.

> ⚠️ **Wir testen nur gegen OpenWebUI.** Auf anderen Plattformen kann
> ZEITRISS funktionieren, aber Regel-Glitches sind möglich — z. B.
> erzwingt das Regelwerk das HUD-Format, was bei schwächerer Retrieval-
> Qualität auseinanderfällt. Do-it-yourself-Terrain.

#### Der einfache Weg: Launcher-Menüpunkt [2]

```bash
python scripts/zeitriss.py
```

Im Menü **[2] Masterprompt und Wissensdateien exportieren**
wählen. Der Launcher fragt dich:

1. **Format** — [1] strukturiert (Ordner mit Unterordnern), [2] flach
   (nummerierte Dateien in einem Ordner, für Plattformen ohne
   Ordner-Support), [3] beides.
2. **Ausgabe-Ordner** — default `./.exports/`, Enter = übernehmen.
3. **Im Dateimanager öffnen?** — macht er gern.

Im Terminal siehst du am Ende konkrete Import-Hinweise (Masterprompt
kommt als Systemprompt, Wissensmodule als „Wissen"/„Knowledge"). Das
erzeugte Paket enthält zusätzlich eine `SETUP-ANLEITUNG.md` mit
Plattform-spezifischen Tipps.

#### Was die Zielplattform können muss

- **Projektweite Anweisungen oder System-Prompt.** Ideal: Der vollständige
  Masterprompt passt hinein. Fallback: kurze Bootstrap-Anweisung hinein,
  Masterprompt als projektweite Quelle.
- **Projektweite Wissens-/Quell-Dateien — für dauerhaftes Spielen.** Die 19
  Wissensmodule sollten projektweit verfügbar sein, damit sie über mehrere
  Abschnitte und neue Chats hinweg erhalten bleiben. Für einen ersten,
  begrenzten Versuch reicht auch ein Dateianhang in einem einzelnen Chat
  (siehe [oben](#zwei-getrennte-varianten)) — ohne Garantie, dass die
  Plattform sie dort zuverlässig aufnimmt oder abruft, und ohne, dass sie
  einen neuen Chat überlebt.
- **Retrieval über diese Dateien.** Ohne Retrieval erfindet das Modell Regeln,
  statt sie aus den Modulen zu ziehen.
- **Genug Datei-Slots.** Mindestens 19 Dateien; beim Bootstrap-Fallback
  20 Dateien, weil der Masterprompt zusätzlich als Quelle liegt.
- **Starkes Modell mit genug Kontext.** Schwächere Modelle können spielen,
  aber HUD, Save, Paradoxon-Logik, Kampfregeln und Missionstaktung werden
  schneller instabil.

Für dauerhaftes Spielen sind Plattformen ohne projektweites Wissen/Quellen
oder ohne Retrieval nicht geeignet; für einen einmaligen ersten Versuch
kann der Einzelchat-Anhang oben trotzdem funktionieren.

#### Masterprompt: wohin damit?

1. **Langes Anweisungsfeld vorhanden:** `SYSTEM_PROMPT_ONLY.md` komplett als
   Projekt-Anweisung/System-Prompt einfügen. Nur die 19 Wissensmodule ins
   Projektwissen.
2. **Anweisungsfeld zu klein:** `PROJECT_BOOTSTRAP_INSTRUCTIONS.md` bzw.
   `meta/project_bootstrap_instructions.md` als Projekt-Anweisung einfügen.
   Die 19 Wissensmodule plus `SYSTEM_PROMPT_ONLY.md` als projektweite Quellen
   hochladen.
3. **Kein dauerhaftes Anweisungsfeld:** Masterprompt als erste Nachricht in
   jeden neuen Abschnitts-Chat einfügen. Den Masterprompt dann nicht
   zusätzlich ins Wissen hochladen.

#### Creator Studio als separates Projekt

Das Exportpaket enthält `system/CREATOR_BOOTSTRAP_INSTRUCTIONS.md` (Quelle:
`meta/creator_bootstrap_instructions.md`). Für das Creator
Studio immer ein separates Projekt anlegen: ausschließlich diesen
Creator-Bootstrap ins Instructions-Feld einfügen und den Masterprompt aus
`SYSTEM_PROMPT_ONLY.md` zusammen mit allen 19 Wissensmodulen ins
Projektwissen laden. Ausgewählte Saves, Transkripte und Referenzen sind
Arbeitsmaterial, keine Regeln. Vorhandene Medienfähigkeiten dort nach Bedarf
nutzen; keine unbestätigten Projektschalter voraussetzen.

**Spiel- und Creator-Bootstrap niemals kombinieren; das Creator Studio ist ein separates Projekt.**

Bei Plattformen mit getrennten Bereichen für „Chat-Dateien“ und
„Projektquellen“ immer die Projektquellen nutzen. Chat-Dateien gelten häufig
nur für den aktuellen Chat und brechen beim Abschnittswechsel den
ZEITRISS-Gameflow.

#### Für CLI-Fans: direkt via `setup.py --export`

```bash
python scripts/setup.py --export           # strukturiert
python scripts/setup.py --export --flat    # flache Nummerierung
python scripts/setup.py --export --output DIR # eigener Ausgabe-Ordner
```

Macht intern genau das, was der Launcher-Menüpunkt [2] macht.

### Manuelles Setup ohne Script

Wenn ihr das Script nicht nutzen wollt:

**0. OpenWebUI starten** (falls noch nicht läuft):

```bash
docker run -d --name open-webui -p 127.0.0.1:8080:8080 -v open-webui:/app/backend/data -e ENABLE_API_KEYS=true --restart always ghcr.io/open-webui/open-webui:main
```

Danach Admin-Account + API-Key anlegen — im Browser (Einstellungen → Konto → API-Keys) oder headless per REST: `POST /api/v1/auths/signup` (erster Account = Admin), dann `POST /api/v1/auths/api_key`.

**1. Knowledge Base** in OpenWebUI anlegen (Name: `ZEITRISS 4.2.6 Regelwerk`).
19 Wissensmodule aus dem Repo hochladen (welche das sind, bestimmt
`master-index.json` mit `"slot": true`):

| Kategorie | Dateien |
| --- | --- |
| **core** | `spieler-handbuch.md`, `zeitriss-core.md`, `wuerfelmechanik.md`, `sl-referenz.md` |
| **characters** | `charaktererschaffung-grundlagen.md`, `ausruestung-cyberware.md`, `zustaende.md`, `hud-system.md` |
| **gameplay** | `kampagnenstruktur.md`, `kampagnenuebersicht.md`, `kreative-generatoren-missionen.md`, `kreative-generatoren-begegnungen.md`, `fahrzeuge-konflikte.md`, `massenkonflikte.md` |
| **systems** | `kp-kraefte-psi.md`, `cu-waehrungssystem.md`, `speicher-fortsetzung.md`, `cinematic-start.md`, `toolkit-gpt-spielleiter.md` |

**Nicht hochladen**: `README.md`, `master-index.json`, Archiv-Dateien.

**Optional, nicht im Default-Slotset**: `characters/charaktererschaffung-optionen.md`
(Inspirations-/Fallback-Charaktere, Archetypen-Fundus für One-Shots). Das
Modul ist bewusst nicht im Default-Ladepfad - die SL bevorzugt `generate`
/ `custom generate` / manuelles Bauen. Nur laden, wenn ihr Pregens
bewusst im Spiel haben wollt.

**2. Modell-Preset** anlegen:

- Name: `ZEITRISS v4.2.6 Uncut`
- Base-Modell: `anthropic/claude-sonnet-4.6` (empfohlen)
- System-Prompt: Inhalt von `meta/masterprompt_v6.md` komplett einfügen
  (**nicht** in den Wissensspeicher!)
- Wissensbasis: `ZEITRISS 4.2.6 Regelwerk` verknüpfen
- Capabilities: **Vision und File-Upload an**, Rest (Image-Generation,
  Code-Interpreter, Web-Search, Citations, Usage) **aus** — siehe
  [Golden Setup](#golden-setup-preset-params--capabilities) unten, das ist
  hier keine Sonderregel, sondern derselbe Stand wie im Launcher-Pfad.

**3. Parameter** (identisch zum Golden Setup, siehe unten — **kein**
`Top-P`/`Frequency Penalty` mehr setzen, beide Keys komplett weglassen):

| Parameter | Wert |
| --- | --- |
| Temperature | 0.8 |
| Max Tokens | 64000 |
| Reasoning Effort | `low` (nur bei Anthropic-Sonnet-Varianten) |

**4. Spielen**: Neuer Chat → Preset wählen → `Spiel starten (solo klassisch)`.

> **Spielrhythmus.** ZEITRISS spielt sich in eigenständigen Abschnitten
> (Charaktererschaffung, HQ-Runde, Mission, Chronopolis, Arena), je
> Abschnitt ein eigener Chat mit `!save` am Ende und neuem Chat plus Save-Load
> am Anfang. Hintergrund und Begründung im Spielerhandbuch:
> [Der Gameflow: Chat-Wechsel als Spielrhythmus](../core/spieler-handbuch.md#gameflow-chat-wechsel).

---

## Troubleshooting

### "Preset erstellt, aber `/api/models` zeigt es nicht"

`/api/models` listet Presets erst mit aktiver Modell-Connection (Cloud- oder Localroute). Das Preset selbst prüfst du direkt: `GET /api/v1/models/model?id=<preset-id>`.

### "`/api/v1/knowledge/` zeigt eine andere Dateizahl als der Coverage-Check"

Das ist eine bekannte OpenWebUI-Eigenheit: `knowledge.files` in der API-Antwort
läuft dem tatsächlichen Verknüpfungsstand manchmal hinterher. Maßgeblich ist
der **Coverage-Check** des Scripts (nutzt `list_files()` + `collection_name`
direkt, nicht das ggf. veraltete `knowledge.files`-Feld). Bei echtem Zweifel
einfach erneut synchronisieren:

```bash
python scripts/setup.py --sync
```

### "Die SL antwortet, aber Regeln klingen falsch"

Prüfe zuerst im Browser/Projekt die sichtbaren dauerhaften Quellen einzeln
gegen die 19er-Liste und kontrolliere, ob die richtige Anweisung vollständig
gesetzt ist. Eine erfolgreiche Stichprobe beweist weder die Einbindung aller
Dateien noch die Erreichbarkeit sämtlicher Regeln.

Nur beim optionalen OpenWebUI-Weg danach das Script erneut laufen lassen:

```bash
python scripts/setup.py
```

Wenn der Fehler bleibt, ist wahrscheinlich die Embedding-Engine in
OpenWebUI durcheinander (häufig nach Major-Upgrades):

```bash
python scripts/setup.py --embedding default
```

Das setzt die Engine explizit auf das eingebaute MiniLM-Modell und
baut alles neu auf.

### "Das Script meldet Fehler beim Verknüpfen der Dateien"

Der Verknüpfungs-Endpunkt von OpenWebUI meldet manchmal spurious
HTTP-Fehler. Der **Retrieval-Check** am Ende ist eine nützliche Stichprobe,
aber kein Beweis, dass alle Dateien korrekt eingebunden oder sämtliche Regeln
zuverlässig erreichbar sind. Zusätzlich die Quellenliste im Projekt prüfen.

### "Ich habe einen komplett zerschossenen Zustand"

```bash
python scripts/setup.py --reset-embeddings --embedding default
```

`--reset-embeddings` räumt verwaiste Vektor-Ordner auf, bevor die neue
KB gebaut wird.

### "Setup hängt bei der URL-Abfrage"

Umgebungsvariablen setzen, dann fragt das Script nichts:

```bash
export OPENWEBUI_URL=http://localhost:8080
export OPENWEBUI_API_KEY=sk-...
python scripts/setup.py -y
```

### "`--sync` meldet 'Preset existiert nicht'"

`--sync` ist ein Update-Modus, keine Erstinstallation. Einmal Full-Rebuild
laufen lassen:

```bash
python scripts/setup.py
```

### "`--sync` dauert so lang wie der Full-Rebuild"

Zwei häufige Ursachen:

1. **Kein Manifest vorhanden** (`.openwebui-sync.json` fehlt, z. B.
   nach `git clean` oder frischem ZIP-Entpacken). Lösung: einmal
   Full-Rebuild, danach sind künftige `--sync` wieder schnell.
2. **Viele Dateien zugleich geändert** - dann zieht `--sync` sie alle
   durch, das ist normal. Der Progress-Counter zeigt, wie viele.

### "`--sync` meldet Timeout bei der Datei-Verknüpfung"

OpenWebUI rechnet die Embeddings synchron. Ollama-CPU braucht pro
Datei 1-2 Minuten, Default-Timeout ist 6 Minuten. Auf sehr langsamer
Hardware hochsetzen:

```bash
export OWUI_ADD_FILE_TIMEOUT=900
python scripts/setup.py --sync
```

Wenn das Script bei einer Datei trotzdem aufgibt: Fortschritt bleibt
im Manifest stehen, der nächste `--sync` macht dort weiter.

### "LiteLLM-Cache greift nicht"

Drei häufige Ursachen:

1. **OpenRouter-Privacy-Settings** blockieren Anthropic/Bedrock. Unter
   <https://openrouter.ai/settings/privacy> prüfen.
2. **OpenRouter-Guthaben leer** - dann schlägt jede Anfrage mit 402
   fehl. Unter <https://openrouter.ai/credits> nachladen.
3. **Master-Key falsch** in der OpenWebUI-Connection. Logs prüfen:
   `docker logs litellm-zeitriss`.

### LiteLLM-Container verwalten

```bash
docker logs litellm-zeitriss                               # Logs ansehen
docker stop litellm-zeitriss                               # Pausieren
docker start litellm-zeitriss                              # Weiterlaufen lassen
docker compose -f scripts/litellm/docker-compose.litellm.yml down   # Komplett entfernen
```

Ausführlichere LiteLLM-Doku:
[`scripts/litellm/README.md`](../scripts/litellm/README.md).

---

## Referenz

### Script-Kommandos

| Befehl | Wirkung |
| --- | --- |
| `python scripts/setup.py` | Full-Rebuild, interaktiv |
| `python scripts/setup.py --sync` | Inkrementelles Update (empfohlen nach `git pull`) |
| `python scripts/setup.py --install-litellm` | LiteLLM-Proxy einrichten |
| `python scripts/setup.py --export` | Export-Paket für alternative Plattformen (ohne Gewähr) |
| `python scripts/setup.py --export --flat` | Flat-Export (nummerierte Dateien) |

### Flags

| Flag | Wirkung |
| --- | --- |
| `-y`, `--yes` | Keine Rückfragen. URL = `http://localhost:8080`, Modell = Default |
| `--sync` | Inkrementeller Update-Modus (Manifest-basiert) |
| `--install-litellm` | LiteLLM-Container einrichten (idempotent) |
| `--embedding default` | Embedding auf MiniLM setzen (OpenWebUI-Default) |
| `--embedding ollama` | Embedding auf Ollama + `nomic-embed-text` setzen |
| `--ollama-url URL` | Custom Ollama-Endpoint |
| `--ollama-model NAME` | Anderes Ollama-Embedding-Modell |
| `--reset-embeddings` | Verwaiste Vektor-Collections löschen vor Rebuild |
| `--no-verify` | Retrieval-Check überspringen (nicht empfohlen) |
| `--strict` | Exit-Code 2 bei fehlgeschlagenem Retrieval-Check (CI/CD) |
| `--no-litellm` | LiteLLM-Schritt nach dem Setup überspringen (Headless-Tests, eigener Proxy) |
| `--variant VARIANT` | Nur diese eine Variante (Preset) anlegen/syncen. Default ohne Flag: `default_variant` aus `setup.json` |
| `--all-variants` | Alle in `setup.json` definierten Varianten anlegen/syncen (KB einmal, N Presets) |
| `--list` | Zeigt, welche Varianten-Presets + die geteilte KB aktuell in OpenWebUI liegen (read-only) |
| `--delete VARIANT` | Löscht das Preset dieser Variante in OpenWebUI. KB bleibt (außer `--delete-kb`) |
| `--delete-kb` | ⚠️ **Destruktiv, nur mit `--delete`:** löscht zusätzlich die geteilte Knowledge Base — nur wenn keine andere Variante sie noch braucht. Betrifft die für **alle** Varianten geteilte KB, nicht nur die gelöschte |
| `--add-variant` | Interaktiver Assistent: neue Variante (Preset) aus Modell-Katalog oder freier ID anlegen |

### Mehrere Varianten/Presets verwalten

ZEITRISS kann mehrere Presets (Varianten, z. B. `sonnet`/`deepseek`) parallel
in derselben OpenWebUI-Instanz pflegen — alle Varianten teilen sich eine
Knowledge Base, jede hat ihr eigenes Preset mit eigenem Base-Modell.
`setup.json` definiert die Varianten und welche `default_variant` ohne
`--variant`-Flag gebaut wird.

```bash
python scripts/setup.py --list                    # Ist-Zustand read-only prüfen
python scripts/setup.py --variant deepseek         # nur diese eine Variante bauen/syncen
python scripts/setup.py --all-variants             # alle Varianten in einem Lauf
python scripts/setup.py --add-variant              # interaktiv neue Variante anlegen
python scripts/setup.py --delete deepseek          # Preset dieser Variante löschen, KB bleibt
```

**⚠️ Warnung zu `--delete --delete-kb`:** `--delete-kb` löscht die
**geteilte** Knowledge Base, nicht eine variantenspezifische Kopie. Prüft
vorher mit `--list`, ob noch andere Varianten dieselbe KB nutzen — sonst
verlieren alle Presets gleichzeitig ihre Wissensbasis.

Das ist unabhängig vom [Multi-Install](#multi-install)-Szenario weiter
unten: Varianten sind mehrere Presets **in derselben** OpenWebUI-Instanz,
Multi-Install ist ein **eigener** Repo-Clone gegen eine **andere**
OpenWebUI-Instanz.

### Umgebungsvariablen

| Variable | Wirkung |
| --- | --- |
| `OPENWEBUI_URL` | OpenWebUI-Adresse (Default: `http://localhost:8080`) |
| `OPENWEBUI_API_KEY` | API-Key (sonst interaktiv) |
| `ZEITRISS_MODEL` | Base-Model-ID (sonst interaktiv) |
| `OPENROUTER_API_KEY` | Für `--install-litellm` (sonst interaktiv) |
| `OWUI_ADD_FILE_TIMEOUT` | Timeout pro Datei beim KB-Link (Sekunden, Default: 360) |

### Was das Script im Detail tut

**Full-Rebuild** (`python scripts/setup.py`):

1. Verbindung prüfen (API-Key, Health-Check, Auth).
2. Preflight: KB-/Datei-/Sibling-/Zielbindung vollständig klären (VOR jeder
   Mutation — eine unklare/unvollständige Lage bricht hier ab).
3. Embedding-Engine-Precheck (NACH bestandenem Preflight, nicht davor).
4. Altes Preset aufräumen (falls Upgrade die ID verwaist hat).
5. Alte Knowledge Base entfernen (inkl. verknüpfter Dateien).
6. 19 Wissensdateien hochladen und an neue KB verknüpfen.
7. Preset anlegen/aktualisieren (Masterprompt, Parameter, KB-Bindung).
8. Sync-Manifest schreiben (`.openwebui-sync.json`, per-Install,
   gitignored).
9. Retrieval-Check mit Canary-Query.

**Inkrementeller Sync** (`python scripts/setup.py --sync`):

1. Verbindung prüfen.
2. Preset + KB serverseitig lesen.
3. Manifest laden (fehlt es, alle Dateien als neu behandeln).
4. Masterprompt-Drift prüfen (MD5-Vergleich).
5. KB-Datei-Deltas pro Datei prüfen.
6. Geänderte Dateien: alte entlinken und löschen, neue hochladen
   und verlinken.
7. Manifest-Checkpoint alle drei Dateien (Ctrl-C-sicher).
8. Retrieval-Check.

`--sync` **vertraut** auf sein Manifest. Wenn jemand in OpenWebUI
manuell eine KB-Datei löscht, merkt der Server-Drift-Check das beim
nächsten Lauf - solange OpenWebUI die Dateiliste korrekt ausgibt.
Im Zweifel hilft immer der Full-Rebuild.

### Modelle

**Getestet und empfohlen:** `anthropic/claude-sonnet-4.6` — als einziges
Modell mit vollständiger Regeltreue (korrekte Mechanik, HUD, Px).
Preisrahmen: ~$3/$15 pro 1M Token, mit LiteLLM-Cache auf den Prompt-Anteil
~90 % Ersparnis pro Folge-Turn.

Alle anderen Modelle sind **nicht kalibriert und ohne Gewähr.**
Historischer Vergleich (GLM-Familie, DeepSeek) aus dem Playtest vom
2026-03-17 liegt im Archiv
([AUSWERTUNG](../internal/qa/evidence/playtest-2026-03-17/AUSWERTUNG.md)),
wird aber nicht mehr gepflegt. Budget-Modelle können atmosphärisch
erzählen, erfinden aber eigene Würfelsysteme, wenn man sie lässt.

### Golden Setup (Preset-Params + Capabilities)

`setup.json` transportiert die Preset-Parameter (`temperature`, `max_tokens`)
und — pro Variante — `reasoning_effort`. Die gelieferten Werte sind auf
**Sonnet 4.6 via LiteLLM/OpenWebUI** kalibriert - also auf den Referenz-Stack,
auf dem das Regelwerk getestet wurde. Wer den getesteten Weg fährt, muss
hier **nichts** anpassen. `scripts/setup.py` setzt sie identisch bei
**Install und Update** (`upsert_model` baut denselben Payload für Create UND
Update).

**Golden-Werte (live verifiziert):**

- `temperature`: `0.8`
- `max_tokens`: `64000`
- `reasoning_effort`: `low` — **nur für Anthropic-Varianten** (`sonnet`).
  Bei OpenRouter-Varianten ohne Anthropic-Backend (DeepSeek, Mistral, ...)
  wird der Key komplett weggelassen, nicht auf einen Fallback-Wert gesetzt.
- `top_p` / `frequency_penalty` werden **nicht mehr gesetzt** (früher `0.9`
  / `0.3`) — beide Keys sind aus Payload und `setup.json` entfernt.

**Capabilities-Checkliste** (`meta.capabilities` im Preset-Payload):

| Capability | Soll |
| --- | :---: |
| `vision` | ✅ an |
| `file_upload` | ✅ an |
| `image_generation` | ❌ aus |
| `code_interpreter` | ❌ aus |
| `web_search` | ❌ aus |
| `citations` | ❌ aus |
| `usage` | ❌ aus |
| `builtin_tools` | ❌ aus (unnötige Assistenz) |
| `memory` | ❌ aus (unnötige Assistenz) |
| `terminal` | ❌ aus (unnötige Assistenz) |
| `status_updates` | ❌ aus (reine Anzeige, bewusst explizit gesetzt) |

Vorher stand `capabilities: null` im Payload (OpenWebUI-Default, undefiniert
und instabil zwischen Versionen). Der Golden-Block in `setup.json` (Top-Level
`capabilities`, optional pro Variante überschreibbar) macht das Verhalten
deterministisch und wird bei jedem `python scripts/setup.py`-Lauf gesetzt —
egal ob das Preset dabei neu angelegt (Create) oder bereits existiert
(Update); `upsert_model` baut in beiden Fällen denselben Payload.
**Auch im inkrementellen Modus:** `--sync` patcht am bestehenden
Remote-Preset nicht nur `params.system` (Masterprompt-Text), sondern den
kompletten `params`-Block (inkl. `temperature`/`max_tokens`/
`reasoning_effort` aus `setup.json`) UND `meta.capabilities` auf diesen
Golden-Zustand — eine Capability- oder Param-Korrektur erreicht ein
bereits laufendes Preset also auch über `--sync`, ein normaler
`setup.py`-Lauf (ohne `--sync`) ist dafür nicht zwingend nötig.

### Sicherheit

- **API-Keys getrennt halten**, keine geteilten Admin-Tokens für
  Spielgruppen.
- **Auth vor Netzfreigabe**: OpenWebUI nie ohne Login ins Internet
  hängen.
- **Remote-Provider** verarbeiten Eingaben - keine sensiblen Daten in
  Prompts.
- **Key versehentlich committed?** Sofort rotieren, Datei bereinigen,
  History-Cleanup falls schon gepusht.
- LiteLLM-Container ist **loopback-only** gebunden (`127.0.0.1:4000`),
  von außen nicht erreichbar.

### Repo-Struktur

```text
ZEITRISS-md/
├── README.md                # Landingpage + Quickstart
├── setup.json               # Projekt-Config für setup.py
├── core/                    # Grundregeln und ZEITRISS-Mechaniken
├── characters/              # Charaktererschaffung, Ausrüstung, Zustände
├── gameplay/                # Kampagnenstruktur, Generatoren
├── systems/                 # Gameflow, Währung, KI-SL-Toolkit
├── meta/                    # Masterprompts
├── docs/                    # Setup-Guides, Lizenz
├── scripts/                 # setup.py, Linter, Smoke-Tests
│   └── litellm/             # LiteLLM-Proxy-Setup
├── internal/                # QA-Logs, Dev-only
├── tools/                   # Hilfsprogramme, Dev-only
└── master-index.json        # Modul-Übersicht + Slot-Steuerung
```
