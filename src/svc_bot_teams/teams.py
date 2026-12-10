"""Envia os avisos ao Teams pelo Workflows (Power Automate).

O servidor chama o fluxo por HTTPS (conexão de saída; nada precisa ser exposto na
internet nem instalado em cada técnico). O fluxo recebe o JSON abaixo e posta o
cartão no chat do técnico:

    {
      "type": "message",
      "attachments": [{ "contentType": "application/vnd.microsoft.card.adaptive",
                        "contentUrl": null, "content": { ...Adaptive Card... } }],
      "recipient": "ana@empresa.com",   # e-mail do técnico no GLPI
      "ticket_id": 23, "title": "...", "url": "...", "technician": "Ana Souza"
    }

No fluxo: destinatário = triggerBody()?['recipient'] e
cartão = triggerBody()?['attachments']?[0]?['content'].

Atenção: o Workflows responde assim que *recebe* o pedido. Um HTTP 2xx significa
"o fluxo aceitou", não "o cartão chegou ao técnico"; falhas depois disso só
aparecem no histórico de execuções do fluxo.
"""

from __future__ import annotations

import base64
import os
import ssl
from collections.abc import Mapping
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

import httpx

from .watcher import Notification

WEBHOOK_ENV = "TEAMS_WORKFLOW_URL"
_TITLE_MAX = 200
_ASSETS = Path(__file__).parent / "assets"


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


@cache
def _image_data_uri(name: str) -> str:
    """Imagem do pacote como ``data:`` URI, para o cartão não depender de hospedagem.

    O Teams não carrega imagens de links privados (SharePoint/OneDrive), e o cartão
    inteiro aceita até ~28 KB; por isso as imagens ficam pequenas.
    """
    data = (_ASSETS / name).read_bytes()
    return "data:image/png;base64," + base64.b64encode(data).decode("ascii")


def _format_date(value: str | None) -> str:
    """'2026-12-08 08:00:00' (formato do GLPI) vira '08/12/2026 08:00'."""
    if not value:
        return "-"
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return value


def _field(label: str, value: str) -> dict[str, Any]:
    """Coluna 'RÓTULO em cima, valor embaixo', como nos cartões de equipamentos."""
    return {
        "type": "Column",
        "width": "stretch",
        "items": [
            {
                "type": "TextBlock",
                "text": label.upper(),
                "size": "Small",
                "weight": "Bolder",
                "isSubtle": True,
                "spacing": "None",
            },
            {"type": "TextBlock", "text": value, "weight": "Bolder", "wrap": True, "spacing": "None"},
        ],
    }


def build_card(notification: Notification) -> dict[str, Any]:
    ticket = notification.ticket
    header = {
        "type": "Container",
        "bleed": True,
        "minHeight": "56px",
        "verticalContentAlignment": "Center",
        "backgroundImage": {"url": _image_data_uri("header.png"), "fillMode": "Cover"},
        "items": [
            {
                "type": "ColumnSet",
                "columns": [
                    {
                        "type": "Column",
                        "width": "stretch",
                        "verticalContentAlignment": "Center",
                        "items": [
                            {
                                "type": "TextBlock",
                                "text": "CHAMADO ATRIBUÍDO",
                                "size": "Small",
                                "weight": "Bolder",
                                "color": "Warning",
                                "spacing": "None",
                            },
                            {
                                "type": "TextBlock",
                                "text": "Novo chamado para você",
                                "size": "Medium",
                                "weight": "Bolder",
                                "color": "Light",
                                "wrap": True,
                                "spacing": "None",
                            },
                        ],
                    },
                    {
                        "type": "Column",
                        "width": "auto",
                        "verticalContentAlignment": "Center",
                        "items": [
                            {
                                "type": "Image",
                                "url": _image_data_uri("logo.png"),
                                "height": "24px",
                                "altText": "Rottas",
                            }
                        ],
                    },
                ],
            }
        ],
    }
    ticket_box = {
        "type": "Container",
        "style": "emphasis",
        "spacing": "Medium",
        "items": [
            {
                "type": "TextBlock",
                "text": f"#{ticket.id} · {_short(ticket.title, _TITLE_MAX)}",
                "weight": "Bolder",
                "wrap": True,
            },
            {
                "type": "ColumnSet",
                "spacing": "Small",
                "columns": [
                    _field("Status", ticket.status_label),
                    _field("Requerente", ticket.requester or "-"),
                    _field("Aberto em", _format_date(ticket.opened_at)),
                ],
            },
        ],
    }
    footer = {
        "type": "TextBlock",
        "text": "Aviso automático do GLPI. Abra o chamado para atender ou responder.",
        "size": "Small",
        "isSubtle": True,
        "wrap": True,
        "spacing": "Medium",
    }
    return {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.4",
        "msteams": {"width": "Full"},
        "body": [header, ticket_box, footer],
        "actions": [{"type": "Action.OpenUrl", "title": "Abrir chamado", "url": ticket.url}],
    }


def build_payload(notification: Notification) -> dict[str, Any]:
    """JSON no formato que o gatilho de webhook do Teams documenta, mais o destinatário.

    https://learn.microsoft.com/connectors/teams (trigger "When a Teams webhook
    request is received"): ``type`` = "message" e o cartão dentro de ``attachments``.
    """
    tech, ticket = notification.technician, notification.ticket
    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "contentUrl": None,
                "content": build_card(notification),
            }
        ],
        "recipient": recipient_of(notification),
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
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            # Só o tipo do erro: a mensagem pode conter a URL, que é um segredo.
            raise TeamsNotifyError(
                f"não consegui falar com o Workflows ({type(error).__name__}); "
                "confira a internet/proxy do servidor."
            ) from None
        if not response.is_success:
            raise TeamsNotifyError(
                f"o Workflows respondeu HTTP {response.status_code}: {response.text[:200]}"
            )
