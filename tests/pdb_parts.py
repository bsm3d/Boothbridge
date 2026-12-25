# Boothbridge
# © Benoit Saint-Moulin - 2026
# Version du fichier : 1.5.2
# Fonction du fichier : Rows of export.pdb for the tests that build damaged keys, written by the native core like the rows of the program.

import struct

from djapp import native


# a row of the playlist tree: parent, sort, id and folder flag, then its name
def tree_row(parent: int, sort: int, ident: int, is_folder: bool, name: str) -> bytes:
    return native.string_row(struct.pack("<IIIII", parent, 0, sort, ident, int(is_folder)), name)


# a row of the list of played playlists: id, then its name
def name_row(ident: int, name: str) -> bytes:
    return native.string_row(struct.pack("<I", ident), name)
