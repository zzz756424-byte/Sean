"""Build a TWSE end-of-day watchlist summary for LINE."""

import datetime as dt
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Bar:
    date: dt.date
    high: float
    low: float
    close: float
    volume: int


def parse_bars(rows):
    for row in rows:
        if len(row) < 7 or any(row[index].strip() == "--" for index in (4, 5, 6)):
            continue
        year, month, day = map(int, row[0].split("/"))
        volume = int(row[1].replace(",", ""))
        high, low, close = (float(row[index].replace(",", "")) for index in (4, 5, 6))
        if volume > 0 and 0 < low <= close <= high:
            yield Bar(dt.date(year + 1911, month, day), high, low, close, volume)


def fetch_history(symbol, through):
    bars = {}
    month = through.replace(day=1)
    for _ in range(5):
        params = urlencode({"response": "json", "stockNo": symbol, "date": month.strftime("%Y%m%d")})
        request = Request(f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?{params}",
                          headers={"User-Agent": "StockSeeker"})
        with urlopen(request, timeout=20) as response:
            payload = json.load(response)
        status = payload.get("stat")
        if status == "OK":
            for bar in parse_bars(payload["data"]):
                if bar.date <= through:
                    bars[bar.date] = bar
        elif status != "很抱歉，沒有符合條件的資料!":
            raise ValueError("證交所未回傳可用行情")
        if len(bars) >= 61:
            break
        month = (month - dt.timedelta(days=1)).replace(day=1)
    return sorted(bars.values(), key=lambda bar: bar.date)


def format_stock(symbol, bars, through):
    current = bars[-1]
    close_label = "昨日收盤" if current.date == through else "最近交易日收盤"
    close = f"{symbol}｜{close_label} {current.close:,.2f}（{current.date:%Y/%m/%d}）"
    if len(bars) < 61:
        return f"{close}\n有效行情 {len(bars)} 筆，需至少 61 筆才能產生完整觀察。"
    prior = bars[:-1]
    recent = prior[-20:]
    previous = prior[-1]
    average = mean(bar.close for bar in bars[-20:])
    previous_average = mean(bar.close for bar in recent)
    volume_ratio = current.volume / mean(bar.volume for bar in recent)
    change = current.close / previous.close - 1

    higher = sorted({bar.high for bar in recent if bar.high > current.close})
    pressure = higher[0] if higher else None
    major = sorted({bar.high for bar in prior[-60:] if bar.high > (pressure or current.close)})[-3:]
    recent_high = max(bars[-20:], key=lambda bar: (bar.high, bar.date))
    defense = min(bar.low for bar in prior[-5:]), min(bar.low for bar in prior[-10:])
    floor = min(bar.low for bar in recent)

    def zone(low, high):
        return f"{low:,.2f}～{high:,.2f}" if low < high else f"{low:,.2f}"

    signals = []
    if previous.close <= previous_average and current.close > average:
        signals.append("站上 20 日均線")
    elif previous.close >= previous_average and current.close < average:
        signals.append("跌破 20 日均線")
    if volume_ratio >= 1.5:
        signals.append("量比達 1.5 倍")
    major_text = zone(major[0], major[-1]) if major else "歷史窗口內無更高參考價"
    pressure_text = f"{pressure:,.2f}" if pressure is not None else "近 20 日無更高參考價"
    defense_text = zone(*sorted(defense)) + ("（收盤已跌破）" if current.close < min(defense) else "")
    floor_text = f"{floor:,.2f}" + ("（收盤已跌破）" if current.close < floor else "")
    return "\n".join([
        f"{close}｜{change:+.2%}",
        f"20 日均線 {average:,.2f}｜量比 {volume_ratio:.2f} 倍",
        f"主要停利區（歷史高價區） {major_text}",
        f"第一壓力（近 20 日最近的上方高價） {pressure_text}",
        f"近期高點（近 20 日） {recent_high.high:,.2f}（{recent_high.date:%m/%d}）",
        f"防守區（前 5、10 日低點） {defense_text}",
        f"最後防線（前 20 日低點） {floor_text}",
        "觀察標記：" + ("、".join(signals) or "無新標記"),
    ])


def main():
    watchlist = os.environ.get("STOCK_SYMBOLS", "").strip() or "0050"
    symbols = list(dict.fromkeys(watchlist.replace(",", " ").upper().split()))
    if not symbols or len(symbols) > 10 or any(not re.fullmatch(r"[0-9]{4,6}[A-Z]?", symbol) for symbol in symbols):
        raise SystemExit("STOCK_SYMBOLS 請填入最多 10 個上市代碼，以空白或逗號分隔。")
    today = dt.datetime.now(ZoneInfo("Asia/Taipei")).date()
    through = today - dt.timedelta(days=1)
    sections = []
    missing = []
    for symbol in symbols:
        try:
            bars = fetch_history(symbol, through)
        except (OSError, ValueError, KeyError) as exc:
            print(f"{symbol} 行情讀取失敗：{exc}", file=sys.stderr)
            raise SystemExit(1) from None
        if bars:
            sections.append(format_stock(symbol, bars, through))
        else:
            missing.append(symbol)
    if not sections:
        print(f"截至 {through} 無自選清單的成交資料，略過推播。")
        return
    if missing:
        sections.append("查無成交資料：" + "、".join(missing))
    message = f"台股早報｜{today}\n歷史價位以未還原日行情計算，供觀察。\n\n" + "\n\n".join(sections)
    print(message)
    if output := os.environ.get("LINE_ALERTS_FILE"):
        Path(output).write_text(message + "\n", encoding="utf-8")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"report_date={today}\n")


if __name__ == "__main__":
    main()
