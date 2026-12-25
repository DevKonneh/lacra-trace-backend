"""Run an isolated 500 kg cocoa pilot and output a machine-readable receipt."""
import json
from fixtures import seed, to_exporter, EXPORTER, WHEN, PALM_A

def main():
    db=seed()
    try:
        lines=to_exporter(db)
        before=db.reconcile()
        draft=db.shipment_draft("PILOT-SHIPMENT-DRAFT",EXPORTER,"Netherlands",lines,WHEN)
        after=db.reconcile()
        result={
            "environment":"LOCAL_SYNTHETIC_STAGING_ONLY",
            "source_systems_simulated":["CMIS","TRACE"],
            "production_connections":0,
            "before_shipment":before,
            "draft":draft,
            "after_shipment":after,
            "unrelated_palm_plot_excluded":PALM_A not in {p["plot_id"] for p in draft["evidence"]["sources"]},
            "official_dds_submitted":False,
        }
        print(json.dumps(result,indent=2,sort_keys=True))
        if not (
            before["reconciled"] and after["reconciled"] and result["unrelated_palm_plot_excluded"]
            and draft["evidence"]["total_weight_kg"]=="500.000"
        ):
            raise SystemExit("Pilot did not reconcile.")
    finally:
        db.close()

if __name__=="__main__":
    main()
