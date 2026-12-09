from uuid import UUID
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from sqlalchemy import select
from tests.test_library_uploads import LibraryUploadTests, SETTINGS
from library.models.references import LegalReference, LegalReferenceEvent
from library.models.uploads import LibraryUpload
from library.metadata import provider_metadata, search_filters
from library.triage_sources import CatalogSource, active_sources
from library.provider_documents import ProviderDocument, ProviderDocumentsPage, name_library_documents
from configs.triage import TriageSettings
from triage.cfa_engine import CfaAssessmentEngine
from cases.assessment import AssessmentContext

DETAILS = {'source_title':'SAMPLE fictional reference','jurisdiction':'TEST','issue_types':['Harassment', 'Privacy'],
    'source_version':'TEST-v1','provision':'Article 7','source_type':'law','fictional':True}

class ReferenceCatalogTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await LibraryUploadTests.asyncSetUp(self)
    asyncTearDown = LibraryUploadTests.asyncTearDown
    auth = LibraryUploadTests.auth
    start = LibraryUploadTests.start

    async def prepare(self, **changes):
        started = await self.start(details={**DETAILS, **changes})
        self.assertEqual(started.status_code,201,started.text)
        self.id = self.payload['request_id']
        async with self.sessions() as db:
            row = await db.get(LegalReference,UUID(self.id))
            row.provider_metadata = provider_metadata(row)
            row.provider_file_id = 'provider-file'
            job = await db.get(LibraryUpload,UUID(self.id));job.status='accepted'
            await db.commit()
            self.metadata = provider_metadata(row)

    def hit(self, **metadata):
        return {'file_id':'chunk-file','content':[{'type':'text','text':'Article 7. Fictional repeated unwanted contact.'}],
            'attributes':{**self.metadata, **metadata}}

    async def test_provider_inventory_requires_staff_in_the_configured_organization(self):
        path = '/library/references/provider-documents'
        page = ProviderDocumentsPage.model_validate({
            'documents': [{'document_id': 'legacy-01', 'name': 'Sample law.pdf', 'size_bytes': 1024}],
            'next_cursor': 'next-page',
        })
        with patch('library.catalog.list_provider_documents', new=AsyncMock(return_value=page)) as provider:
            for actor in (self.owner, self.other, self.lawyer):
                denied = await self.client.get(path, headers=self.auth(actor))
                self.assertEqual(denied.status_code, 403)
            provider.assert_not_awaited()
            result = await self.client.get(path, headers=self.auth(self.staff), params={'cursor': 'prior-page', 'limit': 25})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json(), {
                'documents': [{
                    **page.documents[0].model_dump(), 'display_title': None, 'use_for_triage': None,
                    'source_details': None, 'jurisdiction_override': None,
                }],
                'next_cursor': 'next-page',
            })
            self.assertEqual(result.headers['cache-control'], 'private, no-store')
            provider.assert_awaited_once_with(SETTINGS, cursor='prior-page', limit=25)

    async def test_inventory_uses_saved_title_then_verified_legacy_title(self):
        await self.prepare(source_title='Local reference title')
        async with self.sessions() as db:
            row = await db.get(LegalReference, UUID(self.id))
            row.provider_file_id = 'knowledge-bases/test-team/recorded.pdf'
            await db.commit()
        page = ProviderDocumentsPage.model_validate({
            'documents': [
                {'document_id': name, 'name': name, 'size_bytes': 1024}
                for name in ('recorded.pdf', 'older.txt', 'unknown.pdf')
            ],
        })
        settings = SETTINGS.model_copy(update={'legacy_document_titles': {
            SETTINGS.private_store_id: {'recorded.pdf': 'Old title', 'older.txt': 'Earlier reference'},
            'another-store': {'unknown.pdf': 'Wrong library'},
        }})
        async with self.sessions() as db:
            result = await name_library_documents(db, settings, page)
        self.assertEqual(
            [document.display_title for document in result.documents],
            ['Local reference title', 'Earlier reference', None],
        )

    async def test_staff_edit_only_title_without_changing_legal_metadata(self):
        await self.prepare()
        file = ProviderDocument(document_id='sample-id', name='unknown.pdf', size_bytes=1024)
        url = '/library/references/provider-documents'
        params = {'document_id': file.document_id}
        details = {'display_title': 'Updated title'}
        with patch('library.provider_documents.find_provider_document', new=AsyncMock(return_value=file)) as find:
            self.assertEqual((await self.client.patch(url, params=params, json=details, headers=self.auth(self.other))).status_code, 403)
            denied = await self.client.patch(
                url, params=params, json={**details, 'original_url': 'https://example.com/sample.pdf'},
                headers=self.auth(self.staff),
            )
            self.assertEqual(denied.status_code, 422)
            find.assert_not_awaited()
            saved = await self.client.patch(url, params=params, json=details, headers=self.auth(self.staff))
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json(), {
            **file.model_dump(), **details, 'use_for_triage': None,
            'source_details': None, 'jurisdiction_override': None,
        })
        with patch('library.catalog.list_provider_documents', new=AsyncMock(return_value=ProviderDocumentsPage(documents=[file]))):
            inventory = await self.client.get(url, headers=self.auth(self.staff))
        self.assertEqual(inventory.json()['documents'], [saved.json()])
        async with self.sessions() as db:
            row = await db.get(LegalReference, UUID(self.id))
            self.assertEqual(row.details, DETAILS)
        with patch('library.provider_documents.find_provider_document', new=AsyncMock(return_value=file)):
            toggle = await self.client.patch(
                url, params=params, json={'use_for_triage': True}, headers=self.auth(self.staff),
            )
        self.assertEqual(toggle.status_code, 409)

    def triage_settings(self, **updates):
        return TriageSettings(_env_file=None, organization_key='default',
            cfa_private_knowledge_base_id=SETTINGS.private_store_id, allow_fictional_sources=True,
            library_id='private', library_version='v1').model_copy(update=updates)

    async def test_staff_upload_is_active_by_default_and_can_be_paused_or_resumed(self):
        await self.prepare()
        file = ProviderDocument(document_id='sample-file', name='provider-file', size_bytes=1024)
        url = '/library/references/provider-documents'
        params = {'document_id': file.document_id}
        settings = self.triage_settings()
        async with self.sessions() as db:
            row = await db.get(LegalReference, UUID(self.id))
            self.assertTrue(row.use_for_triage)
            self.assertEqual(row.review_status, 'draft')
            self.assertFalse(await active_sources(db, settings, []))
            self.assertFalse(await active_sources(db, settings, ['OTHER']))
            self.assertFalse(await active_sources(db, self.triage_settings(allow_fictional_sources=False), ['TEST']))
            active = await active_sources(db, settings, ['TEST'])
        self.assertEqual(active, {self.metadata['reference_key']: CatalogSource('TEST', self.metadata)})
        engine = CfaAssessmentEngine(settings, catalog_sources=active)
        context = AssessmentContext(library_id='private', library_version='v1', jurisdictions=['TEST'],
            jurisdiction_status='confirmed', report_language='en', output_language='en')
        with patch.object(engine, '_post', return_value={'data': [
            self.hit(), self.hit(jurisdiction='OTHER'), self.hit(issue_0='stale'),
            self.hit(reference_key=self.id+':r2'), self.hit(organization_key='another'),
        ]}) as provider:
            citations = engine.retrieve({'story':'Fictional report'}, context)
            self.assertEqual(list(citations.values()), ['Article 7. Fictional repeated unwanted contact.'])
            self.assertIn(self.metadata['reference_key'], str(provider.call_args.args[1]['filters']))
        with patch('library.provider_documents.find_provider_document', new=AsyncMock(return_value=file)) as find:
            denied = await self.client.patch(url, params=params, json={'use_for_triage': False}, headers=self.auth(self.lawyer))
            self.assertEqual(denied.status_code, 403)
            find.assert_not_awaited()
            paused = await self.client.patch(url, params=params, json={'use_for_triage': False}, headers=self.auth(self.staff))
            self.assertEqual(paused.status_code, 200, paused.text)
            self.assertFalse(paused.json()['use_for_triage'])
            async with self.sessions() as db:
                self.assertFalse(await active_sources(db, settings, ['TEST']))
            with patch('library.catalog.list_provider_documents', new=AsyncMock(
                return_value=ProviderDocumentsPage(documents=[file]),
            )):
                inventory = await self.client.get(url, headers=self.auth(self.staff))
            self.assertEqual(inventory.json()['documents'], [paused.json()])
            restored = await self.client.patch(url, params=params, json={'use_for_triage': True}, headers=self.auth(self.staff))
            self.assertTrue(restored.json()['use_for_triage'])
            async with self.sessions() as db:
                self.assertEqual(await active_sources(db, settings, ['TEST']), active)

    async def test_default_jurisdiction_is_scoped_and_does_not_relabel_existing_files(self):
        await self.prepare()
        path = '/library/references/settings'
        staff = self.auth(self.staff)
        self.assertEqual((await self.client.get(path, headers=staff)).json(), {'default_jurisdiction': None})
        payload = {'default_jurisdiction': '  Nigeria  '}
        for actor in (self.owner, self.lawyer, self.other):
            denied = await self.client.patch(path, json=payload, headers=self.auth(actor))
            self.assertEqual(denied.status_code, 403)
        saved = await self.client.patch(path, json=payload, headers=staff)
        self.assertEqual(saved.json(), {'default_jurisdiction': 'Nigeria'})
        self.assertEqual((await self.client.get(path, headers=staff)).json(), saved.json())
        async with self.sessions() as db:
            row = await db.get(LegalReference, UUID(self.id))
            self.assertEqual(row.details['jurisdiction'], 'TEST')
            self.assertIsNone(row.jurisdiction_override)

    async def test_per_file_override_changes_triage_scope_and_keeps_version_and_indexed_labels(self):
        await self.prepare()
        document = ProviderDocument(document_id='sample-file', name='provider-file', size_bytes=1024)
        url = '/library/references/provider-documents'
        params = {'document_id': document.document_id}
        settings = self.triage_settings()
        staff = self.auth(self.staff)
        regional = 'Nigeria · Lagos State'
        with patch('library.provider_documents.find_provider_document', new=AsyncMock(return_value=document)):
            saved = await self.client.patch(url, params=params, json={'jurisdiction_override': regional}, headers=staff)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()['jurisdiction_override'], regional)
            self.assertEqual(saved.json()['source_details'], DETAILS)
            async with self.sessions() as db:
                self.assertFalse(await active_sources(db, settings, ['TEST']))
                sources = await active_sources(db, settings, [regional])
            self.assertEqual(sources, {self.metadata['reference_key']: CatalogSource(regional, self.metadata)})
            engine = CfaAssessmentEngine(settings, catalog_sources=sources)
            context = AssessmentContext(library_id='private', library_version='v1', jurisdictions=[regional],
                jurisdiction_status='confirmed', report_language='en', output_language='en')
            with patch.object(engine, '_post', return_value={'data': [
                self.hit(), self.hit(jurisdiction=regional, issue_0='wrong'),
            ]}):
                self.assertEqual(len(engine.retrieve({'story': 'Fictional report'}, context)), 1)
            cleared = await self.client.patch(url, params=params, json={'jurisdiction_override': None}, headers=staff)
            self.assertIsNone(cleared.json()['jurisdiction_override'])
            async with self.sessions() as db:
                self.assertTrue(await active_sources(db, settings, ['TEST']))

    async def test_unconfirmed_or_stale_catalogue_record_does_not_enter_triage(self):
        await self.prepare()
        settings = self.triage_settings()
        async with self.sessions() as db:
            upload = await db.get(LibraryUpload, UUID(self.id))
            upload.status = 'unconfirmed'
            await db.commit()
            self.assertFalse(await active_sources(db, settings, ['TEST']))
            upload.status = 'accepted'
            row = await db.get(LegalReference, UUID(self.id))
            row.revision += 1
            await db.commit()
            self.assertFalse(await active_sources(db, settings, ['TEST']))

    async def test_unconfirmed_inventory_file_shows_its_labels_without_enabling_triage(self):
        await self.prepare(jurisdiction='Nigeria', source_version='2023 edition')
        async with self.sessions() as db:
            upload = await db.get(LibraryUpload, UUID(self.id))
            upload.status = 'unconfirmed'
            await db.commit()
            file = ProviderDocument(document_id='sample-id', name='provider-file', size_bytes=1024)
            inventory = await name_library_documents(db, SETTINGS, ProviderDocumentsPage(documents=[file]))
            document = inventory.documents[0]
            self.assertEqual(document.source_details.jurisdiction, 'Nigeria')
            self.assertEqual(document.source_details.source_version, '2023 edition')
            self.assertIsNone(document.use_for_triage)
        with patch('library.provider_documents.find_provider_document', new=AsyncMock(return_value=file)):
            path = '/library/references/provider-documents'
            result = await self.client.patch(path,
                params={'document_id': file.document_id}, json={'use_for_triage': True}, headers=self.auth(self.staff))
            self.assertEqual(result.status_code, 409, result.text)
            result = await self.client.patch(path, params={'document_id': file.document_id},
                json={'jurisdiction_override': 'Africa'}, headers=self.auth(self.staff))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['jurisdiction_override'], 'Africa')
        self.assertEqual(result.json()['source_details']['source_version'], '2023 edition')
        self.assertIsNone(result.json()['use_for_triage'])
        async with self.sessions() as db:
            self.assertFalse(await active_sources(db, self.triage_settings(), ['Africa']))

    async def test_staff_can_pause_and_enable_background_research(self):
        await self.prepare(source_type='resource', jurisdiction='Africa')
        document = ProviderDocument(document_id='resource-id', name='provider-file', size_bytes=1024)
        url = '/library/references/provider-documents'
        params = {'document_id': document.document_id}
        with patch('library.provider_documents.find_provider_document', new=AsyncMock(return_value=document)):
            staff = self.auth(self.staff)
            saved = await self.client.patch(url, params=params, json={'jurisdiction_override': 'Europe'}, headers=staff)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()['jurisdiction_override'], 'Europe')
            self.assertTrue(saved.json()['use_for_triage'])
            paused = await self.client.patch(url, params=params, json={'use_for_triage': False}, headers=staff)
            self.assertEqual(paused.status_code, 200, paused.text)
            async with self.sessions() as db:
                self.assertFalse(await active_sources(db, self.triage_settings()))
            enabled = await self.client.patch(url, params=params, json={'use_for_triage': True}, headers=staff)
            self.assertEqual(enabled.status_code, 200, enabled.text)
        async with self.sessions() as db:
            source = (await active_sources(db, self.triage_settings()))[self.metadata['reference_key']]
            self.assertEqual((source.source_type, source.jurisdiction), ('resource', 'Europe'))

    async def test_staff_removal_disables_source_even_if_approved_under_the_previous_workflow(self):
        await self.prepare()
        async with self.sessions() as db:
            row = await db.get(LegalReference, UUID(self.id))
            row.review_status = 'approved'
            await db.commit()
        file = ProviderDocument(document_id='sample-file', name='provider-file', size_bytes=1024)
        url = '/library/references/provider-documents'
        params = {'document_id': file.document_id}
        with patch('library.catalog.find_provider_document', new=AsyncMock(return_value=file)) as find, \
             patch('library.catalog.delete_provider_document', new=AsyncMock()) as delete:
            self.assertEqual((await self.client.delete(url, params=params, headers=self.auth(self.lawyer))).status_code, 403)
            find.assert_not_awaited()
            self.assertEqual((await self.client.delete(url, params=params, headers=self.auth(self.staff))).status_code, 204)
            delete.assert_awaited_once_with(SETTINGS, file.document_id)
        async with self.sessions() as db:
            row = await db.get(LegalReference, UUID(self.id))
            self.assertEqual(row.review_status, 'removed')
            self.assertFalse(row.use_for_triage)
            self.assertFalse(await active_sources(db, self.triage_settings(), ['TEST']))
            event = await db.scalar(select(LegalReferenceEvent).where(LegalReferenceEvent.reference_id == row.id,
                LegalReferenceEvent.action == 'removed_from_private_library'))
            self.assertEqual(event.details['document_id'], file.document_id)

    async def test_filtered_search_scopes_tenant_and_rechecks_provider_attributes(self):
        await self.prepare()
        with patch('library.catalog.search',new=AsyncMock(return_value=[self.hit(),self.hit(organization_key='other')])) as provider:
            result=await self.client.post('/library/references/search',headers=self.auth(self.staff),json={'query':'fictional messages','jurisdiction':'TEST','issue_type':'Harassment','source_version':'TEST-v1'})
        self.assertEqual(result.status_code,200,result.text);self.assertEqual(len(result.json()['data']),1)
        self.assertEqual(provider.call_args.args[2],search_filters('default','TEST','TEST-v1','Harassment'))
        refused=await self.client.post('/library/references/search',headers=self.auth(self.staff),json={'query':'test','filters':{'equals':{'key':'organization_key','value':'other'}}})
        self.assertEqual(refused.status_code,422)
