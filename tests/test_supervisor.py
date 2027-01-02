from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.config import Secrets, read_secrets
from app.game import LoginFormError
from app.policy import (
    MAX_ATTEMPTS_PER_HOUR,
    Action,
    BlockKind,
    Observation,
    Phase,
    Screen,
)
from app.state import OffReason, StateStore
from app.supervisor import (
    LOGIN_SPACING_S,
    MAX_LOGINS_BEFORE_LATCH,
    TAKEOVER_MESSAGE,
    Supervisor,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeDriver:
    def __init__(self) -> None:
        self.obs = Observation(Screen.CLOSED)
        self.calls: list[str] = []
        self.logins: list[tuple[str, str]] = []
        self.login_error: Exception | None = None

    async def observe(self) -> Observation:
        return self.obs

    async def launch(self) -> None:
        self.calls.append("launch")
        self.obs = Observation(Screen.LOADING)

    async def reload(self) -> None:
        self.calls.append("reload")

    async def login(self, username: str, password: str) -> None:
        self.calls.append("login")
        self.logins.append((username, password))
        if self.login_error is not None:
            raise self.login_error

    async def close(self) -> None:
        self.calls.append("close")
        self.obs = Observation(Screen.CLOSED)

    async def forget_session(self) -> None:
        self.calls.append("forget")
        self.obs = Observation(Screen.CLOSED)

    async def screenshot(self) -> bytes | None:
        return None


@pytest.fixture
def secrets_file(tmp_path: Path) -> Path:
    path = tmp_path / "secrets.env"
    path.write_text("GAME_USERNAME=hunter\nGAME_PASSWORD=pw1\n", encoding="utf-8")
    return path


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def driver() -> FakeDriver:
    return FakeDriver()


@pytest.fixture
def store(tmp_path: Path) -> StateStore:
    return StateStore(tmp_path / "state.json")


@pytest.fixture
def sup(
    store: StateStore,
    driver: FakeDriver,
    secrets_file: Path,
    clock: FakeClock,
    takeovers: Takeovers,
) -> Iterator[Supervisor]:
    async def credentials() -> Secrets:
        return read_secrets(secrets_file)

    yield Supervisor(
        store,
        driver,
        credentials,
        clock=clock,
        rng=lambda: 0.5,
        on_takeover=takeovers.append_reason,
    )


class Takeovers(list[str]):
    """Registra cada saída por "assumido" (o gancho que avisa o dono)."""

    async def append_reason(self, reason: str) -> None:
        self.append(reason)


@pytest.fixture
def takeovers() -> Takeovers:
    return Takeovers()


PLAYING = Observation(Screen.GAME, signal_age=1.0, screen_age=600.0)


async def test_on_launches_and_reaches_playing(sup: Supervisor, driver: FakeDriver) -> None:
    await sup.set_power(True)
    assert (await sup.tick()).action is Action.LAUNCH
    driver.obs = PLAYING
    d = await sup.tick()
    assert (d.action, d.phase) == (Action.NONE, Phase.JOGANDO)
    assert sup.status().retry_in is None


async def test_replaced_turns_off_and_stays_off(
    sup: Supervisor, driver: FakeDriver, store: StateStore
) -> None:
    await sup.set_power(True)
    driver.obs = Observation(
        Screen.BLOCK, block_kind=BlockKind.REPLACED, block_text="outro aparelho"
    )
    d = await sup.tick()
    assert d.action is Action.TURN_OFF
    assert store.power.desired_on is False
    assert store.power.off_reason is OffReason.REPLACED
    assert driver.calls[-1] == "close"
    # Próximo ciclo: nada de reabrir (sem pingue-pongue com o aparelho do dono).
    d = await sup.tick()
    assert (d.action, d.phase) == (Action.NONE, Phase.ASSUMIDO)
    assert "launch" not in driver.calls


async def test_backoff_between_attempts(
    sup: Supervisor, driver: FakeDriver, clock: FakeClock
) -> None:
    await sup.set_power(True)
    await sup.tick()  # launch
    driver.obs = Observation(Screen.CLOSED)  # Chromium morreu logo
    assert (await sup.tick()).action is Action.NONE  # backoff de 30 s ainda correndo
    clock.now += 31
    assert (await sup.tick()).action is Action.LAUNCH
    driver.obs = Observation(Screen.CLOSED)  # morreu de novo
    clock.now += 31
    assert (await sup.tick()).action is Action.NONE  # agora 60 s
    clock.now += 30
    assert (await sup.tick()).action is Action.LAUNCH


async def test_hourly_cap_turns_off(
    sup: Supervisor, driver: FakeDriver, clock: FakeClock, store: StateStore
) -> None:
    await sup.set_power(True)
    for _ in range(MAX_ATTEMPTS_PER_HOUR):
        driver.obs = Observation(Screen.CLOSED)
        sup._retry_at = 0.0  # pula o backoff: o teste é do teto
        assert (await sup.tick()).action is Action.LAUNCH
        clock.now += 60
    driver.obs = Observation(Screen.CLOSED)
    sup._retry_at = 0.0
    d = await sup.tick()
    assert d.action is Action.TURN_OFF
    assert store.power.off_reason is OffReason.ERROR


async def test_login_spacing_and_latch(
    sup: Supervisor, driver: FakeDriver, clock: FakeClock, secrets_file: Path
) -> None:
    await sup.set_power(True)
    driver.obs = Observation(Screen.LOGIN)
    assert (await sup.tick()).action is Action.LOGIN
    assert driver.logins == [("hunter", "pw1")]
    assert (await sup.tick()).action is Action.NONE  # espaçamento
    for _ in range(MAX_LOGINS_BEFORE_LATCH - 1):
        clock.now += LOGIN_SPACING_S
        assert (await sup.tick()).action is Action.LOGIN
    clock.now += LOGIN_SPACING_S
    d = await sup.tick()
    assert (d.action, d.phase) == (Action.NONE, Phase.PRECISA_LOGIN)
    assert sup.status().login_latched is True

    # Trocar o arquivo de senha libera.
    secrets_file.write_text("GAME_USERNAME=hunter\nGAME_PASSWORD=pw2\n", encoding="utf-8")

    stat = secrets_file.stat()
    os.utime(secrets_file, (stat.st_atime, stat.st_mtime + 10))
    assert (await sup.tick()).action is Action.LOGIN
    assert driver.logins[-1] == ("hunter", "pw2")


async def test_form_that_does_not_hold_the_typing_is_reported(
    sup: Supervisor, driver: FakeDriver, clock: FakeClock, store: StateStore
) -> None:
    """Regressão de 10/11/2026: a senha ficou duas vezes no campo e o painel passou minutos em
    "entrando" sem dizer nada. Agora o keeper não envia e avisa; as tentativas seguem com teto."""

    driver.login_error = LoginFormError()
    await sup.set_power(True)
    driver.obs = Observation(Screen.LOGIN)
    assert (await sup.tick()).action is Action.LOGIN
    event = store.events(1)[0]
    assert (event.kind, "nada foi enviado" in event.message) == ("aviso", True)

    for _ in range(MAX_LOGINS_BEFORE_LATCH - 1):
        clock.now += LOGIN_SPACING_S
        assert (await sup.tick()).action is Action.LOGIN
    clock.now += LOGIN_SPACING_S
    assert (await sup.tick()).phase is Phase.PRECISA_LOGIN


async def test_retry_login_from_panel(
    sup: Supervisor, driver: FakeDriver, clock: FakeClock
) -> None:
    await sup.set_power(True)
    driver.obs = Observation(Screen.LOGIN)
    for _ in range(MAX_LOGINS_BEFORE_LATCH):
        await sup.tick()
        clock.now += LOGIN_SPACING_S
    assert (await sup.tick()).phase is Phase.PRECISA_LOGIN
    await sup.retry_login()
    assert (await sup.tick()).action is Action.LOGIN


async def test_reaching_game_resets_login_count(
    sup: Supervisor, driver: FakeDriver, clock: FakeClock
) -> None:
    await sup.set_power(True)
    driver.obs = Observation(Screen.LOGIN)
    assert (await sup.tick()).action is Action.LOGIN  # primeiro login depois de ligar: livre
    clock.now += LOGIN_SPACING_S
    assert (await sup.tick()).action is Action.LOGIN
    driver.obs = PLAYING
    await sup.tick()
    assert sup._logins_since_game == 0
    assert sup.status().login_latched is False


EXPIRED = Observation(
    Screen.BLOCK,
    block_kind=BlockKind.RELOGIN,
    block_text="Sessão encerrada Sessão expirada. Entre novamente. ENTRAR NOVAMENTE",
    signal_age=2.0,
    screen_age=0.0,
)
REPLACED = Observation(
    Screen.BLOCK,
    block_kind=BlockKind.REPLACED,
    block_text="Sua conta foi acessada em outro dispositivo.",
)


async def _play(sup: Supervisor, driver: FakeDriver) -> None:
    await sup.set_power(True)
    await sup.tick()  # launch
    driver.obs = PLAYING
    await sup.tick()


@pytest.mark.parametrize(
    "dropped",
    [EXPIRED, Observation(Screen.LOGIN), REPLACED],
    ids=["sessao-expirada", "tela-de-login", "outro-dispositivo"],
)
async def test_session_lost_after_playing_yields_to_the_owner(
    sup: Supervisor,
    driver: FakeDriver,
    store: StateStore,
    takeovers: Takeovers,
    clock: FakeClock,
    dropped: Observation,
) -> None:
    """Regressão de 11 e 12/11/2026: o dono entrou no jogo, a sessão do keeper caiu ("Sessão
    expirada", ou recarga sem sinal que caiu no login) e a janela de 15 s entrou com a senha,
    derrubando o dono. Agora o keeper sai na hora e nunca entra sozinho."""
    await _play(sup, driver)
    driver.obs = dropped
    driver.calls.clear()
    d = await sup.tick()
    assert (d.action, d.phase) == (Action.TURN_OFF, Phase.ASSUMIDO)
    assert (store.power.desired_on, store.power.off_reason) == (False, OffReason.REPLACED)
    assert store.events(1)[0].message == TAKEOVER_MESSAGE
    assert driver.calls == ["close"]
    assert len(takeovers) == 1
    # Nada de login nem recarga depois, por mais tempo que passe.
    for _ in range(5):
        clock.now += 600
        assert (await sup.tick()).action is Action.NONE
    assert driver.logins == []
    assert len(takeovers) == 1


async def test_silence_after_playing_yields_without_reloading(
    sup: Supervisor, driver: FakeDriver, clock: FakeClock, takeovers: Takeovers
) -> None:
    """12/11/2026 15:13 UTC: o dono entrou no PC ("Você já está conectado" até conseguir) e o
    servidor só parou de mandar dados ao keeper, sem aviso. Antes, 90 s depois o keeper recarregava
    e retomava pelo token, tomando a sessão de volta. Agora ele sai e oferece o "keeper assume"."""
    await _play(sup, driver)
    driver.obs = Observation(Screen.GAME, signal_age=45.0, screen_age=600.0)
    assert (await sup.tick()).phase is Phase.RECONECTANDO  # queda de rede volta sozinha
    driver.calls.clear()
    driver.obs = Observation(Screen.GAME, signal_age=95.0, screen_age=600.0)
    d = await sup.tick()
    assert (d.action, d.phase) == (Action.TURN_OFF, Phase.ASSUMIDO)
    assert driver.calls == ["close"]  # fechou; nada de recarregar
    assert driver.logins == []
    assert takeovers == ["o jogo parou de mandar dados (você entrou em outro aparelho?)"]


async def test_silence_before_playing_still_reloads(sup: Supervisor, driver: FakeDriver) -> None:
    await sup.set_power(True)
    await sup.tick()  # launch
    driver.obs = Observation(Screen.GAME, signal_age=None, screen_age=600.0)
    assert (await sup.tick()).phase is Phase.RECONECTANDO


async def test_turning_on_again_logs_in_freely(sup: Supervisor, driver: FakeDriver) -> None:
    """Ligar de novo (pelo painel ou pelo "keeper assume") é o dono entregando o jogo: o primeiro
    login é livre."""
    await _play(sup, driver)
    driver.obs = EXPIRED
    await sup.tick()  # sai
    await sup.set_power(True)
    driver.obs = Observation(Screen.LOGIN)
    assert (await sup.tick()).action is Action.LOGIN


async def test_restart_while_on_never_logs_in_with_a_dead_token(
    tmp_path: Path, driver: FakeDriver, secrets_file: Path, clock: FakeClock
) -> None:
    """Deploy com a chave ligada: token vivo retoma o jogo; token morto (alguém entrou na conta
    durante o restart) faz o keeper sair, não entrar com a senha."""
    first = StateStore(tmp_path / "boot.json")
    await first.set_power(True)
    store = StateStore(tmp_path / "boot.json")
    await store.load()
    taken: list[str] = []

    async def credentials() -> Secrets:
        return read_secrets(secrets_file)

    async def hook(reason: str) -> None:
        taken.append(reason)

    sup = Supervisor(store, driver, credentials, clock=clock, on_takeover=hook)
    assert (await sup.tick()).action is Action.LAUNCH
    driver.obs = Observation(Screen.LOGIN)
    assert (await sup.tick()).action is Action.TURN_OFF
    assert driver.logins == [] and len(taken) == 1


async def test_login_accepted_but_stuck_reloads_instead_of_a_second_login(
    sup: Supervisor, driver: FakeDriver, clock: FakeClock
) -> None:
    """O jogo gravou a sessão mas ficou na tela de acesso ("Erro desconhecido"): o keeper espera o
    login assentar e recarrega pela sessão, em vez de digitar a senha de novo 2 min depois."""
    await sup.set_power(True)
    assert (await sup.tick()).action is Action.LAUNCH
    driver.obs = Observation(Screen.LOGIN)
    assert (await sup.tick()).action is Action.LOGIN
    driver.obs = Observation(Screen.LOGIN, token=True)
    clock.now += 5
    assert (await sup.tick()).action is Action.NONE  # o jogo ainda está decidindo
    seen = []
    for _ in range(12):
        clock.now += 5
        seen.append((await sup.tick()).action)
        if seen[-1] is Action.RELOAD:
            break
    assert seen[-1] is Action.RELOAD
    assert Action.LOGIN not in seen
    assert driver.logins == [("hunter", "pw1")]
    driver.obs = PLAYING
    assert (await sup.tick()).phase is Phase.JOGANDO


async def test_expired_before_playing_still_reloads(sup: Supervisor, driver: FakeDriver) -> None:
    """Token velho ao ligar: ainda não jogou neste ciclo, então é recarregar e entrar."""
    await sup.set_power(True)
    driver.obs = EXPIRED
    assert (await sup.tick()).action is Action.RELOAD


async def test_remote_viewer_pauses_actions(sup: Supervisor, driver: FakeDriver) -> None:
    await sup.set_power(True)
    driver.obs = Observation(Screen.LOGIN)
    sup.viewer_joined()
    assert (await sup.tick()).action is Action.NONE
    sup.viewer_left()
    assert (await sup.tick()).action is Action.LOGIN


async def test_who_asked_hears_of_every_viewer(sup: Supervisor) -> None:
    # O desenho econômico volta ao normal na hora em que a tela remota abre (app/draw.py).
    heard: list[int] = []
    sup.on_viewers(lambda: heard.append(sup.viewers))
    sup.viewer_joined()
    sup.viewer_joined()
    sup.viewer_left()
    sup.viewer_left()
    assert heard == [1, 2, 1, 0]


async def test_reload_requested_from_panel(sup: Supervisor, driver: FakeDriver) -> None:
    await sup.set_power(True)
    driver.obs = PLAYING
    await sup.tick()
    await sup.request_reload()
    assert (await sup.tick()).action is Action.RELOAD
    assert (await sup.tick()).action is Action.NONE


async def test_a_routine_reloads_only_with_the_game_answering(
    sup: Supervisor, driver: FakeDriver, store: StateStore
) -> None:
    """30/12: a rotina das masmorras recarrega para destravar a entrada. No silêncio do servidor o
    dono pode estar entrando em outro aparelho, e recarregar tomaria a sessão dele."""
    await _play(sup, driver)
    driver.calls.clear()
    assert sup.answering and await sup.routine_reload("a entrada travou")
    assert driver.calls == ["reload"]
    assert store.events(1)[0].message == "Recarregando o jogo: a entrada travou"
    assert (await sup.tick()).action is Action.NONE
    # Calado há 4 s desde a última olhada do supervisor, ou com alguém na tela remota: não.
    driver.obs = Observation(Screen.GAME, signal_age=4.0, screen_age=600.0)
    assert sup.answering and not await sup.routine_reload("a entrada travou")
    assert not sup.answering
    driver.obs = PLAYING
    sup.viewer_joined()
    assert not await sup.routine_reload("a entrada travou")
    sup.viewer_left()
    # Fora do jogo (a chave desligada, a conta em outro aparelho): também não.
    await sup.set_power(False)
    assert not await sup.routine_reload("a entrada travou")
    assert driver.calls == ["reload"]


async def test_no_credentials_needs_owner(
    sup: Supervisor, driver: FakeDriver, secrets_file: Path
) -> None:
    secrets_file.write_text("", encoding="utf-8")
    await sup.set_power(True)
    driver.obs = Observation(Screen.LOGIN)
    d = await sup.tick()
    assert (d.action, d.phase) == (Action.NONE, Phase.PRECISA_LOGIN)
    assert driver.logins == []


async def test_reconnects_counted_after_playing(
    sup: Supervisor, driver: FakeDriver, clock: FakeClock
) -> None:
    await sup.set_power(True)
    await sup.tick()  # launch: não é reconexão
    driver.obs = PLAYING
    await sup.tick()
    driver.obs = Observation(Screen.LOADING, crashed=True, screen_age=1.0)
    assert (await sup.tick()).action is Action.RELOAD  # a página caiu: recarrega
    assert sup.status().reconnects_24h == 1
