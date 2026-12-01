"""Seed the interface key inventory from the frontend's `ui-keys.json`.

The React app collects every English source string it passes to `lab()` /
`translate()` into `src/i18n/ui-keys.json` (`npm run i18n:keys`). This command
mirrors that list into `UiString` rows, so the Languages tab can translate the
interface like any table — in every language, without a code change.

    python manage.py sync_ui_strings
    python manage.py sync_ui_strings --prune
    python manage.py sync_ui_strings ../Planfereact/src/i18n/ui-keys.json
"""

from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from accounts.i18n import save_translation
from accounts.models import Language, Translation, UiString

DEFAULT_PATH = Path(__file__).resolve().parents[4] / "Planfereact" / "src" / "i18n" / "ui-keys.json"


class Command(BaseCommand):
    help = "Create or refresh UiString rows for every key in the frontend inventory."

    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", default=str(DEFAULT_PATH))
        parser.add_argument(
            "--prune",
            action="store_true",
            help="Delete rows whose key is no longer in the inventory.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Overwrite copy that was edited in the workspace with the code copy.",
        )

    def handle(self, *args, **options):
        path = Path(options["path"])
        if not path.exists():
            raise CommandError(
                f"Key file not found: {path}. Run `npm run i18n:keys` in Planfereact first."
            )
        payload = json.loads(path.read_text(encoding="utf-8"))
        entries = payload.get("keys", payload) if isinstance(payload, dict) else payload
        if not isinstance(entries, list):
            raise CommandError(f"{path} does not contain a key list.")

        created = updated = seeded = 0
        seen: set[str] = set()
        for entry in entries:
            if isinstance(entry, dict):
                key = str(entry.get("key") or "").strip()
                context = str(entry.get("context") or "")[:120]
                copy = entry.get("copy") if isinstance(entry.get("copy"), dict) else {}
            else:
                key, context, copy = str(entry or "").strip(), "", {}
            if not key or key in seen:
                continue
            seen.add(key)
            row, was_created = UiString.objects.update_or_create(
                key=key[:255],
                defaults={"context": context},
            )
            if was_created:
                created += 1
            else:
                updated += 1

            # Seed the copy that already exists in code (inline Amharic, the
            # Afaan Oromoo dictionary). Existing rows win unless --force, so a
            # translator's edit is never reverted by a later sync.
            for language, text in copy.items():
                code = str(language or "").strip().lower()
                value = str(text or "").strip()
                if not value or not code or not Language.objects.filter(code=code).exists():
                    continue
                exists = Translation.objects.filter(
                    entity="ui", object_id=row.id, field="text", language=code
                ).exists()
                if exists and not options["force"]:
                    continue
                save_translation(None, "ui", row.id, "text", code, value)
                seeded += 1

        removed = 0
        if options["prune"]:
            removed, _ = UiString.objects.exclude(key__in=seen).delete()

        self.stdout.write(
            self.style.SUCCESS(
                f"{created} created, {updated} updated, {seeded} copy rows seeded, "
                f"{removed} pruned ({len(seen)} keys in {path.name})"
            )
        )
