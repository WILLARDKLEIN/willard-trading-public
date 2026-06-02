# Telegram bot setup — 10 minutes

## 1. Create the bot

1. Open Telegram on phone or desktop
2. Search for **@BotFather** (verified blue check)
3. Send `/newbot`
4. Choose a name: `Willard Trading Bot` (whatever — only you see it)
5. Choose a username ending in `bot`: `willard_trading_bot` (must be unique globally; append digits if taken)
6. BotFather replies with a token like `8123456789:AAH-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
7. **Copy that token.** Paste into `secrets/.env` as `TELEGRAM_TOKEN=...`

## 2. Start a chat with your bot

1. Tap the @username link BotFather sent
2. Hit **Start** in the chat
3. Send any message (`hello`)

## 3. Find your chat_id

In a browser visit:

```
https://api.telegram.org/bot<TELEGRAM_TOKEN>/getUpdates
```

Replace `<TELEGRAM_TOKEN>` with your real token. You'll see JSON like:

```json
{"result":[{"update_id":..., "message":{"chat":{"id":1234567890, ...}, "text":"hello"}}]}
```

Copy the `chat.id` number. Paste into `secrets/.env` as `TELEGRAM_CHAT_ID=1234567890`.

## 4. Test it

```powershell
cd C:\Users\Willard\willard-trading
.\.venv\Scripts\python.exe -c "from dotenv import load_dotenv; load_dotenv('secrets/.env'); import truststore; truststore.inject_into_ssl(); from daemon.telegram_bot import TelegramBot; TelegramBot().send_text('hello from daemon')"
```

If your phone buzzes — done.

## 5. Run the bot

Two processes — one watches the market, one listens for your button taps.

Terminal 1 (market monitor):
```powershell
cd C:\Users\Willard\willard-trading
.\.venv\Scripts\python.exe daemon\monitor.py
```

Terminal 2 (callback handler):
```powershell
cd C:\Users\Willard\willard-trading
.\.venv\Scripts\python.exe daemon\bot_runner.py
```

## How it works

- Monitor hits a trigger → stages pending order to `logs/pending.jsonl` → sends Telegram message with `✅ APPROVE`  `❌ REJECT`  `📊 ANALYZE` buttons
- You tap **APPROVE** on phone → bot_runner submits to Tradier sandbox → message edits to show `✅ Submitted to SANDBOX: buy 12 MRVL @ 154.31`
- All decisions logged to `logs/decisions.jsonl`

## Safety rails

- `chat_id` allowlist: only YOUR chat can fire callbacks. Anyone else who finds the bot gets `Not authorized.`
- Production env (`TRADIER_BASE=https://api.tradier.com/v1`) refuses Telegram approve — forces CLI with double-confirm. Sandbox is fine over phone.
- Bot only acts on `pending` orders. Cannot trigger arbitrary trades from Telegram.

## Lost your chat_id later?

Send anything to the bot, then re-visit the `getUpdates` URL. Or run:
```powershell
.\.venv\Scripts\python.exe -c "import requests, os; from dotenv import load_dotenv; load_dotenv('secrets/.env'); print(requests.get(f'https://api.telegram.org/bot{os.environ[\"TELEGRAM_TOKEN\"]}/getUpdates').json())"
```
