export interface ConfigStatus {
  configured: boolean;
  site: string;
  key_masked: string;
  sites: string[];
}

export interface FxInfo {
  rate: number;
  source: string;
}

export interface MarketDaily {
  instrument: string;
  last_price: number;
  today_open: number;
  prev_close: number;
  today_high: number;
  today_low: number;
  change_usd: number;
  change_pct: number;
  vol_usd_24h: number;
}

export interface FlagshipConfig {
  instrument: string;
  bar: string;
  bar_label: string;
  order_usdt: number;
  stop_loss_pct: number;
  breakeven_trigger_pct: number;
  breakeven_floor_pct: number;
  trailing_trigger_pct: number;
  trailing_drop_pct: number;
  cooldown_minutes: number;
  tp_cooldown_minutes?: number;
  params: {
    donchian_period?: number;
    trend_ema: number;
    slope_bars?: number;
    adx_min?: number;
    vol_mult: number;
    max_bias_atr?: number;
    atr_period?: number;
    sl_atr_mult?: number;
    trail_arm_atr_mult?: number;
    trail_drop_atr_mult?: number;
    pullback_ema?: number;
    rsi_period?: number;
    rsi_entry?: number;
    max_bias_pct?: number;
    htf_filter?: number;
  };
  enabled: boolean;
}

export interface BillItem {
  time_bj: string;
  side: "buy" | "sell";
  side_text: string;
  status: string;
  qty: number;
  price_usd: number;
  amount_usd: number;
  pnl_usd: number | null;
  pnl_pct: number | null;
  reason: string;
  order_id: string;
  client_id: string;
}

export interface ProtectionInfo {
  stage: "normal" | "breakeven" | "trailing";
  entry_price: number;
  peak_price: number;
  peak_gain_pct: number;
  stop_price: number;
  breakeven_trigger_price: number;
  trailing_trigger_price: number;
  active_exit_price: number;
  active_exit_label: string;
}

export interface FlagshipSnapshot {
  active: boolean;
  config: FlagshipConfig;
  status_text: string;
  checked_bj: string | null;
  summary: {
    trend: string;
    trend_bullish?: boolean;
    htf_bullish?: boolean;
    htf_label?: string;
    atr_pct?: number;
    adx_14?: number;
    bias_pct?: number;
    bias_atr?: number;
    action: string;
    headline: string;
    explanation: string;
    trend_ema_value?: number;
    pullback_ema_value?: number;
    glossary: { term: string; meaning: string }[];
  } | null;
  cooldown_remaining_min: number;
  cooldown_kind?: "" | "sl" | "tp";
  holding: boolean;
  position_qty: number;
  cost_basis_usd: number;
  entry_price: number | null;
  mark_price: number | null;
  position_value_usd: number;
  unrealized_pnl_usd: number;
  unrealized_pnl_pct: number;
  realized_pnl_usd: number;
  total_pnl_usd: number;
  total_pnl_pct: number;
  buy_count: number;
  sell_count: number;
  closed_trades: number;
  win_rate_pct: number | null;
  protection: ProtectionInfo | null;
  bills: BillItem[];
}

export interface AiReviewLog {
  id: number;
  time_bj: string;
  trigger_kind: string;
  model: string;
  reasoning_effort: string;
  status: string;
  input_tokens: number;
  output_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
  applied: boolean;
  diagnosis: string;
  changes_summary: string;
  old_score_text: string;
  new_score_text: string;
  error_msg: string;
  has_suggestion?: boolean;
}

export interface AiModelCap {
  id: string;
  reasoning_mode: "effort" | "fixed_reasoning" | "standard";
  supported_efforts: string[];
  badge: string;
  priority: number;
}

export interface AiReviewStatus {
  config: {
    mode: "off" | "manual" | "auto";
    enabled: boolean;
    provider: string;
    provider_name?: string;
    base_url: string;
    model: string;
    reasoning_effort: string;
    interval_hours: number;
    daily_limit: number;
    auto_apply: boolean;
  };
  providers: { id: string; name: string; base_url: string }[];
  models: AiModelCap[];
  current_model_cap: AiModelCap;
  ai_key: { configured: boolean; key_masked: string };
  running: boolean;
  last_review_bj: string;
  next_review_bj: string;
  countdown_text?: string;
  last_error: string;
  paused_reason: string;
  detected_message?: string;
  quota: {
    today_calls: number;
    daily_limit: number;
    today_tokens: number;
    total_calls: number;
    success_calls: number;
    total_input_tokens: number;
    total_output_tokens: number;
    total_reasoning_tokens: number;
    total_tokens: number;
  };
  logs: AiReviewLog[];
}

export interface DashboardData {
  fx: FxInfo;
  config_status: ConfigStatus;
  account: {
    total_eq_usd: number;
    usdt_avail: number;
    usdt_total: number;
    holdings_usd: number;
    can_trade: boolean;
    updated_bj: string;
  } | null;
  account_error: string;
  market_daily: MarketDaily | null;
  flagship: FlagshipSnapshot;
  ai_review?: AiReviewStatus;
}

export interface MarketChartData {
  instrument: string;
  bar: string;
  bar_label: string;
  last_close: number;
  change_pct: number;
  times: string[];
  ohlc: [number, number, number, number][];
  closes: number[];
  volumes: number[];
  overlays: { name: string; color: string; data: (number | null)[] }[];
  signals: { index: number; time: string; side: "buy" | "sell"; price: number; reason: string }[];
  summary: NonNullable<FlagshipSnapshot["summary"]>;
}

export interface BacktestReport {
  instrument: string;
  bar: string;
  candle_count: number;
  fx: FxInfo;
  metrics: {
    initial_capital: number;
    final_equity: number;
    total_pnl: number;
    total_return_pct: number;
    buy_hold_return_pct: number;
    excess_return_pct: number;
    max_drawdown_pct: number;
    sharpe_ratio: number;
    trade_count: number;
    win_rate_pct: number;
    profit_factor: number;
    net_per_trade_usd?: number;
    net_to_cost_ratio?: number;
    open_position: boolean;
  };
  series: {
    times: string[];
    equity: number[];
    benchmark: number[];
    drawdown: number[];
  };
  trades: {
    entry_time: string;
    exit_time: string;
    entry_price: number;
    exit_price: number;
    qty: number;
    pnl: number;
    pnl_pct: number;
    reason: string;
  }[];
}

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || data.message || `请求失败 (${res.status})`);
  }
  return data as T;
}

export const api = {
  getDashboard: () => request<DashboardData>("/api/dashboard"),
  saveCredentials: (payload: { site: string; api_key: string; secret: string; passphrase: string }) =>
    request<{ ok: boolean; status: ConfigStatus; total_eq_usd: number; can_trade: boolean }>(
      "/api/config/credentials",
      { method: "POST", body: JSON.stringify(payload) }
    ),
  clearCredentials: () =>
    request<{ ok: boolean; status: ConfigStatus }>("/api/config/credentials", { method: "DELETE" }),
  startFlagship: () => request<FlagshipSnapshot>("/api/flagship/start", { method: "POST" }),
  stopFlagship: () => request<FlagshipSnapshot>("/api/flagship/stop", { method: "POST" }),
  closeNowFlagship: () => request<FlagshipSnapshot>("/api/flagship/close-now", { method: "POST" }),
  resetFlagshipLedger: () => request<FlagshipSnapshot>("/api/flagship/reset-ledger", { method: "POST" }),
  updateFlagshipConfig: (payload: Omit<FlagshipConfig, "bar_label" | "enabled">) =>
    request<FlagshipSnapshot>("/api/flagship/config", { method: "POST", body: JSON.stringify(payload) }),
  getMarketChart: (instrument?: string, bar?: string) => {
    const q = new URLSearchParams();
    if (instrument) q.set("instrument", instrument);
    if (bar) q.set("bar", bar);
    return request<MarketChartData>(`/api/market/chart?${q.toString()}`);
  },
  runBacktest: (payload: {
    instrument: string;
    bar: string;
    limit: number;
    params: FlagshipConfig["params"];
    initial_capital: number;
    order_usdt: number;
    stop_loss_pct: number;
    breakeven_trigger_pct: number;
    breakeven_floor_pct: number;
    trailing_trigger_pct: number;
    trailing_drop_pct: number;
    cooldown_minutes: number;
    tp_cooldown_minutes?: number;
  }) => request<BacktestReport>("/api/backtest/run", { method: "POST", body: JSON.stringify(payload) }),
  getAiStatus: () => request<AiReviewStatus>("/api/ai/status"),
  updateAiConfig: (payload: Omit<AiReviewStatus["config"], "provider_name">) =>
    request<AiReviewStatus>("/api/ai/config", { method: "POST", body: JSON.stringify(payload) }),
  probeAiKey: (payload: { api_key: string; provider: string; base_url?: string }) =>
    request<AiReviewStatus>("/api/ai/probe", { method: "POST", body: JSON.stringify(payload) }),
  triggerAiReview: () => request<AiReviewStatus>("/api/ai/review", { method: "POST" }),
  applyAiSuggestion: (logId: number) => request<AiReviewStatus>(`/api/ai/apply/${logId}`, { method: "POST" }),
};
