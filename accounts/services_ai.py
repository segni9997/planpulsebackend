"""Groq AI Localization and Translation Service.

Provides context-aware translations for PlanPulse entities (actions, goals,
offices, clusters, roles, units, UI strings) across all active workspace
languages using high-speed Groq LPU inference.
"""

from __future__ import annotations

import abc
import json
import logging
import urllib.error
import urllib.request
from typing import Any
import os

from django.conf import settings

logger = logging.getLogger(__name__)


class BaseLocalizationService(abc.ABC):
    """Abstract base class for AI localization providers."""

    @abc.abstractmethod
    def is_configured(self) -> bool:
        """Return True if the required API credentials are configured."""
        raise NotImplementedError

    @abc.abstractmethod
    def provider_name(self) -> str:
        """Return the name of the AI provider (e.g. 'groq')."""
        raise NotImplementedError

    @abc.abstractmethod
    def localize_text(
        self,
        source_text: str,
        context: str = "planning",
        target_languages: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Translate a single piece of text into all provided target languages."""
        raise NotImplementedError

    @abc.abstractmethod
    def batch_localize(
        self,
        items: list[dict[str, Any]],
        target_language: dict[str, str],
        context: str = "planning",
    ) -> list[dict[str, Any]]:
        """Translate a batch of items into a single target language."""
        raise NotImplementedError


class GroqLocalizationService(BaseLocalizationService):
    """Manages high-speed translation requests to Groq Cloud API."""

    def __init__(self, api_key: str | None = None, model: str | None = None):
        self.api_key = api_key or getattr(settings, "GROQ_API_KEY", "") or os.environ.get("GROQ_API_KEY", "")
        self.model = model or getattr(settings, "GROQ_MODEL", "openai/gpt-oss-120b") or os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")

    def is_configured(self) -> bool:
        if not self.api_key or not self.api_key.strip():
            self.api_key = getattr(settings, "GROQ_API_KEY", "") or os.environ.get("GROQ_API_KEY", "")
        return bool(self.api_key and self.api_key.strip())

    def provider_name(self) -> str:
        return "groq"

    def _call_groq_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        """Send chat completion prompt to Groq with native JSON mode and automatic model fallback."""
        if not self.is_configured():
            raise ValueError("GROQ_API_KEY is not configured in backend settings or .env.")

        # Candidate models supported by Groq Cloud
        models_to_try = [self.model]
        for fallback in ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]:
            if fallback not in models_to_try:
                models_to_try.append(fallback)

        last_error = None
        for current_model in models_to_try:
            url = "https://api.groq.com/openai/v1/chat/completions"
            payload = {
                "model": current_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.1,
            }

            data_bytes = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=data_bytes,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "PlanPulse/1.0",
                },
                method="POST",
            )

            try:
                with urllib.request.urlopen(req, timeout=20) as response:
                    body = response.read().decode("utf-8")
                    result = json.loads(body)
                    choices = result.get("choices") or []
                    if not choices:
                        raise RuntimeError("No translation choices returned from Groq API.")
                    content = choices[0].get("message", {}).get("content", "{}").strip()

                    # Clean possible markdown wrapping if returned
                    if content.startswith("```"):
                        lines = content.splitlines()
                        if lines and lines[0].startswith("```"):
                            lines = lines[1:]
                        if lines and lines[-1].startswith("```"):
                            lines = lines[:-1]
                        content = "\n".join(lines).strip()

                    # Save the active working model
                    self.model = current_model
                    return json.loads(content)
            except urllib.error.HTTPError as err:
                err_body = err.read().decode("utf-8", errors="replace")
                # If model is not found or decommissioned on Groq, fall back to next candidate model
                if (err.code == 404 and "model_not_found" in err_body) or (err.code == 400 and "model_decommissioned" in err_body):
                    logger.warning("Groq model %s not available (%s), trying fallback...", current_model, err_body)
                    last_error = RuntimeError(f"Groq API error ({err.code}): {err_body}")
                    continue
                logger.error("Groq API HTTP Error %d: %s", err.code, err_body)
                raise RuntimeError(f"Groq API error ({err.code}): {err_body}") from err
            except urllib.error.URLError as err:
                logger.error("Groq API Connection Error: %s", err.reason)
                raise RuntimeError(f"Could not connect to Groq API: {err.reason}") from err

        if last_error:
            raise last_error

    def localize_text(
        self,
        source_text: str,
        context: str = "planning",
        target_languages: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Translate a single piece of text into all provided target languages using Groq."""
        source_text = (source_text or "").strip()
        if not source_text:
            return {"source_text": "", "detected_source": "en", "translations": []}

        targets = target_languages or []
        target_descriptions = "\n".join(
            f"- {lang['code']}: {lang['name']} ({lang.get('native', '')})"
            for lang in targets
        )

        system_prompt = (
            "You are an expert multilingual translator specializing in Ethiopian governmental "
            "planning, public administration, civil service, and organizational goal execution. "
            "Output strict valid JSON only."
        )

        user_prompt = f"""Translate the following source text accurately into the requested target languages.
Source text: "{source_text}"
Context/Domain: {context} (e.g. government outcome, action item, office name, cluster, metric, UI copy).

Target Languages to translate into:
{target_descriptions}

Rules:
1. Detect the source language code (e.g. 'am' for Amharic, 'en' for English, 'om' for Afaan Oromoo, 'ti' for Tigrinya, 'so' for Somali, etc.).
2. Translate accurately into every requested target language code.
3. If the source text is already in one of the target languages, keep it natural or provide the standard refined version.
4. Use standard Ethiopian governmental and professional terminology (formal Ethiopian administrative register).
5. Output strict JSON with exactly these two keys:
   - "detected_source": "<detected language code>",
   - "translations": {{
       "<lang_code>": "<translated text>"
     }}
"""

        groq_result = self._call_groq_json(system_prompt, user_prompt)
        detected_source = groq_result.get("detected_source") or "en"
        raw_translations = groq_result.get("translations") or {}

        formatted_translations = []
        translations_dict = {}
        for lang in targets:
            code = lang["code"]
            translated_text = raw_translations.get(code) or ""
            # If target language is the detected source and no explicit translation provided, use source
            if not translated_text and code == detected_source:
                translated_text = source_text
            formatted_translations.append({
                "code": code,
                "name": lang.get("name", code),
                "native": lang.get("native", code),
                "text": translated_text,
            })
            translations_dict[code] = translated_text

        return {
            "source_text": source_text,
            "detected_source": detected_source,
            "detected_source_language": detected_source,
            "translations": translations_dict,
            "translations_list": formatted_translations,
            "provider": "groq",
        }

    def batch_localize(
        self,
        items: list[dict[str, Any]],
        target_language: dict[str, str],
        context: str = "planning",
    ) -> list[dict[str, Any]]:
        """Translate a batch of items (up to 25) into a single target language using Groq."""
        if not items:
            return []

        lang_code = target_language["code"]
        lang_name = target_language.get("name", lang_code)
        lang_native = target_language.get("native", "")

        items_formatted = "\n".join(
            f"ID {item['id']}: {item['text']} (Entity: {item.get('entity', 'item')})"
            for item in items
        )

        system_prompt = (
            "You are an expert multilingual translator specializing in Ethiopian governmental planning "
            "and public administration. Output strict valid JSON only."
        )

        user_prompt = f"""Translate the following list of items into {lang_name} ({lang_native}, code: {lang_code}).
Context: {context}.

Items to translate:
{items_formatted}

Rules:
1. Translate each item accurately into {lang_name}.
2. Preserve official formal administrative terminology.
3. Output strict JSON with a single key "items" as an array of objects:
   {{
     "items": [
       {{ "id": <number>, "translation": "<translated text>" }}
     ]
   }}
"""

        groq_result = self._call_groq_json(system_prompt, user_prompt)
        translated_map = {
            item["id"]: item.get("translation", "")
            for item in groq_result.get("items", [])
            if "id" in item
        }

        results = []
        for item in items:
            item_id = item["id"]
            trans_text = translated_map.get(item_id, "")
            results.append({
                "id": item_id,
                "entity": item.get("entity", ""),
                "field": item.get("field", ""),
                "source_text": item["text"],
                "text": trans_text,
                "translation": trans_text,
                "target_language": lang_code,
            })

        return results


# ============================================================================
# Google Gemini Provider (Commented out in favor of Groq AI)
# ============================================================================
# class GeminiLocalizationService(BaseLocalizationService):
#     """Manages translation requests to the Google Gemini API (fallback)."""
#
#     def __init__(self, api_key: str | None = None, model: str | None = None):
#         self.api_key = api_key or getattr(settings, "GEMINI_API_KEY", "")
#         self.model = model or getattr(settings, "GEMINI_MODEL", "gemini-2.5-flash")
#
#     def is_configured(self) -> bool:
#         return bool(self.api_key and self.api_key.strip())
#
#     def provider_name(self) -> str:
#         return "gemini"
#
#     def _call_gemini_json(self, prompt: str) -> dict[str, Any]:
#         """Send a prompt to Gemini with JSON schema enforcement."""
#         if not self.is_configured():
#             raise ValueError("GEMINI_API_KEY is not configured in backend settings or .env.")
#
#         url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={self.api_key}"
#         payload = {
#             "contents": [{"parts": [{"text": prompt}]}],
#             "generationConfig": {
#                 "responseMimeType": "application/json",
#                 "temperature": 0.1,
#             },
#         }
#         data_bytes = json.dumps(payload).encode("utf-8")
#         req = urllib.request.Request(
#             url,
#             data=data_bytes,
#             headers={"Content-Type": "application/json"},
#             method="POST",
#         )
#         try:
#             with urllib.request.urlopen(req, timeout=20) as response:
#                 body = response.read().decode("utf-8")
#                 result = json.loads(body)
#                 candidates = result.get("candidates") or []
#                 if not candidates:
#                     raise RuntimeError("No translation candidates returned from Gemini.")
#                 part_text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "{}")
#                 return json.loads(part_text)
#         except urllib.error.HTTPError as err:
#             err_body = err.read().decode("utf-8", errors="replace")
#             logger.error("Gemini API HTTP Error %d: %s", err.code, err_body)
#             raise RuntimeError(f"Gemini API error ({err.code}): {err_body}") from err
#         except urllib.error.URLError as err:
#             logger.error("Gemini API Connection Error: %s", err.reason)
#             raise RuntimeError(f"Could not connect to Gemini API: {err.reason}") from err
#
#     def localize_text(
#         self,
#         source_text: str,
#         context: str = "planning",
#         target_languages: list[dict[str, str]] | None = None,
#     ) -> dict[str, Any]:
#         ...
#
#     def batch_localize(
#         self,
#         items: list[dict[str, Any]],
#         target_language: dict[str, str],
#         context: str = "planning",
#     ) -> list[dict[str, Any]]:
#         ...


def get_localization_service() -> BaseLocalizationService:
    """Factory that returns the configured localization provider service."""
    # Gemini provider is commented out; Groq is the active provider
    return GroqLocalizationService()
