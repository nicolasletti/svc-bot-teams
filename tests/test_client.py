from __future__ import annotations

import httpx
import pytest

from svc_bot_teams.glpi import (
    GlpiClient,
    GlpiConfig,
    GlpiError,
    load_glpi_config,
    normalize_base_url,
)


def make_client(handler, base_url: str = "https://glpi.test") -> GlpiClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GlpiClient(GlpiConfig(base_url, "APP", "USR"), http=http)


def ok(body) -> httpx.Response:
    return httpx.Response(200, json=body)


@pytest.mark.parametrize(
    "url",
    [
        "https://glpi.test",
        "https://glpi.test/",
        "https://glpi.test/apirest.php",
        "https://glpi.test/apirest.php/",
    ],
)
def test_normalize_base_url(url):
    assert normalize_base_url(url) == "https://glpi.test/apirest.php"


def test_normalize_base_url_keeps_subpath():
    assert normalize_base_url("https://x.test/glpi") == "https://x.test/glpi/apirest.php"


async def test_session_is_opened_once_and_headers_are_sent():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S1"})
        return ok({"session": {}})

    client = make_client(handler)
    await client.get_full_session()
    await client.get_full_session()

    inits = [r for r in seen if r.url.path.endswith("/initSession")]
    assert len(inits) == 1
    assert inits[0].headers["Authorization"] == "user_token USR"
    assert inits[0].headers["App-Token"] == "APP"
    others = [r for r in seen if not r.url.path.endswith("/initSession")]
    assert len(others) == 2
    assert all(r.headers["Session-Token"] == "S1" for r in others)
    assert all(r.headers["App-Token"] == "APP" for r in others)


async def test_expired_session_is_renewed_once():
    tokens = iter(["S1", "S2"])
    used: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": next(tokens)})
        used.append(request.headers["Session-Token"])
        if request.headers["Session-Token"] == "S1":
            return httpx.Response(401, json=["ERROR_SESSION_TOKEN_INVALID", "expirou"])
        return ok({"session": {"glpiID": 7}})

    client = make_client(handler)
    result = await client.get_full_session()

    assert result == {"session": {"glpiID": 7}}
    assert used == ["S1", "S2"]


async def test_glpi_error_carries_code_and_status():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json=["ERROR_GLPI_LOGIN_USER_TOKEN", "o parâmetro user_token parece ser inválido"]
        )

    with pytest.raises(GlpiError) as info:
        await make_client(handler).get_full_session()

    assert info.value.code == "ERROR_GLPI_LOGIN_USER_TOKEN"
    assert info.value.status == 401
    assert "user_token" in str(info.value)


async def test_html_404_points_to_base_url():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="<html>portal</html>")

    with pytest.raises(GlpiError) as info:
        await make_client(handler).get_full_session()

    assert info.value.status == 404
    assert "URL base" in str(info.value)


async def test_find_user_requires_exact_email_match():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        assert request.url.path.endswith("/search/User")
        assert request.url.params["criteria[0][field]"] == "5"
        assert request.url.params["criteria[0][value]"] == "joao@rottas.com"
        return ok(
            {
                "totalcount": 2,
                "data": [
                    {"2": 10, "1": "ajoao", "5": "ajoao@rottas.com"},
                    {"2": 42, "1": "joao", "5": ["JOAO@rottas.com", "j@rottas.com"]},
                ],
            }
        )

    user = await make_client(handler).find_user_by_email("  Joao@Rottas.com ")

    assert user is not None
    assert (user.id, user.login) == (42, "joao")


async def test_find_user_returns_none_when_nothing_matches():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        return ok({"totalcount": 0, "count": 0})

    assert await make_client(handler).find_user_by_email("x@rottas.com") is None


async def test_find_user_with_blank_email_does_not_call_glpi():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("não deveria chamar o GLPI")

    assert await make_client(handler).find_user_by_email("   ") is None


TICKET_ROWS = {
    "totalcount": 3,
    "data": [
        {"2": 101, "1": "Notebook não liga", "12": 2, "15": "2026-12-01 09:00:00", "19": "2026-12-05 10:00:00"},
        {"2": 99, "1": "Acesso VPN", "12": "Pendente", "15": "2026-11-20 08:00:00", "19": None},
        {"2": 80, "1": "Troca de mouse", "12": 5, "15": "2026-10-01 08:00:00", "19": "2026-10-02 08:00:00"},
    ],
}


async def test_list_tickets_open_filters_and_maps_fields():
    captured: dict[str, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        captured["search"] = request
        return ok(TICKET_ROWS)

    result = await make_client(handler, "https://glpi.test/glpi").list_tickets(42, limit=5)

    params = captured["search"].url.params
    assert params["criteria[0][field]"] == "4"
    assert params["criteria[0][searchtype]"] == "equals"
    assert params["criteria[0][value]"] == "42"
    assert params["criteria[1][field]"] == "12"
    assert params["criteria[1][value]"] == "notold"
    assert params["range"] == "0-4"
    assert params["sort"] == "19"
    assert params["order"] == "DESC"

    assert result.total == 3
    assert [t.id for t in result.tickets] == [101, 99]  # o solucionado (#80) sai
    first, second = result.tickets
    assert first.status_label == "Em atendimento"
    assert first.url == "https://glpi.test/glpi/front/ticket.form.php?id=101"
    assert second.status == 4  # rótulo "Pendente" convertido para o código
    assert second.updated_at is None


async def test_list_tickets_all_keeps_closed_and_skips_status_criterion():
    captured: dict[str, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        captured["search"] = request
        return ok(TICKET_ROWS)

    result = await make_client(handler).list_tickets(42, status="all")

    assert "criteria[1][field]" not in captured["search"].url.params
    assert [t.id for t in result.tickets] == [101, 99, 80]


async def test_list_tickets_without_data_returns_empty_list():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return ok({"session_token": "S"})
        return ok({"totalcount": 0, "count": 0})

    result = await make_client(handler).list_tickets(42)

    assert result.total == 0
    assert result.tickets == []


async def test_close_session_calls_kill_session_only_when_open():
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return ok({"session_token": "S"} if request.url.path.endswith("/initSession") else {})

    client = make_client(handler)
    await client.close_session()
    assert paths == []

    await client.get_full_session()
    await client.close_session()
    assert paths[-1].endswith("/killSession")


def test_load_config_reports_missing_variables():
    with pytest.raises(ValueError, match="GLPI_APP_TOKEN, GLPI_USER_TOKEN"):
        load_glpi_config({"GLPI_URL": "https://glpi.test"})


def test_load_config_strips_values():
    config = load_glpi_config(
        {"GLPI_URL": " https://glpi.test ", "GLPI_APP_TOKEN": " a ", "GLPI_USER_TOKEN": "u\n"}
    )
    assert config == GlpiConfig("https://glpi.test", "a", "u")
