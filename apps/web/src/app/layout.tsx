import type { Metadata, Viewport } from "next";
import { PRODUCT_NAME } from "@/lib/brand";
import { Providers } from "./providers";
import "@fontsource-variable/bricolage-grotesque/index.css";
import "@fontsource-variable/figtree/index.css";
import "@fontsource/mukta/devanagari-400.css";
import "@fontsource/mukta/devanagari-600.css";
import "@fontsource/mukta/devanagari-700.css";
import "./globals.css";

export const metadata: Metadata = { title: PRODUCT_NAME };
// "cover" lets the bottom bar keep clear of a phone's home indicator.
export const viewport: Viewport = { width: "device-width", initialScale: 1, viewportFit: "cover" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en-IN">
      <body className="font-sans antialiased">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
