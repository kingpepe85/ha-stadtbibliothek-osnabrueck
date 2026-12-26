# Stadtbibliothek Osnabrück für Home Assistant

Eigene Integration, die die Entleihungen eines Kontos bei der Stadtbibliothek Osnabrück anzeigt und fällige Medien verlängert. Sie spricht direkt mit dem Bibliotheksportal (Axiell Arena), ohne Browser und ohne Zusatzdienst.

## Funktionen

- Liest alle Entleihungen mit Titel, Rückgabedatum, verbleibenden Verlängerungen und Status
- Verlängert alle überfälligen oder innerhalb eines Vorlaufs fälligen Medien (Standard: 3 Tage, heute eingeschlossen)
- Prüft nach dem Verlängern auf einer frisch geladenen Übersicht, ob sich das Rückgabedatum wirklich verschoben hat
- Meldet, welche Medien dabei ihre letzte Verlängerung verbraucht haben und welche nicht verlängert werden konnten
- Bricht ab, ohne etwas abzuschicken, wenn die Seite nicht so aussieht wie erwartet

## Installation

### Über HACS

1. HACS → Menü oben rechts → **Benutzerdefinierte Repositories**
2. Repository `https://github.com/kingpepe85/ha-stadtbibliothek-osnabrueck`, Typ **Integration**
3. „Stadtbibliothek Osnabrück“ installieren und Home Assistant neu starten

Solange das Repository privat ist, kann HACS es eventuell nicht lesen. Dann entweder das Repository öffentlich stellen (es enthält keine Zugangsdaten) oder manuell installieren.

### Manuell

Den Ordner `custom_components/stadtbibliothek_osnabrueck` nach `/config/custom_components/` kopieren (z. B. mit der App „File editor“ oder „Samba share“) und Home Assistant neu starten.

## Einrichtung

**Einstellungen → Geräte & Dienste → Integration hinzufügen → Stadtbibliothek Osnabrück**

- **Ausweisnummer:** 7-stellige Nummer ohne „A60“
- **Passwort:** Passwort des Bibliothekskontos

Die Anmeldung wird beim Speichern geprüft. Den Vorlauf in Tagen stellst du danach unter **Konfigurieren** ein.

## Entitäten

| Entität | Inhalt |
|---|---|
| Nächste Rückgabe | Frühestes Rückgabedatum, Titel im Attribut `titles` |
| Entleihungen | Anzahl, vollständige Liste im Attribut `loans` |
| Fällige Medien | Anzahl überfälliger oder innerhalb des Vorlaufs fälliger Medien |
| Nicht verlängerbar | Medien, die zurückgebracht werden müssen |
| Letzte Verlängerung | Zeitpunkt und Ergebnis des letzten Verlängerungslaufs |
| Aktualisieren (Button) | Liest die Entleihungen sofort neu |
| Fällige verlängern (Button) | Verlängert alle fälligen Medien |

Die Daten werden alle 12 Stunden abgerufen. Die Listen-Attribute werden nicht im Recorder gespeichert.

## Aktion `stadtbibliothek_osnabrueck.renew_due`

Verlängert fällige Medien und gibt das Ergebnis zurück. Optional: `lead_days` (überschreibt den Vorlauf) und `config_entry_id` (nur ein Konto).

```yaml
action: stadtbibliothek_osnabrueck.renew_due
response_variable: result
```

Antwort:

```yaml
checked_at: "2026-12-10"
lead_days: 3
renewed:            # erfolgreich verlängert, mit neuem due_date und old_due_date
  - title: Der Schneemann
    due_date: "2027-01-03"
    old_due_date: "2026-12-12"
    last_renewal_used: true
failed: []          # abgeschickt, aber Datum hat sich nicht verschoben (z. B. Vormerkung)
not_renewable: []   # fällig, aber nicht verlängerbar
nothing_due: false
portal_message: "Folgende (1) Medien wurden verlängert"
```

Nach jedem Lauf feuert außerdem das Event `stadtbibliothek_osnabrueck_renewed` mit denselben Daten.

## Beispiel-Automation

In [`examples/automation.yaml`](examples/automation.yaml): verlängert jeden Morgen, schickt eine Push-Nachricht und legt für Medien, die zurück müssen, einen Todo-Eintrag an. Im Automations-Editor über **In YAML bearbeiten** einfügen und Handy sowie Todo-Liste anpassen.

## So funktioniert es

Das Portal ist eine Liferay-Seite mit Apache-Wicket-Formularen. Die Integration:

1. lädt die Startseite und schickt das Login-Formular ab
2. lädt `/protected/my-account/overview` und liest die Tabelle `arena-renewal-table`
3. klickt bei jedem fälligen Medium den „Verlängern“-Button der Zeile (ein einfacher Link), eins nach dem anderen und jeweils auf der zuletzt geladenen Seite. Fehlen diese Buttons, hakt sie im Formular die fälligen Zeilen an und schickt es mit „Entleihungen verlängern“ ab
4. lädt die Übersicht neu und vergleicht die Rückgabedaten

Formular-URLs enthalten eine Wicket-Seitenversion und einen Token. Sie werden deshalb direkt vor jedem Absenden frisch aus der Seite gelesen. Eine bestehende Sitzung wird weiterverwendet, angemeldet wird nur, wenn sie abgelaufen ist.

Zwischen den Seitenaufrufen macht die Integration Pausen wie ein Mensch: 2 bis 4 Sekunden zwischen Seiten, 5 bis 10 Sekunden vor dem Absenden des Logins und 3 bis 6 Sekunden vor dem Verlängern. Kurze Aussetzer des Portals (429, 5xx) beim Lesen und Login werden bis zu dreimal wiederholt; die Verlängerung selbst wird nie wiederholt.

Lehnt das Portal eine Anmeldung ab, ohne Ausweisnummer oder Passwort als Grund zu nennen, versucht es die Integration nach 30 Minuten erneut. Erst nach drei Ablehnungen in Folge fragt Home Assistant nach dem Passwort.

## Grenzen

- Ändert die Bibliothek das Portal, kann die Integration ausfallen. Sie meldet dann einen Fehler, statt etwas Falsches zu tun.
- Das Portal zeigt Medien seitenweise. Stehen nicht alle Medien auf einer Seite, bricht die Integration ab. Abhilfe: im Portal unten bei „Anzeigen“ **Alle** wählen.
- Direkt nach einer Verlängerung zeigt das Portal „Nicht verlängerbar / Heute verlängert“. Ob dabei die letzte Verlängerung verbraucht wurde, steht deshalb im Ergebnis des Laufs (`last_renewal_used`), nicht im Sensor.

## Fehlersuche

Schlägt eine Verlängerung fehl, schreibt die Integration eine Warnung mit der Meldung des Portals ins Home-Assistant-Log und legt die Portal-Seiten des Laufs im Konfigurationsordner unter `stadtbibliothek_osnabrueck_debug/` ab (Übersicht vorher, Antwort auf das Verlängern, Übersicht nachher). Die Dateien enthalten Ihre Entleihungen und Ihren Namen und werden beim nächsten Fehlschlag ersetzt.

## Sicherheit

Ausweisnummer und Passwort liegen im Speicher der Integration in Home Assistant und damit auch in Backups. Backups deshalb verschlüsselt lassen. Die Integration verwendet eine eigene HTTP-Sitzung mit eigenem Cookie-Speicher.

## Icon

Das Icon liegt in `custom_components/stadtbibliothek_osnabrueck/brand/` (hell, dunkel, jeweils in 256 und 512 px) und wird ab Home Assistant 2026.3 direkt angezeigt. Erzeugt mit `python tools/draw_icon.py <zielordner>` (braucht `cairocffi`).

## Entwicklung

```bash
pip install -r requirements_test.txt
pytest tests/test_api.py                                    # Parser und Ablauf gegen ein nachgebautes Portal
pytest tests/ha -p pytest_homeassistant_custom_component -o asyncio_mode=auto   # Einrichtung, Entitäten, Aktion
```
