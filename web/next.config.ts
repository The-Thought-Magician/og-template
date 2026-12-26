import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // gzip in the Next.js server holds back small chunks, which stalls the chat stream.
  compress: false,
  // An AI report can take minutes, and the proxy gives up after 30 seconds by default.
  experimental: { proxyTimeout: 300_000 },
  turbopack: {
    rules: {
      "*.css": { loaders: ["@tailwindcss/turbopack"], as: "*.css" },
    },
  },
  async rewrites() {
    const api = process.env.API_URL ?? "http://127.0.0.1:8000";
    return [{ source: "/api/:path*", destination: `${api}/api/:path*` }];
  },
};

export default nextConfig;
