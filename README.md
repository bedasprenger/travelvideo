# Travelvideo

Macht aus den Aufnahmen einer Reise das Material für einen Film in PowerDirector 365.

## Reisefilm: Das Gesamtprogramm

Ein Fenster für alles: Ordner wählen, Angaben machen, "Film erstellen". Danach laufen alle Schritte
selbständig, mit einem kurzen Halt nach dem zweiten:

1. Clips vorbereiten (01) und jeden beurteilen (02)
2. Alle Selfies und Porträts heraussuchen (08) und die schönsten Fotos (Vorgabe: höchstens 20) in kurze
   Clips mit Kamerafahrt verwandeln (09). Danach hält das Programm einmal an: Clips ansehen, abwählen,
   löschen oder durch eigene ersetzen, dann "Weiter". Ohne Selfies kommt dieser Schritt zuerst
3. Die schönsten Szenen auswählen (02), ohne die Selfies von oben, und auf Höhepunkte zuschneiden (03),
   wiederholt, bis die gewünschte Filmlänge ungefähr stimmt
4. Reiseroute ermitteln (04)
5. Kommentar, Titel und Suno-Prompt schreiben (07): Fakten über die Google-Suche, jeder Satz wird
   dagegen geprüft, nicht Belegtes fällt weg
6. Kommentar sprechen (05), Titelspur zeichnen (06)

**Download:** [reisefilm_portabel.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-56tmh0/download/reisefilm_portabel.zip)
(ganz entpacken, dann `reisefilm starten.cmd` doppelklicken). Das Fenster ist Microsoft Edge im App-Modus;
die Seite liefert das Programm selbst, sie ist nur auf diesem PC erreichbar.

Die Foto-Clips liegen im Unterordner `Foto_Clips` des Quellordners, neben jedem eine Kopie des Fotos.
Eigene Clips, zum Beispiel aus Google Flow, einfach dort hineinkopieren. Das Programm erkennt am ersten
Bild, zu welchem Foto sie gehören, und nimmt sie anstelle seiner Kamerafahrt, ohne Ton und in der
Auflösung und Bildrate des Films. Ihre Länge zählt zur Filmlänge.
Was in `Foto_Clips` gelöscht wird, kommt nicht wieder, solange der Ordner selbst besteht.

Jeder Film liegt in einem eigenen Unterordner des Quellordners (`Film`, `Film 2`, ...) mit
`Szenen_Zuschnitt`, `Kommentar.wav`, `Titelspur` und `Suno_Prompt.txt`. Bewertungen der Clips
gelten für alle Filme aus demselben Quellordner und kosten nur einmal. Nach einem Abbruch setzt das
Programm dort fort, wo es war.

Unsichere Orte zeigt das Programm am Schluss mit Bild; berichtigte Orte stehen in
`Route_Korrekturen.json` und gelten danach für jeden Film aus diesen Aufnahmen. `Kommentar.txt` und
`Titel.txt` dürfen von Hand geändert werden, "Neu erstellen" übernimmt das.

Aus dem Quelltext: `pip install google-genai pillow`, dann `python scripts/reisefilm.py`.
Neu bauen: `python tools/build_portable.py reisefilm`

Die Teilprogramme lassen sich weiterhin einzeln benutzen:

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

**Download:** [02_select_portabel.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-9q48cp/download/02_select_portabel.zip)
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

**Download:** [03_trim_portabel.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-9q48cp/download/03_trim_portabel.zip)
(ganz entpacken, dann `03_trim starten.cmd` doppelklicken). Neu bauen: `python tools/build_portable.py 03_trim`

## 04_route: Reiseroute ermitteln

Bestimmt aus den Originalen im Quellordner, wann ihr wo wart, und schreibt `Route.json` (für die
nächsten Programme) und `Route.xlsx` (zum Ansehen). Zeiten stehen in Ortszeit, unsichere Orte sind
markiert. GPS aus Fotos und Videos geht vor. Fehlt es, erkennt Gemini die Orte an den Motiven aus
`02_select` und an höchstens 120 kleinen Standbildern. Koordinaten werden nie gesendet, nur der Name
des nächsten Ortes; er kommt aus der mitgelieferten Ortsliste (GeoNames, CC BY 4.0).

```
python scripts\04_route.py "E:\Videoquelle" --hinweis "Rundreise Portugal ab Lissabon"
```

| Option | Bedeutung | Standard |
|---|---|---|
| `--hinweis` | was du über die Reise weißt, auch Korrekturen | leer |
| `--modell`, `--neu`, `--ja` | wie bei 02_select | |

`Route.json` enthält private Aufenthaltsorte und gehört nicht ins Repository.

**Download:** [04_route_portabel.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-9q48cp/download/04_route_portabel.zip)
(ganz entpacken, dann `04_route starten.cmd` doppelklicken). Neu bauen: `python tools/build_portable.py 04_route`

## stimmprobe: Hörmuster für den Kommentar

Spricht denselben kurzen Text mit Männerstimmen auf Zürichdeutsch, Berndeutsch und Hochdeutsch
(`gemini-3.8-flash-tts`, wenige Rappen), und legt die WAV-Dateien in `Stimmproben` ab.

**Download:** [stimmprobe_portabel.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-9q48cp/download/stimmprobe_portabel.zip)
(ganz entpacken, dann `stimmprobe starten.cmd` doppelklicken). Neu bauen: `python tools/build_portable.py stimmprobe`

## 05_kommentar: Kommentar als Tonspur

Lässt jeden Satz aus `Kommentar.txt` mit Gemini sprechen (Schweizer Männerstimme, Zürichdeutsch) und
schreibt `Kommentar.wav`, genau so lang wie alle Clips aus `Szenen_Zuschnitt` zusammen. Zu lange Sätze
werden höchstens um 20 % gerafft; was dann noch nicht passt, nennt das Programm. Gesprochene Sätze
liegen in `Kommentar_Teile`, eine Textänderung kostet daher nur den geänderten Satz.

```
python scripts\05_kommentar.py "E:\Videoquelle"
```

Format der Textdatei, eine Zeile pro Satz: `1:20.0 | 1:34.0 | Text` (Beginn, spätestens fertig, Text).

| Option | Bedeutung | Standard |
|---|---|---|
| `--text` | Textdatei | neueste `Kommentar*.txt` im Quellordner, neben dem Programm oder in Downloads |
| `--stimme` | andere Gemini-Stimme | Schweizer Männerstimme aus dem Katalog |
| `--neu`, `--ja` | alles neu sprechen, ohne Rückfrage starten | |

In PowerDirector die Clips lückenlos aneinanderreihen und `Kommentar.wav` bei 0:00 einfügen.

**Download:** [05_kommentar_portabel.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-9q48cp/download/05_kommentar_portabel.zip)
(ganz entpacken, dann `05_kommentar starten.cmd` doppelklicken). Neu bauen: `python tools/build_portable.py 05_kommentar`

## 06_titel: Durchsichtige Titelspur

Schreibt `Titelspur\Titelspur.mov` (PNG mit Alphakanal, von PowerDirector 365 als "MOV (alpha PNG)"
unterstützt), bildgenau so lang wie alle Clips aus `Szenen_Zuschnitt`: Haupttitel und Schluss in der
Mitte, Ortsnamen unten, das Datum klein rechts unten. Orte erscheinen dort, wo der Kommentar schweigt
(`Kommentar_Zeiten.xlsx` von 05_kommentar).

```
python scripts\06_titel.py "E:\Videoquelle"
```

Texte und Zeiten stehen in `Titelspur\Titel.txt`; die Datei erklärt ihr Format selbst. Fehlt sie, schlägt
das Programm sie aus `Route.json` (04_route) vor. In PowerDirector die Datei bei 0:00 auf eine eigene
Videospur über dem Film legen. Schrift: EB Garamond (SIL Open Font License).

**Download:** [06_titel_portabel.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-rsmf7x/download/06_titel_portabel.zip)
(ganz entpacken, dann `06_titel starten.cmd` doppelklicken). Neu bauen: `python tools/build_portable.py 06_titel`

---

Neue exe-Dateien entstehen bei jedem Push unter **Actions → Windows-exe bauen → Artifacts**.
