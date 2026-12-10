from __future__ import annotations

import httpx
import pytest

from svc_bot_teams.glpi import GlpiClient, GlpiConfig, GlpiError


def make_client(handler) -> GlpiClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GlpiClient(GlpiConfig("https://glpi.test", "APP", "USR"), http=http)


def ok(body) -> httpx.Response:
    return httpx.Response(200, json=body)


def row(ticket_id: int, status: int = 2, requester: str | list[str] | None = "maria") -> dict:
    data = {"2": ticket_id, "1": f"Chamado {ticket_id}", "12": status, "15": "2026-12-08 08:00:00"}
    if requester is not None:
        data["4"] = requester
    return data


async def test_assigned_tickets_are_paged_until_complete():
    ranges: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        params = request.url.params
        assert params["criteria[0][field]"] == "5"  # técnico
        assert params["criteria[0][value]"] == "7"
        ranges.append(params["range"])
        if params["range"] == "0-1":
            return ok({"totalcount": 3, "data": [row(1), row(2, requester=["ana", "bia"])]})
        return ok({"totalcount": 3, "data": [row(3)]})

    result = await make_client(handler).list_assigned_tickets(7, page_size=2)

    assert ranges == ["0-1", "2-3"]
    assert result.complete is True
    assert [t.id for t in result.tickets] == [1, 2, 3]
    assert result.tickets[0].requester == "maria"
    assert result.tickets[1].requester == "ana, bia"


async def test_assigned_tickets_drop_closed_and_flag_truncated_lists():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        return ok({"totalcount": 5, "data": [row(1), row(2, status=6)]})

    result = await make_client(handler).list_assigned_tickets(7, page_size=2, max_tickets=2)

    assert [t.id for t in result.tickets] == [1]  # o fechado (#2) sai
    assert result.complete is False  # 2 de 5: sobrou chamado fora da lista


async def test_assigned_tickets_empty():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        return ok({"totalcount": 0, "count": 0})

    result = await make_client(handler).list_assigned_tickets(7)

    assert (result.complete, result.tickets) == (True, [])


async def test_numeric_requester_is_resolved_to_a_name_once():
    lookups: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/initSession"):
            return ok({"session_token": "S"})
        if path.endswith("/search/Ticket"):
            return ok({"totalcount": 2, "data": [row(1, requester="15"), row(2, requester="15")]})
        if path.endswith("/User/15"):
            lookups.append(path)
            return ok({"name": "maria", "firstname": "Maria", "realname": "Lima"})
        raise AssertionError(f"chamada inesperada: {path}")

    result = await make_client(handler).list_assigned_tickets(7)

    assert [t.requester for t in result.tickets] == ["Maria Lima", "Maria Lima"]
    assert len(lookups) == 1  # o nome fica em cache


async def test_requester_stays_as_id_when_the_name_cannot_be_read():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/initSession"):
            return ok({"session_token": "S"})
        if path.endswith("/search/Ticket"):
            return ok({"totalcount": 1, "data": [row(1, requester="15")]})
        return httpx.Response(403, json=["ERROR_RIGHT_MISSING", "sem permissão"])

    result = await make_client(handler).list_assigned_tickets(7)

    assert result.tickets[0].requester == "15"


def group_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.endswith("/initSession"):
        return ok({"session_token": "S"})
    if path.endswith("/search/Group"):
        assert request.url.params["criteria[0][field]"] == "1"
        return ok(
            {
                "totalcount": 2,
                "data": [{"2": 5, "1": "TI"}, {"2": 6, "1": "TI Obras"}],  # só "TI" vale
            }
        )
    if path.endswith("/Group/5/Group_User"):
        return ok([{"users_id": 7}, {"users_id": 8}, {"users_id": 9}, {"users_id": 7}])
    if path.endswith("/User/7"):
        return ok({"name": "ana", "firstname": "Ana", "realname": "Souza", "is_active": 1})
    if path.endswith("/User/8"):
        return ok({"name": "inativo", "is_active": 0})
    if path.endswith("/User/9"):
        return ok({"name": "bruno", "is_active": 1, "is_deleted": 0})
    if path.endswith("/User/7/UserEmail"):
        return ok([{"email": "ana@rottas.com", "is_default": 1}])
    if path.endswith("/User/9/UserEmail"):
        return ok([])
    raise AssertionError(f"chamada inesperada: {path}")


async def test_group_members_are_active_unique_and_exact_group_only():
    members = await make_client(group_handler).list_group_members("ti")

    assert [(m.id, m.login) for m in members] == [(7, "ana"), (9, "bruno")]
    assert members[0].emails == ["ana@rottas.com"]
    assert members[0].display_name == "Ana Souza"
    assert members[1].display_name == "bruno"  # sem nome completo: usa o login
    assert members[1].emails == []


async def test_group_can_be_given_by_id_without_searching_by_name():
    def handler(request: httpx.Request) -> httpx.Response:
        assert not request.url.path.endswith("/search/Group")
        return group_handler(request)

    members = await make_client(handler).list_group_members(5)

    assert [m.id for m in members] == [7, 9]


async def test_group_code_is_not_a_name_and_error_points_to_the_id_option():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        # O GLPI não acha "TI" no campo Nome (esse é o Código do grupo).
        return ok({"totalcount": 0, "count": 0})

    with pytest.raises(GlpiError, match="GLPI_TECH_GROUP_ID"):
        await make_client(handler).list_group_members("TI")


async def test_unknown_group_raises_clear_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        return ok({"totalcount": 0, "count": 0})

    with pytest.raises(GlpiError, match='Grupo "Fantasma" não encontrado'):
        await make_client(handler).list_group_members("Fantasma")


def ticket_handler(body: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/initSession"):
            return ok({"session_token": "S"})
        if path.endswith("/search/Ticket"):
            return ok({"totalcount": 1, "data": [row(1)]})
        if path.endswith("/Ticket/1"):
            assert request.url.params["expand_dropdowns"] == "true"
            return ok(body)
        raise AssertionError(f"chamada inesperada: {path}")

    return handler


async def details_of(body: dict):
    client = make_client(ticket_handler(body))
    [ticket] = (await client.list_assigned_tickets(7)).tickets
    return await client.with_details(ticket)


async def test_details_add_category_and_description_as_plain_text():
    ticket = await details_of(
        {
            "itilcategories_id": "TI &#62; Impressoras",
            # HTML "escapado", como o GLPI 10 devolve
            "content": "&#60;p&#62;Bom dia,&#60;/p&#62;&#60;p&#62;A impressora   parou &#38;amp; trava."
            "&#60;br&#62;&#60;img src='x.png'&#62;&#60;/p&#62;",
        }
    )

    assert ticket.category == "TI > Impressoras"
    assert ticket.description == "Bom dia,\nA impressora parou & trava."
    assert ticket.title == "Chamado 1"  # o resto fica como veio


async def test_details_are_empty_when_the_ticket_has_none():
    ticket = await details_of({"itilcategories_id": 0, "content": ""})

    assert (ticket.category, ticket.description) == (None, None)


async def test_details_failure_keeps_the_ticket_so_it_is_still_notified():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        if request.url.path.endswith("/search/Ticket"):
            return ok({"totalcount": 1, "data": [row(1)]})
        return httpx.Response(403, json=["ERROR_RIGHT_MISSING", "sem permissão"])

    client = make_client(handler)
    [ticket] = (await client.list_assigned_tickets(7)).tickets

    assert await client.with_details(ticket) == ticket


async def test_html_entities_in_short_texts_are_decoded():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        data = row(1, requester="Obras &#38; Projetos")
        data["1"] = "Pasta &#60;compartilhada&#62; &#38; impressora"
        return ok({"totalcount": 1, "data": [data]})

    [ticket] = (await make_client(handler).list_assigned_tickets(7)).tickets

    assert ticket.title == "Pasta <compartilhada> & impressora"
    assert ticket.requester == "Obras & Projetos"
