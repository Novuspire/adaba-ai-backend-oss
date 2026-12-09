"""Staff-curated survivor resources. No AI calls or case/evidence access."""
import asyncio
from io import BytesIO
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from zipfile import ZipFile, BadZipFile
from datetime import timezone
from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile, File, Form
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from includes.services import get_storage_service
from includes.utils.database import get_db
from users.dependencies import get_current_user
from users.authorization import has_role
from resources.models.resource import SurvivorResource
from feedback.router import clean_image

def private_response(response: Response):
    response.headers['Cache-Control']='private, no-store'

router=APIRouter(prefix='/resources',tags=['Survivor resources'],dependencies=[Depends(private_response)])

def manager(user): return has_role(user,'organisation')
def require_manager(user):
    if not manager(user): raise HTTPException(403,'Organization staff access is required.')

class Details(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    title: str=Field(min_length=1,max_length=160)
    description: str=Field(min_length=1,max_length=600)
    kind: Literal['article','document','link']
    status: Literal['draft','published','archived']='draft'
    content: str=Field(default='',max_length=30000)
    url: str=Field(default='',max_length=2000)
    expected_version: int=Field(default=0,ge=0)
    @model_validator(mode='after')
    def valid(self):
        if self.kind=='link':
            parsed=urlsplit(self.url)
            if parsed.scheme not in ('https','http') or not parsed.hostname or parsed.username or parsed.password or any(ord(c)<33 for c in self.url):
                raise ValueError('Enter a complete HTTP or HTTPS link.')
        if self.kind=='article' and self.status=='published' and not self.content:
            raise ValueError('Add the article before publishing.')
        return self

def present(row):
    return dict(id=str(row.id),title=row.title,description=row.description,kind=row.kind,status=row.status,
        content=row.content,url=row.url,has_cover=bool(row.cover),filename=(row.document or {}).get('filename'),
        version=row.version,updated_at=row.last_updated.replace(tzinfo=timezone.utc) if row.last_updated.tzinfo is None else row.last_updated)

async def accessible(db,user,id,edit=False):
    if edit: require_manager(user)
    query=select(SurvivorResource).where(SurvivorResource.id==id,SurvivorResource.organization_key==user.organization_key)
    if not manager(user): query=query.where(SurvivorResource.status=='published')
    if edit: query=query.with_for_update()
    row=await db.scalar(query)
    if not row: raise HTTPException(404,'Resource was not found.')
    return row

@router.get('',summary='Browse published resources, or manage organization resources')
async def listing(manage: bool=False,db=Depends(get_db),user=Depends(get_current_user)):
    if manage: require_manager(user)
    query=select(SurvivorResource).where(SurvivorResource.organization_key==user.organization_key)
    if not manage: query=query.where(SurvivorResource.status=='published')
    rows=(await db.scalars(query.order_by(SurvivorResource.date_added.desc(),SurvivorResource.id).limit(500))).all()
    return [present(row) for row in rows]

@router.get('/{id}')
async def read(id: UUID,db=Depends(get_db),user=Depends(get_current_user)):
    return present(await accessible(db,user,id))

async def file_bytes(upload,limit):
    raw=await upload.read(limit+1)
    if not raw or len(raw)>limit: raise HTTPException(413,'This file is too large or empty.')
    return raw

def document_type(raw,filename):
    suffix=Path(filename).suffix.lower()
    if suffix=='.pdf' and raw.startswith(b'%PDF-'): return 'application/pdf'
    if suffix=='.docx':
        try:
            with ZipFile(BytesIO(raw)) as archive:
                names=archive.namelist()
                if '[Content_Types].xml' in names and 'word/document.xml' in names and not any('vbaproject' in n.lower() for n in names):
                    return 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        except BadZipFile: pass
    raise HTTPException(422,'Choose a PDF or Word (.docx) document.')

async def save(db,user,payload,cover,document,id=None):
    require_manager(user)
    row=await accessible(db,user,id,True) if id else SurvivorResource(id=uuid4(),organization_key=user.organization_key,author_id=user.id,version=0)
    if payload.expected_version != row.version: raise HTTPException(409,'This resource changed. Refresh before saving.')
    if document and payload.kind!='document': raise HTTPException(422,'Select document as the resource type to attach a file.')
    staged=[]; storage=get_storage_service()
    try:
        for name,upload in [('cover',cover),('document',document)]:
            if not upload: continue
            raw=await file_bytes(upload,750000 if name=='cover' else 2000000)
            if name=='cover': raw=await asyncio.to_thread(clean_image,raw); mime='image/png'
            else: mime=document_type(raw,upload.filename or '')
            result=await storage.upload(key=f'resources/{user.organization_key}/{row.id}/{uuid4()}',data=raw,content_type=mime,is_public=False)
            if not result.success: raise HTTPException(503,'File storage is unavailable. Please retry.')
            staged.append((result.storage_key,result.bucket))
            setattr(row,name,dict(key=result.storage_key,bucket=result.bucket,mime=mime,filename=Path(upload.filename or name).name[:150]))
        if payload.kind=='document' and payload.status=='published' and not row.document: raise HTTPException(422,'Attach a document before publishing.')
        for key,value in payload.model_dump(exclude={'expected_version'}).items(): setattr(row,key,value)
        row.version+=1
        db.add(row);await db.flush()
        from system.services.audit import log_audit_event
        await log_audit_event(db,action='update' if id else 'create',resource_type='survivor_resource',resource_id=row.id,actor_id=user.id,actor_email=user.email,description='Survivor resource saved',details={'status':row.status,'version':row.version})
        await db.commit();await db.refresh(row)
        return present(row)
    except Exception:
        await db.rollback()
        for key,bucket in staged:
            try: await storage.delete(key=key,bucket=bucket)
            except Exception: pass
        raise

@router.post('',status_code=201,summary='Create a draft or published survivor resource')
async def create(metadata: str=Form(...),cover: UploadFile|None=File(None),document: UploadFile|None=File(None),db=Depends(get_db),user=Depends(get_current_user)):
    from pydantic import ValidationError
    try: payload=Details.model_validate_json(metadata)
    except ValidationError: raise HTTPException(422,'Check the resource title, description, content and link.') from None
    return await save(db,user,payload,cover,document)

@router.put('/{id}',summary='Edit, publish, unpublish or archive a resource')
async def update(id: UUID,metadata: str=Form(...),cover: UploadFile|None=File(None),document: UploadFile|None=File(None),db=Depends(get_db),user=Depends(get_current_user)):
    from pydantic import ValidationError
    try: payload=Details.model_validate_json(metadata)
    except ValidationError: raise HTTPException(422,'Check the resource title, description, content and link.') from None
    return await save(db,user,payload,cover,document,id)

@router.get('/{id}/files/{kind}',summary='Read an authorized resource cover or download its document')
async def asset(id: UUID,kind: Literal['cover','document'],db=Depends(get_db),user=Depends(get_current_user)):
    row=await accessible(db,user,id)
    file=getattr(row,kind)
    if not file or (kind=='document' and row.kind!='document'): raise HTTPException(404,'File was not found.')
    result=await get_storage_service().download(key=file['key'],bucket=file['bucket'])
    if not result.success or result.content is None: raise HTTPException(503,'File could not be loaded. Retry.')
    from urllib.parse import quote
    return Response(result.content,media_type=file['mime'],headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff',
        'Content-Security-Policy':"default-src 'none'; sandbox",'Content-Disposition': 'inline; filename="cover.png"' if kind=='cover' else "attachment; filename*=UTF-8''"+quote(file['filename'])})
