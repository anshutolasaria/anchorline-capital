/** @type {import('next').NextConfig} */
export default {
  // Every page reads live data from Postgres and Alpaca; nothing is prerendered.
  experimental: { serverActions: { bodySizeLimit: "1mb" } },
};
