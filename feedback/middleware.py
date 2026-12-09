"""Bound feedback request bodies before multipart parsing can spool large files."""
from starlette.responses import JSONResponse
from starlette.exceptions import HTTPException


class FeedbackBodyLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get('path', '')
        if scope['type'] != 'http' or not (path == '/feedback' or path.startswith('/feedback/')) or scope.get('method') not in {'POST', 'PATCH'}:
            return await self.app(scope, receive, send)
        limit = 4 * 1024 * 1024 + 64 * 1024 if path.rstrip('/') == '/feedback' else 32 * 1024
        headers = dict(scope.get('headers', []))
        try:
            declared = int(headers.get(b'content-length', b'0'))
        except ValueError:
            return await JSONResponse({'detail':'Invalid request size.'}, status_code=400)(scope, receive, send)
        if declared > limit:
            return await JSONResponse({'detail':'Feedback attachments are too large.'}, status_code=413)(scope, receive, send)
        total = 0

        async def bounded_receive():
            nonlocal total
            message = await receive()
            if message['type'] == 'http.request':
                total += len(message.get('body', b''))
                if total > limit:
                    raise HTTPException(413, 'Feedback attachments are too large.')
            return message

        await self.app(scope, bounded_receive, send)
