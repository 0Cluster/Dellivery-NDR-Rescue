import type {
  BrandConfigItem,
  BrandConfigListResponse,
  BrandConfigUpdatePayload,
  ChatState,
  OpsMetrics,
  OpsActionPayload,
  OpsActionResponse,
  OpsMessage,
  RetryWriteResponse,
  ShipmentDetailResponse,
  ShipmentFilters,
  ShipmentListResponse,
  VoiceFallbackResponse,
} from "./types";

const RAW_BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "";
const API_BASE = RAW_BASE.replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const url = `${API_BASE}${path}`;
  const res = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });

  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const data = await res.json();
      if (data && typeof data.detail === "string") {
        detail = data.detail;
      } else if (data && data.detail && typeof data.detail === "object") {
        const nested = data.detail as { message?: string; code?: string };
        detail = nested.message ?? nested.code ?? detail;
      }
    } catch {
      // ignore non-json error body
    }
    throw new ApiError(res.status, detail);
  }

  return (await res.json()) as T;
}

export const api = {
  getOpsMetrics(): Promise<OpsMetrics> {
    return request<OpsMetrics>("/api/ops/metrics");
  },

  listOpsShipments(
    filters: ShipmentFilters = {},
    options: { cursor?: string | null; limit?: number } = {},
  ): Promise<ShipmentListResponse> {
    const params = new URLSearchParams();
    if (filters.reason_code) params.set("reason_code", filters.reason_code);
    if (filters.status) params.set("conversation_state", filters.status);
    if (filters.brand) params.set("brand", filters.brand);
    if (filters.language) params.set("language", filters.language);
    if (filters.escalated === "true" || filters.escalated === "false") {
      params.set("escalated", filters.escalated);
    }
    if (filters.opted_out === "true" || filters.opted_out === "false") {
      params.set("opted_out", filters.opted_out);
    }
    if (filters.needs_attention === "true") {
      params.set("needs_attention", "true");
    }
    if (filters.q && filters.q.trim()) params.set("q", filters.q.trim());
    if (options.cursor) params.set("cursor", options.cursor);
    params.set("limit", String(options.limit ?? 50));
    const qs = params.toString();
    return request<ShipmentListResponse>(`/api/ops/shipments${qs ? `?${qs}` : ""}`);
  },

  getOpsShipmentDetail(awb: string): Promise<ShipmentDetailResponse> {
    return request<ShipmentDetailResponse>(`/api/ops/shipments/${encodeURIComponent(awb)}`);
  },

  setHumanTakeover(
    conversationId: string,
    enabled: boolean,
    actor = "ops_agent",
  ): Promise<{ conversation_id: string; human_takeover: boolean }> {
    return request(`/api/ops/conversations/${encodeURIComponent(conversationId)}/takeover`, {
      method: "POST",
      body: JSON.stringify({ enabled, actor }),
    });
  },

  sendOpsMessage(
    conversationId: string,
    text: string,
    actor = "ops_agent",
  ): Promise<OpsMessage> {
    return request(`/api/ops/conversations/${encodeURIComponent(conversationId)}/messages`, {
      method: "POST",
      body: JSON.stringify({ text, actor }),
    });
  },

  resolveConversation(
    conversationId: string,
    outcome = "ops_resolved",
    actor = "ops_agent",
  ): Promise<{ conversation_id: string; state: string; outcome: string }> {
    return request(`/api/ops/conversations/${encodeURIComponent(conversationId)}/resolve`, {
      method: "POST",
      body: JSON.stringify({ outcome, actor }),
    });
  },

  executeOpsAction(
    conversationId: string,
    payload: OpsActionPayload,
  ): Promise<OpsActionResponse> {
    return request<OpsActionResponse>(
      `/api/ops/conversations/${encodeURIComponent(conversationId)}/actions`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      },
    );
  },

  retryPendingWrite(actionIntentId: string): Promise<RetryWriteResponse> {
    return request(`/api/ops/writes/${encodeURIComponent(actionIntentId)}/retry`, {
      method: "POST",
    });
  },

  triggerVoiceFallback(awb: string): Promise<VoiceFallbackResponse> {
    return request<VoiceFallbackResponse>(
      `/api/ops/shipments/${encodeURIComponent(awb)}/voice-fallback`,
      { method: "POST" },
    );
  },

  listBrandConfigs(): Promise<BrandConfigListResponse> {
    return request<BrandConfigListResponse>("/api/ops/brand-configs");
  },

  updateBrandConfig(
    brand: string,
    payload: BrandConfigUpdatePayload,
  ): Promise<BrandConfigItem> {
    return request<BrandConfigItem>(
      `/api/ops/brand-configs/${encodeURIComponent(brand)}`,
      {
        method: "PUT",
        body: JSON.stringify(payload),
      },
    );
  },

  getChatState(awb: string): Promise<ChatState> {
    return request<ChatState>(`/api/chat/${encodeURIComponent(awb)}`);
  },

  sendChatMessage(awb: string, text: string): Promise<ChatState> {
    return request<ChatState>(`/api/chat/${encodeURIComponent(awb)}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    });
  },
};
