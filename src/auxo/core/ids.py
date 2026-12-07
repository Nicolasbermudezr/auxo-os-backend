"""Identificadores UUID versión 7 (RFC 9562): ordenables por tiempo, mejor localidad en índices."""

from __future__ import annotations

import os
import time
import uuid

_MASK_48 = (1 << 48) - 1


def uuid7() -> uuid.UUID:
    timestamp_ms = time.time_ns() // 1_000_000
    random_bits = int.from_bytes(os.urandom(10), "big")  # 80 bits aleatorios criptográficamente seguros
    value = ((timestamp_ms & _MASK_48) << 80) | random_bits
    value = (value & ~(0xF << 76)) | (0x7 << 76)  # versión 7
    value = (value & ~(0x3 << 62)) | (0x2 << 62)  # variante RFC 4122/9562
    return uuid.UUID(int=value)
