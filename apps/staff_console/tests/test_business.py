import json
import uuid
from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth.models import User
from django.test import TestCase, Client
from django.utils import timezone
from apps.staff_console.models import StaffAccount, Operation
from apps.catalog.models import PlayerType, Package
from apps.players.models import Player, PlayerApplication, PlayerProfileUpdateRequest
from apps.accounts.models import ClientProfile
from apps.orders.models import Order, OrderPlayer, OrderItem

ACCESS = 'staff_console.access_console'
REPLACE = 'staff_console.replace_roster'
APPLICATIONS = 'staff_console.review_applications'
UPDATES = 'staff_console.review_updates'
DISPATCH = 'dispatch.use_console'

class BusinessTests(TestCase):
    def setUp(self):
        self.actor = User.objects.create_user(username='business-worker', password='safe-worker-password')
        self.account = StaffAccount.objects.create(user=self.actor, display_name='业务客服', permissions=[ACCESS, REPLACE, APPLICATIONS, UPDATES, DISPATCH])
        self.client.force_login(self.actor)
        self.kind = PlayerType.objects.create(name='business-kind', priority=10)

    def post(self, url, data, client=None, **headers):
        headers.setdefault('HTTP_X_STAFF_ACTOR', str(self.actor.pk))
        return (client or self.client).post(url, json.dumps(data), content_type='application/json', **headers)

    def player(self, name):
        user = User.objects.create_user(username=name)
        return Player.objects.create(user=user, name=name, player_type=self.kind, status=Player.STATUS_APPROVED, is_online=True)

    def application(self, name='new-applicant'):
        user = User.objects.create_user(username=name)
        ClientProfile.objects.get_or_create(user=user, defaults={'nickname':name,'openid':'business-'+name})
        return PlayerApplication.objects.create(user=user, name=name, real_name='私有实名', contact_wechat='private-contact', player_type=self.kind, bio='申请简介')

    def order(self):
        self.a = self.player('business-original')
        self.incoming = self.player('business-incoming')
        package = Package.objects.create(name='business-normal', base_price=100, player_count=1)
        order = Order.objects.create(order_no='BUSINESS0001', package=package, boss_wechat='business-boss', required_players=1, total_amount=100, total_price_per_hour=100, paid=True, status=Order.STATUS_READY_TO_START)
        OrderItem.objects.create(order=order, package=package, package_name=package.name, unit_price=100, amount=100)
        member = OrderPlayer.objects.create(order=order, player=self.a)
        return order, member

    def test_players_are_real_paginated_and_do_not_expose_private_identity(self):
        player = self.player('searchable-real-player')
        response = self.client.get('/staff/api/operations/players/?q=searchable')
        self.assertEqual(response.status_code, 200, response.content[:1500])
        data = response.json()['data']
        self.assertEqual(data['results'], [{'id':player.pk, 'name':player.name, 'type_name':self.kind.name, 'status':'approved'}])
        self.assertEqual((data['page'],data['pages'],data['count']), (1,1,1))
        self.assertNotIn('contact_wechat', response.content.decode())

    def test_order_query_reflects_roster_constraints_without_writes(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        order, member = self.order()
        url = '/staff/api/operations/orders/'+order.order_no+'/'
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()['data']
        self.assertEqual(data['players'][0]['member_id'], member.pk)
        self.assertTrue(data['can_replace'])
        self.assertFalse(any(q['sql'].lstrip().split()[0] in ('INSERT','UPDATE','DELETE') for q in queries))
        for field, value in [('commission_policy','legacy'), ('designated_players',[self.a.pk]), ('status',Order.STATUS_COMPLETED)]:
            original = getattr(order,field)
            setattr(order, field, value)
            # Deliberately construct historical/corrupt DB state; model snapshots are now immutable.
            Order.objects.filter(pk=order.pk).update(**{field: value})
            data = self.client.get(url).json()['data']
            self.assertFalse(data['can_replace'], field)
            self.assertTrue(data['blocked_reason'], field)
            setattr(order, field, original)
            Order.objects.filter(pk=order.pk).update(**{field: original})
        OrderPlayer.objects.filter(pk=member.pk).update(commission_rate_snapshot=None)
        self.assertFalse(self.client.get(url).json()['data']['can_replace'])

    def dispatch_payload(self):
        from apps.dispatch.models import Customer
        customer = Customer.objects.create(nickname='真实线下客户',created_by=self.actor)
        package = Package.objects.create(name='派单普通商品',base_price=100,player_count=1)
        quote_data = {'customer_ref':'customer:'+str(customer.pk),'package_id':package.pk,'hours':1}
        response = self.post('/staff/api/dispatch/quote/',quote_data)
        self.assertEqual(response.status_code,200,response.content)
        self.assertIn('quote_version',response.json())
        return dict(quote_data,quote_version=response.json()['quote_version'],received=True,receipt_note='人工核实收款，不代表微信支付',request_key=str(uuid.uuid4()))

    def test_dispatch_cancel_and_history_claim_reuse_native_services_with_audit(self):
        from apps.dispatch.models import HistoryClaim,Customer
        data = self.dispatch_payload()
        order_no = self.post('/staff/api/dispatch/orders/',data).json()['order_no']
        response = self.post('/staff/api/dispatch/orders/'+order_no+'/cancel/',{'reason':'客户改期'})
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json()['status'],Order.STATUS_CANCELLED)
        self.assertEqual(response.json()['offline_refund_status'],'unconfirmed')
        self.assertTrue(Operation.objects.filter(action='dispatch.cancel_order').exists())
        app = self.application('claim-applicant')
        customer = Customer.objects.create(nickname='认领客户',created_by=self.actor)
        claim = HistoryClaim.objects.create(customer=customer,applicant=app.user,requested_number=customer.pk,message='历史档案申请')
        self.assertEqual(self.client.get('/staff/api/dispatch/claims/').json()['results'][0]['id'],claim.pk)
        response = self.post('/staff/api/dispatch/claims/'+str(claim.pk)+'/review/',{'decision':'approve','verified':True,'note':'已核实原群身份'})
        self.assertEqual(response.status_code,200,response.content)
        claim.refresh_from_db(); customer.refresh_from_db()
        self.assertEqual((claim.status,claim.reviewed_by_id,customer.user_id),('approved',self.actor.pk,app.user_id))
        self.assertTrue(Operation.objects.filter(action='dispatch.review_claim').exists())

    def test_real_login_session_csrf_required_for_business_writes(self):
        client = Client(enforce_csrf_checks=True)
        client.get('/staff/login/')
        token = client.cookies['csrftoken'].value
        response = client.post('/staff/login/',{'username':self.actor.username,'password':'safe-worker-password','csrfmiddlewaretoken':token})
        self.assertEqual(response.status_code,302)
        app = self.application()
        url = '/staff/api/operations/applications/'+str(app.pk)+'/review/'
        data = {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'真实会话审核'}
        self.assertEqual(self.post(url,data,client=client).status_code,403)
        response = self.post(url,data,client=client,HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value)
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(Operation.objects.get(pk=data['operation_id']).actor_id,self.actor.pk)

    def test_anonymous_and_legacy_only_users_cannot_enter_business_routes(self):
        from django.contrib.auth.models import Permission
        routes = ['/staff/api/operations/players/','/staff/api/operations/applications/',
                  '/staff/api/operations/profile-updates/','/staff/api/dispatch/catalog/']
        for url in routes:
            self.assertEqual(Client().get(url).status_code,401,url)
        user = User.objects.create_user(username='legacy-only')
        user.user_permissions.add(Permission.objects.get(content_type__app_label='dispatch',codename='use_console'))
        client = Client();client.force_login(user)
        for url in routes:
            self.assertEqual(client.get(url).status_code,403,url)
        self.assertEqual(client.get('/dispatch/api/catalog/').status_code,200)

    def test_dispatch_independent_permission_and_staff_revocation_override_legacy(self):
        from django.contrib.auth.models import Permission
        self.actor.user_permissions.add(Permission.objects.get(content_type__app_label='dispatch',codename='use_console'))
        self.account.permissions = [ACCESS]
        self.account.save(update_fields=['permissions'])
        self.assertEqual(self.client.get('/staff/api/me/').status_code,200)
        self.assertEqual(self.client.get('/staff/api/dispatch/catalog/').status_code,403)
        self.assertEqual(self.client.get('/dispatch/api/catalog/').status_code,403)
        self.account.permissions = [ACCESS,DISPATCH]
        self.account.enabled = False
        self.account.save(update_fields=['permissions','enabled'])
        self.assertEqual(self.client.get('/staff/api/dispatch/catalog/').status_code,403)
        self.assertEqual(self.client.get('/dispatch/api/catalog/').status_code,403)

    def test_business_post_permissions_revocation_and_cross_actor_keys(self):
        app = self.application()
        url = '/staff/api/operations/applications/'+str(app.pk)+'/review/'
        data = {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'授权核验'}
        self.account.permissions = [ACCESS]
        self.account.save(update_fields=['permissions'])
        self.assertEqual(self.post(url,data).status_code,403)
        self.account.permissions = [ACCESS,APPLICATIONS]
        self.account.save(update_fields=['permissions'])
        self.assertEqual(self.post(url,data).status_code,200)
        other = User.objects.create_user(username='other-staff')
        StaffAccount.objects.create(user=other,display_name='其他客服',permissions=[ACCESS,APPLICATIONS])
        client=Client();client.force_login(other)
        self.assertEqual(self.post(url,data,client=client,HTTP_X_STAFF_ACTOR=str(other.pk)).status_code,409)
        self.assertEqual(client.get('/staff/api/operations/'+data['operation_id']+'/').status_code,404)
        self.account.enabled = False;self.account.save(update_fields=['enabled'])
        self.assertEqual(self.post(url,data).status_code,403)

    def test_replace_rejects_client_controlled_fields_and_terminal_orders(self):
        order,member = self.order()
        url='/staff/api/operations/orders/'+order.order_no+'/replace/'
        data={'operation_id':str(uuid.uuid4()),'outgoing_member_id':member.pk,'incoming_player_id':self.incoming.pk,'reason':'替换'}
        for field,value in [('operator',self.actor.pk),('time','2000-01-01'),('commission_rate','0'),('proportion','1'),('revenue','10000'),('effective_seconds',999)]:
            self.assertEqual(self.post(url,dict(data,**{field:value})).status_code,400,field)
        for status in (Order.STATUS_COMPLETED,Order.STATUS_CANCELLED):
            order.status=status;order.save(update_fields=['status'])
            self.assertEqual(self.post(url,data).status_code,400)
        self.assertFalse(Operation.objects.exists())
        self.assertTrue(OrderPlayer.objects.filter(pk=member.pk).exists())

    def test_replace_final_audit_failure_rolls_back_all_native_history(self):
        order,member=self.order()
        data={'operation_id':str(uuid.uuid4()),'outgoing_member_id':member.pk,'incoming_player_id':self.incoming.pk,'reason':'回滚'}
        self._original_operation_save=Operation.save
        with patch.object(Operation,'save',autospec=True,side_effect=self.final_audit_failure):
            response=self.post('/staff/api/operations/orders/'+order.order_no+'/replace/',data)
        self.assertEqual(response.status_code,500,response.content)
        self.assertEqual(order.order_players.get().pk,member.pk)
        self.assertFalse(order.staff_roster_changes.exists())
        self.assertFalse(order.staff_service_segments.exists())
        self.assertFalse(Operation.objects.exists())

    def final_audit_failure(self,instance,*args,**kwargs):
        if instance.status=='succeeded':
            raise RuntimeError('故障注入最终审计')
        return self._original_operation_save(instance,*args,**kwargs)

    def test_application_final_audit_failure_rolls_back_player_profile_and_gifts(self):
        app=self.application()
        self._original_operation_save=Operation.save
        with patch.object(Operation,'save',autospec=True,side_effect=self.final_audit_failure):
            response=self.post('/staff/api/operations/applications/'+str(app.pk)+'/review/',
                {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'回滚'})
        self.assertEqual(response.status_code,500)
        app.refresh_from_db()
        self.assertEqual(app.status,'pending')
        self.assertFalse(Player.objects.filter(user=app.user).exists())
        self.assertNotEqual(ClientProfile.objects.get(user=app.user).player_status,'approved')
        self.assertFalse(Operation.objects.exists())

    def test_profile_final_audit_failure_rolls_back_profile_and_review(self):
        player=self.player('rollback-profile')
        update=PlayerProfileUpdateRequest.objects.create(player=player,bio='新资料')
        self._original_operation_save=Operation.save
        with patch.object(Operation,'save',autospec=True,side_effect=self.final_audit_failure):
            response=self.post('/staff/api/operations/profile-updates/'+str(update.pk)+'/review/',
                {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'回滚'})
        self.assertEqual(response.status_code,500)
        player.refresh_from_db();update.refresh_from_db()
        self.assertEqual((player.bio,update.status),('','pending'))
        self.assertFalse(Operation.objects.exists())

    def test_dispatch_final_audit_failure_rolls_back_order_receipt_and_auto_customer(self):
        from apps.dispatch.models import Customer,DispatchReceipt
        app=self.application('dispatch-boss')
        package=Package.objects.create(name='回滚派单',base_price=100,player_count=1)
        data={'customer_ref':'user:'+str(app.user_id),'package_id':package.pk,'hours':1}
        quote=self.post('/staff/api/dispatch/quote/',data).json()
        data.update(quote_version=quote['quote_version'],received=True,receipt_note='收款凭证',request_key=str(uuid.uuid4()))
        self._original_operation_save=Operation.save
        with patch.object(Operation,'save',autospec=True,side_effect=self.final_audit_failure):
            response=self.post('/staff/api/dispatch/orders/',data)
        self.assertEqual(response.status_code,500,response.content)
        self.assertFalse(Order.objects.exists())
        self.assertFalse(DispatchReceipt.objects.exists())
        self.assertFalse(Customer.objects.exists())
        self.assertFalse(Operation.objects.exists())

    def test_profile_media_pending_rejected_by_real_guard_without_publication(self):
        from django.test import override_settings
        player=self.player('pending-media')
        update=PlayerProfileUpdateRequest.objects.create(player=player,bio='待公开',audio_intro_url='https://invalid.example/audio.mp3')
        with override_settings(WECHAT_CONTENT_SECURITY_ENABLED=True):
            response=self.post('/staff/api/operations/profile-updates/'+str(update.pk)+'/review/',
                {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'审核'})
        self.assertEqual(response.status_code,400,response.content)
        player.refresh_from_db();update.refresh_from_db()
        self.assertEqual((player.bio,update.status),('','pending'))

    def test_legacy_original_submission_key_replays_real_order_without_requote_or_duplication(self):
        from apps.dispatch.services import create_dispatch
        from apps.dispatch.serializers import OrderInput
        from apps.staff_console.business_views import dispatch_actor
        from apps.dispatch.models import DispatchReceipt,Customer
        data=self.dispatch_payload()
        serializer=OrderInput(data=data);serializer.is_valid(raise_exception=True)
        order,created=create_dispatch(serializer.validated_data,dispatch_actor(self.actor))
        self.assertTrue(created)
        self.assertFalse(Operation.objects.exists())
        response=self.post('/staff/api/dispatch/orders/',data)
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json()['order_no'],order.order_no)
        self.assertEqual((Order.objects.count(),DispatchReceipt.objects.count(),Customer.objects.count()),(1,1,1))
        self.assertTrue(Operation.objects.filter(pk=data['request_key']).exists())

    def test_http_running_replacement_and_real_completion_preserve_slot_income(self):
        from decimal import Decimal
        from django.test import override_settings
        from apps.orders.services import start_timer,complete_order
        from apps.earnings.models import PlayerEarning
        order,member=self.order()
        t0=timezone.now()+timedelta(seconds=1)
        with override_settings(FISH_CRACKER_EXCHANGE_RATE=10),patch('django.utils.timezone.now',return_value=t0):
            order=start_timer(order,self.a,self.actor)
        data={'operation_id':str(uuid.uuid4()),'outgoing_member_id':member.pk,'incoming_player_id':self.incoming.pk,'reason':'进行中换人'}
        with patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=900)):
            response=self.post('/staff/api/operations/orders/'+order.order_no+'/replace/',data)
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json()['data']['effective_seconds'],900)
        with override_settings(FISH_CRACKER_EXCHANGE_RATE=10),patch('django.utils.timezone.now',return_value=t0+timedelta(seconds=3600)):
            complete_order(order,self.incoming,self.actor)
        earnings=list(PlayerEarning.objects.filter(order=order).order_by('player_id'))
        self.assertEqual([e.gross_amount for e in earnings],[Decimal('250'),Decimal('750')])
        self.assertEqual(sum(e.gross_amount for e in earnings),Decimal('1000'))
        self.assertEqual([e.net_amount for e in earnings],[Decimal('187.50'),Decimal('562.50')])

    def test_application_approval_runs_real_gift_auto_opening_and_rolls_it_back_with_audit(self):
        from apps.gifts.models import Gift,PlayerGiftConfig,PlayerGiftConfigAudit
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        raw=io.BytesIO();Image.new('RGB',(2,2)).save(raw,format='PNG')
        gift=Gift.objects.create(name='审核自动开放礼物',price_diamonds=10,is_active=True,
            image=SimpleUploadedFile('business-fixture.png',raw.getvalue(),content_type='image/png'))
        from pathlib import Path
        self.addCleanup(lambda:Path(gift.image.path).unlink(missing_ok=True))
        app=self.application('gift-approval')
        response=self.post('/staff/api/operations/applications/'+str(app.pk)+'/review/',
            {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'礼物配置链'})
        self.assertEqual(response.status_code,200,response.content)
        player=Player.objects.get(user=app.user)
        config=PlayerGiftConfig.objects.get(player=player,gift=gift)
        self.assertTrue(config.is_enabled)
        self.assertTrue(PlayerGiftConfigAudit.objects.filter(config=config).exists())
        app2=self.application('gift-rollback')
        self._original_operation_save=Operation.save
        with patch.object(Operation,'save',autospec=True,side_effect=self.final_audit_failure):
            response=self.post('/staff/api/operations/applications/'+str(app2.pk)+'/review/',
                {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'礼物链回滚'})
        self.assertEqual(response.status_code,500)
        self.assertFalse(PlayerGiftConfig.objects.filter(player__user=app2.user).exists())
        self.assertFalse(Player.objects.filter(user=app2.user).exists())

    def test_failed_native_approval_does_not_mark_missing_profile_approved(self):
        app=self.application()
        ClientProfile.objects.filter(user=app.user).delete()
        response=self.post('/staff/api/operations/applications/'+str(app.pk)+'/review/',
            {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'审核'})
        self.assertEqual(response.status_code,400,response.content)
        app.refresh_from_db()
        self.assertEqual(app.status,'pending')
        self.assertFalse(Player.objects.filter(user=app.user).exists())
        self.assertFalse(Operation.objects.exists())

    def test_customer_client_uuid_replay_conflicts_and_cross_actor_isolation(self):
        from apps.dispatch.models import Customer
        data={'nickname':'UUID老板','note':'备注','operation_id':str(uuid.uuid4())}
        response=self.post('/staff/api/dispatch/customers/',data)
        self.assertEqual(response.status_code,201)
        replay=self.post('/staff/api/dispatch/customers/',data)
        self.assertEqual((replay.status_code,replay.json()),(200,response.json()))
        self.assertEqual(self.post('/staff/api/dispatch/customers/',dict(data,note='不同备注')).status_code,409)
        self.assertEqual(Customer.objects.count(),1)
        other=User.objects.create_user(username='customer-other-worker')
        StaffAccount.objects.create(user=other,display_name='其他客服',permissions=[ACCESS,DISPATCH])
        client=Client();client.force_login(other)
        self.assertEqual(self.post('/staff/api/dispatch/customers/',data,client=client,
            HTTP_X_STAFF_ACTOR=str(other.pk)).status_code,409)

    def test_replace_probe_additional_c_limits_and_missing_timer(self):
        order,member=self.order()
        url='/staff/api/operations/orders/'+order.order_no+'/'
        special=Order.objects.create(order_no='BUSINESS-SURCHARGE',package=order.package,
            required_players=1,status=Order.STATUS_READY_TO_START,surcharge_guarded=True)
        data=self.client.get('/staff/api/operations/orders/'+special.order_no+'/').json()['data']
        self.assertFalse(data['can_replace']);self.assertIn('加价',data['blocked_reason'])
        order.status=Order.STATUS_IN_PROGRESS;order.save(update_fields=['status'])
        data=self.client.get(url).json()['data']
        self.assertFalse(data['can_replace']);self.assertIn('计时',data['blocked_reason'])
        order.status=Order.STATUS_READY_TO_START;order.timer_started_at=timezone.now()-timedelta(seconds=60)
        order.save(update_fields=['status','timer_started_at'])
        self.assertIn('历史补位',self.client.get(url).json()['data']['blocked_reason'])

    def test_inactive_application_type_cannot_grant_player_identity(self):
        app=self.application()
        PlayerType.objects.filter(pk=self.kind.pk).update(is_active=False)
        response=self.post('/staff/api/operations/applications/'+str(app.pk)+'/review/',
            {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'审核'})
        self.assertEqual(response.status_code,409,response.content)
        app.refresh_from_db()
        self.assertEqual(app.status,'pending')
        self.assertFalse(Player.objects.filter(user=app.user).exists())

    def test_disabled_applicant_cannot_be_approved(self):
        app = self.application()
        User.objects.filter(pk=app.user_id).update(is_active=False)
        response = self.post('/staff/api/operations/applications/'+str(app.pk)+'/review/',
            {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'审核'})
        self.assertEqual(response.status_code,409,response.content)
        app.refresh_from_db()
        self.assertEqual(app.status,'pending')
        self.assertFalse(Player.objects.filter(user=app.user).exists())

    def test_v11_actor_header_required_literal_and_matches_session(self):
        app = self.application()
        url = '/staff/api/operations/applications/'+str(app.pk)+'/review/'
        data = {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'身份确认'}
        for header, status in [(None,400),('01',400),(' 1',400),(str(self.actor.pk+1),409)]:
            kwargs = {} if header is None else {'HTTP_X_STAFF_ACTOR':header}
            response = self.client.post(url,json.dumps(data),content_type='application/json',**kwargs)
            self.assertEqual(response.status_code,status,response.content)
        self.assertFalse(Operation.objects.exists())
        self.assertEqual(self.post(url,data).status_code,200)
        self.assertEqual(self.client.post('/staff/api/dispatch/quote/',json.dumps({}),content_type='application/json').status_code,400)

    def test_dispatch_customer_catalog_and_detail_keep_original_dto(self):
        from apps.dispatch.models import Customer
        data = {'nickname':'新老板','note':'客服备注'}
        response = self.post('/staff/api/dispatch/customers/',data)
        self.assertEqual(response.status_code,201,response.content)
        customer = Customer.objects.get(pk=response.json()['id'])
        self.assertEqual(customer.created_by_id,self.actor.pk)
        self.assertEqual(response.json()['ref'],'customer:'+str(customer.pk))
        self.assertEqual(self.client.get('/staff/api/dispatch/customers/?q=新老板').json()['results'][0]['id'],customer.pk)
        package = Package.objects.create(name='目录商品',base_price=100,player_count=1)
        self.assertTrue(any(p['id']==package.pk for p in self.client.get('/staff/api/dispatch/catalog/').json()['packages']))
        self.assertEqual(Operation.objects.get(action='dispatch.create_customer').after['id'],customer.pk)
        order, _ = self.order()
        response = self.client.get('/staff/api/dispatch/orders/'+order.order_no+'/')
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json()['order_no'],order.order_no)
        self.assertIn('can_cancel_dispatch',response.json())

    def test_dispatch_original_dto_real_service_receipt_and_uuid_recovery(self):
        from apps.dispatch.models import Customer, DispatchReceipt
        data = self.dispatch_payload()
        response = self.post('/staff/api/dispatch/orders/',data)
        self.assertEqual(response.status_code,201,response.content)
        self.assertEqual(set(response.json()),{'order_no','status'})
        order = Order.objects.get(order_no=response.json()['order_no'])
        receipt = DispatchReceipt.objects.get(request_key=data['request_key'])
        self.assertEqual((order.created_by_id,receipt.created_by_id),(self.actor.pk,self.actor.pk))
        self.assertEqual(str(receipt.received_amount),'100.00')
        self.assertEqual(order.payment_method,'staff_offline')
        op = Operation.objects.get(pk=data['request_key'])
        self.assertEqual(op.result['body'],response.json())
        replay = self.post('/staff/api/dispatch/orders/',data)
        self.assertEqual(replay.status_code,200,replay.content)
        self.assertEqual(replay.json(),response.json())
        self.assertEqual(Order.objects.count(),1)
        self.assertEqual(Customer.objects.count(),1)
        self.assertEqual(self.post('/staff/api/dispatch/orders/',dict(data,receipt_note='改参')).status_code,409)
        self.assertEqual(self.client.get('/staff/api/dispatch/submissions/'+data['request_key']+'/').json()['order_no'],order.order_no)
        self.assertEqual(self.client.get('/staff/api/operations/'+data['request_key']+'/').json()['data']['result']['body']['order_no'],order.order_no)

    def test_pending_review_lists_are_paginated_and_permission_separated(self):
        for i in range(26):
            self.application('queued-%02d' % i)
        response = self.client.get('/staff/api/operations/applications/?page=2')
        self.assertEqual(response.status_code,200,response.content)
        data = response.json()['data']
        self.assertEqual((len(data['results']),data['page'],data['pages'],data['count']),(1,2,2,26))
        self.assertNotIn('私有实名',response.content.decode())
        self.account.permissions = [ACCESS,APPLICATIONS]
        self.account.save(update_fields=['permissions'])
        self.assertEqual(self.client.get('/staff/api/operations/profile-updates/').status_code,403)
        self.assertEqual(self.client.get('/staff/api/operations/applications/').status_code,200)
        self.account.permissions = [ACCESS,UPDATES]
        self.account.save(update_fields=['permissions'])
        player = self.player('queued-update')
        update = PlayerProfileUpdateRequest.objects.create(player=player,bio='待审简介')
        response = self.client.get('/staff/api/operations/profile-updates/')
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json()['data']['results'][0]['id'],update.pk)
        self.assertEqual(self.client.get('/staff/api/operations/applications/').status_code,403)

    def test_profile_approval_uses_real_whitelisted_fields_and_replay(self):
        player = self.player('profile-player')
        update = PlayerProfileUpdateRequest.objects.create(player=player,bio='新简介',audio_intro_title='新音频标题')
        url = '/staff/api/operations/profile-updates/'+str(update.pk)+'/review/'
        data = {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'资料符合要求'}
        response = self.post(url,data)
        self.assertEqual(response.status_code,200,response.content)
        update.refresh_from_db(); player.refresh_from_db()
        self.assertEqual((update.status,update.reviewed_by_id,player.bio),('approved',self.actor.pk,'新简介'))
        self.assertEqual((player.name,player.player_type_id,player.is_publicly_visible),('profile-player',self.kind.pk,True))
        self.assertEqual(self.post(url,data).status_code,200)
        self.assertEqual(self.post(url,dict(data,operation_id=str(uuid.uuid4()),decision='reject')).status_code,409)
        self.assertEqual(Operation.objects.get(pk=data['operation_id']).reason,'资料符合要求')

    def test_profile_reject_leaves_current_public_fields_untouched(self):
        player = self.player('reject-profile')
        update = PlayerProfileUpdateRequest.objects.create(player=player,bio='不应公开')
        data = {'operation_id':str(uuid.uuid4()),'decision':'reject','reason':'资料不合规'}
        response = self.post('/staff/api/operations/profile-updates/'+str(update.pk)+'/review/',data)
        self.assertEqual(response.status_code,200,response.content)
        player.refresh_from_db(); update.refresh_from_db()
        self.assertEqual(player.bio,'')
        self.assertEqual((update.status,update.reject_reason,update.reviewed_by_id),('rejected','资料不合规',self.actor.pk))

    def test_application_reject_does_not_create_player_and_preserves_reason(self):
        app = self.application()
        data = {'operation_id':str(uuid.uuid4()),'decision':'reject','reason':'材料不完整'}
        response = self.post('/staff/api/operations/applications/'+str(app.pk)+'/review/',data)
        self.assertEqual(response.status_code,200,response.content)
        app.refresh_from_db()
        self.assertEqual((app.status,app.reject_reason,app.reviewed_by_id),('rejected',data['reason'],self.actor.pk))
        self.assertFalse(Player.objects.filter(user=app.user).exists())
        self.assertEqual(ClientProfile.objects.get(user=app.user).player_status,'rejected')

    def test_application_approval_creates_player_before_status_and_freezes_review(self):
        app = self.application()
        url = '/staff/api/operations/applications/'+str(app.pk)+'/review/'
        data = {'operation_id':str(uuid.uuid4()),'decision':'approve','reason':'审核材料通过'}
        response = self.post(url,data)
        self.assertEqual(response.status_code,200,response.content)
        app.refresh_from_db()
        player = Player.objects.get(user=app.user)
        self.assertEqual((app.status,app.reviewed_by_id,app.remark),('approved',self.actor.pk,data['reason']))
        self.assertIsNotNone(app.reviewed_at)
        self.assertEqual(player.name,app.name)
        self.assertEqual(ClientProfile.objects.get(user=app.user).player_status,'approved')
        self.assertEqual(self.post(url,data).status_code,200)
        self.assertEqual(self.post(url,dict(data,operation_id=str(uuid.uuid4()),decision='reject')).status_code,409)
        app.refresh_from_db()
        self.assertEqual(app.status,'approved')
        self.assertEqual(Player.objects.filter(user=app.user).count(),1)
        self.assertEqual(Operation.objects.get(pk=data['operation_id']).after['player_id'],player.pk)

    def test_replace_http_real_core_atomic_audit_replay_and_conflict(self):
        order, member = self.order()
        url = '/staff/api/operations/orders/'+order.order_no+'/replace/'
        data = {'operation_id':str(uuid.uuid4()), 'outgoing_member_id':member.pk, 'incoming_player_id':self.incoming.pk, 'reason':'客服核实换人'}
        response = self.post(url,data)
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()['data']
        member.refresh_from_db()
        self.assertFalse(member.is_active)
        self.assertEqual(order.order_players.get().player_id, self.incoming.pk)
        audit = Operation.objects.get(pk=data['operation_id'])
        self.assertEqual(audit.actor_id,self.actor.pk)
        self.assertEqual(audit.before['players'][0]['member_id'],member.pk)
        self.assertEqual(audit.after['players'][0]['player_id'],self.incoming.pk)
        self.assertEqual(len(audit.after['service_segments']),2)
        response = self.post(url,data)
        self.assertTrue(response.json()['data']['replayed'])
        self.assertEqual(order.staff_roster_changes.count(),1)
        self.assertEqual(self.post(url,dict(data,reason='不同原因')).status_code,409)
        self.assertEqual(self.post(url,dict(data,operation_id=str(uuid.uuid4()))).status_code,400)
        self.assertEqual(self.client.get('/staff/api/operations/'+data['operation_id']+'/').json()['data']['result']['change_id'],result['change_id'])
