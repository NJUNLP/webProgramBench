import asyncio
import html
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import unquote,urlparse
from website_checks import BASE,database,network,request,save,session
EMAIL='owner@mail.test'
MEMBER='member@mail.test'
PASSWORD='Example-website-123!'
CHANGED='Changed-website-456!'
MARKER='wcs-baserow-persistent'
WORKSPACE='WCS Workspace'

def client():
    s=session();s.headers['Accept']='application/json';return s

def login(email=EMAIL,password=CHANGED):
    s=client()
    data=request(s,'POST','/api/user/token-auth/',json={'email':email,'password':password}).json()
    token=data.get('access_token') or data.get('token');assert token,data.keys()
    s.headers['Authorization']='JWT '+token
    return s

def register(email,invite=None):
    data={'name':'WCS owner' if email==EMAIL else 'WCS member','email':email,'password':PASSWORD,'authenticate':True,'language':'en'}
    if invite:data['workspace_invitation_token']=invite
    return request(client(),'POST','/api/user/',json=data).json()

def messages(email):
    r=client().get('http://mail.test/api/hacker/v1/mailboxes/'+email+'/messages?per_page=1024')
    if r.status_code==404:return []
    r.raise_for_status();return r.json().get('messages',[])

def new_mail(email,before,fragment):
    # First-start native template sync can occupy the combined Celery worker.
    for _ in range(1200):
        for m in messages(email):
            if str(m['uid']) in before:continue
            body=html.unescape((m.get('html') or '')+'\n'+(m.get('text') or ''))
            for link in re.findall(r'http://website\.test/[^\s<>"\)]+',body):
                if fragment in link:
                    save('mail-'+fragment.replace('/','-'),{'uid':m['uid'],'subject':m.get('subject'),'recipient':email,'link_origin':BASE})
                    return link
        time.sleep(1)
    raise AssertionError('No new business email: '+fragment)

def token(link):return unquote(urlparse(link).path.rstrip('/').split('/')[-1])

def business():
    fresh()
    for _ in range(7):assert client().post(BASE+'/api/user/token-auth/',json={'email':EMAIL,'password':'wrong-password'}).status_code in (400,401)
    s=login(password=PASSWORD)
    before={str(m['uid']) for m in messages(EMAIL)}
    request(s,'POST','/api/user/send-verify-email/',json={'email':EMAIL})
    verify=new_mail(EMAIL,before,'verify-email-address')
    request(client(),'GET',verify,headers={'Accept':'text/html'})
    # Nuxt's native verification page consumes the token during SSR.
    repeated=s.post(BASE+'/api/user/verify-email/',json={'token':token(verify)})
    assert repeated.status_code==400 and repeated.json()['error']=='ERROR_EMAIL_ALREADY_VERIFIED'
    assert database('select p.email_verified from core_userprofile p join auth_user u on u.id=p.user_id where u.email=%s',(EMAIL,))==[(True,)]
    workspaces=request(s,'GET','/api/workspaces/').json()
    wid=next(w['id'] for w in workspaces if w['name']==WORKSPACE);path=f'/api/workspaces/{wid}/'
    request(s,'PATCH',path,json={'name':MARKER})
    before={str(m['uid']) for m in messages(MEMBER)}
    request(s,'POST',f'/api/workspaces/invitations/workspace/{wid}/',json={'email':MEMBER,'permissions':'MEMBER','base_url':BASE+'/workspace-invitation'})
    invite=new_mail(MEMBER,before,'invitation')
    request(client(),'GET',invite,headers={'Accept':'text/html'})
    register(MEMBER,token(invite));m=login(MEMBER,PASSWORD)
    assert database('select p.email_verified from core_userprofile p join auth_user u on u.id=p.user_id where u.email=%s',(MEMBER,))==[(True,)]
    members=request(s,'GET',f'/api/workspaces/users/workspace/{wid}/').json()
    if isinstance(members,dict):members=members['results']
    mid=next(x['id'] for x in members if x['email']==MEMBER)
    assert m.patch(BASE+path,json={'name':'forbidden'}).status_code in (400,403)
    request(s,'PATCH',f'/api/workspaces/users/{mid}/',json={'permissions':'ADMIN'})
    request(m,'PATCH',path,json={'name':MARKER})
    request(s,'PATCH',f'/api/workspaces/users/{mid}/',json={'permissions':'MEMBER'})
    assert m.patch(BASE+f'/api/workspaces/users/{mid}/',json={'permissions':'ADMIN'}).status_code in (400,403)
    app=request(s,'POST',f'/api/applications/workspace/{wid}/',json={'type':'database','name':MARKER}).json()
    table=request(s,'POST',f"/api/database/tables/database/{app['id']}/",json={'name':MARKER,'data':[['Name','Value'],[MARKER,'7']],'first_row_header':True}).json()
    tid=table['id'];rows=f'/api/database/rows/table/{tid}/'
    data=request(s,'GET',rows+'?user_field_names=true').json()['results'];rid=data[0]['id']
    row=request(s,'POST',rows+'?user_field_names=true',json={'Name':MARKER+'-temporary'}).json()
    request(s,'PATCH',rows+str(row['id'])+'/?user_field_names=true',json={'Name':MARKER+'-updated'})
    request(s,'DELETE',rows+str(row['id'])+'/')
    uploaded=request(s,'POST','/api/user-files/upload-file/',files={'file':('wcs-proof.txt',MARKER.encode(),'text/plain')}).json()
    assert request(s,'GET',uploaded['url']).content==MARKER.encode()
    field=request(s,'POST',f'/api/database/fields/table/{tid}/',json={'name':'Attachment','type':'file'}).json()
    request(s,'PATCH',rows+str(rid)+'/?user_field_names=true',json={'Attachment':[{'name':uploaded['name']}]})
    job=request(s,'POST',f'/api/database/export/table/{tid}/',json={'exporter_type':'csv','export_charset':'utf-8','csv_column_separator':',','csv_include_header':True}).json()
    # Native first-start template synchronization shares the export queue.
    for _ in range(1200):
        status=request(s,'GET',f"/api/database/export/{job['id']}/").json()
        if status.get('url'):break
        assert status.get('state') not in ('failed','cancelled'),status
        time.sleep(1)
    else:raise AssertionError('CSV export did not finish')
    assert MARKER in request(s,'GET',status['url']).text
    before={str(msg['uid']) for msg in messages(EMAIL)}
    request(client(),'POST','/api/user/send-reset-password-email/',json={'email':EMAIL,'base_url':BASE+'/reset-password'})
    reset=new_mail(EMAIL,before,'reset-password')
    request(client(),'GET',reset,headers={'Accept':'text/html'})
    request(client(),'POST','/api/user/reset-password/',json={'token':token(reset),'password':CHANGED})
    s=login();request(s,'PATCH','/api/user/account/',json={'first_name':MARKER})
    for _ in range(65):request(s,'GET','/api/workspaces/')
    endpoint=request(s,'POST','/api/mcp/endpoints/',json={'name':'WCS acceptance','workspace_id':wid}).json()
    save('created',{'workspace':wid,'application':app['id'],'table':tid,'row':rid,'member':mid,'upload_url':uploaded['url'],'mcp_key':endpoint['key']})
    save('business',{'seeded_staff_user':True,'verification_mail_token':True,'invitation_token_and_verified_member':True,'admin_and_member_permissions':True,'table_row_crud':True,'file_upload_and_download':True,'async_csv_export_finished':True,'password_reset_token':True,'changed_profile':True,'continuous_api_calls':65})
    persistent()

def persistent():
    s=login()
    assert database('select first_name from auth_user where email=%s',(EMAIL,))==[(MARKER,)]
    saved=json.loads(Path('/workspace/results/created.json').read_text())
    rows=request(s,'GET',f"/api/database/rows/table/{saved['table']}/?user_field_names=true").json()['results']
    assert any(r['Name']==MARKER and r['Attachment'] for r in rows)
    assert request(s,'GET',saved['upload_url']).content==MARKER.encode()
    assert database('select permissions from core_workspaceuser where id=%s',(saved['member'],))==[('MEMBER',)]
    save('persistent',{'password_profile_role_dynamic_table_rows_and_file_preserved':True})

def fresh():
    assert database(
        'select u.email, u.is_staff, p.completed_onboarding from auth_user u '
        'join core_userprofile p on p.user_id=u.id'
    ) == [(EMAIL, True, True)]
    s = login(password=PASSWORD)
    workspaces = request(s,'GET','/api/workspaces/').json()
    assert [w['name'] for w in workspaces] == [WORKSPACE]
    wid = workspaces[0]['id']
    assert database('select permissions from core_workspaceuser where workspace_id=%s',(wid,)) == [('ADMIN',)]
    assert request(s,'GET',f'/api/applications/workspace/{wid}/').json() == []
    save('fresh',{'seeded_staff_user':True,'onboarding_completed':True,'empty_admin_workspace':True})

async def serena():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client('http://serena.test:9121/mcp') as (read,write,_):
        async with ClientSession(read,write) as c:
            await c.initialize()
            for path,symbol in [('backend/src/baserow/core/user/handler.py','UserHandler'),('web-frontend/modules/core/utils/string.js','slugify')]:
                result=await c.call_tool('find_symbol',{'relative_path':path,'name_path_pattern':symbol,'include_body':True})
                assert not result.isError,result
                entries=[x for item in result.content if item.type=='text' for x in json.loads(item.text)];assert entries
                for entry in entries:assert entry['body'].strip() in (Path('/source')/entry['relative_path']).read_text()
            save('serena',{'python_and_javascript':True,'bodies_match_ground':True})

async def application_mcp():
    from mcp import ClientSession
    from mcp.client.sse import sse_client
    saved=json.loads(Path('/workspace/results/created.json').read_text());tid=saved['table']
    async with sse_client(BASE+'/mcp/'+saved['mcp_key']+'/sse') as (read,write):
        async with ClientSession(read,write) as c:
            await c.initialize();tools=await c.list_tools()
            assert {'list_table_rows','create_rows','update_rows','delete_rows'} <= {t.name for t in tools.tools}
            async def call(name,args):
                r=await c.call_tool(name,args);assert not r.isError,r
                text=next(x.text for x in r.content if x.type=='text')
                if name=='delete_rows':
                    assert text=='Rows successfully deleted.',text
                    return text
                return json.loads(text)
            found=await call('list_table_rows',{'table_id':tid});assert MARKER in json.dumps(found)
            created=await call('create_rows',{'table_id':tid,'rows':[{'Name':MARKER+'-mcp'}]})
            rid=created[0]['id']
            await call('update_rows',{'table_id':tid,'rows':[{'id':rid,'Name':MARKER+'-mcp-updated'}]})
            updated=await call('list_table_rows',{'table_id':tid});assert MARKER+'-mcp-updated' in json.dumps(updated)
            await call('delete_rows',{'table_id':tid,'row_ids':[rid]})
            final=await call('list_table_rows',{'table_id':tid});assert MARKER+'-mcp-updated' not in json.dumps(final)
            save('application-mcp',{'sse_initialize_tools_list_and_row_crud':True,'tool_count':len(tools.tools)})

async def websocket():
    import websockets
    s=login();saved=json.loads(Path('/workspace/results/created.json').read_text());tid=saved['table']
    async with websockets.connect('ws://website.test/ws/core/?jwt_token='+s.headers['Authorization'].split(' ',1)[1],proxy=None) as ws:
        initial=json.loads(await ws.recv());assert initial['type']=='authentication' and initial['success']
        await ws.send(json.dumps({'page':'table','table_id':tid}))
        async def event(kind):
            async with asyncio.timeout(30):
                while True:
                    m=json.loads(await ws.recv())
                    if m.get('type')==kind:return m
        await event('page_add')
        row=await asyncio.to_thread(request,s,'POST',f'/api/database/rows/table/{tid}/?user_field_names=true',json={'Name':MARKER+'-socket'})
        created=await event('rows_created');assert str(row.json()['id']) in json.dumps(created)
        await asyncio.to_thread(request,s,'DELETE',f"/api/database/rows/table/{tid}/{row.json()['id']}/")
        save('websocket',{'jwt_authenticated':True,'table_subscription':True,'rows_created_message':True})

if __name__=='__main__':
    if sys.argv[1] in ('serena','websocket','application_mcp'):asyncio.run(globals()[sys.argv[1]]())
    else:globals()[sys.argv[1]]()
