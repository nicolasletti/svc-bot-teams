"""Acompanha chamados atribuídos aos técnicos da TI e avisa cada um no Teams.

    glpi-watch              # fica consultando o GLPI até Ctrl+C
    glpi-watch --once       # faz uma consulta e termina
    glpi-watch --console    # só mostra os avisos na tela (ensaio, não envia ao Teams)

Lê o .env (GLPI_URL, tokens, GLPI_TECH_GROUP_ID, TEAMS_WORKFLOW_URL, NOTIFY_DB_PATH,
POLL_INTERVAL_SECONDS). Com --console o aviso também conta como "entregue".
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from contextlib import AsyncExitStack
from datetime import datetime

from dotenv import load_dotenv

from .glpi import GlpiClient, GlpiError, load_glpi_config
from .teams import (
    WEBHOOK_ENV,
    MissingRecipientError,
    TeamsNotifyError,
    TeamsWorkflowNotifier,
    load_webhook_url,
)
from .watcher import AssignmentWatcher, NotifiedStore, Notification, load_watch_settings


def _stamp() -> str:
    return f"[{datetime.now():%H:%M:%S}]"


def _print_notification(notification: Notification) -> None:
    tech, ticket = notification.technician, notification.ticket
    print(f"\n{_stamp()} Novo chamado para {tech.display_name or tech.login}")
    print(f"  #{ticket.id} [{ticket.status_label}] {ticket.title}")
    print(f"  requerente: {ticket.requester or '-'}  aberto: {ticket.opened_at or '-'}")
    print(f"  {ticket.url}")


async def deliver(
    pending: list[Notification],
    watcher: AssignmentWatcher,
    notifier: TeamsWorkflowNotifier | None,
    warned_without_email: set[int],
) -> int:
    """Entrega os avisos e confirma só os que deram certo. Devolve quantos foram.

    Sem ``notifier`` (modo --console) o aviso é só impresso. Se o envio falhar, o aviso
    não é confirmado e volta no próximo ciclo.
    """
    delivered = 0
    for notification in pending:
        tech, ticket = notification.technician, notification.ticket
        if notifier is not None:
            try:
                await notifier.send(notification)
            except MissingRecipientError as error:
                if tech.id not in warned_without_email:  # avisa uma vez, não a cada ciclo
                    warned_without_email.add(tech.id)
                    print(f"{_stamp()} {error} Vou enviar assim que ele tiver e-mail.", file=sys.stderr)
                continue
            except TeamsNotifyError as error:
                print(
                    f"{_stamp()} Não enviei o #{ticket.id} a {tech.display_name or tech.login}: "
                    f"{error} Tento de novo no próximo ciclo.",
                    file=sys.stderr,
                )
                continue
        _print_notification(notification)
        if notifier is not None:
            print("  enviado ao Workflows do Teams")
        watcher.confirm(notification)
        delivered += 1
    return delivered


async def _run(once: bool, interval: int | None, console: bool) -> int:
    settings = load_watch_settings()
    webhook = None if console else load_webhook_url()
    if webhook is None and not console:
        raise ValueError(
            f"Defina {WEBHOOK_ENV} no .env (URL do fluxo do Workflows) "
            "ou use --console para só ver os avisos na tela."
        )
    wait = interval if interval is not None else settings.interval_seconds
    store = NotifiedStore(settings.db_path)
    warned_without_email: set[int] = set()
    try:
        async with AsyncExitStack() as stack:
            glpi = await stack.enter_async_context(GlpiClient(load_glpi_config()))
            notifier = (
                await stack.enter_async_context(TeamsWorkflowNotifier(webhook)) if webhook else None
            )
            watcher = AssignmentWatcher(glpi, store)
            group = settings.tech_group_id if settings.tech_group_id is not None else settings.tech_group
            label = f"ID {group}" if isinstance(group, int) else f'"{group}"'
            print(
                f"Grupo {label}, consulta a cada {wait}s, memória em {settings.db_path}, "
                f"destino: {'console' if notifier is None else 'Teams (Workflows)'}. "
                "Ctrl+C para parar."
            )
            while True:
                try:
                    technicians = await glpi.list_group_members(group)
                    pending = await watcher.poll(technicians)
                except GlpiError as error:
                    print(f"{_stamp()} Erro do GLPI: {error}", file=sys.stderr)
                    if once:
                        return 1
                else:
                    delivered = await deliver(pending, watcher, notifier, warned_without_email)
                    if once:
                        print(
                            f"{len(technicians)} técnico(s) monitorado(s); "
                            f"{len(pending)} aviso(s) neste ciclo, {delivered} entregue(s)."
                        )
                        return 0 if delivered == len(pending) else 1
                await asyncio.sleep(wait)
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="glpi-watch", description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="consulta uma vez e termina")
    parser.add_argument("--interval", type=int, help="segundos entre consultas (sobrepõe o .env)")
    parser.add_argument(
        "--console", action="store_true", help="só mostra os avisos na tela, sem enviar ao Teams"
    )
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    load_dotenv()
    try:
        return asyncio.run(_run(args.once, args.interval, args.console))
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
