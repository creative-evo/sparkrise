"""Run one isolated W2 suite, then stop only processes spawned by this run."""
import asyncio, contextlib, hashlib, json, os, secrets, socket, subprocess, sys, tempfile, time
from pathlib import Path
import pymysql
from pymysql.constants import CLIENT
from seed import seed

BASE = Path(__file__).resolve().parents[3]
TOOLS = BASE/'e2e/.w2-tools'
OUT = BASE/'tmp/pw-w2'
HERE = Path(__file__).resolve().parent
MYSQL = TOOLS/'mysql-w2/mysql-8.4.11-winx64/bin/mysqld.exe'
REDIS = TOOLS/'redis-w2/Redis-8.12.2-Windows-x64-cygwin/redis-server.exe'
HOST = '127.0.0.1'
sys.path.insert(0,str(BASE/'backend/src'))
sys.path.insert(1,str(BASE/'backend'))


def unique_port():
    with socket.socket() as sock:
        sock.bind((HOST,0))
        return sock.getsockname()[1]


def require(condition, msg):
    if not condition:
        raise RuntimeError(msg)


def only_local(event,args):
    if event=='socket.connect' and isinstance(args[1], tuple):
        require(args[1][0] in (HOST,'::1'), 'External connection forbidden')


def boot(tmp, stack):
    for path,expected in [(MYSQL,'B83561F885785133B79CFE53F225DFFBDBDEC160EA54B5245CFB30CC7A440FA7'),
                          (REDIS,'CA3FA1E13C666A223654121B842802EB229C666B11B71DA1D4807DE465438EC1')]:
        require(hashlib.sha256(path.read_bytes()).hexdigest().upper()==expected, 'Dependency mismatch')
    def spawn(argv, name):
        log=stack.enter_context(open(tmp/(name+'.log'),'wb'))
        proc=subprocess.Popen(argv,stdout=log,stderr=log,cwd=tmp,creationflags=subprocess.CREATE_NO_WINDOW)
        def stop():
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=15)
        stack.callback(stop)
        return proc
    def wait(proc,port):
        for _ in range(200):
            require(proc.poll() is None,'Service failed to start: '+Path(proc.args[0]).name)
            try:
                with socket.create_connection((HOST,port),.3):
                    return
            except OSError:
                time.sleep(.1)
        raise RuntimeError('Local service timeout')
    root, reader, cache = [secrets.token_hex(24) for _ in range(3)]
    port=unique_port()
    params=[str(MYSQL),'--no-defaults','--basedir='+str(MYSQL.parents[1]),'--datadir='+str(tmp/'mysql'),
            '--tmpdir='+str(tmp),'--skip-log-bin','--mysqlx=OFF','--innodb-buffer-pool-size=64M',
            '--secure-file-priv=NULL','--console']
    require(spawn(params+['--initialize-insecure'],'init').wait(timeout=90)==0,'MySQL init failed')
    init=tmp/'boot.sql'
    init.write_text(f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{root}';\n",encoding='ascii')
    mysql=spawn(params+['--no-monitor','--bind-address='+HOST,'--port='+str(port),'--init-file='+init.as_posix()],'mysql')
    wait(mysql,port)
    init.unlink()
    db=stack.enter_context(pymysql.connect(host=HOST,port=port,user='root',password=root,
        charset='utf8mb4',client_flag=CLIENT.MULTI_STATEMENTS,autocommit=True))
    cur=db.cursor()
    cur.execute('SELECT @@datadir,VERSION()')
    path,version=cur.fetchone()
    require(Path(path).resolve()==(tmp/'mysql').resolve(),'Not the disposable DB')
    def finish():
        with contextlib.suppress(Exception):
            cur.execute('SHUTDOWN')
            mysql.wait(timeout=12)
        time.sleep(.4)
    stack.callback(finish)
    scripts=[BASE/'deploy/init/mysql/01-create-domains.sql']
    scripts += [BASE/'db'/('ddl-DB-0'+str(i)+'.sql') for i in range(1,5)]
    scripts += [BASE/'db/ddl-99-finalize.sql',BASE/'db/migrations/66-expand.sql']
    for script in scripts:
        cur.execute(script.read_text(encoding='utf-8-sig'))
        while cur.nextset(): pass
    cur.execute('SHOW TABLES')
    count=cur.rowcount
    require(count==195,'unexpected schema count '+str(count))
    seed(cur)
    cur.execute("CREATE USER 'w2read'@'localhost' IDENTIFIED BY %s",(reader,))
    cur.execute("GRANT SELECT ON sparkrise.* TO 'w2read'@'localhost'")
    print('MySQL',version,count,'tables, read-only app identity',flush=True)
    ports=[]
    for name in ['cache','work']:
        p=unique_port()
        cfg=tmp/(name+'.conf')
        cfg.write_text(f'bind 127.0.0.1\nport {p}\nrequirepass {cache}\nsave ""\nappendonly no\nmaxmemory-policy noeviction\n',encoding='ascii')
        proc=spawn([str(REDIS),cfg.name],name)
        wait(proc,p)
        cfg.unlink()
        ports.append(p)
    for k in list(os.environ):
        if k.startswith(('SPARKRISE_','SR_W','SR_G1','E2E_')):del os.environ[k]
    settings=dict(ENVIRONMENT='dev',RELEASE_ID='w2-local',WORKLOAD='web',DB_HOST=HOST,
       DB_PORT=port,DB_NAME='sparkrise',DB_USER='w2read',DB_PASSWORD=reader,
       REDIS_CACHE_HOST=HOST,REDIS_WORK_HOST=HOST,REDIS_CACHE_PORT=ports[0],REDIS_WORK_PORT=ports[1],
       REDIS_CACHE_PASSWORD=cache,REDIS_WORK_PASSWORD=cache,HTTP_HOST=HOST,LOG_LEVEL='ERROR')
    os.environ.update({'SPARKRISE_'+k:str(v) for k,v in settings.items()})
    return db


async def run(db,tmp):
    import uvicorn
    from starlette.responses import FileResponse,PlainTextResponse
    from sparkrise.app.main import app
    from sparkrise.modules.account.application.admin_session_service import AdminSessionService
    sockets=[]
    for _ in range(2):
        sock=socket.socket()
        sock.bind((HOST,0))
        sockets.append(sock)
    customer,console=[s.getsockname()[1] for s in sockets]
    counts={}
    unexpected=[]
    async def gateway(scope,receive,send):
        if scope['type']=='lifespan':
            return await app(scope,receive,send)
        admin=scope['server'][1]==console
        path=scope['path']
        quote = not admin and path=='/api/v1/account/points-quotes' and scope.get('method')=='POST'
        if scope['type']!='http' or (scope['method']!='GET' and not quote):
            return await PlainTextResponse('read only',405)(scope,receive,send)
        if path.startswith(('/api/','/admin-api/','/public/')):
            if admin!=path.startswith('/admin-api/'):
                return await PlainTextResponse('realm',403)(scope,receive,send)
            async def observe(msg):
                if msg['type']=='http.response.start':
                    key=str(msg['status'])
                    if int(key)>=400 and not (key=='401' and path.endswith('/sessions/current') or key=='503' and path=='/admin-api/v1/auth/oidc/start'):
                        unexpected.append([key,path])
                        print('Unexpected HTTP',key,path,flush=True)
                    counts[key]=counts.get(key,0)+1
                await send(msg)
            return await app(scope,receive,observe)
        dist=BASE/('admin-frontend' if admin else 'frontend')/'dist'
        file=(dist/path.lstrip('/')).resolve()
        if not file.is_relative_to(dist.resolve()) or not file.is_file():file=dist/'index.html'
        return await FileResponse(file)(scope,receive,send)
    from tls_local import generate
    pin=generate(tmp)
    server=uvicorn.Server(uvicorn.Config(gateway,timeout_graceful_shutdown=4,timeout_keep_alive=2,access_log=False,log_level='error',lifespan='on',ssl_keyfile=str(tmp/'key.pem'),ssl_certfile=str(tmp/'cert.pem')))
    task=asyncio.create_task(server.serve(sockets=sockets))
    try:
        while not server.started:
            require(not task.done(),'ASGI failed')
            await asyncio.sleep(.1)
        sr=app.state.sr
        require(sr.engine and sr.sessions and await sr.cache.ping() and await sr.work_redis.ping(),'dependencies')
        cust=await sr.sessions.issue(account_id='w2editor',credential_version=1,tenant_id='tenantA',
            permission_version=1,workspace_id='ws1',library_id='libA')
        adm=await AdminSessionService(sr.cache,sr.settings).issue(operator_id='w2admin',role_codes=('platform_admin',),
            permission_version=1,oidc_issuer='https://id.invalid',oidc_subject='w2',acr='test',amr=('mfa',))
        print('FastAPI ready, two local Redis PINGs, isolated fixture sessions',flush=True)
        child={k:v for k,v in os.environ.items() if not k.startswith('SPARKRISE_')}
        evidence=tmp/'result'
        evidence.mkdir()
        child.update(W2_PIN=pin,W2_CUSTOMER=str(customer),W2_CONSOLE=str(console),W2_EDITOR=cust.token,
                     W2_ADMIN=adm.token,W2_OUTPUT=str(evidence),PWTEST_CACHE_DIR=str(tmp/'build'),
                     PLAYWRIGHT_NO_COPY_PROMPT='1',DEBUG='',PWDEBUG='')
        result=await asyncio.to_thread(subprocess.run,['node',str(BASE/'e2e/node_modules/playwright/cli.js'),
             'test','--config',str(HERE/'playwright.w2.config.ts')],cwd=HERE,env=child,timeout=540)
        files=list(evidence.glob('*.json'))
        for file in files:
            file.replace(OUT/file.name)
        if not result.returncode:
            require(len(files)==41 and all(json.loads((OUT/f.name).read_text(encoding='utf8'))['verified'] for f in files),'incomplete evidence')
        cur=db.cursor()
        cur.execute('SELECT status,COUNT(*) FROM asset_asset GROUP BY status')
        require(dict(cur.fetchall())=={'ready':2,'failed':1},'fixture mismatch')
        cur.execute("SELECT COUNT(*) FROM account_platform_operator")
        require(cur.fetchone()[0]==1,'operator mismatch')
        print('Real HTTP status counts',counts,flush=True)
        (OUT/'db.json').write_text(json.dumps(dict(http=counts,unexpected=unexpected,tables=195,assets=3,operators=1,redis=2)),encoding='utf8')
        require(counts.get('200',0)>0,'No real API calls')
        require(not unexpected,'Unexpected API status')
        return result.returncode
    finally:
        server.should_exit=True
        await asyncio.wait_for(task,15)
        for sock in sockets:sock.close()


if __name__=='__main__':
    require(BASE.drive.upper()=='D:', 'D drive only')
    OUT.mkdir(exist_ok=True,parents=True)
    sys.addaudithook(only_local)
    with tempfile.TemporaryDirectory(dir=OUT,prefix='private-') as d, contextlib.ExitStack() as stack:
        tmp=Path(d)
        os.environ.update(TEMP=d,TMP=d,TMPDIR=d)
        os.chdir(tmp)
        import logging
        stack.callback(os.chdir,BASE)
        stack.callback(logging.shutdown)
        try:
            db=boot(tmp,stack)
            rc=asyncio.run(run(db,tmp))
        except Exception as exc:
            print('W2 setup:',type(exc).__name__,str(exc)[:180] if not isinstance(exc,pymysql.MySQLError) else exc.args[0])
            import traceback
            for frame in traceback.extract_tb(exc.__traceback__)[-6:]:
                print(Path(frame.filename).name,frame.lineno,frame.name)
            rc=1
    sys.exit(rc)
