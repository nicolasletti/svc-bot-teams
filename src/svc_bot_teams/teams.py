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

from .avatar import avatar_png
from .watcher import Notification

WEBHOOK_ENV = "TEAMS_WORKFLOW_URL"
_TITLE_MAX = 200
# A descrição é um resumo: o cartão tem limite de ~28 KB e o resto se lê no GLPI.
_DESCRIPTION_MAX_CHARS = 500
_DESCRIPTION_MAX_LINES = 8
#: Não contam como nome nas iniciais.
_PARTICLES = {"da", "das", "de", "do", "dos", "e"}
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


def _data_uri(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


@cache
def _image_data_uri(name: str) -> str:
    """Imagem do pacote como ``data:`` URI, para o cartão não depender de hospedagem.

    O Teams não carrega imagens de links privados (SharePoint/OneDrive), e o cartão
    inteiro aceita até ~28 KB; por isso as imagens ficam pequenas.
    """
    return _data_uri((_ASSETS / name).read_bytes())


def _format_date(value: str | None) -> str:
    """'2026-12-08 08:00:00' (formato do GLPI) vira '08/12/2026 08:00'."""
    if not value:
        return "-"
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return value


def _label(text: str) -> dict[str, Any]:
    return {
        "type": "TextBlock",
        "text": text.upper(),
        "size": "Small",
        "weight": "Bolder",
        "isSubtle": True,
        "spacing": "None",
    }


def _value(text: str) -> dict[str, Any]:
    return {"type": "TextBlock", "text": text, "weight": "Bolder", "wrap": True, "spacing": "None"}


def _plain_text(text: str, **style: str) -> dict[str, Any]:
    """Texto que veio do GLPI, mostrado exatamente como foi escrito.

    ``TextBlock`` interpreta Markdown, e um título como ``[clique aqui](http://...)``
    viraria um link disfarçado dentro do aviso. ``RichTextBlock`` não interpreta.
    """
    return {
        "type": "RichTextBlock",
        "spacing": "None",
        "inlines": [{"type": "TextRun", "text": text, **style}],
    }


def _field(label: str, value: str) -> dict[str, Any]:
    """Coluna 'RÓTULO em cima, valor embaixo', como nos cartões de equipamentos."""
    return {"type": "Column", "width": "stretch", "items": [_label(label), _value(value)]}


def _initials(name: str) -> str:
    """Primeira letra do primeiro e do último nome ("Maria da Silva" -> "MS")."""
    first_person = name.split(",")[0]
    words = [w for w in first_person.split() if w[0].isalpha() and w.lower() not in _PARTICLES]
    if not words:
        return "?"
    return (words[0][0] + (words[-1][0] if len(words) > 1 else "")).upper()


def _person_block(label: str, name: str) -> dict[str, Any]:
    """Círculo com as iniciais e o nome ao lado, como nos cartões de equipamentos."""
    initials = _initials(name)
    avatar = {
        "type": "Column",
        "width": "auto",
        "verticalContentAlignment": "Center",
        "items": [
            {
                "type": "Image",
                "url": _data_uri(avatar_png(initials)),
                "width": "48px",
                "height": "48px",
                "altText": initials,
            }
        ],
    }
    details = {
        "type": "Column",
        "width": "stretch",
        "verticalContentAlignment": "Center",
        "items": [
            _label(label),
            _plain_text(name, size="Large", weight="Bolder"),
        ],
    }
    return {"type": "ColumnSet", "spacing": "Large", "columns": [avatar, details]}


def _excerpt(description: str) -> list[str]:
    """Primeiras linhas da descrição, com "…" quando alguma parte fica de fora."""
    text = "\n".join(description.split("\n")[:_DESCRIPTION_MAX_LINES])
    text = text[:_DESCRIPTION_MAX_CHARS].rstrip()
    if len(text) < len(description):
        text += "…"
    return text.split("\n")


def _description_block(description: str) -> dict[str, Any]:
    """Início da descrição escrita pelo requerente."""
    return {
        "type": "Container",
        "separator": True,
        "spacing": "Medium",
        "items": [_label("Descrição")]
        + [_plain_text(line) for line in _excerpt(description)],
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
            _plain_text(f"#{ticket.id} · {_short(ticket.title, _TITLE_MAX)}", weight="Bolder"),
            {
                "type": "Container",
                "spacing": "Small",
                "items": [_label("Categoria"), _value(ticket.category or "Sem categoria")],
            },
            {
                "type": "ColumnSet",
                "spacing": "Small",
                "columns": [
                    _field("Status", ticket.status_label),
                    _field("Aberto em", _format_date(ticket.opened_at)),
                ],
            },
        ],
    }
    if ticket.description:
        ticket_box["items"].append(_description_block(ticket.description))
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
        "body": [header, _person_block("Colaborador", ticket.requester or "-"), ticket_box, footer],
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
