from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import warnings
import pandas as pd
import streamlit as st
import yfinance as yf

warnings.filterwarnings("ignore")

st.set_page_config(page_title="Combined Stock Scanner", layout="wide")
st.title("📈 कंबाइंड स्टॉक स्कैनर (वॉल्यूम स्पाइक + इनसाइड बार्स)")
st.caption("यह सिर्फ़ शैक्षणिक/रिसर्च टूल है, निवेश सलाह नहीं।")

# ---------------- साइडबार सेटिंग्स ----------------
st.sidebar.header("⚙️ स्कैनर सेटिंग्स")

st.sidebar.subheader("1. स्पाइक कैंडल (मदर बार)")
SUFFIX = st.sidebar.selectbox("एक्सचेंज", [".NS", ".BO"], index=0)
LOOKBACK_BARS = st.sidebar.number_input("आख़िरी कितने दिनों में स्पाइक देखें", 1, 30, 10)
BASE_DAYS = st.sidebar.number_input("Neglected बेसलाइन दिन", 20, 120, 60)
VOL_MULTIPLE = st.sidebar.number_input("वॉल्यूम गुना (Baseline Avg का)", 1.5, 10.0, 3.0, step=0.5)
LOOKBACK_HIGH = st.sidebar.number_input("कितने दिनों का हाई वॉल्यूम", 30, 252, 126)
MAX_BASE_RANGE = st.sidebar.slider("अधिकतम बेस प्राइस रेंज (%)", 10, 100, 50) / 100.0
MIN_PRICE_MOVE = st.sidebar.number_input("स्पाइक दिन न्यूनतम तेजी (%)", 1.0, 20.0, 3.0, step=0.5)
CLOSE_POS_MIN = st.sidebar.slider("क्लोज़ पोज़िशन (0.5 = ऊपरी आधा)", 0.1, 1.0, 0.5, step=0.1)

st.sidebar.subheader("2. इनसाइड बार्स और ट्रेंड")
MIN_INSIDE_BARS = st.sidebar.number_input("न्यूनतम इनसाइड बार्स", 1, 10, 2)
NESTED = st.sidebar.checkbox("Nested (हर बार पिछली बार के अंदर हो)", value=False)
REQUIRE_SHRINKING = st.sidebar.checkbox("Shrinking (रेंज छोटी होती जाए)", value=False)
ONLY_ACTIVE = st.sidebar.checkbox("सिर्फ़ एक्टिव (आज भी मदर बार के अंदर)", value=True)
EMA_PERIOD = st.sidebar.number_input("EMA पीरियड", 10, 200, 50)
REQUIRE_ABOVE_EMA = st.sidebar.checkbox("भाव EMA के ऊपर हो", value=True)
EMA_RISING = st.sidebar.checkbox("EMA ऊपर चढ़ रही हो", value=False)

st.sidebar.subheader("3. जोखिम प्रबंधन (Risk)")
STOP_MODE = st.sidebar.selectbox("स्टॉप-लॉस मोड", ["mother", "inside"])
CAPITAL = st.sidebar.number_input("कुल पूँजी (₹)", 10000, 10000000, 500000, step=50000)
RISK_PER_TRADE_PCT = st.sidebar.number_input("प्रति ट्रेड जोखिम (%)", 0.5, 5.0, 1.0, step=0.5)

# ---------------- सिंबल पार्सर और डिफ़ॉल्ट लिस्ट ----------------
def parse_symbols(raw_text: str) -> list[str]:
    names = []
    for x in raw_text.replace(",", " ").split():
        x = x.strip().upper().replace("NSE:", "").replace("BSE:", "")
        if x.endswith(".NS") or x.endswith(".BO"):
            x = x.rsplit(".", 1)[0]
        names.append(x)
    skip = {"SYMBOL", "SYMBOLS", "TICKER", "TICKERS", ""}
    seen, clean = set(), []
    for n in names:
        if n not in skip and n not in seen:
            seen.add(n)
            clean.append(n)
    return clean

def load_repo_symbols() -> list[str]:
    for fname in ["symbols.txt", "symbols.csv"]:
        if os.path.exists(fname):
            with open(fname, "r", encoding="utf-8-sig") as f:
                return parse_symbols(f.read())
    return ["RELIANCE", "TCS", "INFY", "HDFCBANK", "SBIN"]

st.subheader("🔍 स्टॉक्स की लिस्ट चुनें")
source_option = st.radio(
    "कहाँ से स्टॉक्स स्कैन करने हैं?",
    ["मेरी सेव की हुई लिस्ट (GitHub symbols.txt)", "कस्टम लिस्ट (नई फ़ाइल अपलोड या टाइप करें)"],
    horizontal=True
)

symbols = []
if source_option == "मेरी सेव की हुई लिस्ट (GitHub symbols.txt)":
    symbols = load_repo_symbols()
    st.success(f"✅ आपकी सेव की हुई लिस्ट से कुल **{len(symbols)} स्टॉक्स** लोड हो गए हैं।")
else:
    col1, col2 = st.columns(2)
    with col1:
        uploaded_file = st.file_uploader("Symbols की .txt या .csv फ़ाइल अपलोड करें", type=["txt", "csv"])
    with col2:
        manual_symbols = st.text_area("स्टॉक के नाम लिखें", value="RELIANCE, TCS, INFY, HDFCBANK, SBIN")
    raw_text = manual_symbols
    if uploaded_file is not None:
        raw_text += " " + uploaded_file.getvalue().decode("utf-8-sig")
    symbols = parse_symbols(raw_text)

# ---------------- डेटा और एनालिसिस लॉजिक ----------------
@st.cache_data(ttl=3600)
def load_data(symbol: str, suffix: str) -> pd.DataFrame | None:
    df = yf.download(symbol + suffix, period="2y", interval="1d", auto_adjust=False, progress=False)
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna(subset=["Open", "High", "Low", "Close", "Volume"])

def spike_metrics(df: pd.DataFrame, i: int) -> dict | None:
    if i < max(LOOKBACK_HIGH, BASE_DAYS) or i < 1:
        return None
    vol = df["Volume"]
    history = vol.iloc[i - LOOKBACK_HIGH: i]
    base = df.iloc[i - BASE_DAYS: i]

    base_avg = base["Volume"].mean()
    if base_avg <= 0 or vol.iloc[i] <= history.max():
        return None
    ratio = vol.iloc[i] / base_avg
    if ratio < VOL_MULTIPLE:
        return None

    base_low = base["Low"].min()
    if base_low <= 0 or (base["High"].max() - base_low) / base_low > MAX_BASE_RANGE:
        return None

    row = df.iloc[i]
    move = (row["Close"] / df["Close"].iloc[i - 1] - 1) * 100
    if move < MIN_PRICE_MOVE:
        return None

    rng = row["High"] - row["Low"]
    if rng <= 0 or (row["Close"] - row["Low"]) / rng < CLOSE_POS_MIN:
        return None

    return {
        "vol_x_avg": float(ratio),
        "move_pct": float(move),
    }

def analyze(df: pd.DataFrame) -> dict | None:
    if len(df) < max(LOOKBACK_HIGH, BASE_DAYS) + 5:
        return None
    df = df.copy()
    df["ema"] = df["Close"].ewm(span=EMA_PERIOD, adjust=False).mean()
    df = df.reset_index()
    date_col = df.columns[0]
    H, L, C, V = df["High"], df["Low"], df["Close"], df["Volume"]
    last = len(df) - 1

    if REQUIRE_ABOVE_EMA:
        if C[last] <= df["ema"][last]:
            return None
        if EMA_RISING and df["ema"][last] <= df["ema"][last - 10]:
            return None

    candidates = []
    for i in range(last, max(last - LOOKBACK_BARS, 0) - 1, -1):
        sm = spike_metrics(df, i)
        if sm is None:
            continue

        mh, ml = float(H[i]), float(L[i])
        n, ranges, lows = 0, [], []
        ph, pl = mh, ml
        for j in range(i + 1, last + 1):
            inside = (H[j] <= ph and L[j] >= pl) if NESTED else (H[j] <= mh and L[j] >= ml)
            if not inside:
                break
            n += 1
            ranges.append(float(H[j] - L[j]))
            lows.append(float(L[j]))
            ph, pl = float(H[j]), float(L[j])

        active = (i + n == last)
        shrinking = all(ranges[k] <= ranges[k - 1] for k in range(1, len(ranges)))
        if REQUIRE_SHRINKING and not shrinking and n >= MIN_INSIDE_BARS:
            continue

        if n >= MIN_INSIDE_BARS and (active or not ONLY_ACTIVE):
            stage = "match"
        elif active and n < MIN_INSIDE_BARS:
            stage = "watch"
        else:
            continue

        if active:
            status = ("अंदर है, ब्रेकआउट का इंतज़ार" if stage == "match"
                      else f"स्पाइक आ चुका, इनसाइड बार {n}/{MIN_INSIDE_BARS}")
        else:
            j = i + n + 1
            if C[j] > mh:
                status = "ऊपर ब्रेकआउट हो चुका"
            elif C[j] < ml:
                status = "नीचे ब्रेकडाउन हो चुका"
            elif H[j] > mh:
                status = "ऊपर विक निकली, क्लोज़ अंदर"
            else:
                status = "नीचे विक निकली, क्लोज़ अंदर"

        entry = mh
        stop = ml if (STOP_MODE == "mother" or not lows) else min(lows)
        risk = entry - stop
        risk_pct = risk / entry * 100
        qty = int((CAPITAL * RISK_PER_TRADE_PCT / 100) // risk) if risk > 0 else 0
        vol_dry = bool(n > 0 and V[i + n] < V[i] * 0.5)

        candidates.append({
            "stage": stage,
            "spike_date": pd.Timestamp(df[date_col][i]).date(),
            "days_ago": last - i,
            "vol_x_avg": round(sm["vol_x_avg"], 1),
            "move_%": round(sm["move_pct"], 1),
            "inside_bars": n,
            "shrinking": shrinking if n > 1 else None,
            "vol_dry": vol_dry,
            "above_ema_%": round((float(C[last]) / float(df["ema"][last]) - 1) * 100, 1),
            "entry_above": round(entry, 2),
            "stop_loss": round(stop, 2),
            "risk_%": round(risk_pct, 1),
            "target_1:2": round(entry + 2 * risk, 2),
            "qty_1%_risk": qty,
            "last_close": round(float(C[last]), 2),
            "status": status,
        })

    if not candidates:
        return None
    candidates.sort(key=lambda c: (c["stage"] != "match", c["days_ago"]))
    return candidates[0]

def scan_one(sym: str):
    try:
        df = load_data(sym, SUFFIX)
        if df is None or df.empty:
            return ("no_data", sym, None)
        r = analyze(df)
        if r:
            return (r["stage"], sym, {"symbol": sym, **r})
        return ("none", sym, None)
    except Exception:
        return ("no_data", sym, None)

# ---------------- तेज़ स्कैन बटन (Multi-threading) ----------------
if st.button("🚀 तेज़ स्कैन शुरू करें", type="primary"):
    if not symbols:
        st.warning("कृपया कम से कम एक स्टॉक सिंबल चुनें।")
    else:
        progress_bar = st.progress(0)
        status_text = st.empty()
        matches, watch, no_data = [], [], []

        with ThreadPoolExecutor(max_workers=10) as executor:
            futures = {executor.submit(scan_one, sym): sym for sym in symbols}
            for k, future in enumerate(as_completed(futures), 1):
                stage, sym, row = future.result()
                status_text.text(f"स्कैन हो रहा है ({k}/{len(symbols)})...")
                progress_bar.progress(k / len(symbols))
                if stage == "match":
                    matches.append(row)
                elif stage == "watch":
                    watch.append(row)
                elif stage == "no_data":
                    no_data.append(sym)

        status_text.text("✅ स्कैन पूरा हुआ!")
        st.divider()

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("कुल स्कैन", len(symbols))
