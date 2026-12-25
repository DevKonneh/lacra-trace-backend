import copy
import json
import unittest
from pathlib import Path
from phase1 import Rejected
from trace_adapter import import_snapshot,staged_producer_purchase,attach_provenance

SNAPSHOT=Path(__file__).resolve().parents[1]/'cmis_snapshot.json'
mapping={'farmer_by_trace_user':{'PILOT-TRACE-A':'PILOT-FARMER-A','PILOT-TRACE-B':'PILOT-FARMER-B'},
         'business_by_trace_user':{'PILOT-TRACE-BUYER':'PILOT-BUYER'},
         'commodity_by_trace_id':{'PILOT-TRACE-COCOA':'COCOA'},'volume_unit':'kg'}
def txn(suffix='A',volume='300.00'):
    return {'id':'PILOT-TRANSACTION-'+suffix,'type':'producer','status':'accepted',
            'commodity_id':'PILOT-TRACE-COCOA','volume':volume,'seller_id':'PILOT-TRACE-'+suffix,
            'buyer_id':'PILOT-TRACE-BUYER','is_buying_from_farmer':True}
class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.snapshot=json.loads(SNAPSHOT.read_text())
        self.db,self.provenance=import_snapshot(self.snapshot)
    def tearDown(self): self.db.close()
    def purchase(self, transaction=None,plot='PILOT-PLOT-A',crosswalk=None):
        return staged_producer_purchase(self.db,transaction or txn(),crosswalk or mapping,plot,'2026-12-20','2026-12-25')
    def test_full_path(self):
        a=self.purchase(); b=self.purchase(txn('B','200.00'),'PILOT-PLOT-B')
        self.assertEqual(a,self.purchase()) # same event does not credit twice
        lines=[{'batch_id':r['batch_id'],'lot_id':r['lot_id'],'weight_kg':r['weight_kg']} for r in (a,b)]
        agg=self.db.aggregate('PILOT-AGGREGATE','PILOT-BUYER',lines,'2026-12-25')
        for l in lines: l['batch_id']=agg['batch_id']
        for i,sender,recipient in [(1,'PILOT-BUYER','PILOT-AGENCY'),(2,'PILOT-AGENCY','PILOT-EXPORTER')]:
            t=self.db.dispatch('PILOT-SEND-'+str(i),sender,recipient,lines,'2026-12-25')
            self.db.receive('PILOT-RECEIVE-'+str(i),t['transfer_id'],recipient,'2026-12-25')
        result=self.db.shipment_draft('PILOT-DRAFT','PILOT-EXPORTER','Synthetic EU destination',lines,'2026-12-25')
        self.assertEqual(result['evidence']['total_weight_kg'],'500.000')
        self.assertEqual({x['plot_id'] for x in result['evidence']['sources']},{'PILOT-PLOT-A','PILOT-PLOT-B'})
        linked=attach_provenance(result,self.provenance)
        self.assertEqual(len(linked['draft_hash']),64)
        self.assertEqual({x['cmis_geometry_hash'] for x in linked['draft']['cmis_provenance']},
                         {self.provenance[k]['cmis_geometry_hash'] for k in ['PILOT-PLOT-A','PILOT-PLOT-B']})
        self.assertEqual(self.db.reconcile()['reconciled'],True)
    def test_wrong_farmer_or_commodity(self):
        for plot in ('PILOT-PLOT-B','PILOT-PLOT-A-PALM'):
            with self.assertRaises(Rejected): self.purchase(plot=plot)
    def test_pending_and_downstream_rejected(self):
        for changes in ({'status':'pending'},{'type':'downstream'},{'is_buying_from_farmer':False}):
            with self.assertRaises(Rejected): self.purchase({**txn(),**changes})
    def test_quantity_and_unit(self):
        for value in ('-1','0','1.001','1e2',300.0,'100000000.00'):
            with self.assertRaises(Rejected): self.purchase(txn(volume=value))
        with self.assertRaises(Rejected): self.purchase(crosswalk={**mapping,'volume_unit':'tonne'})
    def test_missing_crosswalk_and_changed_replay(self):
        with self.assertRaises(Rejected): self.purchase(crosswalk={**mapping,'farmer_by_trace_user':{}})
        self.purchase()
        with self.assertRaises(Rejected): self.purchase(txn(volume='301.00'))
    def test_missing_provenance_real_identifiers_and_duplicates(self):
        for mutate in [lambda s:s.update(synthetic=False),
                       lambda s:s['plots'][0].update(cmis_geometry_hash=''),
                       lambda s:s['plots'][0].update(legal_document_ids=[]),
                       lambda s:s['farmers'][0].update(id='real-id'),
                       lambda s:s['farmers'].append(copy.deepcopy(s['farmers'][0]))]:
            s=copy.deepcopy(self.snapshot);mutate(s)
            with self.assertRaises(Rejected): import_snapshot(s)
    def test_business_or_plot_held_blocks_purchase(self):
        for kind in ['business','plot']:
            s=copy.deepcopy(self.snapshot)
            if kind=='business': s['businesses'][0]['credential_status']='HELD'
            else: s['plots'][0]['record']['review_state']='NEEDS_REVIEW'
            db,_=import_snapshot(s)
            try:
                with self.assertRaises(Rejected): staged_producer_purchase(db,txn(),mapping,'PILOT-PLOT-A','2026-12-20','2026-12-25')
            finally: db.close()
