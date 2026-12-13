"""Memoria del bot: registra señales, las sigue (TP1/SL, MFE/MAE), calcula R neto de comisiones
y (opcional) ajusta pesos. Informes por Telegram: /stats, /factores, /tp."""
import asyncio
import json
import math
import os
import time

from settings import cfg

BASE_SCORE = 2.0  # toque de zona + rechazo confirmado

# Pesos iniciales (a priori; el aprendizaje está apagado por defecto). Se pueden cambiar SIN tocar código
# con variables de entorno W_<FACTOR>, p. ej. W_SWEEP=1.5 o W_DELTA=1.0.
_DEFAULTS = {"fresh": 1.0, "vol": 1.0, "delta": 1.5, "zone_pd": 1.0, "fvg": 1.0, "trend_ltf": 0.5,
             "trend_htf": 0.5, "funding": 0.0, "xex": 0.0, "div": 1.0,
             "sweep": 1.0, "displ": 0.5, "pd_htf": 0.5}
DEFAULT_W = {k: float(os.getenv("W_" + k.upper(), v)) for k, v in _DEFAULTS.items()}
LABELS = {"fresh": "Zona fresca", "vol": "Volumen", "delta": "Delta/CVD", "zone_pd": "Prem/Desc 5m",
          "fvg": "FVG", "trend_ltf": "Tend. TF", "trend_htf": "Tend. 4H", "funding": "Funding extremo",
          "xex": "2 exchanges", "div": "Div. CVD", "sweep": "Barrida liquidez",
          "displ": "Desplazamiento", "pd_htf": "Prem/Desc 4H"}


def _z(pa, na, pb, nb):
    """z-score de la diferencia entre dos tasas de acierto (>=2 o <=-2: probablemente real)."""
    if na == 0 or nb == 0:
        return 0.0
    p = (pa * na + pb * nb) / (na + nb)
    se = math.sqrt(p * (1 - p) * (1 / na + 1 / nb))
    return (pa - pb) / se if se > 0 else 0.0


class Tracker:
    def __init__(self):
        os.makedirs(cfg.data_dir, exist_ok=True)
        self.path = os.path.join(cfg.data_dir, "memory.json")
        self.d = {"open": [], "closed": [], "sent": {}}
        if os.path.exists(self.path):
            try:
                with open(self.path) as f:
                    self.d = json.load(f)
            except Exception:
                try:   # archivo corrupto: no lo pisamos, lo apartamos
                    os.replace(self.path, self.path + ".bad")
                except Exception:
                    pass
        for k, v in (("open", []), ("closed", []), ("sent", {})):
            self.d.setdefault(k, v)
        for s in self.d["open"] + self.d["closed"]:
            self._norm(s)

    @staticmethod
    def _norm(s):
        s.setdefault("res", None)
        s.setdefault("done", False)
        s.setdefault("end", None)
        s.setdefault("mfe", 0.0)
        s.setdefault("mae", 0.0)
        s.setdefault("n", 0)
        s.setdefault("last_ts", s.get("ts", 0))
        s.setdefault("btc1h", None)
        s.setdefault("tf_ms", 0)

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.d, f)
        os.replace(tmp, self.path)

    # ---------- anti-duplicados ----------
    def already_sent(self, key):
        t = self.d["sent"].get(key)
        return t is not None and time.time() - t < cfg.cooldown_min * 60

    def mark_sent(self, key):
        now = time.time()
        self.d["sent"][key] = now
        self.d["sent"] = {k: t for k, t in self.d["sent"].items() if now - t < 86400}

    # ---------- datos de resultados ----------
    def _valid(self):
        """Señales con resultado TP1/SL (incluye las que siguen siendo seguidas para medir MFE)."""
        xs = [x for x in self.d["closed"] if x.get("res") in ("tp1", "sl")]
        xs += [x for x in self.d["open"] if x.get("res") in ("tp1", "sl")]
        xs.sort(key=lambda x: x.get("ts", 0))
        return xs

    @staticmethod
    def _risk_pct(x):
        r = x.get("risk_pct")
        if r:
            return r
        return abs(x["entry"] - x["sl"]) / x["entry"] * 100 if x.get("entry") else 0.0

    def _cost_r(self, x):
        rp = self._risk_pct(x)
        return cfg.cost_pct / rp if rp > 0 else 0.0

    def _net(self, x):
        gross = cfg.rr1 if x["res"] == "tp1" else -1.0
        return gross - self._cost_r(x)

    # ---------- auto-aprendizaje (apagado por defecto) ----------
    def weights(self):
        w = dict(DEFAULT_W)
        if not cfg.adaptive:
            return w
        hist = self._valid()[-400:]
        if len(hist) < 60:
            return w
        for f in w:
            if DEFAULT_W[f] == 0:
                continue
            a = [x["res"] == "tp1" for x in hist if f in x["features"]]
            b = [x["res"] == "tp1" for x in hist if f not in x["features"]]
            if len(a) < 25 or len(b) < 25:
                continue
            pa, pb = sum(a) / len(a), sum(b) / len(b)
            if abs(_z(pa, len(a), pb, len(b))) < 2:      # solo se mueve si la diferencia es estadísticamente clara
                continue
            lift = pa - pb
            w[f] = round(min(1.4 * DEFAULT_W[f], max(0.5 * DEFAULT_W[f], DEFAULT_W[f] * (1 + 1.5 * lift))), 2)
        return w

    def score(self, features):
        w = self.weights()
        return round(BASE_SCORE + sum(w.get(f, 0) for f in features), 2)

    def recent_wr(self, n=30):
        h = self._valid()[-n:]
        return (sum(x["res"] == "tp1" for x in h) / len(h), len(h)) if h else (None, 0)

    def dynamic_min_score(self):
        m = cfg.min_score
        if cfg.adaptive:
            wr, k = self.recent_wr(60)
            if k >= 40 and wr < 0.40:
                m += 1.0
            elif k >= 40 and wr > 0.62:
                m -= 0.5
        return m

    # ---------- registro y seguimiento ----------
    def add_signal(self, c, tf, tf_ms=0, btc1h=None):
        risk = abs(c.entry - c.sl)
        self.d["open"].append({
            "ex": c.exchange, "sym": c.symbol, "side": c.side, "tf": tf, "tf_ms": tf_ms, "ts": c.ts,
            "entry": c.entry, "sl": c.sl, "tp1": c.tp1, "tp2": c.tp2,
            "features": sorted(c.features), "score": c.score,
            "risk_pct": round(risk / c.entry * 100, 4), "risk_atr": round(risk / c.atr, 2) if c.atr else None,
            "rel_vol": round(c.rel_vol, 2), "funding": c.funding, "btc1h": btc1h,
            "res": None, "done": False, "end": None, "mfe": 0.0, "mae": 0.0, "n": 0, "last_ts": c.ts})
        self.save()

    def _step(self, s, candles, tf_ms, now_ms):
        """Avanza una señal con velas cerradas nuevas. Conservador: si una vela toca SL y TP1, cuenta SL.
        MFE/MAE en múltiplos de R (riesgo inicial). Sigue hasta SL o `track_candles` velas."""
        long = s["side"] == "long"
        risk = abs(s["entry"] - s["sl"])
        if risk <= 0:
            s["done"], s["end"] = True, "exp"
            s["res"] = s["res"] or "exp"
            return
        for k in candles:
            if k[0] <= s["last_ts"] or k[0] + tf_ms > now_ms:
                continue
            hi, lo = k[2], k[3]
            s["last_ts"] = k[0]
            s["n"] += 1
            if (lo <= s["sl"]) if long else (hi >= s["sl"]):
                if s["res"] is None:
                    s["res"] = "sl"
                s["done"], s["end"] = True, "sl"
                return
            fav = ((hi - s["entry"]) if long else (s["entry"] - lo)) / risk
            adv = ((s["entry"] - lo) if long else (hi - s["entry"])) / risk
            s["mfe"] = round(max(s["mfe"], fav), 3)
            if s["res"] is None:
                s["mae"] = round(max(s["mae"], adv), 3)
                if (hi >= s["tp1"]) if long else (lo <= s["tp1"]):
                    s["res"] = "tp1"
            if s["n"] >= cfg.track_candles:
                s["done"], s["end"] = True, "exp"
                if s["res"] is None:
                    s["res"] = "exp"
                return

    async def resolve(self, clients, tf_ms, sem, n=0):
        if n % max(1, cfg.resolve_every):
            return
        now_ms = time.time() * 1000

        async def one(s):
            ex = clients.get(s["ex"])
            if ex is None:
                return
            try:
                async with sem:
                    candles = await ex.fetch_ohlcv(s["sym"], s["tf"], since=s["last_ts"], limit=200)
            except Exception:
                return
            self._step(s, candles, s.get("tf_ms") or tf_ms, now_ms)

        await asyncio.gather(*[one(s) for s in self.d["open"]])
        still = []
        for s in self.d["open"]:
            if s["done"]:
                s["closed_at"] = int(time.time())
                self.d["closed"].append(s)
            else:
                still.append(s)
        self.d["open"] = still
        self.d["closed"] = self.d["closed"][-1500:]
        self.save()

    # ---------- informes ----------
    def _line(self, label, xs):
        if not xs:
            return None
        n = len(xs)
        w = sum(x["res"] == "tp1" for x in xs)
        net = sum(self._net(x) for x in xs)
        return f"• {label}: n={n} · WR {w / n * 100:.0f}% · {net:+.1f}R ({net / n:+.2f}/señal)"

    def _section(self, title, groups):
        rows = [r for r in (self._line(lab, xs) for lab, xs in groups) if r]
        return (["", f"<b>{title}</b>"] + rows) if rows else []

    @staticmethod
    def _btc_ctx(x):
        b = x.get("btc1h")
        if b is None:
            return None
        s = 1 if x["side"] == "long" else -1
        return "a favor" if s * b > 0.3 else "en contra" if s * b < -0.3 else "neutro"

    def summary(self):
        h = self._valid()
        if not h:
            return "📊 <b>Memoria del bot</b>\nAún no hay señales resueltas."
        n = len(h)
        wins = sum(x["res"] == "tp1" for x in h)
        wr = wins / n
        gross = wins * cfg.rr1 - (n - wins)
        net = sum(self._net(x) for x in h)
        ci = 1.96 * math.sqrt(wr * (1 - wr) / n)
        pend = sum(1 for x in self.d["open"] if x.get("res") is None)
        exp_n = sum(1 for x in self.d["closed"] if x.get("res") == "exp")
        L = ["📊 <b>Memoria del bot</b>",
             f"Resueltas: {n} · WR {wr * 100:.0f}% (±{ci * 100:.0f}) · break-even {100 / (1 + cfg.rr1):.0f}%",
             f"R bruto {gross:+.1f} · <b>R neto {net:+.1f}</b> ({net / n:+.2f}/señal; coste {cfg.cost_pct:.2f}% ida y vuelta)",
             f"Abiertas {pend} · expiradas {exp_n} · score mínimo {self.dynamic_min_score():.1f} · "
             f"aprendizaje {'ON' if cfg.adaptive else 'OFF'}"]
        if n < 30:
            L.append("⚠️ Muestra pequeña: no saques conclusiones todavía.")

        sc = lambda lo, hi: [x for x in h if lo <= x.get("score", 0) < hi]
        L += self._section("Por score", [("hasta 7", sc(0, 7)), ("7–8", sc(7, 8)), ("8–9", sc(8, 9)), ("9 o más", sc(9, 99))])
        L += self._section("Por lado", [("LONG", [x for x in h if x["side"] == "long"]),
                                        ("SHORT", [x for x in h if x["side"] == "short"])])
        L += self._section("Por exchange", [(e, [x for x in h if x["ex"] == e]) for e in sorted({x["ex"] for x in h})])
        rk = lambda lo, hi: [x for x in h if lo <= self._risk_pct(x) < hi]
        L += self._section("Por riesgo (SL en % del precio)", [("hasta 0.5%", rk(0, 0.5)), ("0.5–1%", rk(0.5, 1)), ("más de 1%", rk(1, 99))])
        hr = lambda a, b: [x for x in h if a <= time.gmtime(x["ts"] / 1000).tm_hour < b]
        L += self._section("Por sesión (UTC)", [("Asia 00–08", hr(0, 8)), ("Londres 08–13", hr(8, 13)),
                                               ("Nueva York 13–21", hr(13, 21)), ("Noche 21–24", hr(21, 24))])
        L += self._section("Contexto BTC (1h)", [(k, [x for x in h if self._btc_ctx(x) == k]) for k in ("a favor", "neutro", "en contra")])
        L.append("\nMás: /factores · /tp · /export")
        return "\n".join(L)

    def factors_report(self):
        h = self._valid()
        if len(h) < 20:
            return f"🧪 <b>Factores</b>: aún hay pocas señales resueltas ({len(h)}; mínimo 20)."
        w = self.weights()
        L = ["🧪 <b>Factores</b> — WR con / sin · n con/sin · z"]
        for f, lab in LABELS.items():
            a = [x["res"] == "tp1" for x in h if f in x["features"]]
            b = [x["res"] == "tp1" for x in h if f not in x["features"]]
            if len(a) < 5 or len(b) < 5:
                L.append(f"• {lab}: n={len(a)}/{len(b)} (muestra insuficiente) · peso {w[f]}")
                continue
            pa, pb = sum(a) / len(a), sum(b) / len(b)
            z = _z(pa, len(a), pb, len(b))
            mark = " ✅" if z >= 2 else " ⚠️" if z <= -2 else ""
            L.append(f"• {lab}: {pa * 100:.0f}% / {pb * 100:.0f}% · n={len(a)}/{len(b)} · z={z:+.1f}{mark} · peso {w[f]}")
        L.append("\nz ≥ 2 (✅) o ≤ -2 (⚠️) = diferencia probablemente real. Con 13 factores esperas ~1 falso positivo por azar: "
                 "no cambies pesos por un solo ✅ con pocas señales. Pesos editables con variables de entorno, p. ej. W_SWEEP=1.5.")
        return "\n".join(L)

    def tp_report(self):
        now = time.time() * 1000
        S = [x for x in self.d["closed"] if x.get("end") in ("sl", "exp") and x.get("tf_ms")
             and now - x["ts"] > (cfg.track_candles + 2) * x["tf_ms"]]
        if len(S) < 20:
            return (f"🎯 <b>TP óptimo</b>: faltan datos. Hay {len(S)} señales con seguimiento completo "
                    f"({cfg.track_candles} velas); mínimo 20.")
        L = [f"🎯 <b>Qué TP habría rendido más</b> (n={len(S)}, neto de comisiones)"]
        for t in (0.75, 1.0, 1.5, 2.0, 3.0):
            wins, net = 0, 0.0
            for x in S:
                if x["mfe"] >= t:
                    g = t
                    wins += 1
                else:
                    g = -1.0 if x["end"] == "sl" else 0.0
                net += g - self._cost_r(x)
            L.append(f"• TP {t}R: alcanzado {wins / len(S) * 100:.0f}% · {net:+.1f}R ({net / len(S):+.2f}/señal)")
        mae = sorted(x["mae"] for x in self._valid() if x["res"] == "tp1" and x.get("tf_ms"))
        if len(mae) >= 10:
            p80 = mae[int(0.8 * (len(mae) - 1))]
            L.append(f"\nEn las ganadoras el precio fue en contra hasta {p80:.2f}R (percentil 80). "
                     f"Si es bajo, el SL está más lejos de lo necesario.")
        L.append("Criterio conservador: si una vela toca SL y objetivo a la vez, cuenta SL.")
        return "\n".join(L)
