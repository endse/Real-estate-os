import Link from "next/link";
import { Notice } from "@/components/notice";
import { buttonVariants } from "@/components/ui/button";

export default function NotFound() {
  return (
    <Notice title="Page not found" text="There is nothing at this address. Check the link.">
      <Link href="/" className={buttonVariants({ variant: "primary" })}>
        Go to the start page
      </Link>
    </Notice>
  );
}
