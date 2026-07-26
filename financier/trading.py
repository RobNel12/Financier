"""Trading configuration and live-activation flow.

Paper and live environments are *completely* separated:
* Different API credentials (keys/secrets)
* Different API hosts (paper-api vs live api)
* Different environment variables
* Different audit channel (`environment` field on every event)
* Different confirmation flows
* Different risk policy instances

Live trading is disabled by default and can only be activated when ALL of:
1. `ENABLE_LIVE_TRADING=true`
2. Live credentials are configured
3. User completes explicit activation flow with confirmation phrase
4. At least one successful paper-trading test completed
5. Risk limits are configured
6. Interface displays persistent live-mode warning

There is NO automatic transition from paper -> live.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
from uuid import uuid4
from zoneinfo import ZoneInfo

from .audit import (
    AuditStore,
    emit,
    emit_kill_switch,
    emit_order_submitted,
    emit_risk_decision,
    emit_trade_proposal,
    emit_trading_mode_change,
    emit_user_approval,
    get_audit_store,
)
from .config import get_settings
from .market import (
    MarketDataProvider,
    TradingProvider,
    get_demo_market_provider,
    get_demo_trading_provider,
)
from .models import (
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    ProposalStatus,
    RiskDecision,
    TimeInForce,
    TradeProposal,
    TradingAccount,
    ValidatedOrder,
)
from .persistence import (
    NullTradingStateRepository,
    TradingStateRepository,
    TradingStateSnapshot,
)
from .risk import RiskPolicy, default_risk_policy, evaluate_order
from .trade_updates import BrokerReconciliationService


def _market_session(symbol: str, now: datetime | None = None) -> str:
    """Return the policy session for US equities; supported crypto is always open."""
    normalized = symbol.upper().replace("-", "/")
    if "/" in normalized or normalized in {"BTC", "ETH", "SOL", "DOGE"}:
        return "regular"
    eastern = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))
    if eastern.weekday() >= 5:
        return "closed"
    minutes = eastern.hour * 60 + eastern.minute
    if 4 * 60 <= minutes < 9 * 60 + 30:
        return "pre"
    if 9 * 60 + 30 <= minutes < 16 * 60:
        return "regular"
    if 16 * 60 <= minutes < 20 * 60:
        return "post"
    return "closed"


@dataclass
class TradingConfig:
    """Runtime trading state — persists the activation gate."""
    mode: str = "paper"                 # analysis | paper | live
    live_authorized: bool = False       # set true only after full activation
    live_activation_ts: Optional[datetime] = None
    paper_test_passed: bool = False     # at least one paper order filled
    risk_policy: RiskPolicy = field(default_factory=default_risk_policy)
    kill_switch_active: bool = False

    def can_activate_live(self) -> tuple[bool, str]:
        """Check all live-activation preconditions."""
        s = get_settings()
        if s.demo_mode:
            return False, "Live trading is unavailable while DEMO_MODE is true"
        if not s.enable_live_trading:
            return False, "ENABLE_LIVE_TRADING is false"
        if not s.live_host_configured:
            return False, "Live API credentials not configured"
        if not self.paper_test_passed:
            return False, "No successful paper-trading test recorded"
        if self.mode != "paper":
            return False, f"Must be in paper mode first (currently {self.mode})"
        # Additional check: risk policy has sane limits
        if self.risk_policy.max_order_notional <= 0:
            return False, "Risk policy not configured"
        return True, ""


class TradingEngine:
    """Coordinates market data, trading provider, risk engine, and audit."""

    def __init__(
        self,
        market_provider: Optional[MarketDataProvider] = None,
        trading_provider: Optional[TradingProvider] = None,
        config: Optional[TradingConfig] = None,
        audit_store: Optional[AuditStore] = None,
        reconciliation: Optional[BrokerReconciliationService] = None,
        state_repository: TradingStateRepository | None = None,
    ):
        self.market = market_provider or get_demo_market_provider()
        self.trading = trading_provider or get_demo_trading_provider()
        self.config = config or TradingConfig()
        self.audit = audit_store or get_audit_store()
        self.reconciliation = reconciliation
        self.state_repository = state_repository or NullTradingStateRepository()
        self._risk_policy = self.config.risk_policy
        self._proposals: dict[str, TradeProposal] = {}
        self._portfolio_peak: Decimal | None = None
        restored = self.state_repository.load()
        if restored is not None:
            self.config.mode = restored.mode
            self.config.paper_test_passed = restored.paper_test_passed
            self.config.kill_switch_active = restored.kill_switch_active
            self.config.live_authorized = False
            self.config.live_activation_ts = None
            self._risk_policy = restored.risk_policy
            self.config.risk_policy = restored.risk_policy
            self._proposals = {
                proposal.id: proposal.model_copy(deep=True)
                for proposal in restored.proposals
            }
            self._portfolio_peak = restored.portfolio_peak

    @property
    def risk_policy(self) -> RiskPolicy:
        return self._risk_policy

    @risk_policy.setter
    def risk_policy(self, policy: RiskPolicy) -> None:
        self._risk_policy = policy
        self.config.risk_policy = policy
        self._persist_state()

    def persist_state(self) -> None:
        """Persist in-place policy changes made through the API."""
        self._persist_state()

    def _persist_state(self) -> None:
        self.state_repository.save(
            TradingStateSnapshot(
                mode=self.config.mode,
                paper_test_passed=self.config.paper_test_passed,
                kill_switch_active=self.config.kill_switch_active,
                risk_policy=self._risk_policy,
                proposals=tuple(
                    proposal.model_copy(deep=True)
                    for proposal in self._proposals.values()
                ),
                portfolio_peak=self._portfolio_peak,
            )
        )

    async def get_account(self) -> TradingAccount:
        if self.reconciliation is not None:
            return await self.reconciliation.get_account()
        return await self.trading.get_account()

    async def get_positions(self) -> list[Position]:
        if self.reconciliation is not None:
            return await self.reconciliation.get_positions()
        return await self.trading.get_positions()

    async def get_orders(self) -> list[Order]:
        if self.reconciliation is not None:
            return await self.reconciliation.get_orders()
        return await self.trading.get_orders()

    async def get_snapshot(self, symbol: str):
        return await self.market.get_snapshot(symbol)

    async def preview_order(self, order: ValidatedOrder) -> RiskDecision:
        """Evaluate current paper risk inputs without submitting an order."""
        account = await self.get_account()
        positions = await self.get_positions()
        quote = await self.market.get_quote(order.symbol)
        orders = await self.get_orders()
        now = datetime.now(timezone.utc)
        today_trades = sum(
            1
            for existing in orders
            if existing.created_at.astimezone(timezone.utc).date() == now.date()
        )
        if self._portfolio_peak is None or account.equity > self._portfolio_peak:
            self._portfolio_peak = account.equity
            self._persist_state()
        peak = self._portfolio_peak or account.equity
        drawdown_pct = (
            float((peak - account.equity) / peak * Decimal("100")) if peak > 0 else 0.0
        )
        daily_loss = Decimal("0")
        if account.last_equity is not None:
            daily_loss = min(account.equity - account.last_equity, Decimal("0"))

        return evaluate_order(
            order,
            account=account,
            positions=positions,
            quote=quote,
            policy=self.risk_policy,
            daily_loss=daily_loss,
            today_trades=today_trades,
            portfolio_peak_to_trough_pct=drawdown_pct,
            session="regular" if get_settings().demo_mode else _market_session(order.symbol, now),
        )

    async def create_proposal(
        self,
        order: ValidatedOrder,
        actor: str = "api_user",
    ) -> TradeProposal:
        """Persist and audit a paper order intent before any broker submission."""
        if self.config.mode != "paper" or order.environment != "paper":
            raise PermissionError("Trade proposals are restricted to paper mode")
        proposal_id = order.proposal_id or f"prp_{uuid4().hex[:12]}"
        order.proposal_id = proposal_id
        decision = await self.preview_order(order)
        proposal = TradeProposal(
            id=proposal_id,
            correlation_id=proposal_id,
            order=order,
            status=ProposalStatus.ready if decision.allowed else ProposalStatus.blocked,
            risk_allowed=decision.allowed,
            risk_reasons=decision.reasons,
            created_by=actor,
        )
        self._proposals[proposal.id] = proposal
        emit_trade_proposal(
            self.audit,
            proposal.model_dump(mode="json"),
            environment="paper",
            correlation_id=proposal.correlation_id,
        )
        emit_risk_decision(
            self.audit,
            order_id=order.client_order_id,
            decision={"allowed": decision.allowed, "reasons": decision.reasons, "phase": "preview"},
            environment="paper",
            correlation_id=proposal.correlation_id,
        )
        self._persist_state()
        return proposal.model_copy(deep=True)

    def get_proposal(self, proposal_id: str) -> TradeProposal | None:
        proposal = self._proposals.get(proposal_id)
        return proposal.model_copy(deep=True) if proposal else None

    def get_proposals(self) -> list[TradeProposal]:
        return [
            proposal.model_copy(deep=True)
            for proposal in sorted(
                self._proposals.values(), key=lambda item: item.updated_at, reverse=True
            )
        ]

    async def approve_proposal(
        self,
        proposal_id: str,
        actor: str = "api_user",
    ) -> tuple[TradeProposal, Optional[Order]]:
        proposal = self._proposals.get(proposal_id)
        if proposal is None:
            raise KeyError("Trade proposal not found")
        if proposal.status in {ProposalStatus.rejected, ProposalStatus.submitted}:
            raise ValueError(f"Proposal is already {proposal.status.value}")
        proposal.status = ProposalStatus.approved
        proposal.approved_by = actor
        proposal.updated_at = datetime.now(timezone.utc)
        emit_user_approval(self.audit, proposal.id, True, actor, "paper")
        self._persist_state()

        try:
            allowed, reasons, submitted = await self.validate_and_submit(
                proposal.order, actor=actor
            )
        except Exception:
            proposal.status = ProposalStatus.blocked
            proposal.updated_at = datetime.now(timezone.utc)
            emit(
                self.audit,
                category="order",
                action="submission_failed",
                payload={"proposal_id": proposal.id},
                actor="system",
                environment="paper",
                correlation_id=proposal.correlation_id,
            )
            self._persist_state()
            raise
        proposal.risk_allowed = allowed
        proposal.risk_reasons = reasons
        proposal.updated_at = datetime.now(timezone.utc)
        if not allowed or submitted is None:
            proposal.status = ProposalStatus.blocked
            self._persist_state()
            return proposal.model_copy(deep=True), None
        proposal.status = ProposalStatus.submitted
        proposal.order_id = submitted.id
        self._persist_state()
        return proposal.model_copy(deep=True), submitted

    def reject_proposal(self, proposal_id: str, actor: str = "api_user") -> TradeProposal:
        proposal = self._proposals.get(proposal_id)
        if proposal is None:
            raise KeyError("Trade proposal not found")
        if proposal.status == ProposalStatus.submitted:
            raise ValueError("Submitted proposals cannot be rejected")
        proposal.status = ProposalStatus.rejected
        proposal.updated_at = datetime.now(timezone.utc)
        emit_user_approval(self.audit, proposal.id, False, actor, "paper")
        self._persist_state()
        return proposal.model_copy(deep=True)

    async def validate_and_submit(
        self,
        order: ValidatedOrder,
        actor: str = "system",
    ) -> tuple[bool, list[str], Optional[Order]]:
        """Run risk evaluation, then submit if allowed. Returns (allowed, reasons, order)."""
        if self.config.kill_switch_active:
            return False, ["Kill switch active"], None

        if order.environment != "paper" or self.config.mode != "paper":
            return False, ["Paper execution requires paper mode"], None

        decision = await self.preview_order(order)

        # Audit the risk decision
        emit_risk_decision(
            self.audit,
            order_id=order.client_order_id,
            decision={
                "allowed": decision.allowed,
                "reasons": decision.reasons,
                "phase": "submission",
            },
            environment=order.environment,
            correlation_id=order.proposal_id or order.client_order_id,
        )

        if not decision.allowed:
            return False, decision.reasons, None

        # Submit
        submitted = await self.trading.submit_order(order)
        submitted.strategy_id = order.strategy_id
        submitted.proposal_id = order.proposal_id
        if self.reconciliation is not None:
            await self.reconciliation.record_submitted(submitted)
        emit_order_submitted(
            self.audit,
            order=submitted.model_dump(mode="json"),
            environment=submitted.environment,
            correlation_id=order.proposal_id or order.client_order_id,
        )
        return True, [], submitted

    async def cancel_order(self, order_id: str) -> None:
        order = next((item for item in await self.get_orders() if item.id == order_id), None)
        if order is None:
            raise KeyError("Order not found")
        if order.status not in {
            OrderStatus.new,
            OrderStatus.pending,
            OrderStatus.partially_filled,
        }:
            raise ValueError(f"Order is already {order.status.value}")
        await self.trading.cancel_order(order_id)
        emit(
            self.audit,
            category="order",
            action="cancel_requested",
            payload={"order_id": order_id},
            actor="api_user",
            environment="paper",
            correlation_id=(order.proposal_id or order.client_order_id) if order else order_id,
        )
        if self.reconciliation is not None:
            await self.reconciliation.reconcile(reason="cancel_requested")

    async def close_position(self, symbol: str) -> Order:
        position = next(
            (item for item in await self.get_positions() if item.symbol == symbol), None
        )
        if position is None:
            raise ValueError(f"No open position for {symbol}")
        intent = ValidatedOrder(
            client_order_id=str(uuid4()),
            symbol=symbol,
            side=OrderSide.sell,
            order_type=OrderType.market,
            qty=position.qty,
            time_in_force=TimeInForce.day,
            environment="paper",
        )
        proposal = await self.create_proposal(intent, actor="api_user")
        proposal, submitted = await self.approve_proposal(proposal.id, actor="api_user")
        if submitted is None:
            raise PermissionError("; ".join(proposal.risk_reasons) or "Risk check failed")
        return submitted

    async def activate_kill_switch(self, actor: str, reason: str) -> int:
        self.config.kill_switch_active = True
        self._persist_state()
        env = "live" if self.config.mode == "live" else "paper"
        emit_kill_switch(self.audit, actor, reason, env)
        canceled = 0
        for order in await self.get_orders():
            if order.status not in {
                OrderStatus.new,
                OrderStatus.pending,
                OrderStatus.partially_filled,
            }:
                continue
            await self.cancel_order(order.id)
            canceled += 1
        return canceled

    def deactivate_kill_switch(self) -> None:
        self.config.kill_switch_active = False
        self._persist_state()

    def set_mode(self, new_mode: str, actor: str = "system") -> bool:
        """Change trading mode. Live transition requires full activation flow."""
        s = get_settings()
        if new_mode == "live":
            ok, why = self.config.can_activate_live()
            if not ok:
                return False
            # Additional safety: demand the live flag is set in config
            if not s.enable_live_trading:
                return False
            self.config.mode = "live"
            self.config.live_authorized = True
            self.config.live_activation_ts = datetime.now()
        else:
            # Demotion always allowed
            old = self.config.mode
            self.config.mode = new_mode
            if new_mode != "live":
                self.config.live_authorized = False
            emit_trading_mode_change(self.audit, old, new_mode, actor)
            self._persist_state()
        return True

    def record_paper_test_passed(self) -> None:
        self.config.paper_test_passed = True
        self._persist_state()


# Singleton for the API layer
_engine: Optional[TradingEngine] = None


def get_engine() -> TradingEngine:
    global _engine
    if _engine is None:
        _engine = TradingEngine()
    return _engine


def set_engine(engine: TradingEngine) -> None:
    """Install the application-scoped engine used by API dependencies."""
    global _engine
    _engine = engine


def reset_engine() -> None:
    global _engine
    _engine = None
