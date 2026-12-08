"""Acompanha chamados atribuídos aos técnicos da TI e mostra os avisos no console.

    glpi-watch            # fica consultando o GLPI até Ctrl+C
    glpi-watch --once     # faz uma consulta e termina

É o ensaio do bot: a detecção é a mesma que vai alimentar o Teams. Lê o .env
(GLPI_URL, tokens, GLPI_TECH_GROUP, NOTIFY_DB_PATH, POLL_INTERVAL_SECONDS).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime

from dotenv import load_dotenv

from .glpi import GlpiClient, GlpiError, load_glpi_config
from .watcher import AssignmentWatcher, NotifiedStore, Notification, load_watch_settings


def _print_notification(notification: Notification) -> None:
    tech, ticket = notification.technician, notification.ticket
    print(f"\n[{datetime.now():%H:%M:%S}] Novo chamado para {tech.display_name or tech.login}")
    print(f"  #{ticket.id} [{ticket.status_label}] {ticket.title}")
    print(f"  requerente: {ticket.requester or '-'}  aberto: {ticket.opened_at or '-'}")
    print(f"  {ticket.url}")


async def _run(once: bool, interval: int | None) -> int:
    settings = load_watch_settings()
    wait = interval if interval is not None else settings.interval_seconds
    store = NotifiedStore(settings.db_path)
    try:
        async with GlpiClient(load_glpi_config()) as glpi:
            watcher = AssignmentWatcher(glpi, store)
            group = settings.tech_group_id if settings.tech_group_id is not None else settings.tech_group
            label = f"ID {group}" if isinstance(group, int) else f'"{group}"'
            print(
                f"Grupo {label}, consulta a cada {wait}s, "
                f"memória em {settings.db_path}. Ctrl+C para parar."
            )
            while True:
                try:
                    technicians = await glpi.list_group_members(group)
                    pending = await watcher.poll(technicians)
                except GlpiError as error:
                    print(f"[{datetime.now():%H:%M:%S}] Erro do GLPI: {error}", file=sys.stderr)
                    if once:
                        return 1
                else:
                    for notification in pending:
                        _print_notification(notification)
                        watcher.confirm(notification)  # aqui entrará o envio ao Teams
                    if once:
                        print(
                            f"{len(technicians)} técnico(s) monitorado(s); "
                            f"{len(pending)} aviso(s) neste ciclo."
                        )
                        return 0
                await asyncio.sleep(wait)
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="glpi-watch", description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="consulta uma vez e termina")
    parser.add_argument("--interval", type=int, help="segundos entre consultas (sobrepõe o .env)")
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    load_dotenv()
    try:
        return asyncio.run(_run(args.once, args.interval))
    except KeyboardInterrupt:
        print("\nEncerrado.")
        return 0
    except GlpiError as error:
        print(f"Erro do GLPI: {error}", file=sys.stderr)
    except ValueError as error:  # configuração ausente/inválida
        print(error, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
