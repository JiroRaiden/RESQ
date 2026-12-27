# WhatsApp and voice notes

Both are off until their settings are present.

- **WhatsApp is built but not live.** RESQ has never been connected to Meta, so no WhatsApp message has reached or left it. On 27 Dec 2026 Meta refused to send from the test account (error 131031, "Business Account locked") and asks for business verification. The steps below follow Meta's documentation of 25 Dec 2026.
- **Voice notes work on the live site** in the customer simulator. One Hindi recording was read correctly.

## What a tester sees

1. They write "Hi" to the WhatsApp number. RESQ creates a test parcel for them in the sandbox and sends the opening message.
2. They answer in English, Hindi, Hinglish or Tamil, typed or spoken. The desk shows the chat, marked *on WhatsApp*.
3. RESQ reads the plan back. After a **typed** yes it books, and the desk turns to *Rescued*.
4. `START` gives a new parcel, `START HINDI`, `START TAMIL`, `START HINGLISH` or `START ENGLISH` one in that language. `STOP` ends all messages until the person writes `START`.

The sandbox gives every parcel the same phone number, so RESQ cannot match a phone to an existing parcel. A real rollout would match the number in the TMS and send the first message from an approved template.

## Connecting Meta's test number

1. In a Meta app with the WhatsApp use case, open **API Setup**. Copy the *Phone number ID* and add each tester's phone as a recipient. Guides report a limit of 5; a phone that is not listed gets no reply (error 131030).
2. **App settings, Basic**: copy the *App secret*.
3. Make an access token. The one on API Setup is temporary, reportedly for a day. For judging, create a system user in Business Settings with full control of the app and the WhatsApp account, and generate its token.
4. Add to `deploy/.env` on the server, never to the repository:

   ```bash
   RESQ_WHATSAPP_PHONE_NUMBER_ID=...
   RESQ_WHATSAPP_TOKEN=...
   RESQ_WHATSAPP_APP_SECRET=...
   RESQ_WHATSAPP_VERIFY_TOKEN=...   # any long random word you invent
   RESQ_VOICE_NOTES=true            # optional, needs Gemini
   ```

5. `git pull && sudo deploy/setup.sh your.domain`
6. In the Meta app, **Configuration**: callback URL `https://your.domain/api/whatsapp`, and the same verify token. *Verify and save*, then subscribe to **messages**. This fails if step 5 has not been done.
7. Put the app in Live mode: Meta does not send every webhook to an app in development.
8. Write "Hi" from a listed phone.

| If this happens | Look at |
|---|---|
| Verify and save fails | 404 on the callback URL: a setting is missing. 403: the verify token differs |
| No chat on the desk | The *messages* subscription, Live mode, and the app secret |
| The desk shows *not delivered* | The reason beside it: expired token, phone not on the list, or 24 hours without a message from the customer |

`sudo docker compose -f deploy/compose.yaml logs resq | grep whatsapp` lists refused messages by code, without numbers or text.

## How it works

- **Signature first.** A request without Meta's signature, made with the app secret, is refused before it is read.
- **Stored, then answered.** Incoming messages are saved encrypted, Meta gets its answer at once, and the work follows in order for each phone. Meta's repeats are recognised by message id. A restart loses nothing.
- **Outbox.** Each message for a linked chat is written in the same transaction as the chat itself, then sent. A send that never left is repeated. One whose answer was lost is not, because Meta offers no protection against duplicates; the desk says it *may not have arrived*.
- **24 hours.** WhatsApp allows free text only within 24 hours of the customer's last message. After that RESQ sends nothing and says so.
- **Numbers.** The phone number is encrypted, never logged and not shown on the desk.
- **Limit.** 30 new test parcels an hour, because each uses the TMS request allowance.

## Voice notes

Gemini writes down what was said, and the text then takes the same path as a typed message: masking, rules, LLM, read-back.

- **A recording cannot be masked.** Names and addresses in it reach Google. This is why it has its own switch, and why it is for made-up customers only on a free key.
- **A spoken yes never books.** A model wrote it down, so the customer is asked to type it. A spoken STOP is obeyed.
- **No guessing.** If Gemini is unsure, fails or takes over 25 seconds, the customer is asked to type.
- **Not kept.** The recording stays in memory until it is read. The desk marks the text as a voice note.
- **Limits.** 600 KB, several minutes of a WhatsApp voice note.

Without WhatsApp, use *Send a voice note* in the customer simulator with any short audio file.

How well Gemini 3.5 Flash-Lite hears Hindi, Tamil and Indian English has **not been measured**.
