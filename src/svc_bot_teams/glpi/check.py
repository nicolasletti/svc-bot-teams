"""Verifica a integração com o GLPI sem precisar do Teams.

    glpi-check <email> [--all]

Lê GLPI_URL, GLPI_APP_TOKEN e GLPI_USER_TOKEN do arquivo .env (ou do ambiente).
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from dotenv import load_dotenv

from .client import GlpiClient, GlpiError
from .config import load_glpi_config


async def _run(email: str, include_closed: bool) -> int:
    async with GlpiClient(load_glpi_config()) as client:
        full = await client.get_full_session()
        session = full.get("session") or {}
        profile = (session.get("glpiactiveprofile") or {}).get("name", "?")
        print("Sessão aberta.")
        print(f"  usuário de serviço (id): {session.get('glpiID', '?')}")
        print(f"  perfil ativo: {profile}")

        user = await client.find_user_by_email(email)
        if user is None:
            print(f'\nNenhum usuário do GLPI com o e-mail exato "{email}".')
            return 2
        print(f"\nUsuário: {user.login} (id {user.id})")

        result = await client.list_tickets(user.id, status="all" if include_closed else "open")
        print(f"Chamados ({'todos' if include_closed else 'abertos'}): {result.total}")
        for t in result.tickets:
            print(f"  #{t.id} [{t.status_label}] {t.title}")
            print(f"      aberto: {t.opened_at or '-'}  atualizado: {t.updated_at or '-'}")
            print(f"      {t.url}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="glpi-check", description=__doc__.splitlines()[0])
    parser.add_argument("email", help="e-mail do colaborador no GLPI")
    parser.add_argument("--all", action="store_true", help="inclui chamados solucionados/fechados")
    args = parser.parse_args(argv)

    # Evita acentos quebrados em consoles Windows com codepage antiga.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    load_dotenv()
    try:
        return asyncio.run(_run(args.email, args.all))
    except GlpiError as error:
        code = f" ({error.code})" if error.code else ""
        print(f"Erro do GLPI{code}: {error}", file=sys.stderr)
    except ValueError as error:  # configuração ausente
        print(error, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
