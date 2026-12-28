"use client";

import { Notice } from "@/components/notice";
import { Button } from "@/components/ui/button";

export default function ErrorPage({ reset }: { reset: () => void }) {
  return (
    <Notice title="Something went wrong" text="This page could not be shown.">
      <Button variant="primary" onClick={reset}>
        Try again
      </Button>
    </Notice>
  );
}
