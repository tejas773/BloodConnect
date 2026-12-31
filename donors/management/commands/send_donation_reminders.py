from django.core.management.base import BaseCommand

from donors.notifications import send_upcoming_donation_reminders


class Command(BaseCommand):
    help = 'Send duplicate-safe informational donation reminders to eligible opted-in donors.'

    def handle(self, *args, **options):
        stats = send_upcoming_donation_reminders()
        self.stdout.write(
            self.style.SUCCESS(
                f'Checked {stats["checked_count"]} donor(s); '
                f'created {stats["notifications_created"]} notification(s); '
                f'sent {stats["emails_sent"]} email(s).'
            )
        )
