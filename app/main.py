"""LAN chat server for crockbot."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.config import MODES, ROOT, SHAPES, hardware_look, load_settings
from app.ollama import Ollama
from app.orchestrator import parse_command, plan_reply_kind, stream_reply
from app.routines import next_occurrence, routine_loop
from app.store import Store, title_from

log = logging.getLogger("crockbot")
COOKIE = "crockbot_auth"
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
ID_RE = re.compile(r"^[a-z0-9]{1,40}$")


def _secret_path(database):
    return database.parent / "secret.key"


def _load_secret(database) -> bytes:
    path = _secret_path(database)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return path.read_bytes()
    key = secrets.token_bytes(32)
    path.write_bytes(key)
    return key


def _token(passphrase: str, secret: bytes) -> str:
    return hmac.new(secret, passphrase.encode(), hashlib.sha256).hexdigest()


def _passphrase_ok(given: str, expected: str) -> bool:
    return hmac.compare_digest(
        hashlib.sha256(given.encode()).digest(),
        hashlib.sha256(expected.encode()).digest(),
    )


def _authed(request: Request) -> bool:
    settings = request.app.state.settings
    if not settings.passphrase:
        return True
    cookie = request.cookies.get(COOKIE, "")
    expected = _token(settings.passphrase, request.app.state.secret)
    if len(cookie) != len(expected):
        return False
    return hmac.compare_digest(cookie, expected)


def _require(request: Request) -> None:
    if not _authed(request):
        raise HTTPException(status_code=401, detail="Sign in")


def _sse(payload: dict) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def _clean_history(items) -> list[dict]:
    if not isinstance(items, list):
        return []
    cleaned = []
    for item in items[-12:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and isinstance(content, str) and content.strip():
            cleaned.append({"role": role, "content": content[:8000]})
    return cleaned


def _check_color(color: str) -> str:
    if not COLOR_RE.match(color or ""):
        raise HTTPException(status_code=400, detail="Pick a color from the palette")
    return color


def _check_shape(shape: str) -> str:
    if shape not in SHAPES:
        raise HTTPException(status_code=400, detail="Pick a shape")
    return shape


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    store = Store(settings.database)
    store.init()
    look = hardware_look(settings)
    store.apply_hardware_look(look["crock"], look["worker"])
    app.state.settings = settings
    app.state.store = store
    app.state.secret = _load_secret(settings.database)
    app.state.http = httpx.AsyncClient()
    app.state.ollama = Ollama(app.state.http)
    app.state.worker_lock = asyncio.Lock()
    app.state.stop_routines = asyncio.Event()
    app.state.routine_task = asyncio.create_task(routine_loop(app, app.state.stop_routines))
    log.info("crockbot listening on %s:%s", settings.host, settings.port)
    yield
    app.state.stop_routines.set()
    app.state.routine_task.cancel()
    await app.state.http.aclose()


app = FastAPI(title="crockbot", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.middleware("http")
async def no_store_pages(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
async def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/session")
async def session(request: Request):
    settings = request.app.state.settings
    return {"authRequired": bool(settings.passphrase), "authed": _authed(request)}


@app.post("/api/login")
async def login(request: Request):
    settings = request.app.state.settings
    body = await request.json()
    given = str(body.get("passphrase") or "")
    if not settings.passphrase or not _passphrase_ok(given, settings.passphrase):
        raise HTTPException(status_code=401, detail="That passphrase is wrong")
    response = JSONResponse({"ok": True})
    response.set_cookie(
        COOKIE,
        _token(settings.passphrase, request.app.state.secret),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
        path="/",
    )
    return response


@app.post("/api/logout")
async def logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE, path="/")
    return response


@app.get("/api/bootstrap")
async def bootstrap(request: Request):
    _require(request)
    store: Store = request.app.state.store
    return {
        "profile": store.profile(),
        "bots": store.bots(),
        "chats": store.chats(),
        "skills": store.skills(),
        "routines": store.routines(),
        "queue": store.queue_items(),
    }


@app.post("/api/routines")
async def create_routine(request: Request):
    _require(request)
    body = await request.json()
    name = str(body.get("name") or "").strip()
    prompt = str(body.get("prompt") or "").strip()
    if not name or len(name) > 40:
        raise HTTPException(status_code=400, detail="Give the routine a name up to 40 characters")
    if not prompt or len(prompt) > 2000:
        raise HTTPException(status_code=400, detail="Say what the routine should do")
    try:
        hour = int(body.get("hour"))
        minute = int(body.get("minute"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Pick a time") from None
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        raise HTTPException(status_code=400, detail="Pick a time")
    days = "".join(dict.fromkeys(ch for ch in str(body.get("days") or "") if ch in "0123456"))
    if not days:
        raise HTTPException(status_code=400, detail="Pick at least one day")
    store: Store = request.app.state.store
    bot = store.bot(str(body.get("botId") or "crock"))
    if bot is None:
        raise HTTPException(status_code=404, detail="Bot not found")
    zone = store.profile().get("timezone") or ""
    routine = store.save_routine(
        name=name,
        bot_id=bot["id"],
        prompt=prompt,
        hour=hour,
        minute=minute,
        days=days,
        next_at=next_occurrence(hour, minute, days, zone),
    )
    return routine


@app.delete("/api/routines/{routine_id}")
async def remove_routine(routine_id: str, request: Request):
    _require(request)
    _check_id(routine_id)
    if not request.app.state.store.delete_routine(routine_id):
        raise HTTPException(status_code=404, detail="Routine not found")
    return {"ok": True}


@app.post("/api/bots")
async def create_bot(request: Request):
    _require(request)
    body = await request.json()
    name = str(body.get("name") or "").strip()
    if not name or len(name) > 40:
        raise HTTPException(status_code=400, detail="Give the bot a name up to 40 characters")
    try:
        bot = request.app.state.store.create_bot(
            name, _check_shape(str(body.get("shape") or "")), _check_color(str(body.get("color") or ""))
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return bot


@app.get("/api/bots/{bot_id}")
async def get_bot(bot_id: str, request: Request):
    _require(request)
    _check_id(bot_id)
    store: Store = request.app.state.store
    bot = store.bot(bot_id)
    if bot is None:
        raise HTTPException(status_code=404, detail="Bot not found")
    return {
        "bot": bot,
        "memories": store.memories(bot_id),
        "profile": store.profile(),
        "skills": store.skills(),
    }


@app.patch("/api/bots/{bot_id}")
async def patch_bot(bot_id: str, request: Request):
    _require(request)
    _check_id(bot_id)
    body = await request.json()
    kwargs = {}
    if "name" in body:
        name = str(body.get("name") or "").strip()
        if not name or len(name) > 40:
            raise HTTPException(status_code=400, detail="Give the bot a name up to 40 characters")
        kwargs["name"] = name
    if "label" in body:
        label = str(body.get("label") or "").strip()
        if len(label) > 80:
            raise HTTPException(status_code=400, detail="Keep the label under 80 characters")
        kwargs["label"] = label
    if "shape" in body:
        kwargs["shape"] = _check_shape(str(body.get("shape") or ""))
    if "color" in body:
        kwargs["color"] = _check_color(str(body.get("color") or ""))
    try:
        bot = request.app.state.store.update_bot(bot_id, **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if bot is None:
        raise HTTPException(status_code=404, detail="Bot not found")
    return bot


@app.patch("/api/profile")
async def patch_profile(request: Request):
    _require(request)
    body = await request.json()
    name = body.get("name")
    timezone_name = body.get("timezone")
    if name is not None:
        name = str(name).strip()
        if len(name) > 80:
            raise HTTPException(status_code=400, detail="Keep your name under 80 characters")
    if timezone_name is not None:
        timezone_name = str(timezone_name).strip()
        if len(timezone_name) > 80:
            raise HTTPException(status_code=400, detail="Keep the time zone under 80 characters")
    return request.app.state.store.set_profile(name=name, timezone_name=timezone_name)


@app.delete("/api/memories/{memory_id}")
async def delete_memory(memory_id: str, request: Request):
    _require(request)
    _check_id(memory_id)
    if not request.app.state.store.delete_memory(memory_id):
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"ok": True}


@app.delete("/api/skills/{skill_id}")
async def delete_skill(skill_id: str, request: Request):
    _require(request)
    _check_id(skill_id)
    if not request.app.state.store.delete_skill(skill_id):
        raise HTTPException(status_code=404, detail="Skill not found")
    return {"ok": True}


@app.get("/api/chats/{chat_id}")
async def get_chat(chat_id: str, request: Request):
    _require(request)
    _check_id(chat_id)
    store: Store = request.app.state.store
    chat = store.chat(chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return {"chat": chat, "messages": store.messages(chat_id)}


@app.delete("/api/chats/{chat_id}")
async def delete_chat(chat_id: str, request: Request):
    _require(request)
    _check_id(chat_id)
    if not request.app.state.store.delete_chat(chat_id):
        raise HTTPException(status_code=404, detail="Chat not found")
    return {"ok": True}


@app.post("/api/chat")
async def post_chat(request: Request):
    _require(request)
    body = await request.json()
    mode = _mode(body.get("mode"))
    content = str(body.get("content") or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="Message is empty")
    if len(content) > 8000:
        raise HTTPException(status_code=400, detail="Message is too long")
    store: Store = request.app.state.store
    if body.get("private"):
        bot = store.bot(str(body.get("botId") or "crock"))
        if bot is None:
            raise HTTPException(status_code=404, detail="Bot not found")
        return _stream(
            request,
            bot=bot,
            mode=mode,
            history=_clean_history(body.get("history")),
            user_text=content,
            persist=False,
            chat_id=None,
            title=title_from(content),
            resume=_resume_for(mode, content, _pending_from_body(body)),
        )
    chat_id = body.get("chatId")
    if chat_id:
        _check_id(str(chat_id))
        chat = store.chat(str(chat_id))
        if chat is None:
            raise HTTPException(status_code=404, detail="Chat not found")
        bot = store.bot(chat["botId"])
        if bot is None:
            raise HTTPException(status_code=404, detail="Bot not found")
        title = chat["title"]
        chat_id = chat["id"]
    else:
        bot = store.bot(str(body.get("botId") or "crock"))
        if bot is None:
            raise HTTPException(status_code=404, detail="Bot not found")
        title = title_from(content)
        chat = store.create_chat(bot["id"], title)
        chat_id = chat["id"]
    history = [{"role": item["role"], "content": item["content"]} for item in store.messages(chat_id)]
    pending = store.chat(chat_id)
    resume = _resume_for(mode, content, pending["pending"] if pending else None)
    store.add_message(chat_id, "user", content, {"steps": [], "seconds": 0})
    return _stream(
        request,
        bot=bot,
        mode=mode,
        history=history,
        user_text=content,
        persist=True,
        chat_id=chat_id,
        title=title,
        resume=resume,
    )


@app.post("/api/chats/{chat_id}/regenerate")
async def regenerate(chat_id: str, request: Request):
    _require(request)
    _check_id(chat_id)
    body = await request.json()
    mode = _mode(body.get("mode"))
    store: Store = request.app.state.store
    chat = store.chat(chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    messages = store.messages(chat_id)
    removed = None
    if messages and messages[-1]["role"] == "assistant":
        removed = messages[-1]
        store.delete_message(messages[-1]["id"])
        messages = messages[:-1]
    if not messages or messages[-1]["role"] != "user":
        raise HTTPException(status_code=400, detail="Nothing to try again")
    user_text = messages[-1]["content"]
    history = [{"role": item["role"], "content": item["content"]} for item in messages[:-1]]
    bot = store.bot(chat["botId"])
    if bot is None:
        raise HTTPException(status_code=404, detail="Bot not found")
    resume = _regenerate_resume(mode, user_text, messages, removed)
    store.set_pending(chat_id, None)
    return _stream(
        request,
        bot=bot,
        mode=mode,
        history=history,
        user_text=user_text,
        persist=True,
        chat_id=chat_id,
        title=chat["title"],
        resume=resume,
    )


def _seconds(started: float, parts: list[str]) -> int:
    if not "".join(parts).strip():
        return 0
    return max(1, round(time.monotonic() - started))


def _save_reply(store: Store, persist: bool, chat_id, parts: list[str], trace: dict) -> None:
    content = "".join(parts).strip()
    if not persist or not chat_id or not content:
        return
    try:
        store.add_message(chat_id, "assistant", content, trace)
    except Exception:
        log.exception("could not save the reply")


def _pending_from_body(body) -> dict | None:
    raw = body.get("pending")
    if not isinstance(raw, dict):
        return None
    goals = []
    for item in raw.get("goals") or []:
        if isinstance(item, str) and item.strip():
            goals.append(item.strip()[:180])
        if len(goals) >= 8:
            break
    if not goals:
        return None
    return {
        "status": "confirm",
        "goals": goals,
        "request": str(raw.get("request") or "")[:2000],
    }


def _regenerate_resume(mode: str, user_text: str, messages: list[dict], removed: dict | None) -> dict | None:
    trace = (removed or {}).get("trace") or {}
    goals = [str(item).strip()[:180] for item in (trace.get("goals") or []) if str(item).strip()]
    if mode != "auto" or not goals or trace.get("awaiting"):
        return None
    if plan_reply_kind(user_text) != "approve":
        return None
    request = str(trace.get("request") or "").strip()
    if not request:
        earlier = [item["content"] for item in messages[:-1] if item["role"] == "user"]
        request = earlier[-1] if earlier else goals[0]
    return {
        "kind": "approve",
        "goals": goals[:8],
        "request": str(request)[:2000],
        "feedback": user_text,
    }


def _resume_for(mode: str, content: str, pending: dict | None) -> dict | None:
    if mode != "auto" or not pending or pending.get("status") != "confirm":
        return None
    if parse_command(content):
        return None
    goals = [str(item).strip()[:180] for item in (pending.get("goals") or []) if str(item).strip()]
    goals = goals[:8]
    if not goals:
        return None
    request = str(pending.get("request") or "").strip() or goals[0]
    return {
        "kind": plan_reply_kind(content),
        "goals": goals,
        "request": request[:2000],
        "feedback": content,
    }


def _stream(request, *, bot, mode, history, user_text, persist, chat_id, title, resume=None):
    settings = request.app.state.settings
    store: Store = request.app.state.store
    ollama: Ollama = request.app.state.ollama

    async def generate():
        worker_lock = request.app.state.worker_lock
        if worker_lock.locked():
            yield _sse({"type": "step", "label": "Waiting for the worker"})
        await worker_lock.acquire()
        started = time.monotonic()
        parts: list[str] = []
        steps: list[dict] = []
        goals: list[str] = []
        awaiting = ""
        request_text = ""
        try:
            try:
                yield _sse(
                    {
                        "type": "meta",
                        "chatId": chat_id,
                        "title": title,
                        "botId": bot["id"],
                        "private": not persist,
                    }
                )
                async for event in stream_reply(
                    settings=settings,
                    store=store,
                    ollama=ollama,
                    bot=bot,
                    mode=mode,
                    history=history,
                    user_text=user_text,
                    persist=persist,
                    resume=resume,
                ):
                    if await request.is_disconnected():
                        break
                    if event["type"] == "step":
                        steps.append({"label": event["label"], "state": "done"})
                    elif event["type"] == "token":
                        parts.append(event["text"])
                    elif event["type"] == "text":
                        parts = [event["text"]]
                    elif event["type"] == "error":
                        if parts:
                            parts.append("\n\n" + event["text"])
                        else:
                            parts = [event["text"]]
                    elif event["type"] == "goals":
                        goals = [str(item) for item in (event.get("goals") or [])]
                    elif event["type"] == "plan" and persist and chat_id:
                        if event.get("status") == "confirm":
                            goals = [str(item) for item in (event.get("goals") or goals)]
                            awaiting = "confirm"
                            request_text = str(event.get("request") or "")
                            store.set_pending(
                                chat_id,
                                {"goals": goals, "request": request_text},
                            )
                        elif event.get("status") == "clear":
                            awaiting = ""
                            store.set_pending(chat_id, None)
                    yield _sse(event)
            except Exception:
                log.exception("turn failed")
                if not "".join(parts).strip():
                    text = "Something went wrong before the reply finished."
                    parts.append(text)
                    yield _sse({"type": "error", "text": text})
        finally:
            trace = {"steps": steps, "seconds": _seconds(started, parts), "goals": goals}
            if awaiting:
                trace["awaiting"] = awaiting
                trace["request"] = request_text
            _save_reply(store, persist, chat_id, parts, trace)
            worker_lock.release()
        try:
            if not await request.is_disconnected():
                yield _sse(
                    {
                        "type": "done",
                        "chatId": chat_id,
                        "title": title,
                        "seconds": _seconds(started, parts),
                        "botId": bot["id"],
                    }
                )
        except Exception:
            log.exception("could not finish the stream")

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _mode(value) -> str:
    mode = str(value or "auto")
    if mode not in MODES:
        raise HTTPException(status_code=400, detail="Unknown mode")
    return mode


def _check_id(value: str) -> None:
    if not ID_RE.match(value or ""):
        raise HTTPException(status_code=400, detail="Unknown id")


def main() -> None:
    import uvicorn

    settings = load_settings()
    uvicorn.run("app.main:app", host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
