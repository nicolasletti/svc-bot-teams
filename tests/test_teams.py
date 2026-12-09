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


def test_payload_has_recipient_card_and_flat_fields():
    payload = build_payload(notification())

    assert payload["recipient"] == "ana@rottas.com"
    assert payload["ticket_id"] == 23
    assert payload["technician"] == "Ana Souza"
    assert payload["url"].endswith("id=23")
    assert payload["card"]["type"] == "AdaptiveCard"
    json.dumps(payload)  # tem que ser JSON puro


def test_card_shows_ticket_details_and_a_link_to_glpi():
    card = build_card(notification())

    texts = [block["text"] for block in card["body"] if block["type"] == "TextBlock"]
    assert "#23 - Impressora parada" in texts
    facts = {f["title"]: f["value"] for f in card["body"][-1]["facts"]}
    assert facts == {"Status": "Em atendimento", "Requerente": "Maria Lima", "Aberto em": "2026-12-08 08:00:00"}
    assert card["actions"][0]["url"] == "https://glpi.test/front/ticket.form.php?id=23"


def test_card_truncates_very_long_titles():
    card = build_card(notification(title="x" * 500))

    title = card["body"][1]["text"]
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
