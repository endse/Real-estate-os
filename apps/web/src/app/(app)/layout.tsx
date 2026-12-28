"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { AccountMenu } from "@/components/account-menu";
import { Mark } from "@/components/mark";
import { NAV_ICONS } from "@/components/nav-icons";
import { buttonVariants } from "@/components/ui/button";
import { ErrorNote, Loading } from "@/components/ui/states";
import { api, ApiError } from "@/lib/api";
import { PRODUCT_NAME } from "@/lib/brand";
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
  const current = (href: string) => (href === "/" ? path === "/" : path.startsWith(href));
  const page = (href: string) => (current(href) ? ("page" as const) : undefined);
  const demo = me.data.demo;
  const tabs = [...NAV, ...(isAdmin ? ([["/settings", "Settings"]] as const) : [])];

  return (
    <MeContext value={me.data}>
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-50 focus:rounded-full focus:bg-sheet focus:px-4 focus:py-2"
      >
        Skip to content
      </a>

      <header className="mx-auto flex max-w-[90rem] items-center gap-3 px-4 md:max-lg:gap-2 pt-[calc(env(safe-area-inset-top)+0.875rem)] md:px-6 md:pt-[1.125rem] lg:px-12">
        <div className="flex min-w-0 flex-1 items-center gap-2.5 md:max-lg:gap-2 lg:gap-3.5">
          <Mark className="size-[2.375rem] shrink-0" />
          <div className="min-w-0 leading-tight">
            <p className="truncate font-bold md:max-lg:hidden">{PRODUCT_NAME}</p>
            <p className="truncate text-[0.8125rem] text-sub">{me.data.org_name}</p>
          </div>
        </div>
        <nav aria-label="Main" className="hidden shrink-0 md:block">
          <ul className="flex gap-0.5 rounded-full bg-sheet lg:gap-1 p-[0.3125rem] shadow-card">
            {tabs.map(([href, label]) => (
              <li key={href}>
                <Link
                  href={href}
                  aria-current={page(href)}
                  className={cn(
                    "block whitespace-nowrap rounded-full px-2 py-2 font-semibold lg:px-[1.125rem]",
                    // Room for the guide link beside the account button.
                    demo && "lg:max-xl:px-3",
                    current(href) ? "bg-ink text-sheet" : "hover:bg-blush",
                  )}
                >
                  {label}
                </Link>
              </li>
            ))}
          </ul>
        </nav>
        <div className="flex shrink-0 items-center justify-end gap-2 md:flex-1">
          {demo && (
            // Narrower than this the tabs need the room: the account menu has the link.
            <Link
              href="/guide"
              aria-current={page("/guide")}
              className={cn(
                buttonVariants({ variant: current("/guide") ? "selected" : "outline" }),
                "whitespace-nowrap max-lg:hidden",
              )}
            >
              Demo guide
            </Link>
          )}
          <AccountMenu
            name={me.data.user.full_name}
            isAdmin={isAdmin}
            demo={demo}
            busy={logout.isPending}
            onSignOut={() => logout.mutate()}
          />
        </div>
      </header>

      <nav
        aria-label="Main"
        data-tabbar
        className="fixed inset-x-0 bottom-0 z-20 bg-sheet pb-[env(safe-area-inset-bottom)] shadow-[0_-6px_24px_#b0405022] md:hidden"
      >
        <ul className="grid grid-cols-5">
          {NAV.map(([href, label]) => (
            <li key={href} className="min-w-0">
              <Link
                href={href}
                aria-current={page(href)}
                className={cn(
                  "flex h-14 flex-col items-center justify-center gap-0.5 text-xs font-semibold focus-visible:-outline-offset-4",
                  current(href) ? "text-accent" : "text-sub",
                )}
              >
                <span className={cn("rounded-full px-3 py-0.5", current(href) && "bg-coral-soft")}>
                  {NAV_ICONS[href]}
                </span>
                {label}
              </Link>
            </li>
          ))}
        </ul>
      </nav>

      <main
        id="main"
        className="mx-auto max-w-[90rem] px-4 pb-[calc(var(--tabbar)+var(--actionbar)+1.5rem)] pt-4 md:px-6 md:pb-12 md:pt-6 lg:px-12"
      >
        <ErrorNote error={logout.error} />
        {children}
      </main>
    </MeContext>
  );
}
