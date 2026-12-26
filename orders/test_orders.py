import copy
import json
import tempfile
import unittest
from pathlib import Path
from orders import COMMANDS, handle

OBS='2026-12-26T00:00:00Z'
ASOF='2026-12-27T00:00:00Z'


def snap(records, complete=True):
    return {'records':records,'complete':complete,'observed_at':OBS,'source':'synthetic-test'}


def fixture():
    p={'store':'demo','scheme':'fbs','posting':'P1','cohort':'C1','eligible':True,
       'created_at':'2026-12-01T00:00:00Z','delivered_at':'2026-12-05T00:00:00Z',
       'status':'delivered','promised_at':'2026-12-06T00:00:00Z',
       'buyer':{'name':'PRIVATE'}, 'items':[
           {'line_id':'L1','sku':'001','offer_id':'A','product_id':'01','quantity':2},
           {'line_id':'L2','sku':'002','offer_id':'B','product_id':'02','quantity':1}]}
    r={'store':'demo','posting':'P1','return_id':'R1','line_id':'L1','sku':'001',
       'category':'post_delivery_return','received_quantity':1,'resalable_quantity':0,
       'received_at':'2026-12-10T00:00:00Z','refund':{'amount':'10.00','currency':'RUB'},
       'logistics':'received','reversal':{'status':'not_required'}}
    e={'store':'demo','merchant_id':'M1','owner_sku_code':'001','erp_id':'E1',
       'specification':'blue','approval_status':'draft','enabled':False,'title':'synthetic'}
    return {'orders':snap([p]),'returns':snap([r]),
            'cases':snap([{'store':'demo','case_id':'C1','kind':'review','posting':'P1',
                'sku':'001','event_id':'EV1','cause':'quality','deadline':'2026-12-28T12:00:00Z',
                'tz':'Europe/Moscow','owner':'agent-a','receipt':None,'buyer_text':'PRIVATE'}]),
            'certificates':snap([{'store':'demo','certificate_id':'CERT1','hs_codes':['9503'],
                'materials':['plastic'],'valid_from':'2026-01-01','valid_to':'2027-01-01',
                'bound':True,'platform_status':'pending'}]),
            'purchases':snap([{'store':'demo','source':'ledger','batch':'B1','owner_sku_code':'001',
                'specification':'blue','quantity':'2','unit_price':'10.20','freight':'1.00','currency':'CNY',
                'actual':{'quantity':'1','unit_price':'10.30','freight':'1.20','currency':'CNY'}}]),
            'erp_adapter':{'enabled':True,'read_allowed':True,'store':'demo','merchant_id':'M1'},
            'erp_products':snap([e]),'erp_uploads':snap([]),'erp_inbounds':snap([])}


class OrdersTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data=fixture()
    def path(self,name,body):
        p=Path(self.tmp.name)/name
        p.write_text(json.dumps(body),encoding='utf-8')
        return str(p)
    def call(self,command,**kw):
        return handle(command,{},dict(store='demo',**kw),self.data)
    def rates(self,**kw):
        return self.call('return rates',cohort='C1',as_of=ASOF,settle_days='14',**kw)
    def test_registry(self):
        self.assertEqual(len(COMMANDS),28)
        for cmd,s in COMMANDS.items():
            self.assertEqual(len(cmd.split()),2)
            self.assertIn(s['mode'],{'R','P','W'})
            self.assertTrue(s['help'])
            self.assertTrue(all(not x.startswith('-') and '_' not in x for x in s['options']))
    def test_g01_all_verbs_window_pagination_and_redaction(self):
        for verb in ('list','show','unfulfilled','export'):
            with self.subTest(verb=verb):
                args={'scheme':'fbs'}
                if verb=='show': args['posting']='P1'
                out=self.call('order '+verb,**args)
                self.assertEqual(out['status'],'ok')
                self.assertNotIn('PRIVATE',json.dumps(out))
        out=self.call('order export',scheme='fbs',date_field='created_at',
                      **{'from':'2026-12-01','to':'2026-12-01','tz':'UTC'})
        self.assertEqual(out['window']['end_exclusive'],'2026-12-02T00:00:00+00:00')
        self.assertEqual(len(out['records']),1)
        self.data['orders']['records']*=2
        self.assertEqual(len(self.call('order list',scheme='fbs')['records']),1)
        self.data['orders']['records'].append(dict(self.data['orders']['records'][0],posting='P2'))
        out=self.call('order list',scheme='fbs',limit='1')
        self.assertEqual(out['pagination']['next_cursor'],'1')
        self.assertEqual(out['status'],'partial')
    def test_g01_line_resolution_and_bad_parameters(self):
        out=self.call('order show',scheme='fbs',posting='P1',sku='001',offer_id='A')
        self.assertEqual(out['records'][0]['matched_line_ids'],['L1'])
        out=self.call('order list',scheme='fbs',sku='001',offer_id='B')
        self.assertIn('identifiers_point_to_different_lines',out['missing_reasons'])
        with self.assertRaises(ValueError): self.call('order list',scheme='bad')
        with self.assertRaises(ValueError): self.call('order show',scheme='fbs')
        with self.assertRaises(ValueError): self.call('order show',scheme='fbs',posting=1)
    def test_g02_each_verb_dedup_and_component_reconciliation(self):
        self.data['returns']['records']*=2
        for verb in ('list','reconcile'):
            out=self.call('return '+verb,posting='P1')
            self.assertEqual(len(out['records']),1)
            if verb=='reconcile':
                self.assertEqual(set(out['records'][0]['reconciliation']),
                                 {'refund','logistics','received_quantity','resalable_quantity','reversal'})
        self.data['returns']['records'][0].pop('refund')
        self.assertEqual(self.call('return reconcile')['status'],'partial')
    def test_g03_two_delivered_one_returned_cross_sku(self):
        out=self.rates()
        self.assertEqual(out['status'],'ok')
        a,b=out['groups']
        self.assertEqual(a['rates']['posting_return_rate'],'1')
        self.assertEqual(a['rates']['unit_return_rate'],'0.5')
        self.assertEqual(b['rates']['posting_return_rate'],'0')
        self.assertEqual(b['rates']['unit_return_rate'],'0')
        self.assertEqual(len(self.rates(sku='001')['groups']),1)
    def test_g03_cancellation_dedupe_and_settlement_source(self):
        p=copy.deepcopy(self.data['orders']['records'][0])
        p.update(posting='P2',delivered_at=None,cancelled_at='2026-12-03T00:00:00Z')
        self.data['orders']['records'].extend([p,copy.deepcopy(p)])
        self.assertEqual(self.rates()['groups'][0]['rates']['cancellation_rate'],'0.5')
        self.data['orders']['records'][0].update(settlement_source='manual',settled_at='2026-12-20T00:00:00Z')
        out=self.call('return rates',cohort='C1',as_of=ASOF,settle_source='manual')
        self.assertEqual(out['groups'][0]['rates']['unit_return_rate'],'0.5')
    def test_g03_incomplete_immature_unknown_unlinked_and_future(self):
        mutations=[
            lambda d:d['orders'].update(complete=False),
            lambda d:d['orders']['records'][0].update(delivered_at='2026-12-25T00:00:00Z'),
            lambda d:d['orders']['records'][0]['items'][0].pop('quantity'),
            lambda d:d['returns']['records'][0].pop('received_quantity'),
            lambda d:d['returns']['records'][0].pop('line_id'),
            lambda d:d['returns']['records'][0].update(line_id='missing'),
            lambda d:d['orders']['records'][0].update(eligible=False),
        ]
        for mutate in mutations:
            self.data=fixture(); mutate(self.data)
            out=self.rates()
            self.assertEqual(out['status'],'partial')
            self.assertTrue(out['groups'][0]['missing_reasons'])
        self.data=fixture()
        self.data['returns']['records'][0].update(observed_at='2026-12-28T00:00:00Z')
        out=self.rates()
        self.assertIn('history_unavailable',out['missing_reasons'])
        self.assertIsNone(out['groups'][0]['rates']['unit_return_rate'])
        for args in ({'cohort':'C1','settle_days':'14'}, {'cohort':'C1','as_of':ASOF},
                     {'cohort':'C1','as_of':ASOF,'settle_days':'-1'},
                     {'cohort':'C1','as_of':ASOF,'settle_days':'1','settle_source':'x'}):
            with self.assertRaises(ValueError): self.call('return rates',**args)
    def test_g04_each_verb_and_missing_deadline(self):
        for verb in ('list','show','deadlines'):
            out=self.call('case '+verb,kind='review',case_id='C1')
            self.assertEqual(out['status'],'ok')
            self.assertNotIn('PRIVATE',json.dumps(out))
        self.data['cases']['records'][0].pop('deadline')
        self.assertIn('deadline_manual_verification',self.call('case deadlines',kind='review')['missing_reasons'])
    def test_g05_all_verbs_preview_only(self):
        evidence=self.path('evidence.json',{'response_points':['已登记质量问题，待人工核查。']})
        for verb in ('draft','preview'):
            args=dict(case_id='C1',action='reply',evidence=evidence)
            out=self.call('case '+verb,**args)
            self.assertEqual(out['status'],'preview')
            self.assertIn('已登记',out['after']['reply_draft'])
            self.assertFalse(out['impact']['execution_allowed'])
            self.assertEqual(self.call('case '+verb,apply=True,**args)['status'],'blocked')
        for action in ('ship','cancel'):
            out=self.call('order preview',posting='P1',action=action)
            self.assertEqual(out['status'],'preview')
            self.assertFalse(out['impact']['inventory_adjustment'])
            self.assertEqual(self.call('order preview',posting='P1',action=action,apply=True)['status'],'blocked')
    def test_k01_each_verb_binding_pending_no_duplicate(self):
        for verb in ('coverage','status'):
            out=self.call('certificate '+verb,hs_code='9503',material='plastic')
            self.assertTrue(out['checks'][0]['scope_matches'])
            self.assertTrue(out['checks'][0]['valid'])
            self.assertEqual(out['checks'][0]['platform_status'],'pending')
        args=dict(hs_code='9503',material='plastic',action='bind')
        self.assertEqual(self.call('certificate preview',**args)['status'],'skipped')
        self.data['certificates']['records'][0]['bound']=False
        out=self.call('certificate preview',**args)
        self.assertEqual(out['status'],'preview')
        self.assertIn('product_facts_evidence_missing',out['missing_reasons'])
        self.assertEqual(self.call('certificate preview',apply=True,**args)['status'],'blocked')
    def test_k02_each_verb_decimal_unknown_actual(self):
        for verb in ('snapshot','compare','reconcile'):
            out=self.call('purchase '+verb,source='ledger',batch='B1')
            self.assertEqual(out['status'],'ok')
            if verb!='snapshot': self.assertEqual(out['records'][0]['differences']['unit_price'],'0.10')
        self.data['purchases']['records'][0].pop('actual')
        self.assertEqual(self.call('purchase compare',source='ledger',batch='B1')['status'],'partial')
    def test_k04_each_verb_adapter_and_merchant_boundaries(self):
        for verb in ('lookup','reconcile'):
            self.assertEqual(self.call('erp '+verb,owner_sku_code='001')['status'],'ok')
        for field,value in [('enabled',False),('read_allowed',False),('store','other')]:
            self.data=fixture(); self.data['erp_adapter'][field]=value
            self.assertEqual(self.call('erp lookup',owner_sku_code='001')['status'],'blocked')
        self.data=fixture(); self.data['erp_products']['records']*=2
        self.assertEqual(self.call('erp lookup',owner_sku_code='001')['status'],'blocked')
    def test_k05_each_verb_independent_no_implicit_upload_submit(self):
        p=Path(self.tmp.name)/'asset.txt'; p.write_text('synthetic',encoding='utf-8')
        out=self.call('erp upload',file=str(p))
        self.assertEqual(out['status'],'preview')
        self.data['erp_uploads']['records']=[{'store':'demo','merchant_id':'M1','sha256':out['after']['sha256'],'reference':'UP1'}]
        self.assertEqual(self.call('erp upload',file=str(p))['reference'],'UP1')
        draft=self.path('draft.json',{'owner_sku_code':'002','specification':'red','title':'test','uploaded_references':['UP1']})
        out=self.call('erp create',draft=draft)
        self.assertEqual(out['status'],'preview')
        self.assertEqual(out['request']['action'],'create')
        self.assertEqual(out['after']['approval_status'],'draft')
        self.assertFalse(out['after']['enabled'])
        self.assertEqual(out['impact']['implicit_actions'],[])
        self.assertEqual(self.call('erp submit',erp_id='E1')['request']['action'],'submit')
        self.assertEqual(self.data['erp_products']['records'][0]['approval_status'],'draft')
    def test_k05_duplicates_incomplete_crossmerchant_and_invalid_draft(self):
        draft=self.path('draft.json',{'owner_sku_code':'001','specification':'blue','title':'x'})
        self.assertEqual(self.call('erp create',draft=draft)['status'],'skipped')
        self.data['erp_products']['complete']=False
        self.assertEqual(self.call('erp submit',erp_id='E1')['status'],'blocked')
        self.data=fixture(); self.data['erp_products']['records'][0]['merchant_id']='M2'
        self.assertEqual(self.call('erp submit',erp_id='E1')['status'],'blocked')
        self.data=fixture()
        draft=self.path('bad.json',{'owner_sku_code':'002','specification':'blue','title':'x','submit':True})
        with self.assertRaises(ValueError): self.call('erp create',draft=draft)
        with self.assertRaises(ValueError): self.call('erp create')
    def test_k06_each_transition_no_chaining(self):
        self.assertEqual(self.call('erp edit',erp_id='E1',specification='red')['request']['action'],'edit')
        self.data['erp_products']['records'][0]['approval_status']='pending'
        self.assertEqual(self.call('erp edit',erp_id='E1',specification='red')['status'],'blocked')
        out=self.call('erp reject',erp_id='E1',reason='spec correction')
        self.assertEqual(out['after']['approval_status'],'rejected')
        self.assertEqual(out['request']['action'],'reject')
        self.assertEqual(self.call('erp resubmit',erp_id='E1')['status'],'blocked')
        self.data['erp_products']['records'][0]['approval_status']='rejected'
        self.assertEqual(self.call('erp resubmit',erp_id='E1')['request']['action'],'resubmit')
        self.assertEqual(self.call('erp edit',erp_id='E1',specification='blue')['status'],'skipped')
    def test_k07_single_draft_enabled_items_dedup_conflict(self):
        item={'erp_id':'E1','owner_sku_code':'001','specification':'blue','quantity':'2'}
        plan=self.path('inbound.json',{'inbound_key':'I1','batch':'B1','remark':'batch B1','items':[item]})
        self.assertEqual(self.call('erp inbound-draft',plan=plan)['status'],'blocked')
        self.data['erp_products']['records'][0].update(approval_status='approved',enabled=True)
        out=self.call('erp inbound-draft',plan=plan)
        self.assertEqual(out['status'],'preview')
        self.assertEqual(out['after']['status'],'draft')
        self.assertEqual(out['impact']['side_effects'],['inbound-draft'])
        existing=dict(out['after'],store='demo',merchant_id='M1')
        self.data['erp_inbounds']['records'].append(existing)
        self.assertEqual(self.call('erp inbound-draft',plan=plan)['status'],'skipped')
        existing['items'][0]['quantity']=9
        self.assertEqual(self.call('erp inbound-draft',plan=plan)['status'],'blocked')
    def test_k07_batch_remark_duplicate_items_multi_action_rejected(self):
        self.data['erp_products']['records'][0].update(approval_status='approved',enabled=True)
        item={'erp_id':'E1','owner_sku_code':'001','specification':'blue','quantity':'2'}
        for name,body in [('missing',{'inbound_key':'I1','batch':'B1','items':[item]}),
                          ('duplicate',{'inbound_key':'I1','items':[item,item]}),('multi',{'drafts':[]})]:
            with self.assertRaises(ValueError): self.call('erp inbound-draft',plan=self.path(name+'.json',body))
    def test_determinism_nonmutation_and_missing_sources(self):
        before=copy.deepcopy(self.data)
        self.assertEqual(self.call('erp submit',erp_id='E1'),self.call('erp submit',erp_id='E1'))
        self.assertEqual(self.data,before)
        json.dumps(self.call('erp submit',erp_id='E1'))
        self.assertEqual(handle('order show',{'store':'wrong','scheme':'fbs'},
                                {'store':'demo','posting':'P1'},self.data)['status'],'ok')
        self.assertEqual(handle('erp submit',{}, {'store':'demo','erp_id':'E1'}, {})['status'],'blocked')
        self.assertEqual(handle('order list',{}, {'store':'demo','scheme':'fbs'}, {})['status'],'partial')
        with self.assertRaises(ValueError): handle('erp submit',{}, {'store':['demo'],'erp_id':'E1'},self.data)


if __name__=='__main__':
    unittest.main()
