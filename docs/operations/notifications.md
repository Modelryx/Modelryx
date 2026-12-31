# Notifications: email and webhooks

Modelryx always shows notifications in the web app. It can also send them by email, and call other
programs (webhooks). Both are off until you set them up.

| Event | In the web app and by email | Webhook event |
| --- | --- | --- |
| A review is requested | Every reviewer who can open the item and may decide | `review.requested` |
| A revision is released | Its author, the person who asked for the review, and people with the item in their favorites | `revision.released` |
| Processing fails for good, or a download package cannot be made | The person who saved the files, or asked for the package | `processing.failed` |
| A change request waits in a stage | The reviewers who can decide in that stage | `change_request.submitted`, once for each submission |
| A stage of a change request is approved | Its author | None |
| A change request is approved or rejected | Its author | `change_request.decided` |
| A check-in fails | The person who checks in | `processing.failed` |

Nobody is told about their own release, or about an item that they cannot open. A job that Modelryx tries
again by itself is not reported. A failed edit of a CAD file is shown in the editing panel only.
The other notifications (review decisions, overdue reviews, expiring checkouts, notes on models and
backup problems) can be sent by email too, but not to webhooks.

## Email

Set the mail server in `.env`, then run `docker compose up -d api general-worker`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `MODELRYX_SMTP_HOST` | empty | Mail server. Without it no emails are sent. |
| `MODELRYX_SMTP_PORT` | `587` | Its port. |
| `MODELRYX_SMTP_SECURITY` | `starttls` | `starttls` (usually port 587), `tls` (usually 465), or `none` for a mail server in your own network. The certificate of the server is checked. |
| `MODELRYX_SMTP_USERNAME`, `MODELRYX_SMTP_PASSWORD` | empty | Sign-in, if the server needs one. Not possible with `none`. |
| `MODELRYX_SMTP_FROM` | empty | Sender, for example `Modelryx <cad@example.com>`. Required with a host. |
| `MODELRYX_SMTP_TIMEOUT_SECONDS` | `20` | How long to wait for the server. |
| `MODELRYX_WEB_URL` | empty | The address that people open, for links in emails and webhook calls, for example `https://cad.example.com`. `compose.https.yaml` sets it for you. |

The API and the general worker do not start with settings that cannot work, such as a host without a sender.

Then open **Administration > Notifications** and choose **Send me a test email**. It goes to your own
address, so add that first.

**Addresses.** Everyone can enter an address and choose topics under **My account**. An administrator can
enter addresses under **Administration > Users**. Without a choice, people get reviews, releases and failed
processing. The address is never used to sign in or to reset a password. Modelryx does not check that it belongs
to the person.

Notifications of about the same time come in one email. An email is dropped when the person has read the
notification in the web app, or can no longer open the item, before it is sent.

## Webhooks

**Administration > Notifications > Add webhook** takes a name, an address and the events. The secret is
shown once. **Test** calls the address at once with the event `ping`.

A webhook reports **every** item, also those that only some projects can open. Send them only to a program
whose users may see that. An administrator can enter any address that the server reaches, also inside
your network. Redirects are not followed, and the answer is not read or shown, only its status.

Each call is a `POST` with JSON:

```json
{
  "id": "5b0f6c1e-…",
  "event": "revision.released",
  "occurred_at": "2026-12-31T10:15:00+00:00",
  "title": "Released: PF-1001 Rev B",
  "text": "Released: PF-1001 Rev B. Ada released this revision.",
  "url": "https://cad.example.com/items/…/revisions/…",
  "data": {
    "item": {"id": "…", "number": "PF-1001", "name": "Bracket", "type": "PART"},
    "revision": {"id": "…", "code": "B"},
    "released_by": "Ada",
    "change_order_id": null
  }
}
```

`data` also has, for `review.requested`: `requested_by`, `due_at` and `emergency`; for `processing.failed`:
`step` (`processing`, `download_package` or `check_in`), `error` with `code` and `message`, and `job` except for
a check-in. A failed check-in has no `revision` and no item `id`, since nothing was saved. `url` is null
without `MODELRYX_WEB_URL`. The two change request events have `change_request` (`id`, `number`, `title`, `priority`, `status`) and a list `items`
instead of `item` and `revision`, with `submitted_by` or `decision` (`APPROVED` or `REJECTED`). New fields can be added, so ignore those you do not know.

| Header | Value |
| --- | --- |
| `X-Modelryx-Event` | The event |
| `X-Modelryx-Delivery` | The same `id` as in the body. It stays the same when a call is repeated. |
| `X-Modelryx-Timestamp` | Unix time of this attempt |
| `X-Modelryx-Signature` | `sha256=` and the HMAC-SHA256 of `<timestamp>.<body>` with the secret |

Check the signature with the bytes of the body as they came, and refuse old timestamps:

```python
import hashlib, hmac, time

def is_from_modelryx(secret: str, headers, body: bytes) -> bool:
    timestamp = headers["X-Modelryx-Timestamp"]
    expected = "sha256=" + hmac.new(
        secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, headers["X-Modelryx-Signature"]) and (
        abs(time.time() - int(timestamp)) < 300
    )
```

Answer with a 2xx status within 10 seconds. The secret is stored in the database, so it is in your
[backups](backup-and-restore.md) too.

## Delivery

An email or call is saved in the same transaction as the change that it reports, and the general worker sends
it. So a slow mail server never holds up a release, and nothing is lost when the worker is off.

- A failed attempt is repeated after 1 minute, 5 minutes, 30 minutes, 2 hours and 6 hours, then given up. An address that
  the mail server refuses for good is given up at once.
- While a receiver does not answer, only what waits for the same receiver is held back.
- If the worker stops while it sends, that email or call is repeated after 15 minutes. The receiver can then get it twice, with
  the same `Message-ID` or `X-Modelryx-Delivery`.

**Administration > Notifications** shows the last 50 deliveries with their errors, and **Send again** for those
that failed. Finished deliveries are removed after 30 days. The API is under `/api/v1/admin/notifications`.
