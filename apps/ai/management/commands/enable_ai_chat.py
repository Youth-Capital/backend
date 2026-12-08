"""Switch the assistant from rule-based answers to a hosted model.

    ANTHROPIC_API_KEY=sk-ant-...               # in the environment or .env
    python manage.py enable_ai_chat

The key alone is enough for the defaults; this command is for choosing another
model or limits, and `--disable` is how to keep the key and not use it.

The key itself is never stored here — only the *name* of the environment
variable to read it from. A key in the database is a key in every backup.
"""

import os

from django.core.management.base import BaseCommand

from ...backends import (
    DEFAULT_KEY_ENV,
    DEFAULT_MODEL,
    DEFAULT_TIMEOUT,
    MIN_OUTPUT_TOKENS,
)
from ...models import AIProvider, AIProviderConfig


class Command(BaseCommand):
    help = "Activate the Anthropic chat backend (or fall back to rule-based)."

    def add_arguments(self, parser):
        parser.add_argument("--model", default=DEFAULT_MODEL)
        parser.add_argument("--env", default=DEFAULT_KEY_ENV, help="Env var holding the key.")
        parser.add_argument("--max-tokens", type=int, default=MIN_OUTPUT_TOKENS)
        parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
        parser.add_argument(
            "--disable",
            action="store_true",
            help="Go back to rule-based answers.",
        )

    def handle(self, *args, **options):
        if options["disable"]:
            AIProviderConfig.objects.update(is_active=False)
            # Recorded as a choice, or a key in the environment would switch
            # the model straight back on.
            AIProviderConfig.objects.update_or_create(
                name="rule-based",
                defaults={"provider": AIProvider.RULE_BASED, "is_active": True},
            )
            self.stdout.write(self.style.SUCCESS("Assistant is rule-based again."))
            return

        env_name = options["env"]
        if not os.environ.get(env_name):
            self.stdout.write(
                self.style.WARNING(
                    f"{env_name} is not set in this process.\n"
                    "The provider will be configured, but every request will fall "
                    "back to the rule-based answer until the key is present."
                )
            )

        # Before the new one is switched on: the database allows one active row.
        AIProviderConfig.objects.update(is_active=False)
        config, _ = AIProviderConfig.objects.update_or_create(
            name="anthropic-chat",
            defaults={
                "provider": AIProvider.ANTHROPIC,
                "model": options["model"],
                "api_key_env_name": env_name,
                "max_tokens": options["max_tokens"],
                "timeout_seconds": options["timeout"],
                "is_active": True,
            },
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Assistant now uses {config.model} via {env_name}.\n"
                "Facts about a person are still read from the database; the model "
                "explains them and answers open questions."
            )
        )
