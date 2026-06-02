"""Stage a real pending order + send Telegram alert to test callback flow."""
import sys
from pathlib import Path

import truststore
truststore.inject_into_ssl()

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
load_dotenv(ROOT / "secrets" / ".env")

from executor import stage_pending_order
from telegram_bot import TelegramBot

rec = stage_pending_order(
    ROOT / "logs",
    ticker="MRVL",
    kind="dip_buy",
    price=154.00,
    trigger=155.00,
    thesis="callback round-trip test",
)
bot = TelegramBot()
bot.send_alert(
    order_id=rec["order_id"],
    title=f"TEST DIP BUY - {rec['ticker']} @ 154.00",
    body=(f"Trigger 155.00 hit. Thesis: {rec['thesis']}\n\n"
          f"Pending {rec['order_id']}: {rec['summary']}"),
)
print(f"Sent. order_id={rec['order_id']}")
