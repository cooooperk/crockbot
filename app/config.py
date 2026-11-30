"""Load crockbot settings from YAML."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

# Sides match the Pi: 3 and 3B are triangles, 4 is a square, 5 is a pentagon.
# Pi 0 has no zero-sided picture, so it uses a hexagon.
PI_SHAPES = {"0": "hex", "3": "triangle", "4": "square", "5": "pentagon"}
SHAPES = (
    "circle",
    "triangle",
    "square",
    "pentagon",
    "hex",
    "squircle",
    "diamond",
    "pill",
    "shield",
)
MODES = ("fast", "auto", "expert")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    passphrase: str
    admin_url: str
    admin_model: str
    admin_fallback: str
    admin_num_ctx: int
    worker_url: str
    worker_model: str
    worker_fast: str
    worker_careful: str
    worker_num_ctx: int
    fast_predict: int
    auto_predict: int
    expert_predict: int
    expert_steps: int
    auto_goals: int
    history_messages: int
    admin_pi: str
    admin_color: str
    worker_pi: str
    worker_color: str
    database: Path


def _abs(path: Path) -> Path:
    return path if path.is_absolute() else ROOT / path


def load_settings() -> Settings:
    env = os.environ.get("CROCKBOT_CONFIG")
    path = Path(env) if env else ROOT / "config.yaml"
    if not path.exists():
        path = ROOT / "config.example.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    admin = raw.get("admin") or {}
    worker = raw.get("worker") or {}
    limits = raw.get("limits") or {}
    device = raw.get("device") or {}
    return Settings(
        host=str(raw.get("host") or "0.0.0.0"),
        port=int(raw.get("port") or 8080),
        passphrase=str(raw.get("passphrase") or ""),
        admin_url=str(admin.get("url") or "http://127.0.0.1:11434"),
        admin_model=str(admin.get("model") or "qwen2.5:0.5b"),
        admin_fallback=str(admin.get("fallback_model") or "gemma3:270m"),
        admin_num_ctx=int(admin.get("num_ctx") or 512),
        worker_url=str(worker.get("url") or "http://127.0.0.1:11434"),
        worker_model=str(worker.get("model") or "llama3.2:3b"),
        worker_fast=_worker_tag(worker, "fast"),
        worker_careful=_worker_tag(worker, "careful"),
        worker_num_ctx=int(worker.get("num_ctx") or 2048),
        fast_predict=int(limits.get("fast_predict") or 280),
        auto_predict=int(limits.get("auto_predict") or 520),
        expert_predict=int(limits.get("expert_predict") or 800),
        expert_steps=int(limits.get("expert_steps") or 3),
        auto_goals=max(1, min(8, int(limits.get("auto_goals") or 5))),
        history_messages=int(limits.get("history_messages") or 6),
        admin_pi=_pi(device.get("admin_pi"), "3"),
        admin_color=_color(device.get("admin_color"), "#ef6f6c"),
        worker_pi=_pi(device.get("worker_pi"), "5"),
        worker_color=_color(device.get("worker_color"), "#7c9cff"),
        database=_abs(Path(str(raw.get("database") or "data/crockbot.db"))),
    )


def pi_shape(version: str) -> str:
    return PI_SHAPES.get(_pi(version, "3"), "triangle")


def hardware_look(settings: Settings) -> dict:
    return {
        "crock": {"shape": pi_shape(settings.admin_pi), "color": settings.admin_color},
        "worker": {"shape": pi_shape(settings.worker_pi), "color": settings.worker_color},
    }


def _pi(value, fallback: str) -> str:
    text = str(value if value is not None else fallback).strip().lower()
    text = text.replace("raspberry", "").replace("pi", "").replace(" ", "")
    if text in {"3b", "3b+", "3+"}:
        text = "3"
    if text in PI_SHAPES:
        return text
    return fallback


def _worker_tag(worker: dict, role: str) -> str:
    default = str(worker.get("model") or "llama3.2:3b")
    for item in worker.get("models") or []:
        if isinstance(item, dict) and str(item.get("id") or "") == role and item.get("model"):
            return str(item["model"])
    return default


def _color(value, fallback: str) -> str:
    text = str(value or "").strip()
    if _COLOR.match(text):
        return text
    return fallback
