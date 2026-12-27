
  MODELLBAHN LOK-STEUERUNG MIT GLEISBILD
========================================================================

1. KURZBESCHREIBUNG
-------------------
Kostenlose Steuerungssoftware (Freeware) für digitale Modellbahnanlagen
mit Lokfahrpult (F0–F39), Lokverwaltung, Rückmeldemonitor und einem
interaktiven Gleisbildstellpult.

Unterstützte Zentralen & Protokolle:
- Z21 (UDP Port 21105 – z. B. Roco Z21, z21 start, YaMoRC YD7001/YD7010)
- PIKO SmartControl wlan (TCP Port 55566)
- ESU ECoS (TCP Port 15471) -- nicht getestet
- WiThrottle (TCP Port 12090 – z. B. JMRI, DCC-EX) -- nicht getestet


2. INSTALLATION & START
-----------------------
Es ist keine Installation erforderlich. Entpacken Sie das Archiv in einen
beliebigen Ordner mit Schreibrechten (nicht direkt in "C:\Programme",
da das Programm dort keine Konfigurationsdateien speichern darf).

Windows:
- Starten Sie die Datei "loksteuerung.exe" per Doppelklick.
- Hinweis zu Windows Defender / SmartScreen: Da dies ein privates
  Hobbyprojekt ohne kostenpflichtiges Entwicklerzertifikat ist, zeigt
  Windows beim ersten Start eventuell eine Sicherheitswarnung an.
  Klicken Sie dort auf "Weitere Informationen" -> "Trotzdem ausführen".

Linux:
- Machen Sie die Datei bei Bedarf ausführbar:
    chmod +x loksteuerung
- Starten Sie das Programm anschließend per Doppelklick oder im Terminal:
    ./loksteuerung


3. ERSTE SCHRITTE & WICHTIGE HINWEISE
------------------------------------
- Verbindung herstellen: Tragen Sie die IP-Adresse Ihrer Zentrale ein
  (abweichende Ports per Doppelpunkt anhängen, z. B. 192.168.0.5:12091),
  wählen Sie rechts daneben das passende Protokoll und klicken Sie auf
  "Verbinden".
- Automatische Weichenstellung: Sobald Sie das Gleisbild öffnen, sendet
  das Programm nacheinander die gespeicherten Schaltbefehle an alle
  eingetragenen Weichen und Signale, um Anlage und Gleisbild
  abzugleichen.
- Speicherorte (werden automatisch im Programmordner angelegt):
    loksteuerung_config.json  -> Einstellungen, Zentralen & Lokdatenbank
    Maps\                     -> Gespeicherte Gleisbilder
    Images\                   -> Zugewiesene Lokbilder
    Log\                      -> Fehler- und Ereignisprotokoll
- Eine ausführliche Bedienungsanleitung finden Sie direkt im Programm
  über den Menüpunkt "Hilfe" (oder Taste F1).


4. RECHTLICHES & TRANSPARENZ
----------------------------
- Dieses Programm ist kostenlose Freeware für den privaten Gebrauch.
- Es handelt sich um ein privates Hobbyprojekt von Andreas K., das mit Unterstützung
  von KI erstellt wurde.
- Es besteht keinerlei Verbindung zu den Firmen Roco/Fleischmann, PIKO,
  ESU oder YaMoRC. Alle genannten Markennamen sind Eigentum der
  jeweiligen Hersteller.
- Die Nutzung erfolgt auf eigene Gefahr und ohne Gewähr.
========================================================================
