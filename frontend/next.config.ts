import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async rewrites() {
    const configuredBackendUrl = process.env.BACKEND_INTERNAL_URL?.trim().replace(/\/+$/, "");
    if (!configuredBackendUrl) {
      if (process.env.NODE_ENV === "production") {
        return [];
      }
      return [
        {
          source: "/api/:path*",
          destination: "http://127.0.0.1:8000/api/:path*",
        },
      ];
    }
    return [
      {
        source: "/api/:path*",
        destination: `${configuredBackendUrl}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
