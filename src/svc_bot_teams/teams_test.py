"""Testa o fluxo do Workflows com um aviso de mentira, sem consultar o GLPI.

    glpi-teams-test --print                    # mostra o JSON enviado (para montar o fluxo)
    glpi-teams-test --to ana@empresa.com       # manda um cartão de teste para esse e-mail

Lê TEAMS_WORKFLOW_URL do .env. Use o seu próprio e-mail para não incomodar ninguém.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime

from dotenv import load_dotenv

from .glpi import GlpiUser, TicketSummary
from .glpi.client import normalize_base_url
from .teams import (
    WEBHOOK_ENV,
    TeamsNotifyError,
    TeamsWorkflowNotifier,
    build_payload,
    load_webhook_url,
)
from .watcher import Notification

_PLACEHOLDER_EMAIL = "tecnico@empresa.com"


def _sample(email: str) -> Notification:
    glpi_url = os.environ.get("GLPI_URL", "").strip()
    base = normalize_base_url(glpi_url)[: -len("/apirest.php")] if glpi_url else "https://glpi.exemplo"
    tech = GlpiUser(id=0, login="teste", emails=[email], display_name="Teste")
    ticket = TicketSummary(
        id=0,
        title="Teste do aviso de chamados (pode ignorar)",
        status=2,
        status_label="Em atendimento",
        opened_at=f"{datetime.now():%Y-%m-%d %H:%M:%S}",
        updated_at=None,
        url=f"{base}/front/ticket.form.php?id=0",
        requester="Fulano de Tal",
        category="Tecnologia e Inovação > Incidentes e Suporte Técnico",
        description=(
            "Bom dia,\n"
            "A impressora do setor não está imprimindo desde hoje cedo.\n"
            "Já reiniciei o equipamento e o erro continua."
        ),
    )
    return Notification(tech, ticket)


async def _send(url: str, notification: Notification) -> int:
    async with TeamsWorkflowNotifier(url) as notifier:
        try:
            await notifier.send(notification)
        except TeamsNotifyError as error:
            print(f"Falhou: {error}", file=sys.stderr)
            return 1
    print("O Workflows aceitou o pedido. Veja o cartão no Teams (e o histórico de execuções do fluxo).")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="glpi-teams-test", description=__doc__.splitlines()[0])
    parser.add_argument("--to", help="e-mail que recebe o cartão de teste")
    parser.add_argument("--print", dest="show", action="store_true", help="só mostra o JSON, sem enviar")
    parser.add_argument(
        "--card",
        action="store_true",
        help="com --print, mostra só o cartão (para colar no Adaptive Cards Designer)",
    )
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    if not args.show and not args.to:
        parser.error("informe --to <e-mail> (ou --print para só ver o JSON).")

    load_dotenv()
    notification = _sample(args.to or _PLACEHOLDER_EMAIL)
    if args.show:
        payload = build_payload(notification)
        shown = payload["attachments"][0]["content"] if args.card else payload
        print(json.dumps(shown, ensure_ascii=False, indent=2))
        return 0

    try:
        url = load_webhook_url()
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    if url is None:
        print(f"Defina {WEBHOOK_ENV} no .env (URL do fluxo do Workflows).", file=sys.stderr)
        return 1
    return asyncio.run(_send(url, notification))


if __name__ == "__main__":
    sys.exit(main())
