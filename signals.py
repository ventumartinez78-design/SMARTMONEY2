"""Detección de toque de zona + confirmación + scoring de confluencias."""
from dataclasses import dataclass, field

import numpy as np

from settings import cfg
from indicators import atr, candle_delta, ema
from zones import find_fvgs, find_order_blocks


@dataclass
class Candidate:
    exchange: str
    symbol: str
    base: str
    side: str
    entry: float
    sl: float
    tp1: float
    tp2: float
    zone_top: float
    zone_btm: float
    atr: float
    rel_vol: float
    ts: int
    funding: float = 0.0
    exchanges: list = field(default_factory=list)
    features: set = field(default_factory=set)
    score: float = 0.0


def swept(h, l, c, is_long, look, recent=3):
    """Barrida de liquidez: en las últimas `recent` velas se tomó el mínimo (máximo) de las `look` velas
    anteriores y la última vela cerrada volvió por encima (debajo) de ese nivel."""
    n = len(c)
    for j in range(n - recent, n):
        if j - look < 0:
            continue
        if is_long:
            lvl = l[j - look:j].min()
            if l[j] < lvl and c[-1] > lvl:
                return True
        else:
            lvl = h[j - look:j].max()
            if h[j] > lvl and c[-1] < lvl:
                return True
    return False


def analyze(exchange, symbol, base, candles, tick, funding):
    """Analiza velas CERRADAS. Devuelve Candidate o None."""
    if len(candles) < max(120, cfg.pd_len + 20):
        return None
    a = np.array(candles, dtype=float)
    ts, o, h, l, c, v = a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5]
    n = len(c)
    atr_arr = atr(h, l, c, 14)
    at = atr_arr[-1]
    if np.isnan(at) or at <= 0 or v[-21:-1].mean() <= 0:
        return None

    bulls, bears = find_order_blocks(ts, o, h, l, c, v, atr_arr, cfg.ob_len, cfg.ob_pos, tick, cfg.ob_keep)
    fb, fs = find_fvgs(o[:-1], h[:-1], l[:-1], c[:-1], atr_arr[:-1], cfg.fvg_min_atr)

    hi, lo = h[-cfg.pd_len:].max(), l[-cfg.pd_len:].min()
    eq = (hi + lo) / 2
    rel_vol = v[-1] / v[-21:-1].mean()
    delta = candle_delta(o, h, l, c, v)
    cvd_s = ema(np.cumsum(delta), 5)
    slope = cvd_s[-1] - cvd_s[-4]
    ef, es = ema(c, 21), ema(c, 55)
    rng = h[-1] - l[-1]
    sweep = {"long": swept(h, l, c, True, cfg.sweep_look), "short": swept(h, l, c, False, cfg.sweep_look)}

    best = None
    for side, zones in (("long", bulls), ("short", bears)):
        for z in zones:
            if z.created_idx >= n - 1:
                continue
            is_long = side == "long"
            touched = (l[-1] <= z.top and c[-1] > z.btm) if is_long else (h[-1] >= z.btm and c[-1] < z.top)
            if not touched or rng <= 0:
                continue
            # --- confirmación de absorción/rechazo en la vela de toque ---
            if is_long:
                wick = (min(o[-1], c[-1]) - l[-1]) / rng
                reject = wick >= 0.30 or (c[-1] > o[-1] and c[-1] >= (h[-1] + l[-1]) / 2)
            else:
                wick = (h[-1] - max(o[-1], c[-1])) / rng
                reject = wick >= 0.30 or (c[-1] < o[-1] and c[-1] <= (h[-1] + l[-1]) / 2)
            if not reject:
                continue

            f = set()
            prev = slice(z.created_idx + 1, n - 1)
            touches = int(np.sum(l[prev] <= z.top)) if is_long else int(np.sum(h[prev] >= z.btm))
            if touches == 0:
                f.add("fresh")
            if rel_vol >= cfg.vol_mult:
                f.add("vol")
            if (delta[-1] > 0 and slope > 0) if is_long else (delta[-1] < 0 and slope < 0):
                f.add("delta")
            if (c[-1] < eq) if is_long else (c[-1] > eq):
                f.add("zone_pd")
            for g in (fb if is_long else fs):
                if z.btm < g[0] and z.top > g[1]:
                    f.add("fvg")
                    break
            if (ef[-1] > es[-1]) if is_long else (ef[-1] < es[-1]):
                f.add("trend_ltf")
            w = slice(-8, None)
            if is_long and l[-1] == l[w].min() and cvd_s[-1] > cvd_s[w].min() and slope > 0:
                f.add("div")
            if (not is_long) and h[-1] == h[w].max() and cvd_s[-1] < cvd_s[w].max() and slope < 0:
                f.add("div")
            # --- crowding por funding (solo se registra; peso 0 por defecto) ---
            if funding is not None:
                if (is_long and funding <= -cfg.funding_extreme) or ((not is_long) and funding >= cfg.funding_extreme):
                    f.add("funding")
            # --- NUEVO Smart Money: barrida de liquidez previa ---
            if sweep[side]:
                f.add("sweep")
            # --- NUEVO Smart Money: desplazamiento (la vela que rompe la estructura es una vela fuerte) ---
            ci = z.created_idx
            a_ci = atr_arr[ci] if not np.isnan(atr_arr[ci]) else h[ci] - l[ci]
            if a_ci > 0 and abs(c[ci] - o[ci]) >= cfg.displ_atr * a_ci:
                f.add("displ")

            entry = c[-1]
            if is_long:
                sl = min(z.btm, l[-1]) - cfg.sl_buf * at
                risk = entry - sl
                tp1, tp2 = entry + cfg.rr1 * risk, entry + cfg.rr2 * risk
            else:
                sl = max(z.top, h[-1]) + cfg.sl_buf * at
                risk = sl - entry
                tp1, tp2 = entry - cfg.rr1 * risk, entry - cfg.rr2 * risk
            risk_pct = risk / entry * 100
            # SL demasiado corto = las comisiones se comen el R; demasiado largo = riesgo excesivo
            if risk <= 0 or risk_pct > cfg.max_risk or risk_pct < cfg.min_risk_pct or risk < 0.3 * at:
                continue

            cand = Candidate(exchange, symbol, base, side, entry, sl, tp1, tp2, z.top, z.btm, at,
                             float(rel_vol), int(ts[-1]), funding or 0.0, [exchange], f)
            if best is None or len(f) > len(best.features):
                best = cand
    return best


def htf_info(candles):
    """(tendencia, posición) en HTF.
    tendencia: +1 alcista / -1 bajista según EMA21/55 y precio.
    posición: 0..1 del precio dentro del rango de las últimas `htf_range` velas (0 = descuento extremo)."""
    if len(candles) < 60:
        return 0, None
    arr = np.array(candles, dtype=float)
    c = arr[:, 4]
    ef, es = ema(c, 21)[-1], ema(c, 55)[-1]
    tr = 1 if (ef > es and c[-1] > es) else -1 if (ef < es and c[-1] < es) else 0
    hi, lo = arr[-cfg.htf_range:, 2].max(), arr[-cfg.htf_range:, 3].min()
    pos = float((c[-1] - lo) / (hi - lo)) if hi > lo else None
    return tr, pos
