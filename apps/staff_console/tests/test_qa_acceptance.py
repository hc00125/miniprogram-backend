"""Independent QA: frozen production business code, real PG/session/CSRF/UI."""
import base64
import io
import json
import os
import re
import subprocess
import time
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from queue import Queue, Empty
from threading import Thread
from unittest.mock import patch

from PIL import Image
from django.contrib.auth import get_user_model
from django.db import connection, transaction, IntegrityError
from django.db.models import Count, Exists, OuterRef, Q, Prefetch
from django.test import TestCase, Client, override_settings
from django.utils import timezone
from apps.accounts.models import ClientProfile
from apps.catalog.models import Package, PlayerType
from apps.dispatch.models import Customer, DispatchReceipt
from apps.players.models import Player, PlayerApplication, PlayerProfileUpdateRequest
from apps.orders.models import Order, OrderPlayer, OrderItem
from apps.orders.staff_roster import replace_order_member
from apps.orders.staff_roster_models import StaffRosterChange, StaffServiceSegment
from apps.orders.services import start_timer, complete_order
from apps.staff_console.models import StaffAccount, Operation
from apps.staff_console.permissions import PERMISSIONS
from apps.wallet.models import ClientWallet, ClientWalletLedger
from apps.earnings.models import PlayerWallet, PlayerEarning, WalletLedger


@override_settings(ROOT_URLCONF='config.urls', KOOK_ENABLED=False)
class QAIndependentAcceptance(TestCase):
    def setUp(self):
        self.actor = get_user_model().objects.create_user(username='qa-worker', password='QA-Synthetic-Only!862')
        StaffAccount.objects.create(user=self.actor, display_name='QA-worker', permissions=list(PERMISSIONS))
        self.boss = get_user_model().objects.create_user(username='qa-boss')
        self.profile = ClientProfile.objects.create(user=self.boss, nickname='QA-boss', openid='qa-synthetic-boss')
        self.wallet, _ = ClientWallet.objects.get_or_create(profile=self.profile)
        self.wallet.balance = Decimal('10.00'); self.wallet.save(update_fields=['balance'])
        self.kind, _ = PlayerType.objects.get_or_create(pk=2, defaults={'name':'QA-mini', 'priority':1})
        self.other_kind = PlayerType.objects.create(pk=42001, name='QA-normal', priority=100)
        self.original = self.player('QA-original', self.kind)
        self.incoming = self.player('QA-incoming', self.other_kind)
        self.package = Package.objects.create(name='QA-ordinary-package', base_price=100, player_count=1)
        self.order = Order.objects.create(order_no='QAORD000001', package=self.package, boss_user=self.boss,
            boss_wechat='qa-only', required_players=1, total_amount=100, total_price_per_hour=100,
            paid=True, status=Order.STATUS_READY_TO_START)
        OrderItem.objects.create(order=self.order, package=self.package, package_name=self.package.name, unit_price=100, amount=100)
        self.member = OrderPlayer.objects.create(order=self.order, player=self.original)
        self.fish_wallet, _ = PlayerWallet.objects.get_or_create(player=self.original)
        self.fish_wallet.available_balance=Decimal('2.00');self.fish_wallet.pending_balance=Decimal('9.00')
        self.fish_wallet.save(update_fields=['available_balance','pending_balance'])
        applicant=get_user_model().objects.create_user(username='qa-applicant')
        ClientProfile.objects.create(user=applicant, nickname='QA-applicant', openid='qa-synthetic-applicant')
        self.application=PlayerApplication.objects.create(user=applicant,name='QA-applicant',real_name='QA-private-real-name',contact_wechat='qa-private-wechat',player_type=self.other_kind,bio='QA application')
        self.update=PlayerProfileUpdateRequest.objects.create(player=self.original,bio='QA-approved-new-bio',audio_intro_url='',audio_intro_title='QA title')
        self.customer=Customer.objects.create(nickname='QA-offline-customer',created_by=self.actor)
        self.c=Client(enforce_csrf_checks=True)
        self.assertEqual(self.c.get('/staff/login/').status_code,200)
        response=self.c.post('/staff/login/',{'username':self.actor.username,'password':'QA-Synthetic-Only!862','csrfmiddlewaretoken':self.c.cookies['csrftoken'].value})
        self.assertEqual(response.status_code,302,response.content)
        self.assertEqual(self.c.session['_auth_user_id'],str(self.actor.pk))

    def player(self,name,kind):
        user=get_user_model().objects.create_user(username=name)
        return Player.objects.create(user=user,name=name,player_type=kind,status=Player.STATUS_APPROVED,is_online=True,can_accept_orders=True)

    def bridge(self,mode):
        html=self.c.get('/staff/').content.decode()
        img=io.BytesIO();Image.new('RGB',(3,3),(11,22,33)).save(img,format='PNG')
        f={'mode':mode,'html':html,'display_name':'QA-worker','image':base64.b64encode(img.getvalue()).decode(),
           'boss_name':self.profile.nickname,'boss_profile_id':self.profile.pk,'order_no':self.order.order_no,
           'player_name':self.original.name,'player_id':self.original.pk,'package_id':self.package.pk,
           'member_id':self.member.pk,'incoming_name':self.incoming.name,'incoming_id':self.incoming.pk}
        app=Path(__file__).resolve().parents[1]
        kit=Path(os.environ['STAFF_TEST_KIT'])
        env=dict(os.environ,STAFF_UI_KIT=str(kit.parents[1]/'ui/evidence/kit'))
        proc=subprocess.Popen(['node',str(app/'ui_tests/qa-business-bridge.cjs')],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,env=env)
        queue=Queue()
        def read():
            for line in proc.stdout:queue.put(line)
            queue.put(None)
        reader=Thread(target=read,daemon=True);reader.start()
        seen=[]
        def respond(x):proc.stdin.write(json.dumps(x)+'\n');proc.stdin.flush()
        try:
            respond(f);deadline=time.monotonic()+90;done=None
            while time.monotonic()<deadline:
                try:line=queue.get(timeout=15)
                except Empty:self.fail('QA real UI bridge stalled; see trace '+repr([(x['method'],x['url'],x['status']) for x in seen]))
                self.assertTrue(line,'QA bridge ended early')
                x=json.loads(line);self.assertNotIn('failure',x,x.get('failure'))
                if x.get('done'):done=x;break
                req=x['request'];url=req['url'];headers=req['headers'];method=req['method'];body=req.get('body')
                self.assertTrue(url.startswith('/staff/api/'))
                kwargs={'HTTP_'+k.upper().replace('-','_'):v for k,v in headers.items()}
                if method=='POST':
                    self.assertEqual(headers.get('X-Staff-Actor'),str(self.actor.pk));self.assertTrue(headers.get('X-CSRFToken'))
                    if isinstance(body,dict) and 'multipart' in body:
                        from django.core.files.uploadedfile import SimpleUploadedFile
                        fields=body['multipart'].copy();file=fields['file'];fields['file']=SimpleUploadedFile(file['name'],base64.b64decode(file['base64']),content_type=file['type'])
                        response=self.c.post(url,fields,**kwargs)
                        trace_body={'purpose':fields['purpose'],'file_mime':file['type'],'actual_file_bytes':len(base64.b64decode(file['base64']))}
                    else:
                        response=self.c.post(url,body,content_type='application/json',**kwargs);trace_body=json.loads(body)
                else:response=self.c.get(url,**kwargs);trace_body=None
                value=response.json();seen.append({'method':method,'url':url,'status':response.status_code,'body':trace_body,'response':value})
                # No fake success DTOs: every response above is actual Django/ORM.
                self.assertLess(response.status_code,400,response.content)
                respond({'status':response.status_code,'json':value})
            self.assertIsNotNone(done);proc.stdin.close();self.assertEqual(proc.wait(timeout=10),0)
            return seen,done
        finally:
            (kit.parent/'evidence'/('QA-ui-'+mode+'-trace.json')).write_text(json.dumps(seen,ensure_ascii=False,indent=2))
            if proc.poll() is None:proc.kill();proc.wait(timeout=10)
            if not proc.stdin.closed:proc.stdin.close()
            reader.join(timeout=10);proc.stdout.close()

    def test_ui_positive_finance_reviews_dispatch_replace_real_pg(self):
        t0=timezone.now()+timedelta(seconds=1)
        with patch('django.utils.timezone.now',return_value=t0):self.order=start_timer(self.order,self.original,self.actor)
        with patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=900)):
            seen,done=self.bridge('positive')
        self.wallet.refresh_from_db();self.assertEqual(self.wallet.balance,Decimal('11.02'))
        self.assertEqual(list(ClientWalletLedger.objects.filter(operator=self.actor).order_by('pk').values_list('amount',flat=True)),[Decimal('1.23'),Decimal('-0.21')])
        self.fish_wallet.refresh_from_db();self.assertEqual((self.fish_wallet.pending_balance,self.fish_wallet.available_balance,self.fish_wallet.debt_balance),(Decimal('9.00'),Decimal('0.00'),Decimal('3.25')))
        self.assertEqual(WalletLedger.objects.filter(reference_type='wallet_adjustment').count(),2)
        self.application.refresh_from_db();self.assertEqual((self.application.status,self.application.reviewed_by_id),('approved',self.actor.pk))
        self.assertTrue(Player.objects.filter(user_id=self.application.user_id).exists())
        self.assertEqual(ClientProfile.objects.get(user_id=self.application.user_id).player_status,'approved')
        self.update.refresh_from_db();self.original.refresh_from_db();self.assertEqual(self.original.bio,'QA-approved-new-bio');self.assertEqual(self.update.reviewed_by_id,self.actor.pk)
        receipt=DispatchReceipt.objects.get(created_by=self.actor)
        self.assertEqual(receipt.order.created_by_id,self.actor.pk);self.assertEqual(receipt.received_amount,Decimal('100.00'))
        recovered=[x for x in seen if x['url']=='/staff/api/dispatch/submissions/'+str(receipt.request_key)+'/'][0]
        self.assertEqual(recovered['response']['order_no'],receipt.order.order_no)
        dispatched=[x for x in seen if x['method']=='POST' and x['url']=='/staff/api/dispatch/orders/'][0]
        self.assertEqual(str(receipt.request_key),dispatched['body']['request_key'])
        self.member.refresh_from_db();self.assertFalse(self.member.is_active)
        change=StaffRosterChange.objects.get(order=self.order);self.assertEqual((change.operator_id,change.effective_seconds),(self.actor.pk,900))
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(),2)
        self.assertEqual(self.order.order_players.get().player_id,self.incoming.pk)
        self.assertEqual(set(Operation.objects.values_list('action',flat=True)),{'finance.credit_boss','finance.debit_boss','finance.fine_player','operations.review_applications','operations.review_updates','dispatch.create_order','operations.replace_roster'})
        self.assertEqual(Operation.objects.count(),7)
        for op in Operation.objects.all():self.assertEqual((op.actor_id,op.status),(self.actor.pk,'succeeded'))
        self.assertFalse(any('QA-private-real-name' in json.dumps(x) or 'qa-private-wechat' in json.dumps(x) for x in seen))
        # Complete the actual order and verify the money follows trusted segments.
        with patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=3600)):
            complete_order(self.order,self.incoming,self.actor)
        a=PlayerEarning.objects.get(order=self.order,player=self.original);b=PlayerEarning.objects.get(order=self.order,player=self.incoming)
        self.assertEqual((a.gross_amount,a.commission_amount,a.net_amount),(Decimal('250.00'),Decimal('40.00'),Decimal('210.00')))
        self.assertEqual((b.gross_amount,b.commission_amount,b.net_amount),(Decimal('750.00'),Decimal('187.50'),Decimal('562.50')))
        self.assertEqual(sum(s.gross_amount for s in StaffServiceSegment.objects.filter(order=self.order)),Decimal('1000.00'))
        proof={'source_root':str(Path(__file__).resolve().parents[3]),'wallet_yuan':str(self.wallet.balance),'client_ledgers':list(ClientWalletLedger.objects.filter(operator=self.actor).order_by('pk').values('id','amount','balance_after','operator_id','reference_type')),'fine_buckets_before_order_accrual':{k:str(getattr(self.fish_wallet,k)) for k in ('pending_balance','available_balance','debt_balance')},'audit':list(Operation.objects.order_by('action').values('id','actor_id','action','status','before','after','result','external_receipt_no','order_no')),'segments':list(StaffServiceSegment.objects.filter(order=self.order).order_by('id').values('member_id','slot_index','start_seconds','end_seconds','commission_rate','gross_amount','commission_amount','net_amount')),'earnings':list(PlayerEarning.objects.filter(order=self.order).order_by('player_id').values('player_id','gross_amount','commission_rate','commission_amount','net_amount'))}
        (Path(os.environ['STAFF_TEST_KIT']).parent/'evidence'/'QA-positive-db-proof.json').write_text(json.dumps(proof,ensure_ascii=False,indent=2,default=str))
        print('QA actual HTML/JS events -> logged-in CSRF Client -> PG: 7 operations, exact ledgers and 16/25 segment accrual verified')

    def test_ui_customer_unknown_retry_must_not_create_duplicate(self):
        seen,done=self.bridge('customer-retry')
        posts=[x for x in seen if x['method']=='POST' and x['url']=='/staff/api/dispatch/customers/']
        count=Customer.objects.filter(nickname='QA-unknown-customer').count()
        print('QA actual customer POST bodies:',json.dumps([x['body'] for x in posts]),'persisted_customer_count:',count,'customer_audit_count:',Operation.objects.filter(action='dispatch.create_customer').count())
        self.assertEqual(count,1,'Unknown-result same visible UI retry created two actual customer rows/audits; UI sends no stable operation_id')
        self.assertEqual(len(posts),1,'Unknown retry must not send a second creation POST')
        key=posts[0]['body']['operation_id']
        self.assertEqual(Operation.objects.filter(action='dispatch.create_customer').count(),1)
        self.assertEqual(str(Operation.objects.get(action='dispatch.create_customer').pk),key)
        recovery=[x for x in seen if x['method']=='GET' and x['url']=='/staff/api/operations/'+key+'/']
        self.assertEqual(len(recovery),1,'Must recover original UUID, not infer success from nickname')
        self.assertEqual(recovery[0]['response']['data']['operation_id'],key)
        self.assertEqual(recovery[0]['response']['data']['result']['body']['id'],Customer.objects.get(nickname='QA-unknown-customer').pk)

    def test_migration_old_insert_column_list_must_remain_compatible(self):
        # Old code inserts all old concrete columns, omitting newly added is_active.
        model=OrderPlayer;table=connection.ops.quote_name(model._meta.db_table)
        columns=[f.column for f in model._meta.concrete_fields if f.column not in ('id','is_active')]
        quote=connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute("SELECT column_default,is_nullable FROM information_schema.columns WHERE table_name=%s AND column_name='is_active'",[model._meta.db_table])
            actual=cursor.fetchone();print('QA PG is_active database default/nullability:',actual)
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute('SELECT '+','.join(quote(c) for c in columns)+' FROM '+table+' WHERE id=%s',[self.member.pk])
                    values=list(cursor.fetchone());values[columns.index('player_id')]=self.incoming.pk
                    cursor.execute('INSERT INTO '+table+' ('+','.join(quote(c) for c in columns)+') VALUES ('+','.join(['%s']*len(columns))+') RETURNING id,is_active',values)
                    inserted=cursor.fetchone();self.assertTrue(inserted[1])
        except IntegrityError as exc:
            print('QA old-column INSERT actual exception:',str(exc).splitlines()[0])
            self.fail('Release blocker: old deployed INSERT fails after isolated candidate migrations: '+str(exc).splitlines()[0])

    def test_custom_fk_real_query_consumers_and_history_projection(self):
        replace_order_member(order_no=self.order.order_no,outgoing_member_id=self.member.pk,incoming_player_id=self.incoming.pk,operator=self.actor,reason='QA query proof')
        from apps.dispatch.views import order_data,order_query
        from apps.orders.kook_notifications import public_snapshot
        self.assertEqual(order_data(order_query().get(pk=self.order.pk))['players'],[self.incoming.name])
        self.assertEqual(public_snapshot(self.order)['participant_count'],1)
        # Filtered aggregate, OR, reverse exclude and Exists are all PG, not mocks.
        qs=Order.objects.filter(pk=self.order.pk).annotate(n=Count('order_players'),old=Count('order_players',filter=Q(order_players__player=self.original)))
        self.assertEqual((qs.get().n,qs.get().old),(1,0))
        self.assertFalse(Order.objects.filter(pk=self.order.pk).filter(Q(order_players__player=self.original)|Q(boss_user=self.actor)).exists())
        self.assertTrue(Order.objects.filter(pk=self.order.pk).exclude(order_players__player=self.original).exists())
        active=Order.objects.filter(order_players__player=OuterRef('pk'),pk=self.order.pk)
        self.assertEqual(list(Player.objects.filter(pk__in=[self.original.pk,self.incoming.pk]).annotate(busy=Exists(active)).order_by('pk').values_list('busy',flat=True)),[False,True])
        historical=OrderPlayer.all_objects.select_related('order','player').get(pk=self.member.pk)
        self.assertEqual((historical.order.pk,historical.player.pk),(self.order.pk,self.original.pk))
        history_order=Order.objects.prefetch_related(Prefetch('order_players',queryset=OrderPlayer.all_objects.all(),to_attr='qa_history')).get(pk=self.order.pk)
        self.assertEqual(len(history_order.qa_history),2)
        print('QA actual dispatch and KOOK read-only projection + filtered Count/Exists/OR/exclude + forward history: verified')

    def test_replacement_must_not_bypass_banned_incoming_account(self):
        from rest_framework_simplejwt.tokens import AccessToken
        import uuid
        profile=ClientProfile.objects.create(user=self.incoming.user,nickname=self.incoming.name,openid='qa-banned-incoming',account_status=ClientProfile.ACCOUNT_STATUS_BANNED)
        native=Client().post('/api/player/grab',{'order_no':self.order.order_no},content_type='application/json',HTTP_AUTHORIZATION='Bearer '+str(AccessToken.for_user(self.incoming.user)))
        self.assertEqual(native.status_code,423,native.content)
        response=self.c.post('/staff/api/operations/orders/'+self.order.order_no+'/replace/',{'operation_id':str(uuid.uuid4()),'outgoing_member_id':self.member.pk,'incoming_player_id':self.incoming.pk,'reason':'QA banned account must stay blocked'},content_type='application/json',HTTP_X_STAFF_ACTOR=str(self.actor.pk),HTTP_X_CSRFTOKEN=self.c.cookies['csrftoken'].value)
        print('QA incoming banned profile native grab status:',native.status_code,'staff replace status:',response.status_code,'persisted_active_incoming:',self.order.order_players.filter(player=self.incoming).exists())
        self.assertGreaterEqual(response.status_code,400,'Staff replacement admitted banned incoming account although native grab is 423 ACCOUNT_BANNED')
        self.assertFalse(StaffRosterChange.objects.filter(order=self.order).exists())
        self.assertFalse(StaffServiceSegment.objects.filter(order=self.order).exists())
        self.assertFalse(Operation.objects.filter(action='operations.replace_roster').exists())
        self.assertEqual(OrderPlayer.all_objects.filter(order=self.order).count(),1)
        self.member.refresh_from_db();self.assertTrue(self.member.is_active)

    @override_settings(STAFF_CONSOLE_REQUIRE_HTTPS=True)
    def test_https_scope_cookie_and_default_off_with_production_routes(self):
        self.assertEqual(self.c.get('/staff/').status_code,403)
        c=Client(enforce_csrf_checks=True);r=c.get('/staff/login/',secure=True)
        self.assertTrue(r.cookies['csrftoken']['secure']);self.assertEqual(r['Cache-Control'],'private, no-store')
        r=c.post('/staff/login/',{'username':self.actor.username,'password':'QA-Synthetic-Only!862','csrfmiddlewaretoken':c.cookies['csrftoken'].value},secure=True,HTTP_REFERER='https://testserver/staff/login/')
        self.assertEqual(r.status_code,302);self.assertTrue(r.cookies['sessionid']['secure']);self.assertTrue(r.cookies['sessionid']['httponly']);self.assertEqual(r.cookies['sessionid']['samesite'],'Lax')
        with override_settings(STAFF_CONSOLE_ENABLED=False):self.assertEqual(c.get('/staff/',secure=True).status_code,404)
        print('QA real config.urls HTTPS/default-off scope and session/CSRF cookie flags: verified')
