"""Offline staging reference ledger. Synthetic PILOT-* records ONLY.
No HTTP, production connection, external credentials, or official DDS submission.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, InvalidOperation


class Rejected(ValueError):
    """A request is unsafe, incomplete, unauthorized or inconsistent."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def revision(value):
    if type(value) is not int or value < 1:
        raise Rejected('Source revision must be a positive integer.')
    return value


def pilot_id(value):
    if not isinstance(value, str) or not value.startswith("PILOT-") or len(value) > 150:
        raise Rejected("Only synthetic PILOT-* identifiers are permitted.")
    return value


def day(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (ValueError, TypeError) as exc:
        raise Rejected("Expected a valid ISO date.") from exc


def grams(value):
    try:
        d = Decimal(str(value))
        if not d.is_finite() or d <= 0 or d * 1000 != (d * 1000).to_integral_value():
            raise Rejected("Weight must be positive with at most three decimal places (kg).")
        result = int(d * 1000)
        if result > 10**12:
            raise Rejected("Weight is outside the staging pilot limit.")
        return result
    except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
        if isinstance(exc, Rejected):
            raise
        raise Rejected("Invalid weight.") from exc


def kg(g):
    return str((Decimal(g) / 1000).quantize(Decimal("0.001")))


def geometry_ok(g):
    """Structural check only, NOT land legality, accurate area or GIS validation."""
    if not isinstance(g, dict) or g.get("type") not in {"Point", "Polygon"}:
        return False
    def xy(v):
        return (isinstance(v, list) and len(v) == 2 and
                all(type(n) in {float, int} for n in v) and
                -180 <= v[0] <= 180 and -90 <= v[1] <= 90)
    if g["type"] == "Point":
        return xy(g.get("coordinates"))
    rings = g.get("coordinates")
    return (isinstance(rings, list) and bool(rings) and
            all(isinstance(r, list) and len(r) >= 4 and r[0] == r[-1] and
                all(xy(v) for v in r) and len({tuple(v) for v in r}) >= 3
                for r in rings))


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE farmers (id TEXT PRIMARY KEY, identity_verified INTEGER NOT NULL CHECK(identity_verified IN(0,1)), source_revision INTEGER NOT NULL CHECK(source_revision>0));
CREATE TABLE plots (
 id TEXT PRIMARY KEY, farmer_id TEXT NOT NULL REFERENCES farmers(id), farm_id TEXT NOT NULL,
 geoid TEXT NOT NULL, commodity TEXT NOT NULL, geometry_json TEXT NOT NULL,
 geometry_hash TEXT NOT NULL, geometry_version INTEGER NOT NULL CHECK(geometry_version>0),
 geometry_valid INTEGER NOT NULL CHECK(geometry_valid IN(0,1)),
 review_state TEXT NOT NULL CHECK(review_state IN('PENDING','NEEDS_REVIEW','HIGH_RISK','ELIGIBLE')),
 risk_evidence TEXT, legal_evidence TEXT, consent INTEGER NOT NULL CHECK(consent IN(0,1)),
 assessed_on TEXT, source_revision INTEGER NOT NULL CHECK(source_revision>0)
);
CREATE TABLE businesses (
 id TEXT PRIMARY KEY, category TEXT NOT NULL CHECK(category IN('LOCAL_BUYER','COOPERATIVE','AGENCY','EXPORTER')),
 credential_id TEXT NOT NULL UNIQUE,
 credential_type TEXT NOT NULL CHECK(credential_type IN('PERMIT','LICENSE')),
 credential_status TEXT NOT NULL CHECK(credential_status IN('VALID','EXPIRED','SUSPENDED','REVOKED','HELD')),
 valid_from TEXT NOT NULL, valid_until TEXT NOT NULL, commodities_json TEXT NOT NULL, source_revision INTEGER NOT NULL CHECK(source_revision>0)
);
CREATE TABLE events (
 source_system TEXT NOT NULL, event_id TEXT NOT NULL, request_hash TEXT NOT NULL,
 result_json TEXT NOT NULL, PRIMARY KEY(source_system,event_id)
);
CREATE TABLE batches (
 id TEXT PRIMARY KEY, commodity TEXT NOT NULL, created_on TEXT NOT NULL
);
CREATE TABLE lots (
 id TEXT PRIMARY KEY, purchase_event TEXT NOT NULL, plot_id TEXT NOT NULL REFERENCES plots(id),
 commodity TEXT NOT NULL, quantity_g INTEGER NOT NULL CHECK(quantity_g>0), harvest_on TEXT NOT NULL,
 captured_geometry_hash TEXT NOT NULL, captured_geometry_version INTEGER NOT NULL,
 captured_geometry_json TEXT NOT NULL, captured_geoid TEXT NOT NULL
);
CREATE TABLE batch_sources (
 batch_id TEXT NOT NULL REFERENCES batches(id), lot_id TEXT NOT NULL REFERENCES lots(id),
 source_g INTEGER NOT NULL CHECK(source_g>0), PRIMARY KEY(batch_id,lot_id)
);
CREATE TABLE genealogy (
 child_batch TEXT NOT NULL REFERENCES batches(id), parent_batch TEXT NOT NULL REFERENCES batches(id),
 lot_id TEXT NOT NULL REFERENCES lots(id), grams INTEGER NOT NULL CHECK(grams>0),
 PRIMARY KEY(child_batch,parent_batch,lot_id)
);
CREATE TABLE stock (
 holder_id TEXT NOT NULL REFERENCES businesses(id), batch_id TEXT NOT NULL,
 lot_id TEXT NOT NULL, grams INTEGER NOT NULL CHECK(grams>=0),
 PRIMARY KEY(holder_id,batch_id,lot_id),
 FOREIGN KEY(batch_id,lot_id) REFERENCES batch_sources(batch_id,lot_id)
);
CREATE TABLE movements (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL, holder_id TEXT NOT NULL REFERENCES businesses(id),
 batch_id TEXT NOT NULL, lot_id TEXT NOT NULL, delta_g INTEGER NOT NULL CHECK(delta_g!=0),
 reason TEXT NOT NULL, movement_on TEXT NOT NULL,
 FOREIGN KEY(batch_id,lot_id) REFERENCES batch_sources(batch_id,lot_id)
);
CREATE TABLE transfers (
 id TEXT PRIMARY KEY, sender TEXT NOT NULL REFERENCES businesses(id),
 recipient TEXT NOT NULL REFERENCES businesses(id), sent_on TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('PENDING','RECEIVED')), received_on TEXT
);
CREATE TABLE transfer_lines (
 transfer_id TEXT NOT NULL REFERENCES transfers(id), batch_id TEXT NOT NULL, lot_id TEXT NOT NULL,
 grams INTEGER NOT NULL CHECK(grams>0), PRIMARY KEY(transfer_id,batch_id,lot_id),
 FOREIGN KEY(batch_id,lot_id) REFERENCES batch_sources(batch_id,lot_id)
);
CREATE TABLE shipment_drafts (
 id TEXT PRIMARY KEY, exporter TEXT NOT NULL REFERENCES businesses(id), destination TEXT NOT NULL,
 created_on TEXT NOT NULL, evidence_json TEXT NOT NULL, evidence_hash TEXT NOT NULL
);
CREATE TABLE shipment_lines (
 shipment_id TEXT NOT NULL REFERENCES shipment_drafts(id), batch_id TEXT NOT NULL, lot_id TEXT NOT NULL,
 grams INTEGER NOT NULL CHECK(grams>0), PRIMARY KEY(shipment_id,batch_id,lot_id),
 FOREIGN KEY(batch_id,lot_id) REFERENCES batch_sources(batch_id,lot_id)
);
"""


class PilotLedger:
    def __init__(self):
        # Deliberately in-memory: no real database URL or production connection is possible.
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.rollback()
            raise
        else:
            self.db.commit()

    def one(self, query, args=()):
        return self.db.execute(query, args).fetchone()

    def event(self, source, event_id, operation, payload, action):
        if source not in {"CMIS", "TRACE"}:
            raise Rejected("Unknown source system.")
        pilot_id(event_id)
        h = digest({"operation": operation, "payload": payload})
        with self.tx():
            existing = self.one("SELECT * FROM events WHERE source_system=? AND event_id=?", (source, event_id))
            if existing:
                if existing["request_hash"] != h:
                    raise Rejected("Conflicting retry: the same event ID has different content.")
                return json.loads(existing["result_json"])
            result = action(f"{source}:{event_id}")
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (source, event_id, h, canonical(result)))
            return result

    def sync_farmer(self, event_id, farmer_id, identity_verified, source_revision=1):
        pilot_id(farmer_id)
        if type(identity_verified) is not bool:
            raise Rejected("Identity verification must be explicit.")
        revision(source_revision)
        def apply(_):
            old = self.one("SELECT source_revision FROM farmers WHERE id=?", (farmer_id,))
            if old and source_revision <= old["source_revision"]:
                raise Rejected("Stale farmer revision.")
            self.db.execute("INSERT INTO farmers VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET identity_verified=excluded.identity_verified,source_revision=excluded.source_revision",
                            (farmer_id, int(identity_verified), source_revision))
            return {"farmer_id": farmer_id, "identity_verified": identity_verified}
        return self.event("CMIS", event_id, "sync_farmer", [farmer_id, identity_verified,source_revision], apply)

    def sync_plot(self, event_id, record):
        required = {"id","farmer_id","farm_id","geoid","commodity","geometry","geometry_version","geometry_valid",
                    "review_state","risk_evidence","legal_evidence","consent","assessed_on","source_revision"}
        if set(record) != required:
            raise Rejected("Plot payload must match the versioned contract exactly.")
        for key in ("id","farmer_id","farm_id","geoid"):
            pilot_id(record[key])
        if record["commodity"] not in {"COCOA","COFFEE","OIL_PALM"}:
            raise Rejected("Unsupported pilot commodity.")
        if not geometry_ok(record["geometry"]):
            raise Rejected("Invalid source geometry structure.")
        for key in ("geometry_valid","consent"):
            if type(record[key]) is not bool:
                raise Rejected("Geometry and consent flags must be explicit.")
        if type(record["geometry_version"]) is not int or record["geometry_version"] < 1:
            raise Rejected("Invalid geometry version.")
        if record["review_state"] not in {"PENDING","NEEDS_REVIEW","HIGH_RISK","ELIGIBLE"}:
            raise Rejected("Unknown review state.")
        assessed = day(record["assessed_on"]) if record["assessed_on"] else None
        for key in ("risk_evidence","legal_evidence"):
            if record[key] is not None:
                pilot_id(record[key])
        if record["review_state"] == "ELIGIBLE" and not (
            assessed and record["risk_evidence"] and record["legal_evidence"] and
            record["geometry_valid"] and record["consent"]
        ):
            raise Rejected("Eligibility needs explicit dated evidence, geometry and consent.")
        revision(record["source_revision"])
        hash_ = digest(record["geometry"])
        def apply(_):
            if not self.one("SELECT id FROM farmers WHERE id=?", (record["farmer_id"],)):
                raise Rejected("Farmer must be synchronized first.")
            old = self.one("SELECT * FROM plots WHERE id=?", (record["id"],))
            if old:
                if record["source_revision"] <= old["source_revision"]:
                    raise Rejected("Stale plot revision.")
                if any(old[k] != record[k] for k in ("farmer_id","farm_id","commodity")):
                    raise Rejected("Source identity or commodity cannot be reassigned.")
                if record["geometry_version"] < old["geometry_version"]:
                    raise Rejected("Stale geometry version.")
                if record["geometry_version"] == old["geometry_version"] and (
                    old["geometry_hash"] != hash_ or old["geoid"] != record["geoid"]
                ):
                    raise Rejected("Changed geometry or GeoID requires a new version.")
                if record["geometry_version"] > old["geometry_version"] and record["review_state"] == "ELIGIBLE":
                    raise Rejected("A remapped plot needs a fresh review before eligibility.")
            self.db.execute("""INSERT INTO plots VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(id) DO UPDATE SET geoid=excluded.geoid,geometry_json=excluded.geometry_json,
              geometry_hash=excluded.geometry_hash,geometry_version=excluded.geometry_version,
              geometry_valid=excluded.geometry_valid,review_state=excluded.review_state,
              risk_evidence=excluded.risk_evidence,legal_evidence=excluded.legal_evidence,
              consent=excluded.consent,assessed_on=excluded.assessed_on,source_revision=excluded.source_revision""",
                (record["id"],record["farmer_id"],record["farm_id"],record["geoid"],record["commodity"],
                 canonical(record["geometry"]),hash_,record["geometry_version"],int(record["geometry_valid"]),
                 record["review_state"],record["risk_evidence"],record["legal_evidence"],int(record["consent"]),assessed,record["source_revision"]))
            return {"plot_id": record["id"], "geometry_hash": hash_, "geometry_version": record["geometry_version"]}
        return self.event("CMIS",event_id,"sync_plot",record,apply)

    def sync_business(self, event_id, record):
        required = {"id","category","credential_id","credential_type","credential_status","valid_from","valid_until","commodities","source_revision"}
        if set(record) != required:
            raise Rejected("Business payload must match the versioned contract exactly.")
        pilot_id(record["id"])
        pilot_id(record["credential_id"])
        category = record["category"]
        if category not in {"LOCAL_BUYER","COOPERATIVE","AGENCY","EXPORTER"}:
            raise Rejected("Invalid business category.")
        expected = "LICENSE" if category == "EXPORTER" else "PERMIT"
        if record["credential_type"] != expected:
            raise Rejected("Credential type does not authorize this business category.")
        if record["credential_status"] not in {"VALID","EXPIRED","SUSPENDED","REVOKED","HELD"}:
            raise Rejected("Unknown credential status.")
        revision(record["source_revision"])
        start, end = day(record["valid_from"]), day(record["valid_until"])
        if start > end or not isinstance(record["commodities"],list) or not record["commodities"] or not all(
            c in {"COCOA","COFFEE","OIL_PALM"} for c in record["commodities"]
        ):
            raise Rejected("Invalid authorized dates or commodities.")
        def apply(_):
            existing = self.one("SELECT id FROM businesses WHERE credential_id=?", (record["credential_id"],))
            if existing and existing["id"] != record["id"]:
                raise Rejected("Credential is already linked to another business.")
            old = self.one("SELECT category,source_revision FROM businesses WHERE id=?", (record["id"],))
            if old and record["source_revision"] <= old["source_revision"]:
                raise Rejected("Stale business revision.")
            if old and old["category"] != category:
                raise Rejected("Business category reassignment requires explicit authorization.")
            self.db.execute("""INSERT INTO businesses VALUES(?,?,?,?,?,?,?,?,?)
              ON CONFLICT(id) DO UPDATE SET credential_id=excluded.credential_id,
                credential_type=excluded.credential_type,credential_status=excluded.credential_status,
                valid_from=excluded.valid_from,valid_until=excluded.valid_until,commodities_json=excluded.commodities_json,source_revision=excluded.source_revision""",
                (record["id"],category,record["credential_id"],expected,record["credential_status"],start,end,canonical(record["commodities"]),record["source_revision"]))
            return {"business_id":record["id"],"credential_id":record["credential_id"],"status":record["credential_status"]}
        return self.event("CMIS",event_id,"sync_business",record,apply)

    def require_business(self, business_id, commodity, when, categories=None):
        b = self.one("SELECT * FROM businesses WHERE id=?", (pilot_id(business_id),))
        if not b or b["credential_status"] != "VALID" or not b["valid_from"] <= when <= b["valid_until"]:
            raise Rejected("Business has no currently valid synchronized credential.")
        if commodity not in json.loads(b["commodities_json"]):
            raise Rejected("Credential does not authorize this commodity.")
        if categories and b["category"] not in categories:
            raise Rejected("Business category does not authorize this operation.")
        return b

    def require_plot(self, plot_id, commodity, when):
        p = self.one("""SELECT p.*,f.identity_verified FROM plots p JOIN farmers f ON f.id=p.farmer_id WHERE p.id=?""", (pilot_id(plot_id),))
        if (not p or p["commodity"] != commodity or p["review_state"] != "ELIGIBLE" or
            not p["identity_verified"] or not p["geometry_valid"] or not p["consent"] or
            not p["risk_evidence"] or not p["legal_evidence"] or not p["assessed_on"] or p["assessed_on"] > when):
            raise Rejected("Plot has not passed the synthetic pilot eligibility gate.")
        return p

    @staticmethod
    def new_id(kind):
        return f"PILOT-{kind}-{uuid.uuid4()}"

    def adjust(self, event, holder, batch, lot, delta, reason, when):
        current = self.one("SELECT grams FROM stock WHERE holder_id=? AND batch_id=? AND lot_id=?", (holder,batch,lot))
        available = current["grams"] if current else 0
        latest = self.one("SELECT MAX(movement_on) AS latest FROM movements WHERE holder_id=? AND batch_id=? AND lot_id=?", (holder,batch,lot))
        if latest["latest"] and when < latest["latest"]:
            raise Rejected("Movement predates the latest custody event.")
        if delta == 0 or available + delta < 0:
            raise Rejected("Insufficient available stock for this source lot.")
        self.db.execute("""INSERT INTO stock VALUES(?,?,?,?) ON CONFLICT(holder_id,batch_id,lot_id)
                        DO UPDATE SET grams=excluded.grams""",
                        (holder,batch,lot,available+delta))
        self.db.execute("INSERT INTO movements(event,holder_id,batch_id,lot_id,delta_g,reason,movement_on) VALUES(?,?,?,?,?,?,?)",
                        (event,holder,batch,lot,delta,reason,when))

    def purchase(self, event_id, buyer, plot_id, commodity, weight_kg, harvest_on, purchased_on):
        amount, harvested, when = grams(weight_kg), day(harvest_on), day(purchased_on)
        if harvested > when:
            raise Rejected("Harvest cannot be after purchase.")
        payload = [buyer,plot_id,commodity,kg(amount),harvested,when]
        def apply(event):
            self.require_business(buyer,commodity,when,{"LOCAL_BUYER","COOPERATIVE","AGENCY"})
            plot = self.require_plot(plot_id,commodity,when)
            batch, lot = self.new_id("BATCH"), self.new_id("LOT")
            self.db.execute("INSERT INTO batches VALUES(?,?,?)",(batch,commodity,when))
            self.db.execute("INSERT INTO lots VALUES(?,?,?,?,?,?,?,?,?,?)",
                (lot,event,plot_id,commodity,amount,harvested,plot["geometry_hash"],plot["geometry_version"],
                 plot["geometry_json"],plot["geoid"]))
            self.db.execute("INSERT INTO batch_sources VALUES(?,?,?)",(batch,lot,amount))
            self.adjust(event,buyer,batch,lot,amount,"PURCHASE",when)
            return {"batch_id":batch,"lot_id":lot,"plot_id":plot_id,"weight_kg":kg(amount)}
        return self.event("TRACE",event_id,"purchase",payload,apply)

    def normalize_lines(self, lines):
        if not isinstance(lines,list) or not lines:
            raise Rejected("At least one explicit source-lot allocation is required.")
        out, seen = [], set()
        for line in lines:
            if set(line) != {"batch_id","lot_id","weight_kg"}:
                raise Rejected("Each allocation must identify a batch, lot and weight.")
            b,l,g = pilot_id(line["batch_id"]),pilot_id(line["lot_id"]),grams(line["weight_kg"])
            if (b,l) in seen:
                raise Rejected("Duplicate source-lot allocation in request.")
            seen.add((b,l))
            out.append((b,l,g))
        return sorted(out)

    def commodity_for(self, lines):
        products = set()
        for b,l,g in lines:
            row = self.one("""SELECT b.commodity,b.created_on FROM batches b JOIN batch_sources s ON s.batch_id=b.id
                             WHERE b.id=? AND s.lot_id=?""",(b,l))
            if row is None:
                raise Rejected("Unknown batch/source lot.")
            products.add(row["commodity"])
        if len(products) != 1:
            raise Rejected("Cannot mix commodities in a pilot batch or shipment.")
        return products.pop()

    def require_movement_date(self, allocations, when):
        for batch, lot, _ in allocations:
            r = self.one("SELECT created_on FROM batches WHERE id=?", (batch,))
            if not r or r["created_on"] > when:
                raise Rejected("Movement predates batch creation.")

    def aggregate(self, event_id, holder, lines, aggregated_on):
        allocation, when = self.normalize_lines(lines), day(aggregated_on)
        def apply(event):
            commodity = self.commodity_for(allocation)
            self.require_movement_date(allocation,when)
            self.require_business(holder,commodity,when)
            child = self.new_id("BATCH")
            self.db.execute("INSERT INTO batches VALUES(?,?,?)",(child,commodity,when))
            by_lot = {}
            for batch,lot,g in allocation:
                self.adjust(event,holder,batch,lot,-g,"AGGREGATION_INPUT",when)
                self.db.execute("INSERT INTO genealogy VALUES(?,?,?,?)",(child,batch,lot,g))
                by_lot[lot] = by_lot.get(lot,0)+g
            for lot,g in by_lot.items():
                self.db.execute("INSERT INTO batch_sources VALUES(?,?,?)",(child,lot,g))
                self.adjust(event,holder,child,lot,g,"AGGREGATION_OUTPUT",when)
            return {"batch_id":child,"commodity":commodity,"weight_kg":kg(sum(by_lot.values())),
                    "sources":[{"lot_id":lot,"weight_kg":kg(g)} for lot,g in sorted(by_lot.items())]}
        return self.event("TRACE",event_id,"aggregate",[holder,allocation,when],apply)

    def dispatch(self,event_id,sender,recipient,lines,sent_on):
        allocation,when = self.normalize_lines(lines),day(sent_on)
        if sender == recipient:
            raise Rejected("Custody transfer must have distinct parties.")
        def apply(event):
            commodity = self.commodity_for(allocation)
            self.require_movement_date(allocation,when)
            self.require_business(sender,commodity,when)
            self.require_business(recipient,commodity,when)
            ident = self.new_id("TRANSFER")
            self.db.execute("INSERT INTO transfers VALUES(?,?,?,?,?,NULL)",(ident,sender,recipient,when,"PENDING"))
            for batch,lot,g in allocation:
                self.adjust(event,sender,batch,lot,-g,"DISPATCH_RESERVED",when)
                self.db.execute("INSERT INTO transfer_lines VALUES(?,?,?,?)",(ident,batch,lot,g))
            return {"transfer_id":ident,"state":"PENDING","weight_kg":kg(sum(g for _,_,g in allocation))}
        return self.event("TRACE",event_id,"dispatch",[sender,recipient,allocation,when],apply)

    def receive(self,event_id,transfer_id,recipient,received_on):
        pilot_id(transfer_id)
        when = day(received_on)
        def apply(event):
            t=self.one("SELECT * FROM transfers WHERE id=?",(transfer_id,))
            if not t or t["recipient"] != recipient:
                raise Rejected("Unknown transfer or wrong recipient.")
            if t["state"] != "PENDING":
                raise Rejected("Transfer already received; cannot credit inventory twice.")
            if when < t["sent_on"]:
                raise Rejected("Receipt predates dispatch.")
            rows=self.db.execute("SELECT batch_id,lot_id,grams FROM transfer_lines WHERE transfer_id=?",(transfer_id,)).fetchall()
            allocations=[tuple(r) for r in rows]
            self.require_business(recipient,self.commodity_for(allocations),when)
            for batch,lot,g in allocations:
                self.adjust(event,recipient,batch,lot,g,"RECEIPT_CONFIRMED",when)
            self.db.execute("UPDATE transfers SET state='RECEIVED',received_on=? WHERE id=?",(when,transfer_id))
            return {"transfer_id":transfer_id,"state":"RECEIVED","weight_kg":kg(sum(g for _,_,g in allocations))}
        return self.event("TRACE",event_id,"receive",[transfer_id,recipient,when],apply)

    def shipment_draft(self,event_id,exporter,destination,lines,created_on):
        allocation,when=self.normalize_lines(lines),day(created_on)
        if not isinstance(destination,str) or not destination.strip():
            raise Rejected("Destination required.")
        def apply(event):
            commodity=self.commodity_for(allocation)
            self.require_movement_date(allocation,when)
            business=self.require_business(exporter,commodity,when,{"EXPORTER"})
            sources=[]
            by_plot={}
            for batch,lot,g in allocation:
                source=self.one("SELECT * FROM lots WHERE id=?",(lot,))
                p=self.require_plot(source["plot_id"],commodity,when)
                if (source["captured_geometry_hash"] != p["geometry_hash"] or
                    source["captured_geometry_version"] != p["geometry_version"] or source["captured_geoid"] != p["geoid"]):
                    raise Rejected("Source geometry changed after purchase; evidence must be reviewed and reconciled.")
                sources.append({"batch_id":batch,"lot_id":lot,"plot_id":p["id"],"farm_id":p["farm_id"],
                    "farmer_id":p["farmer_id"],"geoid":source["captured_geoid"],"weight_kg":kg(g),
                    "harvest_on":source["harvest_on"],"geometry":json.loads(source["captured_geometry_json"]),
                    "geometry_hash":source["captured_geometry_hash"],"geometry_version":source["captured_geometry_version"],
                    "risk_evidence":p["risk_evidence"],"legal_evidence":p["legal_evidence"],"reviewed_on":p["assessed_on"]})
                by_plot[p["id"]]=by_plot.get(p["id"],0)+g
            # This is an internal staging evidence draft, not an official DDS or cleared shipment.
            evidence={"schema_version":1,"synthetic":True,"status":"DRAFT_EVIDENCE_ONLY","commodity":commodity,
                "exporter":exporter,"credential_id":business["credential_id"],"destination":destination.strip(),
                "created_on":when,"total_weight_kg":kg(sum(g for _,_,g in allocation)),
                "plot_totals":[{"plot_id":p,"weight_kg":kg(g)} for p,g in sorted(by_plot.items())],"sources":sources}
            sid=self.new_id("SHIPMENT")
            h=digest(evidence)
            self.db.execute("INSERT INTO shipment_drafts VALUES(?,?,?,?,?,?)",
                            (sid,exporter,destination.strip(),when,canonical(evidence),h))
            for batch,lot,g in allocation:
                self.adjust(event,exporter,batch,lot,-g,"SHIPMENT_RESERVED",when)
                self.db.execute("INSERT INTO shipment_lines VALUES(?,?,?,?)",(sid,batch,lot,g))
            return {"shipment_id":sid,"evidence_hash":h,"evidence":evidence}
        return self.event("CMIS",event_id,"shipment_draft",[exporter,destination,allocation,when],apply)

    def available(self,holder,batch,lot):
        r=self.one("SELECT grams FROM stock WHERE holder_id=? AND batch_id=? AND lot_id=?",(holder,batch,lot))
        return kg(r["grams"] if r else 0)

    def evidence(self,shipment_id):
        row=self.one("SELECT evidence_json,evidence_hash FROM shipment_drafts WHERE id=?",(pilot_id(shipment_id),))
        if not row:
            raise Rejected("Unknown evidence draft.")
        payload=json.loads(row["evidence_json"])
        if digest(payload) != row["evidence_hash"]:
            raise Rejected("Evidence integrity check failed.")
        return {"evidence":payload,"evidence_hash":row["evidence_hash"]}

    def reconcile(self):
        result=[]
        for lot in self.db.execute("SELECT id,quantity_g FROM lots ORDER BY id"):
            ident=lot["id"]
            stock=self.one("SELECT COALESCE(SUM(grams),0) AS g FROM stock WHERE lot_id=?",(ident,))["g"]
            transit=self.one("""SELECT COALESCE(SUM(l.grams),0) AS g FROM transfer_lines l JOIN transfers t ON t.id=l.transfer_id 
                              WHERE l.lot_id=? AND t.state='PENDING'""",(ident,))["g"]
            reserved=self.one("SELECT COALESCE(SUM(grams),0) AS g FROM shipment_lines WHERE lot_id=?",(ident,))["g"]
            result.append({"lot_id":ident,"purchased_kg":kg(lot["quantity_g"]),"on_hand_kg":kg(stock),
                "in_transit_kg":kg(transit),"reserved_for_shipment_kg":kg(reserved),
                "variance_kg":kg(lot["quantity_g"]-stock-transit-reserved)})
        return {"reconciled":all(Decimal(r["variance_kg"])==0 for r in result),"lots":result}
