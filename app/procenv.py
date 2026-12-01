"""Ambiente dos processos filhos do keeper (Chromium, Xvfb, TigerVNC): só o que eles usam.

O keeper roda com o Env da stack inteiro (e-mails e telefones dos jogadores, e o que mais entrar
nele um dia). Nada disso vai para um processo que abre página de terceiro (o jogo) ou serve a tela
remota: a lista é fechada e o resto fica de fora. Os segredos nem estão no Env, vêm do arquivo
montado (`app.config.read_secrets`). Em 01/12 a `ANTHROPIC_API_KEY` esteve no Env da stack, e o
Chromium herdava a variável junto com o `os.environ` inteiro.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

CHILD_ENV_KEYS = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TZ",
    "TMPDIR",
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "FONTCONFIG_PATH",
    "FONTCONFIG_FILE",
)


def child_env(
    extra: Mapping[str, str] | None = None, source: Mapping[str, str] | None = None
) -> dict[str, str]:
    """As variáveis da lista que existirem em `source` (o ambiente do keeper) mais `extra`."""
    env = os.environ if source is None else source
    picked = {key: env[key] for key in CHILD_ENV_KEYS if key in env}
    if extra:
        picked.update(extra)
    return picked
