"""Configuração. O Env da stack traz o que não é segredo; os segredos vêm de um arquivo montado
read-only (/run/leveling/secrets.env), relido a cada uso para que trocar a senha não peça redeploy.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

GOOGLE_ISSUER = "https://accounts.google.com"
# O jogo derruba todas as contas acima de 2 pelo mesmo IP: cada IP da hel1 leva no máximo 2 vagas.
SLOTS_PER_IP = 2
SECRET_KEYS = (
    "GAME_USERNAME",
    "GAME_PASSWORD",
    "GOOGLE_CLIENT_SECRET",
    "DATA_KEY",
    "WUZAPI_BASE_URL",
    "WUZAPI_SESSION_TOKEN",
    "ANTHROPIC_API_KEY",
)

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", extra="ignore")

    log_level: str = "INFO"
    public_url: str = "https://leveling.muhbianco.com.br"
    # E-mails Google que entram no painel (vírgula). Vazio = ninguém entra. Admin vê as instâncias
    # dos outros e pede acesso à tela remota delas (app/access.py). O primeiro da lista é o dono:
    # herda a instância de antes dos slots e é o único que usa o usuário/senha do arquivo de
    # segredos.
    admin_emails: str = ""
    # Outros jogadores liberados: cada um cadastra o próprio caçador pelo painel. Vê as outras
    # instâncias e pede acesso como o admin, mas só entra pelo pedido aceito (app/access.py).
    player_emails: str = ""
    # WhatsApp de cada jogador, para o pedido de acesso (`email=telefone`, vírgula). Fica no Env da
    # stack, fora do git. Sem telefone, o pedido aparece só no painel do dono.
    player_phones: str = ""
    wuzapi_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    # Instâncias ao mesmo tempo. O jogo derruba todas acima de 2 contas pelo mesmo IP: até
    # `direct_slots` as vagas saem pelo IP principal, as de cima pelo segundo IPv4 da hel1, cada
    # grupo por um proxy de saída (app/egress.py) preso ao seu IP. Pessoas diferentes, uma conta
    # cada, sem troca de itens: o dev do jogo confirmou em 06/11/2026 que isso não é multi-conta
    # (README, "Slots e IPs").
    max_slots: int = Field(default=2, ge=1, le=4)
    # Até este slot (inclusive) a saída é pelo IP principal.
    direct_slots: int = Field(default=2, ge=1, le=4)
    # Vagas do dono (o primeiro de ADMIN_EMAILS) no mesmo login Google (dono, 21/12: "quero duas
    # contas conectadas", para não entrar com 2 e-mails no painel). 1 = só a principal. A 2ª é a
    # "conta extra": sem mercado, cérebro nem a conta do arquivo de segredos, e o IP sai pelo número
    # da vaga como em qualquer outra. O dev do jogo (03/11) aceita até 2 contas por pessoa, sem
    # passar ouro ou itens de uma para a outra.
    owner_slots: int = Field(default=1, ge=1, le=2)
    # socks5://host:porta do app/egress.py preso ao IP principal (serviço `egress-main`), para as
    # vagas até direct_slots. Vazio = essas vagas saem direto. Na hel1 isso NÃO é o IP principal
    # (19/12: o MASQUERADE dos containers sai pelo 1º endereço da eth0, o floating IP, o mesmo
    # do proxy das outras vagas), por isso produção sempre define.
    egress_proxy_main: str = ""
    # socks5://host:porta do app/egress.py preso ao segundo IP (serviço `egress`), para as vagas
    # acima de direct_slots. Vazio = nenhuma vaga acima de direct_slots.
    egress_proxy: str = ""
    # Só estes hosts passam pelo proxy (o resto do Chromium sai direto): o limite por IP é do
    # servidor do jogo. Desde ~meados de dezembro o `game.` não existe mais no DNS e o cliente
    # cai no relay `wss://levelingidle2d.com.br/ws` (Cloudflare): os dois passam pelo proxy.
    egress_hosts: str = "levelingidle2d.com.br,game.levelingidle2d.com.br"
    google_client_id: str = ""
    google_oidc_authorize_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    google_oidc_token_url: str = "https://oauth2.googleapis.com/token"  # noqa: S105 (a URL)
    google_oidc_jwks_url: str = "https://www.googleapis.com/oauth2/v3/certs"
    google_oidc_timeout_seconds: float = 10.0

    secrets_file: Path = Path("/run/leveling/secrets.env")
    data_dir: Path = Path("/data")

    game_url: str = "https://levelingidle2d.com.br/jogar"
    # Efeitos do jogo no navegador do keeper (dono, 29/11: "todos os slots"). É a mesma opção das
    # Configurações do jogo (Efeitos: Alto/Médio/Baixo, `leveling.fx-quality` no localStorage) e só
    # vale aqui, não no aparelho do jogador. O WebGL roda em software, e no "alto" (o padrão no PC:
    # luzes, partículas, tremor) a CPU ia ao teto e o ping a 11 a 25 s. Vazio = não mexe.
    game_fx_quality: Literal["", "alto", "medio", "baixo"] = "baixo"
    # Xvfb + X0tigervnc são do container; no desenvolvimento ficam desligados.
    manage_display: bool = True
    # Slot N usa a tela :(display_base + N - 1) e o servidor VNC em vnc_port_base + N - 1.
    display_base: int = 99
    screen_width: int = 1280
    screen_height: int = 720
    # Prioridade do desenho do jogo (app/cpuprio.py, teste de 01/12): nice das threads do processo
    # GPU do Chromium. A vaga do dono com mercado ligado (ou fazendo masmorra) desenha em 10; outra
    # vaga com a masmorra e a vez, em 15 (dono, 01/12: o mercado e o cérebro dele seguem ligados
    # enquanto o outro jogador faz masmorra); as vagas só de sessão, em 19. O JS da página fica em
    # 0 e ganha a CPU primeiro. GPU_PRIORITY=false desliga.
    gpu_priority: bool = True
    gpu_nice_feature: int = Field(default=10, ge=0, le=19)
    gpu_nice_dungeon: int = Field(default=15, ge=0, le=19)
    gpu_nice_session: int = Field(default=19, ge=0, le=19)
    vnc_host: str = "127.0.0.1"
    vnc_port_base: int = 5900
    novnc_dir: Path = Path("/usr/share/novnc")
    vnc_max_clients: int = 2
    # Quadros por segundo que o X0tigervnc manda a cada cliente da tela remota (teto).
    vnc_frame_rate: int = Field(default=30, ge=5, le=60)

    tick_seconds: float = 5.0

    # Rotina de mercado (app/market, docs/mercado/plano.md). Só os slots destes e-mails e só com a
    # conta ativa nestes caçadores. "shadow" calcula e registra sem clicar em postar/cancelar (F1).
    market_emails: str = ""
    market_game_users: str = ""
    market_mode: Literal["off", "shadow", "live"] = "off"
    # Jogadores que o robô nunca ultrapassa no book, no máximo empata (o acais, 25/11).
    market_friends: str = "acais"
    # Sem base (dono, 03/12: "o keeper pode usar todo meu dinheiro"): a carteira inteira é capital
    # de giro, e o que limita o robô são as 10 ordens de câmbio por lado (6 até 15/12) e as 200
    # chaves. Era 100💎 + 30M de ouro (29/11); o cristal já estava em 0 na stack desde 01/12. Um
    # valor acima de 0 (Env da stack) volta a deixar esse tanto fora do giro.
    market_base_diamonds: int = Field(default=0, ge=0)
    market_base_gold: int = Field(default=0, ge=0)
    # Cadência (regra 15): 2 min; com o mercado parado cresce até o teto; movimento volta a 2 min.
    market_min_interval_s: float = Field(default=120.0, ge=60, le=3600)
    market_max_interval_s: float = Field(default=900.0, ge=60, le=3600)

    # Cérebro do mercado (F5, plano seção 7): o Claude pela API, só por gatilho. Sem a chave o
    # cérebro fica parado e diz por quê no painel. A chave vem do arquivo de segredos
    # (`Secrets.anthropic_api_key`), nunca do Env: o Env aparece no Portainer e no docker inspect.
    brain_model: Literal["claude-opus-5-5", "claude-sonnet-5-5"] = "claude-opus-5-5"
    brain_effort: Literal["low", "medium", "high", "xhigh", "max"] = "xhigh"
    # Teto duro pelo custo medido (dono, 29/11): US$ 2,30 por dia e US$ 70 por mês (fuso do Brasil).
    brain_daily_usd: float = Field(default=2.30, gt=0, le=20)
    brain_monthly_usd: float = Field(default=70.0, gt=0, le=300)

    @cached_property
    def market_email_set(self) -> frozenset[str]:
        return frozenset(_emails(self.market_emails))

    @cached_property
    def market_user_set(self) -> frozenset[str]:
        return frozenset(
            u.strip().casefold() for u in self.market_game_users.split(",") if u.strip()
        )

    @cached_property
    def market_friend_set(self) -> frozenset[str]:
        return frozenset(u.strip().casefold() for u in self.market_friends.split(",") if u.strip())

    def market_enabled_for(self, email: str) -> bool:
        """Mercado e cérebro: só na vaga do dono (dono, 20/12: "somente na vaga 1, meu owner"),
        e só se ele está em MARKET_EMAILS. Outro e-mail na lista não liga nada."""
        return (
            self.market_mode != "off"
            and email == self.owner_email
            and email in self.market_email_set
        )

    @cached_property
    def admin_email_list(self) -> tuple[str, ...]:
        return _emails(self.admin_emails)

    @cached_property
    def admin_email_set(self) -> frozenset[str]:
        return frozenset(self.admin_email_list)

    @cached_property
    def allowed_email_set(self) -> frozenset[str]:
        return self.admin_email_set | frozenset(_emails(self.player_emails))

    @property
    def owner_email(self) -> str | None:
        """O dono: o primeiro de ADMIN_EMAILS. Os outros admins não usam a conta do arquivo."""
        return self.admin_email_list[0] if self.admin_email_list else None

    @cached_property
    def phone_map(self) -> dict[str, str]:
        """E-mail -> telefone (só dígitos, com o 55). Item que não parece telefone do Brasil fica
        de fora com um aviso no log, sem derrubar o boot."""
        phones: dict[str, str] = {}
        for item in self.player_phones.split(","):
            if not item.strip():
                continue
            email, sep, raw = item.partition("=")
            phone = br_phone(raw)
            if not sep or not email.strip() or phone is None:
                logger.warning("PLAYER_PHONES: item ignorado (formato email=telefone)")
                continue
            phones[email.strip().lower()] = phone
        return phones

    def phone_for(self, email: str) -> str | None:
        return self.phone_map.get(email)

    @property
    def public_origin(self) -> str:
        parts = urlsplit(self.public_url)
        return f"{parts.scheme}://{parts.netloc}"

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_origin}/auth/callback"

    def display_for(self, slot_id: int) -> str:
        return f":{self.display_base + slot_id - 1}"

    def vnc_port_for(self, slot_id: int) -> int:
        return self.vnc_port_base + slot_id - 1

    @model_validator(mode="after")
    def _market_only_for_the_owner(self) -> Settings:
        others = self.market_email_set - {self.owner_email}
        if others:
            # Aviso, não erro: um Env errado não pode derrubar o boot (rollback silencioso).
            logger.warning(
                "MARKET_EMAILS: mercado e cérebro só na vaga do dono; %d e-mail(s) ignorado(s)",
                len(others),
            )
        return self

    @model_validator(mode="after")
    def _egress_covers_extra_slots(self) -> Settings:
        if self.max_slots > self.direct_slots and not self.egress_proxy:
            raise ValueError("MAX_SLOTS acima de DIRECT_SLOTS exige EGRESS_PROXY (segundo IP)")
        for name, url in (("EGRESS_PROXY", self.egress_proxy),
                          ("EGRESS_PROXY_MAIN", self.egress_proxy_main)):  # fmt: skip
            if url:
                parts = urlsplit(url)
                if parts.scheme != "socks5" or not parts.hostname or not parts.port:
                    raise ValueError(f"{name} precisa ser socks5://host:porta")
        if self.egress_proxy and self.egress_proxy == self.egress_proxy_main:
            raise ValueError("EGRESS_PROXY e EGRESS_PROXY_MAIN: um IP cada, não o mesmo proxy")
        # 2 vagas por IP (dono, 19/12: "precisamos deixar 2 slots por IP").
        main = min(self.max_slots, self.direct_slots)
        if main > SLOTS_PER_IP or self.max_slots - main > SLOTS_PER_IP:
            raise ValueError(
                f"no máximo {SLOTS_PER_IP} vagas por IP: {main} no principal e "
                f"{self.max_slots - main} no segundo (MAX_SLOTS / DIRECT_SLOTS)"
            )
        return self

    def egress_for(self, slot_id: int) -> str | None:
        """O proxy de saída da vaga (socks5://host:porta), ou None para sair direto."""
        if slot_id <= self.direct_slots:
            return self.egress_proxy_main or None
        return self.egress_proxy or None

    def proxy_pac(self, slot_id: int) -> str | None:
        """PAC (como data: URL) para o Chromium do slot: só os hosts do jogo vão pelo proxy de
        saída do grupo da vaga; o resto sai direto. None para as vagas sem proxy."""
        proxy = self.egress_for(slot_id)
        if proxy is None:
            return None
        parts = urlsplit(proxy)
        hosts = ", ".join(json.dumps(h) for h in _emails(self.egress_hosts))
        pac = (
            "function FindProxyForURL(url, host) {"
            f" if ([{hosts}].indexOf(host.toLowerCase()) !== -1)"
            f' return "SOCKS5 {parts.hostname}:{parts.port}";'
            ' return "DIRECT"; }'
        )
        encoded = base64.b64encode(pac.encode()).decode()
        return f"data:application/x-ns-proxy-autoconfig;base64,{encoded}"


def br_phone(raw: str) -> str | None:
    """Telefone do Brasil em dígitos com o 55 (DDD + 8 ou 9 dígitos). None se não parecer um."""
    digits = re.sub(r"\D+", "", raw)
    if len(digits) in (10, 11):
        digits = "55" + digits
    if len(digits) not in (12, 13) or not digits.startswith("55"):
        return None
    return digits


def _emails(raw: str) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for item in raw.split(","):
        email = item.strip().lower()
        if email:
            seen.setdefault(email)
    return tuple(seen)


@dataclass(frozen=True)
class Secrets:
    game_username: str = ""
    game_password: str = field(default="", repr=False)
    google_client_secret: str = field(default="", repr=False)
    # Chave Fernet das senhas cadastradas pelo painel (só no arquivo de segredos, nunca no volume).
    data_key: str = field(default="", repr=False)
    # mtime do arquivo: o supervisor libera o login travado quando o dono troca a senha.
    version: float = 0.0
    # De onde veio o usuário/senha do jogo (slots.SOURCE_*); vazio fora dos slots.
    source: str = ""
    # WuzAPI (sessão do MegaPromoOz, a mesma do sesi-vagas): manda o pedido de acesso ao dono.
    wuzapi_base_url: str = ""
    wuzapi_session_token: str = field(default="", repr=False)
    # Chave da API do Claude para o cérebro do mercado (F5); vazia = cérebro parado.
    anthropic_api_key: str = field(default="", repr=False)

    @property
    def has_game_credentials(self) -> bool:
        return bool(self.game_username and self.game_password)


def _read_env_file(path: Path) -> dict[str, str]:
    """`CHAVE=valor` cru, como o install-secrets.sh grava: a senha vale byte a byte (sem aparar
    espaços nem aspas)."""
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        values[key.strip()] = value
    return values


def read_secrets(path: Path) -> Secrets:
    """Arquivo montado em produção; variáveis de ambiente no desenvolvimento. Nunca loga valores."""
    values = {key: os.environ.get(key, "") for key in SECRET_KEYS}
    version = 0.0
    try:
        version = path.stat().st_mtime
        file_values = _read_env_file(path)
    except FileNotFoundError:
        file_values = {}
    for key in SECRET_KEYS:
        if file_values.get(key):
            values[key] = file_values[key]
    return Secrets(
        game_username=values["GAME_USERNAME"].strip(),
        game_password=values["GAME_PASSWORD"],
        google_client_secret=values["GOOGLE_CLIENT_SECRET"].strip(),
        data_key=values["DATA_KEY"].strip(),
        version=version,
        wuzapi_base_url=values["WUZAPI_BASE_URL"].strip(),
        wuzapi_session_token=values["WUZAPI_SESSION_TOKEN"].strip(),
        anthropic_api_key=values["ANTHROPIC_API_KEY"].strip(),
    )
