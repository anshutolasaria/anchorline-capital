// Live account and positions, read server-side so the keys never reach a browser.
const HOST = "https://paper-api.alpaca.markets";

function headers() {
  return {
    "APCA-API-KEY-ID": process.env.ALPACA_KEY ?? "",
    "APCA-API-SECRET-KEY": process.env.ALPACA_SECRET ?? "",
  };
}

async function get(path) {
  try {
    const r = await fetch(`${HOST}${path}`, { headers: headers(), cache: "no-store" });
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

export async function account() {
  const a = await get("/v2/account");
  if (!a) return null;
  return {
    equity: Number(a.equity),
    cash: Number(a.cash),
    longValue: Number(a.long_market_value ?? 0),
    accountNumber: String(a.account_number ?? ""),
    isPaper: String(a.account_number ?? "").startsWith("PA"),
  };
}

export async function positions() {
  const p = await get("/v2/positions");
  if (!Array.isArray(p)) return [];
  return p.map((x) => ({
    symbol: x.symbol,
    qty: Number(x.qty),
    avgEntry: Number(x.avg_entry_price),
    price: Number(x.current_price ?? 0),
    value: Number(x.market_value ?? 0),
    pl: Number(x.unrealized_pl ?? 0),
    plpc: Number(x.unrealized_plpc ?? 0),
  }));
}
