import io
import re
import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.deals import engine
from apps.deals.extract import prepare
from apps.deals.models import Deal
from apps.deals.scoring import score
from apps.users.models import User

BUYOUT = {
    'deal': {'name': 'TestCo', 'recommendation': 'Proceed — conditional', 'facts': [{'k': 'EV', 'v': '€1bn'}]},
    'sector': 'Industrials', 'sub_sector': 'TIC', 'verdict_note': '2 gates', 'calibration': 'near Apave',
    'sections': [{'name': n, 'weight': w, 'criteria': [{'name': f'{n} {i}', 'score': 6 + (i % 2), 'rationale': 'r'} for i in range(5)]}
                 for n, w in [('Sector Focus', 15), ('Trophy Asset', 20), ('Business Quality', 25), ('Valuation & Leverage', 25), ('Alignment', 15)]],
    'key_risks': [{'criterion': 'Leverage', 'severity': 'HIGH', 'why': 'x'}],
}
VG = {
    'deal': {'name': 'VCo', 'recommendation': 'Wait', 'facts': []}, 'sub_sector': 'Theme: AI infra',
    'valuation_evolution': {'val_from': 1, 'val_to': 7, 'metric': 'ARR', 'metric_from': 0.1, 'metric_to': 0.3, 'months': 6},
    'investors': [{'name': 'Thrive Capital', 'tier': 'T1', 'role': 'lead'}, {'name': 'Accel', 'tier': 'T1'}],
    'sections': [{'name': n, 'weight': 1, 'criteria': ([{'name': 'Marquee GP depth', 'auto': 'marquee', 'rationale': ''}] if n == 'Investor Syndicate' else [])
                  + [{'name': f'{n} {i}', 'score': 5, 'rationale': 'r'} for i in range(4 if n == 'Investor Syndicate' else 5)]}
                 for n in ['Theme', 'Valuation & Evolution', 'Investor Syndicate', 'Company & Management', 'Competition', 'Venture Fundamentals']],
    'risk_register': [{'name': 'Valuation', 'weight': 15, 'severity': 9, 'rationale': 'r'}, {'name': 'Tech', 'weight': 12, 'severity': 7, 'rationale': 'r'}],
}


def test_buyout_score():
    s, frag, clean = score(BUYOUT, 'buyout')
    assert 6 < s['overall'] < 7 and 'risk' not in s                  # ADCG does not score risk
    assert 'Risk Score' not in frag and 'risk score' not in frag.lower() and 'gauge' not in frag and 'III.6 · Framework Scoring Summary' in frag
    assert 'Criteria detail' not in frag and 'Contrarian' not in frag and 'class="bars"' in frag   # memo shows only the bars
    assert 'scorecard' in frag and clean['sections'][0]['score'] > 0


def test_vg_score_fixed_weights_marquee_vjr():
    s, frag, clean = score(VG, 'vg')
    assert [x['weight'] for x in clean['sections']] == [25, 25, 25, 10, 10, 5]
    assert s['marquee_pts'] == 4.5 and s['marquee_score'] == 9.0   # formula 3.7, lifted: two tier-1 managers (Thrive, Accel)
    assert s['vjr'] == pytest.approx(2.33, 0.01)
    assert 'risk' not in s and 'Risk Score' not in frag and 'risk register' not in frag.lower()
    assert 'Marquee GP Index' in frag


def test_extract_formats():
    import docx, openpyxl
    d = docx.Document(); d.add_paragraph('Revenue 2025: €120m'); b = io.BytesIO(); d.save(b)
    p = prepare('cim.docx', b.getvalue()); assert p.method == 'text' and '€120m' in p.blocks[0][0]['text']
    wb = openpyxl.Workbook(); wb.active.append(['EBITDA', 42]); b = io.BytesIO(); wb.save(b)
    p = prepare('model.xlsx', b.getvalue()); assert 'EBITDA | 42' in p.blocks[0][0]['text']
    from pypdf import PdfWriter
    w = PdfWriter(); w.add_blank_page(200, 200); b = io.BytesIO(); w.write(b)
    p = prepare('teaser.pdf', b.getvalue()); assert p.method == 'native-pdf' and p.pages == 1
    p = prepare('huge.txt', b'x' * 400_000); assert len(p.blocks) == 3


@pytest.fixture
def client(db, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    settings.ANTHROPIC_API_KEY = 'test'
    settings.DIGEST_CONCURRENCY = 1
    u = User.objects.create_user('a@b.com', 'pw-long-enough-1', role='analyst')
    c = APIClient(); c.force_authenticate(u)
    return c


def fake_ask(job, *, model, system, content, max_tokens, searches=0, label='', think=False):
    if label.startswith('digest'):
        return '## Financials\nRevenue €120m [p. 3] (MGMT); EBITDA €41.8m FY25. ' + 'Detail 2025. ' * 40
    if label == 'overview':                               # materials AND web together, from the start
        assert '<materials' in json.dumps(content) and searches == engine.OVERVIEW_SEARCHES
        return 'Inspects lifts for building owners. https://example.com/o\n```json\n' + json.dumps({
            'track': 'buyout', 'sector': 'Industrials', 'sub_sector': 'TIC', 'sources': ['https://example.com/b']}) + '\n```'
    if label == 'research':
        c = json.dumps(content)
        assert '<materials' in c and '<opportunity_summary>' in c and 'Inspects lifts' in c
        return 'Dossier with https://example.com/a\n```json\n{"sources": []}\n```'
    if label == 'integrate':
        assert '<materials' in json.dumps(content) and '<research_dossier>' in json.dumps(content)
        return 'Actuals table from the IM.\n```json\n' + json.dumps({
            'one_liner': 'Test inspector', 'ev': '€1bn', 'multiple': '12x', 'leverage': '3x', 'sponsor': 'PAI',
            'risk_disclosure': [{'risk': 'Dental roll-ups have a poor PE record', 'in_cim': 'understated'}],
            'materials_risks': [{'risk': 'Customer concentration (top 3 = 40%)', 'severity': 'MEDIUM', 'in_cim': 'yes', 'source': 'IM'}],
            'reconciliation': [{'metric': 'Adj. EBITDA', 'cim': '41.8', 'other': '40.1 [QoE]'}],
            'facts': [{'k': 'EV / EBITDA', 'v': '12.7–13.5× Adj. / 15.2–16.1× reported (EST); 12.4× on 2026E', 'src': 'CIM p.83'},
                      {'k': 'Enterprise value', 'v': '$531m', 'src': 'CIM p.5'}]}) + '\n```'
    if label == 'risk':
        assert '<materials' in json.dumps(content) and '# Research & analysis' in json.dumps(content)
        return 'Bottom line: roll-up risk. https://example.com/risk\n```json\n' + json.dumps({
            'risks': [{'risk': 'Dental roll-ups have a poor PE record', 'in_cim': 'no', 'severity': 'HIGH', 'source': 'https://example.com/dso'}],
            'track_record': [{'deal': 'Western Dental', 'sponsor': 'X', 'outcome': 'Restructuring'}],
            'theme_verdict': 'Graveyard theme', 'reconciliation': [{'metric': 'Adj. EBITDA', 'cim': '41.8', 'other': '40.1 [QoE]'}]}) + '\n```'
    if label == 'score':
        return '```json\n' + json.dumps(BUYOUT) + '\n```'
    if label == 'memo part 1':
        return '```html\n<div class="part-h"><span>I</span>Summary and Analysis</div><h2>1 · Deal Overview</h2><p>x</p>\n```'
    if label == 'memo part 3':
        return '```html\n<h2 class="part">II · Investment Pros and Cons</h2><h2>III.1 · Sector Focus</h2>\n```'
    if label == 'memo part 4':
        return '```html\n<h2 class="part">IV · Recommendation and Next Steps</h2><h2>A.1 · Sources and References</h2>\n```'
    return '```html\n<h2>5 · Value Creation Plan</h2>\n```'


def test_full_pipeline(client, monkeypatch):
    monkeypatch.setattr(engine, 'ask', fake_ask)
    monkeypatch.setattr(engine, 'preflight', lambda: None)
    r = client.post('/api/v1/deals/', {'name': 'TestCo', 'track': 'auto'}, format='json')
    assert r.status_code == 201
    did = r.data['id']
    for n in range(3):
        f = SimpleUploadedFile(f'doc{n}.txt', (f'content {n} revenue 2025 ' * 10).encode(), content_type='text/plain')
        assert client.post(f'/api/v1/deals/{did}/files/', {'file': f}, format='multipart').status_code == 201
    dup = SimpleUploadedFile('copy.txt', ('content 0 revenue 2025 ' * 10).encode())
    assert client.post(f'/api/v1/deals/{did}/files/', {'file': dup}, format='multipart').status_code == 200
    bad = SimpleUploadedFile('x.exe', b'MZ')
    assert client.post(f'/api/v1/deals/{did}/files/', {'file': bad}, format='multipart').status_code == 400
    assert client.post(f'/api/v1/deals/{did}/analyze/', {}, format='json').status_code == 202
    assert client.post(f'/api/v1/deals/{did}/analyze/', {}, format='json').status_code == 409
    job = engine.claim_next()
    engine.run_job(job)
    job.refresh_from_db()
    assert job.status == 'done', job.error
    d = client.get(f'/api/v1/deals/{did}/').data
    assert d['status'] == 'done' and d['stage'] == 'analyzed' and d['track_resolved'] == 'buyout'
    assert all(f['status'] == 'digested' for f in d['files'])
    assert d['adcg_score'] and 'https://example.com/a' in d['sources'] and 'https://example.com/dso' in d['sources']
    assert d['risk_items']['theme_verdict'] == 'Graveyard theme' and 'roll-up risk' in d['risk_review']
    assert [r['in_cim'] for r in d['risk_items']['risks']] == ['understated', 'yes']
    assert d['risk_items']['reconciliation'][0]['metric'] == 'Adj. EBITDA' and '# Business plan, actuals & reconciliation' in d['research'] and d['research'].startswith('# Opportunity summary')
    ev = next(f for f in d['facts'] if f['k'] == 'EV / EBITDA')
    assert ev['v'] == '12.7×' and '15.2' in ev['note'] and ev['src'] == 'CIM p.83'
    memo = client.get(f'/api/v1/deals/{did}/memo/').data['html']
    assert '1 · Deal Overview' in memo and 'Appendix — Prior Deals' not in memo and '{{' not in memo
    order = ['1 · Deal Overview', '5 · Value Creation Plan', 'II · Investment Pros and Cons', 'III.1 · Sector Focus',
             'III.6 · Framework Scoring Summary', 'IV · Recommendation and Next Steps', 'A.1 · Sources and References']
    assert [memo.index(h) for h in order] == sorted(memo.index(h) for h in order)
    lst = client.get('/api/v1/deals/').data
    assert lst['deals'][0]['file_count'] == 3
    assert client.patch(f'/api/v1/deals/{did}/', {'stage': 'pre_ic'}, format='json').data['stage'] == 'pre_ic'
    assert client.delete(f'/api/v1/deals/{did}/').status_code == 204
    assert not Deal.objects.filter(pk=did).exists()


def test_suggest(client, monkeypatch):
    from apps.deals import suggest
    monkeypatch.setattr(suggest, 'external', lambda q: [{'name': 'Apave', 'domain': 'apave.com'}, {'name': 'APA Corp', 'domain': 'apacorp.com'}])
    Deal.objects.create(name='Apave', website='apave.com')
    r = client.get('/api/v1/deals/suggest/?q=apa').data
    assert [p['name'] for p in r['pipeline']] == ['Apave']
    assert [c['domain'] for c in r['companies']] == ['apacorp.com']  # already-in-pipeline domain removed
    assert client.get('/api/v1/deals/suggest/?q=a').data == {'pipeline': [], 'companies': []}


def test_frameworks_edit_and_use(client):
    User.objects.filter(username='a@b.com').update(role='admin')            # the main framework is admin-edited
    client.force_authenticate(User.objects.get(username='a@b.com'))
    from apps.deals import frameworks, prompts
    r = client.get('/api/v1/frameworks/').data
    assert [f['key'] for f in r['frameworks']] == ['buyout', 'cv', 'vg', 'fund'] and r['frameworks'][2]['version'] == 1
    vg = client.get('/api/v1/frameworks/vg/').data
    cfg = vg['config']
    assert [s['weight'] for s in cfg['sections']] == [25, 15, 25, 20, 10, 5]
    # bad weights rejected
    bad = json.loads(json.dumps(cfg)); bad['sections'][0]['weight'] = 30
    assert client.put('/api/v1/frameworks/vg/', {'config': bad}, format='json').status_code == 400
    # edit: move 5 points Theme → Competition, rename a criterion, add a T1 member, change slope
    cfg['sections'][0]['weight'] = 20; cfg['sections'][4]['weight'] = 15
    cfg['sections'][4]['criteria'][0]['name'] = 'Funded rival density'
    cfg['tiers'][0]['members'].append('Accel Growth')
    cfg['marquee']['slope'] = 1.0
    cfg['marquee']['floors'] = {'t1_one': 0, 't1_two': 0, 't1_three': 0, 'good_three': 0}   # test the formula alone
    r = client.put('/api/v1/frameworks/vg/', {'config': cfg, 'note': 'test', 'base_version': 1}, format='json')
    assert r.status_code == 200 and r.data['version'] == 2
    assert client.put('/api/v1/frameworks/vg/', {'config': cfg, 'base_version': 1}, format='json').status_code == 409
    text = prompts.framework('vg')
    assert 'Funded rival density' in text and 'Competition — weight 15' in text
    s, _, clean = score(VG, 'vg', frameworks.get('vg').config)
    assert [x['weight'] for x in clean['sections']] == [20, 15, 25, 20, 15, 5]
    assert s['marquee_score'] == 5.5  # 4.5 pts × slope 1.0 + 1
    hist = client.get('/api/v1/frameworks/vg/history/').data['versions']
    assert [h['version'] for h in hist] == [2, 1]
    assert client.post('/api/v1/frameworks/vg/restore/', {'version': 1}, format='json').data['version'] == 3
    assert frameworks.get('vg').config['marquee']['slope'] == 0.6
    assert client.post('/api/v1/frameworks/buyout/restore/', {'reset': True}, format='json').data['version'] == 2


def test_preflight_bad_key(settings):
    settings.ANTHROPIC_API_KEY = 'sachin-ganeshan-api-key'
    with pytest.raises(engine.AnalysisError, match='sk-ant-'):
        engine.preflight()


def test_usage_meters_and_free_space(client):
    from apps.deals.models import AnalysisJob, DealFile
    d = Deal.objects.create(name='Done Co', stage='approved', status='done')
    for i in range(2):
        f = SimpleUploadedFile(f'f{i}.txt', b'Revenue 2025 grew. ' * 50)
        DealFile.objects.create(deal=d, file=f, name=f'f{i}.txt', size=600 * 1024 * 1024, status='digested', digest='fact sheet 2025 ' * 30)
    AnalysisJob.objects.create(deal=d, status='done', model='claude-sonnet-5-5', cost=4.0)
    AnalysisJob.objects.create(deal=d, status='done', model='claude-opus-5-5', cost=9.0)
    client.patch('/api/v1/usage/', {'storage_capacity_gb': 1.2}, format='json')
    u = client.get('/api/v1/usage/').data
    s, m = u['storage'], u['model']
    assert s['files'] == 2 and s['level'] == 'critical' and s['reclaimable'] == 1200 * 1024 * 1024
    assert m['month_cost'] == 13.0 and m['remaining'] is None and m['level'] == 'unknown'
    titles = ' '.join(x['title'] for x in u['suggestions'])
    assert 'Free 1.2 GB' in titles and 'almost full' in titles
    r = client.post('/api/v1/usage/', {}, format='json').data
    assert r['files'] == 2
    u = client.get('/api/v1/usage/').data
    assert u['storage']['files'] == 0 and u['storage']['archived_files'] == 2
    f = DealFile.objects.first()
    assert f.digest and f.archived_at
    assert client.get(f'/api/v1/deals/{d.id}/files/{f.id}/').status_code == 410



def test_credit_meter_is_user_controlled(client):
    from apps.deals.models import AnalysisJob
    d = Deal.objects.create(name='Credit Co')
    u = client.get('/api/v1/usage/').data
    assert u['model']['balance'] is None and 'Enter your Claude credit balance' in u['suggestions'][0]['title']
    # deal lead types the Console balance; app then counts down
    client.patch('/api/v1/usage/', {'console_balance': 26.49}, format='json')
    AnalysisJob.objects.create(deal=d, status='done', model='claude-sonnet-5-5', cost=4.0)
    m = client.get('/api/v1/usage/').data['model']
    assert m['remaining'] == 22.49 and m['spent_since'] == 4.0 and m['runs_left'] == 5
    # top-up adds to the estimate
    m = client.patch('/api/v1/usage/', {'topup': 50}, format='json').data['model']
    assert m['remaining'] == 72.49 and m['events'][0]['kind'] == 'topup'
    # stop level pauses NEW analyses only; blank turns it off
    client.patch('/api/v1/usage/', {'stop_below': 80}, format='json')
    f = SimpleUploadedFile('a.txt', b'Revenue 2025 grew strongly. ' * 20)
    client.post(f'/api/v1/deals/{d.id}/files/', {'file': f}, format='multipart')
    r = client.post(f'/api/v1/deals/{d.id}/analyze/', {}, format='json')
    assert r.status_code == 409 and r.data['code'] == 'credit_paused'
    assert client.post(f'/api/v1/deals/{d.id}/analyze/', {'override_credit': True}, format='json').status_code == 202
    client.patch('/api/v1/usage/', {'stop_below': ''}, format='json')
    assert client.get('/api/v1/usage/').data['settings']['stop_below'] is None
    # re-sync with the Console logs the drift between estimate and reality
    m = client.patch('/api/v1/usage/', {'console_balance': 70}, format='json').data['model']
    assert m['remaining'] == 70 and m['events'][0]['estimate'] == 72.49


def test_doc_roles():
    from apps.deals.roles import guess_role
    assert guess_role('1.1.1_Project BLADE - Confidential Information Presentation.pdf') == 'cim'
    assert guess_role('2.2.1_Project Blade - Financial Due Diligence Report.pdf') == 'qoe'
    assert guess_role('2.3.1_Project Blade - Market Study.pdf') == 'market'
    assert guess_role('1.2.1_Project Blade - Net Returns Model.xlsx') == 'model'
    assert guess_role('1.6.1_Project Blade - Transaction Structure.pdf') == 'structure'
    assert guess_role('26-07_Project_Blade_Co-investor Memo_vff.pdf') == 'sponsor_memo'


def test_memo_versions(client, monkeypatch):
    monkeypatch.setattr(engine, 'ask', fake_ask)
    monkeypatch.setattr(engine, 'preflight', lambda: None)
    did = client.post('/api/v1/deals/', {'name': 'Versioned Co'}, format='json').data['id']
    client.post(f'/api/v1/deals/{did}/files/', {'file': SimpleUploadedFile('cim.txt', b'Revenue 2025 120m. ' * 20)}, format='multipart')
    for _ in range(2):
        client.post(f'/api/v1/deals/{did}/analyze/', {}, format='json')
        engine.run_job(engine.claim_next())
    r = client.get(f'/api/v1/deals/{did}/memo/').data
    assert len(r['versions']) == 2 and r['version']['is_latest'] and r['version']['number'] == 2
    old = r['versions'][1]
    r2 = client.get(f'/api/v1/deals/{did}/memo/?version={old["id"]}').data
    assert r2['version']['number'] == 1 and not r2['version']['is_latest']
    assert client.get(f'/api/v1/deals/{did}/').data['memo_count'] == 2


def test_ask_continues_cut_off_replies(settings, db, monkeypatch):
    """A reply that hits max_tokens is continued, not truncated; an empty one is retried with more room."""
    import types
    import anthropic
    settings.ANTHROPIC_API_KEY = 'sk-ant-test'
    d = Deal.objects.create(name='Ask Co')
    job = engine.queue(d)
    script = [('', 'max_tokens'), ('Part one of the fact sheet ', 'max_tokens'), ('and part two. Done.', 'end_turn')]
    seen = []

    class Stream:
        def __init__(self, kw):
            seen.append(kw)
            self.text, self.stop = script.pop(0)
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            u = types.SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0, server_tool_use=None)
            blocks = [types.SimpleNamespace(type='text', text=self.text)] if self.text else []
            return types.SimpleNamespace(content=blocks, stop_reason=self.stop, usage=u)

    class Client:
        def __init__(self, **kw):
            self.messages = types.SimpleNamespace(stream=lambda **kw: Stream(kw))
    monkeypatch.setattr(anthropic, 'Anthropic', Client)
    out = engine.ask(job, model='claude-haiku-5-5', system='s', content=[{'type': 'text', 'text': 'x'}], max_tokens=1000, label='digest t')
    assert out == 'Part one of the fact sheet and part two. Done.'
    assert seen[1]['max_tokens'] == 2000                       # empty reply → retried with more room
    assert seen[2]['messages'][-1]['content'] == engine.CONTINUE  # cut-off reply → continued
    assert seen[0]['thinking'] == {'type': 'disabled'}            # reading runs without thinking on Haiku 5.5


def test_thinking_options():
    assert engine.thinking_opts('claude-haiku-5-5', 12000, False) == ({'thinking': {'type': 'disabled'}}, 12000)
    assert engine.thinking_opts('claude-sonnet-5-5', 20000, False) == ({'thinking': {'type': 'between_tools'}}, 20000)
    extra, mt = engine.thinking_opts('claude-sonnet-5-5', 32000, True)
    assert 'thinking' not in extra and mt == 48000                # reasoning stages keep thinking + extra room
    extra, mt = engine.thinking_opts('claude-opus-5-5', 12000, False)
    assert extra == {'output_config': {'effort': 'low'}} and mt == 28000   # Opus can't switch thinking off


def test_run_without_data_room(client, monkeypatch):
    """Venture deals often have no VDR: name only → web-only analysis, no file reading, facts from public research."""
    seen = []

    def ask(job, **kw):
        seen.append(kw['label'])
        if kw['label'] == 'integrate':
            assert 'Data room: NONE' in json.dumps(kw['content'])
            return 'Needs audited revenue.\n```json\n' + json.dumps({'one_liner': 'Edge AI DCs', 'ev': '$2.2bn',
                   'facts': [{'k': 'Post-money', 'v': '$2.21bn', 'src': 'Press'}]}) + '\n```'
        return fake_ask(job, **kw)
    monkeypatch.setattr(engine, 'ask', ask)
    monkeypatch.setattr(engine, 'preflight', lambda: None)
    did = client.post('/api/v1/deals/', {'name': 'Armada', 'website': 'armada.ai', 'track': 'vg'}, format='json').data['id']
    assert client.post(f'/api/v1/deals/{did}/analyze/', {}, format='json').status_code == 202
    job = engine.claim_next(); engine.run_job(job); job.refresh_from_db()
    assert job.status == 'done', job.error
    assert not any(x.startswith('digest') for x in seen) and 'integrate' in seen
    d = client.get(f'/api/v1/deals/{did}/').data
    assert d['facts'][0]['v'] == '$2.21bn' and 'No data-room access' in d['research']
    assert all(r['in_cim'] == 'n/a' for r in d['risk_items']['risks'])


def test_comments_and_revise_only_run(client, monkeypatch):
    """Comments made while reading → a cheap revise run: re-score + rewrite only affected sections, no research."""
    from apps.deals.models import MemoComment, MemoVersion
    monkeypatch.setattr(engine, 'preflight', lambda: None)
    monkeypatch.setattr(engine, 'ask', lambda job, **kw: ('ok\n```json\n{"facts": []}\n```' if kw['label'] == 'integrate'
                                                         else fake_ask(job, **kw)))
    did = client.post('/api/v1/deals/', {'name': 'Rev Co', 'track': 'buyout'}, format='json').data['id']
    client.post(f'/api/v1/deals/{did}/analyze/', {}, format='json')
    job = engine.claim_next(); engine.run_job(job)
    d = Deal.objects.get(pk=did)
    d.memo_html = d.memo_html.replace('<footer', '<h2>4 · The transaction &amp; key findings</h2><p>Old findings.</p>'
                                     '<h2>7 · Verdict</h2><p>Old verdict.</p><footer', 1)
    d.save()
    assert client.post(f'/api/v1/deals/{did}/revise/', {}, format='json').status_code == 400        # no comments yet
    r = client.post(f'/api/v1/deals/{did}/comments/', {'text': 'Management has run two prior exits; not a gap.',
                    'stance': 'disagree', 'quote': 'Old findings.', 'section': '4 · The transaction', 'via': 'voice'}, format='json')
    assert r.status_code == 201 and r.data['status'] == 'open'
    cid = r.data['id']
    assert client.get(f'/api/v1/deals/{did}/').data['open_comments'] == 1
    calls = []

    def revise_ask(job, **kw):
        calls.append(kw['label'])
        assert 'Management has run two prior exits' in json.dumps(kw['content'])
        if kw['label'] == 'revise score':
            data = dict(Deal.objects.get(pk=did).scorecard)
            data['changes'] = [{'criterion': 'x', 'from': 5, 'to': 6, 'why': 'mgmt', 'comment_ids': [cid]}]
            return '```json\n' + json.dumps(data) + '\n```'
        return ('```html\n<h2>4 · The transaction &amp; key findings</h2><p>New findings with <span class="src mgmt">DEAL LEAD</span>.</p>\n```\n'
                '```json\n' + json.dumps({'responses': [{'id': cid, 'response': 'Finding 3 rewritten'}], 'summary': 's'}) + '\n```')
    monkeypatch.setattr(engine, 'ask', revise_ask)
    n0 = MemoVersion.objects.filter(deal_id=did).count()
    assert client.post(f'/api/v1/deals/{did}/revise/', {}, format='json').status_code == 202
    job = engine.claim_next(); engine.run_job(job); job.refresh_from_db()
    assert job.status == 'done', job.error
    assert [c for c in calls if c not in ('memo check', 'memo fix', 'changes', 'spider')] == ['revise score', 'revise memo']   # no digest / research / risk / integrate
    d = Deal.objects.get(pk=did)
    assert 'New findings' in d.memo_html and '<p>Old findings.</p>' not in d.memo_html and 'Old verdict' in d.memo_html
    assert 'Deal lead review — comments applied' in d.memo_html and 'Finding 3 rewritten' in d.memo_html
    assert MemoVersion.objects.filter(deal_id=did).count() == n0 + 1
    c = MemoComment.objects.get(pk=cid)
    assert c.status == 'applied' and c.applied_in_id == d.memos.first().id
    assert client.patch(f'/api/v1/deals/{did}/comments/{cid}/', {'text': 'x'}, format='json').status_code == 400
    from apps.audit.models import AuditEvent
    assert AuditEvent.objects.filter(action='memo.comment', deal_id=did).exists()
    assert AuditEvent.objects.filter(action='analysis.revised', deal_id=did).exists()


def test_three_frameworks_buyout_cv(client):
    from apps.deals import frameworks, prompts
    b, cv = frameworks.get('buyout'), frameworks.get('cv')
    assert (b.name, cv.name) == ('ADCG Buyout', 'ADCG CV')
    bn = [x['name'] for x in b.config['sections']]
    cn = [x['name'] for x in cv.config['sections']]
    assert 'Sponsor Quality' in bn and 'Trophy Asset' not in bn and 'Trophy Asset' in cn and 'Sponsor Quality' not in cn
    al = next(x for x in b.config['sections'] if x['name'] == 'Alignment')
    assert all('sponsor' not in c['name'].lower() for c in al['criteria'])
    assert sum(x['weight'] for x in b.config['sections']) == 100
    assert 'ADCG CV' in prompts.framework('cv') and 'Sponsor Quality' in prompts.framework('buyout')
    assert '"cv"' in prompts.OVERVIEW_TASK and 'cv' in prompts.SCORE_TASK


def test_house_preferences_adjust_and_prompt(client):
    from apps.deals import frameworks, prompts
    from apps.deals.scoring import score
    h = frameworks.house_cfg('buyout')
    ids = [p['id'] for p in h['preferences']]
    assert 'marquee-gps' in ids and 'frontier-selective' not in ids          # frontier applies to VG only
    assert 'frontier-selective' in [p['id'] for p in frameworks.house_cfg('vg')['preferences']]
    txt = prompts.framework('buyout')
    assert 'ADCG HOUSE PREFERENCES' in txt and 'house_fit' in txt
    crit = lambda n: [{'name': f'{n} {i}', 'score': 6} for i in range(3)]
    deal = {'deal': {'name': 'X'}, 'sections': [{'name': n, 'weight': w, 'criteria': crit(n)} for n, w in
            [('Sector Focus', 15), ('Sponsor Quality', 20), ('Business Quality', 25), ('Valuation & Leverage', 25), ('Alignment', 15)]],
            'house_fit': [{'id': i, 'fit': 2, 'why': 'fits'} for i in ids]}
    summary, frag, clean = score(deal, 'buyout', frameworks.get('buyout').config, h)
    assert summary['framework_overall'] == 6.0 and summary['house_adj'] == 0.5 and summary['overall'] == 6.5
    assert clean['house']['items'][0]['fit'] == 2 and 'ADCG preferences adjustment' in frag
    deal['house_fit'] = [{'id': ids[0], 'fit': -2}]                         # only one rated → full weight on it
    summary, _, _ = score(deal, 'buyout', frameworks.get('buyout').config, h)
    assert summary['house_adj'] == -0.5
    r = client.get('/api/v1/frameworks/house/')
    assert r.status_code == 200 and len(r.data['config']['preferences']) == 5


def test_gp_tiers_score_sponsor_and_secondary(client):
    from apps.deals import frameworks
    from apps.deals.scoring import score
    g = frameworks.get('gps')
    cfg = dict(g.config)
    cfg['sponsor_tiers'][0]['members'] = [{'name': 'TPG', 'domain': 'tpg.com'}, 'Hellman & Friedman']
    cfg['sponsor_tiers'][1]['members'] = []
    cfg['sponsor_tiers'][2]['members'] = [{'name': 'The Sterling Group', 'domain': 'sterling-group.com'}]
    cfg['secondary_tiers'][1]['members'] = []
    cfg['secondary_tiers'][0]['members'] = [{'name': 'Ares Management', 'domain': 'aresmgmt.com', 'aliases': ['Ares']}]
    frameworks.save('gps', config=cfg, guidance='', name=g.name, description=g.description, note='t', user=None)
    gps = frameworks.gps_cfg()
    cv = frameworks.get('cv').config
    al = next(s for s in cv['sections'] if s['name'] == 'Alignment')
    assert [c.get('auto') for c in al['criteria']][:2] == ['sponsor_tier', 'secondary_tier']
    assert any(c.get('auto') == 'sponsor_tier' for s in frameworks.get('buyout').config['sections'] for c in s['criteria'])
    crit = lambda s: [{'name': c['name'], 'auto': c.get('auto'), 'score': 6} for c in s['criteria']]
    deal = {'deal': {'name': 'X'}, 'sponsor_gp': 'TPG Capital', 'sponsor_gp_domain': 'https://www.tpg.com/', 'secondary_lead': 'Ares',
            'sections': [{'name': s['name'], 'weight': s['weight'], 'criteria': crit(s)} for s in cv['sections']]}
    _, _, clean = score(deal, 'cv', cv, None, gps)
    al = next(s for s in clean['sections'] if s['name'] == 'Alignment')
    assert al['criteria'][0]['score'] == 9 and 'Tier 1' in al['criteria'][0]['rationale']
    assert al['criteria'][1]['score'] == 9 and 'P1' in al['criteria'][1]['rationale']
    assert 'tpg.com' in al['criteria'][0]['rationale']
    deal['sponsor_gp'], deal['sponsor_gp_domain'], deal['secondary_lead'] = 'Unknown Partners', '', ''
    _, _, clean = score(deal, 'cv', cv, None, gps)
    al = next(s for s in clean['sections'] if s['name'] == 'Alignment')
    assert al['criteria'][0]['score'] == 6                                 # not listed → the scorer's own score stands
    # identity, not words: a different Sterling (its own website) is NOT The Sterling Group; a bare shared word isn't either
    for nm, dom in (('Sterling Investment Partners', 'sterlinglp.com'), ('Sterling', ''), ('TPG Capital', '')):
        deal['sponsor_gp'], deal['sponsor_gp_domain'] = nm, dom
        _, _, clean = score(deal, 'cv', cv, None, gps)
        assert next(s for s in clean['sections'] if s['name'] == 'Alignment')['criteria'][0]['score'] == 6, nm
    deal['sponsor_gp'], deal['sponsor_gp_domain'] = 'Sterling Group', ''   # exact name / alias still matches
    _, _, clean = score(deal, 'cv', cv, None, gps)
    assert next(s for s in clean['sections'] if s['name'] == 'Alignment')['criteria'][0]['score'] == 5
    stored = frameworks.gps_cfg()['sponsor_tiers'][0]['members']
    assert stored[1] == {'name': 'Hellman & Friedman', 'domain': ''} and stored[0]['domain'] == 'tpg.com'
    text = __import__('apps.deals.prompts', fromlist=['x']).framework('cv')
    assert 'ADCG GP TIERS' in text and 'Hellman & Friedman' in text and 'TPG (tpg.com)' in text and 'DUAL MANAGER CHECK' in text
    assert 'sponsor_gp_domain' in text
    assert 'ADCG GP TIERS' not in __import__('apps.deals.prompts', fromlist=['x']).framework('vg')


def test_gp_entities_defaults_vg_matching_and_lookup(client, monkeypatch):
    from apps.deals import frameworks, suggest
    from apps.deals.framework import gp_entities as gpe
    from apps.deals.scoring import assign_tiers
    g = frameworks.get('gps').config
    t1 = {m['domain'] for m in g['sponsor_tiers'][0]['members']}
    assert {'gtcr.com', 'cdr-inc.com', 'synova.pe', 'capvest.com'} <= t1 and len(t1) == 19
    t2 = g['sponsor_tiers'][1]['members']
    assert len(t2) == 47 and all(m['domain'] for m in t2)
    p1 = {m['domain'] for m in g['secondary_tiers'][0]['members']}
    assert {'lexingtonpartners.com', 'alpinvest.com', 'lgtcp.com', 'leonardgreen.com'} <= p1 and len(p1) == 8
    assert len(g['secondary_tiers'][1]['members']) == 10
    vg = frameworks.get('vg').config['tiers']
    assert all(isinstance(m, dict) for t in vg for m in t['members'])
    inv = [{'name': 'Founders Fund LLC', 'domain': 'foundersfund.com', 'tier': 'X'},
           {'name': 'Founders Capital', 'domain': 'founderscap.example', 'tier': 'X'},
           {'name': 'Google', 'tier': 'X'}]
    assign_tiers(inv, vg)
    assert [i['tier'] for i in inv] == ['T1', 'X', 'S']
    # old string members still load (personal copies saved before entities)
    assert gpe.as_member('NVentures / NVIDIA') == {'name': 'NVentures', 'domain': 'nvidia.com', 'aliases': ['NVIDIA']}
    monkeypatch.setattr(suggest, 'external', lambda q: [{'name': 'GTCR LLC', 'domain': 'gtcr.com', 'source': 'clearbit'},
                                                         {'name': 'Graycliff Partners', 'domain': 'graycliffpartners.com', 'source': 'clearbit'}])
    from apps.users.models import User
    u = User.objects.create_user(username='gl', password='pw-long-enough-1')
    client.force_login(u)
    from rest_framework.test import APIClient
    api = APIClient(); api.force_authenticate(u)
    r = api.get('/api/v1/frameworks/gp-lookup/?q=gtcr').json()['results']
    assert r[0]['domain'] == 'gtcr.com' and r[0]['listed'] == ['Buyout sponsors · Tier 1']
    assert any(x['domain'] == 'graycliffpartners.com' and not x['listed'] for x in r)
    # proposals describe GP tier moves in plain English
    new = __import__('copy').deepcopy(g)
    gt = new['sponsor_tiers'][0]['members'].pop(0)
    new['sponsor_tiers'][1]['members'].append(gt)
    assert any('moves Inflexion Tier 1 → Tier 2' in x for x in frameworks.diff('gps', g, new))


def test_memo_pdf_download_named_after_asset(client, monkeypatch):
    from apps.deals import memo_pdf
    from apps.deals.models import Deal, MemoVersion
    from apps.audit.models import AuditEvent
    seen = {}
    monkeypatch.setattr(memo_pdf, 'render', lambda html: seen.setdefault('html', memo_pdf.prepare(html)) and b'%PDF-1.7 fake')
    d = Deal.objects.create(name='KSFM Solutions')
    assert client.get(f'/api/v1/deals/{d.id}/memo/pdf/').status_code == 404
    MemoVersion.objects.create(deal=d, html='<html><head><style>@page{size:A4;margin:12mm}body{background:#fff}</style></head><body>x</body></html>')
    MemoVersion.objects.create(deal=d, html='<html><head></head><body>y</body></html>')
    r = client.get(f'/api/v1/deals/{d.id}/memo/pdf/')
    assert r.status_code == 200 and r['Content-Type'] == 'application/pdf' and r.content.startswith(b'%PDF')
    assert 'KSFM Solutions' in r['Content-Disposition'] and 'Mindari IC memo v2.pdf' in r['Content-Disposition']
    first = MemoVersion.objects.filter(deal=d).order_by('created_at').first()
    r = client.get(f'/api/v1/deals/{d.id}/memo/pdf/?version={first.id}')
    assert 'v1.pdf' in r['Content-Disposition']
    assert '#f6f4ee' in seen['html'] and 'margin:12mm' not in seen['html'] and 'print-color-adjust: exact' in seen['html']
    assert AuditEvent.objects.filter(action='memo.download_pdf').exists()


def test_memo_brief_sections_and_small_source_tags(client):
    from apps.deals import prompts, memo_css
    from apps.deals.models import Deal, MemoVersion
    bp = prompts.fw('memo_blueprint.md')
    assert 'WHERE EACH PART COMES FROM' in bp and 'Industry primer' in bp and 'technology primer' not in bp
    for track, secs in (('buyout', ['Sector Focus', 'Sponsor Quality']), ('cv', ['Trophy Asset']), ('vg', ['Theme'])):
        tasks = ' '.join(t for _, t in prompts.memo_tasks(track, secs))
        for h in ('1 · Deal Overview', '3 · Industry Primer and Independent Market Assessment', '5 · Value Creation Plan',
                  '6 · Financials and Business Plan', '8 · Returns Analysis and Independent Sensitivities',
                  'II · Investment Pros and Cons', 'IV · Recommendation and Next Steps', 'A.2 · Definitions and Methodology',
                  'III.1 · ' + secs[0], prompts.scoring_title(track), 'ADCG independent review'):
            assert h in tasks, (track, h)
    assert 'CV ECONOMICS' in prompts.OVERVIEW_TASK and 'LIQUIDATION PREFERENCE' in prompts.OVERVIEW_TASK and '{deal_terms}' not in prompts.OVERVIEW_TASK
    assert 'REPLICATED EXACTLY' in prompts.INTEGRATE_TASK and 'CONTEST' in prompts.RESEARCH_TASK and 'ADCG INDEPENDENT REVIEW' in prompts.INTEGRATE_TASK
    assert 'The memo structure' in bp and 'Returns Analysis and Independent Sensitivities' in bp
    d = Deal.objects.create(name='KSFM Solutions')
    MemoVersion.objects.create(deal=d, html='<html><head><style>.src{font-size:9.5px}</style></head><body>x</body></html>')
    html = client.get(f'/api/v1/deals/{d.id}/memo/').json()['html']
    assert 'memo-css-patch' in html and html.count('memo-css-patch') == 1 and memo_css.patch(html) == html


def test_deal_specific_factors_and_score_panel():
    """Framework sections share 90%; 10% goes to factors the scorer picks for the deal; Part III opens with the score."""
    from apps.deals.framework.defaults import BUYOUT_CONFIG, VG_CONFIG
    from apps.deals.scoring import score_header, DS_NAME
    from apps.deals import frameworks, prompts
    assert BUYOUT_CONFIG['deal_specific']['weight'] == 10 and VG_CONFIG['deal_specific']['weight'] == 10
    deal = json.loads(json.dumps(BUYOUT))
    deal['deal_specific'] = [{'name': 'Patent cliff', 'why': 'two blockbusters lose exclusivity in 2028', 'score': 4, 'rationale': 'r'},
                             {'name': 'Pipeline depth', 'score': 7, 'rationale': 'r'}]
    s, frag, clean = score(deal, 'buyout', BUYOUT_CONFIG)
    secs = {x['name']: x for x in clean['sections']}
    assert secs[DS_NAME]['weight'] == 10 and abs(sum(x['weight'] for x in clean['sections']) - 100) < 0.05
    assert 'two blockbusters' in secs[DS_NAME]['criteria'][0]['rationale']
    assert 'III.7 · Framework Scoring Summary' in frag          # 5 framework sections + deal-specific, then the summary
    s0, _, clean0 = score(BUYOUT, 'buyout', BUYOUT_CONFIG)       # no factors returned → framework weights unchanged
    assert DS_NAME not in {x['name'] for x in clean0['sections']}
    head = score_header(clean, s, 'buyout')
    assert 'sc-head' in head and f'{s["overall"]:.2f}' in head and 'Patent cliff' in head
    assert 'DEAL-SPECIFIC FACTORS' in frameworks.render(type('F', (), {'config': BUYOUT_CONFIG, 'key': 'buyout', 'name': 'ADCG Buyout',
                                                                       'version': 1, 'description': ''})())
    assert 'flagged_by' in prompts.RISK_TASK and 'tariffs' in prompts.RISK_TASK and 'WHAT LOOKS OVERSTATED' in prompts.INTEGRATE_TASK


@pytest.mark.django_db
def test_rerun_replaces_headline_figures():
    """A re-run's latest materials overwrite a ledger deal's EV / multiple / leverage / sponsor and log the change."""
    from apps.deals.models import AnalysisJob
    d = Deal.objects.create(name='Circet Group', ev='~€3.25bn', multiple='~9.1–9.5×', leverage='~6.0×', sponsor='ICG', legacy=True)
    from apps.deals.models import AnalysisJob
    job = AnalysisJob.objects.create(deal=d, model="claude-sonnet-5-5")
    engine.refresh_headline(job, d, {'ev': '€3.6bn', 'multiple': '10.2×', 'leverage': '5.1×', 'sponsor': 'ICG / CVC',
                                     'facts': [{'k': 'Enterprise value', 'v': '€3.6bn', 'src': 'IM'}]})
    assert (d.ev, d.multiple, d.leverage, d.sponsor) == ('€3.6bn', '10.2×', '5.1×', 'ICG / CVC') and d.facts[0]['v'] == '€3.6bn'
    job.refresh_from_db()
    log_txt = json.dumps(job.log, ensure_ascii=False)
    assert 'EV ~€3.25bn → €3.6bn' in log_txt and 'Leverage ~6.0× → 5.1×' in log_txt


def test_marquee_cluster_floors_and_co_sponsor():
    """VG: one tier-1 manager ≥ 8, two ≥ 9, small unlisted VCs never drag the score down. Buyout: the stronger of two
    sponsors sets the sponsor-tier score."""
    from apps.deals.scoring import marquee, apply_gp_tiers
    from apps.deals.framework.defaults import VG_CONFIG, GPS_CONFIG
    small = [{'name': f'Seed fund {i}', 'tier': 'X', 'role': 'part'} for i in range(6)]
    one = [{'name': 'Sequoia', 'tier': 'T1', 'role': 'part'}] + small
    two = one + [{'name': 'Founders Fund', 'tier': 'T1', 'role': 'part'}]
    assert marquee(one, VG_CONFIG)[1] >= 8.0 and marquee(two, VG_CONFIG)[1] >= 9.0
    assert marquee(small, VG_CONFIG)[1] < 8.0
    good3 = [{'name': n, 'tier': 'T2', 'role': 'part'} for n in ('Coatue', 'ICONIQ', 'IVP')]
    assert marquee(good3, VG_CONFIG)[1] >= 8.0
    d = {'sponsor_gp': 'Unknown Partners', 'sponsor_gp_domain': 'unknown-partners.example',
         'co_sponsor_gp': 'GTCR', 'co_sponsor_gp_domain': 'gtcr.com',
         'sections': [{'name': 'Sponsor Quality', 'criteria': [{'name': 'Sponsor tier', 'auto': 'sponsor_tier', 'score': None, 'rationale': ''}]}]}
    apply_gp_tiers(d, GPS_CONFIG)
    c = d['sections'][0]['criteria'][0]
    assert c['score'] == 9.0 and 'Co-sponsor' in c['rationale'] and d['gp_tiers']['sponsor_tier']['firm'] == 'GTCR'



def _track_record_xlsx() -> bytes:
    import io, datetime as dt, openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Funds'
    ws.append(['Fund', 'Vintage', 'Fund Size', 'Net IRR', 'Net TVPI', 'DPI'])
    ws.append(['Fund I', 2016, 375, 0.719, 4.0, 2.9]); ws.append(['Fund II', 2019, 850, 0.31, 2.1, 0.8])
    d = wb.create_sheet('Deals')
    d.append(['Company', 'Fund', 'Sector', 'Deal Lead', 'Investment Date', 'Exit Date', 'Invested', 'Realized', 'Unrealized'])
    rows = [('Alpha', 'Fund I', 'Software', 'A', dt.date(2016, 5, 1), dt.date(2020, 6, 1), 40, 400, 0),
            ('Beta', 'Fund I', 'Software', 'B', dt.date(2017, 3, 1), dt.date(2021, 6, 1), 30, 90, 0),
            ('Gamma', 'Fund I', 'Industrials', 'A', dt.date(2017, 9, 1), dt.date(2022, 6, 1), 50, 20, 0),
            ('Delta', 'Fund II', 'Healthcare', 'C', dt.date(2019, 4, 1), None, 60, 10, 110),
            ('Epsilon', 'Fund II', 'Industrials', 'B', dt.date(2020, 2, 1), None, 45, 0, 40),
            ('Zeta', 'Fund II', 'Software', 'C', dt.date(2020, 8, 1), dt.date(2024, 3, 1), 35, 105, 0)]
    for r in rows:
        d.append(list(r))
    d.append(['Total', '', '', '', None, None, 260, 625, 150])
    b = io.BytesIO(); wb.save(b)
    return b.getvalue()


def test_fund_analytics_workbook_and_memo_block():
    """Fund Manager Evaluation: the portfolio workbook is parsed and analysed by the app (not the model)."""
    import datetime as dt
    from apps.deals import fund_analytics as fa, prompts
    r = fa.read_workbook(_track_record_xlsx())
    assert len(r['deals']) == 6 and r['funds'][0]['net_irr'] == 0.719 and r['sheet'] == 'Deals'
    a = fa.compute(r, as_of=dt.date(2026, 9, 30))
    o = a['overall']
    assert o['n'] == 6 and o['moic'] == round((625 + 150) / 260, 2)
    assert a['ex_top_2']['excluded'] == ['Alpha', 'Zeta'] and a['ex_top_2']['moic'] < o['moic']
    assert o['loss_ratio'] == round((50 + 45) / 260, 3)            # Gamma 0.4x, Epsilon 0.89x
    assert set(a['by_sector']) == {'Software', 'Industrials', 'Healthcare'} and o['irr'] is not None
    blk = fa.memo_block(a)
    assert 'class="fa"' in blk and blk.count('<figure class="fig">') >= 5 and 'Excluding top 2' in blk
    assert 'Alpha' in fa.dashboard_html('Test Fund III', a) and 'loss ratio' in fa.brief(a)
    tasks = ' '.join(t for _, t in prompts.memo_tasks('fund', ['Strategy & Positioning', 'Track Record']))
    for h in ('1 · Introduction to the Manager', '3 · Track Record', '4 · Underlying Portfolio Analysis',
              '5 · Team and Management Biographies', '6 · Independent Background Verification', '7 · DDQ Check',
              '8 · Operational Due Diligence', '9 · Market Standing and Peer Ranking', 'III.1 · Strategy &amp; Positioning'):
        assert h in tasks, h
    assert prompts.task('integrate', 'fund') is prompts.FUND_INTEGRATE_TASK and prompts.task('integrate', 'buyout') is prompts.INTEGRATE_TASK


@pytest.mark.django_db
def test_fund_framework_and_dashboard_endpoint(client):
    from apps.deals import frameworks, engine
    fw = frameworks.get('fund')
    assert fw.name == 'ADCG Fund Manager Evaluation' and sum(s['weight'] for s in fw.config['sections']) == 100
    assert 'TRACK RECORD' in frameworks.prompt_text('fund').upper()
    d = Deal.objects.create(name='Test Capital Fund IV', track='fund', track_resolved='fund')
    assert client.get(f'/api/v1/deals/{d.id}/dashboard/').status_code == 404
    from apps.deals import fund_analytics as fa
    d.analytics = fa.dumps(fa.compute(fa.read_workbook(_track_record_xlsx())))
    d.save()
    r = client.get(f'/api/v1/deals/{d.id}/dashboard/')
    assert r.status_code == 200 and b'Alpha' in r.content and 'track-record dashboard' in r['Content-Disposition']
    part = '<h2>4 · Underlying Portfolio Analysis</h2><p>text</p>'
    assert engine.insert_analytics(part, d.analytics).index('class="fa"') > part.index('</h2>')


def test_fund_vintage_quartiles():
    """Each fund is placed against its own vintage thresholds; the manager's claim is checked; missing = not assessed."""
    import datetime as dt
    from apps.deals import fund_analytics as fa, engine
    funds = [{'fund': 'Fund I', 'vintage': 2016, 'net_irr': 0.25, 'net_tvpi': 2.4, 'dpi': 1.9, 'quartile': 'Top quartile'},
             {'fund': 'Fund II', 'vintage': 2019, 'net_irr': '11%', 'net_tvpi': 1.6, 'dpi': 0.6, 'quartile': '1st quartile'},
             {'fund': 'Fund III', 'vintage': 2023, 'net_irr': 0.08, 'net_tvpi': 1.1, 'dpi': 0.0, 'quartile': ''}]
    bm = [{'fund': 'Fund I', 'vintage': 2016, 'peer_group': 'Europe buyout', 'source': 'Test benchmark', 'as_of': 'Q2 2026', 'origin': 'web',
           'net_irr': {'uq': '20%', 'med': '14%', 'lq': '8%'}, 'net_tvpi': {'uq': 2.2, 'med': 1.8, 'lq': 1.4}, 'dpi': {'uq': 1.8, 'med': 1.3, 'lq': 0.9}},
          {'vintage': 2019, 'peer_group': 'Europe buyout', 'source': 'Test benchmark', 'origin': 'materials',
           'net_irr': {'uq': 0.19, 'med': 0.13, 'lq': 0.07}, 'net_tvpi': {'uq': 1.9, 'med': 1.5, 'lq': 1.25}}]
    q = fa.benchmark(funds, bm, as_of=dt.date(2026, 9, 30))
    r1, r2, r3 = q['rows']
    assert r1['q'] == 1 and r1['claim_check'] == 'confirmed' and r1['metrics']['dpi']['q'] == 1
    assert r2['q_irr'] == 3 and r2['q_tvpi'] == 2 and r2['claim_check'] == 'overstated'   # matched by vintage
    assert r2['metrics']['dpi']['thr'] is None and r3['benchmark'] is None and r3['too_early']
    assert q['summary']['overstated'] == ['Fund II'] and q['summary']['no_benchmark'] == ['Fund III'] and q['peer_group'] == 'Europe buyout'
    blk = fa.quartile_block(q)
    assert 'fa-q' in blk and blk.count('<svg') == 2 and 'Overstated' in blk and 'No vintage benchmark found for' in blk
    assert 'OVERSTATED' in fa.quartile_brief(q) and 'NO BENCHMARK' in fa.quartile_brief(q)
    part = '<h2>3 · Track Record</h2><p>x</p>'
    assert engine.insert_quartiles(part, {'quartiles': q}).index('fa-q') > part.index('</h2>')
    bad = fa.benchmark(funds[:1], [{'fund': 'Fund I', 'net_irr': {'uq': 0.1, 'med': 0.2, 'lq': 0.05}}])   # inconsistent → unused
    assert bad['rows'][0]['q'] is None


def test_backend_compiles_on_production_python():
    """Production runs Python 3.11 (Dockerfile): newer syntax (e.g. backslashes inside f-string expressions) takes the
    whole site down at start-up. Compile every backend module with 3.11 when it is installed."""
    import shutil, subprocess, pathlib
    py = shutil.which('python3.11')
    if not py:
        pytest.skip('python3.11 not installed')
    root = pathlib.Path(__file__).resolve().parents[1]
    files = [str(p) for p in root.rglob('*.py') if 'site-packages' not in str(p) and 'node_modules' not in str(p)]
    code = 'import sys, ast\nbad = []\nfor f in sys.argv[1:]:\n    try:\n        compile(open(f, encoding="utf-8").read(), f, "exec")\n    except SyntaxError as e:\n        bad.append(f"{f}:{e.lineno} {e.msg}")\nprint("\\n".join(bad))\nsys.exit(1 if bad else 0)'
    r = subprocess.run([py, '-c', code, *files], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


@pytest.mark.django_db
def test_update_with_new_files_only(client, monkeypatch):
    """Two more files after the memo exists → an UPDATE run: read only the new files, work out what changed, re-score,
    rewrite only the affected sections. No overview / research / risk / integrate."""
    from apps.deals.models import MemoVersion
    monkeypatch.setattr(engine, 'preflight', lambda: None)
    monkeypatch.setattr(engine, 'ask', fake_ask)
    did = client.post('/api/v1/deals/', {'name': 'Upd Co', 'track': 'buyout'}, format='json').data['id']
    f0 = SimpleUploadedFile('cim.txt', ('CIM revenue 2025 EBITDA 41.8 ' * 20).encode(), content_type='text/plain')
    client.post(f'/api/v1/deals/{did}/files/', {'file': f0}, format='multipart')
    client.post(f'/api/v1/deals/{did}/analyze/', {}, format='json')
    job = engine.claim_next(); engine.run_job(job); job.refresh_from_db()
    assert job.status == 'done', job.error
    d = Deal.objects.get(pk=did)
    d.memo_html = d.memo_html.replace('<footer', '<h2>6 · Financials and Business Plan</h2><p>EBITDA 41.8 (old model).</p>'
                                     '<h2>7 · Valuation Analysis</h2><p>Untouched.</p><footer', 1)
    d.save()
    assert client.post(f'/api/v1/deals/{did}/update/', {}, format='json').status_code == 400     # no new files yet
    f1 = SimpleUploadedFile('Model v2 (Nov).txt', ('Updated model revenue 2026 EBITDA 45.0 ' * 20).encode(), content_type='text/plain')
    assert client.post(f'/api/v1/deals/{did}/files/', {'file': f1}, format='multipart').status_code == 201
    calls = []

    def upd_ask(job, **kw):
        calls.append(kw['label'])
        c = json.dumps(kw['content'])
        if kw['label'].startswith('digest'):
            return fake_ask(job, **kw)
        if kw['label'] == 'update':
            assert 'Model v2 (Nov).txt' in c and '<current_memo_text>' in c and 'EBITDA 41.8 (old model)' in c
            assert 'cim.txt' not in c.split('<new_materials>')[1]                      # only the NEW file is "new"
            return ('## What changes\n| EBITDA | 41.8 | 45.0 | Model v2 |\n```json\n' + json.dumps(
                {'summary': 'Model v2 lifts FY26 EBITDA to 45.0', 'changes': [{'item': 'EBITDA', 'before': '41.8', 'now': '45.0', 'source': 'Model v2'}],
                 'answered': ['FY26 plan bridge'], 'headline': {'ev': '€1.1bn', 'facts': []}}) + '\n```')
        assert '<new_materials_update>' in c and 'EBITDA | 41.8 | 45.0' in c
        if kw['label'] == 'revise score':
            return '```json\n' + json.dumps(dict(Deal.objects.get(pk=did).scorecard, changes=[])) + '\n```'
        return ('```html\n<h2>6 · Financials and Business Plan</h2><p>EBITDA 45.0 <span class="src im">MODEL v2</span>.</p>\n```\n'
                '```json\n{"responses": [], "summary": "Financials updated to Model v2"}\n```')
    monkeypatch.setattr(engine, 'ask', upd_ask)
    n0 = MemoVersion.objects.filter(deal_id=did).count()
    r = client.post(f'/api/v1/deals/{did}/update/', {}, format='json')
    assert r.status_code == 202 and r.data['mode'] == 'update'
    job = engine.claim_next(); engine.run_job(job); job.refresh_from_db()
    assert job.status == 'done', job.error
    assert [c for c in calls if not c.startswith('digest') and c not in ('returns', 'changes', 'memo check', 'memo fix', 'spider')] == ['update', 'revise score', 'revise memo']
    assert sum(c.startswith('digest') for c in calls) >= 1
    d = Deal.objects.get(pk=did)
    assert 'EBITDA 45.0' in d.memo_html and 'old model' not in d.memo_html and 'Untouched.' in d.memo_html
    assert 'Updates from new materials' in d.memo_html and 'Model v2 (Nov).txt' in d.memo_html
    assert '# Updates from new materials' in d.research and d.ev == '€1.1bn'
    assert job.result['files'] == ['Model v2 (Nov).txt'] and job.result['version'] == n0 + 1
    assert MemoVersion.objects.filter(deal_id=did).count() == n0 + 1
    from apps.audit.models import AuditEvent
    assert AuditEvent.objects.filter(action='analysis.updated', deal_id=did).exists()


def test_fund_dashboard_operating_metrics_and_qualitative_layers():
    """Operating read-through (entry vs current), capital lost split, exposure; portfolio map / team / background checks."""
    import io, datetime as dt, openpyxl
    from apps.deals import fund_analytics as fa, engine
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(['Company', 'Fund', 'Sector', 'Deal Lead', 'Investment Date', 'Status', 'Invested', 'Gross MOIC', 'Entry EV',
               'Entry Revenue', 'Entry EBITDA', 'Current Revenue', 'Current EBITDA', 'Current EV', 'Hold (months)', 'Add-ons', 'Sourcing'])
    ws.append(['Alpha', 'Fund I', 'Software', 'A', dt.date(2017, 1, 1), 'Realized', 20, 5.0, 100, 50, 10, 120, 30, 400, 48, 3, 'Proprietary'])
    ws.append(['Beta', 'Fund I', 'Services', 'B', dt.date(2018, 1, 1), 'Realized', 30, 0.0, 120, 80, 15, 60, 2, 20, 50, 1, 'Auction'])
    ws.append(['Gamma', 'Fund II', 'Services', 'A', dt.date(2022, 1, 1), 'Unrealized', 50, 0.6, 200, 100, 20, 110, 18, 160, 40, 0, 'Auction'])
    ws.append(['Delta', 'Fund II', 'Software', 'C', dt.date(2023, 1, 1), 'Unrealized', 40, 1.8, 150, 40, 12, 60, 18, 260, 30, 2, 'Proprietary'])
    b = io.BytesIO(); wb.save(b)
    a = fa.compute(fa.read_workbook(b.getvalue()), as_of=dt.date(2026, 9, 30))
    o = a['overall']
    assert o['lost_realised'] == round(30 / 140, 3) and o['lost_unrealised'] == round(50 * 0.4 / 140, 3) and o['writeoffs'] == 1
    assert o['realised_moic'] == round(100 / 50, 2) and a['by_sector']['Software']['share'] == round(60 / 140, 3)
    alpha = next(d for d in a['deals'] if d['name'] == 'Alpha')
    assert alpha['ent_mult'] == 10.0 and alpha['cur_mult'] == round(400 / 30, 2) and alpha['rev_growth'] == 1.4 and alpha['sourcing'] == 'Proprietary'
    vc = a['value_creation']
    assert vc['addons'] == 6 and vc['agg_rev_growth'] == round(350 / 270 - 1, 4) and a['lead_concentration']['top2'][0] == 'A'
    ql = fa.qualitative({'portfolio_map': [{'company': 'Alpha', 'theme': 'Vertical software', 'playbook': '<b>SaaS</b> roll-up', 'recurrence': 'subscription'}],
                         'themes': [{'name': 'Vertical software', 'thesis': 't'}],
                         'manager_profile': {'overview': 'A firm.', 'stats': [['$5bn', 'AUM']]},
                         'team': [{'name': 'Jane Roe', 'title': 'Partner', 'led': ['Alpha']}],
                         'background_checks': [{'name': 'Jane Roe', 'role': 'Partner', 'verdict': 'FLAG', 'findings': 'SEC order 2019',
                                                'checks': ['SEC'], 'sources': ['https://sec.gov/x', 'not-a-url']},
                                               {'name': 'Firm LLC', 'type': 'firm', 'verdict': 'clean', 'findings': 'None'}]})
    assert ql['map'][0]['playbook'] == 'SaaS roll-up' and ql['map'][0]['recurrence'] == 'Contracted / subscription'
    assert ql['checks'][0]['verdict'] == 'flag' and ql['checks'][0]['sources'] == ['https://sec.gov/x']
    a = fa.dumps(a); a.update(ql)
    page = fa.dashboard_html('Test Capital', a)
    assert "['map', 'Portfolio map'" in page and 'Jane Roe' in page and '</script>' in page and '<\\/' not in page.split('const A =')[0]
    assert 'fa-chk' in fa.checks_block(a) and 'fa-thm' in fa.theme_block(a)
    memo = fa.memo_block(a)
    assert 'Capital deployment by vintage' in memo and 'exposure and returns' in memo and 'Value creation' in memo
    part = '<h2>2 · Strategy</h2><p>x</p><h2>6 · Independent Background Verification</h2><p>y</p>'
    out = engine.insert_fund_blocks(part, a)
    assert out.index('fa-thm') < out.index('<p>x</p>') and out.index('fa-chk') < out.index('<p>y</p>')


@pytest.mark.django_db
def test_fund_from_files_reads_uploaded_workbook(client):
    """Regression: the integrate stage reads the workbook from real DealFile rows (it used a missing attribute)."""
    from apps.deals import fund_analytics as fa
    from apps.deals.models import DealFile
    did = client.post('/api/v1/deals/', {'name': 'Upload Fund II', 'track': 'fund'}, format='json').data['id']
    f = SimpleUploadedFile('Track record.xlsx', _track_record_xlsx(),
                           content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    assert client.post(f'/api/v1/deals/{did}/files/', {'file': f}, format='multipart').status_code == 201
    src = fa.from_files(list(DealFile.objects.filter(deal_id=did)))
    assert src and len(src['deals']) == 6 and src['file'] == 'Track record.xlsx'


@pytest.mark.django_db
def test_failed_run_resumes_after_risk_review(client, monkeypatch):
    """A run that failed at the business-plan step resumes there: no new overview / research / risk calls."""
    monkeypatch.setattr(engine, 'preflight', lambda: None)
    did = client.post('/api/v1/deals/', {'name': 'Resume Co', 'track': 'buyout'}, format='json').data['id']
    f = SimpleUploadedFile('cim.txt', ('CIM revenue 2025 EBITDA 41.8 ' * 20).encode(), content_type='text/plain')
    client.post(f'/api/v1/deals/{did}/files/', {'file': f}, format='multipart')
    labels = []

    def ask(job, **kw):
        labels.append(kw['label'])
        return fake_ask(job, **kw)
    monkeypatch.setattr(engine, 'ask', ask)
    real = engine.stage_integrate
    def broken(job, files):
        engine.set_stage(job, 'integrate', 'Business plan')
        raise AttributeError("'DealFile' object has no attribute 'original_name'")
    monkeypatch.setattr(engine, 'stage_integrate', broken)
    client.post(f'/api/v1/deals/{did}/analyze/', {}, format='json')
    job = engine.claim_next(); engine.run_job(job); job.refresh_from_db()
    assert job.status == 'error' and job.stage == 'integrate'
    assert any(l.startswith('overview') for l in labels) and any(l.startswith('risk') for l in labels)
    monkeypatch.setattr(engine, 'stage_integrate', real)
    labels.clear()
    client.post(f'/api/v1/deals/{did}/analyze/', {}, format='json')
    job = engine.claim_next(); engine.run_job(job); job.refresh_from_db()
    assert job.status == 'done', job.error
    assert not any(l.startswith(('overview', 'research', 'risk')) for l in labels), labels
    assert any('Resuming the run' in str(x) for x in job.log)


def test_fund_workbook_split_across_sheets_is_combined_and_enriched(tmp_path):
    """Per-fund deal sheets are combined (fund = sheet name), totals skipped, and a portfolio-overview sheet fills
    sector / deal lead / entry date; the fund table's vintage stands in when a deal has no date."""
    import openpyxl
    from apps.deals import fund_analytics as fa
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    ov = wb.create_sheet('Portfolio Overview'); ov.append(['Company', 'Sector', 'Deal Lead', 'Investment Date'])
    for f, rows in {'Fund I': [('Alpha Inc.', 10e6, 25e6), ('Beta', 20e6, 18e6), ('Gamma', 5e6, 0)],
                    'Fund II': [('Delta', 30e6, 60e6), ('Epsilon LLC', 15e6, 15e6), ('Zeta', 8e6, 20e6)]}.items():
        ws = wb.create_sheet(f); ws.append(['Portfolio Company', 'Invested Capital', 'Total Value', 'Gross MOIC'])
        for n, i, v in rows:
            ws.append([n, i, v, v / i])
            if n != 'Zeta':
                ov.append([n.replace(' Inc.', '').replace(' LLC', ''), 'Software', 'A. Partner', '2019-03-01'])
        ws.append([f + ' Total', sum(r[1] for r in rows), sum(r[2] for r in rows), 2.0])
    ft = wb.create_sheet('Funds'); ft.append(['Fund', 'Vintage', 'Net IRR', 'Net TVPI', 'DPI'])
    ft.append(['Fund I', 2016, 0.2, 1.8, 1.0]); ft.append(['Fund II', 2020, 0.15, 1.5, 0.3])
    p = tmp_path / 'tr.xlsx'; wb.save(p)
    r = fa.read_workbook(p.read_bytes())
    assert len(r['deals']) == 6 and not any('Total' in d['name'] for d in r['deals'])
    by = {d['name']: d for d in r['deals']}
    assert by['Delta']['fund'] == 'Fund II' and by['Alpha Inc.']['sector'] == 'Software' and by['Epsilon LLC']['lead'] == 'A. Partner'
    a = fa.recompute(r, {'map': [{'company': 'Zeta', 'theme': 'Vertical SaaS', 'description': 'Payroll software.'}]})
    z = next(d for d in a['deals'] if d['name'] == 'Zeta')
    assert z['vintage'] == 2020 and z['sector'] == 'Vertical SaaS' and z['desc'] == 'Payroll software.'
    assert a['v'] == fa.VERSION and set(a['by_fund']) == {'Fund I', 'Fund II'}
    html = fa.dashboard_html('Test Capital', a)
    assert 'QBLOCK' not in html and 'function quartiles' in html


def test_fund_labels_from_section_rows_never_sheet_titles(tmp_path):
    """Gemspring-style workbook: a 'Summary of Investments' sheet with fund section rows, footnote markers and a notes
    row, plus a per-fund sheet in $m. Funds come from the section rows (mapped onto the fund table's names), never from
    the sheet title; units are harmonised; inconsistencies are reported."""
    import openpyxl
    from apps.deals import fund_analytics as fa
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Summary of Investments'
    ws.append(['($ in USD)']); ws.append(['Company', 'Date of Investment', 'Invested Capital', 'Realized Value', 'Unrealized Value', 'Gross MOIC', 'Gross IRR'])
    ws.append(['Gemspring Capital Fund I, L.P.'])
    ws.append(['Insurvia (fka Fiesta Insurance)', '2016-05-01', 40e6, 120e6, 0, 3.0, 0.4])
    ws.append(['Outform (fka Rapid Displays)(12)', '2016-09-01', 30e6, 60e6, 0, 2.0, 0.25])
    ws.append(['Fund I Total', None, 70e6, 180e6, 0, 2.6, 0.3])
    ws.append(['Gemspring Capital Fund II, L.P.'])
    ws.append(['Skyline', '2020-03-01', 30.3e6, 0, 15.1e6, 0.5, -0.12])
    ws.append(['Wireless Vision', '2020-06-01', 50.3e6, 110e6, 0, 2.19, 0.35])
    ws.append(['Gemspring Growth Solutions I'])
    ws.append(['Sigga', '2022-02-01', 49e6, 0, 61.2e6, 1.25, 0.05])
    ws.append([])
    ws.append(['Subsequent Q1 Events(4)', None, 1, None, 1])
    f1 = wb.create_sheet('Fund I'); f1.append(['$ in millions']); f1.append(['Portfolio Company', 'Invested', 'Total Value', 'Sector', 'Deal Lead'])
    f1.append(['Insurvia', 40.0, 120.0, 'Financial / Insurance Services', 'Alex Shakibnia'])
    f1.append(['A10 Capital', 25.0, 40.0, 'Financial / Insurance Services', 'Alex Shakibnia'])
    ft = wb.create_sheet('Fund Performance'); ft.append(['Fund', 'Vintage', 'Net IRR', 'Net TVPI', 'DPI'])
    for f, v in (('Fund I', 2016), ('Fund II', 2020), ('GGS I', 2022)):
        ft.append([f, v, 0.2, 1.8, 0.9])
    p = tmp_path / 'tr.xlsx'; wb.save(p)
    r = fa.read_workbook(p.read_bytes())
    a = fa.recompute(r, {}, [{'name': 'Wireless Vision', 'fund': 'Fund II'}], manager='Gemspring Capital')
    by = {d['name']: d for d in a['deals']}
    assert 'Subsequent Q1 Events' not in ' '.join(by) and 'Outform (fka Rapid Displays)' in by
    assert {d['fund'] for d in a['deals']} == {'Fund I', 'Fund II', 'GGS I'}
    assert by['Insurvia (fka Fiesta Insurance)']['fund'] == 'Fund I' and by['Sigga']['fund'] == 'GGS I'
    assert by['A10 Capital']['fund'] == 'Fund I' and abs(by['A10 Capital']['invested'] - 25e6) < 1     # $m sheet rescaled
    assert by['Insurvia (fka Fiesta Insurance)']['sector'] == 'Financial / Insurance Services'        # joined despite 'fka'
    assert not any('Summary' in str(d['fund']) for d in a['deals'])
    assert fa.canon_fund('Gemspring Capital Fund II, L.P.', ['Fund I', 'Fund II', 'GGS I'], 'Gemspring Capital') == 'Fund II'
    assert fa.canon_fund('Gemspring Growth Solutions I', ['Fund I', 'Fund II', 'GGS I'], 'Gemspring Capital') == 'GGS I'
    old = dict(a, v=2, deals=[dict(d, fund='Summary of Investments') for d in a['deals']])     # an old stored run
    fixed = fa.recompute(None, old, manager='Gemspring Capital')
    assert not any(d['fund'] == 'Summary of Investments' for d in fixed['deals'])


def test_fund_column_holding_numbers_and_long_sheet_titles(tmp_path):
    """A 'Fund' header over a column of amounts is not a fund label; 'Fund III Schedule of Investments' → 'Fund III'."""
    import openpyxl
    from apps.deals import fund_analytics as fa
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Fund II Summary'
    ws.append(['Company', 'Fund', 'Invested Capital', 'Total Value', 'Sector'])
    ws.append(['Bridgeway', 60768332.24, 60768332.24, 91.3e6, 'Industrial Services'])
    ws.append(['OPEXUS', 21068000, 21068000, 165e6, 'Software'])
    ws.append(['Mantis', 51300000, 51300000, 1.7e6, 'Industrial Services'])
    f3 = wb.create_sheet('Fund III Schedule of Investments')
    f3.append(['Portfolio Company', 'Fund Investment ($)', 'Total Value'])
    f3.append(['AMPAM', 91e6, 133e6]); f3.append(['Midland', 102e6, 117e6]); f3.append(['ClearCo', 86.4e6, 121e6])
    ft = wb.create_sheet('Funds'); ft.append(['Fund', 'Vintage', 'Net IRR', 'Net TVPI', 'DPI'])
    ft.append(['Fund II', 2020, 0.21, 1.74, 0.34]); ft.append(['Fund III', 2023, 0.10, 1.11, 0.01])
    p = tmp_path / 'tr.xlsx'; wb.save(p)
    a = fa.recompute(fa.read_workbook(p.read_bytes()), {}, manager='Gemspring Capital')
    funds = {d['name']: d['fund'] for d in a['deals']}
    assert funds == {'Bridgeway': 'Fund II', 'OPEXUS': 'Fund II', 'Mantis': 'Fund II',
                     'AMPAM': 'Fund III', 'Midland': 'Fund III', 'ClearCo': 'Fund III'}, funds
    assert abs(next(d for d in a['deals'] if d['name'] == 'AMPAM')['invested'] - 91e6) < 1
    assert fa.fundish('Fund III Schedule of Investments') == 'Fund III' and fa.fundish(60768332.24) == ''
    assert fa.fundish('Summary of Investments') == ''


@pytest.mark.django_db
def test_cv_language_guard_rewrites_conflict_framing(monkeypatch):
    """A CV memo section that frames the GP being on both sides as a con is rewritten; other sections are untouched;
    the CV stance and the reconciliation rule are in every CV prompt."""
    from apps.deals import prompts as P
    d = Deal.objects.create(name='Walter Co', track='cv', track_resolved='cv',
                            scorecard={'sections': [{'name': 'Alignment', 'criteria': [
                                {'name': 'Structure / governance', 'rationale': 'The GP sits on both sides of the transaction.'}]}]})
    doc = ('<div class="wrap"><h2>1 · Deal Overview</h2><p>EV $900m.</p><h2>II · Investment Pros and Cons</h2>'
           '<p>Con: the sponsor is both buyer and seller, a clear conflict of interest.</p><footer>f</footer></div>')

    def ask(job, **kw):
        if kw['label'] == 'cv stance':
            return '```html\n<h2>II · Investment Pros and Cons</h2><p>Con: customer concentration — top 3 = 41%.</p>\n```'
        return '{"rationales": [{"section": "Alignment", "criterion": "Structure / governance", "rationale": "Ardian led at 97% of NAV."}]}'
    monkeypatch.setattr(engine, 'ask', ask)
    from apps.deals.models import AnalysisJob
    job = AnalysisJob.objects.create(deal=d, model="claude-sonnet-5-5")
    out = engine.cv_language_guard(job, d, doc, [])
    assert 'EV $900m' in out and 'customer concentration' in out and not engine.cv_hits(out)
    d.refresh_from_db()
    assert d.scorecard['sections'][0]['criteria'][0]['rationale'] == 'Ardian led at 97% of NAV.'
    cv = P.framework('cv')
    assert 'CV PRICING STANCE' in cv and 'FIGURES THAT DIFFER BETWEEN DOCUMENTS' in cv
    assert 'CV PRICING STANCE' not in P.framework('buyout') and 'FIGURES THAT DIFFER' in P.framework('buyout')
    from apps.deals.framework import defaults
    c = defaults.cv_pricing_stance({'sections': [{'name': 'Alignment', 'criteria': [{'name': 'Structure / governance',
         'guidance': 'For a CV: price-setting conflict, GP rollover.'}]}], 'weighting_rules': [{'when': 'CV', 'rule': 'the price is sponsor-set and the mark is the crux'}]})
    assert 'not penalised' in c['sections'][0]['criteria'][0]['guidance'] and 'STAR' in c['weighting_rules'][0]['rule']


@pytest.mark.django_db
def test_walter_revise_migration_queues_one_revise():
    import importlib
    from django.apps import apps as registry
    from apps.deals.models import AnalysisJob, MemoComment
    from apps.users.models import User
    User.objects.create_user(username='sachin', password='pw-long-enough-1')
    d = Deal.objects.create(name='Walter Water Holdings', track='cv', track_resolved='cv', memo_html='<h2>1 · Deal Overview</h2>')
    m = importlib.import_module('apps.deals.migrations.0029_walter_cv_revise')
    m.forward(registry, None)
    m.forward(registry, None)            # idempotent while queued
    j = AnalysisJob.objects.get(deal=d)
    assert j.mode == 'revise' and j.status == 'queued' and j.result == {'with_materials': True}
    assert MemoComment.objects.filter(deal=d, status='open').count() == 1


@pytest.mark.django_db
def test_unlisted_sponsor_is_assessed_not_given_a_low_placeholder():
    """Deal lead (01-Dec-26): a sponsor not on the ADCG lists keeps the scorer's evidence-based score; with no evidence
    at all it stays unscored (null) with a clear note — never the old low placeholder."""
    from apps.deals import scoring, prompts as P
    gps = {'sponsor_tiers': [{'id': 'T1', 'label': 'Tier 1', 'score': 9, 'members': [{'name': 'GTCR', 'domain': 'gtcr.com'}]}],
           'secondary_tiers': [], 'unlisted_score': 4}
    mk = lambda score: {'sponsor_gp': 'Unknown Partners', 'sponsor_gp_domain': 'unknownpartners.com', 'sections': [
        {'name': 'Sponsor Quality', 'criteria': [{'name': 'Sponsor tier', 'auto': 'sponsor_tier', 'score': score,
                                                  'rationale': 'HEC–Dow Jones top-50; Fund IV upsized.'}]}]}
    d = mk(7.5); scoring.apply_gp_tiers(d, gps)
    c = d['sections'][0]['criteria'][0]
    assert c['score'] == 7.5 and 'assessed from public sources' in c['rationale']
    assert d['gp_tiers']['sponsor_tier']['score'] == 7.5
    d = mk(None); scoring.apply_gp_tiers(d, gps)
    c = d['sections'][0]['criteria'][0]
    assert c['score'] is None and 'no information in the materials or public sources' in c['rationale']
    for t in ('buyout', 'cv', 'vg', 'fund'):
        assert 'MISSING INFORMATION' in P.framework(t) and 'GP / INVESTOR QUALITY OFF THE ADCG LISTS' in P.framework(t)


@pytest.mark.django_db
def test_ic_questions_answered_with_checked_sources(client, monkeypatch, settings):
    """IC Q&A: questions are pulled from pasted emails, answered from the ORIGINAL file text + web, every quote and link
    is checked (a made-up quote is flagged), the deal's status and jobs list are untouched, PDF-html and Word export."""
    from apps.deals import qa
    from apps.deals.models import AnalysisJob, DealFile
    settings.ANTHROPIC_API_KEY = 'sk-test'
    monkeypatch.setattr(engine, 'preflight', lambda: None)
    did = client.post('/api/v1/deals/', {'name': 'Walter Co', 'track': 'cv'}, format='json').data['id']
    d = Deal.objects.get(pk=did)
    d.memo_html = '<div class="wrap"><h2>1 · Deal Overview</h2><p>Net leverage of 5.1x at close.</p></div>'
    d.status = 'done'
    d.save()
    body = ('Customer retention\nGross revenue retention was 94% in FY2024 and 92% in FY2023.\n' + 'filler text ' * 50
            + '\nEBITDA bridge\nAdjusted EBITDA grew to $41.8m in FY2024 from $35.2m in FY2023.')
    f = DealFile.objects.create(deal=d, file=SimpleUploadedFile('cim.txt', body.encode()), name='cim.txt', sha256='x',
                                status='digested', digest='# CIM\nGRR 94% (FY24).')
    calls = []

    def ask(job, **kw):
        calls.append(kw['label'])
        if kw['label'] == 'qa questions':
            return '```json\n{"questions": [{"question": "What is gross revenue retention?", "asked_by": "Omar", "keywords": ["retention", "GRR"]},' \
                   '{"question": "How did EBITDA develop?", "asked_by": "", "keywords": ["EBITDA"]}]}\n```'
        text = kw['content'][-1]['text']
        e1 = re.search(r'<excerpt id="(E\d+)"[^>]*>\n[^<]*retention was 94%', text).group(1)
        kw['seen']['example.com/grr-benchmarks'] = 'GRR benchmarks'
        return ('```json\n{"answers": [{"n": 1, "status": "answered", "headline": "GRR was 94% in FY2024 [S1].", "answer_md": "- FY24: 94% [S1]\\n- FY23: 92% [S1]",'
                ' "visual": {"type": "bar", "title": "GRR", "unit": "%", "labels": ["FY23", "FY24"], "series": [{"name": "GRR", "values": [92, 94]}]},'
                ' "gaps": "", "confidence": "high", "sources": [{"id": "S1", "kind": "excerpt", "ref": "' + e1 + '", "quote": "Gross revenue retention was 94% in FY2024 and 92% in FY2023"},'
                ' {"id": "S2", "kind": "web", "ref": "https://www.example.com/grr-benchmarks/", "title": "", "quote": "median GRR 90%"}]},'
                ' {"n": 2, "status": "answered", "headline": "EBITDA rose to $41.8m [S1].", "answer_md": "Up from $35.2m [S1].", "visual": null, "gaps": "",'
                ' "confidence": "high", "sources": [{"id": "S1", "kind": "excerpt", "ref": "' + e1 + '", "quote": "EBITDA tripled to $99m"}]}]}\n```')
    monkeypatch.setattr(engine, 'ask', ask)
    r = client.post(f'/api/v1/deals/{did}/qa/', {'text': 'From: Omar\nWhat is GRR? Also how did EBITDA develop?'}, format='json')
    assert r.status_code == 201, r.data
    job = engine.claim_next()
    assert job.mode == 'qa'
    engine.run_job(job)
    job.refresh_from_db()
    assert job.status == 'done', job.error
    d.refresh_from_db()
    assert d.status == 'done'                                         # the memo's deal status is untouched
    assert all(j['mode'] != 'qa' for j in client.get(f'/api/v1/deals/{did}/').data['jobs'])
    a1, a2 = job.result['answers']
    assert a1['asked_by'] == 'Omar' and all(s['verified'] for s in a1['sources']) and a1['confidence'] == 'high'
    assert a1['sources'][0]['file'] == 'cim.txt' and a1['visual']['checked'] == 1
    assert not a2['sources'][0]['verified'] and a2['confidence'] == 'low' and a2['unverified'] == 1
    det = client.get(f'/api/v1/deals/{did}/qa/{job.id}/').data
    assert '<svg' in det['answers'][0]['visual_html'] and '<li>' in det['answers'][0]['answer_html']
    html_doc = client.get(f'/api/v1/deals/{did}/qa/{job.id}/html/').content.decode()
    assert 'IC questions &amp; answers' in html_doc and '✓ checked' in html_doc and '⚠ not verified' in html_doc
    monkeypatch.setattr(qa, 'chart_png', lambda svg: None)
    w = client.get(f'/api/v1/deals/{did}/qa/{job.id}/docx/')
    assert w.status_code == 200 and w.content[:2] == b'PK'
    assert f.__class__.objects.get(pk=f.pk).text_pages['pages']      # full text cached on the file


def test_cdr_style_workbook_fund_rows_sellers_and_quartiles(tmp_path):
    """CD&R-style workbook: fund-level lines among the companies, a section label that merely contains 'Fund', a 'Lead'
    column of sellers / co-investors, a deal sheet with a repeated Fund + Net IRR header, and the real fund table."""
    import openpyxl
    from apps.deals import fund_analytics as fa
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Track Record'
    ws.append(['Company', 'Sector', 'Lead', 'Invested', 'Total Value', 'Gross MOIC', 'Gross IRR'])
    ws.append(['CD&R Fund VIII, L.P.'])
    for n, sec, lead, inv, val in (('Agilent', 'Healthcare', 'Weiss Family', 100, 300), ('Brakes', 'Consumer/Retail', 'Littlejohn', 200, 250),
                                   ('Covetrus', 'Healthcare', 'The Sterling Group', 150, 120), ('Dun', 'Industrials', 'Roper Technologies', 90, 200)):
        ws.append([n, sec, lead, inv, val, val / inv, 0.2])
    ws.append(['Fund Currency Options'])
    ws.append(['Fund IX', '', '', 1107, 19543, 17.65, 0.278])
    ws.append(['Value Building Partners I (s)', '', '', 3310, 6452, 1.95, 0.18])
    ds = wb.create_sheet('Deal returns'); ds.append(['Fund', 'Company', 'Net IRR'])
    for _ in range(6):
        ds.append(['Fund VIII', 'x', None])
    ft = wb.create_sheet('Fund performance'); ft.append(['Fund', 'Vintage', 'Net IRR', 'Net TVPI', 'DPI'])
    ft.append(['Fund VIII', 2009, '18%', 2.2, 2.1]); ft.append(['Fund IX', 2014, '21%', 2.5, 1.6])
    p = tmp_path / 'tr.xlsx'; wb.save(p)
    r = fa.read_workbook(p.read_bytes())
    names = [d['name'] for d in r['deals']]
    assert names == ['Agilent', 'Brakes', 'Covetrus', 'Dun'], names
    assert all(d['fund'] in ('CD&R Fund VIII, L.P.',) for d in r['deals'])
    assert all(not d.get('lead') for d in r['deals'])                       # sellers are not deal leads
    assert [f['fund'] for f in r['funds']] == ['Fund VIII', 'Fund IX']
    assert any('not deal partners' in c for c in r['checks'])
    bm = [{'fund': 'Fund VIII', 'vintage': 2009, 'peer_group': 'US large buyout', 'source': 'Cambridge Associates', 'net_tvpi': {'uq': 2.0, 'med': 1.7, 'lq': 1.4},
           'net_irr': {'uq': '16%', 'med': '12%', 'lq': '8%'}}, {'fund': 'Fund X', 'source': 'not found'}]
    a = fa.recompute(r, {'benchmarks': bm}, [{'name': 'Agilent', 'lead': 'Nate Sleeper'}, {'name': 'Brakes', 'lead': 'Stone Point; Other Co-Investors'}],
                     manager='Clayton, Dubilier & Rice')
    by = {d['name']: d for d in a['deals']}
    assert by['Agilent']['lead'] == 'Nate Sleeper' and not by['Brakes'].get('lead')
    assert all(d['fund'] == 'Fund VIII' for d in a['deals'])                 # mapped onto the fund table's name
    rows = a['quartiles']['rows']
    assert [x['fund'] for x in rows] == ['Fund VIII', 'Fund IX'] and rows[0]['q'] == 1 and rows[1]['benchmark'] is None
    assert fa.person_like('J. Smith / K. Lee') and not fa.person_like('Founder/Management') and not fa.person_like('XXXLutz')


@pytest.mark.django_db
def test_benchmark_refresh_job_replaces_the_quartile_block(client, monkeypatch, settings):
    from apps.deals import fund_analytics as fa
    from apps.deals.models import AnalysisJob, MemoVersion
    monkeypatch.setattr(engine, 'preflight', lambda: None)
    did = client.post('/api/v1/deals/', {'name': 'CD&R Fund XIII', 'track': 'fund'}, format='json').data['id']
    d = Deal.objects.get(pk=did)
    funds = [{'fund': 'Fund VIII', 'vintage': 2009, 'net_irr': 0.18, 'net_tvpi': 2.2, 'dpi': 2.1}]
    old_q = fa.dumps(fa.benchmark([{'fund': 'Fund VIII'}] * 3, []))
    d.track_resolved, d.analytics = 'fund', {'deals': [], 'funds': funds * 3, 'quartiles': old_q, 'v': fa.VERSION}
    d.memo_html = '<div class="wrap"><h2>3 · Track Record</h2>' + fa.quartile_block(old_q).replace('<!--fa-q-->', '').replace('<!--/fa-q-->', '') + '<p>Text.</p></div>'
    d.save()
    MemoVersion.objects.create(deal=d, html=d.memo_html, model='m')
    monkeypatch.setattr(engine, 'ask', lambda job, **kw: '```json\n{"peer_group": "US buyout", "benchmarks": [{"fund": "Fund VIII", "vintage": 2009, '
                        '"source": "Cambridge Associates", "origin": "web", "net_tvpi": {"uq": 2.0, "med": 1.7, "lq": 1.4}, "net_irr": {"uq": "16%", "med": "12%", "lq": "8%"}}]}\n```')
    assert client.post(f'/api/v1/deals/{did}/benchmarks/').status_code == 201
    job = engine.claim_next(); engine.run_job(job); job.refresh_from_db()
    assert job.status == 'done', job.error
    d.refresh_from_db()
    rows = d.analytics['quartiles']['rows']
    assert len(rows) == 1 and rows[0]['q'] == 1
    assert d.memo_html.count('fa-q"') == 1 and 'Cambridge Associates' in d.memo_html and '<p>Text.</p>' in d.memo_html
    assert d.memos.count() == 2 and d.status != 'running'


def test_worker_survives_crash_refills_slots_and_restart(client, monkeypatch, settings):
    """A crash in one run never stops the worker; the site explains a run nobody picks up and can start it again."""
    import datetime as dt
    from django.utils import timezone
    from apps.deals.management.commands import analysis_worker as W
    from apps.deals.models import AnalysisJob, AppSetting, Status
    settings.ANALYSIS_CONCURRENCY = 1
    settings.ANTHROPIC_API_KEY = 'sk-test'
    a = Deal.objects.create(name='Crashco')
    b = Deal.objects.create(name='Smart Managed Solutions')
    ja, jb = engine.queue(a), engine.queue(b)
    seen = []

    def fake_run(job):
        seen.append(job.deal.name)
        if job.deal.name == 'Crashco':
            raise RuntimeError('boom')
        AnalysisJob.objects.filter(pk=job.pk).update(status=Status.DONE)
    monkeypatch.setattr(engine, 'run_job', fake_run)

    class SyncPool:        # the test database can't be shared across threads; run each slot inline
        def __init__(self, max_workers): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def submit(self, fn, *a):
            from concurrent.futures import Future
            f = Future(); fn(*a); f.set_result(None); return f
    monkeypatch.setattr(W, 'ThreadPoolExecutor', SyncPool)
    monkeypatch.setattr(W, 'close_old_connections', lambda: None)
    W.Command().handle(once=True)
    ja.refresh_from_db(); jb.refresh_from_db()
    assert seen == ['Crashco', 'Smart Managed Solutions']
    assert ja.status == Status.ERROR and 'boom' in ja.error and jb.status == Status.DONE
    assert AppSetting.objects.get(key='worker').value['slots'] == 1

    # a queued run with a dead engine is explained, and "Start again" queues a fresh run
    AnalysisJob.objects.update(created_at=timezone.now() - dt.timedelta(minutes=30))
    jc = engine.queue(b)
    AnalysisJob.objects.filter(pk=jc.pk).update(created_at=timezone.now() - dt.timedelta(minutes=3))
    AppSetting.objects.filter(key='worker').update(value={'at': (timezone.now() - dt.timedelta(minutes=10)).isoformat(), 'slots': 1})
    r = client.get(f'/api/v1/deals/{b.id}/')
    h = r.json()['jobs'][0]['health']
    assert h['state'] == 'engine_down' and 'not picking up' in h['title']
    r = client.post(f'/api/v1/deals/{b.id}/restart/')
    assert r.status_code == 202
    jc.refresh_from_db()
    assert jc.status == Status.ERROR and jc.error == 'Cancelled'
    assert AnalysisJob.objects.filter(deal=b, status=Status.QUEUED).count() == 1

    # a running run with no logged step for 25 minutes is flagged as stuck
    new = AnalysisJob.objects.get(deal=b, status=Status.QUEUED)
    AnalysisJob.objects.filter(pk=new.pk).update(status=Status.RUNNING, started_at=timezone.now() - dt.timedelta(minutes=25), log=[])
    AppSetting.objects.filter(key='worker').update(value={'at': timezone.now().isoformat(), 'slots': 1})
    h = client.get(f'/api/v1/deals/{b.id}/').json()['jobs'][0]['health']
    assert h['state'] == 'stalled'


def test_net_returns_recomputed_on_adcg_terms_from_a_comment(client, monkeypatch):
    """A comment with ADCG's own fee terms → the app recomputes net returns from the gross cases, the memo shows them,
    the model-vs-PPM differences are listed and the score is re-assessed (deal lead, 23-Dec-26)."""
    from apps.deals import returns as RT
    r = RT.net_from_gross(2.6, 4.3, 0.015, 0.20, 0.08)
    assert 2.0 < r['net_moic'] < 2.6 and 0.15 < r['net_irr'] < 0.25 and r['carry'] > 0
    assert RT.net_from_gross(1.2, 4.3, 0.015, 0.20, 0.08)['carry'] == 0          # below the hurdle → no carry
    monkeypatch.setattr(engine, 'preflight', lambda: None)
    monkeypatch.setattr(engine, 'ask', fake_ask)
    did = client.post('/api/v1/deals/', {'name': 'Smart Managed Solutions', 'track': 'buyout'}, format='json').data['id']
    f = SimpleUploadedFile('PPM.txt', ('Gross 2.6x 25% IRR, net 2.3x / 21% after feeder fees 2% / 20% / 8%. ' * 20).encode())
    client.post(f'/api/v1/deals/{did}/files/', {'file': f}, format='multipart')
    client.post(f'/api/v1/deals/{did}/analyze/', {}, format='json')
    job = engine.claim_next(); engine.run_job(job); job.refresh_from_db()
    assert job.status == 'done', job.error
    d = Deal.objects.get(pk=did)
    d.memo_html = d.memo_html.replace('<h2>5 · Value Creation Plan</h2>', '<h2>5 · Value Creation Plan</h2><h2>6 · Financials and Business Plan</h2><p>x</p>'
                                      '<h2>7 · Valuation Analysis</h2><p>Sponsor case nets 2.3x / 21% on the feeder basis.</p>'
                                      '<h2>8 · Returns Analysis and Independent Sensitivities</h2><p>Net 2.3x / 21% (PPM).</p>', 1)
    d.save()
    client.post(f'/api/v1/deals/{did}/comments/', {'text': "ADCG's fees: 1.5% management fee and 20% carry over an 8% hurdle."}, format='json')
    seen = {}

    def ask(job, **kw):
        c = json.dumps(kw['content'], ensure_ascii=False)
        seen[kw['label']] = c
        if kw['label'] == 'returns':
            assert '1.5% management fee' in c and '<materials' in c
            return '```json\n' + json.dumps({
                'cases': [{'name': 'Sponsor base', 'gross_moic': '2.9x', 'gross_irr': '28%', 'hold_years': 4.3, 'reference': True,
                           'net_moic_materials': '2.3x', 'net_irr_materials': '21%', 'basis': 'PPM feeder', 'source': 'PPM p.41'}],
                'sensitivities': [{'name': 'Exit at 10.0x', 'net_moic_materials': '2.0x', 'net_irr_materials': '17%'}],
                'materials_fees': {'mgmt_fee': '2%', 'carry': '20%', 'hurdle': '8%', 'basis': 'feeder'},
                'adcg_fees': {'mgmt_fee': '1.5%', 'carry': '20%', 'hurdle': '8%', 'catch_up': True, 'source': 'deal lead comment'},
                'model_vs_cim': [{'item': 'FY26 EBITDA', 'model': '£10.9m', 'im': '£10.6m', 'diff': '+£0.3m', 'note': 'model is pro forma'}]}) + '\n```'
        if kw['label'] == 'revise score':
            assert 'NET RETURNS CHANGED' in c and 'ADCG net' in c
            data = dict(Deal.objects.get(pk=did).scorecard); data['changes'] = []
            return '```json\n' + json.dumps(data) + '\n```'
        if kw['label'] == 'revise returns sweep':
            assert '7 · Valuation Analysis' in c and 'Sensitivity' in c and '8 · Returns' not in c
            return '```html\n<h2>7 · Valuation Analysis</h2><p>On ADCG terms the sponsor case nets more.</p>\n```'
        if kw['label'] == 'changes':
            return '```json\n{"headline": "Net returns restated on ADCG terms", "themes": []}\n```'
        assert 'NET RETURNS CHANGED' in c and 'never say the sensitivities' in c
        return '```html\n<h2>8 · Returns Analysis and Independent Sensitivities</h2><p>ADCG net returns rise.</p>\n```\n```json\n{"responses": []}\n```'
    monkeypatch.setattr(engine, 'ask', ask)
    assert client.post(f'/api/v1/deals/{did}/revise/', {}, format='json').status_code == 202
    job = engine.claim_next(); engine.run_job(job); job.refresh_from_db()
    assert job.status == 'done', job.error
    d = Deal.objects.get(pk=did)
    case = d.returns['cases'][0]
    assert case['adcg_net_moic'] > case['net_moic_materials'] and d.returns['adcg_terms']['fee'] == 0.015
    assert '# Net returns (computed by the app)' in d.research
    m = d.memo_html
    assert m.count('<!--rt-->') == 1 and 'ADCG net on negotiated terms' in m and 'ADCG returns rise' not in m
    assert 'On ADCG terms the sponsor case nets more.' in m and 'feeder basis.</p>' not in m       # the sweep caught §7
    sx = d.returns['sensitivities'][0]
    assert sx['implied_gross'] and sx['adcg_net_moic'] and 'Sensitivities' in m and 'implied' in m
    assert m.index('8 · Returns Analysis') < m.index('<!--rt-->') and 'Model vs IM / PPM' in m
    assert m.index('6 · Financials and Business Plan') < m.index('<!--mvc-->') < m.index('8 · Returns Analysis')
    # what changed (site only): score, net returns, rewritten sections, the comment behind it — never in the memo
    v = d.memos.first()
    ch = v.changes
    assert ch['prev_version'] >= 1 and 'score' in ch and ch['headline']
    assert ch['net_returns']['moic_after'] == case['adcg_net_moic'] and ch['net_returns']['on_adcg_terms']
    assert any(x['section'].startswith('8 ·') for x in ch['sections'])
    assert ch['trigger']['mode'] == 'revise' and '1.5% management fee' in ch['trigger']['comments'][0]['text']
    assert 'What changed' not in m and v.snapshot['returns']['adcg_net_moic'] == case['adcg_net_moic']
    vers = client.get(f'/api/v1/deals/{did}/memo/?list=1').data['versions']
    assert vers[0]['changes']['headline'] == ch['headline']


def test_memo_check_dedupes_orders_and_corrects_part_iii():
    """III.3 after III.4/III.5 and a repeated III.4/III.5 are fixed; stated scores follow the scorecard (deal lead, 23-Dec-26)."""
    from apps.deals import memo_check as MC
    names = ['Sector Focus', 'Sponsor Quality', 'Business Quality', 'Valuation & Leverage', 'Alignment']
    sc = {'sections': [{'name': n, 'weight': w} for n, w in zip(names, [15, 20, 30, 20, 15])]}
    summ = {'sections': dict(zip(names, [6.0, 7.2, 6.8, 5.1, 6.5])), 'overall': 6.4}
    h = lambda n, t, sc_, w: f'<h2>III.{n} · {t}</h2><p>Scores <b>{sc_} / 10</b> · weight {w}%</p>'
    doc = ('<div class="wrap"><h2 class="part">II · Investment Pros and Cons</h2><p>x</p>'
           '<div class="part-h"><span>III</span>ADCG Buyout Deal Scoring</div>'
           + h(1, 'Sector Focus', '6.0', 15) + h(2, 'Sponsor Quality', '7.2', 20) + h(4, 'Valuation &amp; Leverage', '5.1', 20)
           + h(5, 'Alignment', '6.5', 15) + h(3, 'Business Quality', '9.9', 30) + h(4, 'Valuation &amp; Leverage', '4.0', 25)
           + h(5, 'Alignment', '6.5', 15) + '<section class="scorecard">bars</section>'
           '<h2 class="part">IV · Recommendation and Next Steps</h2><p>y</p></div><footer>f</footer>')
    out, found = MC.structural(doc, sc, summ)
    heads = re.findall(r'<h2>(III\.\d+ · [^<]+)</h2>', out)
    assert heads == ['III.1 · Sector Focus', 'III.2 · Sponsor Quality', 'III.3 · Business Quality',
                     'III.4 · Valuation &amp; Leverage', 'III.5 · Alignment'], heads
    assert '6.8 / 10' in out and '9.9 / 10' not in out and '4.0 / 10' not in out and 'weight 25%' not in out
    kinds = ' | '.join(f['issue'] for f in found)
    assert 'Appeared 2 times' in kinds and 'house order' in kinds and 'score 9.9 → 6.8' in kinds


def test_spider_snapshot_and_co_investor_returns(client):
    from apps.deals import spider as SP, returns as RT
    sc = {'sections': [{'name': n, 'weight': 20, 'criteria': [{'name': 'c', 'score': s, 'rationale': f'{n} reason. more'}]}
                       for n, s in [('Sector Focus', 6), ('Sponsor Quality', 8), ('Business Quality', 7), ('Valuation & Leverage', 4), ('Alignment', 6)]]}
    summ = {'sections': {'Sector Focus': 6.0, 'Sponsor Quality': 8.0, 'Business Quality': 7.0, 'Valuation & Leverage': 4.0, 'Alignment': 6.0}}
    ax = SP.axes(sc, summ)
    assert [a['label'] for a in ax][:2] == ['Sector', 'Sponsor'] and ax[3]['note'] == 'Valuation & Leverage reason.'
    svg = SP.svg(ax)
    texts = ' '.join(re.findall(r'>([^<]+)</text>', svg))
    assert svg.startswith('<svg') and not re.search(r'\d', texts)                     # a shape, no numbers
    doc = SP.insert('<h2>8 · Returns</h2><p>r</p><h2 class="part">II · Investment Pros and Cons</h2>', ax)
    assert doc.index('<!--spider-->') < doc.index('II · Investment') and doc.count('<!--spider-->') == 1
    # ADCG is the co-investor: fees go on the deal-level gross only
    r = RT.compute({'cases': [{'name': 'Fund level', 'level': 'deal', 'gross_moic': '3.42x', 'hold_years': 4.8},
                              {'name': 'Co-investor', 'level': 'co_investor', 'gross_moic': '3.28x', 'hold_years': 4.2}],
                    'adcg_fees': {'mgmt_fee': '1.5%', 'carry': '20%', 'hurdle': '8%'}})
    assert r['cases'][0]['adcg_net_moic'] and 'adcg_net_moic' not in r['cases'][1]
    # snapshot: pros / cons / risks lifted from the memo
    d = Deal.objects.create(name='Snap', scorecard=sc, summary=dict(summ, overall=6.2, band='Neutral'),
                            memo_html='<h2 class="part">II · Investment Pros and Cons</h2><ol class="pc-list"><li><b>Low leverage</b> 3.1x vs 5x.</li></ol>'
                                      '<ol class="pc-list"><li><b>Rich price</b> 14.7x.</li></ol><ol class="risk-list"><li><b>Valuation —</b> high.</li></ol>'
                                      '<div class="part-h"><span>III</span>Scoring</div>')
    j = client.get(f'/api/v1/deals/{d.id}/snapshot/').json()
    assert j['pros'][0]['title'] == 'Low leverage' and j['cons'][0]['title'] == 'Rich price' and j['risks'][0]['title'] == 'Valuation'
    assert len(j['spider']) == 5 and j['overall'] == 6.2


def test_memo_canonical_order_fixes_the_smart_v6_layout():
    """The SMART v6 memo as printed: §8 right after §1 and again after IV, sections 2–6 after IV, Deal-specific twice,
    the summary numbered III.6 with the placeholder text. The app puts every section back once, in the house order."""
    from apps.deals import memo_check as MC, engine
    names = ['Sector Focus', 'Sponsor Quality', 'Business Quality', 'Valuation & Leverage', 'Alignment', 'Deal-specific factors']
    sc = {'sections': [{'name': n, 'weight': w} for n, w in zip(names, [18, 17, 30, 22, 13, 10])]}
    summ = {'sections': dict(zip(names, [5.9, 6.1, 5.31, 6.0, 6.0, 4.62])), 'overall': 5.7}
    h = lambda t, body='x': f'<h2>{t}</h2><p>{body}</p>'
    body = (h('1 · Deal Overview') + h('8 · Returns Analysis and Independent Sensitivities', 'returns first copy, longer text here')
            + '<!--spider--><figure class="fig spider">chart</figure><!--/spider-->'
            + '<div class="part-h"><span>III</span>ADCG Buyout Deal Scoring</div><div class="sc-head"><div class="sh-score"><b>5.70</b></div><div class="sh-side"></div></div>'
            + h('III.1 · Sector Focus', 'Scores 5.9 / 10') + h('III.6 · Deal-specific factors', 'short')
            + h('III.2 · Sponsor Quality', 'Scores 6.1 / 10') + h('III.3 · Business Quality', 'Scores 5.31 / 10')
            + h('III.4 · Valuation &amp; Leverage', 'Scores 6.0 / 10') + h('III.5 · Alignment', 'Scores 6.0 / 10')
            + '<h2>III.6 · Framework Scoring Summary</h2><p>[SCORECARD — rendered by the app from the scores; do not edit]</p>'
            + h('7 · Valuation Analysis') + '<h2 class="part">II · Investment Pros and Cons</h2><ol class="pc-list"><li>p</li></ol>'
            + '<h2 class="part">IV · Recommendation and Next Steps</h2><p>r</p>'
            + h('8 · Returns Analysis and Independent Sensitivities', 'returns') + h('2 · Company Overview') + h('3 · Industry Primer and Independent Market Assessment')
            + h('4 · Business Model, Value Chain, Competitive Landscape and Exitability') + h('5 · Value Creation Plan') + h('6 · Financials and Business Plan')
            + h('III.6 · Deal-specific factors', 'Scores 4.62 / 10 · weight 10% with the full factor table')
            + '<h2>III.7 · Framework Scoring Summary</h2>\n<section class="scorecard">bars</section>'
            + '<div class="part-h"><span>A</span>Appendix</div>' + h('A.1 · Sources and References') + h('A.2 · Definitions and Methodology')
            + '<h2>Deal lead review — comments applied</h2><table><tr><td>c</td></tr></table>')
    doc = '<html><body><div class="wrap"><header class="top"><h1>T</h1></header>' + body + '<footer>f</footer></div></body></html>'
    out, found = MC.structural(doc, sc, summ)
    heads = [engine.norm_head(x) for x in re.findall(r'<h2[^>]*>(.*?)</h2>', out)]
    assert heads == ['1 · deal overview', '2 · company overview', '3 · industry primer and independent market assessment',
                     '4 · business model, value chain, competitive landscape and exitability', '5 · value creation plan',
                     '6 · financials and business plan', '7 · valuation analysis', '8 · returns analysis and independent sensitivities',
                     'ii · investment pros and cons', 'iii · adcg buyout deal scoring', 'iii.1 · sector focus', 'iii.2 · sponsor quality', 'iii.3 · business quality',
                     'iii.4 · valuation & leverage', 'iii.5 · alignment', 'iii.6 · deal-specific factors',
                     'iii.7 · framework scoring summary', 'iv · recommendation and next steps', 'a.1 · sources and references',
                     'a.2 · definitions and methodology', 'deal lead review — comments applied'], heads
    assert '[SCORECARD' not in out and out.count('class="scorecard"') == 1 and out.count('<!--spider-->') == 1
    assert 'full factor table' in out and out.count('class="sc-head"') == 1
    assert out.index('<h2 class="part">III · ADCG Buyout Deal Scoring</h2>') < out.index('class="sc-head"') < out.index('III.1 · Sector Focus')
    assert '<span>III</span>' not in out
    assert out.index('<span>A</span>') < out.index('A.1 ·') and out.index('II · Investment') < out.index('III · ADCG')
    # a revision block holding several sections is split, never pasted into one slot
    new, done = engine.apply_sections(out, ['<h2>1 · Deal Overview</h2><p>new 1</p><h2>8 · Returns Analysis and Independent Sensitivities</h2><p>new 8</p>'])
    assert len(done) == 2 and new.count('8 · Returns Analysis') == 1 and new.index('new 1') < new.index('2 · Company Overview') < new.index('new 8')


def test_part_iii_always_gets_its_heading():
    """Part III is named like II and IV (deal lead, 24-Dec-26): 'III · ADCG <framework> Deal Scoring', then III.1 …"""
    from apps.deals import memo_check as MC
    sc = {'sections': [{'name': n, 'weight': 20} for n in ['Theme', 'Valuation & Evolution', 'Investor Syndicate', 'Company & Management', 'Competition']]}
    doc = ('<div class="wrap"><header>t</header><h2>1 · Deal Overview</h2><p>a</p><h2 class="part">II · Investment Pros and Cons</h2><p>b</p>'
           '<h2>III.1 · Theme</h2><p>c</p><h2>III.6 · Framework Scoring Summary</h2><section class="scorecard">x</section>'
           '<h2 class="part">IV · Recommendation and Next Steps</h2><p>d</p><footer>f</footer></div>')
    out, found = MC.structural(doc, sc, {'sections': {}})
    assert '<h2 class="part">III · ADCG Venture Growth Deal Scoring</h2><h2>III.1 · Theme</h2>' in out
    assert any('no heading' in f['issue'] for f in found)
    again, f2 = MC.structural(out, sc, {'sections': {}})
    assert again == out and not f2          # stable: a fixed memo is left alone


def test_spider_scale_separates_clustered_scores():
    from apps.deals import spider as SP
    ax = [{'name': n, 'label': n, 'value': v, 'note': ''} for n, v in
          [('Sector Focus', 7.2), ('Sponsor Quality', 7.8), ('Business Quality', 7.0), ('Valuation & Leverage', 6.1), ('Alignment', 7.4)]]
    out = SP.scale(ax, {'Sector Focus': 6.8, 'Sponsor Quality': 7.0, 'Business Quality': 6.9, 'Valuation & Leverage': 6.9, 'Alignment': 7.0}, 6)
    r = {a['name']: a['r'] for a in out}
    assert r['Sponsor Quality'] > 0.9 and r['Valuation & Leverage'] < 0.45          # 1.7 points apart now reads as a big gap
    assert {a['name']: a['rank'] for a in out}['Valuation & Leverage'] == 'weakest'
    assert {a['name']: a['rank'] for a in out}['Sponsor Quality'] == 'strongest'
    assert {a['name']: a.get('vs_pipeline') for a in out}['Valuation & Leverage'] == 'below'
    assert all('peer_r' in a for a in out) and out[0]['n_peers'] == 6
    flat = SP.scale([{'name': str(i), 'label': str(i), 'value': 7.0, 'note': ''} for i in range(5)])
    assert len({a['r'] for a in flat}) == 1 and all(a['rank'] == 'middle' for a in flat)   # equal scores stay honest
    svg = SP.svg(out)
    assert 'stroke-dasharray' in svg and '#b9473f' in svg and '7.8' not in svg
