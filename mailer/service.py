"""Case email delivery using the existing worker; ambiguous sends are not repeated."""
import asyncio
from datetime import datetime, timezone, timedelta
from html import escape
from sqlalchemy import select
from configs.email import email_settings, EmailProvider
from configs.app import app_settings
from configs.triage import get_triage_settings
from includes.services.messaging.email import get_email_service
from includes.services.messaging.email.renderer import render_email
from mailer.models.delivery import EmailDelivery
from users.models.users import User
from cases.models.cases import Case
from workspace.models.preferences import WorkspacePreference
from triage.wake import wake_worker

WEST_AFRICA_TIME = timezone(timedelta(hours=1), 'WAT')


def now(): return datetime.now(timezone.utc)


def staff_intake_email(kind: str, case_no: str, url: str, submitted_at: datetime | None) -> dict[str, str]:
    urgent = kind == 'urgent_safety'
    heading = 'Urgent safety concern on an abuse report' if urgent else 'New abuse report for review'
    body = (
        'A survivor flagged an urgent safety concern. Please review the report and check their safe-contact preferences before reaching out.'
        if urgent else
        'A survivor submitted an abuse report. Sign in to review it in the Cases dashboard and decide the next steps.'
    )
    action = 'Review safety concern' if urgent else 'Review abuse report'
    submitted_label = None
    if submitted_at is not None:
        if submitted_at.tzinfo is None:
            submitted_at = submitted_at.replace(tzinfo=timezone.utc)
        local_submission = submitted_at.astimezone(WEST_AFRICA_TIME)
        local_time = local_submission.strftime('%I:%M %p %Z').lstrip('0')
        submitted_label = f'{local_submission.day} {local_submission:%b %Y}, {local_time}'
    details = f'Case reference: {case_no}'
    if submitted_label:
        details += f'\nReport submitted: {submitted_label}'
    return {
        'subject': f'{email_settings.brand_name} - {heading}',
        'text': f'{heading}\n\n{body}\n\n{details}\n\n{action}: {url}',
        'html': render_email('staff_intake.html', {
            'heading': heading, 'body': body, 'action': action, 'case_no': case_no, 'url': url,
            'submitted_label': submitted_label,
        }, template_dir='mailer/templates'),
    }


async def enqueue(db, case, recipient_id, kind, key, message_id=None):
    if not recipient_id: return
    if await db.scalar(select(EmailDelivery.id).where(EmailDelivery.event_key==key)): return
    if message_id:
        recent = await db.scalar(select(EmailDelivery).where(
            EmailDelivery.case_id==case.id, EmailDelivery.recipient_id==recipient_id,
            EmailDelivery.message_id.is_not(None),
            EmailDelivery.status.in_(['queued', 'sent', 'unconfirmed']),
            EmailDelivery.available_at >= now() - timedelta(minutes=10)
        ).order_by(EmailDelivery.available_at.desc()).limit(1).with_for_update())
        if recent and recent.assignment_revision==case.assignment_revision:
            if recent.status=='queued':
                recent.message_id=message_id
                recent.kind=kind
            return
    db.add(EmailDelivery(event_key=key, case_id=case.id, recipient_id=recipient_id,
        kind=kind, assignment_revision=case.assignment_revision, message_id=message_id,
        status='queued', available_at=now()))

async def enqueue_feedback(db, ticket, key):
    if await db.scalar(select(EmailDelivery.id).where(EmailDelivery.event_key==key)): return
    db.add(EmailDelivery(event_key=key, recipient_id=ticket.reporter_id,
        ticket_id=ticket.id, kind='feedback', status='queued', available_at=now()))

async def wake():
    if email_settings.case_notifications_enabled:
        await asyncio.to_thread(wake_worker, get_triage_settings(), {'email_only': True})

async def drain(session_factory, remaining=lambda: 300):
    if not email_settings.case_notifications_enabled or email_settings.provider == EmailProvider.CONSOLE:
        return
    # Only references are persisted. Resolve recipient and authorization afresh at delivery.
    while remaining() > 20:
        async with session_factory() as db:
            job = await db.scalar(select(EmailDelivery).where(EmailDelivery.status=='queued',
                EmailDelivery.available_at <= now()).order_by(EmailDelivery.available_at, EmailDelivery.id)
                .with_for_update(skip_locked=True).limit(1))
            if not job: return
            case = await db.get(Case, job.case_id) if job.case_id else None
            from feedback.models.tickets import FeedbackTicket
            ticket = await db.get(FeedbackTicket, job.ticket_id) if job.ticket_id else None
            recipient = await db.get(User, job.recipient_id)
            pref = await db.scalar(select(WorkspacePreference).where(WorkspacePreference.user_id==job.recipient_id))
            category = 'feedback' if job.ticket_id else 'messages' if job.message_id else 'cases'
            allowed = recipient is not None and case is not None
            if allowed:
                allowed = (recipient.id==case.user_id or
                    (recipient.role=='lawyer' and recipient.organization_key==case.organization_key and recipient.id==case.assigned_lawyer_id and case.lawyer_sharing_allowed) or
                    (job.kind in ('incoming','urgent_safety') and recipient.role=='organisation' and recipient.organization_key==case.organization_key))
                if job.kind == 'urgent_safety' and recipient.role == 'lawyer':
                    allowed = allowed and job.assignment_revision == case.assignment_revision
                if job.kind == 'urgent_safety':
                    allowed = allowed and case.status not in ('draft', 'closed') and (case.survivor_intake or {}).get('immediate_concern') == 'yes'
                if job.kind == 'waiting':
                    from mailer.checkins import eligible, CheckinSettings
                    allowed = allowed and eligible(case) and CheckinSettings().unassigned_case_checkin_hours > 0
                if job.kind.startswith('assigned') or job.message_id:
                    allowed = allowed and job.assignment_revision==case.assignment_revision and case.lawyer_sharing_allowed
                if pref and pref.notifications.get(category) is False: allowed=False
                if recipient.id == case.user_id:
                    from cases.intake import case_email_allowed
                    allowed = allowed and case_email_allowed(case)
            if job.ticket_id:
                allowed = recipient is not None and ticket is not None and ticket.reporter_id==recipient.id
                if pref and pref.notifications.get('feedback') is False: allowed=False
            if allowed and job.message_id:
                from messaging.models.message import Message
                from messaging.models.conversation import ConversationParticipant
                message=await db.get(Message,job.message_id)
                participant=await db.scalar(select(ConversationParticipant).where(
                    ConversationParticipant.conversation_id==message.conversation_id,
                    ConversationParticipant.user_id==recipient.id)) if message else None
                def aware(d): return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d
                if not message or not participant or (participant.last_read_at and aware(participant.last_read_at)>=aware(message.date_added)):
                    allowed=False
            if not allowed:
                job.status='suppressed';await db.commit();continue
            lawyer = await db.get(User, case.assigned_lawyer_id) if case and case.assigned_lawyer_id else None
            if job.kind=='assigned_survivor':
                name=' '.join(filter(None,[lawyer.first_name,lawyer.last_name])) if lawyer else ''
                body=f'{name or "A legal advisor"} has been assigned to your case. You can contact your legal advisor in the Messages tab.'
            else:
                body={'assigned_lawyer':'A case has been assigned to you. Sign in to review it.',
                    'waiting':'There is an update about your report. Sign in to view its progress.',
                    'submitted':'Your report has been submitted. The organization will review it and arrange the next steps.',
                    'urgent_safety':'An urgent safety concern requires human review. Sign in to review the case and safe-contact instructions.',
                    'message':'You have an unread message. Sign in to read and respond.',
                    'feedback':'There is a reply to your feedback. Sign in to read it.',
                    'documents':'Case preparation documents are ready for review in the Documents tab.',
                    'status':'Your case has a new progress update. Sign in to review it.',
                    'clarification':'Your legal advisor has requested clarification. Sign in to read and respond.'}.get(job.kind,'There is an update to your case. Sign in to review it.')
            root='survivor' if recipient.role=='survivor' else 'legal' if recipient.role=='lawyer' else 'organisation'
            if case and recipient.id==case.user_id: root='survivor'
            path=(f'/survivor/cases/{case.id}' if root=='survivor' else f'/{root}/cases?case={case.id}') if case else ''
            if ticket: path=f'/{ticket.dashboard if ticket.dashboard != "lawyer" else "legal"}/feedback?ticket={ticket.id}'
            if job.message_id or job.kind=='assigned_survivor': path+=('?tab=messages' if root=='survivor' else '&tab=messages')
            if case and recipient.id == case.user_id:
                # Neutral notices never disclose abuse, case stage, lawyer identity or case identifiers.
                body = 'There is an update in your account. Sign in when it is safe for you.'
                path = '/survivor/dashboard'
            url=app_settings.frontend_url.rstrip('/')+path
            if case and root == 'organisation' and job.kind in ('incoming', 'urgent_safety'):
                message = staff_intake_email(job.kind, case.case_no, url, case.submitted_at)
            else:
                message = {
                    'subject': 'Justice Intake — Account update',
                    'text': body+'\n\nOpen Justice Intake: '+url,
                    'html': f'<p>{escape(body)}</p><p><a href="{escape(url, quote=True)}">Open Justice Intake</a></p>',
                }
            # Commit before the network call: a crash or timeout must never repeat sensitive notifications.
            job.status='unconfirmed';await db.commit()
            service=get_email_service()
            try:
                result=await service.send_simple(to=recipient.email, reply_to=email_settings.reply_to, **message)
                job.status='sent' if result.success else 'failed'
                job.provider_id=result.message_id
            except Exception:
                # No provider exception/body is logged: it may contain personal information.
                job.status='unconfirmed'
            finally:
                await service.close()
            await db.commit()
