"""Acompanha chamados atribuídos aos técnicos da TI e avisa cada um no Teams.

    glpi-watch              # fica consultando o GLPI até Ctrl+C
    glpi-watch --once       # faz uma consulta e termina
    glpi-watch --console    # só mostra os avisos na tela (ensaio, não envia ao Teams)
    glpi-watch --log-file logs/glpi-watch.log    # também grava em arquivo

Lê o .env (GLPI_URL, tokens, GLPI_TECH_GROUP_ID, TEAMS_WORKFLOW_URL, NOTIFY_DB_PATH,
POLL_INTERVAL_SECONDS). Com --console o aviso também conta como "entregue".
Para rodar como serviço no Windows, veja scripts/instalar-tarefa.ps1.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from contextlib import AsyncExitStack
from dataclasses import replace
from logging.handlers import RotatingFileHandler
from pathlib import Path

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

logger = logging.getLogger(__name__)

_LOG_MAX_BYTES = 1_000_000
_LOG_BACKUPS = 5


def setup_logging(log_file: str | None = None) -> None:
    """Mensagens na tela e, se pedido, em arquivo com rotação (5 x 1 MB)."""
    handlers: list[logging.Handler] = []
    if sys.stdout is not None:  # sem console (pythonw) não há tela
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
        handlers.append(console)
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        file = RotatingFileHandler(
            log_file, maxBytes=_LOG_MAX_BYTES, backupCount=_LOG_BACKUPS, encoding="utf-8"
        )
        file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        handlers.append(file)
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)
    # O httpx registra a URL de cada requisição em INFO, e a URL do fluxo é um segredo.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


async def deliver(
    pending: list[Notification],
    watcher: AssignmentWatcher,
    notifier: TeamsWorkflowNotifier | None,
    warned_without_email: set[int],
) -> int:
    """Entrega os avisos e confirma só os que deram certo. Devolve quantos foram.

    Sem ``notifier`` (modo --console) o aviso é só registrado. Se o envio falhar, o
    aviso não é confirmado e volta no próximo ciclo.
    """
    delivered = 0
    for notification in pending:
        tech, ticket = notification.technician, notification.ticket
        name = tech.display_name or tech.login
        if notifier is not None:
            try:
                await notifier.send(notification)
            except MissingRecipientError as error:
                if tech.id not in warned_without_email:  # avisa uma vez, não a cada ciclo
                    warned_without_email.add(tech.id)
                    logger.warning("%s Vou enviar assim que houver e-mail.", error)
                continue
            except TeamsNotifyError as error:
                logger.warning(
                    "Não enviei o #%s a %s: %s Tento de novo no próximo ciclo.",
                    ticket.id,
                    name,
                    error,
                )
                continue
        logger.info(
            "%s: #%s [%s] %s | requerente: %s | %s",
            "Aviso (só tela)" if notifier is None else "Enviado ao Teams",
            ticket.id,
            ticket.status_label,
            ticket.title,
            ticket.requester or "-",
            f"para {name}",
        )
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
    first_success = True
    try:
        async with AsyncExitStack() as stack:
            glpi = await stack.enter_async_context(GlpiClient(load_glpi_config()))
            notifier = (
                await stack.enter_async_context(TeamsWorkflowNotifier(webhook)) if webhook else None
            )
            watcher = AssignmentWatcher(glpi, store)
            group = settings.tech_group_id if settings.tech_group_id is not None else settings.tech_group
            label = f"ID {group}" if isinstance(group, int) else f'"{group}"'
            logger.info(
                "Iniciado: grupo %s, consulta a cada %ss, memória em %s, destino: %s.",
                label,
                wait,
                settings.db_path,
                "console" if notifier is None else "Teams (Workflows)",
            )
            while True:
                try:
                    technicians = await glpi.list_group_members(group)
                    # Categoria e descrição são lidas só para o que vai ser avisado.
                    pending = [
                        replace(item, ticket=await glpi.with_details(item.ticket))
                        for item in await watcher.poll(technicians)
                    ]
                    delivered = await deliver(pending, watcher, notifier, warned_without_email)
                except GlpiError as error:
                    logger.error("Erro do GLPI: %s", error)
                    if once:
                        return 1
                except Exception:  # um erro inesperado não deve derrubar o serviço
                    logger.exception("Erro inesperado. Tento de novo no próximo ciclo.")
                    if once:
                        return 1
                else:
                    if once:
                        logger.info(
                            "%s técnico(s) monitorado(s); %s aviso(s) neste ciclo, %s entregue(s).",
                            len(technicians),
                            len(pending),
                            delivered,
                        )
                        return 0 if delivered == len(pending) else 1
                    if first_success:  # confirma no log que o serviço está consultando
                        first_success = False
                        logger.info("Primeira consulta ok: %s técnico(s).", len(technicians))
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
    parser.add_argument("--log-file", help="grava as mensagens também neste arquivo")
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding="utf-8", errors="replace")

    setup_logging(args.log_file)
    load_dotenv()
    try:
        return asyncio.run(_run(args.once, args.interval, args.console))
    except KeyboardInterrupt:
        logger.info("Encerrado.")
        return 0
    except GlpiError as error:
        logger.error("Erro do GLPI: %s", error)
    except ValueError as error:  # configuração ausente/inválida
        logger.error("%s", error)
    except Exception:  # sem tela, é o log que conta por que não subiu
        logger.exception("Falha ao iniciar.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
