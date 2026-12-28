"use client";

/* eslint-disable @next/next/no-img-element -- the API serves its own sizes, behind the session. */
import { useRef, useState } from "react";
import type { PropertyImage } from "@/lib/types";
import { cn } from "@/lib/utils";
import { DrawingTag, imageAlt, imageUrl } from "./property-image";
import { Button } from "./ui/button";

const SWIPE = 40;

/** One large photo at a time: buttons, arrow keys, thumbnails or a swipe. */
export function Gallery({ images, name }: { images: PropertyImage[]; name: string }) {
  const [chosen, setChosen] = useState(0);
  const from = useRef<number | null>(null);
  const index = Math.min(chosen, images.length - 1);
  const image = images[index];
  const many = images.length > 1;
  const show = (next: number) => setChosen((next + images.length) % images.length);
  return (
    <div
      role="group"
      aria-label={`Photos of ${name}`}
      onKeyDown={(event) => {
        if (!many || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
        event.preventDefault();
        show(index + (event.key === "ArrowRight" ? 1 : -1));
      }}
    >
      <figure>
        <div
          data-testid="gallery-frame"
          tabIndex={many ? 0 : undefined}
          className="relative aspect-[4/3] touch-pan-y select-none overflow-hidden rounded-md bg-stone-100"
          onPointerDown={(event) => (from.current = event.clientX)}
          onPointerCancel={() => (from.current = null)}
          onPointerUp={(event) => {
            const moved = from.current === null ? 0 : event.clientX - from.current;
            from.current = null;
            if (many && Math.abs(moved) > SWIPE) show(index + (moved < 0 ? 1 : -1));
          }}
        >
          <img
            key={image.id}
            src={imageUrl(image, "full")}
            width={image.width}
            height={image.height}
            alt={imageAlt(image, name)}
            draggable={false}
            className="size-full object-contain"
          />
          <DrawingTag image={image} />
        </div>
        {image.caption && (
          <figcaption className="mt-1.5 [overflow-wrap:anywhere]">{image.caption}</figcaption>
        )}
      </figure>
      {many && (
        <>
          <div className="mt-2 flex items-center justify-between gap-2">
            <Button onClick={() => show(index - 1)}>Previous photo</Button>
            <p aria-live="polite" className="text-center tabular-nums">
              {index + 1} of {images.length}
            </p>
            <Button onClick={() => show(index + 1)}>Next photo</Button>
          </div>
          <ul className="mt-2 flex flex-wrap gap-2">
            {images.map((item, n) => (
              <li key={item.id}>
                <button
                  type="button"
                  aria-label={`Show photo ${n + 1}`}
                  aria-current={n === index ? "true" : undefined}
                  onClick={() => setChosen(n)}
                  className={cn(
                    "block h-14 w-[4.75rem] overflow-hidden rounded-sm border-[3px]",
                    n === index ? "border-ink" : "border-transparent",
                  )}
                >
                  <img
                    src={imageUrl(item, "thumb")}
                    width={item.width}
                    height={item.height}
                    alt=""
                    loading="lazy"
                    className="size-full object-cover"
                  />
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
