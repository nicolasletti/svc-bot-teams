from __future__ import annotations

import base64
import json
import struct

import httpx
import pytest

from svc_bot_teams.avatar import avatar_png
from svc_bot_teams.glpi import GlpiUser, TicketSummary
from svc_bot_teams.teams import (
    MissingRecipientError,
    TeamsNotifyError,
    TeamsWorkflowNotifier,
    _initials,
    build_card,
    build_payload,
    load_webhook_url,
)
from svc_bot_teams.watcher import Notification

URL = "https://prod-00.westus.logic.azure.com/workflows/abc?sig=SEGREDO"


def notification(
    emails: list[str] | None = None,
    title: str = "Impressora parada",
    category: str | None = "TI > Impressoras",
    description: str | None = "Não imprime.\nJá reiniciei.",
) -> Notification:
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
        category=category,
        description=description,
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
        if node.get("type") in ("TextBlock", "TextRun"):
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
        ("CATEGORIA", "TI > Impressoras"),
        ("STATUS", "Em atendimento"),
        ("COLABORADOR", "Maria Lima"),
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


def markdown_texts(node) -> list[str]:
    """Textos que o Teams interpreta como Markdown (só os de ``TextBlock``)."""
    if isinstance(node, dict):
        own = [node["text"]] if node.get("type") == "TextBlock" else []
        return own + [t for value in node.values() for t in markdown_texts(value)]
    if isinstance(node, list):
        return [t for item in node for t in markdown_texts(item)]
    return []


def test_title_written_by_users_is_never_read_as_markdown():
    card = build_card(notification(title="[clique](https://exemplo.invalid)"))

    assert "#23 · [clique](https://exemplo.invalid)" in texts(card)
    assert not any("exemplo.invalid" in shown for shown in markdown_texts(card))


def description_lines(card) -> list[str]:
    box = card["body"][2]["items"][-1]
    return [item["inlines"][0]["text"] for item in box["items"] if item["type"] == "RichTextBlock"]


def test_card_shows_the_description_without_interpreting_markdown():
    text = "Veja [aqui](https://exemplo.invalid)\nSegunda linha"
    card = build_card(notification(description=text))

    # RichTextBlock mostra o texto como foi escrito; TextBlock viraria um link
    assert description_lines(card) == ["Veja [aqui](https://exemplo.invalid)", "Segunda linha"]
    assert not any("exemplo.invalid" in shown for shown in markdown_texts(card))


def test_card_without_category_or_description():
    card = build_card(notification(category=None, description=None))

    shown = texts(card)
    assert shown[shown.index("CATEGORIA") + 1] == "Sem categoria"
    assert "DESCRIÇÃO" not in shown


@pytest.mark.parametrize("description", ["a" * 2000, "\n".join(["linha"] * 30)])
def test_card_keeps_only_the_start_of_a_long_description(description):
    lines = description_lines(build_card(notification(description=description)))

    assert len(lines) <= 8
    assert len("\n".join(lines)) <= 501
    assert lines[-1].endswith("…")


def test_card_shows_the_requester_with_an_initials_avatar():
    card = build_card(notification())

    avatar, details = card["body"][1]["columns"]
    # uma imagem só: o Teams cortava o círculo quando as iniciais iam como texto
    [image] = avatar["items"]
    assert image["type"] == "Image"
    assert image["altText"] == "ML"
    assert image["url"] == "data:image/png;base64," + base64.b64encode(avatar_png("ML")).decode()
    assert texts(details) == ["COLABORADOR", "Maria Lima"]


@pytest.mark.parametrize(
    ("name", "initials"),
    [
        ("Flávia Victoria Souza de Albuquerque", "FA"),
        ("glpi", "G"),
        ("José dos Santos", "JS"),
        ("Ana Souza, Bruno Reis", "AS"),  # vários requerentes: o primeiro
        ("15", "?"),  # nome que não pôde ser lido
        ("-", "?"),
    ],
)
def test_initials(name, initials):
    assert _initials(name) == initials


def test_avatar_is_a_small_square_png_that_changes_with_the_initials():
    png = avatar_png("FA")

    assert png.startswith(b"\x89PNG")
    assert struct.unpack(">II", png[16:24]) == (96, 96)
    assert len(png) < 3_500  # entra no limite de tamanho do cartão
    assert png != avatar_png("ML")
    assert avatar_png("ÉA") == avatar_png("EA")  # acento não muda a letra desenhada


def test_card_header_uses_the_embedded_company_images():
    card = build_card(notification())

    header = card["body"][0]
    assert header["backgroundImage"]["url"].startswith("data:image/png;base64,")
    logo = header["items"][0]["columns"][1]["items"][0]
    assert logo["type"] == "Image"
    assert logo["url"].startswith("data:image/png;base64,")


def test_payload_fits_the_teams_message_limit():
    # O Teams aceita ~28 KB por mensagem; sobra folga para o que o fluxo acrescentar.
    longest = notification(title="x" * 500, category="c" * 200, description="é" * 5000)
    sent = httpx.Request("POST", URL, json=build_payload(longest))  # bytes como vão na rede
    assert len(sent.content) < 20_000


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
