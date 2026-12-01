"""Share trusted caller identity, a deadline, and disconnect state with sync AI calls."""

import asyncio
import time

from modelryx.core.auth import decode_access_token
from modelryx.core.config import get_settings
from modelryx.services.ai_capacity import REQUEST_SCOPE, RequestScope


class AIRequestContextMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        settings = get_settings()
        actor = "anonymous"
        for key, value in scope.get("headers", []):
            if key.lower() == b"authorization":
                if value.lower().startswith(b"bearer "):
                    try:
                        actor = decode_access_token(value[7:].decode(), settings).subject
                    except (ValueError, UnicodeError):
                        pass
                break  # Match the first header used by endpoint authentication.
        # Endpoint authentication still checks the live account and auth version.
        context = RequestScope(
            actor, time.monotonic() + settings.ai_provider_request_deadline_seconds
        )
        token = REQUEST_SCOPE.set(context)
        messages = asyncio.Queue(maxsize=1)

        async def pump():
            try:
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        context.cancelled.set()
                        await messages.put(message)
                        return
                    await messages.put(message)
            except Exception:
                context.cancelled.set()
                await messages.put({"type": "http.disconnect"})

        watcher = asyncio.create_task(pump())

        async def tracked_receive():
            if context.cancelled.is_set() and messages.empty():
                return {"type": "http.disconnect"}
            return await messages.get()

        try:
            await self.app(scope, tracked_receive, send)
        except asyncio.CancelledError:
            context.cancelled.set()
            raise
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            REQUEST_SCOPE.reset(token)
