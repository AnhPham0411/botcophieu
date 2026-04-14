"""
VN Stock Bot — Telegram thuần (polling)
Nguồn: CafeF · VnExpress · FireAnt · Vietstock
Lọc: RSI/MACD · Volume đột biến · Breakout · Dự báo báo chí

Cài đặt:
    pip install requests beautifulsoup4 pandas ta python-telegram-bot

Chạy:
    export TELEGRAM_TOKEN="your_token"
    python bot.py
"""

import os, re, time, logging, asyncio
from datetime import datetime
from dataclasses import dataclass, field
from typing import Optional

import requests
import pandas as pd
from bs4 import BeautifulSoup
import ta

from telegram import Update, BotCommand
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    ContextTypes, filters
)

# ─────────────────────────────────────────────
# CẤU HÌNH — chỉnh tại đây
# ─────────────────────────────────────────────
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "YOUR_BOT_TOKEN")

# Tiêu chí kỹ thuật
MIN_RSI          = 35    # RSI thấp hơn → quá bán, thận trọng
MAX_RSI          = 72    # RSI cao hơn → quá mua, tránh mua đuổi
MIN_VOL_RATIO    = 1.4   # Volume hiện tại / TB 20 phiên
MIN_SCORE        = 55    # Điểm tổng hợp để lọt vào tín hiệu (0–100)
TOP_N            = 8     # Tối đa bao nhiêu mã gửi mỗi lần quét

# Watchlist mặc định (kết hợp với mã tìm được từ báo)
DEFAULT_WATCHLIST = [
    "VNM","VHM","VIC","HPG","MSN","TCB","VPB","MBB","ACB",
    "STB","CTG","BID","GAS","PLX","FPT","MWG","PNJ","DGC",
    "GVR","VRE","BCM","VND","SSI","HDB","EIB","TPB","OCB",
    "KDH","NLG","PDR","DIG","AGG","CEO","CII","LDG",
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
log = logging.getLogger(__name__)

# ─────────────────────────────────────────────
# DATA MODEL
# ─────────────────────────────────────────────
@dataclass
class Signal:
    symbol: str
    price: float
    rsi: float
    macd_signal: str       # BUY | SELL | NEUTRAL
    volume_ratio: float
    breakout: bool
    above_ma20: bool
    score: int
    target: float
    stop: float
    reasons: list[str] = field(default_factory=list)
    press_articles: list[dict] = field(default_factory=list)


# ─────────────────────────────────────────────
# SCRAPERS
# ─────────────────────────────────────────────
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/122 Safari/537.36"
    ),
    "Accept-Language": "vi-VN,vi;q=0.9",
}

# Từ viết tắt phổ biến KHÔNG phải mã CK
NOT_SYMBOL = {
    "CEO","CFO","CPI","GDP","USD","VND","VNĐ","IPO","ETF","AGM",
    "NĐT","ROE","EPS","P/E","KQKD","HNX","HSX","VGT","TTCK",
    "QUY","NAV","SHS","HNX","VNI","MBS","BSC","SSI","KIS",
    "VCI","FTS","APS","BSI","CTS","VIX","ORS","TVS","TPS",
}


def _find_symbols(text: str) -> list[str]:
    """Tìm mã CK 3-4 chữ hoa trong văn bản."""
    found = re.findall(r"\b([A-Z]{3,4})\b", text)
    return [s for s in found if s not in NOT_SYMBOL]


class CafeFScraper:
    URLS = [
        "https://cafef.vn/chung-khoan/phan-tich-ky-thuat.chn",
        "https://cafef.vn/chung-khoan/tin-thi-truong-chung-khoan.chn",
        "https://cafef.vn/chung-khoan/co-phieu-khuyen-nghi.chn",
    ]

    def fetch(self, limit=25) -> list[dict]:
        arts = []
        for url in self.URLS:
            try:
                r = requests.get(url, headers=HEADERS, timeout=12)
                soup = BeautifulSoup(r.text, "lxml")
                items = (
                    soup.select(".list-news-category .item") or
                    soup.select(".listcate .item") or
                    soup.select("article.item-news") or
                    soup.select(".knswli")
                )
                for it in items[:limit]:
                    a = it.find("a", href=True)
                    if not a: continue
                    title = a.get_text(strip=True)
                    href = a["href"]
                    if not href.startswith("http"):
                        href = "https://cafef.vn" + href
                    arts.append({"title": title, "url": href, "source": "CafeF"})
            except Exception as e:
                log.warning(f"CafeF ({url}): {e}")
        return arts


class VnExpressScraper:
    URL = "https://vnexpress.net/kinh-doanh/chung-khoan"

    def fetch(self, limit=15) -> list[dict]:
        arts = []
        try:
            r = requests.get(self.URL, headers=HEADERS, timeout=12)
            soup = BeautifulSoup(r.text, "lxml")
            items = soup.select(".item-news .title-news a")
            for a in items[:limit]:
                title = a.get_text(strip=True)
                href = a.get("href", "")
                if href and title:
                    arts.append({"title": title, "url": href, "source": "VnExpress"})
        except Exception as e:
            log.warning(f"VnExpress: {e}")
        return arts


class VietstockScraper:
    URL = "https://vietstock.vn/chung-khoan/tin-tuc-chung-khoan.htm"

    def fetch(self, limit=15) -> list[dict]:
        arts = []
        try:
            r = requests.get(self.URL, headers=HEADERS, timeout=12)
            soup = BeautifulSoup(r.text, "lxml")
            items = (
                soup.select(".news-list .news-item a") or
                soup.select(".post-item h3 a") or
                soup.select("article.post a[title]")
            )
            for a in items[:limit]:
                title = a.get("title") or a.get_text(strip=True)
                href = a.get("href", "")
                if not href.startswith("http"):
                    href = "https://vietstock.vn" + href
                if title and href:
                    arts.append({"title": title, "url": href, "source": "Vietstock"})
        except Exception as e:
            log.warning(f"Vietstock: {e}")
        return arts


def scrape_article_body(url: str) -> str:
    """Tải nội dung bài báo, trả về 4000 ký tự đầu."""
    try:
        r = requests.get(url, headers=HEADERS, timeout=10)
        soup = BeautifulSoup(r.text, "lxml")
        div = (
            soup.find("div", class_="detail-content") or
            soup.find("div", class_="article-body") or
            soup.find("div", attrs={"id": "mainDetail"}) or
            soup.find("article")
        )
        return div.get_text()[:4000] if div else ""
    except Exception:
        return ""


def collect_press_signals(status_cb=None) -> dict[str, list[dict]]:
    """
    Cào cả 3 nguồn, trích mã CK từ tiêu đề + nội dung.
    Trả về {symbol: [article, ...]}
    """
    all_articles: list[dict] = []
    scrapers = [CafeFScraper(), VnExpressScraper(), VietstockScraper()]
    names    = ["CafeF", "VnExpress", "Vietstock"]

    for scraper, name in zip(scrapers, names):
        if status_cb: status_cb(f"⏳ Đang cào {name}…")
        arts = scraper.fetch()
        log.info(f"{name}: {len(arts)} bài")
        all_articles.extend(arts)

    sym_map: dict[str, list[dict]] = {}
    for art in all_articles:
        syms = _find_symbols(art["title"])
        # Thử đọc thêm body nếu tiêu đề không có mã nào
        if not syms:
            body = scrape_article_body(art["url"])
            syms = _find_symbols(body)
            time.sleep(0.3)
        for s in syms:
            sym_map.setdefault(s, []).append(art)

    log.info(f"Tổng mã được báo chí đề cập: {list(sym_map.keys())}")
    return sym_map


# ─────────────────────────────────────────────
# MARKET DATA
# ─────────────────────────────────────────────
class MarketData:
    """Lấy OHLCV từ FireAnt (miễn phí) với fallback TCBS."""

    FA_URL  = "https://restv2.fireant.vn/symbols/{sym}/historical-quotes"
    TCBS_URL = "https://apipubaws.tcbs.com.vn/stock-insight/v1/stock/bars-long-term"

    def ohlcv(self, sym: str, days: int = 60) -> Optional[pd.DataFrame]:
        df = self._fireant(sym, days) or self._tcbs(sym, days)
        return df

    def _fireant(self, sym: str, days: int) -> Optional[pd.DataFrame]:
        try:
            start = (pd.Timestamp.now() - pd.Timedelta(days=days)).strftime("%Y-%m-%d")
            end   = pd.Timestamp.now().strftime("%Y-%m-%d")
            r = requests.get(
                self.FA_URL.format(sym=sym),
                headers={**HEADERS, "Authorization": "Bearer"},
                params={"startDate": start, "endDate": end, "offset": 0, "limit": days, "type": 1},
                timeout=10
            )
            if r.status_code != 200: return None
            data = r.json()
            if not data: return None
            df = pd.DataFrame(data)
            df = df.rename(columns={"date":"date","open":"open","high":"high",
                                    "low":"low","close":"close","volume":"volume"})
            df["date"] = pd.to_datetime(df["date"])
            return df.sort_values("date").reset_index(drop=True)
        except Exception as e:
            log.debug(f"FireAnt {sym}: {e}")
            return None

    def _tcbs(self, sym: str, days: int) -> Optional[pd.DataFrame]:
        try:
            r = requests.get(
                self.TCBS_URL,
                params={"ticker": sym, "type": "stock", "resolution": "D",
                        "countBack": days, "to": int(time.time())},
                headers=HEADERS, timeout=10
            )
            d = r.json()
            bars = d.get("data", [])
            if not bars: return None
            df = pd.DataFrame(bars)
            df = df.rename(columns={"tradingDate":"date","open":"open","high":"high",
                                    "low":"low","close":"close","volume":"volume"})
            df["date"] = pd.to_datetime(df["date"])
            return df.sort_values("date").reset_index(drop=True)
        except Exception as e:
            log.debug(f"TCBS {sym}: {e}")
            return None


# ─────────────────────────────────────────────
# TECHNICAL ANALYSIS
# ─────────────────────────────────────────────
def analyze(df: pd.DataFrame, sym: str) -> Optional[dict]:
    if df is None or len(df) < 26:
        return None
    try:
        close  = df["close"].astype(float)
        volume = df["volume"].astype(float)
        high   = df["high"].astype(float)

        # RSI 14
        rsi = ta.momentum.RSIIndicator(close=close, window=14).rsi().iloc[-1]

        # MACD crossover
        mi = ta.trend.MACD(close=close)
        m_now, m_prev = mi.macd().iloc[-1], mi.macd().iloc[-2]
        s_now, s_prev = mi.macd_signal().iloc[-1], mi.macd_signal().iloc[-2]
        if m_prev < s_prev and m_now > s_now:
            macd_sig = "BUY"
        elif m_prev > s_prev and m_now < s_now:
            macd_sig = "SELL"
        else:
            macd_sig = "NEUTRAL"

        # Volume ratio
        vol_avg = volume.rolling(20).mean().iloc[-1]
        vol_cur = volume.iloc[-1]
        vol_ratio = (vol_cur / vol_avg) if vol_avg > 0 else 1.0

        # Breakout: đóng cửa hôm nay > đỉnh 20 phiên trước
        high_20  = high.iloc[-21:-1].max()
        breakout = float(close.iloc[-1]) > float(high_20)

        # MA20
        ma20 = close.rolling(20).mean().iloc[-1]
        price = float(close.iloc[-1])

        return {
            "symbol": sym, "price": price,
            "rsi": round(float(rsi), 1),
            "macd_signal": macd_sig,
            "volume_ratio": round(float(vol_ratio), 2),
            "breakout": breakout,
            "above_ma20": price > float(ma20),
            "ma20": round(float(ma20), 0),
            "high_20": round(float(high_20), 0),
        }
    except Exception as e:
        log.debug(f"analyze {sym}: {e}")
        return None


# ─────────────────────────────────────────────
# SCREENER
# ─────────────────────────────────────────────
def score(tech: dict, press_arts: list[dict]) -> Optional[Signal]:
    s = 0
    reasons = []
    rsi = tech["rsi"]
    vol = tech["volume_ratio"]
    price = tech["price"]

    # RSI
    if MIN_RSI <= rsi <= MAX_RSI:
        s += 20; reasons.append(f"RSI {rsi:.0f} — vùng tốt ({MIN_RSI}–{MAX_RSI})")
    elif rsi < MIN_RSI:
        s += 8;  reasons.append(f"RSI {rsi:.0f} — vùng quá bán (thận trọng)")

    # MACD
    if tech["macd_signal"] == "BUY":
        s += 25; reasons.append("MACD cắt lên Signal ✓")
    elif tech["macd_signal"] == "NEUTRAL":
        s += 8

    # Volume
    if vol >= MIN_VOL_RATIO:
        s += 20; reasons.append(f"Khối lượng x{vol:.1f} so với TB 20 phiên 🔥")
    elif vol >= 1.2:
        s += 10; reasons.append(f"Khối lượng tăng nhẹ x{vol:.1f}")

    # Breakout
    if tech["breakout"]:
        s += 20; reasons.append(f"Phá đỉnh 20 phiên ({tech['high_20']:,.0f}) 🚀")

    # MA20
    if tech["above_ma20"]:
        s += 10; reasons.append(f"Giá trên MA20 ({tech['ma20']:,.0f})")

    # Báo chí
    if press_arts:
        s += 5
        sources = list({a["source"] for a in press_arts})
        reasons.append("Được đề cập: " + ", ".join(sources))

    if s < MIN_SCORE:
        return None

    return Signal(
        symbol=tech["symbol"], price=price,
        rsi=rsi, macd_signal=tech["macd_signal"],
        volume_ratio=vol, breakout=tech["breakout"],
        above_ma20=tech["above_ma20"],
        score=s,
        target=round(price * 1.08, 0),
        stop=round(price * 0.95, 0),
        reasons=reasons,
        press_articles=press_arts[:3],
    )


# ─────────────────────────────────────────────
# FORMATTER
# ─────────────────────────────────────────────
def fmt_signal(sig: Signal, rank: int) -> str:
    dots = min(sig.score // 20, 5)
    bar  = "🟢" * dots + "⬜" * (5 - dots)
    pct_target = round((sig.target / sig.price - 1) * 100, 1)
    pct_stop   = round((sig.stop   / sig.price - 1) * 100, 1)

    lines = [
        f"━━━━━━━━━━━━━━━━━━━━━━━━",
        f"#{rank} 📊 <b>{sig.symbol}</b>  {bar}  {sig.score}/100",
        f"━━━━━━━━━━━━━━━━━━━━━━━━",
        f"💵 Giá hiện tại:  <b>{sig.price:>10,.0f} đ</b>",
        f"🎯 Target:        <b>{sig.target:>10,.0f} đ</b>  (+{pct_target}%)",
        f"🛑 Stop loss:     <b>{sig.stop:>10,.0f} đ</b>  ({pct_stop}%)",
        f"",
        f"📈 RSI: <b>{sig.rsi:.0f}</b>   MACD: <b>{sig.macd_signal}</b>   Vol: <b>x{sig.volume_ratio:.1f}</b>",
        f"{'🚀 <b>BREAKOUT phá đỉnh 20 phiên!</b>' if sig.breakout else ''}",
        f"",
        f"<b>Lý do chọn:</b>",
    ]
    for r in sig.reasons:
        lines.append(f"  • {r}")

    if sig.press_articles:
        lines.append("")
        lines.append("📰 <b>Báo đề cập:</b>")
        for art in sig.press_articles:
            short = art["title"][:55] + ("…" if len(art["title"]) > 55 else "")
            lines.append(f'  [{art["source"]}] <a href="{art["url"]}">{short}</a>')

    return "\n".join(l for l in lines if l is not None)


def fmt_header(n: int, scan_type: str) -> str:
    now = datetime.now().strftime("%H:%M  %d/%m/%Y")
    return (
        f"🔔 <b>VN Stock Bot</b> — {scan_type}\n"
        f"⏰ {now}\n"
        f"{'✅ Tìm được ' + str(n) + ' mã đạt điều kiện' if n else '📭 Không có mã nào đạt tiêu chí lúc này'}"
    )


def fmt_footer() -> str:
    return (
        "\n⚠️ <i>Chỉ mang tính tham khảo. "
        "Không phải tư vấn đầu tư. "
        "Tự chịu trách nhiệm khi giao dịch.</i>"
    )


# ─────────────────────────────────────────────
# CORE PIPELINE
# ─────────────────────────────────────────────
market = MarketData()


async def run_scan(
    symbols: list[str],
    press_map: dict[str, list[dict]],
    send_fn,          # async fn(text)
    scan_label: str,
):
    signals = []
    total = len(symbols)
    for i, sym in enumerate(symbols, 1):
        df = market.ohlcv(sym)
        tech = analyze(df, sym)
        if not tech:
            continue
        sig = score(tech, press_map.get(sym, []))
        if sig:
            signals.append(sig)
        await asyncio.sleep(0.2)

    signals.sort(key=lambda s: s.score, reverse=True)
    top = signals[:TOP_N]

    await send_fn(fmt_header(len(top), scan_label))

    if top:
        for rank, sig in enumerate(top, 1):
            await send_fn(fmt_signal(sig, rank))
            await asyncio.sleep(0.8)
        await send_fn(fmt_footer())
    return top


# ─────────────────────────────────────────────
# TELEGRAM HANDLERS
# ─────────────────────────────────────────────
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Chào mừng đến với <b>VN Stock Bot</b>!\n\n"
        "Các lệnh:\n"
        "  /scan — Quét toàn thị trường (watchlist + báo chí)\n"
        "  /check HPG VNM — Kiểm tra nhanh 1–5 mã cụ thể\n"
        "  /press — Xem mã nào đang được báo chí đề cập\n"
        "  /help — Hướng dẫn sử dụng\n\n"
        "⏱ Lệnh /scan mất ~2–3 phút do cào dữ liệu.",
        parse_mode="HTML"
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 <b>Hướng dẫn VN Stock Bot</b>\n\n"
        "<b>/scan</b>\n"
        "Quét toàn bộ watchlist + mã từ báo chí.\n"
        "Lọc theo: RSI, MACD crossover, Volume đột biến, Breakout.\n\n"
        "<b>/check [MÃ1] [MÃ2] ...</b>\n"
        "Phân tích nhanh tối đa 10 mã bạn chỉ định.\n"
        "VD: /check HPG VNM FPT\n\n"
        "<b>/press</b>\n"
        "Chỉ cào báo chí (CafeF, VnExpress, Vietstock) và liệt kê\n"
        "mã nào đang được đề cập nhiều nhất.\n\n"
        "<b>Điểm tổng hợp (0–100):</b>\n"
        f"  RSI {MIN_RSI}–{MAX_RSI}       → +20đ\n"
        f"  MACD cắt lên     → +25đ\n"
        f"  Volume x{MIN_VOL_RATIO}+     → +20đ\n"
        f"  Breakout 20p    → +20đ\n"
        f"  Giá > MA20      → +10đ\n"
        f"  Báo chí đề cập  → +5đ\n"
        f"  Ngưỡng vào tiền → ≥{MIN_SCORE}đ",
        parse_mode="HTML"
    )


async def cmd_scan(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text(
        "⏳ Bắt đầu quét… (cào 3 nguồn báo + phân tích kỹ thuật)\n"
        "Mất khoảng 2–3 phút, vui lòng chờ."
    )

    async def send(text):
        await ctx.bot.send_message(
            chat_id=update.effective_chat.id,
            text=text, parse_mode="HTML",
            disable_web_page_preview=True
        )

    # 1. Thu thập báo chí
    await msg.edit_text("⏳ Đang cào CafeF, VnExpress, Vietstock…")
    loop = asyncio.get_event_loop()
    press_map = await loop.run_in_executor(None, collect_press_signals)

    # 2. Ghép danh sách
    all_syms = list(set(DEFAULT_WATCHLIST) | set(press_map.keys()))
    await msg.edit_text(f"⏳ Phân tích kỹ thuật {len(all_syms)} mã…")

    # 3. Chạy scan
    top = await run_scan(all_syms, press_map, send, "Quét toàn thị trường")
    await msg.delete()


async def cmd_check(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    args = [a.upper() for a in ctx.args if re.match(r"^[A-Z]{3,4}$", a.upper())]
    if not args:
        await update.message.reply_text(
            "❌ Vui lòng nhập mã cổ phiếu.\nVD: /check HPG VNM FPT"
        )
        return
    args = args[:10]

    await update.message.reply_text(f"⏳ Đang kiểm tra {', '.join(args)}…")

    async def send(text):
        await ctx.bot.send_message(
            chat_id=update.effective_chat.id,
            text=text, parse_mode="HTML",
            disable_web_page_preview=True
        )

    # Thu thập báo chí nhanh để bổ sung context
    loop = asyncio.get_event_loop()
    press_map = await loop.run_in_executor(None, collect_press_signals)

    await run_scan(args, press_map, send, f"Kiểm tra: {' · '.join(args)}")


async def cmd_press(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text("⏳ Đang cào báo chí…")

    loop = asyncio.get_event_loop()
    press_map = await loop.run_in_executor(None, collect_press_signals)

    if not press_map:
        await msg.edit_text("📭 Không tìm thấy mã nào trong báo chí lúc này.")
        return

    # Sắp xếp theo số bài đề cập
    ranked = sorted(press_map.items(), key=lambda x: len(x[1]), reverse=True)
    lines = ["📰 <b>Mã cổ phiếu được báo chí đề cập</b>\n"]
    for sym, arts in ranked[:20]:
        sources = list({a["source"] for a in arts})
        lines.append(f"  <b>{sym}</b> — {len(arts)} bài [{', '.join(sources)}]")

    lines.append(f"\n⏰ {datetime.now().strftime('%H:%M %d/%m/%Y')}")
    lines.append("\nDùng <b>/check MÃ</b> để phân tích kỹ thuật ngay.")

    await msg.edit_text("\n".join(lines), parse_mode="HTML")


async def unknown_msg(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").upper().strip()
    # Nếu nhắn thẳng mã CK
    syms = _find_symbols(text)
    valid = [s for s in syms if len(s) in (3, 4)]
    if valid:
        ctx.args = valid
        await cmd_check(update, ctx)
    else:
        await update.message.reply_text(
            "Dùng /scan để quét toàn thị trường\n"
            "hoặc /check HPG VNM để kiểm tra mã cụ thể."
        )


# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def main():
    if TELEGRAM_TOKEN == "YOUR_BOT_TOKEN":
        print("❌ Chưa cấu hình TELEGRAM_TOKEN.")
        print("   export TELEGRAM_TOKEN='your_token'")
        return

    app = Application.builder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start",  cmd_start))
    app.add_handler(CommandHandler("help",   cmd_help))
    app.add_handler(CommandHandler("scan",   cmd_scan))
    app.add_handler(CommandHandler("check",  cmd_check))
    app.add_handler(CommandHandler("press",  cmd_press))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, unknown_msg))

    print("🤖 VN Stock Bot đang chạy…  Ctrl+C để dừng.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
