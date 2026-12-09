"""Deterministic, reviewer-assisted completeness and safeguarding triage.

Weights originate in the supplied framework. Rubrics/thresholds are approved
internal Adaba policy, not DASH, a clinical instrument or an externally validated
credibility or outcome prediction.
"""
import json
from pathlib import Path
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

POLICY = json.loads((Path(__file__).parent/'policies/assessment_v1.json').read_text())
Rating = Annotated[int, Field(ge=0, le=3, strict=True)]

class Finding(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    rating: Rating | None = None
    reason: str = Field(default='', max_length=1500)
    @model_validator(mode='after')
    def justify(self):
        if self.rating is not None and len(self.reason)<8:
            raise ValueError('Explain the basis for each assessed rating (at least 8 characters).')
        return self

class FrameworkInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    evidence: dict[str, Finding]
    risk: dict[str, Finding]
    urgent_flags: dict[str, StrictBool | None]
    gaps: list[Annotated[str, Field(min_length=3,max_length=300)]] = Field(default_factory=list,max_length=30)
    note: str = Field(min_length=8,max_length=3000)
    @model_validator(mode='after')
    def known_fields(self):
        for name in ('evidence','risk','urgent_flags'):
            if set(getattr(self,name)) != set(POLICY[name]):
                raise ValueError(f'Provide exactly the policy fields for {name}; use null for unknown findings.')
        return self


def calculate(payload: FrameworkInput) -> dict:
    def section(name):
        rows=[]
        for key,spec in POLICY[name].items():
            finding=getattr(payload,name)[key]
            rows.append(dict(key=key,**spec,**finding.model_dump(),points=None if finding.rating is None else round(spec['weight']*finding.rating/3,2)))
        lower=round(sum(row['points'] or 0 for row in rows),2)
        unknown=sum(row['weight'] for row in rows if row['rating'] is None)
        return dict(categories=rows,score=lower if not unknown else None,lower_bound=lower,upper_bound=round(lower+unknown,2),coverage=100-unknown,complete=not unknown)
    evidence,risk=section('evidence'),section('risk')
    urgent=[key for key,value in payload.urgent_flags.items() if value is True]
    severe=any(payload.risk[key].rating==3 for key in ('physical','digital_severity','psychological'))
    if urgent or severe or risk['lower_bound']>=POLICY['risk_thresholds']['high']:
        level='High'
    elif risk['lower_bound']>=POLICY['risk_thresholds']['medium']:
        level='Medium'
    elif risk['complete'] and all(value is not None for value in payload.urgent_flags.values()):
        level='Low'
    else: level='Needs assessment'
    evidence['rating']=next((label for threshold,label in POLICY['evidence_bands'] if evidence['score']>=threshold),None) if evidence['complete'] else None
    screen_complete=risk['complete'] and all(v is not None for v in payload.urgent_flags.values())
    hours=POLICY['review_target_hours'][level]
    if not screen_complete: hours=min(hours,POLICY['review_target_hours']['Needs assessment'])
    risk.update(level=level,urgent_flags=urgent,urgent_override=bool(urgent or severe),screen_complete=screen_complete,review_target_hours=hours)
    category_gaps=[f"{row['label']}: not yet assessed" if row['rating'] is None else f"{row['label']}: {row['reason']}" for row in evidence['categories'] if row['rating'] is None or row['rating']<2]
    return dict(policy_version=POLICY['version'],policy_status=POLICY['status'],evidence=evidence,risk=risk,gaps=list(dict.fromkeys([*category_gaps,*payload.gaps])),
        next_action='Urgent safeguarding review now; establish a safe contact method and record the response.' if level=='High' else 'Priority staff review, clarify gaps and agree safe next steps.' if level=='Medium' else 'Complete the safeguarding assessment; unknown is not low risk.' if level=='Needs assessment' else 'Continue legal review and survivor-led evidence support; reassess after new information.',
        notice='Approved internal assessment policy. Not externally validated; not credibility, authenticity, clinical diagnosis or legal-outcome prediction. No automatic referrals or emergency dispatch.')
