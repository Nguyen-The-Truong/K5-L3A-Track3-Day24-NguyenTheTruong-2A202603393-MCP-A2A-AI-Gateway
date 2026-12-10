"""L3A multi-agent workflow: coordinator + specialist agents + verifier.

Every agent talks to the MCP Evidence Gateway only through a ``ScopedGateway`` that

* enforces which tools the agent may call (least privilege),
* records every ``evidence_ref`` in the case ledger, and
* emits ``tool_result_consumed`` in the trace.

The coordinator reads the complaint (a hint only: the customer's words are testimony, not
fact), hands work to specialists, gets a ``Finding`` back from each, applies the business rules
from ``get_policy`` and builds the output. The verifier checks the draft and downgrades it
instead of "fixing" it when an invariant fails.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import GatewayError, ResilientGateway
from .trace import TraceWriter

# --------------------------------------------------------------------------- constants

LOW_CONFIDENCE = 0.25
DOWNGRADE_CONFIDENCE = 0.3
MAX_CITED_REFS = 20  # trace events allow 20 refs; keep outputs inside that too

# Tool permissions per actor. Only the actor named here may call the tool.
PERMISSIONS: dict[str, frozenset[str]] = {
    "order-agent": frozenset({"get_order", "get_order_items"}),
    "payment-agent": frozenset({"get_payments"}),
    "shipment-agent": frozenset({"get_shipment"}),
    "refund-agent": frozenset({"get_refunds"}),
    "policy-agent": frozenset({"get_policy"}),
    "verifier": frozenset(),  # never calls tools
}

CLAIM_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("duplicate", re.compile(
        r"twice|double charge|same charge|more than one charge|several", re.I)),
    ("overcharge", re.compile(r"more than the price|does not match|amount taken", re.I)),
    ("late", re.compile(r"late|after the promised|never received|shipping", re.I)),
    ("unavailable", re.compile(r"out of stock|unavailable", re.I)),
    ("refund_status", re.compile(r"haven't received my refund|where is the refund", re.I)),
    ("canceled", re.compile(r"cancel", re.I)),
]


# --------------------------------------------------------------------------- helpers


def money(value: float) -> float:
    return round(value + 1e-9, 2)


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("T", " ").removesuffix("Z"))


def claim_hint(message: str) -> str:
    """Rule-based reading of the complaint. A hint for planning only, never evidence."""
    for name, pattern in CLAIM_PATTERNS:
        if pattern.search(message):
            return name
    return "unclear"


@dataclass
class CaseState:
    """Per-case ledger: which evidence the agents received and which the trace announced."""

    case_id: str
    refs: dict[str, str] = field(default_factory=dict)  # tool key -> evidence_ref
    received: set[str] = field(default_factory=set)
    degraded: list[str] = field(default_factory=list)


class ScopedGateway:
    """Gateway view for one actor: permission check, ledger, trace."""

    def __init__(
        self, actor: str, gateway: ResilientGateway, trace: TraceWriter, state: CaseState
    ) -> None:
        self.actor, self._gw, self._trace, self._state = actor, gateway, trace, state

    def _guard(self, tool: str) -> None:
        if tool not in PERMISSIONS.get(self.actor, frozenset()):
            raise PermissionError(f"{self.actor} is not allowed to call {tool}")

    def _consume(self, tool: str, key: str, evidence: dict[str, Any]) -> dict[str, Any]:
        ref = evidence["evidence_ref"]
        self._state.refs[key] = ref
        self._state.received.add(ref)
        self._trace.emit(
            case_id=self._state.case_id, event_type="tool_result_consumed", actor=self.actor,
            tool_name=tool, evidence_refs=[ref],
            attributes={"found": bool(evidence["data"].get("found", True))},
        )
        return evidence

    async def call(self, tool: str, key: str | None = None, **args: str) -> dict[str, Any]:
        """Required evidence: raises GatewayError, the CLI then writes the safe fallback."""
        self._guard(tool)
        evidence = await self._gw.call(tool, case_id=self._state.case_id, **args)
        return self._consume(tool, key or tool, evidence)

    async def try_call(
        self, tool: str, key: str | None = None, **args: str
    ) -> dict[str, Any] | None:
        """Optional evidence: None when the source stays unreachable (agent degrades)."""
        self._guard(tool)
        outcome = await self._gw.try_call(tool, case_id=self._state.case_id, **args)
        if not outcome.ok:
            self._state.degraded.append(f"{tool}:{outcome.error_kind}")
            return None
        assert outcome.evidence is not None
        return self._consume(tool, key or tool, outcome.evidence)


# --------------------------------------------------------------------------- messaging


def _assign(trace: TraceWriter, case_id: str, agent: str, code: str) -> None:
    trace.emit(case_id=case_id, event_type="task_assigned", actor="coordinator",
               target=agent, decision_code=code)


def _handoff(trace: TraceWriter, case_id: str, agent: str, code: str,
             refs: list[str] | None = None) -> None:
    trace.emit(case_id=case_id, event_type="handoff", actor=agent, target="coordinator",
               decision_code=code, evidence_refs=refs or None)


# --------------------------------------------------------------------------- specialists


async def order_agent(
    gw: ScopedGateway, trace: TraceWriter, case_id: str, order_id: str
) -> dict[str, Any]:
    _assign(trace, case_id, "order-agent", "LOOKUP_ORDER")
    order = (await gw.call("get_order", order_id=order_id))["data"]
    if not order.get("found", True):
        _handoff(trace, case_id, "order-agent", "ORDER_NOT_FOUND")
        return {"found": False, "order": order, "items": []}
    items = (await gw.call("get_order_items", order_id=order_id))["data"].get("items", [])
    _handoff(trace, case_id, "order-agent", "ORDER_FOUND")
    return {"found": True, "order": order, "items": items}


async def payment_agent(
    gw: ScopedGateway, trace: TraceWriter, case_id: str, order_id: str, items: list[dict[str, Any]]
) -> dict[str, Any]:
    """Classify the charges: duplicate capture, overcharge, valid split, or clean."""
    _assign(trace, case_id, "payment-agent", "CHECK_PAYMENTS")
    data = (await gw.call("get_payments", order_id=order_id))["data"]
    payments = [p for p in data.get("payments", []) if p.get("status") == "captured"]
    paid = money(sum(p["payment_value"] for p in payments))
    expected = money(sum(i["price"] + i["freight_value"] for i in items))
    finding: dict[str, Any] = {
        "payments": payments, "paid": paid, "expected": expected, "verdict": "clean",
        "refund_lines": [],
    }
    if payments and items and paid > expected:
        seen: dict[tuple[str, float], dict[str, Any]] = {}
        duplicates = []
        for p in sorted(payments, key=lambda x: x.get("payment_sequential", 0)):
            key = (p["authorization_id"], p["payment_value"])
            if key in seen:
                duplicates.append(p)
            else:
                seen[key] = p
        excess = money(paid - expected)
        dup_total = money(sum(p["payment_value"] for p in duplicates))
        if duplicates and dup_total == excess:
            finding["verdict"] = "duplicate_charge"
            finding["refund_lines"] = [
                {"reason_code": "DUPLICATE_CAPTURE_REFUND", "amount_brl": p["payment_value"],
                 "entity_id": p["payment_reference"]} for p in duplicates
            ]
        else:
            finding["verdict"] = "payment_mismatch"
            target = max(payments, key=lambda x: x.get("payment_sequential", 0))
            finding["refund_lines"] = [
                {"reason_code": "OVERCHARGE_REFUND", "amount_brl": excess,
                 "entity_id": target["payment_reference"]}
            ]
    elif len(payments) > 1 and items and paid == expected:
        finding["verdict"] = "valid_split_payment"
    elif payments and items and paid < expected:
        finding["verdict"] = "underpaid"
    _handoff(trace, case_id, "payment-agent", f"PAYMENT_{finding['verdict'].upper()}")
    return finding


async def shipment_agent(
    gw: ScopedGateway, trace: TraceWriter, case_id: str, order_id: str,
    order: dict[str, Any], items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Delivery vs promise, and who is to blame for lateness (calendar days, carrier tracking)."""
    _assign(trace, case_id, "shipment-agent", "CHECK_SHIPMENT")
    shipment = (await gw.call("get_shipment", order_id=order_id))["data"]
    finding: dict[str, Any] = {
        "shipment": shipment, "found": shipment.get("shipment_id") is not None,
        "late_days": None, "party": None, "conflicts": [],
    }
    if finding["found"]:
        delivered = parse_ts(shipment.get("delivered_at"))
        promised = parse_ts(shipment.get("estimated_delivery_date"))
        if delivered and promised:
            finding["late_days"] = (delivered.date() - promised.date()).days
        handed = parse_ts(shipment.get("handed_to_carrier_at"))
        limits = [parse_ts(i.get("shipping_limit_date")) for i in items]
        limits = [x for x in limits if x]
        if handed and limits:
            finding["party"] = "seller" if handed > max(limits) else "logistics_provider"
        for field_name, order_key, ship_key in (
            ("delivered_at", "order_delivered_customer_date", "delivered_at"),
            ("estimated_delivery_date", "order_estimated_delivery_date", "estimated_delivery_date"),
            ("handed_to_carrier_at", "order_delivered_carrier_date", "handed_to_carrier_at"),
        ):
            left, right = order.get(order_key), shipment.get(ship_key)
            if left and right and left != right:
                finding["conflicts"].append(field_name)
    _handoff(trace, case_id, "shipment-agent",
             "LATE" if (finding["late_days"] or 0) > 0 else
             ("ON_TIME" if finding["found"] else "SHIPMENT_NOT_FOUND"))
    return finding


async def refund_agent(
    gw: ScopedGateway, trace: TraceWriter, case_id: str, order_id: str, received_at: str
) -> dict[str, Any]:
    _assign(trace, case_id, "refund-agent", "CHECK_REFUNDS")
    data = (await gw.call("get_refunds", order_id=order_id))["data"]
    refunds = data.get("refunds", [])
    finding: dict[str, Any] = {"refunds": refunds, "verdict": "none", "overdue": False}
    failed = [r for r in refunds if r.get("status") == "failed"]
    pending = [r for r in refunds if r.get("status") == "pending"]
    if failed:
        finding["verdict"] = "failed"
    elif pending:
        finding["verdict"] = "pending"
        due = parse_ts(pending[0].get("expected_by"))
        now = parse_ts(received_at)
        finding["overdue"] = bool(due and now and now > due)
    _handoff(trace, case_id, "refund-agent", f"REFUND_{finding['verdict'].upper()}")
    return finding


async def policy_agent(
    gw: ScopedGateway, trace: TraceWriter, case_id: str, topic: str
) -> dict[str, Any] | None:
    _assign(trace, case_id, "policy-agent", f"LOOKUP_POLICY_{topic.upper()}")
    evidence = await gw.try_call("get_policy", key=f"policy:{topic}", topic=topic)
    if evidence is None:
        _handoff(trace, case_id, "policy-agent", "POLICY_UNAVAILABLE")
        return None
    ref = evidence["evidence_ref"]
    trace.emit(case_id=case_id, event_type="policy_decided", actor="policy-agent",
               decision_code=f"POLICY_{topic.upper()}_APPLIED", evidence_refs=[ref])
    _handoff(trace, case_id, "policy-agent", f"POLICY_{topic.upper()}_FOUND", [ref])
    return evidence["data"]


# --------------------------------------------------------------------------- output


def _output(
    case_id: str, *, issue: str, status: str, confidence: float, order_ids: list[str],
    items: list[dict[str, Any]], payment_refs: list[str], shipment_ids: list[str],
    causes: list[str], parties: list[tuple[str, str | None]], refs: list[str],
    conflicts: list[dict[str, Any]], lines: list[dict[str, Any]], actions: list[str],
) -> dict[str, Any]:
    sellers = list(dict.fromkeys(i["seller_id"] for i in items if i.get("seller_id")))
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {"primary_issue": issue, "case_status": status,
                       "confidence": round(confidence, 2)},
        "affected_entities": {
            "order_ids": order_ids,
            "item_ids": [i["item_id"] for i in items][:20],
            "seller_ids": sellers[:20],
            "payment_references": payment_refs[:20],
            "shipment_ids": shipment_ids,
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": c, "rank": n} for n, c in enumerate(causes, 1)],
            "responsible_parties": [{"party_type": t, "party_id": i} for t, i in parties],
        },
        "evidence_refs": list(dict.fromkeys(refs))[:MAX_CITED_REFS],
        "data_conflicts": conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": money(sum(line["amount_brl"] for line in lines)),
            "refund_lines": lines,
        },
        "resolution_actions": actions,
    }


# --------------------------------------------------------------------------- verifier


def verify_output(
    output: dict[str, Any], state: CaseState, referenced_orders: list[str],
    captured_total: float | None,
) -> list[str]:
    """Return violated invariants (empty = PASS). Pure function: no tools, no guessing."""
    problems: list[str] = []
    a, fin = output["assessment"], output["financial_resolution"]
    lines_total = money(sum(line["amount_brl"] for line in fin["refund_lines"]))
    if abs(lines_total - fin["recommended_refund_brl"]) > 0.005:
        problems.append("REFUND_TOTAL_MISMATCH")
    if a["case_status"] == "no_action" and fin["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if a["case_status"] == "action_required" and not output["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if any(ref not in state.received for ref in output["evidence_refs"]):
        problems.append("FOREIGN_EVIDENCE_REF")
    if not 0 <= a["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    if a["primary_issue"] == "insufficient_evidence" and (
        a["confidence"] > DOWNGRADE_CONFIDENCE or fin["recommended_refund_brl"] > 0
    ):
        problems.append("INSUFFICIENT_EVIDENCE_OVERCONFIDENT")
    if not set(output["affected_entities"]["order_ids"]) <= set(referenced_orders):
        problems.append("ENTITY_OUT_OF_SCOPE")
    if captured_total is not None and fin["recommended_refund_brl"] > captured_total + 0.005:
        problems.append("REFUND_EXCEEDS_CAPTURED")
    return problems


def downgrade(output: dict[str, Any], state: CaseState, reason: str) -> dict[str, Any]:
    """Safe answer when an invariant fails: no money moves, a human looks at it."""
    refs = [r for r in output["evidence_refs"] if r in state.received]
    output["assessment"] = {
        "primary_issue": "insufficient_evidence", "case_status": "needs_investigation",
        "confidence": DOWNGRADE_CONFIDENCE,
    }
    output["evidence_refs"] = refs
    output["financial_resolution"] = {
        "currency": "BRL", "recommended_refund_brl": 0, "refund_lines": [],
    }
    output["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]
    output["root_cause_analysis"] = {
        "ranked_causes": [{"cause_code": reason[:80], "rank": 1}],
        "responsible_parties": [{"party_type": "unknown", "party_id": None}],
    }
    return output


# --------------------------------------------------------------------------- coordinator


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    cid = case["case_id"]
    state = CaseState(cid)
    orders = case.get("referenced_order_ids") or []
    hint = claim_hint(case["customer_message"])
    scoped = {actor: ScopedGateway(actor, gateway, trace, state) for actor in PERMISSIONS}

    def cite(*keys: str) -> list[str]:
        return [state.refs[k] for k in keys if k in state.refs]

    def finish(output: dict[str, Any], captured_total: float | None) -> dict[str, Any]:
        _assign(trace, cid, "verifier", "VERIFY_DRAFT")
        problems = verify_output(output, state, orders, captured_total)
        if problems:
            output = downgrade(output, state, problems[0])
        trace.emit(case_id=cid, event_type="verification_completed", actor="verifier",
                   decision_code="PASS" if not problems else f"DOWNGRADED_{problems[0]}"[:80],
                   evidence_refs=output["evidence_refs"] or None,
                   attributes={"violations": len(problems), "claim_hint": hint})
        return output

    if not orders:
        output = _output(
            cid, issue="insufficient_evidence", status="needs_investigation",
            confidence=LOW_CONFIDENCE, order_ids=[], items=[], payment_refs=[], shipment_ids=[],
            causes=["NO_ORDER_REFERENCED"], parties=[("unknown", None)], refs=[],
            conflicts=[], lines=[], actions=["REQUEST_ORDER_ID_FROM_CUSTOMER"],
        )
        return finish(output, None)
    order_id = orders[0]

    # 1. order agent
    got = await order_agent(scoped["order-agent"], trace, cid, order_id)
    order, items = got["order"], got["items"]
    if not got["found"]:
        # The absence is itself evidence: cite it, do not guess what the order contained.
        output = _output(
            cid, issue="insufficient_evidence", status="needs_investigation",
            confidence=LOW_CONFIDENCE, order_ids=[order_id], items=[], payment_refs=[],
            shipment_ids=[], causes=["ORDER_NOT_FOUND"], parties=[("unknown", None)],
            refs=cite("get_order"), conflicts=[], lines=[],
            actions=["ESCALATE_TO_MANUAL_REVIEW", "VERIFY_ORDER_ID_WITH_CUSTOMER"],
        )
        return finish(output, None)

    status = order.get("order_status")
    common = dict(case_id=cid, order_ids=[order_id], items=items)
    sellers = list(dict.fromkeys(i["seller_id"] for i in items if i.get("seller_id")))

    # 2a. canceled / unavailable orders: money back, refund pipeline decides what is owed
    if status in ("canceled", "unavailable"):
        refund = await refund_agent(scoped["refund-agent"], trace, cid, order_id,
                                    case["received_at"])
        if refund["verdict"] in ("failed", "pending"):
            record = (
                [r for r in refund["refunds"] if r["status"] == "failed"] or refund["refunds"]
            )[0]
            policy = await policy_agent(scoped["policy-agent"], trace, cid, "refund_sla")
            if refund["verdict"] == "failed":
                issue, status_out = "refund_failed", "action_required"
                amount = money(record["amount"])
                lines = [{"reason_code": "REFUND_REISSUE", "amount_brl": amount,
                          "entity_id": record["refund_id"]}]
                causes = ["REFUND_FAILED_" + str(record.get("failure_reason", "UNKNOWN")).upper()]
                parties = [("payment_provider", None)]
                actions = ["REISSUE_FULL_REFUND"]
                conf = 0.93
            else:
                issue, status_out = "refund_pending", "no_action"
                lines, causes = [], ["REFUND_PROCESSING_WITHIN_SLA"]
                parties = [("platform", None)]
                actions = ["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"]
                conf = 0.92
                if refund["overdue"]:  # SLA already passed: do not promise, escalate
                    status_out, causes = "needs_investigation", ["REFUND_PAST_SLA"]
                    actions, conf = ["ESCALATE_TO_MANUAL_REVIEW"], 0.6
            if policy is None:
                conf = min(conf, 0.6)
            output = _output(
                **common, issue=issue, status=status_out, confidence=conf,
                payment_refs=[record["payment_reference"]], shipment_ids=[], causes=causes,
                parties=parties, refs=cite("get_order", "get_refunds", "policy:refund_sla"),
                conflicts=[], lines=lines, actions=actions,
            )
            cap = money(record["amount"]) if refund["verdict"] == "failed" else None
            return finish(output, cap)

        pay = await payment_agent(scoped["payment-agent"], trace, cid, order_id, items)
        payments, paid = pay["payments"], pay["paid"]
        pay_refs = [p["payment_reference"] for p in payments]
        policy = await policy_agent(scoped["policy-agent"], trace, cid, "refund")
        if not payments:
            output = _output(
                **common, issue="insufficient_evidence", status="needs_investigation",
                confidence=LOW_CONFIDENCE, payment_refs=[], shipment_ids=[],
                causes=["NO_CAPTURED_PAYMENT"], parties=[("unknown", None)],
                refs=cite("get_order", "get_payments"), conflicts=[], lines=[],
                actions=["ESCALATE_TO_MANUAL_REVIEW"],
            )
            return finish(output, 0.0)
        issue = "canceled_order_paid" if status == "canceled" else "unavailable_order_paid"
        parties = [("seller", sellers[0] if len(sellers) == 1 else None)] \
            if status == "unavailable" else [("platform", None)]
        output = _output(
            **common, issue=issue, status="action_required",
            confidence=0.93 if policy else 0.6, payment_refs=pay_refs, shipment_ids=[],
            causes=["ORDER_CANCELED_AFTER_CAPTURE" if status == "canceled"
                    else "ORDER_UNAVAILABLE_AFTER_CAPTURE"],
            parties=parties,
            refs=cite("get_order", *(["get_order_items"] if status == "unavailable" else []),
                      "get_payments", "policy:refund"),
            conflicts=[],
            lines=[{"reason_code": "REFUND_FULL_CAPTURED_AMOUNT", "amount_brl": paid,
                    "entity_id": order_id}],
            actions=["REFUND_FULL_CAPTURED_AMOUNT"],
        )
        return finish(output, paid)

    # 2b. fulfilled orders: payments first (money), then delivery
    pay = await payment_agent(scoped["payment-agent"], trace, cid, order_id, items)
    payments, paid = pay["payments"], pay["paid"]
    pay_refs = [p["payment_reference"] for p in payments]
    if pay["verdict"] in ("duplicate_charge", "payment_mismatch", "valid_split_payment"):
        policy = await policy_agent(scoped["policy-agent"], trace, cid, "payments")
        conf_bonus = 0.0 if policy else -0.3
        refs = cite("get_order", "get_order_items", "get_payments", "policy:payments")
        if pay["verdict"] == "valid_split_payment":
            output = _output(
                **common, issue="valid_split_payment", status="no_action",
                confidence=0.9 + conf_bonus, payment_refs=pay_refs, shipment_ids=[],
                causes=["SPLIT_PAYMENT_SUM_MATCHES_ORDER_TOTAL"],
                parties=[("customer", None)], refs=refs, conflicts=[], lines=[],
                actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"],
            )
        else:
            dup = pay["verdict"] == "duplicate_charge"
            output = _output(
                **common, issue=pay["verdict"], status="action_required",
                confidence=0.93 + conf_bonus, payment_refs=pay_refs, shipment_ids=[],
                causes=["DUPLICATE_CAPTURE_SAME_AUTHORIZATION" if dup
                        else "CAPTURED_ABOVE_ITEMS_PLUS_FREIGHT"],
                parties=[("payment_provider", None)], refs=refs, conflicts=[],
                lines=pay["refund_lines"],
                actions=["REFUND_DUPLICATE_CAPTURE" if dup else "REFUND_OVERCHARGE_DIFFERENCE"],
            )
        return finish(output, paid)

    # 2c. payments are clean: judge the delivery claim against carrier tracking
    ship = await shipment_agent(scoped["shipment-agent"], trace, cid, order_id, order, items)
    policy = await policy_agent(scoped["policy-agent"], trace, cid, "late_delivery")
    conflicts: list[dict[str, Any]] = []
    sources_policy = None
    if ship["conflicts"]:
        sources_policy = await policy_agent(scoped["policy-agent"], trace, cid, "data_sources")
        for name in ship["conflicts"]:
            conflicts.append({
                "field": name, "sources": ["order", "shipment"],
                "selected_source": "shipment" if sources_policy else None,
                "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE" if sources_policy
                else "UNRESOLVED_NO_SOURCE_POLICY",
            })
    base_refs = cite("get_order", "get_shipment", "policy:late_delivery")
    if conflicts:
        base_refs += cite("policy:data_sources")
    conf_penalty = (0.0 if policy else 0.3) + (0.05 if conflicts else 0.0)
    if not ship["found"] or ship["late_days"] is None:
        output = _output(
            **common, issue="insufficient_evidence", status="needs_investigation",
            confidence=LOW_CONFIDENCE, payment_refs=[], shipment_ids=[],
            causes=["NO_DELIVERY_RECORD"], parties=[("unknown", None)],
            refs=cite("get_order", "get_shipment"), conflicts=[], lines=[],
            actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return finish(output, paid)
    shipment_ids = [ship["shipment"]["shipment_id"]]
    if ship["late_days"] > 0 and conflicts and sources_policy is None:
        # Two sources disagree and the policy that picks one is unreachable: do not guess.
        output = _output(
            **common, issue="insufficient_evidence", status="needs_investigation",
            confidence=DOWNGRADE_CONFIDENCE, payment_refs=[], shipment_ids=shipment_ids,
            causes=["SOURCE_CONFLICT_UNRESOLVED"], parties=[("unknown", None)],
            refs=base_refs, conflicts=conflicts, lines=[], actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return finish(output, paid)
    if ship["late_days"] > 0:
        freight = money(sum(i["freight_value"] for i in items))
        seller_side = ship["party"] == "seller"
        carrier = ship["shipment"].get("carrier_id")
        output = _output(
            **common, issue="late_delivery_seller" if seller_side else "late_delivery_logistics",
            status="action_required", confidence=0.92 - conf_penalty, payment_refs=[],
            shipment_ids=shipment_ids,
            causes=["SELLER_HANDOFF_AFTER_SHIPPING_LIMIT" if seller_side
                    else "CARRIER_TRANSIT_DELAY"],
            parties=[("seller", sellers[0] if len(sellers) == 1 else None)] if seller_side
            else [("logistics_provider", carrier)],
            refs=base_refs + cite("get_order_items"), conflicts=conflicts,
            lines=[{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND", "amount_brl": freight,
                    "entity_id": order_id}],
            actions=["REFUND_FREIGHT_VALUE"],
        )
        return finish(output, paid)
    output = _output(
        **common, issue="unsupported_claim", status="no_action",
        confidence=0.9 - conf_penalty, payment_refs=[], shipment_ids=shipment_ids,
        causes=["DELIVERED_ON_OR_BEFORE_PROMISED_DATE"], parties=[("customer", None)],
        refs=base_refs, conflicts=conflicts, lines=[],
        actions=["INFORM_CUSTOMER_DELIVERY_RECORD"],
    )
    return finish(output, paid)


__all__ = ["solve_case", "GatewayError"]
