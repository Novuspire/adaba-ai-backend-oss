"""Evaluate fictional stories through the production contract, with frozen retrieval per case."""
import argparse
import json
import time
from pathlib import Path
from configs.triage import get_triage_settings
from cases.assessment import AssessmentContext
from triage.cfa_engine import CfaAssessmentEngine

MODELS = ['bedrock-zai-glm-5', 'bedrock-amazon-nova-pro-v1-0']

def evaluate(output, limit=12):
    settings = get_triage_settings()
    suite = json.loads((Path(__file__).resolve().parents[1]/'tests/fixtures/triage/ai-evaluation-12-cases.json').read_text())
    context = AssessmentContext(library_id=settings.library_id, library_version=settings.library_version,
        jurisdictions=sorted({source.jurisdiction for source in settings.approved_cfa_passages}),
        jurisdiction_status='confirmed' if settings.approved_cfa_passages else 'needs_clarification', report_language='en', output_language='en')
    results=[]
    for case in suite['cases'][:limit]:
        case_context = context.model_copy(update={'jurisdictions':[], 'jurisdiction_status':'needs_clarification'}) if case['name']=='wrong-jurisdiction' else context
        report={'fictional-story':case['story']}
        retrieval = CfaAssessmentEngine(settings)
        legal = retrieval.retrieve(report,case_context) if case_context.jurisdiction_status=='confirmed' else {}
        record={'case_id':case['id'],'retrieval_status':'retrieved' if legal else 'no_approved_passages',
            'passages':[{'source_id':key[0],'version':key[1],'text':text} for key,text in legal.items()], 'models':[]}
        for model in MODELS:
            engine=CfaAssessmentEngine(settings.model_copy(update={'cfa_model_id':model}))
            engine.retrieve=lambda report, context: legal
            start=time.monotonic()
            try:
                draft,_=engine.assess({'context':case_context.model_dump(),'report_text':report,'unprocessed_evidence_ids':[]})
                entry={'model':model,'validation':'passed','draft':draft.model_dump()}
            except Exception:
                entry={'model':model,'validation':'failed'}
            entry.update(seconds=round(time.monotonic()-start,2), human_scores={key:None for key in ['facts','chronology','uncertainty','citations','affidavit']}, invented_facts=None, unsupported_legal_claims=None)
            record['models'].append(entry)
        results.append(record)
        output.write_text(json.dumps(results,indent=2,ensure_ascii=False))
        output.chmod(0o600)
    return results

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--limit',type=int,default=12,choices=range(1,13))
    args=parser.parse_args()
    evaluate(args.output,args.limit)
