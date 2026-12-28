import asyncio
import html
import json
import re
import struct
import sys
import time
import zlib
from pathlib import Path
from website_checks import BASE, database, network, request, save, session
EMAIL='owner@mail.test'
MEMBER='member@mail.test'
PASSWORD='Example-website-123!'
CHANGED='Changed-website-456!'
MARKER='wcs-immich-persistent'

def client():
    s=session();s.headers['Accept']='application/json';return s

def login(email=EMAIL,password=CHANGED):
    s=client()
    data=request(s,'POST','/api/auth/login',json={'email':email,'password':password}).json()
    s.headers['Authorization']='Bearer '+data['accessToken']
    return s

def messages():
    r=client().get('http://mail.test/api/hacker/v1/mailboxes/'+MEMBER+'/messages?per_page=1024')
    if r.status_code==404:return []
    r.raise_for_status();return r.json().get('messages',[])

def new_mail(before,fragment):
    for _ in range(180):
        for m in messages():
            if str(m['uid']) in before:continue
            body=html.unescape((m.get('html') or '')+'\n'+(m.get('text') or ''))
            for link in re.findall(r'http://website\.test/[^\s<>"\)]+',body):
                if fragment in link:
                    save('mail-'+fragment.replace('/','-'),{'uid':m['uid'],'subject':m.get('subject'),'link_origin':BASE})
                    return link
        time.sleep(1)
    raise AssertionError('No new business email: '+fragment)

def png():
    def chunk(t,b):return struct.pack('>I',len(b))+t+b+struct.pack('>I',zlib.crc32(t+b)&0xffffffff)
    data=b''.join(b'\0'+bytes(v for x in range(128) for v in (x*2,y*2,128)) for y in range(96))
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',128,96,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(data))+chunk(b'IEND',b'')

def business():
    fresh()
    assert client().post(BASE+'/api/auth/admin-sign-up',json={'email':'third@mail.test','password':PASSWORD,'name':'forbidden'}).status_code in (400,403)
    for _ in range(7):assert client().post(BASE+'/api/auth/login',json={'email':EMAIL,'password':'wrong-password'}).status_code==401
    s=login(password=PASSWORD)
    before={str(m['uid']) for m in messages()}
    member=request(s,'POST','/api/admin/users',json={'email':MEMBER,'password':PASSWORD,'name':'WCS member','notify':True,'shouldChangePassword':False}).json()
    request(client(),'GET',new_mail(before,'auth/login'),headers={'Accept':'text/html'})
    m=login(MEMBER,PASSWORD)
    assert m.get(BASE+'/api/admin/users').status_code==403
    request(s,'PATCH','/api/admin/users/'+member['id'],json={'isAdmin':True})
    request(m,'GET','/api/admin/users')
    request(s,'PATCH','/api/admin/users/'+member['id'],json={'isAdmin':False})
    assert m.get(BASE+'/api/admin/users').status_code==403
    asset=request(s,'POST','/api/assets',data={'fileCreatedAt':'2026-01-01T00:00:00.000Z','fileModifiedAt':'2026-01-01T00:00:00.000Z'},files={'assetData':(MARKER+'.png',png(),'image/png')}).json()
    aid=asset['id']
    album=request(s,'POST','/api/albums',json={'albumName':MARKER,'assetIds':[aid]}).json()
    path='/api/albums/'+album['id']
    before={str(msg['uid']) for msg in messages()}
    request(s,'PUT',path+'/users',json={'albumUsers':[{'userId':member['id'],'role':'viewer'}]})
    request(m,'GET',new_mail(before,album['id']),headers={'Accept':'text/html'})
    request(m,'GET',path)
    assert m.patch(BASE+path,json={'description':'forbidden'}).status_code in (400,403)
    request(s,'PUT',path+'/user/'+member['id'],json={'role':'editor'})
    request(m,'PATCH',path,json={'description':MARKER})
    for _ in range(180):
        if database('select "metadataExtractedAt" is not null from asset_job_status where "assetId"=%s',(aid,))==[(True,)]:break
        time.sleep(1)
    else:raise AssertionError('Metadata extraction did not finish')
    for _ in range(180):
        thumb=s.get(BASE+'/api/assets/'+aid+'/thumbnail')
        if thumb.is_success and thumb.headers.get('content-type','').startswith('image/'):break
        time.sleep(1)
    else:raise AssertionError('Thumbnail generation did not finish')
    request(s,'POST','/api/auth/change-password',json={'password':PASSWORD,'newPassword':CHANGED})
    s=login()
    request(s,'PATCH','/api/users/me',json={'name':MARKER})
    for _ in range(65):request(s,'GET','/api/users/me')
    save('created',{'asset':aid,'album':album['id'],'member':member['id']})
    save('business',{'seeded_admin':True,'native_signup_closed':True,'new_user_welcome_email':True,'admin_role_grant_and_revoke':True,'album_viewer_and_editor':True,'album_invite_mail_link':True,'uploaded_photo':True,'metadata_and_thumbnail_finished':True,'password_and_name_changed':True,'continuous_api_calls':65})
    persistent()

def persistent():
    s=login()
    assert request(s,'GET','/api/users/me').json()['name']==MARKER
    albums=request(s,'GET','/api/albums').json()
    assert any(a['albumName']==MARKER and a['description']==MARKER for a in albums)
    assert database('select count(*) from asset where "originalFileName"=%s',(MARKER+'.png',))==[(1,)]
    assert database('select "isAdmin" from "user" where email=%s',(MEMBER,))==[(False,)]
    assert database("select count(*) from album_user where role='editor'")[0][0]>=1
    if Path('/workspace/results/machine-learning.json').exists():
        machine_learning()
    save('persistent',{'changed_account_album_asset_and_role_preserved':True})

def fresh():
    assert database('select email, "isAdmin" from "user"') == [(EMAIL, True)]
    assert database('select count(*) from asset') == [(0,)]
    assert database('select count(*) from album') == [(0,)]
    s = login(password=PASSWORD)
    config = request(s, 'GET', '/api/system-config').json()
    assert config['map']['enabled'] and config['newVersionCheck']['enabled']
    assert request(s, 'GET', '/api/users/me/preferences').json()['cast']['gCastEnabled'] is False
    assert request(s, 'GET', '/api/system-metadata/admin-onboarding').json()['isOnboarded']
    assert request(s, 'GET', '/api/users/me/onboarding').json()['isOnboarded']
    request(s, 'POST', '/api/auth/logout')
    save('fresh', {
        'seeded_admin': True,
        'onboarding_complete': True,
        'map_enabled': True,
        'version_check_enabled': True,
        'google_cast_enabled': False,
        'empty_media_and_albums': True,
    })

async def websocket():
    import websockets
    s=login()
    aid=json.loads(Path('/workspace/results/created.json').read_text())['asset']
    async with websockets.connect('ws://website.test/api/socket.io/?EIO=4&transport=websocket',additional_headers={'Authorization':s.headers['Authorization']},proxy=None) as ws:
        assert (await ws.recv()).startswith('0')
        await ws.send('40')
        async def event(name):
            async with asyncio.timeout(30):
                while True:
                    value=await ws.recv()
                    if value=='2':await ws.send('3')
                    if value.startswith('42'):
                        payload=json.loads(value[2:])
                        if payload[0]==name:return payload[1]
        version=await event('on_server_version')
        assert version['major']==3
        await asyncio.to_thread(request,s,'PUT','/api/assets/'+aid,json={'isFavorite':True})
        data=await event('on_asset_update')
        assert data['id']==aid and data['isFavorite'] is True
        save('websocket',{'authenticated_socketio':True,'server_version':version,'asset_update_message':True})

def machine_learning():
    s=login()
    aid=json.loads(Path('/workspace/results/created.json').read_text())['asset']
    for _ in range(600):
        if database('select count(*) from smart_search where "assetId"=%s',(aid,))==[(1,)]:break
        time.sleep(1)
    else:raise AssertionError('Smart-search image vector not generated')
    result=request(s,'POST','/api/search/smart',json={'query':'a colorful gradient','size':10},timeout=180).json()
    assert any(x['id']==aid for x in result['assets']['items'])
    save('machine-learning',{'image_vector':True,'text_inference_and_search':True,'one_test_image_not_a_relevance_benchmark':True})

async def serena():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client('http://serena.test:9121/mcp') as (read,write,_):
        async with ClientSession(read,write) as c:
            await c.initialize()
            for path,symbol in [('server/src/services/auth.service.ts','AuthService'),('web/src/lib/utils/auth.ts','authenticate'),('machine-learning/immich_ml/config.py','Settings')]:
                result=await c.call_tool('find_symbol',{'relative_path':path,'name_path_pattern':symbol,'include_body':True})
                assert not result.isError,result
                entries=[x for item in result.content if item.type=='text' for x in json.loads(item.text)]
                assert entries
                for entry in entries:assert entry['body'].strip() in (Path('/source')/entry['relative_path']).read_text()
            save('serena',{'server_typescript_frontend_typescript_and_python':True,'bodies_match_ground':True})

if __name__=='__main__':
    if sys.argv[1] in ('serena','websocket'):asyncio.run(globals()[sys.argv[1]]())
    else:globals()[sys.argv[1]]()
