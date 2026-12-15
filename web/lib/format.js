export const money = (n) =>
  (Number(n) || 0).toLocaleString("en-US", {
    style: "currency", currency: "USD", maximumFractionDigits: 2,
  });

export const pct = (n, signed = true) => {
  const v = Number(n) || 0;
  return `${signed && v > 0 ? "+" : ""}${(v * 100).toFixed(2)}%`;
};

export const when = (d, tz = "Asia/Kolkata") =>
  d
    ? new Date(d).toLocaleString("en-GB", {
        timeZone: tz, day: "2-digit", month: "short",
        hour: "2-digit", minute: "2-digit",
      })
    : "—";

export const START_EQUITY = 100000;
export const TARGET_TRADES = 20;
