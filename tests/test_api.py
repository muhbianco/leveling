from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from starlette.websockets import WebSocketDisconnect

from app.access import AccessService
from app.api import Services
from app.auth import SESSION_COOKIE, AuthService
from app.config import Settings
from app.main import create_app
from app.oidc import OidcClient
from app.policy import BlockKind, Observation, Screen
from app.routines.manager import CardsBusy, KeeperOff, RoutineUnavailable
from app.routines.mine import MineLeaveAsk, MineRefused
from app.routines.throne import ThroneRefused
from app.routines.turn import DungeonBusy
from app.slots import (
    AccountStore,
    SlotManager,
    SlotRecord,
    SlotRegistry,
    SlotRuntime,
    credentials_provider,
    decrypt_password,
)
from app.state import StateStore
from app.supervisor import Supervisor
from app.takeover import OFFER_SECONDS, TakeoverRelay, TakeoverService
from app.whatsapp import SendResult
from tests.test_supervisor import FakeDriver

ORIGIN = "https://leveling.test"
ADMIN = "mear.mind@gmail.com"
PLAYER = "pugtimothy@gmail.com"
THIRD = "third@example.com"
CLIENT_ID = "client-123"
DATA_KEY = Fernet.generate_key().decode()


@dataclass
class FakeGoogle:
    """Token endpoint + JWKS do Google, na borda (httpx.MockTransport)."""

    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    claims: dict[str, Any] = field(default_factory=dict)
    token_calls: int = 0

    def id_token(self) -> str:
        now = int(time.time())
        base = {
            "iss": "https://accounts.google.com",
            "aud": CLIENT_ID,
            "sub": "1234",
            "iat": now,
            "exp": now + 300,
            "email": ADMIN,
            "email_verified": True,
        }
        return jwt.encode(
            {**base, **self.claims}, self.key, algorithm="RS256", headers={"kid": "k1"}
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            self.token_calls += 1
            form = parse_qs(request.content.decode())
            assert form["client_secret"] == ["google-secret"]
            assert form["code_verifier"][0]
            return httpx.Response(200, json={"id_token": self.id_token()})
        if request.url.path == "/oauth2/v3/certs":
            jwk = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
            jwk.update({"kid": "k1", "alg": "RS256", "use": "sig"})
            return httpx.Response(
                200, json={"keys": [jwk]}, headers={"cache-control": "max-age=600"}
            )
        return httpx.Response(404)


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


def write_secrets(path: Path, data_key: str = DATA_KEY) -> None:
    path.write_text(
        "GAME_USERNAME=owner-hunter\nGAME_PASSWORD=owner-pw\nGOOGLE_CLIENT_SECRET=google-secret\n"
        f"DATA_KEY={data_key}\n",
        encoding="utf-8",
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    secrets = tmp_path / "secrets.env"
    write_secrets(secrets)
    novnc = tmp_path / "novnc"
    novnc.mkdir()
    (novnc / "vnc.html").write_text("<html>novnc</html>", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("secret", encoding="utf-8")
    return Settings(
        public_url=ORIGIN,
        admin_emails=ADMIN,
        player_emails=f"{PLAYER},{THIRD}",
        google_client_id=CLIENT_ID,
        google_oidc_token_url="https://oauth2.googleapis.com/token",
        google_oidc_jwks_url="https://www.googleapis.com/oauth2/v3/certs",
        secrets_file=secrets,
        data_dir=tmp_path / "data",
        manage_display=False,
        novnc_dir=novnc,
    )


@dataclass
class FakeMessenger:
    """WhatsApp na borda: guarda o que seria enviado."""

    sent: list[tuple[str, str]] = field(default_factory=list)
    result: SendResult = SendResult.SENT

    async def send(self, phone: str, text: str) -> SendResult:
        self.sent.append((phone, text))
        return self.result


@dataclass
class FakeClock:
    now: float = field(default_factory=time.time)

    def __call__(self) -> float:
        return self.now


@dataclass
class World:
    app: FastAPI
    slots: SlotManager
    registry: SlotRegistry
    drivers: dict[int, FakeDriver]
    access: AccessService
    messenger: FakeMessenger
    clock: FakeClock
    takeover: TakeoverService
    monotonic: FakeClock


@pytest.fixture
def world(settings: Settings, google: FakeGoogle) -> World:
    return build_world(settings, google)


def build_world(settings: Settings, google: FakeGoogle) -> World:
    registry = SlotRegistry(settings.data_dir, settings.max_slots)
    accounts = AccountStore(registry)
    drivers: dict[int, FakeDriver] = {}
    relay = TakeoverRelay()

    async def build(record: SlotRecord) -> SlotRuntime:
        driver = FakeDriver()
        drivers[record.id] = driver
        store = StateStore(registry.slot_dir(record.id) / "state.json")
        await store.load()
        sup = Supervisor(
            store,
            driver,
            credentials_provider(settings, accounts, record),
            on_takeover=relay.for_slot(record.id),
        )
        return SlotRuntime(record, store, sup, driver, settings.vnc_port_for(record.id))

    slots = SlotManager(settings, registry, accounts, build)
    messenger, clock, monotonic = FakeMessenger(), FakeClock(), FakeClock()
    takeover = TakeoverService(settings, slots, messenger, clock=clock, monotonic=monotonic)
    relay.target = takeover
    asyncio.run(slots.start())
    auth = AuthService(
        settings, OidcClient(settings, transport=httpx.MockTransport(google.handler))
    )
    access = AccessService(settings, slots, messenger, clock=clock)
    asyncio.run(access.load())
    app = create_app(settings, Services(auth, slots, access, takeover))
    return World(app, slots, registry, drivers, access, messenger, clock, takeover, monotonic)


def settle(world: World) -> None:
    """Espera os avisos que o app solta em segundo plano (WhatsApp + evento no log).

    Cada TestClient roda o app num loop de eventos próprio; um aviso ainda rodando no loop de um
    navegador e a requisição seguinte de outro navegador disputando o mesmo asyncio.Lock deixam o
    loop que espera sem ser acordado: o pytest travou assim no CI (pipeline #13, 12/11/2026). Em
    produção há um loop só."""
    for _ in range(500):
        if not world.access._tasks and not world.takeover._tasks:
            return
        threading.Event().wait(0.01)
    raise AssertionError("avisos em segundo plano não terminaram")


@contextmanager
def browser(world: World) -> Iterator[TestClient]:
    """Um navegador (cookies próprios) que só devolve a resposta depois dos avisos em fundo."""
    with TestClient(world.app, base_url=ORIGIN, follow_redirects=False) as c:
        send = c.request

        def request(*args: Any, **kwargs: Any) -> httpx.Response:
            response = send(*args, **kwargs)
            settle(world)
            return response

        c.request = request  # type: ignore[method-assign]
        yield c


@pytest.fixture
def client(world: World) -> Iterator[TestClient]:
    with browser(world) as c:
        yield c


@pytest.fixture
def other(world: World) -> Iterator[TestClient]:
    """Segundo navegador (outro jogador), com cookies próprios."""
    with browser(world) as c:
        yield c


def start_login(client: TestClient) -> dict[str, str]:
    res = client.get("/auth/login")
    assert res.status_code == 303
    query = parse_qs(urlsplit(res.headers["location"]).query)
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [f"{ORIGIN}/auth/callback"]
    assert query["code_challenge_method"] == ["S256"]
    return {"state": query["state"][0], "nonce": query["nonce"][0]}


def login(client: TestClient, google: FakeGoogle, email: str = ADMIN) -> str:
    flow = start_login(client)
    google.claims = {"nonce": flow["nonce"], "email": email}
    res = client.get("/auth/callback", params={"state": flow["state"], "code": "abc"})
    assert res.status_code == 303, res.text
    assert res.headers["location"] == "/"
    status = client.get("/api/status")
    assert status.status_code == 200
    csrf: str = status.json()["csrf"]
    return csrf


def write(csrf: str) -> dict[str, str]:
    return {"Origin": ORIGIN, "X-CSRF-Token": csrf}


def create_instance(
    client: TestClient, csrf: str, username: str = "hunter", password: str = "s3nh@ 'x'"
) -> dict[str, Any]:
    return add_account(client, csrf, username, password)


def add_account(
    client: TestClient, csrf: str, username: str, password: str = "pw"
) -> dict[str, Any]:
    res = client.post(
        "/api/accounts", json={"username": username, "password": password}, headers=write(csrf)
    )
    assert res.status_code == 200, res.text
    body: dict[str, Any] = res.json()
    return body


def accounts_of(body: dict[str, Any]) -> list[tuple[str, str, bool]]:
    return [(a["username"], a["source"], a["active"]) for a in body["slot"]["accounts"]]


def account_id(body: dict[str, Any], username: str) -> str:
    found: str = next(a["id"] for a in body["slot"]["accounts"] if a["username"] == username)
    return found


def active_name(body: dict[str, Any]) -> str | None:
    return next((a["username"] for a in body["slot"]["accounts"] if a["active"]), None)


# --- abertas e login ----------------------------------------------------------------------------


def test_healthz_is_open(client: TestClient) -> None:
    res = client.get("/healthz")
    assert res.status_code == 200
    assert res.json() == {"ok": True, "slots": 0}


def test_index_without_session_is_login_page(client: TestClient) -> None:
    res = client.get("/")
    assert res.status_code == 200
    assert "Entrar com Google" in res.text
    assert "frame-ancestors 'none'" in res.headers["content-security-policy"]


@pytest.mark.parametrize(
    "path",
    ["/api/status", "/api/events", "/api/screenshot", "/vnc/vnc.html", "/vnc/", "/remota"],
)
def test_reads_require_session(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 401


def test_google_login_without_instance_offers_setup(client: TestClient, google: FakeGoogle) -> None:
    login(client, google, PLAYER)
    body = client.get("/api/status").json()
    assert body["email"] == PLAYER
    assert body["slot"] is None
    assert body["capacity"] == {"used": 0, "max": 2}
    assert "desired_on" not in body
    assert "Criar minha instância" in client.get("/").text


@pytest.mark.parametrize(
    ("claims", "code"),
    [
        ({"email": "someone@gmail.com"}, "conta_nao_autorizada"),
        ({"email_verified": False}, "email_nao_verificado"),
        ({"aud": "other-client"}, "login_invalido"),
    ],
)
def test_login_refused(
    client: TestClient, google: FakeGoogle, claims: dict[str, Any], code: str
) -> None:
    flow = start_login(client)
    google.claims = {"nonce": flow["nonce"], **claims}
    res = client.get("/auth/callback", params={"state": flow["state"], "code": "abc"})
    assert res.status_code == 403
    assert SESSION_COOKIE not in res.cookies
    assert client.get("/api/status").status_code == 401


def test_nonce_mismatch_refused(client: TestClient, google: FakeGoogle) -> None:
    flow = start_login(client)
    google.claims = {"nonce": "not-the-flow-nonce"}
    res = client.get("/auth/callback", params={"state": flow["state"], "code": "abc"})
    assert res.status_code == 403


def test_state_is_single_use(client: TestClient, google: FakeGoogle) -> None:
    flow = start_login(client)
    google.claims = {"nonce": flow["nonce"]}
    first = client.get("/auth/callback", params={"state": flow["state"], "code": "abc"})
    assert first.status_code == 303
    again = client.get("/auth/callback", params={"state": flow["state"], "code": "abc"})
    assert again.status_code == 400
    assert google.token_calls == 1


def test_callback_needs_flow_cookie_from_same_browser(
    client: TestClient, google: FakeGoogle
) -> None:
    flow = start_login(client)
    client.cookies.clear()
    res = client.get("/auth/callback", params={"state": flow["state"], "code": "abc"})
    assert res.status_code == 400
    assert google.token_calls == 0


# --- instância do jogador -----------------------------------------------------------------------


def test_writes_need_origin_and_csrf(client: TestClient, google: FakeGoogle) -> None:
    csrf = login(client, google, PLAYER)
    body = {"username": "hunter", "password": "pw"}
    url = "/api/accounts"
    assert client.post(url, json=body, headers={"X-CSRF-Token": csrf}).status_code == 403
    evil = {"Origin": "https://evil.test", "X-CSRF-Token": csrf}
    assert client.post(url, json=body, headers=evil).status_code == 403
    assert client.post(url, json=body, headers=write("x")).status_code == 403
    assert client.get("/api/status").json()["slot"] is None


def test_player_creates_instance_and_turns_it_on(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = login(client, google, PLAYER)
    body = create_instance(client, csrf)
    assert body["slot"]["id"] == 1
    assert accounts_of(body) == [("hunter", "painel", True)]
    assert set(body["slot"]["accounts"][0]) == {"id", "username", "source", "active"}
    assert body["capacity"] == {"used": 1, "max": 2}
    assert body["desired_on"] is False

    on = client.post("/api/power", json={"on": True}, headers=write(csrf))
    assert on.status_code == 200
    assert on.json()["desired_on"] is True
    kinds = [e["kind"] for e in client.get("/api/events").json()["events"]]
    assert kinds[:3] == ["ligado", "conta", "criada"]

    # O supervisor do slot entra com a senha cadastrada.
    runtime = world.slots.for_email(PLAYER)
    assert runtime is not None
    status = runtime.supervisor.status()
    assert status.has_credentials is False  # ainda não rodou nenhum ciclo
    asyncio.run(runtime.supervisor.tick())
    assert runtime.supervisor.status().game_username == "hunter"


def test_password_is_encrypted_and_never_returned(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = login(client, google, PLAYER)
    body = create_instance(client, csrf, password="segredo-do-jogo")
    assert "segredo-do-jogo" not in json.dumps(body)
    stored = (world.registry.slot_dir(1) / "accounts.json").read_text(encoding="utf-8")
    assert "segredo-do-jogo" not in stored
    assert "hunter" in stored


def test_players_are_isolated(
    client: TestClient, other: TestClient, google: FakeGoogle, world: World
) -> None:
    owner_csrf = login(client, google, ADMIN)
    player_csrf = login(other, google, PLAYER)
    create_instance(client, owner_csrf, username="owner-hunter")
    create_instance(other, player_csrf, username="pug")

    assert (
        other.post("/api/power", json={"on": True}, headers=write(player_csrf)).status_code == 200
    )

    owner = client.get("/api/status").json()
    player = other.get("/api/status").json()
    assert (owner["slot"]["id"], active_name(owner), owner["desired_on"]) == (
        1,
        "owner-hunter",
        False,
    )
    assert (player["slot"]["id"], active_name(player), player["desired_on"]) == (
        2,
        "pug",
        True,
    )
    assert [a[0] for a in accounts_of(player)] == ["pug"]  # só o dono vê a conta do arquivo
    owner_events = [e["message"] for e in client.get("/api/events").json()["events"]]
    assert not any("pug" in m for m in owner_events)
    assert not any(e["kind"] == "ligado" for e in client.get("/api/events").json()["events"])


def test_third_player_gets_no_slot(
    client: TestClient, other: TestClient, google: FakeGoogle, world: World
) -> None:
    create_instance(client, login(client, google, ADMIN), username="owner-alt")
    create_instance(other, login(other, google, PLAYER), username="pug")
    with browser(world) as third:
        csrf = login(third, google, THIRD)
        assert third.get("/api/status").json()["capacity"] == {"used": 2, "max": 2}
        res = third.post(
            "/api/accounts",
            json={"username": "third", "password": "pw"},
            headers=write(csrf),
        )
        assert res.status_code == 409
        assert res.json()["detail"] == "sem_vaga"


def test_missing_data_key_creates_nothing(
    client: TestClient, google: FakeGoogle, settings: Settings, world: World
) -> None:
    write_secrets(settings.secrets_file, data_key="")
    csrf = login(client, google, PLAYER)
    res = client.post(
        "/api/accounts", json={"username": "hunter", "password": "pw"}, headers=write(csrf)
    )
    assert res.status_code == 503
    assert res.json()["detail"] == "sem_chave"
    assert world.slots.used == 0


def test_delete_frees_the_slot(client: TestClient, google: FakeGoogle, world: World) -> None:
    csrf = login(client, google, PLAYER)
    create_instance(client, csrf)
    slot_dir = world.registry.slot_dir(1)
    assert slot_dir.exists()
    res = client.delete("/api/slot", headers=write(csrf))
    assert res.status_code == 200
    assert res.json()["slot"] is None
    assert res.json()["capacity"] == {"used": 0, "max": 2}
    assert world.drivers[1].calls[-1] == "close"
    assert not slot_dir.exists()
    assert client.delete("/api/slot", headers=write(csrf)).status_code == 409


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/api/power", {"on": True}),
        ("post", "/api/reload", None),
        ("post", "/api/retry-login", None),
        ("post", "/api/takeover/retake", {}),
        ("post", "/api/takeover/dismiss", None),
    ],
)
def test_actions_without_instance_conflict(
    client: TestClient, google: FakeGoogle, method: str, path: str, body: dict[str, Any] | None
) -> None:
    csrf = login(client, google, PLAYER)
    res = getattr(client, method)(path, json=body, headers=write(csrf))
    assert res.status_code == 409
    assert res.json()["detail"] == "sem_instancia"
    assert client.get("/api/screenshot").status_code == 409
    assert client.get("/vnc/").status_code == 409
    assert client.get("/api/events").json() == {"events": []}


@pytest.mark.parametrize(
    "body",
    [
        {"username": "dois nomes", "password": "pw"},
        {"username": "ab", "password": "pw"},
        {"username": "hunter", "password": "linha\nquebrada"},
        {"username": "hunter", "password": ""},
        {"username": "hunter", "password": "x" * 129},
    ],
)
def test_credentials_are_validated(
    client: TestClient, google: FakeGoogle, body: dict[str, str]
) -> None:
    csrf = login(client, google, PLAYER)
    res = client.post("/api/accounts", json=body, headers=write(csrf))
    assert res.status_code == 422


# --- contas do jogo -----------------------------------------------------------------------------


def test_player_registers_accounts_and_switches(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = login(client, google, PLAYER)
    create_instance(client, csrf, username="pug", password="pw-pug")
    body = add_account(client, csrf, "alt", "pw-alt")
    assert accounts_of(body) == [("pug", "painel", True), ("alt", "painel", False)]
    assert "pw-alt" not in json.dumps(body)
    alt = account_id(body, "alt")

    assert client.post("/api/power", json={"on": True}, headers=write(csrf)).status_code == 200
    driver = world.drivers[1]
    driver.calls.clear()

    res = client.post(f"/api/accounts/{alt}/activate", headers=write(csrf))
    assert res.status_code == 200, res.text
    switched = res.json()
    assert accounts_of(switched) == [("pug", "painel", False), ("alt", "painel", True)]
    assert switched["desired_on"] is True  # a chave fica como estava
    assert driver.calls == ["forget"]  # navegador fechado e perfil (token) apagado
    messages = [e["message"] for e in client.get("/api/events").json()["events"]]
    assert messages[0] == "Conta ativa agora: alt"

    runtime = world.slots.for_email(PLAYER)
    assert runtime is not None
    asyncio.run(runtime.supervisor.tick())
    assert runtime.supervisor.status().game_username == "alt"
    assert driver.calls[-1] == "launch"  # ligada: reabre já na conta nova

    # Ativar a que já está ativa não fecha nada.
    driver.calls.clear()
    assert client.post(f"/api/accounts/{alt}/activate", headers=write(csrf)).status_code == 200
    assert driver.calls == []


def test_saving_a_listed_hunter_changes_its_password(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = login(client, google, PLAYER)
    create_instance(client, csrf, username="pug", password="velha")
    body = add_account(client, csrf, "PUG", "nova")
    assert accounts_of(body) == [("PUG", "painel", True)]
    book = AccountStore(world.registry).load(1)
    assert decrypt_password(book.accounts[0], DATA_KEY) == "nova"
    messages = [e["message"] for e in client.get("/api/events").json()["events"]]
    assert messages[0] == "Conta PUG com senha nova"


def test_owner_sees_the_file_account_and_players_cannot_take_it(
    client: TestClient, other: TestClient, google: FakeGoogle, world: World
) -> None:
    owner_csrf = login(client, google, ADMIN)
    body = create_instance(client, owner_csrf, username="owner-alt")
    # Criar a instância ativa a conta digitada; a do arquivo fica na lista, primeiro.
    assert accounts_of(body) == [
        ("owner-hunter", "servidor", False),
        ("owner-alt", "painel", True),
    ]
    res = client.post("/api/accounts/servidor/activate", headers=write(owner_csrf))
    assert res.status_code == 200
    assert accounts_of(res.json()) == [
        ("owner-hunter", "servidor", True),
        ("owner-alt", "painel", False),
    ]

    player_csrf = login(other, google, PLAYER)
    refused = other.post(
        "/api/accounts",
        json={"username": "Owner-Hunter", "password": "x"},
        headers=write(player_csrf),
    )
    assert (refused.status_code, refused.json()["detail"]) == (409, "conta_em_uso")
    create_instance(other, player_csrf, username="pug")
    server = other.post("/api/accounts/servidor/activate", headers=write(player_csrf))
    assert server.status_code == 404  # a conta do arquivo não existe para o jogador


def test_same_account_is_active_in_one_slot_only(
    client: TestClient, other: TestClient, google: FakeGoogle, world: World
) -> None:
    owner_csrf = login(client, google, ADMIN)
    player_csrf = login(other, google, PLAYER)
    create_instance(client, owner_csrf, username="Shared")

    # Criar a instância com a conta ativa da outra vaga: recusa sem ocupar vaga.
    res = other.post(
        "/api/accounts", json={"username": "shared", "password": "pw"}, headers=write(player_csrf)
    )
    assert (res.status_code, res.json()["detail"]) == (409, "conta_em_uso")
    assert other.get("/api/status").json()["slot"] is None
    assert world.registry.by_email(PLAYER) is None

    # Cadastrar pode; ativar não.
    create_instance(other, player_csrf, username="pug")
    body = add_account(other, player_csrf, "SHARED")
    assert accounts_of(body) == [("pug", "painel", True), ("SHARED", "painel", False)]
    shared = account_id(body, "SHARED")
    refused = other.post(f"/api/accounts/{shared}/activate", headers=write(player_csrf))
    assert (refused.status_code, refused.json()["detail"]) == (409, "conta_em_uso")
    assert world.drivers[2].calls == []  # nada fechado

    # O dono troca de conta; aí a compartilhada fica livre.
    client.post("/api/accounts/servidor/activate", headers=write(owner_csrf))
    ok = other.post(f"/api/accounts/{shared}/activate", headers=write(player_csrf))
    assert ok.status_code == 200
    assert active_name(ok.json()) == "SHARED"
    back = client.post(
        f"/api/accounts/{account_id(client.get('/api/status').json(), 'Shared')}/activate",
        headers=write(owner_csrf),
    )
    assert (back.status_code, back.json()["detail"]) == (409, "conta_em_uso")


def test_account_removal_rules(client: TestClient, google: FakeGoogle) -> None:
    csrf = login(client, google, ADMIN)
    create_instance(client, csrf, username="owner-alt")
    body = add_account(client, csrf, "outra")
    alt, outra = account_id(body, "owner-alt"), account_id(body, "outra")
    for target, code, detail in [
        (alt, 409, "conta_ativa"),
        ("servidor", 409, "conta_do_servidor"),
        ("0123456789ab", 404, "conta_nao_encontrada"),
    ]:
        res = client.delete(f"/api/accounts/{target}", headers=write(csrf))
        assert (res.status_code, res.json()["detail"]) == (code, detail)
    assert client.delete("/api/accounts/NAO-E-ID", headers=write(csrf)).status_code == 422
    res = client.delete(f"/api/accounts/{outra}", headers=write(csrf))
    assert res.status_code == 200
    assert [a[0] for a in accounts_of(res.json())] == ["owner-hunter", "owner-alt"]
    messages = [e["message"] for e in client.get("/api/events").json()["events"]]
    assert messages[0] == "Conta outra removida"


def test_account_ids_are_scoped_to_the_session(
    client: TestClient, other: TestClient, google: FakeGoogle
) -> None:
    owner_csrf = login(client, google, ADMIN)
    create_instance(client, owner_csrf, username="owner-alt")
    extra = account_id(add_account(client, owner_csrf, "owner-extra"), "owner-extra")
    player_csrf = login(other, google, PLAYER)
    create_instance(other, player_csrf, username="pug")

    assert (
        other.post(f"/api/accounts/{extra}/activate", headers=write(player_csrf)).status_code == 404
    )
    assert other.delete(f"/api/accounts/{extra}", headers=write(player_csrf)).status_code == 404
    owner = client.get("/api/status").json()
    assert [a[0] for a in accounts_of(owner)] == ["owner-hunter", "owner-alt", "owner-extra"]


def test_failed_switch_keeps_the_account(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = login(client, google, PLAYER)
    create_instance(client, csrf, username="pug")
    alt = account_id(add_account(client, csrf, "alt"), "alt")

    async def broken() -> None:
        raise OSError("profile busy")

    world.drivers[1].forget_session = broken  # type: ignore[method-assign]
    res = client.post(f"/api/accounts/{alt}/activate", headers=write(csrf))
    assert (res.status_code, res.json()["detail"]) == (503, "troca_falhou")
    assert active_name(client.get("/api/status").json()) == "pug"
    events = client.get("/api/events").json()["events"]
    assert (events[0]["kind"], events[0]["message"]) == (
        "erro",
        "Troca para alt falhou: a conta anterior continua",
    )


# --- o dono assumiu o jogo: "keeper assume" por 5 min ----------------------------------------

TAKEOVER_LINK = re.compile(r"https://leveling\.test/retomar/([A-Za-z0-9_-]{20,64})")


def take_over(client: TestClient, google: FakeGoogle, world: World, panel_open: bool) -> str:
    """O jogador liga, o keeper chega a jogar e a sessão cai com "Sessão expirada" (o dono
    entrando no jogo em outro aparelho). `panel_open`: o painel consultou o status há pouco."""
    csrf = login(client, google, PLAYER)
    create_instance(client, csrf, username="pug")
    assert client.post("/api/power", json={"on": True}, headers=write(csrf)).status_code == 200
    runtime = world.slots.for_email(PLAYER)
    assert runtime is not None
    driver = world.drivers[1]
    if not panel_open:
        world.monotonic.now += 60  # o último status do painel ficou para trás

    async def play_then_lose() -> None:
        await runtime.supervisor.tick()  # abre
        driver.obs = Observation(Screen.GAME, signal_age=1.0, screen_age=600.0)
        await runtime.supervisor.tick()
        driver.obs = Observation(
            Screen.BLOCK, block_kind=BlockKind.RELOGIN, block_text="Sessão expirada"
        )
        await runtime.supervisor.tick()
        await world.takeover.drain()

    asyncio.run(play_then_lose())
    return csrf


def test_takeover_with_panel_open_shows_the_modal_only(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    take_over(client, google, world, panel_open=True)
    body = client.get("/api/status").json()
    assert (body["desired_on"], body["phase"], body["off_reason"]) == (
        False,
        "assumido",
        "assumido",
    )
    assert 0 < body["takeover"]["left"] <= OFFER_SECONDS
    assert world.messenger.sent == []
    assert world.drivers[1].logins == []


def test_takeover_with_panel_closed_sends_the_link(
    client: TestClient, google: FakeGoogle, world: World, settings: Settings
) -> None:
    settings.phone_map[PLAYER] = "5512988887777"
    take_over(client, google, world, panel_open=False)
    [(phone, text)] = world.messenger.sent
    assert phone == "5512988887777"
    assert "Você assumiu o controle do jogo" in text and "ignore esta mensagem" in text
    found = TAKEOVER_LINK.search(text)
    assert found is not None
    token = found.group(1)
    events = [e["message"] for e in client.get("/api/events").json()["events"]]
    assert any("link 'keeper assume' enviado no WhatsApp" in m for m in events)

    # O link leva à página, que confere a oferta com a sessão do dono.
    page = client.get(f"/retomar/{token}")
    assert page.status_code == 200 and "/static/retomar.js" in page.text
    assert client.get(f"/api/takeover/link/{token}").json()["expires_at"].endswith("Z")


def test_retake_from_the_link_turns_the_keeper_on(
    client: TestClient, google: FakeGoogle, world: World, settings: Settings, other: TestClient
) -> None:
    settings.phone_map[PLAYER] = "5512988887777"
    csrf = take_over(client, google, world, panel_open=False)
    found = TAKEOVER_LINK.search(world.messenger.sent[0][1])
    assert found is not None
    token = found.group(1)
    # Outra conta com o link encaminhado não religa nada.
    other_csrf = login(other, google, ADMIN)
    assert other.get(f"/api/takeover/link/{token}").json()["detail"] == "outra_conta"
    res = other.post("/api/takeover/retake", json={"token": token}, headers=write(other_csrf))
    assert res.status_code == 409  # sem instância própria
    res = client.post("/api/takeover/retake", json={"token": token}, headers=write(csrf))
    assert res.status_code == 200
    body = res.json()
    assert (body["desired_on"], body["takeover"]) == (True, None)
    again = client.post("/api/takeover/retake", json={"token": token}, headers=write(csrf))
    assert (again.status_code, again.json()["detail"]) == (404, "oferta_expirada")


def test_retake_from_the_panel_and_expiry(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = take_over(client, google, world, panel_open=True)
    world.clock.now += OFFER_SECONDS + 1  # ninguém clicou: o aviso some, o keeper fica desligado
    body = client.get("/api/status").json()
    assert (body["desired_on"], body["takeover"]) == (False, None)
    res = client.post("/api/takeover/retake", json={}, headers=write(csrf))
    assert (res.status_code, res.json()["detail"]) == (404, "oferta_expirada")
    assert world.drivers[1].logins == []


def test_panel_retake_within_the_window(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = take_over(client, google, world, panel_open=True)
    res = client.post("/api/takeover/retake", json={}, headers=write(csrf))
    assert res.status_code == 200
    assert res.json()["desired_on"] is True
    events = [e["message"] for e in client.get("/api/events").json()["events"]]
    assert "Keeper assume de novo: pedido pelo dono" in events


def test_dismiss_and_manual_power_close_the_offer(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = take_over(client, google, world, panel_open=True)
    res = client.post("/api/takeover/dismiss", headers=write(csrf))
    assert (res.status_code, res.json()["takeover"], res.json()["desired_on"]) == (200, None, False)
    # Uma nova saída abre outra oferta; ligar pela chave também a encerra.
    runtime = world.slots.for_email(PLAYER)
    assert runtime is not None
    asyncio.run(world.takeover.on_takeover(runtime.record.id, "teste"))
    assert client.get("/api/status").json()["takeover"] is not None
    on = client.post("/api/power", json={"on": True}, headers=write(csrf))
    assert on.json()["takeover"] is None


def test_account_routes_without_instance(client: TestClient, google: FakeGoogle) -> None:
    csrf = login(client, google, PLAYER)
    res = client.post("/api/accounts/0123456789ab/activate", headers=write(csrf))
    assert (res.status_code, res.json()["detail"]) == (409, "sem_instancia")
    res = client.delete("/api/accounts/0123456789ab", headers=write(csrf))
    assert (res.status_code, res.json()["detail"]) == (409, "sem_instancia")


# --- demais rotas -------------------------------------------------------------------------------


def test_reload_when_off_conflicts(client: TestClient, google: FakeGoogle) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    res = client.post("/api/reload", headers=write(csrf))
    assert res.status_code == 409


def test_events_limit_is_bounded(client: TestClient, google: FakeGoogle) -> None:
    login(client, google)
    assert client.get("/api/events", params={"limit": 1000}).status_code == 422


def test_screenshot_without_browser(client: TestClient, google: FakeGoogle) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    assert client.get("/api/screenshot").status_code == 409
    assert client.get("/api/screenshot").status_code == 429  # 1 a cada 2 s


@dataclass
class FakeBrain:
    asked: list[str] = field(default_factory=list)
    decided: list[tuple[str, int]] = field(default_factory=list)
    resets: int = 0

    async def ask(self, question: str) -> None:
        self.asked.append(question)

    async def approve(self, call_id: int) -> str | None:
        self.decided.append(("aplicar", call_id))
        return None if call_id == 7 else "conselho não está mais esperando"

    async def reject(self, call_id: int) -> str | None:
        self.decided.append(("recusar", call_id))
        return None

    async def reset(self) -> int:
        self.resets += 1
        return 2


NO_FLAGS = {"market": False, "dungeons": False, "gold_profit": False, "brain": False,
            "brain_auto": False}  # fmt: skip


@dataclass
class FakeMarket:
    closed: bool = False
    stopped: bool = False
    flags: dict[str, bool] = field(default_factory=lambda: dict(NO_FLAGS))
    brain: FakeBrain | None = None
    has_market: bool = True
    busy: int | None = None  # instância com a vez das masmorras
    keeper_off: bool = False  # keeper desligado: rotina não liga (02/12)
    mine_refusal: str | None = None  # motivo do "Minerar agora" recusado
    mined_now: int = 0
    throne_refusal: str | None = None  # motivo do "Lutar agora" recusado
    fought_now: int = 0
    # A chave do bilhete que o herói está jogando (19/12): desligá-la pede a confirmação.
    mine_live: str | None = None
    leave_confirmed: int = 0
    # Cartas com o herói na mina ou numa masmorra (20/12): o motivo da recusa.
    cards_refusal: str | None = None

    def cpu_tier(self) -> str | None:
        return "rotina" if self.flags["market"] else None

    def status(self) -> dict[str, Any]:
        return {"mode": "live", "state": "ativo", "plan": [{"kind": "postar"}],
                "flags": dict(self.flags)}  # fmt: skip

    def ledger_report(self) -> dict[str, Any]:
        return {"lots": [{"id": 1, "diamonds": 50}], "decisions": []}

    async def set_flags(
        self,
        market: bool | None,
        dungeons: bool | None,
        gold_profit: bool | None = None,
        brain: bool | None = None,
        brain_auto: bool | None = None,
        mine: bool | None = None,
        mine_hour: int | None = None,
        mine_blue: bool | None = None,
        mine_prio: list[str] | None = None,
        mine_gold: bool | None = None,
        mine_gold_count: int | None = None,
        mine_gold_portal: str | None = None,
        mine_hostile: bool | None = None,
        mine_boss: bool | None = None,
        confirm_leave: bool = False,
        cards: bool | None = None,
        cards_target: str | None = None,
        materials: bool | None = None,
        throne: bool | None = None,
        throne_trick: bool | None = None,
        throne_talent: int | None = None,
        hunt_talent: int | None = None,
        status_slot: int | None = None,
        light_draw: bool | None = None,
    ) -> None:
        if cards is True and self.cards_refusal is not None:
            raise CardsBusy(self.cards_refusal)
        offs = {"mine": mine, "mine_blue": mine_blue, "mine_gold": mine_gold}
        if self.mine_live is not None and offs.get(self.mine_live) is False:
            if not confirm_leave:
                raise MineLeaveAsk("azul", 42)
            self.leave_confirmed += 1
        if mine is not None:
            self.flags["mine"] = mine
        if mine_hour is not None:
            self.flags["mine_hour"] = mine_hour  # type: ignore[assignment]
        if mine_blue is not None:
            self.flags["mine_blue"] = mine_blue
        if mine_prio is not None:
            self.flags["mine_prio"] = mine_prio  # type: ignore[assignment]
        for key, value in (("mine_gold", mine_gold), ("mine_gold_count", mine_gold_count),
                           ("mine_gold_portal", mine_gold_portal),
                           ("mine_hostile", mine_hostile), ("mine_boss", mine_boss),
                           ("cards", cards), ("cards_target", cards_target),
                           ("throne", throne), ("throne_trick", throne_trick),
                           ("throne_talent", throne_talent), ("hunt_talent", hunt_talent),
                           ("status_slot", status_slot),
                           ("light_draw", light_draw)):  # fmt: skip
            if value is not None:
                self.flags[key] = value  # type: ignore[assignment]
        if not self.has_market and any(
            v is not None for v in (market, gold_profit, brain, brain_auto, materials)
        ):
            raise RoutineUnavailable
        if self.keeper_off and any(v is True for v in (market, dungeons, brain, brain_auto)):
            raise KeeperOff
        if dungeons and self.busy is not None:
            raise DungeonBusy(self.busy)
        for key, value in (("market", market), ("dungeons", dungeons),
                           ("gold_profit", gold_profit), ("brain", brain),
                           ("brain_auto", brain_auto), ("materials", materials)):  # fmt: skip
            if value is not None:
                self.flags[key] = value

    async def mine_now(self) -> None:
        if self.keeper_off:
            raise KeeperOff
        if self.mine_refusal is not None:
            raise MineRefused(self.mine_refusal)
        self.mined_now += 1

    async def throne_now(self) -> None:
        if self.keeper_off:
            raise KeeperOff
        if self.throne_refusal is not None:
            raise ThroneRefused(self.throne_refusal)
        self.fought_now += 1

    async def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


def test_market_card_only_for_the_slot_that_has_it(
    client: TestClient, other: TestClient, google: FakeGoogle, world: World
) -> None:
    assert client.get("/api/market").status_code == 401
    csrf = login(client, google)
    create_instance(client, csrf)
    assert client.get("/api/market").json()["detail"] == "sem_mercado"
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    runtime.market = FakeMarket()
    body = client.get("/api/market").json()
    assert body["state"] == "ativo" and body["lots"] == [{"id": 1, "diamonds": 50}]
    # Outro jogador não alcança o mercado do dono: o slot sai da sessão dele.
    other_csrf = login(other, google, PLAYER)
    create_instance(other, other_csrf, username="outro")
    assert other.get("/api/market").status_code == 404


def test_routine_flags_are_set_by_the_owner_only(
    client: TestClient, other: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    payload = {"dungeons": True}
    # Sem o slot com mercado: 404; sem CSRF: recusado antes de tocar em nada.
    assert client.post("/api/routines", json=payload, headers=write(csrf)).status_code == 404
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    runtime.market = market
    assert client.post("/api/routines", json=payload).status_code in (401, 403)
    res = client.post("/api/routines", json=payload, headers=write(csrf))
    assert res.status_code == 200
    assert res.json()["flags"] == {**NO_FLAGS, "dungeons": True}
    res = client.post("/api/routines", json={"market": True}, headers=write(csrf))
    assert res.json()["flags"] == {**NO_FLAGS, "market": True, "dungeons": True}
    res = client.post("/api/routines", json={"gold_profit": True}, headers=write(csrf))
    assert res.json()["flags"] == {**NO_FLAGS, "market": True, "dungeons": True,
                                   "gold_profit": True}  # fmt: skip
    res = client.post("/api/routines", json={"brain": True}, headers=write(csrf))
    assert res.json()["flags"]["brain"] is True and res.json()["flags"]["brain_auto"] is False
    bad = client.post("/api/routines", json={"market": "talvez"}, headers=write(csrf))
    assert bad.status_code == 422
    # Outro jogador não liga as rotinas do dono.
    other_csrf = login(other, google, PLAYER)
    create_instance(other, other_csrf, username="outro")
    res = other.post("/api/routines", json={"market": False}, headers=write(other_csrf))
    assert res.status_code == 404
    assert market.flags["market"] is True


def test_keys_and_stones_switch_and_cards_refused_with_the_hero_busy(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    runtime.market = market
    res = client.post("/api/routines", json={"materials": True}, headers=write(csrf))
    assert res.status_code == 200 and res.json()["flags"]["materials"] is True
    # Cartas com o herói na mina (20/12): 409 com o motivo, nada muda.
    market.cards_refusal = "o herói está na mina"
    res = client.post("/api/routines", json={"cards": True}, headers=write(csrf))
    assert res.status_code == 409
    assert res.json() == {"detail": "cartas_ocupado", "reason": "o herói está na mina"}
    assert "cards" not in market.flags
    # Vaga sem mercado: a chave de chaves e pedras não existe lá.
    market.has_market = False
    res = client.post("/api/routines", json={"materials": False}, headers=write(csrf))
    assert res.status_code == 404


def test_red_mine_switch_and_hour(client: TestClient, google: FakeGoogle, world: World) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    runtime.market = market
    res = client.post("/api/routines", json={"mine": True, "mine_hour": 3}, headers=write(csrf))
    assert res.status_code == 200
    assert res.json()["flags"]["mine"] is True and res.json()["flags"]["mine_hour"] == 3
    # Hora fora de 0 a 23: recusada antes de chegar na rotina.
    bad = client.post("/api/routines", json={"mine_hour": 24}, headers=write(csrf))
    assert bad.status_code == 422 and market.flags["mine_hour"] == 3


def test_switching_off_the_ticket_in_progress_asks_first(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    # Dono, 19/12: "O keeper nunca sai de uma mineração. Se a flag for desligada durante a
    # mineração. Exigir confirmação no keeper e avisar que vai perder x tempo de mineração".
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    market.flags["mine_blue"] = True
    market.mine_live = "mine_blue"
    runtime.market = market
    res = client.post("/api/routines", json={"mine_blue": False}, headers=write(csrf))
    assert res.status_code == 409
    assert res.json() == {"detail": "mina_em_andamento", "portal": "azul", "minutes": 42}
    assert market.flags["mine_blue"] is True and market.leave_confirmed == 0
    # A outra chave da mina não é a do bilhete: desliga sem perguntar.
    res = client.post("/api/routines", json={"mine": False}, headers=write(csrf))
    assert res.status_code == 200
    # Confirmado no painel.
    res = client.post("/api/routines", json={"mine_blue": False, "confirm_leave": True},
                      headers=write(csrf))  # fmt: skip
    assert res.status_code == 200 and market.flags["mine_blue"] is False
    assert market.leave_confirmed == 1


def test_mine_now_from_the_hour_dropdown(
    client: TestClient, other: TestClient, google: FakeGoogle, world: World
) -> None:
    # Dono, 14/12: "coloca uma opção no dropdown de 'minerar agora'".
    csrf = login(client, google)
    create_instance(client, csrf)
    assert client.post("/api/mine/now", headers=write(csrf)).status_code == 404
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    runtime.market = market
    assert client.post("/api/mine/now").status_code in (401, 403)
    assert market.mined_now == 0
    res = client.post("/api/mine/now", headers=write(csrf))
    assert res.status_code == 200 and market.mined_now == 1
    assert res.json()["state"] == "ativo"
    # Recusado pela rotina: o motivo vai para o painel.
    market.mine_refusal = "keeper não está jogando (assumido)"
    res = client.post("/api/mine/now", headers=write(csrf))
    assert res.status_code == 409
    assert res.json() == {"detail": "mina_agora_recusada",
                          "reason": "keeper não está jogando (assumido)"}  # fmt: skip
    market.keeper_off = True
    res = client.post("/api/mine/now", headers=write(csrf))
    assert res.status_code == 409 and res.json()["detail"] == "keeper_desligado"
    # Outro jogador só alcança o slot dele.
    other_csrf = login(other, google, PLAYER)
    create_instance(other, other_csrf, username="outro")
    assert other.post("/api/mine/now", headers=write(other_csrf)).status_code == 404
    assert market.mined_now == 1


def test_blue_mine_switch_and_the_ore_priority(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    runtime.market = market
    body = {"mine_blue": True, "mine_prio": ["lunar", "ambar"]}
    res = client.post("/api/routines", json=body, headers=write(csrf))
    assert res.status_code == 200
    flags = res.json()["flags"]
    assert flags["mine_blue"] is True and flags["mine_prio"] == ["lunar", "ambar"]
    # Nenhum minério ou um que não existe: recusado antes de chegar na rotina.
    for ores in ([], ["ouro"]):
        bad = client.post("/api/routines", json={"mine_prio": ores}, headers=write(csrf))
        assert bad.status_code == 422 and market.flags["mine_prio"] == ["lunar", "ambar"]


def test_gold_mine_switch_count_and_portal(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    # 17/12: a chave do dourado, quantos por dia (1 a 10) e em qual portal.
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    runtime.market = market
    body = {"mine_gold": True, "mine_gold_count": 2, "mine_gold_portal": "red"}
    res = client.post("/api/routines", json=body, headers=write(csrf))
    assert res.status_code == 200
    flags = res.json()["flags"]
    assert flags["mine_gold"] is True and flags["mine_gold_count"] == 2
    assert flags["mine_gold_portal"] == "red"
    for bad_body in ({"mine_gold_count": 0}, {"mine_gold_count": 11},
                     {"mine_gold_portal": "gold"}):  # fmt: skip
        bad = client.post("/api/routines", json=bad_body, headers=write(csrf))
        assert bad.status_code == 422 and market.flags["mine_gold_count"] == 2


def test_routines_switch_the_red_mine_mode(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    # Dono, 18/12: "vamos sempre pacifico. ou coloque toogle pra isso tbm".
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    runtime.market = market
    res = client.post("/api/routines", json={"mine_hostile": True}, headers=write(csrf))
    assert res.status_code == 200 and res.json()["flags"]["mine_hostile"] is True
    bad = client.post("/api/routines", json={"mine_hostile": "sim"}, headers=write(csrf))
    assert bad.status_code == 422 and market.flags["mine_hostile"] is True


def test_routines_switch_the_fornalha_fight(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    # Dono, 19/12: "quando o banner dela aparecer, vamos segui-la".
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    runtime.market = market
    res = client.post("/api/routines", json={"mine_boss": True}, headers=write(csrf))
    assert res.status_code == 200 and res.json()["flags"]["mine_boss"] is True
    bad = client.post("/api/routines", json={"mine_boss": "sim"}, headers=write(csrf))
    assert bad.status_code == 422 and market.flags["mine_boss"] is True


def test_routines_switch_the_cards_and_choose_the_shadow(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    # Dono, 20/12: "uma toogle que faz o keeper a upar a carta de ataque mais 'proxima'" e "precisa
    # ter uma caixa pra selecionar qual das sombras/cartas upar".
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    runtime.market = market
    res = client.post("/api/routines", json={"cards": True, "cards_target": "Formiga-Soldado"},
                      headers=write(csrf))  # fmt: skip
    assert res.status_code == 200
    assert market.flags["cards"] is True and market.flags["cards_target"] == "Formiga-Soldado"
    res = client.post("/api/routines", json={"cards_target": ""}, headers=write(csrf))
    assert res.status_code == 200 and market.flags["cards_target"] == ""
    bad = client.post("/api/routines", json={"cards_target": "x" * 61}, headers=write(csrf))
    assert bad.status_code == 422 and market.flags["cards_target"] == ""


def test_routines_do_not_switch_on_with_the_keeper_off(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    # Dono, 02/12: desligou o keeper, tudo desliga junto; religar rotina pede o keeper ligado.
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket(keeper_off=True)
    runtime.market = market
    res = client.post("/api/routines", json={"market": True}, headers=write(csrf))
    assert res.status_code == 409 and res.json() == {"detail": "keeper_desligado"}
    assert market.flags == NO_FLAGS
    # A moeda do lucro e o desligar valem com o keeper desligado.
    res = client.post("/api/routines", json={"gold_profit": True, "market": False},
                      headers=write(csrf))  # fmt: skip
    assert res.status_code == 200 and res.json()["flags"]["gold_profit"] is True


def test_dungeon_switch_answers_whose_turn_it_is(
    client: TestClient, other: TestClient, google: FakeGoogle, world: World
) -> None:
    # Vaga de outro jogador (sem mercado, 01/12): só a chave de masmorras, uma vaga por vez.
    login(client, google)
    other_csrf = login(other, google, PLAYER)
    create_instance(other, other_csrf, username="outro")
    runtime = world.slots.for_email(PLAYER)
    assert runtime is not None
    market = FakeMarket(has_market=False, busy=1)
    runtime.market = market
    res = other.post("/api/routines", json={"dungeons": True}, headers=write(other_csrf))
    assert res.status_code == 409
    assert res.json() == {"detail": "masmorra_em_uso", "instance": 1}
    assert market.flags["dungeons"] is False
    res = other.post("/api/routines", json={"market": True}, headers=write(other_csrf))
    assert res.status_code == 404 and res.json()["detail"] == "sem_mercado"
    market.busy = None
    res = other.post("/api/routines", json={"dungeons": True}, headers=write(other_csrf))
    assert res.status_code == 200 and res.json()["flags"]["dungeons"] is True


def test_brain_endpoints_need_the_owner_and_report_conflicts(
    client: TestClient, other: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    runtime.market = FakeMarket()  # mercado sem cérebro: 404
    ask = {"question": "Por que parou de comprar?"}
    assert client.post("/api/brain/ask", json=ask, headers=write(csrf)).status_code == 404
    brain = FakeBrain()
    runtime.market = FakeMarket(brain=brain)
    assert client.post("/api/brain/ask", json=ask).status_code in (401, 403)
    assert client.post("/api/brain/ask", json=ask, headers=write(csrf)).status_code == 202
    assert brain.asked == ["Por que parou de comprar?"]
    too_long = {"question": "x" * 501}
    assert client.post("/api/brain/ask", json=too_long, headers=write(csrf)).status_code == 422
    empty = {"question": ""}
    assert client.post("/api/brain/ask", json=empty, headers=write(csrf)).status_code == 422
    assert client.post("/api/brain/advice/7/approve", headers=write(csrf)).status_code == 200
    stale = client.post("/api/brain/advice/8/approve", headers=write(csrf))
    assert stale.status_code == 409
    assert stale.json()["detail"] == "conselho não está mais esperando"
    assert client.post("/api/brain/advice/9/reject", headers=write(csrf)).status_code == 200
    assert brain.decided == [("aplicar", 7), ("aplicar", 8), ("recusar", 9)]
    res = client.post("/api/brain/reset", headers=write(csrf))
    assert res.status_code == 200 and res.json() == {"ended": 2} and brain.resets == 1
    # Outro jogador não fala com o cérebro do dono.
    other_csrf = login(other, google, PLAYER)
    create_instance(other, other_csrf, username="outro")
    assert other.post("/api/brain/reset", headers=write(other_csrf)).status_code == 404
    assert brain.resets == 1


def test_logout_ends_session(client: TestClient, google: FakeGoogle) -> None:
    csrf = login(client, google)
    res = client.post("/auth/logout", headers=write(csrf))
    assert res.status_code == 204
    assert client.get("/api/status").status_code == 401


def test_session_survives_restart(
    settings: Settings, client: TestClient, google: FakeGoogle
) -> None:
    login(client, google)
    token = client.cookies.get(SESSION_COOKIE)
    fresh = AuthService(settings, OidcClient(settings))
    asyncio.run(fresh.load())
    assert fresh.session_for(token) is not None
    stored = json.loads((settings.data_dir / "sessions.json").read_text(encoding="utf-8"))
    assert token not in json.dumps(stored)  # só o hash vai para o disco


def test_novnc_files_are_served_inside_the_folder_only(
    client: TestClient, google: FakeGoogle
) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    assert client.get("/vnc/vnc.html").text == "<html>novnc</html>"
    assert client.get("/vnc/../outside.txt").status_code == 404
    assert client.get("/vnc/%2e%2e/outside.txt").status_code == 404
    home = client.get("/vnc/")
    assert (home.status_code, home.headers["location"]) == (303, "/remota")
    stock = client.get("/vnc/padrao")
    assert stock.status_code == 303
    assert "path=vnc%2Fws" in stock.headers["location"]


def test_remote_screen_page(client: TestClient, google: FakeGoogle) -> None:
    csrf = login(client, google, PLAYER)
    # Sem instância a página manda de volta ao painel em vez de dar erro.
    res = client.get("/remota")
    assert (res.status_code, res.headers["location"]) == (303, "/")
    create_instance(client, csrf)
    res = client.get("/remota")
    assert res.status_code == 200
    assert "/static/remota.js" in res.text
    assert "frame-ancestors 'none'" in res.headers["content-security-policy"]
    assert res.headers["cache-control"] == "no-store"
    assert client.get("/api/status").json()["vnc_url"] == "/remota"
    for name, kind in (("remota.js", "text/javascript"), ("remota.css", "text/css")):
        static = client.get(f"/static/{name}")
        assert static.status_code == 200
        assert static.headers["content-type"].startswith(kind)
    assert "/vnc/core/rfb.js" in client.get("/static/remota.js").text


def test_vnc_socket_needs_session(client: TestClient) -> None:
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        client.websocket_connect("/vnc/ws", headers={"Origin": ORIGIN}),
    ):
        pass
    assert exc.value.code == 1008


def test_vnc_socket_needs_an_instance(client: TestClient, google: FakeGoogle) -> None:
    login(client, google, PLAYER)
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        client.websocket_connect("/vnc/ws", headers={"Origin": ORIGIN}),
    ):
        pass
    assert exc.value.code == 1008


def test_vnc_socket_rejects_foreign_origin(client: TestClient, google: FakeGoogle) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        client.websocket_connect("/vnc/ws", headers={"Origin": "https://evil.test"}),
    ):
        pass
    assert exc.value.code == 1008


def test_the_light_drawing_switch(client: TestClient, google: FakeGoogle, world: World) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = runtime.market = FakeMarket()
    res = client.post("/api/routines", json={"light_draw": True}, headers=write(csrf))
    assert res.status_code == 200 and market.flags["light_draw"] is True
    bad = client.post("/api/routines", json={"light_draw": "sim"}, headers=write(csrf))
    assert bad.status_code == 422 and market.flags["light_draw"] is True


def test_the_throne_switches_and_the_fight_now(
    client: TestClient, google: FakeGoogle, world: World
) -> None:
    csrf = login(client, google)
    create_instance(client, csrf)
    assert client.post("/api/throne/now", headers=write(csrf)).status_code == 404
    runtime = world.slots.for_email(ADMIN)
    assert runtime is not None
    market = FakeMarket()
    runtime.market = market
    body = {"throne": True, "throne_trick": False, "throne_talent": 2, "hunt_talent": 1,
            "status_slot": 0}  # fmt: skip
    res = client.post("/api/routines", json=body, headers=write(csrf))
    assert res.status_code == 200
    assert {k: market.flags[k] for k in body} == body
    # Só 1, 2 ou 0 (não trocar).
    bad = client.post("/api/routines", json={"throne_talent": 3}, headers=write(csrf))
    assert bad.status_code == 422
    assert client.post("/api/throne/now").status_code in (401, 403)
    assert client.post("/api/throne/now", headers=write(csrf)).status_code == 200
    assert market.fought_now == 1
    market.throne_refusal = "o prêmio de hoje já foi; renova à meia-noite"
    res = client.post("/api/throne/now", headers=write(csrf))
    assert res.status_code == 409
    assert res.json() == {"detail": "trono_agora_recusado", "reason": market.throne_refusal}
    market.keeper_off = True
    res = client.post("/api/throne/now", headers=write(csrf))
    assert res.status_code == 409 and res.json()["detail"] == "keeper_desligado"
