"""Envia os avisos ao Teams pelo Workflows (Power Automate).

O servidor chama o fluxo por HTTPS (conexão de saída; nada precisa ser exposto na
internet nem instalado em cada técnico). O fluxo recebe o JSON abaixo e posta o
cartão no chat do técnico:

    {
      "recipient": "ana@empresa.com",   # e-mail do técnico no GLPI
      "card": { ...Adaptive Card... },  # cartão pronto, é só repassar ao Teams
      "ticket_id": 23, "title": "...", "url": "...", "technician": "Ana Souza"
    }

Atenção: o Workflows responde assim que *recebe* o pedido. Um HTTP 2xx significa
"o fluxo aceitou", não "o cartão chegou ao técnico"; falhas depois disso só
aparecem no histórico de execuções do fluxo.
"""

from __future__ import annotations

import os
import ssl
from collections.abc import Mapping
from typing import Any

import httpx

from .watcher import Notification

WEBHOOK_ENV = "TEAMS_WORKFLOW_URL"
_TITLE_MAX = 200


class TeamsNotifyError(Exception):
    """Falha ao entregar o aviso ao Workflows."""


class MissingRecipientError(TeamsNotifyError):
    """O técnico não tem e-mail no GLPI, então o fluxo não sabe para quem postar."""


def load_webhook_url(env: Mapping[str, str] | None = None) -> str | None:
    """URL do fluxo no .env (TEAMS_WORKFLOW_URL), ou ``None`` se não estiver definida."""
    env = os.environ if env is None else env
    url = env.get(WEBHOOK_ENV, "").strip()
    if not url:
        return None
    if not url.lower().startswith("https://"):
        # Sem repetir o valor: a URL do fluxo é um segredo.
        raise ValueError(f"{WEBHOOK_ENV} deve começar com https://")
    return url


def recipient_of(notification: Notification) -> str:
    tech = notification.technician
    if not tech.emails:
        raise MissingRecipientError(
            f"{tech.display_name or tech.login} não tem e-mail cadastrado no GLPI."
        )
    return tech.emails[0]


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_card(notification: Notification) -> dict[str, Any]:
    ticket = notification.ticket
    facts = [
        {"title": "Status", "value": ticket.status_label},
        {"title": "Requerente", "value": ticket.requester or "-"},
        {"title": "Aberto em", "value": ticket.opened_at or "-"},
    ]
    return {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.4",
        "msteams": {"width": "Full"},
        "body": [
            {
                "type": "TextBlock",
                "text": "Novo chamado atribuído a você",
                "weight": "Bolder",
                "size": "Medium",
            },
            {
                "type": "TextBlock",
                "text": f"#{ticket.id} - {_short(ticket.title, _TITLE_MAX)}",
                "weight": "Bolder",
                "wrap": True,
            },
            {"type": "FactSet", "facts": facts},
        ],
        "actions": [{"type": "Action.OpenUrl", "title": "Abrir no GLPI", "url": ticket.url}],
    }


def build_payload(notification: Notification) -> dict[str, Any]:
    tech, ticket = notification.technician, notification.ticket
    return {
        "recipient": recipient_of(notification),
        "card": build_card(notification),
        "ticket_id": ticket.id,
        "title": ticket.title,
        "url": ticket.url,
        "technician": tech.display_name or tech.login,
    }


class TeamsWorkflowNotifier:
    """Entrega cada aviso ao fluxo do Workflows. Use como ``async with``."""

    def __init__(self, url: str, http: httpx.AsyncClient | None = None):
        self._url = url
        if http is None:
            import truststore  # certificados do Windows: proxies com inspeção de TLS

            http = httpx.AsyncClient(
                timeout=20.0, verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            )
            self._owns_http = True
        else:
            self._owns_http = False
        self._http = http

    async def __aenter__(self) -> TeamsWorkflowNotifier:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def send(self, notification: Notification) -> None:
        """Envia o aviso; levanta ``TeamsNotifyError`` se o fluxo não o aceitar."""
        payload = build_payload(notification)
        try:
            response = await self._http.post(self._url, json=payload)
        except httpx.HTTPError as error:
            # Só o tipo do erro: a mensagem pode conter a URL, que é um segredo.
            raise TeamsNotifyError(
                f"não consegui falar com o Workflows ({type(error).__name__}); "
                "confira a internet/proxy do servidor."
            ) from None
        if not response.is_success:
            raise TeamsNotifyError(
                f"o Workflows respondeu HTTP {response.status_code}: {response.text[:200]}"
            )
