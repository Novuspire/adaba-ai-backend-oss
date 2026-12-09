"""Isolated privacy, temporal grounding and authorization tests; no provider traffic."""
import json
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch
from pydantic import SecretStr
from sqlalchemy import select
from cases.models.cases import Testimony
from cases.models.story import StoryRevision
from cases.models.timeline_suggestion import TimelineSuggestionRun
from cases.timeline_privacy import reduce_story, restore_quote, date_window
from cases.timeline_suggestions import parse_result
from configs.timeline_ai import TimelineAISettings
from configs.triage import TriageSettings
import test_preparation_documents as fixtures


def response(events):
    return {'choices':[{'finish_reason':'stop','message':{'content':json.dumps({'events':events})}}]}

class PrivacyAndTimeTests(unittest.TestCase):
    def test_redacts_contacts_handles_names_and_addresses_locally(self):
        text='My name is Amara Bello. Yesterday Daniel Okafor contacted me at amara@example.com and +234 801 234 5678, using @daniel_test. I live at 14 Sample Road. It began on 2024-05-12.'
        reduced,mapping=reduce_story(text,['Daniel Okafor'])
        for value in ['Amara Bello','Daniel Okafor','amara@example.com','+234 801 234 5678','@daniel_test','14 Sample Road']:
            self.assertNotIn(value,reduced)
        self.assertIn('2024-05-12',reduced)
        self.assertEqual(restore_quote(reduced,mapping),text)

    def test_relative_dates_preserve_precision_and_unknown_bounds(self):
        anchor=date(2026,10,26)
        self.assertEqual(date_window('yesterday',anchor),dict(precision='day',start='2026-10-25',end='2026-10-25'))
        self.assertEqual(date_window('this morning',anchor)['start'],'2026-10-26')
        self.assertEqual(date_window('last month',anchor),dict(precision='month',start='2026-09-01',end='2026-09-30'))
        self.assertEqual(date_window('last year',anchor)['start'],'2025-01-01')
        for phrase in ['a few weeks ago','a few months ago','maybe five years ago','about two weeks ago']:
            self.assertEqual(date_window(phrase,anchor),dict(precision='range',start=None,end=None))
        self.assertEqual(date_window('five years ago',anchor),dict(precision='year',start='2021-01-01',end='2021-12-31'))
        self.assertEqual(date_window('12 March 2024',anchor)['start'],'2024-03-12')
        self.assertEqual(date_window('one day',anchor)['precision'],'unknown')
        self.assertEqual(date_window('last month',date(2026,1,3))['start'],'2025-12-01')

    def test_rejects_invented_events_dates_and_unknown_sources(self):
        blocks=[dict(id='B1',text='Yesterday I received a message.',anchor=date(2026,10,26))]
        for event in [dict(source_id='B1',quote='A made-up event.',reported_time=None,order_uncertain=True),
            dict(source_id='B1',quote=blocks[0]['text'],reported_time='2026-10-25',order_uncertain=False),
            dict(source_id='B99',quote=blocks[0]['text'],reported_time=None,order_uncertain=True)]:
            with self.assertRaises(ValueError):parse_result(response([event]),blocks,{})

    def test_orders_nonoverlapping_ranges_and_restores_names_only_locally(self):
        blocks=[dict(id='B1',text='Yesterday ⟦PRIVATE_1⟧ sent another message.',anchor=date(2026,10,26)),dict(id='B2',text='Last year the unwanted contact began.',anchor=date(2026,10,26))]
        result=parse_result(response([dict(source_id='B1',quote=blocks[0]['text'],reported_time='Yesterday',order_uncertain=False),dict(source_id='B2',quote=blocks[1]['text'],reported_time='Last year',order_uncertain=False)]),blocks,{'⟦PRIVATE_1⟧':'Daniel'})
        self.assertEqual(result[0]['reported_time'],'Last year')
        self.assertIn('Daniel',result[1]['text'])
        self.assertEqual(result[0]['time_precision'],'year')
        self.assertTrue(result[0]['order_uncertain'])

    def test_recovers_literal_relative_phrases_and_tentative_order_without_fabricating_dates(self):
        anchor=date(2026,10,26)
        texts=['This morning another message arrived.','A few weeks ago contact began.',
            'Last month a new account appeared.','Maybe five years ago we met.',
            'On 12 March 2024 an earlier message arrived.','I asked them to stop yesterday.',
            'I cannot remember when the comment appeared.']
        blocks=[dict(id=f'B{i}',text=text,anchor=anchor) for i,text in enumerate(texts)]
        # Some real model responses omit otherwise explicit relative time phrases.
        output=response([dict(source_id=block['id'],quote=block['text'],reported_time=None,order_uncertain=False) for block in blocks])
        events=parse_result(output,blocks,{})
        known=[event for event in events if event['reported_time']]
        self.assertEqual([event['reported_time'] for event in known],['Maybe five years ago','12 March 2024','Last month','A few weeks ago','yesterday','This morning'])
        for event in events:
            if event['reported_time'] in ('Maybe five years ago','A few weeks ago'):
                self.assertIsNone(event['date_start']);self.assertIsNone(event['date_end'])
                self.assertTrue(event['order_uncertain'])
        self.assertTrue(events[-1]['order_uncertain'])

    def test_undated_event_does_not_jump_to_front(self):
        texts=['Last month contact began.','Yesterday another message arrived.','I blocked the account immediately.']
        blocks=[dict(id=f'B{i}',text=text,anchor=date(2026,10,26)) for i,text in enumerate(texts)]
        result=parse_result(response([dict(source_id=b['id'],quote=b['text'],reported_time=None,order_uncertain=False) for b in blocks]),blocks,{})
        self.assertEqual([event['text'] for event in result],texts)

    def test_colloquial_dates_and_follow_up_stay_in_order(self):
        texts=['A couple of nights ago someone threatened me.','I blocked the account immediately.',
            'It began maybe a few months back.','Last month a fake page appeared.','This morning another message arrived.']
        blocks=[dict(id=f'B{i}',text=text,anchor=date(2026,11,5),recorded_at='2026-11-05T12:00:00+00:00',time_zone='Africa/Lagos') for i,text in enumerate(texts)]
        result=parse_result(response([dict(source_id=b['id'],quote=b['text'],reported_time=None,order_uncertain=True) for b in blocks]),blocks,{})
        self.assertEqual([event['text'] for event in result],[texts[2],texts[3],texts[0],texts[1],texts[4]])
        self.assertEqual(result[0]['time_precision'],'range')
        self.assertIsNone(result[0]['date_start'])
        self.assertEqual(result[2]['time_precision'],'range')
        self.assertEqual(result[4]['date_start'],'2026-11-05')
        self.assertTrue(all(event['recorded_at']=='2026-11-05T12:00:00+00:00' for event in result))

class TimelineSuggestionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.PreparationDocumentTests.asyncSetUp
    asyncTearDown=fixtures.PreparationDocumentTests.asyncTearDown
    auth=fixtures.PreparationDocumentTests.auth

    async def setup_story(self,text=None):
        async with self.sessions() as db:
            db.add(Testimony(case_id=self.case_id,user_id=self.owner.id,text=text or '[FICTIONAL TEST] Yesterday Daniel Okafor sent another message to survivor@example.com. A few months ago the unwanted messages began. This morning I asked him to stop.'))
            await db.commit()
        self.payload={'hide_terms':['Daniel Okafor'],'timezone':'Africa/Lagos'}
        self.path=f'/cases/{self.case_id}/timeline-suggestions'
        self.options=TimelineAISettings(_env_file=None,enabled=True)
        self.gateway=TriageSettings(_env_file=None,cfa_api_key=SecretStr('fictional-key'))

    async def prepare(self):
        result=await self.client.post(self.path+'/preview',headers=self.auth(self.owner),json=self.payload)
        self.assertEqual(result.status_code,200,result.text)
        return {**self.payload,'preview_digest':result.json()['preview_digest'],'reviewed_reduced_copy':True,'fictional_test':True}

    async def test_owner_only_reviewed_minimized_request_cached_and_never_published(self):
        await self.setup_story()
        with patch('cases.timeline_suggestions.get_timeline_ai_settings',return_value=self.options),patch('cases.timeline_suggestions.get_triage_settings',return_value=self.gateway),patch('cases.timeline_suggestions.CfaAssessmentEngine._post') as post:
            def generate(path,payload,timeout):
                self.assertEqual(path,'/v1/chat/completions')
                sent=json.dumps(payload)
                for forbidden in ['Daniel Okafor','survivor@example.com',str(self.owner.id),str(self.case_id),'evidence','private_notes']:
                    self.assertNotIn(forbidden,sent)
                catalog=json.loads(payload['messages'][1]['content'])['source_blocks']
                return response([dict(source_id=block['source_id'],quote=block['text'],reported_time=('Yesterday' if 'Yesterday' in block['text'] else 'A few months ago' if 'A few months ago' in block['text'] else 'This morning'),order_uncertain=False) for block in catalog])
            post.side_effect=generate
            payload=await self.prepare()
            self.assertFalse(post.called)
            for actor in [self.staff,self.lawyer,self.other]:
                self.assertEqual((await self.client.post(self.path+'/preview',headers=self.auth(actor),json=self.payload)).status_code,404)
                self.assertEqual((await self.client.post(self.path,headers=self.auth(actor),json=payload)).status_code,404)
            self.assertEqual((await self.client.post(self.path,headers=self.auth(self.owner),json={**payload,'reviewed_reduced_copy':False})).status_code,422)
            result=await self.client.post(self.path,headers=self.auth(self.owner),json=payload)
            self.assertEqual(result.status_code,200,result.text)
            self.assertIn('Daniel Okafor',result.text)
            self.assertIn('A few months ago',result.text)
            self.assertFalse(result.json()['cached'])
            again=await self.client.post(self.path,headers=self.auth(self.owner),json=payload)
            self.assertTrue(again.json()['cached'])
            self.assertEqual(post.call_count,1)
            timeline=(await self.client.get(f'/cases/{self.case_id}/timeline',headers=self.auth(self.owner))).json()
            self.assertEqual(timeline['version'],0)
            self.assertNotIn('Daniel Okafor',json.dumps(timeline))

    async def test_real_story_blocked_and_stale_preview_prevents_provider_call(self):
        await self.setup_story('Yesterday someone contacted me. This is not a fictional report.')
        with patch('cases.timeline_suggestions.get_timeline_ai_settings',return_value=self.options),patch('cases.timeline_suggestions.CfaAssessmentEngine._post') as post:
            result=await self.client.post(self.path+'/preview',headers=self.auth(self.owner),json=self.payload)
            self.assertEqual(result.status_code,403)
            self.assertFalse(post.called)
        async with self.sessions() as db:
            story=await db.scalar(select(Testimony).where(Testimony.case_id==self.case_id));story.text='[FICTIONAL TEST] Yesterday a message arrived.';await db.commit()
        with patch('cases.timeline_suggestions.get_timeline_ai_settings',return_value=self.options),patch('cases.timeline_suggestions.get_triage_settings',return_value=self.gateway),patch('cases.timeline_suggestions.CfaAssessmentEngine._post') as post:
            payload=await self.prepare()
            async with self.sessions() as db:
                story=await db.scalar(select(Testimony).where(Testimony.case_id==self.case_id));story.text+=' This morning another arrived.';await db.commit()
            result=await self.client.post(self.path,headers=self.auth(self.owner),json=payload)
            self.assertEqual(result.status_code,409)
            self.assertFalse(post.called)

    async def test_failed_generation_is_safe_and_does_not_replace_existing_timeline(self):
        await self.setup_story()
        with patch('cases.timeline_suggestions.get_timeline_ai_settings',return_value=self.options),patch('cases.timeline_suggestions.get_triage_settings',return_value=self.gateway),patch('cases.timeline_suggestions.CfaAssessmentEngine._post',return_value=response([dict(source_id='B1',quote='Invented event',reported_time=None,order_uncertain=False)])):
            payload=await self.prepare()
            result=await self.client.post(self.path,headers=self.auth(self.owner),json=payload)
            self.assertEqual(result.status_code,502,result.text)
            self.assertNotIn('Invented event',result.text)
            async with self.sessions() as db:self.assertEqual((await db.scalar(select(TimelineSuggestionRun))).status,'failed')

    async def test_relative_dates_keep_each_fragments_original_saved_day(self):
        await self.setup_story('[FICTIONAL TEST] Yesterday a message arrived. This morning another arrived.')
        async with self.sessions() as db:
            db.add_all([
                StoryRevision(case_id=self.case_id,author_id=self.owner.id,version=1,text='[FICTIONAL TEST] Yesterday a message arrived.',kind='original',confirmed=True,date_added=datetime(2026,10,1,12,tzinfo=timezone.utc)),
                StoryRevision(case_id=self.case_id,author_id=self.owner.id,version=2,text='[FICTIONAL TEST] Yesterday a message arrived. This morning another arrived.',kind='addition',confirmed=True,date_added=datetime(2026,10,26,12,tzinfo=timezone.utc))])
            await db.commit()
        with patch('cases.timeline_suggestions.get_timeline_ai_settings',return_value=self.options),patch('cases.timeline_suggestions.get_triage_settings',return_value=self.gateway),patch('cases.timeline_suggestions.CfaAssessmentEngine._post') as post:
            def generate(path,payload,timeout):
                catalog=json.loads(payload['messages'][1]['content'])['source_blocks']
                self.assertEqual([b['reference_day_offset'] for b in catalog],[0,25])
                self.assertNotIn('2026-10',json.dumps(payload))
                return response([dict(source_id=b['source_id'],quote=b['text'],reported_time=None,order_uncertain=False) for b in catalog])
            post.side_effect=generate
            payload=await self.prepare()
            result=await self.client.post(self.path,headers=self.auth(self.owner),json=payload)
            self.assertEqual(result.status_code,200,result.text)
            events=result.json()['events']
            self.assertEqual([e['time_anchor'] for e in events],['2026-10-01','2026-10-26'])
            self.assertEqual([e['date_start'] for e in events],['2026-09-30','2026-10-26'])

    async def test_automatic_generation_requires_recorded_step_one_consent(self):
        from cases.models.triage import CaseConsent
        from cases.consent import CONSENT_VERSION
        await self.setup_story('Yesterday someone sent an unwanted message.')
        options=self.options.model_copy(update={'real_reports_approved':True})
        with patch('cases.timeline_suggestions.get_timeline_ai_settings',return_value=options),patch('cases.timeline_suggestions.get_triage_settings',return_value=self.gateway),patch('cases.timeline_suggestions.CfaAssessmentEngine._post') as post:
            payload=await self.prepare()
            payload.update(reviewed_reduced_copy=False,fictional_test=False)
            denied=await self.client.post(self.path,headers=self.auth(self.owner),json=payload)
            self.assertEqual(denied.status_code,422)
            self.assertFalse(post.called)
            async with self.sessions() as db:
                db.add(CaseConsent(user_id=self.owner.id,version=CONSENT_VERSION,acknowledgements={'aiTimelineProcessing': True, 'caseId': str(self.case_id)}))
                await db.commit()
            preview=await self.client.post(self.path+'/preview',headers=self.auth(self.owner),json=self.payload)
            self.assertTrue(preview.json()['automatic_allowed'])
            self.assertFalse(preview.json()['fictional_only'])
            def generate(path,payload,timeout):
                blocks=json.loads(payload['messages'][1]['content'])['source_blocks']
                return response([dict(source_id=b['source_id'],quote=b['text'],reported_time='Yesterday',order_uncertain=False) for b in blocks])
            post.side_effect=generate
            generated=await self.client.post(self.path,headers=self.auth(self.owner),json=payload)
            self.assertEqual(generated.status_code,200,generated.text)
            self.assertEqual(post.call_count,1)
