"""Фильтры исходящих запросов модели. Применяются и к фоновым сводкам."""

import os
import re

from .config import env_str

CONTACTS = re.compile(r"(?<!\w)(?:\+?\d[\d ()-]{7,}\d|[\w.+-]+@[\w.-]+\.\w+|@[\w_]{4,})")
MASK = os.getenv("LLM_MASK_CONTACTS") == "1"
DENY = tuple(x.strip().casefold() for x in env_str("LLM_BLOCK_TERMS").split("|") if x.strip())
NO_IMAGES = os.getenv("LLM_BLOCK_IMAGES") == "1"


def sanitize(value):
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    if isinstance(value, dict):
        if NO_IMAGES and ("image_url" in value or value.get("images")):
            raise PermissionError("передача изображений модели запрещена")
        return {k: sanitize(v) if k not in ("image_url", "images") else v for k, v in value.items()}
    if isinstance(value, str):
        if DENY and any(word in value.casefold() for word in DENY):
            raise PermissionError("запрос содержит запрещённые данные")
        return CONTACTS.sub("[контакт]", value) if MASK else value
    return value
