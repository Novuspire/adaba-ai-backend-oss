"""Keep the existing account-deletion flow compatible with private feedback."""
import logging
from sqlalchemy import delete, select, update
from feedback.models.tickets import FeedbackTicket, FeedbackEntry, FeedbackScreenshot
from includes.services import get_storage_service

logger = logging.getLogger(__name__)


async def delete_user_feedback(db, user_id):
    owned = select(FeedbackTicket.id).where(FeedbackTicket.reporter_id == user_id)
    images = (await db.scalars(select(FeedbackScreenshot).where(FeedbackScreenshot.ticket_id.in_(owned)))).all()
    if images:
        storage = get_storage_service()
        for image in images:
            try:
                result = await storage.delete(key=image.storage_key, bucket=image.bucket)
                if not result.success:
                    logger.warning('Feedback screenshot cleanup needs retry: %s', image.id)
            except Exception:
                # Match the existing best-effort case-media deletion policy.
                logger.exception('Feedback screenshot cleanup failed: %s', image.id)
    await db.execute(delete(FeedbackEntry).where(FeedbackEntry.ticket_id.in_(owned)))
    await db.execute(delete(FeedbackEntry).where(FeedbackEntry.author_id == user_id))
    await db.execute(delete(FeedbackScreenshot).where(FeedbackScreenshot.ticket_id.in_(owned)))
    await db.execute(delete(FeedbackTicket).where(FeedbackTicket.reporter_id == user_id))
    await db.execute(update(FeedbackTicket).where(FeedbackTicket.assignee_id == user_id).values(assignee_id=None))
    await db.flush()
