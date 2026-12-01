"""API endpoints for Groq AI-powered localization."""

from __future__ import annotations

import logging
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.audit import record
from accounts.i18n import save_translation
from accounts.models import Language, Translation
from accounts.services_ai import get_localization_service

logger = logging.getLogger(__name__)

TRANSLATABLE_ENTITIES = {
    "subcity": ("name",),
    "cluster": ("name",),
    "office": ("name",),
    "goal": ("title", "goal"),
    "action": ("title", "action"),
    "role": ("name",),
    "unit": ("label",),
    "month": ("name",),
    "ui": ("text",),
}


class LocalizeTextView(APIView):
    """Translate a source text into all active workspace languages using Groq AI."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        text = str(request.data.get("text") or "").strip()
        if not text:
            return Response(
                {"detail": "Source text is required for localization.", "code": "TEXT_REQUIRED"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        context = str(request.data.get("context") or "government planning and administration").strip()
        entity = str(request.data.get("entity") or "").strip().lower()
        requested_targets = request.data.get("target_languages")

        active_languages = Language.objects.filter(is_active=True).order_by("sort_order", "code")
        if requested_targets and isinstance(requested_targets, list):
            target_codes = set(str(c).strip().lower() for c in requested_targets)
            target_languages = [
                {"code": lang.code, "name": lang.name, "native": lang.native_name}
                for lang in active_languages
                if lang.code in target_codes
            ]
        else:
            target_languages = [
                {"code": lang.code, "name": lang.name, "native": lang.native_name}
                for lang in active_languages
            ]

        service = get_localization_service()
        if not service.is_configured():
            provider = service.provider_name().upper()
            return Response(
                {
                    "error": f"{provider}_NOT_CONFIGURED",
                    "detail": f"{provider} API key is not configured on the server. Please set {provider}_API_KEY in your backendSaas/.env file.",
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            result = service.localize_text(
                source_text=text,
                context=f"Entity: {entity}. {context}",
                target_languages=target_languages,
            )
            return Response(result, status=status.HTTP_200_OK)
        except Exception as exc:
            logger.exception("AI localization failed: %s", exc)
            return Response(
                {"error": "AI_LOCALIZATION_FAILED", "detail": str(exc)},
                status=status.HTTP_502_BAD_GATEWAY,
            )


class BatchLocalizeView(APIView):
    """Translate a batch of untranslated items into a target language for LanguageSettings."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        items = request.data.get("items")
        if not items or not isinstance(items, list):
            return Response(
                {"detail": "A list of items to translate is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        target_code = str(request.data.get("target_language") or "").strip().lower()
        target_lang = Language.objects.filter(code=target_code, is_active=True).first()
        if not target_lang:
            return Response(
                {"detail": f"Target language '{target_code}' is not active or does not exist."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        context = str(request.data.get("context") or "Ethiopian government regional planning").strip()

        service = get_localization_service()
        if not service.is_configured():
            provider = service.provider_name().upper()
            return Response(
                {
                    "error": f"{provider}_NOT_CONFIGURED",
                    "detail": f"{provider} API key is not configured on the server. Please set {provider}_API_KEY in your backendSaas/.env file.",
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            batch_result = service.batch_localize(
                items=items[:25],
                target_language={"code": target_lang.code, "name": target_lang.name, "native": target_lang.native_name},
                context=context,
            )
            return Response({"items": batch_result}, status=status.HTTP_200_OK)
        except Exception as exc:
            logger.exception("Batch AI localization failed: %s", exc)
            return Response(
                {"error": "AI_LOCALIZATION_FAILED", "detail": str(exc)},
                status=status.HTTP_502_BAD_GATEWAY,
            )


class ApplyTranslationsView(APIView):
    """Save approved translations into the Translation model table."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        translations_list = request.data.get("translations")
        if not translations_list or not isinstance(translations_list, list):
            return Response(
                {"detail": "List of approved translations is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        saved_count = 0
        tenant_id = getattr(request.user, "tenant_id", None)

        for item in translations_list:
            if not isinstance(item, dict):
                continue
            entity = str(item.get("entity") or "").strip().lower()
            field = str(item.get("field") or "").strip().lower()
            lang = str(item.get("language") or "").strip().lower()
            text = str(item.get("text") or "").strip()[:255]

            try:
                object_id = int(item.get("object_id"))
            except (TypeError, ValueError):
                continue

            # Map aliases like 'goal' -> 'title', 'action' -> 'title'
            if entity in ("goal", "action") and field in ("goal", "action"):
                field = "title"

            if entity not in TRANSLATABLE_ENTITIES or field not in TRANSLATABLE_ENTITIES[entity]:
                continue

            save_translation(tenant_id, entity, object_id, field, lang, text)
            saved_count += 1

        record(
            user=request.user,
            action="UPDATE",
            resource="ROLE_PERMISSION",
            entity_id=f"translations-batch-{saved_count}",
            payload={"action": "ai_localize_batch", "applied_count": saved_count},
        )

        return Response({"applied": saved_count, "status": "ok"}, status=status.HTTP_200_OK)
