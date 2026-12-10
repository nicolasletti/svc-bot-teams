from __future__ import annotations

import pytest

from svc_bot_teams.glpi import AssignedTickets, GlpiError, GlpiUser, TicketSummary
from svc_bot_teams.watcher import (
    AssignmentWatcher,
    NotifiedStore,
    load_watch_settings,
)

ANA = GlpiUser(id=1, login="ana", emails=["ana@rottas.com"], display_name="Ana")
BRUNO = GlpiUser(id=2, login="bruno", emails=["bruno@rottas.com"], display_name="Bruno")


def ticket(ticket_id: int, status: int = 2) -> TicketSummary:
    return TicketSummary(
        id=ticket_id,
        title=f"Chamado {ticket_id}",
        status=status,
        status_label="Em atendimento",
        opened_at="2026-12-08 08:00:00",
        updated_at=None,
        url=f"https://glpi.test/front/ticket.form.php?id={ticket_id}",
    )


class FakeGlpi:
    """Responde com o que o teste definir para cada técnico."""

    def __init__(self) -> None:
        self.by_user: dict[int, AssignedTickets | Exception] = {}

    def set(self, user: GlpiUser, ids: list[int], *, complete: bool = True) -> None:
        self.by_user[user.id] = AssignedTickets(complete, [ticket(i) for i in ids])

    async def list_assigned_tickets(self, user_id: int) -> AssignedTickets:
        result = self.by_user.get(user_id, AssignedTickets(True, []))
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def glpi() -> FakeGlpi:
    return FakeGlpi()


@pytest.fixture
def store():
    s = NotifiedStore(":memory:")
    yield s
    s.close()


def ids(notifications) -> list[tuple[int, int]]:
    return [(n.technician.id, n.ticket.id) for n in notifications]


async def test_first_run_records_existing_tickets_without_notifying(glpi, store):
    glpi.set(ANA, [10, 11])
    watcher = AssignmentWatcher(glpi, store)

    assert await watcher.poll([ANA]) == []
    assert await watcher.poll([ANA]) == []  # nada mudou: continua sem avisos


async def test_new_assignment_is_notified_once_after_confirm(glpi, store):
    glpi.set(ANA, [10])
    watcher = AssignmentWatcher(glpi, store)
    await watcher.poll([ANA])  # baseline

    glpi.set(ANA, [12, 10])
    pending = await watcher.poll([ANA])
    assert ids(pending) == [(1, 12)]

    watcher.confirm(pending[0])
    assert await watcher.poll([ANA]) == []


async def test_unconfirmed_notification_is_retried(glpi, store):
    glpi.set(ANA, [])
    watcher = AssignmentWatcher(glpi, store)
    await watcher.poll([ANA])

    glpi.set(ANA, [20])
    assert ids(await watcher.poll([ANA])) == [(1, 20)]
    assert ids(await watcher.poll([ANA])) == [(1, 20)]  # entrega falhou: volta


async def test_ticket_reassigned_away_and_back_notifies_again(glpi, store):
    glpi.set(ANA, [10])
    watcher = AssignmentWatcher(glpi, store)
    await watcher.poll([ANA])

    glpi.set(ANA, [])  # saiu da lista dele
    assert await watcher.poll([ANA]) == []

    glpi.set(ANA, [10])  # voltou
    assert ids(await watcher.poll([ANA])) == [(1, 10)]


async def test_incomplete_list_does_not_forget_tickets(glpi, store):
    glpi.set(ANA, [10, 11])
    watcher = AssignmentWatcher(glpi, store)
    await watcher.poll([ANA])

    glpi.set(ANA, [11], complete=False)  # o 10 pode só ter ficado fora da página
    await watcher.poll([ANA])

    glpi.set(ANA, [10, 11])
    assert await watcher.poll([ANA]) == []


async def test_each_technician_is_tracked_separately(glpi, store):
    watcher = AssignmentWatcher(glpi, store)
    await watcher.poll([ANA, BRUNO])  # baselines vazios

    glpi.set(ANA, [30])
    glpi.set(BRUNO, [30, 31])
    assert ids(await watcher.poll([ANA, BRUNO])) == [(1, 30), (2, 30), (2, 31)]


async def test_new_technician_gets_a_baseline_not_a_flood(glpi, store):
    watcher = AssignmentWatcher(glpi, store)
    await watcher.poll([ANA])

    glpi.set(BRUNO, [40, 41, 42])  # Bruno entrou no grupo agora
    assert await watcher.poll([ANA, BRUNO]) == []


async def test_failure_with_one_technician_does_not_block_others(glpi, store):
    watcher = AssignmentWatcher(glpi, store)
    await watcher.poll([ANA, BRUNO])

    glpi.by_user[ANA.id] = GlpiError("boom")
    glpi.set(BRUNO, [50])
    assert ids(await watcher.poll([ANA, BRUNO])) == [(2, 50)]


def test_store_persists_between_runs(tmp_path):
    path = tmp_path / "sub" / "n.db"
    first = NotifiedStore(path)
    first.set_baseline(1, [10])
    first.mark(1, 11)
    first.close()

    second = NotifiedStore(path)
    assert second.has_baseline(1)
    assert second.notified_ids(1) == {10, 11}
    assert not second.has_baseline(2)
    second.close()


def test_settings_with_group_id_use_defaults_for_the_rest():
    settings = load_watch_settings({"GLPI_TECH_GROUP_ID": " 1 "})
    assert settings.tech_group_id == 1
    assert settings.tech_group == ""
    assert settings.db_path == "data/notifications.db"
    assert settings.interval_seconds == 60


def test_settings_with_group_name_only():
    settings = load_watch_settings({"GLPI_TECH_GROUP": " Tecnologia e Inovação "})
    assert settings.tech_group_id is None
    assert settings.tech_group == "Tecnologia e Inovação"


def test_settings_require_a_group():
    with pytest.raises(ValueError, match="GLPI_TECH_GROUP_ID"):
        load_watch_settings({})


def test_settings_reject_non_numeric_group_id():
    with pytest.raises(ValueError, match="número do grupo"):
        load_watch_settings({"GLPI_TECH_GROUP_ID": "TI"})


def test_settings_custom_and_minimum_interval():
    settings = load_watch_settings(
        {"GLPI_TECH_GROUP_ID": "1", "NOTIFY_DB_PATH": "x.db", "POLL_INTERVAL_SECONDS": "5"}
    )
    assert settings.db_path == "x.db"
    assert settings.interval_seconds == 15  # piso, para não sobrecarregar o GLPI


def test_settings_reject_non_numeric_interval():
    with pytest.raises(ValueError, match="POLL_INTERVAL_SECONDS"):
        load_watch_settings({"GLPI_TECH_GROUP_ID": "1", "POLL_INTERVAL_SECONDS": "rápido"})


def test_database_path_with_a_control_character_explains_how_to_fix_it():
    # é o que o python-dotenv faz com NOTIFY_DB_PATH="data\teste.db"
    env = {"GLPI_TECH_GROUP_ID": "1", "NOTIFY_DB_PATH": "data\teste.db"}

    with pytest.raises(ValueError, match="barra normal"):
        load_watch_settings(env)
