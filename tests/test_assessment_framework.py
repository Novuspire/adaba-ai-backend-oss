import unittest
from cases.assessment_framework import POLICY, FrameworkInput, calculate
from pydantic import ValidationError

def inputs(rating=None):
    return dict(evidence={k:dict(rating=rating,reason='Reviewed fictional facts' if rating is not None else '') for k in POLICY['evidence']},risk={k:dict(rating=rating,reason='Reviewed fictional facts' if rating is not None else '') for k in POLICY['risk']},urgent_flags={k:False for k in POLICY['urgent_flags']},note='Fictional reviewer assessment',gaps=[])

class PolicyTests(unittest.TestCase):
    def test_weights_and_unknown(self):
        self.assertEqual(sum(x['weight'] for x in POLICY['evidence'].values()),100)
        self.assertEqual(sum(x['weight'] for x in POLICY['risk'].values()),100)
        result=calculate(FrameworkInput(**inputs()))
        self.assertIsNone(result['evidence']['score']);self.assertEqual(result['evidence']['upper_bound'],100)
        self.assertEqual(result['risk']['level'],'Needs assessment')
        self.assertEqual(result['evidence']['rating'],None)
    def test_high_danger_is_independent_of_empty_evidence(self):
        payload=inputs(0);payload['urgent_flags']['immediate_danger']=True
        result=calculate(FrameworkInput(**payload))
        self.assertEqual(result['evidence']['score'],0)
        self.assertEqual(result['risk']['level'],'High');self.assertEqual(result['risk']['review_target_hours'],0)
    def test_unknown_flags_cannot_be_low(self):
        payload=inputs(0);payload['urgent_flags']['death_or_weapon_threat']=None
        self.assertEqual(calculate(FrameworkInput(**payload))['risk']['level'],'Needs assessment')
    def test_evidence_quality_does_not_increase_risk(self):
        payload=inputs(0)
        for row in payload['evidence'].values():row['rating']=3
        result=calculate(FrameworkInput(**payload))
        self.assertEqual(result['evidence']['score'],100);self.assertEqual(result['evidence']['rating'],'Excellent')
        self.assertEqual(result['risk']['level'],'Low')
    def test_thresholds_severity_and_reasons(self):
        payload=inputs(1)
        self.assertEqual(calculate(FrameworkInput(**payload))['risk']['level'],'Medium')
        payload=inputs(2)
        self.assertEqual(calculate(FrameworkInput(**payload))['risk']['level'],'High')
        payload=inputs(0);payload['risk']['psychological']['rating']=3
        self.assertEqual(calculate(FrameworkInput(**payload))['risk']['level'],'High')
        payload['evidence']['narrative']['reason']=''
        with self.assertRaises(ValidationError):FrameworkInput(**payload)
    def test_reject_unknown_categories_and_coercion(self):
        payload=inputs(0);payload['urgent_flags']['immediate_danger']='false'
        with self.assertRaises(ValidationError):FrameworkInput(**payload)
        payload=inputs();payload['risk']['new']=dict(rating=None)
        with self.assertRaises(ValidationError):FrameworkInput(**payload)
