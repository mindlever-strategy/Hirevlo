from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import re
import threading
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

import pypdfium2 as pdfium


MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_BATCH_BYTES = 45 * 1024 * 1024
MAX_BATCH_FILES = 20
MAX_PAGES = 25
FORMATS = {".pdf", ".docx", ".png", ".jpeg", ".jpg"}
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
PDF_LOCK = threading.Lock()


class ResumeParseError(Exception):
    """A processing error with a message suitable for the recruiter."""


@dataclass(frozen=True)
class Source:
    text: str
    location: str
    method: str
    section: str = ""


def filename_only(filename):
    return "".join(item for item in filename.replace("\\", "/").split("/")[-1]
                   if item.isprintable()).strip()[:200] or "resume"


def validate_upload(filename, data):
    suffix = Path(filename).suffix.lower()
    if suffix not in FORMATS:
        return "Use a PDF, DOCX, PNG, or JPEG resume."
    if not data:
        return "This file is empty."
    if len(data) > MAX_FILE_BYTES:
        return "This file exceeds the 10 MiB limit."
    headers = {
        ".pdf": b"%PDF-", ".docx": b"PK\x03\x04", ".png": b"\x89PNG\r\n\x1a\n",
        ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff",
    }
    if not data.startswith(headers[suffix]):
        return "The file contents do not match its extension."
    return None


def split_sources(text, location, method):
    return [Source(line.strip()[:600], location, method)
            for line in text.splitlines() if line.strip()][:350]


def read_docx(data):
    try:
        with ZipFile(BytesIO(data)) as archive:
            main = archive.getinfo("word/document.xml")
            if main.file_size > 2 * 1024 * 1024 or len(archive.infolist()) > 500:
                raise ResumeParseError("This DOCX exceeds the document complexity limit.")
            xml = archive.read(main)
    except (BadZipFile, KeyError, RuntimeError, OSError, NotImplementedError) as error:
        raise ResumeParseError("The DOCX could not be read. Check the file and upload a new copy.") from error
    if re.search(br"<!\s*(DOCTYPE|ENTITY)", xml.replace(b"\0", b""), re.I):
        raise ResumeParseError("This DOCX contains unsupported XML declarations.")
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as error:
        raise ResumeParseError("The DOCX contains invalid document XML.") from error
    if root.tag != WORD + "document":
        raise ResumeParseError("The DOCX does not contain a valid Word document.")
    sources = []
    for index, paragraph in enumerate(root.iter(WORD + "p"), 1):
        if index > 1200:
            raise ResumeParseError("The DOCX exceeds the paragraph limit.")
        text = "".join(element.text or "" for element in paragraph.iter(WORD + "t")).strip()
        if text:
            sources.append(Source(text[:600], f"Paragraph {index}", "text"))
    return sources


def read_pdf(data, *, inspect_only=False):
    sources = []
    try:
        with PDF_LOCK, closing(pdfium.PdfDocument(data)) as document:
            if len(document) > MAX_PAGES:
                raise ResumeParseError("The PDF exceeds the 25-page limit.")
            if inspect_only:
                return len(document)
            for index in range(len(document)):
                location = f"Page {index + 1}"
                with closing(document[index]) as page:
                    with closing(page.get_textpage()) as textpage:
                        text = textpage.get_text_bounded()
                    if not any(character.isalnum() for character in text):
                        raise ResumeParseError("A PDF page has no text layer. Configure a document-capable model to read scanned pages.")
                    sources.extend(split_sources(text, location, "text"))
    except (pdfium.PdfiumError, OSError, ValueError, OverflowError) as error:
        raise ResumeParseError("The PDF could not be read. Check whether it is corrupt or password-protected.") from error
    return sources


def pdf_page_images(data, *, max_pages, max_bytes):
    """Each page as a JPEG, in order, for a model that reads images but not PDFs."""
    images = []
    try:
        with PDF_LOCK, closing(pdfium.PdfDocument(data)) as document:
            if len(document) > max_pages:
                raise ResumeParseError(f"The configured model can read scanned PDFs of up to {max_pages} pages. Upload a shorter file.")
            for index in range(len(document)):
                with closing(document[index]) as page:
                    scale = min(150 / 72, 2000 / max(page.get_size()))      # 150 dpi, and never a huge bitmap for an odd page size
                    with closing(page.render(scale=scale)) as bitmap:
                        picture = bitmap.to_pil().convert("RGB")
                for quality in (85, 60):
                    output = BytesIO()
                    picture.save(output, "JPEG", quality=quality)
                    if output.tell() <= max_bytes:
                        break
                else:
                    raise ResumeParseError("A page of this PDF is too detailed for the document model. Upload a smaller scan.")
                images.append(output.getvalue())
    except (pdfium.PdfiumError, OSError, ValueError, OverflowError, ZeroDivisionError) as error:
        raise ResumeParseError("The PDF could not be read. Check whether it is corrupt or password-protected.") from error
    return images


def extract_sources(filename, data, model_reader=None):
    error = validate_upload(filename, data)
    if error:
        raise ResumeParseError(error)
    suffix = Path(filename).suffix.lower()
    if suffix == ".docx":
        sources = read_docx(data)
    elif model_reader is not None:
        page_count = read_pdf(data, inspect_only=True) if suffix == ".pdf" else 1
        sources = model_reader(suffix, data, page_count)
    elif suffix == ".pdf":
        sources = read_pdf(data)
    else:
        raise ResumeParseError("Image resumes require a configured document-capable model.")
    if not sources or not any(character.isalnum() for line in sources for character in line.text):
        raise ResumeParseError("No readable text was found. Try a clearer scan or a text resume.")
    return sources[:1200]
