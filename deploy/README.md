# Put crockbot on the Pis

On a device that does not have this folder yet, download the one setup file and run it. It reads the board, the address, and the memory, prints any check that failed, asks you to confirm, then clones this repo and installs.

```bash
curl -fsSL -o "run me.py" "https://raw.githubusercontent.com/cooooperk/crockbot/main/run%20me.py"
python3 "run me.py"
```

The steps below are the same work, written out, if you would rather do it by hand.

The Pi 3B is the admin. It serves the page and runs the tiny planner (`qwen2.5:0.5b`). The Pi 5 is the worker. It runs Ollama only, with `llama3.2:3b` on an 8 GB or 16 GB board, or `llama3.2:1b` on a 4 GB board.

Use 64-bit Raspberry Pi OS Lite on both, a steady LAN address on each, the official 27 W supply, and a cooler on the Pi 5. Inference holds the CPU warm.

## 1. Ollama on both boards

```bash
curl -fsSL https://ollama.com/install.sh | sh
```

On the Pi 3B:

```bash
ollama pull qwen2.5:0.5b
```

If that model is killed or the board starts swapping hard, pull the fallback and set `admin.model` in config to it:

```bash
ollama pull gemma3:270m
```

Leave Ollama on the Pi 3B at `127.0.0.1`. The page talks to it locally. One model at a time, and a short context, keeps the 1 GB board usable. Add a drop-in:

```bash
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo tee /etc/systemd/system/ollama.service.d/override.conf >/dev/null <<'EOF'
[Service]
Environment=OLLAMA_MAX_LOADED_MODELS=1
Environment=OLLAMA_NUM_PARALLEL=1
Environment=OLLAMA_KEEP_ALIVE=30m
EOF
sudo systemctl daemon-reload
sudo systemctl restart ollama
```

Check memory with `free -h`. The OS and crockbot leave about 700 MB. The 0.5B model peaks near 530 MB.

## 2. The worker on the Pi 5

```bash
free -h
ollama pull llama3.2:3b
```

Use `llama3.2:1b` instead when `free -h` shows about 4 GB total.

Bind Ollama to the LAN, still one model at a time:

```bash
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo tee /etc/systemd/system/ollama.service.d/override.conf >/dev/null <<'EOF'
[Service]
Environment=OLLAMA_HOST=0.0.0.0:11434
Environment=OLLAMA_MAX_LOADED_MODELS=1
Environment=OLLAMA_NUM_PARALLEL=1
Environment=OLLAMA_KEEP_ALIVE=30m
EOF
sudo systemctl daemon-reload
sudo systemctl restart ollama
```

Allow port 11434 only from the Pi 3B. Replace the address with the Pi 3B:

```bash
sudo apt install -y ufw
sudo ufw allow OpenSSH
sudo ufw allow from 192.168.1.20 to any port 11434 proto tcp
sudo ufw enable
```

From the Pi 3B, `curl http://<pi5>:11434/api/tags` should list the model. From any other machine it should be refused.

## 3. The app on the Pi 3B

Copy this repo to `/opt/crockbot` (git clone, or `scp` the folder). Then:

```bash
cd /opt/crockbot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.yaml config.yaml
```

Edit `config.yaml`:

- `admin.url` stays `http://127.0.0.1:11434`
- `worker.url` is `http://<pi5>:11434`
- `worker.model` is `llama3.2:3b` or `llama3.2:1b`
- set `passphrase` if the Wi-Fi is shared

Install the service. Change `User=` in [crockbot.service](crockbot.service) if your account is not `pi`.

```bash
sudo cp deploy/crockbot.service /etc/systemd/system/crockbot.service
sudo systemctl daemon-reload
sudo systemctl enable --now crockbot
```

Open the page to the LAN:

```bash
sudo ufw allow OpenSSH
sudo ufw allow 8080/tcp
sudo ufw enable
```

On a phone or laptop on the same network, open `http://<pi3b>:8080`.

Logs: `journalctl -u crockbot -f`

## What the modes do

- **Fast** skips the planner and asks the Pi 5 for a short answer.
- **Auto** asks the Pi 3B for one goal at a time until it says the list is done. The list shows up as each goal arrives. Crock then asks if it fits. Nothing is sent to the Pi 5 until you say go ahead. Each goal is still gathered on its own, as a short note. The note you read is one answer written from those notes.
- **Expert** shows up to three planner steps, then a longer answer.

Crock and the worker do not pick their own picture. The number of sides is the Pi version (Pi Zero uses 6). The color is the one chosen for that Pi in `config.yaml`.

## Models on a 16 GB Pi 5

Keep one model loaded. The 90 GB of storage can hold several, and the 16 GB of RAM should not run them together.

`llama3.2:3b` is the fast default. For the final answer, `gemma4:e4b` is the one worth adding: it fits, and Crock can choose it when the reply should be more careful. `gemma4:12b` also fits and is slow enough that a routine will sit in the queue for a long time. `qwen3.5` is the current Qwen line; a 9B tag is a poor fit for a timed task on this board. OpenClaw is a separate assistant, not a model, and it wants a much larger context than this Pi can give it.

```bash
ollama pull gemma4:e4b
```

Then add it under `worker.models` with `id: careful`. If that model is not pulled, crockbot uses `worker.model` instead.

## Routines

Add a routine from the sidebar. It runs at the time you pick, on the days you pick, in the time zone saved under About you. Each run is one item in a queue, and the Pi works that queue one task at a time. A chat you send waits its turn instead of loading a second model. The finished run shows up as a chat.

## Automatic updates

`deploy/update.sh` runs `git pull --ff-only`, installs requirements, and restarts the page when the service is running. `run me.py` can enable `crockbot-update.timer` so that happens every hour. The timer only works in a clone of the GitHub repo. `config.yaml` is listed in `.gitignore`, so the pull does not overwrite the Pi, the colors, or the passphrase.

Say `remember …`, `forget …`, or `what do you remember` and the app stores it directly. `save that as a skill called …` keeps the previous reply and uses it when a later message names that skill.

## When a model will not answer

- First token is slow while Ollama loads the weights. The working trace keeps counting.
- In Auto, a planner reply that is not a goal becomes one goal taken from your message, and Crock still asks before the worker starts. In Expert, junk planner JSON falls through to the Pi 5.
- If the Pi 3B runs out of memory, switch `admin.model` to `gemma3:270m` and restart crockbot.
- A 7B model on an 8 GB Pi 5 fits poorly and writes at a crawl. Stay with the 3B or 1B tag in config.

Discord can call the same chat function later. This pass is the page, the roster, and the two Ollama servers.
