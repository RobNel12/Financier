import { useCallback, useEffect, useRef, useState } from "react";

export type ConnectionState = "connected" | "stale" | "reconnecting" | "demo";

export interface MarketSnapshot {
  symbol: string;
  last_price: number;
  prev_close: number;
  change: number;
  change_pct: number;
  day_high: number;
  day_low: number;
  volume: number;
  timestamp: string;
  source: string;
}

export interface Account {
  id: string;
  equity: number;
  cash: number;
  buying_power: number;
  market_value: number;
  currency: string;
  environment: "paper" | "live";
  trading_blocked: boolean;
}

export interface Position {
  symbol: string;
  qty: number;
  avg_entry_price: number;
  market_value: number;
  cost_basis: number;
  unrealized_pl: number;
  unrealized_pl_pct: number;
  current_price: number;
  side: "long" | "short";
}

export interface TradingMode {
  mode: "analysis" | "paper" | "live";
  live_authorized: boolean;
  kill_switch_active: boolean;
  paper_test_passed: boolean;
}

export interface RuntimeStatus {
  runtime: "desktop" | "server";
  version: string;
  environment: "analysis" | "paper" | "live";
  demo_mode: boolean;
}

export interface UpdateStatus {
  supported: boolean;
  install_supported: boolean;
  channel: "stable";
  current_version: string;
  latest_version: string | null;
  update_available: boolean;
  release_url: string | null;
  published_at: string | null;
  checked_at: string | null;
  error: string | null;
  last_install_status: "succeeded" | "failed" | null;
  last_install_version: string | null;
  last_install_message: string | null;
  update_log_path: string | null;
}

export interface MarketReadiness {
  status: "configuration_required" | "simulated" | "connecting" | "ready" | string;
  market_data: {
    mode: "simulated" | "realtime";
    provider: string;
    feed: string;
    feed_label: string;
    credentials_configured: boolean;
    stream_status: string;
  };
  execution: {
    mode: "analysis" | "paper" | "live";
    live_enabled: boolean;
  };
  requirements: string[];
}

type Numeric = number | string;
type AccountPayload = Omit<Account, "equity" | "cash" | "buying_power" | "market_value"> & {
  equity: Numeric;
  cash: Numeric;
  buying_power: Numeric;
  market_value: Numeric;
};
type PositionPayload = Omit<Position, "qty" | "avg_entry_price" | "market_value" | "cost_basis" | "unrealized_pl" | "unrealized_pl_pct" | "current_price"> & {
  qty: Numeric;
  avg_entry_price: Numeric;
  market_value: Numeric;
  cost_basis: Numeric;
  unrealized_pl: Numeric;
  unrealized_pl_pct: Numeric;
  current_price: Numeric;
};
type MarketSnapshotPayload = Omit<MarketSnapshot, "last_price" | "prev_close" | "change" | "change_pct" | "day_high" | "day_low" | "volume"> & {
  last_price: Numeric;
  prev_close: Numeric;
  change: Numeric;
  change_pct: Numeric;
  day_high: Numeric;
  day_low: Numeric;
  volume: Numeric;
};

const now = () => new Date().toISOString();

const fallbackMarkets: MarketSnapshot[] = [
  { symbol: "SPY", last_price: 643.18, prev_close: 639.82, change: 3.36, change_pct: 0.53, day_high: 644.02, day_low: 638.71, volume: 51840233, timestamp: now(), source: "demo" },
  { symbol: "QQQ", last_price: 571.42, prev_close: 568.90, change: 2.52, change_pct: 0.44, day_high: 572.18, day_low: 567.61, volume: 38940120, timestamp: now(), source: "demo" },
  { symbol: "BTC", last_price: 118420.30, prev_close: 116840.10, change: 1580.2, change_pct: 1.35, day_high: 119202, day_low: 116120, volume: 30291500000, timestamp: now(), source: "demo" },
  { symbol: "AAPL", last_price: 224.38, prev_close: 225.01, change: -0.63, change_pct: -0.28, day_high: 226.12, day_low: 222.95, volume: 43412000, timestamp: now(), source: "demo" },
  { symbol: "NVDA", last_price: 172.14, prev_close: 169.83, change: 2.31, change_pct: 1.36, day_high: 173.02, day_low: 168.77, volume: 181240000, timestamp: now(), source: "demo" },
];

const fallbackAccount: Account = {
  id: "demo-account",
  equity: 248734.82,
  cash: 62183.71,
  buying_power: 124367.42,
  market_value: 186551.11,
  currency: "USD",
  environment: "paper",
  trading_blocked: false,
};

const fallbackPositions: Position[] = [
  { symbol: "NVDA", qty: 280, avg_entry_price: 142.18, market_value: 48199.2, cost_basis: 39810.4, unrealized_pl: 8388.8, unrealized_pl_pct: 21.07, current_price: 172.14, side: "long" },
  { symbol: "SPY", qty: 62, avg_entry_price: 601.24, market_value: 39877.16, cost_basis: 37276.88, unrealized_pl: 2600.28, unrealized_pl_pct: 6.98, current_price: 643.18, side: "long" },
  { symbol: "BTC", qty: 0.284, avg_entry_price: 101240.0, market_value: 33631.37, cost_basis: 28752.16, unrealized_pl: 4879.21, unrealized_pl_pct: 16.97, current_price: 118420.3, side: "long" },
  { symbol: "MSFT", qty: 72, avg_entry_price: 431.60, market_value: 36954.72, cost_basis: 31075.2, unrealized_pl: 5879.52, unrealized_pl_pct: 18.92, current_price: 513.26, side: "long" },
  { symbol: "AAPL", qty: 124, avg_entry_price: 218.92, market_value: 27823.12, cost_basis: 27146.08, unrealized_pl: 677.04, unrealized_pl_pct: 2.49, current_price: 224.38, side: "long" },
];

const DESKTOP_TOKEN_KEY = "financier.desktop.session";

function captureDesktopToken(): string | null {
  const url = new URL(window.location.href);
  const launchedToken = url.searchParams.get("desktop_token");
  if (launchedToken) {
    window.sessionStorage.setItem(DESKTOP_TOKEN_KEY, launchedToken);
    url.searchParams.delete("desktop_token");
    window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
    return launchedToken;
  }
  return window.sessionStorage.getItem(DESKTOP_TOKEN_KEY);
}

const desktopToken = captureDesktopToken();
const API_BASE = (import.meta.env.VITE_API_URL || "/api/v1").replace(/\/$/, "");
const WS_BASE = (import.meta.env.VITE_WS_URL || `${window.location.protocol === "https:" ? "wss:" : "ws:"}//${window.location.host}/api/v1`).replace(/\/$/, "");

function numeric(value: Numeric): number {
  const result = typeof value === "number" ? value : Number(value);
  return Number.isFinite(result) ? result : 0;
}

function normalizeAccount(value: AccountPayload): Account {
  return {
    ...value,
    equity: numeric(value.equity),
    cash: numeric(value.cash),
    buying_power: numeric(value.buying_power),
    market_value: numeric(value.market_value),
  };
}

function normalizePosition(value: PositionPayload): Position {
  return {
    ...value,
    qty: numeric(value.qty),
    avg_entry_price: numeric(value.avg_entry_price),
    market_value: numeric(value.market_value),
    cost_basis: numeric(value.cost_basis),
    unrealized_pl: numeric(value.unrealized_pl),
    unrealized_pl_pct: numeric(value.unrealized_pl_pct),
    current_price: numeric(value.current_price),
  };
}

function normalizeSnapshot(value: MarketSnapshotPayload): MarketSnapshot {
  return {
    ...value,
    last_price: numeric(value.last_price),
    prev_close: numeric(value.prev_close),
    change: numeric(value.change),
    change_pct: numeric(value.change_pct),
    day_high: numeric(value.day_high),
    day_low: numeric(value.day_low),
    volume: numeric(value.volume),
  };
}

function reconcileReadinessWithStream(readiness: MarketReadiness, streamState: string | null): MarketReadiness {
  if (!streamState || readiness.market_data.mode === "simulated") return readiness;
  const connected = streamState === "connected";
  const stale = streamState === "stale";
  return {
    ...readiness,
    status: connected ? "ready" : stale ? "stale" : "connecting",
    market_data: {
      ...readiness.market_data,
      stream_status: connected ? "ok" : stale ? "stale" : "degraded",
    },
  };
}

function desktopHeaders(): HeadersInit | undefined {
  return desktopToken ? { "X-Financier-Session": desktopToken } : undefined;
}

export class ApiError extends Error {
  constructor(message: string, public readonly status: number, public readonly detail?: unknown) {
    super(message);
    this.name = "ApiError";
  }
}

async function parseError(response: Response): Promise<ApiError> {
  let detail: unknown;
  try { detail = await response.json(); } catch { detail = await response.text().catch(() => undefined); }
  const value = detail && typeof detail === "object" && "detail" in detail ? (detail as { detail: unknown }).detail : detail;
  const message = typeof value === "string"
    ? value
    : value && typeof value === "object" && "message" in value && typeof value.message === "string"
      ? value.message
      : Array.isArray(value)
        ? value.map((item) => typeof item === "object" && item && "msg" in item ? String(item.msg) : String(item)).join("; ")
        : `${response.status} ${response.statusText}`;
  return new ApiError(message || "The API request failed.", response.status, detail);
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (desktopToken) headers.set("X-Financier-Session", desktopToken);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const response = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (!response.ok) throw await parseError(response);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

async function fetchJson<T>(path: string, signal: AbortSignal): Promise<T> {
  return request<T>(path, { signal });
}

export function useDashboardData() {
  const [account, setAccount] = useState<Account>(fallbackAccount);
  const [positions, setPositions] = useState<Position[]>(fallbackPositions);
  const [markets, setMarkets] = useState<MarketSnapshot[]>(fallbackMarkets);
  const [mode, setMode] = useState<TradingMode>({ mode: "paper", live_authorized: false, kill_switch_active: false, paper_test_passed: false });
  const [connection, setConnection] = useState<ConnectionState>("reconnecting");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [runtime, setRuntime] = useState<RuntimeStatus>({ runtime: desktopToken ? "desktop" : "server", version: "0.4.0", environment: "paper", demo_mode: true });
  const [readiness, setReadiness] = useState<MarketReadiness | null>(null);
  const retryRef = useRef(0);
  const streamStateRef = useRef<string | null>(null);

  const loadPortfolio = useCallback(async () => {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 3500);
    setLoading(true);
    try {
      const [accountResult, positionsResult, modeResult, runtimeResult, readinessResult] = await Promise.allSettled([
        fetchJson<AccountPayload>("/trading/account", controller.signal),
        fetchJson<PositionPayload[]>("/trading/positions", controller.signal),
        fetchJson<TradingMode>("/trading/mode", controller.signal),
        fetchJson<RuntimeStatus>("/runtime", controller.signal),
        fetchJson<MarketReadiness>("/market/readiness", controller.signal),
      ]);
      if (accountResult.status === "fulfilled") setAccount(normalizeAccount(accountResult.value));
      if (positionsResult.status === "fulfilled") setPositions(positionsResult.value.map(normalizePosition));
      if (modeResult.status === "fulfilled") setMode(modeResult.value);
      if (runtimeResult.status === "fulfilled") setRuntime(runtimeResult.value);
      if (readinessResult.status === "fulfilled") {
        setReadiness(reconcileReadinessWithStream(readinessResult.value, streamStateRef.current));
      }
      if ([accountResult, positionsResult, modeResult].every((result) => result.status === "rejected")) {
        throw new Error("API unavailable");
      }
      setError(null);
    } catch {
      setError("Backend unavailable — showing deterministic demo portfolio.");
    } finally {
      window.clearTimeout(timeout);
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadPortfolio();
  }, [loadPortfolio]);

  useEffect(() => {
    let socket: WebSocket | undefined;
    let retryTimer: number | undefined;
    let closed = false;

    const connect = () => {
      if (closed) return;
      streamStateRef.current = "connecting";
      setConnection("reconnecting");
      const socketUrl = new URL(`${WS_BASE}/market/stream?symbols=SPY,QQQ,BTC,AAPL,NVDA`);
      if (desktopToken) socketUrl.searchParams.set("desktop_token", desktopToken);
      socket = new WebSocket(socketUrl);
      socket.onopen = () => {
        retryRef.current = 0;
        streamStateRef.current = "connecting";
        setConnection("reconnecting");
        setReadiness((current) => current && reconcileReadinessWithStream(current, "connecting"));
      };
      socket.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data) as {
            kind: string;
            symbol?: string;
            timestamp: string;
            payload: (Omit<MarketSnapshotPayload, "symbol" | "timestamp"> & { state?: string });
          };
          if (data.kind === "status") {
            const streamState = data.payload.state || "reconnecting";
            const connected = streamState === "connected";
            streamStateRef.current = streamState;
            setConnection(connected ? "connected" : streamState === "stale" ? "stale" : "reconnecting");
            setReadiness((current) => current && reconcileReadinessWithStream(current, streamState));
            return;
          }
          if (data.kind !== "snapshot") return;
          if (!data.symbol) return;
          const next = normalizeSnapshot({ symbol: data.symbol, timestamp: data.timestamp, ...data.payload });
          if (next.source === "mock") setConnection("demo");
          setMarkets((current) => {
            const index = current.findIndex((item) => item.symbol === next.symbol);
            if (index < 0) return [...current, next];
            const copy = [...current];
            copy[index] = next;
            return copy;
          });
        } catch {
          // Ignore malformed upstream frames and keep the last known snapshot.
        }
      };
      socket.onerror = () => socket?.close();
      socket.onclose = () => {
        if (closed) return;
        retryRef.current += 1;
        streamStateRef.current = "reconnecting";
        setConnection("reconnecting");
        setReadiness((current) => current && reconcileReadinessWithStream(current, "reconnecting"));
        retryTimer = window.setTimeout(connect, Math.min(12000, 1200 * 2 ** retryRef.current));
      };
    };
    connect();
    return () => {
      closed = true;
      if (retryTimer) window.clearTimeout(retryTimer);
      socket?.close();
    };
  }, []);

  useEffect(() => {
    if (connection !== "demo") return;
    const interval = window.setInterval(() => {
      setMarkets((current) => current.map((item, index) => {
        const drift = Math.sin(Date.now() / 4500 + index * 1.7) * item.last_price * 0.00008;
        const last = Math.max(0.01, item.last_price + drift);
        const change = last - item.prev_close;
        return { ...item, last_price: last, change, change_pct: (change / item.prev_close) * 100, timestamp: now(), source: "demo" };
      }));
    }, 1800);
    return () => window.clearInterval(interval);
  }, [connection]);

  return { account, positions, markets, mode, setMode, runtime, readiness, connection, loading, error, reload: loadPortfolio };
}

export async function setKillSwitch(active: boolean): Promise<void> {
  const path = active ? "/trading/mode/kill" : "/trading/mode/kill/clear";
  await request(path, { method: "POST" });
}

export interface Quote {
  symbol: string; bid: number; ask: number; bid_size: number; ask_size: number;
  mid: number; spread: number; timestamp: string; source: string;
  age_seconds: number; stale_after_seconds: number; is_stale: boolean;
}

export interface Asset {
  symbol: string; name: string; asset_class: string; exchange: string;
  tradable: boolean; fractionable: boolean; proxy_for?: string | null;
}

export interface Snapshot extends MarketSnapshot { feed_label: string; stale_after_seconds: number }

export type OrderSide = "buy" | "sell";
export type OrderType = "market" | "limit" | "stop" | "stop_limit";
export type TimeInForce = "day" | "gtc";

export interface OrderIntent {
  symbol: string; side: OrderSide; order_type: OrderType; qty?: number; notional?: number;
  limit_price?: number; stop_price?: number; time_in_force: TimeInForce; strategy_id?: string;
}

export interface Order extends OrderIntent {
  id: string; client_order_id: string; status: string; filled_qty: number;
  filled_avg_price?: number | null; created_at: string; updated_at: string;
  environment: string; rejection_reason?: string | null;
  proposal_id?: string | null;
}

export interface TradeProposal {
  id: string; correlation_id: string; status: string; risk_allowed: boolean | null;
  risk_reasons: string[]; order: OrderIntent; created_at: string; updated_at: string;
  created_by: string; approved_by?: string | null; order_id?: string | null;
}

export interface ProposalApproval { proposal: TradeProposal; order: Order | null }

export interface RiskDecision { allowed: boolean; reasons: string[]; checked_at: string }

export interface RiskPolicy {
  max_order_notional: number; max_position_percent: number; max_daily_loss: number;
  max_portfolio_drawdown_pct: number; max_open_positions: number; max_trades_per_day: number;
  allow_short_selling: boolean; allow_extended_hours: boolean; require_stop_loss: boolean;
  stale_quote_threshold_seconds: number; allowed_symbols: string[] | null; denied_symbols: string[];
}

export interface Strategy {
  id: string; name: string; version: number; symbols: string[]; timeframe: string;
  entry_conditions: Array<{ indicator: string; operator: string; value: number | string }>;
  exit_conditions: Array<{ indicator: string; operator: string; value: number | string }>;
  position_sizing: { method: string; value: number; max_positions: number };
  risk_controls: { stop_loss_pct?: number | null; take_profit_pct?: number | null; max_holding_bars?: number | null; cooldown_bars: number };
  status: string;
}

export interface StrategyDraft {
  name: string;
  symbols: string[];
  timeframe: string;
  entry_conditions: Array<{ indicator: string; operator: string; value: number | string }>;
  exit_conditions: Array<{ indicator: string; operator: string; value: number | string }>;
  position_sizing: { method: string; value: number; max_positions: number };
  risk_controls: { stop_loss_pct?: number | null; take_profit_pct?: number | null; max_holding_bars?: number | null; cooldown_bars: number };
}

export interface StrategyEvaluation {
  signal: null | { strategy_id: string; symbol: string; side: string; timestamp: string; price: number; reason: string };
  message?: string;
}

export interface AlertRule {
  id: string; name: string; symbols: string[]; enabled: boolean; severity: string;
  evaluation_frequency_seconds: number; cooldown_seconds: number;
  condition: { type: string; symbol?: string | null; operator: string; threshold: number; field?: string | null };
  channels: Array<{ kind: string; target: string }>;
}

export interface AlertTrigger {
  rule_id: string; rule_name: string; symbol?: string | null; fired_at: string;
  severity: string; observed_value: number; message: string;
}

export interface AuditEvent {
  id: string; ts: string; category: string; actor: string; action: string;
  payload: Record<string, unknown>; environment?: string | null; correlation_id?: string | null;
}

export const marketApi = {
  quote: (symbol: string) => request<Quote>(`/market/quote/${encodeURIComponent(symbol)}`),
  snapshot: (symbol: string) => request<Snapshot>(`/market/snapshot/${encodeURIComponent(symbol)}`),
  search: (query: string) => request<{ query: string; results: Asset[] }>(`/market/search?q=${encodeURIComponent(query)}`),
};

export const tradingApi = {
  orders: () => request<Order[]>("/trading/orders"),
  proposals: () => request<TradeProposal[]>("/trading/proposals"),
  propose: (intent: OrderIntent) => request<TradeProposal>("/trading/proposals", { method: "POST", body: JSON.stringify(intent) }),
  approve: (id: string) => request<ProposalApproval>(`/trading/proposals/${encodeURIComponent(id)}/approve`, { method: "POST" }),
  reject: (id: string) => request<TradeProposal>(`/trading/proposals/${encodeURIComponent(id)}/reject`, { method: "POST" }),
  cancel: (id: string) => request<{ status: string }>(`/trading/order/${encodeURIComponent(id)}`, { method: "DELETE" }),
  close: (symbol: string) => request<{ status: string; order_id: string }>(`/trading/close/${encodeURIComponent(symbol)}`, { method: "POST" }),
};

export const updateApi = {
  status: (refresh = false) => request<UpdateStatus>(`/updates${refresh ? "?refresh=true" : ""}`),
  install: () => request<{ scheduled: boolean; version: string; message: string; log_path: string }>("/updates/install", {
    method: "POST",
    body: JSON.stringify({ confirmation: "INSTALL_VERIFIED_UPDATE" }),
  }),
};

export const riskApi = {
  preview: (intent: OrderIntent) => request<RiskDecision>("/risk/check", { method: "POST", body: JSON.stringify({ ...intent, environment: "paper" }) }),
  policy: () => request<RiskPolicy>("/risk/policy"),
  updatePolicy: (policy: Partial<RiskPolicy>) => request<RiskPolicy>("/risk/policy", { method: "POST", body: JSON.stringify(policy) }),
};

export const strategyApi = {
  list: () => request<Strategy[]>("/strategies"),
  create: (draft: StrategyDraft) => request<Strategy>("/strategies", {
    method: "POST",
    body: JSON.stringify(draft),
  }),
  evaluate: (id: string, symbol: string) => request<StrategyEvaluation>(`/strategies/${encodeURIComponent(id)}/evaluate/${encodeURIComponent(symbol)}`, { method: "POST" }),
  remove: (id: string) => request<{ status: string }>(`/strategies/${encodeURIComponent(id)}`, { method: "DELETE" }),
};

export const alertApi = {
  list: () => request<AlertRule[]>("/alerts"),
  createPrice: (name: string, symbol: string, operator: "above" | "below", threshold: number) => request<AlertRule>("/alerts", {
    method: "POST",
    body: JSON.stringify({ name, symbols: [symbol], condition: { type: "price", symbol, operator, threshold }, channels: [{ kind: "in_app", target: "" }], enabled: true, severity: "info" }),
  }),
  test: (id: string) => request<AlertTrigger | null>(`/alerts/${encodeURIComponent(id)}/test`, { method: "POST" }),
  remove: (id: string) => request<{ status: string }>(`/alerts/${encodeURIComponent(id)}`, { method: "DELETE" }),
};

export const auditApi = {
  list: (category = "") => request<AuditEvent[]>(`/audit?limit=200${category ? `&category=${encodeURIComponent(category)}` : ""}`),
  categories: () => request<{ categories: string[] }>("/audit/categories"),
  exportUrl: `${API_BASE}/audit/export`,
  download: async () => {
    const response = await fetch(`${API_BASE}/audit/export`, { headers: desktopHeaders() });
    if (!response.ok) throw await parseError(response);
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url; anchor.download = `financier-audit-${new Date().toISOString().slice(0, 10)}.jsonl`; anchor.click();
    URL.revokeObjectURL(url);
  },
};
