# TOphDO für Home Assistant

Zeigt Listen aus der Aufgaben-App TOphDO als To-do-Listen in Home Assistant. Auf Wunsch kommen die Zutaten deiner
Cookidoo-Rezepte von selbst auf die Einkaufsliste in TOphDO. Privates Projekt in Entwicklung: Ohne
Zugang zu einem TOphDO-Server lässt sich die Integration nicht nutzen.

## Wie alles zusammenhängt

TOphDO und Cookidoo kennen sich nicht. Home Assistant steht dazwischen und braucht dafür **zwei Integrationen**:

```text
Cookidoo  <-->  Home Assistant  <-->  TOphDO
           |                     |
           Integration           Integration
           „Cookidoo“            „TOphDO“ (diese hier)
```

| Integration | Woher | Aufgabe |
|---|---|---|
| [Cookidoo](https://www.home-assistant.io/integrations/cookidoo/) | in Home Assistant enthalten | meldet sich mit deinem Cookidoo-Konto an und holt die Einkaufsliste |
| TOphDO | dieses Projekt | verbindet Home Assistant mit deinen Listen in TOphDO und gleicht die Einkaufsliste mit Cookidoo ab |

Wer nur seine TOphDO-Listen in Home Assistant sehen will, braucht Cookidoo nicht.

Mit beiden Integrationen und eingeschaltetem [Abgleich](#cookidoo-abgleich) läuft es so:

| Du machst … | Dann … |
|---|---|
| in Cookidoo ein Rezept auf die Einkaufsliste | stehen die Zutaten in TOphDO, mit Menge und Rezept |
| in TOphDO eine Zutat aus Cookidoo abhaken | ist sie auch in Cookidoo abgehakt |
| in Cookidoo eine Zutat abhaken | ist sie auch in TOphDO abgehakt |
| in TOphDO selbst einen Artikel eintragen | bleibt er nur in TOphDO |

Änderungen brauchen meist ein paar Minuten. Ist Home Assistant aus, funktioniert TOphDO normal weiter; nur der Abgleich
pausiert und holt danach auf.

## Was geht

- Jede Liste, in der der technische Nutzer Mitglied ist, wird eine Entität, z. B. `todo.tophdo_einkauf`. Neue Listen
  erscheinen von selbst.
- Anlegen, umbenennen, abhaken, wieder öffnen und löschen, dazu Notiz, Datum und Uhrzeit.
- Wiederkehrende Aufgaben springen beim Abhaken auf den nächsten Termin.
- Abruf alle 60 Sekunden, nach einer Änderung aus Home Assistant sofort.

Abschnitte, Priorität, Labels, Fristen und Unteraufgaben bleiben in TOphDO erhalten, sind in Home Assistant aber nicht
zu sehen. Erledigtes verschwindet nach 7 Tagen. Umsortieren geht nur in der App.

![Einkaufsliste in Home Assistant](https://raw.githubusercontent.com/laptoph/tophdo-ha/main/images/liste.png)

## Installieren

Am einfachsten über den Marketplace von Home Assistant, dann kommen auch Updates von selbst an:

1. *Marketplace* öffnen und *Über Link hinzufügen* wählen.
2. GitHub-Link `https://github.com/laptoph/tophdo-ha` eintragen, Typ *Integration*.
3. *TOphDO* öffnen, *Installieren* wählen und Home Assistant neu starten.

Ohne Marketplace: den Ordner `custom_components/tophdo` nach `/config/custom_components/` kopieren und neu starten.
Mindestens Home Assistant 2026.10.

## Einrichten

1. *Einstellungen → Geräte & Dienste → Integration hinzufügen → TOphDO*.
2. Server-Adresse, öffentlichen Schlüssel, E-Mail und Passwort des technischen Nutzers eingeben.

Home Assistant speichert die Zugangsdaten unverschlüsselt. Deshalb einen eigenen Nutzer verwenden, der nur in den
nötigen Listen Mitglied ist.

![TOphDO unter Geräte & Dienste](https://raw.githubusercontent.com/laptoph/tophdo-ha/main/images/integration.png)

## Liste hinzufügen

Home Assistant sieht nur Listen, in denen der technische Nutzer Mitglied ist. So kommt eine Liste dazu:

1. In der TOphDO-App die Liste öffnen, *Teilen* wählen und einen Code erzeugen.
2. In Home Assistant unter *Einstellungen → Geräte & Dienste → TOphDO* auf das Zahnrad (*Konfigurieren*) klicken.
3. *Liste per Code beitreten* wählen und den Code eingeben. Die Liste erscheint sofort.

Welche Listen schon verbunden sind, steht oben im selben Dialog. Dafür ist kein neuer Code nötig.

Ein Code gilt 7 Tage und nur einmal. Eine Liste hat höchstens 5 Mitglieder, Home Assistant zählt mit.

![Code eingeben](https://raw.githubusercontent.com/laptoph/tophdo-ha/main/images/code.png)

## Cookidoo-Abgleich

Hält die Einkaufsliste aus der Cookidoo-Integration von Home Assistant und die Einkaufsliste in TOphDO gleich. So
richtest du ihn ein:

1. *Einstellungen → Geräte & Dienste → Integration hinzufügen → Cookidoo* wählen und mit dem Cookidoo-Konto anmelden.
2. Die Einkaufsliste aus TOphDO [per Code hinzufügen](#liste-hinzufügen).
3. Unter *TOphDO → Konfigurieren → Cookidoo-Abgleich* eine Einstellung wählen:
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
