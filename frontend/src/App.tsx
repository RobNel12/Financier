import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Activity,
  ArrowDownLeft,
  ArrowRight,
  ArrowUpRight,
  Ban,
  Bell,
  Bot,
  BriefcaseBusiness,
  Check,
  ChevronRight,
  Clock3,
  Command,
  Download,
  FileCheck2,
  FlaskConical,
  History,
  LayoutDashboard,
  LineChart,
  ListChecks,
  LockKeyhole,
  Menu,
  MoreHorizontal,
  Pause,
  Play,
  Power,
  Radar,
  RefreshCw,
  Send,
  ScrollText,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  TriangleAlert,
  Trash2,
  Wifi,
  X,
} from "lucide-react";
import {
  ApiError, alertApi, auditApi, marketApi, riskApi, setKillSwitch, strategyApi, tradingApi, updateApi, useDashboardData,
  type AlertRule, type AuditEvent, type ConnectionState, type MarketReadiness, type MarketSnapshot,
  type Order, type OrderIntent, type Quote, type RiskDecision, type RiskPolicy, type Snapshot, type Strategy, type TradeProposal, type UpdateStatus,
} from "./api";

const navItems = [
  ["Overview", LayoutDashboard],
  ["Markets", LineChart],
  ["Trading", ArrowUpRight],
  ["Portfolio", BriefcaseBusiness],
  ["Strategies", ListChecks],
  ["Agent Lab", FlaskConical],
  ["Alerts", Bell],
  ["Audit", ScrollText],
] as const;

const charts: Record<string, number[]> = {
  "1D": [38, 39, 37, 41, 42, 45, 44, 48, 47, 52, 50, 54, 57, 56, 62, 60, 65, 68, 66, 72, 76, 74, 80, 82],
  "1W": [31, 34, 33, 37, 36, 42, 40, 45, 43, 48, 52, 51, 55, 54, 58, 62, 60, 65, 64, 69, 72, 74, 78, 82],
  "1M": [42, 40, 43, 45, 44, 47, 51, 49, 54, 56, 53, 58, 62, 59, 64, 66, 65, 70, 73, 71, 76, 75, 79, 82],
  "1Y": [22, 26, 24, 30, 34, 32, 39, 43, 41, 48, 46, 51, 55, 53, 58, 61, 59, 65, 67, 70, 74, 72, 78, 82],
  ALL: [15, 18, 20, 17, 25, 23, 31, 29, 35, 38, 36, 44, 41, 49, 53, 50, 58, 61, 66, 64, 71, 75, 77, 82],
};

const strategies = [
  { name: "EMA Trend Follow", universe: "SPY · QQQ", state: "Running", returnPct: 8.42, drawdown: -2.18, next: "14:35:00" },
  { name: "RSI Mean Reversion", universe: "AAPL · MSFT", state: "Watching", returnPct: 3.16, drawdown: -1.04, next: "14:40:00" },
  { name: "BTC Scheduled DCA", universe: "BTC / USD", state: "Scheduled", returnPct: 12.74, drawdown: -4.92, next: "Fri · 09:30" },
];

const timeline = [
  { icon: Sparkles, title: "Market regime analysis completed", detail: "Agent · 5 sources inspected", time: "14:31:08", tone: "cyan" },
  { icon: ListChecks, title: "Rebalance proposal drafted", detail: "Proposal prp_8421 · Awaiting review", time: "14:29:42", tone: "violet" },
  { icon: ShieldCheck, title: "Risk check passed", detail: "15/15 policy rules · Paper", time: "14:22:16", tone: "green" },
  { icon: Check, title: "NVDA order filled", detail: "Buy 12 @ $171.92 · Simulated", time: "14:22:18", tone: "green" },
];

function money(value: number, digits = 2) {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: digits }).format(value);
}

function compact(value: number) {
  return new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(value);
}

function elapsed(seconds: number) {
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return minutes ? `${hours}h ${minutes}m` : `${hours}h`;
}

function cx(...classes: Array<string | false | null | undefined>) {
  return classes.filter(Boolean).join(" ");
}

interface DataProvenance {
  state: ConnectionState;
  label: string;
  pulseLabel: string;
  footerLabel: string;
  simulated: boolean;
}

function resolveDataProvenance(readiness: MarketReadiness | null, demoMode: boolean, connection: ConnectionState): DataProvenance {
  const simulated = readiness ? readiness.market_data.mode === "simulated" : demoMode;
  if (simulated) {
    return {
      state: "demo",
      label: "Simulated data",
      pulseLabel: "Simulated prices · Illustrative only",
      footerLabel: "Simulated prices · Not investment advice",
      simulated: true,
    };
  }

  const operational = connection === "connected"
    && readiness?.status === "ready"
    && readiness.market_data.stream_status === "ok";
  const feedLabel = readiness?.market_data.feed_label || "Alpaca market data";
  if (operational) {
    return {
      state: "connected",
      label: feedLabel,
      pulseLabel: `${feedLabel} · Streaming`,
      footerLabel: `${feedLabel} · Real-time market data · Not investment advice`,
      simulated: false,
    };
  }

  if (connection === "stale") {
    return {
      state: "stale",
      label: "Feed idle",
      pulseLabel: "No recent market events · Last known prices",
      footerLabel: `${feedLabel} idle · Last known prices · Not investment advice`,
      simulated: false,
    };
  }

  return {
    state: "reconnecting",
    label: "Feed reconnecting",
    pulseLabel: "Feed reconnecting · Last known prices",
    footerLabel: `${feedLabel} reconnecting · Last known prices · Not investment advice`,
    simulated: false,
  };
}

function Logo() {
  return (
    <div className="brand" aria-label="Financier">
      <span className="brand-mark"><span /></span>
      <span className="brand-word">financier</span>
    </div>
  );
}

function StatusDot({ provenance }: { provenance: DataProvenance }) {
  return (
    <span className={cx("feed-state", provenance.state)} title={provenance.label}>
      <i aria-hidden="true" />
      <span>{provenance.label}</span>
    </span>
  );
}

function Sidebar({ open, onClose, onNavigate, active, readiness, provenance }: { open: boolean; onClose: () => void; onNavigate: (name: string) => void; active: string; readiness: MarketReadiness | null; provenance: DataProvenance }) {
  const brokerStatus = !readiness
    ? "Status unavailable"
    : readiness.requirements.length > 0
      ? "Credentials required"
      : provenance.simulated
        ? "Simulation selected"
        : provenance.label;
  const brokerAttention = !readiness || readiness.requirements.length > 0 || provenance.state === "reconnecting" || provenance.state === "stale";
  return (
    <>
      {open && <button className="nav-scrim" aria-label="Close navigation" onClick={onClose} />}
      <aside className={cx("sidebar", open && "open")} aria-label="Primary navigation">
        <Logo />
        <nav>
          <p className="rail-label">Workspace</p>
          {navItems.map(([label, Icon]) => (
            <button key={label} className={cx("nav-item", active === label && "active")} onClick={() => { onNavigate(label); onClose(); }} aria-current={active === label ? "page" : undefined}>
              <Icon size={18} strokeWidth={1.8} />
              <span>{label}</span>
              {label === "Alerts" && <b>3</b>}
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <button className={cx("nav-item", active === "Settings" && "active")} onClick={() => onNavigate("Settings")} aria-current={active === "Settings" ? "page" : undefined}><Settings size={18} /><span>Settings</span></button>
          <div className="broker-link"><span className="broker-icon">A</span><div><strong>Alpaca paper</strong><small>{brokerStatus}</small></div><i className={brokerAttention ? "attention" : ""} /></div>
        </div>
      </aside>
    </>
  );
}

function Topbar({ provenance, mode, title, onMenu, onNotice }: { provenance: DataProvenance; mode: string; title: string; onMenu: () => void; onNotice: (text: string) => void }) {
  const modeClass = mode === "live" ? "live" : mode === "paper" ? "paper" : "analysis";
  return (
    <header className="topbar">
      <div className="page-context">
        <button className="icon-button mobile-menu" onClick={onMenu} aria-label="Open navigation"><Menu size={20} /></button>
        <div><small>Paper workspace</small><h1>{title}</h1></div>
      </div>
      <button className="command-search" onClick={() => onNotice("Command palette is ready for the next workspace milestone.")} aria-label="Search assets and commands">
        <Search size={17} /><span>Search assets or ask Financier…</span><kbd><Command size={12} /> K</kbd>
      </button>
      <div className="top-actions">
        <StatusDot provenance={provenance} />
        <button className="icon-button notice-button" aria-label="Notifications" onClick={() => onNotice("You have 3 monitored alerts. Alerts workspace is coming next.")}><Bell size={18} /><i /></button>
        <button className={cx("mode-chip", modeClass)} aria-label={`Trading environment: ${mode}`} onClick={() => onNotice("Environment changes require an explicit backend-gated workflow.")}>
          <span>{mode}</span><ChevronRight size={15} />
        </button>
      </div>
    </header>
  );
}

function ReadinessStrip({ readiness }: { readiness: MarketReadiness | null }) {
  if (!readiness || readiness.market_data.mode !== "simulated") return null;

  const missingRequirements = readiness.requirements.filter(Boolean);
  const credentialsMissing = missingRequirements.length > 0;
  if (!credentialsMissing && !readiness.market_data.credentials_configured) return null;

  return (
    <section
      className={cx("readiness-strip", credentialsMissing ? "attention" : "configured")}
      aria-labelledby="readiness-title"
      role="status"
    >
      <div className="readiness-provenance">
        <div className="readiness-heading">
          <span className="readiness-kicker"><Wifi size={13} aria-hidden="true" /> Data preflight · 01</span>
          <span className="readiness-route"><b>Provider</b> {readiness.market_data.provider}<i aria-hidden="true" /><b>Feed</b> {readiness.market_data.feed}</span>
        </div>
        <div>
          <strong id="readiness-title">{credentialsMissing ? "Simulated prices active" : "Real-time data configured"}</strong>
          <p>{credentialsMissing
            ? "The dashboard is using simulated prices because Alpaca paper credentials are not configured."
            : "Alpaca market data is ready, but simulation remains selected while DEMO_MODE=true."}</p>
        </div>
      </div>
      <div className="readiness-facts" aria-label="Safe activation configuration">
        <div className="readiness-requirements">
          <span>{credentialsMissing ? "Required environment variables" : "Credential state"}</span>
          <div>{credentialsMissing
            ? missingRequirements.map((requirement) => <code key={requirement}>{requirement}</code>)
            : <strong><Check size={12} aria-hidden="true" /> Configured · secrets remain server-side</strong>}</div>
        </div>
        <div className="activation-values">
          <span>Safe activation</span>
          <div><code>DEMO_MODE=false</code><code>TRADING_MODE=paper</code><code>ENABLE_LIVE_TRADING=false</code></div>
        </div>
      </div>
    </section>
  );
}

function AreaChart({ values }: { values: number[] }) {
  const width = 920;
  const height = 240;
  const top = 18;
  const bottom = 216;
  const min = Math.min(...values) - 5;
  const max = Math.max(...values) + 5;
  const points = values.map((value, index) => {
    const x = (index / (values.length - 1)) * width;
    const y = bottom - ((value - min) / (max - min)) * (bottom - top);
    return [x, y];
  });
  const line = points.map(([x, y], index) => `${index === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const area = `${line} L${width},${height} L0,${height} Z`;
  const last = points.at(-1)!;
  return (
    <div className="portfolio-chart" aria-label="Portfolio equity increased during the selected period">
      <svg viewBox={`0 0 ${width} ${height}`} role="img" preserveAspectRatio="none">
        <defs>
          <linearGradient id="area-fill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#3dd9ad" stopOpacity=".24" /><stop offset="100%" stopColor="#3dd9ad" stopOpacity="0" /></linearGradient>
          <linearGradient id="line-stroke" x1="0" y1="0" x2="1" y2="0"><stop stopColor="#66d5ed" /><stop offset="1" stopColor="#52e2ac" /></linearGradient>
        </defs>
        {[44, 92, 140, 188].map((y) => <line key={y} x1="0" x2={width} y1={y} y2={y} className="gridline" />)}
        <path d={area} fill="url(#area-fill)" />
        <path d={line} fill="none" stroke="url(#line-stroke)" strokeWidth="2.5" vectorEffect="non-scaling-stroke" />
        <line x1={last[0]} x2={last[0]} y1={last[1]} y2={height} className="cursor-line" />
        <circle cx={last[0]} cy={last[1]} r="5" className="chart-pulse" />
      </svg>
      <div className="chart-axis"><span>9:30</span><span>11:00</span><span>12:30</span><span>14:00</span><span>Now</span></div>
    </div>
  );
}

function Sparkline({ symbol, positive }: { symbol: string; positive: boolean }) {
  const seed = [...symbol].reduce((sum, char) => sum + char.charCodeAt(0), 0);
  const points = Array.from({ length: 14 }, (_, index) => {
    const direction = positive ? index * 1.5 : -index * 0.6;
    return 21 + Math.sin(seed + index * 1.6) * 6 - direction;
  });
  return (
    <svg className={cx("sparkline", positive ? "up" : "down")} viewBox="0 0 80 36" preserveAspectRatio="none" aria-hidden="true">
      <polyline points={points.map((value, i) => `${(i / 13) * 80},${Math.max(3, Math.min(33, value))}`).join(" ")} />
    </svg>
  );
}

function MarketPulse({ markets, provenance }: { markets: MarketSnapshot[]; provenance: DataProvenance }) {
  return (
    <section className="market-pulse" aria-labelledby="market-pulse-title">
      <header><div><Radar size={16} /><h2 id="market-pulse-title">Market pulse</h2></div><span>{provenance.pulseLabel}</span></header>
      <div className="ticker-row">
        {markets.map((market) => (
          <article className="ticker" key={market.symbol}>
            <div className="ticker-top"><strong>{market.symbol}</strong><span className={market.change_pct >= 0 ? "positive" : "negative"}>{market.change_pct >= 0 ? "+" : ""}{market.change_pct.toFixed(2)}%</span></div>
            <div className="ticker-price"><b>{market.last_price > 10000 ? money(market.last_price, 0) : money(market.last_price)}</b><Sparkline symbol={market.symbol} positive={market.change_pct >= 0} /></div>
          </article>
        ))}
      </div>
    </section>
  );
}

function SectionHeader({ eyebrow, title, action }: { eyebrow?: string; title: string; action?: ReactNode }) {
  return <header className="section-header"><div>{eyebrow && <small>{eyebrow}</small>}<h2>{title}</h2></div>{action}</header>;
}

function PortfolioHero({ equity, marketValue, buyingPower, loading }: { equity: number; marketValue: number; buyingPower: number; loading: boolean }) {
  const [range, setRange] = useState("1D");
  const dayChange = equity * 0.0074;
  return (
    <section className="portfolio-hero" aria-labelledby="portfolio-title">
      <div className="portfolio-copy">
        <div className="portfolio-heading"><span className="eyebrow">Total portfolio equity</span><button className="ghost-icon" aria-label="Portfolio options"><MoreHorizontal size={19} /></button></div>
        {loading ? <div className="value-skeleton" /> : <h2 id="portfolio-title">{money(equity)}</h2>}
        <p className="gain"><ArrowUpRight size={16} />{money(dayChange)} <span>+0.74% today</span></p>
      </div>
      <div className="range-tabs" aria-label="Chart timeframe">
        {Object.keys(charts).map((item) => <button key={item} className={range === item ? "active" : ""} onClick={() => setRange(item)}>{item}</button>)}
      </div>
      <AreaChart values={charts[range]} />
      <div className="portfolio-stats">
        <div><span>Invested</span><b>{money(marketValue)}</b><small>{((marketValue / equity) * 100).toFixed(1)}% allocated</small></div>
        <div><span>Buying power</span><b>{money(buyingPower)}</b><small>Available to deploy</small></div>
        <div><span>Day range</span><b>{money(equity - dayChange)} — {money(equity + 910)}</b><small>Portfolio mark</small></div>
      </div>
    </section>
  );
}

function Positions({ positions, equity, loading }: { positions: ReturnType<typeof useDashboardData>["positions"]; equity: number; loading: boolean }) {
  return (
    <section className="panel positions-panel" aria-labelledby="positions-title">
      <SectionHeader eyebrow="Portfolio" title="Open positions" action={<button className="text-button">View all <ChevronRight size={15} /></button>} />
      {loading ? <div className="table-loading"><span /><span /><span /><span /></div> : positions.length === 0 ? (
        <div className="empty-state"><BriefcaseBusiness size={24} /><strong>No open positions</strong><p>Filled paper orders will appear here.</p></div>
      ) : (
        <div className="table-scroll">
          <table>
            <thead><tr><th>Asset</th><th>Quantity</th><th>Avg. price</th><th>Market value</th><th>Unrealized P&amp;L</th><th>Allocation</th></tr></thead>
            <tbody>{positions.map((position) => {
              const positive = position.unrealized_pl >= 0;
              return <tr key={position.symbol}>
                <td><div className="asset-cell"><span>{position.symbol.slice(0, 2)}</span><div><strong>{position.symbol}</strong><small>{position.side} · USD</small></div></div></td>
                <td>{position.qty.toLocaleString(undefined, { maximumFractionDigits: 3 })}</td>
                <td>{money(position.avg_entry_price)}</td>
                <td><strong>{money(position.market_value)}</strong><small>@ {money(position.current_price)}</small></td>
                <td className={positive ? "positive" : "negative"}><strong>{positive ? "+" : ""}{money(position.unrealized_pl)}</strong><small>{positive ? "+" : ""}{position.unrealized_pl_pct.toFixed(2)}%</small></td>
                <td><span className="allocation-label">{((position.market_value / equity) * 100).toFixed(1)}%</span><i className="allocation"><i style={{ width: `${Math.min(100, (position.market_value / equity) * 400)}%` }} /></i></td>
              </tr>;
            })}</tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function AgentPanel({ onReview }: { onReview: () => void }) {
  return (
    <section className="panel agent-panel" aria-labelledby="agent-title">
      <SectionHeader eyebrow="Accountable intelligence" title="Agent analyst" action={<span className="working"><i /> Reasoning</span>} />
      <div className="agent-task">
        <span className="agent-orb"><Bot size={22} /></span>
        <div><small>Current task</small><h3>Assessing semiconductor exposure</h3></div>
      </div>
      <p className="agent-rationale">Your NVDA position has moved above its strategy target. I’m comparing momentum strength, portfolio concentration, and tax impact before drafting a rebalance proposal.</p>
      <div className="evidence-strip"><span><Check size={13} /> Prices fresh</span><span><Check size={13} /> 5 sources</span><span><ShieldCheck size={13} /> Policy loaded</span></div>
      <div className="confidence"><div><span>Evidence confidence</span><b>82%</b></div><i><i /></i><small>AI output is advisory. Every order requires deterministic risk validation and your approval.</small></div>
      <button className="primary-button" onClick={onReview}>Review proposal <ChevronRight size={16} /></button>
    </section>
  );
}

function Strategies({ notify }: { notify: (text: string) => void }) {
  return (
    <section className="panel strategy-panel" aria-labelledby="strategies-title">
      <SectionHeader eyebrow="Automation" title="Strategy operations" action={<button className="text-button" onClick={() => notify("Strategy workspace is planned for the next implementation pass.")}>Manage <ChevronRight size={15} /></button>} />
      <div className="strategy-list">
        {strategies.map((strategy, index) => (
          <article key={strategy.name}>
            <button className={cx("strategy-toggle", index === 2 && "paused")} aria-label={`${index === 2 ? "Start" : "Pause"} ${strategy.name}`} onClick={() => notify(`${strategy.name} controls remain paper-only in this overview.`)}>{index === 2 ? <Play size={14} /> : <Pause size={14} />}</button>
            <div className="strategy-main"><strong>{strategy.name}</strong><small>{strategy.universe}</small></div>
            <span className={cx("strategy-state", strategy.state.toLowerCase())}>{strategy.state}</span>
            <div className="strategy-metric positive"><small>Return</small><strong>+{strategy.returnPct.toFixed(2)}%</strong></div>
            <div className="strategy-metric negative"><small>Max DD</small><strong>{strategy.drawdown.toFixed(2)}%</strong></div>
            <div className="strategy-next"><Clock3 size={13} /><span>{strategy.next}</span></div>
          </article>
        ))}
      </div>
      <p className="backtest-note">Backtested performance does not guarantee future results.</p>
    </section>
  );
}

function RiskPanel({ killActive, onKill }: { killActive: boolean; onKill: () => void }) {
  return (
    <section className="panel risk-panel" aria-labelledby="risk-title">
      <SectionHeader eyebrow="Policy engine" title="Risk posture" action={<span className={cx("policy-state", killActive && "halted")}><ShieldCheck size={13} /> {killActive ? "Halted" : "Within policy"}</span>} />
      <div className="risk-meter"><div className="risk-ring"><strong>{killActive ? "0" : "68"}</strong><span>/ 100</span></div><div><strong>{killActive ? "Execution paused" : "Moderate capacity"}</strong><p>{killActive ? "New orders are blocked." : "Room remains within your configured limits."}</p></div></div>
      <div className="risk-rows">
        <div><span>Daily loss budget</span><b>18%</b><i><i style={{ width: "18%" }} /></i><small>$438 of $2,500</small></div>
        <div><span>Largest concentration</span><b>19.4%</b><i><i style={{ width: "64%" }} /></i><small>NVDA · limit 30%</small></div>
        <div className="freshness"><span>Market data freshness</span><b><Wifi size={13} /> 0.8s</b><small>Inside 15s policy</small></div>
      </div>
      <button className={cx("kill-button", killActive && "active")} onClick={onKill}><Power size={17} />{killActive ? "Clear execution halt" : "Emergency kill switch"}</button>
    </section>
  );
}

function ActivityTimeline() {
  return (
    <section className="panel activity-panel" aria-labelledby="activity-title">
      <SectionHeader eyebrow="Immutable trail" title="Recent activity" action={<button className="text-button">Open audit <ChevronRight size={15} /></button>} />
      <div className="timeline">
        {timeline.map((item, index) => {
          const Icon = item.icon;
          return <article key={item.title}><span className={cx("event-icon", item.tone)}><Icon size={14} /></span><div><strong>{item.title}</strong><small>{item.detail}</small></div><time>{item.time}</time>{index < timeline.length - 1 && <i className="event-line" />}</article>;
        })}
      </div>
    </section>
  );
}

function Dialog({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  const closeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => closeRef.current?.focus(), []);
  return (
    <div className="dialog-backdrop" role="presentation" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <section className="dialog" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
        <header><h2 id="dialog-title">{title}</h2><button ref={closeRef} className="icon-button" onClick={onClose} aria-label="Close dialog"><X size={18} /></button></header>
        {children}
      </section>
    </div>
  );
}

function ProposalDialog({ onClose }: { onClose: () => void }) {
  return <Dialog title="Rebalance proposal" onClose={onClose}>
    <div className="proposal-summary"><span><Bot size={19} /></span><div><small>Drafted by Agent Analyst</small><strong>Reduce single-name concentration</strong></div></div>
    <p>Trim 18 shares of NVDA and move the proceeds to SPY. This lowers estimated concentration from 19.4% to 17.1% while keeping semiconductor exposure through the index.</p>
    <dl className="proposal-grid"><div><dt>Estimated value</dt><dd>$3,096.00</dd></div><div><dt>Environment</dt><dd>Paper only</dd></div><div><dt>Risk status</dt><dd className="positive">15 checks ready</dd></div><div><dt>Confidence</dt><dd>82% evidence</dd></div></dl>
    <div className="dialog-callout"><ShieldCheck size={17} /><span>Reviewing does not place an order. Final submission remains behind policy validation and explicit approval.</span></div>
    <footer><button className="secondary-button" onClick={onClose}>Dismiss</button><button className="primary-button" disabled>Submit for risk check <ChevronRight size={15} /></button></footer>
  </Dialog>;
}

function KillDialog({ active, onClose, onConfirm }: { active: boolean; onClose: () => void; onConfirm: () => Promise<void> }) {
  const [confirmation, setConfirmation] = useState("");
  const [working, setWorking] = useState(false);
  const valid = active || confirmation === "PAUSE";
  return <Dialog title={active ? "Clear execution halt?" : "Pause all execution?"} onClose={onClose}>
    <div className="danger-mark"><TriangleAlert size={22} /></div>
    <p>{active ? "This re-enables eligible order flow under the current trading policy. Existing policy and approval gates remain active." : "The kill switch immediately blocks new orders. It does not liquidate positions, and live positions are never closed automatically."}</p>
    {!active && <label className="confirm-field"><span>Type <b>PAUSE</b> to confirm</span><input value={confirmation} onChange={(event) => setConfirmation(event.target.value.toUpperCase())} autoComplete="off" /></label>}
    <footer><button className="secondary-button" onClick={onClose}>Cancel</button><button className="danger-button" disabled={!valid || working} onClick={async () => { setWorking(true); await onConfirm(); setWorking(false); }}>{working ? <RefreshCw size={15} className="spin" /> : <Power size={15} />}{active ? "Clear halt" : "Activate kill switch"}</button></footer>
  </Dialog>;
}

function UpdateDialog({ update, onClose, onConfirm }: { update: UpdateStatus; onClose: () => void; onConfirm: () => Promise<void> }) {
  const [working, setWorking] = useState(false);
  return <Dialog title={`Install Financier v${update.latest_version}?`} onClose={onClose}>
    <div className="proposal-summary"><span><Download size={19} /></span><div><small>Stable update channel</small><strong>Verified Windows installer</strong></div></div>
    <p>Financier will verify the official GitHub Release, close this window, and hand off to a separate update supervisor. The supervisor waits for a clean shutdown, installs the update, verifies the installed version, and then restarts Financier.</p>
    <div className="dialog-callout"><ShieldCheck size={17} /><span>Your LocalAppData configuration, trading state, and audit history remain outside the installation directory and will be preserved.</span></div>
    <footer><button className="secondary-button" onClick={onClose} disabled={working}>Not now</button><button className="primary-button" disabled={working} onClick={async () => { setWorking(true); try { await onConfirm(); } finally { setWorking(false); } }}>{working ? <RefreshCw size={15} className="spin" /> : <Download size={15} />}Download, verify &amp; install</button></footer>
  </Dialog>;
}

const pagePaths: Record<string, string> = {
  Overview: "/", Markets: "/markets", Trading: "/trading", Portfolio: "/portfolio",
  Strategies: "/strategies", "Agent Lab": "/agent-lab", Alerts: "/alerts", Audit: "/audit", Settings: "/settings",
};

function pageFromPath(pathname: string) {
  return Object.entries(pagePaths).find(([, path]) => path === pathname)?.[0] ?? "Overview";
}

function messageOf(error: unknown) {
  return error instanceof ApiError || error instanceof Error ? error.message : "The request could not be completed.";
}

function PageIntro({ eyebrow, title, copy, action }: { eyebrow: string; title: string; copy: string; action?: ReactNode }) {
  return <header className="page-intro"><div><span>{eyebrow}</span><h2>{title}</h2><p>{copy}</p></div>{action}</header>;
}

function StateMessage({ kind = "empty", children }: { kind?: "empty" | "error" | "loading"; children: ReactNode }) {
  return <div className={cx("state-message", kind)} role={kind === "error" ? "alert" : "status"}>{kind === "loading" ? <RefreshCw size={17} className="spin" /> : kind === "error" ? <TriangleAlert size={17} /> : <Activity size={17} />}<span>{children}</span></div>;
}

function ConfirmDialog({ title, copy, confirm, tone = "danger", onClose, onConfirm }: { title: string; copy: string; confirm: string; tone?: "danger" | "safe"; onClose: () => void; onConfirm: () => Promise<void> }) {
  const [working, setWorking] = useState(false);
  return <Dialog title={title} onClose={onClose}><p>{copy}</p><footer><button className="secondary-button" onClick={onClose}>Keep current state</button><button className={tone === "danger" ? "danger-button" : "primary-button"} disabled={working} onClick={async () => { setWorking(true); try { await onConfirm(); } finally { setWorking(false); } }}>{working ? <RefreshCw size={15} className="spin" /> : tone === "danger" ? <TriangleAlert size={15} /> : <Check size={15} />}{confirm}</button></footer></Dialog>;
}

function MarketsPage({ onTrade }: { onTrade: (symbol: string) => void }) {
  const [query, setQuery] = useState("AAPL");
  const [results, setResults] = useState<Awaited<ReturnType<typeof marketApi.search>>["results"]>([]);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [selected, setSelected] = useState("AAPL");
  const [status, setStatus] = useState<"idle" | "loading" | "error">("idle");
  const [error, setError] = useState("");
  const lookup = async (symbol = selected) => {
    setStatus("loading"); setError("");
    try { setSnapshot(await marketApi.snapshot(symbol.toUpperCase())); setSelected(symbol.toUpperCase()); setStatus("idle"); }
    catch (err) { setError(messageOf(err)); setStatus("error"); }
  };
  useEffect(() => { void lookup("AAPL"); }, []);
  useEffect(() => {
    if (!query.trim()) { setResults([]); return; }
    const timer = window.setTimeout(async () => {
      try { setResults((await marketApi.search(query.trim())).results); } catch { setResults([]); }
    }, 280);
    return () => window.clearTimeout(timer);
  }, [query]);
  return <>
    <PageIntro eyebrow="Market data" title="Markets" copy="Search the configured provider, inspect a current snapshot, then carry the symbol into a paper order intent." />
    <div className="workspace-grid markets-layout">
      <section className="panel form-panel"><SectionHeader eyebrow="Asset directory" title="Symbol search" />
        <label className="field"><span>Symbol or company</span><div className="input-with-icon"><Search size={15} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="AAPL or Apple" /></div></label>
        <div className="search-results">{results.length === 0 ? <StateMessage>Type a symbol or name to search the active provider.</StateMessage> : results.map((asset) => <button key={asset.symbol} onClick={() => void lookup(asset.symbol)} className={selected === asset.symbol ? "selected" : ""}><span><strong>{asset.symbol}</strong><small>{asset.name}</small></span><span><small>{asset.exchange}</small><b>{asset.tradable ? "Tradable" : "View only"}</b></span></button>)}</div>
      </section>
      <section className="panel snapshot-panel"><SectionHeader eyebrow="Current snapshot" title={snapshot?.symbol ?? selected} action={<button className="icon-button" onClick={() => void lookup()} aria-label="Refresh snapshot"><RefreshCw size={16} /></button>} />
        {status === "loading" && <StateMessage kind="loading">Loading provider snapshot…</StateMessage>}
        {status === "error" && <StateMessage kind="error">{error}</StateMessage>}
        {snapshot && status !== "loading" && <><div className="snapshot-price"><strong>{money(snapshot.last_price)}</strong><span className={snapshot.change_pct >= 0 ? "positive" : "negative"}>{snapshot.change_pct >= 0 ? "+" : ""}{snapshot.change_pct.toFixed(2)}% · {money(snapshot.change)}</span></div><dl className="fact-grid"><div><dt>Day range</dt><dd>{money(snapshot.day_low)} — {money(snapshot.day_high)}</dd></div><div><dt>Volume</dt><dd>{compact(snapshot.volume)}</dd></div><div><dt>Source</dt><dd>{snapshot.feed_label || snapshot.source}</dd></div><div><dt>Observed</dt><dd>{new Date(snapshot.timestamp).toLocaleTimeString()}</dd></div></dl><div className="provenance-callout"><Wifi size={16} /><span>{snapshot.source === "mock" ? "Simulated market data. Paper execution may still route to a separate broker provider." : `Provider-reported ${snapshot.feed_label}. Quote stales after ${snapshot.stale_after_seconds}s.`}</span></div><button className="primary-button wide" onClick={() => onTrade(snapshot.symbol)}>Trade {snapshot.symbol} in paper <ArrowRight size={15} /></button></>}
      </section>
    </div>
  </>;
}

const emptyIntent: OrderIntent = { symbol: "AAPL", side: "buy", order_type: "market", qty: 1, time_in_force: "day" };
const cancellable = new Set(["new", "pending", "partially_filled"]);

function TradingPage({ mode, readiness, apiDegraded, initialSymbol, onMutated }: { mode: ReturnType<typeof useDashboardData>["mode"]; readiness: MarketReadiness | null; apiDegraded: boolean; initialSymbol: string; onMutated: () => Promise<void> }) {
  const [intent, setIntent] = useState<OrderIntent>({ ...emptyIntent, symbol: initialSymbol || "AAPL" });
  const [amountMode, setAmountMode] = useState<"qty" | "notional">("qty");
  const [quote, setQuote] = useState<Quote | null>(null);
  const [quoteError, setQuoteError] = useState("");
  const [risk, setRisk] = useState<RiskDecision | null>(null);
  const [approved, setApproved] = useState(false);
  const [busy, setBusy] = useState("");
  const [result, setResult] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [orders, setOrders] = useState<Order[]>([]);
  const [proposals, setProposals] = useState<TradeProposal[]>([]);
  const [ordersError, setOrdersError] = useState("");
  const [cancelTarget, setCancelTarget] = useState<Order | null>(null);
  const update = <K extends keyof OrderIntent>(key: K, value: OrderIntent[K]) => { setIntent((current) => ({ ...current, [key]: value })); setRisk(null); setApproved(false); };
  const loadOrders = async () => { setOrdersError(""); try { const [nextOrders, nextProposals] = await Promise.all([tradingApi.orders(), tradingApi.proposals()]); setOrders(nextOrders); setProposals(nextProposals); } catch (err) { setOrdersError(messageOf(err)); } };
  useEffect(() => { void loadOrders(); }, []);
  useEffect(() => {
    if (!intent.symbol.trim()) { setQuote(null); return; }
    const timer = window.setTimeout(async () => { setQuoteError(""); try { setQuote(await marketApi.quote(intent.symbol.trim().toUpperCase())); } catch (err) { setQuote(null); setQuoteError(messageOf(err)); } }, 320);
    return () => window.clearTimeout(timer);
  }, [intent.symbol]);
  const executionReasons = [mode.mode !== "paper" && `Execution mode is ${mode.mode}, not paper.`, mode.kill_switch_active && "Kill switch is active.", apiDegraded && "Core API is degraded.", readiness?.execution.mode !== "paper" && "Runtime readiness is not configured for paper execution.", !quote && "A current quote is required.", quoteError && "Quote lookup failed."].filter(Boolean) as string[];
  const estimated = intent.notional ?? ((intent.qty ?? 0) * (quote?.mid ?? 0));
  const validateShape = () => {
    if (!intent.symbol.trim()) return "Enter a symbol.";
    if (amountMode === "qty" && (!intent.qty || intent.qty <= 0)) return "Quantity must be greater than zero.";
    if (amountMode === "notional" && (!intent.notional || intent.notional <= 0)) return "Notional must be greater than zero.";
    if ((intent.order_type === "limit" || intent.order_type === "stop_limit") && !intent.limit_price) return "A limit price is required.";
    if ((intent.order_type === "stop" || intent.order_type === "stop_limit") && !intent.stop_price) return "A stop price is required.";
    return "";
  };
  const preview = async () => { const invalid = validateShape(); if (invalid) { setResult({ tone: "error", text: invalid }); return; } setBusy("risk"); setResult(null); try { setRisk(await riskApi.preview({ ...intent, symbol: intent.symbol.toUpperCase() })); } catch (err) { setRisk(null); setResult({ tone: "error", text: messageOf(err) }); } finally { setBusy(""); } };
  const submit = async () => { setBusy("submit"); setResult(null); try { const proposal = await tradingApi.propose({ ...intent, symbol: intent.symbol.toUpperCase() }); if (proposal.risk_allowed !== true) throw new Error(proposal.risk_reasons.join("; ") || "The proposal was rejected by policy."); const approvedResult = await tradingApi.approve(proposal.id); const order = approvedResult.order; if (!order) throw new Error("The proposal was approved without an order response."); setResult({ tone: "ok", text: `Proposal ${proposal.id} explicitly approved. Paper order ${order.id} has broker status ${order.status}. Correlation: ${proposal.correlation_id}.` }); setApproved(false); setRisk(null); await Promise.all([loadOrders(), onMutated()]); } catch (err) { setResult({ tone: "error", text: messageOf(err) }); } finally { setBusy(""); } };
  return <>
    <PageIntro eyebrow="Execution workspace" title="Paper trading" copy="A deliberately staged workflow keeps intent, deterministic policy, your approval, and broker status distinct." action={<span className={cx("environment-badge", mode.mode !== "paper" && "attention")}><i />{mode.mode} mode</span>} />
    <ol className="execution-steps" aria-label="Order workflow"><li className="done"><span>1</span><b>Intent</b></li><li className={risk ? "done" : "active"}><span>2</span><b>Risk preview</b></li><li className={approved ? "done" : risk?.allowed ? "active" : ""}><span>3</span><b>Explicit approval</b></li><li className={result?.tone === "ok" ? "done" : ""}><span>4</span><b>Broker status</b></li></ol>
    <div className="workspace-grid trade-layout">
      <form className="panel form-panel" onSubmit={(event) => { event.preventDefault(); void preview(); }}><SectionHeader eyebrow="Stage 01" title="Order intent" />
        <div className="segmented"><button type="button" className={intent.side === "buy" ? "active buy" : ""} onClick={() => update("side", "buy")}>Buy</button><button type="button" className={intent.side === "sell" ? "active sell" : ""} onClick={() => update("side", "sell")}>Sell</button></div>
        <div className="form-grid"><label className="field"><span>Symbol</span><input value={intent.symbol} onChange={(e) => update("symbol", e.target.value.toUpperCase())} /></label><label className="field"><span>Order type</span><select value={intent.order_type} onChange={(e) => update("order_type", e.target.value as OrderIntent["order_type"])}><option value="market">Market</option><option value="limit">Limit</option><option value="stop">Stop</option><option value="stop_limit">Stop limit</option></select></label></div>
        <div className="amount-switch"><span>Size by</span><button type="button" className={amountMode === "qty" ? "active" : ""} onClick={() => { setAmountMode("qty"); setIntent((current) => ({ ...current, qty: current.qty ?? 1, notional: undefined })); setRisk(null); }}>Quantity</button><button type="button" className={amountMode === "notional" ? "active" : ""} onClick={() => { setAmountMode("notional"); setIntent((current) => ({ ...current, notional: current.notional ?? 100, qty: undefined })); setRisk(null); }}>Notional</button></div>
        <div className="form-grid"><label className="field"><span>{amountMode === "qty" ? "Quantity" : "Notional USD"}</span><input type="number" min="0" step={amountMode === "qty" ? "0.0001" : "0.01"} value={amountMode === "qty" ? intent.qty ?? "" : intent.notional ?? ""} onChange={(e) => update(amountMode, Number(e.target.value) as never)} /></label><label className="field"><span>Time in force</span><select value={intent.time_in_force} onChange={(e) => update("time_in_force", e.target.value as "day" | "gtc")}><option value="day">Day</option><option value="gtc">Good ’til canceled</option></select></label></div>
        {(intent.order_type === "limit" || intent.order_type === "stop_limit") && <label className="field"><span>Limit price</span><input type="number" min="0" step="0.01" value={intent.limit_price ?? ""} onChange={(e) => update("limit_price", Number(e.target.value) || undefined)} /></label>}
        {(intent.order_type === "stop" || intent.order_type === "stop_limit") && <label className="field"><span>Stop price</span><input type="number" min="0" step="0.01" value={intent.stop_price ?? ""} onChange={(e) => update("stop_price", Number(e.target.value) || undefined)} /></label>}
        <div className={cx("quote-strip", quoteError && "error", quote?.is_stale && "stale")}>{quote ? <><span><small>{quote.is_stale ? `Stale quote · ${elapsed(quote.age_seconds)} old` : `Fresh quote · ${quote.source}`}</small><b>{money(quote.mid)}</b></span><span><small>Spread</small><b>{money(quote.spread, 4)}</b></span><span><small>Est. notional</small><b>{money(estimated)}</b></span></> : <span><small>Quote</small><b>{quoteError || "Waiting for symbol…"}</b></span>}</div>
        <button className="primary-button wide" disabled={busy === "risk" || !quote} type="submit">{busy === "risk" ? <RefreshCw size={15} className="spin" /> : <ShieldCheck size={15} />}Run server risk preview</button>
      </form>
      <section className="panel approval-panel"><SectionHeader eyebrow="Stages 02—04" title="Validate & approve" />
        {executionReasons.length > 0 && <div className="blocker"><Ban size={17} /><div><strong>Execution disabled</strong>{executionReasons.map((reason) => <span key={reason}>{reason}</span>)}</div></div>}
        {!risk ? <StateMessage>Build the order intent and request a deterministic server-side policy preview.</StateMessage> : <div className={cx("risk-decision", risk.allowed ? "allowed" : "denied")}><span>{risk.allowed ? <ShieldCheck size={22} /> : <TriangleAlert size={22} />}</span><div><small>Checked {new Date(risk.checked_at).toLocaleTimeString()}</small><h3>{risk.allowed ? "Policy allows this intent" : "Policy rejected this intent"}</h3>{risk.reasons.length ? <ul>{risk.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul> : <p>All configured deterministic checks passed.</p>}</div></div>}
        <label className={cx("approval-check", (!risk?.allowed || executionReasons.length > 0) && "disabled")}><input type="checkbox" checked={approved} disabled={!risk?.allowed || executionReasons.length > 0} onChange={(e) => setApproved(e.target.checked)} /><span><strong>I explicitly approve this paper order</strong><small>I understand this submits to the configured Alpaca paper execution provider and cannot affect a live account.</small></span></label>
        <button className="submit-order" disabled={!approved || !risk?.allowed || executionReasons.length > 0 || Boolean(busy)} onClick={() => void submit()}>{busy === "submit" ? <RefreshCw size={16} className="spin" /> : <Send size={16} />}Create & explicitly approve proposal</button>
        {result && <div className={cx("mutation-result", result.tone)} role="status">{result.tone === "ok" ? <Check size={16} /> : <TriangleAlert size={16} />}<span>{result.text}</span></div>}
      </section>
    </div>
    <section className="panel data-panel"><SectionHeader eyebrow="Broker state" title="Order history" action={<button className="text-button" onClick={() => void loadOrders()}><RefreshCw size={14} />Refresh</button>} />
      {ordersError ? <StateMessage kind="error">{ordersError}</StateMessage> : orders.length === 0 ? <StateMessage>No paper orders have been returned by the provider.</StateMessage> : <div className="table-scroll"><table><thead><tr><th>Order / proposal</th><th>Intent</th><th>Size</th><th>Status</th><th>Fill</th><th>Created</th><th /></tr></thead><tbody>{orders.map((order) => { const proposal = proposals.find((item) => item.id === order.proposal_id); return <tr key={order.id}><td><strong className="mono">{order.id.slice(0, 12)}</strong><small>{order.proposal_id ? `Proposal ${order.proposal_id.slice(0, 12)}` : order.client_order_id.slice(0, 12)}</small>{proposal && <small>Corr. {proposal.correlation_id.slice(0, 12)}</small>}</td><td><strong>{order.side.toUpperCase()} {order.symbol}</strong><small>{order.order_type} · {order.time_in_force}</small></td><td>{order.qty ? `${order.qty} shares` : money(order.notional ?? 0)}</td><td><span className={`status-token ${order.status}`}>{order.status}</span>{order.rejection_reason && <small>{order.rejection_reason}</small>}</td><td><strong>{order.filled_qty || 0}</strong><small>{order.filled_avg_price ? `@ ${money(order.filled_avg_price)}` : "Not filled"}</small></td><td>{new Date(order.created_at).toLocaleString()}</td><td>{cancellable.has(order.status) && <button className="icon-button danger" aria-label={`Cancel ${order.id}`} onClick={() => setCancelTarget(order)}><X size={15} /></button>}</td></tr>; })}</tbody></table></div>}
    </section>
    {cancelTarget && <ConfirmDialog title={`Cancel ${cancelTarget.symbol} order?`} copy={`This asks the paper broker to cancel order ${cancelTarget.id}. A fill may occur before the cancellation is accepted.`} confirm="Cancel paper order" onClose={() => setCancelTarget(null)} onConfirm={async () => { try { await tradingApi.cancel(cancelTarget.id); setResult({ tone: "ok", text: `Cancellation requested for ${cancelTarget.id}.` }); await loadOrders(); } catch (err) { setResult({ tone: "error", text: messageOf(err) }); } setCancelTarget(null); }} />}
  </>;
}

function PortfolioPage({ account, positions, loading, blocked, reload }: { account: ReturnType<typeof useDashboardData>["account"]; positions: ReturnType<typeof useDashboardData>["positions"]; loading: boolean; blocked: boolean; reload: () => Promise<void> }) {
  const [target, setTarget] = useState<string | null>(null); const [status, setStatus] = useState(""); const [closeError, setCloseError] = useState("");
  return <><PageIntro eyebrow="Paper account" title="Portfolio" copy="Account and position state comes directly from the configured trading provider. Closing creates a paper market order." />
    <div className="account-band"><div><span>Equity</span><strong>{money(account.equity)}</strong></div><div><span>Cash</span><strong>{money(account.cash)}</strong></div><div><span>Buying power</span><strong>{money(account.buying_power)}</strong></div><div><span>Environment</span><strong className={account.environment === "paper" ? "positive" : "negative"}>{account.environment}</strong></div></div>
    <section className="panel data-panel"><SectionHeader eyebrow="Provider positions" title="Open positions" action={<button className="text-button" onClick={() => void reload()}><RefreshCw size={14} />Reload</button>} />{status && <div className="mutation-result ok" role="status"><Check size={15} />{status}</div>}{closeError && <div className="mutation-result error" role="alert"><TriangleAlert size={15} />{closeError}</div>}{loading ? <StateMessage kind="loading">Loading positions…</StateMessage> : positions.length === 0 ? <StateMessage>No open positions in this paper account.</StateMessage> : <div className="table-scroll"><table><thead><tr><th>Asset</th><th>Quantity</th><th>Entry</th><th>Current</th><th>Market value</th><th>Unrealized P&amp;L</th><th /></tr></thead><tbody>{positions.map((position) => <tr key={position.symbol}><td><strong>{position.symbol}</strong><small>{position.side}</small></td><td>{position.qty}</td><td>{money(position.avg_entry_price)}</td><td>{money(position.current_price)}</td><td>{money(position.market_value)}</td><td className={position.unrealized_pl >= 0 ? "positive" : "negative"}><strong>{money(position.unrealized_pl)}</strong><small>{position.unrealized_pl_pct.toFixed(2)}%</small></td><td><button className="secondary-button compact-button" disabled={blocked} onClick={() => { setCloseError(""); setTarget(position.symbol); }}>Close in paper</button></td></tr>)}</tbody></table></div>}</section>
    {target && <ConfirmDialog title={`Close ${target} position?`} copy="This submits a paper order to close the full provider-reported position. It does not touch any live account." confirm="Close paper position" onClose={() => setTarget(null)} onConfirm={async () => { try { const response = await tradingApi.close(target); setStatus(`Close order ${response.order_id} submitted.`); setCloseError(""); setTarget(null); await reload(); } catch (err) { setCloseError(`Position close failed: ${messageOf(err)}`); setTarget(null); } }} />}
  </>;
}

function StrategiesPage({ onTrade }: { onTrade: (symbol: string) => void }) {
  const starterIds = new Set(["ma_crossover", "rsi_reversion", "price_breakout", "volume_breakout", "bb_reversion", "trend_follow", "scheduled_dca"]);
  const [items, setItems] = useState<Strategy[]>([]);
  const [symbol, setSymbol] = useState("SPY");
  const [evaluation, setEvaluation] = useState("");
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState("");
  const [deleting, setDeleting] = useState<Strategy | null>(null);
  const [draft, setDraft] = useState({
    name: "RSI research draft",
    symbols: "AAPL",
    indicator: "rsi_14",
    entryOperator: "below",
    entryValue: 30,
    exitOperator: "above",
    exitValue: 70,
    notional: 1000,
    stopLoss: 5,
  });
  const load = async () => {
    try {
      setItems(await strategyApi.list());
      setError("");
    } catch (err) {
      setError(messageOf(err));
    }
  };
  useEffect(() => { void load(); }, []);
  const evaluate = async (item: Strategy) => {
    setBusy(item.id);
    setEvaluation("");
    try {
      const result = await strategyApi.evaluate(item.id, symbol.toUpperCase());
      setEvaluation(result.signal
        ? `${item.name}: ${result.signal.side.toUpperCase()} ${result.signal.symbol} at ${money(result.signal.price)} — ${result.signal.reason}`
        : `${item.name}: ${result.message || "No signal at the latest bar."}`);
    } catch (err) {
      setEvaluation(messageOf(err));
    } finally {
      setBusy("");
    }
  };
  const create = async () => {
    setBusy("create");
    setStatus("");
    setError("");
    try {
      const symbols = draft.symbols.split(",").map((item) => item.trim().toUpperCase()).filter(Boolean);
      const created = await strategyApi.create({
        name: draft.name.trim(),
        symbols,
        timeframe: "1D",
        entry_conditions: [{ indicator: draft.indicator, operator: draft.entryOperator, value: draft.entryValue }],
        exit_conditions: [{ indicator: draft.indicator, operator: draft.exitOperator, value: draft.exitValue }],
        position_sizing: { method: "fixed_notional", value: draft.notional, max_positions: 3 },
        risk_controls: { stop_loss_pct: draft.stopLoss, cooldown_bars: 5 },
      });
      setStatus(`${created.name} saved as a durable draft. It cannot place orders.`);
      await load();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy("");
    }
  };
  return <><PageIntro eyebrow="Deterministic research" title="Strategies" copy="Create durable structured drafts, inspect the starter registry, and evaluate either against provider history. Drafts never place orders." />
    <div className="workspace-grid strategy-builder">
      <form className="panel form-panel" onSubmit={(event) => { event.preventDefault(); void create(); }}>
        <SectionHeader eyebrow="Durable catalog" title="New strategy draft" />
        <label className="field"><span>Name</span><input required maxLength={160} value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} /></label>
        <label className="field"><span>Symbols, comma separated</span><input required value={draft.symbols} onChange={(event) => setDraft({ ...draft, symbols: event.target.value.toUpperCase() })} /></label>
        <div className="form-grid">
          <label className="field"><span>Indicator</span><select value={draft.indicator} onChange={(event) => setDraft({ ...draft, indicator: event.target.value })}><option value="rsi_14">RSI 14</option><option value="close">Close price</option><option value="rvol_20">Relative volume 20</option></select></label>
          <label className="field"><span>Entry rule</span><select value={draft.entryOperator} onChange={(event) => setDraft({ ...draft, entryOperator: event.target.value })}><option value="below">Below</option><option value="above">Above</option></select></label>
        </div>
        <div className="form-grid">
          <label className="field"><span>Entry threshold</span><input type="number" step="0.01" value={draft.entryValue} onChange={(event) => setDraft({ ...draft, entryValue: Number(event.target.value) })} /></label>
          <label className="field"><span>Exit rule</span><select value={draft.exitOperator} onChange={(event) => setDraft({ ...draft, exitOperator: event.target.value })}><option value="above">Above</option><option value="below">Below</option></select></label>
        </div>
        <label className="field"><span>Exit threshold</span><input type="number" step="0.01" value={draft.exitValue} onChange={(event) => setDraft({ ...draft, exitValue: Number(event.target.value) })} /></label>
        <div className="form-grid">
          <label className="field"><span>Fixed notional USD</span><input type="number" min="1" step="0.01" value={draft.notional} onChange={(event) => setDraft({ ...draft, notional: Number(event.target.value) })} /></label>
          <label className="field"><span>Stop loss %</span><input type="number" min="0.01" step="0.01" value={draft.stopLoss} onChange={(event) => setDraft({ ...draft, stopLoss: Number(event.target.value) })} /></label>
        </div>
        <div className="boundary-note"><LockKeyhole size={15} /><span>Saving records a deterministic definition only. Broker submission still requires a separate paper proposal, risk check, and approval.</span></div>
        <button className="primary-button wide" disabled={busy === "create"}>{busy === "create" ? <RefreshCw size={14} className="spin" /> : <FileCheck2 size={14} />}Save strategy draft</button>
      </form>
      <section className="panel catalog-summary">
        <SectionHeader eyebrow="Persistence boundary" title="What is saved" />
        <dl className="settings-facts">
          <div><dt>Definitions</dt><dd>Strategies and alerts</dd></div>
          <div><dt>Storage</dt><dd>Atomic local catalog</dd></div>
          <div><dt>Execution</dt><dd className="positive">Separate approval path</dd></div>
          <div><dt>Live authority</dt><dd className="negative">Never persisted here</dd></div>
        </dl>
        <p>Custom drafts remain available after an app restart and can be evaluated or backtested through the same deterministic engine as built-in starters.</p>
      </section>
    </div>
    <div className="strategy-toolbar"><label className="field"><span>Evaluation symbol</span><input value={symbol} onChange={(e) => setSymbol(e.target.value.toUpperCase())} /></label>{evaluation && <div className="signal-output" role="status"><Activity size={16} /><span>{evaluation}</span><button onClick={() => onTrade(symbol)}>Open paper ticket</button></div>}</div>
    {status && <div className="mutation-result ok" role="status"><Check size={15} />{status}</div>}
    {error ? <StateMessage kind="error">{error}</StateMessage> : items.length === 0 ? <StateMessage kind="loading">Loading strategy registry…</StateMessage> : <div className="strategy-directory">{items.map((item) => <article className="panel" key={item.id}><header><div><span className="status-token">{item.status}</span><h3>{item.name}</h3><code>{item.id}</code></div><div className="catalog-actions"><button className="secondary-button compact-button" disabled={Boolean(busy)} onClick={() => void evaluate(item)}>{busy === item.id ? <RefreshCw size={14} className="spin" /> : <Activity size={14} />}Evaluate</button>{!starterIds.has(item.id) && <button className="icon-button danger" aria-label={`Delete ${item.name}`} onClick={() => setDeleting(item)}><Trash2 size={15} /></button>}</div></header><dl><div><dt>Universe</dt><dd>{item.symbols.join(", ")}</dd></div><div><dt>Timeframe</dt><dd>{item.timeframe}</dd></div><div><dt>Sizing</dt><dd>{item.position_sizing.method} · {item.position_sizing.value}</dd></div><div><dt>Risk</dt><dd>{item.risk_controls.stop_loss_pct ? `${item.risk_controls.stop_loss_pct}% stop` : "Configured controls"}</dd></div></dl><p>{item.entry_conditions.map((condition) => `${condition.indicator} ${condition.operator} ${condition.value}`).join(" · ")}</p></article>)}</div>}
    <p className="backtest-warning"><TriangleAlert size={14} /> Backtested performance does not guarantee future results.</p>
    {deleting && <ConfirmDialog title={`Delete “${deleting.name}”?`} copy="This permanently removes the custom strategy from the durable local catalog. Built-in starters cannot be deleted." confirm="Delete strategy" onClose={() => setDeleting(null)} onConfirm={async () => { try { await strategyApi.remove(deleting.id); setDeleting(null); await load(); setStatus(`${deleting.name} deleted from the catalog.`); } catch (err) { setError(messageOf(err)); setDeleting(null); } }} />}
  </>;
}

function AgentLabPage({ onTrade }: { onTrade: (symbol: string) => void }) {
  const [symbol, setSymbol] = useState("SPY"); const [qty, setQty] = useState(1); const [proposals, setProposals] = useState<TradeProposal[]>([]); const [status, setStatus] = useState("");
  const load = async () => { try { setProposals(await tradingApi.proposals()); } catch (err) { setStatus(messageOf(err)); } };
  useEffect(() => { void load(); }, []);
  return <><PageIntro eyebrow="Structured intelligence" title="Agent Lab" copy="Turn analysis into a reviewable order intent—never autonomous broker authority." />
    <div className="agent-boundary panel"><div className="agent-boundary-head"><span><Bot size={22} /></span><div><small>Capability boundary</small><h3>Proposal drafting is advisory</h3></div></div><div className="boundary-flow"><div><Sparkles size={17} /><b>Evidence</b><small>Market and portfolio context</small></div><ArrowRight size={18} /><div><FileCheck2 size={17} /><b>Structured intent</b><small>Typed fields, no free-form execution</small></div><ArrowRight size={18} /><div><ShieldCheck size={17} /><b>Policy</b><small>Deterministic server checks</small></div><ArrowRight size={18} /><div><LockKeyhole size={17} /><b>Your approval</b><small>Required before paper submission</small></div></div><div className="boundary-note"><TriangleAlert size={16} /><span>Creating a proposal records an intent and runs server policy. It does not place an order. Approval remains a separate user action in the Trading workspace.</span></div><div className="lab-action"><label className="field"><span>Draft symbol</span><input value={symbol} onChange={(e) => setSymbol(e.target.value.toUpperCase())} /></label><label className="field"><span>Quantity</span><input type="number" min="0.0001" step="0.0001" value={qty} onChange={(e) => setQty(Number(e.target.value))} /></label><button className="secondary-button" onClick={async () => { try { const proposal = await tradingApi.propose({ symbol, side: "buy", order_type: "market", qty, time_in_force: "day" }); setStatus(`Proposal ${proposal.id} drafted. No broker order was placed.`); await load(); } catch (err) { setStatus(messageOf(err)); } }}>Create proposal only <FileCheck2 size={15} /></button><button className="primary-button" onClick={() => onTrade(symbol)}>Review in trading <ArrowRight size={15} /></button></div>{status && <div className="mutation-result ok" role="status"><Activity size={15} />{status}</div>}</div>
    <section className="panel data-panel"><SectionHeader eyebrow="Proposal lifecycle" title="Recent structured proposals" action={<button className="icon-button" onClick={() => void load()}><RefreshCw size={15} /></button>} />{proposals.length === 0 ? <StateMessage>No proposals have been recorded.</StateMessage> : <div className="table-scroll"><table><thead><tr><th>Proposal</th><th>Intent</th><th>Risk</th><th>Status</th><th>Correlation</th><th /></tr></thead><tbody>{proposals.map((proposal) => <tr key={proposal.id}><td><strong className="mono">{proposal.id.slice(0, 12)}</strong></td><td>{proposal.order.side?.toUpperCase()} {proposal.order.symbol}<small>{proposal.order.qty ? `${proposal.order.qty} shares` : money(proposal.order.notional || 0)}</small></td><td className={proposal.risk_allowed ? "positive" : "negative"}>{proposal.risk_allowed ? "Allowed" : proposal.risk_reasons.join("; ")}</td><td><span className="status-token">{proposal.status}</span></td><td><code>{proposal.correlation_id.slice(0, 12)}</code></td><td>{proposal.status === "ready" || proposal.status === "blocked" ? <button className="secondary-button compact-button" onClick={async () => { await tradingApi.reject(proposal.id); setStatus(`Proposal ${proposal.id} rejected without execution.`); await load(); }}>Reject</button> : null}</td></tr>)}</tbody></table></div>}</section>
  </>;
}

function AlertsPage() {
  const [items, setItems] = useState<AlertRule[]>([]); const [error, setError] = useState(""); const [status, setStatus] = useState(""); const [deleting, setDeleting] = useState<AlertRule | null>(null); const [form, setForm] = useState({ name: "Price threshold", symbol: "AAPL", operator: "above" as "above" | "below", threshold: 200 });
  const load = async () => { try { setItems(await alertApi.list()); setError(""); } catch (err) { setError(messageOf(err)); } };
  useEffect(() => { void load(); }, []);
  return <><PageIntro eyebrow="Rule monitoring" title="Alerts" copy="Create and test in-app rules. External email, SMS, Slack, and webhook delivery workers are not operational in this local build." />
    <div className="workspace-grid alerts-layout"><form className="panel form-panel" onSubmit={async (e) => { e.preventDefault(); try { await alertApi.createPrice(form.name, form.symbol.toUpperCase(), form.operator, form.threshold); setStatus("In-app price rule created."); await load(); } catch (err) { setError(messageOf(err)); } }}><SectionHeader eyebrow="New rule" title="Price threshold" /><label className="field"><span>Name</span><input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></label><div className="form-grid"><label className="field"><span>Symbol</span><input value={form.symbol} onChange={(e) => setForm({ ...form, symbol: e.target.value.toUpperCase() })} /></label><label className="field"><span>Condition</span><select value={form.operator} onChange={(e) => setForm({ ...form, operator: e.target.value as typeof form.operator })}><option value="above">Above</option><option value="below">Below</option></select></label></div><label className="field"><span>Threshold USD</span><input type="number" step="0.01" value={form.threshold} onChange={(e) => setForm({ ...form, threshold: Number(e.target.value) })} /></label><button className="primary-button wide">Create in-app alert</button></form>
      <section className="panel alert-list"><SectionHeader eyebrow="Configured rules" title={`${items.length} alerts`} action={<button className="icon-button" onClick={() => void load()}><RefreshCw size={15} /></button>} />{status && <div className="mutation-result ok"><Check size={15} />{status}</div>}{error ? <StateMessage kind="error">{error}</StateMessage> : items.length === 0 ? <StateMessage>No alert rules configured.</StateMessage> : items.map((item) => <article key={item.id}><div><span className={`severity ${item.severity}`}>{item.severity}</span><strong>{item.name}</strong><small>{item.condition.symbol || item.symbols.join(", ")} · {item.condition.operator} {item.condition.threshold}</small></div><span className="status-token">{item.enabled ? "enabled" : "disabled"}</span><button className="secondary-button compact-button" onClick={async () => { try { const trigger = await alertApi.test(item.id); setStatus(trigger ? trigger.message : `${item.name} did not fire at the current value.`); } catch (err) { setError(messageOf(err)); } }}>Test</button><button className="icon-button danger" onClick={() => setDeleting(item)} aria-label={`Delete ${item.name}`}><Trash2 size={15} /></button></article>)}</section></div>
    {deleting && <ConfirmDialog title={`Delete “${deleting.name}”?`} copy="This permanently removes the alert rule from the durable local catalog." confirm="Delete alert" onClose={() => setDeleting(null)} onConfirm={async () => { await alertApi.remove(deleting.id); setDeleting(null); await load(); }} />}
  </>;
}

function AuditPage() {
  const [events, setEvents] = useState<AuditEvent[]>([]); const [categories, setCategories] = useState<string[]>([]); const [category, setCategory] = useState(""); const [error, setError] = useState("");
  const load = async () => { try { const [rows, cats] = await Promise.all([auditApi.list(category), auditApi.categories()]); setEvents(rows); setCategories(cats.categories); setError(""); } catch (err) { setError(messageOf(err)); } };
  useEffect(() => { void load(); }, [category]);
  return <><PageIntro eyebrow="Append-only record" title="Audit" copy="Review execution, approval, policy, and configuration events with correlation context; export the same record as JSONL." action={<button className="secondary-button" onClick={() => void auditApi.download()}><Download size={15} />Export JSONL</button>} />
    <section className="panel data-panel"><div className="audit-toolbar"><label className="field"><span>Category</span><select value={category} onChange={(e) => setCategory(e.target.value)}><option value="">All categories</option>{categories.map((item) => <option key={item}>{item}</option>)}</select></label><button className="icon-button" onClick={() => void load()}><RefreshCw size={15} /></button></div>{error ? <StateMessage kind="error">{error}</StateMessage> : events.length === 0 ? <StateMessage>No audit events match this filter.</StateMessage> : <div className="audit-events">{events.map((event) => <details key={event.id}><summary><span className="event-category">{event.category}</span><strong>{event.action}</strong><span>{event.actor}</span><time>{new Date(event.ts).toLocaleString()}</time><code>{event.environment || "—"}</code></summary><div><dl><dt>Event ID</dt><dd>{event.id}</dd><dt>Correlation</dt><dd>{event.correlation_id || "Not supplied"}</dd></dl><pre>{JSON.stringify(event.payload, null, 2)}</pre></div></details>)}</div>}</section>
  </>;
}

function SettingsPage({ mode, runtime, readiness, update, checkingUpdate, onCheckUpdate, onInstallUpdate, onKill }: { mode: ReturnType<typeof useDashboardData>["mode"]; runtime: ReturnType<typeof useDashboardData>["runtime"]; readiness: MarketReadiness | null; update: UpdateStatus | null; checkingUpdate: boolean; onCheckUpdate: () => Promise<void>; onInstallUpdate: () => void; onKill: () => void }) {
  const [policy, setPolicy] = useState<RiskPolicy | null>(null); const [error, setError] = useState(""); const [status, setStatus] = useState("");
  useEffect(() => { riskApi.policy().then(setPolicy).catch((err) => setError(messageOf(err))); }, []);
  const save = async () => { if (!policy) return; try { setPolicy(await riskApi.updatePolicy(policy)); setStatus("Risk policy saved to the running service."); setError(""); } catch (err) { setError(messageOf(err)); } };
  const numberField = (key: keyof RiskPolicy, label: string) => <label className="field"><span>{label}</span><input type="number" min="0" value={String(policy?.[key] ?? "")} onChange={(e) => setPolicy((current) => current && ({ ...current, [key]: Number(e.target.value) }))} /></label>;
  return <><PageIntro eyebrow="Runtime controls" title="Settings" copy="Inspect provider readiness and tune deterministic policy. Broker secrets are never returned to the browser." />
    <div className="workspace-grid settings-layout"><section className="panel runtime-panel"><SectionHeader eyebrow="Read-only" title="Runtime & providers" /><dl className="settings-facts"><div><dt>Application</dt><dd>{runtime.runtime} · v{runtime.version}</dd></div><div><dt>Market provider</dt><dd>{readiness?.market_data.provider || "Unknown"} · {readiness?.market_data.feed_label || "Unavailable"}</dd></div><div><dt>Market credentials</dt><dd>{readiness?.market_data.credentials_configured ? "Configured server-side" : "Missing"}</dd></div><div><dt>Execution</dt><dd>{mode.mode} · {mode.kill_switch_active ? "halted" : "accepting eligible intents"}</dd></div><div><dt>Live activation</dt><dd className="negative">Unavailable in this workspace</dd></div></dl><div className="credentials-note"><LockKeyhole size={17} /><span>Only configured/missing flags are exposed. API keys and secrets remain server-side.</span></div><button className={cx("kill-button", mode.kill_switch_active && "active")} onClick={onKill}><Power size={15} />{mode.kill_switch_active ? "Clear execution halt" : "Activate kill switch"}</button></section>
      <section className="panel form-panel"><SectionHeader eyebrow="Editable" title="Risk policy" />{!policy ? <StateMessage kind={error ? "error" : "loading"}>{error || "Loading policy…"}</StateMessage> : <>{error && <StateMessage kind="error">{error}</StateMessage>}<div className="form-grid">{numberField("max_order_notional", "Max order notional")}{numberField("max_position_percent", "Max position %")}{numberField("max_daily_loss", "Max daily loss")}{numberField("max_portfolio_drawdown_pct", "Max drawdown %")}{numberField("max_open_positions", "Max open positions")}{numberField("max_trades_per_day", "Max trades / day")}{numberField("stale_quote_threshold_seconds", "Quote stale seconds")}</div><div className="toggle-list"><label><input type="checkbox" checked={policy.allow_short_selling} onChange={(e) => setPolicy({ ...policy, allow_short_selling: e.target.checked })} />Allow short selling</label><label><input type="checkbox" checked={policy.allow_extended_hours} onChange={(e) => setPolicy({ ...policy, allow_extended_hours: e.target.checked })} />Allow extended hours</label><label><input type="checkbox" checked={policy.require_stop_loss} onChange={(e) => setPolicy({ ...policy, require_stop_loss: e.target.checked })} />Require stop loss</label></div>{status && <div className="mutation-result ok"><Check size={15} />{status}</div>}<button className="primary-button wide" onClick={() => void save()}>Save running policy</button></>}</section>
      <section className="panel update-panel"><SectionHeader eyebrow="Stable channel" title="Application updates" action={<span className="status-token">{checkingUpdate ? "checking" : update?.update_available ? "available" : update?.last_install_status === "failed" ? "attention" : update?.checked_at ? "current" : "desktop only"}</span>} /><div className="update-summary"><span><Download size={20} /></span><div><small>Installed version</small><strong>Financier v{runtime.version}</strong><p>{update?.update_available ? `Version ${update.latest_version} is ready to install.` : update?.error ? update.error : update?.last_install_message ? update.last_install_message : update?.checked_at ? "You are running the latest stable release." : runtime.runtime === "desktop" ? "Financier checks for a stable release automatically." : "Updates are installed from the Windows desktop app."}</p>{update?.last_install_status === "failed" && update.update_log_path && <p>Diagnostic log: {update.update_log_path}</p>}</div></div><div className="update-actions"><button className="secondary-button" disabled={checkingUpdate || runtime.runtime !== "desktop"} onClick={() => void onCheckUpdate()}>{checkingUpdate ? <RefreshCw size={15} className="spin" /> : <RefreshCw size={15} />}Check now</button>{update?.update_available && <button className="primary-button" disabled={!update.install_supported} onClick={onInstallUpdate}><Download size={15} />{update.install_supported ? `Install v${update.latest_version}` : "Open the installed app to update"}</button>}</div><div className="credentials-note"><ShieldCheck size={17} /><span>Downloads are restricted to this project&apos;s GitHub Releases and must match both the published checksum and GitHub asset digest. A separate supervisor verifies installation before relaunch.</span></div></section></div>
  </>;
}

export default function App() {
  const { account, positions, markets, mode, setMode, runtime, readiness, connection, loading, error, reload } = useDashboardData();
  const [mobileNav, setMobileNav] = useState(false);
  const [page, setPage] = useState(() => pageFromPath(window.location.pathname));
  const [tradeSymbol, setTradeSymbol] = useState(() => new URLSearchParams(window.location.search).get("symbol") || "AAPL");
  const [dialog, setDialog] = useState<"proposal" | "kill" | "update" | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [update, setUpdate] = useState<UpdateStatus | null>(null);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const totalPnL = useMemo(() => positions.reduce((sum, position) => sum + position.unrealized_pl, 0), [positions]);
  const provenance = resolveDataProvenance(readiness, runtime.demo_mode, connection);

  const checkForUpdate = async (refresh = true) => {
    if (runtime.runtime !== "desktop") return;
    setCheckingUpdate(true);
    try {
      setUpdate(await updateApi.status(refresh));
    } catch (err) {
      setToast(`Update check failed: ${messageOf(err)}`);
    } finally {
      setCheckingUpdate(false);
    }
  };

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 3400);
    return () => window.clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    const onPopState = () => { setPage(pageFromPath(window.location.pathname)); setTradeSymbol(new URLSearchParams(window.location.search).get("symbol") || "AAPL"); };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setToast("Command palette is ready for the next workspace milestone.");
      }
      if (event.key === "Escape") setDialog(null);
    };
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, []);

  useEffect(() => {
    if (runtime.runtime === "desktop") void checkForUpdate(false);
  }, [runtime.runtime]);

  const handleKill = async () => {
    const next = !mode.kill_switch_active;
    try {
      await setKillSwitch(next);
      setMode({ ...mode, kill_switch_active: next });
      setToast(next ? "Kill switch activated. New orders are blocked." : "Execution halt cleared. Policy gates remain active.");
    } catch (err) {
      setToast(`Kill switch unchanged: ${messageOf(err)}`);
    }
    setDialog(null);
  };

  const navigate = (name: string, symbol?: string) => {
    const base = pagePaths[name] || "/";
    const path = symbol ? `${base}?symbol=${encodeURIComponent(symbol)}` : base;
    window.history.pushState(null, "", path);
    setPage(name);
    if (symbol) setTradeSymbol(symbol);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  let content: ReactNode;
  if (page === "Markets") content = <MarketsPage onTrade={(symbol) => navigate("Trading", symbol)} />;
  else if (page === "Trading") content = <TradingPage mode={mode} readiness={readiness} apiDegraded={Boolean(error)} initialSymbol={tradeSymbol} onMutated={reload} />;
  else if (page === "Portfolio") content = <PortfolioPage account={account} positions={positions} loading={loading} blocked={Boolean(error) || mode.kill_switch_active || mode.mode !== "paper"} reload={reload} />;
  else if (page === "Strategies") content = <StrategiesPage onTrade={(symbol) => navigate("Trading", symbol)} />;
  else if (page === "Agent Lab") content = <AgentLabPage onTrade={(symbol) => navigate("Trading", symbol)} />;
  else if (page === "Alerts") content = <AlertsPage />;
  else if (page === "Audit") content = <AuditPage />;
  else if (page === "Settings") content = <SettingsPage mode={mode} runtime={runtime} readiness={readiness} update={update} checkingUpdate={checkingUpdate} onCheckUpdate={() => checkForUpdate(true)} onInstallUpdate={() => setDialog("update")} onKill={() => setDialog("kill")} />;
  else content = <>
    <ReadinessStrip readiness={readiness} />
    <div className="summary-line"><div><span>Portfolio status</span><strong className="positive"><Activity size={14} /> Healthy</strong></div><div><span>Unrealized P&amp;L</span><strong className={totalPnL >= 0 ? "positive" : "negative"}>{totalPnL >= 0 ? "+" : ""}{money(totalPnL)}</strong></div><div><span>Last sync</span><strong>Just now</strong></div></div>
    <div className="hero-row"><PortfolioHero equity={account.equity} marketValue={account.market_value} buyingPower={account.buying_power} loading={loading} /><AgentPanel onReview={() => navigate("Agent Lab")} /></div>
    <MarketPulse markets={markets} provenance={provenance} />
    <Positions positions={positions} equity={account.equity} loading={loading} />
    <div className="overview-actions"><button onClick={() => navigate("Portfolio")}>Review portfolio <ChevronRight size={15} /></button><button onClick={() => navigate("Trading")}>Open paper trading <ArrowUpRight size={15} /></button><button onClick={() => navigate("Audit")}>Inspect audit trail <History size={15} /></button></div>
    <div className="operations-grid"><Strategies notify={() => navigate("Strategies")} /><RiskPanel killActive={mode.kill_switch_active} onKill={() => setDialog("kill")} /></div>
    <ActivityTimeline />
  </>;

  return (
    <div className="app-shell">
      <Sidebar open={mobileNav} onClose={() => setMobileNav(false)} onNavigate={navigate} active={page} readiness={readiness} provenance={provenance} />
      <div className="workspace">
        <Topbar provenance={provenance} mode={mode.mode} title={page} onMenu={() => setMobileNav(true)} onNotice={() => navigate("Alerts")} />
        <main>
          {error && <div className="demo-banner" role="status"><Activity size={15} /><span>{error}</span><button onClick={() => void reload()}>Retry</button></div>}
          {update?.update_available && <div className="update-banner" role="status"><Download size={15} /><span>Financier v{update.latest_version} is available. The verified installer is ready.</span><button onClick={() => setDialog("update")}>Review update</button></div>}
          {content}
          <footer className="workspace-footer" aria-label="Application runtime status">
            <div className="runtime-cluster">
              <span className="runtime-item"><i className="runtime-dot" aria-hidden="true" />{runtime.runtime === "desktop" ? "Windows desktop" : "Web server"}</span>
              <span className={cx("runtime-item", error && "degraded")}><i className="runtime-dot" aria-hidden="true" />Local engine {error ? "degraded" : "ready"}</span>
              <span className="runtime-item">v{runtime.version}</span>
              <span className={cx("runtime-environment", mode.mode === "live" && "live")}>{provenance.simulated ? "Simulated market data" : mode.mode === "live" ? "Live execution" : `${mode.mode} environment`}</span>
            </div>
            <span>{`Deterministic risk checks · ${provenance.footerLabel}`}</span>
          </footer>
        </main>
      </div>
      {dialog === "proposal" && <ProposalDialog onClose={() => setDialog(null)} />}
      {dialog === "kill" && <KillDialog active={mode.kill_switch_active} onClose={() => setDialog(null)} onConfirm={handleKill} />}
      {dialog === "update" && update?.update_available && <UpdateDialog update={update} onClose={() => setDialog(null)} onConfirm={async () => { try { const result = await updateApi.install(); setToast(result.message); } catch (err) { setToast(`Update not installed: ${messageOf(err)}`); } setDialog(null); }} />}
      {toast && <div className="toast" role="status"><Check size={16} /><span>{toast}</span><button onClick={() => setToast(null)} aria-label="Dismiss"><X size={14} /></button></div>}
    </div>
  );
}
