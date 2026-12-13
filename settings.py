import os


def _b(name, default):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "si", "sí")


def _f(name, default):
    return float(os.getenv(name, default))


def _i(name, default):
    return int(float(os.getenv(name, default)))


class Config:
    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    tg_chat = os.getenv("TELEGRAM_CHAT_ID", "")

    exchanges = [e.strip().lower() for e in os.getenv("EXCHANGES", "bingx,mexc").split(",") if e.strip()]
    timeframe = os.getenv("TIMEFRAME", "5m")
    htf = os.getenv("HTF", "4h")
    top_n = _i("TOP_N", 150)
    min_vol = _f("MIN_VOL_USDT", 3_000_000)
    concurrency = _i("CONCURRENCY", 4)
    candles = _i("CANDLES", 300)

    ob_len = _i("OB_LOOKBACK", 7)
    ob_keep = _i("OB_KEEP", 4)
    ob_pos = os.getenv("OB_POSITION", "Preciso")
    fvg_min_atr = _f("FVG_MIN_ATR", 0.4)
    pd_len = _i("PD_LEN", 60)

    min_score = _f("MIN_SCORE", 6.0)
    vol_mult = _f("VOL_MULT", 1.5)
    sl_buf = _f("SL_ATR_BUFFER", 0.25)
    max_risk = _f("MAX_RISK_PCT", 3.0)
    rr1 = _f("RR_TP1", 1.5)
    rr2 = _f("RR_TP2", 3.0)
    cooldown_min = _i("COOLDOWN_MIN", 180)

    funding_extreme = _f("FUNDING_EXTREME", 0.0002)
    adaptive = _b("ADAPTIVE", False)          # auto-aprendizaje APAGADO por defecto (poca muestra = ruido)
    stats_hours = _f("STATS_HOURS", 12)

    # --- Nuevo: realismo de costes y control de riesgo ---
    cost_pct = _f("COST_RT_PCT", 0.12)        # comisiones + slippage ida y vuelta, en % del precio
    min_risk_pct = _f("MIN_RISK_PCT", 0.4)    # SL mínimo en % del precio (si es menor, las comisiones se comen el R)
    max_per_cycle = _i("MAX_PER_CYCLE", 3)    # tope de señales por ciclo (las alts se mueven con BTC)
    max_per_side = _i("MAX_PER_SIDE", 2)      # y por lado
    btc_symbol = os.getenv("BTC_SYMBOL", "BTC/USDT:USDT")
    btc_filter = _f("BTC_FILTER_PCT", 0.0)    # 0 = solo registrar. Si >0: sin LONG si BTC 1h < -x% / sin SHORT si > +x%

    # --- Nuevo: seguimiento de señales (MFE/MAE) ---
    track_candles = _i("TRACK_CANDLES", 96)   # velas que se sigue cada señal (96 x 5m = 8h)
    resolve_every = _i("RESOLVE_EVERY", 3)    # cada cuántos ciclos se revisan las señales abiertas

    # --- Nuevo: confluencias Smart Money ---
    sweep_look = _i("SWEEP_LOOK", 20)         # barrida: mínimo/máximo de las últimas N velas
    displ_atr = _f("DISPL_ATR", 1.0)          # desplazamiento: cuerpo de la vela BOS >= x ATR
    htf_range = _i("HTF_RANGE", 60)           # velas HTF para el rango premium/descuento 4H

    data_dir = os.getenv("DATA_DIR", "data")


cfg = Config()
