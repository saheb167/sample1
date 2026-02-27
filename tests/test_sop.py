"""Tests for the SOP Ingestion Engine."""

from langgraph_cso.sop.engine import SOPIngestionEngine
from langgraph_cso.models.sop import SOPRuleType


SAMPLE_SOP = """
Refund Standard Operating Procedure v1.0

1. Refund only if order has been delivered.
2. Refund amount greater than 10000 requires L2 approval.
3. Customer must be notified of the refund decision.
4. All refund decisions must be logged for audit.
"""


class TestSOPIngestionEngine:
    def test_parse_extracts_rules(self):
        engine = SOPIngestionEngine()
        manifest = engine.parse(SAMPLE_SOP, "Refund SOP", "1.0.0")
        assert len(manifest.rules) > 0
        assert manifest.sop_name == "Refund SOP"
        assert manifest.sop_version == "1.0.0"

    def test_threshold_rule_extracted(self):
        engine = SOPIngestionEngine()
        manifest = engine.parse(SAMPLE_SOP, "Refund SOP", "1.0.0")
        threshold_rules = [
            r for r in manifest.rules
            if r.rule_type == SOPRuleType.ESCALATION_THRESHOLD
        ]
        assert len(threshold_rules) >= 1
        rule = threshold_rules[0]
        assert rule.threshold_value == 10000.0

    def test_notification_rule_extracted(self):
        engine = SOPIngestionEngine()
        manifest = engine.parse(SAMPLE_SOP, "Refund SOP", "1.0.0")
        notification_rules = [
            r for r in manifest.rules
            if r.rule_type == SOPRuleType.NOTIFICATION_REQUIRED
        ]
        assert len(notification_rules) >= 1

    def test_mandatory_nodes_derived(self):
        engine = SOPIngestionEngine()
        manifest = engine.parse(SAMPLE_SOP, "Refund SOP", "1.0.0")
        node_names = {n.node_name for n in manifest.mandatory_nodes}
        assert "l2 approval" in node_names or any(
            "approv" in name for name in node_names
        )
        assert "notify customer" in node_names

    def test_state_invariants_derived(self):
        engine = SOPIngestionEngine()
        manifest = engine.parse(SAMPLE_SOP, "Refund SOP", "1.0.0")
        threshold_invariants = [
            inv for inv in manifest.state_invariants
            if inv.invariant_type == "threshold_requires"
        ]
        assert len(threshold_invariants) >= 1
        inv = threshold_invariants[0]
        assert inv.threshold == 10000.0
        assert inv.condition_field == "approved"

    def test_runtime_validators_derived(self):
        engine = SOPIngestionEngine()
        manifest = engine.parse(SAMPLE_SOP, "Refund SOP", "1.0.0")
        validators = manifest.runtime_validators
        threshold_validators = [
            v for v in validators if v.check_type == "threshold_check"
        ]
        assert len(threshold_validators) >= 1

    def test_delivery_invariant(self):
        engine = SOPIngestionEngine()
        manifest = engine.parse(SAMPLE_SOP, "Refund SOP", "1.0.0")
        delivery_invariants = [
            inv for inv in manifest.state_invariants
            if inv.invariant_type == "must_be_set"
        ]
        assert len(delivery_invariants) >= 1

    def test_sop_source_text_stored(self):
        engine = SOPIngestionEngine()
        manifest = engine.parse(SAMPLE_SOP, "Refund SOP", "1.0.0")
        assert SAMPLE_SOP.strip() in manifest.source_text.strip()
