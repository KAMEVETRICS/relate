import unittest
from unittest.mock import Mock

from purchasing_agent import AgentUnavailable, _parse_decision, investigate


class PurchasingAgentTests(unittest.TestCase):
    def setUp(self):
        self.service = Mock()
        self.service.catalog.return_value = {"receipts": [{"id": "PO-1"}]}

    def test_clarification_never_applies_a_scenario(self):
        result = investigate(self.service, {"question": "My shipment is late."},
                             lambda *_: {"action": "clarify", "question": "What is the new arrival date?"})
        self.assertIn("clarification", result)
        self.service.run.assert_not_called()

    def test_unknown_model_receipt_is_rejected_before_planning(self):
        with self.assertRaises(AgentUnavailable):
            investigate(self.service, {"question": "Inspect"},
                        lambda *_: {"action": "compare_recovery", "receipt_id": "absent"})
        self.service.run.assert_not_called()

    def test_invalid_model_date_is_rejected_before_planning(self):
        for eta in (None, "December 7", "2026-02-31", "2026-12-7"):
            with self.subTest(eta=eta):
                with self.assertRaisesRegex(AgentUnavailable, "arrival date"):
                    investigate(self.service, {"question": "Inspect"},
                                lambda *_: {"action": "compare_recovery", "receipt_id": "PO-1", "eta": eta})
        self.service.run.assert_not_called()

    def test_model_selects_tested_view_without_saving(self):
        delay = {"substitute": {"id":"S"}, "orders":[]}
        recovered = dict(delay, use_substitute=True)
        self.service.run.side_effect = [delay, recovered]
        decide = Mock(side_effect=[
            {"action":"compare_recovery","receipt_id":"PO-1","eta":"2026-12-07"},
            {"action":"show_plan","use_substitute":True,"advice":"Review this recovery."}])
        result = investigate(self.service, {"question":"Check the delayed shipment"}, decide)
        self.assertIs(result["plan"], recovered)
        self.assertEqual([c.args[0]["use_substitute"] for c in self.service.run.call_args_list], [False,True])
        self.assertTrue(all(c.args[1] is False for c in self.service.run.call_args_list))

    def test_empty_clarification_or_advice_is_rejected(self):
        with self.assertRaises(AgentUnavailable):
            investigate(self.service, {"question": "My shipment is late."},
                        lambda *_: {"action": "clarify", "question": "   "})
        self.service.run.assert_not_called()

        delay = {"substitute": {"id": "S"}, "orders": []}
        self.service.run.side_effect = [delay, dict(delay, use_substitute=True)]
        decide = Mock(side_effect=[
            {"action": "compare_recovery", "receipt_id": "PO-1", "eta": "2026-12-07"},
            {"action": "show_plan", "use_substitute": False, "advice": "   "}])
        with self.assertRaises(AgentUnavailable):
            investigate(self.service, {"question": "Check the delayed shipment"}, decide)

    def test_parse_decision_handles_markdown_fences(self):
        self.assertEqual(
            {"action": "clarify", "question": "Which receipt?"},
            _parse_decision('```json\n{"action":"clarify","question":"Which receipt?"}\n```'),
        )
        with self.assertRaises(ValueError):
            _parse_decision('["not", "an", "object"]')
