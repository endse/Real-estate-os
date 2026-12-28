"use client";

/* eslint-disable @next/next/no-img-element -- the API serves its own sizes, behind the session. */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Gallery } from "@/components/gallery";
import { AdminActions } from "@/components/property-admin";
import { PropertyForm } from "@/components/property-form";
import { DemoBadge, DrawingTag, imageAlt, imageUrl, Placeholder } from "@/components/property-image";
import { ImagesAdmin } from "@/components/property-images-admin";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, PageHeader } from "@/components/ui/card";
import { ErrorNote, Loading } from "@/components/ui/states";
import { api } from "@/lib/api";
import { date, money, words } from "@/lib/format";
import { useMe } from "@/lib/session";
import { cn } from "@/lib/utils";
import type { Property } from "@/lib/types";

function Details({ property }: { property: Property }) {
  const { zone } = useMe();
  const rows: [string, string | null][] = [
    ["Reference", property.external_ref],
    ["Type", words(property.property_type)],
    ["BHK", property.bhk ? String(property.bhk) : null],
    ["Carpet area", property.carpet_area_sqft ? `${property.carpet_area_sqft} sq ft` : null],
    ["Possession", property.possession],
    ["Suits", property.purposes.map((p) => (p === "live_in" ? "Living in" : "Investment")).join(", ")],
    ["Amenities", property.amenities.join(", ")],
  ];
  return (
    <Card title="Details">
      <p className="figure !text-[1.875rem] [overflow-wrap:anywhere]">{money(property.price_inr)}</p>
      <p className="mb-3 text-[0.8125rem] text-stone-600">
        {property.price_verified_at
          ? `Price verified ${date(property.price_verified_at, zone)}`
          : "Price never verified"}
      </p>
      <dl className="grid grid-cols-[7rem_minmax(0,1fr)] gap-x-3 gap-y-1.5">
        {rows.map(
          ([label, value]) =>
            value && (
              <div key={label} className="contents">
                <dt className="text-stone-600">{label}</dt>
                <dd className="[overflow-wrap:anywhere]">{value}</dd>
              </div>
            ),
        )}
      </dl>
    </Card>
  );
}

function View({ property }: { property: Property }) {
  const { isAdmin } = useMe();
  const [editing, setEditing] = useState(false);
  const photos = property.images.filter((image) => image.kind === "photo");
  const plans = property.images.filter((image) => image.kind === "floor_plan");
  return (
    <>
      <PageHeader title={property.name}>
        <p className="[overflow-wrap:anywhere]">
          {property.locality}, {property.city}
        </p>
        <p className="mt-2 flex flex-wrap gap-2">
          <Badge tone={property.published ? "good" : "neutral"}>
            {property.published ? "Published" : "Not published"}
          </Badge>
          <Badge tone={property.available ? "good" : "warn"}>
            {property.available ? "Available" : "Not available"}
          </Badge>
          <DemoBadge property={property} />
        </p>
      </PageHeader>
      {/* On phones the two columns dissolve: photos, details, floor plan, then managing. */}
      <div className="flex flex-col gap-4 md:gap-[1.375rem] lg:grid lg:grid-cols-[minmax(0,1fr)_22rem] lg:items-start">
        <div className="flex min-w-0 flex-col gap-[1.375rem] max-lg:contents">
          {/* Side by side on a wide screen, where one photo would fill the height. */}
          <div
            className={cn(
              "max-lg:contents lg:grid lg:items-start lg:gap-[1.375rem]",
              plans.length > 0 && "xl:grid-cols-2",
            )}
          >
          <Card title="Photos" className="max-lg:order-1">
            {photos.length ? (
              <Gallery images={photos} name={property.name} />
            ) : (
              <div className="aspect-[4/3] overflow-hidden rounded-md">
                <Placeholder label={`No photo of ${property.name}`} />
              </div>
            )}
          </Card>
          {plans.length > 0 && (
            <Card title="Floor plan" className="max-lg:order-3">
              <ul className="mx-auto flex max-w-2xl flex-col gap-3">
                {plans.map((plan) => (
                  <li key={plan.id}>
                    <figure>
                      <a
                        href={imageUrl(plan, "full")}
                        target="_blank"
                        rel="noreferrer"
                        aria-label={`Open ${imageAlt(plan, property.name)} in a new tab`}
                        className="relative block overflow-hidden rounded-md bg-stone-100"
                      >
                        <img
                          src={imageUrl(plan, "full")}
                          width={plan.width}
                          height={plan.height}
                          alt={imageAlt(plan, property.name)}
                          loading="lazy"
                          className="h-auto w-full"
                        />
                        <DrawingTag image={plan} />
                      </a>
                      {plan.caption && (
                        <figcaption className="mt-1.5 [overflow-wrap:anywhere]">{plan.caption}</figcaption>
                      )}
                    </figure>
                  </li>
                ))}
              </ul>
            </Card>
          )}
          </div>
          {isAdmin && (
            <div className="min-w-0 max-lg:order-5">
              <ImagesAdmin property={property} />
            </div>
          )}
        </div>
        <div className="flex min-w-0 flex-col gap-[1.375rem] max-lg:contents lg:sticky lg:top-4">
          <div className="min-w-0 max-lg:order-2">
            <Details property={property} />
          </div>
          {isAdmin && (
            <Card title="Manage listing" className="max-lg:order-4">
              <div className="flex flex-col items-start gap-2">
                <Button variant="primary" onClick={() => setEditing(true)}>
                  Edit details
                </Button>
                <AdminActions property={property} />
              </div>
            </Card>
          )}
        </div>
      </div>
      {editing && (
        <PropertyForm property={property} onClose={() => setEditing(false)} onSaved={() => setEditing(false)} />
      )}
    </>
  );
}

export default function PropertyPage() {
  const { id } = useParams<{ id: string }>();
  const property = useQuery({
    queryKey: ["properties", "one", id],
    queryFn: () => api<Property>(`/properties/${id}`),
  });
  if (property.isLoading) return <Loading what="Loading property" />;
  return (
    <>
      <p className="mb-2">
        <Link href="/properties" className="link inline-flex min-h-11 items-center md:min-h-0">
          All properties
        </Link>
      </p>
      <ErrorNote error={property.error} retry={() => void property.refetch()} />
      {property.data && <View property={property.data} />}
    </>
  );
}
