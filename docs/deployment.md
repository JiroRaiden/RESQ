# Deployment

**Status, 23 Dec 2026: RESQ is live at <https://13-126-32-252.sslip.io>**, on one AWS Lightsail server in Mumbai (Ubuntu, 1 GB). It was installed with the steps below. What was checked, and from where, is at the end.

## What you get

Two containers on one server: Caddy (HTTPS on ports 80 and 443) and RESQ (not reachable directly). RESQ runs as an ordinary user on a read-only filesystem, and writes only to its data volume.

One server is a requirement, not a starting point. The TMS rate limiter and the conversation locks work within one process. RESQ refuses a second process on the same data, but two servers with separate data would not notice each other. Do not use a host with temporary disks: losing the write journal removes the duplicate-booking protection.

## Steps on AWS

1. **Create the server.** Lightsail or EC2, Ubuntu 24.04, at least 1 GB of memory, in Mumbai (`ap-south-1`). Attach a static IP address.
2. **Open the firewall** for ports 80 and 443 to everyone, and 22 to your own address only.
3. **Choose a name.** Point a domain's A record at the address. Without a domain, `13-234-10-20.sslip.io` resolves to 13.234.10.20; sslip.io is a free third-party service, fine for a demonstration.
4. **Install and start:**

   ```bash
   git clone https://github.com/JiroRaiden/RESQ resq && cd resq
   sudo deploy/setup.sh your.domain
   ```

   This installs Docker if needed, writes random secrets to `deploy/.env`, builds, and waits until RESQ is healthy.
5. **Check it from another machine:** `python3 deploy/check.py https://your.domain`. It holds three conversations and reads the TMS to confirm that each result was recorded once.
6. **Sign in** with the password in `deploy/.env`.

`deploy/.env` accepts every setting from [.env.example](../.env.example). After a change, run `sudo deploy/setup.sh your.domain` again.

## Before the evaluation

- `ENABLE_EVAL_HOOKS=true` is set by the script. These routes have no login, because the contract has none; each caller brings a TMS key. **Leave them on until 31 January 2027**, when judging ends; the same goes for the server.
- All console users share one password. For the judging, it is replaced by the public one in the README. Someone with it can create test customers, take over chats and send made-up messages, and so use up the request limit or the free Gemini allowance for others; it gives no access to the server, its keys or real customers.

## Connecting Gemini

Add these to `deploy/.env`, then run `sudo deploy/setup.sh your.domain` again:

```bash
RESQ_LLM_PROVIDER=gemini
RESQ_LLM_MODEL=gemini-3.5-flash-lite
RESQ_LLM_API_KEY=...
```

A free key is for made-up customers only: Google may use what is sent. To see whether Gemini answers, send a message such as "anytime after lunch on Friday" in the simulator, then:

```bash
sudo docker compose -f deploy/compose.yaml exec resq python -c "import sqlite3; print(sqlite3.connect('/data/resq.db').execute('SELECT model, COUNT(*) FROM llm_usage GROUP BY model').fetchall())"
sudo docker compose -f deploy/compose.yaml logs resq | grep "llm unavailable"
```

The first counts answers received. The second lists failures: status 429 is a used-up limit, 400 or 403 usually a wrong key, `TimeoutError` a late answer. RESQ hides all of them from customers by using the rules, so a wrong key is easy to miss.

## Telegram

One setting, the bot token: [telegram.md](telegram.md).

## WhatsApp and voice notes

See [whatsapp.md](whatsapp.md) for the settings, the callback address and the verify token.

## Running it

| Task | Command, from the repository folder |
|---|---|
| Logs | `sudo docker compose -f deploy/compose.yaml logs -f resq` |
| Update | `git pull && sudo deploy/setup.sh your.domain` |
| Back up | `sudo docker compose -f deploy/compose.yaml exec resq python -c "import sqlite3; sqlite3.connect('/data/resq.db').backup(sqlite3.connect('/data/backup.db'))"` then `sudo docker compose -f deploy/compose.yaml cp resq:/data/backup.db .` |
| Stop | `sudo docker compose -f deploy/compose.yaml down` (add `-v` only to erase all data) |

Keep a copy of `RESQ_SECRET_KEY` apart from the backups. Without it, stored personal data cannot be read.

Updating restarts RESQ for a few seconds. Conversations continue where they were, and an interrupted write is checked against the TMS before anything is sent again.

## What was checked, and what was not

| Checked on the AWS server, on 23 Dec 2026 unless stated | Result |
|---|---|
| Installation with `setup.sh` | RESQ running |
| Console opened in a browser over HTTPS, and signed in | Worked |
| `deploy/check.py` against the public address, live TMS | All 6 checks passed. **It was run on the server itself**, not from another machine, and before Gemini was connected. Repeated on 27 Dec with Gemini connected, again on the server: 6 of 6. The first run, right after an update, found the site not yet answering; `setup.sh` now waits for it |
| Gemini, after the update, one message in the simulator | "I'm back from my trip on Friday, anytime after lunch works" was read back as Friday 25 December, **afternoon**. The rules alone read it as morning, so Gemini must have answered. The usage count and the failure log have not been read, so how often it answers in time is unknown |
| Voice note, 27 Dec, a Hindi test customer in the simulator | "kal shaam ko bhej dijiye" was written down correctly and read back as Monday 28 December, evening |

| Checked on 23 Dec 2026, on a development machine | Result |
|---|---|
| `setup.sh` with Docker already installed | Both containers healthy; a second run keeps the secrets |
| `deploy/check.py` through HTTPS, live TMS | All 6 checks passed |
| Container replaced between the customer's choice and the yes | One booking in the TMS |
| Second process inside the container | Refused |
| Backup command | Copy opened and read |

The replacement, second-process and backup checks have not been repeated on the AWS server. Behaviour over days and under load is unknown.
