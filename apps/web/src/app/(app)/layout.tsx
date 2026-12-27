"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Button } from "@/components/ui/button";
import { ErrorNote, Loading } from "@/components/ui/states";
import { api, ApiError } from "@/lib/api";
import { MeContext } from "@/lib/session";
import type { Me } from "@/lib/types";
import { cn } from "@/lib/utils";

const NAV = [
  ["/", "Dashboard"],
  ["/leads", "Leads"],
  ["/calls", "Calls"],
  ["/properties", "Properties"],
  ["/visits", "Visits"],
] as const;
const ADMIN_NAV = [...NAV, ["/settings", "Settings"]] as const;

export default function AppLayout({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const me = useQuery({ queryKey: ["me"], queryFn: () => api<Me>("/auth/me"), staleTime: 60_000 });
  const logout = useMutation({
    mutationFn: () => api("/auth/logout", { method: "POST" }),
    // A full load drops everything cached for this session.
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    onSuccess: () => window.location.assign("/login"),
  });

  if (!me.data) {
    const signedOut = me.error instanceof ApiError && me.error.status === 401;
    return (
      <main className="p-4">
        {me.error && !signedOut ? (
          <ErrorNote error={me.error} retry={() => void me.refetch()} />
        ) : (
          <Loading />
        )}
      </main>
    );
  }

  const isAdmin = me.data.role === "admin";

  return (
    <MeContext value={me.data}>
      <a href="#main" className="sr-only focus:not-sr-only focus:block focus:bg-white focus:p-2">
        Skip to content
      </a>
      <header className="border-b border-stone-300 bg-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 px-3 sm:px-4">
          <p className="min-w-0 flex-1 truncate py-2 font-semibold md:flex-none">
            {me.data.org_name}
          </p>
          <div className="order-2 flex items-center gap-3 py-2 md:order-3 md:ml-auto">
            <span className="hidden text-stone-600 sm:inline">{me.data.user.full_name}</span>
            <Button disabled={logout.isPending} onClick={() => logout.mutate()}>
              Sign out
            </Button>
          </div>
          <nav aria-label="Main" className="order-3 w-full md:order-2 md:w-auto">
            <ul className="flex flex-wrap justify-between md:justify-start md:gap-1">
              {(isAdmin ? ADMIN_NAV : NAV).map(([href, label]) => {
                const current = href === "/" ? path === "/" : path.startsWith(href);
                return (
                  <li key={href}>
                    <Link
                      href={href}
                      aria-current={current ? "page" : undefined}
                      className={cn(
                        "block border-b-2 px-1.5 py-2.5 font-medium md:px-3",
                        // Six entries need less padding to stay on one line.
                        isAdmin && "px-1 md:px-2 lg:px-3",
                        current
                          ? "border-accent text-accent"
                          : "border-transparent text-stone-700 hover:text-stone-950",
                      )}
                    >
                      {label}
                    </Link>
                  </li>
                );
              })}
            </ul>
          </nav>
        </div>
      </header>
      <main id="main" className="mx-auto max-w-6xl px-3 py-4 sm:px-4">
        <ErrorNote error={logout.error} />
        {children}
      </main>
    </MeContext>
  );
}
