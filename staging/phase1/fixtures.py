"""Completely fabricated records; the geometries are test shapes, not Liberian farm data."""
from phase1 import PilotLedger

WHEN = "2026-12-25"
HARVEST = "2026-12-20"
FARMER_A = "PILOT-FARMER-A"
FARMER_B = "PILOT-FARMER-B"
COCOA_A = "PILOT-PLOT-COCOA-A"
COCOA_B = "PILOT-PLOT-COCOA-B"
PALM_A = "PILOT-PLOT-PALM-A"
BUYER = "PILOT-BUYER"
AGENCY = "PILOT-AGENCY"
EXPORTER = "PILOT-EXPORTER"


def plot_record(plot, farmer, commodity, offset, **overrides):
    r = {"id":plot,"farmer_id":farmer,"farm_id":plot.replace("PLOT","FARM"),
        "geoid":plot.replace("PLOT","GEOID"),"commodity":commodity,
        "geometry":{"type":"Polygon","coordinates":[[[offset,0],[offset+0.001,0],[offset+0.001,0.001],[offset,0.001],[offset,0]]]},
        "geometry_version":1,"geometry_valid":True,"review_state":"ELIGIBLE",
        "risk_evidence":"PILOT-RISK-"+plot,"legal_evidence":"PILOT-LEGAL-"+plot,
        "consent":True,"assessed_on":"2026-12-19","source_revision":1}
    r.update(overrides)
    return r


def business_record(ident,category,**overrides):
    r={"id":ident,"category":category,"credential_id":"PILOT-CREDENTIAL-"+ident,
       "credential_type":"LICENSE" if category=="EXPORTER" else "PERMIT",
       "credential_status":"VALID","valid_from":"2026-01-01","valid_until":"2027-01-01",
       "commodities":["COCOA","OIL_PALM"],"source_revision":1}
    r.update(overrides)
    return r


def seed():
    db=PilotLedger()
    db.sync_farmer("PILOT-SYNC-FARMER-A",FARMER_A,True)
    db.sync_farmer("PILOT-SYNC-FARMER-B",FARMER_B,True)
    db.sync_plot("PILOT-SYNC-COCOA-A",plot_record(COCOA_A,FARMER_A,"COCOA",0))
    db.sync_plot("PILOT-SYNC-COCOA-B",plot_record(COCOA_B,FARMER_B,"COCOA",0.01))
    # Farmer A has another farm with palm, deliberately unrelated to the cocoa transaction.
    db.sync_plot("PILOT-SYNC-PALM-A",plot_record(PALM_A,FARMER_A,"OIL_PALM",0.02))
    for ident,cat in [(BUYER,"LOCAL_BUYER"),(AGENCY,"AGENCY"),(EXPORTER,"EXPORTER")]:
        db.sync_business("PILOT-SYNC-"+ident,business_record(ident,cat))
    return db


def line(purchase,weight=None,batch_id=None):
    return {"batch_id":batch_id or purchase["batch_id"],"lot_id":purchase["lot_id"],
            "weight_kg":purchase["weight_kg"] if weight is None else weight}


def purchase_pair(db):
    a=db.purchase("PILOT-PURCHASE-A",BUYER,COCOA_A,"COCOA","300.000",HARVEST,WHEN)
    b=db.purchase("PILOT-PURCHASE-B",BUYER,COCOA_B,"COCOA","200.000",HARVEST,WHEN)
    return a,b


def to_exporter(db):
    a,b=purchase_pair(db)
    ag=db.aggregate("PILOT-AGGREGATE",BUYER,[line(a),line(b)],WHEN)
    lines=[line(a,batch_id=ag["batch_id"]),line(b,batch_id=ag["batch_id"])]
    t1=db.dispatch("PILOT-DISPATCH-1",BUYER,AGENCY,lines,WHEN)
    db.receive("PILOT-RECEIVE-1",t1["transfer_id"],AGENCY,WHEN)
    t2=db.dispatch("PILOT-DISPATCH-2",AGENCY,EXPORTER,lines,WHEN)
    db.receive("PILOT-RECEIVE-2",t2["transfer_id"],EXPORTER,WHEN)
    return lines
