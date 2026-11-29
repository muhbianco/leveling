"""Laboratório do mercado (F0) — container descartável da imagem do keeper.

Abre o jogo num perfil novo, entra com a conta do arquivo de segredos (o valor nunca é impresso),
grava os quadros do WebSocket que interessam ao mercado (só campos da lista; login, auth e o resto
ficam de fora) e executa, um por vez, os scripts JS que aparecerem em /lab/cmd. Só leitura: os
scripts são escritos para navegar e ler, nunca para confirmar ação.
"""

from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import time
from pathlib import Path

from playwright.async_api import async_playwright

from app.config import Settings, read_secrets
from app.game import GameDriver
from app.policy import Screen

LAB = Path("/lab")
CMD = LAB / "cmd"
OUT = LAB / "out"
DISPLAY = ":120"
# ServerMessage: 7 notice, 9 character_patch, 50 inventory_page, 60 inventory_delta,
# 200 mail_response, 201 mail_push, 210 market_response, 211 market_push.
SERVER_KEEP = {7, 9, 50, 60, 200, 201, 210, 211}
# ClientMessage: 50 inventory_page, 200 mail_request, 210 market_request.
CLIENT_KEEP = {50, 200, 210}

counts: dict[str, int] = {}
frames = (LAB / "frames.jsonl").open("a", encoding="utf-8")


def first_field(b: bytes) -> tuple[int | None, int | None]:
    """Número e wire type do campo do envelope (pula o request_id, campo 1)."""
    i = 0

    def varint() -> int:
        nonlocal i
        r = s = 0
        while True:
            x = b[i]
            i += 1
            r |= (x & 0x7F) << s
            s += 7
            if not x & 0x80:
                return r

    try:
        tag = varint()
        f, w = tag >> 3, tag & 7
        if f == 1 and w == 0:
            varint()
            tag = varint()
            f, w = tag >> 3, tag & 7
        return f, w
    except IndexError:
        return None, None


def _varint(b: bytes, p: int) -> tuple[int, int]:
    r = s = 0
    while True:
        x = b[p]
        p += 1
        r |= (x & 0x7F) << s
        s += 7
        if not x & 0x80:
            return r, p


def lz4_block(src: bytes, pos: int, n: int) -> bytes:
    """Bloco LZ4 cru, como o `Die` do cliente (wire_v2)."""
    out = bytearray()
    i, o = pos, len(src)
    while i < o:
        t = src[i]
        i += 1
        s = t >> 4
        if s == 15:
            while True:
                b = src[i]
                i += 1
                s += b
                if b != 255:
                    break
        out += src[i : i + s]
        i += s
        if i >= o:
            break
        c = src[i] | (src[i + 1] << 8)
        i += 2
        ln = (t & 15) + 4
        if (t & 15) == 15:
            while True:
                b = src[i]
                i += 1
                ln += b
                if b != 255:
                    break
        start = len(out) - c
        for k in range(ln):
            out.append(out[start + k])
    if len(out) != n:
        raise ValueError(f"lz4 length mismatch {len(out)} != {n}")
    return bytes(out)


def unwrap(b: bytes) -> list[bytes]:
    """wire_v2 do cliente: 00 03 = LZ4, 00 01 = lote; outro 00 xx = estado de entidades (fora)."""
    if len(b) < 2 or b[0] != 0:
        return [b]
    if b[1] == 3:
        n, p = _varint(b, 2)
        return unwrap(lz4_block(b, p, n))
    if b[1] == 1:
        out: list[bytes] = []
        p = 2
        while p < len(b):
            ln, p = _varint(b, p)
            out += unwrap(b[p : p + ln])
            p += ln
        return out
    return []


def rec(direction: str, payload: str | bytes) -> None:
    if isinstance(payload, str):
        key = f"{direction}:text"
        counts[key] = counts.get(key, 0) + 1
        return
    try:
        parts = unwrap(payload) if direction == "in" else [payload]
    except (IndexError, ValueError) as exc:
        key = f"{direction}:unwrap_error:{type(exc).__name__}"
        counts[key] = counts.get(key, 0) + 1
        return
    if direction == "in" and len(payload) >= 2 and payload[0] == 0:
        key = f"in:wire_v2:{payload[1]}"
        counts[key] = counts.get(key, 0) + 1
    for part in parts:
        rec_one(direction, part)


def rec_one(direction: str, payload: bytes) -> None:
    t = time.time()
    f, w = first_field(payload)
    key = f"{direction}:{f}:{w}"
    counts[key] = counts.get(key, 0) + 1
    keep = w == 2 and (
        (direction == "in" and f in SERVER_KEEP) or (direction == "out" and f in CLIENT_KEEP)
    )
    if keep:
        row = {"t": t, "d": direction, "f": f, "len": len(payload)}
        row["b64"] = base64.b64encode(payload).decode()
        frames.write(json.dumps(row) + "\n")
        frames.flush()


def status(**kw: object) -> None:
    kw["t"] = time.strftime("%H:%M:%S")
    kw["counts"] = dict(sorted(counts.items(), key=lambda x: -x[1])[:40])
    (LAB / "status.json").write_text(json.dumps(kw, ensure_ascii=False, default=str))


async def main() -> None:
    CMD.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    xvfb = subprocess.Popen(  # noqa: S603
        ["Xvfb", DISPLAY, "-screen", "0", "1280x720x24", "-nolisten", "tcp"],  # noqa: S607
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    sock = Path("/tmp/.X11-unix/X120")
    for _ in range(75):
        if sock.exists():
            break
        await asyncio.sleep(0.2)

    settings = Settings()
    secrets_path = Path("/run/leveling/secrets.env")
    async with async_playwright() as pw:
        drv = GameDriver(settings, pw, LAB / "profile", DISPLAY)
        orig_attach = drv._attach

        def attach(page):  # type: ignore[no-untyped-def]
            orig_attach(page)

            def on_ws(ws):  # type: ignore[no-untyped-def]
                if ws.url.split("?")[0].endswith("/ws"):
                    ws.on("framereceived", lambda p: rec("in", p))
                    ws.on("framesent", lambda p: rec("out", p))

            page.on("websocket", on_ws)

        drv._attach = attach  # type: ignore[method-assign]
        t_launch = time.time()
        await drv.launch()
        login_at: float | None = None
        reloaded = False
        playing_at: float | None = None
        for _ in range(240):
            obs = await drv.observe()
            status(
                phase="entrando",
                screen=obs.screen.value,
                signal_age=obs.signal_age,
                token=obs.token,
                block=obs.block_kind,
                block_text=obs.block_text[:200],
                since_launch=round(time.time() - t_launch, 1),
            )
            if obs.screen is Screen.BLOCK:
                await asyncio.sleep(3)
                continue
            if obs.screen is Screen.LOGIN and not obs.token and login_at is None:
                if obs.screen_age is not None and obs.screen_age > 3:
                    s = read_secrets(secrets_path)
                    await drv.login(s.game_username, s.game_password)
                    login_at = time.time()
            elif (
                obs.screen is Screen.LOGIN
                and obs.token
                and login_at is not None
                and not reloaded
                and time.time() - login_at > 15
            ):
                await drv.reload()
                reloaded = True
            if obs.screen is Screen.GAME and obs.signal_age is not None and obs.signal_age < 30:
                playing_at = time.time()
                break
            await asyncio.sleep(2)

        status(
            phase="jogando" if playing_at else "falhou_entrar",
            login_s=round((playing_at or time.time()) - t_launch, 1),
            logged_with_password=login_at is not None,
        )
        page = drv._page
        while playing_at and page is not None:
            if (CMD / "STOP").exists():
                break
            for f in sorted(CMD.glob("*.js")):
                src = f.read_text(encoding="utf-8")
                t0 = time.time()
                try:
                    res = await asyncio.wait_for(page.evaluate(src), 240)
                    out = {"ok": True, "ms": int((time.time() - t0) * 1000), "result": res}
                except Exception as exc:  # noqa: BLE001 (laboratório: registra e segue)
                    out = {
                        "ok": False,
                        "ms": int((time.time() - t0) * 1000),
                        "error": f"{type(exc).__name__}: {str(exc)[:600]}",
                    }
                (OUT / f"{f.stem}.json").write_text(
                    json.dumps(out, ensure_ascii=False, default=str), encoding="utf-8"
                )
                f.rename(f.with_suffix(".done"))
            if (CMD / "SHOT").exists():
                (CMD / "SHOT").unlink()
                shot = await page.screenshot(type="jpeg", quality=70)
                (OUT / f"shot-{int(time.time())}.jpg").write_bytes(shot)
            obs = await drv.observe()
            status(
                phase="jogando",
                screen=obs.screen.value,
                signal_age=obs.signal_age,
                block=obs.block_kind,
                block_text=obs.block_text[:200],
            )
            if obs.screen is Screen.BLOCK:
                break
            await asyncio.sleep(1)
        status(phase="fechando")
        await drv.close()
    xvfb.terminate()
    frames.close()
    status(phase="fim")


if __name__ == "__main__":
    asyncio.run(main())
