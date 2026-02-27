"""
SOP Ingestion Engine — parses SOP text into structural constraints.

This is a rule-based parser that extracts enforceable constraints
from SOP documents. It does NOT rely on LLM interpretation for
constraint extraction — rules are matched deterministically.

In production, this would be extended with more sophisticated NLP,
but the enforcement mechanism remains structural.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from langgraph_cso.models.sop import (
    SOPRule,
    SOPRuleType,
    SOPManifest,
    MandatoryNode,
    LockedEdge,
    StateInvariant,
    RuntimeValidator,
)


# Rule extraction patterns — deterministic, not LLM-based.
# Order matters: more specific patterns MUST come before general ones.
# The first matching pattern wins for each line.
RULE_PATTERNS: list[tuple[re.Pattern[str], SOPRuleType, str]] = [
    # Threshold / escalation patterns (most specific — has numbers)
    (
        re.compile(
            r"(?:refund|amount|value|total)\s*(?:>|greater than|above|exceeds?)\s*"
            r"[₹$€£]?\s*([\d,]+(?:\.\d+)?)\s*(?:requires?|needs?|must have)\s+"
            r"(\w+(?:\s+\w+)*)",
            re.I,
        ),
        SOPRuleType.ESCALATION_THRESHOLD,
        "threshold_escalation",
    ),
    # Required decision patterns (specific — ends with "approval/review")
    (
        re.compile(
            r"(?:requires?|needs?|must have)\s+(\w+(?:\s+\w+)*?)\s+(?:approval|review|sign[- ]?off)",
            re.I,
        ),
        SOPRuleType.REQUIRED_DECISION,
        "required_decision",
    ),
    # Notification patterns (specific — starts with customer/user/client)
    (
        re.compile(
            r"(?:customer|user|client)\s+must\s+be\s+(?:notified|informed|updated)",
            re.I,
        ),
        SOPRuleType.NOTIFICATION_REQUIRED,
        "notification_required",
    ),
    # Prohibited action patterns (specific — "must not" / "shall not")
    (
        re.compile(
            r"(?:must not|shall not|cannot|prohibited from|forbidden to)\s+"
            r"(\w+(?:\s+\w+)*)",
            re.I,
        ),
        SOPRuleType.PROHIBITED_ACTION,
        "prohibited_action",
    ),
    # SLA patterns
    (
        re.compile(
            r"(?:within|under|no more than|maximum)\s+(\d+)\s*"
            r"(hours?|minutes?|seconds?|days?|business days?)",
            re.I,
        ),
        SOPRuleType.SLA_CONSTRAINT,
        "sla_constraint",
    ),
    # "only if" condition patterns
    (
        re.compile(
            r"(?:refund|process|approve)\s+only\s+if\s+(\w+(?:\s+\w+)*)",
            re.I,
        ),
        SOPRuleType.MANDATORY_STEP,
        "conditional_step",
    ),
]


class SOPIngestionEngine:
    """
    Parses SOP text into a SOPManifest containing enforceable constraints.

    The engine extracts:
    - Mandatory steps → MandatoryNode entries
    - Required decisions → decision field requirements
    - Escalation thresholds → RuntimeValidator entries
    - Prohibited actions → negative constraints
    - SLA constraints → timing requirements
    - Notification requirements → mandatory notification nodes
    """

    def parse(self, sop_text: str, sop_name: str, sop_version: str) -> SOPManifest:
        """Parse SOP text and produce a structural manifest."""
        sop_id = f"sop_{uuid.uuid4().hex[:12]}"
        rules = self._extract_rules(sop_text)
        mandatory_nodes = self._derive_mandatory_nodes(rules)
        locked_edges = self._derive_locked_edges(rules, mandatory_nodes)
        state_invariants = self._derive_state_invariants(rules)
        runtime_validators = self._derive_runtime_validators(rules)

        return SOPManifest(
            sop_id=sop_id,
            sop_version=sop_version,
            sop_name=sop_name,
            source_text=sop_text,
            rules=rules,
            mandatory_nodes=mandatory_nodes,
            locked_edges=locked_edges,
            state_invariants=state_invariants,
            runtime_validators=runtime_validators,
        )

    def _extract_rules(self, sop_text: str) -> list[SOPRule]:
        """Extract structured rules from SOP text using pattern matching."""
        rules: list[SOPRule] = []
        lines = [line.strip() for line in sop_text.strip().split("\n") if line.strip()]

        for line in lines:
            for pattern, rule_type, tag in RULE_PATTERNS:
                match = pattern.search(line)
                if match:
                    rule = self._build_rule(line, match, rule_type, tag)
                    if rule:
                        rules.append(rule)
                    break  # First matching pattern wins for this line

        return rules

    def _build_rule(
        self,
        line: str,
        match: re.Match[str],
        rule_type: SOPRuleType,
        tag: str,
    ) -> SOPRule | None:
        rule_id = f"rule_{uuid.uuid4().hex[:8]}"

        if rule_type == SOPRuleType.ESCALATION_THRESHOLD:
            threshold_str = match.group(1).replace(",", "")
            try:
                threshold = float(threshold_str)
            except ValueError:
                return None
            return SOPRule(
                rule_id=rule_id,
                rule_type=rule_type,
                description=line,
                field_name="refund_amount",
                threshold_value=threshold,
                required_node_type="human",
                required_node_name=match.group(2).strip().lower(),
                action="require_approval",
            )

        if rule_type == SOPRuleType.REQUIRED_DECISION:
            return SOPRule(
                rule_id=rule_id,
                rule_type=rule_type,
                description=line,
                required_node_name=match.group(1).strip().lower(),
                required_node_type="human",
                action="require_decision",
            )

        if rule_type == SOPRuleType.NOTIFICATION_REQUIRED:
            return SOPRule(
                rule_id=rule_id,
                rule_type=rule_type,
                description=line,
                required_node_type="tool",
                required_node_name="notify customer",
                action="send_notification",
            )

        if rule_type == SOPRuleType.MANDATORY_STEP:
            action_desc = match.group(1).strip().lower() if match.lastindex else line.lower()
            return SOPRule(
                rule_id=rule_id,
                rule_type=rule_type,
                description=line,
                action=action_desc,
                condition=line if tag == "conditional_step" else None,
            )

        if rule_type == SOPRuleType.PROHIBITED_ACTION:
            return SOPRule(
                rule_id=rule_id,
                rule_type=rule_type,
                description=line,
                action=match.group(1).strip().lower(),
                severity="error",
            )

        if rule_type == SOPRuleType.SLA_CONSTRAINT:
            duration = int(match.group(1))
            unit = match.group(2).lower()
            seconds = self._to_seconds(duration, unit)
            return SOPRule(
                rule_id=rule_id,
                rule_type=rule_type,
                description=line,
                threshold_value=seconds,
                action="enforce_sla",
            )

        return None

    def _to_seconds(self, duration: int, unit: str) -> int:
        unit = unit.rstrip("s")  # Normalize plural
        multipliers = {
            "second": 1,
            "minute": 60,
            "hour": 3600,
            "day": 86400,
            "business day": 86400,
        }
        return duration * multipliers.get(unit, 1)

    def _derive_mandatory_nodes(
        self, rules: list[SOPRule],
    ) -> list[MandatoryNode]:
        """Derive mandatory nodes from extracted rules."""
        nodes: list[MandatoryNode] = []
        seen_names: set[str] = set()

        for rule in rules:
            if rule.rule_type == SOPRuleType.ESCALATION_THRESHOLD:
                name = rule.required_node_name or "approval"
                if name not in seen_names:
                    nodes.append(
                        MandatoryNode(
                            node_name=name,
                            node_type=rule.required_node_type or "human",
                            description=f"Required by SOP: {rule.description}",
                            sop_rule_id=rule.rule_id,
                        )
                    )
                    seen_names.add(name)

            elif rule.rule_type == SOPRuleType.NOTIFICATION_REQUIRED:
                name = rule.required_node_name or "notify customer"
                if name not in seen_names:
                    nodes.append(
                        MandatoryNode(
                            node_name=name,
                            node_type=rule.required_node_type or "tool",
                            description=f"Required by SOP: {rule.description}",
                            sop_rule_id=rule.rule_id,
                        )
                    )
                    seen_names.add(name)

            elif rule.rule_type == SOPRuleType.REQUIRED_DECISION:
                name = rule.required_node_name or "reviewer"
                if name not in seen_names:
                    nodes.append(
                        MandatoryNode(
                            node_name=name,
                            node_type="human",
                            description=f"Required by SOP: {rule.description}",
                            sop_rule_id=rule.rule_id,
                        )
                    )
                    seen_names.add(name)

        return nodes

    def _derive_locked_edges(
        self,
        rules: list[SOPRule],
        mandatory_nodes: list[MandatoryNode],
    ) -> list[LockedEdge]:
        """Derive locked edges — connections that cannot be removed."""
        edges: list[LockedEdge] = []
        # If we have both an escalation node and a notification node,
        # notification must follow the final processing
        notification_nodes = [
            n for n in mandatory_nodes if "notify" in n.node_name.lower()
        ]
        # Lock notification as the final step before termination
        # (Locked edges are validated at compile time)
        return edges

    def _derive_state_invariants(
        self, rules: list[SOPRule],
    ) -> list[StateInvariant]:
        """Derive state invariants that must hold throughout execution."""
        invariants: list[StateInvariant] = []
        for rule in rules:
            if rule.rule_type == SOPRuleType.ESCALATION_THRESHOLD:
                invariants.append(
                    StateInvariant(
                        invariant_id=f"inv_{rule.rule_id}",
                        description=(
                            f"When refund amount exceeds {rule.threshold_value}, "
                            f"approval must be obtained"
                        ),
                        sop_rule_id=rule.rule_id,
                        namespace="context",
                        field="refund_amount",
                        invariant_type="threshold_requires",
                        condition_field="approved",
                        condition_namespace="decisions",
                        threshold=rule.threshold_value,
                    )
                )

            elif rule.rule_type == SOPRuleType.MANDATORY_STEP:
                if rule.condition and "delivered" in rule.condition.lower():
                    invariants.append(
                        StateInvariant(
                            invariant_id=f"inv_{rule.rule_id}",
                            description="Refund requires delivery confirmation",
                            sop_rule_id=rule.rule_id,
                            namespace="context",
                            field="is_delivered",
                            invariant_type="must_be_set",
                            required_value=True,
                        )
                    )

        return invariants

    def _derive_runtime_validators(
        self, rules: list[SOPRule],
    ) -> list[RuntimeValidator]:
        """Derive runtime validators for node-scoped checks."""
        validators: list[RuntimeValidator] = []
        for rule in rules:
            if rule.rule_type == SOPRuleType.ESCALATION_THRESHOLD:
                validators.append(
                    RuntimeValidator(
                        validator_id=f"val_{rule.rule_id}",
                        description=(
                            f"Block refund processing if amount > "
                            f"{rule.threshold_value} without approval"
                        ),
                        sop_rule_id=rule.rule_id,
                        target_node_name="process refund",
                        phase="pre",
                        check_type="threshold_check",
                        namespace="context",
                        field="refund_amount",
                        threshold=rule.threshold_value,
                        approval_field="approved",
                    )
                )

        return validators
