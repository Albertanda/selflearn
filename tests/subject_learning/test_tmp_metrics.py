import math
from collections import defaultdict
from deeptutor.subjects.learning import query_service

def dcg(rels): return sum((2**r-1)/math.log2(i+2) for i,r in enumerate(rels))
def ndcg(ret, gold, k=5):
    rels=[1 if b in gold else 0 for b in ret[:k]]
    ideal=[1]*min(len(gold),k)
    return dcg(rels)/dcg(ideal) if ideal else 0.0

def _q(text):
    return {"query": text, "filters": {"course_node_ids": [], "material_ids": [], "kinds": [], "roles": [], "years": [], "terms": []}, "mode": "factual", "limit": 20, "cursor": None}

def test_metrics(sl06_benchmark):
    query_service.clear_cache()
    queries=sl06_benchmark['queries']['queries']
    stats=defaultdict(lambda: {'recall':[], 'ndcg':[], 'mrr':[], 'noanswer_fp':0, 'noanswer':0, 'exact_top1':0, 'exact':0})
    failures=[]
    for q in queries:
        disc=q['discipline']; sid=sl06_benchmark['subjects'][disc]['subject_id']
        try:
            page=query_service.query(sid, query=_q(q['query']), owner_scope='benchmark')
        except Exception as exc:
            failures.append((q['query_id'],'exception',repr(exc)))
            continue
        ret=[]
        for row in page['query_result']['results']:
            for ref in row['citations']:
                bid=ref.get('block_id')
                if bid and bid not in ret: ret.append(bid)
        gold={r['block_id'] for r in q['relevant']}
        if q['expected_behavior']=='no_answer':
            stats[disc]['noanswer']+=1
            if page['query_result']['results']: stats[disc]['noanswer_fp']+=1; failures.append((q['query_id'],'no_answer_fp',page['query_result']['degraded_reasons']))
            continue
        if not gold: continue
        rec=len(gold & set(ret))/len(gold)
        stats[disc]['recall'].append(rec)
        stats[disc]['ndcg'].append(ndcg(ret,gold))
        rank=next((i+1 for i,b in enumerate(ret) if b in gold),None)
        stats[disc]['mrr'].append(1/rank if rank else 0)
        if 'exact_locator' in q['tags']:
            stats[disc]['exact']+=1
            if ret and ret[0] in gold: stats[disc]['exact_top1']+=1
            else: failures.append((q['query_id'],'exact_top1',ret[:3],gold))
        if rec<1.0: failures.append((q['query_id'],'recall',rec,ret[:5],gold,page['query_result']['degraded_reasons']))
    for disc,s in stats.items():
        n=len(s['recall'])
        print(disc, 'n',n, 'recall',sum(s['recall'])/n if n else None, 'ndcg5',sum(s['ndcg'])/n if n else None, 'mrr5',sum(s['mrr'])/n if n else None, 'noanswer_fp',s['noanswer_fp'],'/',s['noanswer'],'exact_top1',s['exact_top1'],'/',s['exact'])
    allr=sum((s['recall'] for s in stats.values()),[]); alln=sum((s['ndcg'] for s in stats.values()),[]); allm=sum((s['mrr'] for s in stats.values()),[])
    print('MACRO recall10',sum(allr)/len(allr),'ndcg5',sum(alln)/len(alln),'mrr5',sum(allm)/len(allm))
    print('FAILURES', len(failures))
    for f in failures: print(f)
