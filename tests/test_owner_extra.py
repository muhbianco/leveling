"""A 2ª conta do dono no mesmo login (OWNER_SLOTS, dono 21/12: "quero duas contas conectadas").

A conta extra é uma vaga como as outras para o IP (sai pelo número da vaga, 2 por IP), mas sem
mercado, cérebro nem a conta do arquivo de segredos. O painel escolhe a vaga pelo cabeçalho
X-Keeper-Slot, e o servidor só aceita uma vaga do próprio e-mail."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import SLOTS_PER_IP, Settings, read_secrets
from app.slots import (
    EXTRA_EMAIL_PREFIX,
    SlotRecord,
    SlotRegistry,
    has_market,
    server_username,
)
from tests.test_api import (
    CLIENT_ID,
    ORIGIN,
    FakeGoogle,
    World,
    build_world,
    create_instance,
    login,
    write,
    write_secrets,
)
from tests.test_api import browser as settled_browser

OWNER = "mear.mind@gmail.com"
ACAIS = "pugtimothy@gmail.com"
ERUDHIR = "erudhir@example.com"
PLAYER = "player@example.com"
OWNER_PHONE = "5511987654321"
MAIN_IP = "socks5://172.17.0.1:1081"
FLOATING_IP = "socks5://172.17.0.1:1080"


def make_settings(tmp_path: Path, **over: Any) -> Settings:
    secrets = tmp_path / "secrets.env"
    if not secrets.exists():
        write_secrets(secrets)
    base: dict[str, Any] = {
        "public_url": ORIGIN,
        "admin_emails": f"{OWNER},{ACAIS},{ERUDHIR}",
        "player_emails": PLAYER,
        "player_phones": f"{OWNER}=+55 11 98765-4321",
        "max_slots": 4,
        "direct_slots": 2,
        "egress_proxy": FLOATING_IP,
        "egress_proxy_main": MAIN_IP,
        "owner_slots": 2,
        "google_client_id": CLIENT_ID,
        "secrets_file": secrets,
        "data_dir": tmp_path / "data",
        "manage_display": False,
        "novnc_dir": tmp_path,
    }
    return Settings(**{**base, **over})


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def world(settings: Settings, google: FakeGoogle) -> World:
    return build_world(settings, google)


@pytest.fixture
def owner(world: World) -> Iterator[TestClient]:
    with settled_browser(world) as c:
        yield c


@pytest.fixture
def friend(world: World) -> Iterator[TestClient]:
    with settled_browser(world) as c:
        yield c


def at(slot_id: int, csrf: str | None = None) -> dict[str, str]:
    """Cabeçalhos de uma chamada do painel aberto na vaga `slot_id`."""
    headers = {"X-Keeper-Slot": str(slot_id)}
    return {**write(csrf), **headers} if csrf else headers


def add_extra(client: TestClient, csrf: str, username: str = "Mear2") -> Any:
    body = {"username": username, "password": "pw", "new_extra": True}
    return client.post("/api/accounts", json=body, headers=write(csrf))


def owner_with_extra(world: World, google: FakeGoogle, owner: TestClient) -> tuple[str, int]:
    """O dono com a principal (Mear) e a 2ª conta (Mear2). Devolve (csrf, vaga da extra)."""
    csrf = login(owner, google, OWNER)
    assert create_instance(owner, csrf, "Mear")["slot"]["id"] == 1
    res = add_extra(owner, csrf)
    assert res.status_code == 200, res.text
    extra_id: int = res.json()["slot"]["id"]
    return csrf, extra_id


# --- registro, travas e IP ---------------------------------------------------------------------


def test_the_extra_slot_is_stored_so_an_older_version_leaves_it_stopped(tmp_path: Path) -> None:
    registry = SlotRegistry(tmp_path, 4)
    registry.load(OWNER)
    main = registry.add(OWNER)
    registry.add(ACAIS)
    registry.add(ERUDHIR)
    extra = registry.add_extra(OWNER)
    assert (main.id, main.extra, extra.id, extra.extra, extra.email) == (1, False, 4, True, OWNER)
    # Pedir a principal de novo não cria outra: devolve a mesma.
    assert registry.add(OWNER) == main

    raw = json.loads((tmp_path / "slots.json").read_text(encoding="utf-8"))["slots"]
    assert [s["email"] for s in raw] == [OWNER, ACAIS, ERUDHIR, EXTRA_EMAIL_PREFIX + OWNER]
    assert all(set(s) == {"id", "email", "created_at"} for s in raw)
    # Uma versão de antes (rollback) só roda e-mail da lista: a vaga 4 fica parada e ocupada, e
    # não vira uma 2ª vaga do dono com mercado e a conta do servidor.
    allowed = {OWNER, ACAIS, ERUDHIR}
    assert [s["email"] in allowed for s in raw] == [True, True, True, False]

    again = SlotRegistry(tmp_path, 4)
    again.load(OWNER)
    assert again.get(4) == extra
    assert again.by_email(OWNER) == main
    assert [r.id for r in again.owned_by(OWNER)] == [1, 4]


def test_the_extra_slot_never_gets_market_brain_or_the_server_account(tmp_path: Path) -> None:
    cfg = make_settings(tmp_path, market_mode="live", market_emails=OWNER)
    main = SlotRecord(1, OWNER, "t")
    extra = SlotRecord(4, OWNER, "t", extra=True)
    assert (has_market(cfg, main), has_market(cfg, extra)) == (True, False)
    secrets = read_secrets(cfg.secrets_file)
    assert server_username(cfg, main, secrets) == "owner-hunter"
    assert server_username(cfg, extra, secrets) is None


@pytest.mark.parametrize(
    ("others", "extra_id", "per_ip"),
    [
        # Hoje: Acais na 2, Erudhir na 3, a extra pega a 4 e sai pelo floating IP com a 3.
        ([ACAIS, ERUDHIR], 4, {MAIN_IP: 2, FLOATING_IP: 2}),
        # Com a 2 livre, a extra pega a 2 e sai pelo IP principal com a 1: ainda 2 por IP.
        ([], 2, {MAIN_IP: 2}),
    ],
)
def test_the_extra_slot_leaves_by_the_ip_of_its_number(
    tmp_path: Path, others: list[str], extra_id: int, per_ip: dict[str, int]
) -> None:
    cfg = make_settings(tmp_path)
    registry = SlotRegistry(tmp_path, cfg.max_slots)
    registry.load(OWNER)
    registry.add(OWNER)
    for email in others:
        registry.add(email)
    extra = registry.add_extra(OWNER)
    assert extra.id == extra_id
    used = Counter(cfg.egress_for(r.id) for r in registry.records())
    assert dict(used) == per_ip
    assert max(used.values()) <= SLOTS_PER_IP
    assert cfg.egress_for(1) == MAIN_IP


# --- painel: duas contas no mesmo login ----------------------------------------------------------


def test_the_owner_adds_a_second_account_and_each_tab_drives_its_own_slot(
    world: World, google: FakeGoogle, owner: TestClient, friend: TestClient
) -> None:
    csrf = login(owner, google, OWNER)
    create_instance(owner, csrf, "Mear")
    for email, hunter in ((ACAIS, "Acais"), (ERUDHIR, "Erudhir")):
        create_instance(friend, login(friend, google, email), hunter)
    before = owner.get("/api/status").json()
    assert before["can_add_extra"] is True
    assert [o["id"] for o in before["owner_slots"]] == [1]

    res = add_extra(owner, csrf)
    assert res.status_code == 200, res.text
    body = res.json()
    # A 2ª conta pega a vaga livre (a 4, pelo floating IP com a do Erudhir) e é só dela.
    slot = body["slot"]
    assert (slot["id"], slot["extra"], body["vnc_url"]) == (4, True, "/remota?slot=4")
    assert [(a["username"], a["source"], a["active"]) for a in body["slot"]["accounts"]] == [
        ("Mear2", "painel", True)
    ]
    assert body["can_add_extra"] is False
    assert [(o["id"], o["extra"]) for o in body["owner_slots"]] == [(1, False), (4, True)]

    # Sem cabeçalho: a principal, com a conta do servidor e a tela remota de sempre.
    main = owner.get("/api/status").json()
    assert (main["slot"]["id"], main["slot"]["extra"], main["vnc_url"]) == (1, False, "/remota")
    assert ("owner-hunter", "servidor") in [
        (a["username"], a["source"]) for a in main["slot"]["accounts"]
    ]

    # A chave de uma conta não mexe na outra.
    on = owner.post("/api/power", json={"on": True}, headers=at(4, csrf))
    assert on.status_code == 200 and on.json()["slot"]["id"] == 4
    assert world.slots.for_id(4).store.power.desired_on is True  # type: ignore[union-attr]
    assert world.slots.for_id(1).store.power.desired_on is False  # type: ignore[union-attr]
    states = {o["id"]: o["desired_on"] for o in on.json()["owner_slots"]}
    assert states == {1: False, 4: True}

    events = owner.get("/api/events", headers=at(4)).json()["events"]
    assert any("Conta Mear2 cadastrada e ativa" in e["message"] for e in events)
    remote = owner.get("/api/remote", params={"slot": 4}).json()
    assert (remote["slot_id"], remote["own"]) == (4, True)


def test_a_slot_header_never_reaches_someone_elses_instance(
    world: World, google: FakeGoogle, owner: TestClient, friend: TestClient
) -> None:
    csrf, extra_id = owner_with_extra(world, google, owner)
    friend_csrf = login(friend, google, ACAIS)
    acais = create_instance(friend, friend_csrf, "Acais")["slot"]["id"]

    # O dono não alcança a vaga do Acais pelo cabeçalho, e nem cai na principal no lugar.
    res = owner.post("/api/power", json={"on": True}, headers=at(acais, csrf))
    assert (res.status_code, res.json()["detail"]) == (409, "sem_instancia")
    assert world.slots.for_id(acais).store.power.desired_on is False  # type: ignore[union-attr]
    assert world.slots.for_id(1).store.power.desired_on is False  # type: ignore[union-attr]
    assert owner.get("/api/status", headers=at(acais)).json()["slot"] is None

    # O Acais não alcança nenhuma das duas vagas do dono.
    for slot_id in (1, extra_id):
        res = friend.post("/api/power", json={"on": True}, headers=at(slot_id, friend_csrf))
        assert (res.status_code, res.json()["detail"]) == (409, "sem_instancia")
        assert friend.get("/api/events", headers=at(slot_id)).json()["events"] == []
        assert friend.get("/api/screenshot", headers=at(slot_id)).status_code == 409
    assert friend.get("/api/remote", params={"slot": extra_id}).status_code == 403
    # E não ganha conta extra: é só do dono.
    res = add_extra(friend, friend_csrf, "Acais2")
    assert (res.status_code, res.json()["detail"]) == (403, "sem_conta_extra")


def test_one_extra_only_and_the_main_slot_waits_for_it_to_go(
    world: World, google: FakeGoogle, owner: TestClient
) -> None:
    csrf, extra_id = owner_with_extra(world, google, owner)
    res = add_extra(owner, csrf, "Mear3")
    assert (res.status_code, res.json()["detail"]) == (403, "sem_conta_extra")

    res = owner.delete("/api/slot", headers=write(csrf))
    assert (res.status_code, res.json()["detail"]) == (409, "apague_a_extra_antes")
    assert [r.id for r in world.registry.records()] == [1, extra_id]

    res = owner.delete("/api/slot", headers=at(extra_id, csrf))
    assert res.status_code == 200, res.text
    assert res.json()["slot"]["id"] == 1
    assert [r.id for r in world.registry.records()] == [1]
    assert world.slots.for_id(extra_id) is None
    assert owner.get("/api/status").json()["can_add_extra"] is True
    assert owner.delete("/api/slot", headers=write(csrf)).status_code == 200


def test_the_main_game_account_cannot_be_the_extra_too(
    world: World, google: FakeGoogle, owner: TestClient
) -> None:
    csrf = login(owner, google, OWNER)
    create_instance(owner, csrf, "Mear")
    # Mesma conta do jogo nas duas vagas: o jogo derrubaria as duas.
    res = add_extra(owner, csrf, "MEAR")
    assert (res.status_code, res.json()["detail"]) == (409, "conta_em_uso")
    assert [r.id for r in world.registry.records()] == [1]


def test_without_owner_slots_the_extra_stays_stopped_and_occupied(
    tmp_path: Path, google: FakeGoogle
) -> None:
    first = build_world(make_settings(tmp_path), google)
    with settled_browser(first) as owner:
        owner_with_extra(first, google, owner)
    asyncio.run(first.slots.stop_all())

    again = build_world(make_settings(tmp_path, owner_slots=1), google)
    assert [r.record.id for r in again.slots.running()] == [1]
    assert [r.id for r in again.registry.records()] == [1, 2]  # a vaga segue ocupada
    assert again.slots.can_add_extra(OWNER) is False
    with settled_browser(again) as owner:
        csrf = login(owner, google, OWNER)
        assert owner.get("/api/status", headers=at(2)).json()["slot"] is None
        res = owner.post("/api/power", json={"on": True}, headers=at(2, csrf))
        assert res.status_code == 409


# --- acessos e "assumido" por vaga ---------------------------------------------------------------


def test_requests_and_grants_belong_to_each_slot_of_the_owner(
    world: World, google: FakeGoogle, owner: TestClient, friend: TestClient
) -> None:
    csrf, extra_id = owner_with_extra(world, google, owner)
    friend_csrf = login(friend, google, ERUDHIR)
    for slot_id in (1, extra_id):
        body = {"slot": slot_id, "duration": "1h", "reason": "ver a caçada"}
        res = friend.post("/api/access/requests", json=body, headers=write(friend_csrf))
        assert res.status_code == 200, res.text  # um pedido por vaga, não um por dono

    incoming = owner.get("/api/status").json()["access"]["incoming"]
    incoming_extra = owner.get("/api/status", headers=at(extra_id)).json()["access"]["incoming"]
    assert (len(incoming), len(incoming_extra)) == (1, 1)
    assert incoming[0]["id"] != incoming_extra[0]["id"]
    pending = {o["id"]: o["pending"] for o in owner.get("/api/status").json()["owner_slots"]}
    assert pending == {1: 1, extra_id: 1}

    # Abrir uma conta para o Acais não troca o acesso dele à outra.
    for headers in (at(extra_id, csrf), write(csrf)):
        body = {"audience": ACAIS, "duration": "1h", "reason": "olhar"}
        res = owner.post("/api/access/grants", json=body, headers=headers)
        assert res.status_code == 200, res.text
    assert sorted(g.slot_id for g in world.access._grants if g.audience == ACAIS) == [1, extra_id]
    granted = owner.get("/api/status", headers=at(extra_id)).json()["access"]["granted"]
    assert [g["audience"] for g in granted] == [ACAIS]

    # Apagar a 2ª conta acaba só com o que era dela.
    assert owner.delete("/api/slot", headers=at(extra_id, csrf)).status_code == 200
    assert [g.slot_id for g in world.access._grants] == [1]
    assert [r.slot_id for r in world.access._requests] == [1]


def test_the_grant_message_names_the_hunter_of_the_opened_slot(
    world: World, google: FakeGoogle, owner: TestClient, settings: Settings
) -> None:
    settings.phone_map[ACAIS] = "5512988887777"
    csrf, extra_id = owner_with_extra(world, google, owner)
    for runtime in world.slots.running():
        asyncio.run(runtime.supervisor.tick())  # lê o caçador ativo de cada vaga
    body = {"audience": ACAIS, "duration": "1h", "reason": "olhar"}
    res = owner.post("/api/access/grants", json=body, headers=at(extra_id, csrf))
    assert res.status_code == 200, res.text
    [(_phone, text)] = [m for m in world.messenger.sent if m[0] == "5512988887777"]
    assert f"Mear2 ({OWNER}) abriu a tela remota" in text
    assert f"/remota?slot={extra_id}" in text


def test_the_takeover_of_the_extra_follows_the_panel_of_that_slot(
    world: World, google: FakeGoogle, owner: TestClient
) -> None:
    csrf, extra_id = owner_with_extra(world, google, owner)
    # Só a aba da principal aberta: a saída da 2ª conta vai pelo WhatsApp.
    extra = world.slots.for_id(extra_id)
    assert extra is not None
    asyncio.run(extra.supervisor.tick())  # lê o caçador ativo da 2ª conta
    world.monotonic.now += 60
    owner.get("/api/status")
    asyncio.run(world.takeover.on_takeover(extra_id, "teste"))
    asyncio.run(world.takeover.drain())
    [(phone, text)] = world.messenger.sent
    assert phone == OWNER_PHONE
    assert "Você assumiu o controle do jogo (conta Mear2)" in text

    # O aviso aparece na aba da 2ª conta, não na da principal.
    assert owner.get("/api/status").json()["takeover"] is None
    assert owner.get("/api/status", headers=at(extra_id)).json()["takeover"] is not None
    res = owner.post("/api/takeover/retake", json={}, headers=at(extra_id, csrf))
    assert res.status_code == 200, res.text
    assert world.slots.for_id(extra_id).store.power.desired_on is True  # type: ignore[union-attr]
    assert world.slots.for_id(1).store.power.desired_on is False  # type: ignore[union-attr]

    # Com a aba da 2ª conta aberta, a próxima saída vai para o modal dela, sem WhatsApp.
    owner.post("/api/power", json={"on": False}, headers=at(extra_id, csrf))
    owner.get("/api/status", headers=at(extra_id))
    asyncio.run(world.takeover.on_takeover(extra_id, "teste"))
    asyncio.run(world.takeover.drain())
    assert len(world.messenger.sent) == 1
    assert owner.get("/api/status", headers=at(extra_id)).json()["takeover"] is not None
