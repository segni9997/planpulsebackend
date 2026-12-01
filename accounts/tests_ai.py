from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Language, Translation

User = get_user_model()


class AiLocalizationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="testadmin", password="password123")
        self.client.force_authenticate(user=self.user)

        # Set up active languages
        Language.objects.create(code="en", name="English", native_name="English", is_default=True, is_active=True, sort_order=0)
        Language.objects.create(code="am", name="Amharic", native_name="አማርኛ", is_default=False, is_active=True, sort_order=1)
        Language.objects.create(code="om", name="Afaan Oromoo", native_name="Afaan Oromoo", is_default=False, is_active=True, sort_order=2)

    def test_localize_text_requires_text(self):
        response = self.client.post("/api/ai/localize/", {"text": ""})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json().get("code"), "TEXT_REQUIRED")

    @override_settings(AI_PROVIDER="groq")
    @patch("accounts.services_ai.GroqLocalizationService.is_configured", return_value=False)
    def test_groq_not_configured_returns_503(self, _mock_configured):
        response = self.client.post("/api/ai/localize/", {"text": "የጤና ተቋማት ግንባታ"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json().get("error"), "GROQ_NOT_CONFIGURED")

    @override_settings(AI_PROVIDER="groq")
    @patch("accounts.services_ai.GroqLocalizationService.is_configured", return_value=True)
    @patch("accounts.services_ai.GroqLocalizationService._call_groq_json")
    def test_groq_localize_text_successful_translation(self, mock_call, _mock_configured):
        mock_call.return_value = {
            "detected_source": "am",
            "translations": {
                "en": "Construction of health facilities",
                "am": "የጤና ተቋማት ግንባታ",
                "om": "Ijaarsa dhaabbilee fayyaa",
            },
        }

        response = self.client.post(
            "/api/ai/localize/",
            {
                "text": "የጤና ተቋማት ግንባታ",
                "context": "goal",
                "entity": "goal",
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["detected_source"], "am")
        self.assertEqual(data["source_text"], "የጤና ተቋማት ግንባታ")
        self.assertEqual(data["provider"], "groq")
        self.assertEqual(len(data["translations"]), 3)
        self.assertEqual(data["translations"]["en"], "Construction of health facilities")
        self.assertEqual(data["translations"]["om"], "Ijaarsa dhaabbilee fayyaa")

    @override_settings(AI_PROVIDER="groq")
    @patch("accounts.services_ai.GroqLocalizationService.is_configured", return_value=True)
    @patch("accounts.services_ai.GroqLocalizationService._call_groq_json")
    def test_groq_batch_localize_successful(self, mock_call, _mock_configured):
        mock_call.return_value = {
            "items": [
                {"id": 1, "translation": "Ijaarsa dhaabbilee fayyaa"},
                {"id": 2, "translation": "Biroo Barnootaa"},
            ]
        }

        response = self.client.post(
            "/api/ai/batch-localize/",
            {
                "items": [
                    {"id": 1, "text": "Construction of health facilities", "entity": "goal", "field": "title"},
                    {"id": 2, "text": "Education Bureau", "entity": "office", "field": "name"},
                ],
                "target_language": "om",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("items", data)
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(data["items"][0]["translation"], "Ijaarsa dhaabbilee fayyaa")

    # @override_settings(AI_PROVIDER="gemini")
    # @patch("accounts.services_ai.GeminiLocalizationService.is_configured", return_value=False)
    # def test_gemini_fallback_when_selected(self, _mock_configured):
    #     response = self.client.post("/api/ai/localize/", {"text": "የጤና ተቋማት ግንባታ"})
    #     self.assertEqual(response.status_code, 503)
    #     self.assertEqual(response.json().get("error"), "GEMINI_NOT_CONFIGURED")

    def test_apply_translations(self):
        payload = {
            "translations": [
                {
                    "entity": "goal",
                    "object_id": 42,
                    "field": "title",
                    "language": "om",
                    "text": "Ijaarsa dhaabbilee fayyaa",
                },
                {
                    "entity": "goal",
                    "object_id": 42,
                    "field": "title",
                    "language": "am",
                    "text": "የጤና ተቋማት ግንባታ",
                },
            ]
        }
        response = self.client.post("/api/ai/apply-translations/", payload, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["applied"], 2)

        # Verify translations in DB
        om_trans = Translation.objects.filter(entity="goal", object_id=42, language="om", field="title").first()
        self.assertIsNotNone(om_trans)
        self.assertEqual(om_trans.text, "Ijaarsa dhaabbilee fayyaa")
