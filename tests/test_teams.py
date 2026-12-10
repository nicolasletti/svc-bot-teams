from __future__ import annotations

import json

import httpx
import pytest

from svc_bot_teams.glpi import GlpiUser, TicketSummary
from svc_bot_teams.teams import (
    MissingRecipientError,
    TeamsNotifyError,
    TeamsWorkflowNotifier,
    build_card,
    build_payload,
    load_webhook_url,
)
from svc_bot_teams.watcher import Notification

URL = "https://prod-00.westus.logic.azure.com/workflows/abc?sig=SEGREDO"


def notification(emails: list[str] | None = None, title: str = "Impressora parada") -> Notification:
    tech = GlpiUser(
        id=7,
        login="ana",
        emails=["ana@rottas.com"] if emails is None else emails,
        display_name="Ana Souza",
    )
    ticket = TicketSummary(
        id=23,
        title=title,
        status=2,
        status_label="Em atendimento",
        opened_at="2026-12-08 08:00:00",
        updated_at=None,
        url="https://glpi.test/front/ticket.form.php?id=23",
        requester="Maria Lima",
    )
    return Notification(tech, ticket)


def make_notifier(handler) -> TeamsWorkflowNotifier:
    return TeamsWorkflowNotifier(URL, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_webhook_url_is_optional_and_must_be_https():
    assert load_webhook_url({}) is None
    assert load_webhook_url({"TEAMS_WORKFLOW_URL": "  "}) is None
    assert load_webhook_url({"TEAMS_WORKFLOW_URL": f" {URL} "}) == URL
    with pytest.raises(ValueError, match="https://") as error:
        load_webhook_url({"TEAMS_WORKFLOW_URL": "http://x/?sig=SEGREDO"})
    assert "SEGREDO" not in str(error.value)  # a URL é um segredo: não aparece no erro


def test_payload_follows_the_teams_webhook_format_and_adds_the_recipient():
    payload = build_payload(notification())

    # formato documentado pela Microsoft para o gatilho de webhook do Teams
    assert payload["type"] == "message"
    [attachment] = payload["attachments"]
    assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert attachment["contentUrl"] is None
    assert attachment["content"] == build_card(notification())
    # o que acrescentamos para o fluxo saber a quem postar
    assert payload["recipient"] == "ana@rottas.com"
    assert payload["ticket_id"] == 23
    assert payload["technician"] == "Ana Souza"
    assert payload["url"].endswith("id=23")
    json.dumps(payload)  # tem que ser JSON puro


def texts(node) -> list[str]:
    """Todos os textos do cartão, em ordem."""
    found: list[str] = []
    if isinstance(node, dict):
        if node.get("type") == "TextBlock":
            found.append(node["text"])
        for value in node.values():
            found.extend(texts(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(texts(item))
    return found


def test_card_shows_ticket_details_and_a_link_to_glpi():
    card = build_card(notification())

    shown = texts(card)
    assert "Novo chamado para você" in shown
    assert "#23 · Impressora parada" in shown
    # rótulo em maiúsculas e o valor logo depois, como nos cartões de equipamentos
    for label, value in [
        ("STATUS", "Em atendimento"),
        ("REQUERENTE", "Maria Lima"),
        ("ABERTO EM", "08/12/2026 08:00"),
    ]:
        assert shown[shown.index(label) + 1] == value
    assert card["actions"] == [
        {
            "type": "Action.OpenUrl",
            "title": "Abrir chamado",
            "url": "https://glpi.test/front/ticket.form.php?id=23",
        }
    ]


def test_card_header_uses_the_embedded_company_images():
    card = build_card(notification())

    header = card["body"][0]
    assert header["backgroundImage"]["url"].startswith("data:image/png;base64,")
    logo = header["items"][0]["columns"][1]["items"][0]
    assert logo["type"] == "Image"
    assert logo["url"].startswith("data:image/png;base64,")


def test_payload_fits_the_teams_message_limit():
    # O Teams aceita ~28 KB por mensagem; sobra folga para o que o fluxo acrescentar.
    size = len(json.dumps(build_payload(notification(title="x" * 500))).encode())
    assert size < 24_000


def test_unparseable_open_date_is_shown_as_is_and_missing_as_dash():
    from svc_bot_teams.teams import _format_date

    assert _format_date("ontem") == "ontem"
    assert _format_date(None) == "-"


def test_card_truncates_very_long_titles():
    title = next(t for t in texts(build_card(notification(title="x" * 500))) if t.startswith("#23"))

    assert len(title) < 220
    assert title.endswith("…")


def test_technician_without_email_has_no_recipient():
    with pytest.raises(MissingRecipientError, match="Ana Souza"):
        build_payload(notification(emails=[]))


async def test_send_posts_the_payload_to_the_workflow():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202)

    await make_notifier(handler).send(notification())

    assert len(seen) == 1
    assert str(seen[0].url) == URL
    assert json.loads(seen[0].content)["recipient"] == "ana@rottas.com"


async def test_http_error_is_reported_without_leaking_the_url():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="InvalidTemplate")

    with pytest.raises(TeamsNotifyError, match="HTTP 400") as error:
        await make_notifier(handler).send(notification())
    assert "SEGREDO" not in str(error.value)


async def test_network_failure_is_reported_without_leaking_the_url():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"falhou em {request.url}")

    with pytest.raises(TeamsNotifyError, match="ConnectError") as error:
        await make_notifier(handler).send(notification())
    assert "SEGREDO" not in str(error.value)


async def test_missing_email_never_calls_the_workflow():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("não deveria chamar o fluxo")

    with pytest.raises(MissingRecipientError):
        await make_notifier(handler).send(notification(emails=[]))
