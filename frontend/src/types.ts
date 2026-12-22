export type LanguageCode = "en" | "hinglish" | "hi" | "ta";

export type MessageSender = "agent" | "customer" | "ops" | "system";

export interface ChatMessage {
  id: number | string;
  sender: MessageSender;
  text: string;
  created_at: string | null;
}

export interface OpsMessage extends ChatMessage {
  masked_text: string | null;
}

export interface ChatState {
  awb: string;
  awb_last4: string;
  brand: string;
  reason_code: string;
  cod_amount: number | null;
  status: string;
  opted_out: boolean;
  conversation_id: string;
  state: string;
  language: LanguageCode | string;
  human_takeover: boolean;
  outcome: string | null;
  messages: ChatMessage[];
}

export interface OpsMetrics {
  total_shipments: number;
  total_contacted: number;
  resolved: number;
  rescued: number;
  rescued_pct: number;
  escalated: number;
  escalated_writes: number;
  opted_out: number;
  human_takeover_active: number;
  median_time_to_resolve_minutes: number | null;
  actual_pilot_llm_cost_inr: number;
  actual_pilot_infra_cost_inr: number;
  actual_pilot_voice_cost_inr: number;
  actual_voice_calls_count: number;
  actual_voice_cost_per_call_inr: number | null;
  actual_pilot_total_cost_inr: number;
  actual_llm_cost_per_rescued_inr: number | null;
  actual_cost_per_rescued_inr: number | null;
  whatsapp_session_cost_range_inr: [number, number];
  projected_whatsapp_cost_per_rescued_inr_low: number | null;
  projected_whatsapp_cost_per_rescued_inr_high: number | null;
  rescue_cost_ceiling_inr: number;
  projected_whatsapp_within_ceiling: boolean | null;
  cost_scope_note: string;
}

export interface ShipmentListItem {
  awb: string;
  ndr_id: string;
  brand: string;
  reason_code: string;
  city: string | null;
  cod_amount: number | null;
  payment_mode: string | null;
  attempt_no: number | null;
  status: string;
  opted_out: boolean;
  language: string;
  conversation_id: string | null;
  conversation_state: string;
  human_takeover: boolean;
  outcome: string | null;
  reminder_sent_at: string | null;
  last_message: string | null;
  last_message_sender: string | null;
  updated_at: string | null;
}

export interface ShipmentListResponse {
  items: ShipmentListItem[];
  count: number;
  total_matching?: number;
  offset?: number;
  has_more?: boolean;
  next_cursor?: string | null;
  facets: {
    brands: string[];
    reason_codes: string[];
    languages: string[];
  };
  synced_at: string | null;
}

export interface ShipmentDetailAddress {
  line1?: string | null;
  landmark?: string | null;
  city?: string | null;
  pincode?: string | null;
  state?: string | null;
  [key: string]: unknown;
}

export interface TimelineEventItem {
  id: number | string;
  event_type: string;
  actor: string;
  metadata: Record<string, unknown> | null;
  created_at: string | null;
}

export interface PendingWriteItem {
  action_intent_id: string;
  idempotency_key: string;
  action: string;
  status: string;
  attempts: number;
  last_http_status: number | null;
  last_error: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface VoiceCallItem {
  id: string;
  action_intent_id: string;
  idempotency_key: string;
  awb: string;
  conversation_id: string | null;
  provider: string;
  provider_call_id: string | null;
  status: string;
  outcome: string | null;
  language: string;
  script_text: string | null;
  summary: string | null;
  duration_sec: number;
  cost_inr: number;
  outcome_write_intent_id: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface VoiceFallbackResponse {
  voice_call: VoiceCallItem;
  created: boolean;
  idempotent: boolean;
}

export interface ShipmentDetailResponse {
  shipment: {
    awb: string;
    ndr_id: string;
    brand: string;
    reason_code: string;
    courier_remark: string | null;
    attempt_no: number | null;
    attempted_at: string | null;
    payment_mode: string | null;
    cod_amount: number | null;
    customer_name: string | null;
    phone_ref: string | null;
    preferred_language: string | null;
    address: ShipmentDetailAddress | null;
    items: Array<Record<string, unknown>> | null;
    status: string;
    opted_out: boolean;
    last_reconciled_at: string | null;
  };
  conversation: {
    id: string;
    channel: string;
    state: string;
    language: string;
    human_takeover: boolean;
    outcome: string | null;
    reminder_sent_at: string | null;
    collected_summary: {
      has_line1: boolean;
      has_landmark: boolean;
      pincode: string | null;
      pending_action: string | null;
    };
    created_at: string | null;
    updated_at: string | null;
    resolved_at: string | null;
  } | null;
  messages: OpsMessage[];
  timeline: TimelineEventItem[];
  pending_writes: PendingWriteItem[];
  voice_calls: VoiceCallItem[];
  synced_at: string | null;
}

export interface RetryWriteResponse {
  action_intent_id: string;
  idempotency_key: string;
  outcome: string;
  reconciled: boolean;
  attempts: number;
  error: string | null;
}

export type OpsActionName = "reattempt" | "address" | "payment_mode" | "rto";

export interface OpsActionPayload {
  action: OpsActionName;
  confirmed?: boolean;
  date?: string;
  slot?: string;
  note?: string;
  line1?: string;
  landmark?: string;
  city?: string;
  pincode?: string;
  reason?: string;
  actor?: string;
}

export interface OpsActionResponse {
  action_intent_id: string;
  idempotency_key: string;
  action: string;
  outcome: string;
  reconciled: boolean;
  confirmed: boolean;
  attempts: number;
  error: string | null;
}

export interface BrandConfigItem {
  brand: string;
  tone: string;
  allowed_actions: string[];
  languages: string[];
  escalation_note: string | null;
  updated_at: string | null;
}

export interface BrandConfigListResponse {
  items: BrandConfigItem[];
  count: number;
  actions: string[];
  languages: string[];
}

export interface BrandConfigUpdatePayload {
  tone: string;
  allowed_actions: string[];
  languages: string[];
  escalation_note: string | null;
}

export interface ShipmentFilters {
  reason_code?: string;
  status?: string;
  brand?: string;
  language?: string;
  escalated?: string; // "", "true", "false"
  opted_out?: string; // "", "true", "false"
  needs_attention?: string; // "", "true"
  q?: string;
}
