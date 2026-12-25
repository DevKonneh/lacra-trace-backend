"""Synthetic-only adapter to public lacra Django Transaction's field shape.
No Django queries, external data, HTTP, credentials or production mutations.
"""
import re
from decimal import Decimal, InvalidOperation
from phase1 import PilotLedger, Rejected, pilot_id, digest, day

def require(condition, message):
    if not condition:
        raise Rejected(message)

def import_snapshot(snapshot):
    """Initial full snapshot only; returns a new isolated database or nothing."""
    require(isinstance(snapshot, dict) and set(snapshot)=={
        'schema_version','synthetic','source_system','farmers','plots','businesses'
    } and type(snapshot['schema_version']) is int and snapshot['schema_version']==1
        and snapshot['synthetic'] is True and snapshot['source_system']=='CMIS',
        'Unsupported or non-synthetic CMIS snapshot')
    require(all(isinstance(snapshot[k],list) for k in ('farmers','plots','businesses')), 'Malformed collection')
    db=PilotLedger()
    provenance={}
    try:
        for f in snapshot['farmers']:
            require(set(f)=={'id','identity_verified','source_revision'}, 'Malformed farmer')
            db.sync_farmer('PILOT-SYNC-'+pilot_id(f['id']),f['id'],f['identity_verified'],f['source_revision'])
        for p in snapshot['plots']:
            require(set(p)=={'record','cmis_geometry_hash','review_id','legal_document_ids'},'Malformed plot envelope')
            record=p['record']; key=pilot_id(record['id'])
            require(key not in provenance, 'Duplicate plot')
            require(isinstance(p['cmis_geometry_hash'],str) and re.fullmatch(r'[0-9a-f]{64}',p['cmis_geometry_hash']), 'Missing CMIS geometry fingerprint')
            require(isinstance(p['legal_document_ids'],list),'Invalid document IDs')
            for d in p['legal_document_ids']: pilot_id(d)
            require(len(set(p['legal_document_ids']))==len(p['legal_document_ids']),'Duplicate evidence references')
            if p['review_id'] is not None: pilot_id(p['review_id'])
            if record['review_state']=='ELIGIBLE':
                require(p['review_id']==record['legal_evidence'] and bool(p['legal_document_ids']), 'Missing final review or legal evidence')
            db.sync_plot('PILOT-SYNC-'+key, record)
            provenance[key]={'cmis_geometry_hash':p['cmis_geometry_hash'],
                'review_id':p['review_id'],'legal_document_ids':tuple(p['legal_document_ids']),
                'source_revision':record['source_revision']}
        for b in snapshot['businesses']:
            db.sync_business('PILOT-SYNC-'+pilot_id(b['id']),b)
        # Duplicate exact records must not be hidden by idempotent sync.
        for name, table in [('farmers','farmers'),('plots','plots'),('businesses','businesses')]:
            require(db.one('SELECT COUNT(*) AS n FROM '+table)['n']==len(snapshot[name]), 'Duplicate source identity')
        return db,provenance
    except BaseException:
        db.close()
        raise

def staged_producer_purchase(db, transaction, mapping, source_plot, harvest_on, purchase_on):
    """Map a confirmed producer transaction to one explicit source-lot purchase.
    mapping is an explicit synthetic crosswalk, not inferred from names/phone/GPS.
    Never book a pending transaction or reinterpret downstream transfers as purchases.
    """
    required={'id','type','status','commodity_id','volume','seller_id','buyer_id','is_buying_from_farmer'}
    require(set(transaction)==required,'Unexpected Trace transaction shape')
    require(transaction['type']=='producer' and transaction['status']=='accepted'
        and transaction['is_buying_from_farmer'] is True, 'Only accepted direct producer purchases supported')
    for key in ('id','commodity_id','seller_id','buyer_id'): pilot_id(transaction[key])
    require(transaction['seller_id']!=transaction['buyer_id'],'Buyer and seller cannot match')
    require(set(mapping)=={'farmer_by_trace_user','business_by_trace_user','commodity_by_trace_id','volume_unit'}
        and mapping['volume_unit']=='kg','Explicit kg unit and approved crosswalk required')
    farmer=mapping['farmer_by_trace_user'].get(transaction['seller_id'])
    buyer=mapping['business_by_trace_user'].get(transaction['buyer_id'])
    commodity=mapping['commodity_by_trace_id'].get(transaction['commodity_id'])
    pilot_id(farmer);pilot_id(buyer);pilot_id(source_plot)
    p=db.one('SELECT farmer_id,commodity FROM plots WHERE id=?',(source_plot,))
    require(p and p['farmer_id']==farmer and p['commodity']==commodity,'Plot owner or commodity mismatch')
    # Django DecimalField(max_digits=10, decimal_places=2): never turn a float into a quantity.
    v=transaction['volume']
    require(isinstance(v,str) and re.fullmatch(r'(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,2})?',v),'Trace volume must be a decimal kg string of at most 8+2 digits')
    try:
        require(Decimal(v)>0,'Nonpositive volume')
    except InvalidOperation as exc:
        raise Rejected('Invalid volume') from exc
    return db.purchase(transaction['id'],buyer,source_plot,commodity,v,day(harvest_on),day(purchase_on))

def attach_provenance(draft, provenance):
    """A supplemental pilot report, not an official DDS or regulatory clearance."""
    require(draft['evidence']['status']=='DRAFT_EVIDENCE_ONLY','Expected pilot draft')
    records=[]
    for source in draft['evidence']['sources']:
        p=provenance[source['plot_id']]
        records.append({'plot_id':source['plot_id'],'geometry_version':source['geometry_version'],
                        'cmis_geometry_hash':p['cmis_geometry_hash'],'review_id':p['review_id'],
                        'legal_document_ids':list(p['legal_document_ids']),'source_revision':p['source_revision']})
    result={'synthetic':True,'status':'DRAFT_EVIDENCE_ONLY','ledger_evidence_hash':draft['evidence_hash'],
            'cmis_provenance':records}
    return {'draft':result,'draft_hash':digest(result)}
