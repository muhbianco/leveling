"""Prioridade do desenho do jogo por vaga: nice nas threads do processo GPU do Chromium.

Medido na hel1 em 01/12/2026 (3 vagas jogando, teto de 3,5 núcleos, 99,6% dos períodos
estrangulados): o Chromium desenha o jogo em software (SwiftShader) com ~20 threads no processo GPU
de cada vaga, e o Linux reparte a CPU por thread. O JS da página do mercado (processo renderer)
ficava com ~13% de um núcleo, e os passos do mercado estouravam o prazo (13 `TimeoutError`
seguidos no correio e nas vendas).

Teste ao vivo com o ok do dono (01/12, 15:20-15:30 UTC): o desenho da vaga com rotinas em nice 10 e
o das vagas só de sessão em 19, com o JS em 0, zerou os erros (correio + leitura em 28 s, contra
1-2 min) sem nenhuma vaga reconectar. Dono, 01/12: só a vaga dele tem rotinas (mercado, masmorras,
cérebro); as outras só seguram a sessão aberta.

Dono, 01/12 (tarde): toda vaga tem masmorras, uma por vez, e a vaga com a masmorra ligada ganha a
prioridade de rotina; desligou, volta para a de sessão. A vaga muda de lado, então o nice tem de
descer também (19 -> 10). Sem privilégio o Linux só deixa descer até `20 - RLIMIT_NICE`: o serviço
sobe com `ulimits: nice: 20` (docker-stack.yml), o que deixa descer até 0 e nunca abaixo. Sem o
limite (RLIMIT_NICE 0), o nice só sobe, como antes.

O nice é por thread no Linux, então cada thread do processo GPU é ajustada. Uma janela reaberta
nasce em 0 e é ajustada na rodada seguinte. Renderer, browser, Xvfb e VNC ficam como estão.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

INTERVAL_S = 30.0
_PROFILE = re.compile(r"--user-data-dir=\S*/slots/(\d+)/")
_ANCESTORS = 8

SetPriority = Callable[[int, int, int], None]

if sys.platform == "win32":  # desenvolvimento no Windows: sem /proc nem nice

    def _setpriority(which: int, who: int, prio: int) -> None:
        raise PermissionError("sem nice no Windows")

    def nice_floor() -> int:
        return 20

    PRIO_PROCESS = 0
else:
    import resource

    _setpriority = os.setpriority
    PRIO_PROCESS = os.PRIO_PROCESS

    def nice_floor() -> int:
        """O menor nice que o keeper pode pôr sem privilégio: `20 - RLIMIT_NICE` (man 2
        setpriority). 20 = não desce nunca."""
        soft, _hard = resource.getrlimit(resource.RLIMIT_NICE)
        if soft == resource.RLIM_INFINITY:
            return -20
        return max(-20, 20 - soft)


@dataclass(frozen=True, slots=True)
class GpuThread:
    slot: int
    pid: int
    tid: int
    nice: int


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8", "replace")
    except OSError:  # o processo saiu no meio da leitura (ou /proc não existe)
        return ""


def _stat(path: Path) -> tuple[int, int] | None:
    """(ppid, nice) de um `stat` do /proc; o nome do processo pode ter espaço e parêntese."""
    raw = _read(path)
    end = raw.rfind(")")
    if end < 0:
        return None
    fields = raw[end + 2 :].split()
    if len(fields) < 17:
        return None
    return int(fields[1]), int(fields[16])


def _cmdline(proc: Path, pid: int) -> str:
    return _read(proc / str(pid) / "cmdline").replace("\0", " ")


def _slot_of(proc: Path, pid: int) -> int | None:
    """A vaga pelo `--user-data-dir` do processo ou de um ancestral (o Chromium reescreve o argv
    dos filhos)."""
    for _ in range(_ANCESTORS):
        found = _PROFILE.search(_cmdline(proc, pid))
        if found:
            return int(found.group(1))
        stat = _stat(proc / str(pid) / "stat")
        if stat is None or stat[0] <= 1:
            return None
        pid = stat[0]
    return None


def gpu_threads(proc: Path) -> list[GpuThread]:
    """As threads dos processos GPU do Chromium das vagas, com o nice atual de cada uma."""
    out: list[GpuThread] = []
    try:
        entries = [e.name for e in os.scandir(proc) if e.name.isdigit()]
    except OSError:
        return out
    for name in entries:
        pid = int(name)
        if "--type=gpu-process" not in _cmdline(proc, pid):
            continue
        slot = _slot_of(proc, pid)
        if slot is None:
            continue
        try:
            tids = [int(t.name) for t in os.scandir(proc / name / "task") if t.name.isdigit()]
        except OSError:
            continue
        for tid in tids:
            stat = _stat(proc / name / "task" / str(tid) / "stat")
            if stat is not None:
                out.append(GpuThread(slot, pid, tid, stat[1]))
    return out


def plan(
    threads: Iterable[GpuThread],
    feature_slots: set[int],
    feature_nice: int,
    session_nice: int,
    floor: int = 20,
) -> list[tuple[GpuThread, int]]:
    """O nice que cada thread deve ganhar. Sobe sempre; desce só até `floor` (o que o
    RLIMIT_NICE deixa): abaixo dele a thread fica onde está."""
    out: list[tuple[GpuThread, int]] = []
    for t in threads:
        target = feature_nice if t.slot in feature_slots else session_nice
        if t.nice < target:
            out.append((t, target))
        elif t.nice > target:
            lowest = max(target, floor)
            if lowest < t.nice:
                out.append((t, lowest))
    return out


def apply(
    proc: Path,
    feature_slots: set[int],
    feature_nice: int,
    session_nice: int,
    setpriority: SetPriority = _setpriority,
    floor: int | None = None,
) -> dict[int, tuple[int, int]]:
    """Ajusta e devolve, por vaga, (threads ajustadas, falhas). Thread que sumiu não é falha."""
    result: dict[int, tuple[int, int]] = {}
    lowest = nice_floor() if floor is None else floor
    threads = gpu_threads(proc)
    for thread, target in plan(threads, feature_slots, feature_nice, session_nice, lowest):
        done, failed = result.get(thread.slot, (0, 0))
        try:
            setpriority(PRIO_PROCESS, thread.tid, target)
            done += 1
        except ProcessLookupError:
            pass
        except PermissionError:
            failed += 1
        result[thread.slot] = (done, failed)
    return result


async def run(
    proc: Path,
    feature_slots: Callable[[], set[int]],
    feature_nice: int,
    session_nice: int,
    interval_s: float = INTERVAL_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    setpriority: SetPriority = _setpriority,
    floor: int | None = None,
) -> None:
    """Laço do keeper: a cada `interval_s`, as threads de desenho ganham o nice da vaga (as novas
    e as da vaga que mudou de lado)."""
    warned: set[int] = set()
    lowest = nice_floor() if floor is None else floor
    logger.info("cpu priority: rotina nice %s, sessão nice %s, piso %s",
                feature_nice, session_nice, lowest)  # fmt: skip
    if lowest > feature_nice:
        logger.warning("RLIMIT_NICE não deixa o nice descer até %s: vaga que ganhar masmorra fica "
                       "no nice de sessão até reabrir o navegador", feature_nice)  # fmt: skip
    while True:
        slots = feature_slots()
        result = await asyncio.to_thread(
            apply, proc, slots, feature_nice, session_nice, setpriority, lowest
        )
        for slot, (done, failed) in sorted(result.items()):
            target = feature_nice if slot in slots else session_nice
            if done:
                logger.info("slot %s: %s gpu threads -> nice %s", slot, done, target)
            if failed and slot not in warned:
                warned.add(slot)
                logger.warning("slot %s: nice %s refused for %s gpu threads", slot, target, failed)
        await sleep(interval_s)
