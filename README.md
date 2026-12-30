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

**Download:** [01_split.zip](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-09juny/download/01_split.zip)
oder [01_split.exe](https://github.com/bedasprenger/travelvideo/raw/claude/project-thread-09juny/download/01_split.exe)

Eine neue exe entsteht bei jedem Push unter **Actions → Windows-exe bauen → Artifacts**.
