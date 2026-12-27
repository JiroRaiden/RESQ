# Telegram

A person can chat with RESQ from their own phone, typed or spoken, through a Telegram bot. It is off until `RESQ_TELEGRAM_BOT_TOKEN` is set.

**Live:** <https://t.me/resq_bishal_bot>, connected on 27 Dec 2026. Bishal held one chat in Telegram's desktop app: `/start`, "kal shaam ko bhej dijiye", the plan read back as Monday 28 December, evening, "haan", and the booking confirmation.

**Not tried on the real service yet:** voice notes, STOP, and starting in Hindi or Tamil. These are tested with a simulated Telegram.

## Connecting a bot

1. In Telegram, open **@BotFather**, send `/newbot`, and choose a name and a username ending in `bot`. BotFather answers with a token. Anyone who has the token controls the bot, so never put it in the repository or a screenshot.
2. On the server, open the settings with `sudo nano ~/resq/deploy/.env` and add this line, with the token after the `=`:

   ```bash
   RESQ_TELEGRAM_BOT_TOKEN=
   ```

3. `cd ~/resq && git pull && sudo deploy/setup.sh your.domain`
4. Open `https://t.me/<the bot's username>` on a phone and press **Start**.

There is no webhook, no review and no list of allowed phones. Voice notes also need `RESQ_VOICE_NOTES=true` and Gemini.

## What a tester sees

1. **Start** creates a test parcel in the sandbox and sends the opening message.
2. They answer in English, Hindi, Hinglish or Tamil. The desk shows the chat, marked *on Telegram*.
3. RESQ reads the plan back and books after a **typed** yes.
4. `/start` gives a new parcel; `/start hindi`, `/start tamil`, `/start hinglish` or `/start english` one in that language. `STOP` ends all messages until the person sends `/start`.

A link can choose the language: `https://t.me/<username>?start=hindi`. The *New test customer* window on the desk links to the bot once Telegram has answered.

| If this happens | Look at |
|---|---|
| The bot stays silent | `sudo docker compose -f deploy/compose.yaml logs resq \| grep telegram`. 401: wrong token. 409: another program uses the same bot |
| The desk shows *not delivered* | The person has blocked the bot, or the token was changed |

## How it works

- **RESQ asks, Telegram answers.** One request stays open until a message arrives, so nothing on the server is opened to Telegram. After an error RESQ waits longer each time, up to a minute.
- **Stored first.** A message is saved encrypted before it is confirmed to Telegram, which keeps unconfirmed ones for 24 hours. Repeats are recognised by their number.
- **Same path as WhatsApp.** Queue, outbox, voice notes and limits are shared in `app/phone_chat.py`. A send whose answer was lost is not repeated, and the desk says it *may not have arrived*.
- **Private chats only.** Groups and other bots are ignored.
- **Personal data.** RESQ encrypts the chat number and does not store the person's Telegram name. Telegram itself sees every message, so testers should use made-up details.
- **Limits.** 30 new test parcels an hour for all phones together, and 120 messages an hour from one phone.
