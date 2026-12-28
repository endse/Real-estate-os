import type {
  Activity,
  Callback,
  CallbackSettings,
  CallDetail,
  Followup,
  Lead,
  Me,
  Property,
  PropertyImage,
  Summary,
  User,
  Visit,
} from "../src/lib/types";

export const NOW = "2026-12-28T11:00:00+05:30"; // a Monday

export const id = (kind: number, n: number) =>
  `${kind}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

export const ADMIN_ID = id(1, 1);
export const SALES_ID = id(1, 2);

export const me = (role: "admin" | "sales"): Me => ({
  user: {
    id: role === "admin" ? ADMIN_ID : SALES_ID,
    email: `${role}@example.test`,
    full_name: role === "admin" ? "Meera Kapoor" : "Rohit Sharma",
  },
  role,
  org_name: "Aravalli Homes",
  timezone: "Asia/Kolkata",
  ai_calls: true,
  demo: false,
});

export const users: User[] = [
  { id: ADMIN_ID, email: "admin@example.test", full_name: "Meera Kapoor", role: "admin", takes_visits: false, active: true },
  { id: SALES_ID, email: "sales@example.test", full_name: "Rohit Sharma", role: "sales", takes_visits: true, active: true },
];

const at = (day: number, clock: string) =>
  `2026-12-${String(day).padStart(2, "0")}T${clock}:00+05:30`;

function lead(n: number, over: Partial<Lead>): Lead {
  return {
    id: id(2, n),
    customer_id: id(3, n),
    phone_e164: `+91980000010${n}`,
    name: null,
    do_not_contact_at: null,
    assigned_user_id: SALES_ID,
    source: "inbound_call",
    status: "new",
    city: null,
    locality: null,
    property_type: null,
    bhk: null,
    budget_min_inr: null,
    budget_max_inr: null,
    purpose: null,
    timeline: null,
    notes: null,
    field_sources: {},
    created_at: at(26, "10:15"),
    updated_at: at(27, "18:40"),
    ...over,
  };
}

const ai = { source: "ai_call" as const, call_id: id(5, 1), at: at(27, "18:40") };
const person = { source: "user" as const, call_id: null, at: at(27, "19:00") };

export const leads = (): Lead[] => [
  lead(1, {
    name: "Anita Verma",
    status: "qualified",
    city: "Gurugram",
    locality: "Sector 65",
    property_type: "apartment",
    bhk: 3,
    budget_min_inr: 9_000_000,
    budget_max_inr: 12_500_000,
    purpose: "live_in",
    timeline: "3 महीने के अंदर",
    notes: "Park facing flat chahiye. School paas mein hona chahiye.",
    field_sources: {
      name: ai,
      city: ai,
      locality: ai,
      bhk: ai,
      budget_max_inr: ai,
      budget_min_inr: person,
      notes: person,
      property_type: ai,
      purpose: ai,
      timeline: ai,
    },
  }),
  lead(2, {
    name: "Sanjay Malhotra",
    status: "visit_scheduled",
    city: "Gurugram",
    bhk: 2,
    budget_max_inr: 8_500_000,
    assigned_user_id: ADMIN_ID,
  }),
  lead(3, { name: "प्रिया सिंह", status: "contacted", city: "Noida", assigned_user_id: null }),
  lead(4, { status: "new" }),
];

export const image = (n: number, over: Partial<PropertyImage> = {}): PropertyImage => ({
  id: id(9, n),
  kind: "photo",
  caption: null,
  is_drawing: false,
  width: 480,
  height: 360,
  ...over,
});

export const properties = (): Property[] =>
  [
    ["AH-101", "Green Valley Residency", "Sector 65", 3, 11_800_000, at(20, "12:00"), true, true],
    ["AH-102", "Palm Heights", "Sohna Road", 2, 8_250_000, null, true, true],
    ["AH-103", "Aravalli Greens Floors", "Sector 57", 3, 14_500_000, at(2, "09:30"), false, true],
    ["AH-104", "Lake View Towers", "Sector 82", 4, 22_500_000, at(15, "15:00"), true, false],
  ].map(([ref, name, locality, bhk, price, verified, published, available], n) => ({
    id: id(4, n + 1),
    external_ref: ref as string,
    name: name as string,
    city: "Gurugram",
    locality: locality as string,
    property_type: "apartment" as const,
    bhk: bhk as number,
    carpet_area_sqft: 900 + n * 250,
    price_inr: price as number,
    price_verified_at: verified as string | null,
    possession: n % 2 ? "June 2027" : "Ready to move",
    published: published as boolean,
    available: available as boolean,
    amenities: ["Lift", "Power backup"],
    purposes: ["live_in" as const, "investment" as const],
    // The last one has no image; the first is a demo listing with drawings.
    images:
      n === 3
        ? []
        : n === 0
          ? [image(1, { is_drawing: true }), image(2, { is_drawing: true, kind: "floor_plan" })]
          : [image(n * 10, { caption: "Front view" })],
    is_demo: n === 0,
  }));

function visit(n: number, over: Partial<Visit>): Visit {
  return {
    id: id(6, n),
    lead_id: id(2, 2),
    property_id: id(4, 2),
    property_name: "Palm Heights",
    assigned_user_id: SALES_ID,
    assigned_user_name: "Rohit Sharma",
    starts_at: at(29, "11:00"),
    ends_at: at(29, "12:00"),
    status: "booked",
    reference: `V-48${n}1`,
    ...over,
  };
}

export const visits = (): Visit[] => [
  visit(1, {}),
  visit(2, {
    lead_id: id(2, 1),
    property_id: id(4, 1),
    property_name: "Green Valley Residency",
    starts_at: at(31, "16:00"),
    ends_at: at(31, "17:00"),
  }),
  visit(3, { lead_id: id(2, 3), starts_at: at(28, "09:00"), ends_at: at(28, "10:00") }),
];

export const followups = (): Followup[] => [
  {
    id: id(7, 1),
    lead_id: id(2, 1),
    call_id: id(5, 1),
    kind: "callback",
    reason: "शाम को 6 बजे call करना है, payment plan समझाना है।",
    due_at: at(27, "18:00"),
    status: "open",
    overdue: true,
    handler: "person",
    ai_call: null,
    customer_name: "Anita Verma",
    customer_phone: "+919800000101",
  },
  {
    id: id(7, 2),
    lead_id: id(2, 3),
    call_id: null,
    kind: "confirm_details",
    reason: "Budget confirm karna hai.",
    due_at: at(29, "10:00"),
    status: "open",
    overdue: false,
    handler: "person",
    ai_call: null,
    customer_name: "प्रिया सिंह",
    customer_phone: "+919800000103",
  },
];

export const doneSummary = (): Summary => ({
  status: "done",
  text: "Anita is looking for a 3 BHK in Sector 65 to live in. She liked Green Valley but is worried about the price.",
  interest: "hot",
  next_step: "Call today evening with the payment plan and confirm a Saturday site visit.",
  requirements: [
    { field: "bhk", value: 3, quote: "तीन BHK चाहिए", turn: 1 },
    { field: "budget_max_inr", value: 12_500_000, quote: "सवा करोड़ तक", turn: 3 },
  ],
  objections: [{ text: "Price feels high", quote: "rate थोड़ा ज़्यादा लग रहा है", turn: 5 }],
  updated_at: at(27, "18:42"),
});

const SPOKEN: [("caller" | "agent"), string][] = [
  ["agent", "नमस्ते, Aravalli Homes में आपका स्वागत है। मैं आपकी कैसे मदद कर सकती हूँ?"],
  ["caller", "Hello, मुझे Sector 65 के आसपास तीन BHK चाहिए।"],
  ["agent", "ज़रूर। आपका budget कितना है?"],
  ["caller", "लगभग सवा करोड़ तक देख रहे हैं।"],
  ["agent", "Green Valley Residency में 3 BHK ₹1.18 crore में उपलब्ध है।"],
  ["caller", "अच्छा है, लेकिन rate थोड़ा ज़्यादा लग रहा है।"],
  ["agent", "मैं payment plan के बारे में हमारी team से call करवा सकती हूँ।"],
  ["caller", "Haan, shaam ko call karwa dijiye. Saturday ko visit bhi dekh lenge."],
];

export const calls = (): CallDetail[] => [
  {
    id: id(5, 1),
    lead_id: id(2, 1),
    direction: "inbound",
    status: "completed",
    end_reason: "caller_hangup",
    started_at: at(27, "18:32"),
    ended_at: at(27, "18:39"),
    has_recording: true,
    sample: false,
    customer_name: "Anita Verma",
    customer_phone: "+919800000101",
    metrics: { errors: [] },
    summary: doneSummary(),
    transcript: SPOKEN.map(([speaker, text], n) => ({ speaker, text, start_ms: n * 12_000 })),
  },
  {
    id: id(5, 2),
    lead_id: id(2, 3),
    direction: "inbound",
    status: "completed",
    end_reason: "caller_hangup",
    started_at: at(27, "12:05"),
    ended_at: at(27, "12:07"),
    has_recording: false,
    sample: false,
    customer_name: "प्रिया सिंह",
    customer_phone: "+919800000103",
    metrics: { errors: ["caller words without any sound"] },
    summary: { ...doneSummary(), status: "pending", text: null, interest: null, next_step: null, requirements: [], objections: [] },
    transcript: [{ speaker: "caller", text: "Noida mein flat dekhna hai.", start_ms: 2000 }],
  },
  {
    id: id(5, 3),
    lead_id: id(2, 2),
    direction: "outbound",
    status: "failed",
    end_reason: "provider_error",
    started_at: at(26, "16:20"),
    ended_at: at(26, "16:21"),
    has_recording: false,
    sample: false,
    customer_name: "Sanjay Malhotra",
    customer_phone: "+919800000102",
    metrics: null,
    summary: { ...doneSummary(), status: "failed", text: null, interest: null },
    transcript: [],
  },
];

export const timeline: Activity[] = [
  {
    id: 2,
    actor_type: "ai",
    actor_user_id: null,
    kind: "requirements_updated",
    summary: "Updated city, locality, bhk, budget_max_inr.",
    created_at: at(27, "18:40"),
  },
  {
    id: 1,
    actor_type: "system",
    actor_user_id: null,
    kind: "lead_created",
    summary: "Lead created.",
    created_at: at(26, "10:15"),
  },
];

export const FORM_KEY = "frm_test_0001";
export const CONSENT =
  "Test consent wording: I agree to be called about this enquiry by an AI assistant.";

export const callbackSettings = (): CallbackSettings => ({
  mode: "test",
  enabled: false,
  caller_id: "+918000000000",
  opens: "10:00",
  closes: "19:00",
  weekdays: [0, 1, 2, 3, 4, 5],
  consent_days: 7,
  max_attempts: 3,
  max_concurrent: 2,
  approval: {
    kind: "operator",
    reference: "REF-TEST-1",
    approved_by: "Operator desk",
    valid_from: at(1, "00:00"),
    valid_until: at(31, "23:00"),
  },
  forms: [{ key: FORM_KEY, name: "Website enquiry", consent_text: CONSENT, active: true }],
});

export const callback = (over: Partial<Callback> = {}): Callback => ({
  id: id(8, 1),
  status: "queued",
  reason: null,
  enquired_at: at(28, "09:30"),
  followup_id: null,
  purpose: null,
  next_attempt_at: at(29, "10:00"),
  attempts: [{ status: "no_answer", started_at: at(28, "09:45"), call_id: id(5, 1) }],
  ...over,
});

/** A call written for a demo company: finished, summarised, never recorded. */
export const sampleCall = (): CallDetail => ({
  ...calls()[0],
  id: id(5, 90),
  has_recording: false,
  sample: true,
  metrics: null,
  telephony_provider: "sample",
  voice_provider: "sample",
  voice_model: "sample",
});
