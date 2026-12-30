"""Repair of fonts whose ligatures would lose letters in the extracted text.

Some PDF producers name a joined glyph ``f_t`` in the font's encoding but leave it
out of the table that maps codes to text. MuPDF then returns only the first letter,
so ``after`` becomes ``afer``. The missing entries are added to the document in
memory; the file itself is never changed.
"""

from __future__ import annotations

import re
from typing import Any

import pymupdf

from pdfmd.utils.logging import get_logger

log = get_logger("fonts")

_EMPTY_MAP = """/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CMapName /pdfmd-ligatures def
/CMapType 2 def
1 begincodespacerange
<00><ff>
endcodespacerange
endcmap
CMapName currentdict /CMap defineresource pop
end end
"""


def _letters(name: str) -> str:
    """The text of a glyph name such as ``f_f_i`` or ``T_h.alt``."""
    out = ""
    for part in name.split(".", maxsplit=1)[0].split("_"):
        code = ord(part) if len(part) == 1 else pymupdf.glyph_name_to_unicode(part)
        if not code or code == 0xFFFD:
            return ""
        out += chr(code)
    return out


def _ligatures(differences: str) -> dict[int, str]:
    """Codes of joined glyphs in an encoding's ``/Differences`` array."""
    found: dict[int, str] = {}
    code = 0
    for number, name in re.findall(r"(?<![^\s\[])(\d+)|/([^\s/\[\]]+)", differences):
        if number:
            code = int(number)
            continue
        if "_" in name.strip("_"):
            text = _letters(name)
            if len(text) > 1:
                found[code] = text
        code += 1
    return found


def _mapped(cmap: str) -> set[int]:
    """Codes that a ToUnicode map already has."""
    codes: set[int] = set()
    for block in re.findall(r"beginbfchar(.*?)endbfchar", cmap, re.S):
        codes.update(int(c, 16) for c in re.findall(r"<([0-9A-Fa-f]+)>\s*<", block))
    for block in re.findall(r"beginbfrange(.*?)endbfrange", cmap, re.S):
        ranges = re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*[<\[]", block)
        for first, last in ranges:
            codes.update(range(int(first, 16), min(int(last, 16), 0xFFFF) + 1))
    return codes


def _repair_font(doc: Any, font: int) -> int:
    kind, value = doc.xref_get_key(font, "Encoding")
    if kind == "xref":
        value = doc.xref_get_key(int(value.split()[0]), "Differences")[1]
    elif kind != "dict":
        return 0
    ligatures = _ligatures(value)
    if not ligatures:
        return 0
    kind, value = doc.xref_get_key(font, "ToUnicode")
    if kind == "xref":
        stream = int(value.split()[0])
        cmap = doc.xref_stream(stream).decode("latin-1")
    elif kind == "null":
        stream, cmap = 0, _EMPTY_MAP
    else:
        return 0
    known = _mapped(cmap)
    missing = {code: text for code, text in ligatures.items() if code not in known}
    if not missing or "endcmap" not in cmap:
        return 0
    lines = [f"<{code:02x}> <{text.encode('utf-16-be').hex()}>" for code, text in missing.items()]
    entry = "\n".join([f"{len(lines)} beginbfchar", *lines, "endbfchar", "endcmap"])
    if not stream:
        stream = doc.get_new_xref()
        doc.update_object(stream, "<<>>")
        doc.xref_set_key(font, "ToUnicode", f"{stream} 0 R")
    doc.update_stream(stream, cmap.replace("endcmap", entry, 1).encode("latin-1"))
    return len(missing)


def repair_ligatures(doc: Any) -> int:
    """Give joined glyphs without a text their letters; return how many were repaired."""
    repaired = 0
    seen: set[int] = set()
    for index in range(doc.page_count):
        try:
            fonts = doc.get_page_fonts(index, full=True)
        except Exception as exc:  # a damaged page is reported by the conversion itself
            log.debug("Fonts of page %d could not be listed: %s", index + 1, exc)
            continue
        for font in fonts:
            if not font[0] or font[2] == "Type0" or font[0] in seen:
                continue
            seen.add(font[0])
            try:
                repaired += _repair_font(doc, font[0])
            except Exception as exc:  # a damaged font must not stop the conversion
                log.debug("Font %d could not be repaired: %s", font[0], exc)
    if repaired:
        log.info("Added the missing letters of %d ligatures", repaired)
    return repaired
