#!/usr/bin/env python3
"""Leva a ANTHROPIC_API_KEY do cérebro do mercado (F5) para o Env da stack `leveling` no Portainer,
na hel1. Nenhum valor vai para a tela: só o nome da chave e o que o portainer-stack-update.py
imprime (ids, nomes de chave, hashes).

  python3 infra/set_brain_key.py --from /dev/shm/claude.env [--dry-run]

- O arquivo tem uma linha `ANTHROPIC_API_KEY=sk-ant-...` (ou só a chave). O dono cria o arquivo na
  hel1 (o Claude nunca vê o valor).
- O Env vivo da stack é preservado (o atualizador mescla) e o YAML vivo é reenviado como está: o
  keeper só lê a chave com o YAML do repo que tem `ANTHROPIC_API_KEY: ${ANTHROPIC_API_KEY:-}`
  (rodar antes do deploy dele evita um reinício a mais).
- Depois do update ok (fora do --dry-run), o arquivo é sobrescrito e apagado. O intermediário vive
  em /dev/shm e some no fim.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import subprocess
import sys
import tempfile

STACK = "leveling"
KEY = "ANTHROPIC_API_KEY"
UPDATER = "/usr/src/hel1-ops/scripts/portainer-stack-update.py"
VALUE = re.compile(r"^sk-ant-[A-Za-z0-9_-]{20,}$")


def read_key(path: pathlib.Path) -> str | None:
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        value = line.split("=", 1)[1] if "=" in line else line
        value = value.strip().strip('"').strip("'")
        if VALUE.match(value):
            return value
    return None


def shred(path: pathlib.Path) -> None:
    size = path.stat().st_size
    with path.open("r+b") as fh:
        fh.write(os.urandom(size))
        fh.flush()
        os.fsync(fh.fileno())
    path.unlink()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--from", dest="source", required=True, type=pathlib.Path)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    source: pathlib.Path = args.source
    if not source.is_file():
        print(f"arquivo não encontrado: {source}", file=sys.stderr)
        return 2
    value = read_key(source)
    if value is None:
        print(f"{KEY}: nenhuma linha com uma chave sk-ant-... no arquivo", file=sys.stderr)
        return 2
    fd, tmp_name = tempfile.mkstemp(prefix="leveling-brain-", suffix=".env", dir="/dev/shm")
    tmp = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{KEY}={value}\n")
        os.chmod(tmp, 0o600)
        command = [sys.executable, UPDATER, "--stack", STACK, "--env-file", str(tmp)]
        if args.dry_run:
            command.append("--dry-run")
        print(f"{KEY}: lido de {source.name}; enviando para o Env da stack {STACK}")
        result = subprocess.run(command, check=False)  # noqa: S603 - comando fixo, sem shell
    finally:
        if tmp.exists():
            shred(tmp)
    if result.returncode != 0:
        print("o atualizador falhou; o arquivo de origem ficou", file=sys.stderr)
        return result.returncode
    if not args.dry_run:
        shred(source)
        print(f"{source.name} apagado")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
