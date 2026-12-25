import unittest
from copy import deepcopy
from phase1 import Rejected, digest
from fixtures import *


class TestPhase1(unittest.TestCase):
    def setUp(self):
        self.db=seed()

    def tearDown(self):
        self.db.close()

    def test_01_full_cocoa_pilot_and_no_unrelated_plot(self):
        lines=to_exporter(self.db)
        draft=self.db.shipment_draft("PILOT-DRAFT",EXPORTER,"Netherlands",lines,WHEN)
        e=draft["evidence"]
        self.assertEqual(e["total_weight_kg"],"500.000")
        self.assertEqual({x["plot_id"] for x in e["sources"]},{COCOA_A,COCOA_B})
        self.assertNotIn(PALM_A,{x["plot_id"] for x in e["sources"]})
        self.assertEqual(e["status"],"DRAFT_EVIDENCE_ONLY")
        self.assertEqual(digest(e),draft["evidence_hash"])
        self.assertTrue(self.db.reconcile()["reconciled"])

    def test_02_idempotent_purchase_replay(self):
        a=self.db.purchase("PILOT-RETRY",BUYER,COCOA_A,"COCOA","300",HARVEST,WHEN)
        replay=self.db.purchase("PILOT-RETRY",BUYER,COCOA_A,"COCOA","300.000",HARVEST,WHEN)
        self.assertEqual(a,replay)
        self.assertEqual(self.db.available(BUYER,a["batch_id"],a["lot_id"]),"300.000")

    def test_03_changed_retry_rejected(self):
        self.db.purchase("PILOT-RETRY",BUYER,COCOA_A,"COCOA",300,HARVEST,WHEN)
        with self.assertRaisesRegex(Rejected,"Conflicting retry"):
            self.db.purchase("PILOT-RETRY",BUYER,COCOA_A,"COCOA",301,HARVEST,WHEN)

    def test_04_suspended_license_and_stale_update(self):
        self.db.sync_business("PILOT-SUSPEND",business_record(BUYER,"LOCAL_BUYER",credential_status="SUSPENDED",source_revision=2))
        with self.assertRaisesRegex(Rejected,"Stale business"):
            self.db.sync_business("PILOT-STALE",business_record(BUYER,"LOCAL_BUYER"))
        with self.assertRaisesRegex(Rejected,"currently valid"):
            self.db.purchase("PILOT-PURCHASE",BUYER,COCOA_A,"COCOA",300,HARVEST,WHEN)

    def test_05_expired_permit(self):
        self.db.sync_business("PILOT-EXPIRE",business_record(BUYER,"LOCAL_BUYER",valid_until="2026-12-24",source_revision=2))
        with self.assertRaises(Rejected):
            self.db.purchase("PILOT-PURCHASE",BUYER,COCOA_A,"COCOA",1,HARVEST,WHEN)

    def test_06_wrong_commodity(self):
        with self.assertRaises(Rejected):
            self.db.purchase("PILOT-PURCHASE",BUYER,PALM_A,"COCOA",1,HARVEST,WHEN)
        self.db.sync_business("PILOT-COCOA-ONLY",business_record(BUYER,"LOCAL_BUYER",commodities=["COCOA"],source_revision=2))
        with self.assertRaisesRegex(Rejected,"authorize this commodity"):
            self.db.purchase("PILOT-PALM",BUYER,PALM_A,"OIL_PALM",1,HARVEST,WHEN)

    def test_07_missing_legal_evidence(self):
        with self.assertRaisesRegex(Rejected,"Eligibility needs"):
            self.db.sync_plot("PILOT-BAD-REVIEW",plot_record(COCOA_A,FARMER_A,"COCOA",0,legal_evidence=None,source_revision=2))

    def test_08_unverified_farmer_and_stale_identity(self):
        self.db.sync_farmer("PILOT-UNVERIFY",FARMER_A,False,2)
        with self.assertRaises(Rejected):
            self.db.sync_farmer("PILOT-STALE-ID",FARMER_A,True,1)
        with self.assertRaisesRegex(Rejected,"eligibility"):
            self.db.purchase("PILOT-PURCHASE",BUYER,COCOA_A,"COCOA",300,HARVEST,WHEN)

    def test_09_pending_risk(self):
        self.db.sync_plot("PILOT-PENDING",plot_record(COCOA_A,FARMER_A,"COCOA",0,review_state="PENDING",risk_evidence=None,assessed_on=None,source_revision=2))
        with self.assertRaisesRegex(Rejected,"eligibility"):
            self.db.purchase("PILOT-PURCHASE",BUYER,COCOA_A,"COCOA",1,HARVEST,WHEN)

    def test_10_double_spend_reserved_quantity(self):
        a,_=purchase_pair(self.db)
        t=self.db.dispatch("PILOT-SEND-A",BUYER,AGENCY,[line(a)],WHEN)
        self.assertEqual(self.db.available(BUYER,a["batch_id"],a["lot_id"]),"0.000")
        self.assertEqual(self.db.available(AGENCY,a["batch_id"],a["lot_id"]),"0.000")
        with self.assertRaisesRegex(Rejected,"Insufficient"):
            self.db.dispatch("PILOT-DUP-SEND",BUYER,EXPORTER,[line(a)],WHEN)
        self.assertTrue(self.db.reconcile()["reconciled"])
        self.db.receive("PILOT-ACK",t["transfer_id"],AGENCY,WHEN)
        self.assertEqual(self.db.available(AGENCY,a["batch_id"],a["lot_id"]),"300.000")

    def test_11_acknowledgment_exactly_once(self):
        a,_=purchase_pair(self.db)
        t=self.db.dispatch("PILOT-SEND",BUYER,AGENCY,[line(a)],WHEN)
        ack=self.db.receive("PILOT-ACK",t["transfer_id"],AGENCY,WHEN)
        self.assertEqual(ack,self.db.receive("PILOT-ACK",t["transfer_id"],AGENCY,WHEN))
        with self.assertRaisesRegex(Rejected,"already received"):
            self.db.receive("PILOT-ACK-NEW",t["transfer_id"],AGENCY,WHEN)
        self.assertEqual(self.db.available(AGENCY,a["batch_id"],a["lot_id"]),"300.000")
        self.assertTrue(self.db.reconcile()["reconciled"])

    def test_12_wrong_recipient(self):
        a,_=purchase_pair(self.db)
        t=self.db.dispatch("PILOT-SEND",BUYER,AGENCY,[line(a)],WHEN)
        with self.assertRaisesRegex(Rejected,"wrong recipient"):
            self.db.receive("PILOT-WRONG-ACK",t["transfer_id"],EXPORTER,WHEN)

    def test_13_mixed_commodities(self):
        a,_=purchase_pair(self.db)
        palm=self.db.purchase("PILOT-PALM",BUYER,PALM_A,"OIL_PALM",1,HARVEST,WHEN)
        with self.assertRaisesRegex(Rejected,"mix commodities"):
            self.db.aggregate("PILOT-MIX",BUYER,[line(a),line(palm)],WHEN)

    def test_14_rollback_partial_multi_lot_transfer(self):
        a,b=purchase_pair(self.db)
        with self.assertRaisesRegex(Rejected,"Insufficient"):
            self.db.dispatch("PILOT-BAD-SEND",BUYER,AGENCY,[line(a),line(b,999)],WHEN)
        self.assertEqual(self.db.available(BUYER,a["batch_id"],a["lot_id"]),"300.000")
        self.assertEqual(self.db.available(BUYER,b["batch_id"],b["lot_id"]),"200.000")
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM transfers")["c"],0)
        self.assertTrue(self.db.reconcile()["reconciled"])

    def test_15_remap_blocks_new_draft_even_after_reevaluation(self):
        lines=to_exporter(self.db)
        remap=plot_record(COCOA_A,FARMER_A,"COCOA",0.03,source_revision=2,geometry_version=2,
                          review_state="PENDING",risk_evidence=None,assessed_on=None)
        self.db.sync_plot("PILOT-REMAP",remap)
        with self.assertRaisesRegex(Rejected,"eligibility"):
            self.db.shipment_draft("PILOT-DRAFT",EXPORTER,"Netherlands",lines,WHEN)
        fresh=deepcopy(remap)
        fresh.update(source_revision=3,review_state="ELIGIBLE",risk_evidence="PILOT-FRESH-RISK",assessed_on=WHEN)
        self.db.sync_plot("PILOT-REVIEW",fresh)
        with self.assertRaisesRegex(Rejected,"geometry changed"):
            self.db.shipment_draft("PILOT-DRAFT-2",EXPORTER,"Netherlands",lines,WHEN)
        self.assertTrue(self.db.reconcile()["reconciled"])

    def test_16_immutable_snapshot_and_reserved_weight(self):
        lines=to_exporter(self.db)
        draft=self.db.shipment_draft("PILOT-DRAFT",EXPORTER,"Netherlands",lines,WHEN)
        self.db.sync_plot("PILOT-REMAP",plot_record(COCOA_A,FARMER_A,"COCOA",0.03,source_revision=2,geometry_version=2,review_state="NEEDS_REVIEW"))
        self.assertEqual(self.db.evidence(draft["shipment_id"])["evidence_hash"],draft["evidence_hash"])
        self.assertEqual(self.db.evidence(draft["shipment_id"])["evidence"],draft["evidence"])
        self.assertEqual(self.db.shipment_draft("PILOT-DRAFT",EXPORTER,"Netherlands",lines,WHEN),draft)

    def test_17_shipping_twice_rejected(self):
        lines=to_exporter(self.db)
        self.db.shipment_draft("PILOT-DRAFT",EXPORTER,"Netherlands",lines,WHEN)
        with self.assertRaisesRegex(Rejected,"Insufficient"):
            self.db.shipment_draft("PILOT-DRAFT-2",EXPORTER,"Netherlands",lines,WHEN)

    def test_18_split_and_merge_conserve_mass(self):
        a,b=purchase_pair(self.db)
        child=self.db.aggregate("PILOT-SPLIT",BUYER,[line(a,100)],WHEN)
        merged=self.db.aggregate("PILOT-MERGE",BUYER,[line(a,100,child["batch_id"]),line(b,200)],WHEN)
        self.assertEqual(merged["weight_kg"],"300.000")
        self.assertEqual(self.db.available(BUYER,a["batch_id"],a["lot_id"]),"200.000")
        self.assertTrue(self.db.reconcile()["reconciled"])

    def test_19_invalid_weight_and_date(self):
        for w in [0,-1,"0.0001","NaN","Infinity"]:
            with self.subTest(w=w),self.assertRaises(Rejected):
                self.db.purchase("PILOT-INVALID",BUYER,COCOA_A,"COCOA",w,HARVEST,WHEN)
        with self.assertRaisesRegex(Rejected,"Harvest cannot"):
            self.db.purchase("PILOT-FUTURE",BUYER,COCOA_A,"COCOA",1,"2026-12-26",WHEN)

    def test_20_real_ids_rejected(self):
        with self.assertRaisesRegex(Rejected,"synthetic"):
            self.db.sync_farmer("PILOT-ID","actual-farmer-id",True)

    def test_21_duplicate_allocation_rejected(self):
        a,_=purchase_pair(self.db)
        with self.assertRaisesRegex(Rejected,"Duplicate"):
            self.db.aggregate("PILOT-DUP-LINE",BUYER,[line(a,100),line(a,100)],WHEN)

    def test_22_backdated_custody_rejected(self):
        a,_=purchase_pair(self.db)
        t=self.db.dispatch("PILOT-SEND",BUYER,AGENCY,[line(a)],WHEN)
        self.db.receive("PILOT-ACK",t["transfer_id"],AGENCY,"2026-12-26")
        with self.assertRaisesRegex(Rejected,"predates the latest custody"):
            self.db.dispatch("PILOT-BACKDATED",AGENCY,EXPORTER,[line(a)],WHEN)

    def test_23_stale_plot_and_invalid_geometry_rejected(self):
        with self.assertRaisesRegex(Rejected,"Stale plot"):
            self.db.sync_plot("PILOT-STALE",plot_record(COCOA_A,FARMER_A,"COCOA",0))
        with self.assertRaisesRegex(Rejected,"Invalid source geometry"):
            self.db.sync_plot("PILOT-INVALID-GEO",plot_record(COCOA_A,FARMER_A,"COCOA",0,source_revision=2,geometry={"type":"Polygon","coordinates":[]}))

    def test_24_identity_category_and_duplicate_credential(self):
        with self.assertRaisesRegex(Rejected,"Credential type"):
            self.db.sync_business("PILOT-BAD-LIC",business_record(EXPORTER,"EXPORTER",credential_type="PERMIT",source_revision=2))
        with self.assertRaisesRegex(Rejected,"already linked"):
            self.db.sync_business("PILOT-DUP-BUSINESS",business_record("PILOT-BUYER-2","LOCAL_BUYER",credential_id="PILOT-CREDENTIAL-"+BUYER))

    def test_25_snapshot_tamper_detection(self):
        lines=to_exporter(self.db)
        draft=self.db.shipment_draft("PILOT-DRAFT",EXPORTER,"Netherlands",lines,WHEN)
        # Deliberately simulate storage corruption in the isolated database.
        self.db.db.execute("UPDATE shipment_drafts SET evidence_json='{}' WHERE id=?",(draft["shipment_id"],))
        with self.assertRaisesRegex(Rejected,"integrity"):
            self.db.evidence(draft["shipment_id"])


if __name__ == "__main__":
    unittest.main()
