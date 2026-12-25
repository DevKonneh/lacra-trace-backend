"""Phase 1C: standalone native Trace PostgreSQL connectivity preflight.
No Django imports, migrations, Redis, storage, notifications, or real data.
"""
import json
import os
import re
from http.server import BaseHTTPRequestHandler, HTTPServer

DB, ROLE = "lacra_trace_stage", "lacra_trace_stage_app"
OTHER, CONTROL = "lacra_cmis_stage", "lacra_stage_control"

def check(ok, code):
    if not ok:
        raise ValueError(code)

def config(env):
    check(env.get("RENDER")=="true" and env.get("RENDER_SERVICE_NAME")=="lacra-trace-stage-preflight","WRONG_RENDER_SERVICE")
    check(env.get("LACRA_STAGE")=="phase1b" and env.get("LACRA_STAGE_PREFLIGHT")=="phase1c","WRONG_STAGE")
    check(env.get("POSTGRES_DB")==DB and env.get("POSTGRES_USER")==ROLE,"WRONG_DATABASE_ROLE")
    check(env.get("POSTGRES_PORT")=="5432" and env.get("TRACE_STAGE_MIGRATIONS")=="off" and env.get("TRACE_STAGE_WORKERS")=="off","WRITES_OR_WORKER_ENABLED")
    instance,host=env.get("LACRA_STAGE_INSTANCE",""),env.get("LACRA_STAGE_DB_HOST","")
    check(bool(re.fullmatch(r"dpg-[a-z0-9]+-a",instance)) and env.get("POSTGRES_HOST")==host,"UNPINNED_HOST")
    check(bool(re.fullmatch(r"[a-zA-Z0-9_-]{24,100}",env.get("POSTGRES_PASSWORD",""))),"MISSING_DEDICATED_PASSWORD")
    marker=env.get("LACRA_STAGE_ID","")
    check(bool(re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",marker)),"MISSING_MARKER")
    for k in ("DATABASE_URL","PGDATABASE","PGUSER","PGHOST","PGPORT","PGSERVICE","PGPASSWORD","PGSSLMODE","SENTRY_DSN","S3_ACCESS_KEY","S3_SECRET_KEY","AWS_ACCESS_KEY_ID","AWS_SECRET_ACCESS_KEY","SMS_TELNYX_API_KEY","OAUTH_GOOGLE_CLIENT_SECRET","OAUTH_APPLE_CLIENT_SECRET","EMAIL_HOST_PASSWORD","EMAIL_HOST_USER","EMAIL_HOST","REDIS_URL","CELERY_BROKER_URL"):
        check(not env.get(k),"UNSAFE_OR_AMBIGUOUS_ENVIRONMENT")
    mode=env.get("LACRA_STAGE_TLS_MODE")
    opts=dict(host=host,port=5432,dbname=DB,user=ROLE,password=env["POSTGRES_PASSWORD"],connect_timeout=10,options="-c default_transaction_read_only=on -c statement_timeout=10000",application_name="lacra-phase1c-trace-preflight")
    if mode=="verified-public":
        check(bool(re.fullmatch(re.escape(instance)+r"\.[a-z0-9-]+-postgres\.render\.com",host)) and env.get("POSTGRES_SSLMODE")=="verify-full","WRONG_VERIFIED_HOST")
        ca=env.get("PGSSLROOTCERT")
        check(bool(ca) and os.path.isfile(ca),"CA_BUNDLE_REQUIRED")
        opts.update(sslmode="verify-full",sslrootcert=ca)
    elif mode=="render-private-encrypted":
        check(host==instance and env.get("LACRA_STAGE_PUBLIC_ACCESS")=="disabled" and env.get("POSTGRES_SSLMODE")=="require" and not env.get("PGSSLROOTCERT"),"PRIVATE_NETWORK_NOT_CONFIRMED")
        opts.update(sslmode="require")
    else:
        raise ValueError("EXPLICIT_TLS_MODE_REQUIRED")
    return instance,marker,mode,opts

def probe(env, connect=None):
    instance,marker,mode,opts=config(env)
    if connect is None:
        import psycopg2
        connect=psycopg2.connect
    conn=connect(**opts)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(),current_user,session_user,current_setting('transaction_read_only')")
            check(cur.fetchall()==[(DB,ROLE,ROLE,"on")],"DATABASE_IDENTITY_MISMATCH")
            cur.execute("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()")
            check(cur.fetchall()==[(True,)],"TLS_NOT_IN_USE")
            cur.execute("SELECT stage_id::text,service,instance FROM lacra_stage_guard.identity")
            check(cur.fetchall()==[(marker,"trace",instance)],"MARKER_MISMATCH")
            cur.execute("SELECT has_database_privilege(current_user,%s,'CONNECT'),has_database_privilege(current_user,%s,'CONNECT'),has_table_privilege(current_user,'lacra_stage_guard.identity','INSERT')",(OTHER,CONTROL))
            check(cur.fetchall()==[(False,False,False)],"DATABASE_PRIVILEGE_ISOLATION_FAILED")
            cur.execute("SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=current_user")
            check(cur.fetchall()==[(False,False,False,False,False)],"ELEVATED_ROLE")
            cur.execute("SELECT name,installed_version IS NOT NULL FROM pg_available_extensions WHERE name IN ('postgis','uuid-ossp','pgcrypto') ORDER BY name")
            extensions=[{"name":name,"installed":installed} for name,installed in cur.fetchall()]
            cur.execute("SELECT count(*)::int FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")
            table_count=cur.fetchall()[0][0]
            return {"connectionVerified":True,"encrypted":True,"certificateVerified":mode=="verified-public","readOnly":True,"roleIsolated":True,"markerVerified":True,"extensions":extensions,"publicTables":table_count}
    finally:
        conn.close()

def main():
    ready=False
    try:
        result=probe(os.environ)
        print("TRACE CONNECTION PREFLIGHT PASS",json.dumps(result),flush=True)
        ready=True
    except Exception as exc:
        # Do not log raw driver messages or configuration/connection strings.
        code=str(exc) if isinstance(exc,ValueError) and re.fullmatch(r"[A-Z_]{3,70}",str(exc)) else "CONNECTION_FAILED"
        print("TRACE CONNECTION PREFLIGHT STOP",code,flush=True)
    class Health(BaseHTTPRequestHandler):
        def do_GET(self):
            status=(200 if ready else 503) if self.path=="/healthz" else 404
            self.send_response(status)
            self.send_header("Content-Type","application/json")
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(json.dumps({"status":"ready" if status==200 else "not-ready" if status==503 else "not-found"}).encode())
        def log_message(self,*args):
            pass
    HTTPServer(("0.0.0.0",int(os.environ.get("PORT","10000"))),Health).serve_forever()

if __name__=="__main__":
    main()
