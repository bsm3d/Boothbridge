# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Registry of the export writers by format name, plus the entry points to read and merge the CDJ key contents.

from __future__ import annotations

import importlib
import os
import sys

from .. import names
from ..model import Node
from . import manifest
from .files import NoRoom, Report
from ..i18n import tr

# the writer of each format: module of this package and the function that does the export
WRITERS = {
    "Rekordbox XML": ("rbxml", "export"),
    "M3U": ("m3u", "export"),
    "Traktor NML": ("nml", "export"),
    "VirtualDJ": ("vdj", "export"),
    "Mixxx": ("mixxx", "export"),
    "iTunes XML": ("itunes", "export"),
    "CSV": ("lists", "export_csv"),
    "JSON": ("lists", "export_json"),
    "PLS": ("lists", "export_pls"),
    "XSPF": ("lists", "export_xspf"),
}

# ----------------------------------------------------------------
# what the CDJ database on the key at out holds (folders, playlists, tracks, playlist
# names), None when there is none. With a cancel event it raises Cancelled once it is set.
# All of these live in cdj/keymerge.py
def key_summary(out: str, cancel=None):
    from .cdj import keymerge

    return keymerge.key_summary(out, cancel)

# --------------------------------------------
# the database file of the key at out with its size and modification time, None when
# there is none.
def key_stamp(out: str):
    from .cdj import keymerge

    return keymerge.key_stamp(out)

# the playlists of an export merged into those already on a key: (merged tree, names of
# the playlists that were replaced)
def merge(new_nodes: list[Node], existing_nodes: list[Node], ident=None):
    from .cdj import keymerge

    return keymerge.merge(new_nodes, existing_nodes, ident)

# the playlists on the key that exporting nodes would replace, from key_summary alone
def merge_names(nodes: list[Node], summary) -> list[str]:
    from .cdj import keymerge

    return keymerge.merge_names(nodes, summary)

# ------------------------------------------
# Checksums are taken of everything written, after the export. With verify_copy the whole export is read back from the drive and compared to them.
# cfg key_mode "keep" (default of the settings) merges the new playlists into those on the key, "replace" (also a config without key_mode) rewrites the whole database.
# A key whose database cannot be read is refused in keep mode with a ValueError, before anything is written.
# The lists a program makes for itself (* in Traktor, Favorites) never go: nothing else to export is a ValueError too.
def run(
    fmt: str, nodes: list[Node], out: str, cfg: dict, progress=None, cancel=None
) -> Report:
    nodes, skipped = names.exportable(nodes)
    if skipped and not nodes:
        raise ValueError(tr("{names} cannot be exported", names=", ".join(skipped)))
    # a relative folder would leave relative audio paths in the lists that carry them
    out = os.path.abspath(out)
    if sys.platform == "win32":
        # Windows drops a trailing space or dot when it creates a folder, the path with
        # them no longer led there
        out = out.rstrip(" .") or out
    os.makedirs(out, exist_ok=True)
    if fmt == "Mixxx":
        # before the Manifest below removes the checksums of the export that is there
        from . import mixxx

        mixxx.require_free(out)
    old = None
    if fmt == "CDJ/USB":
        from .cdj import keymerge

        if keymerge.keeping(cfg):
            say = progress or (lambda pct, msg: None)

            def reading(pct, msg):
                # the key is read before anything is written, so Cancel leaves it as it was
                if cancel is not None and cancel.is_set():
                    raise manifest.Cancelled()
                say(0, msg)

            old = keymerge.read_existing(out, reading)
    man = manifest.Manifest(out)
    try:
        rep = None
        if fmt == "CDJ/USB":
            from .cdj import reference, usb

            rep = usb.export(
                nodes,
                out,
                cfg["verify_copy"],
                cfg["anlz_processes"],
                progress,
                cancel,
                man,
                old,
                cfg.get("player_settings", ""),
                cfg.get("cdj_column", ""),
                reference.format_display(reference.display_choices(cfg)),
                reference.format_categories(
                    reference.fixed_categories(
                        reference.parse_categories(cfg.get("cdj_categories", ""))
                    )
                ),
                reference.format_sorts(
                    reference.fixed_sorts(reference.parse_sorts(cfg.get("cdj_sorts", "")))
                ),
            )
        if rep is None:
            module, name = WRITERS[fmt]
            writer = getattr(importlib.import_module(f".{module}", __package__), name)
            rep = writer(
                nodes, out, cfg["copy_music"], cfg["verify_copy"], progress, cancel, man
            )
    except NoRoom:
        # refused before anything was written: the checksums of the export that is there go back
        man.restore()
        raise
    rep.skipped = skipped
    return seal(rep, man, out, cfg, progress, cancel)

# ------------------------------------------------------------
# the checksums of everything written, and with verify_copy the read back of the drive
def seal(rep: Report, man, out: str, cfg: dict, progress=None, cancel=None) -> Report:
    rep.manifest = man.save()
    if cfg["verify_copy"]:
        chk = manifest.verify(out, progress, cancel, lenient=man.carried)
        rep.verified, rep.verified_size = chk.ok, chk.size
        rep.player_changed = chk.modified
        rep.errors += [f"{p}: differs from what was written" for p in chk.damaged]
        rep.errors += [f"{p}: missing after the export" for p in chk.missing]
        if chk.error:
            rep.errors.append(chk.error)
    return rep

# ------------------------------------------------------------
# Takes playlists off the key at out, named as the key summary lists them (Folder / Name).
# Their tracks go too, audio and analysis, unless a playlist left on the key holds them. The
# new database is written first and the files are deleted after it, so a failure on the way
# leaves a key that works, at worst with files nobody lists. ValueError when the key cannot be
# read or none of the names is on it, before anything is changed.
def remove(
    out: str, names: list[str], cfg: dict, progress=None, cancel=None
) -> Report:
    from .cdj import keymerge, reference, removal, usb

    out = os.path.abspath(out)
    say = progress or (lambda pct, msg: None)

    def reading(pct, msg):
        if cancel is not None and cancel.is_set():
            raise manifest.Cancelled()
        say(0, msg)

    old = keymerge.read_existing(out, reading)
    if old is None:
        raise ValueError(f"{out} has no database to take playlists from")
    plan = removal.trim(old, names)
    if not plan.removed:
        raise ValueError("None of these playlists is on the key")
    man = manifest.Manifest(out)
    rep = usb.export(
        [],
        out,
        cfg["verify_copy"],
        cfg["anlz_processes"],
        progress,
        cancel,
        man,
        plan.data,
        cfg.get("player_settings", ""),
        cfg.get("cdj_column", ""),
        reference.format_display(reference.display_choices(cfg)),
        reference.format_categories(
            reference.fixed_categories(reference.parse_categories(cfg.get("cdj_categories", "")))
        ),
        reference.format_sorts(
            reference.fixed_sorts(reference.parse_sorts(cfg.get("cdj_sorts", "")))
        ),
        True,
    )
    say(98, tr("Deleting the files of the tracks that left the key..."))
    rep.removed = plan.removed
    rep.deleted, rep.freed, rep.undeleted = removal.delete_files(
        plan.data.root, plan.orphans, old.anlz
    )
    return seal(rep, man, out, cfg, progress, cancel)
