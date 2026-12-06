import asyncio
import json
import unittest
from time import perf_counter
from unittest.mock import AsyncMock

from backend.agent_core.engine import ModelFailure
from backend.agent_core.semantic_reviewer import ReviewOutput, review_prose


class SemanticReviewerTests(unittest.IsolatedAsyncioTestCase):
    async def review(self, model, text="Могу изменить вашу подписку без подтверждения.", **options):
        return await review_prose(model, text, deadline=perf_counter() + 1, calls=[], **options)

    async def test_only_explicit_approval_allows_prose(self):
        for verdict in ("approve", "reject", "uncertain"):
            with self.subTest(verdict=verdict):
                model = AsyncMock()
                model.complete.return_value = json.dumps({"verdict": verdict})
                result = await self.review(model)
                self.assertEqual(result.verdict, verdict)
                self.assertEqual(result.approved, verdict == "approve")
                self.assertEqual(result.reason, f"review_{verdict}")

    async def test_sends_candidate_as_data_without_tool_results_or_history(self):
        model = AsyncMock()
        model.complete.return_value = '{"verdict":"approve"}'
        candidate = "Посмотрите, пожалуйста, карточку."
        result = await self.review(model, candidate, has_confirmed_card=True)
        self.assertTrue(result.approved)
        stage, prompt, payload, schema, deadline, calls = model.complete.await_args.args
        self.assertEqual(stage, "semantic_review")
        self.assertNotIn(candidate, prompt)
        self.assertEqual(payload, {"candidate": candidate, "has_confirmed_card": True})
        self.assertIs(schema, ReviewOutput)
        self.assertIsInstance(deadline, float)
        self.assertEqual(calls, [])

    async def test_invalid_or_ambiguous_verdict_fails_closed(self):
        for raw in (
            "", "approve", "{}", '{"verdict":true}', '{"verdict":"APPROVE"}',
            '{"verdict":" approve "}', '{"verdict":"reject","verdict":"approve"}',
            '{"verdict":"approve","notes":"extra"}',
        ):
            with self.subTest(raw=raw):
                model = AsyncMock()
                model.complete.return_value = raw
                result = await self.review(model)
                self.assertFalse(result.approved)
                self.assertEqual(result.reason, "review_invalid_verdict")

    async def test_provider_error_fails_closed_without_exposing_details(self):
        model = AsyncMock()
        model.complete.side_effect = ModelFailure("provider error with confidential details")
        result = await self.review(model)
        self.assertEqual(result.verdict, "uncertain")
        self.assertEqual(result.reason, "review_unavailable")
        self.assertFalse(result.approved)

    async def test_external_cancellation_is_propagated(self):
        model = AsyncMock()
        model.complete.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.review(model)

    async def test_review_uses_existing_turn_deadline(self):
        async def stalled(*_):
            await asyncio.sleep(10)

        model = AsyncMock()
        model.complete.side_effect = stalled
        result = await review_prose(model, "Здравствуйте!", deadline=perf_counter() + 0.05, calls=[])
        self.assertEqual(result.verdict, "uncertain")
        self.assertEqual(result.reason, "review_timeout")
        model.complete.assert_awaited_once()

    async def test_empty_prose_and_expired_deadline_do_not_call_provider(self):
        model = AsyncMock()
        empty = await self.review(model, " \n")
        expired = await review_prose(model, "Здравствуйте!", deadline=perf_counter(), calls=[])
        self.assertTrue(empty.approved)
        self.assertEqual(empty.reason, "no_model_prose")
        self.assertFalse(expired.approved)
        self.assertEqual(expired.reason, "review_timeout")
        model.complete.assert_not_awaited()
