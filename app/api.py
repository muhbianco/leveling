"""Rotas do painel. Só /healthz e a tela de login ficam abertos; o resto exige a sessão Google."""

from __future__ import annotations

import asyncio
import html
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    status,
)
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from playwright.async_api import Error as PlaywrightError
from pydantic import AfterValidator, BaseModel, Field, field_validator

from app.access import (
    EVERYONE,
    ID_PATTERN,
    REASON_MAX,
    TOKEN_PATTERN,
    AccessError,
    AccessService,
    clean_reason,
    iso_or_none,
)
from app.access import iso as iso_z
from app.auth import (
    FLOW_COOKIE,
    FLOW_TTL_S,
    SESSION_COOKIE,
    SESSION_TTL_S,
    AuthService,
    LoginError,
    Session,
)
from app.config import Settings
from app.routines.manager import CardsBusy, KeeperOff, RoutineUnavailable
from app.routines.mine import MineLeaveAsk, MineRefused
from app.routines.throne import ThroneRefused
from app.routines.turn import DungeonBusy
from app.slots import (
    ACCOUNT_ID_PATTERN,
    MAX_ACCOUNTS,
    BrainControl,
    SlotError,
    SlotManager,
    SlotRuntime,
)
from app.takeover import TakeoverError, TakeoverService
from app.vnc import bridge

WEB_DIR = Path(__file__).parent / "web"
STATIC_FILES = {
    "app.js": "text/javascript",
    "styles.css": "text/css",
    "remota.js": "text/javascript",
    "remota.css": "text/css",
    "acesso.js": "text/javascript",
    "retomar.js": "text/javascript",
}
SCREENSHOT_MIN_INTERVAL_S = 2.0
# Tela remota: o visor próprio (/remota, sobre o núcleo do noVNC) é o padrão; a UI do noVNC fica
# de reserva em /vnc/vnc.html.
REMOTE_URL = "/remota"
NOVNC_QUERY = urlencode({"path": "vnc/ws", "autoconnect": "1", "resize": "scale", "reconnect": "1"})

PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "Referrer-Policy": "no-referrer",
}

# Código de recusa do domínio (SlotError.code) -> status HTTP. Fora da tabela: 409.
SLOT_ERROR_STATUS = {
    "sem_chave": status.HTTP_503_SERVICE_UNAVAILABLE,
    "conta_nao_encontrada": status.HTTP_404_NOT_FOUND,
    "sem_conta_extra": status.HTTP_403_FORBIDDEN,
}
# Idem para o acesso à tela remota de outra instância (AccessError.code).
ACCESS_ERROR_STATUS = {
    "sem_permissao": status.HTTP_403_FORBIDDEN,
    "outra_conta": status.HTTP_403_FORBIDDEN,
    "acesso_negado": status.HTTP_403_FORBIDDEN,
    "slot_nao_encontrado": status.HTTP_404_NOT_FOUND,
    "pedido_nao_encontrado": status.HTTP_404_NOT_FOUND,
    "acesso_nao_encontrado": status.HTTP_404_NOT_FOUND,
    "prazo_invalido": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "motivo_invalido": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "destino_invalido": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "pedidos_demais": status.HTTP_429_TOO_MANY_REQUESTS,
    "acessos_demais": status.HTTP_429_TOO_MANY_REQUESTS,
}
# "Keeper assume" depois de o dono assumir o jogo (TakeoverError.code).
TAKEOVER_ERROR_STATUS = {
    "oferta_expirada": status.HTTP_404_NOT_FOUND,
    "outra_conta": status.HTTP_403_FORBIDDEN,
}

LOGIN_ERRORS = {
    "conta_nao_autorizada": "Esta conta Google não tem acesso a este painel.",
    "email_nao_verificado": "O Google não confirmou o e-mail desta conta.",
    "cancelado": "Login cancelado no Google.",
    "estado_invalido": "O login demorou demais ou veio de outra aba. Tente de novo.",
    "login_invalido": "O Google recusou o login. Tente de novo.",
    "google_indisponivel": "O Google não respondeu. Tente de novo em instantes.",
    "google_nao_configurado": "Login Google ainda não configurado no servidor.",
}


@dataclass
class Services:
    auth: AuthService
    slots: SlotManager
    access: AccessService
    takeover: TakeoverService


class PowerIn(BaseModel):
    on: bool


class RoutinesIn(BaseModel):
    """Chaves das rotinas do slot; o que não vier fica como está."""

    market: bool | None = None
    dungeons: bool | None = None
    gold_profit: bool | None = None
    brain: bool | None = None
    brain_auto: bool | None = None
    # Mina (08/12): a chave do portal vermelho e a hora da viagem do dia (Brasília, 0 a 23); a do
    # portal azul e os minérios ligados em ordem de prioridade (13/12), pelo menos um.
    mine: bool | None = None
    mine_hour: int | None = Field(default=None, ge=0, le=23)
    mine_blue: bool | None = None
    mine_prio: list[Literal["cristal", "ambar", "rubra", "lunar"]] | None = Field(
        default=None, min_length=1, max_length=4
    )
    # Bilhete dourado (17/12): a chave, quantos por dia (1 a 10) e em qual portal.
    mine_gold: bool | None = None
    mine_gold_count: int | None = Field(default=None, ge=1, le=10)
    mine_gold_portal: Literal["blue", "red"] | None = None
    # Modo da mina vermelha (18/12): desligada, Pacífico (o padrão); ligada, Hostil.
    mine_hostile: bool | None = None
    # A Fornalha Viva na Praça (19/12): ligada, o herói luta com ela quando o banner aparece.
    mine_boss: bool | None = None
    # Cartas (20/12): a chave e a sombra cuja carta sobe ("" = a de ATK mais perto de subir).
    cards: bool | None = None
    cards_target: str | None = Field(default=None, max_length=60)
    # Chaves e pedras (20/12): sub-rotina do mercado, só na vaga dele.
    materials: bool | None = None
    # Trono da Tormenta (01/01): a chave e o truque das peças; a árvore de talentos no Trono e na
    # caçada e o Status (1, 2 ou 0 = não trocar).
    throne: bool | None = None
    throne_trick: bool | None = None
    throne_talent: int | None = Field(default=None, ge=0, le=2)
    hunt_talent: int | None = Field(default=None, ge=0, le=2)
    status_slot: int | None = Field(default=None, ge=0, le=2)
    # Desenho econômico (02/01): com ninguém na tela remota, o jogo desenha menos.
    light_draw: bool | None = None
    # Desligar a chave do bilhete em andamento tira o herói da mina e perde o resto do bilhete
    # (19/12): sem esta confirmação, 409 `mina_em_andamento` com os minutos que se perdem.
    confirm_leave: bool = False


class BrainAskIn(BaseModel):
    """Pergunta do dono ao cérebro (vai ao Claude com o estado do mercado)."""

    question: str = Field(min_length=1, max_length=500)


class RetakeIn(BaseModel):
    """'Keeper assume': pelo painel (sem token) ou pelo link do WhatsApp (com o token)."""

    token: str | None = Field(default=None, pattern=TOKEN_PATTERN)


# Tempo de acesso (app.access.DURATIONS) e motivo, nos dois modos.
Duration = Literal["1h", "4h", "12h", "sempre"]
Reason = Annotated[str, Field(max_length=REASON_MAX * 2), AfterValidator(clean_reason)]


class AccessRequestIn(BaseModel):
    """Pedir acesso: a instância, o tempo (conta a partir do aceite) e o motivo."""

    slot: int = Field(ge=1, le=8)
    duration: Duration
    reason: Reason


class OpenIn(BaseModel):
    """Abrir minha instância: para um jogador (e-mail) ou para todos ("*")."""

    audience: str = Field(min_length=1, max_length=254)
    duration: Duration
    reason: Reason


class AccountIn(BaseModel):
    # Nome de caçador (ou e-mail da conta) e senha do jogo. A senha nunca volta em resposta.
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=128, repr=False)
    # Cria a conta extra do dono com esta conta ("Adicionar 2ª conta"; OWNER_SLOTS).
    new_extra: bool = False

    @field_validator("username")
    @classmethod
    def _clean_username(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3 or any(c.isspace() or not c.isprintable() for c in value):
            raise ValueError("nome de caçador inválido")
        return value

    @field_validator("password")
    @classmethod
    def _check_password(cls, value: str) -> str:
        if any(c in value for c in ("\r", "\n", "\x00")):
            raise ValueError("senha com caractere inválido")
        return value


def services(request: Request) -> Services:
    svc: Services = request.app.state.services
    return svc


Svc = Annotated[Services, Depends(services)]
AccountId = Annotated[str, PathParam(pattern=ACCOUNT_ID_PATTERN)]
AccessId = Annotated[str, PathParam(pattern=ID_PATTERN)]
LinkToken = Annotated[str, PathParam(pattern=TOKEN_PATTERN)]
SlotQuery = Annotated[int | None, Query(ge=1, le=8)]
# A vaga que o painel escolheu (a conta extra do dono): só vale uma vaga do próprio e-mail.
SlotHeader = Annotated[int | None, Header(alias="X-Keeper-Slot", ge=1, le=8)]


def read_session(request: Request, svc: Svc) -> Session:
    return svc.auth.require(request)


def write_session(request: Request, svc: Svc) -> Session:
    return svc.auth.require_write(request)


ReadSession = Annotated[Session, Depends(read_session)]
WriteSession = Annotated[Session, Depends(write_session)]


def _refused(exc: SlotError) -> HTTPException:
    return HTTPException(SLOT_ERROR_STATUS.get(exc.code, status.HTTP_409_CONFLICT), detail=exc.code)


def _access_refused(exc: AccessError) -> HTTPException:
    return HTTPException(
        ACCESS_ERROR_STATUS.get(exc.code, status.HTTP_409_CONFLICT), detail=exc.code
    )


def _takeover_refused(exc: TakeoverError) -> HTTPException:
    return HTTPException(
        TAKEOVER_ERROR_STATUS.get(exc.code, status.HTTP_409_CONFLICT), detail=exc.code
    )


def _runtime(svc: Services, sess: Session, slot: int | None = None) -> SlotRuntime:
    """O slot vem do e-mail da sessão. O navegador só escolhe entre as vagas desse e-mail (a
    conta extra do dono); uma vaga de outra pessoa é `sem_instancia`, nunca a principal no lugar."""
    runtime = svc.slots.for_owner(sess.email, slot)
    if runtime is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="sem_instancia")
    return runtime


def build_router(settings: Settings) -> APIRouter:
    router = APIRouter()

    def cookie_kwargs() -> dict[str, Any]:
        return {"secure": True, "httponly": True, "samesite": "lax"}

    # --- abertas ------------------------------------------------------------------------------

    @router.get("/healthz")
    async def healthz(svc: Svc) -> JSONResponse:
        ok = svc.slots.healthy()
        return JSONResponse(
            {"ok": ok, "slots": svc.slots.used},
            status_code=status.HTTP_200_OK if ok else status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    @router.get("/", response_class=HTMLResponse)
    async def index(request: Request, svc: Svc) -> Response:
        page = (
            "index.html"
            if svc.auth.session_for(request.cookies.get(SESSION_COOKIE))
            else "login.html"
        )
        return FileResponse(WEB_DIR / page, media_type="text/html", headers=PAGE_HEADERS)

    @router.get("/static/{name}")
    async def static(name: str) -> Response:
        media_type = STATIC_FILES.get(name)
        if media_type is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        return FileResponse(
            WEB_DIR / name, media_type=media_type, headers={"Cache-Control": "no-cache"}
        )

    # --- login Google ---------------------------------------------------------------------------

    @router.get("/auth/login")
    async def login(
        svc: Svc, next_path: Annotated[str | None, Query(alias="next", max_length=128)] = None
    ) -> Response:
        try:
            url, binding = svc.auth.start_login(next_path)
        except LoginError as exc:
            return _error_page(exc)
        response = RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)
        response.set_cookie(
            FLOW_COOKIE, binding, max_age=FLOW_TTL_S, path="/auth", **cookie_kwargs()
        )
        return response

    @router.get("/auth/callback")
    async def callback(
        request: Request,
        svc: Svc,
        state: Annotated[str | None, Query(max_length=256)] = None,
        code: Annotated[str | None, Query(max_length=4096)] = None,
        error: Annotated[str | None, Query(max_length=256)] = None,
    ) -> Response:
        try:
            token, _sess, return_to = await svc.auth.finish_login(
                state=state, code=code, error=error, binding=request.cookies.get(FLOW_COOKIE)
            )
        except LoginError as exc:
            refused = _error_page(exc)
            refused.delete_cookie(FLOW_COOKIE, path="/auth", **cookie_kwargs())
            return refused
        response = RedirectResponse(return_to, status_code=status.HTTP_303_SEE_OTHER)
        response.delete_cookie(FLOW_COOKIE, path="/auth", **cookie_kwargs())
        response.set_cookie(
            SESSION_COOKIE, token, max_age=SESSION_TTL_S, path="/", **cookie_kwargs()
        )
        return response

    @router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
    async def logout(request: Request, svc: Svc, _s: WriteSession) -> Response:
        await svc.auth.logout(request.cookies.get(SESSION_COOKIE))
        response = Response(status_code=status.HTTP_204_NO_CONTENT)
        response.delete_cookie(SESSION_COOKIE, path="/", **cookie_kwargs())
        return response

    # --- API ------------------------------------------------------------------------------------

    @router.get("/api/status")
    async def get_status(svc: Svc, sess: ReadSession, slot: SlotHeader = None) -> JSONResponse:
        return await _status_response(svc, sess, slot)

    @router.post("/api/accounts")
    async def save_account(
        body: AccountIn, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        """Conta nova (ou senha nova de um caçador da lista). Sem instância, cria a instância."""
        try:
            runtime = await svc.slots.save_account(
                sess.email, body.username, body.password, slot, body.new_extra
            )
        except SlotError as exc:
            raise _refused(exc) from exc
        return await _status_response(svc, sess, runtime.record.id)

    @router.post("/api/accounts/{account_id}/activate")
    async def activate_account(
        account_id: AccountId, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        try:
            await svc.slots.activate_account(sess.email, account_id, slot)
        except SlotError as exc:
            raise _refused(exc) from exc
        except OSError as exc:
            # Perfil não saiu do disco: a conta não troca (o navegador reabre na anterior).
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="troca_falhou") from exc
        return await _status_response(svc, sess, slot)

    @router.delete("/api/accounts/{account_id}")
    async def remove_account(
        account_id: AccountId, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        try:
            await svc.slots.remove_account(sess.email, account_id, slot)
        except SlotError as exc:
            raise _refused(exc) from exc
        return await _status_response(svc, sess, slot)

    @router.delete("/api/slot")
    async def delete_slot(svc: Svc, sess: WriteSession, slot: SlotHeader = None) -> JSONResponse:
        """Apaga a vaga escolhida. A principal do dono só sai depois da conta extra."""
        try:
            record = await svc.slots.delete(sess.email, slot)
        except SlotError as exc:
            raise _refused(exc) from exc
        if record is None:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="sem_instancia")
        await svc.access.forget_slot(record.id)
        return await _status_response(svc, sess)

    @router.post("/api/power")
    async def power(
        body: PowerIn, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        await _runtime(svc, sess, slot).supervisor.set_power(body.on)
        if body.on:
            svc.takeover.clear(sess.email, slot)
        return await _status_response(svc, sess, slot)

    @router.post("/api/reload", status_code=status.HTTP_202_ACCEPTED)
    async def reload(svc: Svc, sess: WriteSession, slot: SlotHeader = None) -> Response:
        runtime = _runtime(svc, sess, slot)
        if not runtime.store.power.desired_on:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="desligado")
        await runtime.supervisor.request_reload()
        return Response(status_code=status.HTTP_202_ACCEPTED)

    # --- o dono assumiu o jogo: "keeper assume" por 5 min -------------------------------------

    @router.post("/api/takeover/retake")
    async def takeover_retake(
        body: RetakeIn, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        """O dono manda o keeper assumir de novo (o login derruba o outro aparelho)."""
        _runtime(svc, sess, slot)
        try:
            await svc.takeover.retake(sess.email, body.token, slot)
        except TakeoverError as exc:
            raise _takeover_refused(exc) from exc
        return await _status_response(svc, sess, slot)

    @router.post("/api/takeover/dismiss")
    async def takeover_dismiss(
        svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        """'Estou jogando': fecha o aviso; o keeper fica desligado."""
        _runtime(svc, sess, slot)
        await svc.takeover.dismiss(sess.email, slot)
        return await _status_response(svc, sess, slot)

    @router.get("/api/takeover/link/{token}")
    async def takeover_link(token: LinkToken, svc: Svc, sess: ReadSession) -> JSONResponse:
        """A oferta por trás do link do WhatsApp, para a página /retomar. Só para o dono."""
        headers = {"Cache-Control": "no-store"}
        base = {"email": sess.email, "csrf": sess.csrf}
        try:
            offer = svc.takeover.resolve(sess.email, token)
        except TakeoverError as exc:
            return JSONResponse(
                {**base, "detail": exc.code},
                status_code=TAKEOVER_ERROR_STATUS.get(exc.code, status.HTTP_409_CONFLICT),
                headers=headers,
            )
        return JSONResponse({**base, "expires_at": iso_z(offer.expires_at)}, headers=headers)

    @router.get("/retomar/{token}", response_class=HTMLResponse)
    async def takeover_page(token: LinkToken, request: Request, svc: Svc) -> Response:
        """Link do WhatsApp. Sem sessão, passa pelo Google e volta aqui."""
        if svc.auth.session_for(request.cookies.get(SESSION_COOKIE)) is None:
            query = urlencode({"next": f"/retomar/{token}"})
            return RedirectResponse(f"/auth/login?{query}", status_code=status.HTTP_303_SEE_OTHER)
        return FileResponse(WEB_DIR / "retomar.html", media_type="text/html", headers=PAGE_HEADERS)

    @router.post("/api/retry-login", status_code=status.HTTP_202_ACCEPTED)
    async def retry_login(svc: Svc, sess: WriteSession, slot: SlotHeader = None) -> Response:
        await _runtime(svc, sess, slot).supervisor.retry_login()
        return Response(status_code=status.HTTP_202_ACCEPTED)

    @router.get("/api/events")
    async def events(
        svc: Svc,
        sess: ReadSession,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        slot: SlotHeader = None,
    ) -> JSONResponse:
        runtime = svc.slots.for_owner(sess.email, slot)
        items = [] if runtime is None else [asdict(e) for e in runtime.store.events(limit)]
        return JSONResponse({"events": items}, headers={"Cache-Control": "no-store"})

    @router.get("/api/market")
    async def market(svc: Svc, sess: ReadSession, slot: SlotHeader = None) -> JSONResponse:
        """Rotinas do slot da sessão: masmorras em toda vaga; mercado e cérebro só nos slots de
        MARKET_EMAILS (`has_market`). Só leitura."""
        runtime = _runtime(svc, sess, slot)
        if runtime.market is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="sem_mercado")
        payload = runtime.market.status()
        payload.update(await asyncio.to_thread(runtime.market.ledger_report))
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @router.post("/api/routines")
    async def routines(
        body: RoutinesIn, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        """Liga/desliga as rotinas do slot da sessão. Vaga sem mercado: só masmorras. Masmorra
        com a vez de outra vaga: 409 `masmorra_em_uso` com a instância (uma por vez, 01/12).
        Ligar rotina com o keeper desligado: 409 `keeper_desligado` (desligou, tudo desliga).
        Desligar a chave do bilhete em andamento sem `confirm_leave`: 409 `mina_em_andamento`
        com o portal e os minutos que se perdem (19/12)."""
        runtime = _runtime(svc, sess, slot)
        if runtime.market is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="sem_mercado")
        try:
            await runtime.market.set_flags(body.market, body.dungeons, body.gold_profit,
                                           body.brain, body.brain_auto, body.mine,
                                           body.mine_hour, body.mine_blue,
                                           body.mine_prio, mine_gold=body.mine_gold,
                                           mine_gold_count=body.mine_gold_count,
                                           mine_gold_portal=body.mine_gold_portal,
                                           mine_hostile=body.mine_hostile,
                                           mine_boss=body.mine_boss,
                                           confirm_leave=body.confirm_leave,
                                           cards=body.cards,
                                           cards_target=body.cards_target,
                                           materials=body.materials,
                                           throne=body.throne,
                                           throne_trick=body.throne_trick,
                                           throne_talent=body.throne_talent,
                                           hunt_talent=body.hunt_talent,
                                           status_slot=body.status_slot,
                                           light_draw=body.light_draw)  # fmt: skip
        except RoutineUnavailable:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="sem_mercado") from None
        except KeeperOff:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="keeper_desligado") from None
        except CardsBusy as exc:
            return JSONResponse(
                {"detail": "cartas_ocupado", "reason": exc.reason},
                status_code=status.HTTP_409_CONFLICT,
                headers={"Cache-Control": "no-store"},
            )
        except MineLeaveAsk as exc:
            return JSONResponse(
                {"detail": "mina_em_andamento", "portal": exc.portal, "minutes": exc.minutes},
                status_code=status.HTTP_409_CONFLICT,
                headers={"Cache-Control": "no-store"},
            )
        except DungeonBusy as exc:
            return JSONResponse(
                {"detail": "masmorra_em_uso", "instance": exc.holder},
                status_code=status.HTTP_409_CONFLICT,
                headers={"Cache-Control": "no-store"},
            )
        payload = runtime.market.status()
        payload.update(await asyncio.to_thread(runtime.market.ledger_report))
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @router.post("/api/mine/now")
    async def mine_now(svc: Svc, sess: WriteSession, slot: SlotHeader = None) -> JSONResponse:
        """'Minerar agora' (opção da hora da mina, 14/12): a viagem do slot da sessão sai já.
        Recusado: 409 `mina_agora_recusada` com o motivo (keeper fora do jogo, mina desligada,
        viagem rodando) ou `keeper_desligado`; vaga sem a rotina da mina: 404."""
        runtime = _runtime(svc, sess, slot)
        if runtime.market is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="sem_mina")
        try:
            await runtime.market.mine_now()
        except RoutineUnavailable:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="sem_mina") from None
        except KeeperOff:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="keeper_desligado") from None
        except MineRefused as exc:
            return JSONResponse(
                {"detail": "mina_agora_recusada", "reason": exc.reason},
                status_code=status.HTTP_409_CONFLICT,
                headers={"Cache-Control": "no-store"},
            )
        payload = runtime.market.status()
        payload.update(await asyncio.to_thread(runtime.market.ledger_report))
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @router.post("/api/throne/now")
    async def throne_now(svc: Svc, sess: WriteSession, slot: SlotHeader = None) -> JSONResponse:
        """'Lutar agora' do Trono da Tormenta. Recusado: 409 `trono_agora_recusado` com o motivo,
        ou `keeper_desligado`; vaga sem a rotina: 404."""
        runtime = _runtime(svc, sess, slot)
        if runtime.market is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="sem_trono")
        try:
            await runtime.market.throne_now()
        except RoutineUnavailable:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="sem_trono") from None
        except KeeperOff:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="keeper_desligado") from None
        except ThroneRefused as exc:
            return JSONResponse(
                {"detail": "trono_agora_recusado", "reason": exc.reason},
                status_code=status.HTTP_409_CONFLICT,
                headers={"Cache-Control": "no-store"},
            )
        payload = runtime.market.status()
        payload.update(await asyncio.to_thread(runtime.market.ledger_report))
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    def _brain(svc: Services, sess: Session, slot: int | None) -> BrainControl:
        runtime = _runtime(svc, sess, slot)
        brain = None if runtime.market is None else runtime.market.brain
        if brain is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="sem_cerebro")
        return brain

    @router.post("/api/brain/ask", status_code=status.HTTP_202_ACCEPTED)
    async def brain_ask(
        body: BrainAskIn, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> Response:
        """Pergunta ao cérebro; a resposta chega na nota da próxima chamada (painel e eventos)."""
        await _brain(svc, sess, slot).ask(body.question)
        return Response(status_code=status.HTTP_202_ACCEPTED)

    @router.post("/api/brain/advice/{call_id}/approve")
    async def brain_approve(
        call_id: int, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        """Aplica um conselho que espera o ok do dono (modo conselho)."""
        problem = await _brain(svc, sess, slot).approve(call_id)
        if problem is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=problem)
        return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})

    @router.post("/api/brain/advice/{call_id}/reject")
    async def brain_reject(
        call_id: int, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        problem = await _brain(svc, sess, slot).reject(call_id)
        if problem is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=problem)
        return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})

    @router.post("/api/brain/reset")
    async def brain_reset(svc: Svc, sess: WriteSession, slot: SlotHeader = None) -> JSONResponse:
        """Desfaz os ajustes do cérebro em vigor: o motor volta ao padrão."""
        ended = await _brain(svc, sess, slot).reset()
        return JSONResponse({"ended": ended}, headers={"Cache-Control": "no-store"})

    @router.get("/api/screenshot")
    async def screenshot(svc: Svc, sess: ReadSession, slot: SlotHeader = None) -> Response:
        runtime = _runtime(svc, sess, slot)
        now = time.monotonic()
        if now - runtime.last_screenshot < SCREENSHOT_MIN_INTERVAL_S:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="devagar")
        runtime.last_screenshot = now
        try:
            image = await runtime.driver.screenshot()
        except (PlaywrightError, TimeoutError) as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="sem imagem") from exc
        if image is None:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="navegador fechado")
        return Response(image, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    # --- acesso à instância de outro jogador ----------------------------------------------------

    @router.post("/api/access/requests")
    async def request_access(
        body: AccessRequestIn, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        """Admin pede a tela remota de outra instância: o convite vai ao WhatsApp do dono."""
        try:
            await svc.access.request(sess.email, body.slot, body.duration, body.reason)
        except AccessError as exc:
            raise _access_refused(exc) from exc
        return await _status_response(svc, sess, slot)

    @router.delete("/api/access/requests/{request_id}")
    async def cancel_request(
        request_id: AccessId, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        try:
            await svc.access.cancel(sess.email, request_id)
        except AccessError as exc:
            raise _access_refused(exc) from exc
        return await _status_response(svc, sess, slot)

    @router.post("/api/access/requests/{request_id}/approve")
    async def approve_request(
        request_id: AccessId, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        """Só o dono da instância (pela sessão Google dele) aceita; vale o tempo pedido, a partir
        de agora."""
        try:
            await svc.access.approve(sess.email, request_id)
        except AccessError as exc:
            raise _access_refused(exc) from exc
        return await _status_response(svc, sess, slot)

    @router.post("/api/access/requests/{request_id}/deny")
    async def deny_request(
        request_id: AccessId, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        try:
            await svc.access.deny(sess.email, request_id)
        except AccessError as exc:
            raise _access_refused(exc) from exc
        return await _status_response(svc, sess, slot)

    @router.post("/api/access/grants")
    async def open_instance(
        body: OpenIn, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        """O dono abre a própria instância para um jogador ou para todos; quem recebe é avisado no
        WhatsApp."""
        try:
            await svc.access.open(sess.email, body.audience, body.duration, body.reason, slot)
        except AccessError as exc:
            raise _access_refused(exc) from exc
        return await _status_response(svc, sess, slot)

    @router.delete("/api/access/grants/{grant_id}")
    async def revoke_grant(
        grant_id: AccessId, svc: Svc, sess: WriteSession, slot: SlotHeader = None
    ) -> JSONResponse:
        """O dono fecha, ou quem recebeu abre mão do acesso pessoal. A tela remota de quem perdeu
        o acesso cai na hora."""
        try:
            await svc.access.revoke(sess.email, grant_id)
        except AccessError as exc:
            raise _access_refused(exc) from exc
        return await _status_response(svc, sess, slot)

    @router.get("/api/access/link/{token}")
    async def access_link(token: LinkToken, svc: Svc, sess: ReadSession) -> JSONResponse:
        """O pedido por trás do link do WhatsApp, para a página /acesso. Só para o dono."""
        headers = {"Cache-Control": "no-store"}
        try:
            req = svc.access.resolve_link(sess.email, token)
        except AccessError as exc:
            return JSONResponse(
                {"detail": exc.code, "email": sess.email, "csrf": sess.csrf},
                status_code=ACCESS_ERROR_STATUS.get(exc.code, status.HTTP_409_CONFLICT),
                headers=headers,
            )
        own = svc.slots.for_id(req.slot_id)
        hunter = None if own is None else own.supervisor.status().game_username or None
        payload = {
            "email": sess.email,
            "csrf": sess.csrf,
            "request": {
                "id": req.id,
                "requester": svc.access.label(req.requester),
                "hunter": hunter,
                "duration": req.duration,
                "reason": req.reason,
                "created_at": iso_z(req.created_at),
                "expires_at": iso_z(req.expires_at),
            },
        }
        return JSONResponse(payload, headers=headers)

    @router.get("/acesso/{token}", response_class=HTMLResponse)
    async def access_page(token: LinkToken, request: Request, svc: Svc) -> Response:
        """Link do WhatsApp. Sem sessão, passa pelo Google e volta aqui."""
        if svc.auth.session_for(request.cookies.get(SESSION_COOKIE)) is None:
            query = urlencode({"next": f"/acesso/{token}"})
            return RedirectResponse(f"/auth/login?{query}", status_code=status.HTTP_303_SEE_OTHER)
        return FileResponse(WEB_DIR / "acesso.html", media_type="text/html", headers=PAGE_HEADERS)

    # --- tela remota (noVNC) ----------------------------------------------------------------------

    @router.get("/remota", response_class=HTMLResponse)
    async def remote_screen(svc: Svc, sess: ReadSession, slot: SlotQuery = None) -> Response:
        """Sem `slot`: a própria instância. Com `slot` de outro jogador: só com acesso liberado."""
        try:
            svc.access.authorize_view(sess.email, slot)
        except AccessError:
            return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
        return FileResponse(WEB_DIR / "remota.html", media_type="text/html", headers=PAGE_HEADERS)

    @router.get("/api/remote")
    async def remote_info(svc: Svc, sess: ReadSession, slot: SlotQuery = None) -> JSONResponse:
        """De quem é a tela e até quando vale; a tela remota consulta ao abrir e quando cai."""
        try:
            runtime, grant = svc.access.authorize_view(sess.email, slot)
        except AccessError as exc:
            raise _access_refused(exc) from exc
        record = runtime.record
        payload = {
            "slot_id": record.id,
            "own": grant is None,
            "name": runtime.supervisor.status().game_username or None,
            "email": record.email,
            "scope": None if grant is None else ("todos" if grant.audience == EVERYONE else "voce"),
            "duration": None if grant is None else grant.duration,
            "expires_at": None if grant is None else iso_or_none(grant.expires_at),
        }
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @router.get("/vnc/")
    async def vnc_home(svc: Svc, sess: ReadSession) -> Response:
        _runtime(svc, sess)
        return RedirectResponse(REMOTE_URL, status_code=status.HTTP_303_SEE_OTHER)

    @router.get("/vnc/padrao")
    async def vnc_stock(svc: Svc, sess: ReadSession) -> Response:
        """A UI padrão do noVNC, de reserva."""
        _runtime(svc, sess)
        return RedirectResponse(
            f"/vnc/vnc.html?{NOVNC_QUERY}", status_code=status.HTTP_303_SEE_OTHER
        )

    @router.get("/vnc/{path:path}")
    async def vnc_files(path: str, svc: Svc, _s: ReadSession) -> Response:
        target = await asyncio.to_thread(_safe_file, settings.novnc_dir, path)
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        return FileResponse(target, headers={"Cache-Control": "no-cache"})

    @router.websocket("/vnc/ws")
    async def vnc_ws(ws: WebSocket) -> None:
        svc: Services = ws.app.state.services
        await bridge(ws, settings, svc.auth, svc.access)

    return router


async def _status_response(svc: Services, sess: Session, slot: int | None = None) -> JSONResponse:
    """Status da vaga escolhida (sem vaga: a principal). Vaga que não é da sessão: `slot` None,
    e o painel volta para a principal. `owner_slots` é o seletor de contas do painel."""
    used = svc.slots.max_slots - svc.slots.capacity_left()
    payload: dict[str, Any] = {
        "email": sess.email,
        "csrf": sess.csrf,
        "capacity": {"used": used, "max": svc.slots.max_slots},
        "slot": None,
        "owner_slots": [
            {
                "id": own.record.id,
                "extra": own.record.extra,
                "name": own.supervisor.status().game_username or None,
                "desired_on": own.store.power.desired_on,
                "pending": svc.access.pending_count(sess.email, own.record.id),
            }
            for own in svc.slots.owned(sess.email)
        ],
        "can_add_extra": svc.slots.can_add_extra(sess.email),
    }
    runtime = svc.slots.for_owner(sess.email, slot)
    if runtime is not None:
        record = runtime.record
        accounts = await svc.slots.accounts_view(runtime)
        fields = asdict(runtime.supervisor.status())
        fields.pop("game_username", None)
        payload.update(fields)
        payload["slot"] = {
            "id": record.id,
            "extra": record.extra,
            "accounts": [asdict(a) for a in accounts],
            "max_accounts": MAX_ACCOUNTS,
        }
        payload["vnc_url"] = f"{REMOTE_URL}?slot={record.id}" if record.extra else REMOTE_URL
        # Painel do dono aberto nesta vaga: o aviso de "assumiu o jogo" vai no modal, não no
        # WhatsApp.
        svc.takeover.panel_seen(sess.email, record.id)
        payload["takeover"] = svc.takeover.view(sess.email, record.id)
    payload["access"] = svc.access.view(sess.email, None if runtime is None else runtime.record.id)
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


def _safe_file(base: Path, path: str) -> Path | None:
    root = base.resolve()
    try:
        target = (root / path).resolve()
    except (OSError, ValueError):
        return None
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target


def _error_page(exc: LoginError) -> HTMLResponse:
    message = html.escape(LOGIN_ERRORS.get(exc.code, "Não foi possível entrar."))
    body = (
        '<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Leveling Keeper</title><link rel="stylesheet" href="/static/styles.css"></head>'
        '<body class="login"><main class="card"><h1>Leveling Keeper</h1>'
        f'<p class="error">{message}</p>'
        '<p><a class="button" href="/">Voltar</a></p></main></body></html>'
    )
    return HTMLResponse(body, status_code=exc.status_code, headers=PAGE_HEADERS)
