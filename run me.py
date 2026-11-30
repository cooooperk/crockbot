#!/usr/bin/env python3
"""Read this device, ask you to confirm, then download and set up crockbot.

On a machine that only has this file:

    curl -fsSL -o "run me.py" "https://raw.githubusercontent.com/cooooperk/crockbot/main/run%20me.py"
    python3 "run me.py"

On a machine that already has the repo, run the same file. It pulls, then sets up.
"""

from __future__ import annotations

import ctypes
import getpass
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

# Public repo this file clones when the rest of crockbot is not already here.
# A blank value means the question has no suggested address.
DEFAULT_REPO = "https://github.com/cooooperk/crockbot.git"

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE

PALETTE = [
    ("#ece7dc", "warm paper"),
    ("#7c9cff", "blue"),
    ("#f0a202", "amber"),
    ("#ef6f6c", "coral"),
    ("#7dce82", "green"),
    ("#d48bdb", "lilac"),
    ("#5ec8d8", "teal"),
    ("#f2f2f2", "white"),
]
PI_CHOICES = [
    ("0", "Pi Zero (6 sides)"),
    ("3", "Pi 3 or 3B (3 sides)"),
    ("4", "Pi 4 (4 sides)"),
    ("5", "Pi 5 (5 sides)"),
]
ROLES = [
    ("admin", "Admin — serves the page and runs the small planner"),
    ("worker", "Worker — runs the larger Ollama model"),
    ("pc", "This computer — both models on one machine, for trying the page"),
]
RAM_CHOICES = [
    ("4", "4 GB (llama3.2:1b)"),
    ("8", "8 GB (llama3.2:3b)"),
    ("16", "16 GB (llama3.2:3b, optional careful model)"),
]
WARNINGS: list[str] = []
_IPV4 = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


class Cmd:
    def __init__(self, code: int, output: str) -> None:
        self.returncode = code
        self.stdout = output
        self.stderr = output


def main() -> None:
    if "--probe" in sys.argv:
        found = probe()
        print_found(found)
        return
    _check_python()
    print("crockbot setup")
    print("This file reads the machine first, then asks you to confirm before it installs anything.")
    if _root():
        print("Run this as your normal user, not root. The service can still start on boot.")
    found = probe()
    print_found(found)
    answers = _ask(found)
    _print_summary(answers)
    if not yes("Set this up now?", True):
        print("Nothing was changed.")
        return
    _ensure_git()
    obtain_checkout(answers)
    if answers["role"] == "worker":
        _deploy_worker(answers)
    else:
        _deploy_app(answers)
    _maybe_updates(answers)
    _finish(answers)


def _ask(found: dict) -> dict:
    role_default = found["role_default"]
    hints = {
        "worker": "This looks like a Pi 5, so the suggested job is the worker.",
        "admin": "This looks like a smaller Pi, so the suggested job is the admin.",
        "pc": "This does not look like a Raspberry Pi, so the suggested job is one computer running both.",
    }
    role = choose(hints[role_default] + " What is this device?", ROLES, default=role_default)
    answers: dict = {"role": role, "github": "", "interval": "1", "this_ip": found.get("ip") or ""}
    answers["folder"] = _ask_folder()
    answers["github"] = _ask_repo()
    if role == "worker":
        _ask_worker(answers, found)
    else:
        _ask_admin(answers, found, on_pc=(role == "pc"))
    if answers["github"] or (Path(answers["folder"]) / ".git").exists() or (HERE / ".git").exists():
        answers["interval"] = ask("Hours between update pulls", "1")
    return answers


def _ask_admin(answers: dict, found: dict, on_pc: bool) -> None:
    pi_default = found["pi"] if found["pi"] in {"0", "3", "4"} and not on_pc else "3"
    answers["admin_pi"] = choose(
        "Which Pi runs Crock, the admin? The picture's sides follow this.",
        PI_CHOICES,
        default=pi_default,
    )
    answers["admin_color"] = _color("Color for that Pi", "#ef6f6c")
    answers["worker_pi"] = choose("Which Pi runs the worker?", PI_CHOICES, default="5")
    answers["worker_color"] = _color("Color for the worker Pi", "#7c9cff")
    if on_pc:
        default_url = "http://127.0.0.1:11434"
        print("\nOn this computer both bots talk to Ollama on this same machine.")
    else:
        ip = answers.get("this_ip") or "this Pi"
        default_url = "http://192.168.1.50:11434"
        print(f"\nThis admin is {ip}. The worker is a different machine. Enter that machine's Ollama address.")
    answers["admin_url"] = "http://127.0.0.1:11434"
    answers["worker_url"] = _ask_url("Address of the worker Ollama", default_url)
    if on_pc or _local_ollama(answers["worker_url"]):
        ram_default = found["ram_choice"] if found["ram_choice"] in {"4", "8", "16"} else "8"
        ram_note = "How much RAM does this computer have?"
    else:
        ram_default = "16" if found["pi"] == "5" else "8"
        ram_note = (
            "How much RAM does the worker have? "
            "This device's own memory is not used here, because the large model runs on the other Pi."
        )
    ram = choose(ram_note, RAM_CHOICES, default=ram_default)
    answers["worker_model"] = "llama3.2:1b" if ram == "4" else "llama3.2:3b"
    answers["ram"] = ram
    answers["careful"] = _ask_careful(found, ram, local=_local_ollama(answers["worker_url"]) or on_pc)
    answers["admin_model"] = ask("Small planner model on the admin", "qwen2.5:0.5b")
    answers["admin_fallback"] = ask("Fallback if that model is too big", "gemma3:270m")
    answers["passphrase"] = ask("Passphrase (blank leaves the page open on your LAN)", "")
    answers["port"] = _ask_port("8080")
    answers["timezone"] = _ask_zone(found)
    answers["service"] = not on_pc
    answers["open_page"] = not on_pc


def _ask_worker(answers: dict, found: dict) -> None:
    pi_default = found["pi"] if found["pi"] in {"0", "3", "4", "5"} else "5"
    answers["worker_pi"] = choose("Which Pi is this? The picture's sides follow this.", PI_CHOICES, default=pi_default)
    answers["worker_color"] = _color("Color for this Pi", "#7c9cff")
    ram_default = found["ram_choice"] if found["ram_choice"] in {"4", "8", "16"} else "8"
    label = "How much RAM does this Pi have?"
    if found.get("ram_gb"):
        label = f"Detected about {found['ram_gb']:.1f} GB. How much RAM should the model choice use?"
    ram = choose(label, RAM_CHOICES, default=ram_default)
    answers["worker_model"] = "llama3.2:1b" if ram == "4" else "llama3.2:3b"
    answers["ram"] = ram
    answers["careful"] = _ask_careful(found, ram, local=True)
    print("\nThe firewall, if you turn it on, allows port 11434 only from the admin Pi.")
    if answers.get("this_ip"):
        print(f"This worker's address is {answers['this_ip']}. Type the admin Pi's address, not this one.")
    answers["admin_ip"] = _ask_ip("Admin Pi address (blank to skip the firewall)", "")
    answers["timezone"] = ""


def _ask_careful(found: dict, ram: str, local: bool) -> bool:
    if ram != "16":
        print("\nThe careful model is for a 16 GB worker. This choice stays on the fast model only.")
        return False
    free = found.get("disk_free")
    room = ""
    if isinstance(free, float) and free < 12:
        room = f" This disk has about {free:.1f} GB free, and gemma4:e4b is about 7 GB."
    where = "on this machine" if local else "on the worker Pi (this machine will only write the name into config)"
    print(
        "\nA 16 GB board can keep llama3.2:3b for the short notes and load gemma4:e4b only for the final answer."
        + room
    )
    return yes(f"Use gemma4:e4b as the careful model {where}?", local and not room)


def _ask_zone(found: dict) -> str:
    detected = found.get("timezone") or ""
    print("\nRoutines run on the clock of this time zone. A blank answer uses the device clock as it is.")
    if detected:
        print(f"The system reported {detected}.")
    else:
        print("No IANA time zone was found. An example is America/Chicago. UTC is also accepted.")
    while True:
        zone = ask("Time zone", detected)
        if not zone or zone.upper() == "UTC":
            return zone
        if "/" in zone and " " not in zone:
            return zone
        print(f"{zone!r} does not look like a zone name such as America/Chicago.")
        print("Leave it blank to skip, or type UTC.")


def _ask_folder() -> Path:
    if (HERE / "app" / "main.py").is_file() or (HERE / ".git").is_dir():
        print("\nThe crockbot files are already in:")
        print("  " + str(HERE))
        if yes("Set up this folder?", True):
            return HERE
    default = str(Path.home() / "crockbot")
    print("\nThis file will download the rest of crockbot into a folder. Your current files are not deleted.")
    while True:
        raw = ask("Install folder", default)
        path = Path(raw).expanduser()
        path = path.resolve() if path.is_absolute() else (Path.cwd() / path).resolve()
        if path == Path(__file__).resolve():
            print("That is this setup file, not a folder. Example: " + default)
            continue
        return path


def _ask_repo() -> str:
    print("\nA Pi pulls updates from a GitHub repo. A public repo needs no password on the Pi.")
    if DEFAULT_REPO:
        print("Press enter to use " + DEFAULT_REPO)
    while True:
        url = ask("GitHub repo URL", DEFAULT_REPO).strip().rstrip("/")
        if not url:
            if (HERE / "app" / "main.py").is_file():
                print("No URL. Setup can still use the files already here. A pull timer will not be installed.")
                return ""
            print("This copy is only the setup file. It needs the repo URL to download crockbot.")
            print("On the GitHub page, choose Code and copy the HTTPS address.")
            continue
        if url.startswith("git@") or url.startswith("ssh://"):
            print("That is an SSH address. A Pi would need a key. Paste the HTTPS address instead.")
            print("Example: https://github.com/octocat/crockbot.git")
            continue
        if url.startswith("http://github.com/"):
            url = "https://" + url[len("http://") :]
            print("Using " + url)
        if not url.startswith("https://github.com/"):
            print("That should start with https://github.com/")
            print("Example: https://github.com/octocat/crockbot.git")
            continue
        parts = url.split("/")
        if len(parts) < 5 or not parts[3] or not parts[4]:
            print("That URL is missing the owner or the repository name.")
            continue
        return url


def _print_summary(answers: dict) -> None:
    print("\nThis device: " + answers["role"])
    print("Folder: " + str(answers["folder"]))
    if answers["role"] != "worker":
        print(f"Crock: Pi {answers['admin_pi']} {answers['admin_color']}")
        print(f"Worker: Pi {answers['worker_pi']} {answers['worker_color']} at {answers['worker_url']}")
        print(f"Models: {answers['admin_model']} plans, {answers['worker_model']} writes")
        if answers.get("careful"):
            print("Careful model: gemma4:e4b")
        print("Page port: " + str(answers["port"]))
        if answers.get("timezone"):
            print("Time zone: " + answers["timezone"])
    else:
        print(f"Worker Pi {answers['worker_pi']} {answers['worker_color']}, model {answers['worker_model']}")
        if answers.get("careful"):
            print("Careful model: gemma4:e4b")
        if answers.get("admin_ip"):
            print("Firewall allows 11434 from " + answers["admin_ip"])
    if answers.get("github"):
        print("Updates from: " + answers["github"])
    elif (Path(answers["folder"]) / ".git").exists():
        print("Updates: this folder is a git clone, so a pull can refresh it.")
    else:
        print("Updates: no GitHub URL, so a timer cannot pull.")


def obtain_checkout(answers: dict) -> None:
    global CHECKOUT
    dest = Path(answers["folder"])
    url = (answers.get("github") or "").strip()
    if (dest / "app" / "main.py").is_file() and not _is_checkout(dest):
        print("\nThis folder has the crockbot files, and it is not a git clone.")
        print("A copied folder has nothing for git pull to update. config.yaml would still be kept in a real clone.")
        if url and yes("Clone a fresh copy beside it and set that up instead?", True):
            dest = _fresh_folder(dest)
            answers["folder"] = dest
        else:
            CHECKOUT = dest
            warn(
                "Automatic updates were not installed. "
                "This folder has no .git directory, so a timer would have nothing to pull. "
                "Clone the GitHub repo when you want updates, then run this file again in that clone."
            )
            _require_app()
            return
    if _is_checkout(dest):
        CHECKOUT = dest
        if url:
            _ensure_remote(url)
        _pull(allow_skip=True)
        _require_app()
        return
    if dest.exists() and any(dest.iterdir()):
        names = ", ".join(item.name for item in list(dest.iterdir())[:8])
        fail(
            "The install folder is not empty",
            f"{dest} already has files ({names}). Cloning into it would mix crockbot with those files, so this stopped.",
            "Pick an empty folder, or a folder that is already a crockbot clone, and run this file again. Nothing there was deleted.",
        )
    if not url:
        fail(
            "There is nothing to install yet",
            "This file is the setup program. The page, the bots, and the service files are in the GitHub repo, and no URL was given.",
            "Run this file again and paste the HTTPS address from the GitHub page when it asks.",
        )
    parent = dest.parent
    if not parent.is_dir():
        fail(
            "The folder above the install path does not exist",
            f"Wanted to create {dest}, and {parent} is missing.",
            "Create that parent folder, or choose a path under your home directory, then run this file again.",
        )
    result = run(
        ["git", "clone", url, str(dest)],
        what="Download crockbot from GitHub",
        cwd=parent,
        env=_git_env(),
        explain=True,
    )
    if result.returncode != 0:
        _raise_clone(url, dest, result)
    CHECKOUT = dest
    _require_app()


def _fresh_folder(dest: Path) -> Path:
    candidate = dest.parent / (dest.name + "-clone")
    print("The new folder will be " + str(candidate))
    if candidate.exists() and any(candidate.iterdir()) and not _is_checkout(candidate):
        fail(
            "The side folder already exists and is not a crockbot clone",
            str(candidate) + " is in the way.",
            "Move that folder aside and run this file again. The original copy was left as it is.",
        )
    return candidate


def _pull(allow_skip: bool) -> None:
    if not (CHECKOUT / ".git").exists():
        return
    result = run(
        ["git", "pull", "--ff-only"],
        what="Download newer crockbot files from GitHub",
        cwd=CHECKOUT,
        env=_git_env(),
        explain=False,
    )
    if result.returncode == 0:
        return
    text = result.stdout or ""
    print(_explain("Downloading newer files", ["git", "pull", "--ff-only"], result))
    if "no tracking information" in text.lower() or "there is no tracking information" in text.lower():
        branch = _branch()
        retry = run(
            ["git", "pull", "--ff-only", "origin", branch],
            what=f"Download the {branch} branch from GitHub",
            cwd=CHECKOUT,
            env=_git_env(),
            explain=False,
        )
        if retry.returncode == 0:
            return
        result = retry
        text = retry.stdout or ""
        print(_explain(f"Downloading the {branch} branch", ["git", "pull", "--ff-only", "origin", branch], retry))
    if "would be overwritten" in text or "Please commit your changes or stash" in text:
        print("The pull stopped so it would not cover files you edited in this folder.")
        print("config.yaml is ignored by git, so the answers already saved there are safe. Other edited files are not.")
    elif "Not possible to fast-forward" in text or "diverging" in text.lower():
        print("GitHub and this folder both have edits the other does not, so a straight pull cannot combine them.")
        print("On this device, run git status in the install folder and decide which side to keep.")
    elif any(word in text.lower() for word in ("could not resolve", "failed to connect", "connection refused", "timed out", "unable to access")):
        print("The Pi or PC could not reach GitHub. Check the network, then run this file again if you need the newer files.")
    if allow_skip and yes("Continue setup with the files already on this device?", True):
        warn("Setup continued without a successful pull. The files already in the folder were used.")
        return
    raise SystemExit(result.returncode or 1)


def _raise_clone(url: str, dest: Path, result: Cmd) -> None:
    text = (result.stdout or "").lower()
    if "could not resolve" in text or "failed to connect" in text or "unable to access" in text:
        meaning = "The device could not reach GitHub. A clone needs the internet for this one download."
        nxt = "Check the cable or Wi-Fi, run ping github.com, then run this file again. The half-finished folder, if one was created, can be deleted."
    elif "repository not found" in text or "authentication failed" in text or "permission denied" in text:
        meaning = (
            f"GitHub refused {url}. A public repo does not ask for a password. "
            "This message usually means the address is wrong, or the repo is private and this device is not logged in."
        )
        nxt = "Open the URL in a browser. If it asks you to sign in, the repo is private. Make it public, or pick the public HTTPS address, then run this file again."
    elif "already exists" in text:
        meaning = f"{dest} was created while the clone was starting, or it was not empty."
        nxt = "Remove that folder if it is a failed download, or choose a different install folder."
    else:
        meaning = "git clone did not finish, so the rest of the setup has no files to install."
        nxt = "Read the git text above, fix that, and run this file again."
    fail("Could not download crockbot", meaning, nxt)


def _require_app() -> None:
    app = CHECKOUT / "app" / "main.py"
    req = CHECKOUT / "requirements.txt"
    if app.is_file() and req.is_file():
        return
    missing = []
    if not app.is_file():
        missing.append(str(app))
    if not req.is_file():
        missing.append(str(req))
    fail(
        "The folder is missing crockbot files",
        "Expected the app and requirements.txt. Missing: " + "; ".join(missing),
        "The GitHub URL may point at a different project. Delete this install folder if the clone just created it, check the URL, and run this file again.",
    )


def _deploy_app(answers: dict) -> None:
    path = CHECKOUT / "config.yaml"
    if path.exists() and not yes("Replace the existing config.yaml?", False):
        print("Left config.yaml as it is. The other install steps still run.")
    else:
        try:
            _write_config(path, answers)
        except OSError as exc:
            fail(
                "Could not write config.yaml",
                f"Tried to write {path} and the system said: {exc}",
                "Check that this user owns the install folder. On a Pi, a folder copied as root is owned by root. "
                "Run: sudo chown -R \"$USER\" " + str(CHECKOUT),
            )
        print("Wrote " + str(path))
    _setup_venv()
    if answers.get("timezone"):
        _save_timezone(answers["timezone"])
    if _linux() and answers.get("service") and yes("Install the crockbot service so the page starts on boot?", True):
        _install_service(answers)
        if answers.get("open_page") and yes(
            "Allow other devices on the LAN to open port %s?" % answers["port"],
            True,
        ):
            _allow_port(str(answers["port"]))
    if yes("Configure Ollama and pull the models now?", True):
        _ollama_dropin(listen_lan=False)
        _pull_model(answers["admin_model"])
        if answers["admin_fallback"] and answers["admin_fallback"] != answers["admin_model"]:
            _pull_model(answers["admin_fallback"])
        if _local_ollama(answers["worker_url"]):
            _pull_model(answers["worker_model"])
            if answers.get("careful"):
                if _pull_model("gemma4:e4b"):
                    print("gemma4:e4b is in config as the careful model.")
                else:
                    _drop_careful(path)
        elif answers.get("careful"):
            print("Config names gemma4:e4b as the careful model. On the worker Pi, run: ollama pull gemma4:e4b")
    elif answers.get("careful") and not _local_ollama(answers["worker_url"]):
        print("Config names gemma4:e4b as the careful model. On the worker Pi, run: ollama pull gemma4:e4b")
    busy = _port_busy(str(answers.get("port") or "8080"))
    if busy:
        warn(
            f"Port {answers.get('port')} is already in use ({busy}). "
            "The page cannot bind to it until the other program stops or you pick another port in config.yaml and restart."
        )
    if answers["role"] == "pc" and yes("Start the page now?", False):
        _start_page(str(answers["port"]))


def _deploy_worker(answers: dict) -> None:
    if not yes("Configure Ollama on this Pi and pull the worker model?", True):
        warn("Ollama was left unchanged. The repo is still on disk, and a later run of this file can pull the model.")
        return
    _ollama_dropin(listen_lan=True)
    _pull_model(answers["worker_model"])
    if answers.get("careful"):
        if not _pull_model("gemma4:e4b"):
            warn(
                "gemma4:e4b did not download. On the admin Pi, leave the careful model out of config.yaml until "
                "`ollama pull gemma4:e4b` finishes on this worker. The fast model still answers."
            )
    admin_ip = answers.get("admin_ip") or ""
    if admin_ip and yes("Allow port 11434 only from %s?" % admin_ip, True):
        _worker_firewall(admin_ip)
    elif not admin_ip:
        print("Firewall was skipped. When you know the admin Pi's address, allow only that address:")
        print("  sudo ufw allow OpenSSH")
        print("  sudo ufw allow from ADMIN_IP to any port 11434 proto tcp")
        print("  sudo ufw enable")


def _maybe_updates(answers: dict) -> None:
    url = (answers.get("github") or "").strip()
    if not (CHECKOUT / ".git").exists():
        print("\nA pull timer was not installed, because this folder is not a git clone.")
        if url:
            print("Clone it, then run this file inside the clone:")
            print(f"  git clone {url} crockbot")
            print('  cd crockbot && python3 "run me.py"')
        return
    if url:
        _ensure_remote(url)
    if not _linux():
        print("Hourly pulls are installed on the Pis. On this PC, run git pull in the install folder when you want an update.")
        return
    hours = _hours(answers.get("interval"))
    if not yes(f"Pull from GitHub every {hours} hour(s) and restart the page when it is running?", True):
        print("No timer was installed. You can run deploy/update.sh by hand.")
        return
    if _install_timer(hours) and yes("Let those updates restart crockbot without asking for a password?", True):
        _sudoers()


def _finish(answers: dict) -> None:
    print("\nDone.")
    role = answers["role"]
    ip = answers.get("this_ip") or ""
    if role == "worker":
        shown = ip or "this Pi"
        print(f"Ollama on {shown} should answer on port 11434.")
        print("On the admin Pi, run this same file. When it asks for the worker address, enter:")
        print(f"  http://{shown}:11434")
        print(f"When it asks which Pi the worker is, choose Pi {answers.get('worker_pi', '5')} and color {answers.get('worker_color', '')}.")
    elif role == "pc":
        print("Open http://127.0.0.1:%s" % answers.get("port", "8080"))
    else:
        host = ip or "<this-pi>"
        print(f"Open http://{host}:{answers.get('port', '8080')} from a phone or laptop on the same network.")
        print("On the worker Pi, run this same file. It should notice a Pi 5. Tell it this admin address:")
        print("  " + (ip or "the address printed above"))
    if WARNINGS:
        print("\nThese steps need another look:")
        for index, item in enumerate(WARNINGS, 1):
            print(f"  {index}. {item}")


def _write_config(path: Path, answers: dict) -> None:
    port = _port_number(answers.get("port") or "8080")
    hours = _hours(answers.get("interval"))
    model = answers.get("worker_model") or "llama3.2:3b"
    lines = [
        "# Written by run me.py. Git pulls do not replace this file.",
        "host: 0.0.0.0",
        f"port: {port}",
        f"passphrase: {_q(answers.get('passphrase') or '')}",
        "",
        "admin:",
        f"  url: {_q(answers.get('admin_url') or 'http://127.0.0.1:11434')}",
        f"  model: {_q(answers.get('admin_model') or 'qwen2.5:0.5b')}",
        f"  fallback_model: {_q(answers.get('admin_fallback') or 'gemma3:270m')}",
        "  num_ctx: 512",
        "",
        "worker:",
        f"  url: {_q(answers.get('worker_url') or 'http://127.0.0.1:11434')}",
        f"  model: {_q(model)}",
        "  num_ctx: 2048",
        "  models:",
        "    - id: fast",
        f"      model: {_q(model)}",
    ]
    if answers.get("careful"):
        lines.extend(["    - id: careful", "      model: gemma4:e4b"])
    lines.extend(
        [
            "",
            "device:",
            f"  admin_pi: {_q(answers.get('admin_pi') or '3')}",
            f"  admin_color: {_q(answers.get('admin_color') or '#ef6f6c')}",
            f"  worker_pi: {_q(answers.get('worker_pi') or '5')}",
            f"  worker_color: {_q(answers.get('worker_color') or '#7c9cff')}",
            "",
            "limits:",
            "  fast_predict: 280",
            "  auto_predict: 520",
            "  expert_predict: 800",
            "  expert_steps: 3",
            "  auto_goals: 5",
            "  history_messages: 6",
            "",
            "database: data/crockbot.db",
            "",
            "updates:",
            f"  url: {_q(answers.get('github') or '')}",
            f"  interval_hours: {hours}",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def _drop_careful(path: Path) -> None:
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    cleaned = text.replace("    - id: careful\n      model: gemma4:e4b\n", "")
    if cleaned != text:
        path.write_text(cleaned, encoding="utf-8")
        warn(
            "gemma4:e4b did not download, so it was left out of config.yaml. "
            "A missing careful model would warn on every message. "
            "After `ollama pull gemma4:e4b` succeeds, add a models entry with id careful."
        )


def _setup_venv() -> None:
    py = _venv_python()
    if not py.exists():
        result = run(
            [sys.executable, "-m", "venv", str(CHECKOUT / ".venv")],
            what="Create a Python environment inside the install folder",
            cwd=CHECKOUT,
            explain=True,
        )
        if result.returncode != 0:
            text = result.stdout or ""
            if _linux() and ("ensurepip" in text or "venv" in text.lower()):
                print("Python on this system was installed without the venv module.")
                print("On Raspberry Pi OS that package is python3-venv. Without it, pip cannot install crockbot's libraries.")
                if yes("Install python3-venv and python3-pip now?", True):
                    _apt(["install", "-y", "python3-venv", "python3-pip"])
                    result = run(
                        [sys.executable, "-m", "venv", str(CHECKOUT / ".venv")],
                        what="Create the Python environment again",
                        cwd=CHECKOUT,
                        explain=True,
                    )
            if result.returncode != 0:
                fail(
                    "Could not create the Python environment",
                    "crockbot installs its libraries into .venv so it does not change the system Python. That step failed.",
                    "On a Pi, run: sudo apt install -y python3-venv python3-pip\n"
                    "Then run this file again. On Windows, reinstall Python and tick the option that includes pip.",
                )
    if not py.exists():
        fail(
            "The environment has no Python",
            f"Looked for {py} after creating .venv, and it is not there.",
            "Delete the .venv folder inside the install directory and run this file again. If it fails the same way, the Python install is incomplete.",
        )
    result = run(
        [str(py), "-m", "pip", "install", "-r", "requirements.txt"],
        what="Install crockbot's Python libraries",
        cwd=CHECKOUT,
        explain=True,
    )
    if result.returncode != 0:
        fail(
            "Could not install the Python libraries",
            "pip could not install everything in requirements.txt. The page will not start without those libraries.",
            "Check the last lines above. A name-lookup error means the network or DNS failed. "
            "A 'No space left' error means the disk is full. A missing requirements.txt means the clone is the wrong repo. "
            "Fix that and run this file again. The half-built .venv can stay.",
        )


def _save_timezone(zone: str) -> None:
    py = _venv_python()
    code = (
        "from app.store import Store\n"
        "from pathlib import Path\n"
        "store = Store(Path('data/crockbot.db'))\n"
        "store.init()\n"
        f"store.set_profile(timezone_name={zone!r})\n"
    )
    result = run(
        [str(py), "-c", code],
        what="Save the time zone used by routines",
        cwd=CHECKOUT,
        explain=True,
    )
    if result.returncode != 0:
        warn(
            f"The time zone {zone} was not saved. The page still runs, and routines use the device clock until you tell Crock: "
            f"my timezone is {zone}"
        )


def _install_service(answers: dict) -> None:
    user = _user()
    if user == "root":
        warn(
            "The service was not installed. This shell is root, and the page should run as your normal user "
            "so the chat database is not owned by root. Run this file again without sudo."
        )
        return
    py = _venv_python()
    port = answers.get("port") or "8080"
    unit = "\n".join(
        [
            "[Unit]",
            "Description=Crockbot LAN chat",
            "After=network-online.target ollama.service",
            "Wants=network-online.target",
            "",
            "[Service]",
            "Type=simple",
            f"User={user}",
            f"WorkingDirectory={CHECKOUT}",
            f"Environment=CROCKBOT_CONFIG={CHECKOUT / 'config.yaml'}",
            f"ExecStart={py} -m uvicorn app.main:app --host 0.0.0.0 --port {port}",
            "Restart=on-failure",
            "RestartSec=3",
            "",
            "[Install]",
            "WantedBy=multi-user.target",
            "",
        ]
    )
    if _install_unit("crockbot.service", unit):
        result = run(
            ["sudo", "systemctl", "enable", "--now", "crockbot"],
            what="Start the crockbot page and start it again on boot",
            explain=True,
        )
        if result.returncode != 0:
            warn(
                "The service file was copied, and systemctl could not start it. "
                "Run: journalctl -u crockbot -n 40 --no-pager\n"
                "That log shows whether config.yaml, the port, or the virtualenv Python is the problem."
            )


def _install_timer(hours: int) -> bool:
    script = CHECKOUT / "deploy" / "update.sh"
    if not script.is_file():
        warn(
            f"No update timer was installed. {script} is missing, so systemd would have nothing to run. "
            "A complete clone includes deploy/update.sh."
        )
        return False
    if _linux():
        run(["chmod", "+x", str(script)], what="Mark the update script as runnable", explain=False)
    service = "\n".join(
        [
            "[Unit]",
            "Description=Pull crockbot from GitHub",
            "After=network-online.target",
            "",
            "[Service]",
            "Type=oneshot",
            f"User={_user()}",
            f"WorkingDirectory={CHECKOUT}",
            f"ExecStart=/bin/sh {script}",
            "",
        ]
    )
    timer = "\n".join(
        [
            "[Unit]",
            "Description=Hourly crockbot update",
            "",
            "[Timer]",
            "OnBootSec=2min",
            f"OnUnitActiveSec={hours}h",
            "Persistent=true",
            "Unit=crockbot-update.service",
            "",
            "[Install]",
            "WantedBy=timers.target",
            "",
        ]
    )
    if not (_install_unit("crockbot-update.service", service) and _install_unit("crockbot-update.timer", timer)):
        return False
    result = run(
        ["sudo", "systemctl", "enable", "--now", "crockbot-update.timer"],
        what="Turn on the GitHub pull timer",
        explain=True,
    )
    if result.returncode != 0:
        warn("The timer files were copied, and systemctl did not enable them. Run: systemctl status crockbot-update.timer")
        return False
    print(f"Update timer is on. It pulls every {hours} hour(s). config.yaml is left alone.")
    return True


def _sudoers() -> None:
    user = _user()
    line = (
        f"{user} ALL=(root) NOPASSWD: /bin/systemctl restart crockbot, "
        "/bin/systemctl is-active crockbot\n"
    )
    temp = CHECKOUT / "data" / "crockbot.sudoers"
    try:
        temp.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(line, encoding="utf-8")
    except OSError as exc:
        warn(f"Could not write a temporary sudoers file ({exc}). Updates can still pull. Restart the page yourself after a pull.")
        return
    check = run(["sudo", "visudo", "-cf", str(temp)], what="Check the sudoers rule before installing it", explain=True)
    if check.returncode != 0:
        warn(
            "The passwordless restart rule was not installed. visudo rejected it, which means the rule would have been unsafe to write. "
            "Updates can still pull. Restart the page yourself with: sudo systemctl restart crockbot"
        )
        temp.unlink(missing_ok=True)
        return
    copied = run(["sudo", "cp", str(temp), "/etc/sudoers.d/crockbot"], what="Install the sudoers rule", explain=True)
    temp.unlink(missing_ok=True)
    if copied.returncode != 0:
        warn("Could not copy the sudoers rule into /etc/sudoers.d. The pull timer still runs. Restart crockbot yourself after an update.")


def _ollama_dropin(listen_lan: bool) -> None:
    if shutil.which("ollama") is None and _linux():
        if not yes("Ollama is not installed. Install it now?", True):
            warn("Ollama is not installed, so no model was pulled. Install it from https://ollama.com/download and run this file again.")
            return
        if shutil.which("curl") is None:
            print("The Ollama installer is downloaded with curl, and curl is not installed.")
            _apt(["install", "-y", "curl"])
        result = run(
            ["sh", "-c", "curl -fsSL https://ollama.com/install.sh | sh"],
            what="Download and install Ollama",
            explain=True,
        )
        if result.returncode != 0 or shutil.which("ollama") is None:
            warn(
                "Ollama did not install. The installer needs network access to ollama.com and permission to write system files. "
                "Run the same curl command in a terminal to see it yourself, then run this file again."
            )
            return
    elif shutil.which("ollama") is None:
        warn(
            "Ollama is not on PATH, so no model was pulled. "
            "Install it from https://ollama.com/download, open a new terminal so PATH refreshes, and run this file again."
        )
        return
    lines = ["[Service]"]
    if listen_lan:
        lines.append('Environment="OLLAMA_HOST=0.0.0.0:11434"')
    lines.extend(
        [
            'Environment="OLLAMA_MAX_LOADED_MODELS=1"',
            'Environment="OLLAMA_NUM_PARALLEL=1"',
            'Environment="OLLAMA_KEEP_ALIVE=30m"',
        ]
    )
    if not _linux():
        print("On Windows, Ollama keeps its own settings. Leave one model loaded. The page config is still written.")
        return
    run(["sudo", "mkdir", "-p", "/etc/systemd/system/ollama.service.d"], what="Prepare the Ollama settings folder", explain=True)
    proc = run(
        ["sudo", "tee", "/etc/systemd/system/ollama.service.d/override.conf"],
        what="Write the Ollama settings (one model at a time)",
        input_text="\n".join(lines) + "\n",
        explain=True,
    )
    if proc.returncode != 0:
        warn(
            "Could not write the Ollama override. Put these lines in /etc/systemd/system/ollama.service.d/override.conf yourself:\n"
            + "\n".join(lines)
        )
        return
    run(["sudo", "systemctl", "daemon-reload"], what="Reload systemd so it sees the Ollama settings", explain=True)
    restarted = run(["sudo", "systemctl", "restart", "ollama"], what="Restart Ollama", explain=True)
    if restarted.returncode != 0:
        warn(
            "Ollama did not restart. If the ollama service was never installed, start the Ollama app by hand. "
            "On a Pi, `systemctl status ollama` shows whether the service exists."
        )


def _pull_model(model: str) -> bool:
    if shutil.which("ollama") is None:
        warn(f"Did not download {model}, because the ollama command is not installed.")
        return False
    name = model.strip()
    if not name or any(ch.isspace() for ch in name):
        warn(f"Did not download {model!r}. A model tag cannot contain spaces. Example: llama3.2:3b")
        return False
    free = shutil.disk_usage(CHECKOUT).free / (1024**3)
    if free < 3:
        warn(
            f"Only {free:.1f} GB is free on this disk. Downloading {name} will probably stop halfway when the disk fills. "
            "Delete other files or use a larger card, then run: ollama pull " + name
        )
        return False
    print("Pulling " + name)
    result = run(["ollama", "pull", name], what=f"Download the {name} model", explain=True)
    if result.returncode != 0:
        text = result.stdout or ""
        extra = ""
        if "not found" in text.lower() or "file does not exist" in text.lower():
            extra = f" The tag {name} is not a model Ollama knows. Check the spelling at https://ollama.com/library."
        elif "no space" in text.lower():
            extra = " The disk filled up during the download."
        warn(f"ollama pull {name} failed.{extra} The rest of the setup still finished. Run `ollama pull {name}` when the cause above is fixed.")
        return False
    return True


def _allow_port(port: str) -> None:
    _apt(["install", "-y", "ufw"])
    run(["sudo", "ufw", "allow", "OpenSSH"], what="Keep SSH allowed before the firewall turns on", explain=True)
    opened = run(["sudo", "ufw", "allow", f"{port}/tcp"], what=f"Allow the crockbot page on port {port}", explain=True)
    enabled = run(["sudo", "ufw", "--force", "enable"], what="Turn on the firewall", explain=True)
    if opened.returncode != 0 or enabled.returncode != 0:
        warn(
            f"The firewall may not allow port {port}. From another computer the page would then refuse the connection. "
            f"Run these yourself: sudo ufw allow OpenSSH && sudo ufw allow {port}/tcp && sudo ufw enable"
        )


def _worker_firewall(admin_ip: str) -> None:
    _apt(["install", "-y", "ufw"])
    run(["sudo", "ufw", "allow", "OpenSSH"], what="Keep SSH allowed before the firewall turns on", explain=True)
    allowed = run(
        ["sudo", "ufw", "allow", "from", admin_ip, "to", "any", "port", "11434", "proto", "tcp"],
        what=f"Allow Ollama only from the admin at {admin_ip}",
        explain=True,
    )
    enabled = run(["sudo", "ufw", "--force", "enable"], what="Turn on the firewall", explain=True)
    if allowed.returncode != 0 or enabled.returncode != 0:
        warn(
            "The worker firewall was not fully applied. Other devices might still reach port 11434, or the admin might be blocked. "
            f"Run: sudo ufw allow OpenSSH && sudo ufw allow from {admin_ip} to any port 11434 proto tcp && sudo ufw enable"
        )


def _apt(args: list[str]) -> Cmd:
    if not _linux():
        warn("apt only exists on Debian and Raspberry Pi OS. This step was skipped on " + platform.system() + ".")
        return Cmd(1, "")
    run(["sudo", "apt-get", "update"], what="Refresh the package list", explain=True)
    result = run(
        ["sudo", "apt-get", *args],
        what="Install " + " ".join(args[2:]) if len(args) > 2 else "Install packages",
        explain=True,
        env=_apt_env(),
    )
    if result.returncode != 0:
        warn(
            "apt failed. On a Pi that usually means there is no network, the clock is wrong (HTTPS certificates then fail), "
            "or this user cannot use sudo. Run `sudo apt-get update` in a terminal and read the last lines."
        )
    return result


def _ensure_remote(url: str) -> None:
    current = run(
        ["git", "remote", "get-url", "origin"],
        cwd=CHECKOUT,
        env=_git_env(),
        explain=False,
        quiet=True,
    )
    if current.returncode != 0:
        added = run(
            ["git", "remote", "add", "origin", url],
            what="Remember the GitHub address as origin",
            cwd=CHECKOUT,
            env=_git_env(),
            explain=True,
        )
        if added.returncode != 0:
            warn("Could not save the GitHub address. Later pulls will not know where to download from until origin is set.")
        return
    existing = current.stdout.strip().splitlines()[-1].strip() if current.stdout.strip() else ""
    if existing and existing != url and yes(f"This folder currently pulls from {existing}. Switch it to {url}?", True):
        run(
            ["git", "remote", "set-url", "origin", url],
            what="Point origin at the GitHub address you entered",
            cwd=CHECKOUT,
            env=_git_env(),
            check=False,
            explain=True,
        )


def _install_unit(name: str, text: str) -> bool:
    temp = CHECKOUT / "data" / name
    try:
        temp.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(text, encoding="utf-8")
    except OSError as exc:
        warn(f"Could not write {name} ({exc}). The service was not installed.")
        return False
    copied = run(
        ["sudo", "cp", str(temp), f"/etc/systemd/system/{name}"],
        what=f"Install {name}",
        explain=True,
    )
    temp.unlink(missing_ok=True)
    if copied.returncode != 0:
        warn(
            f"Could not copy {name} into /etc/systemd/system. sudo failed, so the page will not start on boot. "
            "Run this file again as a user who can sudo, or copy that file yourself."
        )
        return False
    run(["sudo", "systemctl", "daemon-reload"], what="Reload systemd", explain=True)
    return True


def _start_page(port: str) -> None:
    py = _venv_python()
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    try:
        subprocess.Popen(
            [str(py), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", port],
            cwd=CHECKOUT,
            **kwargs,
        )
    except OSError as exc:
        warn(f"Could not start the page ({exc}). From the install folder, run the uvicorn command printed in the README.")
        return
    print("Started. Open http://127.0.0.1:" + port)


def _ensure_git() -> None:
    if shutil.which("git"):
        return
    print("\nGit is the program that downloads crockbot and later pulls updates. It is not installed.")
    if _linux() and yes("Install git with apt now?", True):
        _apt(["install", "-y", "git"])
        if shutil.which("git"):
            return
        fail(
            "git is still not installed",
            "apt finished and the git command is still missing from PATH.",
            "Run `sudo apt install -y git` in a terminal, read any error, then run this file again.",
        )
    if _linux():
        fail(
            "git is not installed",
            "Without git, this file cannot clone the repo or pull updates.",
            "Install it with: sudo apt update && sudo apt install -y git",
        )
    fail(
        "git is not installed",
        "Without git, this file cannot clone the repo or pull updates. Windows does not include git.",
        "Install Git from https://git-scm.com/download/win, open a new terminal so PATH refreshes, and run this file again.",
    )


def probe() -> dict:
    notes: list[str] = []
    hostname = _hostname(notes)
    model, pi = _hardware(notes)
    ram_gb, ram_choice = _memory(notes)
    disk_free, disk_total = _disk(notes)
    ips, ip = _addresses(notes)
    zone = _timezone(notes)
    git_path = shutil.which("git") or ""
    ollama_path = shutil.which("ollama") or ""
    models = _ollama_models(ollama_path, notes)
    info = {
        "hostname": hostname,
        "system": platform.system(),
        "release": platform.release(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "model": model,
        "pi": pi,
        "ram_gb": ram_gb,
        "ram_choice": ram_choice,
        "disk_free": disk_free,
        "disk_total": disk_total,
        "ips": ips,
        "ip": ip,
        "timezone": zone,
        "git": git_path,
        "ollama": ollama_path,
        "models": models,
        "notes": notes,
        "in_tree": (HERE / "app" / "main.py").is_file(),
    }
    info["role_default"] = _role_default(info)
    return info


def print_found(found: dict) -> None:
    print("\nFound on this device")
    print(f"  Name: {found['hostname'] or 'unknown'}")
    print(f"  System: {found['system']} {found['release']} {found['arch']}")
    print(f"  Python: {found['python']} ({sys.executable})")
    print(f"  Board: {found['model'] or 'not a Raspberry Pi, or the model could not be read'}")
    if found["pi"]:
        print(f"  Pi version used as the suggestion: {found['pi']}")
    if found["ram_gb"] is None:
        print("  RAM: could not be read")
    else:
        choice = found["ram_choice"] or "not one of 4 / 8 / 16"
        print(f"  RAM: {found['ram_gb']:.1f} GB (suggestion {choice})")
    if found["disk_free"] is None:
        print("  Disk: could not be read")
    else:
        print(f"  Disk free: {found['disk_free']:.1f} GB of {found['disk_total']:.1f} GB")
    if found["ips"]:
        print("  Addresses: " + ", ".join(found["ips"]))
    else:
        print("  Addresses: none found")
    if found["timezone"]:
        print("  Time zone: " + found["timezone"])
    else:
        print("  Time zone: not an IANA name, so you will be asked if this machine runs the page")
    print("  Git: " + (found["git"] or "not installed"))
    if found["ollama"]:
        listed = ", ".join(found["models"]) if found["models"] else "none listed"
        print(f"  Ollama: {found['ollama']} (models: {listed})")
    else:
        print("  Ollama: not installed")
    if found["in_tree"]:
        print("  Files: crockbot is already in this folder")
    else:
        print("  Files: this is the setup file alone. The rest will be downloaded if you confirm.")
    if found["notes"]:
        print("\nChecks that did not fully succeed")
        for note in found["notes"]:
            print("  - " + note)
        print("Those items are left blank in the questions so you can type them. The rest of the setup can still continue.")


def _hostname(notes: list[str]) -> str:
    try:
        name = socket.gethostname()
    except OSError as exc:
        notes.append(f"The system would not report its name ({exc}). Questions will say 'this device' instead.")
        name = ""
    try:
        result = subprocess.run(["hostname"], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired) as exc:
        notes.append(f"The hostname command did not run ({exc}). The name above, if any, came from Python.")
        return name
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        notes.append(
            "The hostname command failed"
            + (f": {detail}" if detail else ".")
            + " The name shown is Python's view of this machine, which can differ on some Windows setups."
        )
        return name
    reported = result.stdout.strip()
    return reported or name


def _hardware(notes: list[str]) -> tuple[str, str]:
    model = ""
    tree = Path("/proc/device-tree/model")
    if tree.exists():
        try:
            model = tree.read_bytes().decode("utf-8", "replace").strip("\x00\n ")
        except OSError as exc:
            notes.append(
                f"Could not read {tree} ({exc}). That file is how a Pi reports its model. "
                "The Pi version question will not have a suggestion."
            )
    if not model and Path("/proc/cpuinfo").is_file():
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines():
                if line.lower().startswith("model"):
                    model = line.split(":", 1)[-1].strip()
                    break
        except OSError as exc:
            notes.append(f"Could not read /proc/cpuinfo ({exc}). The board model will be left for you to choose.")
    if not model and os.name == "nt":
        model = _windows_model(notes)
    elif not model and not tree.exists() and os.name != "nt":
        notes.append(
            "No Raspberry Pi model file was found at /proc/device-tree/model. "
            "This is normal on a PC. The suggested job is one computer running both bots."
        )
    return model, _pi_from_model(model)


def _windows_model(notes: list[str]) -> str:
    command = ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_ComputerSystem).Model"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=25)
    except FileNotFoundError:
        notes.append(
            "PowerShell is not available, so the PC model was not read. "
            "That only changes the text shown before the questions. The suggested job is still this computer."
        )
        return ""
    except subprocess.TimeoutExpired:
        notes.append("Reading the PC model with PowerShell took more than 25 seconds and was stopped. The questions still work.")
        return ""
    except OSError as exc:
        notes.append(f"Could not start PowerShell to read the PC model ({exc}).")
        return ""
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()
        tail = detail[-1] if detail else "no error text"
        notes.append(f"Windows did not report the computer model ({tail}). The questions still work.")
        return ""
    return result.stdout.strip()


def _memory(notes: list[str]) -> tuple[float | None, str]:
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    kb = int(parts[1])
                    gb = kb / (1024 * 1024)
                    return gb, _ram_choice(gb)
        except (OSError, ValueError, IndexError) as exc:
            notes.append(
                f"Could not read RAM from /proc/meminfo ({exc}). "
                "The RAM question will not have a detected default. Pick 4, 8, or 16 from the sticker on the board."
            )
            return None, ""
    if os.name == "nt":
        gb = _windows_ram(notes)
        if gb is None:
            return None, ""
        return gb, _ram_choice(gb)
    notes.append("RAM was not read, because this system has neither /proc/meminfo nor the Windows memory call.")
    return None, ""


def _windows_ram(notes: list[str]) -> float | None:
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
        kernel.GlobalMemoryStatusEx.restype = ctypes.c_int
        ok = kernel.GlobalMemoryStatusEx(ctypes.byref(stat))
    except (AttributeError, OSError) as exc:
        notes.append(f"Windows would not report installed RAM ({exc}). Pick the RAM size at the question.")
        return None
    if not ok:
        notes.append("Windows GlobalMemoryStatusEx failed, so RAM is unknown. Pick 4, 8, or 16 when asked.")
        return None
    return stat.ullTotalPhys / (1024**3)


def _disk(notes: list[str]) -> tuple[float | None, float | None]:
    target = Path.home() if Path.home().exists() else HERE
    try:
        usage = shutil.disk_usage(target)
    except OSError as exc:
        notes.append(
            f"Could not measure free space on {target} ({exc}). "
            "A model download can fail halfway if the card is full. Check with df -h on a Pi, or File Explorer on Windows."
        )
        return None, None
    free = usage.free / (1024**3)
    total = usage.total / (1024**3)
    if free < 8:
        notes.append(
            f"Only {free:.1f} GB is free under {target}. "
            "llama3.2:3b needs about 2 GB and gemma4:e4b about 7 GB. Free space before you pull a large model."
        )
    return free, total


def _addresses(notes: list[str]) -> tuple[list[str], str]:
    found: list[str] = []
    if os.name == "nt":
        found.extend(_from_ipconfig(notes))
    else:
        found.extend(_from_hostname_i(notes))
        if not found:
            found.extend(_from_ip_addr(notes))
    if not found:
        guessed = _route_guess(notes)
        if guessed:
            found.append(guessed)
    unique = []
    for ip in found:
        if ip not in unique and _good_ip(ip):
            unique.append(ip)
    if not unique:
        notes.append(
            "No LAN address was found. The closing instructions will say 'this Pi' instead of a number. "
            "You can see the address later with hostname -I on a Pi, or ipconfig on Windows."
        )
        return [], ""
    private = [ip for ip in unique if _private_ip(ip)]
    chosen = private[0] if private else unique[0]
    return unique, chosen


def _from_ipconfig(notes: list[str]) -> list[str]:
    try:
        result = subprocess.run(["ipconfig"], capture_output=True, text=True, timeout=15)
    except FileNotFoundError:
        notes.append("ipconfig is missing, which is unusual on Windows. The address question will be blank.")
        return []
    except subprocess.TimeoutExpired:
        notes.append("ipconfig did not finish within 15 seconds. The address was left blank.")
        return []
    except OSError as exc:
        notes.append(f"Could not run ipconfig ({exc}).")
        return []
    if result.returncode != 0:
        notes.append("ipconfig failed, so the LAN address was not read. Run ipconfig yourself and type the IPv4 address when asked.")
        return []
    found = []
    for line in result.stdout.splitlines():
        if "IPv4" not in line and "IP Address" not in line:
            continue
        match = _IPV4.search(line)
        if match:
            found.append(match.group(1))
    return found


def _from_hostname_i(notes: list[str]) -> list[str]:
    try:
        result = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=8)
    except FileNotFoundError:
        notes.append("hostname is not installed. Install it with the net-tools or hostname package if you want this check, or type the address yourself.")
        return []
    except subprocess.TimeoutExpired:
        notes.append("hostname -I did not finish within 8 seconds.")
        return []
    except OSError as exc:
        notes.append(f"Could not run hostname -I ({exc}).")
        return []
    if result.returncode != 0:
        detail = (result.stderr or "").strip()
        notes.append("hostname -I failed" + (f": {detail}" if detail else ".") + " Trying ip -4 addr next.")
        return []
    return _IPV4.findall(result.stdout)


def _from_ip_addr(notes: list[str]) -> list[str]:
    try:
        result = subprocess.run(["ip", "-4", "addr"], capture_output=True, text=True, timeout=8)
    except FileNotFoundError:
        notes.append("The ip command is not installed, and hostname -I did not return an address. Type the LAN address when you need it.")
        return []
    except (subprocess.TimeoutExpired, OSError) as exc:
        notes.append(f"Could not run ip -4 addr ({exc}).")
        return []
    if result.returncode != 0:
        notes.append("ip -4 addr failed. The address was left blank.")
        return []
    return _IPV4.findall(result.stdout)


def _route_guess(notes: list[str]) -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("192.0.2.1", 9))
            ip = sock.getsockname()[0]
        finally:
            sock.close()
    except OSError as exc:
        notes.append(
            f"A fallback socket could not pick a LAN address ({exc}). "
            "That happens with no network at all. Connect Wi-Fi or a cable and run this file again if other devices must open the page."
        )
        return ""
    if ip:
        notes.append(f"The address commands returned nothing. A local socket reported {ip}, and that value is used if it is a real LAN address.")
    return ip


def _timezone(notes: list[str]) -> str:
    link = Path("/etc/localtime")
    try:
        if link.is_symlink() or link.exists():
            target = os.path.realpath(link)
            marker = "zoneinfo/"
            normalized = target.replace("\\", "/")
            if marker in normalized:
                zone = normalized.split(marker, 1)[1]
                if zone:
                    return zone
    except OSError as exc:
        notes.append(f"Could not read the /etc/localtime link ({exc}). You can type a time zone when asked.")
    etc = Path("/etc/timezone")
    if etc.is_file():
        try:
            zone = etc.read_text(encoding="utf-8", errors="replace").strip()
            if zone and " " not in zone:
                return zone
        except OSError as exc:
            notes.append(f"Could not read /etc/timezone ({exc}).")
    if _linux():
        try:
            result = subprocess.run(
                ["timedatectl", "show", "-p", "Timezone", "--value"],
                capture_output=True,
                text=True,
                timeout=8,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            notes.append(f"timedatectl did not run ({exc}). The time zone question will be blank.")
            return ""
        if result.returncode == 0:
            zone = result.stdout.strip()
            if zone and zone.lower() != "n/a":
                return zone
        else:
            notes.append("timedatectl could not report a time zone. Leave the question blank to use the device clock.")
    if os.name == "nt":
        notes.append(
            "Windows names zones like 'Central Standard Time'. Routines want a name like America/Chicago. "
            "Type that when asked, or leave it blank and the clock of this PC is used."
        )
    return ""


def _ollama_models(path: str, notes: list[str]) -> list[str]:
    if not path:
        notes.append(
            "Ollama is not on PATH. Model downloads wait until it is installed. "
            "On a Pi, this file can install it after you confirm. On Windows, install it from https://ollama.com/download."
        )
        return []
    try:
        result = subprocess.run([path, "list"], capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        notes.append(
            "ollama list did not answer within 20 seconds. The program is installed, and the server may be stopped or still starting. "
            "The pull step later will try again."
        )
        return []
    except OSError as exc:
        notes.append(f"Could not run ollama list ({exc}).")
        return []
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        tail = " ".join(detail[-2:]) if detail else "no error text"
        notes.append(
            f"ollama list failed ({tail}). The Ollama service is probably not running. "
            "On a Pi, `sudo systemctl start ollama` starts it."
        )
        return []
    names = []
    for line in result.stdout.splitlines()[1:]:
        part = line.split()
        if part:
            names.append(part[0])
    return names


def _role_default(info: dict) -> str:
    if info["pi"] == "5":
        return "worker"
    if info["pi"] in {"0", "3", "4"}:
        return "admin"
    return "pc"


def _pi_from_model(model: str) -> str:
    text = model.lower()
    if "raspberry" not in text and "pi" not in text:
        return ""
    if "zero" in text or re.search(r"\bpi\s*0\b", text):
        return "0"
    for version in ("5", "4", "3"):
        if re.search(rf"\bpi\s*{version}\b", text) or f"pi {version}" in text:
            return version
    return ""


def _ram_choice(gb: float) -> str:
    if gb < 2.5:
        return ""
    if gb < 6:
        return "4"
    if gb < 12:
        return "8"
    return "16"


def _good_ip(ip: str) -> bool:
    if ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0":
        return False
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(part.isdigit() and 0 <= int(part) <= 255 for part in parts)
    except ValueError:
        return False


def _private_ip(ip: str) -> bool:
    parts = [int(part) for part in ip.split(".")]
    if parts[0] == 10:
        return True
    if parts[0] == 192 and parts[1] == 168:
        return True
    return parts[0] == 172 and 16 <= parts[1] <= 31


def _local_ollama(url: str) -> bool:
    text = url.lower()
    return "127.0.0.1" in text or "localhost" in text or "[::1]" in text


def _port_busy(port: str) -> str:
    number = _port_number(port)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("0.0.0.0", number))
    except OSError as exc:
        return str(exc)
    finally:
        sock.close()
    return ""


def _check_python() -> None:
    if sys.version_info >= (3, 11):
        return
    fail(
        "Python is too old for crockbot",
        f"This file is running Python {platform.python_version()} from {sys.executable}. The app needs Python 3.11 or newer.",
        "On a Raspberry Pi: sudo apt update && sudo apt install -y python3 python3-venv python3-pip\n"
        "Then run: python3 \"run me.py\"\n"
        "On Windows, install Python 3.11 or newer from https://www.python.org/downloads/ and tick Add python.exe to PATH. "
        "Open a new terminal afterwards so the new python is the one that runs.",
    )


def choose(prompt: str, options: list[tuple[str, str]], default: str = "") -> str:
    print("\n" + prompt)
    for index, (key, label) in enumerate(options, 1):
        mark = " (suggested)" if key == default else ""
        print(f"  {index}. {label}{mark}")
    while True:
        raw = ask("Number", _number_for(options, default))
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1][0]
        for key, _label in options:
            if raw.lower() == key:
                return key
        print("That is not one of the numbers above. Type a number and press enter.")


def _color(prompt: str, default: str) -> str:
    print("\n" + prompt + " The color stays with the Pi, and both bots that run on it use it.")
    for index, (hex_color, name) in enumerate(PALETTE, 1):
        mark = " (suggested)" if hex_color == default else ""
        print(f"  {index}. {name} {hex_color}{mark}")
    while True:
        raw = ask("Number", _number_for(PALETTE, default))
        if raw.isdigit() and 1 <= int(raw) <= len(PALETTE):
            return PALETTE[int(raw) - 1][0]
        if re.fullmatch(r"#[0-9a-fA-F]{6}", raw):
            return raw.lower()
        print("Type one of the numbers, or a color like #7c9cff.")


def _ask_url(prompt: str, default: str) -> str:
    while True:
        value = ask(prompt, default).strip().rstrip("/")
        if value.startswith("http://") or value.startswith("https://"):
            return value
        print("That needs to start with http:// or https://.")
        print("This is the Ollama address, for example http://192.168.1.50:11434, not the crockbot page.")


def _ask_port(default: str) -> str:
    while True:
        raw = ask("Page port", default).strip()
        if raw.isdigit() and 1 <= int(raw) <= 65535:
            return str(int(raw))
        print(f"{raw!r} is not a port. Use a number from 1 to 65535. 8080 is the usual page port.")


def _ask_ip(prompt: str, default: str) -> str:
    while True:
        raw = ask(prompt, default).strip()
        if not raw or _good_ip(raw):
            return raw
        print(f"{raw!r} is not an IPv4 address. Example: 192.168.1.20. Leave it blank to skip the firewall.")


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        value = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        fail(
            "This needs a keyboard",
            "The question had no answer because input ended. That happens when the file is run from a double-click or a pipe with no replies.",
            'Open a terminal, cd to the folder that has this file, and run: python3 "run me.py"',
        )
    return value or default


def yes(prompt: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        try:
            value = input(f"{prompt} [{hint}]: ").strip().lower()
        except EOFError:
            fail(
                "This needs a keyboard",
                "A yes or no question had no answer because input ended.",
                'Open a terminal and run: python3 "run me.py"',
            )
        if not value:
            return default
        if value in {"y", "yes"}:
            return True
        if value in {"n", "no"}:
            return False
        print("Answer y or n.")


def _number_for(options, default: str) -> str:
    for index, item in enumerate(options, 1):
        if item[0] == default:
            return str(index)
    return "1"


def _q(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=True)


def _hours(value) -> int:
    try:
        hours = int(str(value or "1").strip())
    except ValueError:
        print(f"{value!r} is not a number of hours. Using 1.")
        return 1
    if hours < 1:
        print("The pull interval has to be at least 1 hour. Using 1.")
        return 1
    return hours


def _port_number(value: str) -> int:
    try:
        port = int(str(value).strip())
    except ValueError:
        return 8080
    if 1 <= port <= 65535:
        return port
    return 8080


def _venv_python() -> Path:
    if os.name == "nt":
        return CHECKOUT / ".venv" / "Scripts" / "python.exe"
    return CHECKOUT / ".venv" / "bin" / "python"


def _user() -> str:
    return os.environ.get("SUDO_USER") or getpass.getuser()


def _linux() -> bool:
    return sys.platform.startswith("linux")


def _root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _is_checkout(path: Path) -> bool:
    return (path / ".git").exists() and (path / "app" / "main.py").is_file()


def _branch() -> str:
    result = run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=CHECKOUT,
        env=_git_env(),
        explain=False,
        quiet=True,
    )
    name = (result.stdout or "").strip()
    if result.returncode == 0 and name and name != "HEAD":
        return name
    return "main"


def _git_env() -> dict:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "Never"
    return env


def _apt_env() -> dict:
    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    return env


def warn(text: str) -> None:
    WARNINGS.append(text)
    print("\n" + text)


def fail(title: str, detail: str, next_step: str) -> None:
    print("\n" + title)
    print(detail)
    print("What to try: " + next_step)
    raise SystemExit(1)


def _explain(what: str, command: list[str], result: Cmd) -> str:
    output = (result.stdout or "").strip()
    tail = "\n".join(output.splitlines()[-12:])
    lines = [
        "",
        what + " did not succeed.",
        "Command: " + " ".join(command),
        "Exit code: " + str(result.returncode),
    ]
    if tail:
        lines.append("Last lines:")
        lines.append(tail)
    meaning = _meaning(output, command)
    if meaning:
        lines.append(meaning)
    return "\n".join(lines)


def _meaning(output: str, command: list[str]) -> str:
    text = output.lower()
    program = command[0] if command else ""
    if "sudo:" in text and ("password" in text or "a terminal is required" in text or "no tty" in text):
        return (
            "sudo needed a password and could not ask for one. Run this file in a normal terminal, "
            "and type the Pi login password when sudo asks. That password is not the crockbot passphrase."
        )
    if "not in the sudoers" in text or "a password is required" in text:
        return "This user is not allowed to run sudo. Log in as the account that installed the Pi, often the one you created in Raspberry Pi Imager."
    if "could not resolve" in text or "temporary failure in name resolution" in text or "name or service not known" in text:
        return "The name could not be looked up. The device is offline, or DNS is not set. Check Wi-Fi or the cable, then try the command again."
    if "failed to connect" in text or "connection refused" in text or "network is unreachable" in text or "timed out" in text:
        return "The connection failed. The site may be down, or this device cannot reach the internet."
    if "authentication failed" in text or "permission denied (publickey)" in text:
        return "GitHub rejected the login. Use an https://github.com address for a public repo so the Pi does not need a key."
    if "repository not found" in text:
        return "GitHub has no repo at that address, or it is private. Open the URL in a browser to see which."
    if "not a git repository" in text:
        return "This folder is not a git clone. Clone the GitHub repo and run this file inside that folder."
    if "would be overwritten" in text:
        return "Local edits would be covered by the pull. Move those files aside. config.yaml is ignored and is not part of this problem."
    if "not possible to fast-forward" in text or "diverging" in text:
        return "The folder and GitHub have different history. A straight pull stopped rather than mixing them."
    if "ensurepip" in text or "no module named venv" in text:
        return "This Python is missing venv. On a Pi, install it with: sudo apt install -y python3-venv"
    if "no space left" in text or "disk quota" in text:
        return "The disk is full. Delete unused models with `ollama rm <name>` or free space, then run this file again."
    if "address already in use" in text:
        return "Another program is using that port. Stop it, or choose a different page port."
    if program == "ollama" and ("not found" in text or "file does not exist" in text):
        return "Ollama does not have a model with that exact tag. Check the name at https://ollama.com/library."
    if "could not get lock" in text and "apt" in text:
        return "Another apt install is running. Wait for it to finish, then run this file again."
    if "released file is not valid yet" in text or "not valid yet" in text:
        return "The Pi clock is wrong, so HTTPS package checks fail. Set the date, then run sudo apt-get update again."
    return ""


def run(
    command: list[str],
    what: str = "",
    check: bool = False,
    explain: bool | None = None,
    cwd: Path | None = None,
    env: dict | None = None,
    input_text: str | None = None,
    timeout: int | None = None,
    quiet: bool = False,
) -> Cmd:
    folder = cwd if cwd is not None else CHECKOUT
    shown = " ".join(command)
    if not quiet:
        print("+ " + shown)
        if what:
            print(what)
    if command and command[0] == "sudo":
        print("If the Pi asks for a password, that is the login password for this user.")
    try:
        proc = subprocess.Popen(
            command,
            cwd=str(folder),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE if input_text is not None else None,
            env=env,
        )
    except FileNotFoundError:
        fail(
            f"Could not start {command[0]}",
            f"The command was: {shown}",
            f"{command[0]} is not installed or not on PATH. Install it, open a new terminal, and run this file again.",
        )
    except OSError as exc:
        fail(
            "Could not start the command",
            f"Command: {shown}\nThe system said: {exc}",
            "Check that the program exists and that this user is allowed to run it.",
        )
    chunks: list[str] = []
    try:
        assert proc.stdout is not None
        if input_text is not None and proc.stdin is not None:
            proc.stdin.write(input_text)
            proc.stdin.close()
        for line in proc.stdout:
            if not quiet:
                print(line, end="")
            chunks.append(line)
            if len(chunks) > 500:
                del chunks[:250]
        code = proc.wait(timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        fail(
            "The command ran too long and was stopped",
            f"Command: {shown}",
            "Run that command yourself in a terminal to see where it waits.",
        )
    except OSError as exc:
        proc.kill()
        fail(
            "The command stopped because of a system error",
            f"Command: {shown}\nThe system said: {exc}",
            "Run that command yourself in a terminal and use the message it prints.",
        )
    result = Cmd(code, "".join(chunks))
    should_explain = check if explain is None else explain
    if code != 0 and should_explain:
        print(_explain(what or "That command", command, result))
    if check and code != 0:
        raise SystemExit(code)
    return result


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped. Nothing further was changed after the last finished step.")
        raise SystemExit(1) from None
