// JSON shapes of the CRM API (services/backend/app/api and app/domain).

export type Role = "admin" | "sales";

export interface Me {
  user: { id: string; email: string; full_name: string };
  role: Role;
  org_name: string;
  timezone: string;
  /** Whether AI calls can be chosen now. */
  ai_calls: boolean;
  /** A demo company, which has sample data and the demo guide. */
  demo: boolean;
}

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: Role;
  takes_visits: boolean;
  active: boolean;
}

export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}

export const LEAD_STATUSES = [
  "new",
  "contacted",
  "qualified",
  "visit_scheduled",
  "nurturing",
  "converted",
  "lost",
  "do_not_contact",
] as const;
export type LeadStatus = (typeof LEAD_STATUSES)[number];

export type PropertyType = "apartment" | "builder_floor" | "villa" | "plot";
export type Purpose = "live_in" | "investment";

export interface Requirements {
  city: string | null;
  locality: string | null;
  property_type: PropertyType | null;
  bhk: number | null;
  budget_min_inr: number | null;
  budget_max_inr: number | null;
  purpose: Purpose | null;
  timeline: string | null;
  notes: string | null;
}

export interface FieldSource {
  source: "ai_call" | "user" | "system";
  call_id: string | null;
  at: string;
}

export interface Lead extends Requirements {
  id: string;
  customer_id: string;
  phone_e164: string;
  name: string | null;
  do_not_contact_at: string | null;
  assigned_user_id: string | null;
  source: string;
  status: LeadStatus;
  field_sources: Partial<Record<keyof Requirements | "name", FieldSource>>;
  created_at: string;
  updated_at: string;
}

export interface Activity {
  id: number;
  actor_type: "user" | "ai" | "system";
  actor_user_id: string | null;
  kind: string;
  summary: string;
  created_at: string;
}

export interface LeadCall {
  id: string;
  direction: "inbound" | "outbound";
  status: string;
  end_reason: string | null;
  started_at: string;
  ended_at: string | null;
  has_recording: boolean;
  /** A call from the developer phone or from "Talk to the agent". */
  is_test?: boolean;
  /** Written for a demo company: no real call, no recording. */
  sample: boolean;
}

export interface Visit {
  id: string;
  lead_id: string;
  property_id: string;
  property_name: string;
  assigned_user_id: string;
  assigned_user_name: string;
  starts_at: string;
  ends_at: string;
  status: "booked" | "cancelled" | "attended" | "no_show";
  reference: string;
}

export interface Slot {
  starts_at: string;
  ends_at: string;
}

export interface AiCall {
  callback_id: string;
  status: CallbackStatus;
  reason: string | null;
  next_attempt_at: string | null;
  /** How many have been made. */
  attempts: number;
  call_id: string | null;
}

export interface Followup {
  id: string;
  lead_id: string;
  call_id: string | null;
  kind: "human_requested" | "confirm_details" | "callback";
  reason: string;
  due_at: string;
  status: string;
  overdue: boolean;
  handler: "person" | "ai";
  /** Its newest AI callback, if it has had one. */
  ai_call: AiCall | null;
  customer_name?: string | null;
  customer_phone?: string;
}

export interface LeadDetail {
  lead: Lead;
  timeline: Activity[];
  calls: LeadCall[];
  visits: Visit[];
  followups: Followup[];
}

export interface Property {
  id: string;
  external_ref: string;
  name: string;
  city: string;
  locality: string;
  property_type: PropertyType;
  bhk: number | null;
  carpet_area_sqft: number | null;
  price_inr: number;
  price_verified_at: string | null;
  possession: string | null;
  published: boolean;
  available: boolean;
  amenities: string[];
  purposes: Purpose[];
  /** In display order. */
  images: PropertyImage[];
  is_demo: boolean;
}

export interface PropertyImage {
  id: string;
  kind: "photo" | "floor_plan";
  caption: string | null;
  is_drawing: boolean;
  width: number;
  height: number;
}

export interface LiveCall {
  id: string;
  lead_id: string | null;
  lead_name: string | null;
  direction: "inbound" | "outbound";
  is_test: boolean;
  started_at: string;
}

export interface OrgSettings {
  agent_name: string;
  visit_minutes: number;
  price_fresh_days: number;
  lines: string[];
  browser_calls: boolean;
}

export interface Match {
  property: Property;
  price_verified: boolean;
  reasons: string[];
}

export interface Matches {
  results: Match[];
  closest: Match | null;
}

export interface Evidence {
  quote: string;
  turn: number;
}

export interface Summary {
  status: "pending" | "done" | "failed" | "skipped";
  text: string | null;
  interest: "hot" | "warm" | "cold" | "unknown" | null;
  next_step: string | null;
  requirements: (Evidence & { field: string; value: string | number | null })[] | null;
  objections: (Evidence & { text: string })[] | null;
  updated_at: string | null;
}

export interface Turn {
  speaker: "caller" | "agent";
  text: string;
  start_ms: number | null;
}

export interface CallItem extends LeadCall {
  lead_id: string | null;
  customer_name: string | null;
  customer_phone: string | null;
  metrics: { errors?: string[] } | null;
  /** Absent until the API provides summaries. */
  summary?: Summary | null;
}

export interface CallDetail extends CallItem {
  transcript: Turn[];
  telephony_provider?: string;
  voice_provider?: string;
  voice_model?: string;
}

export interface Counts {
  calls: number;
  new_leads: number;
  visits_booked: number;
}

export interface Dashboard {
  today: Counts;
  last_7_days: Counts;
  /** The last 7 days, oldest first, today last. Absent on an older server. */
  daily?: (Counts & { date: string })[];
  open_followups: number;
  overdue_followups: number;
  leads_by_status: Partial<Record<LeadStatus, number>>;
  upcoming_visits: Visit[];
  recent_calls: CallItem[];
}

export interface RowError {
  row: number;
  field: string;
  message: string;
}

export interface ImportResult {
  dry_run: boolean;
  rows: number;
  created: number;
  updated: number;
}

export type CallbackStatus =
  | "queued"
  | "dialing"
  | "in_call"
  | "done"
  | "blocked"
  | "cancelled"
  | "unreached";

export interface CallbackAttempt {
  status: "dialing" | "answered" | "completed" | "busy" | "no_answer" | "failed" | "unknown";
  started_at: string;
  call_id: string | null;
}

export interface Callback {
  id: string;
  status: CallbackStatus;
  reason: string | null;
  /** Null when the call is for a follow-up. */
  enquired_at: string | null;
  followup_id: string | null;
  /** The follow-up's reason; null for an enquiry. */
  purpose: string | null;
  next_attempt_at: string | null;
  attempts: CallbackAttempt[];
}

export interface EnquiryForm {
  key: string;
  name: string;
  consent_text: string;
  active: boolean;
}

export interface CallbackApproval {
  kind: "operator" | "dev";
  reference: string;
  approved_by: string;
  valid_from: string;
  valid_until: string;
}

export interface CallbackSettings {
  mode: "off" | "dev" | "test" | "live";
  enabled: boolean;
  caller_id: string | null;
  opens: string;
  closes: string;
  /** 0 is Monday. */
  weekdays: number[];
  consent_days: number;
  max_attempts: number;
  max_concurrent: number;
  approval: CallbackApproval | null;
  forms: EnquiryForm[];
}

/** Where the demo guide's buttons go, in a demo company. */
export interface DemoGuide {
  enquiry_key: string | null;
  /** The sample call with the most to show. */
  call_id: string | null;
}

/** What a visitor to the public form is shown. */
export interface PublicForm {
  org_name: string;
  consent_text: string;
}
