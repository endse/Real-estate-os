import type { Property, PropertyImage } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "./ui/badge";

export const imageUrl = (image: PropertyImage, size: "thumb" | "full") =>
  `/api/property-images/${image.id}?size=${size}`;

export function imageAlt(image: PropertyImage, name: string): string {
  const what = image.kind === "floor_plan" ? "Floor plan" : "Photo";
  const subject = image.is_drawing ? `Drawing, ${what.toLowerCase()}` : what;
  return image.caption ? `${subject} of ${name}: ${image.caption}` : `${subject} of ${name}`;
}

/** The first photo, or the first image of any kind. */
export const frontImage = (property: Property) =>
  property.images.find((image) => image.kind === "photo") ?? property.images[0];

export const DemoBadge = ({ property }: { property: Property }) =>
  property.is_demo ? <Badge tone="accent">Demo</Badge> : null;

export function DrawingTag({ image }: { image: PropertyImage }) {
  return image.is_drawing ? (
    <span className="pointer-events-none absolute top-2 left-2 rounded-full bg-ink px-2 text-xs font-semibold text-sheet">
      Drawing
    </span>
  ) : null;
}

export function Placeholder({ label = "No image" }: { label?: string }) {
  return (
    <svg
      viewBox="0 0 160 120"
      role="img"
      aria-label={label}
      className="size-full bg-stone-100 text-stone-400"
      fill="none"
      stroke="currentColor"
      strokeWidth="3"
      strokeLinejoin="round"
      strokeLinecap="round"
    >
      <path d="M48 66 80 40l32 26v28H48zM70 94V76h20v18M30 94h100" />
    </svg>
  );
}

/** A property's front image at 4:3, or a drawn placeholder. */
export function FrontImage({ property, className }: { property: Property; className?: string }) {
  const image = frontImage(property);
  return (
    <div className={cn("relative aspect-[4/3] overflow-hidden bg-stone-100", className)}>
      {image ? (
        // The API serves its own sizes, behind the session cookie.
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={imageUrl(image, "thumb")}
          width={image.width}
          height={image.height}
          alt={imageAlt(image, property.name)}
          loading="lazy"
          className={cn("size-full", image.kind === "floor_plan" ? "object-contain" : "object-cover")}
        />
      ) : (
        <Placeholder label={`No image of ${property.name}`} />
      )}
      {image && <DrawingTag image={image} />}
    </div>
  );
}
