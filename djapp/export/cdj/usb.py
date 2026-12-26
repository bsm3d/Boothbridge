# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Drives a full export to a USB key for CDJ players: audio copy, analysis files, artwork, export.pdb and checksums, in order.

# Order matters: audio first, analysis and pictures next, export.pdb last.
# A player only learns about a track from the database, so a cut in the middle never leaves a database pointing to missing files.

from __future__ import annotations

import hashlib
import io
import itertools
import logging
import os
import re
import struct
import threading
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field, replace

from ... import tags
from ...model import FADE_IN, FADE_OUT, Node, Track, empty_folders, playlists, prune, unique_tracks
from ...mp3time import lead_seconds, to_decks
from ...names import tidy
from ...settings import cache_dir
from ...sources import key
from ..files import (
    Cancelled,
    Planner,
    Report,
    check_room,
    copy_all,
    present,
    safe_name,
    same_content,
)
from ..fit import fit
from ..manifest import Manifest, sha256_bytes, write_atomic, write_direct
from . import anlz, keymerge, pdbwrite, reference, settingsread, validate
from ...i18n import tr

log = logging.getLogger(__name__)

# bump when the analysis writer changes, it is part of every cache key
ANLZ_VERSION = 10

# rekordbox cuts folder and file names to this length
NAME_LIMIT = 48
PIONEER_DIR = "PIONEER"
DATABASE_DIRS = (PIONEER_DIR, "rekordbox")
DATABASE_FILE = "export.pdb"
# FAT stores modification times with a precision of two seconds
FAT_TIME_SLACK = 2
# more workers do not help: memory bandwidth, and startup costs more than it saves
MAX_ANALYSIS_WORKERS = 8
# progress bar share of copy + analysis, the rest is the database
COPY_ANALYSE_PERCENT = 90
PERCENT_ARTWORK = 92
PERCENT_DATABASE = 96
PERCENT_SETTINGS = 98
PERCENT_DONE = 100

# ------------------------------------------------------------
# Contents/<artist>/<album>/<file>. An existing file is reused only if it is the very
# same recording: two untagged track01.wav get different names, so audio already on
# the key is never replaced by another song.
def usb_path(t: Track, plan: Planner, root: str = "") -> str:
    parts = [
        safe_name(t.artist or "Unknown Artist", NAME_LIMIT),
        safe_name(t.album or "Unknown Album", NAME_LIMIT),
        safe_name(os.path.basename(t.path), NAME_LIMIT),
    ]

    def usable(candidate: str) -> bool:
        existing = os.path.join(root, candidate)
        return not os.path.lexists(existing) or same_content(t.path, existing)

    # attention -> bug = the file of the key, listed itself, took the name first: its copy on the
    # computer then went to the key a second time as "name (2)". The very same recording, already
    # there under the first name, shares it whoever took it
    first = "Contents/" + "/".join(parts)
    if root and first.lower() in plan.taken:
        existing = os.path.join(root, first)
        if os.path.lexists(existing) and same_content(t.path, existing):
            return "/" + first
    return "/" + plan.claim(first, usable if root else None)

# ------------------------------------------------------------
# a file already inside Contents on this key stays where it is
def place(root: str, t: Track, plan: Planner) -> str:
    current = key.key_path(root, t.path)
    if current.lower().startswith("/contents/"):
        plan.taken.add(current[1:].lower())
        return current
    return usb_path(t, plan, root)

# ------------------------------------------------------------------
# everything that changes the analysis goes into the hash: writer version, file size and mtime, key path, tempo, grid, length, cues, MP3 lead
def cache_key(t: Track, usb: str) -> str:
    stat = os.stat(t.path)
    cue_fields = [
        (c.kind, c.start, c.length, c.hotcue, c.name, c.color, c.palette) for c in t.cues
    ]
    fields = (
        ANLZ_VERSION,
        stat.st_size,
        int(stat.st_mtime),
        usb,
        t.bpm,
        t.grid,
        t.duration,
        cue_fields,
    )
    # the fades were not written before: only the tracks that have one are analysed again
    if any(c.kind in (FADE_IN, FADE_OUT) for c in t.cues):
        fields = (*fields, "fades")
    # only the files with a lead are analysed again, the rest of the cache stays good
    lead = lead_seconds(t.path)
    fingerprint = repr((*fields, lead) if lead else fields)
    return hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()

# ------------------------------------------------------------
# May a key-only track keep its analysis? Both files must have been read completely and
# the audio must be the one they were made from: size in the database, or when that is
# 0 (rekordbox does it for some files) the audio must not be newer than the analysis.
def unchanged(root: str, t: Track, usb: str, old: key.KeyData) -> bool:
    recorded = old.anlz.get(usb.lower(), "")
    if usb.lower() not in old.intact or not key.ANLZ_PATH.match(recorded):
        return False
    dat_file = os.path.join(root, recorded.lstrip("/"))
    try:
        audio = os.stat(t.path)
        newest_analysis = max(
            os.stat(dat_file).st_mtime, os.stat(dat_file[:-3] + "EXT").st_mtime
        )
    except OSError:
        return False
    if t.size:
        return t.size == audio.st_size
    return audio.st_mtime <= newest_analysis + FAT_TIME_SLACK

# ------------------------------------------------------------
# left untouched (DAT, EXT, and the 2EX rekordbox may have written), only recorded in the checksums
def keep_analysis(root: str, it: pdbwrite.Item, man: Manifest | None):
    folder = os.path.dirname(os.path.join(root, it.anlz.lstrip("/")))
    for name in sorted(os.listdir(folder)):
        if man and name.upper().startswith("ANLZ0000."):
            man.keep(os.path.join(folder, name))

# ------------------------------------------------------------
def whole(raw: bytes) -> bool:
    try:
        validate.anlz(raw)
    except (ValueError, UnicodeDecodeError, struct.error):
        return False
    return True

# ------------------------------------------------------------
# an unreadable or invalid pair counts as a miss
def cached(
    store, cache_id: str, expected_path: str | None = None
) -> tuple[bytes, bytes] | None:
    try:
        dat = (store / f"{cache_id}.DAT").read_bytes()
        ext = (store / f"{cache_id}.EXT").read_bytes()
    except OSError:
        return None
    try:
        validate.anlz(dat, expected_path, "DAT")
        validate.anlz(ext, expected_path, "EXT")
    except (ValueError, UnicodeDecodeError, struct.error):
        log.warning("analysis cache %s damaged, analysed again", cache_id)
        return None
    return dat, ext

# runs in a worker process
# attention -> bug = the waveform started at the first decoded sample while the player, the cues and the grid count the
# start of an MP3 too: it was drawn 51 ms early
# The third value says whether the audio could be read (true where nothing here reads audio)
def anlz_job(t: Track, usb: str) -> tuple[bytes, bytes, bool]:
    from ... import analysis

    audio = analysis.Audio(t.path, lead=lead_seconds(t.path))
    return (*anlz.build(t, usb, audio), audio.ok or not analysis.HAVE_AUDIO)

# runs in a worker process: the pair goes to the cache as soon as it is built, and nothing of it comes back
# attention -> bug = the pairs came back to the export, which kept them until the audio was copied: a Cancel or a failed
# write during the copy lost every analysis already made (the next export made them all again), and their bytes stayed
# in memory for the whole copy
# The analysis of a file that holds no audio stays out of the cache and comes back whole, as does a pair the cache
# could not take (a full disk): the export goes on without the cache
def analyse_to_cache(t: Track, usb: str, store: str, cache_id: str) -> tuple[bytes | None, bytes | None, bool]:
    dat, ext, readable = anlz_job(t, usb)
    if not readable:
        return dat, ext, False
    try:
        # EXT last, an interruption never leaves half a pair in the cache
        write_atomic(os.path.join(store, f"{cache_id}.DAT"), dat)
        write_atomic(os.path.join(store, f"{cache_id}.EXT"), ext)
    except OSError:
        return dat, ext, True
    return None, None, True

# ------------------------------------------------------
def put(path: str, data: bytes, man: Manifest | None):
    write_direct(path, data)
    if man:
        man.add(path, sha256_bytes(data))

# --------------------------------------------------------------
# both validated before anything touches the key, and again after writing
def put_anlz(
    root: str, it: pdbwrite.Item, dat: bytes, ext: bytes, man: Manifest | None = None
):
    dat_file = os.path.join(root, it.anlz.lstrip("/"))
    ext_file = dat_file[:-4] + ".EXT"
    validate.anlz(dat, it.path, "DAT")
    validate.anlz(ext, it.path, "EXT")
    for path, data, kind in ((dat_file, dat, "DAT"), (ext_file, ext, "EXT")):

        def valid(raw: bytes, kind: str = kind):
            return validate.anlz(raw, it.path, kind)

        validate.write_verified(path, data, valid)
        if man:
            man.add(path, sha256_bytes(data))

# refused before decoding its pixels
MAX_PIXELS = 40_000_000
# stored twice, small and medium square JPEG
THUMB_SIZE = 80
MEDIUM_SIZE = 240
JPEG_QUALITY = 90
ARTWORK_SET = "00001"

# a<number>.jpg and a<number>_m.jpg
ART_FILE = re.compile(r"a(\d{1,9})(_m)?\.jpg", re.IGNORECASE)

def art_folder(root: str) -> str:
    return os.path.join(root, PIONEER_DIR, "Artwork", ARTWORK_SET)

# --------------------------------------------
def art_numbers(root: str) -> set[int]:
    try:
        names = os.listdir(art_folder(root))
    except OSError:
        return set()
    numbers = set()
    for name in names:
        match = ART_FILE.fullmatch(name)
        if match:
            numbers.add(int(match.group(1)))
    return numbers

# ------------------------------------------------------------
# kept maps item.id to the picture number in the key database. Files stay as they are so
# the old database still shows the right picture. Vanished files: new picture later.
def keep_artwork(
    items: list[pdbwrite.Item],
    root: str,
    kept: dict[int, int],
    man: Manifest | None = None,
):
    folder = art_folder(root)
    for it in items:
        number = kept.get(it.id, 0)
        if not number:
            continue
        pair = [
            os.path.join(folder, f"a{number}.jpg"),
            os.path.join(folder, f"a{number}_m.jpg"),
        ]
        if not all(os.path.isfile(path) for path in pair):
            continue
        it.art = number
        if man:
            for path in pair:
                man.add(path)

# ------------------------------------------------------------
# after the new database is written. Only files named like rekordbox ones are touched.
def prune_artwork(items: list[pdbwrite.Item], root: str):
    in_use = {it.art for it in items if it.art}
    folder = art_folder(root)
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        match = ART_FILE.fullmatch(name)
        if not match or int(match.group(1)) in in_use:
            continue
        try:
            os.remove(os.path.join(folder, name))
        except OSError as err:
            log.debug("artwork %s not removed: %s", name, err)

def _square_jpeg(picture, side: int) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    picture.resize((side, side), Image.LANCZOS).save(
        buffer, "JPEG", quality=JPEG_QUALITY
    )
    return buffer.getvalue()

# None for a picture that cannot be used
def _decode_picture(raw: bytes, audio_path: str):
    from PIL import Image

    try:
        picture = Image.open(io.BytesIO(raw))
        if picture.width * picture.height > MAX_PIXELS:
            log.debug(
                "artwork of %s: %sx%s too big",
                audio_path,
                picture.width,
                picture.height,
            )
            return None
        return picture.convert("RGB")
    # attention -> bug = a cover damaged past its header raised what Pillow had for it (SyntaxError
    # for a broken PNG chunk) and the whole export ended on a picture. A cover is optional:
    # whatever its data raises, the track goes without it
    except Exception as err:  # noqa: BLE001
        log.debug("artwork of %s: %s", audio_path, err)
        return None

# ------------------------------------------------------------
# one pair per distinct image. Numbered after the highest in use when merging into a
# key, else with the numbers free on it. Returns the number of pairs made.
def write_artwork(
    items: list[pdbwrite.Item],
    root: str,
    man: Manifest | None = None,
    merging: bool = False,
) -> int:
    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        log.info("Pillow missing, no artwork")
        return 0
    folder = art_folder(root)
    # attention -> bug = a key replaced was numbered from 1 again, over its old pictures: when the export failed after that
    # (key pulled out, full), the old database stayed and showed the covers of other tracks
    on_key = art_numbers(root)
    if merging:
        free = itertools.count(max([it.art for it in items] + sorted(on_key), default=0) + 1)
    else:
        free = (n for n in itertools.count(1) if n not in on_key)
    number_by_digest: dict[str, int] = {}
    for it in items:
        if it.art:
            continue
        raw = tags.artwork(it.track.path)
        if not raw:
            continue
        digest = hashlib.sha1(raw).hexdigest()
        if digest in number_by_digest:
            it.art = number_by_digest[digest]
            continue
        picture = _decode_picture(raw, it.track.path)
        if picture is None:
            continue
        number = next(free)
        for side, name in (
            (THUMB_SIZE, f"a{number}.jpg"),
            (MEDIUM_SIZE, f"a{number}_m.jpg"),
        ):
            put(os.path.join(folder, name), _square_jpeg(picture, side), man)
        number_by_digest[digest] = it.art = number
    return len(number_by_digest)

# ------------------------------------------------------------------
# a playlist with no findable file would show up empty on the player, so it is left out.
# Returns (nodes kept, names left out, files not found).
def playable(nodes: list[Node]) -> tuple[list[Node], list[str], list[str]]:
    staying = {id(n) for n in empty_folders(nodes)}
    left_out: list[str] = []
    not_found: list[str] = []
    for playlist in playlists(nodes):
        if not playlist.tracks or any(present(t) for t in playlist.tracks):
            staying.add(id(playlist))
        else:
            left_out.append(playlist.name)
            not_found += [t.path or t.title for t in playlist.tracks]
    if not left_out:
        return nodes, [], []
    return prune(nodes, staying), left_out, not_found

@dataclass
class _Analysis:
    item: pdbwrite.Item
    cache_id: str

# state between the steps, which are methods in the order run() calls them
@dataclass
class _Run:
    nodes: list[Node]
    root: str
    verify: bool
    processes: int
    progress: object
    cancel: threading.Event | None
    man: Manifest | None
    old: key.KeyData | None
    rep: Report = field(default_factory=Report)
    target: dict[str, str] = field(default_factory=dict)
    # by lower case audio path
    known_anlz: dict[str, str] = field(default_factory=dict)
    # id() of the tracks read from the key
    from_key: set[int] = field(default_factory=set)
    keep_uids: set[str] = field(default_factory=set)
    # tracks only on the key, not in this export
    key_only_items: set[int] = field(default_factory=set)
    # id() of the items whose analysis failed, left out of the database
    failed: set[int] = field(default_factory=set)
    # tracks of the key that are in no playlist, kept in the database
    extra: list = field(default_factory=list)
    # the play history of the key, written back with the new track ids (key.KeyData.history)
    history: list = field(default_factory=list)
    items: list[pdbwrite.Item] = field(default_factory=list)
    copies: list[tuple[str, str]] = field(default_factory=list)
    pending: list[_Analysis] = field(default_factory=list)
    copied: int = 0
    copy_info: str = ""
    analysed: int = 0
    # the analyses that ended, counted by the pool while the audio is copied
    ready: int = 0
    counting: threading.Lock = field(default_factory=threading.Lock)
    # the player settings chosen in the program, as reference.format_choices writes them
    player: str = ""
    # what the players show beside the track title (reference.SUB_COLUMNS), "" leaves the rows
    column: str = ""
    # the DEVSETTING display choices, as reference.format_display writes them
    display: str = ""
    # the top menu categories, as reference.format_categories writes them, "" = rekordbox's
    categories: str = ""
    # the sort list of the players, as reference.format_sorts writes it, "" = rekordbox's
    sorts: str = ""
    # a key left with no track is still written: taking its last playlists off must show
    allow_empty: bool = False

    def say(self, percent: int, message: str):
        if self.progress:
            self.progress(percent, message)

    def check_cancel(self):
        if self.cancel is not None and self.cancel.is_set():
            raise Cancelled()

    # ---- step 1
    def plan_targets(self):
        plan = Planner()
        for t in unique_tracks(self.nodes):
            if present(t):
                self.target[t.uid] = place(self.root, t, plan)
        # attention -> bug = a file of the key listed twice (itself, and its copy on the computer)
        # made two rows of the database for one file when the key is replaced. One track per
        # file, the first met, as the merge with a key already does
        places = [p.lower() for p in self.target.values()]
        if len(set(places)) < len(places):
            self.nodes, _ = keymerge.merge(
                self.nodes, [], lambda t: self.target.get(t.uid, "").lower()
            )
        self.nodes, self.rep.left_out, not_found = playable(self.nodes)
        self.rep.missing += not_found

    def merge_with_key(self):
        old = self.old
        if old is None:
            return
        self.known_anlz = old.anlz
        key_tracks = unique_tracks(old.nodes)
        self.from_key = {id(t) for t in key_tracks}
        for t in key_tracks:
            self.target.setdefault(t.uid, key.key_path(self.root, t.path))
        new_count = keymerge.count_playlists(self.nodes)
        self.nodes, self.rep.replaced = keymerge.merge(
            self.nodes, old.nodes, lambda t: self.target.get(t.uid, "").lower()
        )
        # tracks that no playlist lists stay in the database, unless this export brings the same file
        wanted = {self.target.get(t.uid, "").lower() for t in unique_tracks(self.nodes)}
        for t in old.extra:
            where = key.key_path(self.root, t.path)
            if where.lower() not in wanted:
                self.target[t.uid] = where
                self.from_key.add(id(t))
                self.extra.append(t)
        # attention -> bug = a track of the history that left every playlist (a playlist of the
        # key replaced by one without it) left the database, and its plays with it: such a
        # track stays like the extra ones above, its file is still on the key
        kept = wanted | {key.key_path(self.root, t.path).lower() for t in self.extra}
        for _ident, _name, tracks in old.history:
            for t in tracks:
                where = key.key_path(self.root, t.path)
                if where.lower() not in kept:
                    kept.add(where.lower())
                    self.target[t.uid] = where
                    self.from_key.add(id(t))
                    self.extra.append(t)
        self.history = old.history
        rep = self.rep
        rep.kept = keymerge.count_playlists(old.nodes) - len(rep.replaced)
        rep.added = new_count - len(rep.replaced)
        log.info(
            "kept %d playlists already on the key, replaced %d, added %d",
            rep.kept,
            len(rep.replaced),
            rep.added,
        )

    # ---- step 2
    def build_items(self):
        for t in [*unique_tracks(self.nodes), *self.extra]:
            if not present(t):
                self.rep.missing.append(t.path or t.title)
                # a file gone from the key is not a file this export failed to bring
                if id(t) in self.from_key:
                    self.rep.key_lost.append(t.path or t.title)
                continue
            number = len(self.items) + 1
            if self.old is not None and id(t) in self.from_key:
                self.key_only_items.add(number)
                if unchanged(self.root, t, self.target[t.uid], self.old):
                    self.keep_uids.add(t.uid)
            tags.fill(t)
            self.items.append(pdbwrite.Item(to_decks(fit(t)), number, self.target[t.uid], "", 0))
        # a file can be in a playlist left out and in another
        self.rep.missing = list(dict.fromkeys(self.rep.missing))
        # the window shows the gap between this total and what was exported
        self.rep.tracks = len(self.items) + len(self.rep.missing)

    def inherited_artwork(self) -> dict[int, int]:
        return {
            it.id: self.old.art.get(it.path.lower(), 0)
            for it in self.items
            if it.id in self.key_only_items
        }

    # ---- step 3
    def assign_analysis_folders(self):
        taken_dirs: set[str] = set()
        # tracks already on the key keep their folder
        for it in self.items:
            recorded = self.known_anlz.get(it.path.lower(), "")
            if not recorded or not key.ANLZ_PATH.match(recorded):
                continue
            folder = recorded.rsplit("/", 1)[0].upper()
            if folder not in taken_dirs:
                taken_dirs.add(folder)
                it.anlz = recorded
        for it in self.items:
            if not it.anlz:
                it.anlz = anlz.anlz_dir(it.path, taken_dirs) + "/ANLZ0000.DAT"

    def reuse_or_queue(self, store):
        for it in self.items:
            same_place = it.anlz == self.known_anlz.get(it.path.lower())
            if it.track.uid in self.keep_uids and same_place:
                keep_analysis(self.root, it, self.man)
                self.rep.cached += 1
                self.rep.reused += 1
                continue
            cache_id = cache_key(it.track, it.path)
            hit = cached(store, cache_id, it.path)
            if hit:
                put_anlz(self.root, it, *hit, self.man)
                self.rep.cached += 1
            else:
                self.pending.append(_Analysis(it, cache_id))

    # ---- step 4
    # analysis reads the original audio, never the copy, so both run side by side
    def show_progress(self):
        total_work = 2 * len(self.items)
        # the analyses that ended while the audio is being copied count at once, they are put on the key after the copy
        analysed = max(self.analysed, min(len(self.items), self.rep.cached + self.ready))
        finished = self.copied + analysed
        info = ""
        if self.copy_info and self.copied < len(self.items):
            info = f" ({self.copy_info})"
        count = len(self.items)
        self.say(
            COPY_ANALYSE_PERCENT * finished // total_work,
            tr("Audio files: copied {copied}/{count}{info}, analysed {analysed}/{count}", copied=self.copied, count=count, info=info, analysed=analysed),
        )

    def on_copied(self, done, total, info=""):
        self.copied, self.copy_info = done, info
        self.show_progress()

    def worker_count(self) -> int:
        default = min(MAX_ANALYSIS_WORKERS, os.cpu_count() or 1)
        return max(1, min(self.processes or default, len(self.pending) or 1))

    # the audio to copy, and the room for it: asked before anything is written to the key.
    # The two analysis files of a track are estimated at half a megabyte
    def plan_copies(self):
        self.copies = [
            (it.track.path, os.path.join(self.root, it.path.lstrip("/")))
            for it in self.items
        ]
        check_room(self.copies, 512 << 10)

    # called by the pool, in a thread of its own, each time an analysis ends
    def analysis_ended(self, future):
        if not future.cancelled() and future.exception() is None:
            with self.counting:
                self.ready += 1

    def copy_and_analyse(self, store):
        self.analysed = self.rep.cached
        with ProcessPoolExecutor(self.worker_count()) as pool:
            futures = {
                pool.submit(analyse_to_cache, job.item.track, job.item.path, str(store), job.cache_id): job
                for job in self.pending
            }
            for future in futures:
                future.add_done_callback(self.analysis_ended)
            try:
                self.rep.errors += copy_all(
                    self.copies, self.verify, self.cancel, self.on_copied, self.man
                )
                for future in as_completed(futures):
                    self.check_cancel()
                    self.store_result(future, futures[future], store)
            except BaseException:
                # a failed write ends the export: drop the queued analyses instead of waiting
                pool.shutdown(cancel_futures=True)
                raise

    def store_result(self, future, job: _Analysis, store):
        item = job.item
        try:
            dat, ext, readable = future.result()
        # whatever a worker raised goes in the export report
        except Exception as err:  # noqa: BLE001
            self.rep.errors.append(f"{item.track.title}: analysis failed ({err})")
            self.failed.add(id(item))
            return
        if dat is None:
            # the worker left the pair in the cache
            hit = cached(store, job.cache_id, item.path)
            if hit is None:
                self.rep.errors.append(f"{item.track.title}: analysis failed (its files cannot be read back from the cache)")
                self.failed.add(id(item))
                return
            dat, ext = hit
        put_anlz(self.root, item, dat, ext, self.man)
        # attention -> bug = a file that holds no audio (empty, text under an audio name) went to
        # the key and into the database without a word. It is named, and its empty analysis
        # stays out of the cache: the next export says it again
        if not readable:
            name = item.track.title or os.path.basename(item.track.path)
            self.rep.errors.append(
                f"{name}: its audio cannot be read, it has no waveform and may not play"
            )
        self.analysed += 1
        self.show_progress()

    # ---- step 5
    # audio that never reached the key (full drive, unreadable file) must not stay in
    # the database, the player would list a track it cannot load
    def record_sizes_and_drop_lost(self):
        for it, (_, copy_file) in zip(self.items, self.copies, strict=True):
            exists = os.path.exists(copy_file)
            it.size = min(os.path.getsize(copy_file), 0xFFFFFFFF) if exists else 0
        lost = {
            id(it)
            for it, (_, copy_file) in zip(self.items, self.copies, strict=True)
            if not os.path.isfile(copy_file)
        } | {id(it) for it in self.items if id(it) in self.failed}
        if not lost:
            return
        for it, (_, copy_file) in zip(self.items, self.copies, strict=True):
            if id(it) not in lost:
                continue
            # attention -> bug = a track of a playlist already on the key whose file is gone was
            # called an error of this export, twice (here and by the check of the files): it is
            # named apart and leaves the list of files
            if id(it.track) in self.from_key and id(it) not in self.failed:
                self.rep.key_lost.append(it.track.path or it.track.title)
                if self.man:
                    self.man.drop(copy_file)
                continue
            name = it.track.title or os.path.basename(it.track.path)
            self.rep.errors.append(
                f"{name}: its audio is not on the key, it is left out of the database"
            )
        self.items = [it for it in self.items if id(it) not in lost]
        self.rep.tracks = len(self.items) + len(self.rep.missing)

    # ---- step 6
    def write_pictures(self, inherited: dict[int, int]):
        self.say(PERCENT_ARTWORK, tr("Writing the cover pictures..."))
        keep_artwork(self.items, self.root, inherited, self.man)
        write_artwork(self.items, self.root, self.man, self.old is not None)

    # last, the old one is saved beside it first
    def write_database(self) -> tuple[str, bytes]:
        self.say(PERCENT_DATABASE, tr("Writing the database (export.pdb)..."))
        db_folder = os.path.join(self.root, *DATABASE_DIRS)
        os.makedirs(db_folder, exist_ok=True)
        db_file = os.path.join(db_folder, DATABASE_FILE)
        self.rep.backup = keymerge.backup(db_file)
        data = pdbwrite.write(
            self.items,
            self.nodes,
            db_file,
            static=reference.pages(self.column, self.categories, self.sorts),
            history=self.played_history(),
        )
        prune_artwork(self.items, self.root)
        return db_file, data

    # The history lists of the key (ids kept) and their entries under the new track ids, matched
    # by the path on the key. A track that did not reach the database (missing file, failed
    # analysis) leaves its list, the others close the gap.
    def played_history(self) -> tuple[list, list]:
        ids = {it.path.lower(): it.id for it in self.items}
        lists, plays, lost = [], [], 0
        for ident, name, tracks in self.history:
            lists.append((ident, name))
            place = 0
            for t in tracks:
                where = self.target.get(t.uid) or key.key_path(self.root, t.path)
                found = ids.get(where.lower())
                if found:
                    place += 1
                    plays.append((found, ident, place))
                else:
                    lost += 1
        if lost:
            log.warning("play history entries whose track is no longer in the database: %d", lost)
        return lists, plays

    def write_settings(self):
        self.say(PERCENT_SETTINGS, tr("Writing the preference files..."))
        folder = os.path.join(self.root, PIONEER_DIR)
        reference.copy_settings(folder, self.player, self.display)
        chosen = reference.parse_choices(self.player)
        shown = reference.parse_display(self.display)
        # the choices go into a file that was there before, a file written just now has them already
        self.rep.settings_problems = settingsread.apply(folder, chosen)
        self.rep.settings_problems += settingsread.apply(folder, shown, "DEVSETTING.DAT")
        self.rep.settings_set = len(chosen) + len(shown)
        for problem in settingsread.check(folder):
            if problem not in self.rep.settings_problems:
                self.rep.settings_problems.append(problem)

    def record_checksums(self, db_file: str, data: bytes):
        if not self.man:
            return
        self.man.add(db_file, sha256_bytes(data))
        for name in reference.SETTINGS:
            self.man.add(os.path.join(self.root, PIONEER_DIR, name))

    def run(self) -> Report:
        self.plan_targets()
        self.merge_with_key()
        self.build_items()
        if not self.items and not self.allow_empty:
            return self.rep
        self.plan_copies()
        inherited = self.inherited_artwork()

        store = cache_dir() / "anlz"
        store.mkdir(exist_ok=True)
        self.assign_analysis_folders()
        self.reuse_or_queue(store)
        self.copy_and_analyse(store)
        self.record_sizes_and_drop_lost()
        if not self.items and not self.allow_empty:
            return self.rep

        self.write_pictures(inherited)
        db_file, data = self.write_database()
        self.write_settings()
        self.record_checksums(db_file, data)
        self.say(PERCENT_DONE, tr("{n} tracks exported", n=len(self.items)))
        return self.rep

# ------------------------------------------------------------------
# old = the key as read before the export, its playlists stay and the new ones merge into them
def export(
    nodes: list[Node],
    root: str,
    verify: bool = False,
    processes: int = 0,
    progress=None,
    cancel: threading.Event | None = None,
    man: Manifest | None = None,
    old: key.KeyData | None = None,
    player: str = "",
    column: str = "",
    display: str = "",
    categories: str = "",
    sorts: str = "",
    allow_empty: bool = False,
) -> Report:
    report = Report(path=root)
    # those of the key too: a playlist written before its name was corrected is still found and replaced
    nodes = tidy(nodes, report.renamed)
    if old is not None:
        old = replace(old, nodes=tidy(old.nodes))
    run = _Run(
        nodes,
        root,
        verify,
        processes,
        progress,
        cancel,
        man,
        old,
        report,
        player=player,
        column=column,
        display=display,
        categories=categories,
        sorts=sorts,
        allow_empty=allow_empty,
    )
    return run.run()
