import os
import json
from urllib.parse import quote
from datetime import datetime
from zoneinfo import ZoneInfo
import requests

CAPITAL_USDT = 100.0
MIN_NET_PROFIT = 3.0
XT_TAKER_FEE = 0.002
WALLEX_TAKER_FEE = 0.0025

BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
CHAT_ID = os.environ["CHAT_ID"].strip()
GITHUB_EVENT_NAME = os.getenv("GITHUB_EVENT_NAME", "")
STATE_FILE = "last_health_hour.txt"

# ساخت آدرس‌ها به صورت تکه-تکه برای جلوگیری از تغییر خودکار توسط مرورگر هنگام کپی
TG_API_BASE = "https://" + "api.telegram" + ".org"
WALLEX_API_BASE = "https://" + "api.wallex" + ".ir"
XT_API_BASE = "https://" + "sapi.xt" + ".com"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://" + "wallex" + ".ir/",
    "Origin": "https://" + "wallex" + ".ir"
}


def send_telegram(message: str):
    url = f"{TG_API_BASE}/bot{BOT_TOKEN}/sendMessage"
    response = requests.post(
        url,
        json={
            "chat_id": CHAT_ID,
            "text": message,
            "parse_mode": "HTML"
        },
        timeout=15
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise ValueError(f"Telegram API error: {result}")


def should_send_hourly_health(now_tehran: datetime) -> bool:
    if GITHUB_EVENT_NAME == "workflow_dispatch":
        return True

    current_hour_key = now_tehran.strftime("%Y-%m-%d-%H")
    last_sent = ""
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            last_sent = f.read().strip()

    if last_sent != current_hour_key:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            f.write(current_hour_key)
        return True
    return False


def fetch_json(url: str, source_name: str, use_relay_fallback: bool = False):
    last_error = ""
    candidates = [url]
    if use_relay_fallback:
        encoded = quote(url, safe="")
        r1 = "https://" + "api.allorigins" + ".win/raw?url=" + encoded
        r2 = "https://" + "corsproxy" + ".io/?" + encoded
        r3 = "https://" + "api.codetabs" + ".com/v1/proxy?quest=" + encoded
        candidates.extend([r1, r2, r3])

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
    res = fetch_json(f"{WALLEX_API_BASE}/v1/markets", "Wallex Markets", use_relay_fallback=True)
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
    tickers_res = fetch_json(f"{XT_API_BASE}/v4/public/ticker/book", "XT Tickers")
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

    curr_res = fetch_json(f"{XT_API_BASE}/v4/public/wallet/support/currency", "XT Currencies")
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
    xt_depth = fetch_json(f"{XT_API_BASE}/v4/public/depth?symbol={xt_symbol}&limit=10", f"XT Depth {coin}")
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
        f"{WALLEX_API_BASE}/v1/depth?symbol={wallex_symbol}",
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
    now_tehran = datetime.now(ZoneInfo("Asia/Tehran"))
    try:
        wallex_markets = get_wallex_usdt_markets()
        xt_books, xt_withdraws = get_xt_tickers_and_fees()
    except Exception as e:
        err_msg = f"⚠️ <b>خطا در ربات آربیتراژ ({now_tehran.strftime('%H:%M')}):</b>\n<code>{e}</code>"
        send_telegram(err_msg)
        raise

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
            f"✅ <b>سود خالص تخمینی: +{opp['profit']:.2f} USDT ({opp['profit_pct']:.2f}%)</b>\n"
            f"🕒 زمان اسکن: {now_tehran.strftime('%H:%M:%S')}"
        )
        send_telegram(msg)

    if should_send_hourly_health(now_tehran):
        health_msg = (
            f"🟢 <b>گزارش سلامت ساعتی ربات آربیتراژ (سالمم!)</b>\n"
            f"✅ اتصال به گیت‌هاب، صرافی XT و والکس برقرار است.\n"
            f"🪙 تعداد ارزهای مشترک تتری بررسی‌شده: <b>{len(common_coins)}</b> ارز\n"
            f"🎯 فرصت‌های بالای {MIN_NET_PROFIT:.0f} دلار در این اسکن: <b>{len(opportunities)}</b> مورد\n"
            f"🕒 ساعت به وقت تهران: <b>{now_tehran.strftime('%H:%M')}</b>"
        )
        send_telegram(health_msg)
        print(health_msg)


