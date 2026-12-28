"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/lib/api";
import { money } from "@/lib/format";
import type { Property } from "@/lib/types";
import { Button } from "./ui/button";
import { Confirm } from "./ui/dialog";
import { ErrorNote } from "./ui/states";

/** Publish, sold out and verify price. Taking a listing away from callers asks first. */
export function AdminActions({ property }: { property: Property }) {
  const client = useQueryClient();
  const [asking, setAsking] = useState<"verify" | "unpublish" | "sold" | null>(null);
  const done = async () => {
    await Promise.all([
      client.invalidateQueries({ queryKey: ["properties"] }),
      client.invalidateQueries({ queryKey: ["matches"] }),
    ]);
    setAsking(null);
  };
  const patch = useMutation({
    mutationFn: (json: { published?: boolean; available?: boolean }) =>
      api(`/properties/${property.id}`, { method: "PATCH", json }),
    onSuccess: done,
  });
  const verify = useMutation({
    mutationFn: () => api(`/properties/${property.id}/verify-price`, { method: "POST" }),
    onSuccess: done,
  });
  const close = () => {
    patch.reset();
    verify.reset();
    setAsking(null);
  };
  const about = <span className="sr-only">: {property.name}</span>;
  return (
    <div className="flex flex-wrap gap-2">
      <Button
        disabled={patch.isPending}
        onClick={() =>
          property.published ? setAsking("unpublish") : patch.mutate({ published: true })
        }
      >
        {property.published ? "Unpublish" : "Publish"}
        {about}
      </Button>
      <Button
        disabled={patch.isPending}
        onClick={() => (property.available ? setAsking("sold") : patch.mutate({ available: true }))}
      >
        {property.available ? "Mark sold out" : "Mark available"}
        {about}
      </Button>
      <Button onClick={() => setAsking("verify")}>Verify price{about}</Button>
      {!asking && <ErrorNote error={patch.error} />}
      {asking === "verify" && (
        <Confirm
          title="Is this price still correct?"
          confirmLabel="Yes, I have checked it"
          busy={verify.isPending}
          error={verify.error}
          onClose={close}
          onConfirm={() => verify.mutate()}
        >
          <p>
            {property.name}: {money(property.price_inr)}
          </p>
        </Confirm>
      )}
      {(asking === "unpublish" || asking === "sold") && (
        <Confirm
          title={asking === "sold" ? "Mark as sold out?" : "Unpublish this property?"}
          confirmLabel={asking === "sold" ? "Yes, it is sold out" : "Yes, unpublish"}
          busy={patch.isPending}
          error={patch.error}
          onClose={close}
          onConfirm={() =>
            patch.mutate(asking === "sold" ? { available: false } : { published: false })
          }
        >
          <p>{property.name} will no longer be offered to callers.</p>
        </Confirm>
      )}
    </div>
  );
}
