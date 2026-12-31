"""Emails and webhook calls, sent to a small mail server and web server in this process."""

import json
import socketserver
import threading
import uuid
from datetime import timedelta
from email import message_from_string, policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from auth_helpers import AUTH
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AuditLog,
    Favorite,
    Item,
    ItemProject,
    NotificationDelivery,
    NotificationWebhook,
    ProcessingJob,
    Project,
    Revision,
    RevisionContentSnapshot,
    StagingSession,
    User,
    UserNotification,
)
from modelryx.models.common import utcnow
from modelryx.services import notification_delivery as delivery
from modelryx.services.notifications import add_notification, notify_processing_failed
from modelryx.services.processing import fail_job
from modelryx.services.staging_workflow import fail_staging_workflow
from sqlalchemy import delete, select, update
from test_revision_approval_workflow import client, ready_item, role_identity, submit

ADMIN = "/api/v1/admin/notifications"


class MailServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), MailHandler)
        self.messages = []
        self.refuse = None  # The answer to RCPT TO.


class MailHandler(socketserver.StreamRequestHandler):
    def handle(self):
        def say(text):
            self.wfile.write(text.encode() + b"\r\n")

        say("220 test")
        while line := self.rfile.readline().decode().strip():
            command = line.upper()
            if command.startswith(("EHLO", "HELO", "MAIL", "RSET")):
                say("250 ok")
            elif command.startswith("RCPT"):
                say(self.server.refuse or "250 ok")
            elif command == "DATA":
                say("354 go on")
                data = b""
                while (part := self.rfile.readline()) != b".\r\n":
                    data += part
                message = message_from_string(data.decode(), policy=policy.default)
                self.server.messages.append(message)
                say("250 ok")
            else:
                say("221 bye")
                return


class HookServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), HookHandler)
        self.calls = []
        self.answer = 204

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/hook"


class HookHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((dict(self.headers), body))
        self.send_response(self.server.answer)
        self.send_header("Location", "/elsewhere")
        self.end_headers()

    def log_message(self, *_args):
        pass


def _serve(server):
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def mail(monkeypatch):
    for server in _serve(MailServer()):
        settings = get_settings()
        monkeypatch.setattr(settings, "smtp_host", "127.0.0.1")
        monkeypatch.setattr(settings, "smtp_port", server.server_address[1])
        monkeypatch.setattr(settings, "smtp_security", "none")
        monkeypatch.setattr(settings, "smtp_from", "Modelryx <cad@example.com>")
        monkeypatch.setattr(settings, "web_url", "https://cad.example.com")
        yield server


@pytest.fixture
def hook():
    yield from _serve(HookServer())


@pytest.fixture(autouse=True)
def empty_queue():
    def clear():
        with SessionLocal() as db:
            db.execute(delete(NotificationDelivery))
            db.execute(delete(NotificationWebhook))
            db.commit()

    clear()
    yield
    clear()


def person(role="reviewer", **fields) -> tuple[dict, uuid.UUID, str]:
    headers, user_id = role_identity(role)
    address = f"{user_id}@example.com"
    with SessionLocal() as db:
        user = db.get(User, user_id)
        user.email = address
        for name, value in fields.items():
            setattr(user, name, value)
        db.commit()
    return headers, user_id, address


def deliver(later: timedelta = timedelta(minutes=1)) -> None:
    """Send all that is due after ``later``."""
    with SessionLocal() as db:
        db.execute(
            update(NotificationDelivery)
            .where(NotificationDelivery.status == "PENDING")
            .values(available_at=NotificationDelivery.available_at - later)
        )
        db.commit()
        while delivery.deliver_once(db, get_settings()):
            pass


def add_webhook(url: str, *events: str) -> dict:
    response = client.post(
        f"{ADMIN}/webhooks", headers=AUTH, json={"name": "ERP", "url": url, "events": events}
    )
    assert response.status_code == 201, response.text
    return response.json()


def rows() -> list[NotificationDelivery]:
    with SessionLocal() as db:
        return list(
            db.scalars(select(NotificationDelivery).order_by(NotificationDelivery.created_at))
        )


def mail_to(server: MailServer, address: str) -> list:
    return [message for message in server.messages if message["To"] == address]


def notify(user_id: uuid.UUID, kind: str = "PROCESSING_FAILED", **fields) -> uuid.UUID:
    with SessionLocal() as db:
        row = UserNotification(
            user_id=user_id,
            kind=kind,
            dedupe_key=str(uuid.uuid4()),
            title=fields.get("title", "Something\r\nBcc: other@example.com"),
            message="It happened.",
            entity_type="revision",
            entity_id=None,
            details_json=fields.get("details", {}),
        )
        add_notification(db, row)
        db.commit()
        return row.id


def test_review_request_sends_email_and_signed_webhook(mail, hook):
    _, _, address = person()
    webhook = add_webhook(hook.url, "review.requested")
    committed = ready_item()
    assert submit(committed).status_code == 201
    assert not mail.messages and not hook.calls  # Nothing is sent by the request itself.
    deliver()

    [message] = mail_to(mail, address)
    assert message["Subject"].startswith("Modelryx: Review requested: PF-APPROVAL-")
    assert message["From"] == "Modelryx <cad@example.com>"
    link = (
        f"https://cad.example.com/items/{committed['item_id']}"
        f"/revisions/{committed['revision_id']}"
    )
    assert link in message.get_content()

    [(headers, body)] = hook.calls
    assert headers["X-Modelryx-Signature"] == delivery.sign(
        webhook["secret"], headers["X-Modelryx-Timestamp"], body
    )
    call = json.loads(body)
    assert call["event"] == headers["X-Modelryx-Event"] == "review.requested"
    assert call["id"] == headers["X-Modelryx-Delivery"]
    assert call["url"] == link
    assert call["data"]["revision"]["id"] == committed["revision_id"]
    assert {row.status for row in rows()} == {"SENT"}
    deliver()
    assert len(hook.calls) == 1 and len(mail_to(mail, address)) == 1


def test_release_tells_followers_who_can_open_the_item(mail, hook, monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    _, follower, address = person("reader")
    _, outsider, hidden = person("reader")
    add_webhook(hook.url, "revision.released")
    open_item, secret_item = ready_item(), ready_item()
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(secret_item["item_id"]))
        project = Project(key=uuid.uuid4().hex[:10].upper(), name="S", created_by=item.created_by)
        db.add(project)
        db.flush()
        db.add(ItemProject(item_id=item.id, project_id=project.id))
        db.add(Favorite(user_id=follower, item_id=uuid.UUID(open_item["item_id"])))
        db.add(Favorite(user_id=outsider, item_id=item.id))
        db.commit()
    for record in (open_item, secret_item):
        url = f"/api/v1/items/{record['item_id']}/revisions/{record['revision_id']}/release"
        assert client.post(url, headers=AUTH).status_code == 200
        assert client.post(url, headers=AUTH).status_code == 200  # Already released: no news.
    deliver()
    [message] = mail_to(mail, address)
    assert "released this revision" in message.get_content()
    assert not mail_to(mail, hidden)
    assert len(hook.calls) == 2


def test_failed_job_tells_the_person_who_saved_the_files(mail, hook):
    add_webhook(hook.url, "processing.failed")
    record = ready_item()
    _, author, address = person("engineer")
    with SessionLocal() as db:
        revision = db.get(Revision, uuid.UUID(record["revision_id"]))
        job = db.scalar(select(ProcessingJob).where(ProcessingJob.revision_id == revision.id))
        db.get(RevisionContentSnapshot, job.snapshot_id).created_by = author
        job.state, job.started_at, job.attempt_count = "RUNNING", utcnow(), 1
        db.commit()
        fail_job(db, job, ConnectionError("The worker is gone"))
        if job.state == "PENDING":  # It is tried again first, and nobody is told.
            assert rows() == []
        job.state, job.started_at, job.attempt_count = "RUNNING", utcnow(), 99
        db.commit()
        fail_job(db, job, ConnectionError("The worker is gone"))
        assert job.state == "FAILED"
    deliver()
    [message] = mail_to(mail, address)
    assert "Processing failed" in message["Subject"]
    assert "The worker is gone" in message.get_content()
    call = json.loads(hook.calls[0][1])
    assert call["data"]["step"] == "processing"
    assert call["data"]["error"]["message"] == "The worker is gone"


def test_a_notification_that_fails_keeps_the_failed_job(monkeypatch):
    from modelryx.services import notifications

    record = ready_item()
    monkeypatch.setattr(notifications, "queue_webhooks", lambda *_: 1 / 0)
    with SessionLocal() as db:
        job = db.scalar(
            select(ProcessingJob).where(
                ProcessingJob.revision_id == uuid.UUID(record["revision_id"])
            )
        )
        job.state = "FAILED"
        notify_processing_failed(db, job)
        db.commit()
        assert db.get(ProcessingJob, job.id, populate_existing=True).state == "FAILED"


def test_failed_check_in_is_reported(mail, hook):
    add_webhook(hook.url, "processing.failed")
    _, author, address = person("engineer")
    with SessionLocal() as db:
        staging = StagingSession(
            id=uuid.uuid4(),
            created_by=author,
            client_staging_id=uuid.uuid4(),
            package_sha256="0" * 64,
            status="PREPARING",
            proposal_json={"item": {"item_number": "PF-77"}},
            result_json={"workflow": {"state": "RUNNING", "commit_id": str(uuid.uuid4())}},
        )
        db.add(staging)
        db.commit()
        fail_staging_workflow(db, staging.id, RuntimeError("The disk is full"))
    deliver()
    [message] = mail_to(mail, address)
    assert message["Subject"] == "Modelryx: Check-in failed: PF-77"
    assert "The disk is full" in message.get_content()
    assert json.loads(hook.calls[0][1])["data"]["step"] == "check_in"


def test_several_notifications_make_one_email_without_header_injection(mail):
    _, user_id, address = person()
    notify(user_id)
    deliver()
    [first] = mail_to(mail, address)
    assert first["Bcc"] is None
    assert first["Subject"] == "Modelryx: Something Bcc: other@example.com"
    for _ in range(3):
        notify(user_id)
    deliver()
    [_, second] = mail_to(mail, address)
    assert second["Subject"] == "Modelryx: 3 notifications"


def test_only_chosen_topics_are_sent(mail):
    _, user_id, address = person(email_topics=["notes"])
    notify(user_id)
    notify(user_id, "MODEL_NOTE", title="Note 1")
    _, silent, other = person(email_topics=[])
    notify(silent)
    deliver()
    assert [message["Subject"] for message in mail_to(mail, address)] == ["Modelryx: Note 1"]
    assert not mail_to(mail, other)


def test_email_is_dropped_when_it_was_read_or_access_was_lost(mail):
    _, reader, _ = person()
    _, removed, _ = person("reader")
    record = ready_item()
    read = notify(reader)
    notify(removed, details={"item_id": record["item_id"]})
    with SessionLocal() as db:
        db.get(UserNotification, read).read_at = utcnow()
        item = db.get(Item, uuid.UUID(record["item_id"]))
        project = Project(key=uuid.uuid4().hex[:10].upper(), name="S", created_by=item.created_by)
        db.add(project)
        db.flush()
        db.add(ItemProject(item_id=item.id, project_id=project.id))
        db.commit()
    deliver()
    assert not mail.messages
    assert {row.status for row in rows()} == {"SKIPPED"}


def test_without_a_mail_server_nothing_is_queued():
    _, user_id, _ = person()
    notify(user_id)
    assert rows() == []


def test_refused_address_fails_at_once_and_busy_server_is_tried_again(mail):
    _, user_id, address = person()
    mail.refuse = "550 no such user"
    notify(user_id)
    deliver()
    [row] = rows()
    assert row.status == "FAILED" and "no such user" in row.last_error

    mail.refuse = "451 later"
    assert client.post(f"{ADMIN}/deliveries/{row.id}/retry", headers=AUTH).status_code == 204
    deliver()
    assert rows()[0].status == "PENDING"
    mail.refuse = None
    deliver()
    assert rows()[0].status == "SENT"
    assert len(mail_to(mail, address)) == 1


def test_webhook_failure_is_retried_then_given_up(hook):
    add_webhook(hook.url, "review.requested")
    hook.answer = 302  # Redirects are not followed.
    submit(ready_item())
    for attempt in range(1, delivery.MAX_ATTEMPTS + 1):
        assert rows()[0].status == "PENDING"
        deliver(timedelta(hours=7))
        assert len(hook.calls) == attempt
    [row] = rows()
    assert (row.status, row.last_error) == ("FAILED", "The address answered HTTP 302")
    assert len({headers["X-Modelryx-Delivery"] for headers, _ in hook.calls}) == 1
    listed = client.get(ADMIN, headers=AUTH).json()
    assert listed["failed_deliveries"] == 1
    assert listed["deliveries"][0]["receiver"] == "ERP"
    assert "secret" not in listed["webhooks"][0]


def test_a_dead_webhook_holds_back_only_its_own_calls(mail, hook):
    add_webhook("http://127.0.0.1:9/", "review.requested")
    add_webhook(hook.url, "review.requested")
    _, _, address = person()
    submit(ready_item())
    submit(ready_item())
    deliver()
    assert len(hook.calls) == 2 and len(mail_to(mail, address)) == 1
    # The second call to the dead address waits and used no attempt.
    assert sorted(row.attempts for row in rows() if row.status == "PENDING") == [0, 1]


def test_interrupted_delivery_is_sent_again_after_its_lease(hook, monkeypatch):
    add_webhook(hook.url, "review.requested")
    submit(ready_item())

    def stop(*_args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(delivery, "call_webhook", stop)
        with pytest.raises(KeyboardInterrupt):
            deliver()
    deliver(timedelta(0))
    assert not hook.calls  # Another worker must not take it while it can still be sent.
    deliver(timedelta(seconds=delivery.LEASE_SECONDS))
    assert len(hook.calls) == 1


def test_no_database_connection_is_held_while_sending(hook, monkeypatch):
    add_webhook(hook.url, "review.requested")
    submit(ready_item())
    held = []
    with SessionLocal() as db:
        monkeypatch.setattr(
            delivery, "call_webhook", lambda *_args: held.append(db.in_transaction())
        )
        db.execute(update(NotificationDelivery).values(available_at=utcnow()))
        db.commit()
        assert delivery.deliver_once(db, get_settings())
    assert held == [False]


def test_webhook_administration(hook):
    reviewer, _ = role_identity("reviewer")
    for method, path in (
        ("GET", ""), ("POST", "/webhooks"), ("POST", "/test-email"),
        ("DELETE", f"/webhooks/{uuid.uuid4()}"), ("POST", f"/webhooks/{uuid.uuid4()}/test"),
    ):  # fmt: skip
        body = {"name": "x", "url": hook.url, "events": ["review.requested"]}
        response = client.request(
            method, ADMIN + path, headers=reviewer, json=body if path == "/webhooks" else None
        )
        assert response.status_code == 403, path
    for url in ("ftp://example.com", "https://user:pass@example.com", "https://", "http://a b"):
        body = {"name": "x", "url": url, "events": ["review.requested"]}
        assert client.post(f"{ADMIN}/webhooks", headers=AUTH, json=body).status_code == 422, url

    webhook = add_webhook(hook.url + "?token=abc", "review.requested")
    base = f"{ADMIN}/webhooks/{webhook['id']}"
    assert client.post(f"{base}/test", headers=AUTH).json() == {"sent_to": "ERP"}
    assert json.loads(hook.calls[0][1])["event"] == "ping"
    replaced = client.post(f"{base}/secret", headers=AUTH).json()["secret"]
    assert replaced != webhook["secret"]
    off = client.patch(base, headers=AUTH, json={"is_active": False, "name": "Chat"}).json()
    assert (off["is_active"], off["name"]) == (False, "Chat")
    submit(ready_item())
    assert rows() == []
    hook.answer = 500
    failed = client.post(f"{base}/test", headers=AUTH)
    assert (failed.status_code, failed.json()["detail"]) == (502, "The address answered HTTP 500")
    assert client.delete(base, headers=AUTH).status_code == 204
    with SessionLocal() as db:
        audits = db.scalars(
            select(AuditLog).where(AuditLog.entity_id == uuid.UUID(webhook["id"]))
        ).all()
    assert len(audits) == 4
    assert "abc" not in str([row.details_json for row in audits])


def test_addresses_and_topics_are_chosen_per_person(mail):
    headers, user_id = role_identity("reader")
    profile = client.get("/api/v1/me/profile", headers=headers).json()
    assert (profile["email"], profile["email_available"]) == (None, True)
    saved = client.patch(
        "/api/v1/me/profile",
        headers=headers,
        json={"email": " ada@example.com ", "email_topics": ["notes"]},
    ).json()
    assert (saved["email"], saved["email_topics"]) == ("ada@example.com", ["notes"])
    for bad in ("ada", "a@b\r\nBcc: c@d", "Ada <a@b.c>", "a@b..c"):
        response = client.patch("/api/v1/me/profile", headers=headers, json={"email": bad})
        assert response.status_code == 422, bad
    admin_url = f"/api/v1/admin/users/{user_id}"
    changed = client.patch(admin_url, headers=AUTH, json={"email": "new@example.com"})
    assert changed.json()["email"] == "new@example.com"
    assert client.patch(admin_url, headers=AUTH, json={"email": ""}).json()["email"] is None


def test_test_email_goes_to_the_administrator_who_asks(mail):
    headers, _, address = person("administrator")
    response = client.post(f"{ADMIN}/test-email", headers=headers)
    assert response.json() == {"sent_to": address}
    assert mail_to(mail, address)[0]["Subject"] == "Modelryx: test email"


def test_old_deliveries_are_removed():
    _, user_id, _ = person()
    notification_id = notify(user_id)
    with SessionLocal() as db:
        for status, days in (("SENT", 31), ("SENT", 1), ("PENDING", 31)):
            db.add(
                NotificationDelivery(
                    notification_id=notification_id, event="X", title="x", status=status,
                    created_at=utcnow() - timedelta(days=days),
                )  # fmt: skip
            )
        db.commit()
        delivery.remove_old_deliveries(db)
        db.commit()
    assert sorted(row.status for row in rows()) == ["PENDING", "SENT"]


@pytest.mark.parametrize(
    "values",
    [
        {"smtp_host": "mail"},
        {"smtp_host": "mail", "smtp_from": "Modelryx"},
        {
            "smtp_host": "mail", "smtp_from": "a@b.c", "smtp_username": "u",
            "smtp_security": "none",
        },
        {"web_url": "cad.example.com"},
    ],
)  # fmt: skip
def test_unusable_settings_are_refused(values):
    with pytest.raises(ValueError):
        Settings(**values)
