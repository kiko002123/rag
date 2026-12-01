"""Offline OCR for locally extracted raster images."""

import csv
import io
import math
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path
from typing import Protocol

from docx.image.exceptions import InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError
from docx.image.image import Image

from src.kb.connectors import ConnectorError
from src.kb.parsing.word import WordImage


MAX_OCR_CHARS = 4000
MAX_IMAGE_BYTES = 8 * 1024**2
MAX_IMAGE_PIXELS = 12_000_000
MAX_TSV_BYTES = 1024**2
DEFAULT_AUTO_APPROVE_CONFIDENCE = 75.0
RASTER_TYPES = {"image/png", "image/jpeg", "image/bmp", "image/tiff", "image/gif"}
CJK_SPACE = re.compile(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])")
TSV_FIELDS = ["level", "page_num", "block_num", "par_num", "line_num", "word_num",
              "left", "top", "width", "height", "conf", "text"]


@dataclass(frozen=True)
class OcrResult:
    status: str
    text: str = field(default="", repr=False)
    confidence: float | None = None


class OcrEngine(Protocol):
    signature: str
    max_images: int

    def recognize(self, image: WordImage) -> OcrResult: ...


def auto_approval_threshold(value: str | float = DEFAULT_AUTO_APPROVE_CONFIDENCE) -> float:
    confidence = float(value)
    if not math.isfinite(confidence) or not 0 <= confidence <= 100:
        raise ValueError("OCR auto-approval confidence must be between 0 and 100")
    return confidence


def automatic_ocr_status(result: OcrResult, threshold: float) -> str:
    if result.status not in {"recognized", "low_confidence"} or not result.text.strip():
        return result.status
    return "auto_approved" if result.confidence is not None and threshold <= result.confidence <= 100 else "low_confidence"


def image_dimensions(image: WordImage) -> tuple[int, int] | None:
    try:
        parsed = Image.from_blob(image.content)
        if parsed.px_width > 0 and parsed.px_height > 0:
            return parsed.px_width, parsed.px_height
    except (ValueError, IndexError, OSError, InvalidImageStreamError, UnexpectedEndOfFileError,
            UnrecognizedImageError):
        return None
    return None


def parse_tsv(data: bytes) -> OcrResult:
    if len(data) > MAX_TSV_BYTES:
        return OcrResult("output_limit")
    words = []
    try:
        rows = csv.DictReader(io.StringIO(data.decode("utf-8")), delimiter="\t", quoting=csv.QUOTE_NONE)
        if rows.fieldnames != TSV_FIELDS:
            return OcrResult("invalid_output")
        for row in rows:
            if row["level"] != "5" or not row["text"]:
                continue
            word = " ".join(row["text"].split())
            confidence = float(row["conf"])
            if word and math.isfinite(confidence) and 0 <= confidence <= 100:
                key = (row["page_num"], row["block_num"], row["par_num"], row["line_num"])
                words.append((key, word, confidence))
    except (UnicodeError, csv.Error, ValueError, TypeError):
        return OcrResult("invalid_output")
    if not words:
        return OcrResult("empty")
    lines = [CJK_SPACE.sub("", " ".join(row[1] for row in group))
             for _, group in groupby(words, lambda row: row[0])]
    result = "\n".join(lines)
    if len(result) > MAX_OCR_CHARS:
        return OcrResult("output_limit")
    confidence = round(sum(row[2] for row in words) / len(words), 1)
    return OcrResult("recognized" if confidence >= 65 else "low_confidence", result, confidence)


@dataclass(frozen=True)
class Tesseract:
    executable: Path
    tessdata: Path | None = None
    signature: str = "tesseract-chi_sim-eng-psm11-v1"
    max_images: int = 8

    @classmethod
    def from_environment(cls):
        executable = shutil.which(os.environ.get("RAG_OCR_EXECUTABLE", "tesseract"))
        if executable is None:
            raise ConnectorError("ocr_engine_unavailable")
        binary = Path(executable).resolve()
        data = os.environ.get("RAG_OCR_TESSDATA_DIR")
        tessdata = Path(data).resolve() if data else None
        if binary.drive.startswith("\\\\") or (tessdata and (tessdata.drive.startswith("\\\\") or not tessdata.is_dir())):
            raise ConnectorError("ocr_requires_local_engine_and_data")
        command = [str(binary), "--list-langs"]
        if tessdata:
            command.extend(("--tessdata-dir", str(tessdata)))
        try:
            checked = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ConnectorError("ocr_engine_unavailable") from error
        languages = set(checked.stdout.decode("utf-8", errors="replace").split())
        if checked.returncode or not {"chi_sim", "eng"} <= languages:
            raise ConnectorError("ocr_language_data_missing")
        return cls(binary, tessdata)

    def recognize(self, image: WordImage) -> OcrResult:
        if image.mime not in RASTER_TYPES:
            return OcrResult("unsupported_image")
        if len(image.content) > MAX_IMAGE_BYTES:
            return OcrResult("image_limit")
        dimensions = image_dimensions(image)
        if dimensions is None:
            return OcrResult("invalid_image")
        width, height = dimensions
        if width * height > MAX_IMAGE_PIXELS:
            return OcrResult("image_limit")
        arguments = [str(self.executable), "stdin", "stdout", "-l", "chi_sim+eng", "--psm", "11"]
        if self.tessdata:
            arguments.extend(("--tessdata-dir", str(self.tessdata)))
        arguments.extend(("-c", "tessedit_create_tsv=1"))
        try:
            completed = subprocess.run(arguments, input=image.content, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       timeout=12, check=False)
        except subprocess.TimeoutExpired:
            return OcrResult("timeout")
        except OSError:
            return OcrResult("engine_error")
        return parse_tsv(completed.stdout) if completed.returncode == 0 else OcrResult("engine_error")
