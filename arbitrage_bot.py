import os
import json
import requests
from urllib.parse import quote
from datetime import datetime
from zoneinfo import ZoneInfo

CAPITAL = 100.0
MIN_PROFIT = 3.0
XT_FEE = 0.002
WLX_FEE = 0.0025

TOKEN = os.environ["BOT_TOKEN"].strip()
CHAT = os.environ["CHAT_ID"].strip()
STATE = "last_health_hour.txt"

P = "https" + chr(58) + chr(47) + chr(47)
TG = P + "api" + chr(46) + "telegram" + chr(46) + "org" + chr(47) + "bot"
WLX = P + "api" + chr(46) + "wallex" + chr(46) + "ir"
XT = P + "sapi" + chr(46) + "xt" + chr(46) + "com"
HDR = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

def to_float(val):
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0

def tg(msg):
    r = requests.post(TG + TOKEN + "/sendMessage", json={"chat_id": CHAT, "text": msg, "parse_mode": "HTML"}, timeout=15)
    r.raise_for_status()

def get_json(url, name, relay=False):
    urls = [url]
    if relay:
        e = quote(url, safe="")
        urls += [
            P + "api" + chr(46) + "allorigins" + chr(46) + "win/raw?url=" + e,
            P + "corsproxy" + chr(46) + "io/?" + e
        ]
    err = ""
    for u in urls:
        try:
            r = requests.get(u, headers=HDR, timeout=20)
            if r.status_code == 200 and r.text.strip().startswith("{"):
                return json.loads(r.text)
            err = f"HTTP {r.status_code}"
        except Exception as ex:
            err = str(ex)
    raise RuntimeError(f"{name}: {err}")

def run():
    now = datetime.now(ZoneInfo("Asia/Tehran"))
    try:
        w_raw = get_json(WLX + "/v1/markets", "Wallex", True).get("result", {}).get("symbols", {})
        wlx = {}
        for k, v in w_raw.items():
            if v.get("quoteAsset") == "USDT":
                stats = v.get("stats", {})
                bp = to_float(stats.get("bidPrice"))
                ap = to_float(stats.get("askPrice"))
                if bp > 0 or ap > 0:
                    wlx[v["baseAsset"].upper()] = (k, bp, ap)

        xt_t = {}
        for i in get_json(XT + "/v4/public/ticker/book", "XT").get("result", []):
            s = i.get("s", "")
            ap = to_float(i.get("ap"))
            bp = to_float(i.get("bp"))
            if s.endswith("_usdt") and (ap > 0 or bp > 0):
                xt_t[s[:-5].upper()] = (s, ap, bp)

        xt_w = {}
        for i in get_json(XT + "/v4/public/wallet/support/currency", "XT_W").get("result", []):
            cs = [c for c in i.get("supportChains", []) if c.get("withdrawEnabled") and c.get("withdrawFeeAmount") is not None]
            if cs:
                best = min(cs, key=lambda x: to_float(x["withdrawFeeAmount"]))
                xt_w[i["currency"].upper()] = (best["chain"], to_float(best["withdrawFeeAmount"]), to_float(best.get("withdrawMinAmount")))
    except Exception as e:
        tg(f"⚠️ <b>خطا در ربات آربیتراژ ({now.strftime('%H:%M')}):</b>\n<code>{e}</code>")
        raise

    common = set(wlx) & set(xt_t) & set(xt_w)
    opps = []

    for c in common:
        w_sym, w_bid, w_ask = wlx[c]
        x_sym, x_ask, x_bid = xt_t[c]
        chain, w_fee, w_min = xt_w[c]

        # مسیر ۱: خرید از XT -> فروش در والکس
        if x_ask > 0 and w_bid > x_ask * 1.025:
            try:
                asks = get_json(f"{XT}/v4/public/depth?symbol={x_sym}&limit=20", c).get("result", {}).get("asks", [])
                rem, coins = CAPITAL, 0.0
                for p, q in asks:
                    p, q = to_float(p), to_float(q)
                    if p <= 0 or q <= 0: continue
                    if rem <= p * q: coins += rem / p; rem = 0; break
                    coins += q; rem -= p * q
                if rem == 0 and coins > 0:
                    net_c = coins * (1 - XT_FEE)
                    if net_c > w_min:
                        arr = net_c - w_fee
                        if arr > 0:
                            bids = get_json(f"{WLX}/v1/depth?symbol={w_sym}", c, True).get("result", {}).get("bid", [])
                            rem_c, gross = arr, 0.0
                            for o in bids:
                                p, q = to_float(o.get("price")), to_float(o.get("quantity"))
                                if p <= 0 or q <= 0: continue
                                if rem_c <= q: gross += rem_c * p; rem_c = 0; break
                                gross += q * p; rem_c -= q
                            if rem_c == 0:
                                final = gross * (1 - WLX_FEE)
                                prof = final - CAPITAL
                                if prof >= MIN_PROFIT:
                                    opps.append((prof, c, "XT ➡️ والکس", chain, CAPITAL / coins, net_c, w_fee, arr, gross / arr, final))
            except Exception:
                pass

        # مسیر ۲: خرید از والکس -> فروش در XT
        if w_ask > 0 and x_bid > w_ask * 1.025:
            try:
                asks = get_json(f"{WLX}/v1/depth?symbol={w_sym}", c, True).get("result", {}).get("ask", [])
                rem, coins = CAPITAL, 0.0
                for o in asks:
                    p, q = to_float(o.get("price")), to_float(o.get("quantity"))
                    if p <= 0 or q <= 0: continue
                    if rem <= p * q: coins += rem / p; rem = 0; break
                    coins += q; rem -= p * q
                if rem == 0 and coins > 0:
                    net_c = coins * (1 - WLX_FEE)
                    if net_c > w_min:
                        arr = net_c - w_fee
                        if arr > 0:
                            bids = get_json(f"{XT}/v4/public/depth?symbol={x_sym}&limit=20", c).get("result", {}).get("bids", [])
                            rem_c, gross = arr, 0.0
                            for p, q in bids:
                                p, q = to_float(p), to_float(q)
                                if p <= 0 or q <= 0: continue
                                if rem_c <= q: gross += rem_c * p; rem_c = 0; break
                                gross += q * p; rem_c -= q
                            if rem_c == 0:
                                final = gross * (1 - XT_FEE)
                                prof = final - CAPITAL
                                if prof >= MIN_PROFIT:
                                    opps.append((prof, c, "والکس ➡️ XT", chain, CAPITAL / coins, net_c, w_fee, arr, gross / arr, final))
            except Exception:
                pass

    opps.sort(reverse=True)
    for prof, c, direction, ch, buy_p, net_c, fee, arr, sell_p, final in opps:
        tg(
            f"🚨 <b>فرصت آربیتراژ ({c}) | {direction}</b>\n"
            f"💵 سرمایه: {CAPITAL:.0f}$ ➡️ <b>دریافتی نهایی: {final:.2f}$</b>\n"
            f"✅ <b>سود خالص: +{prof:.2f}$</b>\n"
            f"🔹 قیمت خرید: <code>{buy_p:.6g}</code> ({net_c:.4f} {c})\n"
            f"🔹 شبکه: {ch} (کارمزد انتقال: {fee} {c})\n"
            f"🔹 قیمت فروش: <code>{sell_p:.6g}</code>"
        )

    h_key = now.strftime("%Y-%m-%d-%H")
    last = open(STATE).read().strip() if os.path.exists(STATE) else ""
    if last != h_key:
        open(STATE, "w").write(h_key)
        tg(
            f"🟢 <b>گزارش سلامت ساعتی ربات آربیتراژ (سالمم!)</b>\n"
            f"✅ اسکن دوطرفه XT و والکس فعال است.\n"
            f"🪙 ارزهای مشترک: <b>{len(common)}</b> | فرصت‌ها: <b>{len(opps)}</b>\n"
            f"🕒 ساعت تهران: <b>{now.strftime('%H:%M')}</b>"
        )

if __name__ == "__main__":
    run()
