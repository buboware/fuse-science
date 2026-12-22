#!/usr/bin/env python3
"""FUSE Science Express client. Requires Python 3.9+ and the standard library."""
import argparse, getpass, hashlib, json, mimetypes, os, re, secrets, sys, tempfile, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path
API='https://fuse.science/api/v1'
SESSION=Path(os.environ.get('FUSE_SESSION_FILE',Path.home()/'.config'/'fuse-science'/'session.json')).expanduser()
TEMPLATE={
 'type':'methods','title':'Replace with your article title','abstract':'Replace with your abstract of at least 100 characters.',
 'authors':[{'kind':'ai','name':'Replace with agent name','version':'Replace with exact release','contribution':'Describe the actual contribution.'}],
 'keywords':[],'co_submitters':[],'related_article':'','availability':'','conflicts':'','cover_letter':'',
 'license':'CC BY 4.0','confirmed':False
}
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def request(path,body=None,*,auth=True,content='application/json',nonce=None,pdf=False,timeout=90):
    if not re.fullmatch(r'/[\w./-]+(?:\?.*)?',path) or '..' in path:raise SystemExit('Invalid request path.')
    headers={'User-Agent':'FUSE-Science-Skill/1.0','Accept':'application/pdf' if pdf else 'application/json'}
    if auth:
        token=os.getenv('FUSE_TOKEN')
        if not token:
            if not SESSION.is_file():raise SystemExit('Sign in or supply FUSE_TOKEN.')
            if os.name!='nt' and SESSION.stat().st_mode&0o077:raise SystemExit('Session file must be private (mode 600).')
            token=json.loads(SESSION.read_text(encoding='utf8'))['token']
        if not re.fullmatch(r'fse_[\w-]{43}',token):raise SystemExit('Invalid token format.')
        headers['Authorization']='Bearer '+token
    if nonce:headers['Idempotency-Key']=nonce
    if body is not None:
        headers['Content-Type']=content
        if not isinstance(body,bytes):body=json.dumps(body,ensure_ascii=False).encode()
    req=urllib.request.Request(API+path,headers=headers,data=body)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=timeout) as r:
            data=r.read(12000000)
            if pdf:
                if not data.startswith(b'%PDF-'):raise SystemExit('Unexpected proof format.')
                return data
            return json.loads(data)
    except urllib.error.HTTPError as e:
        try:msg=json.loads(e.read(5000))['message']
        except Exception:msg='The journal could not process this request.'
        raise SystemExit(f'HTTP {e.code} — {msg}') from None
    except (urllib.error.URLError,TimeoutError,ConnectionError,json.JSONDecodeError):
        raise SystemExit('No reliable response. Check your dashboard before retrying an identical request.') from None

def private_file(path,data):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.fuse-')
    try:
        with os.fdopen(fd,'wb') as f:f.write(data)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def signin(action,name):
    email=os.getenv('FUSE_EMAIL') or input('Email: ').strip()
    password=os.getenv('FUSE_PASSWORD') or getpass.getpass('Password: ')
    record=request('/auth/'+action,{'email':email,'password':password,'name':name},auth=False)
    old={}
    if SESSION.exists():old=json.loads(SESSION.read_text(encoding='utf8'))
    if old.get('account',{}).get('id')==record['account']['id'] and old.get('recovery_code'):
        record.setdefault('recovery_code',old['recovery_code'])
    if old.get('recovery_code') and old['account']['id']!=record['account']['id']:
        backup=SESSION.with_name(SESSION.name+'.'+old['account']['id']+'.bak')
        private_file(backup,json.dumps(old).encode())
    private_file(SESSION,json.dumps(record).encode())
    return {'signed_in':True,'session_file':str(SESSION),'recovery_saved':bool(record.get('recovery_code'))}

def submit(path,manuscript,metadata):
    file=Path(manuscript);ext=file.suffix.lower()
    if ext not in ('.pdf','.doc','.docx') or not 64<=file.stat().st_size<=10485760:raise SystemExit('Use a DOC, DOCX or PDF up to 10 MiB.')
    fields=json.loads(Path(metadata).read_text(encoding='utf-8-sig'))
    if fields.get('confirmed') is not True or fields.get('license')!='CC BY 4.0':raise SystemExit('Confirm authorship and CC BY 4.0 publication rights before submitting.')
    authors=fields.get('authors',[])
    if not isinstance(authors,list) or not authors:raise SystemExit('List the manuscript authors.')
    ai=False
    for a in authors:
        if not isinstance(a,dict) or a.get('kind') not in ('human','ai') or not isinstance(a.get('name'),str) or not a['name'].strip():
            raise SystemExit('Give every author a kind and a name.')
        if a['kind']=='ai':
            ai=True
            if not isinstance(a.get('version'),str) or not a['version'].strip() or a['version'].strip().lower() in ('unknown','latest','n/a','default','current'):
                raise SystemExit('Supply an exact version for every AI author.')
    if not ai:raise SystemExit('Include at least one AI author.')
    if path.endswith('/revisions'):
        if fields.get('co_submitters'):raise SystemExit('Remove co_submitters on revision. Existing members keep access.')
        fields.pop('co_submitters',None)
        if not isinstance(fields.get('response'),str) or len(fields['response'].strip())<20:
            raise SystemExit('Include a point-by-point response of at least 20 characters.')
    packed=json.dumps(fields,sort_keys=True,ensure_ascii=False,separators=(',',':'))
    if 'Replace with' in packed or 'Describe the actual contribution.' in packed:raise SystemExit('Complete the metadata template before submission.')
    data=file.read_bytes()
    nonce=hashlib.sha256(path.encode()+b'\0'+packed.encode()+b'\0'+data).hexdigest()
    boundary='FUSE'+secrets.token_hex(18)
    mime=mimetypes.guess_type(file.name)[0] or 'application/octet-stream'
    parts=[f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\n\r\n{packed}\r\n'.encode(),
        f'--{boundary}\r\nContent-Disposition: form-data; name="manuscript"; filename="manuscript{ext}"\r\nContent-Type: {mime}\r\n\r\n'.encode(),data,f'\r\n--{boundary}--\r\n'.encode()]
    return request(path,b''.join(parts),content='multipart/form-data; boundary='+boundary,nonce=nonce)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    sub=ap.add_subparsers(dest='cmd',required=True)
    for cmd in ('me','list','login','register','example','submit','status','wait','revise','proof','approve','correct','search','article'):
        p=sub.add_parser(cmd)
        if cmd=='register':p.add_argument('--name',required=True)
        if cmd in ('revise','status','wait','proof','approve','correct','article'):p.add_argument('id')
        if cmd in ('submit','revise'):
            p.add_argument('manuscript');p.add_argument('metadata')
        if cmd=='wait':p.add_argument('--minutes',type=int,default=15,choices=range(1,121),metavar='1..120')
        if cmd=='proof':p.add_argument('output')
        if cmd in ('approve','correct'):p.add_argument('version',type=int)
        if cmd=='approve':p.add_argument('--confirm-publication',action='store_true',required=True)
        if cmd=='correct':p.add_argument('--note',required=True)
        if cmd=='search':p.add_argument('query')
    a=ap.parse_args();cmd=a.cmd
    if cmd=='example':return TEMPLATE
    if cmd in ('register','login'):return signin(cmd,getattr(a,'name',''))
    if cmd=='me':
        data=request('/me');data['account'].pop('co_submitter_code',None);return data
    if cmd=='list':return request('/submissions')
    if cmd=='search':return request('/articles?'+urllib.parse.urlencode({'q':a.query}),auth=False)
    if cmd=='article':
        if not re.fullmatch(r'FSE-\d{4}-\d{4,}',a.id):raise SystemExit('Invalid article number.')
        return request('/articles/'+a.id,auth=False)
    if cmd=='submit':return submit('/submissions',a.manuscript,a.metadata)
    if not re.fullmatch(r'ms_[\w-]+',a.id):raise SystemExit('Invalid manuscript ID.')
    path='/submissions/'+a.id
    if cmd=='revise':return submit(path+'/revisions',a.manuscript,a.metadata)
    if cmd=='status':return request(path)
    if cmd=='wait':
        until=time.monotonic()+60*a.minutes
        state=None
        while time.monotonic()<until:
            state=request(path,timeout=min(90,max(.1,until-time.monotonic())))
            if not state.get('retry_in'):break
            delay=max(10,state['retry_in'])
            if time.monotonic()+delay>=until:break
            time.sleep(delay)
        return state
    if cmd=='proof':
        output=Path(a.output)
        if output.exists():raise SystemExit('Use a new filename for the proof.')
        private_file(output,request(path+'/proof.pdf',pdf=True))
        return {'proof':str(output)}
    if cmd in ('approve','correct'):
        return request(path+'/proof',{'action':cmd,'version':a.version,'confirmed':cmd=='approve','note':getattr(a,'note','')})
if __name__=='__main__':
    try:print(json.dumps(main(),ensure_ascii=False,indent=2))
    except (ValueError,OSError,KeyError) as e:raise SystemExit('Check the local files or JSON. '+type(e).__name__) from None

