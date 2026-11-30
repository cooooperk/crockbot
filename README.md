# crockbot

A home-network assistant. Crock plans goals on the admin Pi. The worker gathers a short note for each goal, then writes one answer. Routines run from a queue at the time you set. Both models run through Ollama, one at a time.

On the real hardware the Pi 3B serves this app and the small planner model. The Pi 5 runs the larger writer. On a PC, both URLs can point at one Ollama so you can try the page before the Pis are ready.

## Install

One Python file reads the device, asks you to confirm, then downloads this repo and sets it up. On a Pi or any other Linux machine:

```bash
curl -fsSL -o "run me.py" "https://raw.githubusercontent.com/cooooperk/crockbot/main/run%20me.py"
python3 "run me.py"
```

On Windows, save that same file and run `python "run me.py"`.

Before any question, it reads the machine name, the LAN address, the board model, the memory, the free disk, Git, Ollama, and the time zone when the system reports an IANA name. It prints what it found. A check that fails is printed with what it means, and that question is left for you to type. Nothing is installed until you say yes.

If this file is alone, it clones the repo into the folder you pick. If the repo is already there, it pulls. `config.yaml` is gitignored, so a later pull keeps your answers. A folder copied without `.git` cannot be pulled. The script says so and can clone a real copy beside it.

It asks which device this is, which Pi each bot runs on, the worker address, the models, and the GitHub address. On the admin Pi it can install the page as a service and a pull timer. Crock's picture uses the admin Pi (3 sides on a Pi 3 or 3B, 4 on a Pi 4, 5 on a Pi 5, 6 on a Pi Zero). The worker's picture uses the worker Pi. The color is the one you pick for that board.

## Run it locally

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy config.example.yaml config.yaml
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

Open http://127.0.0.1:8080

Edit `config.yaml` if your Ollama is on another host or you want a different worker model. Leave `passphrase` blank until you want a gate. The Pi setup is in [deploy/README.md](deploy/README.md).

Chats, bot memory, and skills are stored in `data/crockbot.db`.
