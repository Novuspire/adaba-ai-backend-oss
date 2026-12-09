from starlette.responses import JSONResponse
from starlette.exceptions import HTTPException

class ResourceBodyLimitMiddleware:
    def __init__(self,app): self.app=app
    async def __call__(self,scope,receive,send):
        if scope['type']!='http' or not (scope.get('path','')=='/resources' or scope.get('path','').startswith('/resources/')) or scope.get('method') not in ('POST','PUT'):
            return await self.app(scope,receive,send)
        limit=3000000; total=0
        try: declared=int(dict(scope.get('headers',[])).get(b'content-length',b'0'))
        except ValueError: declared=limit+1
        if declared>limit: return await JSONResponse({'detail':'Resource files exceed the 3 MB limit.'},status_code=413)(scope,receive,send)
        async def bounded():
            nonlocal total
            message=await receive()
            if message['type']=='http.request':
                total+=len(message.get('body',b''))
                if total>limit: raise HTTPException(413,'Resource files exceed the 3 MB limit.')
            return message
        await self.app(scope,bounded,send)
