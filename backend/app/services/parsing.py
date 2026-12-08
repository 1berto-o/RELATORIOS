from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from datetime import date, datetime
from typing import Any

import pandas as pd


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_name(value: str | None) -> str:
    if value is None:
        return ""
    text = str(value).strip().lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"\s+", " ", text)
    return text


def split_consultores(raw: Any) -> list[str]:
    if raw is None or (isinstance(raw, float) and math.isnan(raw)):
        return []
    text = str(raw).strip()
    if not text or text.lower() == "nan":
        return []
    parts = [p.strip() for p in text.split(";")]
    return [p for p in parts if p]


def to_date(value: Any) -> date | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and not value.strip():
        return None
    parsed = pd.to_datetime(value, errors="coerce", dayfirst=True)
    if pd.isna(parsed):
        return None
    return parsed.date()


def to_float(value: Any) -> float | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def only_digits(value: Any) -> str | None:
    text = to_str(value)
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    return digits or None


def mask_documento(digits: str | None) -> str | None:
    if not digits:
        return None
    if len(digits) < 4:
        return "****"
    return f"***.***.***/****-{digits[-2:]}" if len(digits) >= 14 else f"***{digits[-4:]}"


def to_str(value: Any) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return None
    if text.endswith(".0") and text.replace(".", "", 1).isdigit() is False:
        # keep as-is for mixed codes
        pass
    # Normalize excel float-looking ids like 123.0
    if re.fullmatch(r"\d+\.0", text):
        text = text[:-2]
    return text


def row_to_dict(row: pd.Series) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        key = str(k).strip()
        if v is None or (isinstance(v, float) and math.isnan(v)):
            out[key] = None
        elif isinstance(v, (datetime, date, pd.Timestamp)):
            out[key] = pd.Timestamp(v).isoformat()
        elif isinstance(v, (int, float, bool, str)):
            out[key] = v
        else:
            out[key] = str(v)
    return out
