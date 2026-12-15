import { Pool } from "pg";

// One pool per server process. Neon closes idle connections, so the pool is
// configured to let them go rather than hand out a dead one.
const globalForPg = globalThis;
export const pool =
  globalForPg._anchorlinePool ??
  new Pool({
    connectionString: process.env.DATABASE_URL,
    ssl: { rejectUnauthorized: false },
    max: 3,
    idleTimeoutMillis: 10_000,
    connectionTimeoutMillis: 10_000,
  });
if (!globalForPg._anchorlinePool) globalForPg._anchorlinePool = pool;

export async function q(text, params = []) {
  try {
    const res = await pool.query(text, params);
    return res.rows;
  } catch (err) {
    console.error("query failed:", err.message);
    return [];
  }
}
