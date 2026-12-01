from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest

from app import cpuprio


def stat_line(pid: int, ppid: int, nice: int, name: str = "chrome") -> str:
    # Campos do /proc/<pid>/stat depois do nome: estado, ppid, 14 campos, nice (o 19º do arquivo).
    rest = ["S", str(ppid), *["0"] * 14, str(nice), *["0"] * 5]
    return f"{pid} ({name}) " + " ".join(rest)


def process(
    proc: Path, pid: int, ppid: int, argv: list[str], threads: dict[int, int] | None = None
) -> None:
    base = proc / str(pid)
    (base / "task").mkdir(parents=True)
    (base / "cmdline").write_bytes("\0".join(argv).encode() + b"\0")
    (base / "stat").write_text(stat_line(pid, ppid, 0))
    for tid, nice in (threads or {pid: 0}).items():
        (base / "task" / str(tid)).mkdir()
        (base / "task" / str(tid) / "stat").write_text(stat_line(tid, ppid, nice, "Thread<0> x)"))


@pytest.fixture
def proc(tmp_path: Path) -> Path:
    """Duas vagas como na hel1 (01/12): browser com o perfil da vaga, processo GPU com as threads
    de desenho (o argv reescrito, sem o perfil) e o renderer, que não entra."""
    root = tmp_path / "proc"
    process(root, 1, 0, ["tini"])
    process(root, 100, 1, ["chrome", "--user-data-dir=/data/slots/1/profile", "--start-fullscreen"])
    process(root, 101, 100, ["chrome --type=gpu-process --enable-unsafe-swiftshader"],
            {101: 0, 102: 0, 103: 0})  # fmt: skip
    process(root, 104, 100, ["chrome --type=renderer"], {104: 0, 105: 0})
    process(root, 200, 1, ["chrome", "--user-data-dir=/data/slots/2/profile"])
    process(root, 201, 200, ["chrome --type=gpu-process"], {201: 0, 202: 19})
    process(root, 300, 1, ["python", "-m", "uvicorn", "app.main:app"])
    return root


def test_gpu_threads_belong_to_the_slot_of_their_browser(proc: Path) -> None:
    found = {(t.slot, t.pid, t.tid, t.nice) for t in cpuprio.gpu_threads(proc)}
    assert found == {(1, 101, 101, 0), (1, 101, 102, 0), (1, 101, 103, 0),
                     (2, 201, 201, 0), (2, 201, 202, 19)}  # fmt: skip


def test_feature_slot_draws_at_10_and_session_slots_at_19(proc: Path) -> None:
    calls: list[tuple[int, int, int]] = []
    result = cpuprio.apply(proc, {1: 10}, 19, lambda w, who, n: calls.append((w, who, n)), floor=20)
    assert sorted((who, n) for _, who, n in calls) == [(101, 10), (102, 10), (103, 10), (201, 19)]
    assert all(w == cpuprio.PRIO_PROCESS for w, _, _ in calls)
    assert result == {1: (3, 0), 2: (1, 0)}  # o 202 já estava em 19; o renderer não entra


def test_nice_only_goes_up_without_rlimit_nice(proc: Path) -> None:
    # RLIMIT_NICE 0 (piso 20): o nice não desce; thread acima do alvo fica como está.
    threads = cpuprio.gpu_threads(proc)
    assert cpuprio.plan(threads, {2: 10}, 19, floor=20) == [
        (t, 19 if t.slot == 1 else 10) for t in threads if t.nice < (19 if t.slot == 1 else 10)
    ]
    assert all(target > t.nice for t, target in cpuprio.plan(threads, {1: 10}, 19, floor=20))


def test_slot_that_turns_dungeons_on_comes_down_to_the_feature_nice(proc: Path) -> None:
    # Dono, 01/12: a vaga 2 liga a masmorra e ganha a prioridade de rotina. Com `ulimits: nice: 20`
    # (piso 0) a thread que estava em 19 desce para 10; a vaga 1 sem rotina vai para 19.
    threads = cpuprio.gpu_threads(proc)
    planned = {t.tid: target for t, target in cpuprio.plan(threads, {2: 10}, 19, floor=0)}
    assert planned == {101: 19, 102: 19, 103: 19, 201: 10, 202: 10}
    # Piso no meio do caminho: desce até onde o limite deixa, e não sobe à toa.
    planned = {t.tid: target for t, target in cpuprio.plan(threads, {2: 10}, 19, floor=15)}
    assert planned[202] == 15 and planned[201] == 10


def test_three_levels_market_first_then_the_other_dungeon_then_sessions(proc: Path) -> None:
    # Dono, 01/12: o Acais faz masmorra na vaga 2 enquanto o mercado e o cérebro seguem na 1.
    # A vaga 1 fica em 10, a 2 em 15 (acima da sessão, abaixo do mercado), o resto em 19.
    threads = cpuprio.gpu_threads(proc)
    planned = {t.tid: target for t, target in cpuprio.plan(threads, {1: 10, 2: 15}, 19, floor=0)}
    assert planned == {101: 10, 102: 10, 103: 10, 201: 15, 202: 15}


def test_apply_lowers_with_the_floor_given(proc: Path) -> None:
    calls: list[tuple[int, int]] = []
    result = cpuprio.apply(proc, {2: 10}, 19, lambda _w, who, n: calls.append((who, n)), floor=0)
    assert sorted(calls) == [(101, 19), (102, 19), (103, 19), (201, 10), (202, 10)]
    assert result == {1: (3, 0), 2: (2, 0)}


def test_gone_thread_is_not_a_failure_and_refusal_is(proc: Path) -> None:
    def setpriority(which: int, who: int, nice: int) -> None:
        if who == 102:
            raise ProcessLookupError(who)
        if who == 201:
            raise PermissionError(who)

    assert cpuprio.apply(proc, {1: 10}, 19, setpriority, floor=20) == {1: (2, 0), 2: (0, 1)}


def test_missing_proc_means_nothing_to_do(tmp_path: Path) -> None:
    assert cpuprio.gpu_threads(tmp_path / "sem-proc") == []
    assert cpuprio.apply(tmp_path / "sem-proc", {1: 10}, 19, lambda *_: None) == {}


async def test_loop_adjusts_new_threads_and_logs_once(
    proc: Path, caplog: pytest.LogCaptureFixture
) -> None:
    seen: dict[int, int] = {}
    rounds = 0

    def setpriority(which: int, who: int, nice: int) -> None:
        if who == 201:
            raise PermissionError(who)
        seen[who] = nice
        stat = proc / "101" / "task" / str(who) / "stat"
        if stat.exists():  # o nice novo fica gravado, como no /proc de verdade
            stat.write_text(stat_line(who, 100, nice))

    async def sleep(_s: float) -> None:
        nonlocal rounds
        rounds += 1
        if rounds == 1:  # janela reaberta: thread nova nasce em 0
            (proc / "101" / "task" / "106").mkdir()
            (proc / "101" / "task" / "106" / "stat").write_text(stat_line(106, 100, 0))
        if rounds == 3:
            raise asyncio.CancelledError

    with caplog.at_level(logging.INFO, logger="app.cpuprio"), pytest.raises(asyncio.CancelledError):
        await cpuprio.run(proc, lambda: {1: 10}, 19, sleep=sleep, setpriority=setpriority, floor=20)
    assert seen == {101: 10, 102: 10, 103: 10, 106: 10}
    messages = [r.getMessage() for r in caplog.records]
    assert "slot 1: 3 gpu threads -> nice 10" in messages
    assert "slot 1: 1 gpu threads -> nice 10" in messages
    assert sum("refused" in m for m in messages) == 1  # a recusa aparece uma vez só


def test_floor_comes_from_rlimit_nice(monkeypatch: pytest.MonkeyPatch) -> None:
    if not hasattr(cpuprio, "resource"):
        pytest.skip("sem RLIMIT_NICE no Windows")
    res = cpuprio.resource  # type: ignore[attr-defined]
    monkeypatch.setattr(res, "getrlimit", lambda _which: (0, 0))
    assert cpuprio.nice_floor() == 20
    monkeypatch.setattr(res, "getrlimit", lambda _which: (20, 20))
    assert cpuprio.nice_floor() == 0
    monkeypatch.setattr(res, "getrlimit", lambda _which: (res.RLIM_INFINITY, res.RLIM_INFINITY))
    assert cpuprio.nice_floor() == -20
