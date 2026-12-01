"""Language rows and per-table translations.

The workspace keeps two kinds of copy apart:

* static interface text lives in the frontend dictionary (`lib/i18n.ts`),
* data that belongs to a row (a cluster name, a goal title, a role name) lives
  in the generic `Translation` table, keyed by `entity` + `object_id` + `field`.

Adding a language is therefore a `Language` row plus translations; no code
change and no new column per language.
"""

from __future__ import annotations

from .models import Language, Translation, UiString

DEFAULT_LANGUAGE = "am"


def language_payload(include_inactive: bool = False) -> list[dict]:
    """Languages in switcher order; the manager screen asks for inactive ones too."""

    rows = Language.objects.all() if include_inactive else Language.objects.filter(is_active=True)
    return [
        {
            "code": language.code,
            "name": language.name,
            "native": language.native_name,
            "is_default": language.is_default,
            "is_active": language.is_active,
        }
        for language in rows
    ]


def default_language() -> str:
    language = (
        Language.objects.filter(is_active=True, is_default=True).first()
        or Language.objects.filter(is_active=True).first()
    )
    return language.code if language else DEFAULT_LANGUAGE


def resolve_language(code: object) -> str:
    """Turn a user-supplied code into an active language, or the default."""

    text = str(code or "").strip()
    if text and Language.objects.filter(code=text, is_active=True).exists():
        return text
    return default_language()


def request_language(request) -> str:
    params = getattr(request, "query_params", None) or {}
    code = params.get("lang")
    if not code and hasattr(request, "data"):
        code = request.data.get("lang")
    return resolve_language(code)


def translation_map(entity: str, language: str) -> dict[int, dict[str, str]]:
    """`object_id -> {field: text}` for one table in one language."""

    rows = Translation.objects.filter(entity=entity, language=language)
    result: dict[int, dict[str, str]] = {}
    for row in rows:
        result.setdefault(row.object_id, {})[row.field] = row.text
    return result


def translations_by_language(entity: str) -> dict[int, dict[str, dict[str, str]]]:
    """`object_id -> {language: {field: text}}`, for payloads that ship all copy."""

    result: dict[int, dict[str, dict[str, str]]] = {}
    for row in Translation.objects.filter(entity=entity):
        result.setdefault(row.object_id, {}).setdefault(row.language, {})[row.field] = row.text
    return result


def save_translation(tenant_id: int | None, entity: str, object_id: int, field: str, language: str, text: str) -> None:
    """Insert or update one translated field. Blank text removes the row."""

    text = (text or "").strip()
    lookup = {"entity": entity, "object_id": object_id, "field": field, "language": language}
    if not text:
        Translation.objects.filter(**lookup).delete()
        return
    Translation.objects.update_or_create(defaults={"text": text[:255], "tenant_id": tenant_id}, **lookup)


def interface_copy() -> dict[str, dict[str, str]]:
    """`english key -> {language: text}` for every interface label.

    The shell ships this with the bootstrap payload; `translate()` on the
    frontend prefers it over the inline dictionary and the English original.
    """

    keys = dict(UiString.objects.values_list("id", "key"))
    result: dict[str, dict[str, str]] = {}
    for row in Translation.objects.filter(entity="ui"):
        key = keys.get(row.object_id)
        if key:
            result.setdefault(key, {})[row.language] = row.text
    return result
