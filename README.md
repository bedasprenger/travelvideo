# Travelvideo

Bereitet Clips vom Samsung Galaxy S22 für PowerDirector 365 vor.

## 01_split: Clips teilen

Clips über 15 Sekunden werden verlustfrei am Keyframe geteilt, der der Mitte am nächsten liegt.
Kürzere Clips werden unverändert kopiert. Alles landet im Unterordner `Vorbereitet`,
die Originale und Fotos bleiben unberührt.

Voraussetzung (einmalig): `winget install Gyan.FFmpeg`

```
python scripts\01_split.py "E:\Videoquelle"
01_split.exe "E:\Videoquelle"
```

Mit `--overwrite` werden vorhandene Dateien neu erstellt. Ohne Ordnerangabe, etwa per Doppelklick
auf die exe, fragt das Programm nach dem Pfad.

**Download:** [01_split_portabel.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-09juny/download/01_split_portabel.zip)
(ganz entpacken, dann `01_split starten.cmd` doppelklicken). Das Paket enthält das signierte Python der
Python Software Foundation statt einer unsignierten exe, die Virenscanner oft fälschlich melden.
Neu bauen: `python tools/build_portable.py 01_split`

## 02_select: Die besten Clips auswählen

Bewertet jeden Clip in `Vorbereitet` mit Gemini (Ästhetik, Perspektive, Motion), erkennt gleiche
Szenen und kopiert die besten Clips nach `Szenen_Auswahl`. Jeder Reisetag bekommt gleich viel Zeit.
Pro Tag ist ein gutes Porträt oder Selfie einer einzelnen Person gesetzt (Note mindestens 6).
Von einem geteilten Clip kommt nur der bessere Teil hinein, außer beide haben mindestens Note 8.
Alle Noten mit Begründung stehen danach in `Auswahl_Bewertung.xlsx` (LibreOffice oder Excel).

Clips ohne Zeitstempel im Namen (z. B. `DJI_0001.MP4`) erhalten in `Szenen_Auswahl` das Dateidatum
vorangestellt, damit sie in PowerDirector in der Aufnahmereihenfolge liegen.

Voraussetzungen: ffmpeg wie oben, der API-Schlüssel in der Umgebungsvariable
`GEMINI_API_KEY_TRAVELVIDEO` und nur für das Skript `pip install google-genai`.

```
python scripts\02_select.py "E:\Videoquelle" --minuten 30
02_select.exe "E:\Videoquelle" --minuten 30
```

| Option | Bedeutung | Standard |
|---|---|---|
| `--minuten` | Ziellänge der Auswahl | 30 |
| `--mindestnote` | schlechtere Clips nie wählen (1 bis 10) | 5 |
| `--beide-teile` | beide Teile eines Clips nur ab dieser Note, 11 = nie | 8 |
| `--modell` | z. B. `gemini-3.5-flash-lite` (günstiger) | `gemini-helium` |
| `--neu` | gespeicherte Bewertungen ignorieren, kostet erneut | aus |
| `--ja` | ohne Rückfrage starten | aus |

Vor dem Start zeigt das Programm die geschätzten Kosten und fragt nach. Hochgeladen werden nur
verkleinerte Kopien ohne Ton, die nach der Bewertung bei Google gelöscht werden. Bewertungen
bleiben gespeichert: Ein neuer Lauf mit anderer Länge kostet nichts.

**Download:** [02_select_portabel.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-8htx6i/download/02_select_portabel.zip)
(ganz entpacken, dann `02_select starten.cmd` doppelklicken). Neu bauen: `python tools/build_portable.py 02_select`

## 03_trim: Auf die beste Stelle zuschneiden

Gemini sucht in jedem Clip aus `Szenen_Auswahl` die beste Stelle (5 bis 10 Sekunden). Das Programm
schneidet eine Kopie bildgenau darauf zu und legt sie in `Szenen_Zuschnitt` ab. Dafür wird neu kodiert
(H.264, CRF 17, Originalauflösung und originale Bildzeiten). `Szenen_Auswahl` bleibt unverändert.
Clips, die schon kurz genug sind, werden unverändert kopiert. Die Stellen mit Begründung stehen in
`Zuschnitt_Stellen.xlsx`.

```
python scripts\03_trim.py "E:\Videoquelle" --anzahl 5
```

| Option | Bedeutung | Standard |
|---|---|---|
| `--min`, `--max` | erlaubte Länge in Sekunden (Änderung kostet erneut) | 5, 10 |
| `--anzahl` | nur die ersten Clips, zum Testen | alle |
| `--modell`, `--neu`, `--ja` | wie bei 02_select | |

Der Film wird durch den Zuschnitt kürzer. Am Ende nennt das Programm die Ziellänge, mit der
`02_select` noch einmal laufen soll, um das auszugleichen.

**Download:** [03_trim_portabel.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-8htx6i/download/03_trim_portabel.zip)
(ganz entpacken, dann `03_trim starten.cmd` doppelklicken). Neu bauen: `python tools/build_portable.py 03_trim`

---

Neue exe-Dateien entstehen bei jedem Push unter **Actions → Windows-exe bauen → Artifacts**.
