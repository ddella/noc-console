"""The web page and its API, as a FastAPI router that another app can include.

GET  /noc/              the page
GET  /noc/api/info      model name
GET  /noc/api/switches  names of the running switches
POST /noc/api/run       run one show command, without AI
POST /noc/api/chat      ask the agent; streams Server-Sent Events:
     {"type": "tool_call", "id", "name", "args"}   {"type": "tool_result", "id", "content"}
     {"type": "final", "text", "tokens", "cost"}   {"type": "error", "message"}
"""

import asyncio
import json
import logging
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from .switches import SwitchClient, SwitchError

HERE = Path(__file__).parent
ANSWER_TIMEOUT = 180  # seconds for one answer
MAX_STEPS = 40  # model calls plus tool calls for one answer
log = logging.getLogger("noc_console")

SwitchNames = Annotated[
    list[Annotated[str, Field(pattern=r"^[A-Za-z0-9*?_.-]{1,64}$")]], Field(max_length=200)
]


class RunRequest(BaseModel):
    switches: SwitchNames
    command: str = Field(max_length=300)


class ChatRequest(BaseModel):
    thread: str = Field(pattern=r"^[A-Za-z0-9-]{16,64}$")
    message: str = Field(min_length=1, max_length=4000)
    switches: SwitchNames = []  # empty = the agent chooses


async def require_login(credentials: Annotated[HTTPBasicCredentials, Depends(HTTPBasic())]) -> str:
    """Check NOC_USER / NOC_PASSWORD and return the user name."""
    user, password = os.getenv("NOC_USER") or "noc", os.getenv("NOC_PASSWORD") or ""
    user_ok = secrets.compare_digest(credentials.username.encode(), user.encode())
    password_ok = secrets.compare_digest(credentials.password.encode(), password.encode())
    if not (password and user_ok and password_ok):
        await asyncio.sleep(1)  # slows down password guessing
        raise HTTPException(401, "Wrong user name or password", {"WWW-Authenticate": "Basic"})
    return user


def same_origin(request: Request) -> None:
    """Refuse requests sent by other web sites using the browser's saved login."""
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower():
        raise HTTPException(403, "Request from another site refused")


def create_noc_router(client: SwitchClient, agent, model_name: str = "", login=require_login,
                      audit_file: Path = HERE / "data" / "audit.jsonl") -> APIRouter:
    """login: a FastAPI dependency that returns the user name or raises HTTPException."""
    router = APIRouter(prefix="/noc", dependencies=[Depends(same_origin)])
    User = Annotated[str, Depends(login)]
    busy: set[str] = set()
    tasks: set[asyncio.Task] = set()  # keeps running answers from being garbage-collected

    def audit(request: Request, user: str, kind: str, **data) -> None:
        audit_file.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "user": user,
            "client": request.client.host if request.client else "", "kind": kind, **data,
        }
        with audit_file.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")

    @router.get("/")
    async def page(user: User):
        return FileResponse(HERE / "static" / "index.html", headers={
            "Cache-Control": "no-cache",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                                       "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                       "frame-ancestors 'none'",
        })

    @router.get("/api/info")
    async def info(user: User):
        return {"model": model_name, "user": user}

    # Plain "def" endpoints run in a thread, so slow switches do not block other users.
    @router.get("/api/switches")
    def switches(user: User):
        try:
            return {"switches": client.names()}
        except SwitchError as error:
            raise HTTPException(502, str(error)) from None

    @router.post("/api/run")
    def run(body: RunRequest, request: Request, user: User):
        audit(request, user, "run", switches=body.switches, command=body.command)
        try:
            return {"results": client.run(body.switches, body.command)}
        except SwitchError as error:
            raise HTTPException(400, str(error)) from None

    @router.post("/api/chat")
    async def chat(body: ChatRequest, request: Request, user: User):
        thread = f"noc:{user}:{body.thread}"
        if thread in busy:
            raise HTTPException(409, "This conversation is still working on an answer.")
        audit(request, user, "question", thread=body.thread, text=body.message, switches=body.switches)
        question = body.message
        if body.switches:
            question += "\n\nOnly check these switches: " + ", ".join(body.switches)
        queue: asyncio.Queue = asyncio.Queue()

        async def work() -> None:
            text, tokens, cost = "", 0, 0.0
            try:
                async with asyncio.timeout(ANSWER_TIMEOUT):
                    async for update in agent.astream(
                        {"messages": [{"role": "user", "content": question}]},
                        {"configurable": {"thread_id": thread}, "recursion_limit": MAX_STEPS},
                        stream_mode="updates",
                    ):
                        for message in (m for step in update.values() for m in step["messages"]):
                            if message.type == "tool":
                                queue.put_nowait({"type": "tool_result", "id": message.tool_call_id,
                                                  "content": message.text})
                                continue
                            tokens += (message.usage_metadata or {}).get("total_tokens", 0)
                            cost += message.response_metadata.get("cost") or 0
                            text = message.text
                            for call in message.tool_calls:
                                audit(request, user, "agent", thread=body.thread,
                                      tool=call["name"], args=call["args"])
                                queue.put_nowait({"type": "tool_call", "id": call["id"],
                                                  "name": call["name"], "args": call["args"]})
                queue.put_nowait({"type": "final", "text": text or "The model gave no answer.",
                                  "tokens": tokens, "cost": cost})
            except Exception as error:
                log.exception("Answer failed")
                # A half-finished turn would break the next question, so forget the conversation.
                await agent.checkpointer.adelete_thread(thread)
                reason = (f"No answer after {ANSWER_TIMEOUT} seconds" if isinstance(error, TimeoutError)
                          else f"{type(error).__name__}: {str(error)[:300]}")
                queue.put_nowait({"type": "error",
                                  "message": f"{reason}. The conversation was reset; please ask again."})
            finally:
                busy.discard(thread)
                queue.put_nowait(None)

        busy.add(thread)
        task = asyncio.create_task(work())
        tasks.add(task)
        task.add_done_callback(tasks.discard)

        async def stream():
            while (event := await queue.get()) is not None:
                yield f"data: {json.dumps(event)}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache", "X-Accel-Buffering": "no",  # nginx: do not hold back events
        })

    return router
