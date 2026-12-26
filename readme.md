![Boothbridge](images/hero.svg)

# Boothbridge

Boothbridge moves DJ playlists from one program to another. Each program keeps its collection in its own format, and the hours spent building a playlist are lost when you change program. Boothbridge reads those collections and writes them back out, with the cues, loops and beat grids it can carry across. It is not a DJ program and it does not mix. It works next to the programs it connects.

Gear that works should keep working, and a playlist should not be locked in one program. A CDJ-2000NXS2 can be loaded from a collection made in Traktor, VirtualDJ, Engine DJ or Mixxx, whichever you use today.

![What comes across: hot cues and loops, beatgrid, keys, waveforms, artwork, playlists](images/features_across.svg)

Reads: Traktor NML, rekordbox XML, VirtualDJ, iTunes or Music `Library.xml`, Denon Engine DJ, Mixxx, M3U and M3U8, a music folder, a CDJ USB key. The readers were tested on real libraries of Traktor, rekordbox, VirtualDJ, Engine DJ and Mixxx.

Writes: rekordbox XML, M3U8, Traktor NML, VirtualDJ lists, Mixxx, iTunes XML, CSV, JSON, PLS, XSPF, a ZIP backup, a CDJ USB key.

**K-Copy** makes a second CDJ key from the first, in the same program that wrote it. It checks the format of both keys, copies only what changed since the last time, then reads every file back from the key and compares it with the source. A file that is not identical is named. The two grids that fill up are a nod to the disk copiers of the Amiga.

Playlist and folder names that a CDJ key cannot take are listed when a collection opens, and corrected on the key.

It also has a playlist and cue editor, beat grid detection, an ID tag editor, an audio check and a music browser. The interface is in English and French. It runs on Windows (installer and portable build), and from source on macOS and Linux.

Version 1.5.5. Boothbridge is free for personal and other noncommercial use. Companies and any commercial use: contact the author.

## System requirements

- Windows 10 or newer, 64-bit, for the installer and the portable build. On macOS and Linux, Boothbridge runs from source.
- 64-bit processor with AVX (Intel Core i7-4930K or equivalent, or newer).

## Download

The Windows installer and the portable build are on the [releases page](https://github.com/bsm3d/Boothbridge/releases/latest), with a `SHA256SUMS.txt` file to check them. The program is not code signed, so Windows SmartScreen or an antivirus may warn about it.

## Screenshots

The main window: open a collection, tick the playlists, choose the output (here a CDJ USB key).

<img src="images/screenshot_main.png" alt="The main window with a collection loaded and the list of export formats open" width="560">

A playlist with the preview player, the waveform, the hot cue pads and the keys.

<img src="images/screenshot_playlist.png" alt="A playlist with the preview player, the waveform and the cue pads" width="820">

The cue editor: hot cues, memory cues and loops on the waveform, with the beat grid.

<img src="images/screenshot_cues.png" alt="The cue editor of a track with hot cues and loops on the waveform" width="820">

The ID tag editor, which can write the tags to the audio file and keeps the artwork.

<img src="images/screenshot_tags.png" alt="The ID tag editor with the artwork of a track" width="640">

K-Copy, which makes a second key and reads it back.

<img src="images/screenshot_kcopy.png" alt="The K-Copy window: two grids, the source read on the left, the copy verified on the right" width="560">

The music browser and the settings that are written to a CDJ key for the player.

<img src="images/screenshot_browser.png" alt="The music browser with a search box and the list of tracks of a folder" width="820">

<img src="images/screenshot_player_settings.png" alt="The Player settings window with nine switches" width="300">

## Run it from source

Python 3.11 or newer, and a C++ compiler (g++ or clang++) for the engine, which is built once:

```bash
pip install -r requirements.txt
python compile_core.py --native
python main.py
```

## For developers

The developer guide is [DEVELOPERS.md](DEVELOPERS.md): the architecture, how a reader and a writer are written, the languages, the build.

| Where | What it holds |
| --- | --- |
| `main.py`, `djapp/app.py` | the launcher, the start of the window and the command line |
| `djapp/brand.py` | the name, the version and the names of the files the program writes |
| `djapp/model.py` | the collection model every reader fills and every writer reads |
| `djapp/sources/` | the readers, one module per format, `detect()` and `load()` in `__init__.py` |
| `djapp/export/` | the writers, one module per format, and the checksums of an export (`manifest.py`) |
| `djapp/ui/` | the windows: `main_window.py`, `details.py` (playlist), `player.py`, `timeline.py`, `dialogs.py` |
| `djapp/tags.py`, `tagfile.py`, `tagwrite.py` | reading and writing the tags of audio files, written from the public format specifications |
| `djapp/analysis.py`, `beatdetect.py` | waveforms, tempo and first beat |
| `djapp/settings.py` | the settings, a JSON file in the data folder (`%APPDATA%\BSM\Boothbridge`, beside the program in a portable copy) |

Command line, no window:

```bash
python main.py --export COLLECTION OUTPUT --format "Rekordbox XML" [--music FOLDER]
python main.py --verify OUTPUT
```

Every source file starts with the author line and one line on what the file is for. Lines are 88
characters at most, `ruff check` and `ruff format` set the rules (`ruff.toml`). Changes are welcome
for personal and other noncommercial use, see the licence below.


## Licence and legality

[PolyForm Noncommercial 1.0.0](LICENSE): free for personal, educational and any other noncommercial use. Commercial use needs the author's prior authorisation, contact him. Third party libraries are listed in [THIRD_PARTY.md](THIRD_PARTY.md).

Boothbridge reads and writes files that other programs use, for interoperability, following the rules in the European Union. The source code is available and free to inspect.

The CDJ USB key is written by Boothbridge itself. rekordbox is not needed and takes no part in it. The export uses the original Device Library format, which AlphaTheta lists for the CDJ-2000NXS2 and older models, XDJ-700, XDJ-1000MK2, CDJ-900NXS2, XDJ-XZ, XDJ-RX3, XDJ-RR and CDJ-3000. The author tested it on a CDJ-2000NXS2 and an XDJ-700; test your own player before a gig. Players that read only the newer OneLibrary format (CDJ-3000X, XDJ-AZ, OPUS-QUAD, OMNIS-DUO) are not supported.

Traktor and Native Instruments are trademarks of Native Instruments GmbH. rekordbox, Pioneer DJ and CDJ are trademarks of AlphaTheta Corporation. VirtualDJ is a registered trademark of Atomix Productions Inc. Denon DJ and Engine DJ are trademarks of inMusic Brands, Inc. iTunes and Apple Music are trademarks of Apple Inc. Mixxx is the name of the Mixxx open source project. Boothbridge is independent and not affiliated with or endorsed by any of them.

Boothbridge is a noncommercial project made by one person in his free time, provided as is, without warranty. Back up your collection and keep the originals of your files.

## Credits

The MP3 start handling (cue points and beat grid of MP3 files moved between Traktor, rekordbox, Mixxx and the audio) started from the report and the analysis of [leo-combes](https://github.com/leo-combes) on the Mixxx import: [issue 1](https://github.com/bsm3d/Boothbridge/issues/1) and [pull request 2](https://github.com/bsm3d/Boothbridge/pull/2). Thank you.

## Author

Benoit (BSM) Saint-Moulin: [benoitsaintmoulin.com](https://www.benoitsaintmoulin.com),
[bsm3d.com](https://www.bsm3d.com).
