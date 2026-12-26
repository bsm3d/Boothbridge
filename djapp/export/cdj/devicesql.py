# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.5
# Fonction du fichier : Pieces of the export.pdb container (DeviceSQL): the sizes of a page and of its row index, and the layout of a whole file by the native core.

# Container of export.pdb: 4096 byte pages. Players depend on three rules: each table owns an index page (flags 0x64) then its data pages,
# the header sequence is higher than any page sequence, and the free size of a data page is exact.
# A CDJ-2000NXS2 shows the first screens of a file that breaks them, then freezes on the next one.

from __future__ import annotations

from ... import native

PAGE = 4096
HEAD = 0x28
N_TABLES = 20

HEAP = PAGE - HEAD

# page header offsets the history page of reference.py patches
OFF_PACKED_COUNTS = 0x18
OFF_ROW_COUNT_A = 0x20

# Row index at the end of a data page: groups of 16 u16 offsets stored backwards, plus two u16 bit masks
ROWS_PER_GROUP = 16
GROUP_BYTES = 36
GROUP_TRAILER = 4

# --------------------------------------------------------
# A whole file from finished rows (core/fastcore.cpp). The export goes through pdbwrite.py, this one serves the tests that need damaged files.
# static: kind to a ready made data page (reference.py)
def build(
    tables: dict[int, list[bytes]], static: dict[int, bytes], shifted: set[int]
) -> bytes:
    return native.pdb_build(tables, static, shifted)

# ------------------------------------------------------
# bytes taken by the row index of `count` rows: full groups, the last one only as big as needed
def index_size(count: int) -> int:
    full_groups, leftover = divmod(count, ROWS_PER_GROUP)
    size = full_groups * GROUP_BYTES
    if leftover:
        size += GROUP_TRAILER + 2 * leftover
    return size
