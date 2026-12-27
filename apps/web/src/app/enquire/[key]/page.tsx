import type { Metadata } from "next";
import { EnquiryForm } from "./enquiry-form";

export const metadata: Metadata = { title: "Enquiry", robots: { index: false, follow: false } };

export default function EnquirePage() {
  return <EnquiryForm />;
}
