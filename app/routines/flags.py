"""Chaves liga/desliga das rotinas do slot (mercado e masmorras), gravadas em
/data/slots/<n>/routines.json (600). Começam desligadas: ligar é sempre do dono, pelo painel."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from app.state import utcnow_iso, write_json_atomic

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Flags:
    market: bool = False
    dungeons: bool = False
    changed_at: str = ""


class FlagStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = asyncio.Lock()
        self.flags = Flags()

    def load(self) -> None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            logger.warning("routines file unreadable, all off: %s", type(exc).__name__)
            return
        if isinstance(raw, dict):
            self.flags = Flags(
                market=raw.get("market") is True,
                dungeons=raw.get("dungeons") is True,
                changed_at=str(raw.get("changed_at", "")),
            )

    async def set(self, market: bool | None = None, dungeons: bool | None = None) -> Flags:
        async with self._lock:
            current = self.flags
            updated = replace(
                current,
                market=current.market if market is None else market,
                dungeons=current.dungeons if dungeons is None else dungeons,
            )
            if updated != current:
                updated = replace(updated, changed_at=utcnow_iso())
                await asyncio.to_thread(write_json_atomic, self._path, asdict(updated))
                self.flags = updated
            return self.flags
