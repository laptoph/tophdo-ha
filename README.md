# TOPhDo für Home Assistant

Zeigt Listen aus der Aufgaben-App TOPhDo als To-do-Listen in Home Assistant. Privates Projekt in Entwicklung: Ohne
Zugang zu einem TOPhDo-Server lässt sich die Integration nicht nutzen.

## Was geht

- Jede Liste, in der der technische Nutzer Mitglied ist, wird eine Entität, z. B. `todo.tophdo_einkauf`. Neue Listen
  erscheinen von selbst.
- Anlegen, umbenennen, abhaken, wieder öffnen und löschen, dazu Notiz, Datum und Uhrzeit.
- Wiederkehrende Aufgaben springen beim Abhaken auf den nächsten Termin.
- Abruf alle 60 Sekunden, nach einer Änderung aus Home Assistant sofort.

Abschnitte, Priorität, Labels, Fristen und Unteraufgaben bleiben in TOPhDo erhalten, sind in Home Assistant aber nicht
zu sehen. Erledigtes verschwindet nach 7 Tagen. Umsortieren geht nur in der App.

## Einrichten

1. Ordner `custom_components/tophdo` nach `/config/custom_components/` kopieren und Home Assistant neu starten.
2. *Einstellungen → Geräte & Dienste → Integration hinzufügen → TOPhDo*.
3. Server-Adresse, öffentlichen Schlüssel, E-Mail und Passwort des technischen Nutzers eingeben.

Home Assistant speichert die Zugangsdaten unverschlüsselt. Deshalb einen eigenen Nutzer verwenden, der nur in den
nötigen Listen Mitglied ist. Mindestens Home Assistant 2026.10.

## Cookidoo-Abgleich

Hält die Einkaufsliste aus der Cookidoo-Integration von Home Assistant und die Einkaufsliste in TOPhDo gleich. Einstellen
unter *TOPhDo → Konfigurieren*:

- **Aus** (Standard)
- **Nur prüfen:** schreibt ins Protokoll, was geschehen würde, und ändert nichts.
- **An**

So arbeitet er, einmal pro Minute:

- Neues aus Cookidoo kommt in die Einkaufsliste, mit Menge und dem Rezept als Abschnitt. Steht dort schon ein gleicher
  Eintrag, wird er nur verknüpft.
- Abhaken gilt in beide Richtungen. Selbst eingetragene Artikel hakt der Abgleich nie ab.
- Wieder geöffnete Artikel bleiben offen.
- Fehlt ein Artikel in Cookidoo ganz, wird er erst nach fünf Minuten ohne Unterbrechung abgehakt. Ist eine Seite nicht
  erreichbar, geschieht nichts.

Voraussetzung: Der technische Nutzer ist in genau einer Einkaufsliste Mitglied, und beide Cookidoo-Listen sind in Home
Assistant aktiv. Es darf immer nur ein Abgleich laufen. Die Rezeptnamen stammen aus dem Inneren der Cookidoo-Integration;
ändert die sich, läuft der Abgleich ohne Abschnitte weiter und Home Assistant zeigt einen Hinweis unter *Reparaturen*.

## Entwickeln

```bash
python3.14 -m venv .venv && .venv/bin/pip install pytest-homeassistant-custom-component ruff
.venv/bin/python -m pytest -q && .venv/bin/ruff check .
```

`scripts/live_check.py` prüft die Integration in einem echten Home Assistant gegen einen echten Server. Es legt dafür
eine eigene Liste an und löscht sie wieder. Cookidoo ist dabei nachgebaut.
