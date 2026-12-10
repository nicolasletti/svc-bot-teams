from __future__ import annotations

import logging
from dataclasses import replace

import pytest

from svc_bot_teams import watch
from svc_bot_teams.glpi import GlpiUser, TicketSummary
from svc_bot_teams.glpi.types import AssignedTickets
from svc_bot_teams.teams import MissingRecipientError, TeamsNotifyError
from svc_bot_teams.watch import deliver, setup_logging
from svc_bot_teams.watcher import AssignmentWatcher, NotifiedStore, Notification


def make_notification(user_id: int, ticket_id: int) -> Notification:
    tech = GlpiUser(id=user_id, login=f"u{user_id}", emails=[f"u{user_id}@rottas.com"])
    ticket = TicketSummary(
        id=ticket_id,
        title=f"Chamado {ticket_id}",
        status=2,
        status_label="Em atendimento",
        opened_at=None,
        updated_at=None,
        url=f"https://glpi.test/front/ticket.form.php?id={ticket_id}",
    )
    return Notification(tech, ticket)


class FakeNotifier:
    def __init__(self, failures: dict[int, Exception] | None = None) -> None:
        self.failures = failures or {}
        self.sent: list[int] = []

    async def send(self, notification: Notification) -> None:
        error = self.failures.get(notification.ticket.id)
        if error:
            raise error
        self.sent.append(notification.ticket.id)


@pytest.fixture
def store():
    s = NotifiedStore(":memory:")
    yield s
    s.close()


@pytest.fixture
def watcher(store):
    return AssignmentWatcher(glpi=None, store=store)  # deliver só usa confirm()


async def test_console_mode_confirms_without_sending(watcher, store):
    delivered = await deliver([make_notification(1, 10)], watcher, None, set())

    assert delivered == 1
    assert store.notified_ids(1) == {10}


async def test_confirms_only_what_the_workflow_accepted(watcher, store):
    notifier = FakeNotifier({11: TeamsNotifyError("HTTP 500")})
    pending = [make_notification(1, 10), make_notification(1, 11), make_notification(2, 12)]

    delivered = await deliver(pending, watcher, notifier, set())

    assert delivered == 2
    assert notifier.sent == [10, 12]
    assert store.notified_ids(1) == {10}  # o #11 falhou: volta no próximo ciclo
    assert store.notified_ids(2) == {12}


async def test_technician_without_email_is_not_confirmed_and_warned_once(watcher, store, caplog):
    notifier = FakeNotifier({10: MissingRecipientError("U1 não tem e-mail."), 11: MissingRecipientError("U1 não tem e-mail.")})
    warned: set[int] = set()
    pending = [make_notification(1, 10), make_notification(1, 11)]

    assert await deliver(pending, watcher, notifier, warned) == 0
    assert await deliver(pending, watcher, notifier, warned) == 0  # próximo ciclo

    assert store.notified_ids(1) == set()
    assert warned == {1}
    assert caplog.text.count("não tem e-mail") == 1


def test_log_file_records_messages_but_never_the_request_urls(tmp_path):
    root = logging.getLogger()
    previous_handlers, previous_level = root.handlers[:], root.level
    path = tmp_path / "logs" / "glpi-watch.log"
    try:
        setup_logging(str(path))
        logging.getLogger("svc_bot_teams.watch").info("Iniciado")
        # é assim que o httpx registra cada chamada; a URL do fluxo é um segredo
        logging.getLogger("httpx").info("HTTP Request: POST https://x/?sig=SEGREDO")
    finally:
        for handler in root.handlers[:]:
            handler.close()
        root.handlers[:] = previous_handlers
        root.setLevel(previous_level)

    text = path.read_text(encoding="utf-8")
    assert "INFO Iniciado" in text
    assert "SEGREDO" not in text


async def test_one_cycle_sends_the_new_ticket_with_category_and_description(tmp_path, monkeypatch):
    first = make_notification(1, 10)
    sent: list[Notification] = []

    class FakeContext:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return None

    class FakeGlpi(FakeContext):
        def __init__(self, config):
            pass

        async def list_group_members(self, group):
            return [first.technician]

        async def list_assigned_tickets(self, user_id):
            return AssignedTickets(complete=True, tickets=[first.ticket])

        async def with_details(self, ticket):
            return replace(ticket, category="TI", description="Não liga")

    class SendingNotifier(FakeContext):
        def __init__(self, url):
            pass

        async def send(self, notification):
            sent.append(notification)

    database = tmp_path / "memoria.db"
    seeded = NotifiedStore(database)
    seeded.set_baseline(1, [])  # técnico já conhecido: o chamado é novidade
    seeded.close()
    monkeypatch.setenv("GLPI_TECH_GROUP_ID", "1")
    monkeypatch.setenv("NOTIFY_DB_PATH", str(database))
    monkeypatch.setenv("TEAMS_WORKFLOW_URL", "https://fluxo.test/")
    monkeypatch.setattr(watch, "load_glpi_config", lambda: None)
    monkeypatch.setattr(watch, "GlpiClient", FakeGlpi)
    monkeypatch.setattr(watch, "TeamsWorkflowNotifier", SendingNotifier)

    assert await watch._run(once=True, interval=None, console=False) == 0

    [notification] = sent
    assert (notification.ticket.category, notification.ticket.description) == ("TI", "Não liga")
