import asyncio
import time

import ccxt.async_support as ccxt

from settings import cfg
from signals import analyze, htf_info, Candidate
from tg import Telegram
from tracker import Tracker, LABELS

NAMES = {"bingx": "BingX", "mexc": "MEXC"}
tg = Telegram()
tracker = Tracker()
htf_cache = {}  # (ex,symbol) -> (ts, tendencia, posición en rango)


async def retry(fn, *a, **k):
    """Reintenta con espera creciente ante límites de velocidad / errores temporales."""
    for i in range(4):
        try:
            return await fn(*a, **k)
        except (ccxt.OperationFailed, ccxt.NetworkError):
            if i == 3:
                raise
            await asyncio.sleep(1.5 * (i + 1))


def fp(p):
    return f"{p:.6g}"


def tick_size(m, ref):
    p = (m.get("precision") or {}).get("price")
    try:
        if p is None:
            return ref * 1e-6
        p = float(p)
        return p if 0 < p < 1 else (10 ** -int(p) if p >= 1 else ref * 1e-6)
    except Exception:
        return ref * 1e-6


async def make_clients():
    clients = {}
    for name in cfg.exchanges:
        ex = getattr(ccxt, name)({"enableRateLimit": True, "options": {"defaultType": "swap"}})
        await ex.load_markets()
        clients[name] = ex
        print(f"{name}: {len(ex.markets)} mercados cargados")
    return clients


async def universe(ex):
    """Pares USDT perpetuos activos, filtrados por volumen y ordenados."""
    syms = [s for s, m in ex.markets.items()
            if m.get("swap") and m.get("linear") and m.get("quote") == "USDT" and m.get("active") is not False]
    try:
        tk = await ex.fetch_tickers(syms)
    except Exception:
        tk = await ex.fetch_tickers()
    rows = []
    for s in syms:
        t = tk.get(s)
        if not t:
            continue
        qv = t.get("quoteVolume") or 0
        if qv >= cfg.min_vol:
            rows.append((qv, s))
    rows.sort(reverse=True)
    return [s for _, s in rows[:cfg.top_n]]


async def get_funding(ex):
    try:
        fr = await ex.fetch_funding_rates()
        return {s: v.get("fundingRate") for s, v in fr.items()}
    except Exception:
        return {}


async def btc_change(clients, tf_ms):
    """Variación % de BTC en ~1h (contexto de mercado). Devuelve None si no se puede obtener."""
    bars = max(1, int(3_600_000 // tf_ms))
    for name, ex in clients.items():
        try:
            raw = await retry(ex.fetch_ohlcv, cfg.btc_symbol, cfg.timeframe, limit=bars + 5)
            if raw and raw[-1][0] + tf_ms > time.time() * 1000:
                raw = raw[:-1]
            if len(raw) > bars:
                return (raw[-1][4] / raw[-1 - bars][4] - 1) * 100
        except Exception as e:
            print(f"[{name}] BTC contexto: {type(e).__name__}: {str(e)[:80]}")
    return None


async def scan_symbol(name, ex, sym, funding, tf_ms, sem):
    async with sem:
        try:
            raw = await retry(ex.fetch_ohlcv, sym, cfg.timeframe, limit=cfg.candles)
            now = time.time() * 1000
            if raw and raw[-1][0] + tf_ms > now:
                raw = raw[:-1]                        # descartar vela en formación
            if not raw:
                return None
            m = ex.markets[sym]
            cand = analyze(name, sym, m["base"], raw, tick_size(m, raw[-1][4]), funding.get(sym))
            if not cand:
                return None
            # contexto 4H solo para los que tocaron zona (barato)
            key = (name, sym)
            cached = htf_cache.get(key)
            if cached and time.time() - cached[0] < 900:
                tr, pos = cached[1], cached[2]
            else:
                tr, pos = htf_info(await retry(ex.fetch_ohlcv, sym, cfg.htf, limit=120))
                htf_cache[key] = (time.time(), tr, pos)
            if (tr == 1 and cand.side == "long") or (tr == -1 and cand.side == "short"):
                cand.features.add("trend_htf")
            if pos is not None and ((cand.side == "long" and pos <= 0.5) or (cand.side == "short" and pos >= 0.5)):
                cand.features.add("pd_htf")
            return cand
        except Exception as e:
            print(f"[{name}] {sym}: {type(e).__name__}: {str(e)[:80]}")
            return None


def build_msg(c: Candidate, btc=None):
    long = c.side == "long"
    head = "🟢 <b>LONG</b>" if long else "🔴 <b>SHORT</b>"
    grade = "A+" if c.score >= 9 else "A" if c.score >= 7.5 else "B"
    exs = " + ".join(NAMES.get(e, e) for e in c.exchanges)
    risk = abs(c.entry - c.sl) / c.entry * 100
    cost_r = cfg.cost_pct / risk if risk > 0 else 0.0
    zone_lbl = "Zona de COMPRA" if long else "Zona de VENTA"
    feats = ", ".join(LABELS[f] for f in sorted(c.features) if f in LABELS) or "—"
    wr, k = tracker.recent_wr(30)
    hist = f"\n📈 Win rate reciente del bot: {wr * 100:.0f}% ({k} señales)" if k >= 5 else ""
    fund = f"\n💸 Funding: {c.funding * 100:+.4f}%" if c.funding else ""
    btc_txt = f"\n₿ BTC 1h: {btc:+.2f}%" if btc is not None else ""
    return (f"{head} · <b>{c.base}/USDT</b> · {exs}\n"
            f"Score <b>{c.score}</b> ({grade}) · TF {cfg.timeframe}\n\n"
            f"{zone_lbl}: {fp(c.zone_btm)} – {fp(c.zone_top)}\n"
            f"➡️ Entrada: <code>{fp(c.entry)}</code>\n"
            f"🛑 SL: <code>{fp(c.sl)}</code> ({risk:.2f}%)\n"
            f"🎯 TP1: <code>{fp(c.tp1)}</code> ({cfg.rr1}R)\n"
            f"🎯 TP2: <code>{fp(c.tp2)}</code> ({cfg.rr2}R)\n"
            f"💰 Coste est. comisiones: {cost_r:.2f}R → TP1 neto {cfg.rr1 - cost_r:.2f}R\n\n"
            f"✅ Confluencias: {feats}\n"
            f"📊 Vol rel: {c.rel_vol:.1f}x{fund}{btc_txt}{hist}\n"
            f"⚠️ Riesgo sugerido ≤1% de la cuenta. No es consejo financiero.")


async def cycle(clients, sem, n):
    t0 = time.time()
    tf_ms = list(clients.values())[0].parse_timeframe(cfg.timeframe) * 1000
    await tracker.resolve(clients, tf_ms, sem, n)

    cands = []
    for name, ex in clients.items():
        try:
            syms = await universe(ex)
            funding = await get_funding(ex)
            res = await asyncio.gather(*[scan_symbol(name, ex, s, funding, tf_ms, sem) for s in syms])
            found = [r for r in res if r]
            print(f"[{name}] {len(syms)} pares escaneados · {len(found)} toques de zona")
            cands += found
        except Exception as e:
            print(f"[{name}] error de ciclo: {e}")

    # --- confirmación cruzada entre exchanges (solo informativa: peso 0 por defecto) ---
    groups = {}
    for c in cands:
        groups.setdefault((c.base, c.side), []).append(c)
    final = []
    for (_, _), g in groups.items():
        best = max(g, key=lambda x: len(x.features))
        if len(g) > 1:
            best.features.add("xex")
            best.exchanges = sorted({x.exchange for x in g})
        best.score = tracker.score(best.features)
        final.append(best)

    min_s = tracker.dynamic_min_score()
    pending = [c for c in sorted(final, key=lambda x: -x.score)
               if c.score >= min_s and not tracker.already_sent(f"{c.base}:{c.side}")]
    btc = await btc_change(clients, tf_ms) if pending else None

    sent, skipped_btc = 0, 0
    per_side = {"long": 0, "short": 0}
    for c in pending:
        if sent >= cfg.max_per_cycle:
            break
        if per_side[c.side] >= cfg.max_per_side:
            continue
        if cfg.btc_filter > 0 and btc is not None and (
                (c.side == "long" and btc < -cfg.btc_filter) or (c.side == "short" and btc > cfg.btc_filter)):
            skipped_btc += 1
            continue
        await tg.send(build_msg(c, btc))
        tracker.mark_sent(f"{c.base}:{c.side}")
        tracker.add_signal(c, cfg.timeframe, tf_ms, btc)
        per_side[c.side] += 1
        sent += 1
    tracker.save()
    print(f"Ciclo listo en {time.time() - t0:.0f}s · candidatos {len(final)} · válidos {len(pending)} · "
          f"enviadas {sent} · filtradas por BTC {skipped_btc} · min_score {min_s}")


async def main():
    clients = await make_clients()
    sem = asyncio.Semaphore(cfg.concurrency)
    tf_s = list(clients.values())[0].parse_timeframe(cfg.timeframe)

    async def on_cmd(cmd, chat):
        if cmd in ("/stats", "/status"):
            await tg.send(tracker.summary(), chat)
        elif cmd == "/factores":
            await tg.send(tracker.factors_report(), chat)
        elif cmd == "/tp":
            await tg.send(tracker.tp_report(), chat)
        elif cmd == "/export" and chat == str(cfg.tg_chat):
            await tg.send_file(tracker.path, chat)
        elif cmd == "/start":
            await tg.send("🤖 Bot activo. Comandos: /stats, /factores, /tp, /export", chat)

    asyncio.create_task(tg.poll_commands(on_cmd))
    await tg.send(f"🤖 <b>Bot iniciado</b>\nExchanges: {', '.join(NAMES.get(e, e) for e in clients)} · TF {cfg.timeframe}\n"
                  f"Score mínimo: {cfg.min_score} · Aprendizaje: {'ON' if cfg.adaptive else 'OFF'} · "
                  f"Coste: {cfg.cost_pct}% · SL mín.: {cfg.min_risk_pct}% · Máx {cfg.max_per_cycle}/ciclo\n"
                  f"Datos en: {tracker.path}")
    last_stats = time.time()
    n = 0
    try:
        while True:
            try:
                await cycle(clients, sem, n)
            except Exception as e:
                print("Error en ciclo:", e)
            n += 1
            if time.time() - last_stats > cfg.stats_hours * 3600:
                await tg.send(tracker.summary())
                last_stats = time.time()
            now = time.time()
            await asyncio.sleep(max(5, (now // tf_s + 1) * tf_s + 3 - now))  # esperar al cierre de vela
    finally:
        for ex in clients.values():
            await ex.close()


if __name__ == "__main__":
    asyncio.run(main())
