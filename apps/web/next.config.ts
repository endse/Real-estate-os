import type { NextConfig } from "next";

// The browser only ever talks to this origin, so the API's session cookie stays same-origin.
const apiUrl = process.env.API_URL || "http://127.0.0.1:8100";

const nextConfig: NextConfig = {
  // Tests and checks build elsewhere, so they never overwrite the build that is being served.
  distDir: process.env.NEXT_DIST_DIR || ".next",
  poweredByHeader: false,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${apiUrl}/api/:path*` }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "same-origin" },
        ],
      },
    ];
  },
};

export default nextConfig;
