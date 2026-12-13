# VOB Scanner Bot — BingX + MEXC → Telegram

Escanea los perpetuos USDT líquidos de **BingX** y **MEXC**, detecta cuando el precio **toca una zona de compra/venta**
(Order Blocks por rotura de estructura, port de tu indicador de TradingView), espera la **confirmación de rechazo**
en la vela y envía por Telegram: dirección, entrada, SL, TP1, TP2, coste estimado de comisiones y confluencias.

## Lógica
- **Order Blocks**: pivotes (lookback 7) → rotura de estructura → vela extrema, posición "Preciso", mitigación "Absoluto", sin solapamiento.
- **Confluencias**: zona fresca, volumen, delta/CVD estimado, premium/descuento (5m y 4H), FVG, tendencia EMA 21/55 (5m y 4H),
  divergencia CVD, **barrida de liquidez**, **desplazamiento**, funding y 2 exchanges (estas dos últimas solo se registran, peso 0).
- Solo vela **cerrada** (sin repintado). Entrada = cierre de la vela de confirmación.
- Filtros: SL mínimo en % (`MIN_RISK_PCT`), tope de señales por ciclo/lado, filtro opcional por BTC.

## Medición (lo importante)
El bot guarda cada señal en `memory.json` y la sigue hasta el SL o 8 h, midiendo cuánto llegó a favor/en contra (MFE/MAE).
Resultados **netos de comisiones** (`COST_RT_PCT`). Break-even con TP1 a 1.5R = 40% de acierto.

| Comando | Qué hace |
|---|---|
| `/stats` | WR y R neto por score, lado, exchange, riesgo, sesión y contexto BTC |
| `/factores` | WR con/sin cada confluencia, n y z-score (✅/⚠️ = diferencia probablemente real) |
| `/tp` | Qué objetivo (0.75R–3R) habría rendido más con tus datos |
| `/export` | Te envía `memory.json` (solo al chat configurado) |

Con menos de ~300 señales no cambies pesos ni filtros por intuición: mira `/factores` y `/tp`.
El auto-aprendizaje (`ADAPTIVE`) viene apagado; si lo activas solo mueve un peso cuando z ≥ 2.
Los pesos se editan sin tocar código con variables `W_<FACTOR>` (p. ej. `W_SWEEP=1.5`).

## Instalación
1. Sube todos los archivos a un repo de GitHub (los archivos van en la raíz, sin carpetas).
2. **Telegram**: @BotFather → `/newbot` → token. Escribe `/start` a tu bot y obtén tu chat id en
   `https://api.telegram.org/bot<TOKEN>/getUpdates`.
3. **Railway**: New Project → Deploy from GitHub repo. Variables: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
   (el resto es opcional, ver `.env.example`).
4. **Volume (obligatorio para no perder el historial)**: crea un Volume montado en `/data` y pon `DATA_DIR=/data`.
   Sin él, cada redeploy borra `memory.json`.
5. Deploy. Debe llegarte "Bot iniciado" con la ruta de datos.

### Local
```bash
pip install -r requirements.txt
python main.py
```

## Notas
- Empieza con `TOP_N=150`; si ves límites de rate (429), baja `CONCURRENCY` o `TOP_N`.
- Las señales son estadísticas, no garantizadas. Haz paper trading y revisa `/stats` antes de usar dinero real.
