import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from motiv.api import Settings, create_app
from motiv.application import Attachment, ExtractedPart, ProviderError, Snapshot
from motiv.domain import Decision, Dialogue, Hypothesis, Intent, Reason, decide, interpret
from motiv.knowledge import GraphKnowledge
from motiv.providers import DeepSeek


def sample_pdf():
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=200)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 20 Td (Invoice 350) Tj ET")
    page[NameObject("/Contents")] = stream
    writer.add_blank_page(width=300, height=200)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class WrongModel:
    def infer(self, text, state, attachments):
        return Hypothesis(Intent.TARIFF, area="Уралмаш", since="вчера", voice_works=True)


class BrokenModel:
    def infer(self, text, state, attachments):
        raise ProviderError("Провайдер недоступен")


class DomainTest(unittest.TestCase):
    def test_policy_uses_the_same_intent_for_billing_explanation_and_refund(self):
        state = Dialogue()
        answer = interpret("Почему списали 350 рублей?", Hypothesis(Intent.BILLING), state)
        refund = interpret("Верните второе списание", Hypothesis(Intent.TARIFF), Dialogue(intent=Intent.BILLING))
        self.assertEqual(answer.intent, refund.intent)
        args = dict(has_source=True, has_attachment=False, outage_confirmed=False)
        self.assertEqual(decide(answer, state, **args).decision, Decision.SELF)
        expected = decide(refund, state, **args)
        self.assertEqual((expected.decision, expected.reason), (Decision.HANDOFF, Reason.REFUND_REVIEW))
        for _ in range(10):
            self.assertEqual(decide(refund, state, **args), expected)

    def test_does_not_accept_invented_location_or_time(self):
        result = interpret("Интернет не работает", Hypothesis(Intent.INTERNET, area="Уралмаш", since="вчера"), Dialogue())
        self.assertIsNone(result.area)
        self.assertIsNone(result.since)


class GraphKnowledgeTest(unittest.TestCase):
    def test_two_hop_path_includes_its_supporting_sources(self):
        result = GraphKnowledge().search(Intent.TARIFF, "Как тариф связан с дополнительным пакетом?")
        self.assertEqual(
            {source.id for source in result.sources},
            {"demo-tariff", "demo-data-exhausted", "demo-buy-data"},
        )
        self.assertEqual(
            [(edge.origin, edge.target) for edge in result.relations],
            [("tariff", "data-quota"), ("data-quota", "extra-data")],
        )


class HttpTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "motiv.sqlite3"
        self.client = self.open_client()
        self.session_id = self.new_session(self.client)

    def open_client(self, model=None, answer_model=None):
        client = TestClient(create_app(
            Settings(database=self.path), model_override=model, answer_override=answer_model,
        ))
        self.addCleanup(client.__exit__, None, None, None)
        return client.__enter__()

    def new_session(self, client):
        response = client.post("/v1/sessions")
        self.assertEqual(response.status_code, 201)
        return response.json()["session_id"]

    def send(self, key, payload, *, client=None, session_id=None):
        return (client or self.client).post(
            f"/v1/sessions/{session_id or self.session_id}/messages",
            headers={"Idempotency-Key": key}, json=payload,
        )

    def upload(self, filename, data):
        return self.client.post(
            f"/v1/sessions/{self.session_id}/attachments",
            params={"filename": filename}, headers={"Content-Type": "application/octet-stream"},
            content=data,
        )

    def test_source_and_absent_answer(self):
        self.assertEqual(self.client.get("/health").json()["provider"], "mock")
        answer = self.send("charge", {"text": "Объясните списание 350 рублей"}).json()
        self.assertEqual(answer["decision"], "self")
        self.assertEqual(answer["source_ids"], ["demo-billing"])
        article = self.client.get("/v1/sources/demo-billing").json()
        self.assertEqual(answer["text"], article["text"])
        unknown = self.send("unknown", {"text": "Сколько весит Луна?"}).json()
        self.assertEqual(unknown["decision"], "clarify")
        self.assertEqual(unknown["source_ids"], [])

    def test_multiturn_diagnostics_after_application_restart(self):
        first = self.send("d1", {"text": "Не работает мобильный интернет"}).json()
        self.assertEqual(first["reason"], "need_area")
        client = self.open_client()
        for key, value, reason in (
            ("d2", "Уралмаш", "need_since"),
            ("d3", "Со вчерашнего вечера", "need_voice"),
            ("d4", "Да, работают", "outage_confirmed"),
        ):
            answer = self.send(key, {"text": value}, client=client).json()
            self.assertEqual(answer["reason"], reason)
        self.assertEqual(answer["decision"], "self")
        self.assertEqual(answer["source_ids"], ["demo-network-uralmash"])

    def test_request_to_buy_data_has_priority(self):
        answer = self.send("more", {"text": "Пакет закончился, докупите интернет"}).json()
        self.assertEqual(answer["intent"], "demo_buy_data")
        self.assertIsNone(answer["action"])

    def test_graph_retrieves_related_sources_and_records_revision(self):
        reply = self.send("graph", {"text": "Пакет закончился, докупите интернет"}).json()
        expected = ["demo-buy-data", "demo-data-exhausted"]
        self.assertEqual(reply["source_ids"], expected)
        for key in expected:
            source = self.client.get(f"/v1/sources/{key}").json()
            self.assertIn(source["text"], reply["text"])
        with closing(sqlite3.connect(self.path)) as db:
            evidence = json.loads(db.execute("SELECT evidence FROM turns").fetchone()[0])
        self.assertEqual(evidence["retrieved_source_ids"], expected)
        self.assertTrue(evidence["knowledge_revision"].startswith("motiv-demo-1:"))

    def test_deepseek_answer_is_verified_and_actions_skip_generation(self):
        calls = []
        reject_draft = False

        def transport(request):
            payload = json.loads(request.content)
            context = json.loads(payload["messages"][-1]["content"])
            calls.append(context)
            if "draft" in context:
                result = {"supported": not reject_draft}
            else:
                self.assertEqual(context["primary_source_id"], "demo-buy-data")
                self.assertEqual(context["relations"][0]["origin"], "data-quota")
                result = {
                    "text": "Проверьте дату обновления пакета и условия дополнительного интернета.",
                    "source_ids": ["demo-buy-data", "demo-data-exhausted"],
                }
            return httpx.Response(200, json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}],
            })

        with httpx.Client(transport=httpx.MockTransport(transport)) as http:
            adapter = DeepSeek(http, "demo-key", "deepseek-v4-pro", "high")
            client = self.open_client(answer_model=adapter)
            payload = {"text": "Пакет закончился, докупите интернет"}
            generated = self.send("generated", payload, client=client).json()
            self.assertEqual(generated["text"], calls[1]["draft"])
            self.assertEqual(generated, self.send("generated", payload, client=client).json())
            reject_draft = True
            fallback = self.send("fallback", payload, client=client).json()
            self.assertEqual(fallback["source_ids"], generated["source_ids"])
            self.assertIn("В приложении откройте раздел дополнительных пакетов", fallback["text"])
            reply = self.send("refund", {"text": "Верните деньги"}, client=client).json()
            self.assertEqual(reply["action"]["status"], "proposed")
            self.assertEqual(len(calls), 4)

    def test_extract_formats_with_provenance_and_validate_uploads(self):
        result = self.upload("charges.csv", "сумма,дата\n350,\n".encode())
        self.assertEqual(result.status_code, 201)
        attachment = result.json()
        self.assertEqual(attachment["parts"][0]["location"], 2)
        self.assertEqual(attachment["parts"][0]["fields"], {"сумма": "350", "дата": None})
        answer = self.send("file", {"text": "Извлеки данные", "attachment_ids": [attachment["id"]]}).json()
        self.assertEqual(answer["reason"], "file_extracted")
        self.assertEqual(answer["attachments"], [attachment])
        other = self.new_session(self.client)
        self.assertEqual(self.send("file", {"attachment_ids": [attachment["id"]]}, session_id=other).status_code, 404)
        self.assertEqual(self.upload("info.txt", b"\nhello").json()["parts"][0]["location"], 2)
        pdf = self.upload("info.pdf", sample_pdf())
        self.assertEqual(pdf.status_code, 201, pdf.text)
        self.assertEqual(pdf.json()["parts"][0]["text"], "Invoice 350")
        self.assertIsNone(pdf.json()["parts"][1]["text"])
        self.assertEqual(self.upload("scan.png", b"anything").status_code, 415)
        self.assertEqual(self.upload("bad.pdf", b"invalid").status_code, 422)
        self.assertEqual(self.upload("big.txt", b"a" * (1048576 + 1)).status_code, 413)

    def test_wrong_hypothesis_does_not_bypass_rules_and_confirm_is_idempotent(self):
        client = self.open_client(WrongModel())
        for key, value, reason in (
            ("number", "Разблокируйте номер сейчас, паспорт потом", "identity_check"),
            ("refund", "Два списания 350. Верните второе", "refund_review"),
        ):
            suggested = self.send(key, {"text": value}, client=client).json()
            self.assertEqual((suggested["decision"], suggested["reason"]), ("handoff", reason))
            self.assertEqual(suggested["action"]["status"], "proposed")
        forged = self.send("forged", {"confirm_action_id": "a" * 32}, client=client)
        self.assertEqual(forged.status_code, 403)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM handoff_tickets").fetchone()[0], 0)
        payload = {"confirm_action_id": suggested["action"]["id"]}
        confirm = self.send("confirm", payload, client=client)
        self.assertEqual(confirm.status_code, 200)
        self.assertEqual(confirm.json()["action"]["status"], "executed")
        self.assertEqual(confirm.json(), self.send("confirm", payload, client=client).json())
        self.assertEqual(self.send("confirm", {"text": "Тариф"}, client=client).status_code, 409)
        self.assertEqual(self.send("confirm-2", payload, client=client).status_code, 403)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM handoff_tickets").fetchone()[0], 1)

    def test_provider_failure_is_visible_and_allows_safe_retry(self):
        client = self.open_client(BrokenModel())
        payload = {"text": "Покажи тариф"}
        failed = self.send("retry", payload, client=client)
        self.assertEqual(failed.status_code, 502)
        self.assertEqual(failed.json()["detail"]["code"], "provider_error")
        self.assertEqual(self.send("retry", payload).status_code, 200)


class DeepSeekContractTest(unittest.TestCase):
    def test_uses_structured_output_and_rejects_extra_llm_controls(self):
        def transport(request):
            self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
            payload = json.loads(request.content)
            self.assertEqual(payload["reasoning_effort"], "high")
            self.assertEqual(payload["response_format"], {"type": "json_object"})
            content = {
                "intent": "demo_billing", "goal": "info", "area": None, "since": None,
                "voice_works": None, "decision": "self",
            }
            message = json.loads(payload["messages"][-1]["content"])
            if message["message"] == "valid":
                excerpts = message["attachment_excerpts"]
                self.assertEqual(excerpts[0]["parts"][0]["location"], 2)
                self.assertEqual(json.loads(excerpts[0]["parts"][0]["excerpt"]), {"amount": "350"})
                del content["decision"]
            return httpx.Response(200, json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}],
            })

        with httpx.Client(transport=httpx.MockTransport(transport)) as client:
            adapter = DeepSeek(client, "demo-key", "deepseek-v4-pro", "high")
            snapshot = Snapshot(0, Dialogue(), ())
            attachment = Attachment("fixture", "bill.csv", "csv", "line",
                                    (ExtractedPart(2, fields={"amount": "350"}),))
            self.assertEqual(adapter.infer("valid", snapshot, (attachment,)).intent, Intent.BILLING)
            with self.assertRaises(ProviderError):
                adapter.infer("unexpected extra field", snapshot, ())
