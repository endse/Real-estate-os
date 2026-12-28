import { errorMessage } from "@/lib/api";
import { Button } from "./button";

export function Loading({ what = "Loading" }: { what?: string }) {
  return (
    <p role="status" className="py-4 text-stone-600">
      {what}…
    </p>
  );
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <p className="py-3 text-stone-600">{children}</p>;
}

/** The next page of a list, when there is one. */
export function LoadMore({
  list,
}: {
  list: { hasNextPage: boolean; isFetchingNextPage: boolean; fetchNextPage: () => unknown };
}) {
  if (!list.hasNextPage) return null;
  return (
    <Button className="mt-4" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
      {list.isFetchingNextPage ? "Loading…" : "Load more"}
    </Button>
  );
}

export function ErrorNote({ error, retry }: { error: unknown; retry?: () => void }) {
  if (!error) return null;
  return (
    <div
      role="alert"
      className="my-2 flex flex-wrap items-center gap-3 rounded-md border border-danger bg-red-50 px-3 py-2 text-danger"
    >
      <span>{typeof error === "string" ? error : errorMessage(error)}</span>
      {retry && <Button onClick={retry}>Try again</Button>}
    </div>
  );
}
