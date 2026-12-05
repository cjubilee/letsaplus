"""Reads text out of study files: PDF, Word (.docx), PowerPoint (.pptx), text (.txt, .md) and
OpenDocument (.odt, .odp). Returns one text per slide, page or section."""
import os
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

MAX_SLIDES = int(os.getenv("MAX_SLIDES", "400"))
MAX_CHARS_PER_SLIDE = int(os.getenv("MAX_CHARS_PER_SLIDE", "12000"))
MAX_TOTAL_CHARS = int(os.getenv("MAX_TOTAL_CHARS", "400000"))
SECTION_CHARS = 1500  # Word and text files have no slides, so they are cut into sections of about this size
SUPPORTED = (".pdf", ".pptx", ".docx", ".txt", ".md", ".odt", ".odp")
OLD_FORMATS = (".doc", ".ppt", ".rtf")  # old formats we can't read; the student should save as .docx / .pptx / PDF

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
DRAW = "{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}"


def _raw_pages(path):
    ext = Path(path).suffix.lower()
    if ext == ".pdf":
        return _from_pdf(path)
    if ext == ".pptx":
        return _from_pptx(path)
    if ext == ".docx":
        return _sections(_docx_paragraphs(path))
    if ext in (".txt", ".md"):
        return _sections(_read_text(path).splitlines())
    if ext == ".odt":
        return _sections(_odf_paragraphs(path))
    if ext == ".odp":
        return _odp_pages(path)
    raise ValueError("Unsupported file type.")


def extract_slides(path):
    """Returns (texts, was_trimmed), one text per slide, page or section."""
    return trim(_raw_pages(path))


def extract_text(path, limit=60000):
    """The whole file as text with line breaks kept (used to read course outlines)."""
    return "\n".join(p for p in _raw_pages(path) if p.strip())[:limit]


def trim(raw):
    trimmed = len(raw) > MAX_SLIDES
    texts, total = [], 0
    for t in raw[:MAX_SLIDES]:
        t = " ".join(t.split())
        if len(t) > MAX_CHARS_PER_SLIDE:
            t, trimmed = t[:MAX_CHARS_PER_SLIDE], True
        if not t:
            continue
        if total + len(t) > MAX_TOTAL_CHARS:
            return texts, True
        texts.append(t)
        total += len(t)
    return texts, trimmed


def _sections(lines, size=SECTION_CHARS):
    out, cur = [], ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if cur and len(cur) + len(line) > size:
            out.append(cur)
            cur = ""
        cur += ("\n" if cur else "") + line
    if cur:
        out.append(cur)
    return out


def _from_pdf(path):
    from pypdf import PdfReader
    return [(page.extract_text() or "") for page in PdfReader(path).pages]


def _from_pptx(path):
    from pptx import Presentation
    out = []
    for slide in Presentation(path).slides:
        parts = [sh.text_frame.text for sh in slide.shapes if getattr(sh, "has_text_frame", False) and sh.has_text_frame]
        out.append("\n".join(parts))
    return out


def _read_text(path):
    with open(path, "rb") as f:
        return f.read(5_000_000).decode("utf-8", errors="ignore")


def _zip_member(path, name):
    with zipfile.ZipFile(path) as z:
        if z.getinfo(name).file_size > 30_000_000:  # guard against zip bombs
            raise ValueError("File is too large.")
        return z.read(name)


def _docx_paragraphs(path):
    root = ET.fromstring(_zip_member(path, "word/document.xml"))
    return ["".join(t.text or "" for t in p.iter(W + "t")) for p in root.iter(W + "p")]


def _odf_text(el):
    return "".join(el.itertext())


def _odf_paragraphs(path):
    root = ET.fromstring(_zip_member(path, "content.xml"))
    return [_odf_text(e) for e in root.iter() if e.tag in (TEXT + "p", TEXT + "h")]


def _odp_pages(path):
    root = ET.fromstring(_zip_member(path, "content.xml"))
    return ["\n".join(_odf_text(e) for e in page.iter() if e.tag in (TEXT + "p", TEXT + "h"))
            for page in root.iter(DRAW + "page")]
