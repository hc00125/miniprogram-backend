import base64, io, json, os, subprocess, time
from queue import Queue, Empty
from threading import Thread
from pathlib import Path
from PIL import Image
from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from apps.staff_console.models import StaffAccount, Operation

class RealUIHTTPTests(TestCase):
    def test_real_js_accounts_pagination_upload_password_unknown_and_recovery(self):
        old='Synthetic-Bridge-Old!42';new='Synthetic-Bridge-New!73'
        admin=get_user_model().objects.create_superuser(username='bridge-admin',password=old)
        ids=[]
        for i in range(207):
            user=get_user_model().objects.create_user(username='bridge-%03d'%i)
            StaffAccount.objects.create(user=user,display_name='桥接-%03d'%i,permissions=['staff_console.access_console'])
            ids.append(user.pk)
        c=Client(enforce_csrf_checks=True);c.force_login(admin)
        other=Client();other.force_login(admin)
        html=c.get('/staff/').content.decode()
        image=io.BytesIO();Image.new('RGB',(2,2),(10,20,30)).save(image,format='PNG')
        root=Path(__file__).resolve().parents[1]
        env=dict(os.environ,STAFF_UI_KIT=str(Path(os.environ['STAFF_TEST_KIT']).parents[1]/'ui/evidence/kit'))
        process=subprocess.Popen(['node',str(root/'ui_tests/http-bridge.cjs')],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,env=env)
        def respond(data):process.stdin.write(json.dumps(data)+'\n');process.stdin.flush()
        messages=Queue()
        def read_messages():
            for line in process.stdout:messages.put(line)
            messages.put(None)
        reader=Thread(target=read_messages,daemon=True);reader.start()
        try:
            respond({'html':html,'actor_id':admin.pk,'display_name':admin.username,'last_user_id':ids[-1],'image':base64.b64encode(image.getvalue()).decode(),'old_password':old,'new_password':new})
            deadline=time.monotonic()+30;seen=[];done=None
            while time.monotonic()<deadline:
                try:line=messages.get(timeout=5)
                except Empty:self.fail('UI bridge stalled after '+repr(seen))
                self.assertTrue(line,'UI bridge ended early')
                message=json.loads(line)
                self.assertNotIn('failure',message,'UI integration assertions failed')
                if message.get('done'):done=message;break
                request=message['request'];url=request['url'];method=request['method'];headers=request['headers'];body=request.get('body')
                self.assertTrue(url.startswith('/staff/api/'))
                kwargs={'HTTP_'+key.upper().replace('-','_'):value for key,value in headers.items()}
                if method=='POST':
                    self.assertEqual(headers.get('X-Staff-Actor'),str(admin.pk))
                    self.assertTrue(headers.get('X-CSRFToken'))
                    if isinstance(body,dict) and 'multipart' in body:
                        fields=body['multipart'];file=fields['file'];fields['file']=SimpleUploadedFile(file['name'],base64.b64decode(file['base64']),content_type=file['type'])
                        response=c.post(url,fields,**kwargs)
                    else:response=c.post(url,body,content_type='application/json',**kwargs)
                else:response=c.get(url,**kwargs)
                seen.append((method,url,response.status_code))
                respond({'status':response.status_code,'json':response.json()})
            self.assertIsNotNone(done)
            process.stdin.close();self.assertEqual(process.wait(timeout=10),0)
            self.assertEqual(done['posts'],3)
            self.assertEqual(c.get('/staff/api/me/').status_code,200)
            self.assertEqual(other.get('/staff/api/me/').status_code,401)
            admin.refresh_from_db();self.assertTrue(admin.check_password(new))
            op=Operation.objects.get(pk=done['operation_id'])
            self.assertEqual((op.actor_id,op.status),(admin.pk,'succeeded'))
            self.assertEqual(op.action,'account.change-password')
            self.assertEqual(sum(method=='POST' and url=='/staff/api/password/change/' for method,url,_ in seen),1)
            self.assertEqual(sum(url=='/staff/api/accounts/?page=9' for _,url,_ in seen),2)
            self.assertEqual(StaffAccount.objects.filter(enabled=False).count(),1)
        finally:
            if process.poll() is None:process.kill();process.wait(timeout=10)
            if not process.stdin.closed:process.stdin.close()
            reader.join(timeout=10)
            process.stdout.close()
