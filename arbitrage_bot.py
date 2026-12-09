import os
import json
from urllib.parse import quote
from datetime import datetime, timezone
import requests

# تنظیمات اصلی ربات
CAPITAL_USDT = 100.0          # سرمایه پایه به دلار (تتر)
MIN_NET_PROFIT = 3.0          # حداقل سود خالص برای ارسال هشدار (3 دلار)
XT_TAKER_FEE = 0.002          # کارمزد خرید اسپات در XT (0.2%)
WALLEX_TAKER_FEE = 0.0025     # کارمزد فروش اسپات در والکس (0.25%)

RAW_TOKEN = (
    os.getenv("TELEGRAM_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or os.getenv("BOT_TOKEN")
    or ""
).strip()

TELEGRAM_CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID")
    or os.getenv("CHAT_ID")
    or os.getenv("TELEGRAM_ID")
    or ""
).strip()

GITHUB_EVENT_NAME = os.getenv("GITHUB_EVENT_NAME", "")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://wallex.ir/",
    "Origin": "https://wallex.ir"
}


def get_telegram_send_url():
    """ساخت آدرس صحیح تلگرام چه توکن خالی باشد چه کل URL در سکرت ذخیره شده باشد"""
    if not RAW_TOKEN:
        return None
    if RAW_TOKEN.startswith("http"):
        base = RAW_TOKEN.rstrip("/")
        return base if base.endswith("/sendMessage") else f"{base}/sendMessage"
    return f"https://telegram.org{RAW_TOKEN}/sendMessage"


def send_telegram(message: str):
    url = get_telegram_send_url()
    if not url or not TELEGRAM_CHAT_ID:
        print("Telegram credentials missing:\n", message)
        return
    try:
        resp = requests.post(
            url,
            json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=15
        )
        print("Telegram response:", resp.status_code)
    except Exception as e:
        print("Telegram send error:", e)


def fetch_json(url: str, source_name: str, use_relay_fallback: bool = False):
    """دریافت JSON با قابلیت عبور از محدودیت آی‌پی دیتاسنتر برای صرافی‌های ایرانی"""
    last_error = ""
    candidates = [url]
    if use_relay_fallback:
        encoded = quote(url, safe="")
        candidates.extend([
            f"https://allorigins.win{encoded}",
            f"https://corsproxy.io?{encoded}",
            f"https://codetabs.com{encoded}"
        ])

    for target_url in candidates:
        try:
            resp = requests.get(target_url, headers=HEADERS, timeout=20)
            text = resp.text.strip()
            if resp.status_code == 200 and text.startswith("{"):
                return json.loads(text)
            last_error = f"HTTP {resp.status_code}: {text[:120]}"
        except Exception as e:
            last_error = str(e)

    raise RuntimeError(f"{source_name} failed -> {last_error}")


def get_wallex_usdt_markets():
    """دریافت لیست بازارهای تتری فعال در والکس"""
    res = fetch_json("https://api.wallex.ir/v1/markets", "Wallex Markets", use_relay_fallback=True)
    symbols = res.get("result", {}).get("symbols", {})
    wallex_markets = {}
    for sym, info in symbols.items():
        if info.get("quoteAsset") == "USDT":
            base = info.get("baseAsset", "").upper()
            stats = info.get("stats", {})
            bid_price = float(stats.get("bidPrice") or 0)
            if base and bid_price > 0:
                wallex_markets[base] = {
                    "symbol": sym,
                    "bid_price": bid_price
                }
    return wallex_markets


def get_xt_tickers_and_fees():
    """دریافت قیمت لحظه‌ای فروش (Ask) و کمترین کارمزد برداشت شبکه‌ها در XT"""
    tickers_res = fetch_json("https://xt.com", "XT Tickers")
    xt_books = {}
    for item in tickers_res.get("result", []):
        sym = item.get("s", "").lower()
        if sym.endswith("_usdt"):
            base = sym.replace("_usdt", "").upper()
            ask_price = float(item.get("ap") or 0)
            if ask_price > 0:
                xt_books[base] = {
                    "symbol": sym,
                    "ask_price": ask_price
                }

    curr_res = fetch_json("https://xt.com", "XT Currencies")
    xt_withdraw_info = {}
    for item in curr_res.get("result", []):
        coin = item.get("currency", "").upper()
        chains = item.get("supportChains", [])
        valid_chains = [
            c for c in chains
            if c.get("withdrawEnabled") is True and c.get("withdrawFeeAmount") is not None
        ]
        if valid_chains:
            cheapest = min(valid_chains, key=lambda x: float(x["withdrawFeeAmount"]))
            xt_withdraw_info[coin] = {
                "chain": cheapest.get("chain"),
                "fee_coin": float(cheapest.get("withdrawFeeAmount")),
                "min_withdraw": float(cheapest.get("withdrawMinAmount") or 0)
            }

    return xt_books, xt_withdraw_info


def verify_orderbook_depth(coin: str, xt_symbol: str, wallex_symbol: str, withdraw_info: dict):
    """بررسی دقیق دفتر سفارشات (Orderbook) برای اطمینان از نقدشوندگی 100 دلار"""
    xt_depth = fetch_json(f"https://xt.com{xt_symbol}&limit=10", f"XT Depth {coin}")
    asks = xt_depth.get("result", {}).get("asks", [])
    if not asks:
        return None

    remaining_usdt = CAPITAL_USDT
    bought_coins = 0.0
    for price_str, qty_str in asks:
        p, q = float(price_str), float(qty_str)
        level_usdt = p * q
        if remaining_usdt <= level_usdt:
            bought_coins += remaining_usdt / p
            remaining_usdt = 0
            break
        else:
            bought_coins += q
            remaining_usdt -= level_usdt

    if remaining_usdt > 0:
        return None

    net_coins_xt = bought_coins * (1 - XT_TAKER_FEE)
    avg_buy_price = CAPITAL_USDT / bought_coins

    if net_coins_xt <= withdraw_info["min_withdraw"]:
        return None

    arrived_coins_wallex = net_coins_xt - withdraw_info["fee_coin"]
    if arrived_coins_wallex <= 0:
        return None

    wallex_depth = fetch_json(
        f"https://wallex.ir{wallex_symbol}",
        f"Wallex Depth {coin}",
        use_relay_fallback=True
    )
    bids = wallex_depth.get("result", {}).get("bid", [])
    if not bids:
        return None

    remaining_coins = arrived_coins_wallex
    gross_usdt_wallex = 0.0
    for order in bids:
        p = float(order.get("price", 0))
        q = float(order.get("quantity", 0))
        if remaining_coins <= q:
            gross_usdt_wallex += remaining_coins * p
            remaining_coins = 0
            break
        else:
            gross_usdt_wallex += q * p
            remaining_coins -= q

    if remaining_coins > 0:
        return None

    final_usdt_wallex = gross_usdt_wallex * (1 - WALLEX_TAKER_FEE)
    avg_sell_price = gross_usdt_wallex / arrived_coins_wallex
    net_profit = final_usdt_wallex - CAPITAL_USDT

    if net_profit >= MIN_NET_PROFIT:
        return {
            "coin": coin,
            "chain": withdraw_info["chain"],
            "avg_buy": avg_buy_price,
            "bought_net": net_coins_xt,
            "withdraw_fee": withdraw_info["fee_coin"],
            "arrived": arrived_coins_wallex,
            "avg_sell": avg_sell_price,
            "final_usdt": final_usdt_wallex,
            "profit": net_profit,
            "profit_pct": (net_profit / CAPITAL_USDT) * 100
        }
    return None


def main():
    try:
        wallex_markets = get_wallex_usdt_markets()
        xt_books, xt_withdraws = get_xt_tickers_and_fees()
    except Exception as e:
        print("Error:", e)
        send_telegram(f"⚠️ <b>خطا در دریافت اطلاعات از صرافی‌ها (آربیتراژ):</b>\n<code>{e}</code>")
        return

    common_coins = set(wallex_markets.keys()) & set(xt_books.keys()) & set(xt_withdraws.keys())
    opportunities = []

    for coin in common_coins:
        xt_ask = xt_books[coin]["ask_price"]
        wallex_bid = wallex_markets[coin]["bid_price"]

        if wallex_bid > xt_ask * 1.025:
            try:
                opp = verify_orderbook_depth(
                    coin=coin,
                    xt_symbol=xt_books[coin]["symbol"],
                    wallex_symbol=wallex_markets[coin]["symbol"],
                    withdraw_info=xt_withdraws[coin]
                )
                if opp:
                    opportunities.append(opp)
            except Exception as e:
                print(f"Depth check skipped for {coin}: {e}")

    opportunities.sort(key=lambda x: x["profit"], reverse=True)

    for opp in opportunities:
        msg = (
            f"🚨 <b>فرصت آربیتراژ تتری (XT ➡️ والکس)</b>\n\n"
            f"🪙 <b>ارز:</b> {opp['coin']}\n"
            f"💵 <b>سرمایه پایه:</b> {CAPITAL_USDT:.2f} USDT\n\n"
            f"1️⃣ <b>خرید در XT:</b>\n"
            f"• میانگین قیمت خرید: <code>{opp['avg_buy']:.6g}</code> USDT\n"
            f"• مقدار خالص خرید (پس از کارمزد 0.2%): <code>{opp['bought_net']:.4f}</code> {opp['coin']}\n\n"
            f"2️⃣ <b>انتقال به والکس (شبکه {opp['chain']}):</b>\n"
            f"• کارمزد انتقال XT: <code>{opp['withdraw_fee']}</code> {opp['coin']}\n"
            f"• مقدار واریزی به والکس: <code>{opp['arrived']:.4f}</code> {opp['coin']}\n\n"
            f"3️⃣ <b>فروش در والکس:</b>\n"
            f"• میانگین قیمت فروش (Bid): <code>{opp['avg_sell']:.6g}</code> USDT\n"
            f"• <b>ارزش نهایی فروش در والکس: {opp['final_usdt']:.2f} USDT</b>\n\n"
            f"✅ <b>سود خالص تخمینی: +{opp['profit']:.2f} USDT ({opp['profit_pct']:.2f}%)</b>"
        )
        send_telegram(msg)

    # ارسال گزارش سلامت ساعتی (در 5 دقیقه اول هر ساعت یا هنگام اجرای دستی)
    now_utc = datetime.now(timezone.utc)
    if now_utc.minute < 5 or GITHUB_EVENT_NAME == "workflow_dispatch":
        health_msg = (
            f"🟢 <b>گزارش سلامت ساعتی ربات آربیتراژ</b>\n"
            f"✅ اتصال به گیت‌هاب، صرافی XT و والکس سالم است.\n"
