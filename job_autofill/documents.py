"""Find your documents in the documents/ folder and read their text.

Files are matched by name, so ``documents/Jane_Doe_CV.pdf`` is found as your CV and
``documents/Jane_Doe_Cover_Letter.docx`` as your cover letter. A path set explicitly in
profile.yaml always wins over a discovered file.
"""
from __future__ import annotations

import re
import zipfile
from functools import lru_cache
from pathlib import Path

DOC_EXT = {".pdf", ".docx", ".doc", ".txt", ".md", ".rtf", ".odt"}
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

# key -> (filename pattern, allowed extensions). Checked in order; a file is used for one key only.
KINDS: list[tuple[str, str, set[str]]] = [
    ("signature_image", r"signature|\bsig\b|autograph", IMG_EXT),
    ("cover_letter", r"cover[\s_-]*letter|\bcover\b|motivation|\bcl\b", DOC_EXT),
    ("transcript", r"transcript|grades|diploma|degree[\s_-]*cert", DOC_EXT),
    ("portfolio", r"portfolio|work[\s_-]*samples?|case[\s_-]*stud", DOC_EXT),
    ("cv", r"\bcv\b|resume|résumé|curriculum|vitae", DOC_EXT),
]
TEXT_KEYS = ("cv", "cover_letter")


def _name(p: Path) -> str:
    # split CamelCase and separators so "JaneDoe_CV" → "jane doe cv"
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", p.stem)
    return re.sub(r"[_\-.]+", " ", s).lower()


def discover(folder: str | Path) -> dict[str, Path]:
    """Map document keys (cv, cover_letter, signature_image, transcript, portfolio) to files in ``folder``."""
    folder = Path(folder)
    if not folder.is_dir():
        return {}
    files = [p for p in folder.iterdir() if p.is_file() and not p.name.startswith((".", "~$"))
             and p.suffix.lower() in DOC_EXT | IMG_EXT]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)   # newest version wins
    found: dict[str, Path] = {}
    used: set[Path] = set()
    for key, pattern, exts in KINDS:
        for p in files:
            if p not in used and p.suffix.lower() in exts and re.search(pattern, _name(p)):
                found[key] = p
                used.add(p)
                break
    # files whose names say nothing: look inside them
    rest = [p for p in files if p not in used and p.suffix.lower() in DOC_EXT]
    for p in rest:
        if "cv" in found and "cover_letter" in found:
            break
        kind = content_kind(p)
        if kind and kind not in found:
            found[kind] = p
            used.add(p)
    # a lone, unlabelled document is almost certainly the CV
    if "cv" not in found:
        rest = [p for p in files if p not in used and p.suffix.lower() in DOC_EXT]
        if len(rest) == 1:
            found["cv"] = rest[0]
    return found


CV_HEADINGS = re.compile(r"^\s*(work |professional |employment )?(experience|history)\b|^\s*education\b|^\s*skills\b|"
                         r"^\s*(technical |core )?(skills|competencies)\b|^\s*projects\b|^\s*certifications?\b|"
                         r"^\s*(profile|summary|about me)\s*$", re.I | re.M)
LETTER_MARKS = re.compile(r"^\s*dear\b|\b(yours (sincerely|faithfully|truly)|kind regards|best regards|sincerely,)|"
                          r"\bi am (writing|applying|excited to apply)\b|\bthank you for (your )?consider", re.I | re.M)


def content_kind(path: Path) -> str | None:
    """Guess 'cv' or 'cover_letter' from the text when the file name doesn't say."""
    try:
        text = extract_text(path)
    except Exception:
        return None
    headings = len(set(m.group(0).strip().lower() for m in CV_HEADINGS.finditer(text)))
    letter = len(LETTER_MARKS.findall(text))
    if letter >= 2 and headings <= 1:
        return "cover_letter"
    if headings >= 2:
        return "cv"
    return None


# ------------------------------------------------------------------ text extraction
class ExtractError(Exception):
    pass


def extract_text(path: str | Path) -> str:
    p = Path(path)
    return _extract_cached(str(p.resolve()), p.stat().st_mtime)


@lru_cache(maxsize=32)
def _extract_cached(path: str, _mtime: float) -> str:
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".pdf":
        text = _pdf(p)
    elif ext == ".docx":
        text = _docx(p)
    elif ext == ".odt":
        text = _odt(p)
    elif ext in (".txt", ".md"):
        text = p.read_text(encoding="utf-8", errors="ignore")
    elif ext == ".rtf":
        raw = p.read_text(encoding="utf-8", errors="ignore")
        text = re.sub(r"\\[a-z]+-?\d* ?|[{}]", "", raw)
    else:
        raise ExtractError(f"can't read {ext} files – save it as PDF or DOCX")
    return _tidy(text)


def _pdf(p: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise ExtractError("pip install pypdf to read PDF files") from e
    reader = PdfReader(str(p))
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    if len(text.strip()) < 40 and len(reader.pages) > 0:
        raise ExtractError(f"{p.name} looks like a scanned image (no text layer). "
                           "Export it from Word/Google Docs as a PDF, or save a .docx copy alongside it.")
    return text


def _xml_to_text(xml: str, para_tag: str, tab_tag: str, br_tag: str) -> str:
    xml = re.sub(rf"</{para_tag}>", "\n", xml)
    xml = re.sub(rf"<{tab_tag}\b[^>]*/>", "\t", xml)
    xml = re.sub(rf"<{br_tag}\b[^>]*/>", "\n", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    for a, b in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'")):
        text = text.replace(a, b)
    return text


def _docx(p: Path) -> str:
    with zipfile.ZipFile(p) as z:
        parts = ["word/document.xml"] + sorted(n for n in z.namelist() if re.match(r"word/(header|footer)\d*\.xml", n))
        return "\n".join(_xml_to_text(z.read(n).decode("utf-8", "ignore"), "w:p", "w:tab", "w:br")
                         for n in parts if n in z.namelist())


def _odt(p: Path) -> str:
    with zipfile.ZipFile(p) as z:
        return _xml_to_text(z.read("content.xml").decode("utf-8", "ignore"), "text:p", "text:tab", "text:line-break")


def _tidy(text: str) -> str:
    text = text.replace("\r", "\n").replace("\u00a0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


# ------------------------------------------------------------------ quick facts (no model needed)
def quick_facts(text: str) -> dict:
    """Contact details that can be pulled out of a CV reliably with patterns."""
    facts: dict = {}
    if m := re.search(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", text):
        facts["email"] = m.group(0)
    if m := re.search(r"(\+?\d[\d ()-]{8,}\d)", text):
        facts["phone"] = re.sub(r"\s+", " ", m.group(1)).strip()
    if m := re.search(r"(https?://)?(www\.)?linkedin\.com/in/[\w%-]+/?", text, re.I):
        facts["linkedin"] = m.group(0) if m.group(0).startswith("http") else "https://" + m.group(0)
    if m := re.search(r"(https?://)?(www\.)?github\.com/[\w-]+/?", text, re.I):
        facts["github"] = m.group(0) if m.group(0).startswith("http") else "https://" + m.group(0)
    # the name is usually the first short line made of 2-4 capitalised words
    for line in text.splitlines()[:6]:
        words = line.strip().split()
        if 2 <= len(words) <= 4 and all(w[:1].isupper() for w in words) and not re.search(r"[@\d|•]", line):
            facts["first_name"], facts["last_name"] = words[0], " ".join(words[1:])
            break
    return facts
