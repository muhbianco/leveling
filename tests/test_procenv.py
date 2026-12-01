from __future__ import annotations

from app.procenv import child_env


def test_children_get_only_the_listed_variables() -> None:
    # O Chromium abre o jogo (página de terceiro): nada do Env do keeper além da lista fechada.
    keeper_env = {
        "PATH": "/opt/venv/bin:/usr/bin",
        "HOME": "/home/app",
        "TZ": "America/Sao_Paulo",
        "ANTHROPIC_API_KEY": "sk-ant-nao-pode",
        "PLAYER_PHONES": "a@x.com=5511999990000",
        "GOOGLE_CLIENT_ID": "id",
        "SECRETS_FILE": "/run/leveling/secrets.env",
    }
    env = child_env({"DISPLAY": ":11", "LANG": "pt_BR.UTF-8"}, source=keeper_env)
    assert env == {
        "PATH": "/opt/venv/bin:/usr/bin",
        "HOME": "/home/app",
        "TZ": "America/Sao_Paulo",
        "DISPLAY": ":11",
        "LANG": "pt_BR.UTF-8",
    }
    assert child_env(source={"ANTHROPIC_API_KEY": "x"}) == {}
