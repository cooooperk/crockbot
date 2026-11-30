"""Turn a user message into steps, then a reply.

Fast calls the worker once. Auto asks the small planner for one goal at a
time, shows that list, and waits for a yes before the worker starts. Expert
asks for one JSON step at a time, and a broken expert plan falls through
to the worker.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from datetime import datetime

from app.config import Settings
from app.ollama import Ollama, OllamaError, friendly_error
from app.store import Store

log = logging.getLogger("crockbot")

ACTIONS = {"reply", "clarify", "remember", "recall", "work"}

PLANNER_SYSTEM = (
    "You are the planner for a home assistant. Output one JSON object and nothing else.\n"
    '{"action":"reply","text":"..."} for a short greeting or tiny talk.\n'
    '{"action":"clarify","text":"..."} for one clarifying question.\n'
    '{"action":"remember","text":"..."} to store a lasting fact or rule.\n'
    '{"action":"recall"} to read saved memory before answering.\n'
    '{"action":"work","task":"..."} to have the writer answer. Use work for real questions.\n'
    "Do not answer hard questions yourself."
)

GOAL_SYSTEM = (
    "You add one next goal. Output one JSON object and nothing else.\n"
    '{"goal":"one short concrete step"}\n'
    '{"done":true} when the list is enough.\n'
    "Do not answer the user. Do not repeat a listed goal."
)

CONFIRM = (
    "Do these goals fit what you want? Tell me what to change, "
    "or say go ahead and I'll send them to the worker."
)

_APPROVE = re.compile(
    r"(?i)^(yes|yep|yeah|yup|ok|okay|sure|go|go ahead|do it|looks good|"
    r"that works|perfect|approved|no changes|sounds good|that'?s good|"
    r"that is good|lgtm|send it|start)[.!]?$"
)


def parse_command(text: str) -> dict | None:
    stripped = text.strip()
    if re.fullmatch(r"(?i)what do you remember(?: about me)?[?.]?", stripped):
        return {"type": "recall"}
    match = re.fullmatch(r"(?i)remember(?:\s+that)?\s+my\s+name\s+is\s+(.+)", stripped)
    if match:
        return {"type": "name", "text": _plain(match.group(1))}
    match = re.fullmatch(
        r"(?i)remember(?:\s+that)?\s+my\s+time\s*zone\s+is\s+(.+)",
        stripped,
    )
    if match:
        return {"type": "timezone", "text": _plain(match.group(1))}
    if re.fullmatch(r"(?i)forget\s+my\s+name\.?", stripped):
        return {"type": "forget_name"}
    if re.fullmatch(r"(?i)forget\s+my\s+time\s*zone\.?", stripped):
        return {"type": "forget_timezone"}
    match = re.fullmatch(r"(?i)forget(?:\s+that)?\s+(.+)", stripped)
    if match:
        return {"type": "forget", "text": _plain(match.group(1))}
    match = re.fullmatch(
        r"(?i)save\s+that\s+as\s+a\s+skill\s+called\s+[\"']?(.+?)[\"']?",
        stripped,
    )
    if match:
        return {"type": "skill", "name": _plain(match.group(1))}
    match = re.fullmatch(r"(?i)remember(?:\s+that)?\s+(.+)", stripped)
    if match:
        return {"type": "remember", "text": _plain(match.group(1))}
    return None


def parse_action(text: str) -> dict | None:
    data = _extract_obj(text)
    if not isinstance(data, dict):
        return None
    action = str(data.get("action", "")).strip().lower()
    if action not in ACTIONS:
        return None
    body = str(data.get("text") or "").strip()
    task = str(data.get("task") or "").strip()
    if action in {"reply", "clarify", "remember"} and not body:
        return None
    return {"action": action, "text": body, "task": task}


def plan_reply_kind(text: str) -> str:
    stripped = text.strip()
    if _APPROVE.fullmatch(stripped):
        return "approve"
    if re.match(r"(?i)^(yes|yep|yeah|ok|okay|sure|go ahead|looks good|sounds good)\b", stripped):
        if re.search(r"(?i)\b(but|except|change|instead|add|remove|don't|do not|wrong|missing)\b", stripped):
            return "revise"
        return "approve"
    return "revise"


def parse_goal(text: str) -> dict | None:
    data = _extract_obj(text)
    if not isinstance(data, dict):
        return None
    if data.get("done") is True or str(data.get("done", "")).strip().lower() == "true":
        return {"done": True}
    goal = str(data.get("goal") or data.get("step") or "").strip()
    if not goal:
        return None
    return {"goal": _clip_goal(goal)}


def memory_kind(text: str) -> str:
    folded = text.lower()
    if folded.startswith("to ") or "always " in folded or "never " in folded:
        return "rule"
    return "fact"


async def stream_reply(
    *,
    settings: Settings,
    store: Store,
    ollama: Ollama,
    bot: dict,
    mode: str,
    history: list[dict],
    user_text: str,
    persist: bool,
    resume: dict | None = None,
) -> AsyncIterator[dict]:
    command = parse_command(user_text)
    if command:
        async for event in _command(store, bot, history, command, persist):
            yield event
        return

    if mode == "fast":
        async for event in _worker_answer(
            settings, store, ollama, bot, history, user_text, task="", thorough=False, label="Answering", persist=persist
        ):
            yield event
        return

    if mode == "auto":
        if resume and resume.get("kind") == "approve" and resume.get("goals"):
            async for event in _run_goals(
                settings, store, ollama, bot, history, resume, persist
            ):
                yield event
            return
        async for event in _propose_goals(
            settings, ollama, bot, user_text, resume
        ):
            yield event
        return

    max_steps = max(1, settings.expert_steps)
    previous: list[str] = []
    for _ in range(max_steps):
        yield {"type": "step", "label": "Choosing a step"}
        decision = await _plan(settings, ollama, bot, store, user_text, mode, previous)
        if decision is None:
            log.warning("Planner returned no usable step; asking the worker directly")
            async for event in _worker_answer(
                settings, store, ollama, bot, history, user_text,
                task="", thorough=(mode == "expert"), label="Asked the worker", persist=persist,
            ):
                yield event
            return
        action = decision["action"]
        if action == "recall":
            yield {"type": "step", "label": "Checked memory"}
            previous.append("checked memory")
            if mode == "auto":
                yield {"type": "text", "text": _memory_text(store, bot)}
                return
            continue
        if action == "remember":
            note = decision["text"]
            if persist:
                store.add_memory(bot["id"], memory_kind(note), note)
                yield {"type": "memory"}
                yield {"type": "step", "label": "Saved to memory"}
            else:
                yield {"type": "step", "label": "Kept this chat private"}
            if mode == "auto":
                yield {"type": "text", "text": _remember_reply(persist)}
                return
            previous.append("saved a note")
            continue
        if action in {"reply", "clarify"}:
            label = "Replied" if action == "reply" else "Asked a question"
            yield {"type": "step", "label": label}
            yield {"type": "text", "text": decision["text"]}
            return
        task = decision["task"] or user_text
        async for event in _worker_answer(
            settings, store, ollama, bot, history, user_text,
            task=task, thorough=(mode == "expert"), label="Asked the worker", persist=persist,
        ):
            yield event
        return

    async for event in _worker_answer(
        settings, store, ollama, bot, history, user_text,
        task="", thorough=True, label="Asked the worker", persist=persist,
    ):
        yield event


async def _plan(settings, ollama, bot, store, user_text, mode, previous) -> dict | None:
    notes = len(store.memories(bot["id"]))
    user = (
        f"Bot name: {bot['name']}\n"
        f"Label: {bot['label'] or 'none'}\n"
        f"Mode: {mode}\n"
        f"Saved notes: {notes}\n"
        f"Earlier steps: {'; '.join(previous) or 'none'}\n"
        f"User message:\n{user_text[:2000]}"
    )
    messages = [
        {"role": "system", "content": PLANNER_SYSTEM},
        {"role": "user", "content": user},
    ]
    options = {"num_ctx": settings.admin_num_ctx, "num_predict": 160, "temperature": 0.1}
    try:
        raw = await ollama.complete(settings.admin_url, settings.admin_model, messages, options)
    except OllamaError as exc:
        log.warning("Primary planner failed: %s", exc)
        if not settings.admin_fallback or settings.admin_fallback == settings.admin_model:
            return None
        try:
            raw = await ollama.complete(
                settings.admin_url, settings.admin_fallback, messages, options
            )
        except OllamaError as fallback_exc:
            log.warning("Fallback planner failed: %s", fallback_exc)
            return None
    decision = parse_action(raw)
    if decision is None:
        log.warning("Unparsed planner output: %s", raw[:200].replace("\n", " "))
    return decision


async def _propose_goals(settings, ollama, bot, user_text, resume) -> AsyncIterator[dict]:
    request = user_text
    feedback = ""
    rejected: list[str] = []
    if resume and resume.get("kind") == "revise":
        request = str(resume.get("request") or user_text)
        feedback = str(resume.get("feedback") or user_text)
        rejected = [str(item) for item in (resume.get("goals") or [])]
    goals: list[str] = []
    cap = max(1, settings.auto_goals)
    while len(goals) < cap:
        yield {"type": "step", "label": "Choosing a goal"}
        raw = await _next_goal(settings, ollama, bot, request, goals, rejected, feedback)
        parsed = parse_goal(raw) if raw else None
        if parsed is None:
            if not goals:
                log.warning("Planner returned no goal; using the request as the first goal")
                goals.append(_clip_goal(request))
                yield {"type": "goals", "goals": list(goals), "active": 0}
            break
        if parsed.get("done"):
            if not goals:
                goals.append(_clip_goal(request))
                yield {"type": "goals", "goals": list(goals), "active": 0}
            break
        goal = parsed["goal"]
        if any(goal.lower() == existing.lower() for existing in goals):
            break
        goals.append(goal)
        yield {"type": "goals", "goals": list(goals), "active": len(goals) - 1}
    yield {"type": "step", "label": "Asking you"}
    yield {"type": "text", "text": CONFIRM}
    yield {
        "type": "plan",
        "status": "confirm",
        "goals": goals,
        "request": request[:2000],
    }


async def _run_goals(settings, store, ollama, bot, history, resume, persist) -> AsyncIterator[dict]:
    goals = [str(item).strip() for item in resume.get("goals") or [] if str(item).strip()]
    request = str(resume.get("request") or "").strip() or goals[0]
    yield {"type": "step", "label": "Starting the worker"}
    yield {"type": "goals", "goals": goals}
    notes: list[tuple[str, str]] = []
    previous = ""
    for index, goal in enumerate(goals):
        upcoming = goals[index + 1] if index + 1 < len(goals) else ""
        yield {"type": "step", "label": "Noting: " + goal[:64]}
        yield {"type": "goals", "goals": goals, "active": index}
        bits: list[str] = []
        failed = False
        async for event in _worker_answer(
            settings, store, ollama, bot, history, request,
            task=goal,
            thorough=False,
            label="",
            persist=False,
            announce=False,
            upcoming=upcoming,
            earlier=previous,
            scoped=True,
            model=settings.worker_fast,
            predict=160,
        ):
            if event["type"] == "token":
                bits.append(event["text"])
                continue
            yield event
            if event["type"] == "error":
                failed = True
                break
        if failed:
            return
        note = " ".join("".join(bits).split())
        if note:
            notes.append((goal, note[:700]))
            previous = note[:300]
    choice = "fast"
    if settings.worker_careful != settings.worker_fast:
        choice = await _choose_model(settings, ollama, request, goals)
    model = settings.worker_careful if choice == "careful" else settings.worker_fast
    label = "Writing the answer" if model == settings.worker_fast else f"Writing with {model}"
    yield {"type": "step", "label": label}
    yield {"type": "goals", "goals": goals}
    failed = False
    async for event in _write_answer(
        settings, store, ollama, bot, history, request, notes, model=model, persist=persist
    ):
        yield event
        if event["type"] == "error":
            failed = True
    if not failed:
        yield {"type": "plan", "status": "clear"}


async def run_saved_task(settings, store, ollama, bot, prompt: str) -> tuple[str, str]:
    goals: list[str] = []
    async for event in _propose_goals(settings, ollama, bot, prompt, None):
        if event["type"] == "goals":
            goals = list(event["goals"])
    if not goals:
        goals = [_clip_goal(prompt)]
    parts: list[str] = []
    error = ""
    async for event in _run_goals(
        settings, store, ollama, bot, [], {"kind": "approve", "goals": goals, "request": prompt}, True
    ):
        if event["type"] == "token":
            parts.append(event["text"])
        elif event["type"] == "error":
            error = event["text"]
    content = "".join(parts).strip()
    if content:
        return content, ""
    return "", error or "The worker returned an empty reply."


async def _next_goal(settings, ollama, bot, request, goals, rejected, feedback) -> str | None:
    lines = [f"Bot: {bot['name']}", "Request:", request[:700], "Goals so far:"]
    if goals:
        lines.extend(f"- {item[:160]}" for item in goals)
    else:
        lines.append("(none yet. Write the first goal.)")
    if rejected:
        lines.append("The user rejected this earlier list:")
        lines.extend(f"- {item[:160]}" for item in rejected)
    if feedback:
        lines.append("Change requested:")
        lines.append(feedback[:400])
    messages = [
        {"role": "system", "content": GOAL_SYSTEM},
        {"role": "user", "content": "\n".join(lines)},
    ]
    options = {"num_ctx": settings.admin_num_ctx, "num_predict": 80, "temperature": 0.1}
    try:
        return await ollama.complete(settings.admin_url, settings.admin_model, messages, options)
    except OllamaError as exc:
        log.warning("Goal planner failed: %s", exc)
        if not settings.admin_fallback or settings.admin_fallback == settings.admin_model:
            return None
        try:
            return await ollama.complete(
                settings.admin_url, settings.admin_fallback, messages, options
            )
        except OllamaError as fallback_exc:
            log.warning("Fallback goal planner failed: %s", fallback_exc)
            return None


async def _choose_model(settings, ollama, request, goals) -> str:
    if len(goals) >= 3:
        fallback = "careful"
    else:
        fallback = "fast"
    messages = [
        {
            "role": "system",
            "content": (
                'Pick the writer. Output one JSON object and nothing else.\n'
                '{"model":"fast"} for an ordinary short answer.\n'
                '{"model":"careful"} when the answer should be longer or more careful.'
            ),
        },
        {
            "role": "user",
            "content": "Request:\n" + request[:400] + "\nGoals:\n" + "\n".join(f"- {goal[:80]}" for goal in goals),
        },
    ]
    options = {"num_ctx": settings.admin_num_ctx, "num_predict": 40, "temperature": 0}
    try:
        raw = await ollama.complete(settings.admin_url, settings.admin_model, messages, options)
    except OllamaError as exc:
        log.warning("Model choice failed: %s", exc)
        return fallback
    data = _extract_obj(raw)
    if isinstance(data, dict):
        picked = str(data.get("model") or "").strip().lower()
        if picked in {"fast", "careful"}:
            return picked
    return fallback


async def _write_answer(settings, store, ollama, bot, history, request, notes, *, model, persist):
    messages = _synthesis_messages(settings, store, bot, history, request, notes)
    async for event in _worker_answer(
        settings, store, ollama, bot, history, request,
        task="",
        thorough=True,
        label="",
        persist=persist,
        announce=False,
        model=model,
        messages=messages,
    ):
        yield event


def _synthesis_messages(settings, store, bot, history, request, notes) -> list[dict]:
    profile = store.profile()
    lines = [
        f"You are {bot['name']}, a local assistant on the user's home network.",
        "Write one answer the user can read from start to finish.",
        "Use the notes. Do not list the goals, and do not say the work was split into steps.",
        "Leave out a note that does not help.",
    ]
    if profile.get("name"):
        lines.append(f"The user's name is {profile['name']}.")
    if profile.get("timezone"):
        lines.append(f"The user's time zone is {profile['timezone']}.")
    note_lines = [f"{index}. {goal}: {text}" for index, (goal, text) in enumerate(notes, 1)]
    body = "Request:\n" + request[:1500] + "\n\nNotes:\n" + ("\n".join(note_lines) or "No notes. Answer the request directly.")
    messages = [{"role": "system", "content": "\n".join(lines)}]
    for item in history[-2:]:
        if item.get("role") in {"user", "assistant"} and item.get("content"):
            messages.append({"role": item["role"], "content": str(item["content"])[:500]})
    messages.append({"role": "user", "content": body[:6000]})
    return messages


async def _worker_answer(
    settings, store, ollama, bot, history, user_text, *, task, thorough, label, persist,
    announce=True, upcoming="", earlier="", scoped=False, model=None, predict=None, messages=None,
) -> AsyncIterator[dict]:
    if announce:
        yield {"type": "step", "label": label}
    chosen = model or settings.worker_model
    if predict is None:
        predict = settings.expert_predict if thorough else (
            settings.fast_predict if label == "Answering" else settings.auto_predict
        )
    if messages is None:
        messages = _worker_messages(
            settings, store, bot, history, user_text, task, thorough,
            upcoming=upcoming, earlier=earlier, scoped=scoped,
        )
    options = {
        "num_ctx": settings.worker_num_ctx,
        "num_predict": predict,
        "temperature": 0.6 if thorough else 0.7,
    }
    produced = False
    try:
        async for chunk in _stream_model(ollama, settings, chosen, messages, options):
            produced = True
            yield {"type": "token", "text": chunk}
    except OllamaError as exc:
        if produced:
            return
        if chosen != settings.worker_model and _missing_model(exc):
            yield {"type": "step", "label": f"{chosen} is not installed, using {settings.worker_model}"}
            try:
                async for chunk in _stream_model(ollama, settings, settings.worker_model, messages, options):
                    produced = True
                    yield {"type": "token", "text": chunk}
            except OllamaError as retry_exc:
                yield {
                    "type": "error",
                    "text": friendly_error(
                        retry_exc, role="worker", url=settings.worker_url, model=settings.worker_model
                    ),
                }
                return
        else:
            yield {
                "type": "error",
                "text": friendly_error(exc, role="worker", url=settings.worker_url, model=chosen),
            }
            return
    if not produced:
        yield {"type": "error", "text": "The worker returned an empty reply."}
        return
    if persist:
        snippet = " ".join(user_text.split())[:100]
        store.add_memory(bot["id"], "log", f"{datetime.now().strftime('%Y-%m-%d')} · {snippet}")
        yield {"type": "memory"}


async def _stream_model(ollama, settings, model, messages, options):
    async for chunk in ollama.stream(settings.worker_url, model, messages, options):
        yield chunk


def _missing_model(exc: OllamaError) -> bool:
    detail = str(exc).lower()
    return "not found" in detail or "try pulling" in detail


def _worker_messages(
    settings, store, bot, history, user_text, task, thorough,
    upcoming: str = "", earlier: str = "", scoped: bool = False,
) -> list[dict]:
    profile = store.profile()
    memories = store.memories(bot["id"])
    skills = store.skills_named_in(user_text)
    if task:
        skills = skills or store.skills_named_in(task)
    lines = [
        f"You are {bot['name']}, a local assistant on the user's home network.",
        "Be direct, clear, and a little witty. Answer the user.",
    ]
    if bot.get("label"):
        lines.append(f"Role: {bot['label']}.")
    if profile.get("name"):
        lines.append(f"The user's name is {profile['name']}.")
    if profile.get("timezone"):
        lines.append(f"The user's time zone is {profile['timezone']}.")
    rules = [item["text"] for item in memories if item["kind"] == "rule"][:8]
    facts = [item["text"] for item in memories if item["kind"] == "fact"][:12]
    logs = [item["text"] for item in memories if item["kind"] == "log"][-5:]
    if rules:
        lines.append("Rules:\n" + "\n".join(f"- {item}" for item in rules))
    if facts:
        lines.append("Facts:\n" + "\n".join(f"- {item}" for item in facts))
    if logs:
        lines.append("Recent work:\n" + "\n".join(f"- {item}" for item in logs))
    for skill in skills:
        body = skill["body"][:1500]
        lines.append(f"Skill {skill['name']}:\n{body}")
    if scoped and task and task.strip():
        lines.append(f"Do this step only: {task.strip()[:400]}")
        if upcoming and upcoming.strip():
            lines.append(
                "The next step comes after this one. Do not start it. It is: "
                + upcoming.strip()[:180]
            )
        if earlier and earlier.strip():
            lines.append("Previous step, for continuity only: " + earlier.strip()[:400])
    elif task and task.strip() and task.strip() != user_text.strip():
        lines.append(f"Focus: {task.strip()[:500]}")
    lines.append("Give a thorough answer." if thorough else "Keep the answer focused.")
    messages = [{"role": "system", "content": "\n".join(lines)}]
    for item in history[-settings.history_messages :]:
        if item.get("role") in {"user", "assistant"} and item.get("content"):
            messages.append({"role": item["role"], "content": item["content"][:8000]})
    messages.append({"role": "user", "content": user_text[:8000]})
    return messages


async def _command(store, bot, history, command, persist) -> AsyncIterator[dict]:
    kind = command["type"]
    if kind == "recall":
        yield {"type": "step", "label": "Checked memory"}
        yield {"type": "text", "text": _memory_text(store, bot)}
        return
    if not persist and kind in {"name", "timezone", "forget_name", "forget_timezone", "forget", "remember", "skill"}:
        yield {"type": "step", "label": "Kept this chat private"}
        yield {"type": "text", "text": "This chat is private, so I won't save that."}
        return
    if kind == "name":
        store.set_profile(name=command["text"][:80])
        yield {"type": "memory"}
        yield {"type": "step", "label": "Saved to memory"}
        yield {"type": "text", "text": f"I'll call you {command['text'][:80]}. That is shared with every bot."}
        return
    if kind == "timezone":
        store.set_profile(timezone_name=command["text"][:80])
        yield {"type": "memory"}
        yield {"type": "step", "label": "Saved to memory"}
        yield {"type": "text", "text": f"I'll use {command['text'][:80]} as your time zone."}
        return
    if kind == "forget_name":
        store.set_profile(name="")
        yield {"type": "memory"}
        yield {"type": "step", "label": "Forgot a note"}
        yield {"type": "text", "text": "I forgot your name."}
        return
    if kind == "forget_timezone":
        store.set_profile(timezone_name="")
        yield {"type": "memory"}
        yield {"type": "step", "label": "Forgot a note"}
        yield {"type": "text", "text": "I forgot your time zone."}
        return
    if kind == "forget":
        removed = store.forget_phrase(bot["id"], command["text"])
        yield {"type": "memory"}
        yield {"type": "step", "label": "Forgot a note"}
        if removed:
            shown = "\n".join(f"- {item}" for item in removed[:8])
            yield {"type": "text", "text": "I forgot:\n" + shown}
        else:
            yield {"type": "text", "text": "I didn't have that saved."}
        return
    if kind == "remember":
        note = command["text"][:500]
        store.add_memory(bot["id"], memory_kind(note), note)
        yield {"type": "memory"}
        yield {"type": "step", "label": "Saved to memory"}
        yield {"type": "text", "text": "I'll remember that."}
        return
    if kind == "skill":
        previous = _last_assistant(history)
        if not previous:
            yield {"type": "step", "label": "Asked a question"}
            yield {"type": "text", "text": "Save a skill after I've written the steps you want to keep."}
            return
        skill = store.save_skill(command["name"][:60], previous[:4000])
        yield {"type": "memory"}
        yield {"type": "step", "label": "Saved a skill"}
        yield {"type": "text", "text": f"Saved the skill “{skill['name']}”. Mention that name and I'll use it."}
        return


def _memory_text(store: Store, bot: dict) -> str:
    profile = store.profile()
    memories = store.memories(bot["id"])
    skills = store.skills()
    rules = [item["text"] for item in memories if item["kind"] == "rule"]
    facts = [item["text"] for item in memories if item["kind"] == "fact"]
    logs = [item["text"] for item in memories if item["kind"] == "log"][-8:]
    lines = ["About you"]
    lines.append(f"Name: {profile['name'] or 'not saved'}")
    lines.append(f"Time zone: {profile['timezone'] or 'not saved'}")
    lines.append("")
    lines.append(f"For {bot['name']}")
    lines.extend(_section("Rules", rules))
    lines.extend(_section("Facts", facts))
    lines.extend(_section("Work log", logs))
    if skills:
        lines.append("")
        lines.append("Skills")
        lines.extend(f"- {skill['name']}" for skill in skills)
    if not rules and not facts and not logs and not skills and not profile["name"] and not profile["timezone"]:
        return 'I don\'t have anything saved yet. Say "remember …" and I\'ll keep it.'
    return "\n".join(lines).strip()


def _section(title: str, items: list[str]) -> list[str]:
    if not items:
        return []
    return ["", title, *[f"- {item}" for item in items]]


def _remember_reply(persist: bool) -> str:
    if persist:
        return "I'll remember that."
    return "This chat is private, so I won't save that."


def _last_assistant(history: list[dict]) -> str:
    for item in reversed(history):
        if item.get("role") == "assistant" and item.get("content"):
            return str(item["content"])
    return ""


def _plain(text: str) -> str:
    return text.strip().rstrip(".").strip()


def _clip_goal(text: str) -> str:
    line = " ".join(str(text).split())
    return (line[:180] or "Work on the request").strip()


def _extract_obj(text: str):
    if not text or not str(text).strip():
        return None
    cleaned = str(text).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I).strip()
    data = _load_obj(cleaned)
    if data is None:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            data = _load_obj(cleaned[start : end + 1])
    return data


def _load_obj(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None
